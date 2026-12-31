"""See a finished drawing set the way a person does: every sheet as one picture, and every text with the box it fills.

    .venv/bin/python tools/sheet_view.py 整套施工图.dxf --out 文件夹 [--sheet 插座] [--zoom x0 y0 x1 y1] [--px 1560]

Pictures are for looking; the boxes (`texts`) are what the quality check measures. Text is laid out with the widths
measured in AutoCAD (a CJK character 0.92 h, the others 0.72 h), so an overlap here is an overlap on the user's screen.
"""
import argparse
import math
import os
import re
from collections import namedtuple

import ezdxf
from ezdxf.addons.drawing import Frontend, RenderContext
from ezdxf.addons.drawing.backend import Backend
from ezdxf.addons.drawing.config import BackgroundPolicy, ColorPolicy, Configuration, LineweightPolicy
from shapely.geometry import Polygon, box

CJK_W, LATIN_W = 0.92, 0.72
Text = namedtuple('Text', 'text h box layer entity')              # one line of text: its string, height, quad polygon
Sheet = namedtuple('Sheet', 'title win')


def width(text, h):
    return sum((CJK_W if ord(ch) > 127 else LATIN_W) * h for ch in text)


def _lines_of(e):
    """[(string, height, origin of its baseline start, unit vector along it)] of one TEXT / ATTRIB / MTEXT."""
    if e.dxftype() == 'MTEXT':
        h = e.dxf.char_height
        rot = e.get_rotation() if hasattr(e, 'get_rotation') else e.dxf.get('rotation', 0)
        rows = []
        limit = e.dxf.get('width', 0) or 0
        for row in e.plain_text(split=True):
            cur = ''
            for ch in row:
                if limit > h and cur and width(cur + ch, h) > limit * 1.02:
                    rows.append(cur)
                    cur = ''
                cur += ch
            rows.append(cur)
        pitch = h * 5 / 3 * (e.dxf.get('line_spacing_factor', 1) or 1)
        at = e.dxf.get('attachment_point', 1) - 1
        hor, ver = at % 3, at // 3
        total = h + pitch * (len(rows) - 1)
        top = {0: 0, 1: total / 2, 2: total}[ver]
        local = [(row, -width(row, h) * hor / 2, top - h - k * pitch) for k, row in enumerate(rows)]
        p, wf = e.dxf.insert, 1
    else:
        h, rot, wf = e.dxf.height, e.dxf.get('rotation', 0), e.dxf.get('width', 1) or 1
        text = e.plain_text() if hasattr(e, 'plain_text') else e.dxf.text
        align, p, _ = e.get_placement()
        name = align.name
        w = width(text, h) * wf
        dx = 0 if 'LEFT' in name else -w if 'RIGHT' in name else -w / 2
        dy = -h if name.startswith('TOP') else -h / 2 if name.startswith('MIDDLE') else 0
        local = [(text, dx, dy)]
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot))
    return [(t, h, wf, (p[0] + x * c - y * s, p[1] + x * s + y * c), (c, s)) for t, x, y in local if t.strip()]


def text_boxes(e):
    out = []
    for t, h, wf, (x, y), (c, s) in _lines_of(e):
        w = width(t, h) * wf
        out.append(Text(t, h, Polygon([(x, y), (x + w * c, y + w * s), (x + w * c - h * s, y + w * s + h * c), (x - h * s, y + h * c)]),
                        e.dxf.layer, e))
    return out


def flat(entities):
    """Entities as they are seen: blocks and dimensions taken apart."""
    for e in entities:
        if e.dxftype() in ('INSERT', 'DIMENSION'):
            try:
                for part in e.virtual_entities():
                    if part.dxf.layer == '0':                       # inside a block, layer 0 means the layer of the block
                        part.dxf.layer = e.dxf.layer
                    yield from flat([part])
            except Exception:
                continue
            yield from getattr(e, 'attribs', ())
        else:
            yield e


def sheets(doc):
    """The sheets of a set, left to right: each frame with its title 「- 图名 -」."""
    ms = doc.modelspace()
    frames = []
    for e in ms.query('LWPOLYLINE[layer=="图框"]'):
        pts = [p[:2] for p in e.get_points('xy')]
        if len(pts) >= 4:
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            frames.append((min(xs), min(ys), max(xs), max(ys)))
    out = []
    for f in sorted(set(tuple(round(v) for v in f) for f in frames)):
        if any(o.win[0] <= f[0] and o.win[2] >= f[2] and o.win[1] <= f[1] and o.win[3] >= f[3] for o in out):
            continue
        title = ''
        for e in ms.query('TEXT MTEXT'):
            t = e.plain_text() if e.dxftype() == 'MTEXT' else e.dxf.text
            p = e.get_placement()[1] if e.dxftype() == 'TEXT' else e.dxf.insert
            if f[0] <= p[0] <= f[2] and f[1] <= p[1] <= f[3] and (m := re.fullmatch(r'-\s*(.+?)\s*-', t.strip())):
                title = m[1]
        out.append(Sheet(title, f))
    return out


def texts(doc, win):
    area = box(*win)
    return [t for e in flat(doc.modelspace()) if e.dxftype() in ('TEXT', 'MTEXT', 'ATTRIB') for t in text_boxes(e) if t.box.intersects(area)]


class _Picture(Backend):
    def __init__(self, win, px, factor=2):
        from PIL import Image, ImageDraw
        super().__init__()
        self.win, self.k = win, px * factor / (win[2] - win[0])
        self.size = (px * factor, round((win[3] - win[1]) * self.k))
        self.factor = factor
        self.image = Image.new('RGB', self.size, 'white')
        self.draw = ImageDraw.Draw(self.image)

    def at(self, p):
        return (p[0] - self.win[0]) * self.k, (self.win[3] - p[1]) * self.k

    def pen(self, props):
        return props.color[:7], max(self.factor, round(props.lineweight * 100 * self.k))       # paper mm at 1:100

    def set_background(self, color): pass
    def draw_image(self, image_data, properties): pass
    def clear(self): pass

    def draw_point(self, pos, properties):
        x, y = self.at(pos)
        self.draw.ellipse((x - 2, y - 2, x + 2, y + 2), fill=self.pen(properties)[0])

    def draw_line(self, start, end, properties):
        color, w = self.pen(properties)
        self.draw.line((*self.at(start), *self.at(end)), fill=color, width=w)

    def draw_solid_lines(self, lines, properties):
        for a, b in lines:
            self.draw_line(a, b, properties)

    def draw_path(self, path, properties):
        color, w = self.pen(properties)
        self.draw.line([self.at(p) for p in path.flattening(4)], fill=color, width=w, joint='curve')

    def draw_filled_paths(self, paths, properties):
        for path in paths:
            pts = [self.at(p) for p in path.flattening(4)]
            if len(pts) > 2:
                self.draw.polygon(pts, fill=self.pen(properties)[0])

    def draw_filled_polygon(self, points, properties):
        pts = [self.at(p) for p in points.vertices()]
        if len(pts) > 2:
            self.draw.polygon(pts, fill=self.pen(properties)[0])

    def text(self, e, color):
        from PIL import Image, ImageDraw
        for t, h, wf, (x, y), (c, s) in _lines_of(e):
            hp = h * self.k
            if hp < 3:
                continue
            w = width(t, h) * wf * self.k
            pad = round(hp)
            mask = Image.new('L', (round(w) + 2 * pad, round(hp) + 2 * pad), 0)
            d, cx = ImageDraw.Draw(mask), float(pad)
            for ch in t:
                wide = ord(ch) > 127
                adv = (CJK_W if wide else LATIN_W) * hp * wf
                d.text((cx + adv / 2, pad + hp * (1.0 if not wide else 0.92)), ch, font=_font(round(hp * (0.98 if wide else 1.22))), fill=255, anchor='ms')
                cx += adv
            ang = math.degrees(math.atan2(s, c))
            # centre of the text box, where the rotated mask has its centre
            ux, uy = w / self.k / 2, h / 2
            px, py = self.at((x + ux * c - uy * s, y + ux * s + uy * c))
            turned = mask.rotate(ang, expand=True, resample=Image.Resampling.BICUBIC) if abs(ang) > 0.1 else mask
            self.image.paste(Image.new('RGB', turned.size, color), (round(px - turned.width / 2), round(py - turned.height / 2)), turned)

    def finished(self):
        from PIL import Image
        return self.image.resize((self.size[0] // self.factor, self.size[1] // self.factor), Image.Resampling.LANCZOS)


_FONTS = {}


def _font(size):
    from PIL import ImageFont
    if size not in _FONTS:
        for name in ('/System/Library/Fonts/STHeiti Medium.ttc', '/Library/Fonts/Arial Unicode.ttf',
                     '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc'):
            if os.path.exists(name):
                _FONTS[size] = ImageFont.truetype(name, size)
                break
        else:
            _FONTS[size] = ImageFont.load_default(size=size)
    return _FONTS[size]


class _Frontend(Frontend):
    def __init__(self, ctx, picture, config):
        super().__init__(ctx, picture, config=config)
        self.picture, self.later = picture, []

    def draw_text_entity(self, entity, properties): self.later.append((entity, properties.color[:7]))
    draw_mtext_entity = draw_text_entity


def image(doc, win, px=1560):
    """The window drawn on white, texts last (they are read on top of the lines)."""
    pic = _Picture(win, px)
    ctx = RenderContext(doc)
    front = _Frontend(ctx, pic, Configuration(background_policy=BackgroundPolicy.WHITE, color_policy=ColorPolicy.COLOR,
                                              lineweight_policy=LineweightPolicy.ABSOLUTE, min_lineweight=0.05))
    ctx.set_current_layout(doc.modelspace())
    ctx.current_layout_properties.set_colors('#ffffff')          # as printed: colour 7 is black
    near = box(*win)
    from ezdxf import bbox
    cache = bbox.Cache()

    def seen(e):
        b = bbox.extents([e], fast=True, cache=cache)
        return not b.has_data or near.intersects(box(b.extmin.x, b.extmin.y, b.extmax.x, b.extmax.y))
    front.draw_entities([e for e in doc.modelspace() if seen(e)])
    for e, color in front.later:
        pic.text(e, color)
    return pic.finished()


def pdf(pages, path, scale=100):
    """Pages = [(picture with a palette, its width on the drawing in mm)] -> one file that prints at true scale."""
    import zlib
    out, places = bytearray(b'%PDF-1.4\n'), []

    def put(body):
        places.append(len(out))
        out.extend(f'{len(places)} 0 obj\n'.encode() + body + b'\nendobj\n')
        return len(places)

    def stream(head, data):
        data = zlib.compress(data, 9)
        return f'<<{head}/Filter/FlateDecode/Length {len(data)}>>stream\n'.encode() + data + b'\nendstream'
    root, tree = 1, 2                                                # written last, numbered first
    places += [0, 0]
    kids = []
    for image, wide in pages:
        w = wide / scale * 72 / 25.4
        h = w * image.height / image.width
        colours = bytes(image.getpalette('RGB'))
        picture_no = put(stream(f'/Type/XObject/Subtype/Image/Width {image.width}/Height {image.height}/BitsPerComponent 8'
                                f'/ColorSpace[/Indexed/DeviceRGB {len(colours) // 3 - 1}<{colours.hex()}>]', image.tobytes()))
        content = put(stream('', f'q {w:.3f} 0 0 {h:.3f} 0 0 cm /I Do Q'.encode()))
        kids.append(put(f'<</Type/Page/Parent {tree} 0 R/MediaBox[0 0 {w:.3f} {h:.3f}]/Contents {content} 0 R/Resources<</XObject<</I {picture_no} 0 R>>>>>>'.encode()))
    for no, body in ((root, f'<</Type/Catalog/Pages {tree} 0 R>>'), (tree, f'<</Type/Pages/Count {len(kids)}/Kids[{" ".join(f"{k} 0 R" for k in kids)}]>>')):
        places[no - 1] = len(out)
        out.extend(f'{no} 0 obj\n{body}\nendobj\n'.encode())
    start = len(out)
    out.extend(f'xref\n0 {len(places) + 1}\n0000000000 65535 f \n'.encode() + b''.join(f'{p:010d} 00000 n \n'.encode() for p in places)
               + f'trailer<</Size {len(places) + 1}/Root {root} 0 R>>\nstartxref\n{start}\n%%EOF\n'.encode())
    with open(path, 'wb') as file:
        file.write(out)


def picture(doc, win, path, px=1560):
    image(doc, win, px).save(path)


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('dxf')
    a.add_argument('--out', required=True)
    a.add_argument('--sheet', default='', help='只画图名含这几个字的图')
    a.add_argument('--zoom', nargs=4, type=float, help='只画图框里的一块（0–1 的比例，左 下 右 上）')
    a.add_argument('--px', type=int, default=1560)
    o = a.parse_args()
    doc = ezdxf.readfile(o.dxf)
    os.makedirs(o.out, exist_ok=True)
    for k, s in enumerate(sheets(doc), 1):
        if o.sheet and o.sheet not in s.title:
            continue
        x0, y0, x1, y1 = s.win
        if o.zoom:
            a0, b0, a1, b1 = o.zoom
            x0, y0, x1, y1 = x0 + a0 * (x1 - x0), y0 + b0 * (y1 - y0), x0 + a1 * (x1 - x0), y0 + b1 * (y1 - y0)
        name = os.path.join(o.out, f'{k:02d}_{s.title or "无图名"}{"_局部" if o.zoom else ""}.png')
        picture(doc, (x0, y0, x1, y1), name, o.px)
        print(name)


if __name__ == '__main__':
    main()
