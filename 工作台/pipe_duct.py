"""Recognize the walled corner convention for a pipe footprint in a survey DXF."""
from copy import copy

from shapely import STRtree, set_precision
from shapely.geometry import LineString, Polygon, box
from shapely.ops import polygonize, unary_union

from structure import COLUMN, wall_kind

GRID = .1  # DXF vertices may join to sub-millimetre precision.


def _track(a, b):
    for axis in (0, 1):
        if a[axis] == b[axis] and a != b:
            return axis, a[axis], *sorted((a[1-axis], b[1-axis]))


def _covers(runs, lo, hi):
    for a, b in sorted(runs):
        if a > lo + GRID:
            return False
        lo = max(lo,b)
        if lo >= hi - GRID:
            return True
    return False


def candidates(entities, layers, marker_entities, frame):
    """Yield (footprint, exposed source edge IDs), only where both backing walls exist."""
    marks = [c for e in marker_entities for c in e.circles]
    if not marks:
        return
    tracks, lines = [], []
    for e in entities:
        if e.layer not in layers or e.typ not in ('LINE','LWPOLYLINE','POLYLINE') or e.arcs:
            continue
        label = f'{e.layer} {e.blk or ""}'
        removable = not (wall_kind(label) or COLUMN.search(label))
        for i,(a,b) in enumerate(e.segs):
            rounded = [(round(x,1),round(y,1)) for x,y in (a,b)]
            run = _track(*rounded)
            if run and run[3]-run[2]>=5:
                lines.append(LineString(rounded))
                tracks.append((*run,(id(e),i),removable))
    if not lines:
        return
    index = STRtree(lines)
    found = {}
    for x,y,r in marks:
        radius = 1100
        nearby = sorted(index.query(box(x-radius,y-radius,x+radius,y+radius)))
        nearby_tracks = [tracks[i] for i in nearby]
        edges = unary_union([set_precision(lines[i],GRID) for i in nearby])
        for p in polygonize(edges):
            x0,y0,x1,y1 = p.bounds
            if (not 130<=x1-x0<=650 or not 130<=y1-y0<=650 or
                    not (x0<=x-r and x+r<=x1 and y0<=y-r and y+r<=y1) or
                    sum(x0<=u<=x1 and y0<=v<=y1 for u,v,_ in marks)!=1 or
                    not p.equals(box(*p.bounds)) or not frame.covers(p)):
                continue
            backing, exposed = [], set()
            sides = [(0,x0,y0,y1,-1),(0,x1,y0,y1,1),(1,y0,x0,x1,-1),(1,y1,x0,x1,1)]
            for axis,coord,lo,hi,outward in sides:
                parallels = {}
                inline = []
                for ax,c,a,b,key,removable in nearby_tracks:
                    if ax!=axis or min(b,hi)-max(a,lo)<=GRID:
                        continue
                    d = (c-coord)*outward
                    if abs(d)<=GRID:
                        inline.append((a,b,key,removable))
                    elif 90<=d<=400:
                        parallels.setdefault(c,[]).append((a,b))
                if any(_covers(runs,lo,hi) for runs in parallels.values()):
                    backing.append(axis)
                elif (inline and all(can and lo-GRID<=a and b<=hi+GRID for a,b,_,can in inline)
                      and _covers([(a,b) for a,b,_,_ in inline],lo,hi)):
                    exposed.update(key for _,_,key,_ in inline)
                else:
                    break
            else:
                if sorted(backing)==[0,1] and exposed:
                    found[p.bounds] = (p,exposed)
    yield from (found[k] for k in sorted(found))


def without_exposed_edges(entities, footprints):
    """Leave the DXF and its preview intact; remove only the duct-facing analysis edges."""
    exposed = set().union(*(edges for _,edges in footprints))
    for e in entities:
        segs = [s for i,s in enumerate(e.segs) if (id(e),i) not in exposed]
        if len(segs)==len(e.segs):
            yield e
        elif segs:
            part = copy(e)
            part.segs = segs
            part.pts = list(dict.fromkeys(p for edge in segs for p in edge))
            yield part


def containing_floor(shape, floors):
    # Raster contours are snapped to the millimetre; let those edges differ
    # from the original DXF by up to 1 mm, but never pick one of two hosts.
    owners = [i for i,p in floors if p.buffer(1).covers(shape)]
    return owners[0] if len(owners)==1 else None


def attach_pipes(footprints, items):
    from features import space_evidence, space_kind

    floors = [(i,Polygon(r['polygon'])) for i,r in enumerate(items)
              if space_kind(r) in ('room','balcony')]
    confirmed = []
    for raw,_ in footprints:
        owner = containing_floor(raw,floors)
        if owner is None:
            continue
        # Match the snapped floor edge precisely; the projection overlaps
        # that one floor intentionally and does not change its measured area.
        shape = Polygon(items[owner]['polygon']).intersection(raw)
        if shape.geom_type!='Polygon' or shape.is_empty:
            continue
        at = shape.representative_point()
        confirmed.append(dict(kind='pipe', name='管道', polygon=list(shape.exterior.coords)[:-1],
                              anchor=[at.x,at.y], area=round(shape.area/1e6,2),
                              perimeter=round(shape.length/1000,2), drawnArea=None,
                              evidence='原图圆圈十字和两面墙支撑的角落方框；投影面积计入相邻空间'))
        note = '；面积包含管道投影'
        evidence = space_evidence(items[owner])
        if note not in evidence:
            items[owner]['evidence'] = evidence + note
    items.extend(confirmed)
