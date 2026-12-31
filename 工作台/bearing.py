"""Read the marked load-bearing core and match its narrow edge strips to DXF faces."""
import math

import ezdxf
from ezdxf.path import from_hatch
from shapely import make_valid, set_precision
from shapely.geometry import LineString, Polygon, box
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from structure import wall_kind

# Distance is measured to actual drawing lines; this is a search limit, never a buffer.
EDGE_LIMIT = 45
WALL_GRID = .1  # mm; shared precision keeps adjoining DXF outlines coincident
SOLID_BOX = 100  # mm; a filled box at least this wide is a column or a wall piece, not a symbol


def solid_hatches(path, unit_factor=1):
    """Model-space solid fills: [(layer, [contour points in mm...])], read once per file version."""
    key = (str(path), path.stat().st_mtime_ns, unit_factor)
    if key not in _SOLIDS:
        _SOLIDS.clear()
        found = []
        for h in ezdxf.readfile(path).modelspace().query('HATCH'):
            if not h.dxf.solid_fill:
                continue
            try:
                found.append((h.dxf.layer, [[(v.x*unit_factor, v.y*unit_factor) for v in contour.flattening(2/unit_factor)]
                                            for contour in from_hatch(h)]))
            except (ezdxf.DXFError, ValueError, TypeError, IndexError, ZeroDivisionError):
                continue
        _SOLIDS[key] = found
    return _SOLIDS[key]


_SOLIDS = {}


def solid_fills(path, unit_factor, bounds):
    """Solid fill areas within bounds, on any layer not explicitly named non-load-bearing."""
    region = box(*bounds)
    out = []
    for layer, contours in solid_hatches(path, unit_factor):
        if wall_kind(layer)=='wall-partition':
            continue
        for points in contours:
            if len(points)<3:
                continue
            fixed = make_valid(Polygon(points))
            out += [g for g in getattr(fixed, 'geoms', [fixed])
                    if g.geom_type=='Polygon' and g.area>=2_500 and g.intersects(region)]
    return out


def _bounded(shape, lines, tree):
    """Drawn lines run along most of the outline, within EDGE_LIMIT."""
    near = [lines[i] for i in tree.query(shape.boundary.buffer(EDGE_LIMIT))]
    return bool(near) and shape.boundary.intersection(unary_union(near).buffer(EDGE_LIMIT)).length >= .65*shape.length


def _solid_box(shape):
    rect = shape.minimum_rotated_rectangle
    if rect.geom_type!='Polygon':
        return False
    a, b, c = list(rect.exterior.coords)[:3]
    return shape.area>=.9*rect.area and min(math.dist(a, b), math.dist(b, c))>=SOLID_BOX


def hatch_cores(path, unit_factor, bounds, wall_edges=(), outlines=()):
    """Solid fill is how a drawing marks load-bearing material, on whatever layer it was drawn. Light symbols,
    arrows and logos are solid too, so a fill counts only (a) where wall faces bound most of it, or (b) when it is
    a solid box at least SOLID_BOX across inside its own drawn outline: a column, or a wall piece at a wall end.
    A fill on a layer explicitly named load-bearing needs no such support; one named non-load-bearing never counts."""
    rings = []
    edges, lines = list(wall_edges), list(outlines)
    edge_tree, line_tree = STRtree(edges), STRtree(lines)
    for layer, contours in solid_hatches(path, unit_factor):
        kind = wall_kind(layer)
        if kind=='wall-partition':
            continue
        parts = []
        for points in contours:
            if len(points)<3 or any(not math.isfinite(v) or abs(v)>1e12 for p in points for v in p):
                continue
            # A self-crossing loop still fills its area in CAD.
            fixed = make_valid(Polygon(points))
            shape = unary_union([g for g in getattr(fixed, 'geoms', [fixed]) if g.geom_type in ('Polygon', 'MultiPolygon')])
            if shape.is_empty or shape.area<2_500:
                continue
            if bounds is not None and not shape.intersects(bounds):
                continue
            if kind!='wall-load' and not (_bounded(shape, edges, edge_tree)
                                          or (_solid_box(shape) and _bounded(shape, lines, line_tree))):
                continue
            parts.append(set_precision(shape,WALL_GRID))
        # A hatch with nested loops can have holes; preserve its parity.
        solid = Polygon()
        for part in parts:
            solid = solid.symmetric_difference(part)
        if bounds is not None:
            solid = solid.intersection(bounds)
        if not solid.is_empty:
            rings.append(solid)
    return unary_union(rings) if rings else Polygon()


def inferred_corner(opening):
    return (opening['kind']=='opening' and opening.get('end_style')=='corner'
            and not any(opening.get(key) for key in ('drawn_jamb', 'aligned_return', 'sliding')))


def opening_inside_core(opening, core):
    """Reject a guessed corner ending inside a marked solid, including its narrow rim."""
    if not inferred_corner(opening) or core.is_empty:
        return False
    line = LineString((opening['a'],opening['b']))
    # Ignore up to 5% at either end for the gap between the hatch and the
    # drawn wall face. The rest must be strictly within solid material.
    interior = LineString([line.interpolate(t, normalized=True) for t in (.05,.95)])
    return core.contains_properly(interior)


def nested_walls(lines, rooms, windows, filled, opening_lines):
    """Without hatch, require two close, closed contours that do not enclose floor."""
    if not lines:
        return Polygon()
    contours = {}
    for part in polygonize(unary_union(lines)):
        for boundary in [part.exterior,*part.interiors]:
            shape = Polygon(boundary)
            if not shape.is_valid or not 40_000<=shape.area<=25_000_000:
                continue
            contours[shape.normalize().wkb] = shape
    rings = list(contours.values())
    tree = STRtree(rings)
    floor = unary_union([Polygon(r['polygon']) for r in rooms if len(r['polygon'])>=3
                         and Polygon(r['polygon']).is_valid])
    glass = unary_union([Polygon(w['points']) for w in windows if w.get('solid')])
    stops = STRtree([LineString(p) for p in opening_lines])
    result = []
    for outer in rings:
        if (outer.intersection(filled).area>1 or outer.intersection(floor).area>1
                or outer.intersection(glass).area>1 or len(stops.query(outer,predicate='intersects'))):
            continue
        for i in tree.query(outer,predicate='contains'):
            inner=rings[i]
            if not .45<=inner.area/outer.area<1:
                continue
            # Both contours must stay near each other all the way around.
            if (inner.boundary.distance(outer.boundary)>=5
                    and inner.boundary.hausdorff_distance(outer.boundary)<=math.sqrt(2)*EDGE_LIMIT
                    and (outer.area-inner.area)/inner.length<=EDGE_LIMIT+5):
                result.append(outer)
                break
    return unary_union(result) if result else Polygon()


def extend_core(core, faces, windows, rooms, opening_lines=()):
    from solids import polygons
    if core.is_empty:
        return core
    # Use the same precision for strip construction and polygonizing the
    # original faces, or sub-grid gaps can leave an enclosed corner open.
    lines = []
    for f in faces:
        if len(f['points'])!=2 or f['kind']=='wall-partition' or any(w in f.get('evidence','') for w in ('冲突','衝突')):
            continue
        line = set_precision(LineString(f['points']),WALL_GRID)
        if not line.is_empty:
            lines.append(line)
    tree = STRtree(lines)
    floors = [Polygon(r['polygon']) for r in rooms if len(r['polygon'])>=3]
    floors = [p for p in floors if p.is_valid]
    glass = [Polygon(f['points']) for f in windows if f.get('solid')]
    stops = [LineString(p) for p in opening_lines]
    stop_tree = STRtree(stops)
    strips=[]
    for part in polygons(core):
        outer = list(part.exterior.coords)
        for a,b in zip(outer,outer[1:]):
            length=math.dist(a,b)
            if length<75:
                continue
            edge=LineString([a,b])
            ux,uy=(b[0]-a[0])/length,(b[1]-a[1])/length
            nx,ny=-uy,ux
            def project(p):
                x,y=p[0]-a[0],p[1]-a[1]
                return x*ux+y*uy,x*nx+y*ny
            def point(x,y):
                return (a[0]+x*ux+y*nx,a[1]+x*uy+y*ny)
            candidates=[]
            for i in tree.query(edge.buffer(EDGE_LIMIT)):
                p,q=lines[i].coords
                (lo,c),(hi,d)=sorted((project(p),project(q)))
                offset=(c+d)/2
                lo,hi=max(lo,0),min(hi,length)
                if abs(c-d)>3 or not 5<=abs(offset)<=EDGE_LIMIT or hi-lo<max(65,abs(offset)*2):
                    continue
                shape=Polygon((point(lo,0),point(hi,0),point(hi,offset),point(lo,offset)))
                if shape.intersection(core).area>.1*shape.area:
                    continue
                if any(stops[k].intersection(shape).length>50 for k in stop_tree.query(shape)):
                    continue
                candidates.append((abs(offset),lo,hi,offset))
            # Closest actual parallel wall face at each interval.
            cuts=sorted({x for _,lo,hi,_ in candidates for x in (lo,hi)})
            for lo,hi in zip(cuts,cuts[1:]):
                hit=min((r for r in candidates if r[1]<=lo and hi<=r[2]),default=None)
                if hit:
                    offset=hit[3]
                    # Overlap the existing core a fraction of a millimetre so
                    # floating-point seams do not split the wall into two objects.
                    seam = -.2 if offset>0 else .2
                    strips.append(Polygon((point(lo,seam),point(hi,seam),point(hi,offset),point(lo,offset))))
    strips=[shape for strip in strips if not (shape:=set_precision(strip,WALL_GRID)).is_empty]
    edges=unary_union(strips)
    if floors or glass:
        # A room edge can stop on a fill's own outline a few mm inside the wall face (the face beyond it is
        # drawn but unpaired). The strip up to that face is still wall: only floor beyond it cuts a strip.
        floor = unary_union(floors).difference(core.buffer(EDGE_LIMIT+1)) if floors else Polygon()
        edges=edges.difference(unary_union([floor,*glass]),grid_size=WALL_GRID)
    result=unary_union([core,edges])
    # Use the same corner evidence as other walls, but only between two strips.
    from solids import corner_patches
    runs=[(tuple(a),tuple(b),{}) for a,b in (line.coords for line in lines)]
    rows={'wall-load':[(shape,None) for shape in strips]}
    corners=[patch for _,patch in corner_patches(runs,rows,[*floors,result],glass,EDGE_LIMIT,25,5)
             if not any(stops[k].intersection(patch).length>5 for k in stop_tree.query(patch))]
    return unary_union([result,*(set_precision(p,WALL_GRID) for p in corners)])
