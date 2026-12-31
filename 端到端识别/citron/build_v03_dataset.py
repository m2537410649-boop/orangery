"""Build Citron v03 HIGH-PURITY, FUNCTIONALLY COMPLETE native-vector layout dataset (`citron_v03_{train,val}.pt`).

Fixes all data-quality root causes identified in v02:
1. Purges cross-room contaminated SpatialLM scenes (e.g. sofas/dining tables inside bathrooms).
2. Removes `"chair" -> "armchair"` spam and enforces per-class sensible caps (<=1 armchair, <=2 nightstands, etc.).
3. Enforces room-type functional completeness across 200K SpatialLM + 3D-FRONT + AntPlan + IL3D (non-3DFRONT):
   - living-dining: sofa + dining set + (tv cabinet or coffee table)
   - living: sofa + tv cabinet + coffee table
   - master-bed / bedroom: bed + wardrobe (+ nightstands/desk)
   - kitchen: counter + (stove/sink/fridge)
   - bathroom: >=2 real sanitary fixtures (toilet/basin/shower/bathtub/washer), zero living/bedroom items
   - balcony / entry / study / dining / storage: clean domain-pure sets
4. Ingests ~5,000+ brand-new non-3DFRONT rooms from IL3D (Synthetic Data + HSSD) covering bathrooms, kitchens,
   balconies/laundries, bedrooms, and offices with verified +Z front orientation.
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import random
import sys
import time
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import torch
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, unary_union

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "数据集浏览器"))

from citron.build_dataset import (
    ANT_DIR,
    DATA_DIR,
    OUT_DIR,
    SLM_DIR,
    TDF_ZIP,
    _pack_room_sample,
    _parse_antplan_all,
    _parse_tdf_chunk,
    _summarize,
)
from citron.taxonomy import (
    FURN_TO_ID,
    FURN_TYPES,
    MAX_FURN_ITEMS,
    ROOM_CAT_TO_ID,
    ROOM_CATEGORIES,
    SIZE_BOUNDS_M,
    front_vec_to_cad_rad,
    sort_furniture_canonical,
)

IL3D_ZIP = DATA_DIR / "il3d/layout.zip"
SOURCE_IDS = {"3dfront": 0, "spatiallm": 1, "antplan": 2, "il3d": 3}

# Clean SpatialLM furniture map (REMOVED `"chair": "armchair"` spam!)
SLM_CLEAN_FURN_MAP: Dict[str, str] = {
    "bed": "bed",
    "nightstand": "nightstand",
    "wardrobe": "wardrobe",
    "sofa": "sofa",
    "combination_sofa": "sofa",
    "armchair": "armchair",
    "coffee_table": "coffee table",
    "tv_cabinet": "tv cabinet",
    "tv_stand": "tv cabinet",
    "dining_table_combination": "dining set",
    "dining_table": "dining set",
    "desk": "desk",
    "dressing_table": "desk",
    "dresser": "desk",
    "bookcase": "bookcase",
    "shelf": "bookcase",
    "cabinet": "cabinet",
    "sideboard": "cabinet",
    "wine_cabinet": "cabinet",
    "shoe_cabinet": "shoe cabinet",
    "cupboard": "counter",
    "kitchen_cabinet": "counter",
    "sink": "sink",
    "stove": "stove",
    "refrigerator": "fridge",
    "toilet": "toilet",
    "bathroom_cabinet": "basin",
    "shower": "shower",
    "bathtub": "bathtub",
    "washing_machine": "washing machine",
}

# Per-class caps inside a single training room (prevents spammy repetition)
TRAIN_MAX_PER_TYPE: Dict[str, int] = {
    "bed": 1,
    "nightstand": 2,
    "wardrobe": 2,
    "sofa": 1,
    "armchair": 1,
    "coffee table": 1,
    "tv cabinet": 1,
    "dining set": 1,
    "desk": 1,
    "bookcase": 2,
    "cabinet": 2,
    "shoe cabinet": 1,
    "counter": 2,
    "sink": 1,
    "stove": 1,
    "fridge": 1,
    "toilet": 1,
    "basin": 2,
    "shower": 1,
    "bathtub": 1,
    "washing machine": 1,
    "lounge set": 1,
}

# Strict per-category forbidden item sets (purges cross-room contamination)
ROOM_FORBIDDEN: Dict[str, set] = {
    "living-dining": {"bed", "nightstand", "toilet", "shower", "bathtub", "basin", "stove", "wardrobe"},
    "living": {"bed", "nightstand", "toilet", "shower", "bathtub", "basin", "stove", "wardrobe", "dining set"},
    "dining": {"bed", "nightstand", "toilet", "shower", "bathtub", "basin", "stove", "sofa", "tv cabinet", "wardrobe"},
    "master-bed": {"sofa", "dining set", "toilet", "shower", "bathtub", "stove", "fridge", "counter", "sink", "washing machine"},
    "bedroom": {"sofa", "dining set", "toilet", "shower", "bathtub", "stove", "fridge", "counter", "sink", "washing machine"},
    "study": {"toilet", "shower", "bathtub", "stove", "fridge", "counter", "sink", "dining set", "washing machine"},
    "kitchen": {"bed", "nightstand", "sofa", "tv cabinet", "coffee table", "toilet", "shower", "bathtub", "wardrobe", "desk", "bookcase", "armchair"},
    "bathroom": {"bed", "nightstand", "sofa", "tv cabinet", "coffee table", "dining set", "stove", "fridge", "counter", "wardrobe", "desk", "bookcase", "armchair", "shoe cabinet"},
    "balcony": {"bed", "nightstand", "sofa", "tv cabinet", "toilet", "shower", "bathtub", "stove", "dining set", "wardrobe"},
    "entry": {"bed", "nightstand", "sofa", "tv cabinet", "toilet", "shower", "bathtub", "stove", "dining set", "counter"},
    "other": {"bed", "nightstand", "sofa", "tv cabinet", "toilet", "shower", "bathtub", "stove", "dining set"},
}

ROOM_AREA_BOUNDS: Dict[str, Tuple[float, float]] = {
    "living-dining": (14.0, 95.0),
    "living": (8.0, 65.0),
    "dining": (5.0, 35.0),
    "master-bed": (10.0, 42.0),
    "bedroom": (5.0, 28.0),
    "study": (4.5, 28.0),
    "kitchen": (2.5, 22.0),
    "bathroom": (1.8, 16.0),
    "balcony": (1.8, 22.0),
    "entry": (1.6, 14.0),
    "other": (1.8, 18.0),
}


def _passes_completeness(room_cat: str, ftypes: set, area_m2: float, strict: bool = True) -> bool:
    """Ensure room is domain-pure and functionally complete (no sparse 2-item fragments)."""
    lo_a, hi_a = ROOM_AREA_BOUNDS.get(room_cat, (1.5, 80.0))
    if not (lo_a <= area_m2 <= hi_a):
        return False
    if ftypes & ROOM_FORBIDDEN.get(room_cat, set()):
        return False

    if room_cat == "living-dining":
        return ("sofa" in ftypes) and ("dining set" in ftypes) and bool(ftypes & {"tv cabinet", "coffee table"})
    if room_cat == "living":
        if strict:
            return ("sofa" in ftypes) and ("tv cabinet" in ftypes) and ("coffee table" in ftypes)
        return ("sofa" in ftypes) and bool(ftypes & {"tv cabinet", "coffee table"})
    if room_cat == "dining":
        return ("dining set" in ftypes) and len(ftypes) >= 2
    if room_cat in ("master-bed", "bedroom"):
        if strict:
            return ("bed" in ftypes) and ("wardrobe" in ftypes)
        return ("bed" in ftypes) and bool(ftypes & {"wardrobe", "nightstand", "desk"})
    if room_cat == "study":
        return ("desk" in ftypes) and bool(ftypes & {"bookcase", "cabinet", "wardrobe", "bed", "sofa", "armchair"})
    if room_cat == "kitchen":
        if strict:
            return ("counter" in ftypes) and bool(ftypes & {"stove", "sink", "fridge"})
        return bool(ftypes & {"counter", "stove"}) and len(ftypes & {"counter", "stove", "sink", "fridge"}) >= 2
    if room_cat == "bathroom":
        wet = ftypes & {"toilet", "basin", "shower", "bathtub", "washing machine"}
        core = ftypes & {"toilet", "basin", "shower", "bathtub"}
        if strict:
            return len(core) >= 2 and ("toilet" in ftypes or "basin" in ftypes)
        return len(wet) >= 2 and len(core) >= 1
    if room_cat == "balcony":
        return bool(ftypes & {"washing machine", "cabinet", "basin", "lounge set"}) and len(ftypes) >= 2
    if room_cat == "entry":
        return bool(ftypes & {"shoe cabinet", "cabinet", "wardrobe"})
    if room_cat == "other":
        return bool(ftypes & {"wardrobe", "cabinet", "bookcase", "washing machine"})
    return False


def _filter_sample_tensor(sample: dict, strict: bool = True) -> Optional[dict]:
    """Filter an already-packed sample tensor (from 3D-FRONT / AntPlan) by purity, caps & completeness."""
    rc = ROOM_CATEGORIES[int(sample["room_cat"])]
    area_m2 = math.expm1(float(sample["room_global"][2]))
    cls_list = sample["cls"].tolist()
    cont_np = sample["cont"].numpy()

    # Reject immediately if any forbidden class exists (indicates cross-room leak)
    raw_types = {FURN_TYPES[c] for c in cls_list}
    if raw_types & ROOM_FORBIDDEN.get(rc, set()):
        return None

    # Enforce per-class caps & keep canonical order
    keep_idx: List[int] = []
    counts: Dict[str, int] = {}
    for i, c in enumerate(cls_list):
        ft = FURN_TYPES[c]
        if counts.get(ft, 0) >= TRAIN_MAX_PER_TYPE.get(ft, 2):
            continue
        # Fix overly wide/shallow bed aspect in 3D-FRONT
        if ft == "bed":
            cont_np[i, 2] = min(2.05, max(1.15, float(cont_np[i, 2])))
            cont_np[i, 3] = min(2.25, max(1.90, float(cont_np[i, 3])))
        counts[ft] = counts.get(ft, 0) + 1
        keep_idx.append(i)

    if len(keep_idx) < 2:
        return None
    kept_types = {FURN_TYPES[cls_list[i]] for i in keep_idx}
    if not _passes_completeness(rc, kept_types, area_m2, strict=strict):
        return None

    out = dict(sample)
    out["cls"] = torch.tensor([cls_list[i] for i in keep_idx], dtype=torch.long)
    out["cont"] = torch.from_numpy(cont_np[keep_idx].copy())
    return out


# ---------------------------------------------------------------------------
# Clean SpatialLM streaming parser
# ---------------------------------------------------------------------------
def _infer_slm_clean_cat(ftypes: set, area_m2: float) -> Optional[str]:
    if ftypes & {"toilet", "shower", "bathtub", "basin"}:
        return "bathroom"
    if (ftypes & {"stove", "counter", "sink"}) and not (ftypes & {"sofa", "bed", "toilet"}):
        return "kitchen"
    if "bed" in ftypes:
        return "master-bed" if area_m2 >= 13.5 else "bedroom"
    if "sofa" in ftypes and "dining set" in ftypes:
        return "living-dining"
    if "sofa" in ftypes:
        return "living"
    if "dining set" in ftypes:
        return "dining"
    if "desk" in ftypes and (ftypes & {"bookcase", "cabinet"}):
        return "study"
    if "shoe cabinet" in ftypes and area_m2 <= 12.0:
        return "entry"
    if "washing machine" in ftypes and area_m2 <= 14.0:
        return "balcony"
    if "wardrobe" in ftypes and area_m2 <= 12.0:
        return "other"
    return None


def _parse_slm_clean_record(rec: dict, strict: bool = True) -> Optional[dict]:
    import kujiale_loader

    ly = kujiale_loader.parse_layout_text(rec["text"])
    if len(ly["walls"]) < 4 or len(ly["furniture"]) < 2:
        return None
    w_lines = [LineString([(w["a"][0] / 1000.0, w["a"][1] / 1000.0), (w["b"][0] / 1000.0, w["b"][1] / 1000.0)]) for w in ly["walls"]]
    try:
        faces = list(polygonize(unary_union(w_lines)))
    except Exception:
        faces = []
    if not faces:
        try:
            u = unary_union([ln.buffer(0.06) for ln in w_lines])
            if hasattr(u, "interiors") and u.interiors:
                faces = [Polygon(ring) for ring in u.interiors]
        except Exception:
            faces = []
    if not faces:
        return None
    poly = max(faces, key=lambda p: p.area)
    if not (1.8 <= poly.area <= 95.0):
        return None
    poly = poly.simplify(0.03, preserve_topology=True)
    if poly.geom_type != "Polygon" or poly.is_empty:
        return None

    win_segs = [LineString([(w["a"][0] / 1000.0, w["a"][1] / 1000.0), (w["b"][0] / 1000.0, w["b"][1] / 1000.0)]) for w in ly["windows"]]
    door_segs = [LineString([(d["a"][0] / 1000.0, d["a"][1] / 1000.0), (d["b"][0] / 1000.0, d["b"][1] / 1000.0)]) for d in ly["doors"]]

    items: List[dict] = []
    for f in ly["furniture"]:
        ftype = SLM_CLEAN_FURN_MAP.get(f["cls"])
        if not ftype:
            continue
        if f["z_mm"] > 1700:
            continue
        items.append({
            "type": ftype,
            "x": f["center"][0] / 1000.0,
            "y": f["center"][1] / 1000.0,
            "w": f["w_mm"] / 1000.0,
            "d": f["d_mm"] / 1000.0,
            "rot_rad": math.radians(f["angle_deg"]),
        })
    if len(items) < 2:
        return None

    ftypes = {it["type"] for it in items}
    rcat = _infer_slm_clean_cat(ftypes, poly.area)
    if not rcat:
        return None
    if not _passes_completeness(rcat, ftypes, poly.area, strict=strict):
        return None

    pack = _pack_room_sample(f"slm_{rec['scene_id']}", SOURCE_IDS["spatiallm"], rcat, poly, win_segs, door_segs, items)
    if pack is None:
        return None
    return _filter_sample_tensor(pack, strict=strict)


SLM_V03_CAPS: Dict[str, int] = {
    "living-dining": 7500,
    "living": 4000,
    "dining": 3000,
    "master-bed": 7500,
    "bedroom": 8000,
    "study": 2500,
    "kitchen": 6000,
    "bathroom": 6500,
    "balcony": 2500,
    "entry": 2000,
    "other": 1800,
}


def stream_clean_spatiallm(path: Path, max_scan: int = 200000) -> List[dict]:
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
            ans = ""
            for msg in row.get("conversations") or []:
                if msg.get("from") == "gpt":
                    ans = msg.get("value") or ""
                    break
            if not ans or ans.count("=Wall(") < 4 or ans.count("=Bbox(") < 2:
                continue
            pcds = row.get("point_clouds") or []
            scene_id = Path(str(pcds[0])).stem if pcds else f"slm_{scanned:06d}"

            sample = _parse_slm_clean_record({"scene_id": scene_id, "text": ans}, strict=True)
            if sample is not None:
                rc = ROOM_CATEGORIES[int(sample["room_cat"])]
                if cat_counts[rc] < SLM_V03_CAPS.get(rc, 2500):
                    cat_counts[rc] += 1
                    kept.append(sample)

            if scanned % 25000 == 0:
                print(
                    f"  SpatialLM clean scanned {scanned:,} -> kept {len(kept):,} "
                    f"(ld={cat_counts['living-dining']} liv={cat_counts['living']} "
                    f"mbed={cat_counts['master-bed']} bed={cat_counts['bedroom']} "
                    f"kit={cat_counts['kitchen']} bath={cat_counts['bathroom']} "
                    f"balc={cat_counts['balcony']} ent={cat_counts['entry']}) "
                    f"in {time.time()-t0:.1f}s",
                    flush=True,
                )
            if all(cat_counts[k] >= cap for k, cap in SLM_V03_CAPS.items()):
                break

    print(f"Finished clean SpatialLM: scanned={scanned:,}, kept={len(kept):,} in {time.time()-t0:.1f}s", flush=True)
    return kept


def parse_clean_spatiallm_val(paths: List[Path]) -> List[dict]:
    out: List[dict] = []
    for p in paths:
        if not p.exists():
            continue
        rows = json.loads(p.read_text(encoding="utf-8"))
        for i, row in enumerate(rows):
            ans = next((m.get("value", "") for m in (row.get("conversations") or []) if m.get("from") == "gpt"), "")
            if not ans:
                continue
            pcds = row.get("point_clouds") or []
            sid = Path(str(pcds[0])).stem if pcds else f"{p.stem}_{i:04d}"
            s = _parse_slm_clean_record({"scene_id": sid, "text": ans}, strict=True)
            if s is not None:
                out.append(s)
    return out


# ---------------------------------------------------------------------------
# Source 4: IL3D non-3D-FRONT (Synthetic Data + HSSD — 7,542 clean rooms)
# ---------------------------------------------------------------------------
IL3D_ROOM_MAP: Dict[str, str] = {
    "BathRoom": "bathroom",
    "Kitchen": "kitchen",
    "Balcony": "balcony",
    "LaundryRoom": "balcony",
    "BedRoom": "bedroom",
    "ElderlyRoom": "bedroom",
    "OfficeRoom": "study",
    "Library": "study",
    "LivingRoom": "living",
    "DiningRoom": "dining",
    "CloakRoom": "other",
}


def _map_il3d_obj(name: str, cat: str, label: str, pos_y: float, room_cat: str) -> Optional[str]:
    if pos_y > 1.15:
        return None
    low = f"{name} {cat} {label}".lower()
    # Skip overhead wall-mounted items, decor, lamps, mirrors, chairs
    if any(k in low for k in (
        "wall_cabinet", "wall_cabinets", "upper_cabinet", "cabinets_upper",
        "wall_shelf", "wall_shelves", "mirror", "lamp", "light", "plant", "flower",
        "towel", "rack", "basket", "pegboard", "whiteboard", "decor", "art",
        "pillow", "cushion", "tool", "box", "dishware", "utensil", "audio",
        "electronics", "computer", "handbag", "candle", "bench", "stool",
        "dining chair", "office_chair", "chair",
    )):
        if "armchair" not in low and "recliner" not in low:
            return None

    if "toilet" in low:
        return "toilet"
    if "bathtub" in low:
        return "bathtub"
    if "shower" in low:
        return "shower"
    if "vanity" in low or ("sink_cabinet" in low and room_cat == "bathroom"):
        return "basin"
    if "washing_machine" in low or "washer" in low or "dryer" in low:
        return "washing machine"
    if "refrigerator" in low or "fridge" in low:
        return "fridge"
    if "stove" in low or "oven" in low or "range" in low:
        return "stove"
    if "sink" in low:
        return "basin" if room_cat in ("bathroom", "balcony") else "sink"
    if any(k in low for k in ("base_cabinet", "cabinets_lower", "countertop", "kitchen_island", "counter")):
        return "counter" if room_cat == "kitchen" else "cabinet"
    if "bed" in low and "bedroom" not in low:
        return "bed"
    if "nightstand" in low:
        return "nightstand"
    if "wardrobe" in low:
        return "wardrobe"
    if "sofa" in low:
        return "sofa"
    if "coffee table" in low or "coffee_table" in low:
        return "coffee table"
    if "media_console" in low or "tv_stand" in low or "tv_cabinet" in low:
        return "tv cabinet"
    if "dining table" in low or "dining_table" in low:
        return "dining set"
    if "desk" in low or "workbench" in low:
        return "desk"
    if "bookshelf" in low or "bookcase" in low:
        return "bookcase"
    if "shoe" in low and "cabinet" in low:
        return "shoe cabinet"
    if "armchair" in low or "recliner" in low:
        return "armchair"
    if any(k in low for k in ("storage_cabinet", "dresser", "cabinet", "file_cabinet", "filing_cabinet")):
        if room_cat == "kitchen":
            return "counter"
        return "cabinet"
    if "side_table" in low and room_cat == "balcony":
        return "lounge set"
    return None


def parse_il3d_non_tdf() -> Tuple[List[dict], List[dict]]:
    if not IL3D_ZIP.exists():
        print("IL3D layout.zip not found, skipping.")
        return [], []
    t0 = time.time()
    tr_out: List[dict] = []
    va_out: List[dict] = []
    rng = random.Random(2026)

    with zipfile.ZipFile(IL3D_ZIP, "r") as zf:
        names = [n for n in zf.namelist() if n.endswith(".json") and not n.startswith("__")]
        for nm in names:
            try:
                d = json.loads(zf.read(nm))
            except Exception:
                continue
            if d.get("dataset") == "3D-FRONT":
                continue
            floors = []
            room_id = ""
            for m in d.get("meshes") or []:
                if str(m.get("type") or "").lower() != "floor":
                    continue
                if not room_id:
                    room_id = str(m.get("roomId") or "")
                xyz = m.get("xyz") or []
                for f in m.get("faces") or []:
                    if len(f) >= 3 and max(f) < len(xyz):
                        p = Polygon([
                            (float(xyz[f[0]][0]), -float(xyz[f[0]][2])),
                            (float(xyz[f[1]][0]), -float(xyz[f[1]][2])),
                            (float(xyz[f[2]][0]), -float(xyz[f[2]][2])),
                        ]).buffer(0)
                        if p.area > 1e-4:
                            floors.append(p)
            if not floors:
                continue
            rcat = IL3D_ROOM_MAP.get(room_id)
            if not rcat:
                continue
            poly = unary_union(floors).buffer(0)
            if poly.geom_type == "MultiPolygon":
                poly = max(poly.geoms, key=lambda g: g.area)
            if poly.geom_type != "Polygon" or poly.is_empty:
                continue
            poly = poly.simplify(0.03, preserve_topology=True)
            if poly.geom_type != "Polygon" or poly.is_empty:
                continue
            if rcat == "bedroom" and poly.area >= 14.0:
                rcat = "master-bed"

            items: List[dict] = []
            for o in d.get("objects") or []:
                pos = o.get("position") or [0, 0, 0]
                rot = o.get("rotation") or [0, 0, 0]
                bb = o.get("bbox") or []
                if len(pos) < 3 or len(rot) < 3 or len(bb) < 3:
                    continue
                ftype = _map_il3d_obj(
                    str(o.get("object_name") or ""),
                    str(o.get("category") or ""),
                    str(o.get("label") or ""),
                    float(pos[1]),
                    rcat,
                )
                if not ftype:
                    continue
                w_m, d_m = abs(float(bb[0])), abs(float(bb[2]))
                # Empirically verified: IL3D +Z local front under Ry(rot[1]) -> CAD rot_rad = math.radians(rot[1])
                ry = math.radians(float(rot[1]))
                rot_rad = front_vec_to_cad_rad(math.sin(ry), -math.cos(ry))
                items.append({
                    "type": ftype,
                    "x": float(pos[0]),
                    "y": -float(pos[2]),
                    "w": w_m,
                    "d": d_m,
                    "rot_rad": rot_rad,
                })
            if len(items) < 2:
                continue
            sid = Path(nm).stem[:12]
            pack = _pack_room_sample(f"il3d_{sid}", SOURCE_IDS["il3d"], rcat, poly, [], [], items)
            if pack is None:
                continue
            # Allow slightly relaxed completeness for IL3D balconies/kitchens/baths
            clean = _filter_sample_tensor(pack, strict=(rcat not in ("balcony", "kitchen", "bathroom")))
            if clean is None:
                continue
            if rng.random() < 0.08:
                va_out.append(clean)
            else:
                tr_out.append(clean)

    print(f"Parsed IL3D non-3DFRONT: train={len(tr_out):,}, val={len(va_out):,} in {time.time()-t0:.1f}s", flush=True)
    return tr_out, va_out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-scan", type=int, default=200000)
    args = ap.parse_args()

    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Reuse & strictly clean 3D-FRONT + AntPlan from v01 cache
    v01_tr = torch.load(OUT_DIR / "citron_v01_train.pt", weights_only=False)
    v01_va = torch.load(OUT_DIR / "citron_v01_val.pt", weights_only=False)

    tdf_ant_tr = []
    for s in v01_tr:
        if int(s["source"]) in (SOURCE_IDS["3dfront"], SOURCE_IDS["antplan"]):
            # AntPlan kitchens/baths are rare & high quality -> slightly relaxed strictness
            strict = int(s["source"]) == SOURCE_IDS["3dfront"]
            c = _filter_sample_tensor(s, strict=strict)
            if c is not None:
                tdf_ant_tr.append(c)

    tdf_ant_va = []
    for s in v01_va:
        if int(s["source"]) in (SOURCE_IDS["3dfront"], SOURCE_IDS["antplan"]):
            strict = int(s["source"]) == SOURCE_IDS["3dfront"]
            c = _filter_sample_tensor(s, strict=strict)
            if c is not None:
                tdf_ant_va.append(c)

    print(f"Cleaned 3D-FRONT + AntPlan: train={len(tdf_ant_tr):,}, val={len(tdf_ant_va):,}", flush=True)

    # 2. Parse IL3D non-3D-FRONT rooms
    il3d_tr, il3d_va = parse_il3d_non_tdf()

    # 3. Stream FULL clean SpatialLM train + clean val/test
    print(f"Streaming FULL CLEAN SpatialLM (up to {args.max_scan:,} scenes)...", flush=True)
    slm_tr = stream_clean_spatiallm(SLM_DIR / "spatiallm_train.json", max_scan=args.max_scan)
    slm_va = parse_clean_spatiallm_val([SLM_DIR / "spatiallm_val.json", SLM_DIR / "spatiallm_test.json"])
    print(f"Cleaned SpatialLM val: {len(slm_va):,}", flush=True)

    train_all = tdf_ant_tr + il3d_tr + slm_tr
    val_all = tdf_ant_va + il3d_va + slm_va

    def _summarize_v03(tag: str, samples: List[dict]) -> None:
        inv_src = {v: k for k, v in SOURCE_IDS.items()}
        sc = collections.Counter(inv_src.get(int(s["source"]), str(s["source"])) for s in samples)
        rc = collections.Counter(ROOM_CATEGORIES[int(s["room_cat"])] for s in samples)
        fc = collections.Counter()
        for s in samples:
            for c in s["cls"].tolist():
                fc[FURN_TYPES[c]] += 1
        print(f"[{tag}] total_rooms={len(samples)} | sources={dict(sc)}", flush=True)
        print(f"  rooms: {dict(rc.most_common())}", flush=True)
        print(f"  top_furn: {dict(fc.most_common(16))}", flush=True)
        print(f"  wet_furn: toilet={fc['toilet']} basin={fc['basin']} shower={fc['shower']} bathtub={fc['bathtub']} counter={fc['counter']} sink={fc['sink']} stove={fc['stove']} fridge={fc['fridge']} washer={fc['washing machine']}", flush=True)

    _summarize_v03("CITRON_V03_TRAIN", train_all)
    _summarize_v03("CITRON_V03_VAL", val_all)

    # Print per-category furniture completeness audit right away!
    by_cat = collections.defaultdict(lambda: collections.Counter())
    cat_tot = collections.Counter()
    for s in train_all:
        rc = ROOM_CATEGORIES[int(s["room_cat"])]
        cat_tot[rc] += 1
        for c in s["cls"].tolist():
            by_cat[rc][FURN_TYPES[c]] += 1
    print("\n=== V03 PURITY AUDIT (items per room) ===")
    for rc in ROOM_CATEGORIES:
        n = cat_tot[rc]
        top6 = ", ".join(f"{k}:{v/max(n,1):.2f}" for k, v in by_cat[rc].most_common(6))
        print(f"  {rc:14s}: n={n:5d} | {top6}")

    p_tr = OUT_DIR / "citron_v03_train.pt"
    p_va = OUT_DIR / "citron_v03_val.pt"
    torch.save(train_all, p_tr)
    torch.save(val_all, p_va)
    print(
        f"\nSaved -> {p_tr.name} ({p_tr.stat().st_size/1e6:.1f} MB) & {p_va.name} ({p_va.stat().st_size/1e6:.1f} MB) "
        f"in {time.time()-t0:.1f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
