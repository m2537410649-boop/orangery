"""Clementine 房间命名模型大规模盲测（RPLAN 中国住宅 + ResPlan test 集）。

用法（需要 PyTorch 环境）：
    端到端识别/.venv/bin/python 端到端识别/bench/clementine_eval.py --rplan-n 150 --resplan-n 150
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import random
import sys
import time
import zipfile

import numpy as np
from PIL import Image
from shapely.geometry import LineString, Polygon
import torch

ROOT = Path(__file__).resolve().parents[2]
AI_DIR = ROOT / '端到端识别'
RESULTS = AI_DIR / 'bench' / 'results'
sys.path.insert(0, str(AI_DIR))

from clementine.infer import active_clementine_checkpoint, load_clementine  # noqa: E402
from clementine.rplan_cn_loader import parse_rplan_cn_image  # noqa: E402
from clementine.taxonomy import (  # noqa: E402
    CLASS_TO_ID,
    IGNORE_LABEL,
    ROOM_CLASSES,
    ROOM_CLASS_ZH,
    SOURCE_LABEL_MAP,
    compute_room_graph_features,
)


def _predict_graph(model, room_polys, ext_wall_lens, win_counts, win_total_lens, has_ext_door, shaft_counts, door_edges, wall_adj_edges):
    n = len(room_polys)
    x, edge_index, edge_attr = compute_room_graph_features(
        room_polys=room_polys,
        ext_wall_lens=ext_wall_lens,
        win_counts=win_counts,
        win_total_lens=win_total_lens,
        has_ext_door=has_ext_door,
        shaft_counts=shaft_counts,
        door_edges=door_edges,
        wall_adj_edges=wall_adj_edges,
        has_shaft_info=any(shaft_counts),
        has_ext_door_info=any(has_ext_door),
    )
    with torch.no_grad():
        logits = model(
            torch.from_numpy(x),
            torch.from_numpy(edge_index),
            torch.from_numpy(edge_attr),
            torch.zeros((n,), dtype=torch.long),
            1,
        )
        preds = logits.argmax(dim=-1).numpy().tolist()
    return preds


def eval_rplan(model, n_samples: int, seed: int) -> dict:
    zpath = AI_DIR / '数据' / 'rplan_cn' / 'processed_dataset.zip'
    rng = random.Random(seed)
    conf = Counter()
    plans = rooms = correct = 0
    # RPLAN-CN maps storage/balcony together as storage (id 7); treat predicted balcony(4) or storage(7) as equivalent for that label
    t0 = time.time()
    with zipfile.ZipFile(zpath) as zf:
        pngs = [nm for nm in zf.namelist() if nm.endswith('.png')]
        rng.shuffle(pngs)
        for nm in pngs:
            if plans >= n_samples:
                break
            with zf.open(nm) as fh:
                arr = np.array(Image.open(fh).convert('RGB'))
            samp = parse_rplan_cn_image(arr, rng, keep_doors=True)
            if not samp or len(samp['gt_rooms']) < 4:
                continue
            n = len(samp['gt_rooms'])
            preds = _predict_graph(
                model,
                samp['gt_rooms'],
                samp['ext_wall_lens'],
                samp['win_counts'],
                samp['win_total_lens'],
                [False] * n,
                [0] * n,
                samp['door_edges'],
                samp['wall_adj_edges'],
            )
            plans += 1
            for gt, pr in zip(samp['gt_labels'], preds):
                rooms += 1
                conf[(ROOM_CLASSES[gt], ROOM_CLASSES[pr])] += 1
                if pr == gt or (gt == CLASS_TO_ID['storage'] and pr == CLASS_TO_ID['balcony']):
                    correct += 1
    return {
        'dataset': 'rplan_cn',
        'plans': plans,
        'rooms': rooms,
        'acc': round(correct / max(rooms, 1), 4),
        'elapsed_s': round(time.time() - t0, 2),
        'top_confusions': [(f'{g}->{p}', c) for (g, p), c in conf.most_common() if g != p][:10],
        'per_class': _per_class_stats(conf),
    }


def eval_resplan(model, n_samples: int, seed: int) -> dict:
    jpath = AI_DIR / '数据' / 'resplan' / 'test.jsonl'
    lines = jpath.read_text(encoding='utf-8').splitlines()
    rng = random.Random(seed + 19)
    rng.shuffle(lines)
    conf = Counter()
    plans = rooms = correct = 0
    t0 = time.time()
    for line in lines:
        if plans >= n_samples:
            break
        rec = json.loads(line)
        gt = rec.get('gt') or {}
        gt_rooms_raw = gt.get('rooms') or []
        gt_walls = gt.get('walls') or []
        if len(gt_rooms_raw) < 4 or not gt_walls:
            continue
        thks = [float(w['thickness']) for w in gt_walls if w.get('thickness') and w['thickness'] > 1.0]
        if not thks:
            continue
        scale = max(0.010, min(0.022, 0.20 / float(np.median(thks))))
        polys, labels = [], []
        for rm in gt_rooms_raw:
            pts = rm.get('polygon') or []
            if len(pts) < 3:
                continue
            p = Polygon([(pt[0] * scale, pt[1] * scale) for pt in pts])
            if not p.is_valid:
                p = p.buffer(0)
            if p.geom_type == 'MultiPolygon':
                p = max(p.geoms, key=lambda g: g.area)
            if p.geom_type != 'Polygon' or p.area < 0.8:
                continue
            lbl = str(rm.get('label') or '').upper()
            cid = SOURCE_LABEL_MAP.get(lbl, SOURCE_LABEL_MAP.get(lbl.replace('BATH', 'BATHROOM'), IGNORE_LABEL))
            if lbl == 'BATH':
                cid = CLASS_TO_ID['bathroom']
            polys.append(p)
            labels.append(cid)
        n = len(polys)
        if n < 4:
            continue

        # Compute exterior band, wall adjacency, door edges, windows
        from shapely.ops import unary_union
        shell = unary_union([p.buffer(0.25, join_style=2) for p in polys]).buffer(-0.25, join_style=2)
        outer_band = shell.boundary.buffer(0.30) if not shell.is_empty else None
        ext_wall_lens = [float(p.boundary.intersection(outer_band).length) if outer_band else 0.0 for p in polys]
        wall_adj_edges, door_edges = {}, {}
        bufs = [p.buffer(0.32) for p in polys]
        for i in range(n):
            for j in range(i + 1, n):
                if bufs[i].intersects(polys[j]):
                    sl = float(polys[i].boundary.intersection(bufs[j]).length)
                    if sl > 0.20:
                        wall_adj_edges[(i, j)] = sl
        win_counts = [0] * n
        win_total_lens = [0.0] * n
        has_ext_door = [False] * n
        for w in gt_walls:
            st, ed = w.get('start'), w.get('end')
            if not (st and ed):
                continue
            a = (st[0] * scale, st[1] * scale)
            b = (ed[0] * scale, ed[1] * scale)
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 1e-4:
                continue
            ux, uy = dx / L, dy / L
            for op in w.get('openings') or []:
                c = op.get('center')
                ww = float(op.get('width') or 0.0) * scale
                if not c or ww < 0.3:
                    continue
                cx, cy = c[0] * scale, c[1] * scale
                seg = LineString([(cx - ux * ww * 0.5, cy - uy * ww * 0.5), (cx + ux * ww * 0.5, cy + uy * ww * 0.5)])
                hit = [i for i in range(n) if bufs[i].intersects(seg)]
                if op.get('type') == 'window':
                    for i in hit:
                        win_counts[i] += 1
                        win_total_lens[i] += ww
                elif op.get('type') in ('door', 'front_door'):
                    if len(hit) >= 2:
                        k = (min(hit[0], hit[1]), max(hit[0], hit[1]))
                        door_edges[k] = max(door_edges.get(k, 0.0), ww)
                    elif len(hit) == 1 and w.get('type') == 'exterior':
                        has_ext_door[hit[0]] = True

        preds = _predict_graph(model, polys, ext_wall_lens, win_counts, win_total_lens, has_ext_door, [0] * n, door_edges, wall_adj_edges)
        plans += 1
        for gt_c, pr in zip(labels, preds):
            if gt_c == IGNORE_LABEL:
                continue
            rooms += 1
            conf[(ROOM_CLASSES[gt_c], ROOM_CLASSES[pr])] += 1
            if pr == gt_c:
                correct += 1

    return {
        'dataset': 'resplan_test',
        'plans': plans,
        'rooms': rooms,
        'acc': round(correct / max(rooms, 1), 4),
        'elapsed_s': round(time.time() - t0, 2),
        'top_confusions': [(f'{g}->{p}', c) for (g, p), c in conf.most_common() if g != p][:10],
        'per_class': _per_class_stats(conf),
    }


def _per_class_stats(conf: Counter) -> dict:
    out = {}
    for cls in ROOM_CLASSES:
        tp = conf[(cls, cls)]
        gt_tot = sum(c for (g, _), c in conf.items() if g == cls)
        pr_tot = sum(c for (_, p), c in conf.items() if p == cls)
        if gt_tot == 0 and pr_tot == 0:
            continue
        rec = tp / gt_tot if gt_tot else 0.0
        prec = tp / pr_tot if pr_tot else 0.0
        f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
        out[cls] = {'zh': ROOM_CLASS_ZH[cls], 'gt': gt_tot, 'pred': pr_tot, 'recall': round(rec, 3), 'precision': round(prec, 3), 'f1': round(f1, 3)}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--rplan-n', type=int, default=150)
    ap.add_argument('--resplan-n', type=int, default=150)
    ap.add_argument('--seed', type=int, default=2026)
    args = ap.parse_args()

    ckpt = active_clementine_checkpoint()
    if not ckpt:
        print('未找到 Clementine 模型权重', file=sys.stderr)
        return 1
    model, meta = load_clementine(ckpt)
    print(f'加载 Clementine 模型: {meta.get("name")} {meta.get("version")} ({Path(ckpt).name})\n')

    r1 = eval_rplan(model, args.rplan_n, args.seed)
    r2 = eval_resplan(model, args.resplan_n, args.seed)

    for r in (r1, r2):
        print(f'=== {r["dataset"]} ({r["plans"]} 套 / {r["rooms"]} 房间 / {r["elapsed_s"]}s) ===')
        print(f'总准确率: {r["acc"]*100:.1f}%')
        for cls, st in r['per_class'].items():
            print(f'  {st["zh"]:<4}({cls:<8}) gt={st["gt"]:>4} pred={st["pred"]:>4}  R={st["recall"]:.3f}  P={st["precision"]:.3f}  F1={st["f1"]:.3f}')
        print('  最常见误判:', r['top_confusions'][:6])
        print()

    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / 'clementine_eval.json'
    out.write_text(json.dumps({'model': meta, 'rplan_cn': r1, 'resplan_test': r2}, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'报告已写入: {out.relative_to(ROOT)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
