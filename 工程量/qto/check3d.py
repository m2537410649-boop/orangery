"""3D 檢查（使用者 2026-10-25：管子斷開、穿模）：拿 3D 頁的同一份資料檢查。
- 斷開：每段管的端點，要碰到同一路（冷/熱）另一段管（端點或管身），或是出水口、起點；碰不到 = 斷開
- 穿模：兩段不同路的管，最近距離 < 兩管半徑 + 間隙（端點相接的同路管不算）
座標都是 m（scene.build 的輸出）。"""
import math


def _d_pt_seg(p, a, b):
    ab = [b[i] - a[i] for i in range(3)]; L2 = sum(x * x for x in ab)
    t = 0 if L2 == 0 else max(0, min(1, sum((p[i] - a[i]) * ab[i] for i in range(3)) / L2))
    return math.dist(p, [a[i] + t * ab[i] for i in range(3)])


def _d_seg_seg(a, b, c, d, n=24):
    """近似：取樣（管子都是直角的短段，夠用）"""
    best = 1e9
    for k in range(n + 1):
        p = [a[i] + (b[i] - a[i]) * k / n for i in range(3)]; best = min(best, _d_pt_seg(p, c, d))
    for k in range(n + 1):
        p = [c[i] + (d[i] - c[i]) * k / n for i in range(3)]; best = min(best, _d_pt_seg(p, a, b))
    return best


def run(S, r=0.0125, gap=0.010, tol=0.003):
    P = [p for p in S['pipes'] if p['set'] == 'best']
    ends_ok = [tuple(o['p'][:2]) for o in S['outlets']]
    gaps, clash = [], []
    for i, p in enumerate(P):
        for e in (p['a'], p['b']):
            if any(math.dist(e[:2], q) < tol and (abs(e[2] - o['H']) < tol or o['source']) for q, o in zip(ends_ok, S['outlets'])): continue
            if any(j != i and q['kind'] == p['kind'] and _d_pt_seg(e, q['a'], q['b']) < tol for j, q in enumerate(P)): continue
            gaps.append({'kind': p['kind'], 'zone': p['zone'], 'p': e})
    for i in range(len(P)):
        for j in range(i + 1, len(P)):
            p, q = P[i], P[j]
            if p['kind'] == q['kind']: continue                     # 同一路的管本來就相連
            d = _d_seg_seg(p['a'], p['b'], q['a'], q['b'])
            if d < 2 * r + gap: clash.append({'a': p, 'b': q, 'd': d})
    return gaps, clash
