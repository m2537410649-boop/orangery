"""Chinotto v03 — libavoid orthogonal bus router: electric floor-first, everything else ceiling ("走顶下墙").

Electric floor-first (`floor_first`): every dry-zone power circuit and data link leaves its box through a bottom
knockout into the 50 mm floor screed and rises in the wall to its outlets (Φ16 for 2.5 mm² sockets, lighting and data,
Φ20 from 4 mm²); kitchen / bathroom circuits and outlets in wet rooms stay in the ceiling; each lighting tree takes the
floor only when that needs less material. Two Φ16 floor conduits may cross orthogonally as a crossover (crossover.py);
any other floor conflict re-routes or moves the circuit to the ceiling.

Physical rules (all numbers come from the case; nothing is buried below the structural slab):
- Every ceiling circuit runs in the plenum as libavoid-nudged parallel buses (46 mm ideal pitch; trunks and
  branches of all circuits are routed in ONE batch so they are nudged apart) and drops to its outlets vertically
  inside wall chases; ceiling lamps drop straight onto their ceiling box.
- Approach lanes: anchors of different circuits on the same wall get distinct approach depths (greedy colouring),
  and a box knockout row has a lead-out guard so no run turns back along the neighbouring risers.
- Drops of different circuits never share a chase: outlets are placed shortest-exit first (a higher outlet before
  a lower one at the same spot) and slid along / into the wall until risers, exits and plenum lead-ins clear each
  other (r1 + r2 + 10 mm + margin). Every candidate passes the full obstacle check (ceiling boards included).
- Risers are buried in the wall: centre >= r + 15 mm plaster cover behind the face the outlet sits on and not
  through the wall's back face. In-wall exits are built in the wall frame (into the wall, then along it); two
  exits that cannot sit side by side in a thin wall run one above the other (raised 60 / 120 mm).
- Wall-mounted outlets farther than 0.13 m from every wall line / opening, outlets in a window opening, boxes not
  recessed in a wall are tagged as input-position conflicts (placement unchanged, issues traced, never hidden).
- Plenum walkable = rooms that really have a ceiling + short perpendicular wall-crossing portals between
  adjacent ceiling rooms (never a long run inside a wall body); lighting may also reach open balconies.
- Each asset gets ONE plenum elevation inside its own band [highest ceiling crossed + r + 15 mm,
  lowest beam / drop-slab above - r - 15 mm]; assets whose runs come close are separated by r1 + r2 + 10 mm
  (+ margin) via a greedy conflict-graph assignment, and runs passing over another asset's drop stay above it.
  Remaining crossings get local hops (layering.py).
- Plan pieces shorter than the strict straight-length floor between two bends are removed (jogs, hooks, tees
  next to a bend, short end pieces widened to 25 mm), so the bend audit finds no "彎折直段不足".
- A plenum route may leave the walkable by at most 1 mm (the audit's 露明 limit); otherwise it is re-routed on a
  grid whose connected components are known (an unreachable goal is rejected at once).
- Outlets inside open balconies are fed from a wall drop beside the balcony into ONE screed layer
  (structure_top + r + 15 mm): water rises exactly at the outlet, power rises in the wall beside it; feeds are
  chosen so the screed run never crosses an existing drain or another circuit's screed run (a balcony split by
  a water run gets a second feed).

Module layout (route_all_systems() only orchestrates the stages): routekit (constants, Anchor / Tree, plan
helpers), grid (raster A* fallback), obstacles (ObstacleIndex), drops (anchors, trees, lanes, drop de-confliction),
floor (screed feeds), elevation (bands + conflict-graph levels); this module keeps the plenum, the libavoid forest,
the off-walk fix, the final plan paths and the 3D assembly.
"""
from __future__ import annotations

import math
import re
import time
from typing import Any, Callable

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from .audit import ConcealmentChecker, clashes as audit_clashes, crossover_nodes
from .ortho import clean_ortho_2d
from .crossover import XO_CLEAR, FloorRun, dip_points, plan_crossovers
from .drops import DropPlanner
from .econ_planner import apply_bottom_knockouts, plan_econ_topology
from .elevation import LAST_ELEVATION_META, asset_geometry, conflict_graph, elevation_bands, solve_elevations
from .floor import FloorPlanner
from .geometry import ArchModel
from .grid import _build_grid_cache, _grid_route
from .layering import repair as repair_crossings
from .libavoid_bridge import (
    DIR_ALL,
    AvoidRouter,
    build_avoid_rects,
    dir_from_facing,
    is_available as libavoid_available,
    safe_avoid_point,
)
from .obstacles import ObstacleIndex
from .routekit import (
    BALCONY_ZONE,
    BUS_PITCH,
    MARGIN,
    PORTAL_PITCH,
    PORTAL_W,
    PROFILES,
    SMALL_PROFILES,
    VERSION_TAG,
    WALL_BAND,
    Anchor,
    Tree,
    _clean_3d,
    _dejog,
    _ensure_ortho,
    _exit_path,
    _nearest_on,
    _ortho_bridge,
    _pin_ends,
    _r4,
    _radius,
    _slant_short_jogs,
    _snap_corner,
    conduit_od,
)
from .resolve import _seg_dist_3d
from .topology import MepTopology


def _plenum_static(arch: ArchModel, case: dict[str, Any], ceil_rooms: list[Any], open_rooms: list[Any]) -> dict[str, Any]:
    """Everything of a Plenum that does not depend on the drops (portals before the drop keep-out, wall zone,
    obstacles, board regions), computed once per arch model: the router builds the plenum twice (before / after the
    drop de-confliction)."""
    cached = getattr(arch, '_plenum_static', None)
    if cached is not None:
        return cached
    grown: dict[int, Any] = {}

    def grow(rm_: Any) -> Any:
        if id(rm_) not in grown:
            grown[id(rm_)] = rm_.poly.buffer(0.21)
        return grown[id(rm_)]

    def portals(rooms_a, rooms_b, same: bool) -> list[Any]:
        out = []
        for i, a in enumerate(rooms_a):
            for j, b in enumerate(rooms_b):
                if same and j <= i:
                    continue
                if a is b or a.poly.distance(b.poly) > 0.42:
                    continue
                gap = grow(a).intersection(grow(b)).difference(a.poly).difference(b.poly)
                if gap.is_empty or gap.area < 0.002:
                    continue
                gx0, gy0, gx1, gy1 = gap.bounds
                horizontal_wall = (gx1 - gx0) >= (gy1 - gy0)
                lo, hi = (gx0, gx1) if horizontal_wall else (gy0, gy1)
                # the stripes may only use the wall zone and the two rooms, inside the (slightly grown) gap
                allowed = gap.buffer(0.03).intersection(unary_union([wall_zone.intersection(box(gx0 - 0.05, gy0 - 0.05, gx1 + 0.05, gy1 + 0.05)), a.poly, b.poly]))
                k = lo
                while k < hi:
                    stripe = box(k, gy0 - 0.03, min(k + PORTAL_W, hi), gy1 + 0.03) if horizontal_wall else box(gx0 - 0.03, k, gx1 + 0.03, min(k + PORTAL_W, hi))
                    piece = stripe.intersection(allowed)
                    for g in getattr(piece, 'geoms', [piece]):
                        if g.geom_type == 'Polygon' and g.area > 1e-4 and g.distance(a.poly) < 0.005 and g.distance(b.poly) < 0.005:
                            out.append(g)
                    k += PORTAL_PITCH
        return out

    zone_lines = [LineString([a, b]) for a, b in arch.wall_lines] + [LineString([o['a'], o['b']]) for o in arch.openings if o.get('a') and o.get('b')]
    wall_zone = unary_union([ln.buffer(BALCONY_ZONE - 0.005) for ln in zone_lines]) if zone_lines else Polygon()
    cols = [p.buffer(0.045) for _, p in arch.column_polys]
    stacks = []
    for ep in case.get('pipes') or []:
        if ep.get('system') == 'drain' and ep.get('scope') == 'existing' and ep.get('points'):
            zs = [float(q[2]) for q in ep['points']]
            if max(zs) - min(zs) >= 0.5:
                q = ep['points'][0]
                stacks.append(Point(float(q[0]), float(q[1])).buffer((float(ep.get('outer_mm') or 110) / 2000.0) + 0.06))
    balcony_zone = [r.poly.buffer(BALCONY_ZONE + 0.0125 + MARGIN) for r in open_rooms]
    # ceiling board regions (what the audit treats as 吊頂 board): ceiling minus a band around wall lines
    band = unary_union([LineString([a, b]).buffer(WALL_BAND) for a, b in arch.wall_lines]) if arch.wall_lines else Polygon()
    st = {
        'ceil_union': unary_union([r.poly for r in ceil_rooms]) if ceil_rooms else Polygon(),
        'stacks': stacks,
        'obstacles': cols + stacks + balcony_zone,
        'ceil_portals': portals(ceil_rooms, ceil_rooms, True),
        'light_portals': portals(ceil_rooms, open_rooms, False),
        'band': band,
        'boards': [(r.name, r.poly.difference(band), float(r.ceiling_z)) for r in ceil_rooms if r.ceiling_z is not None],
    }
    arch._plenum_static = st
    return st


class Plenum:
    """Ceiling routing planes and the physical facts the elevation solver needs."""

    def __init__(self, arch: ArchModel, case: dict[str, Any], drops: list[tuple[float, float]]):
        self.arch = arch
        ceil_rooms = [r for r in arch.rooms if r.has_ceiling]
        self.open_rooms = [r for r in arch.rooms if not r.has_ceiling and not r.is_bath]
        st = _plenum_static(arch, case, ceil_rooms, self.open_rooms)
        self.ceil_union, self.stacks, self.wall_band, self.boards = st['ceil_union'], st['stacks'], st['band'], st['boards']
        keep_out = unary_union([Point(d).buffer(0.12) for d in drops]) if drops else Polygon()

        ceil_portals = [g.difference(keep_out) for g in st['ceil_portals']]
        walk = unary_union([self.ceil_union, *ceil_portals])
        self.ceil_walk_geom = walk
        self.ceil_rects, self.ceil_walk = build_avoid_rects(walk, arch.bbox, extra_obstacles=st['obstacles'], tol=0.06)

        light_portals = [g.difference(keep_out) for g in st['light_portals']]
        lwalk = unary_union([walk, *[r.poly for r in self.open_rooms], *light_portals])
        self.light_rects, self.light_walk = build_avoid_rects(lwalk, arch.bbox, extra_obstacles=st['obstacles'], tol=0.06)

    def rects(self, walk: str):
        return (self.light_rects, self.light_walk) if walk == 'light' else (self.ceil_rects, self.ceil_walk)



def solve_forest(group: list[Tree], plen: Plenum, guard_rects: list[tuple[float, float, float, float]], walk: str, nudge: float) -> None:
    """ONE libavoid pass for every system so parallel runs are nudged apart: trunks first (to fix the taps), then
    every trunk and branch together."""
    rects, wgeom = plen.rects(walk)
    safe = {}
    for tr in group:
        for a in [tr.root, *tr.targets]:
            safe[(tr.key, a.tid)] = safe_avoid_point(a.corr, rects, wgeom)
    rects = list(rects) + guard_rects
    with AvoidRouter(ideal_nudge_m=nudge, shape_buf_m=0.02, seg_penalty_m=0.45) as r:
        for x0, y0, x1, y1 in rects:
            r.add_rect(x0, y0, x1, y1)
        for tr in group:
            if not tr.targets:
                continue
            far = max(tr.targets, key=lambda a: math.hypot(a.corr[0] - tr.root.corr[0], a.corr[1] - tr.root.corr[1]))
            tr.order = [far.tid]
            r.add_connector(f'{tr.key}|{far.tid}', safe[(tr.key, tr.root.tid)], safe[(tr.key, far.tid)],
                            dir0=dir_from_facing(list(tr.root.facing)) if any(tr.root.facing) else DIR_ALL, dir1=DIR_ALL)
        res1 = r.solve()
    for tr in group:
        if not tr.order:
            continue
        far = tr.order[0]
        tr.paths[far] = _ensure_ortho(res1.get(f'{tr.key}|{far}') or [], safe[(tr.key, tr.root.tid)], safe[(tr.key, far)])
    # Prim order: each remaining target taps onto the nearest point of its growing tree
    branch_jobs = []
    for tr in group:
        if not tr.order:
            continue
        grow = [tr.paths[tr.order[0]]]
        rem = [a for a in tr.targets if a.tid != tr.order[0]]
        while rem:
            best_i, best_d, best_tap = 0, 1e18, grow[0][0]
            for i, a in enumerate(rem):
                st = safe[(tr.key, a.tid)]
                tp = _nearest_on(st, grow)
                d = (st[0] - tp[0]) ** 2 + (st[1] - tp[1]) ** 2
                if d < best_d:
                    best_i, best_d, best_tap = i, d, tp
            a = rem.pop(best_i)
            tr.order.append(a.tid)
            branch_jobs.append((tr, a, best_tap))
            grow.append(_ensure_ortho([], best_tap, safe[(tr.key, a.tid)]))
    if branch_jobs:
        # every trunk AND every branch in ONE router: libavoid only nudges apart runs it routes together
        # (separate batches left a branch 16 mm beside another circuit's trunk)
        with AvoidRouter(ideal_nudge_m=nudge, shape_buf_m=0.02, seg_penalty_m=0.45) as r:
            for x0, y0, x1, y1 in rects:
                r.add_rect(x0, y0, x1, y1)
            for tr in group:
                if tr.order:
                    far = tr.order[0]
                    r.add_connector(f'{tr.key}|{far}', safe[(tr.key, tr.root.tid)], safe[(tr.key, far)])
            for tr, a, tap in branch_jobs:
                r.add_connector(f'{tr.key}|{a.tid}', safe_avoid_point(tap, rects, wgeom), safe[(tr.key, a.tid)])
            res2 = r.solve()
        for tr in group:
            if tr.order and res2.get(f'{tr.key}|{tr.order[0]}'):
                far = tr.order[0]
                tr.paths[far] = _ensure_ortho(res2[f'{tr.key}|{far}'], safe[(tr.key, tr.root.tid)], safe[(tr.key, far)])
        for tr, a, tap in branch_jobs:
            tr.paths[a.tid] = _ensure_ortho(res2.get(f'{tr.key}|{a.tid}') or [], tap, safe[(tr.key, a.tid)])


def fix_off_walk(trees: list[Tree], plen: Plenum, guard_geom: Any) -> Any:
    """Every libavoid route must stay inside the plenum (1 mm, the audit's 露明 limit); a route that cut through a
    wall is re-solved on the grid. Returns the walkable used to judge the final paths."""
    walk_ok = plen.ceil_walk_geom.buffer(0.002).difference(guard_geom)
    import shapely as _shp2
    _shp2.prepare(walk_ok)
    grid_walk = plen.ceil_walk.difference(guard_geom) if not guard_geom.is_empty else plen.ceil_walk
    grid_cache = None
    lane_buf: dict[str, Any] = {}
    busy_of: dict[str, Any] = {}
    for tr in trees:
        for tid in tr.order:
            path = tr.paths[tid]
            if len(path) < 2:
                continue
            ln = LineString(path)
            # same limit as the audit's 露明 rule (1 mm): rect approximations in libavoid may cut corners
            if walk_ok.covers(ln) or ln.difference(walk_ok).length <= 0.001:
                continue
            if grid_cache is None:
                grid_cache = _build_grid_cache(grid_walk, res=0.08, shrink=0.03)
            if tr.asset not in busy_of:
                for t2 in trees:
                    if t2.asset not in lane_buf:
                        segs = [LineString(pp) for t3 in trees if t3.asset == t2.asset for pp in t3.paths.values() if len(pp) >= 2]
                        lane_buf[t2.asset] = unary_union(segs).buffer(BUS_PITCH * 0.9, quad_segs=2) if segs else Polygon()
                busy_of[tr.asset] = unary_union([g for k, g in lane_buf.items() if k != tr.asset])
            alt = _grid_route(grid_walk, path[0], path[-1], res=0.08, busy=busy_of[tr.asset], cache=grid_cache, busy_key=tr.asset)
            if alt:
                tr.paths[tid] = alt
    return walk_ok


def finalize_paths(trees: list[Tree], walk_ok: Any) -> None:
    """Final plan paths: wall stubs first, then exact taps on that FINAL geometry (2 mm holds)."""
    def stub(a: Anchor, end: tuple[float, float]) -> list[tuple[float, float]]:
        first = 'y' if abs(a.facing[1]) > abs(a.facing[0]) else 'x'
        return _ortho_bridge(a.drop, end, first)

    for tr in trees:
        for tid in tr.order:
            tgt = next(a for a in tr.targets if a.tid == tid)
            path = tr.paths[tid]
            pts: list[tuple[float, float]] = []
            if tid == tr.order[0]:
                pts += stub(tr.root, path[0])
            pts += path
            pts += list(reversed(stub(tgt, path[-1])))
            tr.paths[tid] = _pin_ends(_dejog(pts, walk_ok), pts[0], tgt.drop) if len(pts) >= 2 else pts
        done = [tr.paths[tr.order[0]]] if tr.order else []
        for tid in tr.order[1:]:
            path = tr.paths[tid]
            tap = _snap_corner(_nearest_on(path[0], done), done)
            if math.hypot(tap[0] - path[0][0], tap[1] - path[0][1]) > 1e-4:
                path = clean_ortho_2d([*_ortho_bridge(tap, path[0]), *path[1:]])
                if math.hypot(path[0][0] - tap[0], path[0][1] - tap[1]) > 1e-4:
                    path = [tap, *path]
            tgt_drop = next(a.drop for a in tr.targets if a.tid == tid)
            path = _pin_ends(_dejog(path, walk_ok, start_tee=True), tap, tgt_drop)
            if math.hypot(path[0][0] - tap[0], path[0][1] - tap[1]) > 1e-4:
                path = [tap, *path]
            tr.paths[tid] = path
            tr.taps[tid] = tap
            done.append(path)


def _apply_user_paths(trees: list[Tree], wanted: dict[str, dict[str, Any]]) -> list[str]:
    """Plan routes the user drew for single water outlets replace the ones the forest chose; tees, wall drops, levels and
    clash repair then follow as for any other run. Returns the outlets whose route was taken over."""
    used = []
    for tr in trees:
        if tr.system not in ('cold', 'hot'):
            continue
        for tid in tr.order:
            own, was = (wanted.get(tid) or {}).get('points') or [], tr.paths.get(tid) or []
            tgt = next(a for a in tr.targets if a.tid == tid)
            if len(own) < 2 or not was or tgt.mode != 'ceiling':
                continue
            ends = [was[0], was[-1], tgt.drop, (tgt.p[0], tgt.p[1]), *([tr.root.drop, (tr.root.p[0], tr.root.p[1])] if tid == tr.order[0] else [])]
            inner = [(_r4(q[0]), _r4(q[1])) for q in own if all(math.dist(q[:2], e) > 0.12 for e in ends)]
            start = was[0] if tid == tr.order[0] else (_r4(own[0][0]), _r4(own[0][1]))
            tr.paths[tid] = _ensure_ortho([start, *inner, was[-1]], start, was[-1])
            used.append(tid)
    return used


class Assembler:
    """3D assembly: plenum runs at their elevation, risers in the wall chases, screed runs for open balconies."""

    def __init__(self, explicit: list[dict[str, Any]], user_od: dict[str, int] | None = None):
        self.pipes: list[dict[str, Any]] = list(explicit)
        self.user_od = user_od or {}                                         # outlet -> pipe size the user chose
        self.unrouted: list[str] = []
        self.tap_points: list[dict[str, Any]] = []
        self.seq_by_asset: dict[str, int] = {}

    @staticmethod
    def leg_up(a: Anchor, z: float) -> list[list[float]]:
        """Terminal -> (horizontal exit at terminal height) -> vertical leg to elevation z."""
        pts = [list(a.p)]
        if 1e-4 < abs(a.p[2] - z) < 0.026 and math.hypot(a.drop[0] - a.p[0], a.drop[1] - a.p[1]) > 1e-4:
            # terminal already at plenum height: change level right at the terminal (end piece, OD/2 floor)
            return [list(a.p), [a.p[0], a.p[1], z], [a.drop[0], a.drop[1], z]]
        ze = a.p[2] + a.exit_dz if z > a.p[2] else a.p[2]
        if ze != a.p[2] and math.hypot(a.drop[0] - a.p[0], a.drop[1] - a.p[1]) > 1e-4:
            pts.append([a.p[0], a.p[1], ze])              # raised in-wall exit
        if math.hypot(a.drop[0] - a.p[0], a.drop[1] - a.p[1]) > 1e-4:
            for q in _exit_path((a.p[0], a.p[1]), a.drop, a.facing)[1:]:   # into the wall first, then along it
                pts.append([q[0], q[1], ze])
        pts.append([a.drop[0], a.drop[1], z])
        return pts

    def next_id(self, asset: str) -> str:
        self.seq_by_asset[asset] = self.seq_by_asset.get(asset, 0) + 1
        return f'{asset}-{self.seq_by_asset[asset]:02d}'

    def emit(self, tr: Tree, pid: str, pts: list[list[float]], target: str, zone: str, basis: str, extra: dict | None = None) -> None:
        prof = tr.profile or PROFILES[tr.system]
        _, od, ins = prof
        if tr.system in ('cold', 'hot') and self.user_od.get(target, od) != od:
            od = self.user_od[target]
            prof = (f'ppr{od}', od, ins)
        pts = _clean_3d(pts)
        if len(pts) < 2:
            self.unrouted.append(target)
            return
        p = {
            'id': pid, 'asset': tr.asset, 'system': tr.system, 'profile': prof[0], 'points': pts,
            'outer_mm': od, 'insulation_mm': ins, 'status': 'chinotto', 'route_zone': zone, 'bus_routed': True,
            'target_terminal': target, 'basis': f'{VERSION_TAG} (libavoid) {basis}',
            'corners': [list(q) for q in pts],                               # the run before its bends are rounded: what a plan shows
        }
        if extra:
            p.update(extra)
        self.pipes.append(p)

    def assemble_ceiling(self, trees: list[Tree], z_of: dict[str, float], floor_runs: dict[str, dict[str, Any]], plen: Plenum) -> None:
        open_union = unary_union([rm.poly for rm in plen.open_rooms]) if plen.open_rooms else Polygon()
        for tr in trees:
            z = z_of.get(tr.asset)
            if z is None:
                self.unrouted.extend(a.tid for a in tr.targets)
                continue
            for tid in tr.order:
                tgt = next(a for a in tr.targets if a.tid == tid)
                path = tr.paths[tid]
                if tid == tr.order[0]:
                    pts = self.leg_up(tr.root, z)
                else:
                    tap = tr.taps.get(tid, path[0])
                    pts = [[tap[0], tap[1], z]]
                    self.tap_points.append({'asset': tr.asset, 'system': tr.system, 'p': [tap[0], tap[1], z]})
                pts += [[q[0], q[1], z] for q in path]
                if tgt.mode == 'feed':
                    floor_runs[tgt.tid]['ceiling_pts'] = pts
                    continue
                pts += list(reversed(self.leg_up(tgt, z)))
                extra: dict[str, Any] = {}
                if tr.system == 'lighting' and (tgt.up or (len(path) >= 2 and LineString(path).intersects(open_union))):
                    extra = {'route_uncertain': True, 'uncertainty_basis': '无吊顶，需楼板预埋或明装线槽'}
                self.emit(tr, tr.ids.get(tid) or self.next_id(tr.asset), pts, tid, 'ceiling', tr.labels.get(tid, ''), extra)

    def assemble_floor(self, floor_runs: dict[str, dict[str, Any]]) -> None:
        """Open-balcony outlets: wall drop -> ONE screed layer -> rise at the outlet (water) / in the wall beside it."""
        for run in sorted(floor_runs.values(), key=lambda rr: rr['tree'].system not in ('cold', 'hot')):
            tr, feed, group = run['tree'], run['feed'], run['targets']
            if 'ceiling_pts' not in run:
                self.unrouted.extend(t.tid for t in group)
                continue
            zf, trunk, first = run['zf'], run['trunk'], run['first']
            pts = list(run['ceiling_pts']) + [[feed.drop[0], feed.drop[1], zf]] + [[q[0], q[1], zf] for q in trunk]
            pts += list(reversed(self.leg_up(first, zf)))
            how = '原位竖直上翻' if tr.system in ('cold', 'hot') else '墙内竖向上翻至插座'
            basis = f"{tr.labels.get(first.tid, '')}（阳台无吊顶：墙内落管 → 找平层单层 → {how}）"
            self.emit(tr, tr.ids.get(first.tid) or self.next_id(tr.asset), pts, first.tid, 'ceiling+floor', basis)
            for t, path in run['branches']:
                tap = path[0]
                self.tap_points.append({'asset': tr.asset, 'system': tr.system, 'p': [tap[0], tap[1], zf]})
                bpts = [[q[0], q[1], zf] for q in path] + list(reversed(self.leg_up(t, zf)))[1:]
                self.emit(tr, tr.ids.get(t.tid) or self.next_id(tr.asset), bpts, t.tid, 'floor', f"{tr.labels.get(t.tid, '')}（阳台找平层单层支管）")

    def assemble_dry_floor(
        self,
        dry_floor_runs: list[dict[str, Any]],
        slab_top: Callable[[tuple[float, float]], float],
        label: str = '强弱电走地',
    ) -> int:
        """Whole-house floor screed circuits: bottom knockout -> screed -> wall riser. Every accepted orthogonal Φ16
        crossing becomes a crossover: the lower conduit rests on the slab under the upper one; both pipes carry the
        node so the audit can verify it. Returns the number of crossover nodes."""
        xo = None
        if dry_floor_runs:
            runs: list[FloorRun] = []
            for run in dry_floor_runs:
                tr = run['tree']
                runs.append(FloorRun(tr.key, 0, list(run['trunk']), conduit_od(tr), tr.asset))
                runs.extend(FloorRun(tr.key, i, list(p), conduit_od(tr), tr.asset) for i, (_, p) in enumerate(run['branches'], start=1))
            xo = plan_crossovers(
                runs,
                {run['tree'].key: run['xo_guards'][0] for run in dry_floor_runs},
                {run['tree'].key: run['xo_guards'][1] for run in dry_floor_runs},
                XO_CLEAR,
            )

        def floor_line(tr: Tree, line: int, pts2d: list[tuple[float, float]], zf: float) -> list[list[float]]:
            if xo is None:
                return [[q[0], q[1], zf] for q in pts2d]
            zones = xo.zones(tr.key, line)
            ls = LineString(pts2d)
            z_low = [slab_top(tuple(ls.interpolate((lo + hi) / 2).coords[0])) + conduit_od(tr) / 2000.0 for lo, hi in zones]
            return dip_points(pts2d, zf, zones, z_low)

        emitted: dict[tuple[str, int], dict[str, Any]] = {}
        horiz_of = [floor_line(run['tree'], 0, run['trunk'], run['zf']) for run in dry_floor_runs]
        slid_z = _slid_levels(dry_floor_runs, horiz_of, self.leg_up)
        slid_idx = 0
        for k, run in enumerate(dry_floor_runs):
            tr, zf, first, trunk = run['tree'], run['zf'], run['first'], run['trunk']
            root_a = tr.root
            if math.hypot(root_a.drop[0] - root_a.p[0], root_a.drop[1] - root_a.p[1]) > 1e-4:
                # Stagger z_clear by 35 mm per laterally-slid bottom drop so two circuits never cross below DB-01
                z_clear = slid_z.get(k, round(root_a.p[2] - 0.03 - 0.035 * slid_idx, 4))
                slid_idx += 1
                root_leg = [list(root_a.p), [root_a.p[0], root_a.p[1], z_clear], [root_a.drop[0], root_a.drop[1], z_clear], [root_a.drop[0], root_a.drop[1], zf]]
            else:
                root_leg = self.leg_up(root_a, zf)
            horiz = horiz_of[k]
            root_leg[-1] = [root_leg[-1][0], root_leg[-1][1], horiz[0][2]]       # a dip may reach the slab here
            pts = root_leg + horiz + list(reversed(self.leg_up(first, horiz[-1][2])))
            basis = f"{tr.labels.get(first.tid, '')}（{label}：箱底出线 → 50mm找平层单层 → 墙内上翻）"
            n0 = len(self.pipes)
            self.emit(tr, tr.ids.get(first.tid) or self.next_id(tr.asset), pts, first.tid, 'floor', basis)
            if len(self.pipes) > n0:
                emitted[(tr.key, 0)] = self.pipes[-1]
            for i, (t, path) in enumerate(run['branches'], start=1):
                tap = path[0]
                self.tap_points.append({'asset': tr.asset, 'system': tr.system, 'p': [tap[0], tap[1], zf]})
                bh = floor_line(tr, i, path, zf)
                bpts = bh + list(reversed(self.leg_up(t, bh[-1][2])))[1:]
                n0 = len(self.pipes)
                self.emit(tr, tr.ids.get(t.tid) or self.next_id(tr.asset), bpts, t.tid, 'floor', f"{tr.labels.get(t.tid, '')}（{label}找平层支管）")
                if len(self.pipes) > n0:
                    emitted[(tr.key, i)] = self.pipes[-1]
        nodes = 0
        for n in (xo.nodes if xo else []):
            lo, up = emitted.get(n.lower), emitted.get(n.upper)
            if lo is None or up is None:
                continue
            node = [round(n.p[0], 4), round(n.p[1], 4)]
            shield = ('data' in (lo['system'], up['system'])) and lo['system'] != up['system']   # 强弱电交叉：锡箔屏蔽
            lo.setdefault('crossovers', []).append({'node': node, 'with': up['id'], 'role': 'lower', 'shield': shield})
            up.setdefault('crossovers', []).append({'node': node, 'with': lo['id'], 'role': 'upper', 'shield': shield})
            nodes += 1
        return nodes


class _StageTimer:
    def __init__(self) -> None:
        self.timing: dict[str, float] = {}
        self._t0 = time.perf_counter()

    def mark(self, label: str) -> None:
        now = time.perf_counter()
        self.timing[label] = round((now - self._t0) * 1000, 1)
        self._t0 = now


def _polish_ceiling_paths(trees: list[Tree], walk_ok: Any) -> None:
    """Post-finalize cleanup: remove residual <25 mm interior jogs inside `walk_ok` while locking any segment that
    carries a child branch tee (never detaches taps)."""
    for tr in trees:
        r_min = max(0.024, 2.0 * _radius(tr.system) + 0.004)
        tap_pts = [Point(tp) for tp in tr.taps.values()]
        for tid in tr.order:
            pts = clean_ortho_2d(tr.paths.get(tid) or [])
            if len(pts) < 4:
                continue
            orig_s, orig_e = pts[0], pts[-1]
            for _ in range(3):
                changed = False
                for i in range(1, len(pts) - 2):
                    if math.dist(pts[i], pts[i + 1]) < r_min:
                        # Never move a segment that hosts a child branch tee
                        local_ls = LineString(pts[i - 1:i + 3])
                        if any(local_ls.distance(tp) < 0.005 for tp in tap_pts):
                            continue
                        p0, pa, pb, p1 = pts[i - 1], pts[i], pts[i + 1], pts[i + 2]
                        cand = None
                        if abs(p0[0] - pa[0]) < 1e-5 and abs(pb[0] - p1[0]) < 1e-5:
                            cand = clean_ortho_2d([*pts[:i], (p0[0], p1[1]), *pts[i + 2:]])
                        elif abs(p0[1] - pa[1]) < 1e-5 and abs(pb[1] - p1[1]) < 1e-5:
                            cand = clean_ortho_2d([*pts[:i], (p1[0], p0[1]), *pts[i + 2:]])
                        if cand and len(cand) >= 2 and math.dist(cand[0], orig_s) < 1e-4 and math.dist(cand[-1], orig_e) < 1e-4:
                            if LineString(cand).difference(walk_ok).length <= 0.001:
                                pts, changed = cand, True
                                break
                if not changed:
                    break
            tr.paths[tid] = pts


def _slid_levels(
    runs: list[dict[str, Any]],
    horiz_of: list[list[list[float]]],
    leg_up: Callable[[Anchor, float], list[list[float]]],
) -> dict[int, float]:
    """Level of each laterally slid box-bottom drop (down from the knockout, along the wall, down to the
    screed), chosen from the knockout downwards in 35 mm steps so the slide crosses no other circuit's drop at that
    box (r1 + r2 + 10 mm + 2 mm), instead of a fixed stagger that can pass straight through a neighbour's leg."""
    def legs(k: int, z_clear: float | None) -> list[list[float]]:
        a = runs[k]['tree'].root
        z0 = horiz_of[k][0][2]
        if z_clear is None:
            return leg_up(a, z0)
        return [list(a.p), [a.p[0], a.p[1], z_clear], [a.drop[0], a.drop[1], z_clear], [a.drop[0], a.drop[1], z0]]

    def r_of(k: int) -> float:
        return conduit_od(runs[k]['tree']) / 2000.0

    def clear(pa: list[list[float]], ra: float, pb: list[list[float]], rb: float) -> bool:
        return all(_seg_dist_3d(a0, a1, b0, b1)[0] >= ra + rb + 0.012
                   for a0, a1 in zip(pa, pa[1:]) for b0, b1 in zip(pb, pb[1:]))

    slid = [k for k, run in enumerate(runs)
            if math.hypot(run['tree'].root.drop[0] - run['tree'].root.p[0], run['tree'].root.drop[1] - run['tree'].root.p[1]) > 1e-4]
    fixed = [(legs(k, None), r_of(k)) for k in range(len(runs)) if k not in slid]

    def covered(k: int) -> int:
        # how many other slides pass over this knockout: such a drop must leave the box above them
        a = runs[k]['tree'].root
        return sum(1 for j in slid if j != k and LineString([runs[j]['tree'].root.p[:2], runs[j]['tree'].root.drop[:2]]).distance(Point(a.p[:2])) < 0.03)

    def assign(order: list[int]) -> dict[int, float] | None:
        placed = list(fixed)
        out: dict[int, float] = {}
        for k in order:
            a = runs[k]['tree'].root
            for step in range(12):
                z = round(a.p[2] - 0.03 - 0.035 * step, 4)
                if z < horiz_of[k][0][2] + 0.05:
                    return None
                cand = legs(k, z)
                if all(clear(cand, r_of(k), pl, rp) for pl, rp in placed):
                    out[k] = z
                    placed.append((cand, r_of(k)))
                    break
            else:
                return None
        return out

    order = sorted(slid, key=lambda k: (-covered(k), k))
    return assign(order) or assign(order[::-1]) or {}


def _size_conduits(trees: list[Tree], topo: MepTopology) -> None:
    """Conduit sizing: Φ16 for socket circuits up to 2.5 mm², lighting and single data links; Φ20 from 4 mm²."""
    for tr in trees:
        if tr.system not in SMALL_PROFILES:
            continue
        spec = str((topo.circuit_meta.get(tr.asset) or {}).get('wire_spec') or '')
        size = re.search(r'×\s*([0-9.]+)\s*mm', spec)
        if tr.system == 'power' and (size is None or float(size.group(1)) >= 4.0):
            continue
        tr.profile = SMALL_PROFILES[tr.system]


def _slab_top(arch: ArchModel, xy: tuple[float, float]) -> float:
    """Structural top under a plan point (the room's floor record; the dry-floor screed top otherwise)."""
    rm = arch.room_at(xy[0], xy[1])
    if rm is not None and rm.name in arch.floor_top:
        return float(arch.floor_top[rm.name])
    return float(arch.layers.get('floor_screed_top') or -0.05)


def _snap_junction_corners(trees: list[Tree], walk_ok: Any, tol: float = 0.012) -> None:
    """A plan corner a few mm from another same-asset circuit's drop, tee or run end (their shared junction
    box) is moved onto it, together with its two axis-aligned neighbouring segments; otherwise the bend audit sees a sub-OD straight
    piece between the bend and the box. Path ends and branch tees stay put; no more of the path leaves the walkable."""
    drops: dict[str, list[tuple[str, tuple[float, float]]]] = {}
    for tr in trees:
        pts_of = [a.drop for a in [tr.root, *tr.targets]] + list(tr.taps.values())
        pts_of += [p[k] for p in tr.paths.values() if p for k in (0, -1)]
        drops.setdefault(tr.asset, []).extend((tr.key, (float(q[0]), float(q[1]))) for q in pts_of)
    for tr in trees:
        taps = list(tr.taps.values())
        for tid in tr.order:
            pts = [tuple(q) for q in tr.paths.get(tid) or []]
            for i in range(2, len(pts) - 2):
                q = pts[i]
                d = next((d for key, d in drops.get(tr.asset, ()) if key != tr.key and 1e-6 < math.dist(q, d) < tol), None)
                if d is None or any(math.dist(t, p) < 1e-4 for t in taps for p in pts[i - 1:i + 2]):
                    continue
                new = [list(p) for p in pts]
                for j in (i - 1, i + 1):
                    axis = 0 if abs(pts[j][0] - q[0]) < 1e-6 else 1 if abs(pts[j][1] - q[1]) < 1e-6 else None
                    if axis is None:
                        break
                    new[j][axis] = d[axis]
                else:
                    new[i] = [d[0], d[1]]
                    cand = [tuple(p) for p in new]
                    if LineString(cand).difference(walk_ok).length <= LineString(pts).difference(walk_ok).length + 1e-4:
                        pts = cand
            tr.paths[tid] = pts


def _clear_drops_of_floor_legs(ceil_trees: list[Tree], floor: FloorPlanner, idx: ObstacleIndex, arch: ArchModel) -> None:
    """Ensure ceiling drops (including fallback circuits) clear already-committed dry-floor vertical legs (exact
    L-exit!): a drop that would touch one slides along the wall (and up in 60 mm steps) until it is clear."""
    if floor.dry_floor_runs:
        dry_assets = {run['tree'].asset for run in floor.dry_floor_runs}
        dry_legs = [lg for lg in floor.legs if lg[4] in dry_assets]
        for tr in ceil_trees:
            r_tr = _radius(tr.system)
            for a in tr.targets:
                if a.mode != 'ceiling':
                    continue
                ep_pts = _exit_path((a.p[0], a.p[1]), a.drop, a.facing)
                ex = LineString(ep_pts) if len(ep_pts) >= 2 else Point(a.drop)
                if not floor.leg_clear(a.drop, a.p[2], 9.0, r_tr, tr.asset, ex, a.p[2] + a.exit_dz, dry_legs):
                    fx, fy = a.facing
                    tx, ty = fy, -fx
                    for dz in (0.0, 0.06, 0.12, 0.18):
                        found = False
                        for kk in range(0, 30):
                            for sgn in ((1, -1) if kk else (1,)):
                                cand = (_r4(a.drop[0] + tx * 0.03 * kk * sgn), _r4(a.drop[1] + ty * 0.03 * kk * sgn))
                                ep2 = _exit_path((a.p[0], a.p[1]), cand, a.facing)
                                ex2 = LineString(ep2) if len(ep2) >= 2 else Point(cand)
                                if idx.clear_of_obstacles(cand, r_tr, a.p[2] + dz, arch.wall_h) and floor.leg_clear(cand, a.p[2] + dz, 9.0, r_tr, tr.asset, ex2, a.p[2] + dz, dry_legs):
                                    a.drop = cand
                                    a.exit_dz = dz
                                    found = True
                                    break
                            if found:
                                break
                        if found:
                            break


def _route_systems(
    case_data: dict[str, Any],
    arch: ArchModel,
    topo: MepTopology,
    idx: ObstacleIndex,
    explicit: list[dict[str, Any]],
    req: set[str],
    water_route_mode: str,
    custom_systems: set[Any],
    *,
    drop_solver: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """Floor / ceiling split, floor screed runs with Φ16 crossovers, then the ceiling forest with canonical
    tiering for everything that stays up."""
    timer = _StageTimer()
    econ_plan = plan_econ_topology(case_data, arch, topo, idx)
    timer.mark('floor_split')

    # Save original source coordinates so any dry-floor fallback can cleanly restore top knockouts
    orig_src_p: dict[str, list[float]] = {}
    for cid, (src, _) in topo.power_circuits.items():
        orig_src_p[src['id']] = list(src['p'])
    if topo.lighting_source is not None:
        orig_src_p[topo.lighting_source['id']] = list(topo.lighting_source['p'])
    for src, _ in topo.data_links:
        orig_src_p[src['id']] = list(src['p'])

    apply_bottom_knockouts(case_data, topo, econ_plan)
    drops = DropPlanner(idx, arch, topo)
    timer.mark('anchors_setup')
    all_trees = drops.build_trees(req, water_route_mode, custom_systems)
    _size_conduits(all_trees, topo)

    dry_cand_keys = {
        tr.key for tr in all_trees
        if (tr.system == 'power' and tr.asset in econ_plan.floor_power_circuits)
        or (tr.system == 'data' and tr.targets and tr.targets[0].tid in econ_plan.floor_data_ids)
        or (tr.system == 'lighting' and tr.key in econ_plan.floor_lighting)
    }
    ceil_trees = [tr for tr in all_trees if tr.key not in dry_cand_keys]

    # Build provisional plenum for balcony water planning; run drops.deconflict ONCE after dry-floor split settles
    ceil_drops = [a.drop for tr in ceil_trees for a in [tr.root, *tr.targets]]
    plen = Plenum(arch, case_data, ceil_drops)
    timer.mark('plenum')

    # Plan balcony water first, then whole-house dry-floor power/data strictly planar non-crossing
    floor = FloorPlanner(idx, arch, plen, all_trees, drops.lamp_ids, exclude_leg_keys=dry_cand_keys)
    floor.plan_water_balconies(ceil_trees, all_trees)
    routed_dry_keys, fallback_dry_keys = floor.plan_dry_floor_circuits(all_trees, econ_plan)

    # Restore top knockouts for any dry-floor candidate that fell back to ceiling
    if fallback_dry_keys:
        fb_trees = [tr for tr in all_trees if tr.key in fallback_dry_keys]
        fb_power = {tr.asset for tr in fb_trees if tr.system == 'power'}
        fb_data = {tr.targets[0].tid for tr in fb_trees if tr.system == 'data' and tr.targets}
        econ_plan.floor_power_circuits -= fb_power
        econ_plan.floor_data_ids -= fb_data
        econ_plan.floor_lighting -= {tr.key for tr in fb_trees if tr.system == 'lighting'}
        lt_on_floor = bool(econ_plan.floor_lighting & {'L:feed', 'L:orphan'})
        # Restore top-face knockouts ONLY for fallback + ceiling circuits (never move already-routed floor roots!)
        for cid, (src, _) in topo.power_circuits.items():
            if cid not in econ_plan.floor_power_circuits and src['id'] in orig_src_p:
                src['p'] = list(orig_src_p[src['id']])
        if topo.lighting_source is not None and topo.lighting_source['id'] in orig_src_p and not lt_on_floor:
            topo.lighting_source['p'] = list(orig_src_p[topo.lighting_source['id']])
        for src, out in topo.data_links:
            if out['id'] not in econ_plan.floor_data_ids and src['id'] in orig_src_p:
                src['p'] = list(orig_src_p[src['id']])
        for tr in ceil_trees:
            if tr.system in ('power', 'data', 'lighting'):
                drops.anchors.pop(tr.root.tid, None)
                src_dict = (
                    topo.power_circuits[tr.asset][0] if tr.system == 'power'
                    else topo.lighting_source if (tr.system == 'lighting' and tr.key == 'L:feed')
                    else next((s for s, o in topo.data_links if o['id'] == tr.targets[0].tid), None)
                )
                if src_dict is not None:
                    tr.root = drops.make_anchor(src_dict, tr.system)
        for tr in fb_trees:
            if tr.system == 'lighting' and tr.key not in ('L:feed', 'L:orphan'):
                continue                                  # a control tree starts at its switch, not at the box
            drops.anchors.pop(tr.root.tid, None)
            src_dict = (
                topo.power_circuits[tr.asset][0] if tr.system == 'power'
                else topo.lighting_source if tr.system == 'lighting'
                else next(s for s, o in topo.data_links if o['id'] == tr.targets[0].tid)
            )
            tr.root = drops.make_anchor(src_dict, tr.system)
        ceil_trees.extend(fb_trees)

    # Now run assign_lanes + deconflict ONCE on the final ceiling_trees (no double-mutation!)
    drops.assign_lanes(ceil_trees)
    timer.mark('trees')
    drops.deconflict(ceil_trees, solver=drop_solver)
    timer.mark('deconflict')

    _clear_drops_of_floor_legs(ceil_trees, floor, idx, arch)

    # Rebuild plenum once with final settled ceiling drops and plan remaining non-water balcony feeds
    ceil_drops = [a.drop for tr in ceil_trees for a in [tr.root, *tr.targets]]
    plen = Plenum(arch, case_data, ceil_drops)
    floor.walk_pts_geom = plen.ceil_walk_geom
    floor.boards_u = unary_union([poly for _, poly, _ in plen.boards]) if plen.boards else Polygon()
    floor.plan_all([tr for tr in ceil_trees if tr.system not in ('cold', 'hot')])

    # Only build knockout guards for ceiling anchors (not bottom-knockout floor roots)
    saved_anchors = drops.anchors
    drops.anchors = {a.tid: a for tr in ceil_trees for a in [tr.root, *tr.targets]}
    guard_rects, guard_geom = drops.knockout_guards()
    drops.anchors = saved_anchors
    timer.mark('floor_plan')

    # Ceiling forest on reduced ceiling_trees
    solve_forest(ceil_trees, plen, guard_rects, 'ceil', BUS_PITCH)
    timer.mark('forest')
    walk_ok = fix_off_walk(ceil_trees, plen, guard_geom)
    timer.mark('walk_check')
    wanted = case_data.get('user_paths') or {}
    user_routes = _apply_user_paths(ceil_trees, wanted)
    finalize_paths(ceil_trees, walk_ok)
    _polish_ceiling_paths(ceil_trees, walk_ok)
    _snap_junction_corners(ceil_trees, walk_ok)
    for tr in ceil_trees:
        keep = list(tr.taps.values())
        for tid in tr.order:
            if tr.paths.get(tid):
                tr.paths[tid] = _slant_short_jogs(tr.paths[tid], conduit_od(tr) / 1000.0, keep, walk_ok)
    geoms, radius, verticals = asset_geometry(ceil_trees)
    timer.mark('stubs_taps')

    bands = elevation_bands(geoms, radius, arch, idx.headers, idx.elements)
    timer.mark('bands')
    near_h, near_len, over_v = conflict_graph(geoms, radius, verticals)
    timer.mark('near_over')

    asm = Assembler(explicit, {tid: int(row['outer_mm']) for tid, row in wanted.items() if row.get('outer_mm')})
    z_of, z_violations = solve_elevations(list(geoms), bands, radius, near_h, near_len, over_v, solver='tiered')
    elevation_meta = dict(LAST_ELEVATION_META)
    timer.mark('elev_tiered')
    asm.assemble_ceiling(ceil_trees, z_of, floor.floor_runs, plen)
    timer.mark('assembly')
    asm.assemble_floor(floor.floor_runs)
    n_xo = asm.assemble_dry_floor(floor.dry_floor_runs, slab_top=lambda xy: _slab_top(arch, xy))
    timer.mark('floor_assembly')

    # crossover nodes are validated once: the local repair only hops ceiling runs (the final audit re-validates)
    xo_pairs = crossover_nodes(asm.pipes, case_data.get('floors') or [])[0]

    def find(ps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return audit_clashes(ps, crossovers=xo_pairs)
    hops = repair_crossings(asm.pipes, idx.elements, asm.tap_points, find, walk_geom=plen.ceil_walk_geom,
                            conceal=ConcealmentChecker(case_data))
    timer.mark('repair')
    conflicts = [{'terminal': a.tid, 'reason': a.conflict} for a in drops.anchors.values() if a.conflict]
    info = {
        'elevations': z_of, 'bands': bands, 'taps': asm.tap_points, 'plenum': plen, 'z_violations': z_violations,
        'input_conflicts': conflicts, 'hops': hops, 'trees': ceil_trees, 'anchors': drops.anchors, 'elements': idx.elements,
        'elevation_meta': elevation_meta, 'user_routes': user_routes,
        'floor_meta': {
            'split_ms': econ_plan.solve_ms,
            'skeleton_nodes': econ_plan.skeleton_nodes, 'skeleton_edges': econ_plan.skeleton_edges,
            'floor_power': sorted(econ_plan.floor_power_circuits),
            'floor_data': sorted(econ_plan.floor_data_ids),
            'floor_lighting': sorted(econ_plan.floor_lighting),
            'routed_dry': sorted(routed_dry_keys), 'fallback_dry': sorted(fallback_dry_keys),
            'decisions': econ_plan.decisions, 'crossovers': n_xo,
        },
        'timing': timer.timing, 'near': sorted({tuple(sorted(k)) for k, v in near_h.items() if v}),
        'over': sorted(k for k, v in over_v.items() if v),
    }
    return asm.pipes, info, asm.unrouted


def route_all_systems(
    case_data: dict[str, Any],
    arch: ArchModel,
    topo: MepTopology,
    *,
    water_route_mode: str = 'ceiling',
    requested_services: list[str] | None = None,
    drop_solver: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    """Route every requested system (electric floor-first, see the module docstring); returns (pipes, info,
    unrouted terminal ids)."""
    if not libavoid_available():
        raise RuntimeError('未找到本机编译的 libchinotto_avoid.dylib，请确认 Chinotto libavoid 绑定完整。')
    req = set(requested_services or ['cold', 'hot', 'power', 'data', 'lighting'])
    idx = ObstacleIndex(case_data, arch)
    explicit = [dict(p) for p in case_data.get('pipes') or []]
    custom_systems = {p.get('system') for p in explicit if p.get('status') == 'user_specified'}
    return _route_systems(case_data, arch, topo, idx, explicit, req, water_route_mode, custom_systems, drop_solver=drop_solver)
