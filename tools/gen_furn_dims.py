"""Furniture dimensions (平面布置圖（標注尺寸）) without AutoCAD: a sheet model (model.py) -> the fewest dims per room,
written as a DXF preview and as a LISP job (same calls feed both, like gen_survey.py). Method: 知识/卡/家具尺寸.md.

    .venv/bin/python tools/gen_furn_dims.py out/x.dxf --win X0 Y0 X1 Y1 [--model 项目/X/model_s07.json] --out out/x_fd.dxf --job dxm_x_fd
    .venv/bin/python tools/gen_furn_dims.py ... --compare X0 Y0 X1 Y1 --dx DX    # vs the user's own furniture dims in that window, moved by dx

What gets dimensioned (使用者 2026-10-18: dimension furniture, not walls; as few as possible):
- custom / fixed pieces (cabinets X or diagonal, wardrobe, TV cabinet, desk, counter): length + depth;
- bed, sofa group, dining set: overall length + width; sanitary ware (toilet, basin, tub, shower): length + width;
- standard pieces (nightstand, chair, coffee table, appliances) are not dimensioned one by one;
- position: per axis, a piece touching a wall or a dimensioned piece needs nothing; free on both sides with equal
  gaps (<= 20) = centred -> a note; otherwise one dim, the smaller gap (the other one follows from the room).
Placement: candidates outside / inside the piece's open side; the first whose dim line, extension lines and text
box hit no other furniture, text, wall or placed dim wins (otherwise the least bad, reported).
Dim layer / style from the drawing: A-DIMENSION / 橘子圆圆的数字标记 (text 150 above the line).
"""
import argparse, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dxf import ezdxf
from job import Job, q, n

CUSTOM = {'cabinet', 'shoe cabinet', 'bookcase', 'sideboard', 'wardrobe', 'tall cabinet', 'low cabinet', 'tv cabinet', 'desk', 'kitchen counter'}
GROUP = {'bed', 'sofa (L / with table)', 'dining set'}
READY = {'fridge', 'washing machine', 'stove', 'sink'}                  # bought as they are: not dimensioned, tall or not
SANIT = {'toilet', 'basin', 'bathtub', 'shower', 'shower / wet area'}
TXT_H, TXT_GAP = 150, 50


def _box(i): xs = [p[0] for p in i['box']]; ys = [p[1] for p in i['box']]; return (min(xs), min(ys), max(xs), max(ys))


def pick(M):
    """-> pieces to dimension [{type, room, box, kind}] and the obstacle boxes (all furniture)"""
    F = [i for i in M['furniture'] if max(i['size']) < 6000 and min(i['size']) >= 150 and not i.get('angle')]
    keep = []
    for i in F:
        t = i['type']
        if t in READY: continue
        kind = 'custom' if (t in CUSTOM and i.get('conf', 1) >= 0.45) or i['cabinet'] in ('full', 'half') else \
               'group' if t in GROUP and i.get('conf', 1) >= 0.6 else 'sanit' if t in SANIT and i.get('conf', 1) >= 0.8 else \
               'group' if t == 'sofa' and i.get('conf', 1) >= 0.7 else None
        if kind: keep.append(dict(type=t, room=i['room'], box=_box(i), kind=kind))
    # a piece inside a kept piece (cabinet cell, sofa inside its group, tub drawn twice) is covered by it
    def inside(a, b): return a is not b and a['box'][0] >= b['box'][0] - 30 and a['box'][1] >= b['box'][1] - 30 and a['box'][2] <= b['box'][2] + 30 and a['box'][3] <= b['box'][3] + 30
    keep = [a for a in keep if not any(inside(a, b) and (b['box'] != a['box'] or keep.index(b) < keep.index(a)) for b in keep)]
    return keep, [_box(i) for i in F]


def walls(M):
    S = []
    for r in M['rooms'] + M['unnamed']:
        P = r['poly']
        for a, b in zip(P, P[1:] + P[:1]):
            if a != b: S.append((tuple(a), tuple(b)))
    return S


def solid(W, real):
    """the parts of the room outlines that lie on a drawn wall or window line; what closes a doorway is nothing to measure to"""
    out = []
    for a, b in W:
        k = 0 if abs(a[1] - b[1]) < 1 else 1 if abs(a[0] - b[0]) < 1 else None
        if k is None: continue
        lo, hi, at = min(a[k], b[k]), max(a[k], b[k]), a[1 - k]
        spans = sorted((max(lo, min(p[k], q[k])), min(hi, max(p[k], q[k]))) for p, q in real
                       if abs(p[1 - k] - at) < 30 and abs(q[1 - k] - at) < 30 and min(hi, max(p[k], q[k])) - max(lo, min(p[k], q[k])) > 20)
        cur = None
        for u, v in spans + [(1e18, 1e18)]:
            if cur and u <= cur[1] + 5: cur = (cur[0], max(cur[1], v)); continue
            if cur: out.append(((cur[0], at), (cur[1], at)) if k == 0 else ((at, cur[0]), (at, cur[1])))
            cur = (u, v)
    return out


def _inpoly(p, P):
    x, y = p; c = False
    for (x0, y0), (x1, y1) in zip(P, P[1:] + P[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0): c = not c
    return c


def _seg_rect(a, b, r, pad=0):
    """axis-aligned segment a-b touches the inside of rect r (shrunk by pad)"""
    x0, y0, x1, y1 = r[0] + pad, r[1] + pad, r[2] - pad, r[3] - pad
    if x0 >= x1 or y0 >= y1: return False
    return max(a[0], b[0]) > x0 and min(a[0], b[0]) < x1 and max(a[1], b[1]) > y0 and min(a[1], b[1]) < y1


def _rr(a, b): return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _seg_seg(a, b, c, d):
    """axis-aligned segment a-b crosses wall segment c-d (proper crossing, not just touching an end)"""
    if abs(c[0] - d[0]) < 1 and abs(c[1] - d[1]) < 1: return False
    ra = (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1]))
    rc = (min(c[0], d[0]), min(c[1], d[1]), max(c[0], d[0]), max(c[1], d[1]))
    return ra[0] < rc[2] - 2 and rc[0] < ra[2] - 2 and ra[1] < rc[3] - 2 and rc[1] < ra[3] - 2 or \
        (ra[0] == ra[2] and rc[1] == rc[3] and rc[0] + 2 < ra[0] < rc[2] - 2 and ra[1] + 2 < rc[1] < ra[3] - 2) or \
        (ra[1] == ra[3] and rc[0] == rc[2] and rc[1] + 2 < ra[1] < rc[3] - 2 and ra[0] + 2 < rc[0] < ra[2] - 2)


class Dims:
    """dim geometry in drawing coords: p0, p1 measured points, loc on the dim line, horiz"""
    def __init__(self, boxes, texts, W, rooms=()):
        self.boxes, self.texts, self.W, self.rooms, self.placed, self.home = boxes, texts, W, rooms, [], None

    @staticmethod
    def parts(p0, p1, loc, h):
        if h:
            y = loc[1]; a, b = (p0[0], y), (p1[0], y); m = (p0[0] + p1[0]) / 2; w = len(str(round(abs(p1[0] - p0[0])))) * 0.7 * TXT_H
            tb = (m - w / 2, y + TXT_GAP, m + w / 2, y + TXT_GAP + TXT_H)
            ext = [((p0[0], p0[1]), (p0[0], y)), ((p1[0], p1[1]), (p1[0], y))]
        else:
            x = loc[0]; a, b = (x, p0[1]), (x, p1[1]); m = (p0[1] + p1[1]) / 2; w = len(str(round(abs(p1[1] - p0[1])))) * 0.7 * TXT_H
            tb = (x - TXT_GAP - TXT_H, m - w / 2, x - TXT_GAP, m + w / 2)
            ext = [((p0[0], p0[1]), (x, p0[1])), ((p1[0], p1[1]), (x, p1[1]))]
        return (a, b), ext, tb

    def cost(self, p0, p1, loc, h, own=()):
        (a, b), ext, tb = self.parts(p0, p1, loc, h)
        c = 0
        tc = ((tb[0] + tb[2]) / 2, (tb[1] + tb[3]) / 2)
        if self.rooms and not any(_inpoly(tc, P) for P in self.rooms): c += 3      # text outside every room (on a wall)
        if self.home and not _inpoly(tc, self.home): c += 4                        # in the next room: reads as that room's furniture
        for r in self.boxes:
            if any(r == o or (r[0] >= o[0] - 30 and r[1] >= o[1] - 30 and r[2] <= o[2] + 30 and r[3] <= o[3] + 30) for o in own): continue   # the piece and its own parts (pillows, inner lines)
            c += 3 * _seg_rect(a, b, r, 5) + _seg_rect(*ext[0], r, 5) + _seg_rect(*ext[1], r, 5) + 2 * _rr(tb, r)
        for r in self.texts: c += 3 * (_seg_rect(a, b, r) + _rr(tb, r))
        for w in self.W: c += 3 * _seg_seg(a, b, *w) + 3 * any(_seg_rect(tb[:2], (tb[2], tb[1]), (min(w[0][0], w[1][0]) - 1, min(w[0][1], w[1][1]) - 1, max(w[0][0], w[1][0]) + 1, max(w[0][1], w[1][1]) + 1)) for _ in [0])
        for (pa, pb), _, ptb in self.placed:
            c += 3 * (_seg_rect(a, b, (min(pa[0], pb[0]) - 30, min(pa[1], pb[1]) - 30, max(pa[0], pb[0]) + 30, max(pa[1], pb[1]) + 30)) + _rr(tb, ptb))
        return c

    def best(self, cands, h, own=()):
        sc = [(self.cost(p0, p1, loc, h, own), k, (p0, p1, loc)) for k, (p0, p1, loc) in enumerate(cands)]
        c, _, g = min(sc)
        self.placed.append(self.parts(*g, h))
        return g, c


def _gap(box, axis, side, others, W, room_poly):
    """distance from box's side (axis 0 = x, side -1 low / +1 high) to the nearest wall face or other box
    overlapping its span -> (gap, target coordinate, what)"""
    lo, hi = (box[1], box[3]) if axis == 0 else (box[0], box[2])
    edge = box[2 if axis == 0 else 3] if side > 0 else box[0 if axis == 0 else 1]
    best = (1e9, None, None)
    for (a, b) in W:
        if axis == 0 and abs(a[0] - b[0]) < 1:
            c, s0, s1 = a[0], min(a[1], b[1]), max(a[1], b[1])
        elif axis == 1 and abs(a[1] - b[1]) < 1:
            c, s0, s1 = a[1], min(a[0], b[0]), max(a[0], b[0])
        else: continue
        if min(hi, s1) - max(lo, s0) < 50: continue
        d = (c - edge) * side
        if -15 <= d < best[0]: best = (max(d, 0), c, 'wall')
    for o in others:
        olo, ohi = (o[1], o[3]) if axis == 0 else (o[0], o[2])
        if min(hi, ohi) - max(lo, olo) < 50: continue
        c = (o[0] if side > 0 else o[2]) if axis == 0 else (o[1] if side > 0 else o[3])
        d = (c - edge) * side
        if -15 <= d < best[0]: best = (max(d, 0), c, o)
    return best


def plan_dims(M, touch=100, centre_tol=20):     # a gap <= 100 (behind a headboard, skirting) counts as against the wall
    keep, boxes = pick(M)
    W = walls(M); hard = solid(W, M['lines']) if M.get('lines') else W
    texts = []
    for t in M['texts']:
        w = sum(0.92 if ord(ch) > 127 else 0.7 for ch in t['text']) * t['h']
        texts.append((t['pos'][0], t['pos'][1], t['pos'][0] + w, t['pos'][1] + t['h']))
    D = Dims(boxes, texts, W, [r['poly'] for r in M['rooms'] + M['unnamed']])
    out, notes, seen = [], [], set()
    kb = [k['box'] for k in keep]; polys = {r['name']: r['poly'] for r in M['rooms']}
    # sizes first (they belong to the piece), then positions
    for k in keep:
        D.home = polys.get(k['room'])
        x0, y0, x1, y1 = b = k['box']
        for h in (True, False):
            # 2026-10-19: more offsets (inside the piece's middle, further out) -- tight rooms had every candidate clashing
            off = (270, -250, 470, -(y1 - y0) / 2 if h else -(x1 - x0) / 2, 650, 900, -120)
            if h: cands = [((x0, y), (x1, y), (x0, y)) for o in off for y in (y1 + o, y0 - o)]
            else: cands = [((x, y0), (x, y1), (x, y0)) for o in off for x in (x1 + o, x0 - o)]
            # measured points: corners on the side nearest the dim line
            fixed = []
            for c in cands:
                loc = c[2]
                if h: yy = y1 if loc[1] > (y0 + y1) / 2 else y0; fixed.append(((x0, yy), (x1, yy), loc))
                else: xx = x1 if loc[0] > (x0 + x1) / 2 else x0; fixed.append(((xx, y0), (xx, y1), loc))
            g, c = D.best(fixed, h, own=(b,))
            out.append(dict(p0=g[0], p1=g[1], loc=g[2], h=h, what=f"{k['type']} {'L' if h else 'W'}", room=k['room'], clash=c))
    for k in keep:
        D.home = polys.get(k['room'])
        b = k['box']; others = [o for o in kb if o != b]
        for axis in (0, 1):
            lo = _gap(b, axis, -1, others, hard, None); hi = _gap(b, axis, +1, others, hard, None)
            if lo[0] <= touch or hi[0] <= touch: continue
            if lo[1] is None and hi[1] is None: continue
            if abs(lo[0] - hi[0]) <= centre_tol and lo[2] == 'wall' and hi[2] == 'wall':
                notes.append(f"{k['room'] or ''}{k['type']} centred"); continue
            gap, side = (lo, -1) if lo[0] <= hi[0] else (hi, 1)
            if gap[0] > 3000: continue
            edge = (b[2] if side > 0 else b[0]) if axis == 0 else (b[3] if side > 0 else b[1])
            t = gap[1]
            key = ('G', axis, round(min(edge, t)), round(max(edge, t)))
            if key in seen: continue
            seen.add(key)
            span = (b[1], b[3]) if axis == 0 else (b[0], b[2])
            fr = (0.5, 0.3, 0.7, 0.15, 0.85, 0.05, 0.95, 0.4, 0.6)
            cands = []
            for f in fr:
                s = span[0] + f * (span[1] - span[0])
                cands.append(((edge, s), (t, s), (edge, s)) if axis == 0 else ((s, edge), (s, t), (s, edge)))
            own = (b,) + ((gap[2],) if isinstance(gap[2], tuple) else ())
            g, c = D.best(cands, axis == 0, own=own)
            out.append(dict(p0=g[0], p1=g[1], loc=g[2], h=axis == 0, what=f"{k['type']} to {'wall' if gap[2] == 'wall' else 'piece'}", room=k['room'], clash=c))
    return out, notes, keep


class Out:
    def __init__(self, job, layer, style):
        self.doc = ezdxf.new('R2018', setup=True); self.ms = self.doc.modelspace(); self.j = Job(job) if job else None
        import fonts; fonts.style(self.doc)
        self.ly, self.st = layer, style
        if layer not in self.doc.layers: self.doc.layers.add(layer, color=8)
        if self.j: self.j.raw(f'(if (tblsearch "DIMSTYLE" {q(style)}) (command "_.-dimstyle" "_r" {q(style)}))')
    def dim(self, p0, p1, loc, h):
        d = self.ms.add_linear_dim(base=loc, p1=p0, p2=p1, angle=0 if h else 90, dxfattribs={'layer': self.ly},
                                   override={'dimtxt': TXT_H, 'dimasz': 40, 'dimexo': 50, 'dimexe': 50, 'dimgap': TXT_GAP, 'dimtad': 1, 'dimtsz': 40})
        d.render()
        if self.j: self.j.raw(f'(setvar "CLAYER" {q(self.ly)}) (command "_.dimlinear" (list {n(p0[0])} {n(p0[1])}) (list {n(p1[0])} {n(p1[1])}) {q("_h" if h else "_v")} (list {n(loc[0])} {n(loc[1])}))')
    def tx(self, ly, s, x, y, h):
        if ly not in self.doc.layers: self.doc.layers.add(ly, color=2)
        t = self.ms.add_text(s, dxfattribs={'layer': ly, 'height': h, 'insert': (x, y)})
        if self.j: self.j.txl(ly, s, x, y, h)
        return t


NOTE = ['家具尺寸说明：', '1. 只标定制、固定家具和洁具的尺寸及定位，成品家具（床头柜、椅子、茶几、电器）按成品尺寸，不逐个标注。',
        '2. 未标定位的家具靠墙或紧贴相邻家具摆放。', '3. 本图尺寸仅供参考，如有误按实际现场而定。']


def build(M, out, job=None, layer='A-DIMENSION', style='橘子圆圆的数字标记', note_xy=None, base=None, win=None):
    D, notes, keep = plan_dims(M)
    o = Out(job, layer, style)
    if base:                                         # preview only: the sheet's own lines under the dims
        import cad
        o.doc.layers.add('_base', color=8)
        for e in cad.load(base):
            if not e.pts or not (win[0] <= e.pts[0][0] <= win[2] and win[1] <= e.pts[0][1] <= win[3]) or e.typ in ('DIMENSION',): continue
            for a, b in e.segs: o.ms.add_line(a, b, dxfattribs={'layer': '_base'})
    for d in D: o.dim(d['p0'], d['p1'], d['loc'], d['h'])
    lines = NOTE[:2] + [f"{len(NOTE[:2]) - 1 + k + 1}. {s}" for k, s in enumerate(_note_text(notes))] + NOTE[2:]
    lines = [lines[0]] + [re.sub(r'^\d+\. ', f'{k + 1}. ', s) for k, s in enumerate(lines[1:])]
    if note_xy:
        for k, s in enumerate(lines): o.tx('文字标注层', s, note_xy[0], note_xy[1] - 300 * k, 150)
    o.doc.saveas(out)
    if o.j: o.j.save(f'"furn_dims={len(D)} notes={len(lines)}"')
    return D, lines, keep


ZH = {'shoe cabinet': '鞋柜', 'cabinet': '柜子', 'sofa': '沙发', 'bookcase': '书柜', 'sideboard': '餐边柜', 'bed': '床', 'wardrobe': '衣柜', 'tv cabinet': '电视柜', 'desk': '书桌', 'tall cabinet': '高柜', 'low cabinet': '矮柜',
      'toilet': '马桶', 'basin': '台盆', 'bathtub': '浴缸', 'shower': '淋浴区', 'sofa (L / with table)': '沙发组', 'dining set': '餐桌组', 'kitchen counter': '橱柜'}


def _note_text(notes):
    out = []
    for s in sorted(set(notes)):
        t = s.rsplit(' centred', 1)[0]
        for k in sorted(ZH, key=len, reverse=True): t = t.replace(k, ZH[k])
        if not re.search('[a-z]', t): out.append(f'{t}居中摆放。')
    return out


def png(D, base, win, path, px=900, U=None):
    """small check picture: sheet lines grey, generated dims red (text = value), optional user dims blue"""
    import cad, subprocess
    x0, y0, x1, y1 = win; side = max(x1 - x0, y1 - y0); s = px / side
    X = lambda x: (x - x0) * s; Y = lambda y: px - (y - y0) * s
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{px}" height="{px}"><rect width="100%" height="100%" fill="white"/>']
    for e in cad.load(base):
        if e.typ == 'DIMENSION' or not e.pts or not (x0 <= e.pts[0][0] <= x1 and y0 <= e.pts[0][1] <= y1): continue
        for (a0, b0), (a1, b1) in e.segs: o.append(f'<line x1="{X(a0):.1f}" y1="{Y(b0):.1f}" x2="{X(a1):.1f}" y2="{Y(b1):.1f}" stroke="#bbb" stroke-width="0.5"/>')
    for col, L in (('#06f', U or []), ('#e00', D)):
        for d in L:
            (a, b), ext, tb = Dims.parts(d['p0'], d['p1'], d['loc'], d['h'])
            for (p, q2) in [(a, b)] + ext: o.append(f'<line x1="{X(p[0]):.1f}" y1="{Y(p[1]):.1f}" x2="{X(q2[0]):.1f}" y2="{Y(q2[1]):.1f}" stroke="{col}" stroke-width="0.8"/>')
            v = round(abs((d['p1'][0] - d['p0'][0]) if d['h'] else (d['p1'][1] - d['p0'][1])))
            cx, cy = (tb[0] + tb[2]) / 2, (tb[1] + tb[3]) / 2
            o.append(f'<text x="{X(cx):.1f}" y="{Y(cy):.1f}" font-size="7" fill="{col}" text-anchor="middle" dominant-baseline="middle"'
                     + ('' if d['h'] else f' transform="rotate(-90 {X(cx):.1f} {Y(cy):.1f})"') + f'>{v}</text>')
    o.append('</svg>'); svg = os.path.splitext(path)[0] + '.svg'; open(svg, 'w').write('\n'.join(o))
    subprocess.run(['qlmanage', '-t', '-s', str(px), '-o', os.path.dirname(os.path.abspath(path)), svg], capture_output=True)
    os.replace(svg + '.png', path); os.remove(svg)


def user_dims(path, win, style='橘子圆圆的数字标记', dx=0):
    doc = ezdxf.readfile(path); X0, Y0, X1, Y1 = win; U = []
    for e in doc.modelspace():
        if e.dxftype() != 'DIMENSION' or e.dxf.dimstyle != style: continue
        a, b = e.dxf.defpoint2, e.dxf.defpoint3
        if not (X0 < a.x < X1 and Y0 < a.y < Y1): continue
        h = round(e.dxf.get('angle', 0)) % 180 == 0
        U.append(dict(p0=(a.x + dx, a.y), p1=(b.x + dx, b.y), loc=(e.dxf.defpoint.x + dx, e.dxf.defpoint.y), h=h, m=round(e.get_measurement())))
    return U


def compare(G, U, tol=10):
    def span(d):
        i = 0 if d['h'] else 1
        return sorted((d['p0'][i], d['p1'][i])), d['loc'][1 - i], sorted((d['p0'][1 - i], d['p1'][1 - i], d['loc'][1 - i]))
    used, hit, miss = set(), [], []
    for g in G:
        (a, b), _, (pl, _, ph) = span(g); found = None
        for k, u in enumerate(U):
            if k in used or u['h'] != g['h']: continue
            (c, d), _, (ql, _, qh) = span(u)
            if abs(a - c) <= tol and abs(b - d) <= tol and min(ph, qh) - max(pl, ql) > -1200: found = k; break
        if found is None: miss.append(g)
        else: used.add(found); hit.append((g, U[found]))
    return hit, miss, [u for k, u in enumerate(U) if k not in used]


def main():
    a = argparse.ArgumentParser(); a.add_argument('dxf'); a.add_argument('--win', nargs=4, type=float, required=True)
    a.add_argument('--layout-data', help='已确认的 layout.data.json：家具用确认过的，不再从图上认一遍'); a.add_argument('--layout-dx', type=float, default=0)
    a.add_argument('--model'); a.add_argument('--out', default='out/furn_dims_preview.dxf'); a.add_argument('--job')
    a.add_argument('--note-xy', nargs=2, type=float); a.add_argument('--base', help='dump/DXF whose lines go under the dims in the preview')
    a.add_argument('--png', help='small check picture'); a.add_argument('--png-win', nargs=4, type=float)
    a.add_argument('--compare', nargs=4, type=float, help="window of the user's furniture-dimension sheet"); a.add_argument('--dx', type=float, default=0)
    r = a.parse_args()
    if r.model: M = json.load(open(r.model, encoding='utf-8'))
    else:
        import model; M = model.build(r.dxf, r.win)
    if r.layout_data:
        import layout_data; review = layout_data.load(r.layout_data, r.dxf)
        if 'items' in review: M = dict(M, furniture=layout_data.model_items(review, r.layout_dx))
    import cad, plan
    E, w = cad.load(r.dxf), tuple(r.win)
    for room in M['rooms']: room.setdefault('seed', room.get('at') or [sum(p[k] for p in room['poly']) / len(room['poly']) for k in (0, 1)]); room.setdefault('area', plan._area_perim(room['poly'])[0])
    plan.exact_rooms(M, E, w)
    M['lines'] = [s for e in E if e.pts and cad.inwin(e, w) and e.layer != '区域' and (e.layer in M['wall_layers'] or re.search('窗(?!帘)|玻璃|yan ?dao|烟道', e.layer)) for s in e.segs]
    D, lines, keep = build(M, r.out, r.job, note_xy=r.note_xy, base=r.base, win=r.win)
    bad = [d for d in D if d['clash']]
    print(f'pieces {len(keep)}, dims {len(D)} (sizes {sum(" to " not in d["what"] for d in D)}, positions {sum(" to " in d["what"] for d in D)}), '
          f'placed with a clash {len(bad)} -> {r.out}' + (f', lisp/jobs/{r.job}.lsp' if r.job else ''))
    for d in bad[:8]: print(f"  ! clash {d['clash']}: {d['what']} {d['room']} {round(abs((d['p1'][0] - d['p0'][0]) if d['h'] else (d['p1'][1] - d['p0'][1])))}")
    for s in lines: print('  note:', s)
    if r.png: png(D, r.dxf, r.png_win or r.win, r.png); print('->', r.png)
    if r.compare:
        U = user_dims(r.dxf, r.compare, dx=r.dx)
        hit, miss, extra = compare(D, U)
        print(f"vs user: user {len(U)}, generated {len(D)}, matched {len(hit)} (within 10 mm), generated-only {len(miss)}, user-only {len(extra)}")
        for g in miss: print(f"  + gen  {g['what']:<28} {g['room'] or '-':<6} {round(abs((g['p1'][0] - g['p0'][0]) if g['h'] else (g['p1'][1] - g['p0'][1])))}")
        for u in extra: print(f"  - user {'H' if u['h'] else 'V'} {u['m']:>5} at {round(u['p0'][0])},{round(u['p0'][1])}")


if __name__ == '__main__':
    main()
