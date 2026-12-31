"""Minimal Citrange Geometry Kernel: Planar Polygonization + Box-Interior Semantic Recognition.

Instead of fragile pairwise rectangle heuristics that miss corner pillars, 45-degree bay windows,
L-shaped corner windows, and 2-line corner flues, this kernel:
  1. Takes Calamansi's clean semantic lines (wall / window / flue) + mild endpoint snapping (~18 mm).
  2. Runs `shapely.ops.polygonize` to extract EVERY exact millimeter-accurate closed face (box) in the plan.
  3. Inspects EACH closed box's boundary AI votes + interior CAD contents (HATCH fill, parallel glass panes,
     diagonal X cross-lines, wall thickness, column footprint) to classify it unambiguously into:
       - Load-bearing wall/column (`wall-load`, solid=True)
       - Partition wall (`wall-partition`, solid=True)
       - Column / wall pier (`column`, solid=True)
       - Exact straight / L-shaped / 45-deg / curved window band (`window`, solid=True)
       - Exact flue / shaft (`flue`, solid=True)
  4. Feeds Calamansi's clean structure into `plan.read()` for watertight room enclosure + net clear area
     (strictly subtracting all filled walls, columns, glazing & flues) + native dashed beams + Clementine naming.
"""
from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from shapely import make_valid, set_precision, unary_union as _grid_union
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union

import cad
import plan
from beam_recognition import detect_beams
from bearing import WALL_GRID, hatch_cores, solid_fills
from features import AC_OUTDOOR
from home_rules import in_group, room_kind

_WALL_CLS = {0, 1}
_DOOR_CLS = {3, 4, 5, 6}
_WIN_CLS = {7}
_OPEN_CLS = {8}
_FLUE_CLS = {12}
LIFT_NAME = '电梯井'


def _clean_polys(geom, min_area: float = 100.0) -> list[Polygon]:
    if geom is None or geom.is_empty:
        return []
    out: list[Polygon] = []
    queue = [make_valid(geom)]
    while queue:
        g = queue.pop(0)
        if g.geom_type == 'Polygon':
            if g.area >= min_area:
                out.append(g)
        elif g.geom_type in ('MultiPolygon', 'GeometryCollection'):  # a repaired spike nests a MultiPolygon in a collection
            queue[:0] = list(g.geoms)
    return out


def _poly_pts(poly: Polygon) -> list[list[float]]:
    return [[round(x, 1), round(y, 1)] for x, y in list(poly.exterior.coords)[:-1]]


def _poly_holes(poly: Polygon) -> list[list[list[float]]]:
    return [[[round(x, 1), round(y, 1)] for x, y in list(r.coords)[:-1]] for r in poly.interiors]


def _extend_line(ls: LineString, ext_mm: float = 160.0) -> LineString:
    coords = list(ls.coords)
    if len(coords) < 2:
        return ls
    (x0, y0), (x1, y1) = coords[0], coords[-1]
    L = math.hypot(x1 - x0, y1 - y0)
    if L < 1.0:
        return ls
    ux, uy = (x1 - x0) / L, (y1 - y0) / L
    return LineString([(x0 - ux * ext_mm, y0 - uy * ext_mm), (x1 + ux * ext_mm, y1 + uy * ext_mm)])


def _clean_room_outline(poly: Polygon, wall_solids: Any) -> Polygon:
    """Remove tiny raster/jamb micro-ears, micro-notches, and stacked double vertices (<= 95mm)
    from a room polygon without disturbing real architectural corners, alcoves, or 45-deg walls.
    """
    if poly.is_empty or poly.geom_type != 'Polygon':
        return poly
    cur = poly.simplify(1.5, preserve_topology=True)
    if cur.geom_type != 'Polygon':
        cur = poly

    for _pass in range(4):
        pts = list(cur.exterior.coords)[:-1]
        n = len(pts)
        if n < 5:
            break
        changed = False
        for i in range(n):
            p0 = pts[(i - 1) % n]
            p1 = pts[i]
            p2 = pts[(i + 1) % n]
            p3 = pts[(i + 2) % n]
            l0 = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
            l1 = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            l2 = math.hypot(p3[0] - p2[0], p3[1] - p2[1])
            if l0 < 1e-3 or l1 < 1e-3 or l2 < 1e-3:
                continue
            u0 = ((p1[0] - p0[0]) / l0, (p1[1] - p0[1]) / l0)
            u2 = ((p3[0] - p2[0]) / l2, (p3[1] - p2[1]) / l2)
            dot02 = u0[0] * u2[0] + u0[1] * u2[1]

            cand_pts = None
            # Case A: U-shaped micro-ear or micro-notch (width <= 95mm, depth <= 95mm, opposing legs)
            if l1 <= 95.0 and dot02 < -0.92 and min(l0, l2) <= 95.0:
                if l0 <= l2:
                    # Collapse p1->p2 back onto p0's line along p2->p3
                    t = (p0[0] - p2[0]) * u2[0] + (p0[1] - p2[1]) * u2[1]
                    proj = (p2[0] + u2[0] * t, p2[1] + u2[1] * t)
                    cand_pts = [pt for idx_p, pt in enumerate(pts) if idx_p not in (i, (i + 1) % n)]
                    ins_idx = i if i < (i + 1) % n else 0
                    cand_pts.insert(ins_idx, proj)
                else:
                    t = (p3[0] - p1[0]) * (-u0[0]) + (p3[1] - p1[1]) * (-u0[1])
                    proj = (p1[0] - u0[0] * t, p1[1] - u0[1] * t)
                    cand_pts = [pt for idx_p, pt in enumerate(pts) if idx_p not in (i, (i + 1) % n)]
                    ins_idx = i if i < (i + 1) % n else 0
                    cand_pts.insert(ins_idx, proj)
            # Case B: Tiny Z-jog / stacked jamb vertex (short bridge <= 36mm between nearly collinear edges)
            elif l1 <= 36.0 and dot02 > 0.94:
                # Project p2 onto line p0->p1; only collapse if perpendicular offset <= 36mm
                perp = abs((p2[0] - p0[0]) * (-u0[1]) + (p2[1] - p0[1]) * u0[0])
                if perp <= 36.0:
                    cand_pts = [pt for idx_p, pt in enumerate(pts) if idx_p != i]

            if cand_pts and len(cand_pts) >= 4:
                try:
                    cp = make_valid(Polygon(cand_pts))
                    if cp.geom_type == 'Polygon' and not cp.interiors and abs(cp.area - cur.area) <= 45_000.0:
                        # Ensure we never push into solid walls
                        wall_intr = 0.0
                        if wall_solids is not None and not wall_solids.is_empty:
                            added = cp.difference(cur)
                            if not added.is_empty:
                                wall_intr = added.intersection(wall_solids).area
                        if wall_intr <= 900.0:
                            cur = cp.simplify(1.5, preserve_topology=True)
                            if cur.geom_type != 'Polygon':
                                cur = cp
                            changed = True
                            break
                except Exception:
                    pass
        if not changed:
            break
    return cur


def _obb_dims(poly: Polygon) -> tuple[float, float]:
    try:
        rc = list(poly.minimum_rotated_rectangle.exterior.coords)
        if len(rc) >= 4:
            e1 = math.hypot(rc[1][0] - rc[0][0], rc[1][1] - rc[0][1])
            e2 = math.hypot(rc[2][0] - rc[1][0], rc[2][1] - rc[1][1])
            return min(e1, e2), max(e1, e2)
    except Exception:
        pass
    b = poly.bounds
    return min(b[2] - b[0], b[3] - b[1]), max(b[2] - b[0], b[3] - b[1])


def _snap_lines(lines: list[LineString], snap_mm: float = 14.0) -> list[LineString]:
    """
    Zero-drift endpoint + T-junction snapping:
    Connected CAD vertices (degree >= 2) are NEVER moved (preserves exact 0.00mm diagonal coordinates!).
    Only genuine dangling endpoints (degree == 1) snap onto nearby vertices or segments within `snap_mm`.
    """
    if not lines:
        return []

    # Step 1: count exact vertex degrees at 0.1mm precision
    def _vkey(pt: tuple[float, float]) -> tuple[float, float]:
        return (round(pt[0], 1), round(pt[1], 1))

    deg: dict[tuple[float, float], int] = {}
    vcoords: dict[tuple[float, float], tuple[float, float]] = {}
    for ls in lines:
        c = list(ls.coords)
        if len(c) < 2:
            continue
        for pt in (c[0], c[-1]):
            k = _vkey(pt)
            deg[k] = deg.get(k, 0) + 1
            vcoords.setdefault(k, pt)

    # Spatial grid of ALL vertices (prioritizing connected vertices degree >= 2)
    cell = max(snap_mm * 2.0, 10.0)
    grid: dict[tuple[int, int], list[tuple[tuple[float, float], tuple[float, float], int]]] = {}
    for k, pt in vcoords.items():
        gx, gy = int(math.floor(pt[0] / cell)), int(math.floor(pt[1] / cell))
        grid.setdefault((gx, gy), []).append((k, pt, deg[k]))

    # Step 2: snap ONLY dangling endpoints (degree == 1) to nearest connected vertex, else nearest dangling vertex
    remap: dict[tuple[float, float], tuple[float, float]] = {}
    for k, pt in vcoords.items():
        if deg[k] >= 2:
            continue
        gx, gy = int(math.floor(pt[0] / cell)), int(math.floor(pt[1] / cell))
        best_conn = (snap_mm + 1.0, None)
        best_dang = (snap_mm + 1.0, None)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for ok, opt, odeg in grid.get((gx + dx, gy + dy), ()):
                    if ok == k:
                        continue
                    d = math.hypot(pt[0] - opt[0], pt[1] - opt[1])
                    if d <= snap_mm:
                        if odeg >= 2 and d < best_conn[0]:
                            best_conn = (d, opt)
                        elif odeg == 1 and d < best_dang[0]:
                            best_dang = (d, opt)
        if best_conn[1] is not None:
            remap[k] = best_conn[1]
        elif best_dang[1] is not None:
            # Deterministic tie-break: snap both dangling endpoints to the lexicographically smaller coord
            opt = best_dang[1]
            remap[k] = opt if opt < pt else pt

    snapped: list[LineString] = []
    deg2: dict[tuple[float, float], int] = {}
    for ls in lines:
        coords = list(ls.coords)
        if len(coords) < 2:
            continue
        k0, k1 = _vkey(coords[0]), _vkey(coords[-1])
        c0 = remap.get(k0, coords[0])
        c1 = remap.get(k1, coords[-1])
        new_coords = [c0] + coords[1:-1] + [c1]
        nls = LineString(new_coords)
        if nls.length >= 5.0:
            snapped.append(nls)
            deg2[_vkey(c0)] = deg2.get(_vkey(c0), 0) + 1
            deg2[_vkey(c1)] = deg2.get(_vkey(c1), 0) + 1

    # Step 3: Exact T-junction splitting — for EVERY endpoint lying within `snap_mm` of another segment's interior
    # (including 0.001mm float64 near-misses on 45-deg diagonals!), snap the endpoint to `proj` AND insert the
    # bit-identical vertex `(proj.x, proj.y)` into the target segment so `unary_union()` ALWAYS nodes cleanly!
    seg_coords: list[list[tuple[float, float]]] = [list(ls.coords) for ls in snapped]
    # Collect split insertions per target segment: seg_idx -> list of (dist_along_target, (x, y))
    splits: dict[int, list[tuple[float, tuple[float, float]]]] = {}
    bounds_list = [ls.bounds for ls in snapped]

    for i, ls in enumerate(snapped):
        coords = seg_coords[i]
        for end_idx in (0, -1):
            px, py = coords[end_idx]
            is_dangling = (deg2.get(_vkey((px, py)), 0) <= 1)
            # Connected vertices still need T-splitting if they sit right on (<= 1.0mm) an angled segment's interior!
            max_d = snap_mm if is_dangling else 1.5
            pt = Point(px, py)
            best_d = max_d
            best_hit = None  # (j, proj_dist, (x, y))
            for j, other in enumerate(snapped):
                if j == i:
                    continue
                ob = bounds_list[j]
                if px < ob[0] - max_d or px > ob[2] + max_d or py < ob[1] - max_d or py > ob[3] + max_d:
                    continue
                # Skip if already sharing an endpoint with `other`
                oc = seg_coords[j]
                if math.hypot(px - oc[0][0], py - oc[0][1]) <= 0.5 or math.hypot(px - oc[-1][0], py - oc[-1][1]) <= 0.5:
                    continue
                d = other.distance(pt)
                if d <= best_d:
                    pdist = other.project(pt)
                    if 1.0 < pdist < other.length - 1.0:
                        best_d = d
                        proj = other.interpolate(pdist)
                        best_hit = (j, pdist, (proj.x, proj.y))
            if best_hit is not None:
                j, pdist, proj_xy = best_hit
                coords[end_idx] = proj_xy
                splits.setdefault(j, []).append((pdist, proj_xy))

    # Materialize split vertices into target segments in exact order along each segment
    t_snapped: list[LineString] = []
    for j, coords in enumerate(seg_coords):
        ins = splits.get(j)
        if not ins:
            t_snapped.append(LineString(coords))
            continue
        base_ls = snapped[j]
        # Merge existing vertices (with their distance along base_ls) and inserted T-junction vertices
        pts_with_d: list[tuple[float, tuple[float, float]]] = [(0.0, coords[0])]
        acc = 0.0
        for k in range(1, len(coords)):
            acc += math.hypot(coords[k][0] - coords[k - 1][0], coords[k][1] - coords[k - 1][1])
            pts_with_d.append((acc, coords[k]))
        pts_with_d.extend(ins)
        pts_with_d.sort(key=lambda item: item[0])
        merged_c: list[tuple[float, float]] = []
        for _, xy in pts_with_d:
            if not merged_c or math.hypot(xy[0] - merged_c[-1][0], xy[1] - merged_c[-1][1]) > 0.01:
                merged_c.append(xy)
        if len(merged_c) >= 2:
            t_snapped.append(LineString(merged_c))
        else:
            t_snapped.append(base_ls)
    return t_snapped


_FACE_GAP_MM = (60.0, 330.0)          # the two faces of a wall


def _facing_line(line: LineString, others: list[LineString], cover: float) -> bool:
    """One of `others` runs parallel at wall thickness along at least `cover` of the line."""
    (x0, y0), (x1, y1) = line.coords[0], line.coords[-1]
    length = max(line.length, 1e-6)
    ux, uy = (x1 - x0) / length, (y1 - y0) / length
    spans = []
    for other in others:
        (a, b), (c, d) = other.coords[0], other.coords[-1]
        off = [(px - x0) * -uy + (py - y0) * ux for px, py in ((a, b), (c, d))]
        if abs(off[0] - off[1]) > 0.02 * other.length + 1.0 or not _FACE_GAP_MM[0] <= abs(sum(off) / 2) <= _FACE_GAP_MM[1]:
            continue
        lo, hi = sorted((px - x0) * ux + (py - y0) * uy for px, py in ((a, b), (c, d)))
        if min(hi, length) > max(lo, 0.0):
            spans.append((max(lo, 0.0), min(hi, length)))
    return _covered_length(spans) >= cover * length


def _select_native_structural_lines(
    ai_struct: list[LineString],
    raw_solid_lines: list[LineString],
    door_lines: list[LineString],
    touch_mm: float = 25.0,
) -> list[LineString]:
    """
    Use exact float64 native CAD segments (zero JSON rounding drift, zero double-lines!) selected by Calamansi:
      1. Every native CAD solid segment matched by Calamansi (`wall / window / flue` band >= 55%), and one matched
         over at least a quarter that faces a matched line at wall thickness: long lines are read in pieces, and a
         piece the model was unsure about must not open the wall.
      2. 1-hop bridge: any unmatched native CAD segment (<= 3500mm, not a door) whose BOTH endpoints
         touch the matched structural lines (seals single missed wall/cap edges without pulling in furniture).
      3. 2-hop corner L-bridge: any pair of short unmatched native segments (<= 950mm) meeting at an outer
         corner while their other two ends touch matched structural lines (seals missed outer pillar corners!).
      4. Any AI structural line not covered by native segments (e.g. tessellated arcs/curves).
    """
    if not ai_struct:
        return []
    if not raw_solid_lines:
        return list(ai_struct)

    ai_band = unary_union([ls.buffer(18.0, cap_style=2) for ls in ai_struct])
    door_mask = unary_union([ls.buffer(30.0) for ls in door_lines]) if door_lines else Polygon()

    matched: list[LineString] = []
    unmatched: list[LineString] = []
    for rls in raw_solid_lines:
        L = rls.length
        if L < 5.0:
            continue
        if rls.intersection(ai_band).length >= 0.55 * L:
            matched.append(rls)
        else:
            unmatched.append(rls)

    if not matched:
        return list(ai_struct)

    halves = [ls for ls in unmatched if ls.length >= 300.0 and ls.intersection(ai_band).length >= 0.25 * ls.length
              and _facing_line(ls, matched, 0.8)]
    if halves:
        taken = {id(ls) for ls in halves}
        matched += halves
        unmatched = [ls for ls in unmatched if id(ls) not in taken]

    touch = unary_union([ls.buffer(touch_mm) for ls in matched])
    bridges: list[LineString] = []
    one_touch: list[tuple[LineString, tuple[float, float]]] = []

    for rls in unmatched:
        L = rls.length
        if L > 3500.0:
            continue
        if not door_mask.is_empty and rls.intersection(door_mask).length > 0.55 * L:
            continue
        c = list(rls.coords)
        t0 = touch.contains(Point(c[0]))
        t1 = touch.contains(Point(c[-1]))
        if t0 and t1:
            bridges.append(rls)
        elif (t0 ^ t1) and L <= 950.0:
            one_touch.append((rls, c[-1] if t0 else c[0]))

    used_idx: set[int] = set()
    n_one = len(one_touch)
    for i in range(n_one):
        fp1 = one_touch[i][1]
        for j in range(i + 1, n_one):
            fp2 = one_touch[j][1]
            if math.hypot(fp1[0] - fp2[0], fp1[1] - fp2[1]) <= touch_mm:
                used_idx.add(i)
                used_idx.add(j)
    for idx in sorted(used_idx):
        bridges.append(one_touch[idx][0])

    selected = matched + bridges
    # Preserve any AI structural primitives (such as curved windows) not already covered by native segments
    sel_band = unary_union([ls.buffer(22.0, cap_style=2) for ls in selected])
    for ls in ai_struct:
        if ls.length >= 20.0 and ls.difference(sel_band).length >= 0.45 * ls.length:
            selected.append(ls)
    return selected


_GLAZED_THICK_MM = (100.0, 320.0)     # a window fills the wall it stands in


def _glazing_lines(face: Polygon, thick: float, lines: list[LineString]) -> list[LineString]:
    """The glass lines of a box drawn as a window: one line along the middle, or two dividing the thickness evenly, over
    the whole length (dashed or solid, round corners too). A wall body is drawn empty, whatever the model called its
    faces; an axis runs on beyond the box and does not count."""
    if not _GLAZED_THICK_MM[0] <= thick <= _GLAZED_THICK_MM[1] or face.length < 900.0:
        return []
    core, around, edge, found = face.buffer(-0.2 * thick), face.buffer(30.0), face.boundary, []
    (x0, y0, x1, y1) = core.bounds if not core.is_empty else (0, 0, 0, 0)
    for ls in lines:
        b = ls.bounds
        if b[2] < x0 or b[0] > x1 or b[3] < y0 or b[1] > y1 or not ls.intersects(core) or not around.covers(ls):
            continue
        depth = [edge.distance(ls.interpolate(t, normalized=True)) / thick for t in (0.15, 0.5, 0.85)]
        if min(depth) >= 0.28 and max(depth) - min(depth) < 0.08:
            found.append(ls)
    if not found or unary_union([ls.buffer(0.65 * thick, cap_style=2) for ls in found]).intersection(face).area < 0.88 * face.area:
        return []
    return found


def _missing_jambs(win_lines: list[LineString], struct: list[LineString]) -> list[LineString]:
    """Jamb lines the drawing left out: glass lines that all stop at the same place with nothing drawn across the wall.
    Without that line the window never closes into a box of its own and is swallowed by the wall beside it."""
    band = unary_union([w.buffer(16.0, cap_style=2) for w in win_lines]) if win_lines else Polygon()
    glass = [ls for ls in struct if len(ls.coords) == 2 and ls.length >= _RUN_MIN_LEN_MM and ls.intersection(band).length >= 0.5 * ls.length]
    out = []
    for angle, group in _angle_clusters(glass):
        t = math.radians(angle)
        ux, uy, nx, ny = math.cos(t), math.sin(t), -math.sin(t), math.cos(t)
        ends = sorted((x * ux + y * uy, x * nx + y * ny) for ls in group for x, y in ls.coords)
        while ends:
            u0, row = ends[0][0], []
            while ends and ends[0][0] - u0 <= 6.0:
                row.append(ends.pop(0))
            row.sort(key=lambda e: e[1])
            if len(row) < 3 or any(b[1] - a[1] > 140.0 for a, b in zip(row, row[1:])):
                continue
            u, lo, hi = u0, row[0][1], row[-1][1]
            # out to the wall faces, when the outer glass line runs on as the face of the wall
            at = lambda n: Point(u * ux + n * nx, u * uy + n * ny)
            for ls in struct:
                if len(ls.coords) != 2:
                    continue
                (ax, ay), (bx, by) = ls.coords
                if abs((bx - ax) * nx + (by - ay) * ny) > 5.0:
                    continue
                n = ax * nx + ay * ny
                if (lo - 140.0 <= n < lo or hi < n <= hi + 140.0) and ls.distance(at(n)) < 2.0:
                    lo, hi = min(lo, n), max(hi, n)
            if _RUN_MIN_THICK_MM * 2 <= hi - lo <= _RUN_MAX_THICK_MM:
                out.append(LineString([at(lo), at(hi)]))
    return out


def _between_tracks(windows: Any, solids: Any) -> list[Polygon]:
    """The gap between the inner and outer frame of one window (up to 220 mm): part of the window, not of the room."""
    if windows.is_empty:
        return []
    closed = windows.buffer(110.0, join_style=2).buffer(-110.0, join_style=2)
    frame = windows.buffer(1.0)
    return [g for g in _clean_polys(closed.difference(unary_union([windows, solids])), min_area=2000.0)
            if g.boundary.intersection(frame).length >= 0.7 * g.length]


def _corner_pockets(solids: Any, faces: list[LineString]) -> list[Polygon]:
    """Small corners (up to 420 mm) that two wall bodies leave open although the drawn faces run round them."""
    if solids.is_empty or not faces:
        return []
    edges = [solids.boundary, *(ls for ls in faces if ls.distance(solids) < 5.0)]
    near = solids.buffer(1.0)
    return [g for g in polygonize(_grid_union(edges, grid_size=0.1)) if 2_500.0 <= g.area <= 0.18e6 and _obb_dims(g)[1] <= 420.0
            and g.intersection(solids).area < 0.05 * g.area and g.boundary.intersection(near).length >= 0.4 * g.length]


def _is_lift(room: Polygon, lines: list[LineString]) -> bool:
    """A small space crossed corner to corner both ways: a lift or a shaft, not a room."""
    if room.area > 8.0e6:
        return False
    short, long = _obb_dims(room)
    cross = [ls for ls in lines if ls.length >= 0.55 * math.hypot(short, long) and room.covers(ls)]
    return any(a.crosses(b) and abs(math.sin(math.radians(_line_angle(a) - _line_angle(b)))) > 0.5
               for i, a in enumerate(cross) for b in cross[i + 1:])


_SLIVER_MM = 60.0                     # half the width of a gap that is no real recess


def _reclaim_slivers(rooms: list[Polygon], solids: Any) -> list[Polygon]:
    """Narrow gaps (up to 120 mm) between a room and its walls, and notches cut into its outline, belong to the room:
    they come from a pipe or a note drawn beside the wall, or from a door line guessed where there is no door."""
    out = list(rooms)
    for i, room in enumerate(out):
        taken = unary_union([solids, *(r for j, r in enumerate(out) if j != i)])
        near = solids.intersection(box(*room.bounds).buffer(600.0))
        closed = unary_union([room, near]).buffer(_SLIVER_MM, join_style=2).buffer(-_SLIVER_MM, join_style=2)
        gaps = [g for g in _clean_polys(closed.difference(unary_union([room, taken])), min_area=1500.0)
                if g.distance(room) < 1.0 and g.boundary.intersection(unary_union([room, near]).buffer(2.0)).length >= 0.8 * g.length]
        if not gaps:
            continue
        whole = unary_union([room, *(g.buffer(1.0, join_style=2) for g in gaps)]).difference(taken)
        best = max(_clean_polys(whole, min_area=1.0), key=lambda g: g.area, default=room)
        if best.area > room.area and len(best.interiors) <= len(room.interiors):
            out[i] = best
    return out


def _classify_closed_boxes(
    wall_lines: list[LineString],
    win_lines: list[LineString],
    flue_lines: list[LineString],
    door_lines: list[LineString],
    raw_solid_lines: list[LineString],
    hatch_union: Any,
    drawn_lines: list[LineString] = (),
) -> dict[str, list[Polygon]]:
    """
    Polygonize Calamansi-selected native CAD structural lines (+ 1/2-hop gap bridges) and classify EVERY closed
    box (face) by inspecting BOTH its boundary AI votes AND what CAD geometry lies INSIDE the box!
    """
    ai_struct = wall_lines + win_lines + flue_lines
    if not ai_struct:
        return {'wall': [], 'column': [], 'window': [], 'flue': [], 'load': [], 'glass': [], 'faces': []}

    sealed = _select_native_structural_lines(ai_struct, raw_solid_lines, door_lines, touch_mm=25.0)
    sealed = sealed + _missing_jambs(win_lines, sealed)
    all_struct = _snap_lines(sealed, snap_mm=12.0)
    if not all_struct:
        return {'wall': [], 'column': [], 'window': [], 'flue': [], 'load': [], 'glass': [], 'faces': []}

    # Build quick buffered semantic masks (16mm) for exact boundary voting
    wall_band = unary_union([ls.buffer(16.0, cap_style=2) for ls in wall_lines]) if wall_lines else Polygon()
    win_band = unary_union([ls.buffer(16.0, cap_style=2) for ls in win_lines]) if win_lines else Polygon()
    flue_band = unary_union([ls.buffer(16.0, cap_style=2) for ls in flue_lines]) if flue_lines else Polygon()

    # Polygonize the planar arrangement with 0.01mm precision noding (closes nanometer float64 T-junctions cleanly!)
    noded = _grid_union(all_struct, grid_size=0.01)
    raw_faces = list(polygonize(noded))

    # Also build spatial bbox list of raw CAD lines for fast "what is INSIDE this box?" inspection
    raw_line_boxes = [(ls, ls.bounds) for ls in raw_solid_lines if ls.length >= 40.0]

    # Classify every closed face that is NOT an open room (room: area >= 1.1m^2 AND short side >= 620mm AND thick)
    boxes_wall: list[Polygon] = []
    boxes_col: list[Polygon] = []
    boxes_win: list[Polygon] = []
    boxes_flue: list[Polygon] = []
    boxes_load: list[Polygon] = []
    glass: list[LineString] = []
    unclassified_small: list[Polygon] = []

    for face in raw_faces:
        face = make_valid(face)
        if face.geom_type != 'Polygon' or face.area < 2_500.0:
            continue

        area = face.area
        perim = max(face.length, 1.0)
        s_side, l_side = _obb_dims(face)
        aspect = l_side / max(s_side, 1.0)
        # Approximate average strip thickness for complex L/U/45-deg polygons: 2 * Area / Perimeter
        avg_thick = (2.0 * area) / perim

        # Skip large open rooms (short side >= 620mm AND area >= 1.1m^2 AND not a thin wall/window band)
        if area >= 1.10e6 and s_side >= 620.0 and avg_thick >= 360.0:
            continue

        # 1. Measure boundary AI class ratios
        bdy = face.boundary
        w_len = bdy.intersection(wall_band).length if not wall_band.is_empty else 0.0
        win_len = bdy.intersection(win_band).length if not win_band.is_empty else 0.0
        fl_len = bdy.intersection(flue_band).length if not flue_band.is_empty else 0.0
        w_ratio = w_len / perim
        win_ratio = win_len / perim
        fl_ratio = fl_len / perim

        # 2. Inspect INSIDE the box (shrunk by 15mm so perimeter lines don't count as interior objects!)
        inner = face.buffer(-15.0)
        has_hatch = False
        if hatch_union is not None and not hatch_union.is_empty:
            if face.intersection(hatch_union).area >= 0.40 * area:
                has_hatch = True

        interior_segs: list[LineString] = []
        if not inner.is_empty:
            fb = inner.bounds
            for rls, rb in raw_line_boxes:
                if rb[2] < fb[0] or fb[2] < rb[0] or rb[3] < fb[1] or fb[3] < rb[1]:
                    continue
                inter = rls.intersection(inner)
                if not inter.is_empty and inter.length >= 60.0:
                    if inter.geom_type == 'LineString':
                        interior_segs.append(inter)
                    elif hasattr(inter, 'geoms'):
                        interior_segs.extend(g for g in inter.geoms if g.geom_type == 'LineString' and g.length >= 60.0)

        # True X-cross detection: two interior lines that ACTUALLY CROSS at an angle (30..150 deg),
        # NEVER parallel 45-deg glass panes inside an angled bay window!
        has_true_x_cross = False
        for i_s in range(len(interior_segs)):
            s1 = interior_segs[i_s]
            c1a, c1b = list(s1.coords)[0], list(s1.coords)[-1]
            l1 = math.hypot(c1b[0] - c1a[0], c1b[1] - c1a[1])
            if l1 < 60.0:
                continue
            u1x, u1y = (c1b[0] - c1a[0]) / l1, (c1b[1] - c1a[1]) / l1
            for j_s in range(i_s + 1, len(interior_segs)):
                s2 = interior_segs[j_s]
                if not s1.intersects(s2):
                    continue
                c2a, c2b = list(s2.coords)[0], list(s2.coords)[-1]
                l2 = math.hypot(c2b[0] - c2a[0], c2b[1] - c2a[1])
                if l2 < 60.0:
                    continue
                u2x, u2y = (c2b[0] - c2a[0]) / l2, (c2b[1] - c2a[1]) / l2
                if abs(u1x * u2x + u1y * u2y) < 0.80:
                    has_true_x_cross = True
                    break
            if has_true_x_cross:
                break

        # ── Decision rules (box-interior + boundary AI votes, zero fragile guessing) ──
        convexity = area / max(face.convex_hull.area, 1.0)
        is_compact_box = (l_side <= 1500.0 and aspect <= 2.5 and convexity >= 0.78 and area <= 1.6e6)

        # A. Load-bearing HATCH core inside this closed box (highest structural priority! Never stolen by cross-hatch X!)
        if has_hatch and not (fl_ratio >= 0.45 and is_compact_box):
            boxes_load.append(face)
            continue

        # B. Flue / Shaft box: ALWAYS a compact convex shaft (never a 4m L-shaped wall!),
        #    confirmed by AI flue boundary >= 22% OR true interior X-cross
        if is_compact_box and win_ratio < 0.45 and (
            fl_ratio >= 0.22 or (has_true_x_cross and 0.04e6 <= area <= 1.5e6 and s_side >= 180.0)
        ):
            boxes_flue.append(face)
            continue

        # C. Window strip box vs solid wall stub / corner pillar:
        #    - Multi-track glazing sub-strips are thin (avg_thick <= 135mm or s_side <= 165mm).
        #    - Thicker single-box windows (135..280mm) must be predominantly window (win >= 0.62, wall < 0.30),
        #      so a 240mm hollow wall segment between two windows (e.g. w=0.43, win=0.58) stays a WALL!
        is_thin_track = (avg_thick <= 135.0) or (s_side <= 165.0)
        is_single_win = (avg_thick <= 260.0 and s_side <= 280.0) or (aspect >= 2.2 and avg_thick <= 260.0)
        if area <= 3.5e6 and (
            (is_thin_track and win_ratio >= 0.42 and win_ratio >= w_ratio * 0.75)
            or (is_single_win and win_ratio >= 0.62 and w_ratio < 0.30)
        ):
            boxes_win.append(face)
            continue

        # A box the model took for a wall although glass lines are drawn in it: a window
        if w_ratio >= 0.22 and (panes := _glazing_lines(face, avg_thick, drawn_lines)):
            boxes_win.append(face)
            ring = list(face.exterior.simplify(1.0).coords)
            glass += panes + [LineString(edge) for edge in zip(ring, ring[1:]) if math.dist(*edge) >= 250.0]
            continue

        # D. Wall / Structural Corner Pillar box:
        #    Compact CONVEX corner pillars (180..900mm square-ish blocks bordering walls/windows) OR wall strips
        struct_ratio = min(1.0, w_ratio + win_ratio)
        is_compact_pillar = (180.0 <= s_side <= 900.0 and aspect <= 1.85 and convexity >= 0.80 and area <= 0.85e6)
        if is_compact_pillar and struct_ratio >= 0.52 and (w_ratio >= 0.22 or win_ratio >= 0.45):
            if win_ratio >= 0.12 or s_side >= 360.0:
                boxes_col.append(face)
            else:
                boxes_wall.append(face)
            continue

        if (w_ratio >= 0.40 or (struct_ratio >= 0.62 and w_ratio >= 0.22)) and (avg_thick <= 380.0 or area < 0.95e6):
            boxes_wall.append(face)
            continue

        if area < 0.75e6:
            unclassified_small.append(face)

    # Absorb sibling triangles of diagonal-slash flues (eliminates half-clipped triangular flues!)
    if boxes_flue and unclassified_small:
        flue_u = unary_union(boxes_flue)
        rem_small: list[Polygon] = []
        for sf in unclassified_small:
            if sf.area < 0.45e6 and sf.boundary.intersection(flue_u.buffer(2.0)).length >= 0.22 * max(sf.length, 1.0):
                comb = unary_union([flue_u, sf])
                # Check if absorbing sf makes the local flue component more rectangular
                for part in _clean_polys(comb, min_area=10_000.0):
                    if part.intersects(sf):
                        mrr = part.minimum_rotated_rectangle
                        _, ml = _obb_dims(mrr)
                        if mrr.area > 1.0 and part.area / mrr.area >= 0.84 and ml <= 1500.0:
                            boxes_flue.append(sf)
                            flue_u = unary_union(boxes_flue)
                            break
                else:
                    rem_small.append(sf)
            else:
                rem_small.append(sf)
        unclassified_small = rem_small

    # Sweep any tiny enclosed wall/junction pockets surrounded >= 55% by already-classified solids
    if unclassified_small:
        known_u = unary_union(boxes_wall + boxes_load + boxes_col + boxes_win + boxes_flue) if (
            boxes_wall or boxes_load or boxes_col or boxes_win or boxes_flue
        ) else Polygon()
        if not known_u.is_empty:
            known_buf = known_u.buffer(3.0)
            for sf in unclassified_small:
                s_s, l_s = _obb_dims(sf)
                avg_t = (2.0 * sf.area) / max(sf.length, 1.0)
                if sf.area < 0.60e6 and (avg_t <= 360.0 or s_s <= 650.0):
                    if sf.boundary.intersection(known_buf).length / max(sf.length, 1.0) >= 0.55:
                        boxes_wall.append(sf)

    # Merge adjacent window sub-panes with ZERO miter buffer bloat (polygonized faces already share exact edges!)
    merged_wins: list[Polygon] = []
    if boxes_win:
        w_union = unary_union(boxes_win)
        for wp in _clean_polys(w_union, min_area=18_000.0):
            wp_s = wp.simplify(0.5, preserve_topology=True)
            if wp_s.geom_type == 'Polygon':
                merged_wins.append(wp_s)

    # Merge adjacent flue boxes & complete diagonal-slash trapezoids to crisp full rectangles (clipped to walls)
    merged_flues: list[Polygon] = []
    if boxes_flue:
        wall_block = unary_union(boxes_wall + boxes_load + boxes_col) if (boxes_wall or boxes_load or boxes_col) else Polygon()
        f_union = unary_union(boxes_flue)
        for fp in _clean_polys(f_union, min_area=25_000.0):
            mrr = fp.minimum_rotated_rectangle
            if mrr.geom_type == 'Polygon' and mrr.area > 1.0:
                ms, ml = _obb_dims(mrr)
                fill_r = fp.area / mrr.area
                if 0.45 <= fill_r < 0.94 and ml <= 1250.0 and ms >= 180.0:
                    cand = mrr.difference(wall_block) if not wall_block.is_empty else mrr
                    parts = _clean_polys(cand, min_area=25_000.0)
                    if parts:
                        best = max(parts, key=lambda g: g.intersection(fp).area)
                        if best.area <= mrr.area * 1.02:
                            fp = best
            fp_s = fp.simplify(0.5, preserve_topology=True)
            merged_flues.append(fp_s if fp_s.geom_type == 'Polygon' else fp)

    return {
        'wall': boxes_wall,
        'column': boxes_col,
        'window': merged_wins,
        'flue': merged_flues,
        'load': boxes_load,
        'glass': glass,
        'faces': [ls for ls in sealed if ls.intersection(wall_band).length >= 0.25 * ls.length
                  and ls.intersection(win_band).length < 0.5 * ls.length and ls.intersection(flue_band).length < 0.5 * ls.length],
    }


def _fallback_pair_walls(wall_lines: list[LineString], existing_union: Any) -> list[Polygon]:
    """Open-ended walls: two parallel faces that never closed into a box. One long face may have several shorter ones
    opposite (a wall broken by doors), so every pair counts; the thinnest reading of a place wins."""
    near = existing_union.buffer(18.0) if not existing_union.is_empty else Polygon()
    segs: list[tuple[tuple[float, float], tuple[float, float], float, float, float]] = []
    for ls in wall_lines:
        if not near.is_empty and ls.difference(near).length < 100.0:
            continue
        coords = list(ls.coords)
        for a, b in zip(coords, coords[1:]):
            L = math.dist(a, b)
            if L >= 80.0:
                segs.append((a, b, L, (b[0] - a[0]) / L, (b[1] - a[1]) / L))

    pairs: list[tuple[float, Polygon]] = []
    for i, (a1, b1, L1, ux, uy) in enumerate(segs):
        nx, ny = -uy, ux
        for a2, b2, L2, ux2, uy2 in segs[i + 1:]:
            if abs(ux * ux2 + uy * uy2) < 0.96:
                continue
            d_a = (a2[0] - a1[0]) * nx + (a2[1] - a1[1]) * ny
            d_b = (b2[0] - a1[0]) * nx + (b2[1] - a1[1]) * ny
            sd = 0.5 * (d_a + d_b)
            if abs(d_a - d_b) > 25.0 or not 75.0 <= abs(sd) <= 380.0:
                continue
            t0 = (a2[0] - a1[0]) * ux + (a2[1] - a1[1]) * uy
            t1 = (b2[0] - a1[0]) * ux + (b2[1] - a1[1]) * uy
            lo, hi = max(0.0, min(t0, t1)), min(L1, max(t0, t1))
            if hi - lo < max(70.0, 0.25 * min(L1, L2)):
                continue
            p0, p1 = (a1[0] + ux * lo, a1[1] + uy * lo), (a1[0] + ux * hi, a1[1] + uy * hi)
            poly = make_valid(Polygon([p0, p1, (p1[0] + nx * sd, p1[1] + ny * sd), (p0[0] + nx * sd, p0[1] + ny * sd)]))
            if poly.geom_type == 'Polygon' and poly.area >= 4000.0:
                pairs.append((abs(sd), poly))
    kept: list[Polygon] = []
    for _, poly in sorted(pairs, key=lambda t: (round(t[0], -1), -t[1].area)):
        if poly.area - sum(poly.intersection(k).area for k in kept if k.intersects(poly)) >= 0.5 * poly.area:
            kept.append(poly)
    return kept


def _cluster_lines(
    items: list[tuple[LineString, list, float]],
    pad_mm: float,
) -> list[tuple[Polygon, list[tuple[LineString, list, float]]]]:
    if not items:
        return []
    merged = unary_union([ls.buffer(pad_mm, cap_style=2, join_style=2) for ls, _, _ in items])
    out = []
    for p in _clean_polys(merged, min_area=1.0):
        members = [it for it in items if p.intersects(it[0])]
        if members:
            out.append((p, members))
    return out


# ── Window runs: corner / bay windows -> straight runs, paired frame lines -> filled bands, concentric arcs -> sectors ──
_RUN_ANGLE_TOL_DEG = 8.0       # one straight run = window lines within +-8 deg (direction modulo 180, so 45-deg bays work)
_RUN_MIN_LEN_MM = 300.0
_RUN_MIN_THICK_MM = 30.0
_RUN_MAX_THICK_MM = 400.0
_RUN_COLLINEAR_MM = 15.0       # same track: normal offset within 15 mm
_RUN_JOIN_GAP_MM = 30.0        # one frame line split into pieces: end-to-end gap tolerance
_RUN_SIDE_COVER = 0.5          # filling a band needs BOTH framing sides to cover >= 50% of its length
_RUN_MIN_PIECE_MM2 = 20_000.0
_ARC_SAGITTA_MM = 4.0          # arc window discretisation (chord height)


def _line_angle(ls: LineString) -> float:
    (x0, y0), (x1, y1) = ls.coords[0], ls.coords[-1]
    return math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0


def _angle_clusters(lines: list[LineString]) -> list[tuple[float, list[LineString]]]:
    """Group straight lines by direction modulo 180 deg (length-weighted doubled-angle mean, +-_RUN_ANGLE_TOL_DEG)."""
    groups: list[list[Any]] = []  # [sum cos 2a, sum sin 2a, members]
    for ls in sorted(lines, key=lambda s: -s.length):
        a = _line_angle(ls)
        best = None
        for g in groups:
            mean = math.degrees(math.atan2(g[1], g[0]) / 2.0) % 180.0
            gap = abs((a - mean + 90.0) % 180.0 - 90.0)
            if gap <= _RUN_ANGLE_TOL_DEG and (best is None or gap < best[0]):
                best = (gap, g)
        w, r = max(ls.length, 1.0), math.radians(2.0 * a)
        if best is None:
            groups.append([w * math.cos(r), w * math.sin(r), [ls]])
        else:
            best[1][0] += w * math.cos(r)
            best[1][1] += w * math.sin(r)
            best[1][2].append(ls)
    return [(math.degrees(math.atan2(g[1], g[0]) / 2.0) % 180.0, g[2]) for g in groups]


def _covered_length(intervals: list[tuple[float, float]]) -> float:
    total, cur0, cur1 = 0.0, None, None
    for s0, s1 in sorted(intervals):
        if cur1 is None or s0 > cur1:
            if cur1 is not None:
                total += cur1 - cur0
            cur0, cur1 = s0, s1
        else:
            cur1 = max(cur1, s1)
    return total + ((cur1 - cur0) if cur1 is not None else 0.0)


def _straight_bands(lines: list[LineString], angle_deg: float, require_pair: bool) -> list[tuple[Polygon, list[LineString]]]:
    """Window bands from same-direction lines: lines join when collinear end-to-end, or when they face each other
    across a window thickness (<= _RUN_MAX_THICK_MM) with overlapping spans. The band is the oriented rectangle of
    the joined lines; with `require_pair` both outermost tracks must cover >= _RUN_SIDE_COVER of its length."""
    t = math.radians(angle_deg)
    ux, uy, nx, ny = math.cos(t), math.sin(t), -math.sin(t), math.cos(t)
    spans = []
    for ls in lines:
        us = [x * ux + y * uy for x, y in ls.coords]
        ns = [x * nx + y * ny for x, y in ls.coords]
        spans.append((min(us), max(us), sum(ns) / len(ns)))
    parent = list(range(len(spans)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(spans)):
        for j in range(i + 1, len(spans)):
            dn = abs(spans[i][2] - spans[j][2])
            overlap = min(spans[i][1], spans[j][1]) - max(spans[i][0], spans[j][0])
            shorter = min(spans[i][1] - spans[i][0], spans[j][1] - spans[j][0])
            # facing frame lines overlap along most of the shorter one; a perpendicular window's end cap that
            # only touches the corner must not chain into this run
            if (dn <= _RUN_COLLINEAR_MM and overlap >= -_RUN_JOIN_GAP_MM) or (
                    dn <= _RUN_MAX_THICK_MM and overlap >= 0.5 * shorter):
                parent[find(i)] = find(j)
    comps: dict[int, list[int]] = defaultdict(list)
    for i in range(len(spans)):
        comps[find(i)].append(i)

    bands: list[tuple[Polygon, list[LineString]]] = []
    for idx in comps.values():
        u0, u1 = min(spans[i][0] for i in idx), max(spans[i][1] for i in idx)
        n0, n1 = min(spans[i][2] for i in idx), max(spans[i][2] for i in idx)
        length, thick = u1 - u0, n1 - n0
        if length < _RUN_MIN_LEN_MM or not (_RUN_MIN_THICK_MM <= thick <= _RUN_MAX_THICK_MM):
            continue
        if require_pair and any(
            _covered_length([(spans[i][0], spans[i][1]) for i in idx if abs(spans[i][2] - side) <= _RUN_COLLINEAR_MM])
            < _RUN_SIDE_COVER * length
            for side in (n0, n1)
        ):
            continue
        corners = [(u * ux + n * nx, u * uy + n * ny) for u, n in ((u0, n0), (u1, n0), (u1, n1), (u0, n1))]
        bands.append((Polygon(corners), [lines[i] for i in idx]))
    return bands


def _arc_circle(ls: LineString) -> tuple[float, float, float, float, float] | None:
    """(cx, cy, r, start, ccw sweep) of an arc polyline from its first / middle / last points."""
    pts = list(ls.coords)
    (x1, y1), (x2, y2), (x3, y3) = pts[0], pts[len(pts) // 2], pts[-1]
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-6:
        return None
    cx = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    cy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - cx, y1 - cy)
    a0, am, a3 = (math.atan2(y - cy, x - cx) for x, y in ((x1, y1), (x2, y2), (x3, y3)))
    sweep = (a3 - a0) % math.tau
    if (am - a0) % math.tau > sweep:  # middle point not on the ccw path: arc runs clockwise
        a0, sweep = a3, math.tau - sweep
    return cx, cy, r, a0, sweep


def _arc_sectors(arcs: list[LineString]) -> list[tuple[Polygon, tuple[LineString, LineString]]]:
    """Concentric window arc pairs (same centre, radius gap = window thickness, overlapping angles) -> ring sector,
    discretised so the chord height stays ~_ARC_SAGITTA_MM."""
    circles = [(ls, c) for ls in arcs if (c := _arc_circle(ls)) and c[2] > _RUN_MAX_THICK_MM * 0.5]
    cands = []
    for i in range(len(circles)):
        for j in range(i + 1, len(circles)):
            (_, (xi, yi, ri, si, wi)), (_, (xj, yj, rj, sj, wj)) = circles[i], circles[j]
            dc = math.hypot(xi - xj, yi - yj)
            if dc > max(50.0, 0.03 * max(ri, rj)) or not (_RUN_MIN_THICK_MM <= abs(ri - rj) <= _RUN_MAX_THICK_MM):
                continue
            rel = (sj - si + math.pi) % math.tau - math.pi
            lo, hi = min(0.0, rel), max(wi, rel + wj)
            if min(wi, rel + wj) - max(0.0, rel) < 0.5 * min(wi, wj):
                continue
            cands.append((dc, i, j, si + lo, hi - lo))
    used: set[int] = set()
    out = []
    for _, i, j, start, sweep in sorted(cands):
        if i in used or j in used:
            continue
        used.update((i, j))
        (li, (xi, yi, ri, _, _)), (lj, (xj, yj, rj, _, _)) = circles[i], circles[j]
        cx, cy, r_out, r_in = (xi + xj) / 2.0, (yi + yj) / 2.0, max(ri, rj), min(ri, rj)
        step = 2.0 * math.acos(max(-1.0, 1.0 - _ARC_SAGITTA_MM / r_out))
        n = max(2, math.ceil(sweep / max(step, 1e-3)))
        ang = [start + sweep * k / n for k in range(n + 1)]
        ring = [(cx + r_out * math.cos(a), cy + r_out * math.sin(a)) for a in ang]
        ring += [(cx + r_in * math.cos(a), cy + r_in * math.sin(a)) for a in reversed(ang)]
        sector = make_valid(Polygon(ring))
        if sector.geom_type == 'Polygon' and sector.area > 0:
            out.append((sector, (li, lj)))
    return out


def _fill_window_cluster(members: list[tuple[LineString, list, float]]):
    """Open-ended window cluster (frame lines never closed into a face, e.g. dashed glazing dropped): fill only
    between Calamansi window lines that frame each other (straight pairs, concentric arc pairs).
    Returns (filled shapes, members left for the plain 45 mm buffer)."""
    straight = [ls for ls, _, _ in members if len(ls.coords) == 2]
    arcs = [ls for ls, _, _ in members if len(ls.coords) > 2]
    shapes, used = [], set()
    for angle, group in _angle_clusters(straight):
        for band, mem in _straight_bands(group, angle, require_pair=True):
            shapes.append(band)
            used.update(id(m) for m in mem)
    for sector, pair in _arc_sectors(arcs):
        shapes.append(sector)
        used.update(id(a) for a in pair)
    return shapes, [it for it in members if id(it[0]) not in used]


def _split_window_region(region: Polygon, lines: list[LineString]) -> tuple[list[Polygon], bool]:
    """Split one merged window polygon (L / U / 45-deg bay, arc corners) into straight runs + arc pieces.
    Runs come from Calamansi window-line directions; the longest run keeps the corner and every shorter run is
    cut clean against it, so pieces never overlap and together cover exactly `region`."""
    zone = region.buffer(25.0)
    inside = [ls for ls in lines if ls.length > 0 and ls.intersection(zone).length >= 0.6 * ls.length]
    straight = [ls for ls in inside if len(ls.coords) == 2]
    arcs = [ls for ls in inside if len(ls.coords) > 2]
    bands = []
    for ci, (angle, group) in enumerate(_angle_clusters(straight)):
        for band, _ in _straight_bands(group, angle, require_pair=False):
            # +2 mm closes the sub-mm gap between raw Calamansi lines and the snapped polygonized region
            clip = band.buffer(2.0, join_style=2).intersection(region)
            if clip.area >= _RUN_MIN_PIECE_MM2:
                bands.append((_obb_dims(band)[1], ci, clip))
    if len({ci for _, ci, _ in bands}) < 2 and not (arcs and bands):
        return [region], False

    pieces, taken = [], Polygon()
    for _, _, clip in sorted(bands, key=lambda t: -t[0]):
        part = clip.difference(taken) if not taken.is_empty else clip
        pieces.extend(_clean_polys(part, min_area=1.0))
        taken = taken.union(clip)
    final = [p for p in pieces if p.area >= _RUN_MIN_PIECE_MM2]
    small = [p for p in pieces if p.area < _RUN_MIN_PIECE_MM2]
    arc_u = unary_union(arcs) if arcs else None
    for rest in _clean_polys(region.difference(taken), min_area=1.0):
        if arc_u is not None and rest.area >= _RUN_MIN_PIECE_MM2 and arc_u.intersection(rest.buffer(5.0)).length >= _RUN_MIN_LEN_MM:
            final.append(rest)  # arc corner / curved part = its own window
        else:
            small.append(rest)
    if not final:
        return [region], False
    for s in sorted(small, key=lambda g: -g.area):  # leftovers join the piece they share the longest edge with
        shared = [(s.boundary.intersection(f.buffer(0.5)).length, k) for k, f in enumerate(final)]
        best_len, best = max(shared)
        if best_len > 0.0:
            final[best] = unary_union([final[best], s])
        elif s.area >= _RUN_MIN_PIECE_MM2:
            final.append(s)
    out = [g for f in final for g in _clean_polys(set_precision(f, 0.1), min_area=_RUN_MIN_PIECE_MM2)]
    return (out, True) if len(out) > 1 else ([region], False)


# ── AC outdoor unit platform (空调外机位): small door-less space proven by the drawing's own label or AC symbol ──
_AC_MAX_AREA_MM2 = 4.0e6
_AC_SYMBOL_SHORT = (350.0, 850.0)
_AC_SYMBOL_LONG = (650.0, 1800.0)
_AC_SYMBOL_MARGIN_MM = 600.0   # the space is at most the symbol plus 300 mm on each side
_AC_SYMBOL_TAGS = {'AC', 'A/C', 'A.C'}


def _ac_symbol_fits(space: Polygon, entities: list[Any]) -> bool:
    """AC unit symbol inside `space`: one entity drawing a closed rectangle (350-850 x 650-1800 mm) with a
    corner-to-corner diagonal on its layer, labelled A + C (or AC), and the space hugs that rectangle."""
    zone = space.buffer(10.0)
    local = [e for e in entities if (b := e.bbox()) and zone.contains(box(*b))]
    tags = [(e.text.strip().upper(), Point(e.mid or e.pts[0])) for e in local if e.text and e.pts]
    if not any(t in ('A', 'C') or t in _AC_SYMBOL_TAGS for t, _ in tags):
        return False
    rs, rl = _obb_dims(space)
    for e in local:
        if e.text or len(e.segs) < 4:
            continue
        faces = list(polygonize(unary_union([LineString(s) for s in e.segs])))
        if len(faces) != 1:
            continue
        rect = faces[0].minimum_rotated_rectangle
        if rect.geom_type != 'Polygon' or faces[0].area / max(rect.area, 1.0) < 0.98:
            continue
        s, l = _obb_dims(rect)
        if not (_AC_SYMBOL_SHORT[0] <= s <= _AC_SYMBOL_SHORT[1] and _AC_SYMBOL_LONG[0] <= l <= _AC_SYMBOL_LONG[1]):
            continue
        if rs > s + _AC_SYMBOL_MARGIN_MM or rl > l + _AC_SYMBOL_MARGIN_MM:
            continue
        corners = list(rect.exterior.coords)[:4]
        diagonal = any(
            min(math.dist(a, c) for c in corners) <= 5.0 and min(math.dist(b, c) for c in corners) <= 5.0
            and math.dist(a, b) > 0.9 * math.hypot(s, l)
            for o in local if o.layer == e.layer for a, b in o.segs
        )
        inside = {t for t, p in tags if rect.buffer(20.0).contains(p)}
        if diagonal and ({'A', 'C'} <= inside or inside & _AC_SYMBOL_TAGS):
            return True
    return False


def _ac_outdoor_evidence(space: Polygon, entities: list[Any], door_lines: list[LineString]) -> tuple[str, str] | None:
    """(name, evidence) when a small door-less space is an AC outdoor platform, else None."""
    if space.area > _AC_MAX_AREA_MM2 or any(d.distance(space) < 60.0 for d in door_lines):
        return None
    labels = [e.text.strip() for e in entities if e.text and e.pts and AC_OUTDOOR.search(e.text)
              and space.contains(Point(e.mid or e.pts[0]))]
    if labels:
        return labels[0], f'图面文字「{labels[0]}」标注的无门小空间'
    if _ac_symbol_fits(space, entities):
        return '空调外机位', '外机位符号：带对角线的矩形 + A/C 字样，空间紧贴符号且无门洞'
    return None


def build_from_ai(
    path: Path,
    unit_factor: float,
    ai_data: dict[str, Any],
    entities: list[Any],
    bounds_win: list[float],
) -> dict[str, Any]:
    """
    Minimal Citrange Geometry Kernel (Planar Polygonize + Box-Interior Recognition):
    Converts Calamansi raw primitives + native DXF HATCH/texts/dashed beams into exact solid
    load-bearing walls, partition walls, pillars, L/angled/curved windows, flues, doors & rooms.
    """
    raw_prims = ai_data.get('raw_primitives') or []
    model_tag = (ai_data.get('model') or 'v17').replace('cad_vector_', '')

    wall_items: list[tuple[LineString, list, float]] = []
    win_items: list[tuple[LineString, list, float]] = []
    door_items: list[tuple[LineString, list, float]] = []
    flue_items: list[tuple[LineString, list, float]] = []

    for p in raw_prims:
        cls = int(p.get('cls', -1))
        prob = float(p.get('prob', 0.0))
        pts = p.get('points') or []
        if len(pts) < 2:
            continue
        try:
            ls = LineString(pts)
        except Exception:
            continue
        if ls.length < 8.0:
            continue
        if cls in _WALL_CLS and prob >= 0.45:
            wall_items.append((ls, pts, prob))
        elif cls in _WIN_CLS and prob >= 0.45:
            win_items.append((ls, pts, prob))
        elif (cls in _DOOR_CLS or cls in _OPEN_CLS) and prob >= 0.48:
            door_items.append((ls, pts, prob))
        elif cls in _FLUE_CLS and prob >= 0.48:
            flue_items.append((ls, pts, prob))

    wall_lines = [it[0] for it in wall_items]
    win_lines = [it[0] for it in win_items]
    door_lines = [it[0] for it in door_items]
    flue_lines = [it[0] for it in flue_items]

    features: list[dict[str, Any]] = []
    rooms_meta: list[dict[str, Any]] = []
    openings_meta: list[dict[str, Any]] = []

    if not wall_lines:
        return {'features': [], 'rooms': [], 'openings': [], 'wall_segs': [], 'stats': {'load_walls': 0, 'part_walls': 0, 'rooms': 0}}

    # ── 1. Read native DXF HATCH load-bearing cores ──
    region_box = box(*bounds_win)
    outlines = [LineString((a, b)) for e in entities if not e.dash_pattern for a, b in e.segs if math.dist(a, b) > 5]
    raw_fills = solid_fills(path, unit_factor, bounds_win)
    bearing_core = hatch_cores(path, unit_factor, region_box, wall_lines, outlines) if raw_fills else Polygon()

    # ── 2. Planar Polygonize + Box-Interior Recognition (captures ALL walls, corner pillars, L/45-deg/curved windows & flues!) ──
    drawn = [LineString(s) for e in entities if not e.text for s in e.segs if math.dist(*s) >= 60]
    box_map = _classify_closed_boxes(wall_lines, win_lines, flue_lines, door_lines, outlines, bearing_core, drawn)

    # Flues: exact closed flue boxes + fallback clustering for open X flues
    flue_polys = list(box_map['flue'])
    flue_cov = unary_union([p.buffer(30.0) for p in flue_polys]) if flue_polys else Polygon()
    rem_flue_items = [it for it in flue_items if flue_cov.is_empty or not flue_cov.intersects(it[0])]
    for cpoly, members in _cluster_lines(rem_flue_items, pad_mm=100.0):
        if len(members) < 2 and cpoly.area < 0.08e6:
            continue
        rect = cpoly.minimum_rotated_rectangle
        if rect.geom_type == 'Polygon' and 0.04e6 <= rect.area <= 2.4e6:
            flue_polys.append(rect)
    flue_union = unary_union(flue_polys) if flue_polys else Polygon()
    for idx, fp in enumerate(_clean_polys(flue_union, min_area=25_000.0), start=1):
        cen = fp.centroid
        features.append({
            'id': f'flue-{idx}',
            'kind': 'flue',
            'name': '烟道',
            'points': _poly_pts(fp),
            'anchor': [round(cen.x, 1), round(cen.y, 1)],
            'solid': True,
            'evidence': f'Calamansi ({model_tag}) + Citrange 闭环框内识别烟道',
        })

    # Windows: exact polygonized L-shaped / 45-deg / curved / straight window boxes + zero-bloat fallback for open-ended windows
    col_polys = list(box_map['column'])
    col_union = unary_union(col_polys) if col_polys else Polygon()
    closed_struct_pre = unary_union(box_map['window'] + col_polys + box_map['wall'] + box_map['load'])

    win_polys = list(box_map['window'])
    struct_cov = closed_struct_pre.buffer(35.0) if not closed_struct_pre.is_empty else Polygon()
    # Only pass strictly UNCOVERED window sub-segments to fallback so outer window lines crossing columns NEVER bulge!
    rem_win_items: list[tuple[LineString, list, float]] = []
    for ls, pts, prob in win_items:
        if struct_cov.is_empty:
            rem_win_items.append((ls, pts, prob))
        else:
            diff = ls.difference(struct_cov)
            if diff.is_empty or diff.length < 250.0:
                continue
            pieces = [diff] if diff.geom_type == 'LineString' else [
                g for g in getattr(diff, 'geoms', ()) if g.geom_type == 'LineString'
            ]
            for seg in pieces:
                if seg.length >= 250.0:
                    rem_win_items.append((seg, list(seg.coords), prob))

    for cpoly, members in _cluster_lines(rem_win_items, pad_mm=100.0):
        has_arc = any(len(pts) >= 5 for _, pts, _ in members)
        mem_lines = unary_union([ls for ls, _, _ in members])
        # Use exact tight MRR of the ACTUAL lines (0mm pad bloat!), NEVER cpoly.minimum_rotated_rectangle!
        tight_mrr = mem_lines.minimum_rotated_rectangle
        mrr_s, mrr_l = _obb_dims(tight_mrr) if tight_mrr.geom_type == 'Polygon' else (9999.0, 0.0)
        is_straight_rect = (
            (not has_arc)
            and tight_mrr.geom_type == 'Polygon'
            and 40.0 <= mrr_s <= 280.0
            and mrr_l >= 320.0
            and tight_mrr.area >= 0.025e6
            and (mem_lines.buffer(45.0).intersection(tight_mrr).area / max(tight_mrr.area, 1.0) >= 0.70)
        )
        if is_straight_rect:
            wshape = tight_mrr
        else:
            # Curved or L-shaped unclosed window: fill between Calamansi window lines that frame each other
            # (straight pairs -> band, concentric arcs -> sector); lines with no partner keep the tight 45 mm buffer.
            filled, single = _fill_window_cluster(members)
            wshape = unary_union(filled + [ls.buffer(45.0, cap_style=2, join_style=2) for ls, _, _ in single])
            wshape = make_valid(wshape).simplify(2.0, preserve_topology=True)
        if not closed_struct_pre.is_empty and not wshape.is_empty:
            wshape = wshape.difference(closed_struct_pre)
        for wp in _clean_polys(wshape, min_area=25_000.0):
            if _obb_dims(wp)[1] >= 320.0:
                win_polys.append(wp)
    win_union = unary_union(win_polys) if win_polys else Polygon()
    win_union = unary_union([win_union, *_between_tracks(win_union, closed_struct_pre)])
    final_wins = _clean_polys(win_union, min_area=20_000.0)
    # Output only: corner / bay windows become one window per straight run (+ arc pieces). `final_wins` and
    # `win_union` stay merged for room enclosure, partition subtraction and door filtering below.
    split_lines = [ls for ls, _, _ in win_items] + box_map['glass']
    out_wins: list[tuple[Polygon, bool]] = []
    for wp in final_wins:
        parts, was_split = _split_window_region(wp, split_lines)
        out_wins.extend((p, was_split) for p in parts)
    for idx, (wp, was_split) in enumerate(out_wins, start=1):
        wp_s = wp if was_split else wp.simplify(0.5, preserve_topology=True)  # split pieces keep exact shared edges
        if wp_s.geom_type != 'Polygon':
            wp_s = wp
        at = wp_s.representative_point()
        features.append({
            'id': f'window-{idx}',
            'kind': 'window',
            'name': '',
            'points': _poly_pts(wp_s),
            'anchor': [round(at.x, 1), round(at.y, 1)],
            'solid': True,
            'evidence': f'Calamansi ({model_tag}) + Citrange 闭环精确窗框',
        })

    # Load-bearing walls = DXF HATCH cores + HATCH-filled closed boxes (clipped from flues)
    bearing_parts_raw = [p for p in _clean_polys(bearing_core, min_area=2500.0)] + box_map['load']
    bearing_union = set_precision(unary_union(bearing_parts_raw), WALL_GRID) if bearing_parts_raw else Polygon()
    if not flue_union.is_empty and not bearing_union.is_empty:
        bearing_union = bearing_union.difference(flue_union, grid_size=WALL_GRID)

    load_polys = _clean_polys(bearing_union, min_area=4000.0)
    for idx, lp in enumerate(sorted(load_polys, key=lambda p: (p.bounds[0], p.bounds[1])), start=1):
        lp_s = lp.simplify(0.5, preserve_topology=True)
        if lp_s.geom_type != 'Polygon':
            lp_s = lp
        at = lp_s.representative_point()
        holes = _poly_holes(lp_s)
        features.append({
            'id': f'bearing-body-{idx}',
            'kind': 'wall-load',
            'name': '',
            'points': _poly_pts(lp_s),
            'anchor': [round(at.x, 1), round(at.y, 1)],
            'solid': True,
            'evidence': '原图实心 HATCH 承重墙/柱核心 · Citrange 闭环核验',
            **({'holes': holes} if holes else {}),
        })

    # Partition walls = exact 0.00mm polygonized closed wall boxes + fallback open-ended parallel wall pairs
    # (NO destructive buffer(±24, join_style=2) which distorts 45-deg corners!)
    closed_wall_union = unary_union(box_map['wall'] + col_polys + load_polys) if (box_map['wall'] or col_polys or load_polys) else Polygon()
    # the full drawn faces, and the model's own pieces of them where a face was taken for something else
    open_walls = _fallback_pair_walls(box_map['faces'] + wall_lines, closed_wall_union)
    solid_wall_union = make_valid(unary_union([closed_wall_union, *open_walls])) if open_walls else closed_wall_union
    if pockets := _corner_pockets(unary_union([solid_wall_union, win_union]), box_map['faces'] + win_lines):
        solid_wall_union = make_valid(unary_union([solid_wall_union, *pockets]))

    # Emit standalone corner columns (not already HATCH load-bearing) as `column` so pillars stand out cleanly!
    col_clean = col_union.difference(bearing_union) if (not col_union.is_empty and not bearing_union.is_empty) else col_union
    col_final = _clean_polys(col_clean, min_area=15_000.0)
    for idx, cp in enumerate(col_final, start=1):
        cp_s = cp.simplify(0.5, preserve_topology=True)
        if cp_s.geom_type != 'Polygon':
            cp_s = cp
        at = cp_s.representative_point()
        features.append({
            'id': f'column-{idx}',
            'kind': 'column',
            'name': '',
            'points': _poly_pts(cp_s),
            'anchor': [round(at.x, 1), round(at.y, 1)],
            'solid': True,
            'evidence': f'Calamansi ({model_tag}) + Citrange 闭环墙柱识别',
        })

    def _only_areal(geom):
        if geom is None or geom.is_empty:
            return Polygon()
        if geom.geom_type in ('Polygon', 'MultiPolygon'):
            return geom
        polys = _clean_polys(geom, min_area=1.0)
        return unary_union(polys) if polys else Polygon()

    # Zero-crack exact boolean subtraction (polygonized cells already share exact boundaries!)
    part_geom = _only_areal(set_precision(_only_areal(solid_wall_union), WALL_GRID))
    for sub_geom in (bearing_union, col_union, flue_union, win_union):
        sub_a = _only_areal(sub_geom)
        if not sub_a.is_empty and not part_geom.is_empty:
            part_geom = _only_areal(part_geom.difference(sub_a, grid_size=WALL_GRID))

    part_polys = _clean_polys(part_geom, min_area=5000.0)
    for idx, pp in enumerate(sorted(part_polys, key=lambda p: (p.bounds[0], p.bounds[1])), start=1):
        pp_s = pp.simplify(0.5, preserve_topology=True)
        if pp_s.geom_type != 'Polygon':
            pp_s = pp
        at = pp_s.representative_point()
        holes = _poly_holes(pp_s)
        features.append({
            'id': f'partition-body-{idx}',
            'kind': 'wall-partition',
            'name': '',
            'points': _poly_pts(pp_s),
            'anchor': [round(at.x, 1), round(at.y, 1)],
            'solid': True,
            'wallBasis': 'inferred',
            'evidence': f'Calamansi ({model_tag}) + Citrange 闭环实心墙',
            **({'holes': holes} if holes else {}),
        })

    # ── 3. Cluster explicit doors ──
    door_chords: list[LineString] = []
    for idx, (cpoly, members) in enumerate(_cluster_lines(door_items, pad_mm=130.0), start=1):
        _, l_side = _obb_dims(cpoly)
        if not (450.0 <= l_side <= 2600.0):
            continue
        jamb = cpoly.buffer(160.0).intersection(solid_wall_union)
        jparts = _clean_polys(jamb, min_area=500.0)
        if len(jparts) >= 2:
            jparts.sort(key=lambda g: g.area, reverse=True)
            c1, c2 = jparts[0].centroid, jparts[1].centroid
            chord = LineString([c1, c2]) if 450.0 <= c1.distance(c2) <= 2500.0 else max((m[0] for m in members), key=lambda s: s.length)
        else:
            chord = max((m[0] for m in members), key=lambda s: s.length)
        door_chords.append(chord)
        a, b = list(chord.coords)[0], list(chord.coords)[-1]
        mid = [(a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5]
        openings_meta.append({'kind': 'door', 'a': [round(a[0], 1), round(a[1], 1)], 'b': [round(b[0], 1), round(b[1], 1)], 'width': round(chord.length)})
        features.append({
            'id': f'door-{idx}',
            'kind': 'door',
            'name': '',
            'points': [[round(a[0], 1), round(a[1], 1)], [round(b[0], 1), round(b[1], 1)]],
            'anchor': [round(mid[0], 1), round(mid[1], 1)],
            'solid': False,
            'evidence': f'Calamansi ({model_tag}) 门符号 · Citrange 门洞',
        })

    # ── 4. Watertight Room Enclosure via plan.read() on AI-cleaned WALL+WINDOW linework ──
    clean_ents: list[Any] = []
    for ls in wall_lines + win_lines:
        coords = list(ls.coords)
        segs = [(coords[k], coords[k + 1]) for k in range(len(coords) - 1) if math.dist(coords[k], coords[k + 1]) >= 5.0]
        if segs:
            e = cad.Ent('LWPOLYLINE' if len(segs) > 1 else 'LINE', 'WALL_AI')
            e.segs = segs
            e.pts = [p for s in segs for p in s]
            clean_ents.append(e)
    for ls, _, _ in door_items:
        coords = list(ls.coords)
        segs = [(coords[k], coords[k + 1]) for k in range(len(coords) - 1) if math.dist(coords[k], coords[k + 1]) >= 5.0]
        if segs:
            e = cad.Ent('LWPOLYLINE' if len(segs) > 1 else 'LINE', 'DOOR_AI')
            e.segs = segs
            e.pts = [p for s in segs for p in s]
            clean_ents.append(e)
    for e in entities:
        if e.text:
            clean_ents.append(e)

    # Every solid found above stops the room flood, not only the lines Calamansi named: a wall face it missed was already
    # repaired when the wall body was closed, and an open face here would lose the whole room. Flues do not block (they
    # count in the room area).
    block_geoms = [*raw_fills, *col_final, *load_polys, *part_polys, *final_wins]
    fill_edges = [edge for fill in block_geoms for ring in (fill.exterior, *fill.interiors)
                  for edge in zip(ring.coords, ring.coords[1:])]
    plan_res = plan.read(clean_ents, win=tuple(bounds_win), wall_layers_=['WALL_AI'], block=fill_edges)

    placed: list[Point] = []
    for op in plan_res.get('openings') or []:
        if not (op.get('a') and op.get('b')):
            continue
        op_mid = ((op['a'][0] + op['b'][0]) * 0.5, (op['a'][1] + op['b'][1]) * 0.5)
        openings_meta.append({
            'kind': op.get('kind', 'opening'),
            'a': [round(op['a'][0], 1), round(op['a'][1], 1)],
            'b': [round(op['b'][0], 1), round(op['b'][1], 1)],
            'width': round(math.dist(op['a'], op['b'])),
            'outside': bool(op.get('outside')),
        })
        if not any(math.hypot(op_mid[0] - c.centroid.x, op_mid[1] - c.centroid.y) < 260.0 for c in door_chords):
            w = math.dist(op['a'], op['b'])
            # both jambs drawn: a threshold line along the wall face does not close the opening, only a line inside it does
            walls_read, framed = plan_res.get('walls') or [], op.get('drawn_jambs') == 2
            clear = plan.opening_is_clear(op, walls_read, use_jamb=True) or (framed and plan.opening_is_clear(op, walls_read, reach=45))
            here = Point(op_mid)
            if 600.0 <= w <= 1220.0 and clear and not any(here.distance(q) < 260.0 for q in placed):
                if not (not win_union.is_empty and LineString([op['a'], op['b']]).intersects(win_union.buffer(80.0))):
                    features.append({
                        'id': f'door-{len(door_chords) + len(openings_meta)}',
                        'kind': 'door',
                        'name': '',
                        'points': [[round(op['a'][0], 1), round(op['a'][1], 1)], [round(op['b'][0], 1), round(op['b'][1], 1)]],
                        'anchor': [round(op_mid[0], 1), round(op_mid[1], 1)],
                        'solid': False,
                        'evidence': 'Citrange 门洞封口（墙洞宽度，无门扇符号）',
                    })
                    placed.append(here)

    # Vector-snap every raster room from plan.read() flush onto exact CAD vector solids (eliminates 40mm diagonal staircases!)
    # IMPORTANT:
    #   1. Do NOT subtract flues from room polygons (keep flue separately editable, and union adjacent corner flues
    #      into their host room so kitchen area includes the flue footprint and countertop walls remain continuous!).
    #   2. Cut `grown` along extended door/opening threshold lines so buffer(55) NEVER leaks past a door jamb
    #      into protruding 55x65mm ears!
    # Build solid_deduct strictly from final clean wall/column/window polygons (never raw pre-subtraction
    # solid_wall_union, which may still overlap flues!). That way flues can cleanly merge into host rooms!
    deduct_parts = [*load_polys, *part_polys, *col_final, *final_wins]
    solid_deduct = unary_union(deduct_parts) if deduct_parts else Polygon()
    wall_snap_zone = solid_deduct.buffer(65.0) if not solid_deduct.is_empty else Polygon()
    cad_labels = plan.room_names(entities, bounds_win)

    opening_cut_lines: list[LineString] = []
    for ch in door_chords:
        if ch.length >= 300.0:
            opening_cut_lines.append(_extend_line(ch, ext_mm=160.0))
    for op in plan_res.get('openings') or []:
        if op.get('a') and op.get('b'):
            ols = LineString([op['a'], op['b']])
            if ols.length >= 300.0:
                opening_cut_lines.append(_extend_line(ols, ext_mm=160.0))
    opening_barriers = unary_union([ls.buffer(2.0, cap_style=2) for ls in opening_cut_lines]) if opening_cut_lines else Polygon()

    raw_rooms: list[tuple[Polygon, str]] = []
    for r in (plan_res.get('rooms') or []) + (plan_res.get('unnamed') or []):
        rpts = r.get('poly') or []
        if len(rpts) < 3:
            continue
        # A raster ring with a zero-width spike repairs to Polygon + LineString: keep the largest real face
        # instead of dropping the whole room.
        parts = _clean_polys(Polygon(rpts), min_area=1.0)
        rp = max(parts, key=lambda g: g.area) if parts else None
        if rp is None or rp.area < 0.5e6:
            continue
        if not flue_union.is_empty and rp.area < 2.4e6:
            if rp.intersection(flue_union).area / max(rp.area, 1.0) > 0.35:
                continue
        raw_rooms.append((rp, str(r.get('name') or '').strip()))

    final_rooms: list[list[Any]] = []  # [Polygon, name, has_flue]
    for idx_r, (rp, rname) in enumerate(raw_rooms):
        if not solid_deduct.is_empty:
            other_u = unary_union([raw_rooms[j][0] for j in range(len(raw_rooms)) if j != idx_r]) if len(raw_rooms) > 1 else Polygon()
            grown = rp.buffer(55.0, join_style=2).intersection(wall_snap_zone)
            if not opening_barriers.is_empty and not grown.is_empty:
                # Slice off any expansion that crossed a door/opening threshold line!
                rp_core = rp.buffer(-2.0)
                if rp_core.is_empty:
                    rp_core = rp
                sliced = grown.difference(opening_barriers)
                kept_pieces = [p for p in _clean_polys(sliced, min_area=50.0) if p.intersects(rp_core)]
                grown = unary_union(kept_pieces) if kept_pieces else Polygon()
            rp_snapped = rp.union(grown).difference(solid_deduct, grid_size=WALL_GRID)
            if not other_u.is_empty:
                rp_snapped = rp_snapped.difference(other_u, grid_size=WALL_GRID)
            rp = rp_snapped
        for fp in _clean_polys(rp, min_area=0.95e6):
            fp_s = _clean_room_outline(fp, solid_deduct)
            if fp_s.geom_type == 'Polygon' and fp_s.area >= 0.95e6:
                nm = rname
                if not nm and _is_lift(fp_s, drawn):
                    nm = LIFT_NAME
                if not nm:
                    for lname, (lx, ly) in cad_labels:
                        if fp_s.contains(Point(lx, ly)):
                            nm = lname
                            break
                final_rooms.append([fp_s, nm, False])

    healed = _reclaim_slivers([r[0] for r in final_rooms], unary_union([solid_deduct, flue_union]))
    for row, shape in zip(final_rooms, healed):
        if shape is not row[0]:
            row[0] = _clean_room_outline(shape, solid_deduct)

    # Absorb each unambiguous interior corner flue into its adjacent host room's outline & area
    # (matching Rule Citrange `flue.py`: flue stays separately editable while its footprint counts in kitchen/room area!)
    flue_parts_final = _clean_polys(flue_union, min_area=20_000.0) if not flue_union.is_empty else []
    for fpoly in flue_parts_final:
        f_buf = fpoly.buffer(28.0)
        f_perim = max(fpoly.length, 1.0)
        best_idx = -1
        best_sc = 0.0
        for ri, (rpoly, rnm, _) in enumerate(final_rooms):
            use = room_kind(rnm or '')
            if use == 'balcony':
                continue
            shared = rpoly.boundary.intersection(f_buf).length
            ov = rpoly.intersection(fpoly).area
            is_wet = in_group(use, 'gusset')
            if shared >= 0.30 * f_perim or ov >= 0.45 * fpoly.area or (is_wet and shared >= 0.20 * f_perim):
                sc = shared + (200.0 if is_wet else 0.0)
                if sc > best_sc:
                    best_sc = sc
                    best_idx = ri
        if best_idx >= 0:
            host_poly = final_rooms[best_idx][0]
            # Bridge any 20-40mm raster gap between the room floor and the flue's inner face before unioning
            bridge = fpoly.buffer(45.0, join_style=2).intersection(host_poly.buffer(45.0, join_style=2))
            merged = unary_union([host_poly, fpoly.buffer(3.0, join_style=2), bridge])
            if not solid_deduct.is_empty:
                merged = merged.difference(solid_deduct, grid_size=WALL_GRID)
            other_rooms_u = unary_union([final_rooms[j][0] for j in range(len(final_rooms)) if j != best_idx]) if len(final_rooms) > 1 else Polygon()
            if not other_rooms_u.is_empty:
                merged = merged.difference(other_rooms_u, grid_size=WALL_GRID)
            parts = _clean_polys(merged, min_area=0.95e6)
            if parts:
                best_m = max(parts, key=lambda g: g.area)
                # Drop tiny raster-gap sliver holes (< 0.05 m^2) that are not real structural columns
                if best_m.interiors:
                    real_holes = [h for h in best_m.interiors if Polygon(h).area >= 50_000.0]
                    best_m = make_valid(Polygon(best_m.exterior, real_holes))
                    if not solid_deduct.is_empty:
                        best_m = best_m.difference(solid_deduct, grid_size=WALL_GRID)
                        parts2 = _clean_polys(best_m, min_area=0.95e6)
                        if parts2:
                            best_m = max(parts2, key=lambda g: g.area)
                if best_m.geom_type == 'Polygon' and not best_m.interiors and best_m.area >= host_poly.area * 0.98:
                    final_rooms[best_idx][0] = _clean_room_outline(best_m, solid_deduct)
                    final_rooms[best_idx][2] = True

    final_rooms.sort(key=lambda item: item[0].area, reverse=True)
    door_lines = [LineString(f['points']) for f in features if f.get('kind') == 'door' and len(f.get('points') or []) == 2]
    for idx, (rp, matched_name, has_flue) in enumerate(final_rooms, start=1):
        at = rp.representative_point()
        kind = 'balcony' if room_kind(matched_name or '') == 'balcony' else 'room'
        area_m2 = round(rp.area / 1e6, 2)
        pts = _poly_pts(rp)
        ev = 'Calamansi 清洗 · Citrange 闭环净面；对角交叉线标出的电梯或井道' if matched_name == LIFT_NAME else \
            'Calamansi 清洗 · Citrange 闭环净面；名称来自图面文字' if matched_name else 'Calamansi 清洗 · Citrange 闭环净面；待 Clementine 命名'
        if has_flue:
            ev += '；面积包含烟道投影'
        if kind != 'balcony' and (ac := _ac_outdoor_evidence(rp, entities, door_lines)):
            kind, matched_name, ev = 'ac-outdoor', ac[0], f'Citrange 闭环净面；{ac[1]}'
        feat = {
            'id': f'{kind}-{idx}',
            'kind': kind,
            'name': matched_name,
            'points': pts,
            'anchor': [round(at.x, 1), round(at.y, 1)],
            'area': area_m2,
            'solid': True,
            'evidence': ev,
        }
        features.insert(idx - 1, feat)
        rooms_meta.append({
            'id': feat['id'],
            'kind': kind,
            'name': matched_name,
            'polygon': pts,
            'anchor': feat['anchor'],
            'area': area_m2,
            'perimeter': round(rp.length / 1000.0, 2),
        })

    # ── 5. Preserve native dashed beams from DXF ──
    wall_segs = [list(ls.coords)[:2] for ls in wall_lines if len(ls.coords) >= 2]
    try:
        beam_analysis = detect_beams(entities, wall_segs)
        for idx, beam in enumerate(beam_analysis.for_drawing, start=1):
            at = beam.shape.representative_point()
            features.append({
                'id': f'beam-{idx}',
                'kind': 'beam',
                'name': '',
                'points': [[round(x, 1), round(y, 1)] for x, y in beam.points],
                'anchor': [round(at.x, 1), round(at.y, 1)],
                'dashed': bool(beam.dashed),
                'evidence': beam.evidence,
            })
    except Exception:
        pass

    return {
        'features': features,
        'rooms': rooms_meta,
        'openings': openings_meta,
        'wall_segs': wall_segs,
        'stats': {
            'load_walls': len(load_polys),
            'part_walls': len(part_polys),
            'columns': len(col_final),
            'windows': len(out_wins),
            'doors': len(door_chords),
            'flues': len(_clean_polys(flue_union, min_area=25_000.0)),
            'rooms': len(final_rooms),
        },
    }
