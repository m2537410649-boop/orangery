"""從水路圖讀出設計師畫的冷、熱水管 -> 面積圖座標的線段；短的兩點弧（過橋彎）另外數。"""
import math


def drawn(D, R, cfg):
    w = R.S['water']['win']; dx, dy = R.shift('water')
    loose = cfg.get('only_loose', True)
    out = {}
    for kind in ('cold', 'hot'):
        segs, hops = [], []
        for e in D.in_win(w):
            if e.layer not in cfg[f'{kind}_layers'] or (loose and e.inst != -1) or e.text: continue
            S = [((a[0] + dx, a[1] + dy), (b[0] + dx, b[1] + dy)) for a, b in e.segs]
            if e.typ == 'LWPOLYLINE' and len(S) == 1 and math.dist(*S[0]) < 400: hops += S; continue   # 過橋彎（帶凸度的兩點多段線）
            segs += S
        out[kind] = {'segs': segs, 'hops': hops}
    return out


def marks(D, R, layers, kind_segs=None):
    """出水口符號（短橫 + 豎、熱水加小圓）的位置，面積圖座標"""
    w = R.S['water']['win']; dx, dy = R.shift('water'); pts = []
    for e in D.in_win(w):
        if e.layer in layers and e.inst == -1:
            for a, b in e.segs: pts.append(((a[0] + b[0]) / 2 + dx, (a[1] + b[1]) / 2 + dy))
    return pts


def outlets(ends, mark_pts, r=250):
    """網絡的端點裡，旁邊有出水口符號的才是出水口"""
    if not mark_pts: return list(ends)
    return [p for p in ends if any(math.dist(p, q) <= r for q in mark_pts)]
