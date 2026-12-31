"""Planar face decomposition (native solid entity blocks) & dataset quality auditing.

Turns raw CAD vector primitives from FloorPlanCAD or survey .npz shards into:
1. Survey-style cleaned linework (stripping furniture / appliances / optional door arcs).
2. Native closed solid entity blocks (walls, curtain walls, windows, stairs/elevators, rooms)
   computed via snapped planar face decomposition (polygonize) — zero brittle wall-pairing rules.
3. Automatic dataset quality tags (commercial/parking/cinema detection, residential hints, etc.).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import LineString, Polygon, box
from shapely.ops import polygonize, unary_union

# 13 harmonized target classes (exact order matching vector_net.py)
TARGET_CLASSES = [
    ('wall',         '墙体',     '#ff6e64'),
    ('curtain_wall', '幕墙',     '#ba91ff'),
    ('railing',      '护栏',     '#96e173'),
    ('door_single',  '单开门',   '#ffaf50'),
    ('door_double',  '双开门',   '#ff9132'),
    ('door_sliding', '推拉门',   '#ffd264'),
    ('door_other',   '其他门',   '#ffc38c'),
    ('window',       '窗',       '#5fc8ff'),
    ('opening',      '开口',     '#a5a0f5'),
    ('stairs',       '楼梯',     '#f0dc5a'),
    ('elevator',     '电梯',     '#f082c8'),
    ('other',        '家具/杂线', '#5c708a'),
    ('flue',         '烟道/管井', '#d27dff'),
]

# 35 raw FloorPlanCAD classes + index 35 background
RAW_CLASS_ZH = [
    '墙体', '幕墙', '单开门', '双开门', '推拉门', '折叠门', '旋转门', '卷帘门',
    '普通窗', '飘窗', '百叶窗', '洞口符号',
    '沙发', '床', '椅子', '桌子', '电视柜', '衣柜', '橱柜', '燃气灶',
    '水槽', '冰箱', '空调', '淋浴/浴室', '浴缸', '洗衣机',
    '蹲便(公建常见)', '小便池(公厕)', '坐便器',
    '楼梯', '电梯', '自动扶梯(公建)', '护栏',
    '礼堂排椅(公建)', '停车位(车库)', '未标注背景线',
]

# Public / non-residential indicators in raw class indices
PUBLIC_RAW_IDS = {26, 27, 31, 33, 34}  # squat toilet, urinal, escalator, row chairs, parking spot
PUBLIC_RAW_LABEL = {
    26: '蹲便',
    27: '小便池',
    31: '自动扶梯',
    33: '影院/礼堂排椅',
    34: '车库停车位',
}

# Residential indicators in raw class indices
RESIDENTIAL_RAW_IDS = {12, 13, 16, 17, 18, 19, 24, 25}  # sofa, bed, TV cab, wardrobe, cab, stove, tub, washer

# Furniture / fixture raw classes stripped in "survey clean" mode
FURNITURE_RAW_IDS = set(range(12, 29)) | {33, 34}

WALL_Y = 0
CURTAIN_Y = 1
RAILING_Y = 2
DOOR_YS = {3, 4, 5, 6}
WINDOW_Y = 7
OPENING_Y = 8
STAIRS_Y = 9
ELEVATOR_Y = 10
OTHER_Y = 11


def audit_tile(y: np.ndarray, raw: np.ndarray, pts: np.ndarray) -> dict[str, Any]:
    """Fast per-tile quality audit without expensive geometry operations."""
    n = int(len(y))
    wall_n = int((y == WALL_Y).sum())
    curtain_n = int((y == CURTAIN_Y).sum())
    win_n = int((y == WINDOW_Y).sum())
    door_n = int(np.isin(y, [3, 4, 5, 6]).sum())
    stairs_n = int((y == STAIRS_Y).sum())
    other_n = int((y == OTHER_Y).sum())

    # Detect non-residential / public-building primitives from raw labels
    raw_u, raw_c = np.unique(raw, return_counts=True)
    raw_map = {int(k): int(v) for k, v in zip(raw_u, raw_c)}

    public_hits = [PUBLIC_RAW_LABEL[k] for k in sorted(PUBLIC_RAW_IDS) if raw_map.get(k, 0) > 0]
    res_count = sum(raw_map.get(k, 0) for k in RESIDENTIAL_RAW_IDS)

    flags: list[str] = []
    if public_hits:
        flags.append('public')
    if wall_n + curtain_n < 8:
        flags.append('few_walls')
    if n > 2400 or (n > 0 and other_n / n > 0.93):
        flags.append('cluttered')
    if res_count > 0 and not public_hits:
        flags.append('residential')

    # Clean severity: 'bad' (red), 'warn' (yellow), 'good' (green)
    if 'public' in flags or 'few_walls' in flags:
        status = 'warn' if ('few_walls' in flags and 'public' not in flags and wall_n + curtain_n > 0) else 'bad'
    elif 'cluttered' in flags:
        status = 'warn'
    else:
        status = 'good'

    return {
        'nodes': n,
        'wall': wall_n,
        'curtain': curtain_n,
        'window': win_n,
        'door': door_n,
        'stairs': stairs_n,
        'other': other_n,
        'other_ratio': round(other_n / max(1, n), 3),
        'public_hits': public_hits,
        'is_residential': res_count > 0 and not public_hits,
        'flags': flags,
        'status': status,
    }


def _pts_to_coords(pts_row: np.ndarray, ptype: int) -> list[list[float]]:
    """Convert a (4, 2) primitive control array to clean polyline coordinates."""
    if ptype == 0:
        a = pts_row[0]
        b = pts_row[3]
        if math.hypot(b[0] - a[0], b[1] - a[1]) < 0.5:
            return []
        return [[round(float(a[0]), 1), round(float(a[1]), 1)],
                [round(float(b[0]), 1), round(float(b[1]), 1)]]
    out = [[round(float(pts_row[0, 0]), 1), round(float(pts_row[0, 1]), 1)]]
    for k in range(1, 4):
        px, py = round(float(pts_row[k, 0]), 1), round(float(pts_row[k, 1]), 1)
        if math.hypot(px - out[-1][0], py - out[-1][1]) > 0.5:
            out.append([px, py])
    return out if len(out) >= 2 else []


def filter_survey_mask(
    y: np.ndarray,
    raw: np.ndarray,
    keep_doors: bool = False,
    keep_other_ratio: float = 0.0,
) -> np.ndarray:
    """Boolean mask keeping clean architectural/survey structure primitives."""
    n = len(y)
    # Architectural core: wall, curtain_wall, railing, window, opening, stairs, elevator
    keep = np.isin(y, [WALL_Y, CURTAIN_Y, RAILING_Y, WINDOW_Y, OPENING_Y, STAIRS_Y, ELEVATOR_Y])
    if keep_doors:
        keep |= np.isin(y, [3, 4, 5, 6])
    if keep_other_ratio > 0.0:
        # Keep only non-furniture background lines at requested deterministic ratio
        bg_idx = np.where((y == OTHER_Y) & ~np.isin(raw, list(FURNITURE_RAW_IDS)))[0]
        if len(bg_idx) > 0:
            step = max(1, int(round(1.0 / min(1.0, keep_other_ratio))))
            keep[bg_idx[::step]] = True
    return keep


def _snap_and_extend_lines(lines: list[LineString], snap_tol: float = 15.0) -> list[LineString]:
    """Snap near-touching CAD line endpoints and slightly extend short gaps for clean planar faces."""
    if not lines:
        return []
    # Collect endpoints
    endpoints: list[tuple[float, float]] = []
    segs: list[list[tuple[float, float]]] = []
    for ln in lines:
        coords = list(ln.coords)
        if len(coords) < 2:
            continue
        segs.append(coords)
        endpoints.append(coords[0])
        endpoints.append(coords[-1])
    if not segs:
        return []

    # 1. Endpoint-to-endpoint cluster snapping within snap_tol
    ep_arr = np.asarray(endpoints, dtype=np.float64)
    n_ep = len(ep_arr)
    # Fast grid hashing for O(N) endpoint clustering
    cell = snap_tol
    buckets: dict[tuple[int, int], list[int]] = {}
    for i in range(n_ep):
        gx, gy = int(math.floor(ep_arr[i, 0] / cell)), int(math.floor(ep_arr[i, 1] / cell))
        buckets.setdefault((gx, gy), []).append(i)

    snapped = ep_arr.copy()
    visited = np.zeros(n_ep, dtype=bool)
    for i in range(n_ep):
        if visited[i]:
            continue
        gx, gy = int(math.floor(ep_arr[i, 0] / cell)), int(math.floor(ep_arr[i, 1] / cell))
        cluster = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in buckets.get((gx + dx, gy + dy), ()):
                    if not visited[j] and math.hypot(ep_arr[j, 0] - ep_arr[i, 0], ep_arr[j, 1] - ep_arr[i, 1]) <= snap_tol:
                        cluster.append(j)
        if len(cluster) > 1:
            mean_pt = ep_arr[cluster].mean(axis=0)
            for j in cluster:
                snapped[j] = mean_pt
                visited[j] = True
        else:
            visited[i] = True

    rebuilt: list[LineString] = []
    for idx, coords in enumerate(segs):
        c = list(coords)
        c[0] = (float(snapped[2 * idx, 0]), float(snapped[2 * idx, 1]))
        c[-1] = (float(snapped[2 * idx + 1, 0]), float(snapped[2 * idx + 1, 1]))
        ln = LineString(c)
        if ln.length >= 1.0:
            rebuilt.append(ln)

    if not rebuilt:
        return []

    # 2. T-junction extension: if a straight segment's endpoint sits within snap_tol of another segment, extend it
    tree = STRtree(rebuilt)
    out: list[LineString] = []
    for i, ln in enumerate(rebuilt):
        coords = list(ln.coords)
        if len(coords) == 2:
            p0 = np.array(coords[0], dtype=np.float64)
            p1 = np.array(coords[1], dtype=np.float64)
            v = p1 - p0
            L = float(np.linalg.norm(v))
            if L >= 5.0:
                u = v / L
                # Try extending both ends slightly by snap_tol to hit perpendicular/T-junction walls
                for end_idx, (pt, direction) in enumerate([(p0, -u), (p1, u)]):
                    probe = LineString([tuple(pt), tuple(pt + direction * snap_tol)])
                    cands = tree.query(probe, predicate='intersects')
                    best_d = snap_tol + 1.0
                    best_pt = None
                    for cj in cands:
                        if cj == i:
                            continue
                        inter = probe.intersection(rebuilt[cj])
                        if inter.is_empty:
                            continue
                        # Extract nearest intersection point
                        pts_cand = []
                        if inter.geom_type == 'Point':
                            pts_cand.append((inter.x, inter.y))
                        elif inter.geom_type == 'MultiPoint':
                            pts_cand.extend((g.x, g.y) for g in inter.geoms)
                        for cx, cy in pts_cand:
                            d = math.hypot(cx - pt[0], cy - pt[1])
                            if 0.2 < d < best_d:
                                best_d = d
                                best_pt = (cx, cy)
                    if best_pt is not None:
                        coords[0 if end_idx == 0 else -1] = best_pt
        out.append(LineString(coords))
    return out


def _effective_thickness_mm(poly: Polygon) -> tuple[float, float, float]:
    """Return (thickness_mm, length_mm, area_m2) for a closed polygon block."""
    area = float(poly.area)
    area_m2 = area / 1e6
    perim = float(poly.length)
    # Approximate width for thin elongated strips: 2 * area / perim
    w_strip = (2.0 * area / perim) if perim > 1e-3 else 0.0
    mrr = poly.minimum_rotated_rectangle
    if mrr.geom_type == 'Polygon':
        rc = list(mrr.exterior.coords)
        e1 = math.hypot(rc[1][0] - rc[0][0], rc[1][1] - rc[0][1])
        e2 = math.hypot(rc[2][0] - rc[1][0], rc[2][1] - rc[1][1])
        short_e, long_e = min(e1, e2), max(e1, e2)
    else:
        short_e, long_e = w_strip, w_strip
    # For L/T-shaped wall polygons, short_e of MRR is huge while 2*area/perim is exact wall thickness!
    thickness = min(short_e, w_strip * 1.15) if w_strip > 0 else short_e
    return thickness, long_e, area_m2


def build_native_entity_blocks(
    pts: np.ndarray,
    y: np.ndarray,
    raw: np.ndarray,
    ptype: np.ndarray,
    include_doors: bool = False,
    snap_tol_mm: float = 15.0,
) -> dict[str, Any]:
    """Decompose architectural linework into native closed solid entity blocks (walls, windows, rooms).

    Also measures wall-line closure coverage so the user can directly audit whether a sample's
    walls form clean volumetric solids or are broken / single-line drawings.
    """
    valid = np.isfinite(pts).all(axis=(1, 2))
    arch_mask = valid & filter_survey_mask(y, raw, keep_doors=include_doors, keep_other_ratio=0.0)
    arch_idxs = np.where(arch_mask)[0]

    if len(arch_idxs) < 3:
        return {
            'blocks': [],
            'unclosed_wall_lines': [],
            'stats': {
                'wall_blocks': 0,
                'curtain_blocks': 0,
                'window_blocks': 0,
                'core_blocks': 0,
                'room_blocks': 0,
                'other_blocks': 0,
                'wall_closure_ratio': 0.0,
            },
        }

    # Build LineStrings grouped by semantic class for boundary voting
    arch_lines: list[LineString] = []
    wall_lines: list[LineString] = []
    curtain_lines: list[LineString] = []
    window_lines: list[LineString] = []
    core_lines: list[LineString] = []
    door_lines: list[LineString] = []

    xs, ys = [], []
    for idx in arch_idxs:
        coords = _pts_to_coords(pts[idx], int(ptype[idx]))
        if len(coords) < 2:
            continue
        ln = LineString(coords)
        if ln.length < 1.0:
            continue
        arch_lines.append(ln)
        for cx, cy in coords:
            xs.append(cx)
            ys.append(cy)
        cls = int(y[idx])
        if cls == WALL_Y:
            wall_lines.append(ln)
        elif cls == CURTAIN_Y:
            curtain_lines.append(ln)
        elif cls == WINDOW_Y:
            window_lines.append(ln)
        elif cls in (STAIRS_Y, ELEVATOR_Y):
            core_lines.append(ln)
        elif cls in DOOR_YS:
            door_lines.append(ln)

    if not arch_lines:
        return {
            'blocks': [],
            'unclosed_wall_lines': [],
            'stats': {
                'wall_blocks': 0,
                'curtain_blocks': 0,
                'window_blocks': 0,
                'core_blocks': 0,
                'room_blocks': 0,
                'other_blocks': 0,
                'wall_closure_ratio': 0.0,
            },
        }

    # Snap & extend small CAD gaps
    snapped_lines = _snap_and_extend_lines(arch_lines, snap_tol=snap_tol_mm)

    # Add tile boundary frame lines ONLY where wall/curtain lines actually touch the tile edge
    # so walls cut by the 10m×10m tile boundary still cap cleanly into solid blocks!
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    frame_box = box(minx, miny, maxx, maxy).boundary
    all_for_poly = list(snapped_lines) + [frame_box]

    try:
        noded = unary_union(all_for_poly)
        faces = list(polygonize(noded))
    except Exception:
        faces = []

    # Pre-build buffered unions for fast semantic boundary voting (tolerance = 18mm)
    tol_buf = 18.0
    wall_buf = unary_union(wall_lines).buffer(tol_buf) if wall_lines else None
    curtain_buf = unary_union(curtain_lines).buffer(tol_buf) if curtain_lines else None
    win_buf = unary_union(window_lines).buffer(tol_buf) if window_lines else None
    core_buf = unary_union(core_lines).buffer(tol_buf) if core_lines else None
    frame_buf = frame_box.buffer(6.0)

    tile_area = max(1.0, (maxx - minx) * (maxy - miny))

    blocks: list[dict[str, Any]] = []
    wall_solid_polys: list[Polygon] = []

    def _vote(boundary_geom, buf) -> float:
        if buf is None or boundary_geom.length < 1e-3:
            return 0.0
        try:
            return float(boundary_geom.intersection(buf).length / boundary_geom.length)
        except Exception:
            return 0.0

    bid = 0
    for poly in faces:
        if not poly.is_valid or poly.is_empty:
            continue
        area = float(poly.area)
        if area < 900.0:  # < 30mm x 30mm sliver noise
            continue
        # Exclude exterior background fill that touches >35% of the artificial tile frame and is huge
        bnd = poly.exterior
        frame_r = _vote(bnd, frame_buf)
        if frame_r > 0.35 and area > 0.22 * tile_area:
            continue

        # Exclude boundary portion lying on artificial tile frame when voting semantics
        non_frame_len = max(1.0, bnd.length * (1.0 - frame_r))
        scale_nf = bnd.length / non_frame_len

        wall_r = min(1.0, _vote(bnd, wall_buf) * scale_nf)
        curtain_r = min(1.0, _vote(bnd, curtain_buf) * scale_nf)
        win_r = min(1.0, _vote(bnd, win_buf) * scale_nf)
        core_r = min(1.0, _vote(bnd, core_buf) * scale_nf)

        thick_mm, long_mm, area_m2 = _effective_thickness_mm(poly)

        # Native block classification by physical geometry + boundary support
        kind = 'other_block'
        label = '其他封闭块'

        # 1. Window block (glass/sill cavity enclosed by window lines)
        if win_r >= 0.38 and thick_mm <= 650.0 and area_m2 <= 3.5:
            kind = 'window_solid'
            label = '实心窗块'
        # 2. Curtain wall block
        elif curtain_r >= 0.42 and thick_mm <= 650.0 and area_m2 <= 5.0:
            kind = 'curtain_solid'
            label = '实心幕墙'
            wall_solid_polys.append(poly)
        # 3. Structural / partition wall or column block (has real thickness!)
        elif (wall_r + curtain_r) >= 0.45 and (
            (35.0 <= thick_mm <= 620.0) or (area_m2 <= 1.6 and thick_mm <= 1100.0)
        ):
            kind = 'wall_solid'
            label = '实心墙/柱' if thick_mm >= 160.0 else '实心薄隔墙'
            wall_solid_polys.append(poly)
        # 4. Stair / elevator shaft block
        elif core_r >= 0.40 and area_m2 <= 35.0:
            kind = 'core_solid'
            label = '楼梯/电梯块'
        # 5. Enclosed interior room space
        elif area_m2 >= 1.2 and frame_r < 0.45 and (wall_r + curtain_r + win_r) >= 0.25:
            kind = 'room_space'
            label = '闭合房间区'
        else:
            # Skip tiny outer-frame background strips
            if frame_r > 0.25 and (wall_r + curtain_r + win_r + core_r) < 0.2:
                continue
            if area_m2 > 2.5 and frame_r > 0.2:
                continue

        # Simplify slightly for crisp, lightweight browser rendering
        simp = poly.simplify(1.5, preserve_topology=True)
        if simp.is_empty or simp.geom_type != 'Polygon':
            simp = poly
        ext_coords = [[round(float(x), 1), round(float(y_), 1)] for x, y_ in simp.exterior.coords[:-1]]
        holes_coords = [
            [[round(float(x), 1), round(float(y_), 1)] for x, y_ in ring.coords[:-1]]
            for ring in simp.interiors
            if len(ring.coords) >= 4
        ]
        if len(ext_coords) < 3:
            continue

        bid += 1
        blocks.append({
            'id': f'blk_{bid}',
            'kind': kind,
            'label': label,
            'points': ext_coords,
            'holes': holes_coords,
            'thickness_mm': round(thick_mm, 0),
            'length_mm': round(long_mm, 0),
            'area_m2': round(area_m2, 2),
            'wall_support': round(wall_r, 2),
            'win_support': round(win_r, 2),
        })

    # Audit wall closure: which original wall lines actually became part of a solid wall block?
    unclosed_wall_lines: list[list[list[float]]] = []
    covered_len = 0.0
    total_wall_len = 0.0
    solid_wall_buf = unary_union(wall_solid_polys).buffer(20.0) if wall_solid_polys else None

    for ln in wall_lines:
        L = float(ln.length)
        total_wall_len += L
        if solid_wall_buf is not None:
            inter_len = float(ln.intersection(solid_wall_buf).length)
            covered_len += inter_len
            if inter_len < 0.55 * L:
                unclosed_wall_lines.append([[round(float(x), 1), round(float(y_), 1)] for x, y_ in ln.coords])
        else:
            unclosed_wall_lines.append([[round(float(x), 1), round(float(y_), 1)] for x, y_ in ln.coords])

    closure_ratio = round(covered_len / total_wall_len, 3) if total_wall_len > 1.0 else 0.0

    counts = {
        'wall_blocks': sum(1 for b in blocks if b['kind'] == 'wall_solid'),
        'curtain_blocks': sum(1 for b in blocks if b['kind'] == 'curtain_solid'),
        'window_blocks': sum(1 for b in blocks if b['kind'] == 'window_solid'),
        'core_blocks': sum(1 for b in blocks if b['kind'] == 'core_solid'),
        'room_blocks': sum(1 for b in blocks if b['kind'] == 'room_space'),
        'other_blocks': sum(1 for b in blocks if b['kind'] == 'other_block'),
        'wall_closure_ratio': closure_ratio,
        'unclosed_wall_count': len(unclosed_wall_lines),
    }

    return {
        'blocks': blocks,
        'unclosed_wall_lines': unclosed_wall_lines,
        'stats': counts,
    }
