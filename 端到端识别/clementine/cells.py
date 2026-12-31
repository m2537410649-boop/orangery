"""Vector Atomic Cell Decomposition & Candidate Opening Edge Features for Clementine v02.

Shared identically by BOTH dataset generation (MSD/ResPlan/CubiCasa5K with doors stripped)
and live CAD inference (Calamansi raw primitives), guaranteeing zero train/inference geometry gap.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Point, Polygon
from shapely.ops import polygonize, unary_union

CELL_NODE_DIM = 16
CUT_EDGE_DIM = 18


def _obb_dims(poly: Polygon) -> Tuple[float, float]:
    try:
        rc = list(poly.minimum_rotated_rectangle.exterior.coords)
        if len(rc) >= 4:
            e1 = math.hypot(rc[1][0] - rc[0][0], rc[1][1] - rc[0][1])
            e2 = math.hypot(rc[2][0] - rc[1][0], rc[2][1] - rc[1][1])
            return (min(e1, e2), max(e1, e2))
    except Exception:
        pass
    minx, miny, maxx, maxy = poly.bounds
    w, h = max(1e-3, maxx - minx), max(1e-3, maxy - miny)
    return (min(w, h), max(w, h))


def _solidity(poly: Polygon) -> float:
    ha = poly.convex_hull.area
    return float(poly.area / max(ha, 1e-6))


def _cluster_lines(geoms: Sequence[LineString], pad: float = 0.10) -> List[Polygon]:
    if not geoms:
        return []
    merged = unary_union([g.buffer(pad, cap_style=2, join_style=2) for g in geoms])
    if merged.is_empty:
        return []
    if merged.geom_type == "Polygon":
        return [merged]
    if merged.geom_type == "MultiPolygon":
        return list(merged.geoms)
    return []


def _extract_candidate_rays(
    wall_lines: Sequence[LineString],
    wall_union: Any,
    win_union: Any,
    max_span: float = 4.2,
) -> List[Tuple[LineString, bool, bool]]:
    """
    Cast rays from every free wall jamb along the wall axis up to `max_span` meters.
    Returns list of (line, hits_window, hits_jamb_end).
    """
    target_union = unary_union([wall_union, win_union]) if win_union is not None else wall_union
    wall_hull = target_union.convex_hull

    free_jambs: List[Tuple[float, float, float, float]] = []
    for ls in wall_lines:
        # Filter out short double-line wall end-caps (18-35cm jamb caps) that shoot spurious sideways rays!
        if ls.length < 0.38:
            continue
        coords = list(ls.coords)
        p0, p1 = coords[0], coords[1]
        l0 = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        if l0 > 1e-4:
            dx, dy = (p0[0] - p1[0]) / l0, (p0[1] - p1[1]) / l0
            if not target_union.contains(Point(p0[0] + dx * 0.22, p0[1] + dy * 0.22)):
                free_jambs.append((p0[0], p0[1], dx, dy))
        pn, pm = coords[-1], coords[-2]
        ln = math.hypot(pn[0] - pm[0], pn[1] - pm[1])
        if ln > 1e-4:
            dx, dy = (pn[0] - pm[0]) / ln, (pn[1] - pm[1]) / ln
            if not target_union.contains(Point(pn[0] + dx * 0.22, pn[1] + dy * 0.22)):
                free_jambs.append((pn[0], pn[1], dx, dy))

    # Deduplicate parallel faces of double-line walls (within 0.28m)
    dedup: List[Tuple[float, float, float, float]] = []
    for x, y, dx, dy in free_jambs:
        dup = False
        for ox, oy, odx, ody in dedup:
            if math.hypot(x - ox, y - oy) < 0.28 and (dx * odx + dy * ody) > 0.85:
                dup = True
                break
        if not dup:
            dedup.append((x, y, dx, dy))

    rays: List[Tuple[LineString, bool, bool]] = []
    for i, (x, y, dx, dy) in enumerate(dedup):
        sx, sy = x + dx * 0.16, y + dy * 0.16
        ex, ey = x + dx * max_span, y + dy * max_span
        ray = LineString([(sx, sy), (ex, ey)])
        hit = ray.intersection(target_union)
        if hit.is_empty:
            continue
        origin = Point(x, y)
        hit_pts: List[Point] = []
        if hit.geom_type == "Point":
            hit_pts = [hit]
        elif hit.geom_type == "LineString":
            hit_pts = [Point(hit.coords[0]), Point(hit.coords[-1])]
        elif hasattr(hit, "geoms"):
            for g in hit.geoms:
                if g.geom_type == "Point":
                    hit_pts.append(g)
                elif g.geom_type == "LineString":
                    hit_pts.append(Point(g.coords[0]))
                    hit_pts.append(Point(g.coords[-1]))
        if not hit_pts:
            continue
        nearest = min(hit_pts, key=lambda pt: origin.distance(pt))
        dist = origin.distance(nearest)
        if dist < 0.35 or dist > max_span:
            continue
        mid = Point((x + nearest.x) * 0.5, (y + nearest.y) * 0.5)
        if not wall_hull.contains(mid):
            continue

        # Check whether target end hits a window vs wall, and whether opposite side is also a free jamb
        hits_win = bool(win_union is not None and win_union.distance(nearest) < 0.12 and wall_union.distance(nearest) > 0.10)
        hits_jamb = False
        for j, (ox, oy, odx, ody) in enumerate(dedup):
            if j == i:
                continue
            if math.hypot(nearest.x - ox, nearest.y - oy) < 0.32 and (dx * odx + dy * ody) < -0.75:
                hits_jamb = True
                break

        # Extend slightly into barriers on both ends (+0.14m) so polygonize cuts cleanly without micro-gaps
        line = LineString([
            (x - dx * 0.12, y - dy * 0.12),
            (nearest.x + dx * 0.14, nearest.y + dy * 0.14),
        ])
        # Deduplicate overlapping opposing rays (keep the one with stronger jamb_both_sides signal)
        merged_dup = False
        for k, (rl, rw, rj) in enumerate(rays):
            if line.centroid.distance(rl.centroid) < 0.30 and abs(line.length - rl.length) < 0.50:
                if hits_jamb and not rj:
                    rays[k] = (line, hits_win, True)
                merged_dup = True
                break
        if not merged_dup:
            rays.append((line, hits_win, hits_jamb))
    return rays


def _door_cut_lines(door_clusters: Sequence[Polygon], wall_union: Any) -> List[LineString]:
    cuts: List[LineString] = []
    for dc in door_clusters:
        try:
            rc = list(dc.minimum_rotated_rectangle.exterior.coords)
            span = max(
                math.hypot(rc[1][0] - rc[0][0], rc[1][1] - rc[0][1]),
                math.hypot(rc[2][0] - rc[1][0], rc[2][1] - rc[1][1]),
            )
        except Exception:
            continue
        if span < 0.45 or span > 2.8:
            continue
        jamb = dc.buffer(0.18).intersection(wall_union)
        if jamb.is_empty:
            continue
        parts = [jamb] if jamb.geom_type == "Polygon" else (list(jamb.geoms) if hasattr(jamb, "geoms") else [])
        parts = [g for g in parts if not g.is_empty]
        if len(parts) >= 2:
            parts.sort(key=lambda g: g.area, reverse=True)
            c1, c2 = parts[0].centroid, parts[1].centroid
            d = c1.distance(c2)
            if 0.45 <= d <= 2.6:
                dx, dy = (c2.x - c1.x) / d, (c2.y - c1.y) / d
                cuts.append(LineString([(c1.x - dx * 0.12, c1.y - dy * 0.12), (c2.x + dx * 0.12, c2.y + dy * 0.12)]))
    return cuts


def decompose_atomic_cells(
    wall_lines: Sequence[LineString],
    window_lines: Sequence[LineString],
    door_lines: Sequence[LineString] = (),
    flue_lines: Sequence[LineString] = (),
    wall_pad: float = 0.10,
) -> Dict[str, Any]:
    """
    Decompose a floorplan (meters) into watertight, zero-gap vector atomic cells
    and classify every adjacent cell pair as either a SOLID barrier edge or a CANDIDATE cut edge.
    """
    if not wall_lines:
        return {"cells": [], "x_cell": np.zeros((0, CELL_NODE_DIM), np.float32), "edge_index": np.zeros((2, 0), np.int64), "edge_attr": np.zeros((0, CUT_EDGE_DIM), np.float32), "cand_pairs": [], "win_clusters": [], "door_clusters": [], "flue_clusters": []}

    wall_union = unary_union([w.buffer(wall_pad, cap_style=2, join_style=2) for w in wall_lines])
    win_union = unary_union([w.buffer(wall_pad, cap_style=2, join_style=2) for w in window_lines]) if window_lines else None
    solid_barrier = unary_union([wall_union, win_union]) if win_union is not None else wall_union

    win_clusters = _cluster_lines(window_lines, pad=0.09)
    door_clusters = _cluster_lines(door_lines, pad=0.14)
    flue_clusters = _cluster_lines(flue_lines, pad=0.12)

    ray_infos = _extract_candidate_rays(wall_lines, wall_union, win_union, max_span=4.2)
    door_cuts = _door_cut_lines(door_clusters, wall_union)

    all_cut_lines: List[LineString] = [r[0] for r in ray_infos] + door_cuts
    # Step 1: Seal exterior openings to discover the full indoor footprint
    seal_parts = [solid_barrier]
    if all_cut_lines:
        seal_parts.append(unary_union([c.buffer(0.04, cap_style=2) for c in all_cut_lines]))
    sealed = unary_union(seal_parts)

    holes: List[Polygon] = []
    sealed_polys = [sealed] if sealed.geom_type == "Polygon" else (list(sealed.geoms) if sealed.geom_type == "MultiPolygon" else [])
    for sp in sealed_polys:
        for ring in sp.interiors:
            hp = Polygon(ring)
            if not hp.is_valid:
                hp = hp.buffer(0)
            if hp.geom_type == "MultiPolygon":
                holes.extend(g for g in hp.geoms if g.area >= 0.45)
            elif hp.geom_type == "Polygon" and hp.area >= 0.45:
                holes.append(hp)

    if not holes:
        return {"cells": [], "x_cell": np.zeros((0, CELL_NODE_DIM), np.float32), "edge_index": np.zeros((2, 0), np.int64), "edge_attr": np.zeros((0, CUT_EDGE_DIM), np.float32), "cand_pairs": [], "win_clusters": win_clusters, "door_clusters": door_clusters, "flue_clusters": flue_clusters}

    # Reconstruct seamless indoor clear-space footprint (closing 0.04m cut-knife slits, preserving solid walls)
    indoor_space = unary_union([h.buffer(0.055, join_style=2) for h in holes]).difference(solid_barrier)
    if not indoor_space.is_valid:
        indoor_space = indoor_space.buffer(0)

    # Filter out flue shafts from indoor space
    flue_union = unary_union(flue_clusters) if flue_clusters else None

    # Step 2: Polygonize indoor_space boundary + clipped candidate cut lines -> ZERO-GAP atomic cells!
    linework: List[Any] = [indoor_space.boundary]
    for cl in all_cut_lines:
        clipped = cl.intersection(indoor_space.buffer(0.02))
        if not clipped.is_empty:
            linework.append(clipped)

    merged_lines = unary_union(linework)
    raw_cells = list(polygonize(merged_lines))

    # Keep polygons inside indoor_space, rejecting tiny slivers or flue shafts
    cells: List[Polygon] = []
    tiny_cells: List[Polygon] = []
    for p in raw_cells:
        if not p.is_valid:
            p = p.buffer(0)
        if p.geom_type != "Polygon" or p.area < 0.08:
            continue
        if not indoor_space.contains(p.representative_point()):
            continue
        if flue_union is not None and p.area < 2.0:
            if p.intersection(flue_union).area / max(p.area, 1e-6) > 0.40:
                continue
        s_side, _ = _obb_dims(p)
        if p.area < 0.45 or s_side < 0.32:
            tiny_cells.append(p)
        else:
            cells.append(p)

    # Absorb tiny micro-cells into their best virtual-edge neighbor so no holes remain inside rooms
    for tc in tiny_cells:
        best_i = -1
        best_len = 0.0
        for i, cp in enumerate(cells):
            if cp.intersects(tc):
                shared = cp.boundary.intersection(tc.boundary)
                sl = float(shared.length) if not shared.is_empty else 0.0
                if sl > best_len:
                    best_len = sl
                    best_i = i
        if best_i >= 0:
            u = unary_union([cells[best_i], tc])
            if u.geom_type == "Polygon":
                cells[best_i] = u

    n = len(cells)
    if n == 0:
        return {"cells": [], "x_cell": np.zeros((0, CELL_NODE_DIM), np.float32), "edge_index": np.zeros((2, 0), np.int64), "edge_attr": np.zeros((0, CUT_EDGE_DIM), np.float32), "cand_pairs": [], "win_clusters": win_clusters, "door_clusters": door_clusters, "flue_clusters": flue_clusters}

    # Exterior boundary band of the whole apartment
    try:
        apt_hull = unary_union([c.buffer(0.26, join_style=2) for c in cells]).buffer(-0.26, join_style=2)
        apt_outer_band = apt_hull.boundary.buffer(0.35)
    except Exception:
        apt_outer_band = None

    # Precompute cell node features (16 dims)
    areas = np.array([max(1e-3, float(c.area)) for c in cells], dtype=np.float64)
    perims = np.array([max(1e-3, float(c.length)) for c in cells], dtype=np.float64)
    total_area = float(areas.sum())
    cell_bounds = [c.bounds for c in cells]
    cell_buf_wall = [c.buffer(0.28) for c in cells]

    ext_lens = np.zeros(n, dtype=np.float64)
    win_lens = np.zeros(n, dtype=np.float64)
    has_flue = np.zeros(n, dtype=np.float64)
    short_sides = np.zeros(n, dtype=np.float64)
    long_sides = np.zeros(n, dtype=np.float64)
    solidities = np.zeros(n, dtype=np.float64)

    for i, c in enumerate(cells):
        s_side, l_side = _obb_dims(c)
        short_sides[i] = max(0.1, s_side)
        long_sides[i] = max(0.1, l_side)
        solidities[i] = _solidity(c)
        if apt_outer_band is not None:
            try:
                ext_lens[i] = float(c.boundary.intersection(apt_outer_band).length)
            except Exception:
                ext_lens[i] = 0.0
        for wc in win_clusters:
            if cell_buf_wall[i].intersects(wc):
                try:
                    rl = float(c.boundary.intersection(wc.buffer(0.18)).length)
                    win_lens[i] += max(0.0, rl - 0.24)
                except Exception:
                    pass
        if ext_lens[i] > 0.2:
            win_lens[i] = min(win_lens[i], ext_lens[i])
        if flue_union is not None and cell_buf_wall[i].intersects(flue_union):
            has_flue[i] = 1.0

    # Discover adjacent cell pairs:
    # (1) Virtual candidate cut edges (cells directly touching along a candidate cut line, zero gap!)
    # (2) Solid-wall adjacency edges (cells separated by a ~200mm solid wall, for GNN context!)
    cand_pairs: List[Dict[str, Any]] = []
    solid_pairs: List[Tuple[int, int, float]] = []

    door_union = unary_union(door_clusters) if door_clusters else None
    door_cut_union = unary_union([dc.buffer(0.16) for dc in door_cuts]) if door_cuts else None

    for i in range(n):
        b1 = cell_bounds[i]
        for j in range(i + 1, n):
            b2 = cell_bounds[j]
            if b1[2] + 0.35 < b2[0] or b2[2] + 0.35 < b1[0] or b1[3] + 0.35 < b2[1] or b2[3] + 0.35 < b1[1]:
                continue
            # Check direct zero-gap shared boundary (candidate cut edge!)
            shared = cells[i].boundary.intersection(cells[j].boundary)
            shared_len = float(shared.length) if not shared.is_empty else 0.0
            if shared_len >= 0.25:
                # Extract representative cut segment endpoints
                segs = []
                if shared.geom_type == "LineString":
                    segs = [shared]
                elif shared.geom_type == "MultiLineString":
                    segs = list(shared.geoms)
                elif hasattr(shared, "geoms"):
                    segs = [g for g in shared.geoms if g.geom_type == "LineString"]
                if not segs:
                    continue
                main_seg = max(segs, key=lambda s: s.length)
                p_start = Point(main_seg.coords[0])
                p_end = Point(main_seg.coords[-1])

                # Check ray properties: does this cut hit a window? Are both ends wall jambs?
                hits_win = False
                jamb_both = False
                best_ray_d = 0.35
                for rl, rw, rj in ray_infos:
                    d = main_seg.centroid.distance(rl)
                    if d < best_ray_d:
                        best_ray_d = d
                        hits_win = rw
                        jamb_both = rj

                # Also check direct geometry at the two ends of this shared cut segment
                end1_wall = wall_union.distance(p_start) < 0.18
                end2_wall = wall_union.distance(p_end) < 0.18
                end1_win = bool(win_union is not None and win_union.distance(p_start) < 0.18 and not end1_wall)
                end2_win = bool(win_union is not None and win_union.distance(p_end) < 0.18 and not end2_wall)
                if end1_win or end2_win:
                    hits_win = True

                has_door_cue = False
                if door_union is not None and main_seg.buffer(0.25).intersects(door_union):
                    has_door_cue = True
                if door_cut_union is not None and main_seg.intersects(door_cut_union):
                    has_door_cue = True

                # Crucial architectural cue: what happens to solidity & compactness if we MERGE i and j?
                merged_poly = unary_union([cells[i], cells[j]])
                if merged_poly.geom_type == "Polygon":
                    m_sol = _solidity(merged_poly)
                    ms, ml = _obb_dims(merged_poly)
                    m_aspect = min(10.0, ml / max(0.1, ms))
                else:
                    m_sol = 0.5
                    m_aspect = 3.0
                avg_sol = (areas[i] * solidities[i] + areas[j] * solidities[j]) / (areas[i] + areas[j])
                sol_delta = m_sol - avg_sol

                # Width ratio: if shared_len ≈ full width of cell i or j, this cut slices straight across a room!
                w_ratio_i = min(1.5, shared_len / short_sides[i])
                w_ratio_j = min(1.5, shared_len / short_sides[j])
                max_w_ratio = max(w_ratio_i, w_ratio_j)
                min_w_ratio = min(w_ratio_i, w_ratio_j)

                cand_pairs.append({
                    "u": i,
                    "v": j,
                    "seg": main_seg,
                    "len": shared_len,
                    "hits_win": 1.0 if hits_win else 0.0,
                    "jamb_both": 1.0 if jamb_both else 0.0,
                    "both_wall_ends": 1.0 if (end1_wall and end2_wall) else 0.0,
                    "has_door_cue": 1.0 if has_door_cue else 0.0,
                    "m_sol": m_sol,
                    "sol_delta": sol_delta,
                    "m_aspect": m_aspect,
                    "max_w_ratio": max_w_ratio,
                    "min_w_ratio": min_w_ratio,
                })
            elif cell_buf_wall[i].intersects(cells[j]):
                try:
                    slen = float(cells[i].boundary.intersection(cell_buf_wall[j]).length)
                except Exception:
                    slen = 0.4
                if slen >= 0.25:
                    solid_pairs.append((i, j, slen))

    # Build node feature matrix (N, 16)
    cand_deg = np.zeros(n, dtype=np.float64)
    solid_deg = np.zeros(n, dtype=np.float64)
    for cp in cand_pairs:
        cand_deg[cp["u"]] += 1
        cand_deg[cp["v"]] += 1
    for u, v, _ in solid_pairs:
        solid_deg[u] += 1
        solid_deg[v] += 1

    x_cell = np.zeros((n, CELL_NODE_DIM), dtype=np.float32)
    for i in range(n):
        aspect = min(10.0, long_sides[i] / short_sides[i])
        comp = min(1.0, (4.0 * math.pi * areas[i]) / max(1e-4, perims[i] ** 2))
        x_cell[i] = [
            math.log(areas[i] + 0.3),                    # 0: log area
            areas[i] / max(total_area, 1.0),             # 1: area share
            math.log(perims[i] + 0.5),                   # 2: log perim
            math.log(short_sides[i] + 0.2),              # 3: log short OBB side
            math.log(long_sides[i] + 0.2),               # 4: log long OBB side
            math.log(aspect),                            # 5: log aspect ratio
            comp,                                        # 6: compactness
            solidities[i],                               # 7: solidity
            min(1.0, ext_lens[i] / perims[i]),           # 8: ext wall ratio
            math.log(ext_lens[i] + 0.2),                 # 9: log ext wall len
            1.0 if win_lens[i] > 0.2 else 0.0,           # 10: has window
            min(1.0, win_lens[i] / perims[i]),           # 11: win/perim ratio
            min(1.0, win_lens[i] / max(0.3, ext_lens[i])) if ext_lens[i] > 0.1 else 0.0,  # 12: win/ext ratio
            has_flue[i],                                 # 13: adjacent to flue
            min(1.0, cand_deg[i] / 5.0),                 # 14: candidate open-edge degree
            min(1.0, solid_deg[i] / 6.0),                # 15: solid-wall neighbor degree
        ]

    # Build symmetric edge_index & edge_attr (E, 18) covering BOTH candidate cut edges & solid wall edges
    src_l: List[int] = []
    dst_l: List[int] = []
    e_l: List[List[float]] = []
    cand_edge_indices: List[Tuple[int, int]] = []  # (dir_edge_idx_uv, dir_edge_idx_vu)

    for cp in cand_pairs:
        u, v = cp["u"], cp["v"]
        slen = cp["len"]
        c_u, c_v = cells[u].centroid, cells[v].centroid
        cdist = math.hypot(c_u.x - c_v.x, c_u.y - c_v.y)
        ext_diff = abs((ext_lens[u] / perims[u]) - (ext_lens[v] / perims[v]))
        win_both = 1.0 if (win_lens[u] > 0.2 and win_lens[v] > 0.2) else 0.0
        min_a = min(areas[u], areas[v])
        max_a = max(areas[u], areas[v])
        idx_uv = len(src_l)
        idx_vu = idx_uv + 1
        cand_edge_indices.append((idx_uv, idx_vu))

        for a, b in ((u, v), (v, u)):
            src_l.append(a)
            dst_l.append(b)
            e_l.append([
                1.0,                                     # 0: is_candidate_cut
                0.0,                                     # 1: is_solid_wall
                math.log(slen + 0.2),                    # 2: log opening width
                min(1.0, slen / 3.5),                    # 3: opening width / 3.5m
                1.0 if 0.62 <= slen <= 1.15 else 0.0,    # 4: classic single-door width band
                1.0 if 1.15 < slen <= 2.40 else 0.0,     # 5: wide sliding/balcony opening band
                cp["hits_win"],                          # 6: cut terminates on a window
                cp["jamb_both"],                         # 7: opposing wall jambs on both ends
                cp["both_wall_ends"],                    # 8: both ends anchored on walls
                cp["has_door_cue"],                      # 9: door symbol cue on this opening
                cp["m_sol"],                             # 10: merged polygon solidity
                cp["sol_delta"],                         # 11: solidity gain upon merge
                math.log(cp["m_aspect"]),                # 12: merged aspect ratio
                cp["max_w_ratio"],                       # 13: cut_len / min_side (room-slicer detector!)
                cp["min_w_ratio"],                       # 14: cut_len / larger min_side
                math.log((areas[a] + 0.3) / (areas[b] + 0.3)),  # 15: area ratio
                math.log(min_a + 0.3),                   # 16: log smaller cell area
                ext_diff if win_both < 0.5 else -ext_diff,  # 17: exterior/window similarity
            ])

    for u, v, slen in solid_pairs:
        for a, b in ((u, v), (v, u)):
            src_l.append(a)
            dst_l.append(b)
            e_l.append([
                0.0,                                     # 0: is_candidate_cut
                1.0,                                     # 1: is_solid_wall
                math.log(slen + 0.2),                    # 2: log shared wall len
                min(1.0, slen / 3.5),                    # 3
                0.0, 0.0, 0.0, 0.0, 1.0, 0.0,
                0.0, 0.0, 0.0, 0.0, 0.0,
                math.log((areas[a] + 0.3) / (areas[b] + 0.3)),
                math.log(min(areas[a], areas[b]) + 0.3),
                0.0,
            ])

    edge_index = np.array([src_l, dst_l], dtype=np.int64) if src_l else np.zeros((2, 0), dtype=np.int64)
    edge_attr = np.array(e_l, dtype=np.float32) if e_l else np.zeros((0, CUT_EDGE_DIM), dtype=np.float32)

    return {
        "cells": cells,
        "x_cell": x_cell,
        "edge_index": edge_index,
        "edge_attr": edge_attr,
        "cand_pairs": cand_pairs,
        "cand_edge_indices": cand_edge_indices,
        "win_clusters": win_clusters,
        "door_clusters": door_clusters,
        "flue_clusters": flue_clusters,
    }
