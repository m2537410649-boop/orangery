"""Socket layout (插座布置) without AutoCAD: furniture plan sheet of a DXF -> model (furniture, appliances,
to-ceiling cabinets) -> sockets beside what uses power, snapped onto the real wall face behind it; DXF preview +
LISP job drawn at --dx/--dy from the furniture sheet. Method: 知识/卡/插座.md「生成器」.

    .venv/bin/python tools/gen_socket.py out/x.dxf --win X0 Y0 X1 Y1 [--dx D --dy D] [--ceil-win ...] [--ref-dx D --ref-dy D]
                                --out out/x_k.dxf [--job dxm_x_k] [--note-xy X Y] [--png out/x_k.png]

Rules (card; heights from 知识/经验参数表.md, 我判斷的 where marked):
1. bed: one each side on the bed-head wall, over the nightstands (nightstand centre, else bed edge +-300).
   desk: one at its centre. tv cabinet: TV group (living room 电视 x3+网线, other rooms 电视 x2).
   sofa: both ends on its back wall. toilet: 智能马桶 beside it. basin: 镜前 防溅. washing machine: 洗衣机 防溅
   (balcony x2 = washer + dryer). kitchen: 水槽下 x2, 油烟机 over the stove, two 檯面 防溅 either side of the stove
   (900 off its centre, never behind it), 冰箱 (one, its own).
2. never inside a to-ceiling cabinet box: slide 300/600 along the wall, else drop with a note.
3. AC: vents on the ceiling sheet (text / layer / block 风口 出风 回风 送风) -> central AC, no wall AC sockets.
"""
import argparse, collections, math, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import geom, marks, rules
from home_rules import named
from gen_furn_dims import Out, _inpoly

LY = '插座'
H = rules.SOCKET_H
# 經驗參數表: 350 / 600 / 500 / 1300 / 2200 (使用者圖); hood 2200 我判斷的 (kitchen ceiling 2.40). bedside 750, desk 1050: from the table's
# "其他見過的高度" list, where each one goes is 我判斷的. under-sink 500: 我判斷的 (same as the toilet).
NRM = ((0, 1), (0, -1), (1, 0), (-1, 0))


def ang(v): return {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}[v]


def bbox(f):
    xs = [q[0] for q in f['box']]; ys = [q[1] for q in f['box']]; return min(xs), min(ys), max(xs), max(ys)


def back(W, b, reach=400, direction=None):
    """the wall a box stands against: (gap, normal into the room, wall coordinate) -- smallest gap wins"""
    x0, y0, x1, y1 = b; cx, cy = (x0 + x1) / 2, (y0 + y1) / 2; best = None
    for n in (direction,) if direction else NRM:
        ex, ey = (cx, y0 + 20) if n == (0, 1) else (cx, y1 - 20) if n == (0, -1) else (x0 + 20, cy) if n == (1, 0) else (x1 - 20, cy)
        p = geom.snap(W, ex, ey, ang(n), reach)
        if p:
            g = abs(ex - p[0]) + abs(ey - p[1])
            short = (n[0] == 0) == (x1 - x0 < y1 - y0)          # this side is the piece's short end
            k = (g // 50, short)                                   # a corner piece: on a tie its long side is the back (2026-10-19)
            if best is None or k < best[3]: best = (g, n, p[1] if n[0] == 0 else p[0], k)
    return best[:3] if best else None


def back_direction(f):
    return {'N': (0, -1), 'E': (-1, 0), 'S': (0, 1), 'W': (1, 0)}.get(f.get('back'))


def cabinet_boxes(M):
    return [bbox(k) for f in M['furniture'] for k in f['cabinets'] if k['kind'] == 'full']


def on_wall(W, n, wc, t):
    """point t along the wall (x for a horizontal wall, y for a vertical one) on its face, or None"""
    x, y = (t, wc + n[1] * 50) if n[0] == 0 else (wc + n[0] * 50, t)
    return geom.snap(W, x, y, ang(n), reach=120)


def blocked(p, cabs, own=None):
    return next((b for b in cabs if b is not own and b[0] - 50 < p[0] < b[2] + 50 and b[1] - 50 < p[1] < b[3] + 50), None)


def place(W, cabs, n, wc, t, own=None, ok=lambda p: True):
    for dt in (0, 300, -300, 600, -600):
        p = on_wall(W, n, wc, t + dt)
        if p and not blocked(p, cabs, own) and ok(p): return p, dt
    return None, None


def fridge(M):
    """model has no fridge type yet: an unknown / tall box 550-1000 x 550-800 that is not a sofa / bed part (我判斷的)"""
    out = []
    for f in M['furniture']:
        if f['type'] == 'kitchen counter': continue       # its why lists the parts in it ('... with sink+stove+fridge', 2026-10-20)
        if f['type'] in ('fridge', '冰箱') or 'fridge' in f['why'] or any('冰箱' in t for t in f.get('near_text') or []):
            out.append(f); continue
        a, b = sorted(f['size'])
        if not f.get('id') and f['type'] in ('unknown', 'tall cabinet') and 550 <= a <= 800 and 550 <= b <= 1000 and 'no sofa near' in f['why']: out.append(f)
    return out


def central_ac(E, win):
    if not win: return None
    pat = re.compile('风口|風口|出风|出風|回风|回風|送风|送風|风机盘管|風機盤管')
    return any(e.pts and win[0] < e.pts[0][0] < win[2] and win[1] < e.pts[0][1] < win[3] and
               (pat.search(e.text or '') or pat.search(e.layer) or pat.search(e.block or '')) for e in E)


def wall_ac(M, W, S):
    """no central AC: one split-unit socket H2200 per bedroom / study / living room (2026-10-19, 我判断的):
    on a wall beside the window wall (the outdoor unit goes outside it, the pipe run is short), 300 from that
    corner, not on the bed-head wall (cold air on the pillow) and not over a to-ceiling cabinet"""
    out = []
    cabs = cabinet_boxes(M)
    for r in M['rooms']:
        if not named(r['name'], 'sleeping', 'study', 'living-dining', 'living'): continue
        xs = [q[0] for q in r['poly']]; ys = [q[1] for q in r['poly']]; x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        bed = next((f for f in M['furniture'] if f['type'] == 'bed' and f['room'] == r['name']), None)
        bk = back(W, bbox(bed), direction=back_direction(bed)) if bed else None
        head = bk[1] if bk else None
        wins = [w for w in M['windows'] if r['name'] in w['rooms']]
        C = []
        for w in wins:
            bx = w['box']; hz = bx[2] - bx[0] > bx[3] - bx[1]
            # the window wall's side of the room, and the two side walls next to it
            wy = (bx[1] + bx[3]) / 2; wx = (bx[0] + bx[2]) / 2
            for n in ((1, 0), (-1, 0)) if hz else ((0, 1), (0, -1)):        # normal of the side wall into the room
                wc = x0 if n == (1, 0) else x1 if n == (-1, 0) else y0 if n == (0, 1) else y1
                if head == n: continue
                if hz: t = (y1 - 300) if wy > (y0 + y1) / 2 else (y0 + 300)
                else: t = (x1 - 300) if wx > (x0 + x1) / 2 else (x0 + 300)
                C.append((n, wc, t))
        # no window of its own (bay window, balcony door) or no wall there: any side wall, 300 from a corner
        for n, wc in (((1, 0), x0), ((-1, 0), x1), ((0, 1), y0), ((0, -1), y1)):
            if head == n: continue
            for t in ((y0 + 300, y1 - 300) if n[1] == 0 else (x0 + 300, x1 - 300)): C.append((n, wc, t))
        for n, wc, t in C:
            p, dt = place(W, cabs, n, wc, t)
            if p and _inpoly((p[0] + n[0] * 200, p[1] + n[1] * 200), r['poly']):
                out.append(dict(p=p, n=n, label='空调', h=H.get('ac', 2200), x=1, room=r['name'], splash=False, dev='AC', why='掛機（我判斷的）')); break
    return out


def bed_foot(M, W, S):
    """a bedroom with only the bedside pair gets one more socket on the wall facing the bed foot (TV / desk / charger,
    常見做法, 我判断的 2026-10-19), centred on the bed, H350"""
    out = []
    cabs = cabinet_boxes(M)
    for f in M['furniture']:
        if f['type'] != 'bed' or not f['room'] or sum(1 for q in S if q['room'] == f['room'] and q['dev'] != 'AC') > 2: continue
        b = bbox(f); bk = back(W, b, direction=back_direction(f))
        if not bk: continue
        n = (-bk[1][0], -bk[1][1])                    # facing the head wall, from the foot side
        r = next((r for r in M['rooms'] if r['name'] == f['room']), None)
        if not r: continue
        xs = [q[0] for q in r['poly']]; ys = [q[1] for q in r['poly']]
        wc = {(1, 0): min(xs), (-1, 0): max(xs), (0, 1): min(ys), (0, -1): max(ys)}[n]
        t = (b[0] + b[2]) / 2 if n[0] == 0 else (b[1] + b[3]) / 2
        p, dt = place(W, cabs, n, wc, t)
        if p and _inpoly((p[0] + n[0] * 200, p[1] + n[1] * 200), r['poly']):
            out.append(dict(p=p, n=n, label='', h=H['base'], x=1, room=f['room'], splash=False, dev='bed', why='床尾牆（電視/書桌，我判斷的）'))
    return out


def plan(M, W, G=()):
    """G: window lines -- there is wall under the sill, so a low socket (sink, desk) may go on a window side"""
    F = M['furniture']; S, notes = [], []
    cabs = [(*k['box'][0], *k['box'][1]) for f in F for k in f['cabinets'] if k['kind'] == 'full']
    def room(p): return next((r['name'] for r in M['rooms'] if _inpoly(p, r['poly'])), None) or ''
    def add(f, t, label, h, wet=False, n_=1, own=None, why='', reach=400):
        b = bbox(f); direction = back_direction(f); bk = back(W, b, reach, direction); Wp = W
        if not bk and not f.get('id') and G and h in (H['sink'], H['base'], H['desk'], H['toilet']):
            bk = back(list(W) + list(G), b, reach, direction); Wp = list(W) + list(G)
        if not bk: notes.append(f'{label}: {f["type"]} @{round((b[0]+b[2])/2)},{round((b[1]+b[3])/2)} 後面沒有牆，沒放'); return
        _, n, wc = bk; span = span_of(f, b, n)
        ok = lambda q: (room((q[0] + n[0] * 200, q[1] + n[1] * 200)) == (f['room'] or '') or not f['room']) and \
                       span[0] <= (q[0] if n[0] == 0 else q[1]) <= span[1]       # in the piece's own room, along its own run
        if why.startswith('檯面'):                  # counter sockets: never behind the stove (along the wall, 100 clear)
            ok0 = ok; ok = lambda q: ok0(q) and not ((b[0] if n[0] == 0 else b[1]) - 100 < (q[0] if n[0] == 0 else q[1]) < (b[2] if n[0] == 0 else b[3]) + 100)
        p, dt = place(Wp, cabs, n, wc, t(b, n), own, ok)
        if not p: notes.append(f'{label or why or f["type"]}: 牆面被到頂櫃擋或不在本房間，沒放'); return
        rm = room((p[0] + n[0] * 200, p[1] + n[1] * 200))
        S.append(dict(p=p, n=n, label=label, h=h, x=n_, room=rm, splash=wet or named(rm, 'wet'),
                      dev=f['type'], item_id=f.get('id'), why=why + (f' 挪{dt}避櫃' if dt else '')))
    counters = [bbox(g) for g in F if g['type'] == 'kitchen counter']
    def span_of(f, b, n):
        """how far along the wall a socket for f may go: a stove's counter sockets stay over the counter it sits in
        (150 in from its ends), beds/sofas +-700 beyond the piece, others the piece +-600"""
        lo_, hi_ = (b[0], b[2]) if n[0] == 0 else (b[1], b[3])
        if f['type'] == 'stove':
            c = next((c for c in counters if c[0] - 30 <= b[0] and b[2] <= c[2] + 30 and c[1] - 30 <= b[1] and b[3] <= c[3] + 30), None)
            if c: return ((c[0] if n[0] == 0 else c[1]) + 150, (c[2] if n[0] == 0 else c[3]) - 150)
        return lo_ - 700, hi_ + 700
    mid = lambda b, n: (b[0] + b[2]) / 2 if n[0] == 0 else (b[1] + b[3]) / 2
    lo = lambda b, n: b[0] if n[0] == 0 else b[1]
    hi = lambda b, n: b[2] if n[0] == 0 else b[3]
    nights = [f for f in F if f['type'] == 'nightstand']
    for f in F:
        ty, rm = f['type'], f['room'] or ''
        if ty == 'bed':
            b = bbox(f); ns = [g for g in nights if g['room'] == f['room']]
            bk = back(W, b, direction=back_direction(f)); sides = []
            if bk:
                for g in ns:
                    gb = bbox(g); gk = back(W, gb)
                    if gk and gk[1] == bk[1] and abs(gk[2] - bk[2]) < 50: sides.append(mid(gb, bk[1]))
            if len(sides) < 2: sides = [lo(b, bk[1] if bk else (0, 1)) - 300, hi(b, bk[1] if bk else (0, 1)) + 300]
            for s in sides[:2]: add(f, lambda b, n, s=s: s, '', H['bedside'], why='床頭（床頭櫃上方）')
        elif ty == 'desk': add(f, mid, '书桌', H['desk'], reach=1000)   # a desk may stand off the wall (window sill, cabinet): look further
        elif ty == 'tv cabinet':
            add(f, mid, '电视 x3+网线' if '客' in rm else '电视 x2', H['base'], why='電視組')
        elif ty.startswith('sofa'):
            add(f, lambda b, n: lo(b, n) + 150, '', H['base'], why='沙發邊'); add(f, lambda b, n: hi(b, n) - 150, '', H['base'], why='沙發邊')
        elif ty == 'toilet' and f.get('squat'): pass                    # a squat pan has a cistern, nothing electric
        elif ty == 'toilet': add(f, lambda b, n: mid(b, n) + 400, '智能马桶', H['toilet'], wet=True)
        elif ty == 'basin': add(f, mid, '镜前', H['splash'], wet=True)
        elif ty == 'washing machine':
            add(f, mid, '洗衣机', H['splash'], wet=True, reach=1000, n_=2 if '阳' in rm or '陽' in rm else 1, why='洗衣+烘乾' if '阳' in rm else '')
        elif ty == 'sink': add(f, mid, '水槽下', H['sink'], wet=True, n_=2, why='廚寶+淨水')
        elif ty == 'stove':
            add(f, mid, '油烟机', H['hood'], wet=True)
            for s in (-900, 900): add(f, lambda b, n, s=s: mid(b, n) + s, '', H['splash'], wet=True, why='檯面（不在灶後）')
    for f in fridge(M):
        b = bbox(f); own = next((k for k in cabs if abs(k[0] - b[0]) < 30 and abs(k[1] - b[1]) < 30), None)
        add(f, mid, '冰箱', H['fridge'], own=own, why='按布置冰箱' if f.get('id') else '冰箱（認法我判斷的）')
    if not fridge(M): notes.append('冰箱：家具圖上沒認出，沒放（要使用者指位置）')
    # a socket on the stove's back wall right behind the stove is not allowed: drop counter ones that ended there
    for f in F:
        if f['type'] != 'stove': continue
        b = bbox(f)
        for s in [s for s in S if s['why'].startswith('檯面') and (b[0] - 100 < s['p'][0] < b[2] + 100 if s['n'][0] == 0 else b[1] - 100 < s['p'][1] < b[3] + 100)]:
            S.remove(s); notes.append('檯面插座落在灶後，刪了')
    # nothing else behind a fridge
    for f in fridge(M):
        b = bbox(f)
        for s in [s for s in S if s['label'] != '冰箱' and b[0] - 50 < s['p'][0] < b[2] + 50 and b[1] - 50 < s['p'][1] < b[3] + 50]:
            S.remove(s); notes.append(f'{s["why"] or s["label"]}: 在冰箱後面，刪了')
    # two sockets on the same spot (e.g. bedside from two passes) -> one
    U = []
    for s in S:
        if not any(math.dist(s['p'], u['p']) < 150 for u in U): U.append(s)
    return U, notes


def check(S, W, cabs, M):
    bad = []
    for s in S:
        if not geom.snap(W, s['p'][0] + s['n'][0] * 30, s['p'][1] + s['n'][1] * 30, ang(s['n']), reach=60): bad.append((s, 'not on a wall'))
        if s['label'] != '冰箱' and blocked(s['p'], cabs): bad.append((s, 'behind a to-ceiling cabinet'))
    need = {'bed', 'desk', 'tv cabinet', 'toilet', 'basin', 'washing machine', 'sink', 'stove', 'fridge'}
    got = {(s['dev'], s['room']) for s in S}
    drawn = {s.get('item_id') for s in S if s.get('item_id')}
    miss = [f['type'] + '@' + (f['room'] or '-') + (f" ({f['id']})" if f.get('id') else '')
            for f in M['furniture'] if (f['type'] in need or f['type'].startswith('sofa')) and not f.get('squat')
            and (f['id'] not in drawn if f.get('id') else (f['type'], f['room'] or '') not in got)]
    return bad, miss


def ref_count(E, win, dx, dy, rooms):
    w = (win[0] + dx, win[1] + dy, win[2] + dx, win[3] + dy); c = collections.Counter()
    for e in E:
        if e.layer != LY: continue
        for a in e.arcs:
            if w[0] < a[0] < w[2] and w[1] < a[1] < w[3]:
                c[next((r['name'] for r in rooms if _inpoly((a[0] - dx, a[1] - dy), r['poly'])), '-')] += 1
    return c


def tag(s):
    if not s['label'] and s.get('quiet'): return ''
    t = s['label'] + (' 防溅' if s['splash'] and not s.get('dry') and s['label'] not in ('水槽下', '冰箱', '油烟机', '智能马桶') else '')
    t = (t + f' H{s["h"]}' if s['h'] != H['base'] else t).strip()
    return t + (f' x{s["x"]}' if s['x'] > 1 and 'x' not in s['label'] else '')


NOTE = ['插座说明：', f'1. 未注明者为五孔插座，距地{H["base"]}。', '2. 厨卫、阳台插座带防溅盖板（文字注“防溅”）。',
        '3. 电视位含电视、机顶盒、路由插座及网线；卫生间用电热水器时，插座底边距地不低于2300。', '4. 本图仅供参考，以现场复核为准。']


def write(path, job, S, dx, dy, base, note_xy, notes, ac, *, legend=None):
    o = Out(job, 'A-DIMENSION', 'Standard')
    for ly, c in ((LY, 1), ('插座图家具', 8)):
        if ly not in o.doc.layers: o.doc.layers.add(ly, color=c)
    if o.j: o.j.layer(LY, 1)
    for (a, b), (c, d) in base: o.ms.add_line((a + dx, b + dy), (c + dx, d + dy), dxfattribs={'layer': '插座图家具'})  # preview only
    def ln(a, b, c, d):
        o.ms.add_line((a + dx, b + dy), (c + dx, d + dy), dxfattribs={'layer': LY})
        if o.j: o.j.ln(LY, a + dx, b + dy, c + dx, d + dy)
    boxes = []
    for s in S:                                            # semicircle r90 on the wall face, bulge + stem into the room
        (x, y), (nx, ny) = s['p'], s['n']; ux, uy = -ny, nx; a0 = (math.atan2(ny,nx) - math.pi/2) % (2*math.pi)
        o.ms.add_arc((x + dx, y + dy), 90, math.degrees(a0), math.degrees(a0) + 180, dxfattribs={'layer': LY})
        if o.j: o.j.ar(LY, x + dx, y + dy, 90, math.degrees(a0), (math.degrees(a0) + 180) % 360)   # ca-ar takes degrees
        ln(x - ux * 90, y - uy * 90, x + ux * 90, y + uy * 90); ln(x + nx * 90, y + ny * 90, x + nx * 170, y + ny * 170)
        if s['splash']: ln(x - ux * 110 + nx * 200, y - uy * 110 + ny * 200, x + ux * 110 + nx * 200, y + uy * 110 + ny * 200)  # splash bar
        t = tag(s)
        if t:                                              # label beside the symbol; slide along the wall / further out until it is clear of the labels already placed
            w = sum(100 if ord(c) > 127 else 60 for c in t)
            for du, dn in ((0, 0), (0, 130), (0, -130), (0, 260), (0, -260), (0, 390), (250, 0), (-250, 0)):
                tx_ = x + nx * 220 - (w if nx < 0 else 0) + ux * du
                ty_ = y + ny * (220 + abs(dn)) + (0 if ny else 120 + dn) + uy * du
                bx = (tx_, ty_, tx_ + w, ty_ + 100)
                if not any(bx[0] < b[2] and b[0] < bx[2] and bx[1] < b[3] and b[1] < bx[3] for b in boxes): break
            boxes.append(bx); marks.tag(o.tx(LY, t, tx_ + dx, ty_ + dy, 120), 'symbol', s.get('at', (x + dx, y + dy)), (nx, ny))
    if note_xy:
        nn = NOTE[:4] + (['4. 本户按中央空调方案，设备电源及风口与空调公司核对。'] if ac else []) + [f'{4 + bool(ac)}. ' + NOTE[4][3:]]
        nn += ['图例：半圆=五孔插座；外侧短横=防溅盖板；文字=用途/高度/数量。']
        for k, t in enumerate(legend if legend is not None else nn): o.tx('文字标注层', t, note_xy[0], note_xy[1] - 380 * k, 150)
    o.doc.saveas(path)
    if o.j: o.j.save(f'"sockets={len(S)}"')


def png(path, base, S, win, px=900):
    import subprocess
    x0, y0, x1, y1 = win; s = px / max(x1 - x0, y1 - y0); X = lambda x: (x - x0) * s; Y = lambda y: px - (y - y0) * s
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}"><rect width="100%" height="100%" fill="white"/>']
    for (a, b), (c, d) in base: o.append(f'<line x1="{X(a):.1f}" y1="{Y(b):.1f}" x2="{X(c):.1f}" y2="{Y(d):.1f}" stroke="#aaa" stroke-width="0.5"/>')
    for k in S:
        x, y = k['p']; nx, ny = k['n']
        o.append(f'<circle cx="{X(x + nx * 45):.1f}" cy="{Y(y + ny * 45):.1f}" r="4" fill="{"#06c" if k["splash"] else "#c00"}"/>')
        t = tag(k)
        if t: o.append(f'<text x="{X(x + nx * 250):.1f}" y="{Y(y + ny * 250):.1f}" font-size="9" fill="#c00">{t}</text>')
    o.append('</svg>'); svg = os.path.splitext(path)[0] + '.svg'; open(svg, 'w').write('\n'.join(o))
    subprocess.run(['qlmanage', '-t', '-s', str(px), '-o', os.path.dirname(os.path.abspath(path)), svg], capture_output=True)
    os.replace(svg + '.png', path); os.remove(svg)


def main():
    a = argparse.ArgumentParser(); a.add_argument('dxf'); a.add_argument('--win', nargs=4, type=float, required=True)
    a.add_argument('--dx', type=float, default=0); a.add_argument('--dy', type=float, default=0)
    a.add_argument('--ceil-win', nargs=4, type=float); a.add_argument('--ref-dx', type=float); a.add_argument('--ref-dy', type=float, default=0)
    a.add_argument('--out', default='out/socket_preview.dxf'); a.add_argument('--job'); a.add_argument('--note-xy', nargs=2, type=float)
    a.add_argument('--png'); a.add_argument('--png-win', nargs=4, type=float)
    a.add_argument('--layout-data', help='確認的家具和空調方案')
    r = a.parse_args(); win = tuple(r.win)
    import cad, model, layout_data
    E = cad.load(r.dxf); M = model.build(E, win)
    review = layout_data.load(r.layout_data, r.dxf) if r.layout_data else None
    if review:
        layout_data.require_window(review, win)
        if 'items' in review:
            M['furniture'] = layout_data.model_items(review)
            print(f"採用確認的布置物件 {len(M['furniture'])} 件")
    Ew = [e for e in E if e.pts and model._in(win, e.pts[0])]
    W = [s for e in Ew if e.layer in M['wall_layers'] and e.handle != '-' for s in e.segs]
    ac = central_ac(E, tuple(r.ceil_win) if r.ceil_win else None)
    if review and 'items' in review:
        import plan as plan_reader
        W = plan_reader.read_sheet(E, win)['walls']
    G = [sg for e in Ew if re.search('窗|玻璃|glass|window', e.layer, re.I) for sg in e.segs]
    S, notes = plan(M, W, G)
    S += bed_foot(M, W, S)
    hvac = (review or {}).get('hvac')
    vents = ac
    if hvac is not None:
        ac = {'split': False, 'central': True, 'none': None, 'unknown': None}[hvac]
    if hvac == 'split' and vents:
        ac = None
        notes.append('掛機方案與吊頂風口衝突，待核；本次未放空調插座')
    elif hvac == 'central' and vents is not True:
        notes.append('已指定中央空調，吊頂未讀到風口，待核設備與風口')
    if hvac == 'none': notes.append('布置規格未設空調')
    elif hvac == 'unknown': notes.append('空調方案待核，未放空調插座')
    elif ac is None and hvac is None: notes.append('空調方案沒查（沒給 --ceil-win），沒放空調插座')
    elif not ac:
        S += wall_ac(M, W, S)
        notes.append('按布置掛機方案放空調插座，室外機、穿牆及冷凝水位置待核' if hvac == 'split' else
                     '吊頂圖沒有風口：掛機插座為建議點位（我判斷的，外機位待定）')
    cabs = cabinet_boxes(M)
    bad, miss = check(S, list(W) + list(G), cabs, M)   # a sink socket under the window sill is on the wall
    base = [s for e in Ew if not e.text and (e.layer in M['wall_layers'] or e.handle == '-' or model.FURN_LY.search(e.layer)) for s in e.segs]
    write(r.out, r.job, S, r.dx, r.dy, base, r.note_xy, notes, ac)
    print(f"sockets {len(S)} (points; with xN {sum(s['x'] for s in S)}), central AC {ac}; off-wall/behind-cabinet {len(bad)}; "
          f"appliances without socket {len(miss)} {miss} -> {r.out}" + (f', lisp/jobs/{r.job}.lsp' if r.job else ''))
    for s in S: print(f"  {s['room'] or '-'}: ({round(s['p'][0])},{round(s['p'][1])}) {tag(s) or '-'} [{s['dev']} {s['why']}]")
    for s, why in bad: print('  !', s['room'], s['p'], why)
    for f in miss: print(f'  ! {f} 插座未落位，待核')
    for n in notes: print('  note:', n)
    if r.ref_dx is not None:
        ref = ref_count(E, win, r.ref_dx, r.ref_dy, M['rooms']); mine = collections.Counter(s['room'] or '-' for s in S)
        print('sockets per room (mine/sheet, symbols):', ', '.join(f'{k} {mine.get(k, 0)}/{ref.get(k, 0)}' for k in sorted(set(mine) | set(ref), key=str)))
    if r.png:
        pw = r.png_win or win; png(r.png, base, S, pw); print('->', r.png)


if __name__ == '__main__':
    main()
