"""Strict benchmark & cross-audit for Chinotto MEP solver.

Default mode runs Chinotto's native self-audit AND (when sibling `../智能建造系統`
is available read-only) cross-verifies 100% parity against `construction.model.evaluate()`.

Usage:
  .venv/bin/python -B 工作台/chinotto/bench/strict_audit.py [test|apt112|all] [-v] [--self-only]

Floor crossovers (过桥): the external evaluate() has no crossover rule, so it reports the two conduits of a node as a
clash and the lower one's slab contact as a 樓板 issue. Parity is checked after removing exactly those external items
that a node validated by chinotto.audit.crossover_nodes explains (same plan radius); Chinotto's own extra floor checks
(地面保护层不足 / 过桥节点不合格) are listed separately and must be zero.
"""
from __future__ import annotations

import json
import sys
import time
from collections import Counter
from pathlib import Path

BENCH_DIR = Path(__file__).resolve().parent
WORKBENCH_DIR = BENCH_DIR.parent.parent
REPO_ROOT = WORKBENCH_DIR.parent
CASES_DIR = BENCH_DIR / 'cases'
OUT_DIR = BENCH_DIR / 'out'
SISTER_LEGACY = REPO_ROOT.parent / '智能建造系統'

if str(WORKBENCH_DIR) not in sys.path:
    sys.path.insert(0, str(WORKBENCH_DIR))

from chinotto import solve_case  # noqa: E402
from chinotto.audit import CROSSOVER_R, crossover_nodes  # noqa: E402

OWN_KINDS = ('地面保护层不足', '过桥节点不合格')

STRICT_RULES = dict(
    beam='straight_through',
    concealed=True,
    balcony_water='floor',
    columns='forbid',
    electric_floor='prefer',
)


def _try_import_legacy():
    if not SISTER_LEGACY.is_dir():
        return None
    if str(SISTER_LEGACY) not in sys.path:
        sys.path.insert(0, str(SISTER_LEGACY))
    try:
        import construction.model as cm  # noqa: E402  (strictly read-only)
        return cm
    except Exception:
        return None


def grade_from_report(scene: dict, rep: dict) -> dict:
    terms = sc_terms = scene.get('terminals') or []
    unrouted = list(rep.get('unrouted') or (scene.get('routing') or {}).get('unrouted') or [])
    return {
        'clashes': rep.get('clashes') or [],
        'space': rep.get('space_issues') or [],
        'network': rep.get('network_issues') or [],
        'support': rep.get('support_issues') or [],
        'slope': rep.get('slope_issues') or [],
        'bend': [b for b in (rep.get('bend_issues') or []) if b.get('status') == 'geometry'],
        'unrouted': unrouted,
        'terms': len(sc_terms),
    }


def grade_scene(scene: dict, cm) -> dict:
    sc = dict(scene)
    sc['rules'] = dict(sc.get('rules') or {}, **STRICT_RULES)
    sc['supports'] = [
        dict(s, host=s.get('host') or s.get('pipe'), id=s.get('id') or f'S{i + 1:03d}')
        for i, s in enumerate(sc.get('supports') or [])
    ]
    return grade_from_report(sc, cm.evaluate(sc))


def explain_crossovers(scene: dict, g: dict) -> tuple[dict, int]:
    """External items explained by a valid floor crossover node: the node pair's clash at the node, the lower
    conduit's 樓板 contact within one dip of it. Returns (grade without them, number removed)."""
    pairs, lower, _ = crossover_nodes(scene.get('pipes') or [], scene.get('floors') or [])
    if not pairs:
        return g, 0

    def near(p, nodes) -> bool:
        return any(((p[0] - x) ** 2 + (p[1] - y) ** 2) ** 0.5 <= CROSSOVER_R for x, y in nodes)

    cl = [c for c in g['clashes'] if not near(c['p'], pairs.get(frozenset(c['pipes']), ()))]
    sp = [x for x in g['space'] if not (x['kind'] == '樓板' and near(x['p'], lower.get(x['pipe'], ())))]
    removed = len(g['clashes']) - len(cl) + len(g['space']) - len(sp)
    return dict(g, clashes=cl, space=sp), removed


def format_line(label: str, g: dict, extra: str = '') -> str:
    return (
        f"  {label:13s} clash={len(g['clashes']):3d} space={len(g['space']):3d} net={len(g['network']):3d} "
        f"sup={len(g['support']):3d} slope={len(g['slope']):3d} bend={len(g['bend']):3d} unrouted={len(g['unrouted']):3d} "
        f"| space{dict(Counter(x['kind'] for x in g['space']))} net{dict(Counter(x['kind'] for x in g['network']))} {extra}"
    )


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith('-')]
    verbose = '-v' in sys.argv
    self_only = '--self-only' in sys.argv
    tags = ['test', 'apt112'] if (not args or args[0] == 'all') else args
    cm = None if self_only else _try_import_legacy()
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    failed = False
    if cm is None and '--require-parity' in sys.argv:
        raise SystemExit('未加载外部审计器，无法对拍。')
    if cm is None and not self_only:
        print('外部审计器不可用，仅执行本地自审。')
    for tag in tags:
        case = json.loads((CASES_DIR / f'case_{tag}.json').read_text(encoding='utf-8'))
        t0 = time.perf_counter()
        res = solve_case(case)
        dt = (time.perf_counter() - t0) * 1000
        sc = res['scene']
        g_self = grade_from_report(sc, res['report'])
        own = [x for x in g_self['space'] if x['kind'] in OWN_KINDS]
        g_self = dict(g_self, space=[x for x in g_self['space'] if x['kind'] not in OWN_KINDS])
        g = grade_scene(sc, cm) if cm is not None else g_self
        g, explained = explain_crossovers(sc, g) if cm is not None else (g, 0)
        n_xo = len(res['report'].get('floor_crossovers') or [])
        total = sum(float(q.get('centerline_m') or 0) for q in res['report'].get('quantities') or [])
        print(f"== {tag}")
        mode = 'cross-audit' if cm is not None else 'self-audit'
        print(format_line(res.get('engine') or '?', g, f"| {dt:.0f}ms pipes={len(sc.get('pipes') or [])} len={total:.1f}m [{mode}]"))
        if n_xo or own:
            print(f"  floor crossovers={n_xo} (external items explained by them: {explained}) own floor checks={len(own)} {dict(Counter(x['kind'] for x in own))}")
        if cm is not None:
            keys = ('clashes', 'space', 'network', 'support', 'slope', 'bend')
            diffs = {k: (len(g_self[k]), len(g[k])) for k in keys if len(g_self[k]) != len(g[k])}
            print(f"  parity: {'OK' if not diffs else f'MISMATCH {diffs}'}")
            failed |= bool(diffs)
        failed |= bool(own)
        if '--zero' in sys.argv:
            failed |= any(g_self[key] for key in ('clashes','space','network','support','slope','bend','unrouted'))
        if verbose:
            for x in g['clashes']:
                print('   CLASH', x['pipes'], x['systems'], x['clearance_mm'], [round(v, 3) for v in x['p']])
            for x in g['space']:
                print('   SPACE', x['kind'], x['pipe'], x.get('element'), x.get('clearance_mm'), x.get('length_mm'), [round(v, 3) for v in x['p']])
            for x in g['network']:
                print('   NET', x['kind'], x['asset'], x.get('pipe') or x.get('terminal'), [round(v, 3) for v in x['p']])
            for x in g['support']:
                print('   SUP', x['support'], x['host'], x['pipe'], x['clearance_mm'])
            for x in g['slope']:
                print('   SLOPE', x['pipe'], x['kind'], x.get('actual'), x.get('required'))
            for x in g['bend']:
                print('   BEND', x['pipe'], x['kind'], [round(v, 3) for v in x['p']])
            if g['unrouted']:
                print('   UNROUTED', g['unrouted'])
        (OUT_DIR / f'v03_{tag}_scene.json').write_text(
            json.dumps({'scene': sc, 'clashes': g['clashes']}), encoding='utf-8'
        )

    if failed:
        raise SystemExit(1)


if __name__ == '__main__':
    main()
