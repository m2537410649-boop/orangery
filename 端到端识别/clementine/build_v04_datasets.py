"""Build Clementine v04 Room-GNN dataset (`rooms_v04_{train,val}.pt`):
  Combines existing `rooms_v03_{train,val}.pt` (MSD + ResPlan + CubiCasa5K + RPLAN-CN)
  with Alibaba 3D-FRONT (6,813 Chinese designer apartments with rich foyer/cloakroom/study/kitchen/bath semantics).
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import torch
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from clementine.taxonomy import (
    CLASS_TO_ID,
    IGNORE_LABEL,
    ROOM_CLASSES,
    compute_room_graph_features,
)

BASE_DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "数据")
OUT_DIR = os.path.join(BASE_DATA, "clementine")
TDF_ZIP = os.path.join(BASE_DATA, "3dfront/3D-FRONT.zip")
SOURCE_3DFRONT = 4

# Exact 3D-FRONT room type -> Clementine 8-class mapping
TDF_ROOM_TO_CLASS: Dict[str, int] = {
    "LivingDiningRoom": CLASS_TO_ID["living"],
    "LivingRoom": CLASS_TO_ID["living"],
    "DiningRoom": CLASS_TO_ID["living"],
    "MasterBedroom": CLASS_TO_ID["bedroom"],
    "SecondBedroom": CLASS_TO_ID["bedroom"],
    "Bedroom": CLASS_TO_ID["bedroom"],
    "KidsRoom": CLASS_TO_ID["bedroom"],
    "ElderlyRoom": CLASS_TO_ID["bedroom"],
    "GuestRoom": CLASS_TO_ID["bedroom"],
    "Library": CLASS_TO_ID["bedroom"],      # Chinese residential study/bedroom interchangeable in bare shell
    "Study": CLASS_TO_ID["bedroom"],
    "NannyRoom": CLASS_TO_ID["bedroom"],
    "Bathroom": CLASS_TO_ID["bathroom"],
    "MasterBathroom": CLASS_TO_ID["bathroom"],
    "SecondBathroom": CLASS_TO_ID["bathroom"],
    "Kitchen": CLASS_TO_ID["kitchen"],
    "Balcony": CLASS_TO_ID["balcony"],
    "Terrace": CLASS_TO_ID["balcony"],
    "Courtyard": CLASS_TO_ID["balcony"],
    "Aisle": CLASS_TO_ID["corridor"],
    "Corridor": CLASS_TO_ID["corridor"],
    "Hallway": CLASS_TO_ID["foyer"],
    "CloakRoom": CLASS_TO_ID["storage"],
    "StorageRoom": CLASS_TO_ID["storage"],
    "LaundryRoom": CLASS_TO_ID["storage"],
    "EquipmentRoom": CLASS_TO_ID["storage"],
    "OtherRoom": IGNORE_LABEL,
}


def _quat_rot_xz(x: float, z: float, q: List[float]) -> Tuple[float, float]:
    qx, qy, qz, qw = q[0], q[1], q[2], q[3]
    tx = 2.0 * (qy * z)
    ty = 2.0 * (qz * x - qx * z)
    tz = 2.0 * (-qy * x)
    return (
        x + qw * tx + (qy * tz - qz * ty),
        z + qw * tz + (qx * ty - qy * tx),
    )


def _mesh_opening_seg_m(m: dict) -> Optional[LineString]:
    """Convert a 3D-FRONT Door/Hole/Window/BayWindow mesh into a representative 2D meter segment."""
    xyz = m.get("xyz") or []
    if len(xyz) < 6:
        return None
    xs = xyz[0::3]
    zs = [-v for v in xyz[2::3]]
    minx, maxx = min(xs), max(xs)
    minz, maxz = min(zs), max(zs)
    dx, dz = maxx - minx, maxz - minz
    span = math.hypot(dx, dz)
    if span < 0.25 or span > 8.0:
        return None
    if dx >= dz:
        mz = 0.5 * (minz + maxz)
        return LineString([(minx, mz), (maxx, mz)])
    mx = 0.5 * (minx + maxx)
    return LineString([(mx, minz), (mx, maxz)])


def _dedup_lines_m(lines: List[LineString], tol: float = 0.28) -> List[LineString]:
    kept: List[LineString] = []
    meta: List[Tuple[float, float, float]] = []
    for ln in lines:
        L = ln.length
        if L < 0.25:
            continue
        c = ln.centroid
        if any(math.hypot(c.x - px, c.y - py) < tol and abs(L - pL) < 0.30 for px, py, pL in meta):
            continue
        meta.append((c.x, c.y, L))
        kept.append(ln)
    return kept


def _parse_3dfront_room_graph(raw_bytes: bytes, scene_id: str) -> Optional[dict]:
    d = json.loads(raw_bytes)
    meshes = {m["uid"]: m for m in (d.get("mesh") or []) if "uid" in m}
    furns = {f["uid"]: f for f in (d.get("furniture") or []) if "uid" in f}
    scene_rooms = (d.get("scene") or {}).get("room") or []
    if len(scene_rooms) < 3:
        return None

    room_polys: List[Polygon] = []
    room_labels: List[int] = []

    for r in scene_rooms:
        rtype = r.get("type") or "OtherRoom"
        cls_id = TDF_ROOM_TO_CLASS.get(rtype, IGNORE_LABEL)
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
                    (xyz[ia * 3], -xyz[ia * 3 + 2]),
                    (xyz[ib * 3], -xyz[ib * 3 + 2]),
                    (xyz[ic * 3], -xyz[ic * 3 + 2]),
                ])
                if not p.is_valid:
                    p = p.buffer(0)
                if p.area > 1e-4:
                    tris.append(p)
        if not tris:
            continue
        merged = unary_union(tris).buffer(0)
        if merged.is_empty:
            continue
        if merged.geom_type == "MultiPolygon":
            # Take largest contiguous component for this room instance
            merged = max(merged.geoms, key=lambda g: g.area)
        if merged.geom_type != "Polygon" or not (0.45 <= merged.area <= 160.0):
            continue
        simp = merged.simplify(0.02, preserve_topology=True)
        if simp.geom_type == "Polygon" and not simp.is_empty and simp.area >= 0.45:
            merged = simp
        room_polys.append(merged)
        room_labels.append(cls_id)

    n = len(room_polys)
    if n < 3:
        return None
    n_labeled = sum(1 for y in room_labels if y != IGNORE_LABEL)
    if n_labeled < 3:
        return None

    # Extract window & door segments in meters (from both mesh and furniture)
    win_segs: List[LineString] = []
    door_segs: List[LineString] = []
    for m in d.get("mesh") or []:
        mt = m.get("type") or ""
        if mt in ("Window", "BayWindow"):
            seg = _mesh_opening_seg_m(m)
            if seg is not None:
                win_segs.append(seg)
        elif mt in ("Door", "Hole"):
            seg = _mesh_opening_seg_m(m)
            if seg is not None:
                door_segs.append(seg)

    for r in scene_rooms:
        for ch in r.get("children") or []:
            f = furns.get(ch.get("ref"))
            if f is None:
                continue
            low = f"{f.get('title', '')} {f.get('category', '')}".lower()
            is_door = ("door" in low and "cabinet" not in low and "cbnt" not in low)
            is_win = ("window" in low)
            if not (is_door or is_win):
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
            span = max(w_m, d_m)
            if not (0.35 <= span <= 6.0):
                continue
            if w_m >= d_m:
                p0 = _quat_rot_xz(-w_m * 0.5, 0.0, rot)
                p1 = _quat_rot_xz(w_m * 0.5, 0.0, rot)
            else:
                p0 = _quat_rot_xz(0.0, -d_m * 0.5, rot)
                p1 = _quat_rot_xz(0.0, d_m * 0.5, rot)
            seg = LineString([
                (pos[0] + p0[0], -(pos[2] + p0[1])),
                (pos[0] + p1[0], -(pos[2] + p1[1])),
            ])
            if is_win:
                win_segs.append(seg)
            else:
                door_segs.append(seg)

    win_segs = _dedup_lines_m(win_segs, tol=0.30)
    door_segs = _dedup_lines_m(door_segs, tol=0.28)

    # Outer building envelope to measure exterior wall lengths & detect entrance doors
    try:
        apt_union = unary_union(room_polys)
        outer_env = apt_union.buffer(0.35, join_style="mitre", mitre_limit=2.0).buffer(
            -0.35, join_style="mitre", mitre_limit=2.0
        )
        outer_ring_buf = outer_env.boundary.buffer(0.22)
    except Exception:
        return None

    ext_wall_lens: List[float] = []
    win_counts = [0] * n
    win_total_lens = [0.0] * n
    has_ext_door = [False] * n
    room_bufs_door = [p.buffer(0.40) for p in room_polys]
    room_bufs_wall = [p.buffer(0.22) for p in room_polys]

    for i, p in enumerate(room_polys):
        try:
            ext_len = float(p.exterior.intersection(outer_ring_buf).length)
        except Exception:
            ext_len = 0.0
        ext_wall_lens.append(ext_len)

    # Assign windows to nearest touching room
    for ws in win_segs:
        best_i, best_d = -1, 0.45
        for i, p in enumerate(room_polys):
            d_m = p.distance(ws)
            if d_m < best_d:
                best_d = d_m
                best_i = i
        if best_i >= 0:
            win_counts[best_i] += 1
            win_total_lens[best_i] += float(ws.length)

    # Build door connectivity edges & detect exterior entrance doors
    door_edges: Dict[Tuple[int, int], float] = {}
    for ds in door_segs:
        hits = []
        for i in range(n):
            if room_bufs_door[i].intersects(ds):
                hits.append((room_polys[i].distance(ds), i))
        hits.sort()
        if len(hits) >= 2:
            a, b = hits[0][1], hits[1][1]
            key = (min(a, b), max(a, b))
            door_edges[key] = max(door_edges.get(key, 0.0), float(ds.length))
        elif len(hits) == 1:
            ri = hits[0][1]
            if outer_ring_buf.intersects(ds):
                has_ext_door[ri] = True

    # Wall adjacency edges (and direct touch edges for open-plan rooms like Living-Foyer / Living-Aisle)
    wall_adj_edges: Dict[Tuple[int, int], float] = {}
    for i in range(n):
        bi = room_polys[i].bounds
        for j in range(i + 1, n):
            bj = room_polys[j].bounds
            if bi[2] + 0.45 < bj[0] or bj[2] + 0.45 < bi[0] or bi[3] + 0.45 < bj[1] or bj[3] + 0.45 < bi[1]:
                continue
            inter = room_bufs_wall[i].intersection(room_bufs_wall[j])
            if not inter.is_empty:
                # Approximate shared contact length from intersection perimeter/area
                shared = float(inter.length) * 0.5
                if shared >= 0.35:
                    wall_adj_edges[(i, j)] = shared
                    # If directly touching (distance < 0.04m, i.e., open-plan passage without wall), treat as open passage edge
                    if room_polys[i].distance(room_polys[j]) < 0.04 and (i, j) not in door_edges:
                        door_edges[(i, j)] = max(0.8, min(4.0, shared))

    has_ext_door_info = any(has_ext_door)
    x, ei, ea = compute_room_graph_features(
        room_polys=room_polys,
        ext_wall_lens=ext_wall_lens,
        win_counts=win_counts,
        win_total_lens=win_total_lens,
        has_ext_door=has_ext_door,
        shaft_counts=[0] * n,
        door_edges=door_edges,
        wall_adj_edges=wall_adj_edges,
        has_shaft_info=False,
        has_ext_door_info=has_ext_door_info,
    )
    if not (np.isfinite(x).all() and np.isfinite(ea).all()):
        return None
    y_arr = np.array(room_labels, dtype=np.int64)
    return {
        "id": f"tdf_{scene_id}",
        "source": SOURCE_3DFRONT,
        "x": torch.from_numpy(x),
        "edge_index": torch.from_numpy(ei),
        "edge_attr": torch.from_numpy(ea),
        "y": torch.from_numpy(y_arr),
    }


def _process_chunk(names: List[str]) -> List[dict]:
    out: List[dict] = []
    with zipfile.ZipFile(TDF_ZIP, "r") as zf:
        for nm in names:
            try:
                raw = zf.read(nm)
                g = _parse_3dfront_room_graph(raw, Path(nm).stem[:12])
                if g is not None:
                    out.append(g)
            except Exception:
                continue
    return out


def _run_parallel(names: List[str], workers: int) -> List[dict]:
    n_chunks = max(1, workers * 4)
    chunks = [names[i::n_chunks] for i in range(n_chunks) if names[i::n_chunks]]
    out: List[dict] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for part in ex.map(_process_chunk, chunks):
            out.extend(part)
    return out


def _class_counts(graphs: List[dict]) -> Dict[str, int]:
    c = collections.Counter()
    for g in graphs:
        for yi in g["y"].tolist():
            if 0 <= yi < len(ROOM_CLASSES):
                c[ROOM_CLASSES[yi]] += 1
    return dict(c)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--val-ratio", type=float, default=0.10)
    args = ap.parse_args()

    t0 = time.time()
    with zipfile.ZipFile(TDF_ZIP, "r") as zf:
        all_names = sorted(n for n in zf.namelist() if n.endswith(".json") and not Path(n).name.startswith("."))

    rng = random.Random(2026)
    rng.shuffle(all_names)
    n_val = int(round(len(all_names) * args.val_ratio))
    val_names = all_names[:n_val]
    train_names = all_names[n_val:]

    print(f"Parsing Alibaba 3D-FRONT room graphs (train={len(train_names)}, val={len(val_names)})...", flush=True)
    tdf_train = _run_parallel(train_names, args.workers)
    tdf_val = _run_parallel(val_names, args.workers)
    print(f"  Parsed 3D-FRONT -> train={len(tdf_train)}, val={len(tdf_val)} ({time.time()-t0:.1f}s)", flush=True)
    print("  3D-FRONT train class counts:", _class_counts(tdf_train), flush=True)
    print("  3D-FRONT val   class counts:", _class_counts(tdf_val), flush=True)

    base_tr = torch.load(os.path.join(OUT_DIR, "rooms_v03_train.pt"), weights_only=False)
    base_va = torch.load(os.path.join(OUT_DIR, "rooms_v03_val.pt"), weights_only=False)
    room_train = base_tr + tdf_train
    room_val = base_va + tdf_val

    out_tr = os.path.join(OUT_DIR, "rooms_v04_train.pt")
    out_va = os.path.join(OUT_DIR, "rooms_v04_val.pt")
    torch.save(room_train, out_tr)
    torch.save(room_val, out_va)
    print(
        f"Saved rooms_v04 (train={len(room_train)}, val={len(room_val)}) -> "
        f"{os.path.getsize(out_tr)/1e6:.1f} MB / {os.path.getsize(out_va)/1e6:.1f} MB in {time.time()-t0:.1f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
