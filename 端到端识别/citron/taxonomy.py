"""Unified taxonomy, native-vector boundary tokenization, bin quantization & symmetry augmentation for Citron."""

from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

# 11 room categories aligned 1-to-1 with workbench `LayoutEngine.classifyRoom`
ROOM_CATEGORIES: Tuple[str, ...] = (
    "living-dining",  # 0 客餐厅
    "living",         # 1 客厅
    "dining",         # 2 餐厅
    "master-bed",     # 3 主卧
    "bedroom",        # 4 次卧/卧室
    "study",          # 5 书房
    "kitchen",        # 6 厨房
    "bathroom",       # 7 卫生间
    "balcony",        # 8 阳台
    "entry",          # 9 玄关
    "other",          # 10 储藏间/衣帽间/过道/其他
)
ROOM_CAT_TO_ID: Dict[str, int] = {k: i for i, k in enumerate(ROOM_CATEGORIES)}
NUM_ROOM_CATS = len(ROOM_CATEGORIES)

# 22 furniture classes aligned 1-to-1 with workbench `LayoutEngine.TYPE_LABELS`
FURN_TYPES: Tuple[str, ...] = (
    "bed",              # 0 床
    "nightstand",       # 1 床头柜
    "wardrobe",         # 2 衣柜
    "sofa",             # 3 沙发
    "armchair",         # 4 单人沙发/休闲椅
    "coffee table",     # 5 茶几
    "tv cabinet",       # 6 电视柜
    "dining set",       # 7 餐桌椅
    "desk",             # 8 书桌/梳妆台
    "bookcase",         # 9 书柜
    "cabinet",          # 10 定制柜/餐边柜/储物柜
    "shoe cabinet",     # 11 鞋柜
    "counter",          # 12 厨房台面/橱柜
    "sink",             # 13 水槽
    "stove",            # 14 燃气灶
    "fridge",           # 15 冰箱
    "toilet",           # 16 马桶
    "basin",            # 17 洗手盆/浴室柜
    "shower",           # 18 淋浴间
    "bathtub",          # 19 浴缸
    "washing machine",  # 20 洗衣机
    "lounge set",       # 21 休闲桌椅
)
FURN_TO_ID: Dict[str, int] = {k: i for i, k in enumerate(FURN_TYPES)}
NUM_FURN_TYPES = len(FURN_TYPES)
END_TOKEN = NUM_FURN_TYPES       # 22
BOS_TOKEN = NUM_FURN_TYPES + 1   # 23
VOCAB_SIZE = NUM_FURN_TYPES + 2  # 24 (decoder input vocab)
OUT_CLS_SIZE = NUM_FURN_TYPES + 1  # 23 (0..21 + END)

# Architectural priority for canonical autoregressive sequence ordering (lower = generated earlier)
FURN_PRIORITY: Dict[int, int] = {
    FURN_TO_ID["bed"]: 0,
    FURN_TO_ID["sofa"]: 0,
    FURN_TO_ID["counter"]: 0,
    FURN_TO_ID["shower"]: 0,
    FURN_TO_ID["bathtub"]: 0,
    FURN_TO_ID["dining set"]: 1,
    FURN_TO_ID["desk"]: 1,
    FURN_TO_ID["shoe cabinet"]: 1,
    FURN_TO_ID["washing machine"]: 1,
    FURN_TO_ID["wardrobe"]: 2,
    FURN_TO_ID["tv cabinet"]: 2,
    FURN_TO_ID["coffee table"]: 2,
    FURN_TO_ID["fridge"]: 2,
    FURN_TO_ID["basin"]: 2,
    FURN_TO_ID["toilet"]: 2,
    FURN_TO_ID["bookcase"]: 3,
    FURN_TO_ID["cabinet"]: 3,
    FURN_TO_ID["lounge set"]: 3,
    FURN_TO_ID["armchair"]: 4,
    FURN_TO_ID["nightstand"]: 4,
    FURN_TO_ID["sink"]: 4,
    FURN_TO_ID["stove"]: 4,
}

# Items whose back naturally snaps flush against a solid wall
WALL_HUGGING_TYPES = {
    "bed", "wardrobe", "sofa", "tv cabinet", "desk", "bookcase", "cabinet",
    "shoe cabinet", "counter", "fridge", "toilet", "basin", "shower",
    "bathtub", "washing machine",
}

TALL_TYPES = {"wardrobe", "bookcase", "shoe cabinet", "fridge"}
BUILTIN_TYPES = {"sink", "stove"}

# Reasonable realistic size clamps in meters (min_w, max_w, min_d, max_d)
SIZE_BOUNDS_M: Dict[str, Tuple[float, float, float, float]] = {
    "bed": (1.00, 2.40, 1.80, 2.35),
    "nightstand": (0.35, 0.70, 0.35, 0.60),
    "wardrobe": (0.80, 3.20, 0.48, 0.72),
    "sofa": (1.30, 3.60, 0.75, 1.80),
    "armchair": (0.55, 1.15, 0.55, 1.10),
    "coffee table": (0.60, 1.60, 0.45, 1.10),
    "tv cabinet": (1.10, 3.20, 0.32, 0.55),
    "dining set": (0.90, 2.40, 0.80, 1.80),
    "desk": (0.80, 2.00, 0.45, 0.85),
    "bookcase": (0.60, 2.60, 0.28, 0.50),
    "cabinet": (0.55, 2.60, 0.32, 0.65),
    "shoe cabinet": (0.65, 2.20, 0.30, 0.46),
    "counter": (0.90, 3.40, 0.52, 0.72),
    "sink": (0.45, 1.00, 0.38, 0.58),
    "stove": (0.55, 0.95, 0.40, 0.56),
    "fridge": (0.55, 1.05, 0.55, 0.78),
    "toilet": (0.36, 0.52, 0.60, 0.78),
    "basin": (0.48, 1.40, 0.38, 0.60),
    "shower": (0.75, 1.45, 0.75, 1.30),
    "bathtub": (1.20, 1.95, 0.68, 0.95),
    "washing machine": (0.52, 0.72, 0.52, 0.72),
    "lounge set": (0.70, 1.80, 0.65, 1.40),
}

# Discretization grids (multi-modal exact categorical predictions)
POS_BINS = 128
POS_MIN, POS_MAX = -1.05, 1.05
SIZE_BINS = 64
SIZE_MIN, SIZE_MAX = 0.25, 3.60  # meters
ORI_BINS = 16  # 22.5 deg steps, 0=North back (0 deg), 4=West back (+90 deg), 8=South back (180 deg), 12=East back (-90 deg)

MAX_BOUNDARY_SEGS = 48
MAX_FURN_ITEMS = 16
BOUNDARY_DIM = 12
ROOM_GLOBAL_DIM = 8
FURN_CONT_DIM = 6  # [x_norm, y_norm, w_norm, d_norm, sin_a, cos_a]


def quantize_pos(v: float) -> int:
    t = (max(POS_MIN, min(POS_MAX, v)) - POS_MIN) / (POS_MAX - POS_MIN)
    return min(POS_BINS - 1, max(0, int(round(t * (POS_BINS - 1)))))


def dequantize_pos(b: int) -> float:
    return POS_MIN + (b / (POS_BINS - 1)) * (POS_MAX - POS_MIN)


def quantize_size(m: float) -> int:
    t = (max(SIZE_MIN, min(SIZE_MAX, m)) - SIZE_MIN) / (SIZE_MAX - SIZE_MIN)
    return min(SIZE_BINS - 1, max(0, int(round(t * (SIZE_BINS - 1)))))


def dequantize_size(b: int) -> float:
    return SIZE_MIN + (b / (SIZE_BINS - 1)) * (SIZE_MAX - SIZE_MIN)


def quantize_angle(rad: float) -> int:
    a = rad % math.tau
    return int(round(a / math.tau * ORI_BINS)) % ORI_BINS


def dequantize_angle(b: int) -> float:
    rad = (b % ORI_BINS) * (math.tau / ORI_BINS)
    if rad > math.pi:
        rad -= math.tau
    return rad


def angle_rad_to_back(rad: float) -> str:
    """Snap CAD angle (rad) to nearest cardinal back direction matching LayoutEngine."""
    deg = math.degrees(rad) % 360.0
    # N=0, W=90, S=180, E=270 (-90)
    idx = int(round(deg / 90.0)) % 4
    return ("N", "W", "S", "E")[idx]


def front_vec_to_cad_rad(fx: float, fy: float) -> float:
    """Convert a 2D CAD front-facing vector (fx, fy) to LayoutEngine CAD angle (rad).
    LayoutEngine convention: back='N' (0 deg) -> front=(0, -1); back='W' (+90 deg) -> front=(+1, 0).
    """
    return math.atan2(fx, -fy)


def sort_furniture_canonical(items: List[dict]) -> List[dict]:
    """Order furniture items in architectural anchor-first sequence."""
    return sorted(
        items,
        key=lambda it: (
            FURN_PRIORITY.get(int(it["cls"]), 5),
            -(float(it["w_m"]) * float(it["d_m"])),
            round(float(it["x_norm"]), 2),
            round(float(it["y_norm"]), 2),
        ),
    )


def build_boundary_tokens(
    segs: Sequence[Tuple[float, float, float, float, float, float, int]],
    cx: float,
    cy: float,
    half_span: float,
    max_segs: int = MAX_BOUNDARY_SEGS,
) -> np.ndarray:
    """Encode room boundary segments into (N, 12) float32 tensor in normalized [-1, 1] coords.
    Each segment tuple: (x0_m, y0_m, x1_m, y1_m, nx_in, ny_in, kind)
      kind: 0=wall, 1=window, 2=door/opening/obstacle
    """
    inv_s = 1.0 / max(half_span, 0.5)
    scored = []
    for x0, y0, x1, y1, nx, ny, kind in segs:
        L = math.hypot(x1 - x0, y1 - y0)
        if L < 0.08:
            continue
        # Prioritize windows/doors and longer walls if > max_segs
        prio = (10.0 if kind in (1, 2) else 0.0) + L
        scored.append((prio, x0, y0, x1, y1, nx, ny, kind, L))
    if len(scored) > max_segs:
        scored.sort(key=lambda t: -t[0])
        scored = scored[:max_segs]
    # Sort spatially by angle around room center for clean structural ordering
    scored.sort(key=lambda t: math.atan2(0.5 * (t[2] + t[4]) - cy, 0.5 * (t[1] + t[3]) - cx))

    out = np.zeros((len(scored), BOUNDARY_DIM), dtype=np.float32)
    for i, (_, x0, y0, x1, y1, nx, ny, kind, L) in enumerate(scored):
        ux0, uy0 = (x0 - cx) * inv_s, (y0 - cy) * inv_s
        ux1, uy1 = (x1 - cx) * inv_s, (y1 - cy) * inv_s
        out[i] = (
            ux0,
            uy0,
            ux1,
            uy1,
            0.5 * (ux0 + ux1),
            0.5 * (uy0 + uy1),
            nx,
            ny,
            math.log1p(L),
            1.0 if kind == 0 else 0.0,
            1.0 if kind == 1 else 0.0,
            1.0 if kind == 2 else 0.0,
        )
    return out


def augment_dihedral(
    b_feats: np.ndarray,
    room_global: np.ndarray,
    items_cont: np.ndarray,
    rot_k: int,
    flip_x: bool,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Exact 8-fold dihedral (4x 90-deg CCW rotation + X mirror) augmentation on native vectors.
    b_feats: (B, 12)
    room_global: (8,) -> [log_w, log_h, log_area, aspect, half_span_log, n_win_log, n_door_log, is_wet]
    items_cont: (T, 6) -> [x_norm, y_norm, w_m, d_m, sin_a, cos_a]
    """
    bf = b_feats.copy()
    rg = room_global.copy()
    ic = items_cont.copy()

    def _rot_xy(x: np.ndarray, y: np.ndarray, k: int):
        if k == 1:
            return -y, x
        if k == 2:
            return -x, -y
        if k == 3:
            return y, -x
        return x, y

    if flip_x:
        bf[:, 0] = -bf[:, 0]
        bf[:, 2] = -bf[:, 2]
        bf[:, 4] = -bf[:, 4]
        bf[:, 6] = -bf[:, 6]
        if len(ic):
            ic[:, 0] = -ic[:, 0]
            # Mirroring X flips front_x -> -front_x while front_y stays same => sin(a) flips sign!
            ic[:, 4] = -ic[:, 4]

    k = rot_k % 4
    if k:
        bf[:, 0], bf[:, 1] = _rot_xy(bf[:, 0], bf[:, 1], k)
        bf[:, 2], bf[:, 3] = _rot_xy(bf[:, 2], bf[:, 3], k)
        bf[:, 4], bf[:, 5] = _rot_xy(bf[:, 4], bf[:, 5], k)
        bf[:, 6], bf[:, 7] = _rot_xy(bf[:, 6], bf[:, 7], k)
        if k in (1, 3):
            # Swap room_w and room_h logs + invert aspect
            rg[0], rg[1] = rg[1], rg[0]
            rg[3] = 1.0 / max(rg[3], 0.1)
        if len(ic):
            ic[:, 0], ic[:, 1] = _rot_xy(ic[:, 0], ic[:, 1], k)
            # Rotate front vector (sin_a, -cos_a) CCW by k*90 deg
            fx, fy = ic[:, 4].copy(), -ic[:, 5].copy()
            fx, fy = _rot_xy(fx, fy, k)
            ic[:, 4] = fx
            ic[:, 5] = -fy

    return bf, rg, ic
