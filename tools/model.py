"""One sheet window of a DXF (or dump) -> one JSON model of the drawing + a short text summary.

    .venv/bin/python tools/model.py out/X.dxf --win x0 y0 x1 y1 [--json 项目/X/model.json] [--all]

    import model
    M = model.build('out/X.dxf', win)     # dict, see below
    print(model.summary(M))

What is in the model (the method is written up in 知识/01「從線到物件」):
- walls / openings / rooms: plan.read (expanded block lines are left out of the walls: blocks are furniture, not walls)
- windows: an opening with glass / window-layer lines running along it inside the wall
- doors: an opening with an arc of radius ~ width centred on one end -> hinge end, which room it swings into
- furniture: lines on furniture layers (+ expanded block lines, + curves / diagonals on the wall layer) joined
  into pieces where they touch; each piece has a box, its room, cabinets (box + X = to ceiling, box + one
  diagonal = half height) and a guessed type with a confidence 0-1 (unknown is allowed)
- electrical: lights / switches / sockets (symbols on those layers, grouped like furniture), wires (lengths)
- texts: every text with position, layer and kind (room / elevation / number / label)
Every guess carries 'conf'; nothing here is the user's word.
"""
import argparse, json, math, re, time
from collections import defaultdict
import cad, layers, plan, furn, rules
from home_rules import RULES as HOME, named, uses
from rules import (RING_ROUND, RING_GAP, TOUCH_TOL, CURVE_NOISE, BOWL_MIN, BURNER, DRAIN_D,
                   DRUM_MIN, DRUM_ROUND, WASHER_SQUARE, WASHER_KNOB, PART_LONG, PART_SHORT_MIN, OUTLINE_FRAC,
                   HOB_RING_R, FRIDGE_END)

FURN_LY, LIGHT_LY, SWITCH_LY, SOCKET_LY = layers.FURN_ANY, layers.LIGHT, layers.SWITCH, layers.SOCKET   # layer-name rules: tools/layers.py
WIRE_LY, DOOR_LY, FRAME_LY, SKIP_LY = layers.WIRE, layers.DOOR, layers.FRAME, layers.NOT_FURN
CELL = rules.CELL_JOIN   # mm: lines closer than this are one piece

# type rules: (type, (long min, long max), (short min, short max), rooms, feature)
# rooms: the item only exists in such a room (wrong named room = rule skipped; no room name = capped at 0.45)
# feature (shape signature, see _shape): 'bowl' a curve cluster >= 200 x 300 (toilet bowl, tub, basin), 'nobowl' none,
# 'curve' any curve, 'burners' >= 2 curve clusters of 90-320 (gas rings), 'noburn' fewer, 'drain' a lone circle 70-150,
# 'cab' a cabinet box with an X, 'drum' a round curve >= 300 (washing machine), 'oblong' long side >= 1.4 x short side,
# 'tub' a bowl and no drum (mop sink), 'washer' a drum or a square with only small (< 120) curves (top view)
BEDRM, LIVING, DINING = HOME['groups']['sleeping'], ['living', 'living-dining'], ['dining', 'living-dining']
RULES = [
    ('bed',             (1850, 3200), (850, 2350),  BEDRM,                None),
    ('sofa',            (1700, 4200), (650, 1100),  LIVING + ['dining'],   None),
    ('sofa (L / with table)', (2000, 4500), (1400, 3000), LIVING,           None),
    ('coffee table',    (900, 1400),  (500, 800),   LIVING,                None),
    ('dining table',    rules.DINING_TOP_LONG, rules.DINING_TOP_SHORT,  DINING,                None),
    ('dining set',      (1500, 3000), (1200, 2400), DINING,                None),
    ('desk',            (1000, 2000), (480, 800),   ['study'] + BEDRM,      'oblong'),
    ('chair / stool',   (350, 700),   (350, 700),   [],                    None),
    ('nightstand',      (380, 650),   (350, 600),   BEDRM,                None),
    ('tv cabinet',      (1400, 3200), (300, 550),   LIVING + BEDRM,        None),
    ('toilet',          rules.TOILET_LONG, rules.TOILET_SHORT,   ['bathroom'],      'bowl'),
    ('basin',           (400, 1300),  (350, 650),   ['bathroom'],      'curve'),
    ('bathtub',         (1300, 1900), (650, 1000),  ['bathroom'],          'bowl'),
    ('shower',          (750, 1400),  (750, 1300),  ['bathroom'],          None),
    ('shower / wet area', (1400, 2300), (750, 1800), ['bathroom'],         'drain'),
    ('sink',            (500, 1100),  (380, 600),   ['kitchen'],          'noburn'),
    ('mop sink',        (400, 700),   (400, 650),   ['balcony'],          'tub'),     # a bowl, no drum
    ('stove',           (600, 950),   (350, 560),   ['kitchen'],          'burners'),
    ('fridge',          (600, 1000),  (580, 800),   ['kitchen'] + DINING,  None),
    ('washing machine', (550, 800),   (550, 720),   ['balcony', 'bathroom', 'laundry'],  'washer'),  # a drum (round >= 300), or a square box with only small details (top view: knobs, feet), no bowl
    ('kitchen counter', (1200, 6000), (500, 700),   ['kitchen'],          None),
    ('wardrobe',        (800, 6000),  (450, 700),   ['storage'] + BEDRM,   'cab'),
]
TEXT_TYPES = [('bed', '床'), ('sofa', '沙发|沙發'), ('dining table', '餐桌'), ('sideboard', '餐边柜|餐邊櫃'), ('desk', '书桌|書桌|写字|寫字'),
              ('wardrobe', '衣柜|衣櫃|衣帽'), ('bookcase', '书柜|書櫃|书架|書架'), ('toilet', '马桶|馬桶|座便|坐便'), ('basin', '台盆|洗手盆|面盆|洗脸|洗臉'),
              ('bathtub', '浴缸'), ('shower', '淋浴'), ('sink', '水槽|洗菜'), ('stove', '灶'), ('fridge', '冰箱'),
              ('washing machine', '洗衣机|洗衣機'), ('tv cabinet', '电视|電視'), ('chair / stool', '椅|凳')]


def _in(win, p): return win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3]


def _room_of(pt, rooms):
    for r in rooms:
        if plan._inside(pt, r['poly']): return r.get('name', '')
    return None


def _classification_room(pt, rooms):
    """An open region may have several designer labels; keep its identity but use all names as context."""
    for r in rooms:
        if plan._inside(pt, r['poly']):
            return ' / '.join(dict.fromkeys(n for n in [r.get('name', ''), *(r.get('names') or [])] if n))
    return ''


def _fixture_context(items, unnamed):
    """Independently recognised fixtures can supply kind context inside the SAME unnamed region.
    No nearest-room guesses, no renaming rooms, no propagation from weak fixture classifications.
    """
    clues = defaultdict(set)
    for f in items:
        kind = ('bath' if f['type'] == 'toilet' and f['shape'].get('squat') else
                'kitchen' if f['type'] == 'stove' and f['shape'].get('burners') else None)
        if kind and f['conf'] >= rules.FIXTURE_CONTEXT_CONF:
            for i, r in enumerate(unnamed):
                if r['area'] <= rules.FIXTURE_CONTEXT_MAX_AREA and plan._inside(f['centre'], r['poly']): clues[i].add(kind)
    for f in items:
        if f['room'] or f['conf'] >= 0.6 or f['type'] not in ('basin', 'sink'): continue
        kinds = {next(iter(clues[i])) for i, r in enumerate(unnamed) if len(clues[i]) == 1 and plan._inside(f['centre'], r['poly'])}
        if len(kinds) != 1: continue
        kind = next(iter(kinds)); shape = dict(f['shape'])
        shape.update(noburn=not shape.get('burners'), nobowl=not shape.get('bowl'))
        typ, conf, why = _guess(*f['size'], '卫生间' if kind == 'bath' else '厨房', shape, f['near_text'])
        if typ in ('basin', 'sink') and conf >= 0.6:
            f.update(type=typ, conf=conf, context_kind=kind,
                     why=why.replace('+room', '+same-region fixture context') + ' (我判斷的)')


def _dining_assemblies(items):
    """A plain rectangular table with at least two matched seats abutting each long side.
    Size alone cannot distinguish a table from a sofa; opposing repeated seats supply the evidence.
    """
    claimed = set()
    for t in items:
        if not uses(t.get('room_context') or t.get('room') or '') & set(DINING): continue
        if t['shape'].get('curve') or t['cabinet'] or t['why'] == 'text': continue
        L,S=t['size']
        if not (rules.DINING_TOP_LONG[0]<=L<=rules.DINING_TOP_LONG[1] and rules.DINING_TOP_SHORT[0]<=S<=rules.DINING_TOP_SHORT[1] and L>=1.4*S):continue
        ang=math.radians(t['angle']); points=[_rot(p,ang) for p in t['box']]
        x0,y0=min(p[0] for p in points),min(p[1] for p in points)
        x1,y1=max(p[0] for p in points),max(p[1] for p in points)
        swap=x1-x0<y1-y0
        if swap:x0,y0,x1,y1=y0,x0,y1,x1
        sides=[[],[]]
        for c in items:
            if c is t or id(c) in claimed or c['room'] != t['room'] or c['conf']>=.6 or c['cabinet'] or not (rules.DINING_SEAT_LONG[0]<=c['size'][0]<=rules.DINING_SEAT_LONG[1] and rules.DINING_SEAT_SHORT[0]<=c['size'][1]<=rules.DINING_SEAT_SHORT[1]):continue
            ps=[_rot(p,ang) for p in c['box']]
            if swap:ps=[(y,x) for x,y in ps]
            a,b,d,e=min(p[0] for p in ps),min(p[1] for p in ps),max(p[0] for p in ps),max(p[1] for p in ps)
            if a<x0-rules.CELL_JOIN or d>x1+rules.CELL_JOIN:continue
            k=0 if abs(e-y0)<=rules.CELL_JOIN else 1 if abs(b-y1)<=rules.CELL_JOIN else None
            if k is not None:sides[k].append((c,(a+d)/2,d-a,e-b))
        pairs=[];used=set()
        for c,x,w,h in sides[0]:
            mates=[v for v in sides[1] if id(v[0]) not in used and abs(x-v[1])<=rules.CELL_JOIN and abs(w-v[2])<=.1*w and abs(h-v[3])<=.1*h]
            if mates:
                q=min(mates,key=lambda v:abs(x-v[1]));pairs.extend([c,q[0]]);used.add(id(q[0]))
        if len(pairs)<4: continue
        pts=[_rot(p,ang) for c in [t,*pairs] for p in c['box']]
        a,b,d,e=min(p[0] for p in pts),min(p[1] for p in pts),max(p[0] for p in pts),max(p[1] for p in pts)
        t.update(type='dining set',conf=.9,why='table with opposing matched seats (我判斷的)',size=[round(max(d-a,e-b)),round(min(d-a,e-b))],box=[[round(v) for v in _rot(p,-ang)] for p in [(a,b),(d,b),(d,e),(a,e)]],centre=[round(v) for v in _rot(((a+d)/2,(b+e)/2),-ang)],n=t['n']+sum(c['n'] for c in pairs))
        t['shape']['dining_seats']=len(pairs)
        claimed.update(map(id,pairs))
        for c in pairs:c.update(type='part of dining set',conf=.5,why='opposing seat at table')
    return items


def _frac(v, lo, hi):
    """1 inside the range, falling to 0 at 25 % outside it"""
    if lo <= v <= hi: return 1.0
    d = (lo - v) / lo if v < lo else (v - hi) / hi
    return max(0.0, 1 - d / 0.25)


# ---------- grouping ----------
def _pieces(ents):
    """union-find: entities whose sample points share a CELL-grid cell are one piece"""
    par = list(range(len(ents)))

    def f(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    owner = {}
    for i, e in enumerate(ents):
        for x, y in furn._samples(e) or e.pts:
            k = (int(x // CELL), int(y // CELL))
            j = owner.setdefault(k, i)
            if j != i: par[f(i)] = f(j)
    G = defaultdict(list)
    for i in range(len(ents)): G[f(i)].append(ents[i])
    return list(G.values())


def _outline_pieces(ents, problems=None):
    """pieces by closed outlines (2026-10-27): furniture placed side by side touches (nightstand at the bed, a cabinet at the
    wardrobe), so 'touching = one piece' chained a whole bedroom into one. A closed polyline (150 .. FURN_MAX) that is not
    inside another one is a piece with everything inside its box; two outlines are never joined. The rest (pieces drawn
    as loose lines) still join by touching, among themselves only."""
    washers, ents = _washer_blocks(ents, problems)
    def bbox(e):
        P = furn._samples(e) or e.pts
        return (min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P)) if P else None
    closed = []
    for e in ents:
        if e.typ in ('LWPOLYLINE', 'POLYLINE') and len(e.pts) >= 4 and math.dist(e.pts[0], e.pts[-1]) < 1:
            b = bbox(e)
            if b and 150 <= max(b[2] - b[0], b[3] - b[1]) <= rules.FURN_MAX: closed.append((b, e))
    closed.sort(key=lambda t: -(t[0][2] - t[0][0]) * (t[0][3] - t[0][1]))
    inside = lambda b, o, tol=30: b[0] >= o[0] - tol and b[1] >= o[1] - tol and b[2] <= o[2] + tol and b[3] <= o[3] + tol
    tops = []
    for b, e in closed:
        if not any(inside(b, t) for t in tops): tops.append(b)
    groups = [[] for _ in tops]; rest = []
    for e in ents:
        b = bbox(e)
        k = min((i for i, t in enumerate(tops) if b and inside(b, t)), key=lambda i: (tops[i][2] - tops[i][0]) * (tops[i][3] - tops[i][1]), default=None)
        (groups[k] if k is not None else rest).append(e)
    return washers + [g for g in groups if g] + (_pieces(rest) if rest else [])


def _frame(es):
    """angle of the longest straight segment (mod 90): furniture is drawn square to itself"""
    best, ang = 0, 0.0
    for e in es:
        for a, b in e.segs:
            L = math.dist(a, b)
            if L > best: best, ang = L, math.atan2(b[1] - a[1], b[0] - a[0]) % (math.pi / 2)
    if ang > math.pi / 4: ang -= math.pi / 2
    return 0.0 if abs(ang) < math.radians(1) else ang


def _rot(p, ang):
    c, s = math.cos(-ang), math.sin(-ang); return (p[0] * c - p[1] * s, p[0] * s + p[1] * c)


def _cabinets(segs):
    """segs in the piece's own frame. A diagonal from corner to corner of a box whose sides are drawn
    (3 of 4, one may be the wall) is a cabinet: both diagonals = to ceiling, one = half height."""
    ax = [(a, b) for a, b in segs if abs(a[0] - b[0]) < 2 or abs(a[1] - b[1]) < 2]
    dg = [(a, b) for a, b in segs if abs(a[0] - b[0]) >= 150 and abs(a[1] - b[1]) >= 150]

    def cover(p, q):                  # fraction of side p-q (axis aligned) covered by axis segments
        h = abs(p[1] - q[1]) < 2; lo, hi = sorted((p[0], q[0]) if h else (p[1], q[1])); iv = []
        for a, b in ax:
            if h and abs(a[1] - b[1]) < 2 and abs(a[1] - p[1]) < 25: iv.append(sorted((a[0], b[0])))
            if not h and abs(a[0] - b[0]) < 2 and abs(a[0] - p[0]) < 25: iv.append(sorted((a[1], b[1])))
        tot, cur = 0, lo
        for s0, s1 in sorted(iv):
            s0, s1 = max(s0, cur), min(s1, hi)
            if s1 > s0: tot += s1 - s0; cur = s1
        return tot / (hi - lo) if hi > lo else 0
    out = []
    for a, b in dg:
        x0, x1 = sorted((a[0], b[0])); y0, y1 = sorted((a[1], b[1]))
        if any(abs(c['box'][0] - x0) < 30 and abs(c['box'][1] - y0) < 30 and abs(c['box'][2] - x1) < 30 and abs(c['box'][3] - y1) < 30 for c in out): continue
        C = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        sides = sum(cover(C[k], C[(k + 1) % 4]) >= 0.7 for k in range(4))
        if sides < 3: continue
        oth = (C[1], C[3]) if min(math.dist(a, C[0]), math.dist(b, C[0])) < 40 else (C[0], C[2])
        x = any(min(math.dist(p, oth[0]) + math.dist(q, oth[1]), math.dist(p, oth[1]) + math.dist(q, oth[0])) < 80 for p, q in dg)
        out.append({'box': (x0, y0, x1, y1), 'kind': 'full' if x else 'half', 'sides': sides})
    return out


def _roundish(e):
    """a circle drawn as a polyline (library pieces, exploded blocks): >= 8 vertices, all about the same distance from their middle"""
    P = [a for a, b in e.segs]
    if e.circles or (e.arcs and e.typ not in ('LWPOLYLINE', 'POLYLINE')) or len(P) < 8: return False
    if math.dist(e.segs[0][0], e.segs[-1][1]) > 2: return False  # an open chair-arm curl is not a complete ring
    cx, cy = sum(p[0] for p in P) / len(P), sum(p[1] for p in P) / len(P); R = [math.dist(p, (cx, cy)) for p in P]
    return min(R) > 20 and max(R) < 1.1 * min(R)


def _short_chains(es, maxlen=80):
    """circles drawn as many short loose lines (an exploded block): chain lines < maxlen that share ends (2);
    a chain of >= 8 whose points sit about the same distance from their middle -> its points"""
    S = [e.segs[0] for e in es if len(e.segs) == 1 and not e.circles and not e.arcs and math.dist(*e.segs[0]) < maxlen]
    key = lambda p: (round(p[0] / 2), round(p[1] / 2))
    par = list(range(len(S))); at = {}
    def f(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    for i, (a, b) in enumerate(S):
        for p in (a, b):
            k = key(p)
            if k in at: par[f(i)] = f(at[k])
            else: at[k] = i
    G = defaultdict(list)
    for i in range(len(S)): G[f(i)].append(i)
    out = []
    for g in G.values():
        if len(g) < 8: continue
        P = [p for i in g for p in S[i]]; cx, cy = sum(p[0] for p in P) / len(P), sum(p[1] for p in P) / len(P)
        R = [math.dist(p, (cx, cy)) for p in P]
        if min(R) > 20 and max(R) < 1.1 * min(R): out.append(P)
    return out


def _washer_size(L, S):
    _, (l0, l1), (s0, s1), _, _ = next(r for r in RULES if r[0] == 'washing machine')
    return l0 <= L <= l1 and s0 <= S <= s1


def _washer_panel(es, ang, box):
    """A lid and a separate control strip: knob(s) plus several buttons spread along one edge.
    A square with a bowl and a tap is not enough: it could be a basin.
    """
    w, h = box[2] - box[0], box[3] - box[1]; L, S = max(w, h), min(w, h)
    if not _washer_size(L, S) or L > WASHER_SQUARE * S: return False
    from shapely.geometry import LineString, Polygon
    from shapely.ops import polygonize
    lines = []
    for e in es:
        for p, q in e.segs:
            p, q = _rot(p, ang), _rot(q, ang)
            if abs(p[0] - q[0]) > rules.AXIS_TOL and abs(p[1] - q[1]) > rules.AXIS_TOL: continue
            p, q = tuple(round(v / rules.AXIS_TOL) * rules.AXIS_TOL for v in p), tuple(round(v / rules.AXIS_TOL) * rules.AXIS_TOL for v in q)
            if p != q: lines.append(LineString([p, q]))
    rects = set()
    for poly in polygonize(lines):
        for ring in [poly.exterior, *poly.interiors]:
            xs, ys = zip(*ring.coords); b = (min(xs), min(ys), max(xs), max(ys))
            area = (b[2] - b[0]) * (b[3] - b[1])
            if area > 0 and abs(Polygon(ring).area - area) <= rules.AXIS_TOL ** 2: rects.add(b)
    lids = [b for b in rects if min(b[2] - b[0], b[3] - b[1]) >= rules.WASHER_LID_MIN
            and rules.WASHER_LID_AREA[0] * w * h < (b[2] - b[0]) * (b[3] - b[1]) < rules.WASHER_LID_AREA[1] * w * h]
    buttons = [b for b in rects if rules.WASHER_BUTTON_MIN <= min(b[2] - b[0], b[3] - b[1]) and max(b[2] - b[0], b[3] - b[1]) <= WASHER_KNOB]
    knobs = [_rot((x, y), ang) for e in es for x, y, r in e.circles if rules.WASHER_KNOB_MIN <= 2 * r <= WASHER_KNOB]
    for lid in lids:
        for axis in (0, 1):
            for side in (0, 2):
                outside = lambda p: p[axis] < lid[axis] if side == 0 else p[axis] > lid[axis + 2]
                K = [p for p in knobs if outside(p)]
                B = [b for b in buttons if outside((b[0], b[1])) and outside((b[2], b[3]))]
                if K and len(B) >= rules.WASHER_PANEL_BUTTONS:
                    positions = [p[1 - axis] for p in K] + [(b[1 - axis] + b[3 - axis]) / 2 for b in B]
                    if max(positions) - min(positions) >= rules.WASHER_PANEL_SPAN * S: return True
    return False


def _symbol_signature(es, box):
    """Translation-independent primitive geometry and block definition, for overlapping copies."""
    point = lambda p: (round(p[0] - box[0], 1), round(p[1] - box[1], 1))
    return (tuple(sorted({e.blk or '' for e in es})), tuple(sorted(
        (e.typ, tuple(sorted(tuple(sorted((point(a), point(b)))) for a, b in e.segs)),
         tuple(sorted((point((x, y)), round(r, 1)) for x, y, r in e.circles)),
         tuple(sorted((point((x, y)), round(r, 1), round(a0, 5), round(a1, 5)) for x, y, r, a0, a1 in e.arcs))) for e in es)))


def _washer_blocks(ents, problems=None):
    """Keep positively identified washer blocks independent of loose counter lines.
    Other items retain geometry grouping. Near-identical overlapping copies count one footprint;
    the designer confirmed this duplicate-symbol pattern. Source DXF records are untouched.
    """
    by = defaultdict(list)
    for e in ents:
        if e.inst >= 0: by[e.inst].append(e)
    units, consumed = [], set()
    for inst, es in by.items():
        P = [p for e in es for p in (furn._samples(e) or e.pts)]
        if not P: continue
        world = (min(x for x, y in P), min(y for x, y in P), max(x for x, y in P), max(y for x, y in P))
        if max(world[2] - world[0], world[3] - world[1]) > rules.WASHER_BLOCK_EXTENT: continue
        ang = _frame(es); box = world
        if ang:
            R = [_rot(p, ang) for p in P]
            turned = (min(x for x, y in R), min(y for x, y in R), max(x for x, y in R), max(y for x, y in R))
            if (turned[2] - turned[0]) * (turned[3] - turned[1]) < 0.8 * (world[2] - world[0]) * (world[3] - world[1]): box = turned
            else: ang = 0.0
        L, S = sorted((box[2] - box[0], box[3] - box[1]), reverse=True)
        if not _washer_size(L, S): continue
        feat = _shape(es, ang, box)
        if not (feat['washer_panel'] or feat['washer_named']) or feat['burners'] or feat['squat']: continue
        consumed.add(inst); signature = _symbol_signature(es, world)
        for other, ob, osig in units:
            intersection = max(0, min(world[2], ob[2]) - max(world[0], ob[0])) * max(0, min(world[3], ob[3]) - max(world[1], ob[1]))
            area = min((world[2] - world[0]) * (world[3] - world[1]), (ob[2] - ob[0]) * (ob[3] - ob[1]))
            if signature == osig and intersection >= rules.SYMBOL_DUP_OVERLAP * area:
                if problems is not None: problems.append(f'DUPLICATE washer block instances {other[0].inst}/{inst}: count one footprint; source records retained')
                break
        else: units.append((es, world, signature))
    return [es for es, _, _ in units], [e for e in ents if e.inst not in consumed]



def _squat_pan(es, ang, box):
    """Paired footrest ridges beside a central bowl, with a small round drain at one end.
    This fixture has no seat/tank silhouette: treating every toilet as a seated WC lost squat pans.
    Size alone, a bowl alone, or a generic bathroom curve is not this evidence.
    """
    x0, y0, x1, y1 = box
    hv = 0 if x1 - x0 >= y1 - y0 else 1; sv = 1 - hv
    L, S = box[hv + 2] - box[hv], box[sv + 2] - box[sv]
    if not (rules.SQUAT_LONG[0] <= L <= rules.SQUAT_LONG[1] and rules.SQUAT_SHORT[0] <= S <= rules.SQUAT_SHORT[1]): return False
    rows = [[], []]
    for e in es:
        for a, b in e.segs:
            a, b = _rot(a, ang), _rot(b, ang)
            if abs(a[hv] - b[hv]) > rules.AXIS_TOL: continue
            lo, hi = sorted((a[sv], b[sv])); length = hi - lo
            if not rules.SQUAT_RIDGE_FRAC[0] * S <= length <= rules.SQUAT_RIDGE_FRAC[1] * S: continue
            side = 0 if hi <= box[sv] + S / 3 else 1 if lo >= box[sv + 2] - S / 3 else None
            if side is not None: rows[side].append((a[hv] + b[hv]) / 2)
    paired = {round(c / rules.AXIS_TOL) for c in rows[0] if any(abs(c - d) <= rules.AXIS_TOL for d in rows[1])}
    if len(paired) < rules.SQUAT_PAIRS or (max(paired) - min(paired)) * rules.AXIS_TOL < L / 5: return False
    holes = [(_rot((x, y), ang), 2 * r, 2 * r) for e in es for x, y, r in e.circles]
    for e in es:
        if e.typ != 'ELLIPSE' or not e.pts or math.dist(e.pts[0], e.pts[-1]) > rules.AXIS_TOL: continue
        P = [_rot(p, ang) for p in e.pts]
        b = (min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P))
        holes.append((((b[0] + b[2]) / 2, (b[1] + b[3]) / 2), b[2] - b[0], b[3] - b[1]))
    from shapely.geometry import LineString
    from shapely.ops import polygonize, unary_union
    segs = [LineString([_rot(a, ang), _rot(b, ang)]) for e in es for a, b in e.segs if a != b]
    for p in polygonize(unary_union(segs)) if segs else ():   # a drain drawn as polyline arcs, not a CIRCLE (新測試 2026-10-28)
        a, b, c, d = p.bounds
        if c - a <= rules.SQUAT_DRAIN_D[1] and p.area >= 0.7 * (c - a) * (d - b): holes.append((((a + c) / 2, (b + d) / 2), c - a, d - b))
    return any(rules.SQUAT_DRAIN_D[0] <= min(w, h) and max(w, h) <= rules.SQUAT_DRAIN_D[1]
               and max(w, h) <= RING_ROUND * min(w, h)
               and box[sv] + S / 3 <= c[sv] <= box[sv + 2] - S / 3
               and min(c[hv] - box[hv], box[hv + 2] - c[hv]) <= L / 3 for c, w, h in holes)


def _seated_pan(es, ang, box):
    """Independent seat toilet evidence: a terminal rectangular cistern and repeated concentric rim arcs.
    Requires several distinct curvature centres, not just two rounded chair arms (我判斷的).
    """
    cfg = rules.SEATED_PAN
    w,h=box[2]-box[0],box[3]-box[1];L,S=max(w,h),min(w,h)
    rule=next(r for r in RULES if r[0]=='toilet')
    if not(rule[1][0]<=L<=rule[1][1] and rule[2][0]<=S<=rule[2][1]):return False
    from shapely.geometry import LineString,Polygon
    from shapely.ops import polygonize,unary_union
    def own(p):
        x,y=_rot(p,ang);x-=box[0];y-=box[1]
        return (round(x,1),round(y,1)) if h>=w else (round(y,1),round(x,1))
    lines=[];arcs=[]
    for e in es:
        for a,b in e.segs:
            if own(a)!=own(b):lines.append(LineString([own(a),own(b)]))
        for x,y,r,a,b in e.arcs:
            da=(b-a)%(2*math.pi);n=max(2,math.ceil(r*da/cfg['curve_step']));P=[own((x+r*math.cos(a+da*k/n),y+r*math.sin(a+da*k/n))) for k in range(n+1)]
            if not e.segs:lines.append(LineString(P))
            if r>=cfg['curve_radius']*S:arcs.append((own((x,y)),r,a,b,P))
    if not lines:return False
    tanks=[]
    for p in polygonize(unary_union(lines)):
        a,b,c,d=p.bounds;bw,bh=c-a,d-b
        if bw<cfg['tank_width']*S or not cfg['tank_depth'][0]*L<=bh<=cfg['tank_depth'][1]*L:continue
        if Polygon(p.exterior).area<cfg['tank_fill']*bw*bh:continue
        if b<=cfg['tank_end']*L:tanks.append((b,d,1))
        elif d>=(1-cfg['tank_end'])*L:tanks.append((b,d,-1))
    polys=list(polygonize(unary_union(lines)))
    for lo,hi,sgn in tanks:                  # a cistern at one end and a closed oval bowl filling the rest: seat drawn with splines / bulges (新測試 2026-10-28)
        for p in polys:
            a,b,c,d=p.bounds;bw,bh=c-a,d-b
            if (hi-cfg['tank_join_tol']<=b<=hi+cfg['oval_gap']*L if sgn==1 else lo-cfg['oval_gap']*L<=d<=lo+cfg['tank_join_tol']) and bh>=cfg['oval_reach']*L and bh>=cfg['oval_long']*bw \
               and cfg['oval_fill'][0]*bw*bh<=p.area<=cfg['oval_fill'][1]*bw*bh:return True
    for lo,hi,sgn in tanks:
        pairs=[];centres=[]
        for i,(c,r,a,b,P) in enumerate(arcs):
            if not all(v>=hi-cfg['tank_join_tol'] if sgn==1 else v<=lo+cfg['tank_join_tol'] for u,v in P):continue
            for q,s,a2,b2,Q in arcs[i+1:]:
                if math.dist(c,q)>2*rules.AXIS_TOL or not cfg['rim_gap'][0]<=abs(r-s)<=cfg['rim_gap'][1]:continue
                diff=lambda x,y:abs((x-y+math.pi)%(2*math.pi)-math.pi)
                if diff(a,a2)>cfg['angle_tol'] or diff(b,b2)>cfg['angle_tol']:continue
                pairs+=P+Q
                if all(math.dist(c,p)>5*rules.AXIS_TOL for p in centres):centres.append(c)
        if len(centres)<cfg['rim_centres'] or not pairs:continue
        u0,v0=min(p[0] for p in pairs),min(p[1] for p in pairs);u1,v1=max(p[0] for p in pairs),max(p[1] for p in pairs)
        if u1-u0>=cfg['rim_span'][0]*S and v1-v0>=cfg['rim_span'][1]*L and (v1>=cfg['rim_reach']*L if sgn==1 else v0<=(1-cfg['rim_reach'])*L):return True
    return False


def _hanging_clothes(es,ang,box):
    """Paired rail plus repeated clipped clothes, including differently angled pieces (我判斷的)."""
    cfg=rules.HANGING_CLOTHES
    w,h=box[2]-box[0],box[3]-box[1];L,S=max(w,h),min(w,h)
    rule=next(r for r in RULES if r[0]=='wardrobe')
    if not(rule[1][0]<=L<=rule[1][1] and rule[2][0]<=S<=rule[2][1]):return False
    def own(p):
        x,y=_rot(p,ang);x-=box[0];y-=box[1]
        return (x,y) if h>=w else (y,x)
    segs=[(own(a),own(b)) for e in es for a,b in e.segs]
    rods=[]
    for a,b in segs:
        if abs(a[0]-b[0])<=rules.AXIS_TOL and abs(a[1]-b[1])>=cfg['rail_span']*L and abs((a[0]+b[0])/2-S/2)<=cfg['rail_centre']*S:
            rods.append(((a[0]+b[0])/2,min(a[1],b[1]),max(a[1],b[1])))
    for i,(x,lo,hi) in enumerate(rods):
        for q,ql,qh in rods[i+1:]:
            if not(cfg['rail_gap'][0]<=abs(x-q)<=cfg['rail_gap'][1] and abs(lo-ql)<=cfg['rail_end_tol'] and abs(hi-qh)<=cfg['rail_end_tol']):continue
            mid=(x+q)/2;garments=[]
            for e in es:
                if len(e.segs)!=4 or e.arcs or e.circles:continue
                P=[(own(a),own(b)) for a,b in e.segs]
                if any(math.dist(P[k][1],P[(k+1)%4][0])>rules.AXIS_TOL for k in range(4)):continue
                a,b=max(P,key=lambda s:math.dist(*s));length=math.dist(a,b)
                if not cfg['clothes_span'][0]*S<=length<=cfg['clothes_span'][1]*S:continue
                u=((b[0]-a[0])/length,(b[1]-a[1])/length)
                if u[0]<0:u=(-u[0],-u[1])
                if abs(u[1])>math.sin(math.radians(cfg['clothes_tilt'])):continue
                v=(-u[1],u[0]);pts=[p for s in P for p in s]
                proj=lambda p:(p[0]*u[0]+p[1]*u[1],p[0]*v[0]+p[1]*v[1])
                UV=[proj(p) for p in pts];u0,u1=min(p[0] for p in UV),max(p[0] for p in UV);v0,v1=min(p[1] for p in UV),max(p[1] for p in UV)
                if not cfg['clothes_depth'][0]<=v1-v0<=cfg['clothes_depth'][1]:continue
                if abs(sum(p[0] for p in pts)/len(pts)-mid)>cfg['clothes_centre']*S:continue
                cy=sum(p[1] for p in pts)/len(pts)
                if not lo<=cy<=hi:continue
                clips=[]
                for c,d in segs:
                    c,d=proj(c),proj(d);cl=abs(d[0]-c[0]);cv=(c[1]+d[1])/2
                    if abs(c[1]-d[1])>rules.AXIS_TOL or not cfg['clip_span'][0]*length<=cl<=cfg['clip_span'][1]*length:continue
                    if min(c[0],d[0])<u0+cfg['clip_inset']*length or max(c[0],d[0])>u1-cfg['clip_inset']*length:continue
                    if v0+rules.AXIS_TOL<cv<v1-rules.AXIS_TOL:clips.append(cv)
                if len({round(v,1) for v in clips})<cfg['clip_count']:continue
                if all(abs(cy-p[0])>cfg['clothes_gap'] for p in garments):garments.append((cy,math.atan2(u[1],u[0])))
            if len(garments)>=cfg['clothes_count'] and max(p[0] for p in garments)-min(p[0] for p in garments)>=cfg['clothes_spread']*L and max(p[1] for p in garments)-min(p[1] for p in garments)>=math.radians(cfg['angle_spread']):return True
    return False


def _shape(es, ang, box):
    """shape signature from the curves of a piece (in its own frame, box = its turned box): curves that touch (20)
    are one cluster; the curves >= 60 together give the bowl box"""
    x0, y0, x1, y1 = box; L, S = max(x1 - x0, y1 - y0), min(x1 - x0, y1 - y0); B = []
    for e in es:
        rnd = _roundish(e)
        if not (e.circles or e.arcs or e.typ in ('ELLIPSE', 'SPLINE') or rnd): continue
        P = [_rot(p, ang) for p in furn._samples(e) or e.pts]
        if P: B.append([min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P), rnd or bool(e.circles) and not e.segs and not e.arcs])
    for P in _short_chains(es):                # an exploded circle: short loose lines end to end
        P = [_rot(p, ang) for p in P]
        B.append([min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P), True])
    # Count complete round rings before merging. Rounded chair arms form several curve clusters too,
    # but they are not burner rings. The real hobs include 109 mm rings; centres remain distinct by >= 150 mm.
    cen = []
    for b in B:
        w_, h_ = b[2] - b[0], b[3] - b[1]
        if b[4] and BURNER[0] <= min(w_, h_) and max(w_, h_) <= BURNER[1] and max(w_, h_) <= RING_ROUND * min(w_, h_):
            c = ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)
            if all(math.dist(c, q) >= RING_GAP for q in cen): cen.append(c)
    ch = True
    while ch:                                  # merge touching boxes
        ch = False
        for i in range(len(B)):
            for j in range(i + 1, len(B)):
                p, q = B[i], B[j]
                if p[0] - TOUCH_TOL <= q[2] and q[0] - TOUCH_TOL <= p[2] and p[1] - TOUCH_TOL <= q[3] and q[1] - TOUCH_TOL <= p[3]:
                    B[i] = [min(p[0], q[0]), min(p[1], q[1]), max(p[2], q[2]), max(p[3], q[3]), p[4] and q[4]]; del B[j]; ch = True; break
            if ch: break
    sz = [(max(b[2] - b[0], b[3] - b[1]), min(b[2] - b[0], b[3] - b[1]), b[4]) for b in B]
    K = [b for b in B if max(b[2] - b[0], b[3] - b[1]) >= CURVE_NOISE]        # leave out taps, knobs, screws
    sb = (min(b[0] for b in K), min(b[1] for b in K), max(b[2] for b in K), max(b[3] for b in K)) if K else (0, 0, 0, 0)
    bw, bh = sb[2] - sb[0], sb[3] - sb[1]
    bowl = min(bw, bh) >= BOWL_MIN[0] and max(bw, bh) >= BOWL_MIN[1]                    # the curves together outline a bowl / tub
    burn = len(cen)
    nodrum = bool(B) and not any(mn >= DRUM_MIN and mx < DRUM_ROUND * mn for mx, mn, _ in sz)
    seated = burn < 2 and nodrum and _seated_pan(es, ang, box)
    named_washer = any(re.search(r'洗衣[机機]|xi[_ -]*yi[_ -]*ji|washing[_ -]*machine', e.blk or '', re.I) for e in es)
    return {'hanging': _hanging_clothes(es, ang, box), 'seated': seated, 'washer_panel': _washer_panel(es, ang, box), 'washer_named': named_washer,
            'squat': burn < 2 and _squat_pan(es, ang, box), 'curve': bool(B), 'bowl': bowl, 'nobowl': not bowl, 'burners': burn >= 2, 'noburn': burn < 2,
            'drain': any(c and DRAIN_D[0] <= mx <= DRAIN_D[1] for mx, mn, c in sz), 'drum': any(mn >= DRUM_MIN and mx < DRUM_ROUND * mn for mx, mn, _ in sz),
            'nodrum': nodrum,
            'oblong': L >= 1.4 * S, 'clusters': len(B),
            'tub': bowl and not any(mn >= DRUM_MIN and mx < DRUM_ROUND * mn for mx, mn, _ in sz),
            'washer': any(mn >= DRUM_MIN and mx < DRUM_ROUND * mn for mx, mn, _ in sz) or (not bowl and L < WASHER_SQUARE * S and bool(sz) and all(mx < WASHER_KNOB for mx, mn, _ in sz))}


def _guess(L, S, room, feat, near):
    for t, rx in TEXT_TYPES:
        if any(re.search(rx, s) for s in near): return t, 0.9, 'text'
    if _washer_size(L, S) and not feat.get('burners') and not feat.get('squat') and (feat.get('washer_panel') or feat.get('washer_named')):
        return 'washing machine', 0.9, 'washer control panel' if feat.get('washer_panel') else 'washer block label+size'
    if feat.get('squat'): return 'toilet', 0.9, 'paired footrests+end drain (squat pan)'
    if feat.get('seated'): return 'toilet', 0.9, 'nested seat rims+terminal cistern (我判斷的)'
    if feat.get('hanging'): return 'wardrobe', 0.9, 'paired rail+repeated clipped clothes (我判斷的)'
    best = ('unknown', 0.0, '')
    for t, (l0, l1), (s0, s1), rw, need in RULES:
        fs = max(_frac(L, l0, l1) * _frac(S, s0, s1), _frac(S, l0, l1) * _frac(L, s0, s1))   # either way round
        if fs == 0: continue
        if need and not feat.get(need): continue
        # Two distinct burner rings in a hob-sized outline identify the appliance even
        # when room detection failed. A room guess must not turn it into a basin.
        if t == 'stove' and fs == 1: return 'stove', 0.9, 'size+distinct burner rings'
        if t == 'toilet' and (L < 550 or L < 1.35 * S and feat.get('clusters', 0) < 2): continue   # a squat oval (basin 552x426) with one curve is not a toilet (bowl + tank)
        if rw and room and not uses(room) & set(rw): continue   # wrong room: a bed in a bathroom is not a bed
        fr = 1.0 if rw and room else 0.0
        c = 0.45 * fs + 0.35 * fr + (0.2 if need else 0.1)
        if rw and not room: c = min(c, 0.45)                  # no room name: only a guess
        if not rw: c = 0.45 * fs + 0.1                         # chairs: size only, never sure
        if c > best[1]: best = (t, round(c, 2), 'size' + ('+room' if fr else '') + ('+' + need if need else ''))
    # A designer's wash-zone caption can identify a vanity when room extraction misses an open nook.
    basin = next(r for r in RULES if r[0] == 'basin')
    if (best[1] < 0.6 and any(t.strip() in ('干区', '乾區', '洗漱区', '洗漱區') for t in near)
            and basin[1][0] <= L <= basin[1][1] and basin[2][0] <= S <= basin[2][1]
            and feat.get('curve') and feat.get('nodrum') and not feat.get('burners') and not feat.get('squat')):
        return 'basin', 0.9, 'dry wash zone label+basin-size+curve (我判斷的)'

    return best if best[1] >= 0.4 else ('unknown', best[1], best[2])


def _counter_parts(es, F, ang, box):
    """a kitchen counter drawn with the sink / hob outlines touching it is one piece: find the closed boxes inside it
    (350-1100, not the outline) and tell them apart by what lies in them -- 2+ round rings 90-320 = stove,
    a bowl (inner box or curves >= 200) = sink. Curves drawn apart from the outline (F) count too."""
    x0, y0, x1, y1 = box; out = []
    for e in es:
        if len(e.segs) != 4 or e.circles or e.arcs: continue
        P = [_rot(a, ang) for a, b in e.segs]
        if any(not (abs(p[0] - q[0]) < 2 or abs(p[1] - q[1]) < 2) for p, q in zip(P, P[1:] + P[:1])): continue
        b = (min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P))
        w, h = b[2] - b[0], b[3] - b[1]
        if not (PART_LONG[0] <= max(w, h) <= PART_LONG[1] and PART_SHORT_MIN <= min(w, h)) or (w >= OUTLINE_FRAC * (x1 - x0) and h >= OUTLINE_FRAC * (y1 - y0)): continue
        if any(all(abs(b[k] - o[1][k]) < 30 for k in range(4)) for o in out): continue
        inn = lambda q, t=20: b[0] - t <= q[0] <= b[2] + t and b[1] - t <= q[1] <= b[3] + t
        rings = [c for f in F for c in f.circles if inn(_rot(c[:2], ang))]
        # burner rings drawn as round polylines (a hob block) are rings, not a bowl -- since pieces go by outlines
        # (2026-10-27) they sit in the counter's group and read as a sink
        def ring(f):
            if not _roundish(f) or not all(inn(_rot(a, ang), -10) for a, _ in f.segs): return False
            xs = [p[0] for p, _ in f.segs]; return BURNER[0] <= max(xs) - min(xs) <= BURNER[1]
        prs = [f for f in es if f is not e and ring(f)]
        burn = sum(HOB_RING_R[0] <= c[2] <= HOB_RING_R[1] for c in rings) + len(prs)
        bowl = any(f is not e and f not in prs and len(f.segs) >= 4 and all(inn(_rot(a, ang), -10) for a, _ in f.segs) for f in es) or \
               any(f is not e and (f.arcs or f.typ in ('ELLIPSE', 'SPLINE')) and all(inn(_rot(q, ang)) for q in (furn._samples(f) or f.pts)) for f in F)
        if burn >= 2: out.append(('stove', b))
        elif bowl: out.append(('sink', b))
    # a sink / hob set on the counter as a block (rounded bowl, rings as polylines) is not one 4-line box: drop the
    # counter's own long lines (outline, diagonal), cut what is left into pieces and read each one's shape
    def long(e): return any(math.dist(a, b) >= PART_LONG[1] for a, b in e.segs)
    for g in _pieces([e for e in es if not long(e)]):
        P = [_rot(p, ang) for e in g for p in (furn._samples(e) or e.pts)]
        b = (min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P))
        w, h = b[2] - b[0], b[3] - b[1]
        if not (PART_LONG[0] <= max(w, h) <= PART_LONG[1] and PART_SHORT_MIN <= min(w, h)): continue
        if any(o[1][0] - 30 <= (b[0] + b[2]) / 2 <= o[1][2] + 30 and o[1][1] - 30 <= (b[1] + b[3]) / 2 <= o[1][3] + 30 for o in out): continue
        inb = lambda f: all(b[0] - 20 <= q[0] <= b[2] + 20 and b[1] - 20 <= q[1] <= b[3] + 20 for q in (_rot(p, ang) for p in (furn._samples(f) or f.pts)))
        ft = _shape(g + [f for f in F if f not in g and not long(f) and inb(f)], ang, b)     # rings drawn apart count too
        def nested(g):                             # a bowl drawn as a box inside the piece, closed or as 4 loose lines (company sink 798x431, 2026-10-20)
            H, V = [], []
            for e in g:
                for a, c in e.segs:
                    a, c = _rot(a, ang), _rot(c, ang)
                    if not all(b[0] + 10 < q[0] < b[2] - 10 and b[1] + 10 < q[1] < b[3] - 10 for q in (a, c)): continue
                    if abs(a[1] - c[1]) < 2: H.append((min(a[0], c[0]), max(a[0], c[0]), a[1]))
                    elif abs(a[0] - c[0]) < 2: V.append((min(a[1], c[1]), max(a[1], c[1]), a[0]))
            return any(h2[2] - h1[2] >= 200 and h1[1] - h1[0] >= 200 and
                       sum(abs(v[0] - h1[2]) < 5 and abs(v[1] - h2[2]) < 5 for v in V) >= 2
                       for h1 in H for h2 in H if abs(h1[0] - h2[0]) < 5 and abs(h1[1] - h2[1]) < 5)
        if ft['burners']: out.append(('stove', b))
        elif ft['bowl'] or ft['clusters'] >= 4 and not ft['burners'] or nested(g): out.append(('sink', b))
        elif FRIDGE_END[0] <= min(w, h) and max(w, h) <= FRIDGE_END[1]: out.append(('fridge', b))   # deeper than a 600 counter: a fridge set at its end (a dishwasher stays inside)
    return out


def _inside_box(i, g, tol=30):
    xs = [p[0] for p in g['box']]; ys = [p[1] for p in g['box']]
    return all(min(xs) - tol <= p[0] <= max(xs) + tol and min(ys) - tol <= p[1] <= max(ys) + tol for p in i['box'])


def _merge(groups):
    """pieces one tool cut apart: a piece inside another (30) joins it when the outer one is small (<= 1300:
    a toilet and its tank, a hob and its rings) or nearly the same box (a cabinet outline and its inner lines)"""
    def box(es):
        P = [p for e in es for p in (furn._samples(e) or e.pts)]
        return (min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P))
    G = [[es, box(es)] for es in groups]
    G.sort(key=lambda g: -(g[1][2] - g[1][0]) * (g[1][3] - g[1][1]))
    out = []
    for es, b in G:
        ar = (b[2] - b[0]) * (b[3] - b[1])
        for o in out:
            ob = o[1]; oa = (ob[2] - ob[0]) * (ob[3] - ob[1])
            if b[0] >= ob[0] - 30 and b[1] >= ob[1] - 30 and b[2] <= ob[2] + 30 and b[3] <= ob[3] + 30 and \
               (max(ob[2] - ob[0], ob[3] - ob[1]) <= 1300 or ar >= 0.6 * oa):
                o[0] = o[0] + es; break
        else: out.append([es, b])
    return [o[0] for o in out]


def _labelled_outlines(E):
    """A furniture label INSIDE a closed rectangular frame, with a matching physical footprint.
    Such a frame is furniture even when its author put it on a door/window layer (我判斷的).
    A label beside a real window or a furniture word in an electrical note is not enough.
    """
    labels=[e for e in E if e.text and e.pts and len(e.text)<=16 and not re.search('插座|开关|開關|定位|尺寸|标高|標高',e.text)]
    out=set()
    for e in E:
        if e.typ not in ('LWPOLYLINE','POLYLINE') or e.arcs or e.circles or len(e.pts)<4 or math.dist(e.pts[0],e.pts[-1])>1:continue
        ang=_frame([e]);P=[_rot(p,ang) for p in e.pts]
        box=min(p[0] for p in P),min(p[1] for p in P),max(p[0] for p in P),max(p[1] for p in P)
        L,S=sorted((box[2]-box[0],box[3]-box[1]),reverse=True)
        if L>rules.FURN_MAX or S<150:continue
        corners=[(box[0],box[1]),(box[2],box[1]),(box[2],box[3]),(box[0],box[3])]
        if not all(any(math.dist(p,c)<2 for c in corners) for p in P):continue
        for label in labels:
            p=_rot(label.pts[0],ang)
            if not (box[0]<=p[0]<=box[2] and box[1]<=p[1]<=box[3]):continue
            typ=next((t for t,rx in TEXT_TYPES if re.search(rx,label.text)),None)
            rule=next((r for r in RULES if r[0]==typ),None)
            if rule and rule[1][0]<=L<=rule[1][1] and rule[2][0]<=S<=rule[2][1]:out.add(id(e));break
    return out


def _window_fixtures(Ew):
    """A layer is only a hint: compact hob blocks can be inserted on a door/window layer.
    Reject a hob by its size and two burner rings, independently of block names and room guesses.
    Inspect the complete instance: the rings do not touch the outline. Whole-plan blocks are not fixtures.
    """
    instances = {e.inst for e in Ew if e.inst >= 0 and re.search(r'窗|玻璃|glass|window|chuang', e.layer, re.I)}
    by = defaultdict(list)
    for e in Ew:
        if e.inst in instances and not e.text and e.typ not in ('INSERT', 'DIMENSION'):
            by[e.inst].append(e)
    bad = set()
    _, (l0, l1), (s0, s1), _, _ = next(r for r in RULES if r[0] == 'stove')
    for inst, es in by.items():
        P = [p for e in es for p in (furn._samples(e) or e.pts)]
        if not P: continue
        box = (min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P))
        L, S = sorted((box[2] - box[0], box[3] - box[1]), reverse=True)
        if l0 <= L <= l1 and s0 <= S <= s1 and _shape(es, 0, box)['burners']:
            bad.add(inst)
    return bad


def _supported_windows(windows, walls):
    """Check the whole connected frame, including a bay's returns, against the wall jambs.
    Testing each pane separately discarded the front of bay windows (its ends meet side panes).
    A furniture edge floating inside a room has no wall at both ends of the complete frame.
    """
    par = list(range(len(windows)))
    def root(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    for i, w in enumerate(windows):
        a = w['box']
        for j, v in enumerate(windows[:i]):
            b = v['box']
            if a[0] <= b[2] + CELL and b[0] <= a[2] + CELL and a[1] <= b[3] + CELL and b[1] <= a[3] + CELL:
                par[root(i)] = root(j)
    groups = defaultdict(list)
    for i, w in enumerate(windows): groups[root(i)].append(w['box'])
    def distance(p, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]; ll = dx * dx + dy * dy
        t = min(1, max(0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll)) if ll else 0
        return math.dist(p, (a[0] + t * dx, a[1] + t * dy))
    good = set()
    # A window-like layer name plus two loose lines is ambiguous (the designer confirmed
    # the WINDOW-layer pairs in the company sheets are auxiliary lines). Establish the
    # layer's meaning from actual glazing or window blocks in this sheet first.
    glazing_layers = {ly for w in windows if w['_glazing'] for ly in w['layers']}
    for k, boxes in groups.items():
        b = (min(a[0] for a in boxes), min(a[1] for a in boxes), max(a[2] for a in boxes), max(a[3] for a in boxes))
        hv = 0 if b[2] - b[0] >= b[3] - b[1] else 1
        corners = [(b[0], b[1]), (b[0], b[3]), (b[2], b[1]), (b[2], b[3])]
        # Half the largest wall thickness: either glass face may meet the jamb.
        # A frame plan.read found from the lines is already known to be closed at both ends, by a wall or by the divider of
        # a door-and-window unit; only glass-layer lines need the wall jambs checked here.
        if any(w['_inferred'] for i, w in enumerate(windows) if root(i) == k) or \
           all(any(distance(p, a, c) <= rules.WALL_T[1] / 2 for p in corners if p[hv] == b[hv + side] for a, c in walls) for side in (0, 2)):
            good.add(k)
            # A connected front and returns supply the missing frame evidence for a bay.
            if len({a[2] - a[0] >= a[3] - a[1] for a in boxes}) > 1:
                glazing_layers.update(ly for i, w in enumerate(windows) if root(i) == k for ly in w['layers'])
    return [w for i, w in enumerate(windows) if root(i) in good and glazing_layers.intersection(w['layers'])]



def _windows(Ew, rooms, walls=None, excluded=()):
    """Two or more parallel glass/window-layer lines, excluding geometrically identified fixture blocks."""
    fixtures = _window_fixtures(Ew)
    G = [(a, b, e) for e in Ew if id(e) not in excluded and e.inst not in fixtures and re.search(r'窗|玻璃|glass|window|chuang', e.layer, re.I)       # window blocks too (天正 $WINLIB2D, 2026-10-27)
         for a, b in e.segs if math.dist(a, b) >= 300 and (abs(a[0] - b[0]) < 2 or abs(a[1] - b[1]) < 2)]
    out = []
    for hv in (0, 1):                                  # 0: horizontal lines (run along x)
        S = [(min(a[hv], b[hv]), max(a[hv], b[hv]), a[1 - hv], e) for a, b, e in G if (abs(a[1] - b[1]) < 2) == (hv == 0)]
        S.sort(key=lambda t: t[2]); used = set()
        for i, (s0, s1, c, _) in enumerate(S):
            if i in used: continue
            grp = [i]
            for j in range(i + 1, len(S)):
                t0, t1, c2, _ = S[j]
                if c2 - c > 300: break
                if j not in used and min(s1, t1) - max(s0, t0) >= 0.5 * min(s1 - s0, t1 - t0): grp.append(j)
            if len(grp) < 2: continue
            used |= set(grp)
            lo, hi = min(S[k][0] for k in grp), max(S[k][1] for k in grp); c0, c1 = S[grp[0]][2], max(S[k][2] for k in grp)
            box = (lo, c0, hi, c1) if hv == 0 else (c0, lo, c1, hi)
            m = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2); d = (c1 - c0) / 2 + 300
            side = [_room_of((m[0], m[1] + s) if hv == 0 else (m[0] + s, m[1]), rooms) for s in (d, -d)]
            # Distinct glass rails or an explicit window-block identity validate the layer;
            # duplicate collinear lines do not supply extra glass evidence.
            glazing = len({round(S[k][2]) for k in grp}) >= 3 or any(
                re.search(r'窗|window|winlib|win2d|chuang', S[k][3].blk or '', re.I) or
                S[k][3].handle == 'inferred-window' for k in grp)  # plan already verified three evenly spaced wall-layer rails
            out.append({'box': [round(v) for v in box], 'width': round(hi - lo), 'lines': len(grp), 'rooms': side, 'opening': None,
                        'layers': sorted({S[k][3].layer for k in grp}), '_glazing': glazing,
                        '_inferred': any(S[k][3].handle == 'inferred-window' for k in grp)})
    out = _supported_windows(out, walls) if walls is not None else out
    for w in out: w.pop('_glazing'); w.pop('_inferred')
    return out


def inferred_glass(P):
    """the two outer lines of every window frame plan.read found from the lines themselves, as glass-layer entities for
    _windows. As deep as the frame was drawn (P['window_depths']): a fixed 80 mm made every such window a thin strip in the
    middle of a 240 wall, while a window on a window layer was measured at its real depth (2026-11-15)"""
    glass = []
    for (a, b), depth in zip(P.get('inferred_windows', []), P.get('window_depths') or [80] * len(P.get('inferred_windows', []))):
        hz = abs(a[1] - b[1]) < 1
        for off in (-depth / 2, depth / 2):
            e = cad.Ent('LINE', '玻璃', 'BL', 'inferred-window')
            e.segs = [((a[0], a[1] + off), (b[0], b[1] + off))] if hz else [((a[0] + off, a[1]), (b[0] + off, b[1]))]
            e.pts = list(e.segs[0]); glass.append(e)
    return glass


def curtains(M, off=100, over=100):
    """curtain lines for the windows of dry rooms: [(room, (a, b), normal into the room)] -- `off` in from the room's
    wall face (inside a 200 curtain box), `over` past each end of the window"""
    out = []
    for w in M['windows']:
        x0, y0, x1, y1 = w['box']; hz = (x1 - x0) >= (y1 - y0)
        for k, rm in enumerate(w['rooms']):
            if not rm or named(rm, 'wet'): continue                # wet rooms and balconies: blinds / nothing (我判斷的)
            sg = 1 if k == 0 else -1; r = next((r for r in M['rooms'] if r['name'] == rm), None)
            if not r: continue
            edge = (y1 if sg > 0 else y0) if hz else (x1 if sg > 0 else x0); lo, hi = (x0, x1) if hz else (y0, y1); face = None
            for a, b in zip(r['poly'], r['poly'][1:] + r['poly'][:1]):   # the room's wall face in front of the window
                if hz and abs(a[1] - b[1]) < 1 and min(a[0], b[0]) < hi and max(a[0], b[0]) > lo: c = a[1]
                elif not hz and abs(a[0] - b[0]) < 1 and min(a[1], b[1]) < hi and max(a[1], b[1]) > lo: c = a[0]
                else: continue
                if 0 <= (c - edge) * sg <= 600 and (face is None or (c - edge) * sg < (face - edge) * sg): face = c
            if face is None: continue
            c = face + sg * off; P = r['poly']
            rlo, rhi = (min(q[0] for q in P), max(q[0] for q in P)) if hz else (min(q[1] for q in P), max(q[1] for q in P))
            lo, hi = max(lo - over, rlo + 20), min(hi + over, rhi - 20)            # stay inside the room
            out.append((rm, ((lo, c), (hi, c)) if hz else ((c, lo), (c, hi)), (0, sg) if hz else (sg, 0)))
    # a wide opening (>= 1500) from a dry room onto a balcony is a glass door: curtain on the room side
    for o in M['openings']:
        a, b = o['a'], o['b']
        if o['width'] < 1500 or (abs(a[0] - b[0]) > 1 and abs(a[1] - b[1]) > 1): continue
        hz = abs(a[1] - b[1]) < 1; m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        for sg in (1, -1):
            rm = _room_of((m[0], m[1] + sg * 400) if hz else (m[0] + sg * 400, m[1]), M['rooms'])
            ot = _room_of((m[0], m[1] - sg * 400) if hz else (m[0] - sg * 400, m[1]), M['rooms'])
            if rm and ot and not named(rm, 'wet') and named(ot, 'balcony'):
                c = (m[1] if hz else m[0]) + sg * (off + 100)
                lo, hi = sorted((a[0], b[0]) if hz else (a[1], b[1]))
                out.append((rm, ((lo, c), (hi, c)) if hz else ((c, lo), (c, hi)), (0, sg) if hz else (sg, 0)))
    return out


# ---------- main ----------
def build(src, win, all_walls=False):
    t0 = time.time()
    E = src if isinstance(src, list) else cad.load(src)
    Ew = [e for e in E if e.pts and _in(win, e.pts[0])]
    # block lines are furniture, not walls -- except on window / glass layers: windows are often blocks (天正 $WINLIB2D, 公司標準 2026-10-27)
    wb = plan.window_blocks(Ew)
    spans = plan.door_spans(Ew)                     # a threshold or door frame across a doorway is not a wall, whatever its layer
    # texts stay whatever they are in: a room name or area label can be a block attribute (a room tag), and without it every name was guessed (2026-11-10)
    P = plan.read_sheet(E if all_walls else [e for e in E if (e.handle != '-' or e.typ == 'INSERT' or e.text or plan.BARRIER.search(e.layer) or e.inst in wb)
                                             and not (e.pts and _in(win, e.pts[0]) and plan.in_doorway(e, spans))], win, ev_src=E)   # no names: borrowed from the same base; evidence (fixtures) from everything
    if not all_walls and not P['wall_layers']:      # the whole base drawing is a block (精工的平面圖, 2026-10-27): walls are block lines too
        P = plan.read_sheet(E, win); P['problems'].insert(0, 'WALLS IN BLOCKS: no wall lines outside blocks, read the block lines as well')
    WL = set(P['wall_layers']); rooms = P['rooms'] + [dict(u, name='') for u in P['unnamed']]
    arcs = [(e.layer, a) for e in Ew for a in e.arcs]

    # windows and doors on the openings
    glass = inferred_glass(P)
    labelled = _labelled_outlines(Ew)
    windows = _windows(Ew + glass, rooms, P['walls'], excluded=labelled)
    doors, door_arcs = [], set()
    for k, o in enumerate(P['openings']):
        a, b, w = o['a'], o['b'], o['width']
        if not plan.opening_is_clear(o, P['walls']): continue
        m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2); u = ((b[0] - a[0]) / (w or 1), (b[1] - a[1]) / (w or 1)); n = (-u[1], u[0])
        side = [_room_of((m[0] + n[0] * s, m[1] + n[1] * s), rooms) for s in (300, -300)]
        win_here = [x for x in windows if x['box'][0] - 150 <= m[0] <= x['box'][2] + 150 and x['box'][1] - 150 <= m[1] <= x['box'][3] + 150]
        if win_here:
            for x in win_here: x['opening'] = k
            continue
        hits = []
        for i, (ly, (x, y, r, a0, a1)) in enumerate(arcs):
            for end, oth in ((a, b), (b, a)):
                if math.dist((x, y), end) < 120 and (abs(r - w) < 150 or abs(r - w / 2) < 100):
                    am = (a0 + ((a1 - a0) % (2 * math.pi)) / 2)
                    tip = (x + r * math.cos(am), y + r * math.sin(am))
                    hits.append((i, end, r, tip))
        d = {'opening': k, 'a': a, 'b': b, 'width': w, 'rooms': side}
        if o.get('sliding'):
            d.update(leaf='sliding', conf=0.9, why='supported frame + stacked panels (我判斷的)')
        elif hits:
            ends = {tuple(h[1]) for h in hits}
            i, end, r, tip = hits[0]; door_arcs |= {h[0] for h in hits}
            sgn = (tip[0] - m[0]) * n[0] + (tip[1] - m[1]) * n[1]
            d.update(leaf='double' if len(ends) == 2 else 'single', hinge=[round(v) for v in end],
                     swings_into=side[0] if sgn > 0 else side[1], conf=0.8)
        elif o['width'] <= 1100: d.update(leaf='no arc', conf=0.3)     # doorway or a door drawn without its swing
        else: continue                                                 # wide opening: a passage, not a door
        doors.append(d)

    # texts
    texts = []
    rnames = {r['name'] for r in P['rooms']}
    for e in Ew:
        if not e.text: continue
        t = re.sub(r'\\P|{[^}]*}|\s', '', e.text)
        if not t: continue
        kind = 'room' if t in rnames else 'elevation' if re.fullmatch(r'[±+-]?\d+\.\d{2,3}', t) or re.search(r'标高|標高', e.layer) else \
               'number' if re.fullmatch(r'[\d.,xX×*/HhWwDd=+-]+', t) else 'label'
        texts.append({'text': t, 'kind': kind, 'layer': e.layer, 'pos': [round(v) for v in e.pts[0]], 'h': round(e.h)})
    labels = [t for t in texts if t['kind'] == 'label']

    # furniture
    door_arc_ents = set()
    for e in Ew:
        for a in e.arcs:
            if any(arcs[i][1] is a for i in door_arcs): door_arc_ents.add(id(e))
    ext = {}                                         # each block instance's extent: a block bigger than any furniture is a drawing, not a piece
    for e in Ew:
        if e.inst >= 0 and e.pts:
            x = ext.setdefault(e.inst, [1e18, 1e18, -1e18, -1e18])
            for p in e.pts: x[0] = min(x[0], p[0]); x[1] = min(x[1], p[1]); x[2] = max(x[2], p[0]); x[3] = max(x[3], p[1])
    big_block = lambda e: e.inst in ext and max(ext[e.inst][2] - ext[e.inst][0], ext[e.inst][3] - ext[e.inst][1]) > rules.FURN_MAX
    fixtures = _window_fixtures(Ew)  # already identified as hobs by geometry, not by their (possibly wrong) layer
    drawn_furn = plan._furniture_runs(Ew)
    def is_furn(e):
        if e.typ in ('TEXT', 'MTEXT', 'DIMENSION', 'INSERT', 'HATCH') or id(e) in door_arc_ents: return False
        if FRAME_LY.search(e.layer): return False            # the title frame is a block too: it swallowed the whole plan as one 'bed' (新块, 2026-10-27)
        if e.inst in fixtures: return True                  # a hob on a door/window layer is still an appliance
        if e.handle == '-' and SKIP_LY.search(e.layer) and not FURN_LY.search(e.layer): return False   # block lines on dimension / text / window layers are not furniture either
        if e.handle == '-' and DOOR_LY.search(e.layer) and not FURN_LY.search(e.layer): return False   # door leaves are blocks: as furniture they joined the wardrobe beside a door to the bed (新块, 2026-10-27)
        if e.handle == '-' and e.layer in WL and not FURN_LY.search(e.layer) and big_block(e):   # a whole plan drawn as one block (精工): its walls are block lines too
            return bool(e.circles or e.arcs or e.typ in ('ELLIPSE', 'SPLINE') or
                        any(5 < math.degrees(math.atan2(abs(b[1] - a[1]), abs(b[0] - a[0]) + 1e-9)) < 85 for a, b in e.segs))
        if e.handle == '-' and not (LIGHT_LY.search(e.layer) or SWITCH_LY.search(e.layer) or SOCKET_LY.search(e.layer) or WIRE_LY.search(e.layer)): return True
        if SKIP_LY.search(e.layer) or LIGHT_LY.search(e.layer) or SWITCH_LY.search(e.layer) or WIRE_LY.search(e.layer): return False
        if SOCKET_LY.search(e.layer) and not FURN_LY.search(e.layer): return False
        if e.handle == '-': return True                      # block lines take the insert's layer: a furniture block on a door layer is still furniture
        if FURN_LY.search(e.layer): return True
        if e.layer in WL:                          # wall layer: only things a wall never is (curves, diagonals), or an exploded furniture block
            if id(e) in drawn_furn: return True     # (plan._furniture_runs, 国瑞府 次卧的床 2026-10-28: left out of walls, but nobody took it as furniture)
            return bool(e.circles or e.arcs or e.typ in ('ELLIPSE', 'SPLINE') or
                        any(5 < math.degrees(math.atan2(abs(b[1] - a[1]), abs(b[0] - a[0]) + 1e-9)) < 85 for a, b in e.segs))
        return False
    F = [e for e in Ew if id(e) in labelled or is_furn(e)]
    items = []
    strips = []
    for es in _merge(_outline_pieces(F, P['problems'])):
        pts = [p for e in es for p in (furn._samples(e) or e.pts)]
        bb = lambda R: (min(p[0] for p in R), min(p[1] for p in R), max(p[0] for p in R), max(p[1] for p in R))
        x0, y0, x1, y1 = bb(pts); ang = _frame(es)
        if ang:                                    # turned only when the turned box is clearly tighter (round tables, chairs set at 45° stay square)
            R = [_rot(p, ang) for p in pts]; r = bb(R)
            if (r[2] - r[0]) * (r[3] - r[1]) < 0.8 * (x1 - x0) * (y1 - y0): x0, y0, x1, y1 = r
            else: ang = 0.0
        if max(x1 - x0, y1 - y0) < 150: continue                       # hatch dots, marks
        if max(x1 - x0, y1 - y0) > rules.FURN_MAX: continue            # bigger than any furniture: outlines, frames, merged clutter (2026-10-27)
        corners = [_rot(p, -ang) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        c = _rot(((x0 + x1) / 2, (y0 + y1) / 2), -ang)
        room = _room_of(c, rooms)
        segs = [(_rot(a, ang), _rot(b, ang)) for e in es for a, b in e.segs]
        cabs = _cabinets(segs)
        L, S = max(x1 - x0, y1 - y0), min(x1 - x0, y1 - y0)
        if S < 150:                                            # door leaf, threshold, sill, worktop edge: not furniture
            strips.append({'size': [round(L), round(S)], 'centre': [round(v) for v in c], 'room': room}); continue
        feat = _shape(es, ang, (x0, y0, x1, y1)); feat['cab'] = any(k['kind'] == 'full' for k in cabs)
        near = [t['text'] for t in labels if x0 - 300 <= _rot(t['pos'], ang)[0] <= x1 + 300 and y0 - 300 <= _rot(t['pos'], ang)[1] <= y1 + 300]
        ca = defaultdict(float)
        for k in cabs: ca[k['kind']] += (k['box'][2] - k['box'][0]) * (k['box'][3] - k['box'][1])
        cab = (max(ca, key=ca.get) if sum(ca.values()) > 0.75 * L * S else 'part') if cabs else None   # 'part': cabinets inside a bigger group
        room_context = _classification_room(c, rooms)
        typ, conf, why = _guess(L, S, room_context, feat, near)
        if L > 2400 and typ == 'bed': why += ' (with nightstands)'
        if typ == 'unknown' and cab == 'part': why = (why + ' ' if why else '') + 'has cabinet boxes inside (walk-in wardrobe? cabinet run?)'
        if cab in ('full', 'half') and typ not in ('wardrobe', 'fridge', 'washing machine', 'kitchen counter', 'tv cabinet', 'sideboard', 'bookcase'):
            typ, conf, why = ('wardrobe' if cab == 'full' and room and named(room, 'storage', 'sleeping') else
                              'tall cabinet' if cab == 'full' else 'low cabinet'), 0.6, 'box+' + ('X' if cab == 'full' else 'diagonal')
        if room and 'kitchen' in uses(room) and L >= 1200 and typ in ('unknown', 'kitchen counter', 'low cabinet'):
            subs = _counter_parts(es, F, ang, (x0, y0, x1, y1))
            if subs or typ == 'unknown': typ, conf, why = 'kitchen counter', 0.6, 'cabinet run in a kitchen' + (' with ' + '+'.join(t for t, _ in subs) if subs else '')
            for t, sb in subs:
                cs = [_rot(p, -ang) for p in ((sb[0], sb[1]), (sb[2], sb[1]), (sb[2], sb[3]), (sb[0], sb[3]))]
                items.append({'type': t, 'conf': 0.7, 'why': 'drawn inside the counter (' + {'stove': 'burners', 'sink': 'bowl'}.get(t, 'deeper than the counter') + ')', 'room': room,
                              'size': [round(max(sb[2] - sb[0], sb[3] - sb[1])), round(min(sb[2] - sb[0], sb[3] - sb[1]))], 'angle': round(math.degrees(ang), 1),
                              'centre': [round(v) for v in _rot(((sb[0] + sb[2]) / 2, (sb[1] + sb[3]) / 2), -ang)], 'box': [[round(v) for v in p] for p in cs],
                              'cabinet': None, 'shape': {}, 'cabinets': [], 'layers': [], 'n': 0, 'near_text': []})
        items.append({'type': typ, 'conf': conf, 'why': why, 'room': room, 'room_context': room_context, 'size': [round(L), round(S)],
                      'angle': round(math.degrees(ang), 1), 'centre': [round(v) for v in c], 'box': [[round(v) for v in p] for p in corners],
                      'cabinet': cab, 'shape': {k: v for k, v in feat.items() if v and k not in ('nobowl', 'noburn')}, 'cabinets': [{'kind': k['kind'], 'box': [[round(v) for v in _rot(p, -ang)] for p in ((k['box'][0], k['box'][1]), (k['box'][2], k['box'][3]))]} for k in cabs],
                      'layers': sorted({e.layer for e in es}), 'n': len(es), 'near_text': near})

    # one toilet per bathroom: beside a toilet with drawn evidence (seat rims + cistern, squat pan), a second 'toilet'
    # resting on size alone and basin-sized is the basin -- the two sizes overlap (新測試 2026-10-28: 598x430 basin read as a toilet)
    basin_rule = next(r for r in RULES if r[0] == 'basin')
    for i in items:
        if i['type'] != 'toilet' or not i['why'].startswith('size') or not i.get('room_context'): continue
        sure = [j for j in items if j is not i and j['type'] == 'toilet' and j.get('room_context') == i['room_context'] and not j['why'].startswith('size')]
        if sure and basin_rule[1][0] <= i['size'][0] <= basin_rule[1][1] and basin_rule[2][0] <= i['size'][1] <= basin_rule[2][1] and i['shape'].get('curve'):
            i.update(type='basin', why=i['why'] + ', room already has a drawn toilet')

    # loose curves inside a stove / sink found in a counter (burner rings drawn apart) belong to it
    subs = [i for i in items if i['why'].startswith('drawn inside the counter')]
    for i in items:
        if i['type'] == 'unknown' and any(_inside_box(i, g) for g in subs): i.update(type='part of ' + next(g for g in subs if _inside_box(i, g))['type'], conf=0.5)

    # a piece inside a group's box (sofa group, dining set, bed) is part of that group; a coffee table needs a sofa
    G = [i for i in items if i['type'] in ('sofa (L / with table)', 'dining set', 'bed') and i['conf'] >= 0.6]
    for i in items:
        g = next((g for g in G if g is not i and _inside_box(i, g)), None)
        pair = (i['type'], g['type'].split(' ')[0]) if g else None   # pillows inside a plain bed (<= 2400) are not nightstands
        if g and pair not in (('coffee table', 'sofa'), ('chair / stool', 'dining')) and not (pair == ('nightstand', 'bed') and g['size'][0] > 2400):
            i.update(type='part of ' + g['type'].split(' (')[0], conf=0.5, why=i['why'] + ' inside group')
        elif i['type'] == 'coffee table' and not any(j['type'].startswith('sofa') and math.dist(i['centre'], j['centre']) < 2500 for j in items):
            i.update(type='unknown', conf=0.3, why=i['why'] + ', no sofa near')

    _fixture_context(items, P['unnamed'])
    _dining_assemblies(items)

    # electrical / lighting
    elec = {'lights': [], 'switches': [], 'sockets': [], 'wires': {}}
    for key, rx in (('lights', LIGHT_LY), ('switches', SWITCH_LY), ('sockets', SOCKET_LY)):
        es = [e for e in Ew if rx.search(e.layer) and not WIRE_LY.search(e.layer) and not FURN_LY.search(e.layer) and e.typ not in ('TEXT', 'MTEXT', 'DIMENSION')]
        if key == 'lights': es = [e for e in es if e.circles or e.typ == 'INSERT' or e.handle == '-' or re.search('灯|燈|light|deng', e.layer, re.I)]
        for g in _pieces([e for e in es if e.typ != 'INSERT']):
            pts = [p for e in g for p in (furn._samples(e) or e.pts)]
            w = max(p[0] for p in pts) - min(p[0] for p in pts); h = max(p[1] for p in pts) - min(p[1] for p in pts)
            if max(w, h) > 1200: continue                              # a ceiling line, not a symbol
            c = ((max(p[0] for p in pts) + min(p[0] for p in pts)) / 2, (max(p[1] for p in pts) + min(p[1] for p in pts)) / 2)
            elec[key].append({'pos': [round(v) for v in c], 'size': [round(w), round(h)], 'layer': g[0].layer, 'room': _room_of(c, rooms)})
        for e in es:
            if e.typ == 'INSERT': elec[key].append({'pos': [round(v) for v in e.pts[0]], 'block': e.block, 'layer': e.layer, 'room': _room_of(e.pts[0], rooms)})
    for e in Ew:
        if WIRE_LY.search(e.layer):
            elec['wires'][e.layer] = elec['wires'].get(e.layer, 0) + sum(math.dist(a, b) for a, b in e.segs) + sum(r * ((a1 - a0) % (2 * math.pi)) for _, _, r, a0, a1 in e.arcs)
    elec['wires'] = {k: round(v) for k, v in elec['wires'].items()}

    return {'win': list(win), 'seconds': round(time.time() - t0, 1), 'wall_layers': P['wall_layers'], 'names_from': P['names_from'], 'wall_reference': P.get('wall_reference'), 'name_evidence': P.get('name_evidence', []),
            'rooms': [{k: r[k] for k in ('name', 'names', 'area', 'perim', 'poly')} for r in P['rooms']], 'unnamed': P['unnamed'],
            'openings': P['openings'], 'splits': P['splits'], 'problems': [p for p in P['problems'] if not p.startswith('UNPAIRED')],
            'unpaired_ends': sum(p.startswith('UNPAIRED') for p in P['problems']),
            'doors': doors, 'windows': windows, 'furniture': items, 'strips': strips, 'electrical': elec, 'texts': texts,
            'furniture_layers': sorted({l for i in items for l in i['layers']})}


def summary(M, maxl=40):
    L = []
    rs = sorted(M['rooms'], key=lambda r: -r['area'])
    L.append(f"rooms {len(rs)}: " + ', '.join(f"{r['name']} {r['area']}" for r in rs))
    if M.get('names_from'): L.append(f"  room names borrowed from the sheet at x {M['names_from']['from_win'][0]} (walls line up {M['names_from']['match']:.0%})")
    L.append(f"openings {len(M['openings'])}  windows {len(M['windows'])}  doors {len(M['doors'])} "
             f"({sum(d.get('leaf') == 'no arc' for d in M['doors'])} without arc)  unpaired wall ends {M['unpaired_ends']}")
    F = M['furniture']; cnt = defaultdict(int)
    for i in F: cnt[i['type']] += 1
    L.append(f"furniture pieces {len(F)} (+ {len(M['strips'])} thin strips left out): " + ', '.join(f"{k} {v}" for k, v in sorted(cnt.items(), key=lambda kv: -kv[1])))
    cab = defaultdict(int)
    for i in F:
        for c in i['cabinets']: cab[c['kind']] += 1
    L.append(f"cabinet boxes: to-ceiling (X) {cab['full']}, half-height (one diagonal) {cab['half']}")
    E = M['electrical']
    L.append(f"electrical: lights {len(E['lights'])}, switches {len(E['switches'])}, sockets {len(E['sockets'])}, wires {E['wires'] or 'none'}")
    tk = defaultdict(int)
    for t in M['texts']: tk[t['kind']] += 1
    L.append('texts: ' + ', '.join(f'{k} {v}' for k, v in tk.items()))
    L.append('by room (sure >= 0.6):')
    by = defaultdict(list)
    for i in F:
        if i['type'] != 'unknown' and i['conf'] >= 0.6: by[i['room'] or '?'].append(i['type'])
    for r, ts in sorted(by.items()): L.append(f"  {r}: " + ', '.join(sorted(ts)))
    unc = sorted([i for i in F if i['conf'] < 0.6 and max(i['size']) >= 400 and not i['why'].startswith('box+') and not i['type'].startswith('part of')], key=lambda i: -i['size'][0] * i['size'][1])
    L.append(f"uncertain (conf < 0.6, >= 400 mm; cabinets, group parts left out): {len(unc)}")
    for p in M['problems'][:4]: L.append('  ! ' + p[:110])
    room_left = maxl - len(L) - 1
    for i in unc[:max(0, room_left)]:
        L.append(f"  ? {i['type']} {i['conf']} {i['size'][0]}x{i['size'][1]} @{i['centre'][0]},{i['centre'][1]} {i['room'] or '-'} {i['why']}")
    L.append(f"({M['seconds']} s)")
    return '\n'.join(L[:maxl])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('src'); ap.add_argument('--win', type=float, nargs=4, required=True); ap.add_argument('--json')
    ap.add_argument('--all-walls', action='store_true', help='let expanded block lines count as walls (plan.py default)')
    a = ap.parse_args()
    M = build(a.src, a.win, a.all_walls)
    print(summary(M))
    if a.json:
        json.dump(M, open(a.json, 'w', encoding='utf-8'), ensure_ascii=False, indent=0); print('->', a.json)


if __name__ == '__main__':
    main()
