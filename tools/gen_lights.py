"""Light layout (燈具定位) without AutoCAD: a ceiling sheet window of a DXF -> lights placed from the ceiling
zones (gen_ceil_dims.zones) + the fewest locating chains, written as a DXF preview and a LISP job (drawn at
--dx from the ceiling sheet, i.e. onto the light sheet). Method: 知识/卡/灯具定位.md「生成器」.

    .venv/bin/python tools/gen_lights.py out/x.dxf --win X0 Y0 X1 Y1 [--dx 36500] [--ref-dx 36500] --out out/x_l.dxf --job dxm_x_l [--png out/x_l.png]

Rules (all mine unless the card says otherwise):
1. recess = a zone lying inside another zone of the same room (the outer one is the drop band). The largest
   recess of a room gets the main light (吊灯) at its centre; its size = short side / 9 (200-350).
2. downlights on each band side of a recess, OFF mm from the recess edge (band/2 clamped to 220-350, <= band-100);
   n = ceil(side/1500) per side, centred on the recess side, spacing 0.55 x side (n=2) / 0.4 x side (n=3+).
   A side whose band holds a light slot (two slots < SLOT wide) is a light-strip side: no downlights.
   Smaller recesses in the same room: downlights on their two long sides only.
3. a flat zone (no recess inside, not a band): one downlight at its centre if its long side <= 3600, else
   ceil(L/1800) along the centre line. Strips (curtain box / narrow band) and slots get nothing.
4. pattern zones (gusset tiles / slats): devices already drawn on the ceiling sheet (layer --dev-layer) inside
   them are kept as they are; a pattern without any gets one light in the middle (wet rooms: a 300x600 module).
5. drop any light within 100 of a to-ceiling cabinet (model furniture with an X) or outside its room by < 100.
Dims: one chain per downlight row = nearest wall face, every light, wall face; a chain symmetric about the
room (end gaps within 20) drops the two wall gaps (note). Single centred lights and main lights: note only.
"""
import argparse, collections, json, math, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_ceil_dims as G
import light_data, marks
from gen_furn_dims import Out, _inpoly
from home_rules import named

SLOT, BAND_OFF, OFF_MAX, STEP, FLAT_MAX = G.SLOT, 220, 350, 1500, 3600


def _ba(z): b = z['box']; return (b[2] - b[0]) * (b[3] - b[1])


def recesses(Z):
    zs = [z for z in Z if z['kind'] == 'zone']
    for z in zs: z['inner'] = []; z['outer'] = None
    for z in zs:
        b = z['box']
        cand = [o for o in zs if o is not z and o['room'] == z['room'] and _ba(o) > _ba(z) and
                o['box'][0] <= b[0] + 1 and o['box'][1] <= b[1] + 1 and o['box'][2] >= b[2] - 1 and o['box'][3] >= b[3] - 1]
        if cand:
            o = min(cand, key=_ba); z['outer'] = o; o['inner'].append(z)
    return zs


def _slot_side(Z, room, rbox, side):
    """a slot zone running along this side of the recess, just outside it"""
    x0, y0, x1, y1 = rbox
    for s in Z:
        if s['kind'] != 'slot' or s['room'] != room: continue
        a0, b0, a1, b1 = s['box']
        if side in 'WE' and a1 - a0 < SLOT and b1 - b0 > 0.4 * (y1 - y0):
            if (side == 'E' and x1 - 20 <= a0 <= x1 + 400) or (side == 'W' and x0 - 400 <= a1 <= x0 + 20): return True
        if side in 'SN' and b1 - b0 < SLOT and a1 - a0 > 0.4 * (x1 - x0):
            if (side == 'N' and y1 - 20 <= b0 <= y1 + 400) or (side == 'S' and y0 - 400 <= b1 <= y0 + 20): return True
    return False


def _row(c, L, n):
    if n == 1: return [c]
    sp = (0.55 if n == 2 else 0.4) * L if n <= 3 else L / n
    return [c + (k - (n - 1) / 2) * sp for k in range(n)]


def place(Z, P):
    L, rows = [], []                                   # L: dict(kind, x, y, r, room, why)
    zs = recesses(Z)
    by_room = collections.defaultdict(list)
    for z in zs: by_room[z['room']].append(z)
    for room, Rz in by_room.items():
        rec = [z for z in Rz if z['outer'] is not None and z['area'] >= 1.5 and z['width'] >= 500]
        rec.sort(key=lambda z: -z['area'])
        for k, z in enumerate(rec):
            x0, y0, x1, y1 = z['box']; ob = z['outer']['box']; cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if k == 0:
                L.append(dict(kind='main', x=cx, y=cy, r=max(200, min(350, round(min(x1 - x0, y1 - y0) / 9 / 50) * 50)), room=room, why='recess centre'))
            sides = 'WESN' if k == 0 else ('WE' if y1 - y0 >= x1 - x0 else 'SN')
            for sd in sides:
                band = {'W': x0 - ob[0], 'E': ob[2] - x1, 'S': y0 - ob[1], 'N': ob[3] - y1}[sd]
                if band < 300 and k == 0 or _slot_side(Z, room, z['box'], sd): continue
                off = min(max(band / 2, BAND_OFF), OFF_MAX, band - 100) if band > 300 else BAND_OFF
                if sd in 'WE':
                    x = x0 - off if sd == 'W' else x1 + off; Ls = y1 - y0; ys = _row(cy, Ls, math.ceil(Ls / STEP))
                    pts = [(x, y) for y in ys]; rows.append(dict(room=room, h=False, pts=pts))
                else:
                    y = y0 - off if sd == 'S' else y1 + off; Ls = x1 - x0; xs = _row(cx, Ls, math.ceil(Ls / STEP))
                    pts = [(x, y) for x in xs]; rows.append(dict(room=room, h=True, pts=pts))
                L += [dict(kind='down', x=p[0], y=p[1], r=60, room=room, why=f'band {sd} of recess') for p in pts]
        for z in Rz:
            if z['inner'] or z['outer'] is not None and z['area'] >= 1.5 and z['width'] >= 500: continue
            x0, y0, x1, y1 = z['box']; cx, cy = (x0 + x1) / 2, (y0 + y1) / 2; Lz = max(x1 - x0, y1 - y0)
            if named(room, 'sleeping', 'study') and (x1 - x0) * (y1 - y0) >= 5e6 and min(x1 - x0, y1 - y0) >= 1800:
                # a bedroom / study with a flat ceiling: one ceiling light in the middle (吸顶灯, 常見做法, 我判断的 2026-10-19)
                L.append(dict(kind='main', x=cx, y=cy, r=200, room=room, why='flat room: ceiling light', centred=True)); continue
            if Lz <= FLAT_MAX: L.append(dict(kind='down', x=cx, y=cy, r=60, room=room, why='flat zone centre', centred=True)); continue
            n = math.ceil(Lz / 1800); h = x1 - x0 >= y1 - y0
            pts = [(x0 + (k + .5) * (x1 - x0) / n, cy) if h else (cx, y0 + (k + .5) * (y1 - y0) / n) for k in range(n)]
            rows.append(dict(room=room, h=h, pts=pts)); L += [dict(kind='down', x=p[0], y=p[1], r=60, room=room, why='flat zone row') for p in pts]
    return L, rows


def wet_slot(z, E, ceil='吊顶', w=300, h=600):
    """a 300x600 module on the gusset grid (使用者 2026-10-20：廚衛的燈沒嵌在吊頂裡): every placement whose four edges lie on
    grid lines (or the zone edge), nearest the zone centre, not over the room name / elevation mark -> centre, or None"""
    x0, y0, x1, y1 = z['box']; X, Y = {round(x0), round(x1)}, {round(y0), round(y1)}
    for e in E:
        if e.layer != ceil: continue
        for a, b in e.segs:
            if abs(a[0] - b[0]) < 1 and x0 - 5 <= a[0] <= x1 + 5 and min(a[1], b[1]) < y1 and max(a[1], b[1]) > y0: X.add(round(a[0]))
            if abs(a[1] - b[1]) < 1 and y0 - 5 <= a[1] <= y1 + 5 and min(a[0], b[0]) < x1 and max(a[0], b[0]) > x0: Y.add(round(a[1]))
    near = lambda v, S: any(abs(v - s) <= 3 for s in S)
    T = []                                           # the room name and the elevation mark (text + triangle + line)
    for e in E:
        if not e.pts or not (x0 - 300 <= e.pts[0][0] <= x1 + 300 and y0 - 300 <= e.pts[0][1] <= y1 + 300): continue
        if e.text:
            tx, ty = e.pts[0]; T.append((tx, ty, tx + max(1, len(e.text)) * e.h * 0.95, ty + e.h))
        elif re.search('标高|標高', e.layer):
            xs = [p[0] for s in e.segs for p in s]; ys = [p[1] for s in e.segs for p in s]
            if xs: T.append((min(xs), min(ys), max(xs), max(ys)))
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2; best = None
    for gx in X:
        for gy in Y:
            bx = (gx, gy, gx + w, gy + h)
            if not (near(bx[2], X) and near(bx[3], Y) and bx[0] >= x0 - 1 and bx[2] <= x1 + 1 and bx[1] >= y0 - 1 and bx[3] <= y1 + 1): continue
            if any(t[0] < bx[2] and t[2] > bx[0] and t[1] < bx[3] and t[3] > bx[1] for t in T): continue
            d = math.dist(((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2), (cx, cy))
            if best is None or d < best[0]: best = (d, ((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2))
    return best[1] if best else None


def devices(Z, E, layer, win):
    """ceiling-sheet devices inside pattern zones (kept), and a centre light for a pattern without any"""
    pats = [z for z in Z if z['kind'] == 'pattern']; keep, new = [], []
    ents = [e for e in E if e.layer == layer]
    for z in pats:
        x0, y0, x1, y1 = z['box']
        mine = [e for e in ents if e.pts and all(x0 - 50 <= p[0] <= x1 + 50 and y0 - 50 <= p[1] <= y1 + 50 for p in e.pts)]
        if mine: keep += [(z['room'], e) for e in mine]
        else:
            wet = named(z['room'], 'gusset')
            at = wet_slot(z, E) if wet else None
            x, y = at if at else ((x0 + x1) / 2, (y0 + y1) / 2)
            new.append(dict(kind='module' if wet else 'main', x=x, y=y, r=0 if wet else 200, room=z['room'],
                            why='pattern without a device' + ('（扣板格上，避開房名標高）' if at else ''), centred=not at))
    return keep, new


def check(L, P, M):
    cabs = [f['box'] for f in M['furniture'] if f.get('cabinet') == 'full']
    bad = []
    for l in L:
        for b in cabs:
            xs = [p[0] for p in b]; ys = [p[1] for p in b]
            if min(xs) - 100 < l['x'] < max(xs) + 100 and min(ys) - 100 < l['y'] < max(ys) + 100: bad.append((l, 'over a to-ceiling cabinet')); break
        r = next((r for r in P['rooms'] if r['name'] == l['room']), None)
        if r and not all(_inpoly((l['x'] + dx, l['y'] + dy), r['poly']) for dx, dy in ((100, 0), (-100, 0), (0, 100), (0, -100))):
            bad.append((l, 'within 100 of a wall / partition'))
    return bad


def chains(rows, P):
    out, notes, seen = [], [], []
    for rw in rows:
        ax0 = 0 if rw['h'] else 1                 # a row whose lights line up with a row already dimensioned (opposite side): skip
        key = sorted(p[ax0] for p in rw['pts'])
        if any(k[0] == rw['room'] and k[1] == rw['h'] and len(k[2]) == len(key) and all(abs(u - v) <= 30 for u, v in zip(k[2], key)) for k in seen):
            notes.append(('same', rw['room'])); continue
        seen.append((rw['room'], rw['h'], key))
        r = next(r for r in P['rooms'] if r['name'] == rw['room']); Q = r['poly']; h = rw['h']; ax, ox = (0, 1) if h else (1, 0)
        pts = sorted(rw['pts'], key=lambda p: p[ax]); s = pts[0][ox]
        W = sorted(a[ax] for a, b in zip(Q, Q[1:] + Q[:1]) if abs(a[ax] - b[ax]) < 1 and min(a[ox], b[ox]) < s < max(a[ox], b[ox]))
        lo = max([w for w in W if w < pts[0][ax]], default=None); hi = min([w for w in W if w > pts[-1][ax]], default=None)
        c = ([lo] if lo is not None else []) + [p[ax] for p in pts] + ([hi] if hi is not None else [])
        if len(c) < 2: continue
        gaps = [b - a for a, b in zip(c, c[1:])]; sg = list(zip(c, c[1:]))
        if lo is not None and hi is not None and abs(gaps[0] - gaps[-1]) <= 20:     # centred row: ends go to the note
            inner = sg[1:-1]; notes.append(('centre', rw['room']))
            # evenly spaced as well: one spacing is enough (the note says 等距)
            sg = inner[:1] if inner and max(gaps[1:-1]) - min(gaps[1:-1]) <= 20 else inner
        else:                                   # not centred but evenly spaced: wall to the first light + one spacing
            g0 = 1 if lo is not None else 0; inner = gaps[g0:len(gaps) - (hi is not None)]
            if len(inner) >= 2 and max(inner) - min(inner) <= 20: sg = sg[:g0 + 1]
        for a, b in sg:
            p0, p1 = ((a, s), (b, s)) if h else ((s, a), (s, b))
            out.append(dict(p0=p0, p1=p1, loc=p0, h=h, room=rw['room']))
    return out, notes


def ref_lights(E, win, dx, layer):
    """lights on an existing light sheet (window shifted by dx), back in ceiling-sheet coords: r 50-70 circle =
    downlight, a circle >= 150 = main light (several concentric -> one)"""
    w = (win[0] + dx, win[1], win[2] + dx, win[3]); out = []
    C = [c for e in E if e.layer == layer for c in e.circles if w[0] < c[0] < w[2] and w[1] < c[1] < w[3]]
    for x, y, r in C:
        k = 'down' if 50 < r <= 70 else 'main' if r >= 150 else None
        if k and not any(o['kind'] == k and math.hypot(o['x'] - (x - dx), o['y'] - y) < 5 for o in out): out.append(dict(kind=k, x=x - dx, y=y, r=r))
    return out


def compare(L, ref, P, tol=100):
    def room(p): return next((r['name'] for r in P['rooms'] if _inpoly(p, r['poly'])), None)
    for o in ref: o['room'] = room((o['x'], o['y']))
    ref = [o for o in ref if o['room']]                # legend etc. outside the rooms
    used, near, far = set(), [], []
    for l in L:
        if l['kind'] == 'module': continue
        c = [(math.hypot(o['x'] - l['x'], o['y'] - l['y']), k) for k, o in enumerate(ref) if k not in used and o['kind'] == l['kind']]
        d, k = min(c, default=(1e9, None))
        if d <= 400: used.add(k); (near if d <= tol else far).append((l, ref[k], d))
    miss = [o for k, o in enumerate(ref) if k not in used]
    extra = [l for l in L if l['kind'] != 'module' and not any(l is a for a, _, _ in near + far)]
    cnt = collections.defaultdict(lambda: [0, 0])
    for l in L:
        if l['kind'] != 'module': cnt[l['room']][0] += 1
    for o in ref: cnt[o['room']][1] += 1
    return cnt, near, far, miss, extra


def company_symbol(name):
    """the designer's legend symbol (素材库/常用/灯具符号.json, taken from the reference drawings) as polylines centred on (0, 0); None when missing"""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '素材库', '常用', '灯具符号.json')
    if not os.path.exists(path): return None
    with open(path, encoding='utf-8') as f: return json.load(f).get(name)


def write(path, job, L, keep, dims, dx, layer, dly, sty, notes, note_xy, records=(), *, simple_down=False, own_legend=True):
    o = Out(job, dly, sty or 'Standard')
    if layer not in o.doc.layers: o.doc.layers.add(layer, color=3)
    def ci(x, y, r):
        o.ms.add_circle((x + dx, y), r, dxfattribs={'layer': layer})
        if o.j: o.j.ci(layer, x + dx, y, r)
    def ln(a, b, c, d):
        o.ms.add_line((a + dx, b), (c + dx, d), dxfattribs={'layer': layer})
        if o.j: o.j.ln(layer, a + dx, b, c + dx, d)
    down = None if simple_down else company_symbol('射灯')                  # the designer's point light: 射灯 120 (新块 uses it 242 times, 使用者 2026-10-20 筒灯 418 太大); the old cross-circle if missing
    def sym(x, y, S):                             # one polyline per stroke (a circle is one stroke, not 30 lines)
        for pl in S:
            pts = [(x + a + dx, y + b) for a, b in pl]
            o.ms.add_lwpolyline(pts, dxfattribs={'layer': layer})
            if o.j: o.j.pl(layer, pts)
    def light(kind, x, y, R=0):
        if kind == 'down':
            if down: sym(x, y, down)
            else: ci(x, y, 60); ln(x - 90, y, x + 90, y); ln(x, y - 90, x, y + 90)
        elif kind == 'pendant':
            ci(x, y, R)
            ln(x-R, y, x+R, y); ln(x, y-R, x, y+R)
        elif kind == 'main':
            ci(x, y, R); ci(x, y, round(R * 0.6))
            for ux, uy in ((1, 0), (-1, 0), (0, 1), (0, -1)): ci(x + ux * R, y + uy * R, 50)
        else:
            for a, b, c, d in ((x - 150, y - 300, x + 150, y - 300), (x + 150, y - 300, x + 150, y + 300), (x + 150, y + 300, x - 150, y + 300), (x - 150, y + 300, x - 150, y - 300)): ln(a, b, c, d)
    for l in L: light(l['kind'], l['x'], l['y'], l['r'])
    for _, e in keep:
        for (a, b), (c, d) in e.segs: ln(a, b, c, d)
        for x, y, r in e.circles: ci(x, y, r)
        if not e.segs:
            for x, y, r, a, b in e.arcs:
                aa, bb = math.degrees(a), math.degrees(b)
                o.ms.add_arc((x+dx, y), r, aa, bb, dxfattribs={'layer': layer})
                if o.j: o.j.ar(layer, x+dx, y, r, aa, bb)
    for g in records:
        for x, y in g['points']:
            marks.tag(o.tx('灯具控制组', g['id'], x+dx+140, y-180, 120), 'symbol', (x+dx, y))
    for d in dims: o.dim((d['p0'][0] + dx, d['p0'][1]), (d['p1'][0] + dx, d['p1'][1]), (d['loc'][0] + dx, d['loc'][1]), d['h'])
    if note_xy:
        for k, t in enumerate(notes): o.tx('文字标注层', t, note_xy[0], note_xy[1] - 380 * k, 150)
        kinds = [k for k in ('main', 'pendant', 'down', 'module') if any(l['kind'] == k for l in L)]   # legend: only what this sheet uses
        lx, y0 = note_xy[0] - 4600, note_xy[1]      # left of the notes, same top: stays inside the frame
        if not own_legend: kinds = []
        if kinds: o.tx('文字标注层', '图例：', lx, y0, 150)
        for k, kind in enumerate(kinds):
            yy = y0 - 700 * (k + 1) + 150
            light(kind, lx + 400 - dx, yy, 250)
            o.tx('文字标注层', LEGEND[kind], lx + 1000, yy - 75, 150)
    o.doc.saveas(path)
    if o.j: o.j.save(f'"lights={len(L)} kept={len(keep)} dims={len(dims)}"')


LEGEND = {'pendant': '餐桌吊灯', 'main': '吊灯/吸顶灯（主灯）', 'down': '射灯', 'module': '300*600 灯/暖风/换气'}


def note_text(notes, L):
    t = ['灯具说明：', '1. 灯具型号、色温由业主确认。', '2. 餐吊灯按桌位；同一排等距（只标一个间距），对边一排与已标的一排对齐。',
         f'3. 射灯距吊顶造型边{BAND_OFF}起，沿下吊带均匀布置。', '4. 灯槽内暗藏灯带；厨卫灯具、暖风、换气按扣板模数占整格。',
         '5. 吊灯一路、射灯一路、灯带一路，开关按回路配置。', '6. 本图尺寸仅供参考，如有误按实际现场而定。']
    return t


def png(path, E, win, L, ref, dims, px=900):
    import subprocess
    from gen_furn_dims import Dims
    x0, y0, x1, y1 = win; s = px / max(x1 - x0, y1 - y0); X = lambda x: (x - x0) * s; Y = lambda y: px - (y - y0) * s
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}"><rect width="100%" height="100%" fill="white"/>']
    for e in E:
        if e.typ == 'DIMENSION' or not e.pts or not (x0 <= e.pts[0][0] <= x1 and y0 <= e.pts[0][1] <= y1): continue
        c = '#e99' if e.layer == '吊顶' else '#bbb'
        for (a0, b0), (a1, b1) in e.segs: o.append(f'<line x1="{X(a0):.1f}" y1="{Y(b0):.1f}" x2="{X(a1):.1f}" y2="{Y(b1):.1f}" stroke="{c}" stroke-width="0.5"/>')
    for r in ref: o.append(f'<circle cx="{X(r["x"]):.1f}" cy="{Y(r["y"]):.1f}" r="{4 if r["kind"] == "down" else 7}" fill="none" stroke="#f60" stroke-width="1"/>')
    for l in L: o.append(f'<circle cx="{X(l["x"]):.1f}" cy="{Y(l["y"]):.1f}" r="{2 if l["kind"] == "down" else 4}" fill="{"#06f" if l["kind"] != "module" else "#0a0"}"/>')
    for d in dims:
        (a, b), _, _ = Dims.parts(d['p0'], d['p1'], d['loc'], d['h'])
        o.append(f'<line x1="{X(a[0]):.1f}" y1="{Y(a[1]):.1f}" x2="{X(b[0]):.1f}" y2="{Y(b[1]):.1f}" stroke="#0a0" stroke-width="0.6"/>')
    o.append('</svg>'); svg = os.path.splitext(path)[0] + '.svg'; open(svg, 'w').write('\n'.join(o))
    subprocess.run(['qlmanage', '-t', '-s', str(px), '-o', os.path.dirname(os.path.abspath(path)), svg], capture_output=True)
    os.replace(svg + '.png', path); os.remove(svg)


def furniture_anchors(L, Z, P, items):
    """A table or coffee table anchors its own light; use the drawing's actual room and ceiling zones."""
    from shapely.geometry import Point, Polygon
    rooms = {r['name']: Polygon(r['poly']) for r in P['rooms']}
    notes = []
    for f in items:
        ty, rm = f['type'], f['room']
        if ty not in ('dining table', 'dining set', 'coffee table') or rm not in rooms:
            continue
        if named(rm, 'gusset'):
            continue
        x, y = f['centre']
        if not rooms[rm].buffer(-150).covers(Point(x, y)):
            notes.append(f'{rm} {f["id"]}：家具中心太靠牆，主燈待核')
            continue
        obstructed = any(z['room'] == rm and z['kind'] in ('cabinet', 'slot', 'strip', 'pattern')
                         and z['box'][0] <= x <= z['box'][2] and z['box'][1] <= y <= z['box'][3] for z in Z)
        if obstructed:
            notes.append(f'{rm} {f["id"]}：家具中心與天花構造衝突，主燈待核')
            continue
        kind = 'pendant' if ty.startswith('dining') else 'main'
        if any(l['room'] == rm and l['kind'] == kind and l.get('anchor') for l in L):
            notes.append(f'{rm} {f["id"]}：同區有多個同用途家具，燈位待核')
            continue
        # Keep other functional points, especially the separate living-room main
        # in an open living/dining room. Replace the nearest baseline main only.
        mains = [l for l in L if l['room'] == rm and l['kind'] == 'main' and not l.get('anchor')]
        if mains and (kind == 'main' or not named(rm, 'living', 'living-dining')):
            L.remove(min(mains, key=lambda l: math.dist((x, y), (l['x'], l['y']))))
        L.append(dict(kind=kind, x=x, y=y, r=200, room=rm, why='按家具中心', anchor=f['id']))
    return notes


def kept_points(keep):
    """Use extents rather than a block origin; keep one point per connected symbol."""
    from model import _pieces
    import furn
    by = collections.defaultdict(list)
    for room, e in keep:
        if e.segs or e.arcs or e.circles:
            by[room].append(e)
    for room, ents in by.items():
        for piece in _pieces(ents):
            points = [p for e in piece for p in (furn._samples(e) or e.pts)]
            if points:
                xs, ys = zip(*points)
                yield room, ((min(xs)+max(xs))/2, (min(ys)+max(ys))/2)


def design(dxf, win, *, ceil_layer='吊顶', elev_layer='标高及字', dev_layer='块层',
           furn_layers=('家具等設備', '新内线'), review=None, furn_win=None):
    import cad, plan, model, layout_data
    E = cad.load(dxf)
    P = plan.read_sheet(E, win)
    R = G.read(E, win, ceil_layer, elev_layer, set(furn_layers))
    _, _, Z = G.zones(P, R)
    for z in Z:
        if z['kind'] == 'zone' and G._cabinet(z, R['furn']): z['kind'] = 'cabinet'
    L, rows = place(Z, P)
    Ew = [e for e in E if e.pts and cad.inwin(e, win)]
    keep, mods = devices(Z, Ew, dev_layer, win)
    L += mods
    notes = []
    if review and 'items' in review:
        layout_data.require_window(review, furn_win)
        items = layout_data.model_items(review, win[0]-furn_win[0], win[1]-furn_win[1])
        M = {'furniture': items}
        notes = furniture_anchors(L, Z, P, items)
    else:
        M = model.build(E, win)
    bad = check(L, P, M)
    badid = {id(l) for l, _ in bad}
    L = [l for l in L if id(l) not in badid]
    drawn = {(l['x'], l['y']) for l in L if l['kind'] == 'down'}
    rows = [dict(r, pts=[p for p in r['pts'] if p in drawn]) for r in rows]
    return E, Ew, P, M, Z, L, keep, rows, bad, notes


def main():
    a = argparse.ArgumentParser(); a.add_argument('dxf'); a.add_argument('--win', nargs=4, type=float, required=True)
    a.add_argument('--dx', type=float, default=36500, help='light sheet = ceiling sheet + dx'); a.add_argument('--ref-dx', type=float, help='compare with the lights already at this offset')
    a.add_argument('--ceil-layer', default='吊顶'); a.add_argument('--elev-layer', default='标高及字'); a.add_argument('--dev-layer', default='块层')
    a.add_argument('--furn-layers', nargs='*', default=['家具等設備', '新内线'])
    a.add_argument('--out', default='out/lights_preview.dxf'); a.add_argument('--job'); a.add_argument('--note-xy', nargs=2, type=float); a.add_argument('--png'); a.add_argument('--png-win', nargs=4, type=float)
    a.add_argument('--layout-data'); a.add_argument('--furn-win', nargs=4, type=float)
    a.add_argument('--light-data', help='輸出實際燈位與組號供開關圖讀取')
    r = a.parse_args()
    import layout_data
    win = tuple(r.win)
    if r.layout_data and not r.furn_win:
        a.error('--layout-data 要配 --furn-win')
    review = layout_data.load(r.layout_data, r.dxf) if r.layout_data else None
    E, Ew, P, M, Z, L, keep, rows, bad, pending = design(
        r.dxf, win, ceil_layer=r.ceil_layer, elev_layer=r.elev_layer,
        dev_layer=r.dev_layer, furn_layers=r.furn_layers, review=review, furn_win=r.furn_win)
    records = []
    if r.light_data:
        records = light_data.groups(L, kept_points(keep), ())
        if any(g['kind'] == 'existing' for g in records):
            pending.append('沿用天花設備符號；其功能與是否需獨立控制待核')
        if any(z['kind'] == 'slot' for z in Z):
            pending.append('吊頂有槽；槽內是否有燈帶及控制方式待核，不當作已畫燈具')
    dims, notes = chains([rw for rw in rows if rw['pts']], P)
    dly, sty = G.dim_style(r.dxf, (win[0] + r.dx, win[1], win[2] + r.dx, win[3]), 'A-DIMENSION')
    nl = note_text(notes, L)
    write(r.out, r.job, L, keep, dims, r.dx, r.dev_layer, dly, sty, nl, r.note_xy, records)
    if r.light_data:
        light_data.save(r.light_data, r.dxf, win, records)
    for n in pending: print('  note:', n)
    k = collections.Counter(l['kind'] for l in L)
    print(f"rooms {len(P['rooms'])}; lights: main {k['main']}, down {k['down']}, modules {k['module']}, kept devices {len(keep)} ({', '.join(sorted({x for x, _ in keep}))}); "
          f"strip sides skipped by slot rule; dims {len(dims)} ({dly}/{sty}) -> {r.out}" + (f', lisp/jobs/{r.job}.lsp' if r.job else ''))
    for l, why in bad: print(f"  x dropped {l['kind']} {l['room']} ({round(l['x'])},{round(l['y'])}): {why}")
    if r.ref_dx is not None:
        ref = ref_lights(E, win, r.ref_dx, r.dev_layer)
        cnt, near, far, miss, extra = compare(L, ref, P)
        print('count per room (mine/ref):', ', '.join(f'{k} {v[0]}/{v[1]}' for k, v in sorted(cnt.items())))
        print(f'matched <=100: {len(near)}, 100-400: {len(far)}, ref missing: {len(miss)}, mine extra: {len(extra)}')
        for l, o, d in far: print(f"  ~ {l['room']} {l['kind']} {round(d)} off: mine ({round(l['x'])},{round(l['y'])}) ref ({round(o['x'])},{round(o['y'])}) [{l['why']}]")
        for o in miss: print(f"  - ref {o['room']} {o['kind']} ({round(o['x'])},{round(o['y'])})")
        for l in extra: print(f"  + mine {l['room']} {l['kind']} ({round(l['x'])},{round(l['y'])}) [{l['why']}]")
        rb = check([dict(o, kind=o['kind']) for o in ref], P, M)
        for o, why in rb: print(f"  ! ref light {o['room']} ({round(o['x'])},{round(o['y'])}): {why}")
    if r.png: png(r.png, Ew, r.png_win or win, L, ref if r.ref_dx is not None else [], dims); print('->', r.png)


if __name__ == '__main__':
    main()
