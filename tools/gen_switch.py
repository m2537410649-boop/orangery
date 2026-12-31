"""Switch layout (燈具開關控制) without AutoCAD: plan sheet window of a DXF -> lights from gen_lights (same rules),
grouped into circuits (room x kind), panels by the doors, orthogonal wires with hop arcs; DXF preview + LISP
job drawn at --dx from the plan sheet (onto the switch sheet). Method: 知识/卡/开关.md「生成器」.

    .venv/bin/python tools/gen_switch.py out/x.dxf --win X0 Y0 X1 Y1 [--dx 73000] [--ref-dx 73000] --out out/x_s.dxf --job dxm_x_s [--png out/x_s.png]

Rules (mine unless the card says otherwise):
1. circuit = (room, light kind): main / down / module, + a strip circuit for a room with light slots. One gang each.
2. a door's room = probed 300/600/900 either side. Each room with a door gets a panel at its door (the door to a
   circulation room / outside first); rooms without a door hang on the entrance panel (门厅 / outside door).
3. no swing arc -> lock end = the end with more wall beyond it (>=100, not behind a to-ceiling cabinet); point
   175 from the frame on the room side; else the other end; else outside the door (on the other room's wall).
4. bedrooms (卧/臥): a two-way bedside switch for the main light (bed side wall nearest the room centre line).
   corridors (过道/走廊) longer than 4000: a two-way switch at the far end. wet rooms (卫/衛/浴): a heater panel.
5. wires: gang k leaves the panel at k*100 along the wall, stub 250+k*100; overlapping legs are re-routed the
   other way round, then nudged 100; hops where a vertical crosses a horizontal of another wire.
"""
import argparse, collections, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import geom
from gen_furn_dims import Out, _inpoly
import gen_lights as GL
import gen_socket as GS
import light_data, marks
from home_rules import named

FURN_LY = ['家具等設備', '新内线']     # furniture layers; --furn-layers overrides (was hard-coded to 大项目)
LY_S, LY_W = '开关', '开关连线层'


def lights(dxf, win):
    E, Ew, P, M, Z, L, _, _, _, _ = GL.design(dxf, win, furn_layers=FURN_LY)
    return E, Ew, P, M, L, {z['room'] for z in Z if z['kind'] == 'slot'}


def circuits(L, slots):
    C = collections.OrderedDict()
    for l in L: C.setdefault((l['room'], l['kind']), []).append((l['x'], l['y']))
    for rm in slots:
        if any(k[0] == rm for k in C): C[(rm, 'strip')] = []          # strip: wire to the room's first light spot
    return C


def room_at(p, rooms):
    return next((r['name'] for r in rooms if _inpoly(p, r['poly'])), None)


def door_rooms(d, rooms):
    a, b = d['a'], d['b']; m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2); w = d['width'] or 1
    u = ((b[0] - a[0]) / w, (b[1] - a[1]) / w); n = (-u[1], u[0]); out = []
    for s in (1, -1):
        out.append(next((room_at((m[0] + n[0] * s * k, m[1] + n[1] * s * k), rooms) for k in (300, 600, 900)
                         if room_at((m[0] + n[0] * s * k, m[1] + n[1] * s * k), rooms)), None))
    return out, u, n


def ang(v): return {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}.get((round(v[0]), round(v[1])))


def blocked(p, cabs):
    return any(b[0] - 150 < p[0] < b[2] + 150 and b[1] - 150 < p[1] < b[3] + 150 for b in cabs)


def spot(W, cabs, end, away, nrm, off=175):
    """panel on the wall face beside a door end: `away` = along the wall away from the opening, nrm = into the room"""
    na = ang(nrm)
    if na is None: return None
    pts = []
    for t in (off, off + 100, 100):                       # >=100 of real wall beyond the frame
        q = (end[0] + away[0] * t + nrm[0] * 300, end[1] + away[1] * t + nrm[1] * 300)
        pts.append(geom.snap(W, q[0], q[1], na, reach=500))
    k = 1 if nrm[0] == 0 else 0                          # the same wall face under all three (2026-10-19: compared whole points, never true)
    if None not in pts and max(abs(q[k] - pts[0][k]) for q in pts) <= 5 and not blocked(pts[0], cabs): return pts[0], nrm
    # door next to a cross wall: the panel goes on that wall's face, `off` into the room from the frame line
    back = ang((-away[0], -away[1]))
    hits = []
    for t in (off, off + 100):
        x, y = end[0] + nrm[0] * t - away[0] * 50, end[1] + nrm[1] * t - away[1] * 50
        h = geom.snap(W, x, y, back, reach=400); hits.append(h)
    if None in hits or abs(hits[0][0] - hits[1][0]) + abs(hits[0][1] - hits[1][1]) > 110 or blocked(hits[0], cabs): return None
    if math.dist(hits[0], end) > 450: return None
    return hits[0], (-away[0], -away[1])


def panel_at_door(W, cabs, d, room, rooms):
    rs, u, n = door_rooms(d, rooms)
    a, b = d['a'], d['b']; tries = []
    for side, rm in ((1, rs[0]), (-1, rs[1])):
        nr = (n[0] * side, n[1] * side)
        for end, oth in ((a, b), (b, a)):
            away = ((end[0] - oth[0]) / d['width'], (end[1] - oth[1]) / d['width'])
            tries.append((rm != room, end, away, nr, rm))
    tries.sort(key=lambda t: t[0])                         # room side first, outside last
    for outside, end, away, nr, rm in tries:
        sp = spot(W, cabs, end, away, nr)
        if sp: p, nn = sp; return dict(p=p, n=nn, along=nr if nn != nr else away, room=room, outside=outside, why='no arc: lock side by wall length (我判斷的)' if d.get('leaf') == 'no arc' else 'lock side')
    return None


def bedside(W, bed):
    """spots on the bed-head wall face 60 beyond each side of the bed: [(point, normal into the room)]"""
    b = GS.bbox(bed); bk = GS.back(W, b, direction=GS.back_direction(bed))
    if not bk: return []
    _, nrm, wc = bk; h = nrm[0] == 0; out = []
    for t in ((b[0] if h else b[1]) - 60, (b[2] if h else b[3]) + 60):
        q = GS.on_wall(W, nrm, wc, t)
        if q: out.append((q, nrm))
    return out


LIVING = ('living', 'living-dining')      # 客廳主燈雙控（入戶 + 臥室那頭）


def plan_panels(P, M, C, W):
    rooms = P['rooms']
    cabs = []
    for f in M['furniture']:
        if f.get('cabinet') == 'full' or f.get('type') in ('fridge', '冰箱'):
            xs = [q[0] for q in f['box']]; ys = [q[1] for q in f['box']]; cabs.append((min(xs), min(ys), max(xs), max(ys)))
    lit = {k[0] for k in C} | {r['name'] for r in rooms if named(r['name'], 'bathroom')}
    doors = []
    for d in M['doors']:
        rs, _, _ = door_rooms(d, rooms); doors.append((d, rs))
    entry = next(((d, rs) for d, rs in doors if None in rs and any(r and named(r, 'entry') for r in rs)), None)
    panels, home, notes = [], {}, []
    for rm in sorted(lit, key=lambda r: (r != (entry and next(x for x in entry[1] if x)), r)):   # by name too: set order follows PYTHONHASHSEED
        mine = [(d, rs) for d, rs in doors if rm in rs]
        mine.sort(key=lambda t: (0 if any(o is None or named(o, 'public') for o in t[1] if o != rm) else 1, -t[0]['width']))
        pn = None
        for d, rs in mine:
            pn = panel_at_door(W, cabs, d, rm, rooms)
            if pn: break
        if not pn:                                 # no door that takes a panel: a wide opening (sliding door, passage) into the room
            for o in sorted(P['openings'], key=lambda o: o['width']):
                if o['width'] > 2400 or rm not in door_rooms(o, rooms)[0]: continue
                pn = panel_at_door(W, cabs, dict(o, leaf='no arc'), rm, rooms)
                if pn: pn['why'] = '寬開口邊（推拉門/通道），鎖側按牆長（我判斷的）'; break
        same = next((q for q in panels if pn and math.dist(q['p'], pn['p']) < 5), None)
        if same: home[rm] = same; notes.append(f'{rm}: 和{same["room"]}共用門邊面板（我判斷的）')
        if same:                                   # one panel serves both rooms (never two panels on one spot)
            if not pn['outside']: same['room'] = rm
        elif pn: panels.append(pn); home[rm] = pn
        elif mine: notes.append(f'{rm}: 門邊沒有可放的牆，掛到入戶面板（我判斷的）')
    ent = home.get(entry and next(x for x in entry[1] if x)) or (panels[0] if panels else None)
    for rm in lit:
        if rm not in home: home[rm] = ent; notes.append(f'{rm}: 無門，由入戶面板控（我判斷的）') if not any(rm in rs for _, rs in doors) else None
    for pn in panels: pn['gangs'] = [k for k in C if home.get(k[0]) is pn]
    # bedside two-way, wet-room heater, long corridor
    extra = []
    # 客廳主燈雙控（使用者 2026-10-20）：回家進門就開（入戶面板），睡前在臥室那頭關
    for lv in [r['name'] for r in rooms if named(r['name'], *LIVING)]:
        key = (lv, 'main'); h = home.get(lv)
        if key not in C or not ent: continue
        if h is not ent and h is not None and math.dist(h['p'], ent['p']) >= 3000:
            # the panel already there stays one panel (no second panel on the same spot); its 客廳主燈 gang becomes the two-way end
            h['two_way_end'] = h.get('two_way_end', []) + [key]; h['why'] += '；客廳主燈雙控（臥室那頭，睡前關燈）'
        else:                                      # the living room has only the entry panel: the doorway nearest a bedroom door
            beds = [d for d, rs in doors if any(o and named(o, 'sleeping') for o in rs)]
            best = None
            for o in [d for d, rs in doors if lv in rs] + [dict(o, leaf='no arc') for o in P['openings'] if lv in door_rooms(o, rooms)[0] and o['width'] <= 2400]:
                m = ((o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2)
                if math.dist(m, ent['p']) < 3000 or not beds: continue
                dd = min(math.dist(m, ((b['a'][0] + b['b'][0]) / 2, (b['a'][1] + b['b'][1]) / 2)) for b in beds)
                if best is None or dd < best[0]: best = (dd, o)
            pn2 = panel_at_door(W, cabs, best[1], lv, rooms) if best else None
            if pn2: extra.append(dict(p=pn2['p'], n=pn2['n'], along=pn2['along'], room=lv, gangs=[key], two_way=True, why='客廳雙控：臥室那頭，睡前關燈（我判斷的位置）'))
            else: notes.append(f'{lv}: 臥室那頭找不到可放雙控的牆，客廳燈只在入戶控')
        if key not in ent['gangs']: ent['gangs'].append(key)
        home[lv] = ent
    for r in rooms:
        nm = r['name']; xs = [q[0] for q in r['poly']]; ys = [q[1] for q in r['poly']]; cx, cy = sum(xs) / len(xs), sum(ys) / len(ys)
        bed = next((f for f in M['furniture'] if f['type'] == 'bed' and f['room'] == nm), None)
        bs = [(q, n) for q, n in (bed.get('bedside') or bedside(W, bed)) if not blocked(q, cabs)] if bed else []
        if bs and (nm, 'main') in C:              # bedside two-way: on the bed-head wall just beside the bed
            q, nrm = bs[0]
            extra.append(dict(p=q, n=nrm, along=(1, 0) if nrm[0] == 0 else (0, 1), room=nm, gangs=[(nm, 'main')], two_way=True, why='床頭雙控（床邊，床頭牆）'))
        elif named(nm, 'sleeping') and (nm, 'main') in C:
            for nrm in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                q = geom.snap(W, cx - nrm[0] * 300, cy - nrm[1] * 300, ang(nrm), reach=6000)
                if q and not blocked(q, cabs) and _inpoly((q[0] + nrm[0] * 100, q[1] + nrm[1] * 100), r['poly']):
                    side = (-nrm[1], nrm[0]); q2 = geom.snap(W, q[0] + side[0] * 1000 + nrm[0] * 50, q[1] + side[1] * 1000 + nrm[1] * 50, ang(nrm))
                    if q2 and not blocked(q2, cabs): extra.append(dict(p=q2, n=nrm, along=side, room=nm, gangs=[(nm, 'main')], two_way=True, why='床頭雙控，床位按房間中線估（我判斷的）')); break
        if named(nm, 'bathroom') and home.get(nm):
            h = home[nm]; p = (h['p'][0] + h['along'][0] * 400, h['p'][1] + h['along'][1] * 400)
            extra.append(dict(p=p, n=h['n'], along=h['along'], room=nm, gangs=[], heater=True, why='暖風機面板'))
        if named(nm, 'hallway') and max(max(xs) - min(xs), max(ys) - min(ys)) > 4000 and home.get(nm):
            # 2026-10-19: the far end gets a two-way panel by the doorway farthest from the main one (我判断的)
            h = home[nm]; keys = [k for k in C if k[0] == nm]; far = None
            for d in [d for d, rs in doors if nm in rs] + [dict(o, leaf='no arc') for o in P['openings'] if nm in door_rooms(o, rooms)[0] and o['width'] <= 2400]:
                m = ((d['a'][0] + d['b'][0]) / 2, (d['a'][1] + d['b'][1]) / 2)
                if math.dist(m, h['p']) >= 3000 and (far is None or math.dist(m, h['p']) > far[0]): far = (math.dist(m, h['p']), d)
            pn2 = panel_at_door(W, cabs, far[1], nm, rooms) if far and keys else None
            if pn2 and math.dist(pn2['p'], h['p']) >= 3000:
                extra.append(dict(p=pn2['p'], n=pn2['n'], along=pn2['along'], room=nm, gangs=keys[:1], two_way=True, why='走廊另一端雙控（我判斷的）'))
            else: notes.append(f'{nm}: 長走廊，另一端找不到可放的牆，雙控沒加')
    for pn in panels:
        if pn.get('two_way_end'): pn['two_way'] = list(pn['two_way_end'])
        if any(e.get('two_way') and e['gangs'][0] in pn['gangs'] for e in extra): pn['two_way'] = [g for g in pn['gangs'] if (g[1] == 'main' and named(g[0], 'sleeping', *LIVING)) or any(e.get('two_way') and e['gangs'] == [g] and named(g[0], 'hallway') for e in extra)]
    return panels, extra, notes


GRID = None          # geom.WallGrid of this sheet: wires go round walls, through door openings (使用者 2026-10-20「電線不穿牆」)
THROUGH = []         # legs that found no way round (laid straight as before) -> reported


def _chain(start, normal, pts, stub, flip):
    n = geom.U[normal]; cur = (start[0] + n[0] * stub, start[1] + n[1] * stub)
    segs, left, hf = [(start, cur)], list(pts), (normal in (90, 270)) != flip
    while left:
        nxt = min(left, key=lambda p: abs(p[0] - cur[0]) + abs(p[1] - cur[1]))
        leg = GRID.route(cur, nxt) if GRID else None
        if leg is None:
            leg = geom.route(cur, nxt, hf)
            if GRID: THROUGH.append((cur, nxt))
        segs += leg; cur = nxt; left.remove(nxt)
    return segs


def wires(panels, extra, C):
    """one wire per (panel, gang); a wire that overlaps one already laid is re-laid with a longer stub / the
    other turn first until it is clear (返回 S = [(key, seg, panel id)])"""
    S = []; todo = [(pn, k, key) for pn in panels + [e for e in extra if e.get('two_way')] for k, key in enumerate(pn['gangs'])]
    todo.sort(key=lambda t: -len(C[t[2]]))               # many-light circuits first: they cannot dodge their own lights
    for pn, k, key in todo:
        pts = C[key] or next((v for kk, v in C.items() if kk[0] == key[0] and v), [])
        if key[1] == 'strip' and pts: pts = [(pts[0][0] + 230, pts[0][1] + 170)]   # a mark beside the room's first light
        if (pn.get('two_way') is True or key in pn.get('two_way_end', [])) and pts: pts = [min(pts, key=lambda q: math.dist(q, pn['p']))]   # a two-way end: to its nearest light only
        st = (pn['p'][0] + pn['along'][0] * k * 100, pn['p'][1] + pn['along'][1] * k * 100)
        for extra_stub in range(0, 1100, 100):
            for flip in (False, True):
                W = [[key, sg, id(pn)] for sg in _chain(st, ang(pn['n']), pts, 250 + k * 100 + extra_stub, flip)]
                if not any(_ov(w[1], o[1]) for w in W for o in S): break
            else: continue
            break
        S += W
    return S


def _ov(s, t):
    (a, b), (c, d) = s, t
    if abs(a[1] - b[1]) < 1 and abs(c[1] - d[1]) < 1 and abs(a[1] - c[1]) < 1:
        return min(max(a[0], b[0]), max(c[0], d[0])) - max(min(a[0], b[0]), min(c[0], d[0])) > 1
    if abs(a[0] - b[0]) < 1 and abs(c[0] - d[0]) < 1 and abs(a[0] - c[0]) < 1:
        return min(max(a[1], b[1]), max(c[1], d[1])) - max(min(a[1], b[1]), min(c[1], d[1])) > 1
    return False


def overlaps(S):
    return [(i, j) for i in range(len(S)) for j in range(i + 1, len(S)) if (S[i][0], S[i][2]) != (S[j][0], S[j][2]) and _ov(S[i][1], S[j][1])]


def ref_count(E, win, dx, rooms):
    w = (win[0] + dx, win[1], win[2] + dx, win[3]); seen = []
    for e in E:
        if e.layer != LY_S: continue
        for x, y, r in e.circles:
            if w[0] < x < w[2] and w[1] < y < w[3] and not any(math.dist((x, y), s) < 5 for s in seen): seen.append((x, y))
    c = collections.Counter(room_at((x - dx, y), rooms) for x, y in seen)
    return c


def write(path, job, panels, extra, lines, arcs, dx, base, note_xy, notes, ids=None):
    o = Out(job, 'A-DIMENSION', 'Standard')
    for ly, c in ((LY_S, 1), (LY_W, 4), ('furn_grey', 8)):
        if ly not in o.doc.layers: o.doc.layers.add(ly, color=c)
    if o.j: o.j.layer(LY_S, 1); o.j.layer(LY_W, 4)
    for (a, b), (c, d) in base: o.ms.add_line((a + dx, b), (c + dx, d), dxfattribs={'layer': 'furn_grey'})   # preview only
    def ln(ly, a, b, c, d):
        o.ms.add_line((a + dx, b), (c + dx, d), dxfattribs={'layer': ly})
        if o.j: o.j.ln(ly, a + dx, b, c + dx, d)
    for pn in panels + extra:
        x, y = pn['p']; nx, ny = pn['n']; cx, cy = x + nx * 60, y + ny * 60
        o.ms.add_circle((cx + dx, cy), 60, dxfattribs={'layer': LY_S})
        if o.j: o.j.ci(LY_S, cx + dx, cy, 60)
        g = max(1, len(pn['gangs']))
        for k in range(g):                                 # one short bar per gang, pointing into the room
            s = (k - (g - 1) / 2) * 40; ax, ay = cx + pn['along'][0] * s + nx * 60, cy + pn['along'][1] * s + ny * 60
            ln(LY_S, ax, ay, ax + nx * 120, ay + ny * 120)
        t = 'H' if pn.get('heater') else ('S' if pn.get('two_way') or pn.get('two_way_gangs') else '') + str(g)
        if ids is not None: t = pn['id']
        marks.tag(o.ms.add_text(t, dxfattribs={'layer': LY_S, 'height': 120, 'insert': (cx + dx + 80, cy + 80)}), 'symbol', (cx + dx, cy), (nx, ny))
        if o.j: o.j.txl(LY_S, t, cx + dx + 80, cy + 80, 100)
    for (a, b), (c, d) in lines: ln(LY_W, a, b, c, d)
    for x, y, r, a0, a1 in arcs:
        o.ms.add_arc((x + dx, y), r, a0, a1, dxfattribs={'layer': LY_W})
        if o.j: o.j.ar(LY_W, x + dx, y, r, a0, a1)
    if note_xy:
        for k, t in enumerate(notes): o.tx('文字标注层', t, note_xy[0], note_xy[1] - 380 * k, 150)
    o.doc.saveas(path)
    if o.j: o.j.save(f'"panels={len(panels) + len(extra)} wires={len(lines)} hops={len(arcs)}"')


NOTE = ['开关说明：', '1. 开关面板距地1300，床头开关距地750（参考值，按现场调整）。', '2. 数字=联数；S=双控；H=暖风机控制面板。',
        '3. 连线表示控制关系，不代表实际走线。', '4. 本图仅供参考，如有误按实际现场而定。']


def png(path, base, panels, extra, lines, arcs, L, win, px=900):
    import subprocess
    x0, y0, x1, y1 = win; s = px / max(x1 - x0, y1 - y0); X = lambda x: (x - x0) * s; Y = lambda y: px - (y - y0) * s
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}"><rect width="100%" height="100%" fill="white"/>']
    for (a, b), (c, d) in base: o.append(f'<line x1="{X(a):.1f}" y1="{Y(b):.1f}" x2="{X(c):.1f}" y2="{Y(d):.1f}" stroke="#bbb" stroke-width="0.5"/>')
    for (a, b), (c, d) in lines: o.append(f'<line x1="{X(a):.1f}" y1="{Y(b):.1f}" x2="{X(c):.1f}" y2="{Y(d):.1f}" stroke="#09c" stroke-width="0.7"/>')
    for x, y, r, _, _ in arcs: o.append(f'<path d="M{X(x - r):.1f},{Y(y):.1f} A{r * s:.1f},{r * s:.1f} 0 0 1 {X(x + r):.1f},{Y(y):.1f}" fill="none" stroke="#09c" stroke-width="0.7"/>')
    for l in L: o.append(f'<circle cx="{X(l["x"]):.1f}" cy="{Y(l["y"]):.1f}" r="2.5" fill="#f60"/>')
    for p in panels + extra: o.append(f'<circle cx="{X(p["p"][0] + p["n"][0] * 60):.1f}" cy="{Y(p["p"][1] + p["n"][1] * 60):.1f}" r="4" fill="{"#c00" if not p.get("heater") else "#a0a"}"/>')
    o.append('</svg>'); svg = os.path.splitext(path)[0] + '.svg'; open(svg, 'w').write('\n'.join(o))
    subprocess.run(['qlmanage', '-t', '-s', str(px), '-o', os.path.dirname(os.path.abspath(path)), svg], capture_output=True)
    os.replace(svg + '.png', path); os.remove(svg)


def control_table(panels, extra, ids):
    """One label per panel; wet-room H stays an independent equipment control."""
    endpoints = collections.Counter(g for p in panels + extra for g in p['gangs'])
    rows = []
    for i, p in enumerate(panels + extra, 1):
        p['id'] = f'S{i:02}'
        if p.get('heater'):
            control = '暖风机独立面板，按设备'
        else:
            control = '/'.join(ids[g] + ('(双)' if endpoints[g] == 2 else '') for g in p['gangs']) or '用途待核'
        rows.append(f'{p["id"]} {p["room"]}：{control}')
    return rows, [g for g in ids if not endpoints[g]]


def main():
    a = argparse.ArgumentParser(); a.add_argument('dxf'); a.add_argument('--win', nargs=4, type=float, required=True)
    a.add_argument('--dx', type=float, default=73000); a.add_argument('--ref-dx', type=float)
    a.add_argument('--out', default='out/switch_preview.dxf'); a.add_argument('--job'); a.add_argument('--note-xy', nargs=2, type=float)
    a.add_argument('--png'); a.add_argument('--png-win', nargs=4, type=float); a.add_argument('--furn-layers', nargs='*')
    a.add_argument('--furn-win', nargs=4, type=float, help='window of the furniture plan on the same base (beds for the bedside switch)')
    a.add_argument('--light-data', help='實際燈位組號；使用編號表表示控制關係')
    a.add_argument('--layout-data', help='確認的家具與房名')
    r = a.parse_args(); win = tuple(r.win)
    if r.furn_layers: FURN_LY[:] = r.furn_layers
    import cad, model, plan, layout_data
    review = layout_data.load(r.layout_data, r.dxf) if r.layout_data else None
    if r.layout_data and not r.furn_win: a.error('--layout-data 要配 --furn-win')
    if r.light_data:
        records = light_data.load(r.light_data, r.dxf, win)
        E = cad.load(r.dxf); Ew = [e for e in E if e.pts and cad.inwin(e, win)]
        P = plan.read_sheet(E, win); M = model.build(E, win)
        L = [dict(kind=k[1], room=k[0], x=x, y=y, r=120) for k, (_, pts) in records.items() for x,y in pts]
    else:
        E, Ew, P, M, L, slots = lights(r.dxf, win)
    if r.furn_win:                              # beds / cabinets from a sheet that has the furniture (same base, shifted)
        fx, fy = r.furn_win[0] - win[0], r.furn_win[1] - win[1]
        if review:
            layout_data.require_window(review, r.furn_win)
        if review and 'items' in review:
            MF = {'furniture': layout_data.model_items(review), 'wall_layers': P['wall_layers']}
        else:
            ly = P['wall_layers']; ax_, ay_ = plan._axes(E, ly, win); bx_, by_ = plan._axes(E, ly, tuple(r.furn_win))
            sx = collections.defaultdict(float); sy = collections.defaultdict(float)
            for a_, la in ax_.items():
                for b_, lb in bx_.items():
                    if abs(b_ - a_ - fx) < 3000: sx[b_ - a_] += min(la, lb)
            for a_, la in ay_.items():
                for b_, lb in by_.items():
                    if abs(b_ - a_ - fy) < 3000: sy[b_ - a_] += min(la, lb)
            fx = max(sx, key=sx.get) if sx else fx; fy = max(sy, key=sy.get) if sy else fy
            MF = model.build(E, tuple(r.furn_win))
        Wf = [sg for e in E if e.pts and cad.inwin(e, tuple(r.furn_win)) and e.layer in MF['wall_layers'] for sg in e.segs]
        for f in MF['furniture']:
            if f['type'] == 'bed':                  # the bed-head wall on the furniture sheet itself (the light sheet's walls may differ)
                f['bedside'] = [((q[0] - fx, q[1] - fy), n) for q, n in bedside(Wf, f)]
            f['box'] = [[q[0] - fx, q[1] - fy] for q in f['box']]
            f['cabinets'] = [dict(k, box=[[q[0] - fx, q[1] - fy] for q in k['box']]) for k in f['cabinets']]
        M = dict(M, furniture=MF['furniture']); print(f'furniture from {r.furn_win[0]:.0f}: walls line up at dx {fx}, dy {fy}')
    W = P['walls'] if r.light_data else [s for e in Ew if e.layer in P['wall_layers'] for s in e.segs]
    C = {k: pts for k, (_, pts) in records.items()} if r.light_data else circuits(L, slots)
    panels, extra, notes = plan_panels(P, M, C, W)
    ids = None
    if r.light_data:
        ids = {k: gid for k, (gid, _) in records.items()}
        table, miss = control_table(panels, extra, ids)
        legend = ['开关控制：图上 S 编号对应下表，G 编号对应灯具图。', '门口 1300／床头 750（参考值）；双＝双控。']
        legend += table
        for g in miss: notes.append(f'{ids[g]} {g[0]} {light_data.NAMES[g[1]]}：控制点未落实，待核')
        lines, arcs, left, diag = [], [], [], 0
    else:
        global GRID
        GRID = geom.WallGrid(W, win); THROUGH.clear()
        S = wires(panels, extra, C); left = overlaps(S)
        if THROUGH: print(f'wires through walls (no way round found) {len(set(THROUGH))}')
        lines, arcs = geom.hops([s[1] for s in S])
        diag = sum(1 for s in S if abs(s[1][0][0]-s[1][1][0])>1 and abs(s[1][0][1]-s[1][1][1])>1)
        ctl = {g for p in panels + extra for g in p['gangs']}
        miss = [k for k in C if k not in ctl]
        legend = NOTE + [f'{k + 5}. {t}' for k, t in enumerate(notes)]
    base = [s for e in Ew if e.layer in set(P['wall_layers']) | set(FURN_LY) for s in e.segs]
    write(r.out, r.job, panels, extra, lines, arcs, r.dx, base, r.note_xy, legend, ids)
    print(f"circuits {len(C)}, panels {len(panels)} + extra {len(extra)} (bedside/heater); uncontrolled {len(miss)} {miss}; "
          f"wire overlaps {len(left)}, diagonals {diag}, hops {len(arcs)} -> {r.out}" + (f', lisp/jobs/{r.job}.lsp' if r.job else ''))
    for p in panels + extra:
        print(f"  {p['room']}: ({round(p['p'][0])},{round(p['p'][1])}) gangs {len(p['gangs'])} {[g[0] + '/' + g[1] for g in p['gangs']]}{' 門外' if p.get('outside') else ''} [{p['why']}]")
    for n in notes: print('  note:', n)
    if r.ref_dx is not None:
        ref = ref_count(E, win, r.ref_dx, P['rooms']); mine = collections.Counter(p['room'] for p in panels + extra)
        print('panels per room (mine/sheet):', ', '.join(f'{k} {mine.get(k, 0)}/{ref.get(k, 0)}' for k in sorted(set(mine) | set(ref), key=str)))
    if r.png: png(r.png, base, panels, extra, lines, arcs, L, r.png_win or win); print('->', r.png)


if __name__ == '__main__':
    main()
