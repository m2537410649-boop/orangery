"""Synthesize realistic CAD survey vector graphs (.npz) from Modified Swiss Dwellings (MSD, CC BY 4.0).

Extracts individual apartments from MSD whole-building floor plans, keeping their authentic
surveyed wall geometry (variable thicknesses, diagonal/angled walls, structural columns,
real pipe shafts), carves exact window & door openings, renders Chinese CAD multi-line windows,
door arcs/openings, shaft X-diagonals, AND injects realistic bare-shell/cabinet clutter so
models trained on MSD generalize cleanly to real messy CAD survey drawings.
"""
from __future__ import annotations

import argparse
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
from shapely import wkt as shapely_wkt
from shapely.affinity import scale as shp_scale
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / '数据集浏览器'))

from build_survey_dataset import save_shard
from dxf_predict import MAX_PRIM_LEN_MM, build_tile_graph, tile_windows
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


def _add_line(prims: list, a: tuple[float, float], b: tuple[float, float], cls: int, rng: random.Random | None = None) -> None:
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    if L < 5.0:
        return
    # Occasionally split medium/long lines like exploded CAD polylines
    max_len = MAX_PRIM_LEN_MM
    if rng is not None and L > 900.0 and rng.random() < 0.25:
        max_len = rng.uniform(600.0, 1400.0)
    n_sub = max(1, int(math.ceil(L / max_len)))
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


def _poly_frame(poly: Polygon):
    """Return oriented rectangle frame (u, n, t0, t1, n0, n1, length, thick) for a window/door polygon."""
    mrr = poly.minimum_rotated_rectangle
    if mrr.geom_type != 'Polygon' or not mrr.is_valid:
        return None
    coords = list(mrr.exterior.coords)[:-1]
    if len(coords) < 4:
        return None
    e0 = (coords[1][0] - coords[0][0], coords[1][1] - coords[0][1])
    e1 = (coords[2][0] - coords[1][0], coords[2][1] - coords[1][1])
    L0, L1 = math.hypot(*e0), math.hypot(*e1)
    if max(L0, L1) < 150.0 or min(L0, L1) < 25.0:
        return None
    if L0 >= L1:
        ux, uy = e0[0] / L0, e0[1] / L0
    else:
        ux, uy = e1[0] / L1, e1[1] / L1
    nx, ny = -uy, ux
    ext = list(poly.exterior.coords)[:-1]
    ts = [x * ux + y * uy for x, y in ext]
    ns = [x * nx + y * ny for x, y in ext]
    t0, t1 = min(ts), max(ts)
    n0, n1 = min(ns), max(ns)
    return (ux, uy), (nx, ny), t0, t1, n0, n1, t1 - t0, n1 - n0


def _draw_window(prims: list, poly: Polygon, style: str, rng: random.Random) -> None:
    fr = _poly_frame(poly)
    if fr is None:
        return
    (ux, uy), (nx, ny), t0, t1, n0, n1, length, thick = fr
    if length < 220.0 or not (35.0 <= thick <= 520.0):
        return

    def pt(t: float, nv: float) -> tuple[float, float]:
        return (t * ux + nv * nx, t * uy + nv * ny)

    if style == '4line':
        fracs = (0.0, 0.34, 0.66, 1.0)
    elif style == '3line':
        fracs = (0.0, 0.50, 1.0)
    else:
        fracs = (0.0, 1.0)

    for f in fracs:
        nv = n0 + thick * f
        _add_line(prims, pt(t0, nv), pt(t1, nv), WIN_CLS, rng)


def _draw_door(prims: list, poly: Polygon, style: str, rng: random.Random) -> None:
    fr = _poly_frame(poly)
    if fr is None:
        return
    (ux, uy), (nx, ny), t0, t1, n0, n1, w, thick = fr
    if not (500.0 <= w <= 1800.0) or thick > 550.0:
        return

    def pt(t: float, nv: float) -> tuple[float, float]:
        return (t * ux + nv * nx, t * uy + nv * ny)

    if style == 'sliding':
        tm = (t0 + t1) * 0.5
        _add_line(prims, pt(t0, n0 + thick * 0.33), pt(tm + 40.0, n0 + thick * 0.33), DOOR_SLIDING_CLS)
        _add_line(prims, pt(tm - 40.0, n0 + thick * 0.67), pt(t1, n0 + thick * 0.67), DOOR_SLIDING_CLS)
        return

    if style == 'single' and w <= 1200.0:
        side = 1.0 if rng.random() < 0.5 else -1.0
        hinge_nv = n1 if side > 0 else n0
        hinge_t = t0 if rng.random() < 0.5 else t1
        other_t = t1 if hinge_t == t0 else t0
        hx, hy = pt(hinge_t, hinge_nv)
        lx, ly = hx + nx * side * w, hy + ny * side * w
        _add_line(prims, (hx, hy), (lx, ly), DOOR_SINGLE_CLS)
        ox, oy = pt(other_t, hinge_nv)
        a_closed = math.atan2(oy - hy, ox - hx)
        a_open = math.atan2(ly - hy, lx - hx)
        diff = (a_open - a_closed + math.pi) % math.tau - math.pi
        _add_arc(prims, hx, hy, w, a_closed, diff, DOOR_SINGLE_CLS)


def _draw_shaft(prims: list, poly: Polygon, rng: random.Random) -> None:
    if poly.area < 25000.0 or poly.area > 2.5e6:
        return
    simp = poly.simplify(10.0, preserve_topology=True)
    if simp.is_empty or simp.geom_type != 'Polygon':
        return
    coords = list(simp.exterior.coords)
    for i in range(len(coords) - 1):
        _add_line(prims, coords[i], coords[i + 1], FLUE_CLS)
    # Cross diagonal inside shaft (X or /)
    mrr = simp.minimum_rotated_rectangle
    if mrr.geom_type == 'Polygon' and mrr.is_valid:
        mc = list(mrr.exterior.coords)[:-1]
        if len(mc) >= 4:
            _add_line(prims, mc[0], mc[2], FLUE_CLS)
            if rng.random() < 0.78:
                _add_line(prims, mc[1], mc[3], FLUE_CLS)


def _inject_realistic_clutter(
    prims: list,
    room_polys: list[Polygon],
    wall_final: Polygon,
    opening_u: Polygon,
    rng: random.Random,
) -> None:
    """Inject realistic bare-shell/light-furnishing CAD clutter (pipes, wall-flush cabinets, stray boxes)."""
    # 1. Corner drain-pipe circles (other=11)
    if rng.random() < 0.65:
        for _ in range(rng.randint(2, 6)):
            rp = rng.choice(room_polys)
            coords = list(rp.simplify(25.0).exterior.coords)[:-1]
            if not coords:
                continue
            c = rng.choice(coords)
            at = rp.representative_point()
            dx, dy = at.x - c[0], at.y - c[1]
            d = math.hypot(dx, dy)
            if d < 180.0:
                continue
            off = rng.uniform(75.0, 145.0)
            px, py = c[0] + dx / d * off, c[1] + dy / d * off
            if rp.contains(Point(px, py)):
                _add_circle(prims, px, py, rng.uniform(32.0, 62.0), OTHER_CLS)

    # 2. Wall-adjacent cabinet / fixture rectangles (teaches model NOT to confuse thin cabinets with walls!)
    if rng.random() < 0.55:
        cands = [r for r in room_polys if r.area >= 3.0e6]
        rng.shuffle(cands)
        for rp in cands[:rng.randint(1, 3)]:
            simp = rp.simplify(25.0, preserve_topology=True)
            if simp.is_empty or simp.geom_type != 'Polygon':
                continue
            coords = list(simp.exterior.coords)[:-1]
            if len(coords) < 3:
                continue
            idxs = list(range(len(coords)))
            rng.shuffle(idxs)
            for i in idxs:
                a, b = coords[i], coords[(i + 1) % len(coords)]
                dx, dy = b[0] - a[0], b[1] - a[1]
                L = math.hypot(dx, dy)
                if L < 1100.0:
                    continue
                ux, uy = dx / L, dy / L
                # Test both inward normals
                cw = rng.uniform(450.0, min(1800.0, L * 0.65))
                cd = rng.uniform(350.0, 680.0)
                t_start = rng.uniform(120.0, max(125.0, L - cw - 120.0))
                p0 = (a[0] + ux * t_start, a[1] + uy * t_start)
                p1 = (p0[0] + ux * cw, p0[1] + uy * cw)
                for sign in (1.0, -1.0):
                    nx, ny = -uy * sign, ux * sign
                    p2 = (p1[0] + nx * cd, p1[1] + ny * cd)
                    p3 = (p0[0] + nx * cd, p0[1] + ny * cd)
                    box_p = Polygon([p0, p1, p2, p3])
                    if box_p.is_valid and rp.buffer(5.0).contains(box_p):
                        if not opening_u.is_empty and box_p.intersects(opening_u.buffer(120.0)):
                            continue
                        for u0, u1 in ((p0, p1), (p1, p2), (p2, p3), (p3, p0)):
                            _add_line(prims, u0, u1, OTHER_CLS)
                        # Optional internal divider line (cabinet door / sink basin)
                        if rng.random() < 0.65:
                            pm0 = ((p0[0] + p1[0]) * 0.5, (p0[1] + p1[1]) * 0.5)
                            pm1 = ((p3[0] + p2[0]) * 0.5, (p3[1] + p2[1]) * 0.5)
                            _add_line(prims, pm0, pm1, OTHER_CLS)
                        break
                break


def synthesize_msd_apartment(
    apt_rooms: list[Polygon],
    plan_walls: list[Polygon],
    plan_wins: list[Polygon],
    plan_doors: list[Polygon],
    plan_shafts: list[Polygon],
    seed: int,
) -> tuple[dict, np.ndarray] | None:
    """Synthesize one authentic CAD survey drawing in mm from one MSD apartment."""
    rng = random.Random(seed)
    if len(apt_rooms) < 2:
        return None
    room_u = unary_union(apt_rooms).buffer(0)
    if room_u.is_empty or not (18.0 <= room_u.area <= 260.0):  # 18 - 260 m^2 residential apartment
        return None

    # Convert meters -> millimeters via shapely affine scale
    room_mm_polys = [shp_scale(r, xfact=1000.0, yfact=1000.0, origin=(0, 0)) for r in apt_rooms]
    room_zone = shp_scale(room_u.buffer(0.55), xfact=1000.0, yfact=1000.0, origin=(0, 0))
    tight_zone = shp_scale(room_u.buffer(0.32), xfact=1000.0, yfact=1000.0, origin=(0, 0))

    # Select walls/windows/doors/shafts belonging to this apartment's boundary & interior
    w_mm, win_mm, d_mm, sh_mm = [], [], [], []
    for p in plan_walls:
        pm = shp_scale(p, xfact=1000.0, yfact=1000.0, origin=(0, 0))
        if pm.intersects(tight_zone):
            clipped = pm.intersection(room_zone)
            for cp in _iter_polys(clipped):
                if cp.area >= 8000.0:
                    w_mm.append(cp)
    if len(w_mm) < 4:
        return None

    for p in plan_wins:
        pm = shp_scale(p, xfact=1000.0, yfact=1000.0, origin=(0, 0))
        if pm.intersects(tight_zone) and pm.intersection(room_zone).area >= 0.65 * max(1.0, pm.area):
            win_mm.append(pm)
    for p in plan_doors:
        pm = shp_scale(p, xfact=1000.0, yfact=1000.0, origin=(0, 0))
        if pm.intersects(tight_zone) and pm.intersection(room_zone).area >= 0.65 * max(1.0, pm.area):
            d_mm.append(pm)
    for p in plan_shafts:
        pm = shp_scale(p, xfact=1000.0, yfact=1000.0, origin=(0, 0))
        if pm.intersects(tight_zone) and pm.intersection(room_zone).area >= 0.65 * max(1.0, pm.area):
            sh_mm.append(pm)

    if not win_mm:
        return None

    wall_solid = unary_union(w_mm).buffer(0)
    if wall_solid.is_empty:
        return None

    cut_list = list(win_mm) + list(d_mm) + list(sh_mm)
    opening_u = unary_union(cut_list).buffer(0) if cut_list else Polygon()
    wall_final = wall_solid.difference(opening_u).buffer(0) if not opening_u.is_empty else wall_solid
    if wall_final.is_empty:
        return None

    prims: list = []
    win_style = rng.choices(['4line', '3line', '2line'], weights=[0.55, 0.35, 0.10], k=1)[0]
    door_mode = rng.choices(['bare', 'single', 'mixed'], weights=[0.65, 0.17, 0.18], k=1)[0]

    # 1. Watertight closed wall boundary segments
    for wp in _iter_polys(wall_final):
        if wp.area < 8000.0:
            continue
        simp = wp.simplify(2.0, preserve_topology=True)
        if simp.is_empty or simp.geom_type != 'Polygon':
            continue
        for ring in [simp.exterior, *simp.interiors]:
            coords = list(ring.coords)
            for i in range(len(coords) - 1):
                _add_line(prims, coords[i], coords[i + 1], WALL_CLS, rng)

    # 2. Multi-line CAD windows
    for wp in win_mm:
        for p in _iter_polys(wp):
            _draw_window(prims, p, style=win_style, rng=rng)

    # 3. Doors (bare-shell open jambs / swing arcs / sliding)
    for dp in d_mm:
        if door_mode == 'bare':
            continue
        for p in _iter_polys(dp):
            if door_mode == 'single':
                st = 'single'
            else:
                st = rng.choices(['bare', 'single', 'sliding'], weights=[0.50, 0.38, 0.12], k=1)[0]
            if st != 'bare':
                _draw_door(prims, p, style=st, rng=rng)

    # 4. Real building shafts (flue = 12)
    for sp in sh_mm:
        for p in _iter_polys(sp):
            _draw_shaft(prims, p, rng)

    # 5. Realistic CAD survey clutter (pipes + wall-flush cabinets)
    _inject_realistic_clutter(prims, room_mm_polys, wall_final, opening_u, rng)

    if len(prims) < 24:
        return None

    pts = np.array([p[0] for p in prims], dtype=np.float64)
    ptype = np.array([p[1] for p in prims], dtype=np.int8)
    length = np.array([p[2] for p in prims], dtype=np.float64)
    radius = np.array([p[3] for p in prims], dtype=np.float64)
    sweep = np.array([p[4] for p in prims], dtype=np.float64)
    y = np.array([p[5] for p in prims], dtype=np.int16)

    # Random dihedral augmentation (90 deg rot + flip)
    rot_k = rng.randint(0, 3)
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


def build_split(parquet_path: Path, out_dir: Path, max_apts: int, shard_size: int, seed_base: int) -> dict:
    t0 = time.time()
    tbl = pq.read_table(
        parquet_path,
        columns=['plan_id', 'apartment_id', 'entity_type', 'entity_subtype', 'geom'],
    )
    pids = tbl['plan_id'].to_pylist()
    aids = tbl['apartment_id'].to_pylist()
    ets = tbl['entity_type'].to_pylist()
    subs = tbl['entity_subtype'].to_pylist()
    geoms = tbl['geom'].to_pylist()

    by_plan: dict[int, list[int]] = {}
    for i, pid in enumerate(pids):
        by_plan.setdefault(int(pid), []).append(i)

    plan_keys = sorted(by_plan.keys())
    rng = random.Random(seed_base)
    rng.shuffle(plan_keys)

    tiles = []
    n_apts = 0
    total_tiles = 0
    shard_idx = 0
    cls_counts = np.zeros(len(TARGET_CLASSES), dtype=np.int64)

    for pid in plan_keys:
        if max_apts and n_apts >= max_apts:
            break
        rows = by_plan[pid]
        plan_walls, plan_wins, plan_doors, plan_shafts = [], [], [], []
        apts_rooms: dict[str, list[Polygon]] = {}

        for r in rows:
            gs = geoms[r]
            if not gs:
                continue
            try:
                g = shapely_wkt.loads(gs)
            except Exception:
                continue
            if g is None or g.is_empty:
                continue
            polys = list(_iter_polys(g))
            if not polys:
                continue
            st = subs[r] or ''
            et = ets[r] or ''
            if st in ('WALL', 'COLUMN'):
                plan_walls.extend(polys)
            elif st == 'WINDOW':
                plan_wins.extend(polys)
            elif st in ('DOOR', 'ENTRANCE_DOOR'):
                plan_doors.extend(polys)
            elif st == 'SHAFT':
                plan_shafts.extend(polys)
            elif et == 'area' and aids[r]:
                apts_rooms.setdefault(str(aids[r]), []).extend(polys)

        if not plan_walls or not apts_rooms:
            continue

        # Sample up to 2 apartments per building plan for maximum architectural diversity!
        apt_ids = list(apts_rooms.keys())
        rng.shuffle(apt_ids)
        for aid in apt_ids[:2]:
            if max_apts and n_apts >= max_apts:
                break
            res = synthesize_msd_apartment(
                apts_rooms[aid], plan_walls, plan_wins, plan_doors, plan_shafts,
                seed=seed_base + pid * 31 + hash(aid) % 9973,
            )
            if res is None:
                continue
            P, y_all = res
            mid = P['pts'].mean(1)
            apt_tiles = 0
            for w, tidx in tile_windows(mid):
                yi = y_all[tidx]
                if int((yi == WALL_CLS).sum()) < 12:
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
                    'source': f'msd_{pid}_{aid[:8]}',
                    'human_corrected': False,
                })
                for c in range(len(TARGET_CLASSES)):
                    cls_counts[c] += int((yi == c).sum())
                apt_tiles += 1
                total_tiles += 1
            if apt_tiles > 0:
                n_apts += 1

            if len(tiles) >= shard_size:
                out_path = out_dir / f'msd-{shard_idx:05d}.npz'
                save_shard(tiles, out_path)
                print(f'  Saved {out_path.name}: {len(tiles)} tiles ({n_apts} apts, {time.time() - t0:.1f}s)', flush=True)
                tiles = []
                shard_idx += 1

    if tiles:
        out_path = out_dir / f'msd-{shard_idx:05d}.npz'
        save_shard(tiles, out_path)
        print(f'  Saved {out_path.name}: {len(tiles)} tiles ({n_apts} apts, {time.time() - t0:.1f}s)', flush=True)

    return {
        'apartments': n_apts,
        'tiles': total_tiles,
        'wall': int(cls_counts[WALL_CLS]),
        'window': int(cls_counts[WIN_CLS]),
        'door': int(cls_counts[DOOR_SINGLE_CLS] + cls_counts[DOOR_SLIDING_CLS]),
        'flue': int(cls_counts[FLUE_CLS]),
        'other': int(cls_counts[OTHER_CLS]),
        'sec': round(time.time() - t0, 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--train-parquet', default=str(BASE_DIR / '数据/msd/geometries/train-00000-of-00001.parquet'))
    ap.add_argument('--val-parquet', default=str(BASE_DIR / '数据/msd/geometries/test-00000-of-00001.parquet'))
    ap.add_argument('--out-dir', default=str(BASE_DIR / '数据/msd_cad'))
    ap.add_argument('--max-train', type=int, default=3000)
    ap.add_argument('--max-val', type=int, default=350)
    ap.add_argument('--shard-size', type=int, default=500)
    args = ap.parse_args()

    out_root = Path(args.out_dir)
    print(f'Building MSD -> Realistic CAD survey train set (max {args.max_train} apts)...', flush=True)
    tr = build_split(Path(args.train_parquet), out_root / 'train', args.max_train, args.shard_size, seed_base=3026)
    print('MSD Train summary:', tr, flush=True)

    print(f'Building MSD -> Realistic CAD survey val set (max {args.max_val} apts)...', flush=True)
    va = build_split(Path(args.val_parquet), out_root / 'val', args.max_val, args.shard_size, seed_base=9326)
    print('MSD Val summary:', va, flush=True)


if __name__ == '__main__':
    main()
