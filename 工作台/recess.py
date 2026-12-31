"""Keep window-jamb extensions and projection guides out of floor topology."""
from copy import copy
from itertools import combinations
import math

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

import rules
from beam_recognition import detect_beams
from features import find_windows, line_parts


def axis_line(axis, start, end, offset):
    def point(along):
        return (along, offset) if axis==0 else (offset, along)
    return LineString((point(start),point(end)))


def supported(line, source, tolerance=2):
    return source.intersection(line.buffer(tolerance,cap_style='flat')).length>=.96*line.length


def recess_guides(result, entities, structural):
    """Require two drawn side boundaries, one exterior frame and a single divider."""
    rooms = [Polygon(r['poly']) for r in result['unnamed'] if len(r['poly'])>=3]
    rooms = [r for r in rooms if r.is_valid]
    if len(rooms)<2 or not any(e.dash_pattern for e in entities):
        return
    beams = [b.shape for b in detect_beams(entities,result['walls']).for_drawing if b.dashed]
    if len(beams)<2:
        return
    frames = [Polygon(w['points']) for w in find_windows(result,structural) if w.get('solid')]
    if not frames:
        return
    lines = [LineString((a,b)) for e in structural if e.typ in ('LINE','LWPOLYLINE','POLYLINE')
             and not e.arcs for a,b in e.segs if math.dist(a,b)>10]
    # Coverage is measured as a union so duplicate CAD strokes cannot provide
    # independent evidence. Round only for matching the room engine's grid.
    source = unary_union(lines)
    thin, thick = rules.WALL_T
    for first, second in combinations(rooms,2):
        strip, host = sorted((first,second),key=lambda r:r.area)
        seam = strip.boundary.intersection(host.boundary)
        if seam.geom_type!='LineString' or seam.length<500:
            continue
        bounds = seam.bounds
        axis = int(bounds[3]-bounds[1]>bounds[2]-bounds[0])
        normal = 1-axis
        if bounds[normal+2]-bounds[normal]>2:
            continue
        near, far = sorted((strip.bounds[normal],strip.bounds[normal+2]),
                           key=lambda v:abs(v-bounds[normal]))
        depth = abs(far-near)
        if depth>min(2*thick,.6*seam.length) or strip.area<.96*strip.envelope.area:
            continue
        direction = math.copysign(1,near-far)
        for frame in frames:
            fb = frame.bounds
            width, frame_depth = fb[axis+2]-fb[axis],fb[normal+2]-fb[normal]
            if not thin<=frame_depth<=thick or width<.6*seam.length or depth<frame_depth:
                continue
            if abs(fb[normal+(2 if direction>0 else 0)]-far)>2:
                continue
            inner = axis_line(axis,fb[axis],fb[axis+2],far)
            if strip.boundary.intersection(inner).length<.96*width:
                continue
            back = host.bounds[normal+(2 if direction>0 else 0)]
            side_bounds = []
            for side in (0,2):
                for beam in beams:
                    bb = beam.bounds
                    start, end = sorted((bb[normal],bb[normal+2]),key=lambda v:abs(v-far))
                    edge = bb[axis+side]
                    if (abs(start-far)<=2 and abs(end-back)<=thick
                            and abs(end-start)>=2*(bb[axis+2]-bb[axis])
                            and abs(edge-bounds[axis+side])<=thick
                            and supported(axis_line(normal,start,end,edge),source)):
                        side_bounds.append(edge)
                        break
            if len(side_bounds)!=2 or side_bounds[1]-side_bounds[0]<seam.length-2:
                continue
            start,end = side_bounds
            divider = axis_line(axis,start,end,near)
            # Reject a genuine paired partition near the seam, including a
            # shorter run with its own return wall.
            inner_span = (start+thin,end-thin)
            parallel = [line for line in lines if line.length>=max(250,.22*divider.length)
                        and line.bounds[normal+2]-line.bounds[normal]<=2
                        and thin-2<=abs(line.bounds[normal]-near)<=thick+2
                        and min(line.bounds[axis+2],inner_span[1])-max(line.bounds[axis],inner_span[0])
                        >=max(250,.22*divider.length)]
            extensions = [axis_line(normal,far,near,fb[axis+side]) for side in (0,2)]
            if parallel or not all(supported(g,source) for g in (divider,*extensions)):
                continue
            yield from (divider,*extensions)
            break


def without_recess_guides(entities, guides):
    for ent in entities:
        if ent.typ not in ('LINE','LWPOLYLINE','POLYLINE') or not ent.segs or ent.arcs:
            yield ent
            continue
        kept = []
        for a,b in ent.segs:
            if a==b:
                continue
            line = LineString((a,b))
            # Work only on collinear guide strokes. Keep crossing wall faces
            # and the original frame on the other side of the window jamb.
            mask = [g.buffer(2,cap_style='flat') for g in guides
                    if abs((b[0]-a[0])*(g.coords[-1][1]-g.coords[0][1])
                           -(b[1]-a[1])*(g.coords[-1][0]-g.coords[0][0]))<=line.length*g.length*.003]
            if not mask:
                kept.append((a,b))
                continue
            for part in line_parts(line.difference(unary_union(mask))):
                if part.length>2:
                    kept.append((tuple(part.coords[0]),tuple(part.coords[-1])))
        if kept==ent.segs:
            yield ent
        elif kept:
            trimmed = copy(ent)
            trimmed.segs = kept
            trimmed.pts = list(dict.fromkeys(p for seg in kept for p in seg))
            yield trimmed
