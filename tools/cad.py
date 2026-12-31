#!/usr/bin/env python3
"""Read AutoCAD dumps written by lisp/cadauto.lsp and answer questions about them as TEXT.

Images cost far more tokens than text, so prefer: summary / texts / frames / align.
Use `render` only for a final visual check, at small size.

  .venv/bin/python tools/cad.py summary out/dump.txt [--win x0 y0 x1 y1]
  .venv/bin/python tools/cad.py texts   out/dump.txt [--win ...] [--min-h 100]
  .venv/bin/python tools/cad.py frames  out/dump.txt [--block tukuang1111]
  .venv/bin/python tools/cad.py lines   out/dump.txt --win ... [--layer 0] [--min-len 800]
  .venv/bin/python tools/cad.py align   A.txt B.txt [--layer 0] [--win-a ...] [--win-b ...]   -> dx dy to move B onto A
  .venv/bin/python tools/cad.py clash   out/dump.txt [--layer 吊顶]  -> ceiling drawn over to-ceiling (X) cabinets
  .venv/bin/python tools/cad.py log [-n 5]                      -> last lines of out/log.txt, decoded
  .venv/bin/python tools/cad.py render  out/dump.txt --win x0 y0 x1 y1 [--px 900] [--grid 1000] [--overlay B.txt dx dy] -o out/view.png
"""
import argparse, collections, math, os, re
from functools import lru_cache

ESC = re.compile(r'\\U\+([0-9A-Fa-f]{4})')
FMT = re.compile(r'\\[fFCcHhWwQqAaTpLlOoKk][^;\\]*;?')


def read_text(path):
    """AutoCAD (zh-TW Mac) writes cp950 with \\U+XXXX for chars outside Big5."""
    with open(path, 'rb') as source:
        raw = source.read()
    try:
        t = raw.decode('utf-8')
    except UnicodeDecodeError:
        t = raw.decode('cp950', 'replace')
    return ESC.sub(lambda m: chr(int(m.group(1), 16)), t).replace('\r', '')


class Ent:
    """one drawn thing. handle '-' = a line inside a block; inst = innermost block instance id (-1 loose), blk = its
    block name; block = the block name of an INSERT record; rot = text rotation (degrees); mid = the middle of a text as
    drawn (DXF only: pts[0] is its insertion point, which is a corner or the middle depending on how it is aligned)"""
    __slots__ = ('typ', 'layer', 'color', 'handle', 'segs', 'circles', 'arcs', 'text', 'block', 'pts', 'h', 'inst', 'blk', 'rot', 'mid', 'linetype', 'dash_pattern')

    def __init__(self, typ, layer, color='BL', handle='-', inst=-1, blk=None):
        self.typ, self.layer, self.color, self.handle, self.inst, self.blk = typ, layer, color, handle, inst, blk
        self.segs, self.circles, self.arcs, self.pts = [], [], [], []
        self.text = self.block = self.mid = None
        self.h = 0.0; self.rot = 0.0
        self.linetype, self.dash_pattern = 'Continuous', ()

    def bbox(self):
        xs = [p[0] for p in self.pts] + [c[0] - c[2] for c in self.circles] + [c[0] + c[2] for c in self.circles] \
            + [a[0] - a[2] for a in self.arcs] + [a[0] + a[2] for a in self.arcs]
        ys = [p[1] for p in self.pts] + [c[1] - c[2] for c in self.circles] + [c[1] + c[2] for c in self.circles] \
            + [a[1] - a[2] for a in self.arcs] + [a[1] + a[2] for a in self.arcs]
        return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def load(path):
    if isinstance(path, (list, tuple)): return list(path)   # already loaded: callers can pass the entity list instead of a file name
    if str(path).lower().endswith('.dxf'):          # DXF saved from AutoCAD: read without AutoCAD (tools/dxf.py)
        import dxf
        return dxf.load(path)
    ents, cur, poly, closed = [], None, [], False

    def flush():
        nonlocal poly, closed
        if cur is not None and len(poly) > 1:
            p = poly + ([poly[0]] if closed else [])
            cur.segs += list(zip(p, p[1:]))
        poly, closed = [], False

    for l in read_text(path).split('\n'):
        if l.startswith('E '):
            flush()
            m = re.match(r'E (\S+) \|(.*)\| (\S+)(?: (\S+))?', l)
            if not m:
                cur = None
                continue
            cur = Ent(m[1], m[2], m[3], m[4] or '-')
            ents.append(cur)
        elif cur is None:
            continue
        elif l.startswith('P '):
            v = list(map(float, l.split()[1:5]))
            cur.segs.append(((v[0], v[1]), (v[2], v[3])))
            cur.pts += [(v[0], v[1]), (v[2], v[3])]
        elif l.startswith('V '):
            v = tuple(map(float, l.split()[1:3]))
            poly.append(v)
            cur.pts.append(v)
        elif l == 'CLOSED':
            closed = True
        elif l.startswith('C '):
            x, y, r = map(float, l.split()[1:4])
            cur.circles.append((x, y, r))
            cur.pts.append((x, y))
        elif l.startswith('A '):
            x, y, r, a0, a1 = map(float, l.split()[1:6])
            cur.arcs.append((x, y, r, a0, a1))
            cur.pts.append((x, y))
        elif l.startswith('T '):
            p = l.split(' ', 4)
            cur.pts.append((float(p[1]), float(p[2])))
            cur.h = float(p[3])
            cur.text = FMT.sub('', p[4] if len(p) > 4 else '').replace('\\P', ' / ').replace('{', '').replace('}', '').strip()
        elif l.startswith('B '):
            p = l.split()
            cur.pts.append((float(p[1]), float(p[2])))
            cur.block = l.split('|')[1] if '|' in l else ''
        elif l.startswith('D '):
            v = list(map(float, l.split()[1:5]))
            cur.pts.append((v[0], v[1]))
    flush()
    return ents


def inwin(e, w):
    if not w:
        return True
    return bool(e.pts) and all(w[0] <= x <= w[2] and w[1] <= y <= w[3] for x, y in e.pts)


def shift(ents, dx, dy):
    for e in ents:
        e.segs = [((a[0] + dx, a[1] + dy), (b[0] + dx, b[1] + dy)) for a, b in e.segs]
        e.pts = [(x + dx, y + dy) for x, y in e.pts]
        e.circles = [(x + dx, y + dy, r) for x, y, r in e.circles]
        e.arcs = [(x + dx, y + dy, r, a0, a1) for x, y, r, a0, a1 in e.arcs]


def cmd_summary(a):
    E = [e for e in load(a.file) if inwin(e, a.win)]
    print(f'{len(E)} entities')
    try:
        import dxf
        if a.file.lower().endswith('.dxf') and dxf.skipped_line(): print(dxf.skipped_line())
    except ImportError:
        pass
    print('types:', dict(collections.Counter(e.typ for e in E).most_common()))
    print('layers:', collections.Counter(e.layer for e in E).most_common(30))
    print('blocks:', collections.Counter(e.block for e in E if e.block).most_common(20))
    xs = [p[0] for e in E for p in e.pts]
    ys = [p[1] for e in E for p in e.pts]
    if xs:
        print(f'extent x {min(xs):.0f}..{max(xs):.0f}  y {min(ys):.0f}..{max(ys):.0f}')


def cmd_texts(a):
    E = [e for e in load(a.file) if e.text and inwin(e, a.win) and e.h >= a.min_h]
    E.sort(key=lambda e: (-round(e.pts[0][1], -2), e.pts[0][0]))
    for e in E:
        print(f'{e.pts[0][0]:.0f},{e.pts[0][1]:.0f} h{e.h:.0f} [{e.layer}] {e.text[:70]}')


def cmd_frames(a):
    F = sorted((e.pts[0] for e in load(a.file) if e.block and re.fullmatch(a.block, e.block)), key=lambda p: (-p[1], p[0]))
    for i, p in enumerate(F, 1):
        print(f'{i:2d}  {p[0]:.0f}, {p[1]:.0f}')


def axes(ents, layer, min_len):
    vx, hy = collections.Counter(), collections.Counter()
    for e in ents:
        if layer and e.layer != layer:
            continue
        for (x0, y0), (x1, y1) in e.segs:
            if abs(x0 - x1) < 1 and abs(y0 - y1) > min_len:
                vx[round(x0)] += abs(y0 - y1)
            elif abs(y0 - y1) < 1 and abs(x0 - x1) > min_len:
                hy[round(y0)] += abs(x0 - x1)
    return vx, hy


def best(A, B):
    sc = collections.Counter()
    for a in A:
        for b in B:
            sc[a - b] += min(A[a], B[b])
    return sc.most_common(3)


def cmd_lines(a):
    vx, hy = axes([e for e in load(a.file) if inwin(e, a.win)], a.layer, a.min_len)
    print('vertical x:', sorted(vx))
    print('horizontal y:', sorted(hy))


def cmd_align(a):
    A = [e for e in load(a.a) if inwin(e, a.win_a)]
    B = [e for e in load(a.b) if inwin(e, a.win_b)]
    ax, ay = axes(A, a.layer, 800)
    bx, by = axes(B, a.layer_b or a.layer, 800)
    dx, dy = best(ax, bx), best(ay, by)
    print('dx candidates (offset, score):', dx)
    print('dy candidates (offset, score):', dy)
    if dx and dy:
        print(f'MOVE B BY  dx={dx[0][0]}  dy={dy[0][0]}')


def aci(n):
    base = {1: '#e00', 2: '#c90', 3: '#0a0', 4: '#0aa', 5: '#22f', 6: '#c0c', 7: '#000', 8: '#777', 9: '#aaa'}
    if n in base:
        return base[n]
    if 10 <= n <= 249:
        import colorsys
        r, g, b = colorsys.hsv_to_rgb(((n - 10) // 10) * 15 / 360, 1 if n % 10 < 5 else .5, .85)
        return '#%02x%02x%02x' % (int(r * 255), int(g * 255), int(b * 255))
    return '#888'


def render(file, win, output, *, px=900, grid=0, layers=None, labels=False, overlay=None):
    """Draw a square PNG from CAD primitives using Pillow."""
    from PIL import Image, ImageDraw, ImageFont

    left, bottom, right, top = win
    if not all(map(math.isfinite, win)) or right <= left or top <= bottom:
        raise ValueError('預覽範圍須為有效矩形')
    if not 1 <= px <= 4096 or not math.isfinite(grid) or grid < 0:
        raise ValueError('預覽尺寸或格線間距無效')
    side = max(right - left, top - bottom)
    left = (left + right - side) / 2
    bottom = (bottom + top - side) / 2
    supersample = 2
    size = px * supersample
    scale = size / side
    image = Image.new('RGB', (size, size), 'white')
    draw = ImageDraw.Draw(image)
    show = (left, bottom, left + side, bottom + side)

    def point(x, y):
        return (x - left) * scale, size - (y - bottom) * scale

    @lru_cache(maxsize=64)
    def font(height):
        for name in (
            '/System/Library/Fonts/STHeiti Light.ttc',
            '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
            'DejaVuSans.ttf',
        ):
            try:
                return ImageFont.truetype(name, height)
            except OSError:
                pass
        return ImageFont.load_default(size=height)

    if grid:
        if side / grid > size:
            raise ValueError('格線間距小於預覽解析度')
        x = math.ceil(left / grid) * grid
        while x < show[2]:
            pixel, _ = point(x, bottom)
            draw.line((pixel, 0, pixel, size), fill='#ffdddd', width=1)
            draw.text((pixel + 4, 2), f'{x / 1000:g}', fill='#dd3333', font=font(20))
            x += grid
        y = math.ceil(bottom / grid) * grid
        while y < show[3]:
            _, pixel = point(left, y)
            draw.line((0, pixel, size, pixel), fill='#ffdddd', width=1)
            draw.text((4, pixel - 22), f'{y / 1000:g}', fill='#dd3333', font=font(20))
            y += grid

    colors = {}
    if layers and os.path.exists(layers):
        for row in read_text(layers).splitlines():
            layer, _, value = row.partition('|')
            color = value.split('|', 1)[0]
            if color.lstrip('-').isdigit():
                colors[layer] = int(color)

    width = supersample
    def paint(entities, override=None):
        for entity in entities:
            bounds = entity.bbox()
            if not bounds or bounds[2] < left or bounds[0] > show[2] or bounds[3] < bottom or bounds[1] > show[3]:
                continue
            color = colors.get(entity.layer, 7)
            if entity.color.isdigit() and 0 < int(entity.color) < 256:
                color = int(entity.color)
            color = override or aci(color)
            for a, b in entity.segs:
                draw.line((point(*a), point(*b)), fill=color, width=width)
            for x, y, radius in entity.circles:
                draw.ellipse((point(x - radius, y + radius), point(x + radius, y - radius)),
                             outline=color, width=width)
            for x, y, radius, start, end in entity.arcs:
                if end < start:
                    end += math.tau
                bbox = (point(x - radius, y + radius), point(x + radius, y - radius))
                draw.arc(bbox, -math.degrees(end), -math.degrees(start), fill=color, width=width)
            if labels and entity.text and entity.pts:
                height = min(size, max(8 * supersample, round(entity.h * scale)))
                draw.text(point(*entity.pts[0]), entity.text[:40], anchor='ls', fill=color, font=font(height))

    paint(load(file))
    if overlay:
        path, dx, dy = overlay
        entities = load(path)
        shift(entities, float(dx), float(dy))
        paint(entities, '#0050ff')
    image.resize((px, px), Image.Resampling.LANCZOS).save(output, format='PNG')


def cmd_render(a):
    try:
        render(a.file, a.win, a.o, px=a.px, grid=a.grid, layers=a.layers, labels=a.labels, overlay=a.overlay)
    except (OSError, ValueError) as exc:
        raise SystemExit(f'無法產生預覽：{exc}') from None
    print(a.o)


def cmd_clash(a):
    """to-ceiling cabinets (cells with both diagonals, user's convention) that have ceiling geometry over them"""
    E = [e for e in load(a.file) if inwin(e, a.win)]
    cl = []
    for e in E:
        if e.layer == a.layer or e.typ != 'LINE':
            continue
        (x0, y0), (x1, y1) = e.segs[0]
        if abs(x0 - x1) > 150 and abs(y0 - y1) > 150:
            b = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            for c in cl:
                if b[0] <= c[2] + 5 and c[0] <= b[2] + 5 and b[1] <= c[3] + 5 and c[1] <= b[3] + 5:
                    c[:] = [min(c[0], b[0]), min(c[1], b[1]), max(c[2], b[2]), max(c[3], b[3])]; break
            else:
                cl.append(b)
    def along(sg):
        (p, q_), (r, t) = sg
        return [(p + (r - p) * k / 8, q_ + (t - q_) * k / 8) for k in range(9)]
    n = 0
    for c in cl:
        if c[2] - c[0] < 250 or c[3] - c[1] < 250:
            continue
        hits = [e for e in E if e.layer == a.layer and any(c[0] + 20 < x < c[2] - 20 and c[1] + 20 < y < c[3] - 20 for sg in e.segs for x, y in along(sg))]
        n += bool(hits)
        print(f'cabinet {c[0]:.0f},{c[1]:.0f}-{c[2]:.0f},{c[3]:.0f}: {len(hits)} ceiling objects over it' + ('  <-- CLASH' if hits else ''))
    print('clashes:', n)


def cmd_diff(a):
    """what changed between two dumps of the same drawing (by handle): counts per layer, so a change survey
    is one command instead of an investigation. Only look closer where it touches the sheet you will draw."""
    A = {e.handle: e for e in load(a.a) if inwin(e, a.win) and e.handle != '-'}
    B = {e.handle: e for e in load(a.b) if inwin(e, a.win) and e.handle != '-'}
    gone = collections.Counter(A[h].layer for h in A.keys() - B.keys())
    new = collections.Counter(B[h].layer for h in B.keys() - A.keys())
    moved = collections.Counter(B[h].layer for h in A.keys() & B.keys() if A[h].pts[:1] != B[h].pts[:1] or A[h].layer != B[h].layer)
    print(f'removed {sum(gone.values())}: {gone.most_common(8)}')
    print(f'added   {sum(new.values())}: {new.most_common(8)}')
    print(f'changed {sum(moved.values())}: {moved.most_common(8)}')
    for title, hs in (('added', B.keys() - A.keys()), ('removed', A.keys() - B.keys())):
        pts = [(A.get(h) or B.get(h)).pts[0] for h in hs if (A.get(h) or B.get(h)).pts]
        if pts:
            xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
            print(f'{title} extent: x {min(xs):.0f}..{max(xs):.0f}  y {min(ys):.0f}..{max(ys):.0f}')


def cmd_log(a):
    t = read_text(a.file)
    open(os.path.join(os.path.dirname(a.file), '日志(可读).txt'), 'w').write(t)   # readable copy for the user
    for l in t.split('\n')[-a.n - 1:]:
        if l: print(l)


def main():
    P = argparse.ArgumentParser()
    S = P.add_subparsers(dest='cmd', required=True)
    win = dict(nargs=4, type=float, metavar=('X0', 'Y0', 'X1', 'Y1'))
    p = S.add_parser('summary'); p.add_argument('file'); p.add_argument('--win', **win)
    p = S.add_parser('texts'); p.add_argument('file'); p.add_argument('--win', **win); p.add_argument('--min-h', type=float, default=0)
    p = S.add_parser('frames'); p.add_argument('file'); p.add_argument('--block', default='tukuang.*')
    p = S.add_parser('lines'); p.add_argument('file'); p.add_argument('--win', **win); p.add_argument('--layer', default='0'); p.add_argument('--min-len', type=float, default=800)
    p = S.add_parser('align'); p.add_argument('a'); p.add_argument('b'); p.add_argument('--layer', default='0'); p.add_argument('--layer-b')
    p.add_argument('--win-a', **win); p.add_argument('--win-b', **win)
    p = S.add_parser('render'); p.add_argument('file'); p.add_argument('--win', required=True, **win); p.add_argument('--px', type=int, default=900)
    p.add_argument('--grid', type=float, default=0); p.add_argument('--layers', default='out/layers.txt'); p.add_argument('--labels', action='store_true')
    p.add_argument('--overlay', nargs=3, metavar=('FILE', 'DX', 'DY')); p.add_argument('-o', default='out/view.png')
    p = S.add_parser('clash'); p.add_argument('file'); p.add_argument('--layer', default='吊顶'); p.add_argument('--win', **win)
    p = S.add_parser('diff'); p.add_argument('a'); p.add_argument('b'); p.add_argument('--win', **win)
    p = S.add_parser('log'); p.add_argument('file', nargs='?', default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'out', 'log.txt')); p.add_argument('-n', type=int, default=5)
    a = P.parse_args()
    globals()['cmd_' + a.cmd](a)


if __name__ == '__main__':
    main()
