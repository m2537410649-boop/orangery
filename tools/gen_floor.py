"""Floor finishes (地面铺装) without AutoCAD: a sheet with clean walls + room names -> plan.py rooms (wall inner
faces, doorway centre lines, open-plan splits) + model.py doors (from the furniture sheet, which has the swings)
-> tile / plank joints clipped to each room, one start point for the open public area, threshold stones at the
wet-room doors, levels, Chinese material text; DXF preview (walls + floor) + LISP job (floor only). Method: 知识/卡/地面铺装.md.

    .venv/bin/python tools/gen_floor.py out/x.dxf --win X0 Y0 X1 Y1 --door-dx DX DY [--ref-dx DX] [--door 主卫]
                               --out out/x_floor.dxf [--job dxm_x_floor --dx DX] [--note-xy X Y] [--png out/x.png]

--win       a sheet with clean walls and room names (plan.read_sheet).  --door-dx  furniture sheet = win + (DX, DY): doors.
--ref-dx    an existing floor sheet = win + DX: its texts give the materials / sizes, and the result is checked against it.
--door      room pairs (衣帽间/主卫) whose doorway counts as a confirmed door although no swing is drawn (the user said / drew it).
--dx        where the job draws, relative to --win.
"""
import argparse, json, math, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cad, home_rules, marks, model, plan, rules
from gen_area import DxfOut, Tee
from job import Job

LY, LT, LH = '地面铺贴', '文字标注层', '标高及字'
LAYERS = {LY: 8, LT: 2, LH: 3}                     # this set's layers (記錄): 地面铺贴 8, 标高及字 3
DROP = rules.FLOOR_DROP                                           # 經驗參數表: 濕區比公區低 20 (我判斷)
DEF = {'public': (1500, 750, '地砖通铺'), 'warm': (0, 200, '实木复合地板'), 'kitchen': (600, 600, '防滑地砖'), 'wet': (600, 300, '防滑地砖')}
NOTES = ['地面说明：', '1. 公区地砖通铺，从起铺点向四周排砖，切砖放在墙边和柜下。', '2. 厨卫、阳台防滑地砖，向地漏找坡1%。',
         f'3. 卫生间、阳台比公区低{DROP}。', '4. 湿区门口门槛石收口。', '5. 以现场复核为准。']


def kind(n):
    use = home_rules.room_kind(n)
    return next((k for k in ('public', 'kitchen', 'wet') if home_rules.named(n, k)), 'warm' if use != 'other' else None)


def clip(poly, horiz, c):
    """the pieces of the line y=c (horiz) / x=c inside a room, whatever its shape (rounded balconies, cut corners)"""
    from shapely.geometry import LineString, Polygon
    xs = [p[0] for p in poly]; ys = [p[1] for p in poly]
    line = LineString([(min(xs) - 1, c), (max(xs) + 1, c)] if horiz else [(c, min(ys) - 1), (c, max(ys) + 1)])
    cut = Polygon(poly).buffer(0).intersection(line); k = 0 if horiz else 1
    spans = [sorted((g.coords[0][k], g.coords[-1][k])) for g in getattr(cut, 'geoms', [cut]) if g.geom_type == 'LineString' and not g.is_empty]
    return sorted((lo, hi) for lo, hi in spans if hi - lo > 20)


def joints(poly, sx, sy, ox, oy):
    xs = [p[0] for p in poly]; ys = [p[1] for p in poly]; out = []
    for step, o, lo, hi, horiz in ((sx, ox, min(xs), max(xs), False), (sy, oy, min(ys), max(ys), True)):
        if not step: continue
        c = o + math.ceil((lo - o) / step) * step
        while c < hi - 5:
            if c > lo + 5:
                for a, b in clip(poly, horiz, c): out.append(((a, c), (b, c)) if horiz else ((c, a), (c, b)))
            c += step
    return out


def room_at(P, x, y):
    return next((r for r in P['rooms'] if plan._inside((x, y), [tuple(v) for v in r['poly']])), None)


def sides(P, o):
    (ax, ay), (bx, by) = o['a'], o['b']; mx, my = (ax + bx) / 2, (ay + by) / 2
    nx, ny = (0, 1) if abs(ay - by) < 1 else (1, 0)
    return [room_at(P, mx + s * nx * 250, my + s * ny * 250) for s in (1, -1)]


def threshold(P, o):
    """rectangle across the wall: the jamb segments at the opening's ends give the wall faces"""
    (ax, ay), (bx, by) = o['a'], o['b']; horiz = abs(ay - by) < 1     # opening along x: wall runs along x
    c = ay if horiz else ax; lo, hi = sorted((ax, bx) if horiz else (ay, by)); span = []
    for (x0, y0), (x1, y1) in P['walls']:
        if horiz and abs(x0 - x1) < 1 and (abs(x0 - lo) < 40 or abs(x0 - hi) < 40) and min(y0, y1) - 40 <= c <= max(y0, y1) + 40 and abs(y0 - y1) < 400:
            span += [y0, y1]
        if not horiz and abs(y0 - y1) < 1 and (abs(y0 - lo) < 40 or abs(y0 - hi) < 40) and min(x0, x1) - 40 <= c <= max(x0, x1) + 40 and abs(x0 - x1) < 400:
            span += [x0, x1]
    t0, t1 = (min(span), max(span)) if span and max(span) - min(span) > 60 else (c - 120, c + 120)
    return (lo, t0, hi, t1) if horiz else (t0, lo, t1, hi)


def material(P, ref):
    """room name -> (long, short, word, source) from the existing sheet's texts inside each room"""
    out = {}
    for s, x, y in ref:
        m = re.match(r'\s*(?:(\d+)\s*[x*×X]\s*(\d+))?\s*(\S.*)', s)
        r = room_at(P, x, y)
        if not r or not m or not re.search('砖|地板|石|木|水泥|自流平|地坪', m.group(3)): continue
        a, b = (sorted((int(m.group(1)), int(m.group(2))), reverse=True) if m.group(1) else (0, 0))
        out[r['name']] = (a, b, m.group(3).replace(' ', ''), '原图')
    return out


def picked(rows):
    """The floors chosen in the workbench ({room: {'mat': tile | wood | none, 'size': '800×800'}}) as this module's materials"""
    out = {}
    for name, row in (rows or {}).items():
        size = re.fullmatch(r'(\d{2,4})×(\d{2,4})', str(row.get('size') or ''))
        if row.get('mat') == 'wood': out[name] = (0, 200, '木地板', '工作台所选')
        elif row.get('mat') == 'none': out[name] = (0, 0, '地面另做', '工作台所选')
        elif size:
            a, b = sorted((int(size[1]), int(size[2])), reverse=True)
            out[name] = (a, b, '防滑地砖' if home_rules.named(name, 'wet') else '地砖', '工作台所选')
    return out


def build(P, doors, ref_txt, out, job=None, dx=0, dy=0, walls=(), note_xy=None, confirm=(), slides=(), chosen=None):
    d = DxfOut(); outs = [d]
    for ly, c in LAYERS.items(): d.layer(ly, c)
    d.layer('0', 7)
    for a, b in walls: d.ms.add_line((a[0] + dx, a[1] + dy), (b[0] + dx, b[1] + dy), dxfattribs={'layer': '0'})      # preview only: walls are already on the sheet
    if job:
        j = Job(job); [j.layer(ly, c) for ly, c in LAYERS.items()]; outs.append(j)
    t = Tee(*outs)
    L = lambda a, b: t.ln(LY, a[0] + dx, a[1] + dy, b[0] + dx, b[1] + dy)
    own = picked(chosen)
    mats = {**material(P, ref_txt), **own}; rep = dict(rooms=[], thresholds=[], unsure=[], segs=[])
    pub = [r for r in P['rooms'] if kind(r['name']) == 'public']
    liv = next((r for r in pub if re.search(r'客餐?[厅廳]',r['name'])), pub[0] if pub else None)
    origin = None
    if liv:
        xs, ys = zip(*liv['poly'])
        origin = (round((min(xs) + max(xs)) / 2), round((min(ys) + max(ys)) / 2))
    else:
        rep['unsure'].append('公區用途未確認，通鋪起點及公區標高待核。')
    pub_m = next((mats[r['name']] for r in pub if r['name'] in mats), None) if not own else None
    for r in P['rooms']:
        k = kind(r['name']); poly = [tuple(v) for v in r['poly']]
        if not k: rep['unsure'].append(f"{r['name']}: 用途不明，没画"); continue
        m = mats.get(r['name'])
        if not m:
            same = next((mats[q['name']] for q in P['rooms'] if kind(q['name']) == k and q['name'] in mats), None)
            m = (*(same or DEF[k])[:3], '同类房间' if same else '待定（我判断的）')
        a, b, word, src = m
        xs = [p[0] for p in poly]; ys = [p[1] for p in poly]; wdt, hgt = max(xs) - min(xs), max(ys) - min(ys)
        if r['name'] in own:
            planks = word == '木地板'
            sx, sy = ((0, b) if wdt >= hgt else (b, 0)) if planks else (a, b)
            o = origin if k == 'public' and not planks else (min(xs), min(ys))
        elif k == 'public': sx, sy, o = (pub_m or m)[0], (pub_m or m)[1], origin
        elif k == 'warm': (sx, sy), o = ((0, b or 200) if wdt >= hgt else (b or 200, 0)), (min(xs), min(ys))   # planks along the long side
        else: sx, sy, o = a, b, (min(xs), min(ys))                         # small wet rooms: whole tile at a corner (我判断的)
        segs = joints(poly, sx, sy, *o); [L(*s) for s in segs]; rep['segs'] += segs
        s = f"{a}*{b}{word}" if a else word
        nx, ny = r['seed']; lab = (nx, ny - 330)
        t.tx(LT, s.replace('*', '×'), lab[0] + dx, lab[1] + dy, 150); marks.tag(d.last, 'finish', (nx + dx, ny + dy), room=r['name'])
        if src == '待定（我判断的）': s += '（待定）'                       # on the list to confirm, not on the sheet
        rep['rooms'].append((r['name'], s, src, len(segs)))
        if k == 'wet': elev(t, f'-0.{DROP:03d}', nx + dx, ny - 650 + dy); marks.tag(d.last, 'level', (nx + dx, ny + dy), room=r['name'])
    if origin:
        ox, oy = origin
        elev(t, '%%p0.000', ox + dx, oy + 350 + dy)
        t.ln(LY, ox - 300 + dx, oy + dy, ox + 300 + dx, oy + dy); t.ln(LY, ox + dx, oy - 300 + dy, ox + dx, oy + 300 + dy); t.ci(LY, ox + dx, oy + dy, 120)
        t.tx(LT, '起铺点', ox + 450 + dx, oy + 200 + dy, 120)
    for o in P['openings']:
        A, B = sides(P, o); nm = [x['name'] if x else None for x in (A, B)]
        wet = [n for n in nm if n and home_rules.named(n, 'wet')]
        if not wet and any(n and re.search(r'[门門][厅廳]|入[户戶]|玄[关關]', n) for n in nm) and None in nm and o['width'] <= 1300:
            wet = [n for n in nm if n]                                         # entrance door: threshold too (我判断的)
        if not wet or (A and B and A['name'] == B['name']) or (nm[0] and nm[1] and all(home_rules.named(n, 'wet') for n in nm)): continue
        mid = ((o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2)
        arc = any(abs((dr['a'][0] + dr['b'][0]) / 2 - mid[0]) + abs((dr['a'][1] + dr['b'][1]) / 2 - mid[1]) < 150 and dr.get('leaf') != 'no arc' for dr in doors)
        other = next((n for n in nm if n not in wet), None)
        wide = o['width'] > 1100 and other and kind(other) == 'public'        # doorless passage into the public area
        slide = any(abs(x - mid[0]) + abs(y - mid[1]) < 900 for x, y in slides)        # a sliding door written beside the opening
        ok = arc or wide or slide or any(set(c.split('/')) <= set(nm) for c in confirm)          # --door 衣帽间/主卫
        why = '门弧' if arc else '宽开口' if wide else '推拉门' if slide else '使用者确认' if ok else ''
        if not ok and None in nm:                # a gap with no room on one side (shaft, outside, wall end): not a door
            rep['no_room'] = rep.get('no_room', 0) + 1; continue
        if not ok:
            rep['unsure'].append(f"{'/'.join(str(n) for n in nm)} 开口 {o['width']} 在 ({mid[0]:.0f}, {mid[1]:.0f}): 没有门弧，门槛石没画"); continue
        x0, y0, x1, y1 = threshold(P, o)
        if any(b == (x0, y0, x1, y1) for _, _, b in rep['thresholds']): continue
        t.pl(LY, [(x0 + dx, y0 + dy), (x1 + dx, y0 + dy), (x1 + dx, y1 + dy), (x0 + dx, y1 + dy)], True)
        rep['thresholds'].append(('/'.join(str(n) for n in nm), why, (x0, y0, x1, y1)))
    if note_xy:
        for i, s in enumerate(NOTES): t.txl(LT, s, note_xy[0] + dx, note_xy[1] + dy - 330 * i, 180 if i == 0 else 150)
    rep['start'] = origin
    d.doc.saveas(out)
    if job: j.save(f'"rooms={len(rep["rooms"])} thresholds={len(rep["thresholds"])} joints={len(rep["segs"])}"')
    return rep


def elev(t, s, x, y):
    t.pl(LH, [(x - 250, y - 75), (x - 400, y + 75), (x - 100, y + 75)], True); t.ln(LH, x - 400, y + 75, x + 450, y + 75)
    t.txl(LH, s, x - 380, y + 110, 120)


def check(P, rep, ref):
    """grid inside the rooms; compare zones / materials / start / joints / thresholds with the existing floor sheet"""
    bad = [f'joint {s} leaves its room' for s in rep['segs']
           if not room_at(P, (s[0][0] + s[1][0]) / 2, (s[0][1] + s[1][1]) / 2)]
    out = dict(outside=len(bad))
    if not ref: return out, bad
    mats = material(P, ref['texts']); mine = {n: s for n, s, _, _ in rep['rooms']}
    out['materials'] = {n: (mine.get(n), f"{a}*{b}{w}" if a else w) for n, (a, b, w, _) in mats.items()}
    out['material_diff'] = [n for n, (x, y) in out['materials'].items() if x != y]
    out['start_ref'] = ref['start']; out['start_mine'] = rep['start']
    key = lambda s: ('v', round(s[0][0] / 20)) if abs(s[0][0] - s[1][0]) < 1 else ('h', round(s[0][1] / 20))   # same line within ~20
    rk = {key(s) for s in ref['segs']}; mk = {key(s) for s in rep['segs']}
    out['joint_lines'] = dict(mine=len(mk), ref=len(rk), same=len(mk & rk))
    per = {}
    for nm, segs in (('mine', rep['segs']), ('ref', ref['segs'])):
        for sg in segs:
            r = room_at(P, (sg[0][0] + sg[1][0]) / 2, (sg[0][1] + sg[1][1]) / 2); per.setdefault(r['name'] if r else '-', {}).setdefault(nm, set()).add(key(sg))
    out['joint_diff'] = {n: (len(v.get('mine', ())), len(v.get('ref', ())), len(v.get('mine', set()) & v.get('ref', set()))) for n, v in per.items()
                         if v.get('mine') != v.get('ref')}
    rc = [((x0 + x1) / 2, (y0 + y1) / 2) for x0, y0, x1, y1 in ref['rects']]
    out['thresholds'] = [(n, any(abs((b[0] + b[2]) / 2 - c[0]) + abs((b[1] + b[3]) / 2 - c[1]) < 400 for c in rc)) for n, _, b in rep['thresholds']]
    out['ref_only_thresholds'] = [tuple(round(v) for v in c) for c in rc
                                  if not any(abs((b[0] + b[2]) / 2 - c[0]) + abs((b[1] + b[3]) / 2 - c[1]) < 400 for _, _, b in rep['thresholds'])]
    return out, bad


def read_ref(E, win, rdx):
    w = (win[0] + rdx, win[1], win[2] + rdx, win[3]); R = [e for e in E if cad.inwin(e, w)]
    texts = [(e.text, e.pts[0][0] - rdx, e.pts[0][1]) for e in R if e.text]
    segs = [((a[0] - rdx, a[1]), (b[0] - rdx, b[1])) for e in R if e.layer == LY and e.typ == 'LINE' for a, b in e.segs]
    rects = []
    for e in R:
        if e.layer == LY and e.typ == 'LWPOLYLINE':
            xs = [p[0] - rdx for p in e.pts]; ys = [p[1] for p in e.pts]; rects.append((min(xs), min(ys), max(xs), max(ys)))
    cir = [e for e in R if e.layer == LY and e.typ == 'CIRCLE']
    start = (round(cir[0].pts[0][0] - rdx), round(cir[0].pts[0][1])) if cir else None
    return dict(texts=texts, segs=segs, rects=rects, start=start)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dxf'); ap.add_argument('--win', type=float, nargs=4, required=True)
    ap.add_argument('--door-dx', type=float, nargs=2, required=True); ap.add_argument('--ref-dx', type=float)
    ap.add_argument('--door', nargs='*', default=[]); ap.add_argument('--out', required=True); ap.add_argument('--job')
    ap.add_argument('--dx', type=float, default=0); ap.add_argument('--note-xy', type=float, nargs=2); ap.add_argument('--png')
    ap.add_argument('--finish', help='工作台选定的地面材料（JSON）')
    a = ap.parse_args(); win = tuple(a.win)
    E = cad.load(a.dxf); P = plan.exact_rooms(plan.read_sheet(E, win), E, win)
    ddx, ddy = a.door_dx
    M = model.build(E, (win[0] + ddx, win[1] + ddy, win[2] + ddx, win[3] + ddy))
    doors = [dict(d, a=[d['a'][0] - ddx, d['a'][1] - ddy], b=[d['b'][0] - ddx, d['b'][1] - ddy]) for d in M['doors']]
    ref = read_ref(E, win, a.ref_dx) if a.ref_dx is not None else None
    walls = [s for e in E if cad.inwin(e, win) and e.layer in P['wall_layers'] for s in e.segs]
    slides = [(e.pts[0][0] - ddx, e.pts[0][1] - ddy) for e in E if e.text and re.search('推拉|移门|趟门', e.text) and e.pts
              and win[0] + ddx <= e.pts[0][0] <= win[2] + ddx and win[1] + ddy <= e.pts[0][1] <= win[3] + ddy]
    rep = build(P, doors, ref['texts'] if ref else [], a.out, a.job, a.dx, 0, walls, a.note_xy, a.door, slides,
                chosen=json.load(open(a.finish, encoding='utf-8')) if a.finish else None)
    print(f"rooms {len(rep['rooms'])}  joints {len(rep['segs'])}  thresholds {len(rep['thresholds'])}  start {rep['start']}  -> {a.out}")
    for r in rep['rooms']: print('  ', *r)
    for t in rep['thresholds']: print('  门槛石', t[0], t[1], [round(v) for v in t[2]])
    for s in rep['unsure']: print('  待核对', s)
    if rep.get('no_room'): print(f"  另有 {rep['no_room']} 个没有门弧的开口一侧不是房间（管井、外墙缺口），不当门处理")
    res, bad = check(P, rep, ref); print('CHECK', res); [print('  BAD', b) for b in bad[:10]]
    if a.png: os.system(f'{sys.executable} {os.path.dirname(os.path.abspath(__file__))}/cad.py render {a.out} --win {win[0] + a.dx} {win[1]} {win[2] + a.dx} {win[3]} --px 900 -o {a.png} >/dev/null')


if __name__ == '__main__':
    main()
