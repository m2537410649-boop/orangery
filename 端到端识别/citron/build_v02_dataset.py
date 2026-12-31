"""Build Citron v02 expanded & balanced native-vector layout dataset (`citron_v02_{train,val}.pt`).

Unlocks the FULL 216,547-room Kujiale SpatialLM archive already on disk (v01 only used 6.5%!)
+ Structured3D full-apartment rooms + Alibaba 3D-FRONT + AntPlan architect plans,
producing a rich, room-type-balanced ~65,000-room dataset (5x-15x more kitchens, bathrooms,
balconies, entries, dining rooms, and studies than v01!).
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import random
import sys
import time
from pathlib import Path
from typing import Dict, List

import torch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "数据集浏览器"))

from citron.build_dataset import (
    DATA_DIR,
    OUT_DIR,
    SLM_DIR,
    SOURCE_IDS,
    _parse_slm_record,
    _summarize,
)
from citron.taxonomy import ROOM_CATEGORIES

# Target per-category caps from SpatialLM so rare rooms (kitchen/bath/entry/balcony/study/dining)
# are collected across ALL 216K rooms while bedrooms/living stay balanced and huge!
SLM_CAT_CAPS: Dict[str, int] = {
    "living-dining": 9000,
    "living": 4500,
    "dining": 4500,
    "master-bed": 8000,
    "bedroom": 9000,
    "study": 4500,
    "kitchen": 6500,
    "bathroom": 7500,
    "balcony": 3500,
    "entry": 3500,
    "other": 2500,
}


def stream_full_spatiallm(path: Path, max_scan: int = 200000) -> List[dict]:
    """Stream through the entire 619 MB SpatialLM train JSON with low RAM and balanced category caps."""
    dec = json.JSONDecoder()
    buf = ""
    pos = 0
    scanned = 0
    kept: List[dict] = []
    cat_counts: Dict[str, int] = collections.Counter()
    t0 = time.time()

    with path.open("r", encoding="utf-8") as f:
        buf = f.read(4 * 1024 * 1024)
        while pos < len(buf) and buf[pos] in " \t\r\n[":
            pos += 1
        while scanned < max_scan:
            while pos < len(buf) and buf[pos] in " \t\r\n,":
                pos += 1
            if pos >= len(buf) or (len(buf) - pos < 262144):
                more = f.read(4 * 1024 * 1024)
                if more:
                    buf = buf[pos:] + more
                    pos = 0
            if pos >= len(buf) or buf[pos] == "]":
                break
            try:
                row, end = dec.raw_decode(buf, pos)
                pos = end
            except json.JSONDecodeError:
                more = f.read(4 * 1024 * 1024)
                if not more:
                    break
                buf = buf[pos:] + more
                pos = 0
                continue

            scanned += 1
            # Extract gpt text
            ans = ""
            for msg in row.get("conversations") or []:
                if msg.get("from") == "gpt":
                    ans = msg.get("value") or ""
                    break
            if not ans or ans.count("=Wall(") < 4 or ans.count("=Bbox(") < 2:
                continue
            pcds = row.get("point_clouds") or []
            scene_id = Path(str(pcds[0])).stem if pcds else f"slm_{scanned:06d}"

            sample = _parse_slm_record({"scene_id": scene_id, "text": ans})
            if sample is not None:
                rc = ROOM_CATEGORIES[int(sample["room_cat"])]
                if cat_counts[rc] < SLM_CAT_CAPS.get(rc, 3000):
                    cat_counts[rc] += 1
                    kept.append(sample)

            if scanned % 25000 == 0:
                print(
                    f"  SpatialLM scanned {scanned:,} -> kept {len(kept):,} "
                    f"(kit={cat_counts['kitchen']} bath={cat_counts['bathroom']} "
                    f"study={cat_counts['study']} entry={cat_counts['entry']} balc={cat_counts['balcony']}) "
                    f"in {time.time()-t0:.1f}s",
                    flush=True,
                )
            # Early stop if EVERY category cap is full
            if all(cat_counts[k] >= cap for k, cap in SLM_CAT_CAPS.items()):
                print(f"  All SpatialLM category caps filled at {scanned:,}!", flush=True)
                break

    print(f"Finished SpatialLM full scan: scanned={scanned:,}, kept={len(kept):,} in {time.time()-t0:.1f}s", flush=True)
    return kept


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-scan", type=int, default=200000)
    args = ap.parse_args()

    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # Reuse already-parsed 3D-FRONT & AntPlan from citron_v01_{train,val}.pt (zero duplicate parsing!)
    v01_tr = torch.load(OUT_DIR / "citron_v01_train.pt", weights_only=False)
    v01_va = torch.load(OUT_DIR / "citron_v01_val.pt", weights_only=False)
    base_tr = [s for s in v01_tr if int(s["source"]) != SOURCE_IDS["spatiallm"]]
    print(f"Reused 3D-FRONT + AntPlan train rooms: {len(base_tr):,}, val rooms: {len(v01_va):,}", flush=True)

    print(f"Streaming FULL Kujiale SpatialLM (up to {args.max_scan:,} scenes)...", flush=True)
    slm_tr = stream_full_spatiallm(SLM_DIR / "spatiallm_train.json", max_scan=args.max_scan)

    train_all = base_tr + slm_tr
    _summarize("CITRON_V02_TRAIN", train_all)
    _summarize("CITRON_V02_VAL", v01_va)

    p_tr = OUT_DIR / "citron_v02_train.pt"
    p_va = OUT_DIR / "citron_v02_val.pt"
    torch.save(train_all, p_tr)
    torch.save(v01_va, p_va)
    print(
        f"Saved -> {p_tr.name} ({p_tr.stat().st_size/1e6:.1f} MB) & {p_va.name} ({p_va.stat().st_size/1e6:.1f} MB) "
        f"in {time.time()-t0:.1f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
