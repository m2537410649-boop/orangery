"""沒有畫水管的圖：從潔具（圖塊或某層上的一團線）推出水口（使用者 2026-10-22 新新图1）。

projects/*.json 的 water.fixtures：[{"use": 用途, "block": 圖塊名} 或 {"use", "near": [x, y], "layer": 圖層, "r": 半徑}]
出水口位置（outlets_of）：潔具背靠的那面牆，冷熱左熱右冷間距 150，離牆 140。水路圖 tools/gen_water.py 也用它（2026-10-27 從那裡搬來）。
"""
import math, re, sys
from collections import defaultdict
import rules
from rules import OUT_LEN, PAIR
from . import water

NEED = {'sink': ('厨房水槽', 'CH'), 'basin': ('台盆', 'CH'), 'shower': ('淋浴', 'CH'), 'shower / wet area': ('淋浴', 'CH'),
        'bathtub': ('浴缸', 'CH'), 'toilet': ('马桶', 'C'), 'washing machine': ('洗衣机', 'C')}
SIDES = {'N': (0, 1), 'E': (1, 0), 'S': (0, -1), 'W': (-1, 0)}


def back_side(box, W):
    """the side of an axis box nearest a parallel wall line -> (side letter, wall coordinate, span lo, hi)"""
    x0, y0, x1, y1 = box; best = None
    for s, (nx, ny) in SIDES.items():
        c = {'N': y1, 'S': y0, 'E': x1, 'W': x0}[s]; lo, hi = (x0, x1) if s in 'NS' else (y0, y1)
        for (a, b) in W:
            if s in 'NS' and abs(a[1] - b[1]) < 1 and min(a[0], b[0]) < hi and max(a[0], b[0]) > lo:
                d = (a[1] - c) * ny
            elif s in 'EW' and abs(a[0] - b[0]) < 1 and min(a[1], b[1]) < hi and max(a[1], b[1]) > lo:
                d = (a[0] - c) * nx
            else: continue
            if -60 <= d <= 400 and (best is None or d < best[0]): best = (d, s, (a[1] if s in 'NS' else a[0]), lo, hi)
    return best[1:] if best else None


def outlets_of(f, W):
    """[(kind 'C'|'H', wall point, pipe-end point, side)] for one fixture"""
    xs = [q[0] for q in f['box']]; ys = [q[1] for q in f['box']]; box = (min(xs), min(ys), max(xs), max(ys))
    b = back_side(box, W)
    if not b: return []
    s, wc, lo, hi = b; n = SIDES[s]; mid = (lo + hi) / 2
    need = NEED[f['type']][1]
    if f['type'] in ('shower', 'shower / wet area', 'bathtub'): mid = lo + 250 if mid - lo > 250 else mid   # shower: the valve toward one end
    out = []
    # facing the wall: left hot, right cold. Facing direction = -n; "right" of a viewer facing -n is (n_y, -n_x) rotated: right = (-(-n[1]), -n[0]) ...
    right = (n[1], -n[0])                             # facing the wall (n points at it): right hand; N wall -> +x, E wall -> -y
    offs = [('H', -PAIR / 2), ('C', PAIR / 2)] if 'H' in need else [('C', 0)]
    for k, o in offs:
        t = mid + o * (right[0] if s in 'NS' else right[1])
        wp = (t, wc) if s in 'NS' else (wc, t)
        pe = (wp[0] - n[0] * OUT_LEN, wp[1] - n[1] * OUT_LEN)
        out.append((k, wp, pe, s))
    return out



TYPE = {'淋浴': 'shower', '台盆': 'basin', '马桶': 'toilet', '厨房水槽': 'sink', '洗衣机': 'washing machine', '浴缸': 'bathtub'}


def _box(D, spec):
    if spec.get('box'): return [tuple(spec['box'])]          # 網頁版：使用者確認過的那一個（同名圖塊有好幾個時只算勾的）
    if spec.get('block'):
        ids = [i.id for i in D.inserts if i.name == spec['block']]
        out = []
        for iid in ids:                                # 圖塊和它裡面巢狀圖塊的線
            kids = {iid} | {i.id for i in D.inserts if i.parent == iid}
            P = [p for e in D.ents if e.inst in kids for p in e.pts]
            if P: out.append((min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P)))
        return out
    c = spec['near']; r = spec.get('r', 500)
    P = [p for e in D.ents if e.layer == spec['layer'] for p in e.pts if math.dist(p, c) <= r]
    return [(min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P))] if P else []


def outlets(D, R, W, walls, log=print):
    """-> outs（格式同 takeoff_water.outlets_info）"""
    out = []
    for spec in W['fixtures']:
        use = spec['use']
        for b in _box(D, spec):
            f = {'type': TYPE[use], 'box': [(b[0], b[1]), (b[2], b[1]), (b[2], b[3]), (b[0], b[3])]}
            O = outlets_of(f, walls)
            if not O:
                log(f'！{use}（{spec.get("block") or spec.get("near")}）找不到背後的牆，出水口放在它中間'); c = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
                O = [('C', c, c, 'S')] + ([('H', c, c, 'S')] if 'H' in NEED[TYPE[use]][1] else [])
            for k, wp, pe, side in O:
                r = R.nearest(pe); name = r['name'] if r else '?'
                out.append({'kind': 'cold' if k == 'C' else 'hot', 'room': name, 'use': use, 'pt': pe, 'H': rules.OUTLET_H.get(use, 800),
                            'source': False, 'floor': bool(re.search(rules.FLOOR_ROOMS, name)), 'box': b})
    # 進水點、熱水器（圖上沒有，我判斷的位置寫在設定裡）
    ci, hh = tuple(W['source_cold']), tuple(W['source_hot'])
    for kind, p in (('cold', ci), ('hot', hh)):
        r = R.nearest(p); out.append({'kind': kind, 'room': r['name'] if r else '?', 'use': '进水' if kind == 'cold' else '热水器出水', 'pt': p, 'H': 0,
                                      'source': True, 'floor': False})
    if W.get('heater_cold_in'):                        # 熱水器另外要一路冷水進去
        p = tuple(W['heater_cold_in']); r = R.nearest(p)
        out.append({'kind': 'cold', 'room': r['name'] if r else '?', 'use': '热水器进水', 'pt': p, 'H': rules.OUTLET_H['进水/热水器'], 'source': False, 'floor': False})
    return out
