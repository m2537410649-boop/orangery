"""Survey sheet (量房圖標注) without AutoCAD: a plan window of a DXF -> dimension chains + window/beam tags,
written as a DXF preview and as a LISP job (same calls feed both, like gen_area.py). Method: 知识/卡/原始结构.md.

    .venv/bin/python tools/gen_survey.py out/x.dxf --win X0 Y0 X1 Y1 --out out/x_survey.dxf --job dxm_x_survey
    .venv/bin/python tools/gen_survey.py out/x.dxf --win ... --compare      # vs the dims already in the window (validation)

Which sheet to point it at (使用者 2026-10-18): walls not changed -> the survey sheet's window;
walls changed -> the new-wall sheet's window (and --wall-layers of that sheet).

Rules (learned from the user's survey sheet, 2026-10-18):
- per side 2 chains: detail (wall faces) and overall; extension lines start on a line `--base` (1000) outside the
  outer wall, dim lines at base+300 and base+600 (`--gap`). Dim layer/style from the drawing (A-DIMENSION / 橘子外部标记).
- detail breaks = both faces of every wall pair (80-300 thick) in the near half of the plan, beams count as walls
  (a wall that continues as a beam is dimensioned), near-duplicates (<120) keep the one nearer the side.
  Windows do not break the chain. Measured to faces, not centres.
- tags: existing tags on --tag-layer / --beam-layer are copied as they are; a window without one gets one block
  W (glass length along the wall) / H / LD. H and LD come from the source drawing's own notes (kept on the window by
  `marks.window`); what was never measured is not on the sheet, it is printed for the list to confirm.
"""
import argparse, collections, math, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from dxf import ezdxf
from job import Job, q, n
import marks

SIDES = 'BTLR'


def rot(p, s):          # side frame: u along the side, v = depth (small = near the side)
    x, y = p
    return {'B': (x, y), 'T': (x, -y), 'L': (y, x), 'R': (y, -x)}[s]


def read(path, win, wall_layers=('0',), beam_layer='房梁', glass_layer='玻璃', tag_layer='標高', dim_layer='A-DIMENSION'):
    X0, Y0, X1, Y1 = win
    inw = lambda x, y: X0 < x < X1 and Y0 < y < Y1
    doc = ezdxf.readfile(path); G, T, D = [], [], []
    for e in doc.modelspace():
        t, ly = e.dxftype(), e.dxf.layer
        if t == 'LINE': ps = [(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)]
        elif t == 'LWPOLYLINE':
            ps = [(p[0], p[1]) for p in e.get_points()] + ([] if not e.closed else [tuple(e.get_points()[0][:2])])
        elif t in ('TEXT', 'MTEXT'):
            p = e.dxf.insert
            if inw(p.x, p.y) and ly in (tag_layer, beam_layer):
                T.append(dict(ly=ly, s=(e.plain_text() if t == 'MTEXT' else e.dxf.text).strip(), x=p.x, y=p.y,
                              h=e.dxf.char_height if t == 'MTEXT' else e.dxf.height, st=e.dxf.get('style', 'Standard')))
            continue
        elif t == 'DIMENSION':
            a, b = e.dxf.get('defpoint2'), e.dxf.get('defpoint3')
            if a and inw(a.x, a.y) and ly == dim_layer:
                D.append(dict(a=(a.x, a.y), b=(b.x, b.y), p=(e.dxf.defpoint.x, e.dxf.defpoint.y), ang=e.dxf.get('angle', 0),
                              m=e.get_measurement(), st=e.dxf.dimstyle))
            continue
        else: continue
        if all(inw(x, y) for x, y in ps):
            k = 'W' if ly in wall_layers else 'B' if ly == beam_layer else 'G' if ly == glass_layer else None
            if k: G += [(k, a, b) for a, b in zip(ps, ps[1:])]
    return G, T, D


def _pairs(G, s):
    V = collections.defaultdict(list)
    for k, a, b in G:
        if k == 'G': continue
        a, b = rot(a, s), rot(b, s)
        if abs(a[0] - b[0]) < 1 and abs(a[1] - b[1]) > 1: V[round(a[0])].append((min(a[1], b[1]), max(a[1], b[1])))
    M = {}
    for x, sp in V.items():
        sp.sort(); out = [list(sp[0])]
        for lo, hi in sp[1:]:
            if lo <= out[-1][1] + 5: out[-1][1] = max(out[-1][1], hi)
            else: out.append([lo, hi])
        M[x] = out
    xs, P = sorted(M), []
    for i, x in enumerate(xs):
        for x2 in xs[i + 1:]:
            if x2 - x > 300: break
            if x2 - x < 80: continue
            P += [(x, x2, max(lo, lo2), min(hi, hi2)) for lo, hi in M[x] for lo2, hi2 in M[x2] if min(hi, hi2) - max(lo, lo2) >= 300]
    return P


def chains(G, base=1000, gap=300):
    """-> {side: dict(breaks=[u...] in side frame, v_origin, v_detail, v_total)}; v negative = outside"""
    W = [rot(p, 'B') for k, a, b in G if k == 'W' for p in (a, b)]
    out = {}
    for s in SIDES:
        P = _pairs(G, s)
        pts = [rot(p, s) for k, a, b in G if k in 'WG' for p in (a, b)]        # a glazed balcony is part of the house: the chains stay outside it
        vmin = min(v for u, v in pts); vs = [v for p in P for v in p[2:]]; mid = (min(vs) + max(vs)) / 2
        keep = []
        for p in sorted((p for p in P if p[2] < mid), key=lambda p: p[2]):
            if not any(abs(p[0] - k[0]) < 120 and abs(p[1] - k[1]) < 120 for k in keep): keep.append(p)
        us = [u for u, v in pts]
        br = sorted({u for p in keep for u in p[:2]} | {round(min(us)), round(max(us))})   # outer corners always
        out[s] = dict(breaks=br, v0=vmin - base, v1=vmin - base - gap, v2=vmin - base - 2 * gap)
    return out


def back(u, v, s):      # side frame -> drawing
    return {'B': (u, v), 'T': (u, -v), 'L': (v, u), 'R': (-v, u)}[s]


def panes(path, win, glass_layer='玻璃'):
    """one entry per closed window outline: length along the wall, centre, room-side normal unknown (0, 0), noted sizes"""
    from shapely.geometry import Polygon
    out = []
    for e in ezdxf.readfile(path).modelspace().query(f'LWPOLYLINE[layer=="{glass_layer}"]'):
        pts = [p[:2] for p in e.get_points('xy')]
        if not e.closed or len(pts) < 4 or not all(win[0] < x < win[2] and win[1] < y < win[3] for x, y in pts): continue
        c = list(Polygon(pts).minimum_rotated_rectangle.exterior.coords)
        a, b = sorted((math.dist(c[0], c[1]), math.dist(c[1], c[2])))
        long = (c[1][0] - c[0][0], c[1][1] - c[0][1]) if math.dist(c[0], c[1]) == b else (c[2][0] - c[1][0], c[2][1] - c[1][1])
        if b < 300: continue                                  # the end of a frame, not a window
        out.append(dict(w=round(b), at=(sum(p[0] for p in c[:4]) / 4, sum(p[1] for p in c[:4]) / 4), depth=a,
                        n=(-long[1] / b, long[0] / b), **marks.window(e)))
    return out


def windows(G):
    """glass line pairs -> [(x0, y0, x1, y1, horizontal)] one per window (outer glass line)"""
    gl = [(a, b) for k, a, b in G if k == 'G']; seen, out = [], []
    for a, b in gl:
        h = abs(a[1] - b[1]) < 1
        key = (round(min(a[0], b[0]) if h else a[0]), round(a[1] if h else min(a[1], b[1])))
        lo, hi = (min(a[0], b[0]), max(a[0], b[0])) if h else (min(a[1], b[1]), max(a[1], b[1]))
        c = a[1] if h else a[0]
        if any(o[4] == h and abs(o[5] - c) < 200 and min(hi, o[3]) - max(lo, o[2]) > 0.5 * (hi - lo) for o in seen): continue
        seen.append((None, None, lo, hi, h, c)); out.append((lo, hi, c, h))
    return out


class Out:
    def __init__(self, job, dim_layer, dim_style):
        self.doc = ezdxf.new('R2018', setup=True); self.ms = self.doc.modelspace(); self.j = Job(job) if job else None
        import fonts; fonts.style(self.doc)
        self.dl, self.ds = dim_layer, dim_style
        if self.j: self.j.raw(f'(command "_.-dimstyle" "_r" {q(dim_style)})')
    def dim(self, p0, p1, loc, horiz):
        d = self.ms.add_linear_dim(base=loc, p1=p0, p2=p1, angle=0 if horiz else 90, dxfattribs={'layer': self.dl}); d.render()
        if self.j: self.j.raw(f'(ca-dimlin {q(self.dl)} {n(p0[0])} {n(p0[1])} {n(p1[0])} {n(p1[1])} {n(loc[0])} {n(loc[1])})')
    def tx(self, ly, s, x, y, h, st):
        t = self.ms.add_text(s, dxfattribs={'layer': ly, 'height': h, 'insert': (x, y)})
        if self.j:
            self.j.raw(f'(ca-lay {q(ly)} 7 "Continuous")')
            self.j.raw(f'(entmake (list (cons 0 "TEXT") (cons 8 {q(ly)}) (cons 7 (if (tblsearch "STYLE" {q(st)}) {q(st)} "Standard")) '
                       f'(list 10 {n(x)} {n(y)} 0.0) (cons 40 {n(h)}) (cons 1 {q(s)})))')

        return t

def build(path, win, out, job=None, dim_layer='A-DIMENSION', dim_style='橘子外部标记', base=1000, gap=300, **kw):
    G, T, D = read(path, win, dim_layer=dim_layer, **kw)
    C = chains(G, base, gap); o = Out(job, dim_layer, dim_style)
    for s, c in C.items():
        br, h = c['breaks'], s in 'BT'
        for a, b in zip(br, br[1:]):
            o.dim(back(a, c['v0'], s), back(b, c['v0'], s), back(a, c['v1'], s), h)
        o.dim(back(br[0], c['v0'], s), back(br[-1], c['v0'], s), back(br[0], c['v2'], s), h)
    tags = 0
    for t in T:                                     # existing tags copied as they are
        o.tx(t['ly'], t['s'], t['x'], t['y'], t['h'], t['st']); tags += 1
    new, unknown = 0, 0
    glass = panes(path, win) or [dict(w=round(hi - lo), at=((lo + hi) / 2, c) if h else (c, (lo + hi) / 2), n=(0, 1) if h else (1, 0), depth=0)
                                 for lo, hi, c, h in windows(G) if hi - lo >= 300]
    middle = [sum(v) / max(1, len(v)) for v in zip(*(p for k, a, b in G if k == 'W' for p in (a, b)))]
    for g in glass:                                 # windows without a W: tag nearby
        cx, cy = g['at']
        if any(t['s'].startswith('W') and abs(t['x'] - cx) < 2500 and abs(t['y'] - cy) < 2500 for t in T): continue
        nx, ny = g['n']
        if (middle[0] - cx) * nx + (middle[1] - cy) * ny < 0: nx, ny = -nx, -ny               # into the plan
        rows = [f"W:{g['w']}"] + [f'{name}:{round(g[key])}' for name, key in (('H', 'height'), ('LD', 'sill')) if g.get(key)]
        unknown += len(rows) < 3
        for k, line in enumerate(rows):
            t = o.tx('標高', line, cx + nx * 300, cy + ny * 300 - 210 * k, 150, '工程体')
            new += 1
            marks.tag(t, 'window', (cx, cy), (nx, ny))
    if unknown: print(f'note: 窗高或离地高没有标注的窗 {unknown} 樘，请现场量取后补在图上')
    o.doc.saveas(out)
    if o.j: o.j.save(f'"chains={2 * len(C)} tags={tags} new={new}"')
    return C, D, tags, new


def compare(C, D):
    """user's dims in the window vs generated chains: per side matched / extra / missing breaks"""
    ch = collections.defaultdict(set)
    for d in D:
        h = round(d['ang']) % 180 == 0; i = 0 if h else 1
        for p in (d['a'], d['b']): ch[('H' if h else 'V', round(d['p'][1 - i]))].add(round(p[i]))
    rep = []
    for s, c in C.items():
        loc = c['v1']; key = ('H', round(back(0, loc, s)[1])) if s in 'BT' else ('V', round(back(0, loc, s)[0]))
        near = [k for k in ch if k[0] == key[0] and abs(k[1] - key[1]) <= 50]
        u = set(ch[near[0]]) if near else set(); g = {round(back(b, loc, s)[0 if s in 'BT' else 1]) for b in c['breaks']}   # side frame -> drawing (abs() broke on negative coords)
        rep.append(f'{s}: dim line {"at" if near else "NOT within 50 of"} user chain; breaks gen {len(g)} user {len(u)}; '
                   f'extra {sorted(g - u)} missing {sorted(u - g)}')
    return rep


def main():
    a = argparse.ArgumentParser(); a.add_argument('dxf'); a.add_argument('--win', nargs=4, type=float, required=True)
    a.add_argument('--out', default='out/survey_preview.dxf'); a.add_argument('--job')
    a.add_argument('--wall-layers', default='0'); a.add_argument('--compare', action='store_true')
    r = a.parse_args()
    C, D, tags, new = build(r.dxf, r.win, r.out, r.job, wall_layers=tuple(r.wall_layers.split(',')))
    print(f'chains {2 * len(C)}, copied tags {tags}, placeholder tags {new} -> {r.out}' + (f', lisp/jobs/{r.job}.lsp' if r.job else ''))
    if r.compare: print('\n'.join(compare(C, D)))


if __name__ == '__main__':
    main()
