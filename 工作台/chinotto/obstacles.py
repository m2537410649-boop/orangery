"""Chinotto v03 obstacle index: fixed obstacles of a case (headers, equipment boxes, columns, ceiling boards,
windows, existing drains) with AABB caches for riser / drop placement, plus wall-face geometry queries.

Split out of router.route_all_systems() without any change of behaviour.
"""
from __future__ import annotations

from typing import Any

import numpy as np
import shapely
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from .audit import _elements as audit_elements
from .geometry import ArchModel
from .routekit import CLR, MARGIN
from .topology import CEILING_LIGHTS


class ObstacleIndex:
    """Everything a vertical riser / in-wall exit must keep clear of, queried by `clear_of_obstacles`."""

    COVER = 0.015                              # plaster cover over a conduit / pipe buried in a wall chase

    def __init__(self, case_data: dict[str, Any], arch: ArchModel):
        self.arch = arch
        self.equipment = {str(e['id']): e for e in case_data.get('equipment') or [] if e.get('id') and e.get('p') and e.get('size')}
        self.eq_boxes = []
        for e in self.equipment.values():
            (x, y, z), (w, d, h) = e['p'], e['size']
            self.eq_boxes.append((str(e['id']), box(x - w / 2, y - d / 2, x + w / 2, y + d / 2), z - h / 2, z + h / 2))
        self.headers = [(hid, poly, bot, top) for hid, poly, bot, top in self.arch.header_polys]
        self.drains_2d = []
        self.drains_3d = []
        for ep in [dict(p) for p in case_data.get('pipes') or []]:
            if ep.get('system') == 'drain' and len(ep.get('points') or []) >= 2:
                r_d = (float(ep.get('outer_mm') or 50) / 2000.0) + float(ep.get('insulation_mm') or 0) / 1000.0
                geom_d = LineString([q[:2] for q in ep['points']]) if len({tuple(q[:2]) for q in ep['points']}) > 1 else Point(ep['points'][0][:2])
                zs_d = [float(q[2]) for q in ep['points']]
                self.drains_2d.append((geom_d, r_d))
                self.drains_3d.append((geom_d, r_d, min(zs_d), max(zs_d)))
        self.elements = audit_elements(case_data)
        self.boards = [(eid, poly, z1) for kind, eid, poly, z0, z1 in self.elements if kind == '吊頂']
        self.windows = []
        for w in case_data.get('windows') or []:
            if w.get('a') and w.get('b') and w.get('sill') is not None and w.get('head') is not None:
                self.windows.append((LineString([w['a'], w['b']]), float(w.get('thick') or 0.24), float(w['sill']), float(w['head'])))
        self.window_rects = [(wl.buffer(thick / 2, cap_style=2), sill, head) for wl, thick, sill, head in self.windows]
        for g in [poly for _, poly, _, _ in self.headers] + [poly for _, poly, _, _ in self.eq_boxes] + [poly for _, poly in self.arch.column_polys] + [poly for _, poly, _ in self.boards] + [g for g, _, _ in self.window_rects]:
            shapely.prepare(g)

        self.headers_b = [(hid, poly, bot, top, poly.bounds) for hid, poly, bot, top in self.headers]
        self.eq_boxes_b = [(eid, poly, bot, top, poly.bounds) for eid, poly, bot, top in self.eq_boxes]
        self.col_polys_b = [(cid, poly, poly.bounds) for cid, poly in self.arch.column_polys]
        self.boards_b = [(eid, poly, level, poly.bounds) for eid, poly, level in self.boards]
        self.wrects_b = [(wrect, sill, head, wrect.bounds) for wrect, sill, head in self.window_rects]
        self.drains_3d_b = [(dl, dr, d_lo, d_hi, dl.bounds) for dl, dr, d_lo, d_hi in self.drains_3d]
        self._wall_ref = unary_union([LineString([a, b]) for a, b in self.arch.wall_lines]
                                     + [LineString([o['a'], o['b']]) for o in self.arch.openings if o.get('a') and o.get('b')])
        if not self._wall_ref.is_empty:
            shapely.prepare(self._wall_ref)
        self._wl = np.asarray([[a[0], a[1], b[0], b[1]] for a, b in self.arch.wall_lines], dtype=float).reshape(-1, 4)

    def clear_of_obstacles(self, xy: tuple[float, float], r: float, z0: float, z1: float, *, exit_from: tuple[float, float] | None = None, exit_z: float = 0.0, check_boards: bool = True) -> bool:
        px, py = xy
        pt = Point(px, py)
        lo, hi = min(z0, z1), max(z0, z1)
        need = r + CLR + MARGIN
        ex_line = None
        if exit_from is not None:
            ex0, ex1 = (exit_from[0], px) if exit_from[0] <= px else (px, exit_from[0])
            ey0, ey1 = (exit_from[1], py) if exit_from[1] <= py else (py, exit_from[1])
        for _, poly, bot, top, (bx0, by0, bx1, by1) in self.headers_b:
            if hi > bot - need and lo < top + need and bx0 - need <= px <= bx1 + need and by0 - need <= py <= by1 + need and poly.distance(pt) < need:
                return False
        for _, poly, bot, top, (bx0, by0, bx1, by1) in self.eq_boxes_b:
            if hi > bot - need and lo < top + need and bx0 - need <= px <= bx1 + need and by0 - need <= py <= by1 + need and poly.distance(pt) < need:
                return False
            if exit_from is not None and bot - need < exit_z < top + need and bx1 + need >= ex0 and bx0 - need <= ex1 and by1 + need >= ey0 and by0 - need <= ey1:
                if ex_line is None:
                    ex_line = LineString([exit_from, xy])
                if ex_line.distance(poly) < need:
                    return False
        for _, poly, (bx0, by0, bx1, by1) in self.col_polys_b:
            if bx0 - need <= px <= bx1 + need and by0 - need <= py <= by1 + need and poly.distance(pt) < need:
                return False
        if check_boards:
            for _, poly, level, (bx0, by0, bx1, by1) in self.boards_b:
                if hi > level - 0.02 - need and lo < level + need and bx0 - need <= px <= bx1 + need and by0 - need <= py <= by1 + need and poly.distance(pt) < need:
                    return False
        for wrect, sill, head, (bx0, by0, bx1, by1) in self.wrects_b:
            if hi > sill - need and lo < head + need and bx0 - need <= px <= bx1 + need and by0 - need <= py <= by1 + need and wrect.distance(pt) < need:
                return False
        for dl, dr, d_lo, d_hi, (bx0, by0, bx1, by1) in self.drains_3d_b:
            dneed = dr + r + CLR + MARGIN
            if hi > d_lo - dneed and lo < d_hi + dneed:
                if bx0 - dneed <= px <= bx1 + dneed and by0 - dneed <= py <= by1 + dneed and dl.distance(pt) < dneed:
                    return False
                if exit_from is not None and d_lo - dneed < exit_z < d_hi + dneed and bx1 + dneed >= ex0 and bx0 - dneed <= ex1 and by1 + dneed >= ey0 and by0 - dneed <= ey1:
                    if ex_line is None:
                        ex_line = LineString([exit_from, xy])
                    if ex_line.distance(dl) < dneed:
                        return False
        return True

    # Wall-mounted outlets must sit on a wall: farther than the concealment wall zone (0.13 m) from every wall line
    # and opening, no concealed connection exists at outlet height -> traced as an input-position conflict.
    def off_wall(self, t: dict[str, Any]) -> str:
        if self._wall_ref.is_empty or t.get('device_type') in CEILING_LIGHTS or t.get('role') == 'source' or str(t.get('fixture') or '') in self.equipment:
            return ''
        d = self._wall_ref.distance(Point(float(t['p'][0]), float(t['p'][1])))
        return f'末端距最近墙线 {d:.2f}m，不在墙上（输入位置冲突，无法暗敷）' if d > 0.13 else ''

    def wall_face(self, xy: tuple[float, float], fx: float, fy: float):
        """Nearest wall line parallel to the outlet's wall (within 0.15 m): (point on it, unit normal toward the room)."""
        if not len(self._wl) or not (fx or fy):
            return None
        A, B = self._wl[:, :2], self._wl[:, 2:]
        AB = B - A
        L2 = (AB ** 2).sum(1)
        ok = L2 > 1e-8
        t_ = np.clip(((np.asarray(xy) - A) * AB).sum(1) / np.where(ok, L2, 1.0), 0.0, 1.0)
        Q = A + AB * t_[:, None]
        d = np.hypot(Q[:, 0] - xy[0], Q[:, 1] - xy[1])
        L = np.sqrt(np.where(ok, L2, 1.0))
        par = np.abs(AB[:, 0] * fy - AB[:, 1] * fx) / L > 0.95          # line runs along the outlet's wall
        d = np.where(ok & par, d, np.inf)
        k = int(np.argmin(d))
        if not np.isfinite(d[k]) or d[k] > 0.15:
            return None
        nx, ny = -AB[k, 1] / L[k], AB[k, 0] / L[k]
        if nx * fx + ny * fy < 0:
            nx, ny = -nx, -ny
        return (float(Q[k, 0]), float(Q[k, 1]), float(nx), float(ny))

    @staticmethod
    def depth_behind(face, xy: tuple[float, float]) -> float:
        return (face[0] - xy[0]) * face[2] + (face[1] - xy[1]) * face[3]

    def wall_thickness(self, face) -> float:
        """Distance from a face to the parallel wall line behind it (the other face), 0.12 m when none is found."""
        if not len(self._wl):
            return 0.12
        fx0, fy0, nx, ny = face
        A, B = self._wl[:, :2], self._wl[:, 2:]
        AB = B - A
        L = np.hypot(AB[:, 0], AB[:, 1])
        ok = L > 1e-6
        par = ok & (np.abs(AB[:, 0] * nx + AB[:, 1] * ny) / np.where(ok, L, 1.0) < 0.05)
        mid = (A + B) / 2
        behind = (fx0 - mid[:, 0]) * nx + (fy0 - mid[:, 1]) * ny            # distance behind the face, along -n
        t_ = ((np.asarray([fx0, fy0]) - A) * AB).sum(1) / np.where(ok, L * L, 1.0)
        along = (t_ > -0.05) & (t_ < 1.05)                                   # the line actually spans the face point
        cand = behind[par & along & (behind > 0.03) & (behind < 0.5)]
        return float(cand.min()) if len(cand) else 0.12
