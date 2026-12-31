"""协同引擎固定基准：修正集逐图打分 + 基线回归闸门 + 无真值烟雾检查。

在项目根目录用主环境执行（Calamansi 推理自动转到 端到端识别/.venv，结果按「图纸+真值+模型+推理代码」缓存）：

    .venv/bin/python 端到端识别/bench/run_bench.py                    # 修正集对比 baseline.json，回归则退出码 1
    .venv/bin/python 端到端识别/bench/run_bench.py --update-baseline  # 确认改进后锁定新基线
    .venv/bin/python 端到端识别/bench/run_bench.py --smoke '参考图纸/一整套设计图纸.dxf#x0,y0,x1,y1' tests/real/新測試_量房.dxf --tag before
    .venv/bin/python 端到端识别/bench/run_bench.py --smoke ... --tag after --compare before   # 规格：路径[@图面id][#框选范围]

打分口径
- 线段层（只看 Calamansi）：真值标签与训练同源（label_primitives_from_truth），按线长加权的窗线、墙线检出率与精确率。
- 构件层（看整条协同引擎）：空间（room+balcony）与窗按多边形 IoU>=0.8 一对一贪心匹配；门是两点线段，
  两端点（不分方向）都在 DOOR_TOL_MM 内算命中；预测门若对上真值 opening（无门扇洞口）不算多余。
- 多余预测 = 没匹配上任何真值的预测；手改点 = 漏检 + 多余（空间、窗、门三类合计）。
- 窗质量：窗与窗重叠（>1 mm²）、超大窗、碎片窗、单窗最大顶点数。
- 回归：任一图任一类命中下降、多余增加、或窗重叠增加，即判失败。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
AI_DIR = ROOT / '端到端识别'
BENCH = AI_DIR / 'bench'
CACHE = BENCH / 'cache'
RESULTS = BENCH / 'results'
BASELINE = BENCH / 'baseline.json'
DEV_SET = AI_DIR / '修正集'
sys.path.insert(0, str(ROOT / '工作台'))
sys.path.insert(0, str(ROOT / 'tools'))

import ai_bridge  # noqa: E402
import recognition  # noqa: E402
from shapely.geometry import LineString, Polygon  # noqa: E402

IOU_MIN = 0.8
DOOR_TOL_MM = 150.0
WIN_CLS, WALL_CLASSES = 7, (0, 1)
OVERSIZE_SHORT_MM = 450.0     # 窗的最小外接矩形短边超过它 = 不是一条窗带（拐角合并或空心带拼错）
FRAGMENT_AREA_MM2 = 0.03e6    # 小于 0.03 m² 的窗 = 碎片
CODE_FILES = [AI_DIR / 'ai_infer.py', AI_DIR / 'dxf_predict.py', AI_DIR / 'vector_net.py', BENCH / 'ai_dump.py']


def _sha(*parts: bytes) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p)
        h.update(b'\0')
    return h.hexdigest()[:24]


def cached_ai(dxf: Path, unit: str, scope: str, region, truth: Path | None):
    """Calamansi payload + per-primitive arrays, cached on disk; the payload equals production ai_infer output."""
    ckpt = ai_bridge.active_checkpoint()
    if ckpt is None or not ai_bridge.AI_PYTHON.exists():
        raise RuntimeError('端到端识别/.venv 或模型权重未就绪')
    st = ckpt.stat()
    key = _sha(dxf.read_bytes(), truth.read_bytes() if truth else b'', ckpt.name.encode(), f'{st.st_size}:{st.st_mtime_ns}'.encode(),
               *(f.read_bytes() for f in CODE_FILES), f'{unit}|{scope}|{region or ""}'.encode())
    CACHE.mkdir(parents=True, exist_ok=True)
    js, nz = CACHE / f'{key}.json', CACHE / f'{key}.npz'
    if not (js.exists() and nz.exists()):
        cmd = [str(ai_bridge.AI_PYTHON), str(BENCH / 'ai_dump.py'), str(dxf), '--unit', unit, '--scope', scope or '',
               '--ckpt', str(ckpt), '--out-json', str(js), '--out-npz', str(nz)]
        if region:
            cmd += ['--region', str(region)]
        if truth:
            cmd += ['--truth', str(truth)]
        proc = subprocess.run(cmd, cwd=str(AI_DIR), capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise RuntimeError(f'Calamansi 推理失败：{(proc.stderr or proc.stdout).strip().splitlines()[-1:]}')
    return json.loads(js.read_text(encoding='utf-8')), dict(np.load(nz))


def run_hybrid(dxf: Path, unit: str, scope: str, truth: Path | None = None, region: str | None = None):
    captured = {}

    def fake_infer(path, unit='auto', scope='', region=None, **_):
        payload, arrays = cached_ai(Path(path), unit, scope, region, truth)
        captured['arrays'] = arrays
        captured['infer_ms'] = (payload.get('stats') or {}).get('infer_ms', 0)
        return payload

    original = recognition.run_ai_inference
    recognition.run_ai_inference = fake_infer
    try:
        t0 = time.time()
        res = recognition.analyze(dxf, unit, scope, region, engine='hybrid')
        captured['kernel_s'] = round(time.time() - t0, 2)
    finally:
        recognition.run_ai_inference = original
    return res, captured


def _poly(f):
    p = Polygon(f['points'])
    if f.get('holes'):
        p = Polygon(f['points'], [h for h in f['holes'] if len(h) >= 3])
    return p if p.is_valid else p.buffer(0)


def _polys(features, kinds):
    return [_poly(f) for f in features if f.get('kind') in kinds and len(f.get('points') or []) >= 3]


def _segs(features, kinds):
    return [f['points'] for f in features if f.get('kind') in kinds and len(f.get('points') or []) == 2]


def match_polys(truth, pred):
    pairs = []
    for i, t in enumerate(truth):
        for j, p in enumerate(pred):
            if t.intersects(p):
                u = t.union(p).area
                if u and (iou := t.intersection(p).area / u) >= IOU_MIN:
                    pairs.append((iou, i, j))
    used_t, used_p = set(), set()
    for _, i, j in sorted(pairs, reverse=True):
        if i not in used_t and j not in used_p:
            used_t.add(i); used_p.add(j)
    return len(used_t), len(pred) - len(used_p), [i for i in range(len(truth)) if i not in used_t]


def _seg_dist(a, b):
    return min(max(math.dist(a[0], b[0]), math.dist(a[1], b[1])), max(math.dist(a[0], b[1]), math.dist(a[1], b[0])))


def match_doors(truth_doors, truth_openings, pred):
    pairs = sorted((_seg_dist(t, p), i, j) for i, t in enumerate(truth_doors) for j, p in enumerate(pred))
    used_t, used_p = set(), set()
    for d, i, j in pairs:
        if d <= DOOR_TOL_MM and i not in used_t and j not in used_p:
            used_t.add(i); used_p.add(j)
    neutral = {j for j, p in enumerate(pred) if j not in used_p and any(_seg_dist(o, p) <= DOOR_TOL_MM for o in truth_openings)}
    return len(used_t), len(pred) - len(used_p) - len(neutral)


def window_quality(features):
    wins = _polys(features, {'window'})
    overlaps = sum(1 for i in range(len(wins)) for j in range(i + 1, len(wins))
                   if wins[i].intersects(wins[j]) and wins[i].intersection(wins[j]).area > 1.0)
    oversize = fragments = 0
    for w in wins:
        r = w.minimum_rotated_rectangle
        if r.geom_type == 'Polygon':
            c = list(r.exterior.coords)
            if min(math.dist(c[0], c[1]), math.dist(c[1], c[2])) > OVERSIZE_SHORT_MM:
                oversize += 1
        if w.area < FRAGMENT_AREA_MM2:
            fragments += 1
    max_verts = max((len(f['points']) for f in features if f.get('kind') == 'window'), default=0)
    return {'windows': len(wins), 'overlaps': overlaps, 'oversize': oversize, 'fragments': fragments, 'max_verts': max_verts}


def line_metrics(arrays):
    if not arrays or (arrays['truth'] < 0).all():
        return {}
    L, pred, truth = arrays['length'], arrays['pred'], arrays['truth']
    out = {}
    for name, tmask, pmask in (('window', truth == WIN_CLS, pred == WIN_CLS),
                               ('wall', np.isin(truth, WALL_CLASSES), np.isin(pred, WALL_CLASSES))):
        tp = float(L[tmask & pmask].sum())
        out[f'{name}_recall'] = round(tp / max(float(L[tmask].sum()), 1e-6), 4)
        out[f'{name}_precision'] = round(tp / max(float(L[pmask].sum()), 1e-6), 4)
    return out


def score_dev(name: str):
    dxf = DEV_SET / f'{name}.dxf'
    truth_path = DEV_SET / f'{name}.truth.json'
    truth = json.loads(truth_path.read_text(encoding='utf-8'))
    res, cap = run_hybrid(dxf, truth.get('unit') or 'auto', truth.get('scope') or '', truth_path)
    feats, tf = res.get('features') or [], truth['features']
    row = {'kernel_s': cap.get('kernel_s'), 'infer_ms': cap.get('infer_ms')}
    for key, tk, pk in (('room', {'room', 'balcony'}, {'room', 'balcony'}), ('window', {'window'}, {'window'})):
        tp = _polys(tf, tk)
        hit, fp, _ = match_polys(tp, _polys(feats, pk))
        row[key] = {'hit': hit, 'truth': len(tp), 'fp': fp}
    td, to = _segs(tf, {'door'}), _segs(tf, {'opening'})
    hit, fp = match_doors(td, to, _segs(feats, {'door'}))
    row['door'] = {'hit': hit, 'truth': len(td), 'fp': fp}
    row['edits'] = sum(row[k]['truth'] - row[k]['hit'] + row[k]['fp'] for k in ('room', 'window', 'door'))
    row['window_quality'] = window_quality(feats)
    row['lines'] = line_metrics(cap.get('arrays'))
    return row


def regressions(cur: dict, base: dict) -> list[str]:
    bad = []
    for name, row in cur.items():
        b = base.get(name)
        if not b:
            continue
        for k in ('room', 'window', 'door'):
            if row[k]['hit'] < b[k]['hit']:
                bad.append(f'{name} {k} 命中 {b[k]["hit"]}→{row[k]["hit"]}')
            if row[k]['fp'] > b[k]['fp']:
                bad.append(f'{name} {k} 多余 {b[k]["fp"]}→{row[k]["fp"]}')
        if row['window_quality']['overlaps'] > b['window_quality']['overlaps']:
            bad.append(f'{name} 窗重叠 {b["window_quality"]["overlaps"]}→{row["window_quality"]["overlaps"]}')
    return bad


def print_table(cur: dict, base: dict | None):
    def cell(row, k, b):
        s = f'{row[k]["hit"]}/{row[k]["truth"]}'
        if b and b[k]['hit'] != row[k]['hit']:
            s += f'(原{b[k]["hit"]})'
        return s
    print(f'{"图":<16}{"空间":>10}{"窗":>12}{"门":>10}{"多余":>10}{"手改":>8}{"窗线召回":>9}{"墙线召回":>9}{"内核s":>7}')
    tot = {k: [0, 0, 0] for k in ('room', 'window', 'door')}
    edits = 0
    for name, row in cur.items():
        b = (base or {}).get(name)
        fp = sum(row[k]['fp'] for k in tot)
        fps = f'{fp}' + (f'(原{sum(b[k]["fp"] for k in tot)})' if b and sum(b[k]['fp'] for k in tot) != fp else '')
        ln = row.get('lines') or {}
        print(f'{name[:14]:<16}{cell(row, "room", b):>10}{cell(row, "window", b):>12}{cell(row, "door", b):>10}{fps:>10}'
              f'{row["edits"]:>8}{ln.get("window_recall", 0):>9.3f}{ln.get("wall_recall", 0):>9.3f}{row["kernel_s"]:>7}')
        for k in tot:
            tot[k][0] += row[k]['hit']; tot[k][1] += row[k]['truth']; tot[k][2] += row[k]['fp']
        edits += row['edits']
    print('合计  ' + '  '.join(f'{k} {v[0]}/{v[1]} 多余{v[2]}' for k, v in tot.items()) + f'  手改点 {edits}')


def smoke(specs: list[str]):
    out = {}
    for spec in specs:
        spec_main, _, region = spec.partition('#')
        path, _, scope = spec_main.partition('@')
        dxf = (ROOT / path).resolve()
        t0 = time.time()
        res, cap = run_hybrid(dxf, 'auto', scope, region=region or None)
        feats = res.get('features') or []
        count = lambda kinds: sum(1 for f in feats if f.get('kind') in kinds)
        out[spec] = {'rooms': count({'room'}), 'balconies': count({'balcony'}), 'ac': count({'ac-outdoor'}), 'windows': count({'window'}),
                     'doors': count({'door'}), 'walls': count({'wall-load', 'wall-partition', 'column'}),
                     'window_quality': window_quality(feats), 'needsRegion': bool(res.get('needsRegion')),
                     'kernel_s': cap.get('kernel_s', round(time.time() - t0, 2))}
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--update-baseline', action='store_true')
    ap.add_argument('--only', nargs='+', default=[])
    ap.add_argument('--smoke', nargs='+')
    ap.add_argument('--tag', default='')
    ap.add_argument('--compare', default='')
    args = ap.parse_args()
    RESULTS.mkdir(parents=True, exist_ok=True)

    if args.smoke is not None:
        cur = smoke(args.smoke)
        tag = args.tag or time.strftime('%Y%m%d-%H%M%S')
        (RESULTS / f'smoke_{tag}.json').write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding='utf-8')
        prev = json.loads((RESULTS / f'smoke_{args.compare}.json').read_text(encoding='utf-8')) if args.compare else {}
        for spec, r in cur.items():
            p = prev.get(spec)
            diff = '' if not p else '  对比 ' + ' '.join(f'{k} {p.get(k, 0)}→{r[k]}' for k in ('rooms', 'balconies', 'ac', 'windows', 'doors') if p.get(k, 0) != r[k])
            print(f'{spec}: 房间{r["rooms"]} 阳台{r["balconies"]} 外机位{r["ac"]} 窗{r["windows"]} 门{r["doors"]} 墙块{r["walls"]} '
                  f'窗质量{r["window_quality"]} 内核{r["kernel_s"]}s{" 需框选范围" if r["needsRegion"] else ""}{diff}')
        return 0

    base = json.loads(BASELINE.read_text(encoding='utf-8')) if BASELINE.exists() else {}
    truth = {p.name.removesuffix('.truth.json') for p in DEV_SET.glob('*.truth.json')}
    drawings = {p.stem for p in DEV_SET.glob('*.dxf')}
    names = sorted(set(args.only) if args.only else truth | drawings | set(base))
    missing = [n for n in names if n not in truth or n not in drawings]
    untracked = sorted(set(names) - set(base))
    if not names or missing or (not args.update_baseline and (not base or untracked)):
        print(f'识图回归未执行。样本数 {len(names)}，缺图或标注 {missing}，未锁定基线 {untracked}。')
        return 2
    if args.only:
        print(f'局部检查，仅覆盖指定的 {len(names)} 张图。')
    cur = {n: score_dev(n) for n in names}
    (RESULTS / 'latest.json').write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding='utf-8')
    print_table(cur, base)
    if args.update_baseline:
        merged = {**base, **cur}
        BASELINE.write_text(json.dumps(merged, ensure_ascii=False, indent=1), encoding='utf-8')
        print(f'已写入基线 {BASELINE.relative_to(ROOT)}')
        return 0
    bad = regressions(cur, base)
    if bad:
        print('回归失败：\n  ' + '\n  '.join(bad))
        return 1
    print('无回归' if base else '尚无基线：确认后用 --update-baseline 锁定')
    return 0


if __name__ == '__main__':
    sys.exit(main())
