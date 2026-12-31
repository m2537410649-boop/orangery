"""Draw approved workbench terminals in survey coordinates. Imported CAD keeps its own workflow."""
from collections import Counter
from io import BytesIO
import math
import os
import re
from zipfile import ZipFile

import ezdxf
import marks
from home_rules import named
from sheets import DRAFT_SHEET_PITCH as D

WATER = {'cold': '冷水管', 'hot': '热水管'}
LIGHT = '灯具点位'
DEVICES = {'socket', 'network', 'switch', 'downlight', 'ceiling_light', 'chandelier'}


def _point(p, n):
    return isinstance(p, (list, tuple)) and len(p) == n and all(
        type(v) in (float, int) and math.isfinite(v) and abs(v) < 1e10 for v in p)


def validate(payload, record, water):
    """Only accept an explicit, complete snapshot bound to the reviewed layout."""
    if not isinstance(payload, dict) or payload.get('schema') != 'atlas-mep/1' or payload.get('layout') != record['source_sha256']:
        raise ValueError('水电与布置稿版本不一致，请重新生成。')
    spec = payload.get('spec')
    if not isinstance(spec, dict) or not isinstance(spec.get('terminals'), list) or not isinstance(spec.get('waterPipes'), list):
        raise ValueError('缺少水电点位或管线数据。')
    x0, y0, x1, y1 = record['win']
    def inside(p, n):
        return _point(p, n) and x0 <= p[0] + D <= x1 and y0 <= p[1] <= y1
    ids = set()
    for t in spec['terminals']:
        if not isinstance(t, dict) or not inside(t.get('p'), 3) or not isinstance(t.get('id'), str) or not t['id'] or t['id'] in ids:
            raise ValueError('水电点位超出图框、缺少编号或有重号。')
        ids.add(t['id'])
        if t.get('role') not in ('source', 'outlet') or t.get('system') not in ('power', 'data', 'lighting', 'cold', 'hot', 'drain'):
            raise ValueError('水电点位类型无效。')
        if t['role'] == 'outlet' and t['system'] in ('power', 'data', 'lighting') and t.get('device_type') not in DEVICES:
            raise ValueError('有无法识别的电气点位，请核对。')
        if 'facing' in t and t['facing'] is not None and not _point(t['facing'], 2):
            raise ValueError('水电点位朝向无效。')
    if len(ids) > 5000 or len(spec['waterPipes']) > 5000:
        raise ValueError('水电点位或管线过多。')
    if water:
        for row in spec['waterPipes']:
            if not isinstance(row, dict) or row.get('system') not in (*WATER, 'drain'):
                raise ValueError('给水走向缺少管线或类型。')
        pipes = list(water_pipes(spec))
        if not pipes:
            raise ValueError('尚无冷热水管线，请先在吊顶水电中计算。')
        route_ids = set()
        for row in pipes:
            if not isinstance(row.get('id'), str) or not row['id'] or row['id'] in route_ids:
                raise ValueError('给水走向缺少编号或有重号。')
            route_ids.add(row['id'])
            pts = row.get('points')
            if not isinstance(pts, list) or not 2 <= len(pts) <= 10000 or not all(inside(p, 2) for p in pts):
                raise ValueError('给水走向无效或超出图框。')
        if not isinstance(payload.get('runs', []), list):
            raise ValueError('给水工程量数据无效。')
        for run in payload.get('runs', []):
            if not isinstance(run, dict) or run.get('system') not in WATER or not isinstance(run.get('points'), list) or not 2 <= len(run['points']) <= 10000 or not all(_point(p, 3) for p in run['points']):
                raise ValueError('给水工程量数据无效。')
    return spec


def water_pipes(spec):
    return (p for p in spec['waterPipes'] if p['system'] in WATER)


def kind(t):
    if t['system'] in WATER or t['system'] == 'drain' or t['role'] != 'outlet':
        return None
    if t['system'] in ('power', 'data'):
        return 'socket'
    return {'switch': 'switch', 'downlight': 'down', 'chandelier': 'pendant'}.get(t['device_type'], 'main')


def clean(text):
    return ' '.join(str(text or '').split())[:80]


def short(use):
    """「左床头插座」 on a socket symbol says no more than 「床头」; the symbol already says socket."""
    text = clean(use).split('·')[-1]
    text = re.sub(r'^[左右](?=床头|沙发)', '', text).replace('插座', '').replace('专用', '').replace('防溅', '')
    return text.replace('强电主插', '强电').replace('强电副插', '强电').replace('网线口', '网线').strip(' /') or '插座'


def merge_names(names):
    """['电视柜强电', '电视柜网线', '电视柜强电'] -> 电视柜强电×2、网线"""
    counted = list(Counter(names).items())
    head = os.path.commonprefix([n for n, _ in counted]) if len(counted) > 1 else ''
    head = head if len(head) > 1 else ''
    return head+'、'.join((n[len(head):] or n)+(f'×{c}' if c > 1 else '') for n, c in counted)


def share_labels(points, reach=330):
    """Symbols side by side on one wall at one height carry one label, on the middle one."""
    left = list(points)
    while left:
        group = [left.pop(0)]
        for p in group:
            near = [q for q in left if q['h'] == p['h'] and math.dist(q['n'], p['n']) < .1 and math.dist(q['p'], p['p']) <= reach]
            group += near
            left = [q for q in left if not any(q is n for n in near)]
        group.sort(key=lambda q: q['p'])
        names = [q['label'] for q in group]
        for q in group:
            q.update(label='', quiet=True)
        middle = group[len(group)//2]
        middle.update(label=merge_names(names), quiet=False)


def lamp_dims(lights, rooms, walls):
    """Each lamp to the nearer wall both ways; a lamp in the middle of its room needs none (the note says so)."""
    import geom
    from shapely.geometry import LineString, Point, Polygon
    out, centred = [], []
    for l in lights:
        x, y = l['x']-3*D, l['y']
        poly = next((geom.inner(p) for n, p, _ in rooms if n == l['room'] and Polygon(p).covers(Point(x, y))), None)
        if poly is None:
            continue
        shape, free = Polygon(poly), 0
        for h in (True, False):
            ray = shape.intersection(LineString([(x-3e4, y), (x+3e4, y)] if h else [(x, y-3e4), (x, y+3e4)]))
            part = next((g for g in getattr(ray, 'geoms', [ray]) if g.distance(Point(x, y)) < 1), None)
            if part is None or part.length < 1:
                continue
            at = x if h else y
            lo, hi = sorted(c[0 if h else 1] for c in (part.coords[0], part.coords[-1]))
            if abs((at-lo)-(hi-at)) <= 30:
                free += 1
                continue
            k = 0 if h else 1                                     # rather to a real wall than to the wall line across a doorway
            hard = [v for v in (lo, hi) if any(abs(a[k]-v) < 40 and abs(b[k]-v) < 40 and min(a[1-k], b[1-k])-1 <= (y if h else x) <= max(a[1-k], b[1-k])+1
                                               for a, b in walls)]
            wall = min(hard or (lo, hi), key=lambda v: abs(v-at))
            q = (wall+3*D, y) if h else (l['x'], wall)
            out.append(dict(p0=(l['x'], y), p1=q, loc=(l['x'], y), h=h))
        if free == 2:
            centred.append(l)
    return out, centred


def legend(ms, at, rows, layer='图例'):
    """rows: [(draw(ms, x, y, attribs), text)] under the heading 图例, one symbol per line, left of the notes."""
    if layer not in ms.doc.layers:
        ms.doc.layers.add(layer)
    x, y = at
    ms.add_text('图例：', height=180, dxfattribs={'layer': layer, 'style': 'HZ', 'insert': (x, y)})
    for i, (draw, text) in enumerate(rows, 1):
        yy = y-i*420
        draw(ms, x+250, yy+70)
        ms.add_text(text, height=150, dxfattribs={'layer': layer, 'style': 'HZ', 'insert': (x+700, yy)})


def _shape(color, lines=(), circles=(), arcs=()):
    """A legend sample: same strokes and colour as on the sheet, on the legend layer (the read-back counts real symbols by layer)."""
    def draw(ms, x, y):
        look = {'layer': '图例', 'color': color}
        for a, b, c, d in lines:
            ms.add_line((x+a, y+b), (x+c, y+d), dxfattribs=look)
        for a, b, r in circles:
            ms.add_circle((x+a, y+b), r, dxfattribs=look)
        for a, b, r, a0, a1 in arcs:
            ms.add_arc((x+a, y+b), r, a0, a1, dxfattribs=look)
    return draw


CROSS = lambda r: ((-r, 0, r, 0), (0, -r, 0, r))
LAMPS = {
    'main': (_shape(3, circles=[(0, 0, 160), (0, 0, 96), (160, 0, 38), (-160, 0, 38), (0, 160, 38), (0, -160, 38)]), '吸顶灯'),
    'pendant': (_shape(3, lines=CROSS(150), circles=[(0, 0, 150)]), '吊灯'),
    'down': (_shape(3, lines=CROSS(90), circles=[(0, 0, 60)]), '射灯'),
}
SOCKET = _shape(1, lines=[(-90, 0, 90, 0), (0, 90, 0, 170)], arcs=[(0, 0, 90, 0, 180)])
SPLASH = _shape(1, lines=[(-90, 0, 90, 0), (0, 90, 0, 170), (-110, 200, 110, 200)], arcs=[(0, 0, 90, 0, 180)])


def switch_symbol(gangs):
    return _shape(1, circles=[(0, 0, 60)], lines=[((k-(gangs-1)/2)*40, 60, (k-(gangs-1)/2)*40, 180) for k in range(gangs)])


def add_legend(path, at, rows):
    doc = ezdxf.readfile(path)
    legend(doc.modelspace(), at, rows)
    doc.saveas(path)


def indoors(grid, rooms):
    """A control line stays in the flat: out through the front door and round the house is no way to the back balcony."""
    from shapely.geometry import Polygon
    shapes = [Polygon(p).buffer(150, join_style='mitre') for _, p, _ in rooms]          # both sides together bridge a doorway in a 240 wall
    if shapes:
        inside = grid.mask([list(g.exterior.coords)[:-1] for s in shapes for g in getattr(s, 'geoms', [s])])
        grid.B = bytearray(1 if wall or not room else 0 for wall, room in zip(grid.B, inside))
    return grid


def adopt(missing, panels, C, grid, rooms):
    """A lamp group whose room has no panel of its own (balcony, passage, store) goes to the nearest panel next door, one in the
    living room or a passage before one inside a bedroom, a bathroom or a kitchen: nobody walks in there to light the passage."""
    import gen_floor
    from shapely.geometry import LineString, Polygon
    shapes = [(n, Polygon(p).buffer(0)) for n, p, _ in rooms]
    told = []
    for key in missing:
        best = None
        for panel in panels:
            legs = grid.route(C[key][0], (panel['p'][0]+200*panel['n'][0], panel['p'][1]+200*panel['n'][1]))
            if not legs or len(panel['gangs']) >= 4:
                continue
            way = LineString([legs[0][0]]+[q for _, q in legs])
            through = [n for n, shape in shapes if n not in (key[0], panel['room']) and way.intersection(shape).length > 100]
            cost = way.length+12000*len(through)+(0 if named(panel['room'], 'public') else 15000)
            if best is None or cost < best[0]:
                best = (cost, panel)
        if best:
            best[1]['gangs'].append(key)
            told.append((key[0], best[1]['room']))
    return told


def outside_lamps(lines, lights):
    """A control line ends at the edge of the lamp, not in its middle."""
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union
    lamps = unary_union([Point(l['x']-3*D, l['y']).buffer(l['r']) for l in lights])
    out = []
    for a, b in lines:
        rest = LineString([a, b]).difference(lamps) if a != b else None
        out += [(g.coords[0], g.coords[-1]) for g in getattr(rest, 'geoms', [rest]) if g is not None and g.length > 20]
    return out


def electrical(spec, source, out, win, rooms, walls):
    import geom, gen_socket, gen_switch, gen_lights, light_data
    sockets, lights, panels = [], [], []
    for t in spec['terminals']:
        k = kind(t)
        if not k:
            continue
        x, y, z = t['p']
        room = clean(t.get('room')) or '未分区'
        fx, fy = t.get('facing') or (0, 1)
        length = math.hypot(fx, fy)
        nx, ny = (fx/length, fy/length) if length else (0, 1)
        if k == 'socket':
            label = short(t.get('use') or t.get('shortTag') or '')
            if t['system'] == 'data' and '网' not in label:
                label = '弱电 '+label
            sockets.append(dict(p=(x, y), n=(nx, ny), label=label, h=round(z), x=1, dry=True,
                                splash=t['system'] == 'power' and named(room, 'wet')))
        elif k == 'switch':
            panels.append(dict(p=(x-60*nx, y-60*ny), n=(nx, ny), along=(-ny, nx), room=room, level=round(z)))
        else:
            lights.append(dict(kind=k, x=x+3*D, y=y, room=room, r=160 if k == 'pendant' else 210))
    note = lambda i: (win[2]+i*D-7000, win[1]+3900)
    corner = lambda i: (win[0]+i*D+600, win[1]+5300)
    share_labels(sockets)
    gen_socket.write(out/'g_k.dxf', None, sockets, 7*D, 0, [], note(7), [], False, legend=[
        '插座说明：',
        f'1. 高度单位为毫米，未标高度的点位距地 {gen_socket.H["base"]}。',
        '2. 相邻同高的点位合标一处，“×2”为数量。',
        '3. 1.8 米及以下采用安全型插座，插座回路设 30mA 漏电保护，厨房插座独立回路。',
        '4. 设备插座按所购设备与现场尺寸复核。',
    ])
    add_legend(out/'g_k.dxf', corner(7), [(SOCKET, '五孔插座、网线口（用途见图上文字）')]
               + ([(SPLASH, '带防溅盖板')] if any(s['splash'] for s in sockets) else []))
    groups = light_data.groups(lights, [], [])
    light_data.save(out/'lights.data.json', source, [x+(3*D if j%2 == 0 else 0) for j, x in enumerate(win)], groups)
    dims, centred = lamp_dims(lights, rooms, walls)
    kinds = [k for k in LAMPS if any(l['kind'] == k for l in lights)]
    gen_lights.write(out/'g_l.dxf', None, lights, [], dims, 2*D, LIGHT, 'A-DIMENSION', 'Standard',
                     ['灯具说明：', '1. 尺寸为灯具中心到墙面的距离，未标尺寸的灯具居中布置。', '2. G 编号为控制组，与开关控制图对应。',
                      '3. 灯具型号、色温由业主确认，卫生间选用防雾型。', '4. 厨卫灯具按扣板模数居格中安装。'], note(5), groups,
                     simple_down=True, own_legend=False)
    add_legend(out/'g_l.dxf', corner(5), [LAMPS[k] for k in kinds])
    ids = {(g['room'], g['kind']): g['id'] for g in groups}
    C = {(g['room'], g['kind']): [(x-3*D, y) for x, y in g['points']] for g in groups}
    for panel in panels:
        panel['gangs'] = [key for key in ids if key[0] == panel['room']]
    grid = indoors(geom.WallGrid(walls, win), rooms)
    told = adopt([k for k in ids if not any(k in p['gangs'] for p in panels)], panels, C, grid, rooms)
    table, missing = gen_switch.control_table(panels, [], ids)
    gen_switch.GRID = grid
    gen_switch.THROUGH.clear()
    wires = gen_switch.wires(panels, [], C)
    lines, arcs = geom.hops([w[1] for w in wires])
    lines = outside_lamps(lines, lights)
    rows = ['开关说明：', f'1. 开关面板距地 {"/".join(str(v) for v in sorted({p["level"] for p in panels})) or 1300}。',
            '2. 连线只表示控制关系，不代表实际走线。', '3. 灯组对应：']
    names = {k: f'{ids[k]} {k[0]}{LAMPS[k[1]][1]}' for k in ids}
    rows += [f'{p["id"]}（{"单双三四"[min(len(p["gangs"]), 4)-1]}联）控制 {"、".join(names[g] for g in p["gangs"])}' if p['gangs']
             else f'{p["id"]} 备用' for p in panels]
    rows += [f'{names[g]}：门洞位置确定后，在门侧设单联开关' for g in missing]
    gen_switch.write(out/'g_s.dxf', None, panels, [], lines, arcs, 6*D, [], note(6), rows, ids)
    add_legend(out/'g_s.dxf', corner(6), [(switch_symbol(n), f'{"单双三四"[n-1]}联单控开关')
                                         for n in sorted({min(len(p['gangs']), 4) for p in panels if p['gangs']})]
               + [(_shape(4, lines=[(-150, 0, 200, 0)]), '控制线')]+[LAMPS[k] for k in kinds])
    for key, rows in [('k', sockets), ('s', panels), ('l', lights)]:
        (out/f'log_{key}.txt').write_text(f'工作台已确认点位 {len(rows)}\n')
    notes = ['[开关] 请核对各房间的灯组控制关系和双控需求。']
    if told:
        notes.append('[开关] 这些房间自己没有开关，灯接在邻近面板上，请确认：'+'、'.join(sorted({f'{a}（接{b}面板）' for a, b in told})))
    if missing:                                            # no way in was drawn for the room: say on the sheet what is to be done
        notes.append('[开关] 这些房间的灯组没有对应开关：'+'、'.join(sorted({k[0] for k in missing})))
    if any(not p['gangs'] for p in panels):
        notes.append('[开关] 有开关未对应灯组，请核对用途。')
    return notes


def outlet_labels(spec):
    """[(text, point, normal)]: hot and cold of one tap are one text; the height is what the plumber needs."""
    rows, left = [], [t for t in spec['terminals'] if t['system'] in WATER]
    while left:
        t = left.pop(0)
        name = clean(t.get('use')).split('·')[-1] or WATER[t['system']]
        base = re.sub(r'[冷热]水(?:角阀|口)?$', '', name)
        x, y, z = t['p']
        twin = next((q for q in left if q['system'] != t['system'] and math.dist(q['p'][:2], (x, y)) <= 260 and q['p'][2] == z
                     and re.sub(r'[冷热]水(?:角阀|口)?$', '', clean(q.get('use')).split('·')[-1]) == base), None)
        heater = '热水器' in name
        if heater:
            twin = next((q for q in left if '热水器' in clean(q.get('use'))), None)
        if twin is not None:
            left = [q for q in left if q is not twin]
            x, y = (x+twin['p'][0])/2, (y+twin['p'][1])/2
            text = '热水器 冷进热出' if heater else f'{base} 冷热水'
        else:
            text = name if t['role'] == 'source' else f'{base} {"冷水" if t["system"] == "cold" else "热水"}'
        rows.append((f'{text} H{round(z)}', (x, y), tuple(t.get('facing') or (0, 0))))
    return rows


def plan_base(ms, source, win, layers=('0', '玻璃', 'yan dao', '门', '家具外框', '家具内线', '文字标注层')):
    """Walls, windows, doors and furniture of the plan as a background, with the room names."""
    for name, color in (('0', 7), ('玻璃', 7), ('yan dao', 7), ('门', 4), ('文字标注层', 7), ('底图', 8)):
        if name in layers+('底图',) and name not in ms.doc.layers:
            ms.doc.layers.add(name, color=color)
    for e in ezdxf.readfile(source).modelspace():
        layer = e.dxf.layer
        if layer not in layers:
            continue
        p = make_set_anchor(e)
        if p is None or not (win[0]+D <= p[0] <= win[2]+D and win[1]+900 < p[1] <= win[3]):
            continue
        if e.dxftype() == 'TEXT' and not 200 <= e.dxf.height <= 300:
            continue
        c = e.copy()
        ms.add_entity(c)
        if layer in ('家具外框', '家具内线'):
            c.dxf.layer = '底图'


def make_set_anchor(e):
    import make_set
    return e.get_placement()[1] if e.dxftype() == 'TEXT' else make_set.anchor(e)


def water_notes(hot):
    lines = ['红线为热水管，蓝线为冷水管；本图只表示给水。', '面对墙面左热右冷，两口中心距 150。'] if hot else ['蓝线为冷水管；本图只表示冷水。']
    lines += ['H 为出水口距地高度，单位毫米。', '管径、立管与三维长度见《给水工程量》。', '封槽前按规范试压，现场复核后施工。']
    return ['给水说明：']+[f'{i}. {line}' for i, line in enumerate(lines, 1)]


def draw_water(payload, out, source, win):
    """Draw the actual 2-D routes and list quantities from the corresponding solved 3-D runs."""
    from openpyxl import Workbook
    import fonts
    spec = payload['spec']
    doc = ezdxf.new('R2018', setup=True)
    fonts.style(doc)
    ms = doc.modelspace()
    for layer, color in [('底图', 8), ('冷水管', 4), ('热水管', 1), ('给水标注', 7), ('图例', 7)]:
        doc.layers.add(layer, color=color)
    plan_base(ms, source, win)
    x0, y0, x1 = win[0]+D, win[1], win[2]+D
    from ezdxf.enums import TextEntityAlignment as TA
    for text, y, h in (('- 冷热水布置图 -', y0+850, 400), ('比例 1:100　本图尺寸仅供参考，如有误按实际现场而定', y0+450, 180)):
        ms.add_text(text, height=h, dxfattribs={'style': 'HZ', 'layer': '文字标注层'}).set_placement(((x0+x1)/2, y), align=TA.MIDDLE_CENTER)
    hot = any(t['system'] == 'hot' for t in spec['terminals'])
    for i, line in enumerate(water_notes(hot)):
        ms.add_text(line, height=150, dxfattribs={'style': 'HZ', 'layer': '文字标注层', 'insert': (x1-7000, y0+3900-i*330)})
    rows = [(_shape(4, lines=[(-150, 0, 200, 0)]), '冷水管'), (_shape(1, lines=[(-150, 0, 200, 0)]), '热水管'),
            (_shape(4, circles=[(0, 0, 32)]), '冷水出水口'), (_shape(1, circles=[(0, 0, 32)]), '热水出水口'),
            (_shape(4, circles=[(0, 0, 55)]), '总阀、热水器接口' if hot else '总阀')]
    legend(ms, (x0+600, y0+5300), [r for r in rows if hot or not r[1].startswith('热水')])
    for text, (x, y), n in outlet_labels(spec):
        t = ms.add_text(text, height=120, dxfattribs={'style': 'HZ', 'layer': '给水标注', 'insert': (x+D+75, y+60)})
        marks.tag(t, 'symbol', (x, y), n)
    book, missing = quantities(payload, ms, Workbook())
    book.save(out/'给水工程量.xlsx')
    doc.saveas(out/'g_water.dxf')
    (out/'log_w.txt').write_text('工作台给水走向及工程量\n')
    notes = ['[冷热水] 请按现场核对水源、竖向走管与管件，表中长度未加采购损耗。']
    if not hot:
        notes.append('[冷热水] 图上没有热水器，只画了冷水；需要热水请先在吊顶水电里放热水器。')
    if missing:
        notes.append('[冷热水] 有手动画线没有对应的三维管段，表中仅列平面长度，请复核。')
    return notes


def quantities(payload, ms, book):
    """The pipes and outlets themselves, and the same ones as a table."""
    spec, sh = payload['spec'], book.active
    sh.title = '给水管线'
    sh.append(['编号', '系统', '管径', '平面投影长 m', '三维中心线长 m', '走向来源'])
    runs = {(r['system'], r.get('target_terminal') or r.get('id')): r for r in payload.get('runs', [])}
    missing = False
    for row in water_pipes(spec):
        sys = row['system']
        pts = row['points']
        ms.add_lwpolyline([(x+D, y) for x, y in pts], dxfattribs={'layer': WATER[sys]})
        flat = sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))/1000
        match = runs.get((sys, row.get('targetId') or row['id']))
        spatial = None
        if match and len(match['points']) >= 2:
            q = match['points']
            spatial = round(sum(math.dist(a, b) for a, b in zip(q, q[1:])), 3)
        else:
            missing = True
        sh.append([clean(row['id']), WATER[sys], clean(row.get('dn')), round(flat, 3), spatial, '手动' if row.get('custom') else '自动'])
    ends = book.create_sheet('给水点位')
    ends.append(['编号', '房间', '用途', '系统', '量房 X mm', '量房 Y mm', '标高 mm'])
    for t in spec['terminals']:
        if t['system'] not in WATER:
            continue
        x, y, z = t['p']
        layer = WATER[t['system']]
        ms.add_circle((x+D, y), 55 if t['role'] == 'source' else 32, dxfattribs={'layer': layer})
        ends.append([clean(t['id']), clean(t.get('room')), clean(t.get('use')).split('·')[-1] or layer, layer, x, y, z])
    for tab in book:
        tab.freeze_panes = 'A2'
        for col in tab.columns:
            tab.column_dimensions[col[0].column_letter].width = 22
            for cell in col:
                if cell.data_type == 'f':
                    cell.data_type = 's'
    return book, missing


def verify_zip(blob, spec, water):
    """Compare actual symbols and complete paths after merge and ZIP assembly, in survey mm."""
    from io import StringIO
    with ZipFile(BytesIO(blob)) as archive:
        raw = archive.read('整套施工图.dxf')
    doc = ezdxf.read(StringIO(raw.decode('utf-8-sig')))
    audit = doc.audit()
    if audit.errors:
        raise ValueError('施工图文件检查未通过。')
    def pt(p, sheet=0):
        return round(p[0]-sheet*D, 2), round(p[1], 2)
    expected, found = Counter(), Counter()
    for t in spec['terminals']:
        k = kind(t)
        if k:
            expected[(k, pt(t['p']))] += 1
            if k in ('main', 'down', 'pendant'):
                expected[('control-'+k, pt(t['p']))] += 1
        if water and t['system'] in WATER:
            expected[(WATER[t['system']], pt(t['p']))] += 1
    if water:
        for pipe in water_pipes(spec):
            expected[(WATER[pipe['system']], tuple(pt(p) for p in pipe['points']))] += 1
    for e in doc.modelspace():
        layer, typ = e.dxf.layer, e.dxftype()
        if typ == 'ARC' and layer == '插座' and abs(e.dxf.radius-90) < .01:
            found[('socket', pt(e.dxf.center, 7))] += 1
        if typ == 'CIRCLE' and layer == '开关' and abs(e.dxf.radius-60) < .01:
            found[('switch', pt(e.dxf.center, 6))] += 1
        if typ == 'CIRCLE' and layer == LIGHT:
            k = {210: 'main', 160: 'pendant', 60: 'down'}.get(round(e.dxf.radius, 3))
            if k:
                xy = pt(e.dxf.center, 5)
                if (k, xy) in expected:
                    found[(k, xy)] += 1
                else:
                    found[('control-'+k, pt(e.dxf.center, 6))] += 1
        if layer in WATER.values() and typ == 'CIRCLE':
            found[(layer, pt(e.dxf.center, 9))] += 1
        if layer in WATER.values() and typ == 'LWPOLYLINE':
            found[(layer, tuple(pt(p, 9) for p in e.get_points('xy')))] += 1
    if found != expected:
        raise ValueError(f'整套图与工作台的点位或走向不一致，缺少 {sum((expected-found).values())} 处，多出 {sum((found-expected).values())} 处。')
    return sum(found.values())
