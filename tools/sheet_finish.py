"""Last hand on a merged drawing set: what a senior draftsman does before a sheet leaves the office.

    finish(整套.dxf, win, rooms)      # the set from make_set: 9 or 10 sheets side by side

Line weights and layer colours, window symbols, title and notes inside the frame, every room name / level mark / label
moved to a clear spot (`annotate.Board`), hatching opened around the texts. Positions of furniture, lamps, sockets,
switches and pipes are never touched.
"""
import math
import re
from collections import defaultdict

import ezdxf
import numpy as np
from ezdxf.enums import TextEntityAlignment as TA
import shapely
from shapely import contains_xy
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

import annotate
import dims
import geom
import marks
import sheet_view
from annotate import Label
from sheets import DRAFT_SHEET_PITCH as D

TX, LEVEL, CEIL, LEAD = '文字标注层', '标高及字', '吊顶', '引线'
# layer: (colour or None = as it is, line weight in 1/100 mm) -- 卡/00-通用「线宽分级」: walls heaviest, floor pattern finest
STYLE = {
    '0': (7, 50), 'yan dao': (7, 25), '玻璃': (7, 18), '房梁': (8, 18), '图框': (7, 50), TX: (7, 18), '底图': (8, 9),
    '家具外框': (1, 25), '家具内线': (8, 9), '门': (4, 18), '窗帘': (30, 13), '吊顶': (6, 20), LEVEL: (3, 13), '標高': (3, 13),
    'A-DIMENSION': (8, 13), 'CAD-DOOR': (8, 13), 'CAD-OPENING': (8, 13), '灯具点位': (3, 25), '灯具控制组': (7, 13), '开关': (1, 25), '开关连线层': (4, 13), '插座': (1, 25),
    '地面铺贴': (8, 5), '冷水管': (4, 35), '热水管': (1, 35), '给水标注': (7, 13), '图例': (7, 18), LEAD: (8, 9), '面积框': (81, 25),
}
# how bad it is to write across a line of this layer (per 20 mm of line under the text)
INK = {'0': 14, 'yan dao': 10, '玻璃': 12, '房梁': 6, CEIL: 7, '门': 7, '窗帘': 6, '家具外框': 5, '家具内线': 2, '底图': 3, LEVEL: 8,
       'A-DIMENSION': 8, '灯具点位': 14, '开关': 14, '插座': 14, '开关连线层': 9, '冷水管': 14, '热水管': 14, '图例': 20, '图框': 30}
PATTERN = {CEIL, '地面铺贴'}                     # repeated lines: opened around a text instead of avoided
NOTE_W, NOTE_H, NOTE_ROW = 6500, 150, 290


def run_length(ch, h):
    return (sheet_view.CJK_W if ord(ch) > 127 else sheet_view.LATIN_W)*h


def wrap(text, h, width):
    """One note line -> the lines that fit; the rows after the first are indented under the text of the item."""
    head = re.match(r'\s*\d+\.\s*', text)
    indent = '　' if head else ''
    rows, cur, used = [], '', 0
    for ch in text:
        w = run_length(ch, h)
        if used+w > width and cur.strip():
            if ch in '，。、；：）】' or (ch.isascii() and ch.isalnum() and cur[-1].isascii() and cur[-1].isalnum()):
                cut = len(cur)-1                                   # no line starts with a comma, no number is broken
                while cut > 1 and cur[cut-1].isascii() and cur[cut-1].isalnum() and cur[cut].isascii():
                    cut -= 1
                rows.append(cur[:cut])
                cur = indent+cur[cut:]
            else:
                rows.append(cur)
                cur = indent
            used = sum(run_length(c, h) for c in cur)
        cur += ch
        used += w
    return rows+[cur]


def style_layers(doc):
    for name, (color, weight) in STYLE.items():
        if name not in doc.layers:
            if name not in (LEAD,):
                continue
            doc.layers.add(name)
        layer = doc.layers.get(name)
        layer.dxf.lineweight = weight
        if color is not None:
            layer.color = color
    if '区域' in doc.layers:                       # room outlines are for the tools; on paper they would cover the walls
        doc.layers.get('区域').dxf.plot = 0
        doc.layers.get('区域').off()


def xy(p):
    return p[0], p[1]


def anchor(e):
    import make_set
    if e.dxftype() == 'TEXT':
        return e.get_placement()[1]
    return make_set.anchor(e)

FURNITURE_SIZES = 2                                    # index of 平面布置图（标注尺寸） in a set


class Sheet:
    """The entities of one sheet and what they look like as plain lines."""
    def __init__(self, k, win, rooms):
        self.k, self.dx = k, k*D
        self.win = (win[0]+self.dx, win[1], win[2]+self.dx, win[3])
        self.rooms = [(n, [(x+self.dx, y) for x, y in poly], (seed[0]+self.dx, seed[1])) for n, poly, seed in rooms]
        self.entities, self.lines = [], defaultdict(list)

    def near(self, x):
        """the same place on this sheet, whatever sheet x was given on"""
        return x+round(((self.win[0]+self.win[2])/2-x)/D)*D

    def add(self, e):
        self.entities.append(e)

    def read(self):
        self.lines.clear()
        for e in sheet_view.flat(e for e in self.entities if e.is_alive and e.dxftype() not in ('TEXT', 'MTEXT')):
            if e.dxftype() in ('TEXT', 'MTEXT', 'POINT'):
                continue
            pts = polyline(e)
            if len(pts) > 1:
                self.lines['扣板格' if e.dxf.layer == CEIL and e.dxftype() == 'LINE' else e.dxf.layer].append(pts)

    def texts(self, test=lambda e: True):
        return [e for e in self.entities if e.is_alive and e.dxftype() in ('TEXT', 'MTEXT') and test(e)]


def polyline(e):
    t = e.dxftype()
    try:
        if t == 'LINE':
            return [xy(e.dxf.start), xy(e.dxf.end)]
        if t == 'LWPOLYLINE' and not e.has_arc:
            pts = [p[:2] for p in e.get_points('xy')]
            return pts+pts[:1] if e.closed else pts
        from ezdxf.path import make_path
        return [(p.x, p.y) for p in make_path(e).flattening(10)]
    except Exception:                                              # an entity without an outline takes no room
        return []


def split(doc, win, rooms, count):
    sheets = [Sheet(k, win, rooms) for k in range(count)]
    for e in doc.modelspace():
        p = anchor(e)
        if p is None:
            continue
        k = int((p[0]-win[0]+(D-(win[2]-win[0]))/2)//D)
        if 0 <= k < count:
            sheets[k].add(e)
    return sheets


# ---------- frame: title, notes ----------
def is_title(e):
    return bool(re.fullmatch(r'-\s*.+?\s*-', e.dxf.text.strip())) if e.dxftype() == 'TEXT' else False


def place_title(sheet):
    x = (sheet.win[0]+sheet.win[2])/2
    for e in sheet.texts():
        if is_title(e):
            e.set_placement((x, sheet.win[1]+850), align=TA.MIDDLE_CENTER)
        elif e.dxftype() == 'TEXT' and e.dxf.text.startswith('比例'):
            e.set_placement((x, sheet.win[1]+450), align=TA.MIDDLE_CENTER)


def note_lines(sheet):
    """The notes below the plan: texts under its bottom edge that are not the title."""
    low = sheet.win[1]+4700
    return [e for e in sheet.texts(lambda e: e.dxftype() == 'TEXT' and e.dxf.layer == TX) if e.dxf.insert[1] < low
            and not is_title(e) and not e.dxf.text.startswith('比例') and not marks.of(e)]


def place_notes(ms, sheet):
    """Notes in one column at the right, inside the frame and above the title; a long list takes a second column."""
    old = sorted(note_lines(sheet), key=lambda e: (-round(e.dxf.insert[1]), e.dxf.insert[0]))
    if not old:
        return
    size = lambda i: NOTE_H*(1.2 if i == 0 else 1)
    rows = [(line, size(i)) for i, e in enumerate(old) for line in wrap(e.dxf.text, size(i), NOTE_W)]
    for e in old:
        ms.delete_entity(e)
    x1, top, low = sheet.win[2]-400, sheet.win[1]+5300, sheet.win[1]+1500
    room = int((top-low)/NOTE_ROW)
    columns = [rows[i:i+room] for i in range(0, len(rows), room)]
    wide = NOTE_W if len(columns) == 1 else min(NOTE_W, max(sum(run_length(c, h) for c in t) for t, h in rows)+400)
    for c, part in enumerate(columns):
        x = x1-wide*(len(columns)-c)
        for i, (line, h) in enumerate(part):
            sheet.add(ms.add_text(line, height=h, dxfattribs={'layer': TX, 'style': 'HZ', 'insert': (x, top-i*NOTE_ROW)}))


# ---------- drawing ----------
def window_symbols(ms, sheet):
    """A window reads as a window: two glass lines between its faces."""
    faces = []
    for e in list(sheet.entities):
        if not e.is_alive or e.dxf.layer != '玻璃' or e.dxftype() != 'LWPOLYLINE' or not e.closed:
            continue
        shape = Polygon([p[:2] for p in e.get_points('xy')]) if len(e) > 2 else None
        if shape is None or not shape.is_valid or shape.area < 1e4:
            continue
        r = shape.minimum_rotated_rectangle
        if shape.area < .97*r.area:
            continue
        c = list(r.exterior.coords)[:4]
        if math.dist(c[0], c[1]) < math.dist(c[1], c[2]):
            c = c[1:]+c[:1]
        if math.dist(c[0], c[1]) < 300 or math.dist(c[1], c[2]) < 60:
            continue
        faces.append(c)
    for a, b, c, d in faces:
        for t in (.4, .6):
            p = a[0]+(d[0]-a[0])*t, a[1]+(d[1]-a[1])*t
            q = b[0]+(c[0]-b[0])*t, b[1]+(c[1]-b[1])*t
            sheet.add(ms.add_line(p, q, dxfattribs={'layer': '玻璃'}))


def grey_doors(sheet):
    """Where pipes and control lines are the subject, a door is background: same colour as the furniture."""
    if sheet.k in (6, 7, 9):
        for e in sheet.entities:
            if e.is_alive and e.dxf.layer == '门' and e.dxftype() not in ('TEXT', 'MTEXT'):
                e.dxf.color, e.dxf.lineweight = 8, 13


def open_pattern(ms, sheet, boxes):
    """Tile joints, plank lines and ceiling-tile lines stop at the texts written over them."""
    if not boxes:
        return
    hole = unary_union([b.buffer(30, join_style='mitre') for b in boxes])
    for e in list(sheet.entities):
        if not e.is_alive or e.dxftype() != 'LINE' or e.dxf.layer not in PATTERN:
            continue
        line = LineString([xy(e.dxf.start), xy(e.dxf.end)])
        if not line.intersects(hole):
            continue
        rest = line.difference(hole)
        for part in getattr(rest, 'geoms', [rest]):
            if part.length > 30:
                a, b = part.coords[0], part.coords[-1]
                sheet.add(ms.add_line(a, b, dxfattribs=e.dxfattribs() | {'start': a, 'end': b, 'handle': None}))
        ms.delete_entity(e)


# ---------- texts ----------
def plain(name):
    return re.sub(r'[\s　]', '', name)


def spaced(name):
    return ' '.join(name) if len(name) == 2 else name


def room_names(sheet, board):
    """The room name (with its floor finish and level on the floor sheet) as one block in the clearest part of its room."""
    out, used = [], set()
    texts = sheet.texts(lambda e: e.dxftype() == 'TEXT' and e.dxf.layer == TX)
    for name, poly, seed in sheet.rooms:
        shape = Polygon(poly).buffer(0)
        own = [e for e in texts if id(e) not in used and shape.buffer(60).covers(point(e)) or marks.room(e) == name]
        title = next((e for e in own if plain(e.dxf.text) == plain(name)), None)
        if title is None:
            continue
        rows = [(title, spaced(plain(name)), 250)]
        rows += [(e, e.dxf.text, 150) for e in own if e is not title and marks.kind(e) == 'finish']
        used.update(id(e) for e, *_ in rows)
        mark = next((m for m in level_marks(sheet) if marks.room(m[0]) == name), None) if len(rows) > 1 else None
        out.append(name_label(sheet, board, shape, seed, rows, mark))
    return out


def point(e):
    align, p, _ = e.get_placement()
    return Point(p[0], p[1])


def finish_rows(text, h, width):
    """「1500×750地砖通铺」 in a narrow room: the size on one line, the material on the next."""
    m = re.match(r'([\d×.]+)(\D.*)', text)
    return [m[1], m[2]] if m and sum(run_length(c, h) for c in text) > width else [text]


def name_label(sheet, board, shape, seed, rows, mark):
    """A narrow room takes a smaller name rather than a wall or another text; a passage too narrow even for that, one turned upright."""
    inside = board.table(board.mask([list(shape.exterior.coords)]))
    sizes = [_name_size(sheet, shape, seed, rows, mark, inside, scale) for scale in (1, .8, .65)]
    upright = rows+([(mark[0], '标高 '+mark[0].dxf.text, 150)] if mark else [])                 # the symbol is wider than such a room: its figure in words
    sizes += [_name_size(sheet, shape, seed, upright, mark, inside, scale, turned=True) for scale in (1, .8, .65)]
    sizes[0].shapes, sizes[0].texts = sizes, [e for e, *_ in rows]+([mark[0]] if mark else [])
    return sizes[0]


def _name_size(sheet, shape, seed, rows, mark, inside, scale, turned=False):
    x0, y0, x1, y1 = shape.bounds
    parts, y = [], 0
    for e, text, h in rows:
        h = max(110, h*scale)
        for line in finish_rows(text, h, (y1-y0 if turned else x1-x0)-200) if e is not rows[0][0] else [text]:
            parts.append((e, line, h, y-h/2, sum(run_length(c, h) for c in line)))
            y -= h+max(60, h*.45)
    foot = y
    # rows go down the sheet; turned upright (read from the right) they go to the right
    boxes = [(-dy-h/2, -w/2, -dy+h/2, w/2) if turned else (-w/2, dy-h/2, w/2, dy+h/2) for _, _, h, dy, w in parts]
    if mark and not turned:
        boxes.append((-400, y-300, 400, y+20))
    left, low, right, high = (f(b[k] for b in boxes) for f, k in ((min, 0), (min, 1), (max, 2), (max, 3)))
    home = (seed[0], seed[1]+(0 if turned else 125))
    fits = right-left < x1-x0 and high-low < y1-y0
    spots = annotate.over((x0-left, y0-low, x1-right, y1-high), 60) if fits else [home]

    def put(x, y):
        done = set()
        for e, line, h, dy, _ in parts:
            t = e
            if id(e) in done:                                          # a second row of the same text
                t = e.copy()
                e.doc.modelspace().add_entity(t)
                sheet.add(t)
            done.add(id(e))
            t.dxf.text, t.dxf.height, t.dxf.rotation = line, h, 90 if turned else 0
            t.set_placement((x-dy, y) if turned else (x, y+dy), align=TA.MIDDLE_CENTER)
        if mark and turned:
            for e in mark[1:3]:
                if e is not None:
                    e.doc.modelspace().delete_entity(e)
        elif mark:
            move_mark(mark, x-250, y+foot-300)
    return Label(boxes, home, spots, put, inside=inside, pull=.012, rank=7, extra=(1-scale)*500+(200 if turned else 0)+(200 if turned and mark else 0))


def level_marks(sheet):
    """[(text, triangle, line, tip)] of the level symbols on a sheet."""
    tris = [e for e in sheet.entities if e.is_alive and e.dxftype() == 'LWPOLYLINE' and e.dxf.layer == LEVEL and len({tuple(map(round, p[:2])) for p in e.get_points()}) == 3]
    lines = [e for e in sheet.entities if e.is_alive and e.dxftype() == 'LINE' and e.dxf.layer == LEVEL]
    texts = sheet.texts(lambda e: e.dxf.layer == LEVEL)
    out = []
    for t in tris:
        pts = [p[:2] for p in t.get_points()]
        tip = min(pts, key=lambda p: p[1])
        near = lambda q: math.dist(q, tip)
        text = min(texts, key=lambda e: near(xy(e.dxf.insert)), default=None)
        line = min(lines, key=lambda e: near(xy(e.dxf.start)), default=None)
        if text is not None and near(xy(text.dxf.insert)) < 700:
            out.append((text, t, line, tip))
    return out


def move_mark(mark, x, y):
    text, tri, line, tip = mark
    for e in (text, tri, line):
        if e is not None:
            e.translate(x-tip[0], y-tip[1], 0)


def level_labels(sheet, board, zones):
    """A level mark may slide inside the ceiling area it belongs to; its tip never leaves it."""
    out = []
    for mark in level_marks(sheet):
        text, tri, line, tip = mark
        zone = zones(tip)
        xs = [p[0]-tip[0] for p in tri.get_points()]
        t = sheet_view.text_boxes(text)[0].box.bounds
        right = max([t[2]-tip[0]]+([line.dxf.start[0]-tip[0], line.dxf.end[0]-tip[0]] if line is not None else []))
        whole = (min(xs), 0, right, t[3]-tip[1])
        spots = annotate.around(tip, 1600, 80)
        inside = None
        if zone is not None:
            x0, y0, x1, y1 = zone.bounds
            spots = annotate.over((x0, y0, x1, y1), 25)
            safe = zone.buffer(-20)
            spots = spots[contains_xy(safe if not safe.is_empty else zone, spots)]
            inside = board.table(board.mask([list(g.exterior.coords) for g in getattr(zone, 'geoms', [zone])]))
        out.append(Label([whole], tip, spots if len(spots) else [tip], lambda x, y, m=mark: move_mark(m, x, y), inside=inside, pull=.01, rank=6, gap=15, texts=[text]))
    return out


def symbol_labels(ms, sheet, board):
    """Socket, switch, lamp and outlet texts: beside their symbol, on the room's side of the wall, with a leader when that is full."""
    out = []
    for e in sheet.texts(lambda e: e.dxftype() == 'TEXT' and marks.kind(e) == 'symbol'):
        a, n = marks.anchor(e)
        a = (sheet.near(a[0]), a[1])
        room = min((p for _, p, _ in sheet.rooms), key=lambda p: Polygon(p).distance(Point(a[0]+n[0]*150, a[1]+n[1]*150)), default=None)
        inside = board.table(board.mask([room])) if room else None
        name, _, height = e.dxf.text.rpartition(' ')
        shapes = [_symbol_text(ms, sheet, e, [e.dxf.text], a, n, inside, 0)]
        if re.fullmatch(r'H\d+', height):                                # where one line is too long for the spot: the height below the name
            shapes.append(_symbol_text(ms, sheet, e, [name, height], a, n, inside, 25))
        shapes[0].shapes, shapes[0].texts = shapes, [e]
        out.append(shapes[0])
    return out


def _symbol_text(ms, sheet, e, rows, a, n, inside, extra):
    size = e.dxf.height
    w, h = max(sum(run_length(c, size) for c in row) for row in rows), size+(len(rows)-1)*size*1.45
    spots = annotate.around((a[0]-w/2, a[1]-h/2), 1500, 50)
    away = annotate.beside(a, (0, 0, w, h), spots)
    side = (spots[:, 0]+w/2-a[0])*n[0]+(spots[:, 1]+h/2-a[1])*n[1]
    foot = (a[0]+n[0]*60, a[1]+n[1]*60)

    def lead(at):
        if annotate.distance((at[0], at[1], at[0]+w, at[1]+h), a) <= 330:
            return None
        return foot, annotate.nearest_on((at[0]-20, at[1]-20, at[0]+w+20, at[1]+h+20), foot)

    def put(x, y):
        for i, row in enumerate(rows):
            t = e if i == 0 else e.copy()
            if i:
                ms.add_entity(t)
                sheet.add(t)
            t.dxf.text = row
            t.set_placement((x, y+(len(rows)-1-i)*size*1.45), align=TA.LEFT)
        if line := lead((x, y)):
            sheet.add(ms.add_line(*line, dxfattribs={'layer': LEAD}))
    return Label([(0, 0, w, h)], (a[0]-w/2, a[1]-h/2), spots, put, inside=inside, pull=0, rank=2,
                 extra=extra+away*.05+(away > 330)*12+(side < 0)*25, lead=lead)


def dimension_rows(ms, sheet):
    """The dimensions inside the plan, taken off the sheet: they are drawn again once their numbers have a place."""
    rows = []
    for e in list(sheet.entities):
        if e.is_alive and e.dxftype() == 'DIMENSION' and e.dimtype in (0, 1):
            rows.append(dict(p0=xy(e.dxf.defpoint2), p1=xy(e.dxf.defpoint3), loc=xy(e.dxf.defpoint), h=round(e.dxf.get('angle', 0)) % 180 == 0,
                             layer=e.dxf.layer))
            ms.delete_entity(e)
    return rows


def number_labels(rows, sheet, board):
    """The number of a dimension: in the middle of its line when it fits there, else beside or beyond it, wherever it is clear."""
    out, rise, row = [], dims.GAP+dims.TEXT_H/2, dims.TEXT_H+dims.GAP
    rooms = [Polygon(geom.inner(p)).buffer(0) for _, p, _ in sheet.rooms]
    for d in rows:
        a = 0 if d['h'] else 1
        lo, hi = sorted((d['p0'][a], d['p1'][a]))
        at, up = d['loc'][1-a], 1 if d['h'] else -1
        w = len(dims.number(d))*dims.DIGIT*dims.TEXT_H
        slack = (hi-lo-w)/2-dims.GAP
        mid = (lo+hi)/2
        along = [(mid+k*slack, abs(k)*3) for k in (0, -.5, .5, -1, 1)] if slack >= 0 else [(mid, 8), (mid-w/2, 12), (mid+w/2, 12)]
        along += [(end+side*(w/2+90+out), (9 if slack < 0 else 40)+out*.05) for end, side in ((lo, -1), (hi, 1)) for out in (0, 100, 200)]
        across = [(up*rise, 0), (-up*rise, 5), (up*(rise+row), 14), (-up*(rise+row), 16)]
        spots, extra = [], []
        for u, c in along:
            for v, c2 in across:
                spots.append((u, at+v) if d['h'] else (at+v, u))
                extra.append(c+c2+(4 if slack < 0 and u == mid and abs(v) == rise else 0))
        middle = Point(*((mid, at) if d['h'] else (at, mid)))
        home = next((r for r in rooms if r.covers(middle)), None)                 # in the next room it would read as that room's size
        if home is not None:
            extra = [c+(0 if home.covers(Point(*p)) else 250) for c, p in zip(extra, spots)]
        half = (w/2, dims.TEXT_H/2) if d['h'] else (dims.TEXT_H/2, w/2)
        usual = (mid, at+up*rise) if d['h'] else (at+up*rise, mid)

        def put(x, y, d=d, usual=usual):
            d['text'] = None if math.dist((x, y), usual) < 1 else (x, y)
        out.append(Label([(-half[0], -half[1], half[0], half[1])], usual, spots, put, pull=0, rank=1, extra=np.array(extra), gap=0))
    return out


def off_walls(sheet):
    """Which spots of a label have no wall or window line running through its text (the measure of sheet_quality.crossing)."""
    walls = unary_union([LineString(p) for layer in ('0', '玻璃') for p in sheet.lines[layer] if len(p) > 1])

    def clear(shape, spots):
        x0, y0, x1, y1 = shape.boxes[0]
        inset = .12*min(dims.TEXT_H, y1-y0, x1-x0)
        cores = shapely.box(spots[:, 0]+x0+inset, spots[:, 1]+y0+inset, spots[:, 0]+x1-inset, spots[:, 1]+y1-inset)
        near = shapely.clip_by_rect(walls, *shapely.total_bounds(cores)) if not walls.is_empty else walls
        return shapely.length(shapely.intersection(near, cores)) <= .25*min(dims.TEXT_H, y1-y0, x1-x0)
    return clear


def furniture_labels(sheet, board):
    """The name of a cabinet stays in its cabinet; the name of a door stays by its door."""
    out = []
    boxes = [Polygon(p) for p in sheet.lines['家具外框'] if len(p) == 5 and p[0] == p[-1]]
    for e in sheet.texts(lambda e: e.dxftype() == 'TEXT' and e.dxf.layer == TX and e.dxf.height <= 130 and not marks.kind(e)):
        t = sheet_view.text_boxes(e)
        if not t or t[0].box.centroid.y < sheet.win[1]+4700:
            continue
        x0, y0, x1, y1 = t[0].box.bounds
        c, w, h = t[0].box.centroid, x1-x0, y1-y0
        own = min((b for b in boxes if b.buffer(5).covers(c) and b.area > 1.5*w*h), key=lambda b: b.area, default=None)
        home, inside = (c.x, c.y), None
        if own is not None:
            middle = own.centroid                                                 # beside it, but never through the wall into the next room
            room = next((p for _, p, _ in sheet.rooms if Polygon(p).buffer(10).covers(middle)), None)
            inside = board.table(board.mask([room])) if room else None
            marks.tag(e, 'piece', (middle.x, middle.y))
            a0, b0, a1, b1 = own.bounds
            free = annotate.around(home, 1100, 60)                            # a cabinet full of sink and hob: the name goes beside it
            spots, extra = free, 45+annotate.beside(home, (-w/2, -h/2, w/2, h/2), free)*.03
            if a1-a0 > w+60 and b1-b0 > h+60:
                own_spots = annotate.over((a0+w/2+30, b0+h/2+30, a1-w/2-30, b1-h/2-30), 60)
                spots, extra = np.concatenate([own_spots, free]), np.concatenate([np.zeros(len(own_spots)), extra])
        else:
            spots, extra = annotate.around(home, 900, 60), None

        def put(x, y, e=e, c=c):
            e.translate(x-c.x, y-c.y, 0)
        out.append(Label([(-w/2, -h/2, w/2, h/2)], home, spots, put, inside=inside, pull=.01, rank=4, extra=extra, texts=[e]))
    return out


def window_tags(sheet, board):
    """Window sizes on the survey sheet: a block beside its window, on the room side."""
    out, blocks = [], defaultdict(list)
    for e in sheet.texts(lambda e: marks.kind(e) == 'window'):
        blocks[marks.anchor(e)].append(e)
    for (a, n), rows in blocks.items():
        a = (sheet.near(a[0]), a[1])
        b = unary_union([r.box for e in rows for r in sheet_view.text_boxes(e)]).bounds
        w, h = b[2]-b[0], b[3]-b[1]
        spots = annotate.around((a[0]-w/2, a[1]-h/2), 2000, 60)
        away = annotate.beside(a, (0, 0, w, h), spots)
        if not any(Polygon(p).covers(Point(a[0]+n[0]*350, a[1]+n[1]*350)) for _, p, _ in sheet.rooms):
            n = (-n[0], -n[1])
        side = (spots[:, 0]+w/2-a[0])*n[0]+(spots[:, 1]+h/2-a[1])*n[1]
        out.append(Label([(0, 0, w, h)], (a[0]-w/2, a[1]-h/2), spots, lambda x, y, rows=rows, b=b: [e.translate(x-b[0], y-b[1], 0) for e in rows],
                         pull=0, rank=3, extra=away*.3+(side < 0)*30, texts=rows))
    return out


def ceiling_zones(sheet):
    """point -> the ceiling area it lies in: a closed frame inside a room, or the room without its frames."""
    rooms = [Polygon(p).buffer(0) for _, p, _ in sheet.rooms]
    frames = [Polygon(p) for p in sheet.lines[CEIL] if len(p) >= 5 and p[0] == p[-1]]

    def zone(p):
        at = Point(p[0], p[1]+30)
        inner = min((f for f in frames if f.covers(at)), key=lambda f: f.area, default=None)
        room = min((r for r in rooms if r.buffer(150).covers(at)), key=lambda r: r.area, default=None)
        if inner is not None:
            holes = [f for f in frames if f is not inner and inner.covers(f)]
            return inner.difference(unary_union(holes)) if holes else inner
        return room.difference(unary_union([f for f in frames if room.intersects(f)])) if room is not None else None
    return zone


def ink(sheet, win):
    board = annotate.Board(win)
    for layer, lines in sheet.lines.items():
        if layer in INK:
            board.lines(lines, INK[layer])
    board.lines([p for p in sheet.lines['地面铺贴'] if len(p) > 8], 20)                # the mark where tiling starts
    solid = [p for layer in ('家具外框', '家具内线') for p in sheet.lines[layer] if len(p) == 5 and p[0] == p[-1] and Polygon(p).area > 1.2e5]
    board.areas(solid, .12)
    rooms = board.mask([p for _, p, _ in sheet.rooms])
    if rooms.any():
        board.ink += (1-rooms)*1.5                                     # inside a wall or outside the flat is no place for a text
    return board


def finish_sheet(ms, sheet):
    place_title(sheet)
    place_notes(ms, sheet)
    window_symbols(ms, sheet)
    grey_doors(sheet)
    rows = dimension_rows(ms, sheet) if sheet.k else []                 # the chains round the survey plan are laid out already
    sheet.read()
    board = ink(sheet, sheet.win)
    for d in rows:
        board.lines([dims.line(d)], INK['A-DIMENSION'])
    names = room_names(sheet, board)
    joined = {id(m[0]) for m in level_marks(sheet) if marks.room(m[0])}
    labels = symbol_labels(ms, sheet, board)+window_tags(sheet, board)+furniture_labels(sheet, board)
    labels += [l for l, m in zip(level_labels(sheet, board, ceiling_zones(sheet)), level_marks(sheet)) if id(m[0]) not in joined]
    numbers = number_labels(rows, sheet, board)
    labels += names+numbers
    moving = {id(e) for l in labels for e in l.texts}
    board.fixed = [t.box.bounds for e in sheet_view.flat(x for x in sheet.entities if x.is_alive and id(x) not in moving and x.dxftype() in ('TEXT', 'MTEXT', 'DIMENSION'))
                   if e.dxftype() in ('TEXT', 'MTEXT') for t in sheet_view.text_boxes(e)]
    clear = off_walls(sheet)
    board.settle(labels, clear=lambda s, at: clear(s, at) if s.rank == 2 else np.ones(len(at), bool))
    crowded = {id(d) for d, l in zip(rows, numbers) if sheet.k == FURNITURE_SIZES and not clear(l.shape, np.array([l.at]))[0]}
    for d in rows:
        if id(d) not in crowded:                                               # a number no place can be found for only hides the wall
            sheet.add(dims.draw(ms, d))
    texts = [t.box for e in sheet_view.flat(x for x in sheet.entities if x.is_alive and x.dxftype() in ('TEXT', 'MTEXT', 'DIMENSION'))
             if e.dxftype() in ('TEXT', 'MTEXT') for t in sheet_view.text_boxes(e)]
    marks_ = [box(m[3][0]-150, m[3][1], m[3][0]+650, m[3][1]+170) for m in level_marks(sheet)]
    symbols = [Polygon(p) for p in sheet.lines['灯具点位'] if len(p) > 8 and p[0] == p[-1]]
    open_pattern(ms, sheet, texts+marks_+symbols)


def finish(path, win, rooms):
    """rooms: [(name, polygon, seed)] in survey coordinates."""
    doc = ezdxf.readfile(path)
    ms = doc.modelspace()
    style_layers(doc)
    frames = sorted({round(min(p[0] for p in e.get_points())) for e in ms.query('LWPOLYLINE[layer=="图框"]')})
    count = max([round((x-win[0])/D)+1 for x in frames] or [9])
    for sheet in split(doc, win, rooms, count):
        finish_sheet(ms, sheet)
    import fonts
    fonts.style(doc)
    doc.saveas(path)
    return count


def area_labels(sheet, board):
    """Name, area and perimeter of a room move together, clear of the swing of its door."""
    out, low = [], sheet.win[1]+5600
    for frame in sheet.lines['面积框']:
        room = Polygon(frame).buffer(0)
        rows = [t for e in sheet.texts(lambda e: e.dxf.layer == TX) for t in sheet_view.text_boxes(e) if t.box.centroid.y > low and room.covers(t.box.centroid)]
        if not rows:
            continue
        c = unary_union([t.box for t in rows]).envelope.centroid
        boxes = [(b[0]-c.x, b[1]-c.y, b[2]-c.x, b[3]-c.y) for b in (t.box.bounds for t in rows)]
        x0, y0, x1, y1 = room.bounds
        spots = np.concatenate([[[c.x, c.y]], annotate.over((x0-boxes[0][0], y0-min(b[1] for b in boxes), x1-boxes[0][2], y1-max(b[3] for b in boxes)), 60)])
        inside = board.table(board.mask([list(g.exterior.coords) for g in getattr(room, 'geoms', [room])]))
        out.append(Label(boxes, (c.x, c.y), spots, lambda x, y, rows=rows, c=c: [t.entity.translate(x-c.x, y-c.y, 0) for t in rows], inside=inside))
    return out


def finish_area(path, stage1, win):
    """The area sheet is a sheet like the others: walls, windows and doors under the room frames, title and notes in the frame."""
    from mep_sheets import plan_base
    doc = ezdxf.readfile(path)
    ms = doc.modelspace()
    plan_base(ms, stage1, win, ('0', '玻璃', 'yan dao', '门'))
    x0, y0, x1, y1 = win[0]+D, win[1], win[2]+D, win[3]
    if '图框' not in doc.layers:
        doc.layers.add('图框', color=7)
    ms.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True, dxfattribs={'layer': '图框'})
    for text, h in (('- 面积周长图 -', 400), ('比例 1:100　本图尺寸仅供参考，如有误按实际现场而定', 180)):
        ms.add_text(text, height=h, dxfattribs={'layer': TX, 'style': 'HZ', 'insert': ((x0+x1)/2, y0+800)})
    for e in ms.query('LWPOLYLINE[layer=="面积框"]'):                  # just inside the walls, or the wall line would hide it
        inside = Polygon([p[:2] for p in e.get_points('xy')]).buffer(-40, join_style='mitre')
        if inside.geom_type == 'Polygon' and not inside.is_empty:
            e.set_points(list(inside.exterior.coords)[:-1], format='xy')
    style_layers(doc)
    sheet = split(doc, win, [], 2)[1]
    place_title(sheet)
    place_notes(ms, sheet)
    window_symbols(ms, sheet)
    sheet.read()
    board = ink(sheet, sheet.win)
    board.settle(area_labels(sheet, board))
    import fonts
    fonts.style(doc)
    doc.saveas(path)
