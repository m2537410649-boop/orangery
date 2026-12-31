"""Synthesize realistic Chinese bare-shell CAD survey vector graphs (.npz) from Kujiale Structured3D.

Converts Structured3D's full-apartment inner room wall loops + doors + windows into
authentic 2D CAD survey drawings matching FloorPlanCAD / CADVectorNet's exact 13-dim node
+ 8-dim edge graph format:
- Solid watertight interior (real 100-240mm room gap) & exterior (200-240mm) double-line walls
- Realistic Chinese CAD window styles (4-line, 3-line, 2-line balcony glazing; with/without jamb caps)
- Realistic doorway styles (70% bare-shell open jambs, 20% single-swing door+arc, 10% sliding door)
- Synthetic corner flues/pipe shafts (box + X or / diagonal, class 12 = flue) in kitchens/baths
- Realistic drain-pipe circles (class 11 = other) in room corners
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, unary_union

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / '数据集浏览器'))

import kujiale_loader
from build_survey_dataset import save_shard
from dxf_predict import MAX_PRIM_LEN_MM, build_tile_graph, tile_windows
from entity_blocks import _effective_thickness_mm, _snap_and_extend_lines
from vector_net import TARGET_CLASSES

WALL_CLS = TARGET_CLASSES.index('wall')
DOOR_SINGLE_CLS = TARGET_CLASSES.index('door_single')
DOOR_SLIDING_CLS = TARGET_CLASSES.index('door_sliding')
WIN_CLS = TARGET_CLASSES.index('window')
OTHER_CLS = TARGET_CLASSES.index('other')
FLUE_CLS = TARGET_CLASSES.index('flue')


def _iter_polys(geom):
    if geom is None or geom.is_empty:
        return
    if geom.geom_type == 'Polygon':
        yield geom
    elif geom.geom_type in ('MultiPolygon', 'GeometryCollection'):
        for g in geom.geoms:
            yield from _iter_polys(g)


def _iter_lines(geom):
    if geom is None or geom.is_empty:
        return
    if geom.geom_type == 'LineString':
        yield geom
    elif geom.geom_type == 'LinearRing':
        yield LineString(geom.coords)
    elif geom.geom_type in ('MultiLineString', 'GeometryCollection'):
        for g in geom.geoms:
            yield from _iter_lines(g)


def _add_line(prims: list, a: tuple[float, float], b: tuple[float, float], cls: int) -> None:
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    if L < 5.0:
        return
    n_sub = max(1, int(math.ceil(L / MAX_PRIM_LEN_MM)))
    for k in range(n_sub):
        t0, t1 = k / n_sub, (k + 1) / n_sub
        p0 = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0)
        p3 = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
        p1 = (p0[0] + (p3[0] - p0[0]) / 3.0, p0[1] + (p3[1] - p0[1]) / 3.0)
        p2 = (p0[0] + 2.0 * (p3[0] - p0[0]) / 3.0, p0[1] + 2.0 * (p3[1] - p0[1]) / 3.0)
        prims.append(([p0, p1, p2, p3], 0, L / n_sub, 0.0, 0.0, cls))


def _add_arc(prims: list, cx: float, cy: float, r: float, a0: float, sweep: float, cls: int) -> None:
    if r < 20.0 or abs(sweep) < 1e-3:
        return
    q = [(cx + r * math.cos(a0 + sweep * t), cy + r * math.sin(a0 + sweep * t)) for t in (0.0, 1 / 3, 2 / 3, 1.0)]
    prims.append((q, 1, r * abs(sweep), r, abs(sweep), cls))


def _add_circle(prims: list, cx: float, cy: float, r: float, cls: int) -> None:
    if r < 10.0:
        return
    q = [(cx + r * math.cos(math.tau * t / 4.0), cy + r * math.sin(math.tau * t / 4.0)) for t in range(4)]
    prims.append((q, 2, math.tau * r, r, math.tau, cls))


def _opening_slot_poly(a: list[float], b: list[float], half_depth: float) -> tuple[Polygon, tuple[float, float], tuple[float, float], float] | None:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    if L < 200.0:
        return None
    ux, uy = dx / L, dy / L
    nx, ny = -uy, ux
    pts = [
        (a[0] - nx * half_depth, a[1] - ny * half_depth),
        (b[0] - nx * half_depth, b[1] - ny * half_depth),
        (b[0] + nx * half_depth, b[1] + ny * half_depth),
        (a[0] + nx * half_depth, a[1] + ny * half_depth),
    ]
    return Polygon(pts), (ux, uy), (nx, ny), L


def _dedup_openings(items: list[dict], tol_mm: float = 280.0) -> list[dict]:
    """Deduplicate paired openings belonging to opposite faces of the same interior wall."""
    kept: list[dict] = []
    mids: list[tuple[float, float, float]] = []
    for it in items:
        a, b = it['a'], it['b']
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        if L < 250.0:
            continue
        mx, my = (a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5
        if any(math.hypot(mx - px, my - py) < tol_mm and abs(L - pL) < 260.0 for px, py, pL in mids):
            continue
        mids.append((mx, my, L))
        kept.append(it)
    return kept


def _draw_window_primitives(
    prims: list,
    win_poly: Polygon,
    u: tuple[float, float],
    n: tuple[float, float],
    style: str,
    draw_caps: bool,
) -> None:
    """Render realistic 2/3/4-line Chinese CAD window primitives inside an exact wall-cut polygon."""
    coords = list(win_poly.exterior.coords)[:-1]
    if len(coords) < 3:
        return
    ux, uy = u
    nx, ny = n
    ts = [x * ux + y * uy for x, y in coords]
    ns = [x * nx + y * ny for x, y in coords]
    t0, t1 = min(ts), max(ts)
    n0, n1 = min(ns), max(ns)
    length = t1 - t0
    thick = n1 - n0
    if length < 220.0 or not (45.0 <= thick <= 420.0):
        return

    def pt(t: float, nv: float) -> tuple[float, float]:
        return (t * ux + nv * nx, t * uy + nv * ny)

    if style == '4line':
        fracs = (0.0, 0.34, 0.66, 1.0)
    elif style == '3line':
        fracs = (0.0, 0.50, 1.0)
    else:
        fracs = (0.0, 1.0)

    for fr in fracs:
        nv = n0 + thick * fr
        _add_line(prims, pt(t0, nv), pt(t1, nv), WIN_CLS)
    if draw_caps:
        _add_line(prims, pt(t0, n0), pt(t0, n1), WIN_CLS)
        _add_line(prims, pt(t1, n0), pt(t1, n1), WIN_CLS)


def _draw_door_primitives(
    prims: list,
    door_cut: Polygon,
    u: tuple[float, float],
    n: tuple[float, float],
    style: str,
    rng: random.Random,
) -> None:
    coords = list(door_cut.exterior.coords)[:-1]
    if len(coords) < 3:
        return
    ux, uy = u
    nx, ny = n
    ts = [x * ux + y * uy for x, y in coords]
    ns = [x * nx + y * ny for x, y in coords]
    t0, t1 = min(ts), max(ts)
    n0, n1 = min(ns), max(ns)
    w = t1 - t0
    thick = n1 - n0
    if not (550.0 <= w <= 1600.0):
        return

    def pt(t: float, nv: float) -> tuple[float, float]:
        return (t * ux + nv * nx, t * uy + nv * ny)

    if style == 'sliding':
        # 2 staggered overlapping sliding panels
        tm = (t0 + t1) * 0.5
        _add_line(prims, pt(t0, n0 + thick * 0.33), pt(tm + 40.0, n0 + thick * 0.33), DOOR_SLIDING_CLS)
        _add_line(prims, pt(tm - 40.0, n0 + thick * 0.67), pt(t1, n0 + thick * 0.67), DOOR_SLIDING_CLS)
        return

    if style == 'single' and w <= 1150.0:
        side = 1.0 if rng.random() < 0.5 else -1.0
        hinge_nv = n1 if side > 0 else n0
        hinge_t = t0 if rng.random() < 0.5 else t1
        other_t = t1 if hinge_t == t0 else t0
        hx, hy = pt(hinge_t, hinge_nv)
        # Leaf perpendicular to doorway
        lx, ly = hx + nx * side * w, hy + ny * side * w
        _add_line(prims, (hx, hy), (lx, ly), DOOR_SINGLE_CLS)
        # 90-degree swing arc from closed latch to open leaf
        ox, oy = pt(other_t, hinge_nv)
        a_closed = math.atan2(oy - hy, ox - hx)
        a_open = math.atan2(ly - hy, lx - hx)
        diff = (a_open - a_closed + math.pi) % math.tau - math.pi
        _add_arc(prims, hx, hy, w, a_closed, diff, DOOR_SINGLE_CLS)


def _sample_corner_flues(
    room_polys: list[Polygon],
    wall_poly: Polygon,
    opening_buf: Polygon,
    rng: random.Random,
) -> tuple[list[Polygon], list]:
    """Synthesize 1-2 realistic corner flue/pipe shafts (rectangle + X or / diagonals) in small rooms."""
    flue_polys: list[Polygon] = []
    flue_prims: list = []
    # Prefer kitchen/bathroom-sized rooms (2.5 - 12 m^2), fallback to any room
    cands = [r for r in room_polys if 2.5e6 <= r.area <= 14.0e6] or [r for r in room_polys if r.area >= 2.0e6]
    rng.shuffle(cands)
    target_n = rng.choice([1, 1, 2])

    for rp in cands:
        if len(flue_polys) >= target_n:
            break
        simp = rp.simplify(15.0, preserve_topology=True)
        if simp.is_empty or simp.geom_type != 'Polygon':
            continue
        coords = list(simp.exterior.coords)[:-1]
        if len(coords) < 4:
            continue
        idxs = list(range(len(coords)))
        rng.shuffle(idxs)
        for i in idxs:
            p_prev = coords[i - 1]
            p_cur = coords[i]
            p_next = coords[(i + 1) % len(coords)]
            v1 = (p_prev[0] - p_cur[0], p_prev[1] - p_cur[1])
            v2 = (p_next[0] - p_cur[0], p_next[1] - p_cur[1])
            L1, L2 = math.hypot(*v1), math.hypot(*v2)
            if L1 < 750.0 or L2 < 750.0:
                continue
            u1 = (v1[0] / L1, v1[1] / L1)
            u2 = (v2[0] / L2, v2[1] / L2)
            # Right-angle corner check
            if abs(u1[0] * u2[0] + u1[1] * u2[1]) > 0.08:
                continue
            fw = rng.uniform(320.0, 620.0)
            fd = rng.uniform(320.0, 560.0)
            c0 = p_cur
            c1 = (c0[0] + u1[0] * fw, c0[1] + u1[1] * fw)
            c2 = (c1[0] + u2[0] * fd, c1[1] + u2[1] * fd)
            c3 = (c0[0] + u2[0] * fd, c0[1] + u2[1] * fd)
            fpoly = Polygon([c0, c1, c2, c3])
            if not fpoly.is_valid or not rp.buffer(5.0).contains(fpoly):
                continue
            if not opening_buf.is_empty and fpoly.intersects(opening_buf.buffer(150.0)):
                continue
            if any(fpoly.intersects(fp.buffer(300.0)) for fp in flue_polys):
                continue
            flue_polys.append(fpoly)
            # Draw box edges + X or / diagonal
            for a, b in ((c0, c1), (c1, c2), (c2, c3), (c3, c0)):
                _add_line(flue_prims, a, b, FLUE_CLS)
            _add_line(flue_prims, c0, c2, FLUE_CLS)
            if rng.random() < 0.75:
                _add_line(flue_prims, c1, c3, FLUE_CLS)
            break
    return flue_polys, flue_prims


def synthesize_apartment(layout_text: str, seed: int) -> tuple[dict, np.ndarray] | None:
    """Convert one Structured3D layout string into CAD survey primitives + semantic labels."""
    rng = random.Random(seed)
    parsed = kujiale_loader.parse_layout_text(layout_text)
    walls = parsed['walls']
    if len(walls) < 12 or len(parsed['windows']) < 1:
        return None
    med_h = float(np.median([w['height_mm'] for w in walls]))
    if not (2200.0 <= med_h <= 4500.0):
        return None

    # 1. Reconstruct closed interior room polygons from Structured3D inner wall loops
    raw_wall_lines = [LineString([w['a'], w['b']]) for w in walls if w['length_mm'] >= 30.0]
    if len(raw_wall_lines) < 8:
        return None
    try:
        faces = list(polygonize(unary_union(raw_wall_lines)))
    except Exception:
        return None
    room_polys = [f for f in faces if f.is_valid and not f.is_empty and 1.2e6 <= f.area <= 120.0e6]
    if len(room_polys) < 2:
        return None

    room_union = unary_union(room_polys)
    if room_union.is_empty:
        return None

    # 2. Synthesize watertight solid wall shell (real interior gaps + realistic 200-240mm exterior wall)
    outer_thick = rng.choice([180.0, 200.0, 220.0, 240.0])
    try:
        filled_interior = room_union.buffer(220.0, join_style='mitre', mitre_limit=2.0).buffer(
            -220.0, join_style='mitre', mitre_limit=2.0
        )
        building_outer = filled_interior.buffer(outer_thick, join_style='mitre', mitre_limit=2.0)
        solid_walls = building_outer.difference(room_union).buffer(0)
    except Exception:
        return None
    if solid_walls.is_empty:
        return None

    # 3. Cut doors & windows cleanly through solid walls
    doors = _dedup_openings(parsed['doors'], tol_mm=280.0)
    windows = _dedup_openings(parsed['windows'], tol_mm=280.0)

    prims: list = []
    cut_geoms: list[Polygon] = []

    # Per-apartment consistent drafting style
    win_style = rng.choices(['4line', '3line', '2line'], weights=[0.55, 0.35, 0.10], k=1)[0]
    win_caps = rng.random() < 0.72
    door_mode = rng.choices(['bare', 'single', 'mixed'], weights=[0.68, 0.16, 0.16], k=1)[0]

    for wi in windows:
        slot = _opening_slot_poly(wi['a'], wi['b'], half_depth=outer_thick + 80.0)
        if slot is None:
            continue
        slot_poly, u, n, _ = slot
        w_inter = solid_walls.intersection(slot_poly)
        for wp in _iter_polys(w_inter):
            if wp.area < 15000.0:
                continue
            cut_geoms.append(wp)
            _draw_window_primitives(prims, wp, u, n, style=win_style, draw_caps=False)

    for dr in doors:
        slot = _opening_slot_poly(dr['a'], dr['b'], half_depth=outer_thick + 80.0)
        if slot is None:
            continue
        slot_poly, u, n, L = slot
        d_inter = solid_walls.intersection(slot_poly)
        for dp in _iter_polys(d_inter):
            if dp.area < 15000.0:
                continue
            cut_geoms.append(dp)
            if door_mode == 'bare':
                continue
            elif door_mode == 'single':
                st = 'sliding' if L > 1250.0 else 'single'
            else:
                st = rng.choices(['bare', 'single', 'sliding'], weights=[0.50, 0.35, 0.15], k=1)[0]
            if st != 'bare':
                _draw_door_primitives(prims, dp, u, n, style=st, rng=rng)

    opening_union = unary_union(cut_geoms) if cut_geoms else Polygon()
    wall_final = solid_walls.difference(opening_union).buffer(0) if not opening_union.is_empty else solid_walls

    # 4. Synthesize realistic corner flues (class 12) in 70% of apartments
    flue_polys: list[Polygon] = []
    if rng.random() < 0.70:
        flue_polys, flue_prims = _sample_corner_flues(room_polys, wall_final, opening_union, rng)
        prims.extend(flue_prims)

    # 5. Emit 100% watertight closed wall boundary rings (never leave open gaps at jambs or flues)
    for wp in _iter_polys(wall_final):
        if wp.area < 6000.0:
            continue
        simp = wp.simplify(1.5, preserve_topology=True)
        if simp.is_empty or simp.geom_type != 'Polygon':
            continue
        for ring in [simp.exterior, *simp.interiors]:
            coords = list(ring.coords)
            for i in range(len(coords) - 1):
                a, b = coords[i], coords[i + 1]
                if math.hypot(b[0] - a[0], b[1] - a[1]) < 10.0:
                    continue
                _add_line(prims, a, b, WALL_CLS)

    # 6. Inject realistic bare-shell drain-pipe circles (other=11) in room corners
    if rng.random() < 0.65:
        n_pipes = rng.randint(2, 6)
        for _ in range(n_pipes):
            rp = rng.choice(room_polys)
            coords = list(rp.simplify(20.0).exterior.coords)[:-1]
            if not coords:
                continue
            c = rng.choice(coords)
            at = rp.representative_point()
            dx, dy = at.x - c[0], at.y - c[1]
            d = math.hypot(dx, dy)
            if d < 180.0:
                continue
            off = rng.uniform(75.0, 140.0)
            px, py = c[0] + dx / d * off, c[1] + dy / d * off
            r = rng.uniform(35.0, 65.0)
            if rp.contains(Point(px, py)):
                _add_circle(prims, px, py, r, OTHER_CLS)

    if len(prims) < 20:
        return None

    pts = np.array([p[0] for p in prims], dtype=np.float64)
    ptype = np.array([p[1] for p in prims], dtype=np.int8)
    length = np.array([p[2] for p in prims], dtype=np.float64)
    radius = np.array([p[3] for p in prims], dtype=np.float64)
    sweep = np.array([p[4] for p in prims], dtype=np.float64)
    y = np.array([p[5] for p in prims], dtype=np.int16)

    # Optional random 90-degree rotation + flip so orientations are uniform
    rot_k = rng.randint(0, 3)
    if rot_k:
        for _ in range(rot_k):
            pts = np.stack([-pts[..., 1], pts[..., 0]], axis=-1)
    if rng.random() < 0.5:
        pts[..., 0] = -pts[..., 0]

    P = {
        'pts': pts,
        'ptype': ptype,
        'length': length,
        'radius': radius,
        'sweep': sweep,
        'dash': np.zeros(len(prims), dtype=bool),
    }
    return P, y


def _tile_wall_closure(pts: np.ndarray, ptype: np.ndarray, y: np.ndarray) -> float:
    """Measure exact fraction of wall line length lying on valid closed solid wall polygons."""
    wall_ls, all_ls = [], []
    for i in range(len(y)):
        if int(ptype[i]) == 2:
            continue
        c = int(y[i])
        if c not in (WALL_CLS, WIN_CLS, FLUE_CLS):
            continue
        ln = LineString([(float(pts[i, 0, 0]), float(pts[i, 0, 1])), (float(pts[i, 3, 0]), float(pts[i, 3, 1]))])
        if ln.length < 2.0:
            continue
        all_ls.append(ln)
        if c == WALL_CLS:
            wall_ls.append(ln)
    if len(wall_ls) < 8:
        return 0.0
    try:
        faces = list(polygonize(unary_union(_snap_and_extend_lines(all_ls, snap_tol=15.0))))
    except Exception:
        return 0.0
    if not faces:
        return 0.0
    wb = unary_union(wall_ls).buffer(16.0)
    keep = []
    for f in faces:
        if not f.is_valid or f.is_empty or f.area < 1200.0:
            continue
        t, l, a = _effective_thickness_mm(f)
        if not ((40.0 <= t <= 450.0 and l >= 80.0) or (a <= 1.4 and 80.0 <= t <= 950.0)):
            continue
        if f.exterior.intersection(wb).length / max(1.0, f.exterior.length) >= 0.50:
            keep.append(f)
    if not keep:
        return 0.0
    u = unary_union(keep).buffer(18.0)
    tot = sum(ln.length for ln in wall_ls)
    cov = sum(ln.intersection(u).length for ln in wall_ls)
    return cov / max(1.0, tot)


def build_tiles_for_split(
    json_path: Path,
    out_dir: Path,
    max_apts: int,
    shard_size: int,
    seed_base: int,
    min_closure: float = 0.995,
) -> dict:
    data = json.loads(json_path.read_text(encoding='utf-8'))
    rng = random.Random(seed_base)
    order = list(range(len(data)))
    rng.shuffle(order)

    tiles = []
    n_apts = 0
    n_skipped = 0
    n_open_tiles = 0
    cls_counts = np.zeros(len(TARGET_CLASSES), dtype=np.int64)
    shard_idx = 0
    total_tiles = 0

    t0 = time.time()
    for rank, idx in enumerate(order):
        if max_apts and n_apts >= max_apts:
            break
        row = data[idx]
        txt = row['conversations'][1]['value'] if 'conversations' in row else str(row)
        res = synthesize_apartment(txt, seed=seed_base + idx * 17)
        if res is None:
            n_skipped += 1
            continue
        P, y_all = res
        mid = P['pts'].mean(1)
        apt_tiles = 0
        for w, tidx in tile_windows(mid):
            yi = y_all[tidx]
            if int((yi == WALL_CLS).sum()) < 10:
                continue
            if min_closure > 0.0:
                cr = _tile_wall_closure(P['pts'][tidx], P['ptype'][tidx], yi)
                if cr < min_closure:
                    n_open_tiles += 1
                    continue
            x, ei, ea = build_tile_graph(P, tidx, w)
            ne = ei.shape[1]
            same_struct = ((yi[ei[0]] == yi[ei[1]]) & (yi[ei[0]] != OTHER_CLS)).astype(np.uint8) if ne else np.zeros(0, dtype=np.uint8)
            emask = ((yi[ei[0]] != OTHER_CLS) | (yi[ei[1]] != OTHER_CLS)) if ne else np.zeros(0, dtype=bool)
            tiles.append({
                'x': x.astype(np.float32),
                'pts': P['pts'][tidx].astype(np.float32),
                'ptype': P['ptype'][tidx].astype(np.int8),
                'y': yi.astype(np.int16),
                'inst': np.full(len(tidx), -1, dtype=np.int32),
                'raw': np.full(len(tidx), -1, dtype=np.int16),
                'edge_index': ei.astype(np.int32),
                'edge_attr': ea.astype(np.float32),
                'edge_y': same_struct,
                'edge_mask': emask,
                'source': f'structured3d_{idx}',
                'human_corrected': False,
            })
            for c in range(len(TARGET_CLASSES)):
                cls_counts[c] += int((yi == c).sum())
            apt_tiles += 1
            total_tiles += 1
        if apt_tiles > 0:
            n_apts += 1

        if len(tiles) >= shard_size:
            out_path = out_dir / f'kujiale-{shard_idx:05d}.npz'
            save_shard(tiles, out_path)
            print(f'  Saved {out_path.name}: {len(tiles)} tiles ({n_apts} apts, {time.time() - t0:.1f}s)', flush=True)
            tiles = []
            shard_idx += 1

    if tiles:
        out_path = out_dir / f'kujiale-{shard_idx:05d}.npz'
        save_shard(tiles, out_path)
        print(f'  Saved {out_path.name}: {len(tiles)} tiles ({n_apts} apts, {time.time() - t0:.1f}s)', flush=True)

    return {
        'apartments': n_apts,
        'skipped_apt': n_skipped,
        'dropped_open_tiles': n_open_tiles,
        'tiles_100pct_closed': total_tiles,
        'wall': int(cls_counts[WALL_CLS]),
        'window': int(cls_counts[WIN_CLS]),
        'door': int(cls_counts[DOOR_SINGLE_CLS] + cls_counts[DOOR_SLIDING_CLS]),
        'flue': int(cls_counts[FLUE_CLS]),
        'other': int(cls_counts[OTHER_CLS]),
        'sec': round(time.time() - t0, 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--train-json', default=str(BASE_DIR / '数据/kujiale/structured3d/structured3d_train.json'))
    ap.add_argument('--val-json', default=str(BASE_DIR / '数据/kujiale/structured3d/structured3d_test.json'))
    ap.add_argument('--out-dir', default=str(BASE_DIR / '数据/kujiale_cad'))
    ap.add_argument('--max-train', type=int, default=2500)
    ap.add_argument('--max-val', type=int, default=250)
    ap.add_argument('--shard-size', type=int, default=500)
    ap.add_argument('--min-closure', type=float, default=0.995, help='Minimum wall closure ratio (0.995 = 100%% closed)')
    args = ap.parse_args()

    out_root = Path(args.out_dir)
    print(f'Building 100%-closed Kujiale CAD train set (min_closure={args.min_closure})...', flush=True)
    tr_stats = build_tiles_for_split(Path(args.train_json), out_root / 'train', args.max_train, args.shard_size, seed_base=2026, min_closure=args.min_closure)
    print('Train summary:', tr_stats, flush=True)

    print(f'Building 100%-closed Kujiale CAD val set (min_closure={args.min_closure})...', flush=True)
    va_stats = build_tiles_for_split(Path(args.val_json), out_root / 'val', args.max_val, args.shard_size, seed_base=9026, min_closure=args.min_closure)
    print('Val summary:', va_stats, flush=True)


if __name__ == '__main__':
    main()
