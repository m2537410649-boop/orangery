"""Ceiling levels + sizes (天花高度和尺寸標注) without AutoCAD: a ceiling sheet window of a DXF -> one elevation
symbol per ceiling zone and the fewest size chains per room, written as a DXF preview and as a LISP job
(same calls feed both, like gen_furn_dims.py). Method: 知识/卡/天花吊顶.md「标高与尺寸规则」.

    .venv/bin/python tools/gen_ceil_dims.py out/x.dxf --win X0 Y0 X1 Y1 --out out/x_cd.dxf --job dxm_x_cd [--png out/x_cd.png]

Steps:
1. rooms: plan.read_sheet (a ceiling sheet borrows the room names from the sheet with the same base).
2. zones: cells inside the rooms, cut by the ceiling-layer lines and by the room outlines (not by open-plan
   split lines) -> connected regions. Width (twice the deepest inscribed distance) < SLOT = light slot / shadow
   gap; < STRIP = curtain box or narrow band: no symbol of their own. A region mostly covered by a to-ceiling
   cabinet (furniture X / diagonal spanning it) gets nothing either.
3. symbols: existing ones (triangle polyline + text on the elevation layer) are matched by their tip; a zone
   without one gets a new symbol copied from the existing shape, level = the zone's own text says 原顶 ->
   the highest level on the sheet, otherwise 待定 (reported, my judgement).
4. dims: per room and direction, scan lines across the room; chain = wall face, every ceiling edge it crosses,
   wall face. Light-slot pairs keep the outer line. Greedy: the scan covering most still-undimensioned edges
   first, at most 2 chains per direction. A chain symmetric about the room (same first/last gap, <= 20) drops
   the two wall gaps and becomes a note 「…造型居中」.
Dim layer / style and the elevation layer / shape are read from the drawing.
"""
import argparse, collections, math, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import numpy as np
from dxf import ezdxf
import geom
from gen_furn_dims import Dims, Out, _inpoly

RES, SLOT, STRIP, MIN_AREA = 20, 120, 320, 0.25      # mm, mm, mm, m2
LEVEL = re.compile(r'^\s*[±+-]?\d+\.\d{2,3}\s*$')


# ---------- reading ----------
def read(path, win, ceil_layer, elev_layer, furn_layers):
    import cad
    E = [e for e in cad.load(path) if e.pts and cad.inwin(e, win)]
    C = [s for e in E if e.layer == ceil_layer for s in e.segs]
    tiles = {s for e in E if e.layer == ceil_layer and e.typ == 'LINE' for s in e.segs}      # tile joints are single lines; ceiling shapes are polylines
    circ = [c for e in E if e.layer == ceil_layer for c in e.circles]
    arcs = [a for e in E if e.layer == ceil_layer for a in e.arcs]
    # elevation symbols: triangle (closed 3-pt polyline) + nearest level text above it
    tris = [e for e in E if e.layer == elev_layer and e.typ == 'LWPOLYLINE' and len({tuple(map(round, p)) for p in e.pts}) == 3]
    txt = [e for e in E if e.layer == elev_layer and e.typ in ('TEXT', 'MTEXT') and LEVEL.match(e.text or '')]
    syms, used = [], set()
    for t in tris:
        P = list({tuple(p) for p in t.pts}); tip = min(P, key=lambda p: p[1])
        top = max(p[1] for p in P); hw = (max(p[0] for p in P) - min(p[0] for p in P)) / 2
        best = min(((math.hypot(x.pts[0][0] - tip[0], x.pts[0][1] - top), k) for k, x in enumerate(txt) if k not in used), default=(1e9, None))
        k = best[1] if best[0] < 600 else None
        if k is not None: used.add(k)
        syms.append(dict(tip=tip, level=txt[k].text.strip() if k is not None else None, hw=hw, ht=top - tip[1],
                         txt_dx=(txt[k].pts[0][0] - tip[0]) if k is not None else -hw + 20, txt_dy=(txt[k].pts[0][1] - top) if k is not None else 35,
                         txt_h=txt[k].h if k is not None else 100))
    lines_ = [e for e in E if e.layer == elev_layer and e.typ == 'LINE']
    tail = 850
    if syms and lines_:
        s0 = syms[0]; tail = max((abs(b[0] - a[0]) for e in lines_ for a, b in e.segs if abs(a[1] - (s0['tip'][1] + s0['ht'])) < 2 and abs(min(a[0], b[0]) - (s0['tip'][0] - s0['hw'])) < 2), default=850)
    orphan = [x.text for k, x in enumerate(txt) if k not in used]
    T = [e for e in E if e.typ in ('TEXT', 'MTEXT') and e.text]
    F = [s for e in E if e.layer in furn_layers for s in e.segs]
    return dict(C=C, tiles=tiles, circ=circ, arcs=arcs, syms=syms, tail=tail, orphan=orphan, texts=T, furn=F)


def dim_style(path, win, layer):
    doc = ezdxf.readfile(path); c = collections.Counter()
    for e in doc.modelspace().query('DIMENSION'):
        p = e.dxf.defpoint
        if win[0] < p.x < win[2] and win[1] < p.y < win[3]: c[(e.dxf.layer, e.dxf.dimstyle)] += 1
    return c.most_common(1)[0][0] if c else (layer, None)


# ---------- raster ----------
class Grid:
    def __init__(self, rooms):
        xs = [p[0] for r in rooms for p in r['poly']]; ys = [p[1] for r in rooms for p in r['poly']]
        self.x0, self.y0 = min(xs) - 2 * RES, min(ys) - 2 * RES
        self.w, self.h = int((max(xs) - self.x0) / RES) + 3, int((max(ys) - self.y0) / RES) + 3
        self.room = np.full((self.h, self.w), -1, np.int16)
        cx = self.x0 + (np.arange(self.w) + 0.5) * RES
        for k, r in enumerate(rooms):
            P = r['poly']
            for j in range(self.h):
                y = self.y0 + (j + 0.5) * RES; X = []
                for (a, b), (c, d) in zip(P, P[1:] + P[:1]):
                    if (b > y) != (d > y): X.append(a + (y - b) * (c - a) / (d - b))
                X.sort()
                for u, v in zip(X[::2], X[1::2]): self.room[j, (cx > u) & (cx < v)] = k
        self.bar = np.zeros((self.h, self.w), bool)

    def cell(self, x, y): return int((y - self.y0) // RES), int((x - self.x0) // RES)
    def xy(self, j, i): return self.x0 + (i + 0.5) * RES, self.y0 + (j + 0.5) * RES

    def seg(self, a, b):
        L = math.hypot(b[0] - a[0], b[1] - a[1]); k = max(2, int(L / (RES / 2)) + 1)
        for t in np.linspace(0, 1, k):
            j, i = self.cell(a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
            if 0 <= j < self.h and 0 <= i < self.w: self.bar[j, i] = True

    def label(self):
        free = (self.room >= 0) & ~self.bar
        lab = np.full(free.shape, -1, np.int32); nz = 0
        for j0, i0 in zip(*np.nonzero(free)):
            if lab[j0, i0] >= 0: continue
            st = [(j0, i0)]; lab[j0, i0] = nz
            while st:
                j, i = st.pop()
                for jj, ii in ((j + 1, i), (j - 1, i), (j, i + 1), (j, i - 1)):
                    if 0 <= jj < self.h and 0 <= ii < self.w and free[jj, ii] and lab[jj, ii] < 0:
                        lab[jj, ii] = nz; st.append((jj, ii))
            nz += 1
        return lab, nz


def _depth(m):
    """4-neighbour erosion depth of every cell of a boolean mask"""
    d = np.zeros(m.shape, np.int16); cur = m.copy(); k = 0
    while cur.any():
        k += 1; d[cur] = k
        nx = cur.copy()
        nx[1:, :] &= cur[:-1, :]; nx[:-1, :] &= cur[1:, :]; nx[:, 1:] &= cur[:, :-1]; nx[:, :-1] &= cur[:, 1:]
        nx[0, :] = nx[-1, :] = nx[:, 0] = nx[:, -1] = False
        cur = nx
    return d


def zones(P, R):
    rooms = P['rooms']; g = Grid(rooms)
    split = [tuple(map(tuple, s)) for s in P.get('splits', [])]
    def on_split(a, b):
        for (c, d) in split:
            if abs(a[0] - b[0]) < 1 and abs(c[0] - d[0]) < 1 and abs(a[0] - c[0]) < 40: return True
            if abs(a[1] - b[1]) < 1 and abs(c[1] - d[1]) < 1 and abs(a[1] - c[1]) < 40: return True
        return False
    for r in rooms:
        Q = r['poly']
        for a, b in zip(Q, Q[1:] + Q[:1]):
            if not on_split(a, b): g.seg(a, b)
    for a, b in R['C']: g.seg(a, b)
    for x, y, r in R['circ']:
        k = max(24, int(2 * math.pi * r / RES))
        for t in range(k): g.seg((x + r * math.cos(2 * math.pi * t / k), y + r * math.sin(2 * math.pi * t / k)),
                                 (x + r * math.cos(2 * math.pi * (t + 1) / k), y + r * math.sin(2 * math.pi * (t + 1) / k)))
    for x, y, r, a0, a1 in R['arcs']:
        a1 = a1 if a1 > a0 else a1 + 360; k = max(8, int(math.radians(a1 - a0) * r / RES))
        A = [math.radians(a0 + (a1 - a0) * t / k) for t in range(k + 1)]
        for u, v in zip(A, A[1:]): g.seg((x + r * math.cos(u), y + r * math.sin(u)), (x + r * math.cos(v), y + r * math.sin(v)))
    lab, nz = g.label()
    Z = []
    for z in range(nz):
        J, I = np.nonzero(lab == z)
        area = len(J) * RES * RES / 1e6
        if area < 0.02: continue
        j0, j1, i0, i1 = J.min(), J.max() + 1, I.min(), I.max() + 1
        m = np.zeros((j1 - j0 + 2, i1 - i0 + 2), bool); m[J - j0 + 1, I - i0 + 1] = True
        d = _depth(m); width = 2 * d.max() * RES
        rid = collections.Counter(g.room[J, I].tolist()).most_common(1)[0][0]
        kind = 'slot' if width < SLOT else 'strip' if width < STRIP or area < MIN_AREA else 'zone'
        Z.append(dict(id=z, room=rooms[rid]['name'], area=round(area, 2), width=width, kind=kind, j0=j0 - 1, i0=i0 - 1, mask=m, depth=d,
                      box=(g.x0 + (i0) * RES, g.y0 + j0 * RES, g.x0 + i1 * RES, g.y0 + j1 * RES)))
    Z = _patterns(g, lab, Z)
    return g, lab, Z


def _patterns(g, lab, Z):
    """gusset-tile grids and slat ceilings: >= 4 small regions of the same size in one room are one zone
    (kind 'pattern'); its grid lines are not boundaries and are not dimensioned"""
    rep = collections.Counter((z['room'], round((z['box'][2] - z['box'][0]) / 40), round((z['box'][3] - z['box'][1]) / 40))
                              for z in Z if z['area'] < 1.0)
    cells = [z for z in Z if z['area'] < 1.0 and rep[(z['room'], round((z['box'][2] - z['box'][0]) / 40), round((z['box'][3] - z['box'][1]) / 40))] >= 4]
    if not cells: return Z
    ids = {z['id'] for z in cells}; par = {i: i for i in ids}
    def f(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    for z in cells:              # neighbours across a grid line (<= 3 cells away), same room
        J, I = np.nonzero(z['mask']); J = J + z['j0']; I = I + z['i0']
        for dj, di in ((3, 0), (-3, 0), (0, 3), (0, -3), (2, 0), (-2, 0), (0, 2), (0, -2)):
            jj = np.clip(J + dj, 0, g.h - 1); ii = np.clip(I + di, 0, g.w - 1)
            for o in set(lab[jj, ii].tolist()) & ids:
                if o != z['id']: par[f(o)] = f(z['id'])
    # strips / slots lying between two cells of one group (the frame around the grid) join it too
    groups = collections.defaultdict(list)
    for z in cells: groups[f(z['id'])].append(z)
    out = [z for z in Z if z['id'] not in ids]
    for root, L in groups.items():
        if len(L) < 4: out += L; continue
        g.alias = getattr(g, 'alias', {})
        for z in L: g.alias[z['id']] = root
        x0 = min(z['box'][0] for z in L); y0 = min(z['box'][1] for z in L); x1 = max(z['box'][2] for z in L); y1 = max(z['box'][3] for z in L)
        big = max(L, key=lambda z: z['area'])
        out.append(dict(id=root, room=L[0]['room'], area=round(sum(z['area'] for z in L), 2), width=big['width'], kind='pattern', cells=L,
                        j0=big['j0'], i0=big['i0'], mask=big['mask'], depth=big['depth'], box=(x0, y0, x1, y1),
                        cell=tuple(int(round((v + RES) / 50) * 50) for v in (big['box'][2] - big['box'][0], big['box'][3] - big['box'][1]))))
    for z in out:
        if z['kind'] == 'pattern':
            for c in z['cells']: lab[lab == c['id']] = z['id']
    return out


def _cabinet(z, F):
    """zone mostly taken by a to-ceiling cabinet: a furniture diagonal spanning >= 70 % of the zone box both ways"""
    x0, y0, x1, y1 = z['box']; W, H = x1 - x0, y1 - y0
    for a, b in F:
        if abs(a[0] - b[0]) > 0.7 * W and abs(a[1] - b[1]) > 0.7 * H and abs(a[0] - b[0]) < 1.1 * W and abs(a[1] - b[1]) < 1.1 * H \
           and x0 - 50 <= min(a[0], b[0]) and max(a[0], b[0]) <= x1 + 50 and y0 - 50 <= min(a[1], b[1]) and max(a[1], b[1]) <= y1 + 50:
            return True
    return False


# ---------- symbols ----------
def symbols(g, lab, Z, R):
    byid = {z['id']: z for z in Z}
    for z in Z: z['syms'] = []
    loose = []
    for s in R['syms']:
        j, i = g.cell(*s['tip']); hit = None
        for dj, di in [(0, 0)] + sorted(((a, b) for a in range(-8, 9) for b in range(-8, 9) if a or b), key=lambda t: abs(t[0]) + abs(t[1])):    # tip may sit on / just past the line it labels (<= 160)
            if 0 <= j + dj < g.h and 0 <= i + di < g.w and lab[j + dj, i + di] in byid: hit = byid[lab[j + dj, i + di]]; break
        if hit: hit['syms'].append(s); s['near'] = (dj, di) != (0, 0)
        else: loose.append(s)
    for z in Z:
        if z['kind'] == 'zone' and _cabinet(z, R['furn']): z['kind'] = 'cabinet'
    lv = [float(s['level']) for s in R['syms'] if s['level']]
    top = f'{max(lv):.3f}' if lv else None
    sym0 = R['syms'][0] if R['syms'] else dict(hw=150, ht=150, txt_dx=-130, txt_dy=35, txt_h=100)
    occ = [((t.pts[0][0], t.pts[0][1]), max(t.h, 50), t.text) for t in R['texts']]
    new = []
    for z in Z:
        if z['kind'] not in ('zone', 'pattern') or z['syms']: continue
        twin = [y for y in Z if y['room'] == z['room'] and y['syms'] and all(abs((y['box'][k + 2] - y['box'][k]) - (z['box'][k + 2] - z['box'][k])) <= max(40, 0.1 * (y['box'][k + 2] - y['box'][k])) for k in (0, 1))]
        if twin:                 # repeated cell (beam grid): same level as its labelled twin, no symbol of its own
            z['same_as'] = twin[0]['syms'][0]['level']; continue
        own = [t for t in R['texts'] if _in_zone(g, lab, z, t.pts[0])]
        if any('原顶' in t.text or '原頂' in t.text for t in own) and top: lvl, why = top, '原顶 text -> highest level'
        else: lvl, why = '待定', 'no level on the drawing'
        tip = _place(g, lab, z, sym0, R['tail'], occ)
        new.append(dict(zone=z, tip=tip, level=lvl, why=why))
    return new, loose, sym0


def _in_zone(g, lab, z, p):
    j, i = g.cell(*p); return 0 <= j < g.h and 0 <= i < g.w and lab[j, i] == z['id']


def _place(g, lab, z, s, tail, occ):
    """deepest point of the zone where the whole symbol (triangle + tail + text) stays inside the zone and
    off other texts"""
    J, I = np.nonzero(z['depth'] > 0); order = np.argsort(-z['depth'][J, I])
    w = s['hw'] + tail; hgt = s['ht'] + s['txt_dy'] + s['txt_h'] + 20
    best = None
    for k in order[:4000:7]:
        x, y = g.xy(J[k] + z['j0'], I[k] + z['i0'])
        box = (x - s['hw'], y, x - s['hw'] + w, y + hgt)
        inside = all(_in_zone(g, lab, z, p) for p in ((box[0], box[1]), (box[2], box[1]), (box[0], box[3]), (box[2], box[3]), (x, y)))
        hits = sum(box[0] - 50 < p[0] < box[2] + 50 and box[1] - 50 < p[1] + h / 2 < box[3] + 50 for p, h, _ in occ)
        c = (not inside) * 10 + hits
        if best is None or c < best[0]: best = (c, (x, y))
        if c == 0: break
    return best[1]


# ---------- dimensions ----------
def _grid_line(s, g, lab, pat):
    """a line with the same pattern zone on both sides"""
    if not pat: return False
    (a, b) = s; mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2; L = math.hypot(b[0] - a[0], b[1] - a[1]) or 1
    nx, ny = -(b[1] - a[1]) / L * 2 * RES, (b[0] - a[0]) / L * 2 * RES
    v = []
    for p in ((mx + nx, my + ny), (mx - nx, my - ny)):
        j, i = g.cell(*p); v.append(lab[j, i] if 0 <= j < g.h and 0 <= i < g.w else -1)
    return v[0] == v[1] and v[0] in pat


def chains(P, R, Z, g, lab):
    rooms = P['rooms']; out, notes, info = [], [], {}
    pat = {z['id'] for z in Z if z['kind'] == 'pattern'}
    for z in Z:
        if z['kind'] == 'pattern': notes.append(('pattern', z['room'], z['cell']))
    C = [(a, b) for a, b in R['C']]
    for r in rooms:
        Q = geom.inner(r['poly']); xs = [p[0] for p in Q]; ys = [p[1] for p in Q]
        tiled = any(z['room'] == r['name'] and z['kind'] == 'pattern' for z in Z)       # also the cut tiles at the walls
        if not any(z['room'] == r['name'] and z['kind'] in ('zone', 'strip', 'pattern') for z in Z): continue
        inside = [s for s in C if _inpoly(((s[0][0] + s[1][0]) / 2, (s[0][1] + s[1][1]) / 2), Q) and not (tiled and s in R['tiles']) and not _grid_line(s, g, lab, pat)]
        circ = [c for c in R['circ'] if _inpoly(c[:2], Q)]
        if not inside and not circ: continue
        nd = 0
        for h in (True, False):            # h: horizontal dim line, measures x
            ax, ox = (0, 1) if h else (1, 0)
            lo, hi = (min(ys), max(ys)) if h else (min(xs), max(xs))
            scans = list(np.arange(lo + 60, hi - 59, 50)) + [c[ox] for c in circ]
            def cut(s):
                P_ = []
                for a, b in inside:
                    if abs(a[ax] - b[ax]) < 1 and min(a[ox], b[ox]) - 1 < s < max(a[ox], b[ox]) + 1: P_.append(a[ax])
                for c in circ:
                    if abs(s - c[ox]) < 5: P_ += [c[ax] - c[2], c[ax] + c[2]]
                W_ = []
                for a, b in zip(Q, Q[1:] + Q[:1]):
                    if abs(a[ax] - b[ax]) < 1 and min(a[ox], b[ox]) < s < max(a[ox], b[ox]): W_.append(a[ax])
                if len(W_) < 2: return None
                W_.sort()
                c0 = [p for p in sorted(P_) if W_[0] + 5 < p < W_[-1] - 5]
                # wall faces bracketing the ceiling edges (nearest faces outside them)
                if not c0: return None
                wl = max([w for w in W_ if w <= c0[0] + 5], default=W_[0]); wr = min([w for w in W_ if w >= c0[-1] - 5], default=W_[-1])
                c1 = []
                for p in c0:
                    if c1 and p - c1[-1] < 5: continue
                    c1.append(p)
                # a line <= 260 off the wall face is a curtain box: its width goes in the note, not a dim
                cb = [p for p in c1 if 150 <= p - wl <= 260 or 150 <= wr - p <= 260]
                for p in cb: notes.append(('curtain', r['name'], round(min(abs(p - wl), abs(wr - p)))))
                c1 = [p for p in c1 if p not in cb]
                if not c1: return None
                # light-slot pairs (< SLOT apart): keep the line nearer its wall
                c2, k = [], 0
                while k < len(c1):
                    if k + 1 < len(c1) and c1[k + 1] - c1[k] < SLOT:
                        a_, b_ = c1[k], c1[k + 1]; c2.append(a_ if a_ - wl < wr - b_ else b_); notes.append(('slot', r['name'], round(b_ - a_))); k += 2
                    else: c2.append(c1[k]); k += 1
                return tuple([wl] + c2 + [wr])
            cuts = {}
            for s in scans:
                c = cut(s)
                if c: cuts.setdefault(c, []).append(s)
            need = {p for c in cuts for p in c[1:-1]}; done = set(); got = 0
            while need - done and got < 2:
                c, S = max(cuts.items(), key=lambda kv: (len(set(kv[0][1:-1]) - done), len(kv[1])))
                if not set(c[1:-1]) - done: break
                done |= set(c[1:-1]); got += 1
                sg = list(zip(c, c[1:]))
                gaps = [b - a for a, b in sg]
                sym = len(gaps) >= 3 and abs(gaps[0] - gaps[-1]) <= 20 and all(abs(gaps[k] - gaps[-1 - k]) <= 20 for k in range(len(gaps)))
                if sym: sg = sg[1:-1]; notes.append(('centre', r['name'], 'H' if h else 'V'))
                out.append(dict(room=r['name'], h=h, segs=sg, scans=S, all=c))
                nd += len(sg)
            if need - done: notes.append(('left', r['name'], len(need - done)))
        info[r['name']] = nd
    return out, notes, info


def place(chs, R, P):
    """each chain on one of its scan lines: the one whose dim texts hit the fewest texts / earlier dim texts
    (crossing the other direction's chain is normal inside a room and not counted)"""
    from gen_furn_dims import _rr, _seg_rect
    texts = []
    for t in R['texts']:
        w = sum(0.92 if ord(ch) > 127 else 0.7 for ch in t.text) * t.h
        texts.append((t.pts[0][0], t.pts[0][1], t.pts[0][0] + w, t.pts[0][1] + t.h))
    placed, out = [], []
    for ch in chs:
        h = ch['h']; mid = ch['scans'][len(ch['scans']) // 2]; best = None
        for s in ch['scans']:
            c = 0
            for a, b in ch['segs']:
                p0, p1 = ((a, s), (b, s)) if h else ((s, a), (s, b))
                (u, v), _, tb = Dims.parts(p0, p1, p0, h)
                c += sum(_rr(tb, r) for r in texts + placed) + sum(_seg_rect(u, v, r) for r in texts)
            c2 = c + abs(s - mid) / 1e5
            if best is None or c2 < best[0]: best = (c2, s, c)
        _, s, c = best
        for a, b in ch['segs']:
            p0, p1 = ((a, s), (b, s)) if h else ((s, a), (s, b))
            placed.append(Dims.parts(p0, p1, p0, h)[2]); out.append(dict(p0=p0, p1=p1, loc=p0, h=h, room=ch['room'], clash=c))
    return out


# ---------- output ----------
def write(out, job, dims, new, sym0, tail, elev_layer, dim_layer, style, note_lines, note_xy):
    o = Out(job, dim_layer, style or 'Standard')
    if elev_layer not in o.doc.layers: o.doc.layers.add(elev_layer, color=3)
    for d in dims: o.dim(d['p0'], d['p1'], d['loc'], d['h'])
    hw, ht = sym0['hw'], sym0['ht']
    for s in new:
        if s['level'] == '待定': continue                     # not on the sheet: it goes on the list to confirm
        x, y = s['tip']; tri = [(x, y), (x - hw, y + ht), (x + hw, y + ht), (x, y)]
        o.ms.add_lwpolyline(tri, dxfattribs={'layer': elev_layer}); o.ms.add_line((x - hw, y + ht), (x - hw + tail, y + ht), dxfattribs={'layer': elev_layer})
        o.ms.add_text(s['level'], dxfattribs={'layer': elev_layer, 'height': sym0['txt_h'], 'insert': (x + sym0['txt_dx'], y + ht + sym0['txt_dy'])})
        if o.j:
            o.j.pl(elev_layer, tri); o.j.ln(elev_layer, x - hw, y + ht, x - hw + tail, y + ht)
            o.j.txl(elev_layer, s['level'], x + sym0['txt_dx'], y + ht + sym0['txt_dy'], sym0['txt_h'])
    if note_xy:
        for k, t in enumerate(note_lines): o.tx('文字标注层', t, note_xy[0], note_xy[1] - 300 * k, 150)
    o.doc.saveas(out)
    if o.j: o.j.save(f'"ceil_dims={len(dims)} elev_new={len(new)}"')


def note_text(notes):
    L = ['吊顶尺寸说明：', '1. 标高为吊顶完成面离地高度（m），原顶以现场实测为准。']
    cen = sorted({r for k, r, _ in notes if k == 'centre'})
    if cen: L.append(f"{len(L) - 0}. {'、'.join(cen)}吊顶造型居中，两侧留边相等。")
    pt = sorted({f"{r}{'扣板' if abs(c[0] - c[1]) < 60 else '格栅'}{c[0]}×{c[1]}" for k, r, c in notes if k == 'pattern'})
    if pt: L.append(f"{len(L)}. {'、'.join(pt)}按模数排布，设备占整格，不逐格标注。")
    sm = sorted({r for k, r, _ in notes if k == 'same'})
    if sm: L.append(f"{len(L)}. {'、'.join(sm)}梁下分格吊顶，各格同一标高，只标一格。")
    sl = sorted({w for k, _, w in notes if k == 'slot'})
    if sl: L.append(f"{len(L)}. 灯槽宽{'/'.join(map(str, sl))}，未逐个标注。")
    cu = sorted({round(w / 50) * 50 for k, _, w in notes if k == 'curtain'})
    if cu: L.append(f"{len(L)}. 窗帘盒宽{'/'.join(map(str, cu))}，未逐个标注。")
    L.append(f'{len(L)}. 本图尺寸仅供参考，如有误按实际现场而定。')
    return L


def png(path, base, win, dims, new, Z, g, lab, px=900):
    import cad, subprocess
    x0, y0, x1, y1 = win; s = px / max(x1 - x0, y1 - y0)
    X = lambda x: (x - x0) * s; Y = lambda y: px - (y - y0) * s
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}"><rect width="100%" height="100%" fill="white"/>']
    col = {'pattern': '#d8f5d0', 'zone': '#cfe8ff', 'strip': '#ffe7b3', 'slot': '#eee', 'cabinet': '#ddd'}
    for z in Z:          # zone tint (coarse)
        J, I = np.nonzero(lab == z['id'])
        for j, i in list(zip(J, I))[::9]:
            xx, yy = g.xy(j, i); o.append(f'<rect x="{X(xx):.1f}" y="{Y(yy):.1f}" width="1.6" height="1.6" fill="{col[z["kind"]]}"/>')
    for e in cad.load(base):
        if e.typ == 'DIMENSION' or not e.pts or not (x0 <= e.pts[0][0] <= x1 and y0 <= e.pts[0][1] <= y1): continue
        c = '#e33' if e.layer == '吊顶' else '#2a2' if e.layer == '标高及字' else '#bbb'
        for (a0, b0), (a1, b1) in e.segs: o.append(f'<line x1="{X(a0):.1f}" y1="{Y(b0):.1f}" x2="{X(a1):.1f}" y2="{Y(b1):.1f}" stroke="{c}" stroke-width="0.5"/>')
        for cx, cy, r in e.circles: o.append(f'<circle cx="{X(cx):.1f}" cy="{Y(cy):.1f}" r="{r * s:.1f}" fill="none" stroke="{c}" stroke-width="0.5"/>')
    for d in dims:
        (a, b), ext, tb = Dims.parts(d['p0'], d['p1'], d['loc'], d['h'])
        o.append(f'<line x1="{X(a[0]):.1f}" y1="{Y(a[1]):.1f}" x2="{X(b[0]):.1f}" y2="{Y(b[1]):.1f}" stroke="#06f" stroke-width="0.8"/>')
        for p in (a, b): o.append(f'<line x1="{X(p[0]) - 2:.1f}" y1="{Y(p[1]) + 2:.1f}" x2="{X(p[0]) + 2:.1f}" y2="{Y(p[1]) - 2:.1f}" stroke="#06f" stroke-width="0.8"/>')
        v = round(abs((d['p1'][0] - d['p0'][0]) if d['h'] else (d['p1'][1] - d['p0'][1]))); cx, cy = (tb[0] + tb[2]) / 2, (tb[1] + tb[3]) / 2
        o.append(f'<text x="{X(cx):.1f}" y="{Y(cy):.1f}" font-size="6" fill="#06f" text-anchor="middle" dominant-baseline="middle"'
                 + ('' if d['h'] else f' transform="rotate(-90 {X(cx):.1f} {Y(cy):.1f})"') + f'>{v}</text>')
    for sy in new:
        x, y = sy['tip']; o.append(f'<path d="M{X(x):.1f},{Y(y):.1f} l-4,-4 h8 z" fill="#f0f"/><text x="{X(x) - 4:.1f}" y="{Y(y) - 6:.1f}" font-size="7" fill="#f0f">{sy["level"]}</text>')
    o.append('</svg>'); svg = os.path.splitext(path)[0] + '.svg'; open(svg, 'w').write('\n'.join(o))
    subprocess.run(['qlmanage', '-t', '-s', str(px), '-o', os.path.dirname(os.path.abspath(path)), svg], capture_output=True)
    os.replace(svg + '.png', path); os.remove(svg)


def main():
    a = argparse.ArgumentParser(); a.add_argument('dxf'); a.add_argument('--win', nargs=4, type=float, required=True)
    a.add_argument('--ceil-layer', default='吊顶'); a.add_argument('--elev-layer', default='标高及字')
    a.add_argument('--furn-layers', nargs='*', default=['家具等設備', '新内线'])
    a.add_argument('--out', default='out/ceil_dims_preview.dxf'); a.add_argument('--job'); a.add_argument('--note-xy', nargs=2, type=float)
    a.add_argument('--dim-style', help='override; default = the style most used in the window'); a.add_argument('--png'); a.add_argument('--png-win', nargs=4, type=float)
    r = a.parse_args()
    import cad, plan
    E = cad.load(r.dxf); P = plan.exact_rooms(plan.read_sheet(E, tuple(r.win)), E, tuple(r.win))
    R = read(r.dxf, r.win, r.ceil_layer, r.elev_layer, set(r.furn_layers))
    g, lab, Z = zones(P, R)
    new, loose, sym0 = symbols(g, lab, Z, R)
    same = sorted({z['room'] for z in Z if z.get('same_as')})
    chs, notes, info = chains(P, R, Z, g, lab)
    dims = place(chs, R, P)
    dly, sty = dim_style(r.dxf, r.win, 'A-DIMENSION'); sty = r.dim_style or sty
    nl = note_text(notes + [('same', r, None) for r in same])
    write(r.out, r.job, dims, new, sym0, R['tail'], r.elev_layer, dly, sty, nl, r.note_xy)
    k = collections.Counter(z['kind'] for z in Z)
    print(f"rooms {len(P['rooms'])} (names from {'own' if not P['names_from'] else P['names_from']['from_win'][0]}), zones {k['zone']} + patterns {k['pattern']} "
          f"(+ strips {k['strip']}, slots {k['slot']}, cabinet tops {k['cabinet']}); dim {dly}/{sty}")
    print(f"symbols: existing {len(R['syms'])}, matched {sum(len(z['syms']) for z in Z)}, tip in no zone {len(loose)}, "
          f"orphan level texts {len(R['orphan'])}, new {len(new)} -> {r.out}" + (f', lisp/jobs/{r.job}.lsp' if r.job else ''))
    for z in Z:
        for s in z['syms']:
            if s.get('near'): print(f"  ~ tip just outside its zone ({z['room']} {s['level']} at {round(s['tip'][0])},{round(s['tip'][1])}): matched to the nearest, check")
    for s in loose: print(f"  ! tip not in a region: {s['level']} at {round(s['tip'][0])},{round(s['tip'][1])}")
    for z in Z:
        if z['kind'] in ('zone', 'pattern') and len(z['syms']) > 1:
            print(f"  ! {z['room']} zone {z['area']} m2 has {len(z['syms'])} symbols: {[s['level'] for s in z['syms']]}")
        if z['kind'] in ('strip', 'slot', 'cabinet') and z['syms']:
            print(f"  ! symbol on a {z['kind']} ({z['room']}, {z['width']} wide): {[s['level'] for s in z['syms']]}")
    for z in Z:
        if z.get('same_as'): print(f"  = {z['room']} zone {z['area']} m2: same size as a labelled cell -> {z['same_as']}, no symbol (note)")
    for s in new: print(f"  + {s['zone']['room']} zone {s['zone']['area']} m2: {s['level']} ({s['why']}) tip {round(s['tip'][0])},{round(s['tip'][1])}")
    print('zones:', '; '.join(f"{z['room']} {z['area']}={'/'.join(s['level'] or '?' for s in z['syms']) or ('=' + z['same_as'] if z.get('same_as') else '-')}" for z in sorted(Z, key=lambda z: z['room']) if z['kind'] in ('zone', 'pattern')))
    print('dims per room:', ', '.join(f'{k} {v}' for k, v in info.items()), f'| total {len(dims)}, placed with a clash {sum(d["clash"] > 0 for d in dims)}')
    for t in notes:
        if t[0] == 'left': print(f'  ! {t[1]}: {t[2]} ceiling edges left without a dim (more than 2 chains needed)')
    for t in nl: print('  note:', t)
    if r.png: png(r.png, r.dxf, r.png_win or r.win, dims, new, Z, g, lab); print('->', r.png)


if __name__ == '__main__':
    main()
