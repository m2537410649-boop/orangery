"""Build unified room-graph training & validation datasets for Clementine (2nd Citrus Model).

Clean, verified whole-apartment vector sources:
  - MSD (CC BY 4.0, real Swiss apartments in meters, with SHAFT & ENTRANCE_DOOR)
  - ResPlan (CC BY 4.0 / MIT, 16,998 watertight residential plans)
  - CubiCasa5K skv4 (3,942 residential plans with CORRIDOR / FOYER / WIC / STORE / UTILITY / BALCONY)

Output:
  端到端识别/数据/clementine/{train,val}.pt
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import statistics
import time
from typing import Dict, List, Optional, Tuple

import numpy as np
import pyarrow.parquet as pq
import torch
from shapely import wkt
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from clementine.taxonomy import (
    IGNORE_LABEL,
    ROOM_CLASSES,
    compute_room_graph_features,
    map_source_label,
)

SOURCE_IDS = {"msd": 0, "resplan": 1, "cubicasa5k": 2}
BASE_DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "数据")
OUT_DIR = os.path.join(BASE_DATA, "clementine")


def _clean_poly(poly: Polygon) -> Optional[Polygon]:
    if poly is None or poly.is_empty:
        return None
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.geom_type == "MultiPolygon":
        poly = max(poly.geoms, key=lambda g: g.area)
    if poly.geom_type != "Polygon" or poly.area < 0.25:
        return None
    return poly


def _pack_sample(
    sample_id: str,
    source: str,
    x: np.ndarray,
    edge_index: np.ndarray,
    edge_attr: np.ndarray,
    y: List[int],
) -> Optional[dict]:
    y_arr = np.array(y, dtype=np.int64)
    # Require at least 2 rooms and at least 2 valid labeled rooms
    if len(y_arr) < 2 or int((y_arr != IGNORE_LABEL).sum()) < 2:
        return None
    if not (np.isfinite(x).all() and np.isfinite(edge_attr).all()):
        return None
    return {
        "id": sample_id,
        "source": SOURCE_IDS[source],
        "x": torch.from_numpy(x),
        "edge_index": torch.from_numpy(edge_index),
        "edge_attr": torch.from_numpy(edge_attr),
        "y": torch.from_numpy(y_arr),
    }


def _build_wall_first_jsonl(
    jsonl_path: str,
    source: str,
    max_plans: int = 0,
) -> List[dict]:
    """Parse ResPlan or CubiCasa5K wall-first JSONL into room graphs (calibrated to meters)."""
    samples: List[dict] = []
    skipped = 0
    with open(jsonl_path, "r", encoding="utf-8") as f:
        for idx, line in enumerate(f):
            if max_plans > 0 and idx >= max_plans:
                break
            d = json.loads(line)
            gt = d.get("gt") or {}
            walls = gt.get("walls") or []
            rooms = gt.get("rooms") or []
            if len(rooms) < 2 or not walls:
                skipped += 1
                continue

            # Calibrate pixel coordinates to meters via median door width (~0.88 m)
            door_ws = []
            wall_ts = []
            for w in walls:
                t = float(w.get("thickness") or 0.0)
                if t > 1.0:
                    wall_ts.append(t)
                for o in w.get("openings") or []:
                    if o.get("type") == "door" and float(o.get("width") or 0.0) > 4.0:
                        door_ws.append(float(o["width"]))

            if door_ws:
                scale = 0.88 / statistics.median(door_ws)
            elif wall_ts:
                scale = 0.16 / statistics.median(wall_ts)
            else:
                skipped += 1
                continue

            # Build scaled room polygons
            room_polys: List[Polygon] = []
            room_labels: List[int] = []
            room_wall_sets: List[set] = []
            for r in rooms:
                raw_pts = r.get("polygon") or []
                if len(raw_pts) < 3:
                    continue
                pts_m = [(float(p[0]) * scale, float(p[1]) * scale) for p in raw_pts]
                poly = _clean_poly(Polygon(pts_m))
                if poly is None or poly.area > 250.0:
                    continue
                room_polys.append(poly)
                room_labels.append(map_source_label(r.get("label"), source))
                room_wall_sets.append(set(r.get("walls") or []))

            n = len(room_polys)
            if n < 2:
                skipped += 1
                continue
            total_area = sum(p.area for p in room_polys)
            if total_area < 12.0 or total_area > 650.0:
                skipped += 1
                continue

            # Map wall_id -> list of room indices referencing it
            wall_to_rooms: Dict[str, List[int]] = collections.defaultdict(list)
            for ri, wset in enumerate(room_wall_sets):
                for wid in wset:
                    wall_to_rooms[wid].append(ri)

            ext_wall_lens = [0.0] * n
            win_counts = [0] * n
            win_total_lens = [0.0] * n
            has_ext_door = [False] * n
            shaft_counts = [0] * n
            door_edges: Dict[Tuple[int, int], float] = {}
            wall_adj_edges: Dict[Tuple[int, int], float] = {}

            any_ext_door = False
            for w in walls:
                wid = w.get("id")
                rids = wall_to_rooms.get(wid, [])
                if not rids:
                    continue
                s = w["start"]
                e = w["end"]
                wlen = math.hypot((e[0] - s[0]) * scale, (e[1] - s[1]) * scale)
                is_ext = (w.get("type") == "exterior") or (len(rids) == 1)
                openings = w.get("openings") or []

                if len(rids) == 1:
                    ri = rids[0]
                    if is_ext:
                        ext_wall_lens[ri] += wlen
                    for o in openings:
                        otype = o.get("type")
                        ow = float(o.get("width") or 0.0) * scale
                        if otype == "window":
                            win_counts[ri] += 1
                            win_total_lens[ri] += max(0.3, ow)
                        elif otype == "door" and is_ext:
                            has_ext_door[ri] = True
                            any_ext_door = True
                else:
                    # Pairwise shared wall between rooms referencing this wall
                    for a_idx in range(len(rids)):
                        for b_idx in range(a_idx + 1, len(rids)):
                            u, v = rids[a_idx], rids[b_idx]
                            key = (u, v) if u < v else (v, u)
                            wall_adj_edges[key] = wall_adj_edges.get(key, 0.0) + wlen
                            for o in openings:
                                if o.get("type") == "door":
                                    ow = max(0.6, float(o.get("width") or 0.0) * scale)
                                    door_edges[key] = max(door_edges.get(key, 0.0), ow)

            x, edge_index, edge_attr = compute_room_graph_features(
                room_polys=room_polys,
                ext_wall_lens=ext_wall_lens,
                win_counts=win_counts,
                win_total_lens=win_total_lens,
                has_ext_door=has_ext_door,
                shaft_counts=shaft_counts,
                door_edges=door_edges,
                wall_adj_edges=wall_adj_edges,
                has_shaft_info=False,
                has_ext_door_info=any_ext_door,
            )
            pack = _pack_sample(f"{source}_{d.get('id', idx)}", source, x, edge_index, edge_attr, room_labels)
            if pack is not None:
                samples.append(pack)
            else:
                skipped += 1

    print(f"  [{source}] {os.path.basename(jsonl_path)} -> kept={len(samples)}, skipped={skipped}")
    return samples


def _opening_span(poly: Polygon) -> float:
    try:
        rect = poly.minimum_rotated_rectangle
        coords = list(rect.exterior.coords)
        if len(coords) >= 4:
            e1 = math.hypot(coords[1][0] - coords[0][0], coords[1][1] - coords[0][1])
            e2 = math.hypot(coords[2][0] - coords[1][0], coords[2][1] - coords[1][1])
            return max(e1, e2)
    except Exception:
        pass
    minx, miny, maxx, maxy = poly.bounds
    return max(maxx - minx, maxy - miny)


def _build_msd_parquet(parquet_path: str, max_apts: int = 0) -> List[dict]:
    """Parse MSD geometries parquet (already in meters) into room graphs."""
    t = pq.read_table(
        parquet_path,
        columns=["apartment_id", "entity_type", "entity_subtype", "geom"],
    )
    apt_ids = t["apartment_id"].to_pylist()
    etypes = t["entity_type"].to_pylist()
    esubtypes = t["entity_subtype"].to_pylist()
    geoms = t["geom"].to_pylist()

    # Group row indices by apartment_id
    grouped: Dict[str, List[Tuple[str, str, str]]] = collections.defaultdict(list)
    for aid, et, est, g in zip(apt_ids, etypes, esubtypes, geoms):
        if not aid or not g:
            continue
        if et in ("area", "opening") or est == "SHAFT":
            grouped[aid].append((et, est, g))

    samples: List[dict] = []
    skipped = 0
    valid_room_subtypes = {
        "LIVING_ROOM", "LIVING_DINING", "DINING",
        "BEDROOM", "ROOM", "BATHROOM", "KITCHEN", "KITCHEN_DINING",
        "BALCONY", "TERRACE", "CORRIDOR", "CORRIDORS_AND_HALLS", "STOREROOM",
    }

    for idx, (aid, items) in enumerate(grouped.items()):
        if max_apts > 0 and idx >= max_apts:
            break

        room_polys: List[Polygon] = []
        room_labels: List[int] = []
        doors: List[Polygon] = []
        ext_doors: List[Polygon] = []
        windows: List[Polygon] = []
        shafts: List[Polygon] = []

        for et, est, g_wkt in items:
            try:
                geom = wkt.loads(g_wkt)
            except Exception:
                continue
            if et == "area" and est in valid_room_subtypes:
                p = _clean_poly(geom)
                if p is not None and p.area <= 250.0:
                    room_polys.append(p)
                    room_labels.append(map_source_label(est, "msd"))
            elif est == "SHAFT":
                if not geom.is_empty:
                    shafts.append(geom)
            elif et == "opening":
                if est == "DOOR":
                    doors.append(geom)
                elif est == "ENTRANCE_DOOR":
                    ext_doors.append(geom)
                elif est == "WINDOW":
                    windows.append(geom)

        n = len(room_polys)
        if n < 2:
            skipped += 1
            continue
        total_area = sum(p.area for p in room_polys)
        if total_area < 12.0 or total_area > 650.0:
            skipped += 1
            continue

        # Precompute buffered polygons & bounds for fast intersection checks
        room_buf_wall = [p.buffer(0.28) for p in room_polys]
        room_buf_open = [p.buffer(0.25) for p in room_polys]
        room_bounds = [b.bounds for b in room_buf_wall]

        # Exterior shell approximation: close interior wall gaps (~0.26m) and take outer boundary
        try:
            apt_hull = unary_union([p.buffer(0.24, join_style=2) for p in room_polys]).buffer(-0.24, join_style=2)
            apt_outer_band = apt_hull.boundary.buffer(0.32)
        except Exception:
            apt_outer_band = None

        ext_wall_lens = [0.0] * n
        for i, p in enumerate(room_polys):
            if apt_outer_band is not None:
                try:
                    ext_wall_lens[i] = float(p.boundary.intersection(apt_outer_band).length)
                except Exception:
                    ext_wall_lens[i] = 0.0

        # Shared-wall adjacency
        wall_adj_edges: Dict[Tuple[int, int], float] = {}
        for i in range(n):
            bx1, by1, bx2, by2 = room_bounds[i]
            for j in range(i + 1, n):
                cx1, cy1, cx2, cy2 = room_bounds[j]
                if bx2 < cx1 or cx2 < bx1 or by2 < cy1 or cy2 < by1:
                    continue
                if room_buf_wall[i].intersects(room_polys[j]):
                    # Estimate shared wall length via intersection of boundary with neighbor buffer
                    try:
                        slen = float(room_polys[i].boundary.intersection(room_buf_wall[j]).length)
                    except Exception:
                        slen = 0.5
                    if slen > 0.15:
                        wall_adj_edges[(i, j)] = slen

        # Interior doors -> door connectivity edges
        door_edges: Dict[Tuple[int, int], float] = {}
        for d_geom in doors:
            db = d_geom.bounds
            hit = []
            for i in range(n):
                bx1, by1, bx2, by2 = room_bounds[i]
                if bx2 < db[0] or db[2] < bx1 or by2 < db[1] or db[3] < by1:
                    continue
                if room_buf_open[i].intersects(d_geom):
                    hit.append(i)
            if len(hit) >= 2:
                dw = max(0.6, _opening_span(d_geom))
                for a_i in range(len(hit)):
                    for b_i in range(a_i + 1, len(hit)):
                        key = (hit[a_i], hit[b_i])
                        door_edges[key] = max(door_edges.get(key, 0.0), dw)
                        if key not in wall_adj_edges:
                            wall_adj_edges[key] = dw

        # Entrance doors
        has_ext_door = [False] * n
        for ed_geom in ext_doors:
            eb = ed_geom.bounds
            for i in range(n):
                bx1, by1, bx2, by2 = room_bounds[i]
                if bx2 < eb[0] or eb[2] < bx1 or by2 < eb[1] or eb[3] < by1:
                    continue
                if room_buf_open[i].intersects(ed_geom):
                    has_ext_door[i] = True

        # Windows
        win_counts = [0] * n
        win_total_lens = [0.0] * n
        for w_geom in windows:
            wb = w_geom.bounds
            wlen = max(0.3, _opening_span(w_geom))
            for i in range(n):
                bx1, by1, bx2, by2 = room_bounds[i]
                if bx2 < wb[0] or wb[2] < bx1 or by2 < wb[1] or wb[3] < by1:
                    continue
                if room_buf_open[i].intersects(w_geom):
                    win_counts[i] += 1
                    win_total_lens[i] += wlen

        # Shafts (flues / plumbing risers)
        shaft_counts = [0] * n
        for s_geom in shafts:
            sb = s_geom.bounds
            for i in range(n):
                bx1, by1, bx2, by2 = room_bounds[i]
                if bx2 < sb[0] or sb[2] < bx1 or by2 < sb[1] or sb[3] < by1:
                    continue
                if room_buf_wall[i].intersects(s_geom):
                    shaft_counts[i] += 1

        x, edge_index, edge_attr = compute_room_graph_features(
            room_polys=room_polys,
            ext_wall_lens=ext_wall_lens,
            win_counts=win_counts,
            win_total_lens=win_total_lens,
            has_ext_door=has_ext_door,
            shaft_counts=shaft_counts,
            door_edges=door_edges,
            wall_adj_edges=wall_adj_edges,
            has_shaft_info=len(shafts) > 0,
            has_ext_door_info=any(has_ext_door),
        )
        pack = _pack_sample(f"msd_{aid[:12]}", "msd", x, edge_index, edge_attr, room_labels)
        if pack is not None:
            samples.append(pack)
        else:
            skipped += 1

    print(f"  [msd] {os.path.basename(parquet_path)} -> kept={len(samples)}, skipped={skipped}")
    return samples


def _summarize(name: str, samples: List[dict]) -> None:
    src_cnt = collections.Counter(s["source"] for s in samples)
    cls_cnt = collections.Counter()
    total_nodes = 0
    for s in samples:
        ys = s["y"].tolist()
        total_nodes += len(ys)
        for y in ys:
            if y != IGNORE_LABEL:
                cls_cnt[ROOM_CLASSES[y]] += 1
    inv_src = {v: k for k, v in SOURCE_IDS.items()}
    print(f"[{name}] plans={len(samples)}, rooms={total_nodes}, by_source={ {inv_src[k]: v for k, v in src_cnt.items()} }")
    print(f"  class counts: {cls_cnt.most_common()}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Clementine room-graph dataset")
    parser.add_argument("--commercial-only", action="store_true", help="Use only CC BY 4.0 sources (MSD + ResPlan)")
    parser.add_argument("--out-dir", default=OUT_DIR)
    args = parser.parse_args()

    t0 = time.time()
    os.makedirs(args.out_dir, exist_ok=True)
    train_samples: List[dict] = []
    val_samples: List[dict] = []

    print("1/3 Building ResPlan (CC BY 4.0 / MIT)...")
    train_samples.extend(_build_wall_first_jsonl(os.path.join(BASE_DATA, "resplan/train.jsonl"), "resplan"))
    val_samples.extend(_build_wall_first_jsonl(os.path.join(BASE_DATA, "resplan/val.jsonl"), "resplan"))

    if not args.commercial_only:
        print("2/3 Building CubiCasa5K skv4...")
        train_samples.extend(_build_wall_first_jsonl(os.path.join(BASE_DATA, "cubicasa5k/train.jsonl"), "cubicasa5k"))
        val_samples.extend(_build_wall_first_jsonl(os.path.join(BASE_DATA, "cubicasa5k/val.jsonl"), "cubicasa5k"))
    else:
        print("2/3 Skipping CubiCasa5K (--commercial-only)")

    print("3/3 Building MSD (CC BY 4.0)...")
    train_samples.extend(_build_msd_parquet(os.path.join(BASE_DATA, "msd/geometries/train-00000-of-00001.parquet")))
    val_samples.extend(_build_msd_parquet(os.path.join(BASE_DATA, "msd/geometries/test-00000-of-00001.parquet")))

    _summarize("TRAIN", train_samples)
    _summarize("VAL", val_samples)

    suffix = "_commercial" if args.commercial_only else ""
    train_out = os.path.join(args.out_dir, f"train{suffix}.pt")
    val_out = os.path.join(args.out_dir, f"val{suffix}.pt")
    torch.save(train_samples, train_out)
    torch.save(val_samples, val_out)
    print(f"Saved -> {train_out} ({os.path.getsize(train_out)/1e6:.1f} MB), {val_out} ({os.path.getsize(val_out)/1e6:.1f} MB) in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
