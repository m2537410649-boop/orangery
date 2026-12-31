"""Chinotto v03 drop placement: anchors (where each outlet's riser runs and where its plenum stub starts), the
circuit trees, per-wall approach lanes, drop de-confliction with in-wall raised exits, and the lead-out guard in
front of box knockout rows.

Split out of router.route_all_systems() without any change of behaviour.
"""
from __future__ import annotations

import math
from typing import Any, Callable

import numpy as np
from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union

from .cpsat import cp_model, make_solver
from .geometry import ArchModel, embed_wall_chase
from .obstacles import ObstacleIndex
from .routekit import (
    BUS_PITCH,
    CLR,
    CORR_DEPTH,
    LANE_BASE,
    MARGIN,
    Anchor,
    Tree,
    _exit_path,
    _poly_dist,
    _pt_seg,
    _r4,
    _radius,
    _sep,
    _unit,
)
from .topology import CEILING_LIGHTS, MepTopology


class DropPlanner:
    """Places every outlet's riser (anchor) and builds the circuit trees that the plenum router connects."""

    def __init__(self, idx: ObstacleIndex, arch: ArchModel, topo: MepTopology):
        self.idx = idx
        self.arch = arch
        self.topo = topo
        self.anchors: dict[str, Anchor] = {}
        self.lamp_ids: set[str] = set()

    def make_anchor(self, t: dict[str, Any], system: str) -> Anchor:
        tid = t['id']
        if tid in self.anchors:
            return self.anchors[tid]
        p = [float(v) for v in t['p']]
        xy = (p[0], p[1])
        fx, fy = _unit(t.get('facing'))
        rm = self.arch.room_at(p[0], p[1])
        room = rm.name if rm else ''
        r = _radius(system)
        depth = CORR_DEPTH                     # provisional; the approach lane is assigned once all self.anchors exist
        if t.get('device_type') in CEILING_LIGHTS:
            a = Anchor(tid, p, xy, xy, (fx, fy), room=room)
            a.up = bool(rm is not None and not rm.has_ceiling)
            self.anchors[tid] = a
            return a
        if rm is not None and not rm.has_ceiling and not rm.is_bath and t.get('role') != 'source':
            mode = 'floor'
        else:
            mode = 'ceiling'
        fixture = str(t.get('fixture') or '')
        if fixture in self.idx.equipment:
            eq = next(b for b in self.idx.eq_boxes if b[0] == fixture)
            _, poly, bot, top = eq
            if p[2] >= top - 1e-6:          # knockout on the top face: rise straight up
                drop = xy
            else:                            # below / beside the box: leave its footprint toward the wall first
                ux, uy = (-fx, -fy) if (fx or fy) else (0.0, 1.0)
                drop = xy
                for k in range(2, 60):                # >= 20 mm exit: longer than OD/2 before the riser bend
                    cand = (xy[0] + ux * 0.01 * k, xy[1] + uy * 0.01 * k)
                    if poly.distance(Point(cand)) >= r + CLR + MARGIN:
                        drop = (_r4(cand[0]), _r4(cand[1]))
                        break
            corr = (_r4(drop[0] + fx * depth), _r4(drop[1] + fy * depth)) if (fx or fy) else drop
            a = Anchor(tid, p, drop, corr, (fx, fy), mode, room, depth=depth)
            if p[2] >= top - 1e-6 and (fx or fy):
                a.box = fixture
                # a box that is not recessed in a wall puts its knockout risers through the ceiling board
                hit = next((eid for eid, bpoly, level in self.idx.boards if level > p[2] and bpoly.distance(Point(drop)) < r + CLR), None)
                if hit:
                    a.conflict = f'设备 {fixture} 未嵌墙，顶面出线须穿吊顶板 {hit}（输入位置冲突）'
            self.anchors[tid] = a
            return a
        conflict = ''
        face = self.idx.wall_face(xy, fx, fy)
        # riser buried in the wall: centre >= r + plaster cover behind the face the outlet sits on
        d_min = max(0.035, (-self.idx.depth_behind(face, xy) + r + self.idx.COVER) / max(0.5, face[2] * fx + face[3] * fy)) if face else 0.035
        if mode == 'floor' and system in ('cold', 'hot'):
            drop = xy                          # balcony water rises exactly at the outlet (never above the finish floor)
        else:
            drop, _ = embed_wall_chase(self.arch, xy, t.get('facing'), is_ceiling_drop=True)
            for d in (d_min, d_min + 0.015, d_min + 0.03, d_min + 0.045, d_min + 0.06, d_min + 0.075):
                cand = (xy[0] - fx * d, xy[1] - fy * d) if (fx or fy) else xy
                if self.idx.clear_of_obstacles(cand, r, p[2], self.arch.wall_h):
                    drop = cand
                    break
        win = next(((wl, th, sl, hd) for wl, th, sl, hd in self.idx.windows
                    if wl.distance(Point(xy)) < th / 2 + 0.15 and 0.0 < wl.project(Point(xy)) < wl.length and p[2] < hd + r + CLR), None)
        if win is not None and mode != 'floor':
            wl, th, sl, hd = win
            if sl - 1e-6 <= p[2] <= hd + 1e-6:
                # input conflict: outlet inside the window opening height. Shortest possible connection: the
                # nearest wall-chase drop (no long run across the glazing); flagged for the designer.
                conflict = f'末端标高 {p[2]:.2f}m 落在窗洞范围内（窗台 {sl:.2f}–窗顶 {hd:.2f}m），只能就近落管'
                drop = (_r4(xy[0] - fx * d_min), _r4(xy[1] - fy * d_min)) if (fx or fy) else xy
                for d in (d_min, d_min + 0.01, d_min + 0.02, d_min + 0.03, d_min + 0.045, d_min + 0.065):   # deep enough to clear the ceiling board edge
                    cand = (_r4(xy[0] - fx * d), _r4(xy[1] - fy * d)) if (fx or fy) else xy
                    if all(poly.distance(Point(cand)) >= r + CLR + MARGIN for _, poly, _ in self.idx.boards):
                        drop = cand
                        break
            else:
                ends = [Point(wl.coords[0]), Point(wl.coords[-1])]
                t_along = wl.project(Point(xy))
                order = [0, 1] if t_along < wl.length / 2 else [1, 0]
                for e in order:
                    other = ends[1 - e]
                    ux, uy = ends[e].x - other.x, ends[e].y - other.y
                    n = math.hypot(ux, uy) or 1.0
                    cand = (ends[e].x + ux / n * (0.10 + r + MARGIN), ends[e].y + uy / n * (0.10 + r + MARGIN))
                    if self.idx.clear_of_obstacles(cand, r, p[2], self.arch.wall_h):
                        drop = cand
                        break
        z_top = self.arch.wall_h
        if not conflict and not self.idx.clear_of_obstacles(drop, r, p[2], z_top, exit_from=xy, exit_z=p[2]) and (fx or fy):
            tx, ty = fy, -fx
            for k in range(1, 25):
                done = False
                for sgn in (1, -1):
                    cand = (drop[0] + tx * 0.04 * k * sgn, drop[1] + ty * 0.04 * k * sgn)
                    if self.idx.clear_of_obstacles(cand, r, p[2], z_top, exit_from=xy, exit_z=p[2]):
                        drop = (_r4(cand[0]), _r4(cand[1]))
                        done = True
                        break
                if done:
                    break
        if not conflict and mode == 'ceiling' and t.get('role') != 'source' and not self.idx.clear_of_obstacles(drop, r, p[2], z_top, exit_from=xy, exit_z=p[2]) and rm is not None and not rm.is_bath:
            mode = 'floor'                     # no legal wall drop (e.g. open counter edge): feed through the screed
        if not (fx or fy):
            ux, uy = (rm.center[0] - drop[0], rm.center[1] - drop[1]) if rm else (0.0, 0.0)
            n = math.hypot(ux, uy) or 1.0
            fx, fy = ux / n, uy / n
        corr = (_r4(drop[0] + fx * depth), _r4(drop[1] + fy * depth))
        for eid, poly, bot, top in self.idx.eq_boxes:
            if eid != fixture and poly.distance(Point(xy)) < r + CLR and bot - r - CLR < p[2] < top + r + CLR:
                conflict = f'末端落在设备 {eid} 箱体范围内（输入位置冲突）'
        a = Anchor(tid, p, (_r4(drop[0]), _r4(drop[1])), corr, (fx, fy), mode, room, depth=depth)
        a.conflict = conflict or self.idx.off_wall(t)          # tag only: placement above is unchanged
        if face is not None and mode != 'floor':
            a.face, a.embed = face, r + self.idx.COVER
            a.max_embed = max(r + self.idx.COVER, self.idx.wall_thickness(face) - r - self.idx.COVER)
        self.anchors[tid] = a
        return a

    def build_trees(self, req: set[str], water_route_mode: str, custom_systems: set[Any]) -> list[Tree]:
        """One tree per circuit (power circuits, star data links, lighting feed / control groups, cold / hot)."""
        topo = self.topo
        lamp_ids = {t['id'] for t in topo.terminals if t.get('device_type') in CEILING_LIGHTS}
        self.lamp_ids = lamp_ids
        trees: list[Tree] = []
        if 'power' in req:
            for cid, (src, outs) in topo.power_circuits.items():
                if outs:
                    trees.append(Tree(f'P:{cid}', cid, 'power', self.make_anchor(src, 'power'), [self.make_anchor(o, 'power') for o in outs]))
                    meta = topo.circuit_meta.get(cid) or {}
                    for o in outs:
                        trees[-1].labels[o['id']] = f"{meta.get('label', '强电回路')}（{meta.get('wire_spec', '')}）"
        if 'data' in req:
            for i, (src, out) in enumerate(topo.data_links, start=1):
                tr = Tree(f'D:{i:02d}', 'DT-01', 'data', self.make_anchor(src, 'data'), [self.make_anchor(out, 'data')])
                tr.ids[out['id']] = f'DT-01-{i:02d}'
                tr.labels[out['id']] = '弱电星型单管（CAT6 · 吊顶平行总线）'
                trees.append(tr)
        lt_seq = [0]
        if 'lighting' in req and topo.lighting_source is not None:
            src = topo.lighting_source
            sw_targets = [g.switch for g in topo.lighting_groups]
            if sw_targets:
                tr = Tree('L:feed', 'LT-01', 'lighting', self.make_anchor(src, 'lighting'), [self.make_anchor(s, 'lighting') for s in sw_targets], walk='light')
                for s in sw_targets:
                    lt_seq[0] += 1
                    tr.ids[s['id']] = f'LT-01-S{lt_seq[0]:02d}'
                    tr.labels[s['id']] = f"照明火线进线：配电箱 → {s.get('use') or s['id']}"
                trees.append(tr)
            for g in topo.lighting_groups:
                if not g.lights:
                    continue
                sw = g.switch
                base = self.make_anchor(sw, 'lighting')
                tx, ty = base.facing[1], -base.facing[0]
                ctrl_drop = (_r4(base.drop[0] + tx * 0.042), _r4(base.drop[1] + ty * 0.042))
                for off_c in (0.042, -0.042, 0.08, -0.08, 0.12, -0.12):
                    cand_c = (_r4(base.drop[0] + tx * off_c), _r4(base.drop[1] + ty * off_c))
                    if self.idx.clear_of_obstacles(cand_c, _radius('lighting'), base.p[2], self.arch.wall_h, exit_from=(base.p[0], base.p[1]), exit_z=base.p[2]):
                        ctrl_drop = cand_c
                        break
                ctrl = Anchor(f"{sw['id']}#ctrl", base.p, ctrl_drop,
                              (_r4(ctrl_drop[0] + base.facing[0] * base.depth), _r4(ctrl_drop[1] + base.facing[1] * base.depth)),
                              base.facing, 'ceiling', base.room, depth=base.depth)
                tr = Tree(f"L:{sw['id']}", 'LT-01', 'lighting', ctrl, [self.make_anchor(lt, 'lighting') for lt in g.lights], walk='light')
                for lt in g.lights:
                    lt_seq[0] += 1
                    tr.ids[lt['id']] = f'LT-01-L{lt_seq[0]:02d}'
                    tr.labels[lt['id']] = f"照明控制回路：{sw.get('use') or sw['id']} → {lt.get('use') or lt['id']}"
                trees.append(tr)
            if topo.orphan_lights:
                tr = Tree('L:orphan', 'LT-01', 'lighting', self.make_anchor(src, 'lighting'), [self.make_anchor(lt, 'lighting') for lt in topo.orphan_lights], walk='light')
                for lt in topo.orphan_lights:
                    lt_seq[0] += 1
                    tr.ids[lt['id']] = f'LT-01-L{lt_seq[0]:02d}'
                    tr.labels[lt['id']] = f"照明支路：{lt.get('use') or lt['id']}"
                trees.append(tr)
        for sys_name, asset, circuit in (('cold', 'CW', topo.cold_circuit), ('hot', 'HW', topo.hot_circuit)):
            if sys_name in req and circuit is not None and not (water_route_mode == 'custom-only' and sys_name in custom_systems):
                src, outs = circuit
                tr = Tree(f'W:{asset}', asset, sys_name, self.make_anchor(src, sys_name), [self.make_anchor(o, sys_name) for o in outs])
                for o in outs:
                    tr.labels[o['id']] = f"吊顶给水（{o.get('use') or o['id']}）"
                trees.append(tr)
        return trees

    def assign_lanes(self, trees: list[Tree]) -> None:
        # Approach lanes: anchors of different circuits on the same wall (same facing, within 1.5 m along it) get
        # distinct lanes (greedy colouring), so their runs along that wall are one bus pitch apart instead of sharing
        # one approach line that libavoid cannot nudge (its end points are fixed).
        wall_anchors: list[tuple[Anchor, str]] = []
        seen_lane: set[int] = set()
        for tr in trees:
            for a in [tr.root, *tr.targets]:
                if id(a) in seen_lane or a.tid in self.lamp_ids or a.mode != 'ceiling' or not any(a.facing):
                    continue
                seen_lane.add(id(a))
                wall_anchors.append((a, tr.asset))
        wall_anchors.sort(key=lambda e: (e[0].drop[0], e[0].drop[1]))
        lane_idx: dict[int, int] = {}
        for k, (a, asset) in enumerate(wall_anchors):
            taken = set()
            for b, asset_b in wall_anchors[:k]:
                if asset_b == asset or a.facing[0] * b.facing[0] + a.facing[1] * b.facing[1] < 0.99:
                    continue
                dx, dy = b.drop[0] - a.drop[0], b.drop[1] - a.drop[1]
                normal = abs(dx * a.facing[0] + dy * a.facing[1])
                along = abs(dx * a.facing[1] - dy * a.facing[0])
                if normal < 0.25 and along < 1.5:
                    taken.add(lane_idx[id(b)])
            lane = next(n for n in range(64) if n not in taken)
            lane_idx[id(a)] = lane
            a.depth = round(LANE_BASE + BUS_PITCH * lane, 4)
            a.corr = (_r4(a.drop[0] + a.facing[0] * a.depth), _r4(a.drop[1] + a.facing[1] * a.depth))

    def _collect_owners(self, trees: list[Tree]) -> list[tuple[Anchor, str, float]]:
        owners: list[tuple[Anchor, str, float]] = []
        seen_ids: set[str] = set()
        for tr in trees:
            for a in [tr.root, *tr.targets]:
                if a.tid in seen_ids or a.tid in self.lamp_ids or a.mode == 'feed':
                    continue
                seen_ids.add(a.tid)
                owners.append((a, tr.asset, _radius(tr.system)))
        # shortest exit first: the outlet nearest its chase keeps the nearest drop, later ones go deeper / beside it
        # stacked outlets (same spot, different heights): the higher one first - a lower riser can step around the
        # higher exit, but a higher exit cannot pass a lower riser that already sits on its line
        owners.sort(key=lambda o: (round(abs(o[0].p[0] - o[0].drop[0]) + abs(o[0].p[1] - o[0].drop[1]), 1), -o[0].p[2]))
        return owners

    @staticmethod
    def _anchor_span(a: Anchor, dz: float) -> tuple[float, float]:
        return (-1.0, a.p[2]) if a.mode == 'floor' else (a.p[2] + dz, 9.0)

    @classmethod
    def _pair_conflict(
        cls,
        a: Anchor, xy_a: tuple[float, float], dz_a: float, ex_a: list, ra: float,
        b: Anchor, xy_b: tuple[float, float], dz_b: float, ex_b: list, rb: float,
    ) -> int:
        """0 = clear; 1 = plenum lead-in passes another riser; 2 = risers / exits collide."""
        s_ = _sep(ra, rb) + 0.004
        reach_a = abs(a.p[0] - xy_a[0]) + abs(a.p[1] - xy_a[1]) + a.depth
        reach_b = abs(b.p[0] - xy_b[0]) + abs(b.p[1] - xy_b[1]) + b.depth
        dd = math.dist(xy_a, xy_b)
        if dd > reach_a + reach_b + s_ + 1e-6:
            return 0
        ez_a, ez_b = a.p[2] + dz_a, b.p[2] + dz_b
        lo_a, hi_a = cls._anchor_span(a, dz_a)
        lo_b, hi_b = cls._anchor_span(b, dz_b)
        if dd < s_ and lo_a < hi_b + s_ and lo_b < hi_a + s_:
            return 2
        if abs(ez_a - ez_b) < s_ and _poly_dist(ex_a, ex_b) < s_:
            return 2
        if lo_b - s_ < ez_a < hi_b + s_ and _poly_dist(ex_a, [xy_b]) < s_:
            return 2
        if lo_a - s_ < ez_b < hi_a + s_ and _poly_dist(ex_b, [xy_a]) < s_:
            return 2
        if dz_a != 0.0:
            rlo_a, rhi_a = min(a.p[2], ez_a), max(a.p[2], ez_a)
            if rlo_a - s_ < ez_b < rhi_a + s_ and _poly_dist(ex_b, [(a.p[0], a.p[1])]) < s_:
                return 2
            if lo_b < rhi_a + s_ and rlo_a < hi_b + s_ and math.dist((a.p[0], a.p[1]), xy_b) < s_:
                return 2
        if dz_b != 0.0:
            rlo_b, rhi_b = min(b.p[2], ez_b), max(b.p[2], ez_b)
            if rlo_b - s_ < ez_a < rhi_b + s_ and _poly_dist(ex_a, [(b.p[0], b.p[1])]) < s_:
                return 2
            if lo_a < rhi_b + s_ and rlo_b < hi_a + s_ and math.dist((b.p[0], b.p[1]), xy_a) < s_:
                return 2
        if a.mode != 'floor' and b.mode != 'floor':
            if any(a.facing) and _pt_seg(xy_b, xy_a, (xy_a[0] + a.facing[0] * a.depth, xy_a[1] + a.facing[1] * a.depth)) < s_:
                return 1
            if any(b.facing) and _pt_seg(xy_a, xy_b, (xy_b[0] + b.facing[0] * b.depth, xy_b[1] + b.facing[1] * b.depth)) < s_:
                return 1
        return 0

    def _generate_drop_candidates(
        self, a: Anchor, ra: float, static_nbs: list[tuple[Anchor, str, float]], exit_pts_fn,
    ) -> list[tuple[tuple[float, float], float, int, list]]:
        """Pre-generate obstacle-clear (cand_xy, exit_dz, cost, exit_pts) within real wall embed limits."""
        ex0 = exit_pts_fn(a, a.drop)
        if not any(a.facing):
            return [(a.drop, 0.0, 0, ex0)]

        # Check static neighbors + obstacles on candidate
        def static_score(xy: tuple[float, float], dz: float, ex: list) -> int:
            soft = 0
            for b, _, rb in static_nbs:
                sc = self._pair_conflict(a, xy, dz, ex, ra, b, b.drop, b.exit_dz, exit_pts_fn(b, b.drop), rb)
                if sc == 2:
                    return 2
                if sc == 1:
                    soft = 1
            return soft

        tx, ty = a.facing[1], -a.facing[0]
        dz_choices = (0.0, 0.06, 0.12) if a.mode == 'ceiling' else (0.0,)
        depths = (0.0, 0.02, -0.02, 0.04, -0.04, 0.06, -0.06, 0.08, 0.10, 0.12, 0.15)
        k_steps = (0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 18, 22, 26, 30, 35, 40, 46, 52, 58, 64)
        k_dz_steps = (0, 1, 2, 3, 4, 6, 8, 12, 16, 20)

        cands: list[tuple[tuple[float, float], float, int, list]] = []
        seen_c: set[tuple[tuple[float, float], float]] = set()
        for dz in dz_choices:
            dz_pen = 0 if dz == 0.0 else (2000 if dz <= 0.07 else 4000)
            max_for_dz = 32 if dz == 0.0 else 8
            added = 0
            for k in (k_steps if dz == 0.0 else (0, 2, 4, 6, 8, 12)):
                for sgn in ((1, -1) if k else (1,)):
                    per_ks = 0
                    limit_ks = 2 if k <= 8 else 1
                    for depth in (depths if k <= 12 else depths[:7]):
                        cand = (_r4(a.drop[0] + tx * 0.01 * k * sgn - a.facing[0] * depth),
                                _r4(a.drop[1] + ty * 0.01 * k * sgn - a.facing[1] * depth))
                        if (cand, dz) in seen_c:
                            continue
                        if a.face is not None and not (a.embed - 1e-6 <= self.idx.depth_behind(a.face, cand) <= a.max_embed + 1e-6):
                            continue
                        if a.face is None and depth < 0.0 and ((a.p[0] - cand[0]) * a.facing[0] + (a.p[1] - cand[1]) * a.facing[1]) < 0.025:
                            continue
                        ex = exit_pts_fn(a, cand)
                        sc_stat = static_score(cand, dz, ex)
                        if sc_stat == 2:
                            continue
                        ez_v = a.p[2] + dz
                        if not self.idx.clear_of_obstacles(cand, ra, ez_v, self.arch.wall_h, exit_from=(a.p[0], a.p[1]), exit_z=ez_v):
                            continue
                        seen_c.add((cand, dz))
                        slide_cost = k * 10 + int(round(abs(depth) * 1000)) + (1000 if sc_stat == 1 else 0) + dz_pen
                        cands.append((cand, dz, slide_cost, ex))
                        added += 1
                        per_ks += 1
                        if per_ks >= (limit_ks if dz == 0.0 else 1) or added >= max_for_dz:
                            break
                    if added >= max_for_dz:
                        break
                if added >= max_for_dz:
                    break

        if (a.drop, 0.0) not in seen_c:
            # Always keep original drop as last-resort fallback if no obstacle-clear alternative succeeds.
            cands.append((a.drop, 0.0, 50000 if cands else 0, ex0))
        return cands

    @staticmethod
    def _candidate_bounds(anchor, candidates):
        """Plan envelopes of every segment tested by _pair_conflict, including the lead-in and riser."""
        bounds = []
        fx, fy = anchor.facing
        for xy, _, _, exit_points in candidates:
            lead = (xy[0] + fx * anchor.depth, xy[1] + fy * anchor.depth)
            xs, ys = zip(anchor.p[:2], xy, lead, *exit_points)
            bounds.append((min(xs), min(ys), max(xs), max(ys)))
        return np.asarray(bounds, dtype=float).reshape(-1, 4).T

    def _solve_drop_component(
        self,
        comp: list[int],
        owners: list[tuple[Anchor, str, float]],
        cands_by_idx: dict[int, list[tuple[tuple[float, float], float, int, list]]],
    ) -> dict[int, tuple[tuple[float, float], float]] | None:
        """Joint CP-SAT selection for one connected component of crowded anchors."""
        edges: list[tuple[int, int, list[tuple[int, int, int]]]] = []
        # Expanded disjoint bounding boxes cannot clash. Test borderline pairs with the original 3-D rules.
        bounds = {u: self._candidate_bounds(owners[u][0], cands_by_idx[u]) for u in comp}
        for pos, u in enumerate(comp):
            a, asset_a, ra = owners[u]
            cu = cands_by_idx[u]
            for v in comp[pos + 1:]:
                b, asset_b, rb = owners[v]
                if asset_a == asset_b:
                    continue
                cv = cands_by_idx[v]
                gap = _sep(ra, rb) + 0.004 + 1e-9
                x0, y0, x1, y1 = bounds[u][:, :, None]
                X0, Y0, X1, Y1 = bounds[v]
                near = (x0 <= X1 + gap) & (x1 + gap >= X0) & (y0 <= Y1 + gap) & (y1 + gap >= Y0)
                conflicts = []
                for c1, c2 in zip(*np.nonzero(near)):
                    xy1, dz1, _, ex1 = cu[c1]
                    xy2, dz2, _, ex2 = cv[c2]
                    sc = self._pair_conflict(a, xy1, dz1, ex1, ra, b, xy2, dz2, ex2, rb)
                    if sc:
                        conflicts.append((int(c1), int(c2), sc))
                if conflicts:
                    edges.append((u, v, conflicts))

        def run_cpsat(hard_constraints: bool) -> dict[int, tuple[tuple[float, float], float]] | None:
            model = cp_model.CpModel()
            x = {u: [model.NewBoolVar(f'x_{u}_{c}') for c in range(len(cands_by_idx[u]))] for u in comp}
            for u in comp:
                model.AddExactlyOne(x[u])
            obj_terms = [cost * x[u][c] for u in comp for c, (_, _, cost, _) in enumerate(cands_by_idx[u]) if cost]
            for u, v, conflicts in edges:
                has_soft = any(sc == 1 for _, _, sc in conflicts)
                soft_var = model.NewBoolVar(f's_{u}_{v}') if has_soft else None
                if soft_var is not None:
                    obj_terms.append(3000 * soft_var)
                for c1, c2, sc in conflicts:
                    if sc == 2:
                        if hard_constraints:
                            model.Add(x[u][c1] + x[v][c2] <= 1)
                        else:
                            hv = model.NewBoolVar(f'h_{u}_{v}_{c1}_{c2}')
                            model.Add(x[u][c1] + x[v][c2] - 1 <= hv)
                            obj_terms.append(100000 * hv)
                    elif sc == 1 and soft_var is not None:
                        model.AddBoolOr([x[u][c1].Not(), x[v][c2].Not(), soft_var])
            model.Minimize(sum(obj_terms))
            # calibrated on the 140-case stress set: solves prove OPTIMAL/INFEASIBLE within 0.05 units and every case
            # routed identically at budgets 0.1 and 0.25 -- 0.1 is the cheaper of the two.
            solver = make_solver(0.1)
            if solver.Solve(model) not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                return None
            out: dict[int, tuple[tuple[float, float], float]] = {}
            for u in comp:
                chosen = next(c for c, bv in enumerate(x[u]) if solver.BooleanValue(bv))
                xy, dz, _, _ = cands_by_idx[u][chosen]
                out[u] = (xy, dz)
            return out

        sol = run_cpsat(hard_constraints=True)
        return sol if sol is not None else run_cpsat(hard_constraints=False)

    def _deconflict_joint(self, trees: list[Tree]) -> None:
        """Joint CP-SAT channel solver over connected components of interfering anchors on shared walls."""
        owners = self._collect_owners(trees)
        n = len(owners)
        if n < 2:
            return
        _exit_pts_cache: dict[tuple, list] = {}

        def exit_pts(a: Anchor, drop: tuple[float, float]) -> list:
            key = (a.tid, drop)
            if key not in _exit_pts_cache:
                _exit_pts_cache[key] = _exit_path((a.p[0], a.p[1]), drop, a.facing)
            return _exit_pts_cache[key]

        init_ex = [exit_pts(a, a.drop) for a, _, _ in owners]
        adj: list[list[int]] = [[] for _ in range(n)]
        init_bad: set[int] = set()
        for i in range(n):
            a, asset_a, ra = owners[i]
            reach_a = abs(a.p[0] - a.drop[0]) + abs(a.p[1] - a.drop[1]) + a.depth
            for j in range(i + 1, n):
                b, asset_b, rb = owners[j]
                if asset_a == asset_b:
                    continue
                if a.box and b.box and a.box == b.box:
                    continue
                reach_b = abs(b.p[0] - b.drop[0]) + abs(b.p[1] - b.drop[1]) + b.depth
                if math.dist(a.drop, b.drop) > 0.65 + reach_a + reach_b + _sep(ra, rb) + 0.08:
                    continue
                sc = self._pair_conflict(a, a.drop, a.exit_dz, init_ex[i], ra, b, b.drop, b.exit_dz, init_ex[j], rb)
                if sc > 0:
                    init_bad.add(i)
                    init_bad.add(j)
                if sc > 0 or math.dist(a.drop, b.drop) <= 0.22 + _sep(ra, rb):
                    adj[i].append(j)
                    adj[j].append(i)
        if not init_bad:
            return

        visited = [False] * n
        for i in range(n):
            if visited[i] or i not in init_bad:
                continue
            comp: list[int] = []
            stack = [i]
            visited[i] = True
            while stack:
                u = stack.pop()
                comp.append(u)
                for v in adj[u]:
                    if not visited[v]:
                        visited[v] = True
                        stack.append(v)
            if not any(u in init_bad for u in comp):
                continue
            comp_set = set(comp)
            cands_by_idx: dict[int, list[tuple[tuple[float, float], float, int, list]]] = {}
            for u in comp:
                a, asset_a, ra = owners[u]
                reach_u = abs(a.p[0] - a.drop[0]) + abs(a.p[1] - a.drop[1]) + 0.80 + a.depth
                static_nbs = [
                    owners[j] for j in range(n)
                    if j not in comp_set and owners[j][1] != asset_a
                    and not (a.box and owners[j][0].box and a.box == owners[j][0].box)
                    and math.dist(a.drop, owners[j][0].drop) <= reach_u + abs(owners[j][0].p[0] - owners[j][0].drop[0]) + abs(owners[j][0].p[1] - owners[j][0].drop[1]) + owners[j][0].depth + 0.08
                ]
                cands_by_idx[u] = self._generate_drop_candidates(a, ra, static_nbs, exit_pts)
            sol = self._solve_drop_component(sorted(comp), owners, cands_by_idx)
            if not sol:
                continue
            for u, (xy, dz) in sol.items():
                a = owners[u][0]
                a.exit_dz = dz
                a.drop = xy
                a.corr = (_r4(xy[0] + a.facing[0] * a.depth), _r4(xy[1] + a.facing[1] * a.depth))

    def deconflict(self, trees: list[Tree], *, solver: str | None = None) -> None:
        name = solver or DEFAULT_DROP_SOLVER
        if name not in DROP_SOLVERS:
            raise ValueError(f'Unknown drop solver: {name!r}')
        DROP_SOLVERS[name](self, trees)

    def knockout_guards(self) -> tuple[list[tuple[float, float, float, float]], Any]:
        """Knockout rows: every riser leaves the box face perpendicular to the wall (river-style fan-out). libavoid
        ignores direction flags on free points, so the lead-out strip in front of the row is an obstacle: no
        plenum run may turn back along the row and pass the neighbouring risers."""
        guard_rects: list[tuple[float, float, float, float]] = []
        rows: dict[str, list[Anchor]] = {}
        for a in self.anchors.values():
            if a.box:
                rows.setdefault(a.box, []).append(a)
        for eid, row in rows.items():
            fx, fy = row[0].facing
            xs = [a.drop[0] for a in row]
            ys = [a.drop[1] for a in row]
            dmin = min(a.depth for a in row) - 0.03
            if abs(fy) >= abs(fx):
                y_row, y_end = ys[0], ys[0] + fy * dmin
                guard_rects.append((min(xs) - 0.03, min(y_row, y_end), max(xs) + 0.03, max(y_row, y_end)))
            else:
                x_row, x_end = xs[0], xs[0] + fx * dmin
                guard_rects.append((min(x_row, x_end), min(ys) - 0.03, max(x_row, x_end), max(ys) + 0.03))
        guard_geom = unary_union([box(*g) for g in guard_rects]) if guard_rects else Polygon()
        return guard_rects, guard_geom


DropSolver = Callable[['DropPlanner', list[Tree]], None]

DROP_SOLVERS: dict[str, DropSolver] = {
    'joint': DropPlanner._deconflict_joint,
}
DEFAULT_DROP_SOLVER = 'joint'
