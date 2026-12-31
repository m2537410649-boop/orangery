"""Synthesize realistic Chinese CAD survey vector graphs (.npz) from Alibaba 3D-FRONT.

Converts 3D-FRONT's 6,813 real Chinese designer apartments (exact double-line wall gaps,
room floor polygons, doors, windows, bay windows, and optional light furniture outlines)
into CADVectorNet's exact 13-dim node + 8-dim edge `.npz` shard format:
- Watertight double-line exterior (180-240mm) & real interior wall polygons
- Authentic Chinese CAD window styles (4-line / 3-line / 2-line + bay-window glazing)
- Realistic doorway styles (60% bare-shell open jambs, 25% single-swing door+arc, 15% sliding)
- Corner flues/pipe shafts (class 12 = flue) in kitchens & bathrooms (both 4-line+X and 2-line L-corner flues)
- Drain-pipe circles + optional light Chinese furniture footprints (30% of plans, class 11 = other)
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, List, Optional, Tuple

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
sys.path.insert(0, str(BASE_DIR / "数据集浏览器"))

from build_kujiale_cad_dataset import (
    DOOR_SINGLE_CLS,
    DOOR_SLIDING_CLS,
    FLUE_CLS,
    OTHER_CLS,
    WALL_CLS,
    WIN_CLS,
    _add_circle,
    _add_line,
    _dedup_openings,
    _draw_door_primitives,
    _draw_window_primitives,
    _iter_polys,
    _opening_slot_poly,
    _sample_corner_flues,
)
from build_survey_dataset import save_shard
from dxf_predict import build_tile_graph, tile_windows
from vector_net import TARGET_CLASSES

TDF_ZIP = BASE_DIR / "数据/3dfront/3D-FRONT.zip"


def _quat_rot_xz(x: float, z: float, q: List[float]) -> Tuple[float, float]:
    qx, qy, qz, qw = q[0], q[1], q[2], q[3]
    tx = 2.0 * (qy * z)
    ty = 2.0 * (qz * x - qx * z)
    tz = 2.0 * (-qy * x)
    return (
        x + qw * tx + (qy * tz - qz * ty),
        z + qw * tz + (qx * ty - qy * tx),
    )


def _mesh_opening_mm(m: dict) -> Optional[dict]:
    xyz = m.get("xyz") or []
    if len(xyz) < 6:
        return None
    xs = [v * 1000.0 for v in xyz[0::3]]
    ys = [-v * 1000.0 for v in xyz[2::3]]
    minx, maxx = min(xs), max(xs)
    miny, maxy = min(ys), max(ys)
    dx, dy = maxx - minx, maxy - miny
    span = math.hypot(dx, dy)
    if not (250.0 <= span <= 7500.0):
        return None
    if dx >= dy:
        my = 0.5 * (miny + maxy)
        return {"a": [minx, my], "b": [maxx, my], "type": m.get("type", "")}
    mx = 0.5 * (minx + maxx)
    return {"a": [mx, miny], "b": [mx, maxy], "type": m.get("type", "")}


def synthesize_3dfront_apartment(raw_bytes: bytes, seed: int) -> Optional[Tuple[dict, np.ndarray]]:
    rng = random.Random(seed)
    d = json.loads(raw_bytes)
    meshes = {m["uid"]: m for m in (d.get("mesh") or []) if "uid" in m}
    furns = {f["uid"]: f for f in (d.get("furniture") or []) if "uid" in f}
    scene_rooms = (d.get("scene") or {}).get("room") or []
    if len(scene_rooms) < 3:
        return None

    room_polys: List[Polygon] = []
    wet_room_polys: List[Polygon] = []
    for r in scene_rooms:
        rtype = r.get("type") or ""
        tris = []
        for ch in r.get("children") or []:
            m = meshes.get(ch.get("ref"))
            if m is None or m.get("type") != "Floor":
                continue
            xyz = m.get("xyz") or []
            faces = m.get("faces") or []
            n_pts = len(xyz) // 3
            for i in range(0, len(faces) - 2, 3):
                ia, ib, ic = faces[i], faces[i + 1], faces[i + 2]
                if ia >= n_pts or ib >= n_pts or ic >= n_pts:
                    continue
                p = Polygon([
                    (xyz[ia * 3] * 1000.0, -xyz[ia * 3 + 2] * 1000.0),
                    (xyz[ib * 3] * 1000.0, -xyz[ib * 3 + 2] * 1000.0),
                    (xyz[ic * 3] * 1000.0, -xyz[ic * 3 + 2] * 1000.0),
                ])
                if not p.is_valid:
                    p = p.buffer(0)
                if p.area > 500.0:
                    tris.append(p)
        if not tris:
            continue
        merged = unary_union(tris).buffer(0)
        for gp in _iter_polys(merged):
            if 0.6e6 <= gp.area <= 180e6:
                simp = gp.simplify(12.0, preserve_topology=True)
                if simp.geom_type == "Polygon" and not simp.is_empty and simp.area >= 0.6e6:
                    gp = simp
                room_polys.append(gp)
                if any(k in rtype for k in ("Kitchen", "Bathroom", "Laundry")):
                    wet_room_polys.append(gp)

    if len(room_polys) < 3:
        return None

    room_union = unary_union(room_polys)
    if room_union.is_empty:
        return None

    # Watertight double-line solid wall shell preserving exact real 3D-FRONT interior wall gaps
    outer_thick = rng.choice([180.0, 200.0, 220.0, 240.0])
    try:
        filled_interior = room_union.buffer(240.0, join_style="mitre", mitre_limit=2.0).buffer(
            -240.0, join_style="mitre", mitre_limit=2.0
        )
        building_outer = filled_interior.buffer(outer_thick, join_style="mitre", mitre_limit=2.0)
        solid_walls = building_outer.difference(room_union).buffer(0)
    except Exception:
        return None
    if solid_walls.is_empty:
        return None

    # Collect windows, bay windows, doors, and optional major furniture boxes
    raw_windows: List[dict] = []
    raw_doors: List[dict] = []
    furn_rects: List[List[Tuple[float, float]]] = []

    for m in d.get("mesh") or []:
        mt = m.get("type") or ""
        if mt in ("Window", "BayWindow"):
            op = _mesh_opening_mm(m)
            if op is not None:
                raw_windows.append(op)
        elif mt in ("Door", "Hole"):
            op = _mesh_opening_mm(m)
            if op is not None:
                raw_doors.append(op)

    include_furn = rng.random() < 0.30
    for r in scene_rooms:
        for ch in r.get("children") or []:
            f = furns.get(ch.get("ref"))
            if f is None:
                continue
            sz = f.get("size")
            if not sz and f.get("bbox"):
                bb = f["bbox"]
                sz = bb[0] if isinstance(bb, list) and bb and isinstance(bb[0], list) else bb
            if not isinstance(sz, list) or len(sz) < 3:
                continue
            pos = ch.get("pos") or [0.0, 0.0, 0.0]
            rot = ch.get("rot") or [0.0, 0.0, 0.0, 1.0]
            scale = ch.get("scale") or [1.0, 1.0, 1.0]
            if len(pos) < 3 or len(rot) < 4 or len(scale) < 3:
                continue
            w_m = abs(float(sz[0]) * float(scale[0]))
            d_m = abs(float(sz[2]) * float(scale[2]))
            if w_m < 0.20 or d_m < 0.20 or w_m > 5.0 or d_m > 5.0:
                continue
            low = f"{f.get('title', '')} {f.get('category', '')}".lower()
            if "door" in low and "cabinet" not in low and "cbnt" not in low:
                if w_m >= d_m:
                    p0 = _quat_rot_xz(-w_m * 0.5, 0.0, rot)
                    p1 = _quat_rot_xz(w_m * 0.5, 0.0, rot)
                else:
                    p0 = _quat_rot_xz(0.0, -d_m * 0.5, rot)
                    p1 = _quat_rot_xz(0.0, d_m * 0.5, rot)
                raw_doors.append({
                    "a": [(pos[0] + p0[0]) * 1000.0, -(pos[2] + p0[1]) * 1000.0],
                    "b": [(pos[0] + p1[0]) * 1000.0, -(pos[2] + p1[1]) * 1000.0],
                })
            elif "window" in low:
                if w_m >= d_m:
                    p0 = _quat_rot_xz(-w_m * 0.5, 0.0, rot)
                    p1 = _quat_rot_xz(w_m * 0.5, 0.0, rot)
                else:
                    p0 = _quat_rot_xz(0.0, -d_m * 0.5, rot)
                    p1 = _quat_rot_xz(0.0, d_m * 0.5, rot)
                raw_windows.append({
                    "a": [(pos[0] + p0[0]) * 1000.0, -(pos[2] + p0[1]) * 1000.0],
                    "b": [(pos[0] + p1[0]) * 1000.0, -(pos[2] + p1[1]) * 1000.0],
                })
            elif include_furn and pos[1] <= 1.2:
                if any(k in low for k in ("bed", "sofa", "table", "desk", "wardrobe", "cabinet", "chair", "toilet", "sink")):
                    if rng.random() < 0.65:
                        hw, hd = w_m * 0.5, d_m * 0.5
                        pts4 = []
                        for lx, lz in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)):
                            rx, rz = _quat_rot_xz(lx, lz, rot)
                            pts4.append(((pos[0] + rx) * 1000.0, -(pos[2] + rz) * 1000.0))
                        # Only keep furniture cleanly inside room_union
                        if room_union.contains(Point(pos[0] * 1000.0, -pos[2] * 1000.0)):
                            furn_rects.append(pts4)

    windows = _dedup_openings(raw_windows, tol_mm=280.0)
    doors = _dedup_openings(raw_doors, tol_mm=280.0)

    prims: list = []
    cut_geoms: List[Polygon] = []

    win_style = rng.choices(["4line", "3line", "2line"], weights=[0.50, 0.35, 0.15], k=1)[0]
    win_caps = rng.random() < 0.65
    door_mode = rng.choices(["bare", "single", "mixed"], weights=[0.60, 0.20, 0.20], k=1)[0]

    for wi in windows:
        slot = _opening_slot_poly(wi["a"], wi["b"], half_depth=outer_thick + 90.0)
        if slot is None:
            continue
        slot_poly, u, n, _ = slot
        for wp in _iter_polys(solid_walls.intersection(slot_poly)):
            if wp.area < 15000.0:
                continue
            cut_geoms.append(wp)
            _draw_window_primitives(prims, wp, u, n, style=win_style, draw_caps=win_caps)

    for dr in doors:
        slot = _opening_slot_poly(dr["a"], dr["b"], half_depth=outer_thick + 90.0)
        if slot is None:
            continue
        slot_poly, u, n, L = slot
        for dp in _iter_polys(solid_walls.intersection(slot_poly)):
            if dp.area < 15000.0:
                continue
            cut_geoms.append(dp)
            if door_mode == "bare":
                continue
            elif door_mode == "single":
                st = "sliding" if L > 1250.0 else "single"
            else:
                st = rng.choices(["bare", "single", "sliding"], weights=[0.45, 0.38, 0.17], k=1)[0]
            if st != "bare":
                _draw_door_primitives(prims, dp, u, n, style=st, rng=rng)

    opening_union = unary_union(cut_geoms) if cut_geoms else Polygon()
    wall_final = solid_walls.difference(opening_union).buffer(0) if not opening_union.is_empty else solid_walls

    # Corner flues/pipe shafts (class 12) preferentially placed in real kitchens/bathrooms
    if rng.random() < 0.75:
        flue_cands = wet_room_polys if wet_room_polys else room_polys
        _, flue_prims = _sample_corner_flues(flue_cands, wall_final, opening_union, rng)
        prims.extend(flue_prims)

    # Emit 100% watertight closed wall boundary rings
    for wp in _iter_polys(wall_final):
        if wp.area < 6000.0:
            continue
        simp = wp.simplify(1.5, preserve_topology=True)
        if simp.is_empty or simp.geom_type != "Polygon":
            continue
        for ring in [simp.exterior, *simp.interiors]:
            coords = list(ring.coords)
            for i in range(len(coords) - 1):
                a, b = coords[i], coords[i + 1]
                if math.hypot(b[0] - a[0], b[1] - a[1]) < 10.0:
                    continue
                _add_line(prims, a, b, WALL_CLS)

    # Optional light Chinese furniture footprints (other=11)
    for pts4 in furn_rects[:14]:
        for k in range(4):
            _add_line(prims, pts4[k], pts4[(k + 1) % 4], OTHER_CLS)

    # Realistic bare-shell drain-pipe circles (other=11) in wet room corners
    if rng.random() < 0.65:
        src_rooms = wet_room_polys if wet_room_polys else room_polys
        for _ in range(rng.randint(2, 5)):
            rp = rng.choice(src_rooms)
            coords = list(rp.simplify(20.0).exterior.coords)[:-1]
            if not coords:
                continue
            c = rng.choice(coords)
            at = rp.representative_point()
            dx, dy = at.x - c[0], at.y - c[1]
            dist = math.hypot(dx, dy)
            if dist < 180.0:
                continue
            off = rng.uniform(75.0, 140.0)
            px, py = c[0] + dx / dist * off, c[1] + dy / dist * off
            if rp.contains(Point(px, py)):
                _add_circle(prims, px, py, rng.uniform(35.0, 65.0), OTHER_CLS)

    if len(prims) < 24:
        return None

    pts = np.array([p[0] for p in prims], dtype=np.float64)
    ptype = np.array([p[1] for p in prims], dtype=np.int8)
    length = np.array([p[2] for p in prims], dtype=np.float64)
    radius = np.array([p[3] for p in prims], dtype=np.float64)
    sweep = np.array([p[4] for p in prims], dtype=np.float64)
    y = np.array([p[5] for p in prims], dtype=np.int16)

    # Random 90-degree rotation + flip
    rot_k = rng.randint(0, 3)
    for _ in range(rot_k):
        pts = np.stack([-pts[..., 1], pts[..., 0]], axis=-1)
    if rng.random() < 0.5:
        pts[..., 0] = -pts[..., 0]

    P = {
        "pts": pts,
        "ptype": ptype,
        "length": length,
        "radius": radius,
        "sweep": sweep,
        "dash": np.zeros(len(prims), dtype=bool),
    }
    return P, y


def _process_chunk(args: Tuple[List[Tuple[int, str]], int]) -> Tuple[List[dict], int, int]:
    items, seed_base = args
    tiles: List[dict] = []
    n_ok = 0
    n_skip = 0
    with zipfile.ZipFile(TDF_ZIP, "r") as zf:
        for idx, nm in items:
            try:
                raw = zf.read(nm)
                res = synthesize_3dfront_apartment(raw, seed=seed_base + idx * 17)
            except Exception:
                res = None
            if res is None:
                n_skip += 1
                continue
            P, y_all = res
            mid = P["pts"].mean(1)
            apt_tiles = 0
            for w, tidx in tile_windows(mid):
                yi = y_all[tidx]
                if int((yi == WALL_CLS).sum()) < 10:
                    continue
                x, ei, ea = build_tile_graph(P, tidx, w)
                ne = ei.shape[1]
                same_struct = ((yi[ei[0]] == yi[ei[1]]) & (yi[ei[0]] != OTHER_CLS)).astype(np.uint8) if ne else np.zeros(0, dtype=np.uint8)
                emask = ((yi[ei[0]] != OTHER_CLS) | (yi[ei[1]] != OTHER_CLS)) if ne else np.zeros(0, dtype=bool)
                tiles.append({
                    "x": x.astype(np.float32),
                    "pts": P["pts"][tidx].astype(np.float32),
                    "ptype": P["ptype"][tidx].astype(np.int8),
                    "y": yi.astype(np.int16),
                    "inst": np.full(len(tidx), -1, dtype=np.int32),
                    "raw": np.full(len(tidx), -1, dtype=np.int16),
                    "edge_index": ei.astype(np.int32),
                    "edge_attr": ea.astype(np.float32),
                    "edge_y": same_struct,
                    "edge_mask": emask,
                    "source": f"tdf_{Path(nm).stem[:10]}",
                    "human_corrected": False,
                })
                apt_tiles += 1
            if apt_tiles > 0:
                n_ok += 1
            else:
                n_skip += 1
    return tiles, n_ok, n_skip


def build_split(names: List[str], out_dir: Path, shard_size: int, workers: int, seed_base: int) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    # Remove any old shards in out_dir first
    for old in out_dir.glob("tdf-*.npz"):
        old.unlink()

    t0 = time.time()
    indexed = list(enumerate(names))
    n_chunks = max(1, workers * 4)
    chunks = [(indexed[i::n_chunks], seed_base) for i in range(n_chunks) if indexed[i::n_chunks]]

    buf: List[dict] = []
    shard_idx = 0
    total_tiles = 0
    total_apts = 0
    total_skip = 0
    cls_counts = np.zeros(len(TARGET_CLASSES), dtype=np.int64)

    with ProcessPoolExecutor(max_workers=workers) as ex:
        for part_tiles, n_ok, n_skip in ex.map(_process_chunk, chunks):
            total_apts += n_ok
            total_skip += n_skip
            for t in part_tiles:
                yi = t["y"]
                for c in range(len(TARGET_CLASSES)):
                    cls_counts[c] += int((yi == c).sum())
                buf.append(t)
                total_tiles += 1
                if len(buf) >= shard_size:
                    out_p = out_dir / f"tdf-{shard_idx:05d}.npz"
                    save_shard(buf, out_p)
                    print(f"  Saved {out_p.name}: {len(buf)} tiles ({total_tiles} total, {time.time()-t0:.1f}s)", flush=True)
                    buf = []
                    shard_idx += 1

    if buf:
        out_p = out_dir / f"tdf-{shard_idx:05d}.npz"
        save_shard(buf, out_p)
        print(f"  Saved {out_p.name}: {len(buf)} tiles ({total_tiles} total, {time.time()-t0:.1f}s)", flush=True)

    return {
        "apartments": total_apts,
        "skipped": total_skip,
        "tiles": total_tiles,
        "wall": int(cls_counts[WALL_CLS]),
        "window": int(cls_counts[WIN_CLS]),
        "door": int(cls_counts[DOOR_SINGLE_CLS] + cls_counts[DOOR_SLIDING_CLS]),
        "flue": int(cls_counts[FLUE_CLS]),
        "other": int(cls_counts[OTHER_CLS]),
        "sec": round(time.time() - t0, 1),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=str(BASE_DIR / "数据/3dfront_cad"))
    ap.add_argument("--max-train", type=int, default=3500)
    ap.add_argument("--max-val", type=int, default=350)
    ap.add_argument("--shard-size", type=int, default=500)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    with zipfile.ZipFile(TDF_ZIP, "r") as zf:
        all_names = sorted(n for n in zf.namelist() if n.endswith(".json") and not Path(n).name.startswith("."))

    # Use EXACT same 90/10 split seed=2026 as Clementine v04
    rng = random.Random(2026)
    rng.shuffle(all_names)
    n_val = int(round(len(all_names) * 0.10))
    val_names = all_names[:n_val][: args.max_val]
    train_names = all_names[n_val:][: args.max_train]

    out_root = Path(args.out_dir)
    print(f"Building 3D-FRONT CAD train shards ({len(train_names)} apts)...", flush=True)
    tr_s = build_split(train_names, out_root / "train", args.shard_size, args.workers, seed_base=3100)
    print("Train summary:", tr_s, flush=True)

    print(f"Building 3D-FRONT CAD val shards ({len(val_names)} apts)...", flush=True)
    va_s = build_split(val_names, out_root / "val", args.shard_size, args.workers, seed_base=9100)
    print("Val summary:", va_s, flush=True)


if __name__ == "__main__":
    main()
