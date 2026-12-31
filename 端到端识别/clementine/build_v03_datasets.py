"""Build Clementine v03 datasets:
  1. Opening Cut/Merge dataset (`partition_v03_{train,val}.pt`):
       - Chinese RPLAN-CN (7,000 train / 700 val, realistic 0.85m doors + 1.5-3.2m wide openings, 85% door-less)
       - MSD (8,000 train / 800 val, real wide openings >1.5m = 51.6%)
       - CubiCasa5K (1,200 train / 180 val)
       - ResPlan EXCLUDED from partition training (only 1.6% wide openings, poisoned wide-opening CUT recall!)
  2. Room-GNN Naming dataset (`rooms_v03_{train,val}.pt`):
       - Existing MSD + ResPlan + CubiCasa5K + 10,000 Chinese RPLAN-CN plans (1,000 val)
"""

from __future__ import annotations

import argparse
import collections
import os
import random
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from typing import Dict, List, Tuple

import numpy as np
import torch
from PIL import Image

from clementine.build_partition_dataset import (
    _load_jsonl_subset,
    _load_msd_subset,
    _pack_cell_graph,
    _process_msd_chunk,
    _process_wall_first_chunk,
    _run_parallel,
)
from clementine.rplan_cn_loader import parse_rplan_cn_image
from clementine.taxonomy import IGNORE_LABEL, ROOM_CLASSES, compute_room_graph_features

BASE_DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "数据")
OUT_DIR = os.path.join(BASE_DATA, "clementine")
RPLAN_ZIP = os.path.join(BASE_DATA, "rplan_cn/processed_dataset.zip")
SOURCE_IDS = {"msd": 0, "resplan": 1, "cubicasa5k": 2, "rplan_cn": 3}


def _process_rplan_chunk(args: Tuple[List[str], bool, bool, int]) -> Tuple[List[dict], List[dict]]:
    names, do_partition, do_rooms, seed = args
    rng = random.Random(seed)
    part_out: List[dict] = []
    room_out: List[dict] = []

    with zipfile.ZipFile(RPLAN_ZIP) as z:
        for nm in names:
            try:
                arr = np.array(Image.open(z.open(nm)))
            except Exception:
                continue
            keep_doors = rng.random() < 0.15
            parsed = parse_rplan_cn_image(arr, rng, keep_doors=keep_doors)
            if not parsed:
                continue

            pid = os.path.splitext(os.path.basename(nm))[0]

            if do_partition:
                pack = _pack_cell_graph(
                    f"rplancn_{pid}",
                    "msd",  # temporary placeholder, overwritten below to source=3
                    parsed["wall_lines"],
                    parsed["window_lines"],
                    parsed["door_lines"],
                    [],
                    parsed["gt_rooms"],
                )
                if pack is not None:
                    pack["source"] = SOURCE_IDS["rplan_cn"]
                    part_out.append(pack)

            if do_rooms:
                n = len(parsed["gt_rooms"])
                x, ei, ea = compute_room_graph_features(
                    room_polys=parsed["gt_rooms"],
                    ext_wall_lens=parsed["ext_wall_lens"],
                    win_counts=parsed["win_counts"],
                    win_total_lens=parsed["win_total_lens"],
                    has_ext_door=[False] * n,
                    shaft_counts=[0] * n,
                    door_edges=parsed["door_edges"],
                    wall_adj_edges=parsed["wall_adj_edges"],
                    has_shaft_info=False,
                    has_ext_door_info=False,
                )
                y_arr = np.array(parsed["gt_labels"], dtype=np.int64)
                if n >= 3 and np.isfinite(x).all() and np.isfinite(ea).all():
                    room_out.append({
                        "id": f"rplancn_{pid}",
                        "source": SOURCE_IDS["rplan_cn"],
                        "x": torch.from_numpy(x),
                        "edge_index": torch.from_numpy(ei),
                        "edge_attr": torch.from_numpy(ea),
                        "y": torch.from_numpy(y_arr),
                    })
    return part_out, room_out


def _run_rplan_parallel(names: List[str], do_partition: bool, do_rooms: bool, workers: int, seed_base: int):
    n_chunks = max(1, workers * 4)
    chunks = [names[i::n_chunks] for i in range(n_chunks) if names[i::n_chunks]]
    tasks = [(ch, do_partition, do_rooms, seed_base + idx) for idx, ch in enumerate(chunks)]
    parts, rooms = [], []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for p_res, r_res in ex.map(_process_rplan_chunk, tasks):
            parts.extend(p_res)
            rooms.extend(r_res)
    return parts, rooms


def _print_part_stats(tag: str, samples: List[dict]) -> None:
    inv = {v: k for k, v in SOURCE_IDS.items()}
    by_s = collections.defaultdict(lambda: [[], []])
    for g in samples:
        ea = g["edge_attr"]
        eidx = g["cand_eidx"][:, 0]
        slens = (torch.exp(ea[eidx, 2]) - 0.2).numpy()
        ys = g["y_cut"].numpy()
        s = g["source"]
        for sl, yi in zip(slens, ys):
            by_s[s][1 if yi > 0.5 else 0].append(sl)
    tot_cut = sum(len(v[1]) for v in by_s.values())
    tot_mrg = sum(len(v[0]) for v in by_s.values())
    print(f"[{tag}] plans={len(samples)}, CUT={tot_cut} ({100*tot_cut/max(1,tot_cut+tot_mrg):.1f}%), MERGE={tot_mrg}")
    for s, (ml, cl) in sorted(by_s.items()):
        ca = np.array(cl) if cl else np.array([0.0])
        print(f"  {inv[s]:10s}: CUT={len(cl):5d} (>1.5m: {100*(ca>1.5).mean():4.1f}%) | MERGE={len(ml):5d}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--rplan-train", type=int, default=7500)
    ap.add_argument("--rplan-val", type=int, default=750)
    ap.add_argument("--msd-train", type=int, default=8000)
    ap.add_argument("--msd-val", type=int, default=800)
    ap.add_argument("--cc-train", type=int, default=1200)
    ap.add_argument("--cc-val", type=int, default=180)
    args = ap.parse_args()

    t0 = time.time()
    os.makedirs(OUT_DIR, exist_ok=True)

    with zipfile.ZipFile(RPLAN_ZIP) as z:
        all_rplan = sorted(n for n in z.namelist() if n.endswith(".png") and "__MACOSX" not in n)
    rng = random.Random(2026)
    rng.shuffle(all_rplan)
    rp_val_names = all_rplan[: args.rplan_val]
    rp_train_names = all_rplan[args.rplan_val : args.rplan_val + args.rplan_train]

    print(f"1/3 Parsing Chinese RPLAN-CN (train={len(rp_train_names)}, val={len(rp_val_names)})...")
    rp_part_tr, rp_room_tr = _run_rplan_parallel(rp_train_names, True, True, args.workers, 100)
    rp_part_va, rp_room_va = _run_rplan_parallel(rp_val_names, True, True, args.workers, 500)
    print(f"  RPLAN-CN -> part train={len(rp_part_tr)} val={len(rp_part_va)} | room train={len(rp_room_tr)} val={len(rp_room_va)}")

    print(f"2/3 Parsing MSD wide-opening plans (train={args.msd_train}, val={args.msd_val})...")
    msd_tr = _run_parallel(_process_msd_chunk, _load_msd_subset(os.path.join(BASE_DATA, "msd/geometries/train-00000-of-00001.parquet"), args.msd_train, 31), args.workers)
    msd_va = _run_parallel(_process_msd_chunk, _load_msd_subset(os.path.join(BASE_DATA, "msd/geometries/test-00000-of-00001.parquet"), args.msd_val, 32), args.workers)

    print(f"3/3 Parsing CubiCasa5K (train={args.cc_train}, val={args.cc_val})...")
    cc_tr = _run_parallel(_process_wall_first_chunk, _load_jsonl_subset(os.path.join(BASE_DATA, "cubicasa5k/train.jsonl"), args.cc_train, 21), args.workers, ("cubicasa5k",))
    cc_va = _run_parallel(_process_wall_first_chunk, _load_jsonl_subset(os.path.join(BASE_DATA, "cubicasa5k/val.jsonl"), args.cc_val, 22), args.workers, ("cubicasa5k",))

    part_train = rp_part_tr + msd_tr + cc_tr
    part_val = rp_part_va + msd_va + cc_va
    _print_part_stats("PART_V03_TRAIN", part_train)
    _print_part_stats("PART_V03_VAL", part_val)

    pt_tr = os.path.join(OUT_DIR, "partition_v03_train.pt")
    pt_va = os.path.join(OUT_DIR, "partition_v03_val.pt")
    torch.save(part_train, pt_tr)
    torch.save(part_val, pt_va)
    print(f"Saved partition v03 -> {os.path.getsize(pt_tr)/1e6:.1f} MB / {os.path.getsize(pt_va)/1e6:.1f} MB")

    # Also build Room-GNN v03 dataset combining existing MSD+ResPlan+CubiCasa5K with Chinese RPLAN-CN!
    base_room_tr = torch.load(os.path.join(OUT_DIR, "train.pt"), weights_only=False)
    base_room_va = torch.load(os.path.join(OUT_DIR, "val.pt"), weights_only=False)
    room_train = base_room_tr + rp_room_tr
    room_val = base_room_va + rp_room_va
    rt_tr = os.path.join(OUT_DIR, "rooms_v03_train.pt")
    rt_va = os.path.join(OUT_DIR, "rooms_v03_val.pt")
    torch.save(room_train, rt_tr)
    torch.save(room_val, rt_va)
    print(f"Saved rooms v03 (train={len(room_train)}, val={len(room_val)}) -> {os.path.getsize(rt_tr)/1e6:.1f} MB in {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
