"""Convert real survey DXFs (+ optional workbench 修正.json overrides) into FloorPlanCAD-format .npz shards.

Supports two modes:
1. Domain bootstrap: builds primitive-level labels from verified recognition outputs on training DXFs
   (strictly holding out test DXFs to prevent leakage).
2. Human correction flywheel: any `<stem>.修正.json` placed in `端到端识别/修正集/` overrides the labels
   with the designer's manual additions/deletions/edits.
"""
import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union
from shapely.strtree import STRtree

from dxf_predict import (
    build_tile_graph,
    extract_dxf_primitives,
    tile_windows,
)
from vector_net import TARGET_CLASSES

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'tools') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tools'))
if str(ROOT / '工作台') not in sys.path:
    sys.path.insert(0, str(ROOT / '工作台'))

import recognition
from holdout_guard import reserved
from survey_overlap import signatures, check_overlap

WALL_CLS = TARGET_CLASSES.index('wall')
WIN_CLS = TARGET_CLASSES.index('window')
DOOR_SINGLE_CLS = TARGET_CLASSES.index('door_single')
OTHER_CLS = TARGET_CLASSES.index('other')
FLUE_CLS = TARGET_CLASSES.index('flue')

# Strictly held-out test drawings (never included in training!)
DEFAULT_HOLDOUT = {'一整套设计图纸.dxf', '新測試_量房.dxf'}


def apply_correction_json(features, corr_path: Path):
    """Apply deleted / revised features from a workbench 修正.json onto base features."""
    data = json.loads(corr_path.read_text(encoding='utf-8'))
    deleted = set(data.get('deleted') or [])
    by_id = {f['id']: f for f in features if f['id'] not in deleted}
    for row in data.get('revised') or []:
        by_id[row['id']] = row
    return list(by_id.values()), data


def label_primitives_from_features(P, features):
    """Assign each DXF primitive its ground-truth semantic class from solid walls / windows / doors."""
    n = len(P['ptype'])
    y = np.full(n, OTHER_CLS, dtype=np.int16)
    if n == 0:
        return y

    wall_geoms, win_geoms, door_geoms, flue_geoms = [], [], [], []
    for f in features:
        if f.get('referenceFace') or len(f.get('points') or []) < 2:
            continue
        k = f['kind']
        pts = f['points']
        if k == 'flue' and len(pts) >= 3:
            p = Polygon(pts)
            if not p.is_valid:
                p = p.buffer(0)
            if not p.is_empty and p.geom_type == 'Polygon':
                flue_geoms.append(p)
        elif k in ('wall-load', 'wall-partition') and f.get('solid') and len(pts) >= 3:
            p = Polygon(pts)
            if p.is_valid and not p.is_empty:
                wall_geoms.append(p.boundary)
                for h in f.get('holes') or []:
                    if len(h) >= 3:
                        wall_geoms.append(LineString(list(h) + [h[0]]))
        elif k == 'wall' and f.get('solid') and len(pts) >= 3:
            p = Polygon(pts)
            if p.is_valid and not p.is_empty:
                wall_geoms.append(p.boundary)
        elif k == 'window':
            if len(pts) >= 3:
                p = Polygon(pts)
                if p.is_valid and not p.is_empty:
                    win_geoms.append(p)
            else:
                win_geoms.append(LineString(pts).buffer(60))
        elif k == 'door':
            door_geoms.append(LineString(pts).buffer(80))

    flue_union = unary_union(flue_geoms).buffer(14.0) if flue_geoms else None
    wall_union = unary_union(wall_geoms).buffer(12.0) if wall_geoms else None
    win_union = unary_union(win_geoms).buffer(15.0) if win_geoms else None
    door_union = unary_union(door_geoms) if door_geoms else None

    for i in range(n):
        p = P['pts'][i]
        pt = int(P['ptype'][i])
        if pt == 1:
            x1, y1 = float(p[0, 0]), float(p[0, 1])
            x2, y2 = float(p[1, 0]), float(p[1, 1])
            x3, y3 = float(p[3, 0]), float(p[3, 1])
            dd = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
            if abs(dd) >= 1e-3:
                ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / dd
                uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / dd
                rr = math.hypot(x1 - ux, y1 - uy)
                if 10.0 <= rr <= 50000.0:
                    a0 = math.atan2(y1 - uy, x1 - ux)
                    a1 = math.atan2(y2 - uy, x2 - ux)
                    a3 = math.atan2(y3 - uy, x3 - ux)
                    sw = (a3 - a0) % math.tau if ((a1 - a0) % math.tau) <= ((a3 - a0) % math.tau) + 1e-4 else ((a3 - a0) % math.tau) - math.tau
                    ns = max(12, min(32, int(math.ceil(abs(sw) * rr / 80.0))))
                    line = LineString([(ux + rr * math.cos(a0 + sw * k / ns), uy + rr * math.sin(a0 + sw * k / ns)) for k in range(ns + 1)])
                else:
                    line = LineString(p)
            else:
                line = LineString(p)
        else:
            line = LineString(p)
        L = max(1e-3, line.length)
        # Priority: flue/pipe shaft > window > wall > door
        if flue_union is not None and line.intersection(flue_union).length >= 0.70 * L:
            y[i] = FLUE_CLS
            continue
        if win_union is not None and line.intersection(win_union).length >= 0.72 * L:
            y[i] = WIN_CLS
            continue
        if wall_union is not None and line.intersection(wall_union).length >= 0.68 * L:
            y[i] = WALL_CLS
            continue
        if door_union is not None and line.intersection(door_union).length >= 0.65 * L:
            y[i] = DOOR_SINGLE_CLS
            continue
    return y


def process_one_dxf(dxf_path: Path, corr_path: Path = None):
    unit, scope, region = 'auto', '', None
    if corr_path and corr_path.exists():
        cdata = json.loads(corr_path.read_text(encoding='utf-8'))
        unit = cdata.get('unit') or 'auto'
        sc = cdata.get('scope') or ''
        if sc.startswith('region:'):
            region = sc[7:]
            scope = cdata.get('baseScope') or 'model'
        elif sc:
            scope = sc

    rule_res = recognition.analyze(dxf_path, unit, scope, region, engine='rule')
    if rule_res.get('needsUnit') or rule_res.get('needsRegion'):
        return []
    features = rule_res['features']
    if corr_path and corr_path.exists():
        features, _ = apply_correction_json(features, corr_path)

    P, win, _ = extract_dxf_primitives(dxf_path, unit=unit, scope=scope, region=region)
    if len(P['dash']):
        keep = ~P['dash']
        P = {k: v[keep] for k, v in P.items()}
    if len(P['ptype']) < 12:
        return []

    y_all = label_primitives_from_features(P, features)
    mid = P['pts'].mean(1)
    tiles = []
    for w, idx in tile_windows(mid):
        x, ei, ea = build_tile_graph(P, idx, w)
        yi = y_all[idx]
        if int((yi == WALL_CLS).sum()) < 8:
            continue
        ne = ei.shape[1]
        # Same-class edge supervision for wall/window/door continuity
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
            'human_corrected': bool(corr_path and corr_path.exists()),
        })
    return tiles


def save_shard(tiles, out_path: Path):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    node_ptr = np.cumsum([0] + [len(t['y']) for t in tiles]).astype(np.int64)
    edge_ptr = np.cumsum([0] + [t['edge_index'].shape[1] for t in tiles]).astype(np.int64)
    arrays = {
        'node_ptr': node_ptr,
        'edge_ptr': edge_ptr,
        'edge_index': np.concatenate([t['edge_index'] for t in tiles], axis=1) if tiles else np.zeros((2, 0), dtype=np.int32),
    }
    for key in ('x', 'pts', 'ptype', 'y', 'inst', 'raw', 'edge_attr', 'edge_y', 'edge_mask'):
        arrays[key] = np.concatenate([t[key] for t in tiles], axis=0)
    check_overlap(signatures(arrays['pts']))
    np.savez_compressed(out_path, **arrays)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=str(Path(__file__).parent / '数据/survey/train/survey-00000.npz'))
    ap.add_argument('--corrections-dir', default=str(Path(__file__).parent / '修正集'))
    ap.add_argument('--holdout', nargs='*', default=sorted(DEFAULT_HOLDOUT))
    args = ap.parse_args()

    holdout = DEFAULT_HOLDOUT | set(args.holdout)
    corr_dir = Path(args.corrections_dir)
    corr_map = {}
    if corr_dir.exists():
        for cp in corr_dir.glob('*.修正.json'):
            stem = cp.name[:-len('.修正.json')]
            corr_map[stem] = cp

    dxfs = sorted(list((ROOT / 'tests/real').glob('*.dxf')) + list((ROOT / '参考图纸').glob('*.dxf')))
    all_tiles = []
    t0 = time.time()
    for p in dxfs:
        if p.name in holdout or reserved(p.read_bytes()):
            print(f'  [HOLDOUT] {p.name} (excluded for honest unseen evaluation)')
            continue
        cp = corr_map.get(p.stem)
        try:
            tiles = process_one_dxf(p, cp)
        except Exception as exc:
            print(f'  [SKIP] {p.name}: {exc}')
            continue
        if not tiles:
            print(f'  [SKIP] {p.name}: multi-sheet / no region')
            continue
        n_nodes = sum(len(t['y']) for t in tiles)
        n_walls = sum(int((t['y'] == WALL_CLS).sum()) for t in tiles)
        n_wins = sum(int((t['y'] == WIN_CLS).sum()) for t in tiles)
        tag = 'HUMAN-CORR' if cp else 'AUTO'
        print(f'  [OK {tag:10s}] {p.name:28s}: {len(tiles)} tile(s), {n_nodes:4d} nodes (wall={n_walls}, win={n_wins})')
        all_tiles.extend(tiles)

    out_path = Path(args.out)
    save_shard(all_tiles, out_path)
    print(f'\nSaved {len(all_tiles)} survey tiles -> {out_path} in {time.time() - t0:.1f}s')


if __name__ == '__main__':
    main()
