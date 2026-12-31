"""Build Citron v01 multi-source native-vector furniture layout dataset (`citron_v01_{train,val}.pt`).

Unifies 3 real-designer vector sources into exact canonical room-boundary + furniture sequences:
1. Alibaba 3D-FRONT (6,813 Chinese apartments -> ~17,000+ furnished rooms across all categories)
2. Kujiale SpatialLM (streams 12,000 train + 500 val + 500 test Chinese high-density rooms)
3. AntPlan (505 professional architect plans -> ~2,500+ rooms with rich kitchen & bathroom fixtures)
"""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import re
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import polygonize, unary_union

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "数据集浏览器"))

from citron.taxonomy import (
    FURN_TO_ID,
    FURN_TYPES,
    MAX_FURN_ITEMS,
    ROOM_CAT_TO_ID,
    ROOM_CATEGORIES,
    SIZE_BOUNDS_M,
    build_boundary_tokens,
    front_vec_to_cad_rad,
    sort_furniture_canonical,
)

DATA_DIR = ROOT / "数据"
OUT_DIR = DATA_DIR / "citron"
TDF_ZIP = DATA_DIR / "3dfront/3D-FRONT.zip"
SLM_DIR = DATA_DIR / "kujiale/spatiallm"
ANT_DIR = DATA_DIR / "antplan"

SOURCE_IDS = {"3dfront": 0, "spatiallm": 1, "antplan": 2}


# ---------------------------------------------------------------------------
# Class mapping tables (3D-FRONT, SpatialLM, AntPlan -> 22 workbench classes)
# ---------------------------------------------------------------------------
TDF_ROOM_MAP: Dict[str, str] = {
    "LivingDiningRoom": "living-dining",
    "LivingRoom": "living",
    "DiningRoom": "dining",
    "MasterBedroom": "master-bed",
    "SecondBedroom": "bedroom",
    "Bedroom": "bedroom",
    "KidsRoom": "bedroom",
    "ElderlyRoom": "bedroom",
    "GuestRoom": "bedroom",
    "NannyRoom": "bedroom",
    "Library": "study",
    "Study": "study",
    "Kitchen": "kitchen",
    "Bathroom": "bathroom",
    "MasterBathroom": "bathroom",
    "SecondBathroom": "bathroom",
    "Balcony": "balcony",
    "Terrace": "balcony",
    "Hallway": "entry",
    "CloakRoom": "other",
    "StorageRoom": "other",
    "LaundryRoom": "balcony",
}

_TDF_FURN_RULES: List[Tuple[str, str]] = [
    ("bed", "bed"),
    ("nightstand", "nightstand"),
    ("night table", "nightstand"),
    ("wardrobe", "wardrobe"),
    ("armoire", "wardrobe"),
    ("loveseat", "sofa"),
    ("l-shaped sofa", "sofa"),
    ("lazy sofa", "sofa"),
    ("sofa", "sofa"),
    ("armchair", "armchair"),
    ("lounge chair", "armchair"),
    ("chaise", "armchair"),
    ("coffee table", "coffee table"),
    ("tea table", "coffee table"),
    ("tv stand", "tv cabinet"),
    ("media unit", "tv cabinet"),
    ("dining table", "dining set"),
    ("desk", "desk"),
    ("dressing table", "desk"),
    ("bookcase", "bookcase"),
    ("bookshelf", "bookcase"),
    ("shoe cabinet", "shoe cabinet"),
    ("kitchen cabinet", "counter"),
    ("bathroom cabinet", "basin"),
    ("basin", "basin"),
    ("sink", "sink"),
    ("toilet", "toilet"),
    ("shower", "shower"),
    ("bathtub", "bathtub"),
    ("washing machine", "washing machine"),
    ("washer", "washing machine"),
    ("refrigerator", "fridge"),
    ("fridge", "fridge"),
    ("stove", "stove"),
    ("sideboard", "cabinet"),
    ("wine cabinet", "cabinet"),
    ("dresser", "cabinet"),
    ("storage unit", "cabinet"),
    ("cabinet", "cabinet"),
    ("shelf", "bookcase"),
]

SLM_FURN_MAP: Dict[str, str] = {
    "bed": "bed",
    "nightstand": "nightstand",
    "wardrobe": "wardrobe",
    "sofa": "sofa",
    "combination_sofa": "sofa",
    "armchair": "armchair",
    "chair": "armchair",
    "coffee_table": "coffee table",
    "tv_cabinet": "tv cabinet",
    "tv_stand": "tv cabinet",
    "dining_table_combination": "dining set",
    "dining_table": "dining set",
    "desk": "desk",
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

ANT_ROOM_NAMES = ["bedroom", "bathroom", "kitchen", "livingroom", "dining", "entry", "storage", "balcony", "terrace", "other"]
ANT_ROOM_MAP = {
    "bedroom": "bedroom",
    "bathroom": "bathroom",
    "kitchen": "kitchen",
    "livingroom": "living-dining",
    "dining": "dining",
    "entry": "entry",
    "storage": "other",
    "balcony": "balcony",
    "terrace": "balcony",
    "other": "other",
}

ANT_FURN_MAP: Dict[str, str] = {
    "bed": "bed",
    "nightstand": "nightstand",
    "wardrobe": "wardrobe",
    "closet": "wardrobe",
    "sofa": "sofa",
    "armchair": "armchair",
    "coffee table": "coffee table",
    "TV stand": "tv cabinet",
    "table": "dining set",
    "workstation": "desk",
    "dressing table": "desk",
    "bookcase": "bookcase",
    "shelf": "bookcase",
    "cabinet": "cabinet",
    "dresser": "cabinet",
    "wine cabinet": "cabinet",
    "shoe rack": "shoe cabinet",
    "countertop": "counter",
    "island": "counter",
    "bar counter": "counter",
    "sink": "sink",
    "stove": "stove",
    "fridge": "fridge",
    "toilet": "toilet",
    "shower": "shower",
    "bathtub": "bathtub",
    "washing machine": "washing machine",
    "dryer": "washing machine",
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


def _polygon_boundary_segs(
    poly: Polygon,
    win_segs: List[LineString],
    door_segs: List[LineString],
) -> Tuple[List[Tuple[float, float, float, float, float, float, int]], int, int]:
    """Convert a room Polygon + window/door segments (all in meters) into inward-normal boundary tokens."""
    coords = list(poly.exterior.coords)
    # Ensure CCW winding so left normal points inward
    area2 = sum(
        coords[i][0] * coords[i + 1][1] - coords[i + 1][0] * coords[i][1]
        for i in range(len(coords) - 1)
    )
    if area2 < 0:
        coords = list(reversed(coords))

    segs: List[Tuple[float, float, float, float, float, float, int]] = []
    n_win = 0
    n_door = 0

    for i in range(len(coords) - 1):
        x0, y0 = coords[i]
        x1, y1 = coords[i + 1]
        dx, dy = x1 - x0, y1 - y0
        L = math.hypot(dx, dy)
        if L < 0.08:
            continue
        nx, ny = -dy / L, dx / L  # inward unit normal for CCW ring
        segs.append((x0, y0, x1, y1, nx, ny, 0))

    # Overlay explicit window & door segments pointing inward toward room interior
    rp = poly.representative_point()
    poly_buf = poly.buffer(0.45)
    for kind, lst in ((1, win_segs), (2, door_segs)):
        for ln in lst:
            if not poly_buf.intersects(ln):
                continue
            (x0, y0), (x1, y1) = ln.coords[0], ln.coords[-1]
            dx, dy = x1 - x0, y1 - y0
            L = math.hypot(dx, dy)
            if L < 0.25:
                continue
            nx, ny = -dy / L, dx / L
            mx, my = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            # Orient normal into room
            if nx * (rp.x - mx) + ny * (rp.y - my) < 0:
                nx, ny = -nx, -ny
            segs.append((x0, y0, x1, y1, nx, ny, kind))
            if kind == 1:
                n_win += 1
            else:
                n_door += 1

    return segs, n_win, n_door


def _pack_room_sample(
    sample_id: str,
    source_id: int,
    room_cat: str,
    poly: Polygon,
    win_segs: List[LineString],
    door_segs: List[LineString],
    raw_items: List[dict],
) -> Optional[dict]:
    """Normalize and pack one furnished room into compact tensors for CitronNet."""
    if room_cat not in ROOM_CAT_TO_ID:
        return None
    if not (1.2 <= poly.area <= 120.0):
        return None

    minx, miny, maxx, maxy = poly.bounds
    rw, rh = maxx - minx, maxy - miny
    if rw < 0.9 or rh < 0.9 or rw > 16.0 or rh > 16.0:
        return None
    cx, cy = 0.5 * (minx + maxx), 0.5 * (miny + maxy)
    half_span = max(0.5 * max(rw, rh), 1.0)
    inv_s = 1.0 / half_span

    # Clean, clamp & filter items inside room
    poly_check = poly.buffer(0.28)
    clean_items: List[dict] = []
    for it in raw_items:
        ftype = it["type"]
        if ftype not in FURN_TO_ID:
            continue
        x_m, y_m = float(it["x"]), float(it["y"])
        if not poly_check.contains(Point(x_m, y_m)):
            continue
        w_m, d_m = float(it["w"]), float(it["d"])
        lo_w, hi_w, lo_d, hi_d = SIZE_BOUNDS_M[ftype]
        if w_m < lo_w * 0.65 or w_m > hi_w * 1.45 or d_m < lo_d * 0.65 or d_m > hi_d * 1.45:
            continue
        w_m = max(lo_w, min(hi_w, w_m))
        d_m = max(lo_d, min(hi_d, d_m))
        xn = (x_m - cx) * inv_s
        yn = (y_m - cy) * inv_s
        if abs(xn) > 1.02 or abs(yn) > 1.02:
            continue
        rad = float(it["rot_rad"])
        clean_items.append({
            "cls": FURN_TO_ID[ftype],
            "x_norm": xn,
            "y_norm": yn,
            "w_m": w_m,
            "d_m": d_m,
            "sin_a": math.sin(rad),
            "cos_a": math.cos(rad),
        })

    if len(clean_items) < 2:
        return None

    # Deduplicate near-identical overlapping items of the same class
    deduped: List[dict] = []
    for it in sort_furniture_canonical(clean_items):
        dup = False
        for ex in deduped:
            if ex["cls"] == it["cls"]:
                dist_m = math.hypot((ex["x_norm"] - it["x_norm"]) * half_span, (ex["y_norm"] - it["y_norm"]) * half_span)
                if dist_m < 0.25:
                    dup = True
                    break
        if not dup:
            deduped.append(it)
        if len(deduped) >= MAX_FURN_ITEMS:
            break

    if len(deduped) < 2:
        return None

    segs, n_win, n_door = _polygon_boundary_segs(poly, win_segs, door_segs)
    if len(segs) < 3:
        return None
    b_feats = build_boundary_tokens(segs, cx, cy, half_span)
    if len(b_feats) < 3:
        return None

    room_global = np.array([
        math.log1p(rw),
        math.log1p(rh),
        math.log1p(poly.area),
        min(4.0, rw / max(rh, 0.3)),
        math.log1p(half_span),
        math.log1p(n_win),
        math.log1p(n_door),
        1.0 if room_cat in ("kitchen", "bathroom", "balcony") else 0.0,
    ], dtype=np.float32)

    cls_arr = np.array([it["cls"] for it in deduped], dtype=np.int64)
    cont_arr = np.array(
        [[it["x_norm"], it["y_norm"], it["w_m"], it["d_m"], it["sin_a"], it["cos_a"]] for it in deduped],
        dtype=np.float32,
    )
    if not (np.isfinite(b_feats).all() and np.isfinite(room_global).all() and np.isfinite(cont_arr).all()):
        return None

    return {
        "id": sample_id,
        "source": source_id,
        "room_cat": ROOM_CAT_TO_ID[room_cat],
        "half_span": float(half_span),
        "b_feats": torch.from_numpy(b_feats),
        "room_global": torch.from_numpy(room_global),
        "cls": torch.from_numpy(cls_arr),
        "cont": torch.from_numpy(cont_arr),
    }


# ---------------------------------------------------------------------------
# Source 1: Alibaba 3D-FRONT
# ---------------------------------------------------------------------------
def _map_tdf_furn(title: str, cat: str) -> Optional[str]:
    low = f"{title} {cat}".lower()
    if any(k in low for k in ("light", "lamp", "pendant", "chandelier", "curtain", "plant", "rug", "carpet", "art", "picture", "accessory", "pillow", "mirror", "door", "window")):
        return None
    for kw, target in _TDF_FURN_RULES:
        if kw in low:
            return target
    return None


def _parse_tdf_chunk(names: List[str]) -> List[dict]:
    out: List[dict] = []
    with zipfile.ZipFile(TDF_ZIP, "r") as zf:
        for nm in names:
            try:
                d = json.loads(zf.read(nm))
            except Exception:
                continue
            sid = Path(nm).stem[:10]
            meshes = {m["uid"]: m for m in (d.get("mesh") or []) if "uid" in m}
            furns = {f["uid"]: f for f in (d.get("furniture") or []) if "uid" in f}
            scene_rooms = (d.get("scene") or {}).get("room") or []

            # Collect scene-level window & door segments in meters
            win_segs: List[LineString] = []
            door_segs: List[LineString] = []
            for m in d.get("mesh") or []:
                mt = m.get("type") or ""
                if mt not in ("Window", "BayWindow", "Door", "Hole"):
                    continue
                xyz = m.get("xyz") or []
                if len(xyz) < 6:
                    continue
                xs = xyz[0::3]
                ys = [-v for v in xyz[2::3]]
                minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)
                dx, dy = maxx - minx, maxy - miny
                if not (0.25 <= math.hypot(dx, dy) <= 7.5):
                    continue
                seg = LineString([(minx, 0.5 * (miny + maxy)), (maxx, 0.5 * (miny + maxy))]) if dx >= dy else LineString([(0.5 * (minx + maxx), miny), (0.5 * (minx + maxx), maxy)])
                if mt in ("Window", "BayWindow"):
                    win_segs.append(seg)
                else:
                    door_segs.append(seg)

            # Also pull doors/windows stored inside furniture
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
                    pos = ch.get("pos") or [0, 0, 0]
                    rot = ch.get("rot") or [0, 0, 0, 1]
                    scale = ch.get("scale") or [1, 1, 1]
                    w_m, d_m = abs(float(sz[0]) * float(scale[0])), abs(float(sz[2]) * float(scale[2]))
                    if not (0.35 <= max(w_m, d_m) <= 6.0):
                        continue
                    p0, p1 = (_quat_rot_xz(-w_m * 0.5, 0.0, rot), _quat_rot_xz(w_m * 0.5, 0.0, rot)) if w_m >= d_m else (_quat_rot_xz(0.0, -d_m * 0.5, rot), _quat_rot_xz(0.0, d_m * 0.5, rot))
                    seg = LineString([(pos[0] + p0[0], -(pos[2] + p0[1])), (pos[0] + p1[0], -(pos[2] + p1[1]))])
                    if is_win:
                        win_segs.append(seg)
                    else:
                        door_segs.append(seg)

            # Process each room
            for ri, r in enumerate(scene_rooms):
                rcat = TDF_ROOM_MAP.get(r.get("type") or "")
                if not rcat:
                    continue
                tris = []
                items: List[dict] = []
                for ch in r.get("children") or []:
                    ref = ch.get("ref")
                    m = meshes.get(ref)
                    if m is not None and m.get("type") == "Floor":
                        xyz = m.get("xyz") or []
                        faces = m.get("faces") or []
                        n_pts = len(xyz) // 3
                        for i in range(0, len(faces) - 2, 3):
                            ia, ib, ic = faces[i], faces[i + 1], faces[i + 2]
                            if ia < n_pts and ib < n_pts and ic < n_pts:
                                p = Polygon([
                                    (xyz[ia * 3], -xyz[ia * 3 + 2]),
                                    (xyz[ib * 3], -xyz[ib * 3 + 2]),
                                    (xyz[ic * 3], -xyz[ic * 3 + 2]),
                                ])
                                if not p.is_valid:
                                    p = p.buffer(0)
                                if p.area > 1e-4:
                                    tris.append(p)
                        continue
                    f = furns.get(ref)
                    if f is None:
                        continue
                    ftype = _map_tdf_furn(f.get("title") or "", f.get("category") or "")
                    if not ftype:
                        continue
                    sz = f.get("size")
                    if not sz and f.get("bbox"):
                        bb = f["bbox"]
                        sz = bb[0] if isinstance(bb, list) and bb and isinstance(bb[0], list) else bb
                    if not isinstance(sz, list) or len(sz) < 3:
                        continue
                    pos = ch.get("pos") or [0, 0, 0]
                    rot = ch.get("rot") or [0, 0, 0, 1]
                    scale = ch.get("scale") or [1, 1, 1]
                    if len(pos) < 3 or len(rot) < 4 or len(scale) < 3 or float(pos[1]) > 1.65:
                        continue
                    w_m = abs(float(sz[0]) * float(scale[0]))
                    d_m = abs(float(sz[2]) * float(scale[2]))
                    if ftype == "dining set":
                        # Expand bare dining table slightly to represent table + chair clearance
                        w_m = max(w_m, 1.15)
                        d_m = max(d_m + 0.45, 1.05)
                    fx, fz = _quat_rot_xz(0.0, 1.0, rot)
                    rot_rad = front_vec_to_cad_rad(fx, -fz)
                    items.append({
                        "type": ftype,
                        "x": float(pos[0]),
                        "y": -float(pos[2]),
                        "w": w_m,
                        "d": d_m,
                        "rot_rad": rot_rad,
                    })
                if not tris or len(items) < 2:
                    continue
                merged = unary_union(tris).buffer(0)
                if merged.geom_type == "MultiPolygon":
                    merged = max(merged.geoms, key=lambda g: g.area)
                if merged.geom_type != "Polygon":
                    continue
                simp = merged.simplify(0.03, preserve_topology=True)
                if simp.geom_type == "Polygon" and not simp.is_empty:
                    merged = simp
                if rcat == "living" and any(it["type"] == "dining set" for it in items):
                    rcat = "living-dining"
                pack = _pack_room_sample(f"tdf_{sid}_r{ri}", SOURCE_IDS["3dfront"], rcat, merged, win_segs, door_segs, items)
                if pack is not None:
                    out.append(pack)
    return out


# ---------------------------------------------------------------------------
# Source 2: Kujiale SpatialLM (high-density Chinese single-room scenes)
# ---------------------------------------------------------------------------
def _infer_slm_room_cat(items: List[dict], area_m2: float) -> Optional[str]:
    types = {it["type"] for it in items}
    if types & {"toilet", "shower", "bathtub", "basin"}:
        return "bathroom"
    if types & {"stove", "counter", "sink"} and not (types & {"sofa", "bed"}):
        return "kitchen"
    if "bed" in types:
        return "master-bed" if area_m2 >= 13.5 else "bedroom"
    if "sofa" in types and "dining set" in types:
        return "living-dining"
    if "sofa" in types or "tv cabinet" in types:
        return "living-dining" if area_m2 >= 22.0 else "living"
    if "dining set" in types:
        return "dining"
    if "desk" in types and "bookcase" in types:
        return "study"
    if "shoe cabinet" in types and area_m2 <= 10.0:
        return "entry"
    if "washing machine" in types and area_m2 <= 9.0:
        return "balcony"
    if "wardrobe" in types and area_m2 <= 10.0:
        return "other"
    return None


def _parse_slm_record(rec: dict) -> Optional[dict]:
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
        # Try slight endpoint snap buffer union -> polygonize
        try:
            u = unary_union([ln.buffer(0.06) for ln in w_lines])
            if hasattr(u, "interiors") and u.interiors:
                faces = [Polygon(ring) for ring in u.interiors]
        except Exception:
            faces = []
    if not faces:
        return None
    poly = max(faces, key=lambda p: p.area)
    if not (1.5 <= poly.area <= 95.0):
        return None
    poly = poly.simplify(0.03, preserve_topology=True)
    if poly.geom_type != "Polygon" or poly.is_empty:
        return None

    win_segs = [LineString([(w["a"][0] / 1000.0, w["a"][1] / 1000.0), (w["b"][0] / 1000.0, w["b"][1] / 1000.0)]) for w in ly["windows"]]
    door_segs = [LineString([(d["a"][0] / 1000.0, d["a"][1] / 1000.0), (d["b"][0] / 1000.0, d["b"][1] / 1000.0)]) for d in ly["doors"]]

    items: List[dict] = []
    for f in ly["furniture"]:
        ftype = SLM_FURN_MAP.get(f["cls"])
        if not ftype:
            continue
        if f["z_mm"] > 1700:
            continue
        # Verified empirically: SpatialLM angle_z matches LayoutEngine CAD angle directly!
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
    rcat = _infer_slm_room_cat(items, poly.area)
    if not rcat:
        return None
    return _pack_room_sample(f"slm_{rec['scene_id']}", SOURCE_IDS["spatiallm"], rcat, poly, win_segs, door_segs, items)


# ---------------------------------------------------------------------------
# Source 3: AntPlan (505 architect plans, strong kitchen & bathroom layouts)
# ---------------------------------------------------------------------------
def _parse_antplan_all() -> Tuple[List[dict], List[dict]]:
    import kujiale_loader

    loader = kujiale_loader.AntPlanLoader(ANT_DIR)
    all_plans = loader.plans
    rng = random.Random(2026)
    idxs = list(range(len(all_plans)))
    rng.shuffle(idxs)
    n_val = max(40, int(round(len(idxs) * 0.10)))
    val_set = set(idxs[:n_val])

    tr_out: List[dict] = []
    va_out: List[dict] = []

    for idx in idxs:
        try:
            det = loader.get_plan_detail(idx)
        except Exception:
            continue
        blocks = det["entities"]["blocks"]
        # Gather rooms, windows, doors, furniture in meters
        rooms = [b for b in blocks if b["kind"] == "room_space"]
        win_segs = []
        for b in blocks:
            if b["kind"] == "window_solid" and len(b["points"]) >= 4:
                xs = [p[0] / 1000.0 for p in b["points"]]
                ys = [p[1] / 1000.0 for p in b["points"]]
                dx, dy = max(xs) - min(xs), max(ys) - min(ys)
                seg = LineString([(min(xs), 0.5 * (min(ys) + max(ys))), (max(xs), 0.5 * (min(ys) + max(ys)))]) if dx >= dy else LineString([(0.5 * (min(xs) + max(xs)), min(ys)), (0.5 * (min(xs) + max(xs)), max(ys))])
                win_segs.append(seg)
        door_segs = []
        for ln in det["lines"]:
            if ln["y"] == 3 and len(ln["c"]) >= 2:
                xs = [p[0] / 1000.0 for p in ln["c"]]
                ys = [p[1] / 1000.0 for p in ln["c"]]
                dx, dy = max(xs) - min(xs), max(ys) - min(ys)
                if math.hypot(dx, dy) >= 0.3:
                    seg = LineString([(min(xs), 0.5 * (min(ys) + max(ys))), (max(xs), 0.5 * (min(ys) + max(ys)))]) if dx >= dy else LineString([(0.5 * (min(xs) + max(xs)), min(ys)), (0.5 * (min(xs) + max(xs)), max(ys))])
                    door_segs.append(seg)

        furn_blocks = [b for b in blocks if b["kind"] == "other_solid" and len(b["points"]) >= 4]

        for ri, rm in enumerate(rooms):
            pts_m = [(p[0] / 1000.0, p[1] / 1000.0) for p in rm["points"]]
            if len(pts_m) < 3:
                continue
            poly = Polygon(pts_m).buffer(0)
            if poly.geom_type != "Polygon" or poly.area < 1.3:
                continue
            lbl = rm["label"]
            # Map Chinese/English label from AntPlanLoader back to our 11 categories
            zh_to_cat = {
                "卧室": "master-bed" if poly.area >= 13.5 else "bedroom",
                "主卧": "master-bed",
                "卫生间": "bathroom",
                "厨房": "kitchen",
                "客厅": "living-dining" if poly.area >= 20.0 else "living",
                "餐厅": "dining",
                "玄关": "entry",
                "阳台": "balcony",
                "露台": "balcony",
                "储藏室": "other",
            }
            rcat = zh_to_cat.get(lbl, ANT_ROOM_MAP.get(lbl.lower()))
            if not rcat:
                continue

            minx, miny, maxx, maxy = poly.bounds
            items: List[dict] = []
            for fb in furn_blocks:
                ftype = ANT_FURN_MAP.get(fb["label"])
                if not ftype:
                    continue
                fxs = [p[0] / 1000.0 for p in fb["points"]]
                fys = [p[1] / 1000.0 for p in fb["points"]]
                fx, fy = 0.5 * (min(fxs) + max(fxs)), 0.5 * (min(fys) + max(fys))
                if not poly.buffer(0.15).contains(Point(fx, fy)):
                    continue
                bw, bh = max(fxs) - min(fxs), max(fys) - min(fys)
                # Infer orientation from nearest room wall (back against nearest wall!)
                d_n = abs(maxy - max(fys))
                d_s = abs(min(fys) - miny)
                d_e = abs(maxx - max(fxs))
                d_w = abs(min(fxs) - minx)
                best_d, back = min((d_n, "N"), (d_s, "S"), (d_e, "E"), (d_w, "W"))
                if back in ("N", "S"):
                    w_m, d_m = bw, bh
                    rot_rad = 0.0 if back == "N" else math.pi
                else:
                    w_m, d_m = bh, bw
                    rot_rad = -math.pi * 0.5 if back == "E" else math.pi * 0.5
                # Special check for beds: headboard is usually shorter side (~1.5-1.8m) against wall, length ~2.0m perpendicular
                if ftype == "bed" and w_m > d_m * 1.15 and d_m >= 1.1:
                    w_m, d_m = d_m, w_m
                    rot_rad = (rot_rad + math.pi * 0.5)
                if ftype == "dining set":
                    w_m = max(w_m, 1.1)
                    d_m = max(d_m, 1.0)
                items.append({
                    "type": ftype,
                    "x": fx,
                    "y": fy,
                    "w": w_m,
                    "d": d_m,
                    "rot_rad": rot_rad,
                })
            pack = _pack_room_sample(f"ant_{idx}_r{ri}", SOURCE_IDS["antplan"], rcat, poly, win_segs, door_segs, items)
            if pack is not None:
                if idx in val_set:
                    va_out.append(pack)
                else:
                    tr_out.append(pack)
    return tr_out, va_out


def _summarize(tag: str, samples: List[dict]) -> None:
    inv_src = {v: k for k, v in SOURCE_IDS.items()}
    sc = collections.Counter(inv_src[s["source"]] for s in samples)
    rc = collections.Counter(ROOM_CATEGORIES[s["room_cat"]] for s in samples)
    fc = collections.Counter()
    for s in samples:
        for c in s["cls"].tolist():
            fc[FURN_TYPES[c]] += 1
    print(f"[{tag}] total_rooms={len(samples)} | sources={dict(sc)}", flush=True)
    print(f"  rooms: {dict(rc.most_common())}", flush=True)
    print(f"  top_furn: {dict(fc.most_common(16))}", flush=True)
    print(f"  wet_furn: toilet={fc['toilet']} basin={fc['basin']} shower={fc['shower']} bathtub={fc['bathtub']} counter={fc['counter']} sink={fc['sink']} stove={fc['stove']} fridge={fc['fridge']} washer={fc['washing machine']}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--slm-train", type=int, default=12000)
    args = ap.parse_args()

    t0 = time.time()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Alibaba 3D-FRONT (same 90/10 split seed=2026)
    with zipfile.ZipFile(TDF_ZIP, "r") as zf:
        all_tdf = sorted(n for n in zf.namelist() if n.endswith(".json") and not Path(n).name.startswith("."))
    rng = random.Random(2026)
    rng.shuffle(all_tdf)
    n_val = int(round(len(all_tdf) * 0.10))
    tdf_va_names = all_tdf[:n_val]
    tdf_tr_names = all_tdf[n_val:]

    print(f"1/3 Parsing Alibaba 3D-FRONT ({len(tdf_tr_names)} train / {len(tdf_va_names)} val apts)...", flush=True)
    n_ch = max(1, args.workers * 4)
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        tdf_tr = [s for part in ex.map(_parse_tdf_chunk, [tdf_tr_names[i::n_ch] for i in range(n_ch)]) for s in part]
        tdf_va = [s for part in ex.map(_parse_tdf_chunk, [tdf_va_names[i::n_ch] for i in range(n_ch)]) for s in part]
    print(f"  3D-FRONT rooms -> train={len(tdf_tr)}, val={len(tdf_va)} ({time.time()-t0:.1f}s)", flush=True)

    # 2. Kujiale SpatialLM (stream first slm_train + full val + full test)
    import kujiale_loader

    print(f"2/3 Parsing Kujiale SpatialLM (train up to {args.slm_train} + val/test)...", flush=True)
    slm_tr_recs = kujiale_loader.load_spatiallm_records(SLM_DIR / "spatiallm_train.json", max_records=args.slm_train)
    slm_va_recs = kujiale_loader.load_spatiallm_records(SLM_DIR / "spatiallm_val.json") + kujiale_loader.load_spatiallm_records(SLM_DIR / "spatiallm_test.json")
    slm_tr = [s for s in (_parse_slm_record(r) for r in slm_tr_recs) if s is not None]
    slm_va = [s for s in (_parse_slm_record(r) for r in slm_va_recs) if s is not None]
    print(f"  SpatialLM rooms -> train={len(slm_tr)}, val={len(slm_va)} ({time.time()-t0:.1f}s)", flush=True)

    # 3. AntPlan (505 architect plans, strong wet-room coverage)
    print("3/3 Parsing AntPlan (505 architect plans)...", flush=True)
    ant_tr, ant_va = _parse_antplan_all()
    print(f"  AntPlan rooms -> train={len(ant_tr)}, val={len(ant_va)} ({time.time()-t0:.1f}s)", flush=True)

    train_all = tdf_tr + slm_tr + ant_tr
    val_all = tdf_va + slm_va + ant_va
    _summarize("CITRON_V01_TRAIN", train_all)
    _summarize("CITRON_V01_VAL", val_all)

    p_tr = OUT_DIR / "citron_v01_train.pt"
    p_va = OUT_DIR / "citron_v01_val.pt"
    torch.save(train_all, p_tr)
    torch.save(val_all, p_va)
    print(f"Saved -> {p_tr} ({p_tr.stat().st_size/1e6:.1f} MB) & {p_va} ({p_va.stat().st_size/1e6:.1f} MB) in {time.time()-t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
