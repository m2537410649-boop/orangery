"""Recover open rooms from surveyed boundaries and corroborating DXF sheets."""
from itertools import combinations
import math

from shapely import line_merge, set_precision
from shapely.affinity import translate
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import split, unary_union


def area_zones(entities, labels, names, shift):
    """Keep only a closed source outline that agrees with both of its dimensions."""
    names = [(name,Point(at)) for name,at in names]
    labels = [(label,Point(label['at'])) for label in labels]
    for e in entities:
        if e.typ not in ('POLYLINE','LWPOLYLINE') or e.arcs or len(e.pts)<4 or math.dist(e.pts[0],e.pts[-1])>.1:
            continue
        region = Polygon(e.pts)
        if not region.is_valid or region.area<1e6:
            continue
        marks = [(label,at) for label,at in labels if region.covers(at)]
        seeds = [(name,at) for name,at in names if region.covers(at)]
        if len(marks)!=1 or len(seeds)!=1:
            continue
        (measure,at),(name,seed) = marks[0],seeds[0]
        if abs(region.area/1e6-measure['S'])>.075 or abs(region.length/1000-measure['C'])>.075:
            continue
        yield name, translate(region,*shift), translate(at,*shift), translate(seed,*shift)


def _corner_split(floor, edge, supported, *, inward_corners=False):
    ring = floor.exterior
    vertices = list(ring.coords)[:-1]
    corners = []
    for i,v in enumerate(vertices):
        if not edge.covers(Point(v)) or not supported.covers(Point(v)):
            continue
        if inward_corners:
            p,q = vertices[i-1],vertices[(i+1)%len(vertices)]
            turn = (v[0]-p[0])*(q[1]-v[1]) - (v[1]-p[1])*(q[0]-v[0])
            if turn==0 or (turn>0)==ring.is_ccw:
                continue
        corners.append(v)
    for a,b in combinations(corners,2):
        if a[0]!=b[0] and a[1]!=b[1]:
            continue
        seam = LineString((a,b))
        if (not 650<=seam.length<=4500 or not floor.covers(seam) or
                floor.boundary.intersection(seam).length>1 or not edge.covers(seam)):
            continue
        parts = list(split(floor,seam).geoms)
        if len(parts)==2 and all(not p.interiors and p.area>=1e6 for p in parts):
            yield from ((new,old,(a,b)) for new,old in (parts,parts[::-1]))


def _beam_split(floor, reference, supported, beam_faces, layouts):
    """Prefer the mouth of an existing wing over a planned partition inside it."""
    for face in beam_faces:
        if not floor.intersects(face):
            continue
        for new,old,(a,b) in _corner_split(floor,face.buffer(1),supported,inward_corners=True):
            if (math.dist(a,b)<.9*face.length or new.area>min(1.8*reference.area,.45*floor.area) or
                    new.intersection(reference).area<.98*reference.area):
                continue
            corroborated = [p for p in layouts() if p.intersection(reference).area>=.92*max(p.area,reference.area)
                            and new.intersection(p).area>=.98*p.area]
            if len(corroborated)==1:
                yield new,old,(a,b)


def _long_beam_faces(beam_outlines):
    for outline in beam_outlines:
        p = set_precision(Polygon(outline),1)
        if p.geom_type!='Polygon' or p.is_empty:
            continue
        box = p.envelope
        x0,y0,x1,y1 = box.bounds
        short,long = sorted((x1-x0,y1-y0))
        if not 90<=short<=850 or not 650<=long<=4500 or long<2*short or p.area<.98*box.area:
            continue
        a,b,c,d,_ = box.exterior.coords
        yield from (LineString((u,v)) for u,v in ((a,b),(b,c),(c,d),(d,a)) if math.dist(u,v)==long)


def _registered_split(floor, reference, supported, layouts):
    """A bent or unmarked divider needs a second aligned outline and survey wall ends."""
    # Survey faces are already snapped to whole millimetres. Align the area
    # polygon to that same grid so a shared edge does not leave a thin sliver.
    drawn = set_precision(reference,1)
    if drawn.geom_type!='Polygon' or drawn.interiors or drawn.is_empty:
        return
    new = floor.intersection(drawn)
    old = floor.difference(drawn)
    if any(p.geom_type!='Polygon' or p.interiors or p.area<1e6 for p in (new,old)):
        return
    if new.area<.98*drawn.area or new.boundary.intersection(supported).length<.4*new.length:
        return
    divider = line_merge(new.boundary.intersection(old.boundary))
    if divider.geom_type!='LineString' or not 650<=divider.length<=4500:
        return
    coords = list(divider.coords)
    if not all(supported.covers(Point(p)) for p in (coords[0],coords[-1])):
        return
    corroborated = [p for p in layouts() if
                    p.intersection(new).area>=.92*max(p.area,new.area) and
                    p.boundary.buffer(120).covers(divider)]
    if len(corroborated)==1:
        yield new,old,tuple(zip(coords,coords[1:]))


def partition_open_rooms(items, zones, local_walls, other_names, layouts_for=None, *, beam_outlines=()):
    """Split room area only; never copy a reference partition as a survey wall."""
    if not zones or not local_walls:
        return []
    supported = unary_union([LineString(s) for s in local_walls]).buffer(2)
    beam_faces = list(_long_beam_faces(beam_outlines))
    recovered,dividers = [],[]
    def recover(zone, mode):
        name,reference,measure,seed = zone
        for item in items:
            if item.get('kind','room')!='room' or item.get('identityKind')!='room' or item.get('name')==name:
                continue
            floor = Polygon(item['polygon'])
            if not floor.contains(measure) or not floor.contains(seed) or floor.area<reference.area*1.25:
                continue
            candidates = []
            if mode=='survey-beam':
                splits = _beam_split(floor,reference,supported,beam_faces,lambda:layouts_for(name))
            elif mode=='registered':
                splits = _registered_split(floor,reference,supported,lambda:layouts_for(name))
            else:
                splits = _corner_split(floor,reference.boundary.buffer(2),supported)
            for new,old,seam in splits:
                if not (new.contains(measure) and new.contains(seed)):
                    continue
                if mode!='survey-beam' and new.intersection(reference).area<.8*max(new.area,reference.area):
                    continue
                if not any(text!=name and old.contains(at) for text,at in other_names):
                    continue
                if any(text!=name and new.contains(at) for text,at in other_names):
                    continue
                candidates.append((new,old,seam))
            if len(candidates)!=1:
                continue
            new,old,seam = candidates[0]
            def contour(shape):
                at = shape.representative_point()
                return dict(polygon=list(shape.exterior.coords)[:-1],anchor=[at.x,at.y],
                            area=shape.area/1e6,perimeter=shape.length/1000)
            item.update(contour(old))
            if mode=='survey-beam':
                evidence = '面积图与布置图确认房名；按原始勘测图双线梁及两端墙角量算整个开放区域'
                remainder = '原图墙线与开口形成的空间；沿勘测图的梁及两端墙角分出相邻的开放空间'
            elif mode=='registered':
                evidence = '面积标注图的独立轮廓与平面布置图相符；沿勘测图墙面及图示分界划分'
                remainder = '原图墙线与开口形成的空间；按相符的面积标注与平面布置分出相邻的开放空间'
            else:
                evidence = '面积标注图的独立轮廓及房名；沿勘测图两侧墙角之间的通口划分，不画成墙体'
                remainder = '原图墙线与开口形成的空间；按面积标注与原图墙角分出相邻的开放空间'
            item['evidence'] = remainder
            recovered.append(dict(kind='room',identityKind='room',name=name,drawnArea=None,evidence=evidence,
                                  **contour(new)))
            dividers.extend(seam if mode=='registered' else [seam])
            return True
        return False

    unresolved = [zone for zone in zones if not recover(zone,'corner')]
    if layouts_for is not None:
        if beam_faces:
            unresolved = [zone for zone in unresolved if not recover(zone,'survey-beam')]
        for zone in unresolved:
            recover(zone,'registered')
    items.extend(recovered)
    return dividers
