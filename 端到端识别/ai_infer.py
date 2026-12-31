"""Headless Pure-AI raw inference engine for the CAD workbench (ZERO post-processing).

Runs CADVectorNet inside `端到端识别/.venv` (PyTorch + Apple MPS) and outputs the
exact raw per-primitive predictions directly from the neural network:
- No snapping, extending, polygonize, or thickness/area filtering
- No Pass 2 orphan wall/window rescue
- No dashed-line beam derivation
- No ray-cast doorway synthesis or room hole derivation
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from dxf_predict import CLASSES_VIS, predict_dxf

WALL_CLASSES = {0, 1}
OTHER_CLS = 11


def _prim_to_coords(p: np.ndarray, ptype: int) -> list[list[float]] | None:
    """Convert raw primitive control points into exact polyline coordinates for rendering."""
    a = (float(p[0, 0]), float(p[0, 1]))
    b = (float(p[3, 0]), float(p[3, 1]))

    if ptype == 0:
        if math.hypot(b[0] - a[0], b[1] - a[1]) < 0.5:
            return None
        return [[round(a[0], 1), round(a[1], 1)], [round(b[0], 1), round(b[1], 1)]]

    if ptype == 2:
        # Circle stored as 4 quarter points (0, 90, 180, 270 deg)
        cx = float(np.mean(p[:, 0]))
        cy = float(np.mean(p[:, 1]))
        r = math.hypot(a[0] - cx, a[1] - cy)
        if r < 1.0:
            return None
        n_seg = 16
        return [
            [round(cx + r * math.cos(math.tau * k / n_seg), 1),
             round(cy + r * math.sin(math.tau * k / n_seg), 1)]
            for k in range(n_seg + 1)
        ]

    # Arc (ptype == 1): reconstruct smooth circular arc from (p0, p1, p3)
    pts4 = [(float(p[k, 0]), float(p[k, 1])) for k in range(4)]
    if math.hypot(pts4[3][0] - pts4[0][0], pts4[3][1] - pts4[0][1]) < 1.0 and math.hypot(pts4[1][0] - pts4[0][0], pts4[1][1] - pts4[0][1]) < 1.0:
        return None
    x1, y1 = pts4[0]
    x2, y2 = pts4[1]
    x3, y3 = pts4[3]
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-3:
        return [[round(x, 1), round(y, 1)] for x, y in pts4]
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    if not (10.0 <= r <= 50000.0):
        return [[round(x, 1), round(y, 1)] for x, y in pts4]
    a0 = math.atan2(y1 - uy, x1 - ux)
    a1 = math.atan2(y2 - uy, x2 - ux)
    a3 = math.atan2(y3 - uy, x3 - ux)
    ccw_1 = (a1 - a0) % math.tau
    ccw_3 = (a3 - a0) % math.tau
    sweep = ccw_3 if ccw_1 <= ccw_3 + 1e-4 else ccw_3 - math.tau
    n_seg = max(8, min(28, int(math.ceil(abs(sweep) * r / 120.0))))
    return [
        [round(ux + r * math.cos(a0 + sweep * k / n_seg), 1),
         round(uy + r * math.sin(a0 + sweep * k / n_seg), 1)]
        for k in range(n_seg + 1)
    ]


def build_payload(P, preds, probs, n_tiles: int, dt: float, model_name: str, with_clementine: bool = False) -> dict:
    """Workbench payload from raw predictions (shared with 端到端识别/bench so the cache equals production)."""
    raw_primitives: list[dict] = []
    wall_segs: list[list[list[float]]] = []
    counts: dict[str, int] = {}

    for i in range(len(preds)):
        cls = int(preds[i])
        if cls == OTHER_CLS:
            counts['other'] = counts.get('other', 0) + 1
            continue
        cls_name, cls_zh = CLASSES_VIS[cls][0], CLASSES_VIS[cls][1]
        counts[cls_name] = counts.get(cls_name, 0) + 1

        pts = _prim_to_coords(P['pts'][i], int(P['ptype'][i]))
        if not pts or len(pts) < 2:
            continue

        mid = pts[len(pts) // 2]
        prob = float(probs[i, cls]) if probs.ndim == 2 and cls < probs.shape[1] else 0.0
        raw_primitives.append({
            'cls': cls,
            'cls_name': cls_name,
            'cls_zh': cls_zh,
            'prob': round(prob, 4),
            'ptype': int(P['ptype'][i]),
            'points': pts,
            'anchor': mid,
        })
        if cls in WALL_CLASSES:
            wall_segs.append([pts[0], pts[-1]])

    wall_n = counts.get('wall', 0) + counts.get('curtain_wall', 0)
    win_n = counts.get('window', 0)
    door_n = sum(counts.get(k, 0) for k in ('door_single', 'door_double', 'door_sliding', 'door_other'))
    flue_n = counts.get('flue', 0)
    opening_n = counts.get('opening', 0)
    misc_n = sum(counts.get(k, 0) for k in ('railing', 'stairs', 'elevator'))

    clementine_out = None
    if with_clementine:
        try:
            from clementine.infer import active_clementine_checkpoint, infer_rooms_from_primitives
            if active_clementine_checkpoint():
                clementine_out = infer_rooms_from_primitives(raw_primitives)
        except Exception as exc:
            clementine_out = {'rooms': [], 'error': str(exc), 'summary': {'model': 'Clementine', 'n_rooms': 0}}

    payload = {
        'ok': True,
        'raw': True,
        'model': model_name,
        'raw_primitives': raw_primitives,
        'wall_segs': wall_segs,
        'clementine': clementine_out,
        'stats': {
            'infer_ms': round(dt * 1000.0, 1),
            'tiles': n_tiles,
            'primitives': int(len(preds)),
            'wall_lines': wall_n,
            'window_lines': win_n,
            'door_lines': door_n,
            'flue_lines': flue_n,
            'opening_lines': opening_n,
            'misc_lines': misc_n,
            'other_lines': counts.get('other', 0),
        },
    }
    return payload


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('dxf', help='Path to input DXF')
    ap.add_argument('--unit', default='auto')
    ap.add_argument('--scope', default='')
    ap.add_argument('--region', default='')
    ap.add_argument('--ckpt', default=str(BASE_DIR / '模型/cad_vector_v02.pt'))
    ap.add_argument('--device', default='auto', choices=['auto', 'mps', 'cpu'])
    ap.add_argument('--with-clementine', action='store_true', help='Also run experimental Clementine cell-partition inference')
    args = ap.parse_args()

    ckpt_path = Path(args.ckpt)
    if not ckpt_path.exists():
        ckpt_path = BASE_DIR / '模型/cad_vector_v01.pt'
    if not ckpt_path.exists():
        raise FileNotFoundError(f'找不到模型权重文件: {args.ckpt}')

    region = args.region or None
    P, preds, probs, n_tiles, dt = predict_dxf(
        Path(args.dxf), ckpt_path,
        unit=args.unit, scope=args.scope, region=region,
        ignore_dashed=True,
        force_device=args.device,
        return_dashed=False,
    )

    payload = build_payload(P, preds, probs, n_tiles, dt, ckpt_path.stem, args.with_clementine)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')))


if __name__ == '__main__':
    main()
