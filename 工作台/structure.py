"""Geometry and explicit DXF evidence for walls, columns and bay window sills."""
from collections import defaultdict
import math
import re

from shapely.geometry import LineString, Point, Polygon, box
from shapely import set_precision
from shapely.ops import polygonize, unary_union
import rules

BAY = re.compile(r'飄窗|飘窗|凸窗|bay[ _-]*window', re.I)
COLUMN = re.compile(r'柱|\b(?:columns?|pillars?)\b|(?:^|[-_])cols?(?:$|[-_])', re.I)
NON_LOAD = re.compile(r'非[ _-]*承重|不[ _-]*承重|non[ _-]*(?:load[ _-]*bearing|bearing)|輕質隔[牆墙]|轻质隔[牆墙]', re.I)
LOAD = re.compile(r'承重|剪力[牆墙]|結構[牆墙]|结构[牆墙]|load[ _-]*bearing|shear[ _-]*wall', re.I)


def wall_kind(text):
    if NON_LOAD.search(text):
        return 'wall-partition'
    if LOAD.search(text):
        return 'wall-load'
    return None


def arc_points(arc, step=2):
    x, y, radius, start, end = arc
    sweep = (end-start) % math.tau
    if radius <= 0 or sweep <= 0:
        return []
    # Keep chord sagitta under roughly two millimetres on ordinary floor plans.
    angle = 2*math.acos(max(-1, 1-step/radius))
    n = min(600, max(4, math.ceil(sweep/max(angle, .0001))))
    return [(x+radius*math.cos(start+sweep*i/n), y+radius*math.sin(start+sweep*i/n)) for i in range(n+1)]


def segments(ent):
    yield from ent.segs
    if ent.arcs and not ent.segs:  # Bulged polylines already contain sampled curves.
        for arc in ent.arcs:
            pts = arc_points(arc)
            yield from zip(pts, pts[1:])
    for x,y,r in ent.circles:
        points = [(x+r*math.cos(i*math.tau/48), y+r*math.sin(i*math.tau/48)) for i in range(49)]
        yield from zip(points,points[1:])


def survey_markers(entities):
    """A small inserted crosshair (circle with two diameters) is not a wall face."""
    blocks = defaultdict(list)
    for e in entities:
        if e.inst>=0 and e.handle=='-':
            blocks[e.inst].append(e)
    for parts in blocks.values():
        if sorted(e.typ for e in parts)!=['CIRCLE','LINE','LINE']:
            continue
        circles = [c for e in parts for c in e.circles]
        lines = [s for e in parts for s in e.segs]
        if len(circles)!=1 or len(lines)!=2:
            continue
        x,y,r = circles[0]
        if not 25<=r<=100:
            continue
        if any(abs(math.dist(a,b)-2*r)>2 or math.dist(((a[0]+b[0])/2,(a[1]+b[1])/2),(x,y))>2 for a,b in lines):
            continue
        (a,b),(c,d) = lines
        if abs(sum((b[i]-a[i])*(d[i]-c[i]) for i in (0,1)))>.05*math.dist(a,b)*math.dist(c,d):
            continue
        yield from parts


def ac_niches(entities, wall_layers, rooms):
    """An AC symbol in a wall-backed exterior recess, including split A and C labels."""
    labels = [(e.text.strip().upper(),Point(e.mid or e.pts[0])) for e in entities
              if e.pts and e.text and e.text.strip().upper() in ('A','C')]
    if {tag for tag,_ in labels}!={'A','C'}:
        return
    occupied = unary_union([Polygon(r['polygon']) for r in rooms])
    for ent in entities:
        if ent.typ not in ('LWPOLYLINE','POLYLINE') or ent.arcs or len(ent.pts)<4 or math.dist(ent.pts[0],ent.pts[-1])>.1:
            continue
        symbol = set_precision(Polygon(ent.pts).buffer(0),.1)
        if symbol.geom_type!='Polygon' or symbol.is_empty:
            continue
        x0,y0,x1,y1 = symbol.bounds
        rect = box(x0,y0,x1,y1)
        w,h = sorted((x1-x0,y1-y0))
        if not (350<=w<=850 and 650<=h<=1800 and symbol.equals(rect)):
            continue
        local_labels = {tag:[p for t,p in labels if t==tag and rect.contains(p)] for tag in ('A','C')}
        if not any(a.x<c.x and abs(a.y-c.y)<.4*(y1-y0) for a in local_labels['A'] for c in local_labels['C']):
            continue
        corners = list(rect.exterior.coords)[:-1]
        wall, drawing = [], []
        diagonal = False
        neighborhood = rect.buffer(320)
        for e in entities:
            if e.text or e.arcs or e.circles or (e.layer!=ent.layer and e.layer not in wall_layers):
                continue
            for a,b in e.segs:
                line = set_precision(LineString([a,b]),.1)
                if line.is_empty or not neighborhood.intersects(line):
                    continue
                target = wall if e.layer in wall_layers else drawing
                target.append(line)
                if e.layer==ent.layer and abs(a[0]-b[0])>10 and abs(a[1]-b[1])>10 and all(
                        min(math.dist(p,c) for c in corners)<=2 for p in (a,b)):
                    diagonal = True
        if not diagonal or not wall or not drawing:
            continue
        structural = unary_union(wall).buffer(1)
        candidates = []
        for face in polygonize(unary_union([*wall,*drawing])):
            outside = Polygon(face.exterior)
            u,v,s,t = outside.bounds
            if (not outside.equals(box(u,v,s,t)) or not all(
                    60<=gap<=300 for gap in (x0-u,y0-v,s-x1,t-y1))
                    or not outside.within(neighborhood) or outside.intersection(occupied).area>1):
                continue
            p = list(box(u,v,s,t).exterior.coords)
            sides = [LineString(pair) for pair in zip(p,p[1:])]
            if sum(side.difference(structural).length<=2 for side in sides)>=3:
                candidates.append(outside)
        if len(candidates)==1:
            shape = candidates[0]
            occupied = occupied.union(shape)
            yield shape


def outlines(entities, pattern, kind, limits):
    """Require a closed ring on a clearly named layer/block; also accept column circles."""
    grouped = defaultdict(list)
    direct = []
    for e in entities:
        if not pattern.search(e.layer) and not (e.blk and pattern.search(e.blk)):
            continue
        if e.typ in ('TEXT','MTEXT','ATTRIB','DIMENSION','LEADER','MLEADER'):
            continue
        source = e.layer if pattern.search(e.layer) else e.blk
        if len(e.pts)>=4 and math.dist(e.pts[0],e.pts[-1])<.1 and e.segs:
            direct.append((Polygon(e.pts), source))
        else:
            for a,b in segments(e):
                a,b = [tuple(round(x,1) for x in p) for p in (a,b)]
                if a != b:
                    grouped[source].append(LineString((a,b)))
    for source, lines in grouped.items():
        direct.extend((shape,source) for shape in polygonize(unary_union(lines)))
    accepted = []
    for shape,source in sorted(direct, key=lambda row: -row[0].area):
        if not shape.is_valid or shape.interiors or not limits[0] <= shape.area <= limits[1]:
            continue
        if any(shape.intersection(p).area >= .82*min(shape.area,p.area) for p,_,_ in accepted):
            continue
        accepted.append((shape, kind, f'原图图层或图块的闭合轮廓：{source}'))
    return accepted


def framed_columns(entities, rooms, low=200, high=1000):
    """A closed rectangle at a wall junction is a column even where no layer or block names it: walls end on at least
    two of its sides, it is wider than each of those walls (it stands proud of their faces), and it is not floor."""
    lines = [LineString(seg) for e in entities if e.typ in ('LINE','LWPOLYLINE','POLYLINE') and not e.dash_pattern
             for seg in e.segs if math.dist(*seg)>1]
    if not lines:
        return []
    floors = unary_union([p for r in rooms if len(r['polygon'])>=3 and (p:=Polygon(r['polygon'])).is_valid])
    from shapely.strtree import STRtree
    tree = STRtree(lines)
    found = []
    for shape in polygonize(unary_union(lines)):
        rect = shape.minimum_rotated_rectangle
        if shape.interiors or rect.geom_type!='Polygon' or shape.area<.97*rect.area:
            continue
        corners = list(rect.exterior.coords)
        sides = [LineString(corners[i:i+2]) for i in range(4)]
        if not all(low<=side.length<=high for side in sides) or shape.intersection(floors).area>.05*shape.area:
            continue
        walled = 0
        for side in sides:
            (ax,ay),(bx,by) = side.coords
            ux,uy = (bx-ax)/side.length,(by-ay)/side.length
            # Lines ending on this side and running away from the box, across it: the faces of an abutting wall.
            stops = []
            for i in tree.query(side.buffer(2)):
                (px,py),(qx,qy) = lines[i].coords
                for (sx,sy),(fx,fy) in (((px,py),(qx,qy)),((qx,qy),(px,py))):
                    if side.distance(Point(sx,sy))<=2 and shape.distance(Point(fx,fy))>1 \
                            and abs((fx-sx)*ux+(fy-sy)*uy)<=.05*math.dist((sx,sy),(fx,fy)) and math.dist((sx,sy),(fx,fy))>=low:
                        stops.append((sx-ax)*ux+(sy-ay)*uy)
            # The whole bundle ending here is the abutting wall (a window frame's rails fill its cap entirely).
            spread = max(stops)-min(stops) if len(stops)>=2 else 0
            if rules.WALL_T[0]<=spread<=rules.WALL_T[1] and side.length>=spread+40:
                walled += 1
        if walled>=2:
            found.append(shape)
    return found


def structural_walls(walls, entities):
    """Tag wall faces by same-line evidence; ambiguous labels leave the type unconfirmed."""
    typed = []
    for e in entities:
        kind = wall_kind(e.layer) or wall_kind(e.blk or '')
        if kind:
            for a,b in segments(e):
                if math.dist(a,b) > 5:
                    typed.append((kind,a,b,f'原图图层或图块：{e.layer if wall_kind(e.layer) else e.blk}'))
    output = []
    used = set()
    for a,b in walls:
        length = math.dist(a,b)
        if length <= .1:
            continue
        u = ((b[0]-a[0])/length,(b[1]-a[1])/length)
        matches = {}
        covered = []
        for i,(kind,p,q,evidence) in enumerate(typed):
            def projection(pt):
                x,y=pt[0]-a[0],pt[1]-a[1]
                return x*u[0]+y*u[1], abs(x*u[1]-y*u[0])
            (p0,n0),(q0,n1)=projection(p),projection(q)
            if max(n0,n1)>12:
                continue
            lo,hi=sorted((p0,q0))
            overlap=min(length,hi)-max(0,lo)
            if overlap>=.70*length:
                matches[kind]=evidence
            if overlap>=.85*(hi-lo):
                covered.append(i)
        if len(matches)==1:
            kind,evidence=next(iter(matches.items()))
            used.update(covered)
        else:
            kind,evidence='wall','墙面线；图面没有足够证据确认是否承重' if not matches else '原图有互相冲突的墙体分类'
            if matches:
                used.update(covered)
        output.append((kind,[a,b],evidence,'wall'))
    # Explicit layers may contain geometry omitted by the room recognizer.
    for i,(kind,a,b,evidence) in enumerate(typed):
        if i not in used:
            output.append((kind,[a,b],evidence,kind))
    # Text alone can tag a nearby face only when there is one clearly closest candidate.
    for e in entities:
        tag=wall_kind(e.text or '')
        if not tag or not e.pts or len(e.text.strip())>18:
            continue
        point=Point(e.mid or e.pts[0])
        hits=sorted((point.distance(LineString(line)),i) for i,(kind,line,_,_) in enumerate(output))
        if not hits or hits[0][0]>250 or len(hits)>1 and hits[1][0]-hits[0][0]<85:
            continue
        _,i=hits[0]
        kind,line,evidence,identity=output[i]
        if kind=='wall' and not any(w in evidence for w in ('冲突','衝突')):
            output[i]=(tag,line,f'邻近原图文字：{e.text.strip()}',identity)
        elif kind!=tag:
            output[i]=('wall',line,'原图有互相冲突的墙体分类',identity)
    return output


def bay_outlines(entities, walls, rooms):
    result = [(shape,kind,evidence,None) for shape,kind,evidence in outlines(entities,BAY,'bay-window',(80_000,8_000_000))]
    glass = re.compile(r'窗|玻璃|glaz|glass|window',re.I)
    faces = [LineString(line) for line in walls if math.dist(*line)>100]
    interior = unary_union([Polygon(r['polygon']) for r in rooms if r.get('name') and r.get('kind') is None])
    # For a partial ARC require two wall jambs and outward projection; an unlabeled
    # generic window arc alone is never enough to distinguish a bay from a normal window.
    for ent in entities:
        explicit = bool(BAY.search(ent.layer) or BAY.search(ent.blk or ''))
        if not explicit and not glass.search(ent.layer):
            continue
        for arc in ent.arcs:
            points=arc_points(arc)
            if len(points)<3:
                continue
            a,b=points[0],points[-1]
            chord=LineString([a,b]); depth=max(Point(p).distance(chord) for p in points)
            shape=Polygon(points)
            if not (550<=chord.length<=5000 and 130<=depth<=1500 and shape.is_valid
                    and 80_000<=shape.area<=8_000_000):
                continue
            if any(shape.intersection(old).area >= .65*min(shape.area,old.area) for old,_,_,_ in result):
                continue
            if not all(any(Point(p).distance(w)<=130 for w in faces) for p in (a,b)):
                continue
            if not explicit and (interior.is_empty or chord.distance(interior)>230 or
                                 shape.intersection(interior).area>.15*shape.area):
                continue
            evidence='外飘窗图层或图块的圆弧及两侧墙端' if explicit else '窗图层的外凸圆弧及两侧墙端；待核'
            result.append((shape,'bay-window',evidence,round(depth,1)))
    return result
