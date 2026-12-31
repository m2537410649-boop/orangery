"""符號（燈、開關、插座、潔具）：圖塊就按圖塊數；炸開的就把同一圖層上相連的線條聚成一個符號，用形狀簽名分類。

簽名 = (圓數, 弧數, 線數, 外包寬, 外包高)（尺寸取整到 10mm、寬高排序，不管轉向）。
分類：先用同一張圖上的圖例（圖例文字左邊的那個符號）當標準答案，形狀一樣的就是那一類。
"""
import math, re
from collections import defaultdict, Counter


def clusters(ents, gap=30):
    """相連（外包矩形距離 < gap）的物件聚成一群 -> [[ent, ...]]"""
    B = [e.bbox() for e in ents]; n = len(ents); par = list(range(n))
    def root(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    cell = 400; H = defaultdict(list)
    for i, b in enumerate(B):
        for gx in range(int((b[0] - gap) // cell), int((b[2] + gap) // cell) + 1):
            for gy in range(int((b[1] - gap) // cell), int((b[3] + gap) // cell) + 1): H[(gx, gy)].append(i)
    for L in H.values():
        for k in range(len(L)):
            a = B[L[k]]
            for m in range(k + 1, len(L)):
                b = B[L[m]]
                if a[0] - gap <= b[2] and b[0] - gap <= a[2] and a[1] - gap <= b[3] and b[1] - gap <= a[3]:
                    ra, rb = root(L[k]), root(L[m])
                    if ra != rb: par[ra] = rb
    G = defaultdict(list)
    for i in range(n): G[root(i)].append(ents[i])
    return list(G.values())


def box(es):
    bs = [e.bbox() for e in es]
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def sig(es):
    b = box(es); w, h = sorted((round((b[2] - b[0]) / 10) * 10, round((b[3] - b[1]) / 10) * 10))
    nc = sum(len(e.circles) for e in es); na = sum(len(e.arcs) for e in es); nl = sum(len(e.segs) for e in es)
    return (nc, na, nl, w, h)


def centre(es):
    b = box(es); return ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
