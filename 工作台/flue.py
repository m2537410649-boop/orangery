"""Recognize exhaust shafts and include their footprint in the host room."""
from collections import defaultdict
import math
import re

from shapely import set_precision, unary_union
from shapely.geometry import LineString, Polygon, box
from shapely.strtree import STRtree

import layers
import rules
from structure import outlines
from solids import polygons


FLUE = re.compile(r'煙道|烟道|yan[ _-]*dao|\b(?:flue|exhaust[ _-]*shaft)\b', re.I)
KITCHEN = re.compile(r'[廚厨]房|[廚厨]區|kitchen', re.I)


def wall_corner(shape, walls):
    """Find adjoining sides that are also faces of continuing walls."""
    x0,y0,x1,y1 = shape.bounds
    limits = ((x0,x1),(y0,y1))
    for axis in (0,1):
        across = 1-axis
        lo,hi = limits[across]
        extension = max(50, .2*(hi-lo))
        for side in limits[axis]:
            for a,b in walls:
                if abs(a[axis]-side)>2 or abs(b[axis]-side)>2:
                    continue
                start,end = sorted((a[across],b[across]))
                if start<=lo+2 and end>=hi-2 and max(lo-start,end-hi)>=extension:
                    break
            else:
                continue
            break
        else:
            return False
    return True


def mark_directions(shape, paths):
    xmin,ymin,xmax,ymax = shape.bounds
    width,height = xmax-xmin,ymax-ymin
    bounds = shape.buffer(2)
    directions = set()
    for path in paths:
        if not bounds.covers(LineString(path)):
            continue
        a,b = path[0],path[-1]
        near_corner = any(abs(point[0]-x)<=2 and abs(point[1]-y)<=2
                          for point in (a,b) for x in (xmin,xmax) for y in (ymin,ymax))
        far_side = ((abs(b[0]-a[0])>=width-2 and abs(b[1]-a[1])>=.75*height)
                    or (abs(b[1]-a[1])>=height-2 and abs(b[0]-a[0])>=.75*width))
        if near_corner and far_side:
            directions.add((b[0]-a[0])*(b[1]-a[1])>0)
    return directions


def marked_closed_boxes(entities, walls, win, diagonal_paths):
    """A drawn shaft rectangle can carry a bent stroke that stops just short of the opposite corner."""
    low, high = rules.FLUE_SIDE
    for entity in entities:
        if (entity.typ not in ('LWPOLYLINE','POLYLINE') or entity.arcs or len(entity.pts)<4
                or math.dist(entity.pts[0],entity.pts[-1])>1):
            continue
        p = Polygon(entity.pts)
        if not p.is_valid:
            continue
        p = set_precision(p,1)
        xmin,ymin,xmax,ymax = p.bounds if not p.is_empty else (0,0,0,0)
        width,height = xmax-xmin,ymax-ymin
        if not (low<=width<=high and low<=height<=high and p.equals(box(*p.bounds))
                and win.covers(p) and wall_corner(p,walls)):
            continue
        if len(mark_directions(p,diagonal_paths))==1:
            yield p


def flue_footprints(entities, walls, wall_layers, win):
    """Accept explicitly tagged outlines, or a supported box with one corner mark."""
    low, high = rules.FLUE_SIDE
    explicit = outlines(entities, FLUE, 'flue', (1, 2_000_000))
    # A diagonal inside a labelled block divides its polygonized outline.
    # Rejoin those faces before measuring and align with the room engine's mm grid.
    tagged = unary_union([set_precision(p,1) for p,_,_ in explicit],grid_size=1)
    found = [(p,'原图烟道图层或图块的闭合轮廓',True) for p in polygons(tagged)
             if win.covers(p) and not p.interiors and 40_000<=p.area<=2_000_000]
    diagonal = defaultdict(set)
    all_diagonals = set()
    for ent in entities:
        tagged = FLUE.search(ent.layer) or FLUE.search(ent.blk or '')
        eligible = tagged or (ent.layer in wall_layers and not layers.STRUCT_FURN.search(ent.layer)
                              and not layers.NOT_WALL.search(ent.layer))
        if ent.typ not in ('LINE','LWPOLYLINE','POLYLINE') or ent.arcs:
            continue
        for a,b in ent.segs:
            if min(abs(a[0]-b[0]),abs(a[1]-b[1]))>=20 and math.dist(a,b)>=80:
                edge = tuple(sorted(tuple(round(v) for v in p) for p in (a,b)))
                all_diagonals.add(edge)
                if eligible:
                    diagonal[ent.layer].add(edge)
    edges = [LineString(s) for s in walls if math.dist(*s)>=20]
    edge_index = STRtree(edges)
    boxes = defaultdict(set)
    for lines in diagonal.values():
        neighbors = defaultdict(set)
        for a,b in lines:
            neighbors[a].add(b)
            neighbors[b].add(a)
        for a,b in lines:
            paths = [(a,b)]
            for tip, joint in ((a,b),(b,a)):
                if len(neighbors[joint])==2:
                    end, = neighbors[joint]-{tip}
                    if all(min(p,q)<v<max(p,q) for p,v,q in zip(tip,joint,end)):
                        paths.append((tip,end))
            for a0,b0 in paths:
                dx,dy = (b0[i]-a0[i] for i in range(2))
                if low<=abs(dx)<=high and low<=abs(dy)<=high:
                    bounds = tuple(min(a0[i],b0[i]) for i in range(2))+tuple(max(a0[i],b0[i]) for i in range(2))
                    boxes[bounds].add(dx*dy>0)
    def snapped(bounds):
        """Move each side onto the structural line it was drawn along. A box whose line stops 10 mm short of the
        wall is still closed by that wall (2026-11-15: such a flue stayed a piece of wall)."""
        out = list(bounds)
        for i in range(4):
            axis = i%2                                # side i lies at x (0) or y (1) = bounds[i]
            lo,hi = bounds[1-axis],bounds[3-axis]
            near = [(abs(a[axis]-bounds[i]),a[axis]) for a,b in walls
                    if abs(a[axis]-b[axis])<1 and abs(a[axis]-bounds[i])<=rules.CELL_JOIN
                    and min(max(a[1-axis],b[1-axis]),hi)-max(min(a[1-axis],b[1-axis]),lo)>=.8*(hi-lo)]
            if near:
                out[i] = min(near)[1]
        return tuple(out)
    paths = list(all_diagonals)
    adjacent = defaultdict(set)
    for a,b in all_diagonals:
        adjacent[a].add(b)
        adjacent[b].add(a)
    for joint,ends in adjacent.items():
        if len(ends)==2:
            a,b = sorted(ends)
            if all(min(p,q)<v<max(p,q) for p,v,q in zip(a,joint,b)):
                paths.append((a,joint,b))
    seen = set()
    for bounds, directions in sorted(boxes.items()):
        drawn, bounds = bounds, snapped(bounds)
        moved = sum(abs(a-b) for a,b in zip(drawn,bounds))   # the stretch of its sides between where the lines stop and the wall
        if bounds in seen:
            continue
        seen.add(bounds)
        shape = box(*bounds)
        if (len(directions)!=1 or not win.covers(shape) or len(mark_directions(shape,paths))>1
                or any(shape.intersection(p).area>.8*shape.area for p,_,_ in found)):
            continue
        # Opposite corner endpoints are not enough. All four sides must
        # be supported by structural lines, including sides shared with walls.
        nearby = [edges[i] for i in edge_index.query(shape.buffer(1))]
        supported = unary_union(nearby).buffer(1,cap_style=3)
        if shape.boundary.difference(supported).length<=4+2*moved:
            found.append((shape,'原图四边闭合，内有一条对角线或折线记号',False))
    for shape in marked_closed_boxes(entities,walls,win,paths):
        if not any(shape.intersection(p).area>.8*shape.area for p,_,_ in found):
            found.append((shape,'原图墙角的闭合矩形，内有一条跨越矩形的折线记号',False))
    return found


def attach_flues(entities, walls, wall_layers, items, win):
    """Fill an unambiguous notch, keeping a separately editable shaft outline."""
    for shape,evidence,explicit in flue_footprints(entities,walls,wall_layers,win):
        candidates = []
        blocked = False
        for item in items:
            floor = Polygon(item['polygon'])
            if not floor.is_valid or floor.distance(shape)>1:
                continue
            overlap = floor.intersection(shape).area
            if (item.get('kind') not in (None,'room') or layers.STRUCT_FURN.search(item.get('name') or '')
                    or layers.BARRIER.search(item.get('name') or '')):
                blocked |= overlap>.02*shape.area
                continue
            shared = floor.boundary.intersection(shape.boundary).length
            if overlap>=.99*shape.area and (explicit or KITCHEN.search(item.get('name') or '')):
                candidates.append((2,shared,item,floor))
            elif shared>=.40*shape.length and overlap<=.02*shape.area:
                candidates.append((1,shared,item,floor))
            elif KITCHEN.search(item.get('name') or '') and shared>=.20*shape.length:
                candidates.append((1,shared,item,floor))
            elif overlap>.02*shape.area:
                blocked = True
        candidates.sort(key=lambda row:(row[0],row[1]),reverse=True)
        if blocked or not candidates or (len(candidates)>1 and candidates[0][0]==candidates[1][0]
                and candidates[0][1]-candidates[1][1]<.15*shape.length):
            if blocked or not (explicit or wall_corner(shape,walls)):
                continue
            evidence += '；相邻房间待核'
        else:
            _,_,host,floor = candidates[0]
            merged = floor.union(shape)
            if merged.geom_type!='Polygon' or not merged.is_valid or merged.interiors:
                if not explicit:
                    continue
            else:
                p = merged.representative_point()
                host.update(polygon=list(merged.exterior.coords)[:-1], anchor=[p.x,p.y],
                            area=round(merged.area/1e6,2), perimeter=round(merged.length/1000,2),
                            evidence=(host.get('evidence') or '原图墙线与开口形成的空间')+'；面积包含烟道投影')
                evidence += '；投影计入相邻房间'
        at = shape.representative_point()
        items.append(dict(kind='flue',name='烟道',evidence=evidence,
                          polygon=list(shape.exterior.coords)[:-1],anchor=[at.x,at.y],drawnArea=None,
                          area=round(shape.area/1e6,2),perimeter=round(shape.length/1000,2)))
