"""批量摸底所有未进入修正集的真实中国 DXF（Stage 1：Calamansi + citrange_kernel + Clementine）。

用法：
    .venv/bin/python 端到端识别/bench/batch_unseen.py
    .venv/bin/python 端到端识别/bench/batch_unseen.py --max-mb 10     # 先跑小中型单图
    .venv/bin/python 端到端识别/bench/batch_unseen.py --include-large # 包含 >10MB 整套多图框大图
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AI_DIR = ROOT / '端到端识别'
BENCH = AI_DIR / 'bench'
DEV_SET = AI_DIR / '修正集'
RESULTS = BENCH / 'results'

sys.path.insert(0, str(BENCH))
sys.path.insert(0, str(ROOT / '工作台'))
sys.path.insert(0, str(ROOT / 'tools'))

import run_bench  # noqa: E402
from shapely.geometry import Polygon  # noqa: E402


EXTRA_UNSEEN = [
    '项目/ceshik/量房.dxf',
    '项目/测试的图纸/量房.dxf',
    '项目/112/112_區域.dxf',
    '项目/大项目/data/大项目.dxf',
    'tests/real/新測試_量房.dxf',
    '工程量/app/uploads/大房子.dxf',
    '工程量/app/uploads/测试图.dxf',
]


def discover_unseen(max_mb: float) -> list[Path]:
    truth_stems = {p.stem.replace('.truth', '') for p in DEV_SET.glob('*.truth.json')}
    files: list[Path] = []
    seen_real: set[Path] = set()

    ref_dir = ROOT / '参考图纸'
    for p in sorted(ref_dir.glob('*.dxf')):
        if p.stem in truth_stems:
            continue
        files.append(p)
        seen_real.add(p.resolve())

    for rel in EXTRA_UNSEEN:
        p = ROOT / rel
        if p.exists() and p.resolve() not in seen_real:
            files.append(p)
            seen_real.add(p.resolve())

    if max_mb > 0:
        files = [p for p in files if p.stat().st_size <= max_mb * 1024 * 1024]
    return files


def poly_area_m2(f: dict) -> float:
    pts = f.get('points') or []
    if len(pts) < 3:
        return 0.0
    p = Polygon(pts, [h for h in (f.get('holes') or []) if len(h) >= 3])
    if not p.is_valid:
        p = p.buffer(0)
    return float(p.area) / 1e6


def inspect_features(res: dict) -> dict:
    feats = res.get('features') or []
    rooms = [f for f in feats if f.get('kind') == 'room']
    balconies = [f for f in feats if f.get('kind') == 'balcony']
    spaces = rooms + balconies
    areas = [poly_area_m2(f) for f in spaces]
    total_m2 = round(sum(areas), 1)
    max_m2 = round(max(areas), 1) if areas else 0.0
    min_m2 = round(min(areas), 2) if areas else 0.0
    tiny_spaces = sum(1 for a in areas if a < 1.0)
    huge_spaces = sum(1 for a in areas if a > 60.0)

    named = sum(1 for f in spaces if (f.get('name') or f.get('label') or '').strip()
                and (f.get('name') or f.get('label') or '').strip() not in ('房间', '未知', '空间'))
    wq = run_bench.window_quality(feats)
    doors = sum(1 for f in feats if f.get('kind') == 'door')
    walls = sum(1 for f in feats if f.get('kind') in ('wall-load', 'wall-partition', 'column'))
    ac = sum(1 for f in feats if f.get('kind') == 'ac-outdoor')

    flags = []
    if res.get('needsRegion'):
        flags.append('需框选')
    if len(spaces) == 0 and not res.get('needsRegion'):
        flags.append('0空间')
    if total_m2 > 0 and (total_m2 < 15 or total_m2 > 400):
        flags.append(f'总面积异常({total_m2}㎡)')
    if huge_spaces > 0:
        flags.append(f'超大空间×{huge_spaces}(最大{max_m2}㎡)')
    if tiny_spaces >= 3:
        flags.append(f'碎片空间×{tiny_spaces}')
    if wq['overlaps'] > 0:
        flags.append(f'窗重叠×{wq["overlaps"]}')
    if wq['oversize'] > 0:
        flags.append(f'超大窗×{wq["oversize"]}')
    if wq['fragments'] >= 3:
        flags.append(f'碎片窗×{wq["fragments"]}')
    if len(spaces) >= 3 and doors == 0:
        flags.append('0门')
    if len(spaces) >= 3 and wq['windows'] == 0:
        flags.append('0窗')

    suspect_score = (
        (100 if (len(spaces) == 0 and not res.get('needsRegion')) else 0)
        + wq['overlaps'] * 15
        + wq['oversize'] * 10
        + huge_spaces * 20
        + tiny_spaces * 3
        + wq['fragments'] * 2
        + (20 if (len(spaces) >= 3 and doors == 0) else 0)
        + (15 if (len(spaces) >= 3 and wq['windows'] == 0) else 0)
    )
    return {
        'rooms': len(rooms),
        'balconies': len(balconies),
        'named_spaces': named,
        'ac': ac,
        'windows': wq['windows'],
        'doors': doors,
        'walls': walls,
        'total_m2': total_m2,
        'max_m2': max_m2,
        'min_m2': min_m2,
        'window_quality': wq,
        'flags': flags,
        'suspect_score': suspect_score,
    }


def eval_one(dxf: Path) -> dict:
    rel = str(dxf.relative_to(ROOT))
    mb = round(dxf.stat().st_size / (1024 * 1024), 2)
    t0 = time.time()
    try:
        res, cap = run_bench.run_hybrid(dxf, 'auto', '')
        chosen_scope = res.get('selectedScope') or ''
        sheets = res.get('sheets') or []
        non_model = [s for s in sheets if s.get('role') != 'model']
        # 若自动分析返回 needsRegion 但识别出了图面，尝试挑第一个 survey/plan 图面再跑一次
        if res.get('needsRegion') and non_model:
            pick = non_model[0]
            chosen_scope = f"{pick['id']}({pick.get('role')}:{pick.get('title', '')[:16]})"
            res, cap = run_bench.run_hybrid(dxf, 'auto', str(pick['id']))
        metrics = inspect_features(res)
        return {
            'file': rel,
            'mb': mb,
            'status': 'NEEDS_REGION' if res.get('needsRegion') else 'OK',
            'scope': chosen_scope,
            'sheets': len(non_model),
            'infer_ms': cap.get('infer_ms', 0),
            'kernel_s': cap.get('kernel_s', round(time.time() - t0, 2)),
            'wall_s': round(time.time() - t0, 2),
            **metrics,
        }
    except Exception as exc:
        return {
            'file': rel,
            'mb': mb,
            'status': 'ERROR',
            'error': f'{type(exc).__name__}: {exc}',
            'wall_s': round(time.time() - t0, 2),
            'suspect_score': 200,
            'flags': [f'崩溃:{type(exc).__name__}'],
        }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--max-mb', type=float, default=0.0, help='仅测不超过此 MB 的 DXF（0=不限）')
    ap.add_argument('--only', nargs='*', default=[], help='仅测路径包含指定关键字的文件')
    args = ap.parse_args()

    files = discover_unseen(args.max_mb)
    if args.only:
        files = [p for p in files if any(k in str(p) for k in args.only)]

    print(f'共发现 {len(files)} 张未进修正集的真实 DXF，开始摸底...\n')
    rows = []
    for idx, p in enumerate(files, 1):
        rel = str(p.relative_to(ROOT))
        print(f'[{idx:02d}/{len(files):02d}] {rel} ({p.stat().st_size/1024/1024:.2f} MB) ...', flush=True)
        row = eval_one(p)
        rows.append(row)
        if row['status'] == 'ERROR':
            print(f'    -> ERROR ({row["wall_s"]}s): {row["error"]}', flush=True)
        elif row['status'] == 'NEEDS_REGION':
            print(f'    -> 需框选 ({row["wall_s"]}s, 图面{row["sheets"]}个, 墙块{row["walls"]})', flush=True)
        else:
            wq = row['window_quality']
            flag_s = ' | '.join(row['flags']) if row['flags'] else '正常'
            print(f'    -> OK ({row["wall_s"]}s) 房{row["rooms"]}+阳{row["balconies"]}(有名{row["named_spaces"]}) '
                  f'总{row["total_m2"]}㎡(最大{row["max_m2"]}) 窗{row["windows"]}(重{wq["overlaps"]}/大{wq["oversize"]}/碎{wq["fragments"]}) '
                  f'门{row["doors"]}  [{flag_s}]', flush=True)

    RESULTS.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS / 'unseen_audit.json'
    out_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding='utf-8')

    print('\n=== 汇总（按翻车嫌疑从高到低） ===')
    for r in sorted(rows, key=lambda x: (-x.get('suspect_score', 0), x['file'])):
        flags = ', '.join(r.get('flags') or ['正常'])
        print(f'  分={r.get("suspect_score", 0):>3}  {r["status"]:<12} {r["file"]}  -> {flags}')
    print(f'\n详细报告已写入：{out_path.relative_to(ROOT)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
