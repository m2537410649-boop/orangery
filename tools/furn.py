"""Furniture colours: outer frame red, inner lines grey (使用者 2026-10-18: 家具的外邊框一律紅色，內部一律灰色).

    .venv/bin/python tools/furn.py out/plan.txt [--win x0 y0 x1 y1] [--layers L1 L2 ...] [--job name]

    import furn
    outer, inner, info = furn.classify('out/plan.txt', win=..., layers=None)   # entity handles
    furn.recolor(j, outer, inner)        # job lines: move to the outer / inner layers, colour ByLayer

How a line is judged (no grouping of pieces needed):
- Only the furniture lines are rasterised (10 mm); walls are left out on purpose.
- "Floor" is every free region that reaches the edge of the window, plus any enclosed region larger than
  3.5 m2 (the inside of a rug or a big outline round a furniture group is floor, not furniture).
- A line that touches floor on at least 30 % of its length is an outer frame; the rest are inner lines
  (pillows, quilt folds, cushions, sink bowls, door panels...).
- Blocks (INSERT) are not changed here: their lines live in the block definition. They are counted in
  `info` so you can say so.
"""
import argparse, math
import cad, layers

FURN = layers.FURN                 # layer-name rules: tools/layers.py
G = 10


def _samples(e):
    pts = []
    for a, b in e.segs:
        n = max(1, int(math.dist(a, b) / 30))
        pts += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(n + 1)]
    for x, y, r, a0, a1 in e.arcs:
        if a1 < a0: a1 += 2 * math.pi
        n = max(2, int(r * (a1 - a0) / 30))
        pts += [(x + r * math.cos(a0 + (a1 - a0) * k / n), y + r * math.sin(a0 + (a1 - a0) * k / n)) for k in range(n + 1)]
    for x, y, r in e.circles:
        n = max(8, int(2 * math.pi * r / 30))
        pts += [(x + r * math.cos(2 * math.pi * k / n), y + r * math.sin(2 * math.pi * k / n)) for k in range(n)]
    return pts


def classify(dump, win=None, layers=None, floor_m2=3.5):
    E = cad.load(dump)
    if layers is None: layers = sorted({e.layer for e in E if FURN.search(e.layer)})
    F = [e for e in E if e.layer in layers and e.typ not in ('TEXT', 'MTEXT', 'HATCH', 'DIMENSION', 'INSERT') and e.handle != '-']
    blocks = sum(1 for e in E if e.layer in layers and e.typ == 'INSERT')
    S = {e.handle: _samples(e) for e in F}
    if win: S = {h: p for h, p in S.items() if p and all(win[0] <= x <= win[2] and win[1] <= y <= win[3] for x, y in p[:1])}
    allp = [p for v in S.values() for p in v]
    if not allp: return [], [], {'layers': layers, 'blocks': blocks}
    x0, y0 = min(p[0] for p in allp) - 200, min(p[1] for p in allp) - 200
    nx, ny = int((max(p[0] for p in allp) + 200 - x0) // G) + 1, int((max(p[1] for p in allp) + 200 - y0) // G) + 1
    B = bytearray(nx * ny)
    for v in S.values():
        for k in range(len(v)):
            a = v[k]; b = v[k + 1] if k + 1 < len(v) else a
            n = int(math.dist(a, b) / (G / 2)) + 1
            for t in range(n + 1):
                i, j = int((a[0] + (b[0] - a[0]) * t / n - x0) // G), int((a[1] + (b[1] - a[1]) * t / n - y0) // G)
                B[j * nx + i] = 1
    lab = [-1] * (nx * ny); floor = []
    for st in range(nx * ny):
        if B[st] or lab[st] >= 0: continue
        rid = len(floor); lab[st] = rid; q = [st]; n = 0; edge = False
        while q:
            c = q.pop(); n += 1; i, j = c % nx, c // nx
            if i in (0, nx - 1) or j in (0, ny - 1): edge = True
            for d in ((1 if i < nx - 1 else 0), (-1 if i > 0 else 0), (nx if j < ny - 1 else 0), (-nx if j > 0 else 0)):
                if d and not B[c + d] and lab[c + d] < 0: lab[c + d] = rid; q.append(c + d)
        floor.append(edge or n * G * G / 1e6 > floor_m2)
    outer, inner = [], []
    for h, v in S.items():
        if not v: continue
        hit = 0
        for x, y in v:
            i, j = int((x - x0) // G), int((y - y0) // G)
            if any(0 <= i + a < nx and 0 <= j + b < ny and lab[(j + b) * nx + i + a] >= 0 and floor[lab[(j + b) * nx + i + a]]
                   for a in (-2, 0, 2) for b in (-2, 0, 2)): hit += 1
        (outer if hit >= 0.3 * len(v) else inner).append(h)
    return outer, inner, {'layers': layers, 'blocks': blocks, 'outer': len(outer), 'inner': len(inner)}


def recolor(j, outer, inner, outer_layer='家具外框', inner_layer='家具内线', outer_color=1, inner_color=8):
    """job lines: put outer frames and inner lines on their own layers, colour ByLayer.
    Use the drawing's own outer / inner furniture layers if it has them (知识/卡/00-通用.md)."""
    j.layer(outer_layer, outer_color); j.layer(inner_layer, inner_color)
    from job import q
    for L, hs in ((outer_layer, outer), (inner_layer, inner)):
        for k in range(0, len(hs), 200):
            j.raw('(foreach h (list ' + ' '.join(f'"{h}"' for h in hs[k:k + 200]) + ') (if (setq e (handent h)) (progn (setq d (entget e)) '
                  f'(setq d (subst (cons 8 {q(L)}) (assoc 8 d) d)) (if (assoc 62 d) (setq d (subst (cons 62 256) (assoc 62 d) d))) (entmod d))))')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dump'); ap.add_argument('--win', type=float, nargs=4); ap.add_argument('--layers', nargs='*')
    ap.add_argument('--job'); ap.add_argument('--outer-layer', default='家具外框'); ap.add_argument('--inner-layer', default='家具内线')
    a = ap.parse_args()
    outer, inner, info = classify(a.dump, a.win, a.layers)
    print(f"furniture layers: {info['layers']}\nouter frames: {len(outer)}  inner lines: {len(inner)}  blocks not changed: {info['blocks']}")
    if a.job:
        from job import Job
        j = Job(a.job); recolor(j, outer, inner, a.outer_layer, a.inner_layer)
        print('->', j.save(f'(strcat "outer={len(outer)} inner={len(inner)}")'))


if __name__ == '__main__':
    main()
