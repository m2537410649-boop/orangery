"""What a strict teacher would mark on a drawing set, measured: every sheet, every text, on the finished DXF.

    .venv/bin/python tools/sheet_quality.py 整套施工图.dxf [面积周长图.dxf …]

    problems(doc) -> [Problem(sheet, kind, text, at)]      # empty = nothing to mark
"""
import argparse
import math
import os
import re
import sys
from collections import Counter, namedtuple

import ezdxf
from shapely import STRtree
from shapely.geometry import LineString, box

import marks
import sheet_finish
from sheet_view import flat, sheets, text_boxes

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), '工作台'))
from plain_text import simplified  # noqa: E402  the workbench's own list of traditional characters

Problem = namedtuple('Problem', 'sheet kind text at')
INSIDE_TALK = re.compile(r'待定|待量|待核|我判|未知|没放|沒放|用途不|None|nan|undefined|unknown', re.I)
ENGLISH = re.compile(r'[A-Za-z]{3,}')                                     # W, LD, H650, mA, S01, DN20 are drawing language
COORDINATE = re.compile(r'\(\s*-?\d{3,}(?:\.\d+)?\s*,\s*-?\d{3,}|\d{4,}\.\d')
WALLS = {'0', '玻璃'}
SYMBOLS = {'灯具点位', '开关', '插座'}
DIM_SHEETS = ('量房图标注', '平面布置图（标注尺寸）', '天花高度和尺寸标注', '灯具定位图')
GREY_SHEETS = ('灯具开关控制图', '插座布置图', '冷热水布置图')
RED_SHEETS = ('平面布置图', '平面布置图（标注尺寸）')
SMALLEST = 100                                                             # mm in the model: 2 mm on an A3 print


def problems(doc):
    out = layer_problems(doc)
    every = list(sheets(doc))
    if not every:
        return out+[Problem('', '没有图框', '', (0, 0))]
    off = {l.dxf.name for l in doc.layers if l.is_off()}
    entities = [e for e in doc.modelspace() if e.dxf.layer not in off]
    where = [(e, spot(e)) for e in entities]
    for e, p in where:                                                      # a piece of the plan standing outside every frame
        if p is not None and e.dxf.layer in WALLS and not any(s.win[0] <= p[0] <= s.win[2] and s.win[1] <= p[1] <= s.win[3] for s in every):
            out.append(Problem('', '图形出图框', e.dxf.layer, (round(p[0]), round(p[1]))))
    for s in every:
        own = [e for e, p in where if p is not None and s.win[0] <= p[0] <= s.win[2] and s.win[1]-1 <= p[1] <= s.win[3]+1]
        out += sheet_problems(s, own)
    return out


def spot(e):
    try:
        return sheet_finish.anchor(e)
    except Exception:
        return None


def layer_problems(doc):
    """Walls heaviest, floor pattern finest, dimensions legible."""
    weight = {l.dxf.name: l.dxf.lineweight for l in doc.layers}
    out = []
    if weight.get('0', -3) < 0 or any(w > weight['0'] for n, w in weight.items() if n not in ('图框',)):
        out.append(Problem('', '墙线不是最粗的', '', (0, 0)))
    if '地面铺贴' in weight and any(0 <= weight[n] < weight['地面铺贴'] for n in ('家具内线', '门', '吊顶') if n in weight):
        out.append(Problem('', '地面分缝线不是最细的', '', (0, 0)))
    return out


def sheet_problems(sheet, entities):
    out = []
    add = lambda kind, text='', at=(0, 0): out.append(Problem(sheet.title or '无图名', kind, text, (round(at[0]-sheet.win[0]), round(at[1]-sheet.win[1]))))
    if not sheet.title:
        add('没有图名')
    shapes = list(flat(entities))
    texts = [t for e in shapes if e.dxftype() in ('TEXT', 'MTEXT', 'ATTRIB') for t in text_boxes(e)]
    wording(texts, add)
    frame = box(*sheet.win).buffer(-40)
    for t in texts:
        if not frame.covers(t.box):
            add('文字出图框', t.text, t.box.centroid.coords[0])
    for e in shapes:
        pts = sheet_finish.polyline(e) if e.dxf.layer in WALLS else []
        if pts and not (sheet.win[0]+300 <= min(x for x, _ in pts) and max(x for x, _ in pts) <= sheet.win[2]-300
                        and sheet.win[1]+300 <= min(y for _, y in pts) and max(y for _, y in pts) <= sheet.win[3]-300):
            add('图形出图框', e.dxf.layer, pts[0])
    overlaps(texts, add)
    crossing(shapes, texts, add)
    dimensions(sheet, entities, add)
    colours(sheet, entities, add)
    if sheet.title == '灯具开关控制图':
        controls(entities, shapes, add)
    astray(entities, shapes, add)
    return out


def astray(entities, shapes, add):
    """The name of a cabinet standing in the next room, on the other side of a wall."""
    walls = [LineString(p) for e in shapes if e.dxf.layer == '0' and len(p := sheet_finish.polyline(e)) > 1]
    if not walls:
        return
    tree = STRtree(walls)
    for e in entities:
        if e.dxftype() == 'TEXT' and marks.kind(e) == 'piece' and (boxes := text_boxes(e)):
            at = boxes[0].box.centroid
            line = LineString([at, marks.anchor(e)[0]])
            if any(line.crosses(walls[i]) for i in tree.query(line)):
                add('柜名隔着墙', e.dxf.text, (at.x, at.y))


def wording(texts, add):
    for t in texts:
        at = t.box.centroid.coords[0]
        if INSIDE_TALK.search(t.text):
            add('内部措辞', t.text, at)
        if ENGLISH.search(t.text):
            add('英文', t.text, at)
        if COORDINATE.search(t.text):
            add('坐标数字', t.text, at)
        if simplified(t.text) != t.text:
            add('繁体字', t.text, at)
        if t.h < SMALLEST:
            add('字太小', t.text, at)


def overlaps(texts, add):
    tree = STRtree([t.box for t in texts])
    for i, t in enumerate(texts):
        for j in tree.query(t.box):
            if j <= i:
                continue
            o = texts[j]
            shared = t.box.intersection(o.box).area
            if shared > .04*min(t.box.area, o.box.area):
                add('文字重复' if t.text == o.text and shared > .9*t.box.area else '文字重叠', f'{t.text} / {o.text}', t.box.centroid.coords[0])


def crossing(shapes, texts, add):
    """A wall or window line, or a symbol, running through a text."""
    lines, kinds = [], []
    for e in shapes:
        if e.dxf.layer in WALLS | SYMBOLS and e.dxftype() not in ('TEXT', 'MTEXT', 'POINT'):
            pts = sheet_finish.polyline(e)
            if len(pts) > 1:
                lines.append(LineString(pts))
                kinds.append('文字压墙线' if e.dxf.layer in WALLS else '文字压符号')
    if not lines:
        return
    tree = STRtree(lines)
    for t in texts:
        core = t.box.buffer(-.12*t.h, join_style='mitre')
        hit = {kinds[i] for i in tree.query(core) if lines[i].intersection(core).length > .25*t.h}
        for kind in hit:
            add(kind, t.text, t.box.centroid.coords[0])


def dimensions(sheet, entities, add):
    dims = [e for e in entities if e.dxftype() == 'DIMENSION']
    shaped = any(e.dxf.layer == '吊顶' and e.dxftype() == 'LWPOLYLINE' and e.closed for e in entities)      # tiles only: nothing to dimension
    if sheet.title in DIM_SHEETS and not dims and (shaped or not sheet.title.startswith('天花')):
        add('没有尺寸')
    for e in dims:
        try:
            value = e.get_measurement()
        except Exception:
            value = 0
        numbers = [t for x in e.virtual_entities() if x.dxftype() in ('TEXT', 'MTEXT') for t in text_boxes(x)]
        if not value or value < 5 or not numbers:
            add('空标注', '', e.dxf.defpoint)
    seen = Counter((round(e.dxf.defpoint2.x), round(e.dxf.defpoint2.y), round(e.dxf.defpoint3.x), round(e.dxf.defpoint3.y)) for e in dims)
    for p, n in seen.items():
        if n > 1:
            add('尺寸重复标', str(round(math.dist(p[:2], p[2:]))), p[:2])


def colours(sheet, entities, add):
    """Furniture red outside and grey inside where it is the subject, all grey where it is background."""
    layers = Counter(e.dxf.layer for e in entities)
    if sheet.title in RED_SHEETS and not layers['家具外框']:
        add('家具外框没有用红线')
    if sheet.title in GREY_SHEETS and layers['家具外框']:
        add('底图家具没有用灰线')


def controls(entities, shapes, add):
    """Control lines: square, never through a wall; every lamp on the sheet has a number the switch table names."""
    walls = [LineString(p) for e in shapes if e.dxf.layer == '0' and len(p := sheet_finish.polyline(e)) > 1]
    tree = STRtree(walls) if walls else None
    for e in entities:
        if e.dxf.layer != '开关连线层' or e.dxftype() != 'LINE':
            continue
        a, b = e.dxf.start, e.dxf.end
        if min(abs(a.x-b.x), abs(a.y-b.y)) > 1:
            add('控制线斜了', '', a)
        line = LineString([(a.x, a.y), (b.x, b.y)])
        if tree is not None and line.length > 200 and sum(line.crosses(walls[i]) for i in tree.query(line)) > 1:
            add('控制线穿墙', '', a)
    said = ' '.join(e.dxf.text for e in entities if e.dxftype() == 'TEXT' and e.dxf.layer == '文字标注层')
    for e in entities:
        if e.dxftype() == 'TEXT' and e.dxf.layer == '灯具控制组' and e.dxf.text not in said:
            add('灯没有开关', e.dxf.text, e.dxf.insert)


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('dxf', nargs='+')
    total = 0
    for path in a.parse_args().dxf:
        found = problems(ezdxf.readfile(path))
        total += len(found)
        print(path, len(found), dict(Counter(p.kind for p in found)))
        for p in found:
            print(f'  {p.sheet}｜{p.kind}｜{p.text}｜{p.at[0]}, {p.at[1]}')
    sys.exit(1 if total else 0)


if __name__ == '__main__':
    main()
