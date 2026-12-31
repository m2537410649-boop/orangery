"""Find exterior floor areas bounded by original wall, edge-beam and glazing lines."""
import math
import re

from shapely import set_precision
from shapely.affinity import translate
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from structure import BAY, segments

TERRACE_NOTE = re.compile(r'露[台臺]|陽[台臺]|阳[台臺]|\b(?:terrace|balcony)\b', re.I)
GUARDRAIL = re.compile(r'[护護][栏欄]|欄杆|栏杆|guardrail', re.I)
GLAZING = re.compile(r'窗|玻璃|護欄|护栏|glaz|glass|window|guardrail', re.I)
BALCONY_RAIL = re.compile(r'玻璃|護欄|护栏|欄杆|栏杆|glaz|glass|guardrail|(?:^|[^a-z])(?:bo[ _-]*li|hu[ _-]*lan)(?:$|[^a-z])', re.I)
BEAM = re.compile(r'梁|beam', re.I)
FLOOR_NOTE = re.compile(r'(?:地面|地坪)(?:無|无|未)?下沉')


def item_polygons(rooms):
    return [p for r in rooms if (p:=Polygon(r['polygon'])).is_valid]


def extend_to_door_thresholds(items, features, walls):
    """Fill the exterior half of a clear door opening, up to the indoor boundary."""
    terraces = [i for i,r in enumerate(items) if r.get('identityKind')=='terrace']
    doors = [f for f in features if f['kind']=='door']
    if not terraces or not doors:
        return
    floors = [Polygon(f['points']) for f in features if f['kind']=='room']
    floor_borders = [floor.boundary.buffer(1) for floor in floors]
    solids = [Polygon(f['points'],f.get('holes',[])) for f in features
              if f.get('solid') or f['kind'] in ('column','bay-window','ac-outdoor','flue','pipe')]
    blockers = unary_union([*floors,*solids])
    supports = unary_union([LineString(s) for s in walls]+[
        Polygon(f['points']).boundary for f in features if f['kind']=='window' and f.get('solid')]).buffer(1)
    for f in doors:
        a,b = f['points']
        run = 0 if a[1]==b[1] else 1
        off = 1-run
        if a[off]!=b[off] or math.dist(a,b)<600:
            continue
        seam = LineString((a,b))
        if sum(border.covers(seam) for border in floor_borders)!=1:
            continue
        candidates = []
        for i in terraces:
            terrace = Polygon(items[i]['polygon'])
            points = list(terrace.exterior.coords)
            faces = {p[off] for p,q in zip(points,points[1:]) if p[off]==q[off]
                     and 12<=abs(p[off]-a[off])<=180
                     and max(p[run],q[run])>=min(a[run],b[run])-1
                     and min(p[run],q[run])<=max(a[run],b[run])+1}
            for face in faces:
                def at_edge(p):
                    along = min((v[run] for v in points if v[off]==face),key=lambda v:abs(v-p[run]))
                    at = [0,0]
                    at[off],at[run] = face,along if abs(along-p[run])<=.75 else p[run]
                    return at
                c,d = at_edge(a),at_edge(b)
                if not terrace.boundary.covers(LineString((c,d))):
                    continue
                if not all(supports.covers(LineString((p,q))) for p,q in ((a,c),(b,d))):
                    continue
                threshold = Polygon((a,b,d,c))
                if blockers.intersection(threshold.buffer(-1)).area>1 or threshold.intersection(terrace).area>1:
                    continue
                # Remove the small rounding overlap between the original
                # terrace contour and the millimetre-snapped wall or frame.
                threshold = threshold.difference(blockers)
                if threshold.geom_type!='Polygon' or threshold.is_empty:
                    continue
                if any(j!=i and threshold.intersection(Polygon(items[j]['polygon'])).area>1 for j in terraces):
                    continue
                extended = terrace.union(threshold)
                if extended.geom_type=='Polygon' and not extended.interiors:
                    candidates.append((i,extended))
        if len(candidates)!=1:
            continue
        i,extended = candidates[0]
        p = extended.representative_point()
        points = list(extended.exterior.coords)[:-1]
        note = '；门槛算至门洞中心线'
        evidence = items[i]['evidence']
        if not evidence.endswith(note):
            evidence += note
        items[i].update(polygon=points,anchor=[p.x,p.y],area=extended.area/1e6,
                        perimeter=extended.length/1000,evidence=evidence)
        features[i].update(points=points,anchor=[p.x,p.y],evidence=evidence)


def unlabelled_balconies(entities, wall_layers, rooms, openings):
    """A façade opening and matched pairs of glazing returns can bound a balcony.

    Require two complete U-shaped outlines rooted in the original façade.
    Measure from the inner rails so the thickness of the glass is excluded.
    """
    glass, wall = [], []
    for e in entities:
        if e.text or e.arcs or e.circles:
            continue
        if BALCONY_RAIL.search(e.layer) and not BAY.search(e.layer) and not BAY.search(getattr(e,'blk','') or ''):
            glass.extend(e.segs)
        elif e.layer in wall_layers:
            wall.extend(LineString(s) for s in e.segs if math.dist(*s)>1)
    if not glass or not wall:
        return
    tol = 12  # source tolerance, in mm
    wall_support = unary_union(wall).buffer(tol)
    wall_index = STRtree(wall)
    occupied = unary_union(item_polygons(rooms))
    floor = unary_union(item_polygons([r for r in rooms if r.get('kind') in (None,'room')]))
    for opening in openings:
        if not opening.get('outside') or opening.get('end_style')!='facing':
            continue
        a,b = opening['a'],opening['b']
        run = 0 if abs(a[1]-b[1])<=2 else 1
        normal = 1-run
        if abs(a[normal]-b[normal])>2:
            continue
        left,right = sorted((a[run],b[run]))
        width = right-left
        if not 1250<=width<=6000:
            continue
        mid, face = (left+right)/2,(a[normal]+b[normal])/2
        def pt(u,v):
            return (u,v) if run==0 else (v,u)
        inside = [s for s in (-1,1) if floor.contains(Point(pt(mid,face+400*s)))]
        if len(inside)!=1:
            continue
        outside = -inside[0]
        def world(u,v):
            return pt(u,face+outside*v)
        if occupied.covers(Point(world(mid,400))):
            continue
        # Store each return as (lateral coordinate, root depth, tip depth).
        sides, fronts = [], []
        for p,q in glass:
            u1,u2 = p[run],q[run]
            v1,v2 = sorted((outside*(p[normal]-face),outside*(q[normal]-face)))
            if abs(u1-u2)<=2 and -tol<=v1<=350 and 450<=v2-v1<=4000:
                u = (u1+u2)/2
                if wall_support.covers(Point(world(u,v1))):
                    sides.append((u,v1,v2))
            elif v2-v1<=2 and abs(u1-u2)>=width*.7:
                fronts.append(((v1+v2)/2,*sorted((u1,u2))))
        # A glass pane across the access is a window, not a route to the balcony.
        if any(-350<=v<=350 and min(right,r)-max(left,l)>=width*.8 for v,l,r in fronts):
            continue
        sides = sorted(set(sides))
        def paired(edge, step):
            for inner in sides:
                if step*(inner[0]-edge)<-tol:
                    continue
                for outer in sides:
                    gauge = step*(outer[0]-inner[0])
                    if 40<=gauge<=260 and abs(outer[1]-inner[1])<=tol and abs(outer[2]-inner[2]-gauge)<=tol:
                        yield inner,outer
        def front_at(i,j):
            return next((v for v,l,r in fronts if abs(v-i[2])<=tol and abs(v-j[2])<=tol
                         and abs(i[0]-l)<=tol and abs(j[0]-r)<=tol),None)
        candidates = {}
        for i,oi in paired(left,-1):
            for j,oj in paired(right,1):
                span = j[0]-i[0]
                if not width-tol<=span<=2.4*width or abs(i[1]-j[1])>tol or abs(i[2]-j[2])>tol:
                    continue
                if abs(oi[2]-oj[2])>tol or abs((i[0]-oi[0])-(oj[0]-j[0]))>tol:
                    continue
                root,tip = max(i[1],j[1]),front_at(i,j)
                if tip is None or front_at(oi,oj) is None:
                    continue
                if any(root+tol<v<tip-tol and min(j[0],r)-max(i[0],l)>=.8*span for v,l,r in fronts):
                    continue
                shape = box(*LineString([world(i[0],root),world(j[0],tip)]).bounds)
                inset = shape.buffer(-tol)
                if shape.intersection(occupied).area>1 or any(
                        wall[k].intersection(inset).length>tol for k in wall_index.query(inset)):
                    continue
                key = tuple(round(v,1) for v in shape.bounds)
                candidates[key] = shape
        if len(candidates)==1:
            shape = next(iter(candidates.values()))
            occupied = occupied.union(shape)
            yield shape, '外墙开口与相接的内外两道 U 形玻璃线；面积沿内侧线量算'


def unmatched_labels(entities, rooms, guardrails=False):
    occupied = unary_union(item_polygons(rooms))
    return [point for e in entities if e.pts and e.text and len(e.text.strip())<=50
            and (TERRACE_NOTE.search(e.text) or guardrails and GUARDRAIL.search(e.text))
            and not occupied.covers(point:=Point(e.pts[0]))]


def match_terraces(candidates, shift, entities, wall_layers, rooms, labels, bounds):
    """Require local labels and substantial local boundary support for a registered terrace."""
    if not labels or not candidates:
        return []
    occupied = unary_union(item_polygons(rooms))
    shapes = [translate(g,*shift) for g in candidates]
    target = unary_union([g.boundary.buffer(130) for g in shapes])
    edge_sets = [[],[]]
    for e in entities:
        glass = bool(GLAZING.search(e.layer))
        if e.text or e.circles or not (glass or BEAM.search(e.layer) or e.layer in wall_layers):
            continue
        for a,b in segments(e):
            if a!=b:
                line = LineString([a,b])
                if target.intersects(line):
                    edge_sets[glass].append(line)
    solid, glass = (unary_union(lines).buffer(120) for lines in edge_sets)
    supported = solid.union(glass)
    matches = []
    for shape in shapes:
        if not bounds.covers(shape) or not any(shape.covers(note) and not occupied.covers(note) for note in labels):
            continue
        edge = shape.boundary
        if (edge.intersection(supported).length<.82*edge.length
                or edge.intersection(glass).length<.32*edge.length):
            continue
        overlap = shape.intersection(occupied)
        if overlap.area>.03*shape.area or overlap.difference(edge.buffer(250)).area>1000:
            continue
        clipped = shape.difference(occupied)
        if clipped.geom_type=='Polygon' and not clipped.interiors and not clipped.is_empty:
            matches.append(clipped)
            occupied = occupied.union(clipped)
    return matches


def terrace_outlines(entities, wall_layers, rooms):
    labels, floor_notes = [], []
    for e in entities:
        text = (e.text or '').strip()
        if not e.pts or len(text)>50:
            continue
        explicit = bool(TERRACE_NOTE.search(text))
        if explicit or GUARDRAIL.search(text):
            labels.append((Point(e.pts[0]),explicit))
        if FLOOR_NOTE.search(text):
            floor_notes.append(Point(e.pts[0]))
    if not labels:
        return []

    records, beam_lines, barriers = [], [], []
    for e in entities:
        if e.text or e.circles:
            continue
        glass = bool(GLAZING.search(e.layer))
        beam = bool(BEAM.search(e.layer))
        if not (glass or beam or e.layer in wall_layers):
            continue
        for a,b in segments(e):
            if math.dist(a,b)>1:
                line = set_precision(LineString([a,b]),.1)
                if not line.is_empty:
                    records.append((line,glass,beam,bool(e.arcs)))
                    if beam:
                        beam_lines.append(line)
                    if glass or not beam:
                        barriers.append(line)
    tree = STRtree([line for line,*_ in records])
    floor = unary_union(item_polygons(rooms))
    adjacent = floor.buffer(320)
    result, side_patches = [], []
    for shape in polygonize(unary_union([line for line,*_ in records])):
        if (shape.interiors or not 2e6<=shape.area<=120e6
                or shape.intersection(floor).area>1000):
            continue
        notes = [(note,explicit) for note,explicit in labels if shape.covers(note)]
        if not notes:
            if any(shape.covers(note) for note in floor_notes):
                side_patches.append(shape)
            continue
        edge = shape.boundary
        near = edge.buffer(300)
        if edge.intersection(adjacent).length<500:
            continue
        support = [records[i] for i in tree.query(near,predicate='intersects')]
        glass_support = sum(line.intersection(near).length for line,glass,_,_ in support if glass)
        if glass_support<700:
            continue
        explicit = any(mark for _,mark in notes)
        if not explicit:
            # A guardrail label alone could belong to an internal stair void.
            # Require the curved edge beam and a corresponding curved glazing run.
            if not any(beam and curved and line.intersection(edge).length>=20
                       for line,_,beam,curved in support):
                continue
            glass_arcs = [line for line,glass,_,curved in support if glass and curved]
            if not any(note.distance(line)<=1100 for note,_ in notes for line in glass_arcs):
                continue
        evidence = ('原图露台或阳台标注，及墙、边梁与玻璃围成的轮廓' if explicit else
                    '原图玻璃护栏标注，及外侧圆弧边梁、玻璃与墙围成的轮廓')
        result.append((shape,evidence))
    if result and side_patches and beam_lines:
        beam_border = unary_union(beam_lines).buffer(.25)
        wall_border = unary_union(barriers).buffer(.25)
        # An overhead beam can divide two parts of one terrace in the
        # plan graph. Join only a separately annotated floor patch across
        # a long beam seam with no separating wall or glass.
        for patch in side_patches:
            if patch.boundary.intersection(adjacent).length<500:
                continue
            matches = []
            for i,(shape,evidence) in enumerate(result):
                seam = shape.boundary.intersection(patch.boundary)
                if (seam.length<800 or seam.intersection(beam_border).length<.99*seam.length
                        or seam.intersection(wall_border).length>.01*seam.length):
                    continue
                merged = shape.union(patch)
                if merged.geom_type=='Polygon' and not merged.interiors and merged.area<=120e6:
                    matches.append((i,merged,evidence))
            if len(matches)==1:
                i,shape,evidence = matches[0]
                result[i]=(shape,evidence+'；相邻地面跨过边梁')
    return result
