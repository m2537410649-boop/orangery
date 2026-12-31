"""Chinotto v03 open-balcony / no-ceiling outlets: a wall drop beside the room feeds ONE screed layer
(structure_top + r + 15 mm); water rises exactly at the outlet, power rises in the wall beside it. Planned before
the ceiling forest so a feed lies on the same side of every existing drain and every other circuit's screed run as
the outlets it serves (a 50 mm screed holds one pipe layer, nothing crosses).

Split out of router.route_all_systems() without any change of behaviour.
"""
from __future__ import annotations

import math
from itertools import islice, permutations
from typing import Any

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .ortho import clean_ortho_2d
from .crossover import XO_CLEAR, FloorRun, plan_crossovers
from .geometry import ArchModel
from .grid import _grid_route
from .libavoid_bridge import AvoidRouter, build_avoid_rects, safe_avoid_point
from .obstacles import ObstacleIndex
from .routekit import (
    BALCONY_ZONE,
    BUS_PITCH,
    CLR,
    MARGIN,
    Anchor,
    Tree,
    _dejog,
    _ensure_ortho,
    _nearest_on,
    _ortho_bridge,
    _pin_ends,
    _r4,
    _radius,
    _sep,
    _slant_short_jogs,
    _snap_corner,
    conduit_od,
)

LANE = 0.03                         # extra room kept beside a run that is planned for good later


class FloorPlanner:
    """Feeds + screed trees for every outlet group in a room without a ceiling (balconies, open counters), plus the
    whole-house dry-floor screed routing of the floor-first electric circuits (Φ16 crossovers allowed)."""

    def __init__(
        self,
        idx: ObstacleIndex,
        arch: ArchModel,
        plen: Any,
        trees: list[Tree],
        lamp_ids: set[str],
        *,
        exclude_leg_keys: set[str] | None = None,
    ):
        self.idx = idx
        self.arch = arch
        self.floor_runs: dict[str, dict[str, Any]] = {}
        self.lane_assets: set[str] = set()                   # wires taking part in the trial of plan_water_balconies
        self.dry_floor_runs: list[dict[str, Any]] = []
        self.floor_used: dict[str, list[tuple[Any, float, str]]] = {}      # room -> (plan geometry, radius, asset)
        self.global_floor_used: list[tuple[Any, float, str]] = []          # whole-house dry-floor (geom, r, asset)
        self.legs: list[tuple[tuple[float, float], float, float, float, str]] = []   # (xy, z_lo, z_hi, r, asset) vertical legs
        self.taps: list[tuple[Any, float, str]] = []         # (plan geometry, r, asset): from a leg inside the wall out to its outlet
        skip = exclude_leg_keys or set()
        for tr in trees:
            if tr.key in skip:
                continue
            for a in [tr.root, *tr.targets]:
                if a.tid in lamp_ids or a.mode == 'feed':
                    continue
                self.taps.append((LineString([a.drop, a.p[:2]]) if math.dist(a.drop, a.p[:2]) > 1e-3 else Point(a.drop), _radius(tr.system), tr.asset))
                if a.mode == 'floor' and tr.system in ('cold', 'hot'):
                    self.legs.append((a.drop, -0.1, a.p[2], _radius(tr.system), tr.asset))
                elif a.mode != 'floor':
                    self.legs.append((a.drop, a.p[2], 9.0, _radius(tr.system), tr.asset))
        self.walk_pts_geom = plen.ceil_walk_geom
        self.boards_u = unary_union([poly for _, poly, _ in plen.boards]) if plen.boards else Polygon()
        self._feeds: dict[tuple, tuple[list, Any]] = {}      # question -> (drops found so far, the search that goes on from there)
        self._spots: dict[tuple, tuple] = {}                 # room and clearance -> places along its walls
        self._stubs: dict[tuple, Any] = {}
        self._grid_cache: dict[tuple[int, tuple[float, float], tuple[float, float]], Any] = {}
        self._grid_keep: list[Any] = []
        self._grid_whole = True             # a re-route only searches around its own ends

    def _grid_memo(self, comp: Any, a: tuple[float, float], b: tuple[float, float]) -> Any:
        """Raster A* fallback inside one free floor area, memoised: the resolve loop re-plans the same batch after
        every eviction, and the same (area, start, goal) always gives the same route."""
        key = (id(comp), tuple(a), tuple(b), self._grid_whole)
        if key not in self._grid_cache:
            self._grid_keep.append(comp)              # keep the area alive so its id is never reused
            self._grid_cache[key] = _grid_route(comp, a, b, res=0.08, shrink=0.0, whole_plan=self._grid_whole)
        return self._grid_cache[key]

    @staticmethod
    def sq(geom: Any, d: float) -> Any:
        """Square-cornered clearance envelope: exact for axis-aligned runs, conservative at corners."""
        return geom.buffer(d, cap_style=3, join_style=2)

    def feed_points(self, tree: Tree, rm: Any, targets: list[Anchor], k: int = 8) -> list[Anchor]:
        """The k best drops for these outlets. Every order that plan_water_balconies tries asks the same again, so the
        search runs once, and only as far as somebody asked for."""
        key = (tree.key, tree.asset, rm.name, tuple(t.drop for t in targets), len(self.global_floor_used))
        if key not in self._feeds:
            self._feeds[key] = ([], self._feed_search(tree, rm, targets))
        found, more = self._feeds[key]
        found.extend(islice(more, max(0, k - len(found))))
        return [Anchor(f'{tree.key}#feed#{rm.name}', [c[0], c[1], 0.0], (_r4(c[0]), _r4(c[1])), near, (0.0, 0.0), 'feed', rm.name) for c, near in found[:k]]

    def _wall_spots(self, rm: Any, need: float, r: float) -> tuple | None:
        """Places every 50 mm along both faces of the walls round a room, and which of them are free of what never moves."""
        key = (rm.name, need, r)
        if key not in self._spots:
            self._spots[key] = self._find_wall_spots(rm, need, r)
        return self._spots[key]

    def _find_wall_spots(self, rm: Any, need: float, r: float) -> tuple | None:
        xs_l, ys_l = [], []
        near_box = rm.poly.buffer(0.6, join_style=2).bounds
        for a, b in self.arch.wall_lines:
            if max(a[0], b[0]) < near_box[0] or min(a[0], b[0]) > near_box[2] or max(a[1], b[1]) < near_box[1] or min(a[1], b[1]) > near_box[3]:
                continue
            L = math.dist(a, b)
            if L < 1e-3 or LineString([a, b]).distance(rm.poly) > 0.6:
                continue
            nx, ny = -(b[1] - a[1]) / L, (b[0] - a[0]) / L
            steps = max(1, int(L / 0.05))
            t = np.arange(steps + 1) / steps
            qx, qy = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
            for off in (0.04, -0.04):
                xs_l.append(qx + nx * off)
                ys_l.append(qy + ny * off)
        if not xs_l:
            return None
        xs, ys = np.concatenate(xs_l), np.concatenate(ys_l)
        P = shapely.points(xs, ys)
        d_room = shapely.distance(rm.poly, P)
        ok = d_room >= need
        sel = np.nonzero(ok)[0]
        ok[sel] = shapely.distance(self.walk_pts_geom, P[sel]) <= 0.25
        if not self.boards_u.is_empty:
            sel = np.nonzero(ok)[0]
            ok[sel] = ~shapely.covers(self.boards_u, P[sel])
        for dl, dr in self.idx.drains_2d:
            sel = np.nonzero(ok)[0]
            ok[sel] = shapely.distance(dl, P[sel]) >= dr + r + CLR + 0.03
        return xs, ys, P, d_room, ok

    def _feed_search(self, tree: Tree, rm: Any, targets: list[Anchor]) -> Any:
        r = _radius(tree.system)
        spots = self._wall_spots(rm, (BALCONY_ZONE + r + MARGIN) if tree.system in ('cold', 'hot') else 0.03, r)
        if spots is None:
            return
        xs, ys, P, d_room, ok = spots
        ok = ok.copy()
        tgt = Point(sum(t.drop[0] for t in targets) / len(targets), sum(t.drop[1] for t in targets) / len(targets))
        others = [(g, _sep(r, orr)) for g, orr, oas in self.taps if oas != tree.asset]
        for g_used, ru, a_used in self.global_floor_used:
            if a_used != tree.asset:
                sel = np.nonzero(ok)[0]
                if len(sel):
                    ok[sel] = shapely.distance(g_used, P[sel]) >= ru + r + CLR + 0.025
        cost = d_room + shapely.distance(tgt, P)
        taken: list[tuple[float, float]] = []
        for i in np.argsort(cost):
            if not ok[i]:
                continue
            c = (float(xs[i]), float(ys[i]))
            if any(math.dist(c, o) < 0.15 for o in taken):
                continue
            if not self.idx.clear_of_obstacles(c, r, -0.1, self.arch.wall_h):
                continue
            pc = Point(c)
            if any(g.distance(pc) < gap for g, gap in others):                     # behind an outlet of the next room
                continue
            near = self.walk_pts_geom.boundary.interpolate(self.walk_pts_geom.boundary.project(pc)) if not self.walk_pts_geom.covers(pc) else pc
            taken.append((_r4(c[0]), _r4(c[1])))
            yield c, (_r4(near.x), _r4(near.y))

    def leg_clear(self, xy: tuple[float, float], lo: float, hi: float, r: float, asset: str, exit_line: Any = None, exit_z: float = 0.0, pool=None) -> bool:
        for oxy, olo, ohi, orr, oas in (self.legs if pool is None else pool):
            if oas == asset:
                continue
            s_ = _sep(r, orr)
            if math.dist(xy, oxy) < s_ and lo < ohi + s_ and olo < hi + s_:
                return False
            if exit_line is not None and olo - s_ < exit_z < ohi + s_ and exit_line.distance(Point(oxy)) < s_:
                return False
        return True

    def rise_candidates(self, t: Anchor, r: float, zf: float, asset: str) -> list[tuple[float, float]]:
        """Power outlet on a balcony wall: rise in the wall at the outlet or slid along the wall (<= 0.6 m, in-wall
        run at outlet height) until the riser clears drains, water rises and every other circuit's leg."""
        fx, fy = t.facing
        if not (fx or fy):
            return [t.drop]
        tx, ty = fy, -fx
        face_t = self.idx.wall_face((t.p[0], t.p[1]), fx, fy)
        # riser centred >= max(r + cover, 26 mm) behind the wall face (the stub from the screed edge must be
        # longer than the conduit OD, the strict straight-length floor between two bends)
        d_r = max(0.05, -self.idx.depth_behind(face_t, (t.p[0], t.p[1])) + max(r + self.idx.COVER, 0.026)) if face_t else 0.05
        base = (t.p[0] - fx * d_r, t.p[1] - fy * d_r)
        rm_t = self.arch.room_by_name.get(t.room)
        if rm_t is not None and not rm_t.poly.covers(Point(base)):
            e = rm_t.poly.exterior.distance(Point(base))
            if e < 0.026:                                  # the stub from the screed edge must exceed the OD
                base = (base[0] - fx * (0.026 - e), base[1] - fy * (0.026 - e))
        pool = [lg for lg in self.legs if lg[4] != asset and math.dist(lg[0], base) < 0.8]    # candidates stay within 0.6 m
        out = []
        for kk in range(0, 31):
            for sgn in ((1, -1) if kk else (1,)):
                c = (_r4(base[0] + tx * 0.02 * kk * sgn), _r4(base[1] + ty * 0.02 * kk * sgn))
                ex = LineString([(t.p[0], t.p[1]), base, c]) if kk else LineString([(t.p[0], t.p[1]), c])
                if not self.idx.clear_of_obstacles(c, r, zf, t.p[2]):
                    continue
                if not self.leg_clear(c, zf, t.p[2], r, asset, ex, t.p[2], pool):
                    continue
                out.append(c)
        return out

    @staticmethod
    def route2d(area: Any, a: tuple[float, float], b: tuple[float, float]) -> list[tuple[float, float]] | None:
        x0, y0, x1, y1 = area.bounds
        rects, wgeom = build_avoid_rects(area, (x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5), tol=0.004, pad=1.0)
        s = safe_avoid_point(a, rects, wgeom, margin=0.001)
        g = safe_avoid_point(b, rects, wgeom, margin=0.001)
        with AvoidRouter(ideal_nudge_m=0.045, shape_buf_m=0.0, seg_penalty_m=0.45) as rt:
            for rx0, ry0, rx1, ry1 in rects:
                rt.add_rect(rx0, ry0, rx1, ry1)
            rt.add_connector('c', s, g)
            res = rt.solve()
        path = _ensure_ortho(res.get('c') or [], s, g)
        inside = area.buffer(0.001)
        if len(path) < 2 or LineString(path).difference(inside).length > 0.002:
            path = _grid_route(area, s, g, res=0.02, shrink=0.0)
            if not path or LineString(path).difference(inside).length > 0.002:
                return None
        full = clean_ortho_2d([*_ortho_bridge(a, path[0]), *path[1:], *_ortho_bridge(path[-1], b)[1:]])
        if LineString(full).difference(area.buffer(0.003)).length > 0.003:
            return None
        return full


    def plan_floor(self, tr: Tree, room: str, group: list[Anchor], nth: int) -> list[Anchor]:
        """Plan one feed + screed tree for the outlets of `group` it can reach without crossing anything; returns the
        outlets left for another feed (a water run or a drain can split a balcony floor in two)."""
        rm = self.arch.room_by_name.get(room)
        if rm is None:
            return []
        r = _radius(tr.system)
        water = tr.system in ('cold', 'hot')
        near = self.feed_points(tr, rm, group)
        if not near:
            return []

        def feeds():
            """The nearest drops first; when other runs close all of them in, the ones farther round the room."""
            yield from near
            yield from self.feed_points(tr, rm, group, k=64)[len(near):]
        obs = [self.sq(dl, dr + r + CLR + MARGIN) for dl, dr in self.idx.drains_2d]
        obs += [self.sq(g, ru + r + CLR + MARGIN) for g, ru, a in self.floor_used.get(room, []) if a != tr.asset]
        obs += [self.sq(g, ru + r + CLR + MARGIN + 0.004) for g, ru, a in self.global_floor_used if a != tr.asset]
        obs += [self.sq(Point(xy), lr + r + CLR + MARGIN) for xy, lo, hi, lr, a in self.legs if a != tr.asset and lo < 0.05 and rm.poly.distance(Point(xy)) < 0.3]
        obs += [self.sq(p, r + CLR + MARGIN) for _, p in self.arch.column_polys if p.distance(rm.poly) < 0.3]
        blocked = unary_union(obs) if obs else Polygon()
        # the screed is the room floor (pipes hug the wall face); risers / the feed connect through short stubs
        floor_area = rm.poly.buffer(r + 0.002, join_style=2)

        def stub_geom(xy: tuple[float, float]) -> Any:
            if (room, xy) not in self._stubs:
                self._stubs[room, xy] = find_stub(xy)
            return self._stubs[room, xy]

        def find_stub(xy: tuple[float, float]) -> Any:
            edge = rm.poly.exterior.interpolate(rm.poly.exterior.project(Point(xy)))
            g = Point(xy).buffer(0.004, cap_style=3)
            if edge.distance(Point(xy)) > 1e-6:
                g = g.union(LineString([xy, (edge.x, edge.y)]).buffer(0.004, cap_style=3))
            return g

        best = None
        cand_cache: dict[str, list[tuple[float, float]]] = {}
        for fa in feeds():
            host = next((x.name for x in self.arch.rooms if x.has_ceiling and x.poly.distance(Point(fa.drop)) < 0.3), '')
            zf = round(max(self.arch.floor_top.get(room, -0.05), self.arch.floor_top.get(host, -0.05)) + r + CLR + MARGIN, 4)
            feed_stub = stub_geom(fa.drop)
            if feed_stub.intersects(blocked):
                continue
            free = floor_area.union(feed_stub).difference(blocked)
            comp = next((g for g in getattr(free, 'geoms', [free]) if g.distance(Point(fa.drop)) < 1e-6), None)
            if comp is None:
                continue
            rises: dict[str, tuple[float, float]] = {}
            for t in group:
                if t.tid not in cand_cache:
                    cand_cache[t.tid] = [t.drop] if water else self.rise_candidates(t, r, zf, tr.asset)
                for c in cand_cache[t.tid]:
                    st = stub_geom(c)
                    if not st.intersects(blocked) and comp.union(st).distance(Point(c)) < 1e-6 and st.intersects(comp):
                        rises[t.tid] = c
                        break
            if best is None or len(rises) > len(best[3]):
                best = (fa, comp, zf, rises)
            if len(rises) == len(group):
                break
        if best is None:
            return []
        fa, comp, zf, rises = best
        left: list[Anchor] = []
        if rises and len(rises) < len(group):
            left = [t for t in group if t.tid not in rises]
            group = [t for t in group if t.tid in rises]
        if nth:
            fa.tid = f'{fa.tid}#{nth}'

        def edge_of(xy: tuple[float, float]) -> tuple[float, float]:
            if floor_area.covers(Point(xy)):
                return xy
            e = rm.poly.exterior.interpolate(rm.poly.exterior.project(Point(xy)))
            return (_r4(e.x), _r4(e.y))

        def floor_path(a: tuple[float, float], b: tuple[float, float]) -> list[tuple[float, float]] | None:
            ea, eb = edge_of(a), edge_of(b)
            mid = self.route2d(comp, ea, eb) if math.dist(ea, eb) > 1e-4 else [ea]
            if mid is None:
                return None
            full = clean_ortho_2d([*_ortho_bridge(a, ea)[:-1], *mid, *_ortho_bridge(eb, b)[1:]])
            return _dejog(full, unary_union([comp, stub_geom(a), stub_geom(b)]).buffer(0.001))
        for t in group:
            if t.tid in rises:
                t.drop = rises[t.tid]
            else:
                t.conflict = t.conflict or '阳台末端与既有排水/其他地面管线无法在单层找平层内分开（输入条件冲突）'
        ordered = sorted(group, key=lambda t: -math.hypot(t.drop[0] - fa.drop[0], t.drop[1] - fa.drop[1]))
        reach = [t for t in ordered if t.tid in rises]
        stuck = [t for t in ordered if t.tid not in rises]
        first = (reach or stuck)[0]
        trunk = floor_path(fa.drop, first.drop) if first.tid in rises else None
        if trunk is None:
            trunk = clean_ortho_2d(_ortho_bridge(fa.drop, first.drop))
        grown = [trunk]
        branches = []
        for t in [x for x in reach + stuck if x is not first]:
            path = None
            if t.tid in rises:
                for tap in sorted({_nearest_on(t.drop, [g]) for g in grown}, key=lambda q: math.dist(q, t.drop)):
                    path = floor_path(tap, t.drop)
                    if path:
                        break
            if not path:
                tap = _nearest_on(t.drop, grown)
                path = clean_ortho_2d(_ortho_bridge(tap, t.drop))
            grown.append(path)
            branches.append((t, path))
        for g in grown:
            self.floor_used.setdefault(room, []).append((LineString(g) if len(g) >= 2 else Point(g[0]), r, tr.asset))
        if not water:
            for t in group:
                self.legs.append((t.drop, zf, t.p[2], r, tr.asset))
        tr.targets = [t for t in tr.targets if t not in group] + [fa]
        self.floor_runs[fa.tid] = {'tree': tr, 'feed': fa, 'targets': group, 'room': room, 'zf': zf, 'first': first, 'trunk': trunk, 'branches': branches}
        return left

    def plan_all(self, trees: list[Tree]) -> None:
        groups: list[tuple[Tree, str, list[Anchor]]] = []
        for tr in trees:
            by_room: dict[str, list[Anchor]] = {}
            for t in tr.targets:
                if t.mode == 'floor':
                    by_room.setdefault(t.room, []).append(t)
            groups += [(tr, room, g) for room, g in by_room.items()]
        groups.sort(key=lambda g: g[0].system not in ('cold', 'hot'))       # water rises are fixed: route water first
        for tr, room, group in groups:
            pending, nth = list(group), 0
            while pending:
                left = self.plan_floor(tr, room, pending, nth)
                if len(left) >= len(pending):
                    break
                pending, nth = left, nth + 1

    def plan_water_balconies(self, trees: list[Tree], wires: list[Tree] = ()) -> None:
        """Plan only cold/hot open-balcony floor runs (fixed water rises) before whole-house dry-floor electric.

        One screed layer: whichever run is planned first takes the shortest way and may close the others in between itself
        and the wall. So every order is tried and the one without a crossing is kept. The wires of the same balcony take
        part in the trial, so that the water leaves them a way, and are planned for good later."""
        rooms: dict[str, list[tuple[Tree, list[Anchor]]]] = {}
        for tr in [*(t for t in trees if t.system in ('cold', 'hot')), *(t for t in wires if t.system not in ('cold', 'hot'))]:
            by_room: dict[str, list[Anchor]] = {}
            for t in tr.targets:
                if t.mode == 'floor':
                    by_room.setdefault(t.room, []).append(t)
            for room, group in by_room.items():
                rooms.setdefault(room, []).append((tr, group))
        for room, groups in rooms.items():
            water = [g for g in groups if g[0].system in ('cold', 'hot')]
            if not water:
                continue
            guests = [g for g in groups if g[0].system not in ('cold', 'hot')][:2]
            before = self._remember(room, water + guests)
            # a wire beside the taps needs its own way in along the wall; the same circuit's other sockets can come later
            taps = [t.drop for _, group in water for t in group]
            close = [(tr, [t for t in group if min(math.dist(t.drop, q) for q in taps) < 1.2]) for tr, group in guests]
            rest = [(tr, [t for t in group if t not in near]) for (tr, group), (_, near) in zip(guests, close)]
            close, rest = [g for g in close if g[1]], [g for g in rest if g[1]]
            orders = list(permutations(water + guests)) if len(water + guests) <= 4 else [tuple(water)]
            finer = [(*order, *rest) for order in permutations(water + close)] if close and rest and len(water + close) <= 4 else []
            best: tuple[tuple[int, float], dict[str, Any]] | None = None
            reached: dict[tuple, dict[str, Any]] = {(): before}               # orders that begin alike share what is laid by then
            for k, order in enumerate([*orders, *finer]):
                if best and (k == 1 or k == len(orders)) and best[0][0] == 0:   # the usual order, or one of the simple ones, is fine
                    break
                cost = self._plan_in_order(room, order, guests, reached, best and best[0])
                if cost is not None and (best is None or cost < best[0]):
                    best = cost, self._remember(room, water + guests)
            self._restore(room, best[1])
            self._forget(room, guests, before)
        # Mirror balcony water floor runs into global_floor_used so dry-floor power/data never cross them
        for runs in self.floor_used.values():
            for g, r, asset in runs:
                self.global_floor_used.append((g, r, asset))

    def _plan_in_order(self, room: str, order: tuple, guests: list, reached: dict[tuple, dict[str, Any]], limit: tuple[int, float] | None) -> tuple[int, float] | None:
        """Lay the groups one after the other and return the crossings and the length, or None as soon as both can only
        end up worse than `limit`: neither ever goes down when another run is added.
        `guests` are only here to keep a lane free: their runs count 30 mm wider, so that the real ones fit in later."""
        own = {id(tr) for tr, _ in guests}
        self.lane_assets = {tr.asset for tr, _ in guests}
        names = tuple(map(id, order))
        done = next(n for n in range(len(order), -1, -1) if names[:n] in reached)
        self._restore(room, reached[names[:done]])
        cost = self._crossings(room)
        for n, (tr, group) in enumerate(order[done:], done + 1):
            if limit and cost > limit:
                return None
            before = len(self.floor_used.get(room, []))
            pending, nth = list(group), 0
            while pending:
                left = self.plan_floor(tr, room, pending, nth)
                if len(left) >= len(pending):
                    break
                pending, nth = left, nth + 1
            if id(tr) in own:
                rows = self.floor_used.get(room, [])
                rows[before:] = [(g, r + LANE, a) for g, r, a in rows[before:]]
            reached[names[:n]] = self._remember(room, [*order, *guests])
            cost = self._crossings(room)
        return cost

    def _crossings(self, room: str) -> tuple[int, float]:
        """(runs of different circuits closer than allowed + outlets without a way, total length)."""
        rows = self.floor_used.get(room, [])
        bad = sum(1 for i, (g, r, a) in enumerate(rows) for h, q, b in rows[i + 1:] if a != b and g.distance(h) < r + q + CLR - LANE * (a in self.lane_assets) - LANE * (b in self.lane_assets) - 1e-4)
        bad += sum(1 for run in self.floor_runs.values() if run['room'] == room for t in run['targets'] if t.conflict)
        return bad, round(sum(g.length for g, _, _ in rows), 4)

    def _remember(self, room: str, groups: list) -> dict[str, Any]:
        return {'used': list(self.floor_used.get(room, [])), 'runs': dict(self.floor_runs), 'legs': list(self.legs),
                'trees': [(tr, list(tr.targets)) for tr, _ in groups], 'anchors': [(t, t.drop, t.conflict) for _, group in groups for t in group]}

    def _restore(self, room: str, state: dict[str, Any]) -> None:
        self.floor_used[room] = list(state['used'])
        self.floor_runs.clear()
        self.floor_runs.update(state['runs'])
        self.legs[:] = state['legs']
        for tr, targets in state['trees']:
            tr.targets = list(targets)
        for t, drop, conflict in state['anchors']:
            t.drop, t.conflict = drop, conflict

    def _forget(self, room: str, guests: list, before: dict[str, Any]) -> None:
        """Take the trial runs of these trees out again."""
        assets, own = {tr.asset for tr, _ in guests}, {id(tr) for tr, _ in guests}
        kept = before['used']
        self.floor_used[room] = kept + [u for u in self.floor_used.get(room, [])[len(kept):] if u[2] not in assets]
        for key in [k for k, run in self.floor_runs.items() if id(run['tree']) in own and k not in before['runs']]:
            del self.floor_runs[key]
        self.legs[:] = before['legs'] + [leg for leg in self.legs[len(before['legs']):] if leg[4] not in assets]
        for tr, targets in before['trees']:
            if id(tr) in own:
                tr.targets = list(targets)
        mine = {id(t) for _, group in guests for t in group}
        for t, drop, conflict in before['anchors']:
            if id(t) in mine:
                t.drop, t.conflict = drop, conflict

    def _dry_rise_candidates(self, t: Anchor, r: float, zf: float, asset: str) -> list[tuple[float, float]]:
        """In-wall riser candidates for a dry-floor outlet (clamped within real wall thickness, >= 26 mm stub)."""
        fx, fy = t.facing
        if not (fx or fy):
            return [t.drop]
        tx, ty = fy, -fx
        face_t = self.idx.wall_face((t.p[0], t.p[1]), fx, fy)
        min_d = max(r + self.idx.COVER, 0.026)
        if face_t:
            d_r = max(0.04, -self.idx.depth_behind(face_t, (t.p[0], t.p[1])) + min_d)
            w_thk = self.idx.wall_thickness(face_t)
            max_d = max(min_d, w_thk - r - self.idx.COVER)
            d_r = min(d_r, max_d)
        else:
            d_r = 0.045
        base = (t.p[0] - fx * d_r, t.p[1] - fy * d_r)
        rm_t = self.arch.room_by_name.get(t.room)
        if rm_t is not None and not rm_t.poly.covers(Point(base)):
            e = rm_t.poly.exterior.distance(Point(base))
            if e < 0.026:
                base = (base[0] - fx * (0.026 - e), base[1] - fy * (0.026 - e))
        pool = [lg for lg in self.legs if lg[4] != asset and math.dist(lg[0], base) < 0.85]
        out: list[tuple[float, float]] = []
        for kk in range(0, 31):
            for sgn in ((1, -1) if kk else (1,)):
                c = (_r4(base[0] + tx * 0.02 * kk * sgn), _r4(base[1] + ty * 0.02 * kk * sgn))
                ex = LineString([(t.p[0], t.p[1]), base, c]) if kk else LineString([(t.p[0], t.p[1]), c])
                if not t.conflict and not self.idx.clear_of_obstacles(c, r, zf, t.p[2], exit_from=(t.p[0], t.p[1]), exit_z=t.p[2]):
                    continue
                if not self.leg_clear(c, zf, t.p[2], r, asset, ex, t.p[2], pool):
                    continue
                out.append(c)
        return out

    def _entry_into_free(self, xy: tuple[float, float], facing: tuple[float, float], free: Any, max_dist: float = 0.40) -> tuple[tuple[float, float], Any] | None:
        """Find a short orthogonal entry stub (>= 40 mm when facing is set) from wall riser `xy` into walkable `free`."""
        p = Point(xy)
        fx, fy = facing
        if fx or fy:
            for d in (0.04, 0.06, 0.08, 0.10, 0.12, 0.15, 0.18, 0.22, 0.28, 0.34):
                cand = (_r4(xy[0] + fx * d), _r4(xy[1] + fy * d))
                if free.covers(Point(cand)):
                    st = LineString([xy, cand]).buffer(0.004, cap_style=3)
                    return (cand, st)
        if free.covers(p):
            return (xy, p.buffer(0.004, cap_style=3))
        if free.distance(p) > max_dist:
            return None
        near = shapely.ops.nearest_points(free, p)[0]
        ep = (_r4(near.x), _r4(near.y))
        bridge = _ortho_bridge(xy, ep, 'y' if abs(fy) > abs(fx) else 'x')
        st = (LineString(bridge) if len(bridge) >= 2 else Point(xy)).buffer(0.004, cap_style=3)
        return (ep, st)

    def _plan_dry_batch(
        self,
        active: list[tuple[Tree, tuple[float, float], tuple[float, float], Any, dict[str, tuple[tuple[float, float], tuple[float, float], Any]]]],
        comp: Any,
        base_free: Any,
        rects: list[tuple[float, float, float, float]],
        wgeom: Any,
    ) -> dict[str, tuple[Anchor, list[tuple[float, float]], list[tuple[Anchor, list[tuple[float, float]]]]]]:
        """Route a batch of dry-floor trees together in ONE libavoid pass (46 mm parallel bus ribbon)."""
        safe_s: dict[str, tuple[float, float]] = {}
        safe_t: dict[tuple[str, str], tuple[float, float]] = {}
        for tr, sxy, src_ep, _sst, rises in active:
            sp = safe_avoid_point(src_ep, rects, wgeom, margin=0.002)
            # Keep safe_s at least 26 mm from sxy along facing so the exit stub never hits the 20 mm OD bend floor
            fx, fy = tr.root.facing
            if (fx or fy) and math.dist(sp, sxy) < 0.026:
                for dd in (0.045, 0.065, 0.09):
                    c_sp = (_r4(sxy[0] + fx * dd), _r4(sxy[1] + fy * dd))
                    if comp.covers(Point(c_sp)):
                        sp = safe_avoid_point(c_sp, rects, wgeom, margin=0.002)
                        break
            safe_s[tr.key] = sp
            for tid, (_c, ept, _stt) in rises.items():
                safe_t[(tr.key, tid)] = safe_avoid_point(ept, rects, wgeom, margin=0.002)

        # Pass 1: all trunks together so parallel corridors & doorways nudge cleanly at BUS_PITCH
        first_of: dict[str, Anchor] = {}
        with AvoidRouter(ideal_nudge_m=BUS_PITCH, shape_buf_m=0.015, seg_penalty_m=0.45) as rt:
            for rx0, ry0, rx1, ry1 in rects:
                rt.add_rect(rx0, ry0, rx1, ry1)
            for tr, sxy, _src_ep, _sst, rises in active:
                first = max(tr.targets, key=lambda t: math.hypot(rises[t.tid][0][0] - sxy[0], rises[t.tid][0][1] - sxy[1]))
                first_of[tr.key] = first
                rt.add_connector(f'{tr.key}|{first.tid}', safe_s[tr.key], safe_t[(tr.key, first.tid)])
            res1 = rt.solve()

        trunk_raw: dict[str, list[tuple[float, float]]] = {}
        branch_jobs: list[tuple[Tree, Anchor, tuple[float, float]]] = []
        for tr, _sxy, _src_ep, _sst, rises in active:
            first = first_of[tr.key]
            p0 = _ensure_ortho(res1.get(f'{tr.key}|{first.tid}') or [], safe_s[tr.key], safe_t[(tr.key, first.tid)])
            trunk_raw[tr.key] = p0
            grow = [p0]
            rem = [t for t in tr.targets if t is not first]
            while rem:
                best_i, best_d, best_tap = 0, 1e18, grow[0][0]
                for i, t in enumerate(rem):
                    st = safe_t[(tr.key, t.tid)]
                    tp = _nearest_on(st, grow)
                    d = (st[0] - tp[0]) ** 2 + (st[1] - tp[1]) ** 2
                    if d < best_d:
                        best_i, best_d, best_tap = i, d, tp
                t = rem.pop(best_i)
                branch_jobs.append((tr, t, best_tap))
                grow.append(_ensure_ortho([], best_tap, safe_t[(tr.key, t.tid)]))

        # Pass 2: all trunks + all branches together in ONE libavoid batch
        res2 = res1
        if branch_jobs:
            with AvoidRouter(ideal_nudge_m=BUS_PITCH, shape_buf_m=0.015, seg_penalty_m=0.45) as rt:
                for rx0, ry0, rx1, ry1 in rects:
                    rt.add_rect(rx0, ry0, rx1, ry1)
                for tr, *_ in active:
                    first = first_of[tr.key]
                    rt.add_connector(f'{tr.key}|{first.tid}', safe_s[tr.key], safe_t[(tr.key, first.tid)])
                for tr, t, tap in branch_jobs:
                    rt.add_connector(f'{tr.key}|{t.tid}', safe_avoid_point(tap, rects, wgeom, margin=0.002), safe_t[(tr.key, t.tid)])
                res2 = rt.solve()

        comp_buf = comp.buffer(0.003)

        def fix_mid(raw: list[tuple[float, float]] | None, a: tuple[float, float], b: tuple[float, float]) -> list[tuple[float, float]] | None:
            if math.dist(a, b) < 1e-4:
                return [a]
            mid = _ensure_ortho(raw or [], a, b)
            if len(mid) < 2 or LineString(mid).difference(comp_buf).length > 0.003:
                mid = self._grid_memo(comp, a, b)
                if not mid:
                    return None
                if len(mid) >= 2 and LineString(mid).difference(comp_buf).length > 0.004:
                    return None
            return mid

        # Assemble final stubs + dejog + exact taps per tree
        results: dict[str, tuple[Anchor, list[tuple[float, float]], list[tuple[Anchor, list[tuple[float, float]]]]]] = {}
        by_tree_jobs: dict[str, list[tuple[Anchor, tuple[float, float]]]] = {}
        for tr, t, tap in branch_jobs:
            by_tree_jobs.setdefault(tr.key, []).append((t, tap))

        for tr, sxy, src_ep, src_stub, rises in active:
            first = first_of[tr.key]
            c0, ep0, st0 = rises[first.tid]
            mid0 = fix_mid(res2.get(f'{tr.key}|{first.tid}'), safe_s[tr.key], safe_t[(tr.key, first.tid)])
            if mid0 is None:
                continue
            # Guard against tiny (< 25 mm) jogs/ends on floor paths that trigger bend-floor audit (20 mm OD)
            def clean_short_ends(pts: list[tuple[float, float]], allow_g: Any) -> list[tuple[float, float]]:
                pts = clean_ortho_2d(pts)
                for _ in range(4):
                    changed = False
                    if len(pts) >= 4 and math.dist(pts[0], pts[1]) < 0.025:
                        q = (pts[0][0], pts[2][1]) if abs(pts[0][0] - pts[1][0]) < 1e-5 else (pts[2][0], pts[0][1])
                        cand = clean_ortho_2d([pts[0], q, *pts[2:]])
                        if len(cand) >= 2 and LineString(cand).difference(allow_g).length <= 0.005:
                            pts, changed = cand, True
                    if len(pts) >= 4 and math.dist(pts[-2], pts[-1]) < 0.025:
                        q = (pts[-1][0], pts[-3][1]) if abs(pts[-1][0] - pts[-2][0]) < 1e-5 else (pts[-3][0], pts[-1][1])
                        cand = clean_ortho_2d([*pts[:-2], q, pts[-1]])
                        if len(cand) >= 2 and LineString(cand).difference(allow_g).length <= 0.005:
                            pts, changed = cand, True
                    # Eliminate short interior jogs (< 25 mm) by snapping the shift onto the neighbor segment
                    for idx_s in range(1, len(pts) - 2):
                        if math.dist(pts[idx_s], pts[idx_s + 1]) < 0.025:
                            p_prev, p_a, p_b, p_next = pts[idx_s - 1], pts[idx_s], pts[idx_s + 1], pts[idx_s + 2]
                            if abs(p_prev[0] - p_a[0]) < 1e-5 and abs(p_b[0] - p_next[0]) < 1e-5:
                                cand = clean_ortho_2d([*pts[:idx_s], (p_prev[0], p_next[1]), *pts[idx_s + 2:]])
                            elif abs(p_prev[1] - p_a[1]) < 1e-5 and abs(p_b[1] - p_next[1]) < 1e-5:
                                cand = clean_ortho_2d([*pts[:idx_s], (p_next[0], p_prev[1]), *pts[idx_s + 2:]])
                            else:
                                cand = None
                            if cand and len(cand) >= 2 and LineString(cand).difference(allow_g).length <= 0.006:
                                pts, changed = cand, True
                                break
                    if not changed:
                        break
                return pts

            def stub_to(xy: tuple[float, float], facing: tuple[float, float], end: tuple[float, float]) -> list[tuple[float, float]]:
                first_ax = 'y' if abs(facing[1]) > abs(facing[0]) else 'x'
                return _ortho_bridge(xy, end, first_ax)

            st_s = stub_to(sxy, tr.root.facing, mid0[0])
            st_e = stub_to(c0, first.facing, mid0[-1])
            g_s = (LineString(st_s) if len(st_s) >= 2 else Point(sxy)).buffer(0.005)
            g_e = (LineString(st_e) if len(st_e) >= 2 else Point(c0)).buffer(0.005)
            allow0 = unary_union([comp, src_stub, st0, g_s, g_e]).buffer(0.003)
            trunk = clean_ortho_2d([*st_s[:-1], *mid0, *list(reversed(st_e))[1:]])
            trunk = _pin_ends(clean_short_ends(_dejog(trunk, allow0, start_tee=False), allow0), sxy, c0)
            if len(trunk) < 2 or LineString(trunk).difference(allow0).length > 0.005:
                continue
            trunk = _slant_short_jogs(trunk, conduit_od(tr) / 1000.0, (), allow0)
            grown = [trunk]
            branches: list[tuple[Anchor, list[tuple[float, float]]]] = []
            ok = True
            for t, tap0 in by_tree_jobs.get(tr.key, []):
                ct, ept, stt = rises[t.tid]
                mid = fix_mid(res2.get(f'{tr.key}|{t.tid}'), safe_avoid_point(tap0, rects, wgeom, margin=0.002), safe_t[(tr.key, t.tid)])
                if mid is None:
                    ok = False
                    break
                tap = _snap_corner(_nearest_on(mid[0], grown), grown)
                end_st = stub_to(ct, t.facing, mid[-1])
                g_be = (LineString(end_st) if len(end_st) >= 2 else Point(ct)).buffer(0.005)
                allow_b = unary_union([comp, stt, Point(tap).buffer(0.01, cap_style=3), g_be]).buffer(0.003)
                path = clean_ortho_2d([*_ortho_bridge(tap, mid[0])[:-1], *mid, *list(reversed(end_st))[1:]])
                path = _pin_ends(clean_short_ends(_dejog(path, allow_b, start_tee=True), allow_b), tap, ct)
                # If a 3-point branch has a <25mm stub right off `tap`, slide `tap` onto the straight extension if still on `grown`
                if len(path) == 3 and math.dist(path[0], path[1]) < 0.025:
                    cand_tap = (path[1][0], path[0][1]) if abs(path[1][0] - path[2][0]) < 1e-5 else (path[0][0], path[1][1])
                    if any(LineString(g).distance(Point(cand_tap)) < 0.001 for g in grown):
                        if LineString([cand_tap, path[2]]).difference(allow_b).length <= 0.005:
                            path = [cand_tap, path[2]]
                if len(path) < 2 or LineString(path).difference(allow_b).length > 0.005:
                    ok = False
                    break
                path = _slant_short_jogs(path, conduit_od(tr) / 1000.0, (), allow_b)
                grown.append(path)
                branches.append((t, path))
            if ok:
                results[tr.key] = (first, trunk, branches)
        return results

    def plan_dry_floor_circuits(
        self,
        trees: list[Tree],
        econ_plan: Any,
    ) -> tuple[set[str], set[str]]:
        """Plan whole-house dry-floor power circuits & data star links in 50 mm single-layer screed.

        Routes all dry-floor candidates together in ONE fast parallel `AvoidRouter` batch (46 mm ribbon),
        then enforces strict 2D planar non-crossing between distinct assets (re-routing or falling back any
        crossing lower-priority circuit cleanly).
        Returns `(routed_tree_keys, fallback_tree_keys)`.
        """
        routed_keys: set[str] = set()
        fallback_keys: set[str] = set()
        dry_walk = econ_plan.dry_floor_walkable
        if dry_walk is None or dry_walk.is_empty:
            return routed_keys, fallback_keys

        dry_rooms = [rm for rm in self.arch.rooms if not rm.is_bath and not rm.is_kitchen]
        max_struct_top = max((self.arch.floor_top.get(rm.name, -0.05) for rm in dry_rooms), default=-0.05)
        r = _radius('power')
        zf = round(max_struct_top + r + CLR + MARGIN, 4)

        cand_trees = [
            tr for tr in trees
            if (tr.system == 'power' and tr.asset in econ_plan.floor_power_circuits)
            or (tr.system == 'data' and tr.targets and tr.targets[0].tid in econ_plan.floor_data_ids)
            or (tr.system == 'lighting' and tr.key in econ_plan.floor_lighting)
        ]
        if not cand_trees:
            return routed_keys, fallback_keys
        if zf > -r - CLR - 0.002:
            return routed_keys, {tr.key for tr in cand_trees}

        base_obs, base_blk_in, base_free = self._dry_floor_base(trees, cand_trees, dry_walk, r)
        if base_free.is_empty:
            return routed_keys, {tr.key for tr in cand_trees}

        valid_entries = self._dry_floor_entries(trees, cand_trees, r, zf, base_blk_in, base_free, fallback_keys)

        if not valid_entries:
            return routed_keys, fallback_keys
        valid_entries = self._lane_entries(valid_entries, base_free, base_blk_in)

        # Priority rank: higher-saving power circuits first, then data links
        prio_idx = {a: i for i, a in enumerate(econ_plan.floor_priority)}
        valid_entries.sort(key=lambda e: (prio_idx.get(e[0].asset, 99), e[0].key))

        # Build AvoidRouter rectangles ONCE for the main dry-floor connected component
        comp0 = valid_entries[0][5]
        x0, y0, x1, y1 = comp0.bounds
        rects, wgeom = build_avoid_rects(comp0, (x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5), tol=0.02, pad=1.0)
        active = [e[:5] for e in valid_entries if e[5].equals(comp0)]
        for e in valid_entries:
            if not e[5].equals(comp0):
                fallback_keys.add(e[0].key)

        active, final_res = self._dry_floor_resolve(
            active, comp0, base_free, rects, wgeom, base_obs, dry_walk, prio_idx, r, fallback_keys)
        self._dry_floor_commit(active, final_res, zf, r, routed_keys, fallback_keys)

        return routed_keys, fallback_keys

    def _dry_floor_base(self, trees: list[Tree], cand_trees: list[Tree], dry_walk: Any, r: float) -> tuple[list[Any], Any, Any]:
        """Fixed floor obstacles of the dry-floor batch and the free screed area left around them."""
        # Fixed floor obstacles (drains + balcony water runs + water legs + non-econ floor-mode outlets like EL-FR)
        cand_key_set = {tr.key for tr in cand_trees}
        base_obs = [self.sq(dl, dr + r + CLR + MARGIN) for dl, dr in self.idx.drains_2d]
        base_obs += [self.sq(g, ru + r + CLR + MARGIN) for g, ru, _a in self.global_floor_used]
        base_obs += [self.sq(Point(xy), lr + r + CLR + MARGIN) for xy, lo, _hi, lr, _a in self.legs if lo < 0.05]
        for tr_other in trees:
            if tr_other.key in cand_key_set:
                continue
            r_o = _radius(tr_other.system)
            for a_o in tr_other.targets:
                if a_o.mode == 'floor':
                    base_obs.append(self.sq(Point(a_o.drop), r_o + r + CLR + MARGIN + 0.02))
                    base_obs.append(self.sq(Point((a_o.p[0], a_o.p[1])), r_o + r + CLR + MARGIN + 0.02))
        base_blk = unary_union(base_obs) if base_obs else Polygon()
        base_blk_in = base_blk.buffer(-0.002, join_style=2) if not base_blk.is_empty else Polygon()
        base_free = dry_walk.difference(base_blk) if not base_blk.is_empty else dry_walk
        return base_obs, base_blk_in, base_free

    def _dry_floor_entries(
        self,
        trees: list[Tree],
        cand_trees: list[Tree],
        r: float,
        zf: float,
        base_blk_in: Any,
        base_free: Any,
        fallback_keys: set[str],
    ) -> list[tuple[Tree, tuple[float, float], tuple[float, float], Any, dict[str, tuple[tuple[float, float], tuple[float, float], Any]], Any]]:
        """Validate each candidate tree's bottom knockout drop and outlet risers; unplaceable trees fall back."""
        # Collect all other-asset wall outlets (including floor candidates) so bottom drops never plunge through a lower outlet
        all_outlet_pts: list[tuple[tuple[float, float], float, str]] = []
        for tr_all in trees:
            for a_t in tr_all.targets:
                fx_t, fy_t = a_t.facing
                emb = (_r4(a_t.p[0] - fx_t * 0.045), _r4(a_t.p[1] - fy_t * 0.045)) if (fx_t or fy_t) else (a_t.p[0], a_t.p[1])
                all_outlet_pts.append(((a_t.p[0], a_t.p[1]), float(a_t.p[2]), tr_all.asset))
                all_outlet_pts.append((emb, float(a_t.p[2]), tr_all.asset))

        def src_drop_clear(xy: tuple[float, float], z_bot: float, asset: str, extra_legs: list | None = None) -> bool:
            if not self.idx.clear_of_obstacles(xy, r, zf, z_bot - 0.02):
                return False
            pool = self.legs if extra_legs is None else (self.legs + extra_legs)
            if not self.leg_clear(xy, zf, z_bot, r, asset, pool=pool):
                return False
            for oxy, oz, oas in all_outlet_pts:
                if oas != asset and oz < z_bot + 0.05 and math.dist(xy, oxy) < _sep(r, r) + 0.015:
                    return False
            return True

        # Validate source bottom knockouts & all outlet risers per candidate tree
        valid_entries: list[tuple[Tree, tuple[float, float], tuple[float, float], Any, dict[str, tuple[tuple[float, float], tuple[float, float], Any]], Any]] = []
        picked_src_legs: list[tuple[tuple[float, float], float, float, float, str]] = []
        picked_knock: list[tuple[tuple[float, float], tuple[float, float]]] = []     # (knockout, drop) in plan

        def slide_ok(knock: tuple[float, float], drop: tuple[float, float]) -> bool:
            # a drop slid along the wall below the box must not pass under a knockout whose circuit drops straight
            # down (no level clears that leg), nor may a straight drop start above an earlier slide; two slides
            # passing each other are separated by level later (router._slid_levels)
            moved = math.dist(knock, drop) > 1e-4
            for k2, d2 in picked_knock:
                moved2 = math.dist(k2, d2) > 1e-4
                if moved and not moved2 and LineString([knock, drop]).distance(Point(k2)) < 0.03:
                    return False
                if not moved and moved2 and LineString([k2, d2]).distance(Point(knock)) < 0.03:
                    return False
                # two slides keep their left-right order: one that starts outside and ends outside the other crosses it at any level
                if moved and moved2 and LineString([knock, drop]).distance(LineString([k2, d2])) < 0.03:
                    along = (0 if abs(drop[0] - knock[0]) >= abs(drop[1] - knock[1]) else 1)
                    if (knock[along] - k2[along]) * (drop[along] - d2[along]) <= 0:
                        return False
            return True

        for tr in cand_trees:
            sxy0 = (_r4(tr.root.p[0]), _r4(tr.root.p[1]))
            z_bot = float(tr.root.p[2])
            sxy = None
            if src_drop_clear(sxy0, z_bot, tr.asset, picked_src_legs) and slide_ok(sxy0, sxy0):
                sxy = sxy0
            else:
                fx, fy = tr.root.facing
                tx, ty = (fy, -fx) if (fx or fy) else (1.0, 0.0)
                for kk in range(2, 14):
                    for sgn in (1, -1):
                        cand = (_r4(sxy0[0] + tx * 0.025 * kk * sgn), _r4(sxy0[1] + ty * 0.025 * kk * sgn))
                        if src_drop_clear(cand, z_bot, tr.asset, picked_src_legs) and slide_ok(sxy0, cand) \
                                and self.leg_clear(cand, zf, z_bot, r, tr.asset, LineString([sxy0, cand]), z_bot - 0.03):
                            sxy = cand
                            break
                    if sxy is not None:
                        break
            if sxy is None:
                fallback_keys.add(tr.key)
                continue
            ent_src = self._entry_into_free(sxy, tr.root.facing, base_free)
            if ent_src is None or (not base_blk_in.is_empty and LineString([sxy, ent_src[0]]).intersects(base_blk_in)):
                fallback_keys.add(tr.key)
                continue
            src_ep, src_stub = ent_src
            comp = next((g for g in getattr(base_free, 'geoms', [base_free]) if g.geom_type == 'Polygon' and g.distance(Point(src_ep)) < 1e-4), None)
            if comp is None:
                fallback_keys.add(tr.key)
                continue
            rises: dict[str, tuple[tuple[float, float], tuple[float, float], Any]] = {}
            ok = True
            rfx, rfy = tr.root.facing
            rtx, rty = (rfy, -rfx) if (rfx or rfy) else (1.0, 0.0)
            # Track risers already picked by earlier valid_entries of OTHER assets so wall exits never collide
            prev_legs = list(self.legs)
            for prev_tr, prev_sxy, _, _, prev_rises, _ in valid_entries:
                if prev_tr.asset == tr.asset:
                    continue
                prev_legs.append((prev_sxy, zf, float(prev_tr.root.p[2]), r, prev_tr.asset))
                for pt_ in prev_tr.targets:
                    prev_legs.append((prev_rises[pt_.tid][0], zf, float(pt_.p[2]), r, prev_tr.asset))
            for t in tr.targets:
                chosen = None
                cands = self._dry_rise_candidates(t, r, zf, tr.asset)
                # Pass 1: skip 1..25 mm wall-TANGENT offset from panel bottom drop `sxy` (eliminates 18 mm jog right at DB-01!)
                for allow_near in (False, True):
                    for c in cands:
                        if not base_blk_in.is_empty and Point(c).intersects(base_blk_in):
                            continue
                        ex_t = LineString([(t.p[0], t.p[1]), c]) if math.dist((t.p[0], t.p[1]), c) > 1e-4 else None
                        if not self.leg_clear(c, zf, float(t.p[2]), r, tr.asset, ex_t, float(t.p[2]), prev_legs):
                            continue
                        if any(oas != tr.asset and oz < float(t.p[2]) + 0.05 and math.dist(c, oxy) < _sep(r, r) + 0.015
                               for oxy, oz, oas in all_outlet_pts):
                            continue              # a riser never climbs through another circuit's lower box
                        if not allow_near and math.dist(c, sxy) < 0.6:
                            dt = abs((c[0] - sxy[0]) * rtx + (c[1] - sxy[1]) * rty)
                            if (0.001 < dt < 0.026) or (0.001 < math.dist(c, sxy) < 0.028):
                                continue
                        ent = self._entry_into_free(c, t.facing, comp)
                        if ent is not None and (base_blk_in.is_empty or not LineString([c, ent[0]]).intersects(base_blk_in)):
                            chosen = (c, ent[0], ent[1])
                            break
                    if chosen is not None:
                        break
                if chosen is None:
                    ok = False
                    break
                rises[t.tid] = chosen
            if not ok:
                fallback_keys.add(tr.key)
                continue
            valid_entries.append((tr, sxy, src_ep, src_stub, rises, comp))
            picked_src_legs.append((sxy, zf, z_bot, r, tr.asset))
            picked_knock.append((sxy0, sxy))
        return valid_entries

    @staticmethod
    def _lane_entries(entries: list[tuple], base_free: Any, base_blk_in: Any) -> list[tuple]:
        """floor_first: approach lanes in front of a knockout row (the floor twin of DropPlanner.assign_lanes). All
        circuits leaving one wall would otherwise enter the screed 40 mm from the wall and run along it on ONE line,
        which libavoid cannot separate (fixed end points).

        A circuit heading -t along the wall must run deeper than every stub to its -t side, one heading +t deeper than
        every stub to its +t side; two circuits that must swap sides (a -t one right of a +t one) cross once and get
        no mutual constraint. Lane = longest chain of 'deeper than' constraints; depth = entry depth + 46 mm x lane."""
        out = list(entries)
        groups: list[list[int]] = []
        for i, (tr, sxy, *_rest) in enumerate(entries):
            f = tr.root.facing
            if not (f[0] or f[1]):
                continue
            for g in groups:
                tj, sj = entries[g[0]][0], entries[g[0]][1]
                fj = tj.root.facing
                dx, dy = sxy[0] - sj[0], sxy[1] - sj[1]
                if f[0] * fj[0] + f[1] * fj[1] >= 0.99 and abs(dx * f[0] + dy * f[1]) < 0.25 and abs(dx * f[1] - dy * f[0]) < 1.5:
                    g.append(i)
                    break
            else:
                groups.append([i])
        for g in groups:
            if len(g) < 2:
                continue
            f = entries[g[0]][0].root.facing
            t = (f[1], -f[0])
            pos = {i: entries[i][1][0] * t[0] + entries[i][1][1] * t[1] for i in g}
            head = {}
            for i in g:
                tr, sxy = entries[i][0], entries[i][1]
                far = max(tr.targets, key=lambda a: math.hypot(a.p[0] - sxy[0], a.p[1] - sxy[1]))
                head[i] = 1 if (far.p[0] - sxy[0]) * t[0] + (far.p[1] - sxy[1]) * t[1] >= 0 else -1
            deeper = {(i, j) for i in g for j in g if i != j and (
                (head[i] < 0 and pos[j] < pos[i]) or (head[i] > 0 and pos[j] > pos[i]))}
            deeper = {(i, j) for i, j in deeper if (j, i) not in deeper}           # swapping pair: one crossing
            lane = {i: 0 for i in g}
            for _ in range(len(g)):
                changed = False
                for i, j in deeper:
                    if lane[i] < lane[j] + 1:
                        lane[i], changed = lane[j] + 1, True
                if not changed:
                    break
            base = max(math.dist(entries[i][1], entries[i][2]) for i in g)
            for i in g:
                tr, sxy, _ep, _st, rises, comp = out[i]
                d = base + BUS_PITCH * lane[i]
                cand = (_r4(sxy[0] + f[0] * d), _r4(sxy[1] + f[1] * d))
                stub = LineString([sxy, cand])
                if base_free.covers(Point(cand)) and comp.covers(Point(cand)) and (base_blk_in.is_empty or not stub.intersects(base_blk_in)):
                    out[i] = (tr, sxy, cand, stub.buffer(0.004, cap_style=3), rises, comp)
        return out

    @staticmethod
    def _xo_guards(
        sxy: tuple[float, float], rises: dict[str, Any], branches: list[tuple[Anchor, list[tuple[float, float]]]],
    ) -> tuple[list[tuple[float, float]], list[tuple[float, float]]]:
        """(branch tees, vertical legs) of one circuit in plan, for the crossover planner."""
        return [p[0] for _, p in branches if p], [sxy] + [c for c, _, _ in rises.values()]

    def _xo_runs(
        self,
        active: list[tuple[Tree, tuple[float, float], tuple[float, float], Any, dict[str, tuple[tuple[float, float], tuple[float, float], Any]]]],
        batch: dict[str, tuple[Anchor, list[tuple[float, float]], list[tuple[Anchor, list[tuple[float, float]]]]]],
    ) -> tuple[list[FloorRun], dict[str, list[tuple[float, float]]], dict[str, list[tuple[float, float]]]]:
        """Floor runs (trunk = line 0, branches = 1..n), branch tees and vertical legs of every routed tree, in
        priority order."""
        runs: list[FloorRun] = []
        tees: dict[str, list[tuple[float, float]]] = {}
        risers: dict[str, list[tuple[float, float]]] = {}
        for tr, sxy, _ep, _st, rises in active:
            if tr.key not in batch:
                continue
            _first, trunk, branches = batch[tr.key]
            od = conduit_od(tr)
            runs.append(FloorRun(tr.key, 0, list(trunk), od, tr.asset))
            runs.extend(FloorRun(tr.key, i, list(p), od, tr.asset) for i, (_, p) in enumerate(branches, start=1))
            tees[tr.key], risers[tr.key] = self._xo_guards(sxy, rises, branches)
        return runs, tees, risers

    def _dry_floor_resolve(
        self,
        active: list[tuple[Tree, tuple[float, float], tuple[float, float], Any, dict[str, tuple[tuple[float, float], tuple[float, float], Any]]]],
        comp0: Any,
        base_free: Any,
        rects: list[tuple[float, float, float, float]],
        wgeom: Any,
        base_obs: list[Any],
        dry_walk: Any,
        prio_idx: dict[str, int],
        r: float,
        fallback_keys: set[str],
    ) -> tuple[list, dict[str, tuple[Anchor, list[tuple[float, float]], list[tuple[Anchor, list[tuple[float, float]]]]]]]:
        """floor_first: route the batch ONCE; two circuits may cross where `plan_crossovers` accepts an orthogonal Φ16
        crossover. For every remaining conflict (Φ20 involved, crossing at a bend / tee / riser, runs too close) the
        lower-priority circuit is re-routed around the higher-priority ones and kept if that clears all its conflicts,
        otherwise it goes to the ceiling. Neither step creates a conflict, so the number of bad pairs only falls."""
        final_res: dict[str, tuple[Anchor, list[tuple[float, float]], list[tuple[Anchor, list[tuple[float, float]]]]]] = {}
        batch = self._plan_dry_batch(active, comp0, base_free, rects, wgeom)
        for e in active:
            if e[0].key not in batch:
                fallback_keys.add(e[0].key)
        active = [e for e in active if e[0].key in batch]
        while active:
            xo = plan_crossovers(*self._xo_runs(active, batch), XO_CLEAR)
            if not xo.bad:
                final_res = batch
                break
            victim = next(e for e in active if e[0].key == xo.bad[0][1])
            rerouted = self._xo_reroute(victim, active, batch, base_obs, dry_walk, prio_idx, r)
            if rerouted is not None:
                batch = {**batch, victim[0].key: rerouted}
                continue
            fallback_keys.add(victim[0].key)
            active = [e for e in active if e[0].key != victim[0].key]
            batch = {k: v for k, v in batch.items() if k != victim[0].key}
        return active, final_res

    def _xo_reroute(
        self,
        victim: tuple,
        active: list,
        batch: dict[str, tuple[Anchor, list[tuple[float, float]], list[tuple[Anchor, list[tuple[float, float]]]]]],
        base_obs: list[Any],
        dry_walk: Any,
        prio_idx: dict[str, int],
        r: float,
    ) -> tuple[Anchor, list[tuple[float, float]], list[tuple[Anchor, list[tuple[float, float]]]]] | None:
        """Route one circuit alone around every circuit of equal or higher priority; None unless the new route has no
        conflict left with any circuit of the batch."""
        v_tr, v_sxy, v_ep, _v_st, v_rises = victim
        # the stubs from the victim's risers into the screed are fixed: a re-route cannot move them
        fixed = unary_union([LineString([v_sxy, v_ep]) if math.dist(v_sxy, v_ep) > 1e-6 else Point(v_sxy)]
                            + [LineString([c, e]) if math.dist(c, e) > 1e-6 else Point(c) for c, e, _ in v_rises.values()])
        higher_obs = list(base_obs)
        for tr_h, sxy_h, _, _, rises_h in active:
            if tr_h.key != v_tr.key and prio_idx.get(tr_h.asset, 99) <= prio_idx.get(v_tr.asset, 99):
                _f, trk_h, brs_h = batch[tr_h.key]
                g_h = unary_union([LineString(trk_h)] + [LineString(p) for _, p in brs_h] + [Point(sxy_h)] + [Point(c) for c, _, _ in rises_h.values()])
                if g_h.distance(fixed) < (conduit_od(tr_h) + conduit_od(v_tr)) / 2000.0 + XO_CLEAR:
                    return None
                higher_obs.append(self.sq(g_h, r + r + CLR + MARGIN))
        h_blk = unary_union(higher_obs) if higher_obs else Polygon()
        h_free = dry_walk.difference(h_blk) if not h_blk.is_empty else dry_walk
        h_comp = next((g for g in getattr(h_free, 'geoms', [h_free]) if g.geom_type == 'Polygon' and g.distance(Point(v_ep)) < 0.05), None)
        if h_comp is None:
            return None
        hx0, hy0, hx1, hy1 = h_comp.bounds
        h_rects, h_wgeom = build_avoid_rects(h_comp, (hx0 - 0.5, hy0 - 0.5, hx1 + 0.5, hy1 + 0.5), tol=0.02, pad=1.0)
        self._grid_whole = False
        try:
            sub = self._plan_dry_batch([victim], h_comp, h_free, h_rects, h_wgeom)
        finally:
            self._grid_whole = True
        if v_tr.key not in sub:
            return None
        trial = {**batch, v_tr.key: sub[v_tr.key]}
        xo = plan_crossovers(*self._xo_runs(active, trial), XO_CLEAR)
        return None if any(v_tr.key in pair for pair in xo.bad) else sub[v_tr.key]

    def _dry_floor_commit(
        self,
        active: list[tuple[Tree, tuple[float, float], tuple[float, float], Any, dict[str, tuple[tuple[float, float], tuple[float, float], Any]]]],
        final_res: dict[str, tuple[Anchor, list[tuple[float, float]], list[tuple[Anchor, list[tuple[float, float]]]]]],
        zf: float,
        r: float,
        routed_keys: set[str],
        fallback_keys: set[str],
    ) -> None:
        """Commit verified planar dry-floor runs: drops, risers, used floor and the run records."""
        # Commit all verified planar dry-floor runs
        for tr, sxy, _sep_, _sst, rises in active:
            if tr.key not in final_res:
                fallback_keys.add(tr.key)
                continue
            first, trunk, branches = final_res[tr.key]
            tr.root.drop = sxy
            for t in tr.targets:
                t.drop = rises[t.tid][0]
                t.exit_dz = 0.0
                self.legs.append((t.drop, zf, float(t.p[2]), r, tr.asset))
            self.legs.append((sxy, zf, float(tr.root.p[2]), r, tr.asset))
            self.global_floor_used.append((LineString(trunk), r, tr.asset))
            for _, p in branches:
                self.global_floor_used.append((LineString(p), r, tr.asset))
            self.dry_floor_runs.append({
                'tree': tr, 'zf': zf, 'first': first, 'trunk': trunk, 'branches': branches,
                'xo_guards': self._xo_guards(sxy, rises, branches),
            })
            routed_keys.add(tr.key)
