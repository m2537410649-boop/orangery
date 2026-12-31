"""Build high-priority training shard from designer-verified samples in `端到端识别/修正集/`.

Each sample consists of `<stem>.dxf` + `<stem>.truth.json` (saved directly by the workbench
with the designer's final verified features, unit, scope, and optional crop region).
Also supports legacy `<stem>.修正.json` files if placed manually.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from build_survey_dataset import (
    DOOR_SINGLE_CLS,
    FLUE_CLS,
    OTHER_CLS,
    WALL_CLS,
    WIN_CLS,
    apply_correction_json,
    save_shard,
)
from dxf_predict import build_tile_graph, extract_dxf_primitives, tile_windows

ROOT = BASE_DIR.parent
if str(ROOT / 'tools') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tools'))
if str(ROOT / '工作台') not in sys.path:
    sys.path.insert(0, str(ROOT / '工作台'))

import recognition
from holdout_guard import reserved


def _prim_geom(pts: np.ndarray, ptype: int) -> LineString:
    """Reconstruct smooth circular arc geometry for ptype==1 so concave inner arcs match exact truth polygons."""
    if ptype != 1:
        return LineString(pts)
    x1, y1 = float(pts[0, 0]), float(pts[0, 1])
    x2, y2 = float(pts[1, 0]), float(pts[1, 1])
    x3, y3 = float(pts[3, 0]), float(pts[3, 1])
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-3:
        return LineString(pts)
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    if not (10.0 <= r <= 50000.0):
        return LineString(pts)
    a0 = math.atan2(y1 - uy, x1 - ux)
    a1 = math.atan2(y2 - uy, x2 - ux)
    a3 = math.atan2(y3 - uy, x3 - ux)
    ccw_1 = (a1 - a0) % math.tau
    ccw_3 = (a3 - a0) % math.tau
    sweep = ccw_3 if ccw_1 <= ccw_3 + 1e-4 else ccw_3 - math.tau
    n_seg = max(12, min(32, int(math.ceil(abs(sweep) * r / 80.0))))
    coords = [(ux + r * math.cos(a0 + sweep * k / n_seg), uy + r * math.sin(a0 + sweep * k / n_seg)) for k in range(n_seg + 1)]
    return LineString(coords)


def label_primitives_from_truth(P: dict, features: list[dict]) -> np.ndarray:
    """Project final verified workbench features onto DXF primitives with clean priority."""
    n = len(P['ptype'])
    y = np.full(n, OTHER_CLS, dtype=np.int16)
    if n == 0:
        return y

    wall_geoms, win_geoms, door_geoms, flue_geoms = [], [], [], []
    for f in features:
        if f.get('referenceFace') or len(f.get('points') or []) < 2:
            continue
        k = f.get('kind')
        pts = f['points']
        if k == 'flue' and len(pts) >= 3:
            p = Polygon(pts)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty and p.geom_type == 'Polygon':
                flue_geoms.append(p)
        elif k in ('wall-load', 'wall-partition', 'column') and len(pts) >= 3:
            p = Polygon(pts)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty and p.geom_type == 'Polygon':
                wall_geoms.append(p.boundary)
                for h in f.get('holes') or []:
                    if len(h) >= 3:
                        wall_geoms.append(LineString(list(h) + [h[0]]))
        elif k == 'wall':
            # ONLY trust solid wall polygons or designer-edited/manual wall lines;
            # NEVER treat rule-engine unconfirmed non-solid `待核墙体` (13mm clutter/mascot lines!) as wall truth!
            if len(pts) >= 3 and f.get('solid'):
                p = Polygon(pts)
                if not p.is_valid:
                    p = p.buffer(0)
                if not p.is_empty and p.geom_type == 'Polygon':
                    wall_geoms.append(p.boundary)
            elif len(pts) >= 2 and (f.get('edited') or f.get('reviewed') or str(f.get('id', '')).startswith('manual-')):
                wall_geoms.append(LineString(pts))
        elif k == 'window':
            if len(pts) >= 3:
                p = Polygon(pts)
                if not p.is_valid:
                    p = p.buffer(0)
                if not p.is_empty and p.geom_type == 'Polygon':
                    win_geoms.append(p)
            else:
                win_geoms.append(LineString(pts).buffer(60.0))
        elif k == 'door':
            door_geoms.append(LineString(pts).buffer(80.0))

    flue_union = unary_union(flue_geoms).buffer(14.0) if flue_geoms else None
    wall_union = unary_union(wall_geoms).buffer(14.0) if wall_geoms else None
    win_union = unary_union(win_geoms).buffer(16.0) if win_geoms else None
    door_union = unary_union(door_geoms) if door_geoms else None

    for i in range(n):
        line = _prim_geom(P['pts'][i], int(P['ptype'][i]))
        L = max(1e-3, line.length)
        if flue_union is not None and line.intersection(flue_union).length >= 0.70 * L:
            y[i] = FLUE_CLS
            continue
        if win_union is not None and line.intersection(win_union).length >= 0.65 * L:
            y[i] = WIN_CLS
            continue
        if wall_union is not None and line.intersection(wall_union).length >= 0.62 * L:
            y[i] = WALL_CLS
            continue
        if door_union is not None and line.intersection(door_union).length >= 0.65 * L:
            y[i] = DOOR_SINGLE_CLS
            continue
    return y


def process_human_sample(dxf_path: Path, truth_path: Path) -> list[dict]:
    meta = json.loads(truth_path.read_text(encoding='utf-8'))
    unit = meta.get('unit') or 'auto'
    raw_scope = meta.get('scope') or ''
    if raw_scope.startswith('region:'):
        region = raw_scope[7:]
        scope = meta.get('baseScope') or 'model'
    else:
        region = None
        scope = raw_scope

    if 'features' in meta and isinstance(meta['features'], list):
        features = meta['features']
    else:
        # Legacy 修正.json fallback
        rule_res = recognition.analyze(dxf_path, unit, scope, region, engine='rule')
        features, _ = apply_correction_json(rule_res.get('features') or [], truth_path)

    P, _, _ = extract_dxf_primitives(dxf_path, unit=unit, scope=scope, region=region)
    if len(P['dash']):
        keep = ~P['dash']
        P = {k: v[keep] for k, v in P.items()}
    if len(P['ptype']) < 8:
        return []

    y_all = label_primitives_from_truth(P, features)
    mid = P['pts'].mean(1)
    tiles = []
    for w, idx in tile_windows(mid):
        x, ei, ea = build_tile_graph(P, idx, w)
        yi = y_all[idx]
        if int((yi == WALL_CLS).sum() + (yi == WIN_CLS).sum()) < 4:
            continue
        ne = ei.shape[1]
        same_struct = ((yi[ei[0]] == yi[ei[1]]) & (yi[ei[0]] != OTHER_CLS)).astype(np.uint8) if ne else np.zeros(0, dtype=np.uint8)
        emask = ((yi[ei[0]] != OTHER_CLS) | (yi[ei[1]] != OTHER_CLS)) if ne else np.zeros(0, dtype=bool)
        tiles.append({
            'x': x.astype(np.float32),
            'pts': P['pts'][idx].astype(np.float32),
            'ptype': P['ptype'][idx].astype(np.int8),
            'y': yi.astype(np.int16),
            'inst': np.full(len(idx), -1, dtype=np.int32),
            'raw': np.full(len(idx), -1, dtype=np.int16),
            'edge_index': ei.astype(np.int32),
            'edge_attr': ea.astype(np.float32),
            'edge_y': same_struct,
            'edge_mask': emask,
            'source': dxf_path.name,
            'human_corrected': True,
        })
    return tiles


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--corr-dir', default=str(BASE_DIR / '修正集'))
    ap.add_argument('--out', default=str(BASE_DIR / '数据/survey/human/human-00000.npz'))
    args = ap.parse_args()

    corr_dir = Path(args.corr_dir)
    out_path = Path(args.out)
    tiles: list[dict] = []
    processed = 0

    if corr_dir.exists():
        for truth_path in sorted(list(corr_dir.glob('*.truth.json')) + list(corr_dir.glob('*.修正.json'))):
            stem = truth_path.name.replace('.truth.json', '').replace('.修正.json', '')
            dxf_path = corr_dir / f'{stem}.dxf'
            if not dxf_path.exists():
                continue
            if reserved(dxf_path.read_bytes()):
                raise ValueError(f'独立检查图不能加入训练集 {dxf_path}')
            try:
                t_list = process_human_sample(dxf_path, truth_path)
                tiles.extend(t_list)
                processed += 1
                print(f'  [OK] {stem}: {len(t_list)} tiles', flush=True)
            except Exception as exc:
                print(f'  [SKIP] {stem}: {exc}', flush=True)

    if tiles:
        save_shard(tiles, out_path)
    elif out_path.exists():
        out_path.unlink()
    print(f'HUMAN_SHARD_DONE samples={processed} tiles={len(tiles)}', flush=True)


if __name__ == '__main__':
    main()
