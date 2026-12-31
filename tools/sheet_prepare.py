"""Put the ceiling sheets in order before the generators read them.

    prepare(stage1.dxf, win, rooms, lamps, worktops)      # rooms: [(name, polygon, seed)], lamps: [(x, y)], worktops: [polygon], all in survey coordinates

- ceiling tiles fill their room from wall to wall, with a lamp in the middle of a tile;
- each level mark stands in the ceiling area it speaks of: the raised middle or the lowered band;
- curtain lines end at the wall, and there is no curtain over a kitchen worktop.
"""
import math

import ezdxf
import geom
import plan
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from sheet_finish import CEIL, level_marks, move_mark, split, xy

TILE = 300


def tiles(shape, lamp):
    """Tile lines of one room. The lamp sits in the middle of a tile; without one the cut tiles at both walls are equal."""
    x0, y0, x1, y1 = shape.bounds
    out = []
    for h, lo, hi, a0, a1 in ((False, x0, x1, y0, y1), (True, y0, y1, x0, x1)):
        if lamp:
            first = (lamp[1] if h else lamp[0])+TILE/2
        else:
            mid = (lo+hi)/2
            first = mid if ((hi-lo)/2) % TILE >= TILE/2 else mid+TILE/2
        c = lo+(first-lo) % TILE
        while c < hi-20:
            if c > lo+20:
                cut = shape.intersection(LineString([(a0-1, c), (a1+1, c)] if h else [(c, a0-1), (c, a1+1)]))
                out += [list(g.coords) for g in getattr(cut, 'geoms', [cut]) if g.geom_type == 'LineString' and g.length > 30]
            c += TILE
    return out


def tile_rooms(ms, sheet, lamps):
    shafts = [Polygon([p[:2] for p in e.get_points('xy')]).buffer(0) for e in sheet.entities
              if e.is_alive and e.dxftype() == 'LWPOLYLINE' and e.dxf.layer == 'yan dao' and e.closed and len(e) > 2]
    for _, poly, _ in sheet.rooms:
        shape = Polygon(geom.inner(poly)).buffer(0)
        old = [e for e in sheet.entities if e.is_alive and e.dxftype() == 'LINE' and e.dxf.layer == CEIL
               and shape.buffer(150).covers(LineString([xy(e.dxf.start), xy(e.dxf.end)]).interpolate(.5, normalized=True))]
        if len(old) < 4:
            continue
        for e in old:
            ms.delete_entity(e)
        lamp = next(((x+sheet.dx, y) for x, y in lamps if shape.covers(Point(x+sheet.dx, y))), None)
        for a, b in tiles(shape.difference(unary_union(shafts)) if shafts else shape, lamp):
            sheet.add(ms.add_line(a, b, dxfattribs={'layer': CEIL}))


def place_levels(sheet):
    """Two levels in a room with one raised middle: the higher one is the middle, the lower one the band around it."""
    frames = [Polygon([p[:2] for p in e.get_points('xy')]) for e in sheet.entities
              if e.is_alive and e.dxftype() == 'LWPOLYLINE' and e.dxf.layer == CEIL and e.closed and len(e) >= 4]
    marks = level_marks(sheet)
    for _, poly, _ in sheet.rooms:
        shape = Polygon(geom.inner(poly)).buffer(0)
        inside = [f for f in frames if shape.buffer(20).covers(f)]
        own = [m for m in marks if shape.buffer(150).covers(Point(m[3])) and value(m) is not None]
        if len(inside) != 1 or len({value(m) for m in own}) < 2:
            continue
        own.sort(key=value)
        for m, area in ((own[-1], inside[0]), (own[0], shape.difference(inside[0]))):
            if not area.covers(Point(m[3][0], m[3][1]+30)) or not area.covers(Point(m[3]).buffer(20)):
                p = area.representative_point()
                move_mark(m, p.x, p.y-60)


def bare_shafts(ms, sheet):
    """No ceiling, so no ceiling level, in a lift shaft or a duct."""
    shafts = [Polygon(p).buffer(150) for n, p, _ in sheet.rooms if plan.SHAFT.search(n)]
    for m in level_marks(sheet) if shafts else ():
        if any(s.covers(Point(m[3])) for s in shafts):
            for e in m[:3]:
                if e is not None and e.is_alive: ms.delete_entity(e)


def value(mark):
    try:
        return float(mark[0].dxf.text)
    except ValueError:
        return None


def trim_curtains(ms, sheet):
    """Curtain boxes and curtains were drawn a little longer than the window: they stop at the wall face."""
    shape = unary_union([Polygon(p).buffer(0) for _, p, _ in sheet.rooms]).buffer(1)
    for e in list(sheet.entities):
        if not e.is_alive or e.dxftype() != 'LWPOLYLINE' or e.closed or e.dxf.layer not in (CEIL, '窗帘') or len(e) < 2:
            continue
        pts = [p[:2] for p in e.get_points('xy')]
        if e.dxf.layer == CEIL and len(pts) != 2:
            continue
        line = LineString(pts)
        inside = line.intersection(shape)
        parts = [g for g in getattr(inside, 'geoms', [inside]) if g.geom_type == 'LineString']
        if not parts or sum(g.length for g in parts) > line.length-5:
            continue
        for g in parts:
            if g.length > 200:
                sheet.add(ms.add_lwpolyline(list(g.coords), dxfattribs={'layer': e.dxf.layer}))
        ms.delete_entity(e)


def bare_worktops(ms, sheet, worktops):
    """The window over the sink of an open kitchen has no curtain, though it belongs to the living room."""
    over = unary_union([Polygon([(x+sheet.dx, y) for x, y in p]) for p in worktops])
    for e in list(sheet.entities):
        if e.is_alive and e.dxftype() == 'LWPOLYLINE' and not e.closed and (e.dxf.layer == '窗帘' or e.dxf.layer == CEIL and len(e) == 2):
            line = LineString([p[:2] for p in e.get_points('xy')])
            if line.intersection(over).length > line.length/2:
                ms.delete_entity(e)


def corner_curtains(ms, sheet):
    """Curtain boxes of a corner window meet at the corner instead of running past each other."""
    boxes = [e for e in sheet.entities if e.is_alive and e.dxftype() == 'LWPOLYLINE' and not e.closed and len(e) == 2 and e.dxf.layer == CEIL]
    for i, e in enumerate(boxes):
        for other in boxes[i+1:]:
            a, b = (LineString([p[:2] for p in q.get_points('xy')]) for q in (e, other))
            if not a.crosses(b):
                continue
            at = a.intersection(b)
            for q, line in ((e, a), (other, b)):
                near = min(line.coords, key=lambda c: math.dist(c, at.coords[0]))
                if math.dist(near, at.coords[0]) < 400:
                    q.set_points([at.coords[0], next(c for c in line.coords if c != near)], format='xy')


def prepare(path, win, rooms, lamps=(), worktops=()):
    doc = ezdxf.readfile(path)
    ms = doc.modelspace()
    for sheet in split(doc, win, rooms, 6):
        if sheet.k in (3, 4, 5):
            bare_shafts(ms, sheet)
            tile_rooms(ms, sheet, lamps)
            place_levels(sheet)
        if sheet.k == 5:                                       # levels are on the two ceiling sheets; here lamps and their distances
            for mark in level_marks(sheet):
                for e in mark[:3]:
                    if e is not None and e.is_alive: ms.delete_entity(e)
        if sheet.k in (1, 2, 3, 4):
            trim_curtains(ms, sheet)
            if worktops:
                bare_worktops(ms, sheet, worktops)
        if sheet.k in (3, 4):
            corner_curtains(ms, sheet)
    doc.saveas(path)
