"""Build actual wall bands from paired, overlapping faces."""
from collections import defaultdict
import math

from shapely import set_precision
from shapely.geometry import LineString, Point, Polygon, box
from shapely.geometry.polygon import orient
from shapely.ops import polygonize, split, unary_union
from shapely.strtree import STRtree

import rules


def polygons(shape):
    if shape.geom_type == 'Polygon':
        if not shape.is_empty:
            yield shape
    elif hasattr(shape, 'geoms'):
        for part in shape.geoms:
            yield from polygons(part)


def plain_parts(shape):
    """Represent holes as separate hole-free polygons for editable DXF rings."""
    for part in polygons(shape):
        if not part.interiors:
            yield part
            continue
        x0,y0,x1,y1 = part.bounds
        x = Polygon(part.interiors[0]).representative_point().x
        for clip in (box(x0-1,y0-1,x,y1+1),box(x,y0-1,x1+1,y1+1)):
            yield from plain_parts(part.intersection(clip))


def bearing_components(shape, protected=(), openings=()):
    """Keep real holes without splitting a continuous wall into strips."""
    guards = STRtree(protected)
    doors = STRtree(openings)
    for part in polygons(shape):
        # A sub-millimetre remnant (a fill cut back to a flue's edge) is not a wall.
        if part.buffer(-.5).is_empty:
            continue
        holes = []
        for ring in part.interiors:
            void = Polygon(ring)
            # An L-shaped seam can have a large bounding box while still
            # being sub-millimetre wide along its entire length.
            if (void.area>100 or not void.buffer(-.5).is_empty
                    or any(protected[i].intersection(void).area>.01 for i in guards.query(void))
                    or any(openings[i].intersection(void).length>.01 for i in doors.query(void))):
                holes.append(ring)
        candidate = Polygon(part.exterior,holes)
        yield candidate if candidate.is_valid else part


def wall_type(left, right):
    """An unmarked wall band is non-bearing in this drawing convention."""
    if 'wall-conflict' in (left, right):
        return 'wall'
    explicit = {left, right} - {'wall'}
    if len(explicit) > 1:
        return 'wall'
    kind = next(iter(explicit), 'wall-partition')
    return 'wall-partition-marked' if explicit == {'wall-partition'} else kind


def face_runs(faces, supplemental):
    seen = set()
    for f in [*faces, *supplemental]:
        a,b = sorted(f['points'])
        key = tuple(round(v,1) for p in (a,b) for v in p)
        if key in seen:
            continue
        seen.add(key)
        if math.dist(a,b) >= 5:
            yield a,b, f


def corner_patches(runs, by_type, occupied, glass, high, min_area=1500, min_shared=35,
                   *, recover_partitions=False, openings=()):
    """Fill small corners enclosed by original faces and adjoining paired bands."""
    records = [(shape,kind) for kind,rows in by_type.items() for shape,_ in rows]
    widths = [width for rows in by_type.values() for _,width in rows]
    if not records:
        return
    bodies = [p for p,_ in records]
    wall = unary_union(bodies)
    tree = STRtree(bodies)
    raw = [LineString([a,b]) for a,b,f in runs if not f.get('supplemental') or f.get('jamb')]   # a window jamb is a real wall end
    if recover_partitions:
        occupied_index = STRtree(occupied)
        glass_index = STRtree(glass)
        door_index = STRtree(openings)
    for patch in polygonize(unary_union([wall.boundary,*raw])):
        trimmed = False
        if recover_partitions:
            if patch.area<min_area or patch.area>high**2 or patch.interiors:
                continue
            hits = [occupied[i] for i in occupied_index.query(patch,predicate='intersects')]
            if hits:
                floor = unary_union(hits)
                overlap = patch.intersection(floor)
                if any(patch.intersection(p).area>1 for p in hits):
                    if overlap.area>.02*patch.area or overlap.intersection(patch.buffer(-1)).area>1:
                        continue
                    patch = patch.difference(floor,grid_size=.1)
                    trimmed = True
        if patch.geom_type!='Polygon' or patch.is_empty or patch.area<min_area or patch.area>high**2 or patch.interiors:
            continue
        x0,y0,x1,y1=patch.bounds
        if max(x1-x0,y1-y0)>high+10 or wall.intersection(patch).area>1:
            continue
        joined = [(i,patch.boundary.intersection(bodies[i].boundary).length)
                  for i in tree.query(patch,predicate='intersects')]
        # A patch that takes the whole end of two bands is their junction, however much of its outline is drawn:
        # a T junction with a short stub past it is mostly original lines and failed the 35% share (2026-11-15).
        whole_ends = sum(1 for i,length in joined if widths[i] is not None and length>=min(widths[i],
                         min(bodies[i].bounds[2]-bodies[i].bounds[0],bodies[i].bounds[3]-bodies[i].bounds[1]))-1)
        joined = [i for i,length in joined if length>=min_shared]
        if len(joined)<2 or (whole_ends<2 and patch.boundary.intersection(wall.boundary).length<.35*patch.length):
            continue
        kinds={records[i][1] for i in joined}
        kind=next(iter(kinds)) if len(kinds)==1 else 'wall'
        if recover_partitions:
            same_partition = kinds <= {'wall-partition','wall-partition-marked'}
            if trimmed and not same_partition:
                continue
            if any(patch.intersection(glass[i]).area>1 for i in glass_index.query(patch)):
                continue
            if same_partition:
                inside = patch.buffer(-1)
                if any(inside.intersection(openings[i]).length>1 for i in door_index.query(inside)):
                    continue
                kind = 'wall-partition-marked' if kinds=={'wall-partition-marked'} else 'wall-partition'
        elif any(patch.intersection(p).area>1 for p in (*occupied,*glass)):
            continue
        yield kind,patch


def wall_solids(faces, windows, rooms, supplemental=(), openings=(), *, voids=()):
    """The nearest supported face on each run determines thickness; gaps stay open."""
    groups = defaultdict(list)
    raw_runs = list(face_runs(faces, supplemental))
    for a,b,f in raw_runs:
        length = math.dist(a,b)
        if length < 130:
            continue
        ux,uy = (b[0]-a[0])/length,(b[1]-a[1])/length
        angle = math.atan2(uy,ux)
        if abs(ux)<.025:
            angle = math.pi/2
            if uy<0:
                a,b=b,a
        kind='wall-conflict' if any(w in f.get('evidence','') for w in ('冲突','衝突')) else f['kind']
        groups[round(angle/.025)].append((a,b,kind,f.get('supplemental',False)))
    occupied = [Polygon(r['polygon']) for r in rooms if len(r['polygon'])>=3] + list(voids)
    occupied = [p for p in occupied if p.is_valid and not p.is_empty]
    index = STRtree(occupied)
    glass = [Polygon(f['points']) for f in windows if f.get('solid')]
    panes = STRtree(glass)
    by_type = defaultdict(list)
    low,high = rules.WALL_T
    for family in groups.values():
        a,b,_,_=family[0]
        length=math.dist(a,b)
        u=((b[0]-a[0])/length,(b[1]-a[1])/length)
        n=(-u[1],u[0])
        def local(p,v):
            return (p[0]-a[0])*v[0]+(p[1]-a[1])*v[1]
        def world(x,y):
            return (a[0]+x*u[0]+y*n[0],a[1]+x*u[1]+y*n[1])
        runs=[]
        for p,q,kind,extra in family:
            c,d=local(p,n),local(q,n)
            if abs(c-d)>8:
                continue
            lo,hi=sorted((local(p,u),local(q,u)))
            runs.append(((c+d)/2,lo,hi,kind,extra))
        runs.sort()
        for i,(c,lo,hi,left,left_extra) in enumerate(runs):
            candidates=[]
            for d,p,q,right,right_extra in runs[i+1:]:
                if d-c>high:
                    break
                x,y=max(lo,p),min(hi,q)
                if left_extra and right_extra or d-c<low or y-x<max(100,(d-c)*.65):
                    continue
                candidates.append((x,y,d,right))
            if not candidates:
                continue
            cuts=sorted({v for x,y,_,_ in candidates for v in (x,y)})
            for x,y in zip(cuts,cuts[1:]):
                if y-x<1:
                    continue
                pair=next(((d,right) for l,r,d,right in candidates if l<=x and y<=r),None)
                if not pair:
                    continue
                d,right=pair
                # Do not reach through an intervening face to fill a separate run.
                if any(c+10<e<d-10 and l<y-1 and r>x+1 for e,l,r,_,extra in runs[i+1:] if e<d and not extra):
                    continue
                shape=Polygon([world(x,c),world(y,c),world(y,d),world(x,d)])
                hits=[occupied[j] for j in index.query(shape,predicate='intersects')]
                if hits:
                    floor=unary_union(hits)
                    if shape.intersection(floor).area>.15*shape.area:
                        continue
                    shape=shape.difference(floor)
                hits=[glass[j] for j in panes.query(shape,predicate='intersects')]
                if hits:
                    shape=shape.difference(unary_union(hits))
                kind=wall_type(left,right)
                if not shape.is_empty:
                    by_type[kind].append((shape,d-c))
    corners = list(corner_patches(raw_runs,by_type,occupied,glass,high,recover_partitions=True,openings=openings))
    taken = Polygon()
    for kind in ('wall-load','wall-partition-marked','wall','wall-partition'):
        records=by_type[kind]
        if not records:
            continue
        sources=[p for p,_ in records]
        tree=STRtree(sources)
        shape=unary_union(sources).difference(taken)
        for part in plain_parts(shape):
            if part.area<3500:
                continue
            widths=[records[i][1] for i in tree.query(part,predicate='intersects')
                    if records[i][1] is not None and part.intersection(sources[i]).area>1]
            width=round(widths[0],1) if widths and max(widths)-min(widths)<5 else None
            at=part.representative_point()
            yield kind,part,(at.x,at.y),width,False
        taken=unary_union((taken,shape))
    for kind,patch in corners:
        for part in polygons(patch):
            at=part.representative_point()
            yield kind,part,(at.x,at.y),None,True


def opening_jamb(part, original, wall, openings):
    """Require a drawn jamb and a missing edge shared with a known partition."""
    missing = part.boundary.difference(original)
    low, high = rules.WALL_T
    width = min(part.bounds[i+2]-part.bounds[i] for i in (0,1))
    drawn = (missing.length<=.1 and part.equals(part.envelope) and low<=width<=high
             and part.boundary.intersection(wall.boundary).length>=width)
    if not drawn and (missing.length<35 or missing.length>.30*part.length
                      or missing.difference(wall.boundary).length>.1):
        return False
    diameter = max(part.bounds[i+2]-part.bounds[i] for i in (0,1))
    for span in openings:
        a,b = span.coords
        length = span.length
        if length<550:
            continue
        nx,ny = -(b[1]-a[1])/length,(b[0]-a[0])/length
        for x,y in (a,b):
            cross = LineString([(x-nx*high/2,y-ny*high/2),(x+nx*high/2,y+ny*high/2)])
            cap = cross.intersection(part.boundary).intersection(original)
            half = low/2-1
            center = LineString([(x-nx*half,y-ny*half),(x+nx*half,y+ny*half)])
            if not cap.covers(center):
                continue
            if drawn:
                return True
            if missing.length<.65*cap.length:
                continue
            if diameter<=1.9*cap.length:
                return True
            # For a straight return, the opening fixes the drawn end cap.
            # An adjoining wall may supply part of one parallel face, but
            # the other face and the full return perimeter must be supported.
            if missing.geom_type!='LineString' or not part.equals(part.envelope):
                continue
            start,end = missing.coords[0],missing.coords[-1]
            dx,dy = end[0]-start[0],end[1]-start[1]
            if abs(nx*dx+ny*dy)<=.1 and abs((dx*dx+dy*dy)**.5-missing.length)<=.1:
                return True
    return False


def wall_end_piers(faces, bands, protected, openings, grid):
    """Recover fully-enclosed T-junction wall heads / piers whose inner side is split by an abutting wall band."""
    if not bands:
        return
    wall = unary_union([set_precision(p, grid) for _, p, _, _ in bands])
    occupied = STRtree(protected)
    spans = STRtree(openings) if openings else None
    sources, restricted = [], []
    for a, b, f in face_runs(faces, ()):
        line = set_precision(LineString([a, b]), grid)
        if line.is_empty:
            continue
        sources.append(line)
        if f['kind'] != 'wall' or any(w in f.get('evidence', '') for w in ('冲突', '衝突')):
            restricted.append(line)
    original = unary_union(sources)
    typed = STRtree(restricted)
    low, high = rules.WALL_T
    for part in polygonize(unary_union([original, wall.boundary])):
        if part.interiors or not (low**2 <= part.area <= high * 650):
            continue
        w, h = sorted((part.bounds[2] - part.bounds[0], part.bounds[3] - part.bounds[1]))
        if not (low <= w <= high and h <= 650 and part.equals(part.envelope)):
            continue
        if part.intersection(wall).area > 1:
            continue
        # Must be a T-head / wall end abutting an existing wall band AND mostly drawn by original wall lines.
        shared_wall = part.boundary.intersection(wall.boundary).length
        drawn_orig = part.boundary.intersection(original).length
        if shared_wall < low - 1 or drawn_orig < 0.62 * part.length:
            continue
        if part.boundary.difference(unary_union([original, wall.boundary])).length > 1:
            continue
        if any(part.boundary.intersection(restricted[i]).length > grid for i in typed.query(part)):
            continue
        inner = part.buffer(-1)
        if spans is not None and any(inner.intersection(openings[i]).length > 1 for i in spans.query(inner)):
            continue
        hits = [protected[i] for i in occupied.query(part, predicate='intersects')]
        if hits:
            floor = unary_union(hits)
            overlap = part.intersection(floor)
            if overlap.area > .02 * part.area or overlap.intersection(inner).area > 1:
                continue
            part = part.difference(floor, grid_size=grid)
        if part.geom_type == 'Polygon' and not part.is_empty and not part.interiors:
            yield 'wall-partition', part, round(w, 1), True


def partition_between_openings(faces, bands, protected, openings, grid):
    """Recover small wall ends enclosed by drawn faces and established partition bands."""
    if not bands or not openings:
        return
    wall = unary_union([set_precision(p,grid) for _,p,_,_ in bands])
    occupied = STRtree(protected)
    spans = STRtree(openings)
    sources, restricted = [], []
    for a,b,f in face_runs(faces,()):
        line = set_precision(LineString([a,b]),grid)
        if line.is_empty:
            continue
        sources.append(line)
        if f['kind']!='wall' or any(w in f.get('evidence','') for w in ('冲突','衝突')):
            restricted.append(line)
    original = unary_union(sources)
    typed = STRtree(restricted)
    low, high = rules.WALL_T
    for part in polygonize(unary_union([original,wall.boundary])):
        if not low**2<=part.area<=high*600 or part.interiors:
            continue
        if (part.intersection(wall).area>1
                or max(part.bounds[i+2]-part.bounds[i] for i in (0,1))>600):
            continue
        nearby = spans.query(part.buffer(1),predicate='intersects')
        if not len(nearby):
            continue
        width = None
        if not opening_jamb(part,original,wall,[openings[i] for i in nearby]):
            corners = list(part.simplify(0).exterior.coords)
            if len(corners)!=5:
                continue
            edges = [LineString([a,b]) for a,b in zip(corners,corners[1:])]
            short = min(range(4), key=lambda i:edges[i].length)
            width, length = (edges[(short+i)%4].length for i in range(2))
            if not (low<=width<=high and 1.2*width<=length<=600
                    and abs(part.area-width*length)<=width*length*.01):
                continue
            ends = [edges[short],edges[(short+2)%4]]
            if any(end.difference(original).length>grid for end in ends):
                continue
            cap_hits = [set(spans.query(end.buffer(1),predicate='intersects')) for end in ends]
            if not all(cap_hits) or len(set.union(*cap_hits))<2:
                continue
            missing = [edges[(short+i)%4].difference(original) for i in (1,3)]
            if (min(m.length for m in missing)>grid or max(m.length for m in missing)<low/2
                    or any(m.difference(wall.boundary).length>grid for m in missing)):
                continue
        if any(part.boundary.intersection(restricted[i]).length>grid for i in typed.query(part)):
            continue
        inner = part.buffer(-1)
        if any(inner.intersection(openings[i]).length>1 for i in spans.query(inner)):
            continue
        hits = [protected[i] for i in occupied.query(part,predicate='intersects')]
        if hits:
            floor = unary_union(hits)
            overlap = part.intersection(floor)
            if overlap.area>.02*part.area or overlap.intersection(inner).area>1:
                continue
            part = part.difference(floor,grid_size=grid)
        if part.geom_type=='Polygon' and not part.is_empty and not part.interiors:
            yield 'wall-partition',part,round(width,1) if width is not None else None,True


def partition_cuts(part, grid):
    """A wall-run seam starts at an inside corner and reaches the opposite face."""
    thin, thick = rules.WALL_T
    model = orient(part.simplify(2*grid, preserve_topology=True), sign=1)
    for ring in (model.exterior,*model.interiors):
        points = list(ring.coords)[:-1]
        for i,corner in enumerate(points):
            a,b = points[i-1],points[(i+1)%len(points)]
            first = (corner[0]-a[0],corner[1]-a[1])
            second = (b[0]-corner[0],b[1]-corner[1])
            if first[0]*second[1]-first[1]*second[0]>=0:
                continue
            for dx,dy in (first,(-second[0],-second[1])):
                if min(abs(dx),abs(dy))>2*grid or math.hypot(dx,dy)<thin/3:
                    continue
                axis=int(abs(dx)<abs(dy))
                sign=math.copysign(1,(dx,dy)[axis])

                def point(distance):
                    return tuple(value+sign*distance if j==axis else value for j,value in enumerate(corner))

                if not part.contains(Point(point(2*grid))):
                    continue
                ray = LineString((corner,point(thick+2*grid)))
                cut = part.intersection(ray)
                if cut.geom_type!='LineString' or not thin-grid<=cut.length<=thick+grid:
                    continue
                if part.boundary.intersection(cut).length>2*grid:
                    continue
                yield cut.length,LineString((point(-2*grid),point(cut.length+2*grid)))


def editable_partition_runs(body, grid):
    """Split at supported turns or junctions without changing the occupied area."""
    pending = [body]
    minimum = rules.WALL_T[0]*130
    while pending:
        part = pending.pop()
        cuts = sorted(partition_cuts(part,grid), key=lambda item:(item[0],item[1].bounds))
        for _,cut in cuts:
            parts = list(split(part,cut).geoms)
            if len(parts)==2 and min(p.area for p in parts)>=minimum:
                pending.extend(parts)
                break
        else:
            yield part


def partition_components(bands, bearing, protected, openings, grid):
    """Resolve touching wall footprints, then keep their geometric runs independently editable."""
    if not bands:
        return
    sources = [set_precision(p,grid) for _,p,_,_ in bands]
    occupied = unary_union(protected)
    wall = unary_union(sources).difference(bearing,grid_size=grid).difference(occupied,grid_size=grid)
    near_bearing = bearing.buffer(1)
    if not near_bearing.is_empty:
        # Rounded room-engine lines can leave a thin tail from a solid wall.
        # Trim it only next to a bearing wall, with no expansion of the input.
        for part in list(polygons(wall)):
            if not part.intersects(near_bearing):
                continue
            core = part.buffer(-.6,join_style=2).buffer(.6,join_style=2)
            crumbs = part.difference(core)
            tails = [r for r in polygons(crumbs) if r.area<=1000 and r.buffer(-.6).is_empty
                     and r.intersection(near_bearing).area>=.6*r.area]
            if tails:
                wall = wall.difference(unary_union(tails),grid_size=grid)
    tree = STRtree(sources)
    parts = (run for body in bearing_components(wall,[*protected,bearing],openings)
             for run in editable_partition_runs(body,grid))
    for part in sorted(parts,key=lambda p:(p.bounds,p.area)):
        if part.area<1000:
            continue
        indexes = [i for i in tree.query(part,predicate='intersects') if part.intersection(sources[i]).area>1]
        hits = [bands[i] for i in indexes]
        widths = {t for _,_,t,c in hits if not c and t is not None}
        thickness = next(iter(widths)) if len(widths)==1 and not any(c for _,_,_,c in hits) else None
        if thickness is None:
            rectangle = part.minimum_rotated_rectangle
            if rectangle.area>0 and part.area>=.995*rectangle.area:
                vertices = list(rectangle.exterior.coords)
                width = min(math.dist(a,b) for a,b in zip(vertices,vertices[1:]))
                if rules.WALL_T[0]<=width<=rules.WALL_T[1]:
                    thickness = round(width,1)
        marked = [sources[i] for i in indexes if bands[i][0]=='wall-partition-marked']
        fully_marked = bool(marked) and part.difference(unary_union(marked)).area<=1
        yield part,thickness,any(c for _,_,_,c in hits),fully_marked
