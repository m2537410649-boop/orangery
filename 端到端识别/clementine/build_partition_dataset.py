"""Build Clementine v02 Opening Cut/Merge dataset from ResPlan, CubiCasa5K, and MSD.

Crucial design:
  - Strips 80% of doors from walls (leaving real open doorways & wide balcony/hallway openings)
  - Runs the EXACT SAME `decompose_atomic_cells()` used at CAD inference time
  - Labels every candidate virtual opening edge (u, v) using ground-truth room membership:
      y_cut = 0 (MERGE) if cells u & v belong to the SAME real room
      y_cut = 1 (CUT)   if cells u & v belong to DIFFERENT real rooms
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from typing import Dict, List, Optional, Tuple

import numpy as np
import pyarrow.parquet as pq
import torch
from shapely import wkt
from shapely.geometry import LineString, Point, Polygon

from clementine.cells import decompose_atomic_cells

BASE_DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "数据")
OUT_DIR = os.path.join(BASE_DATA, "clementine")
SOURCE_IDS = {"msd": 0, "resplan": 1, "cubicasa5k": 2}


def _carve_wall_openings(
    start: Tuple[float, float],
    end: Tuple[float, float],
    openings: List[dict],
    scale: float,
    keep_doors: bool,
) -> Tuple[List[LineString], List[LineString], List[LineString]]:
    """Split a wall segment by its door/window openings into wall_lines, window_lines, door_lines (meters)."""
    x1, y1 = start[0] * scale, start[1] * scale
    x2, y2 = end[0] * scale, end[1] * scale
    wlen = math.hypot(x2 - x1, y2 - y1)
    if wlen < 0.05:
        return [], [], []
    ux, uy = (x2 - x1) / wlen, (y2 - y1) / wlen

    intervals: List[Tuple[float, float, str]] = []
    for o in openings:
        otype = o.get("type")
        if otype not in ("door", "window"):
            continue
        ow = float(o.get("width") or 0.0) * scale
        c = o.get("center")
        if ow < 0.25 or not c:
            continue
        cx, cy = c[0] * scale, c[1] * scale
        t = (cx - x1) * ux + (cy - y1) * uy
        a = max(0.0, t - ow * 0.5)
        b = min(wlen, t + ow * 0.5)
        if b - a >= 0.20:
            intervals.append((a, b, otype))

    if not intervals:
        return [LineString([(x1, y1), (x2, y2)])], [], []

    intervals.sort(key=lambda z: z[0])
    walls: List[LineString] = []
    wins: List[LineString] = []
    doors: List[LineString] = []

    cursor = 0.0
    for a, b, otype in intervals:
        if a - cursor >= 0.08:
            walls.append(LineString([(x1 + ux * cursor, y1 + uy * cursor), (x1 + ux * a, y1 + uy * a)]))
        seg = LineString([(x1 + ux * a, y1 + uy * a), (x1 + ux * b, y1 + uy * b)])
        if otype == "window":
            wins.append(seg)
        elif otype == "door" and keep_doors:
            doors.append(seg)
        cursor = max(cursor, b)
    if wlen - cursor >= 0.08:
        walls.append(LineString([(x1 + ux * cursor, y1 + uy * cursor), (x2, y2)]))

    return walls, wins, doors


def _match_cells_to_gt(cells: List[Polygon], gt_rooms: List[Polygon]) -> List[int]:
    gt_ids = []
    for c in cells:
        ca = max(c.area, 1e-6)
        best_r = -1
        best_ov = 0.0
        for ri, rp in enumerate(gt_rooms):
            if c.bounds[2] < rp.bounds[0] or rp.bounds[2] < c.bounds[0] or c.bounds[3] < rp.bounds[1] or rp.bounds[3] < c.bounds[1]:
                continue
            ov = c.intersection(rp).area / ca
            if ov > best_ov:
                best_ov = ov
                best_r = ri
        gt_ids.append(best_r if best_ov >= 0.50 else -1)
    return gt_ids


def _pack_cell_graph(
    sample_id: str,
    source: str,
    wall_lines: List[LineString],
    win_lines: List[LineString],
    door_lines: List[LineString],
    flue_lines: List[LineString],
    gt_rooms: List[Polygon],
) -> Optional[dict]:
    out = decompose_atomic_cells(wall_lines, win_lines, door_lines, flue_lines)
    cells = out["cells"]
    cand_pairs = out["cand_pairs"]
    if len(cells) < 2 or not cand_pairs:
        return None

    gt_ids = _match_cells_to_gt(cells, gt_rooms)
    cand_uv = []
    cand_eidx = []
    cand_y = []
    for cp, (e_uv, e_vu) in zip(cand_pairs, out["cand_edge_indices"]):
        u, v = cp["u"], cp["v"]
        gu, gv = gt_ids[u], gt_ids[v]
        if gu < 0 or gv < 0:
            continue
        cand_uv.append((u, v))
        cand_eidx.append((e_uv, e_vu))
        cand_y.append(0 if gu == gv else 1)  # 0=MERGE, 1=CUT

    if not cand_y:
        return None
    if not (np.isfinite(out["x_cell"]).all() and np.isfinite(out["edge_attr"]).all()):
        return None

    return {
        "id": sample_id,
        "source": SOURCE_IDS[source],
        "x": torch.from_numpy(out["x_cell"]),
        "edge_index": torch.from_numpy(out["edge_index"]),
        "edge_attr": torch.from_numpy(out["edge_attr"]),
        "cand_uv": torch.tensor(cand_uv, dtype=torch.long),
        "cand_eidx": torch.tensor(cand_eidx, dtype=torch.long),
        "y_cut": torch.tensor(cand_y, dtype=torch.float32),
    }


def _process_wall_first_chunk(args: Tuple[List[str], str, int]) -> List[dict]:
    lines, source, seed = args
    rng = random.Random(seed)
    samples: List[dict] = []
    for idx, line in enumerate(lines):
        d = json.loads(line)
        gt = d.get("gt") or {}
        walls_raw = gt.get("walls") or []
        rooms_raw = gt.get("rooms") or []
        if len(rooms_raw) < 2 or not walls_raw:
            continue

        door_ws = [float(o["width"]) for w in walls_raw for o in (w.get("openings") or []) if o.get("type") == "door" and float(o.get("width") or 0) > 4.0]
        wall_ts = [float(w["thickness"]) for w in walls_raw if float(w.get("thickness") or 0) > 1.0]
        if door_ws:
            scale = 0.88 / statistics.median(door_ws)
        elif wall_ts:
            scale = 0.16 / statistics.median(wall_ts)
        else:
            continue

        gt_rooms: List[Polygon] = []
        for r in rooms_raw:
            pts = r.get("polygon") or []
            if len(pts) < 3:
                continue
            p = Polygon([(p0[0] * scale, p0[1] * scale) for p0 in pts])
            if not p.is_valid:
                p = p.buffer(0)
            if p.geom_type == "MultiPolygon":
                p = max(p.geoms, key=lambda g: g.area)
            if p.geom_type == "Polygon" and 0.4 <= p.area <= 250.0:
                gt_rooms.append(p)
        if len(gt_rooms) < 2:
            continue

        # 80% strip ALL doors to simulate bare Chinese survey plans full of open doorways!
        keep_doors = rng.random() < 0.20
        w_lines: List[LineString] = []
        win_lines: List[LineString] = []
        d_lines: List[LineString] = []
        for w in walls_raw:
            wl, wnl, dl = _carve_wall_openings(w["start"], w["end"], w.get("openings") or [], scale, keep_doors)
            w_lines.extend(wl)
            win_lines.extend(wnl)
            d_lines.extend(dl)

        pack = _pack_cell_graph(f"{source}_{d.get('id', idx)}", source, w_lines, win_lines, d_lines, [], gt_rooms)
        if pack is not None:
            samples.append(pack)
    return samples


def _poly_to_centerline(poly: Polygon) -> Optional[LineString]:
    try:
        rc = list(poly.minimum_rotated_rectangle.exterior.coords)
        if len(rc) < 4:
            return None
        e1 = math.hypot(rc[1][0] - rc[0][0], rc[1][1] - rc[0][1])
        e2 = math.hypot(rc[2][0] - rc[1][0], rc[2][1] - rc[1][1])
        if max(e1, e2) < 0.12:
            return None
        if e1 >= e2:
            m1 = ((rc[0][0] + rc[3][0]) * 0.5, (rc[0][1] + rc[3][1]) * 0.5)
            m2 = ((rc[1][0] + rc[2][0]) * 0.5, (rc[1][1] + rc[2][1]) * 0.5)
        else:
            m1 = ((rc[0][0] + rc[1][0]) * 0.5, (rc[0][1] + rc[1][1]) * 0.5)
            m2 = ((rc[2][0] + rc[3][0]) * 0.5, (rc[2][1] + rc[3][1]) * 0.5)
        return LineString([m1, m2])
    except Exception:
        return None


def _process_msd_chunk(args: Tuple[List[Tuple[str, List[Tuple[str, str, str]]]], int]) -> List[dict]:
    apt_items, seed = args
    rng = random.Random(seed)
    valid_rooms = {
        "LIVING_ROOM", "LIVING_DINING", "DINING",
        "BEDROOM", "ROOM", "BATHROOM", "KITCHEN", "KITCHEN_DINING",
        "BALCONY", "TERRACE", "CORRIDOR", "CORRIDORS_AND_HALLS", "STOREROOM",
    }
    samples: List[dict] = []
    for aid, rows in apt_items:
        gt_rooms: List[Polygon] = []
        w_lines: List[LineString] = []
        win_lines: List[LineString] = []
        d_lines: List[LineString] = []
        flue_lines: List[LineString] = []
        keep_doors = rng.random() < 0.20

        for et, est, g_wkt in rows:
            try:
                geom = wkt.loads(g_wkt)
            except Exception:
                continue
            if et == "area" and est in valid_rooms:
                if not geom.is_valid:
                    geom = geom.buffer(0)
                if geom.geom_type == "MultiPolygon":
                    geom = max(geom.geoms, key=lambda g: g.area)
                if geom.geom_type == "Polygon" and 0.4 <= geom.area <= 250.0:
                    gt_rooms.append(geom)
            elif est in ("WALL", "COLUMN"):
                if geom.geom_type == "Polygon":
                    cl = _poly_to_centerline(geom)
                    if cl is not None:
                        w_lines.append(cl)
                elif geom.geom_type == "LineString" and geom.length >= 0.12:
                    w_lines.append(geom)
            elif est == "WINDOW":
                cl = _poly_to_centerline(geom) if geom.geom_type == "Polygon" else (geom if geom.geom_type == "LineString" else None)
                if cl is not None:
                    win_lines.append(cl)
            elif est in ("DOOR", "ENTRANCE_DOOR") and keep_doors:
                cl = _poly_to_centerline(geom) if geom.geom_type == "Polygon" else (geom if geom.geom_type == "LineString" else None)
                if cl is not None:
                    d_lines.append(cl)
            elif est == "SHAFT":
                if geom.geom_type == "Polygon":
                    c = list(geom.exterior.coords)
                    if len(c) >= 4:
                        flue_lines.append(LineString([c[0], c[len(c) // 2]]))

        if len(gt_rooms) < 2 or len(w_lines) < 4:
            continue
        pack = _pack_cell_graph(f"msd_{aid[:12]}", "msd", w_lines, win_lines, d_lines, flue_lines, gt_rooms)
        if pack is not None:
            samples.append(pack)
    return samples


def _load_jsonl_subset(path: str, limit: int, seed: int) -> List[str]:
    with open(path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    rng = random.Random(seed)
    rng.shuffle(lines)
    return lines[:limit] if limit > 0 else lines


def _load_msd_subset(parquet_path: str, limit: int, seed: int) -> List[Tuple[str, List[Tuple[str, str, str]]]]:
    t = pq.read_table(parquet_path, columns=["apartment_id", "entity_type", "entity_subtype", "geom"])
    grouped: Dict[str, List[Tuple[str, str, str]]] = collections.defaultdict(list)
    for aid, et, est, g in zip(
        t["apartment_id"].to_pylist(),
        t["entity_type"].to_pylist(),
        t["entity_subtype"].to_pylist(),
        t["geom"].to_pylist(),
    ):
        if aid and g:
            grouped[aid].append((et, est, g))
    items = list(grouped.items())
    rng = random.Random(seed)
    rng.shuffle(items)
    return items[:limit] if limit > 0 else items


def _run_parallel(fn, data_list, workers: int, extra_args=()):
    if not data_list:
        return []
    n_chunks = max(1, workers * 4)
    chunks = [data_list[i::n_chunks] for i in range(n_chunks) if data_list[i::n_chunks]]
    tasks = [(ch, *extra_args, 100 + idx) for idx, ch in enumerate(chunks)]
    out: List[dict] = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for res in ex.map(fn, tasks):
            out.extend(res)
    return out


def _stats(tag: str, samples: List[dict]) -> None:
    n_edges = sum(int(s["y_cut"].numel()) for s in samples)
    n_cut = sum(int((s["y_cut"] > 0.5).sum().item()) for s in samples)
    n_merge = n_edges - n_cut
    by_src = collections.Counter(s["source"] for s in samples)
    inv = {v: k for k, v in SOURCE_IDS.items()}
    print(
        f"[{tag}] plans={len(samples)}, cand_edges={n_edges} "
        f"(CUT={n_cut} [{100*n_cut/max(1,n_edges):.1f}%], MERGE={n_merge} [{100*n_merge/max(1,n_edges):.1f}%]) "
        f"sources={ {inv[k]: v for k, v in by_src.items()} }"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--resplan-train", type=int, default=3500)
    ap.add_argument("--resplan-val", type=int, default=400)
    ap.add_argument("--cc-train", type=int, default=2600)
    ap.add_argument("--cc-val", type=int, default=280)
    ap.add_argument("--msd-train", type=int, default=3500)
    ap.add_argument("--msd-val", type=int, default=400)
    args = ap.parse_args()

    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)
    train_s, val_s = [], []

    print("1/3 ResPlan open-doorway cell graphs...")
    train_s.extend(_run_parallel(_process_wall_first_chunk, _load_jsonl_subset(os.path.join(BASE_DATA, "resplan/train.jsonl"), args.resplan_train, 11), args.workers, ("resplan",)))
    val_s.extend(_run_parallel(_process_wall_first_chunk, _load_jsonl_subset(os.path.join(BASE_DATA, "resplan/val.jsonl"), args.resplan_val, 12), args.workers, ("resplan",)))

    print("2/3 CubiCasa5K open-doorway cell graphs...")
    train_s.extend(_run_parallel(_process_wall_first_chunk, _load_jsonl_subset(os.path.join(BASE_DATA, "cubicasa5k/train.jsonl"), args.cc_train, 21), args.workers, ("cubicasa5k",)))
    val_s.extend(_run_parallel(_process_wall_first_chunk, _load_jsonl_subset(os.path.join(BASE_DATA, "cubicasa5k/val.jsonl"), args.cc_val, 22), args.workers, ("cubicasa5k",)))

    print("3/3 MSD open-doorway cell graphs...")
    train_s.extend(_run_parallel(_process_msd_chunk, _load_msd_subset(os.path.join(BASE_DATA, "msd/geometries/train-00000-of-00001.parquet"), args.msd_train, 31), args.workers))
    val_s.extend(_run_parallel(_process_msd_chunk, _load_msd_subset(os.path.join(BASE_DATA, "msd/geometries/test-00000-of-00001.parquet"), args.msd_val, 32), args.workers))

    _stats("TRAIN", train_s)
    _stats("VAL", val_s)

    tp = os.path.join(OUT_DIR, "partition_train.pt")
    vp = os.path.join(OUT_DIR, "partition_val.pt")
    torch.save(train_s, tp)
    torch.save(val_s, vp)
    print(f"Saved -> {tp} ({os.path.getsize(tp)/1e6:.1f} MB), {vp} ({os.path.getsize(vp)/1e6:.1f} MB) in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
