"""Resolve ambiguous straight DXF strokes using their surrounding wall geometry."""
from dataclasses import dataclass
from math import dist

import rules
from shapely.geometry import LineString, Point, Polygon, box
from shapely.strtree import STRtree

from structure import wall_kind
from window_geometry import axis_line, covered, source_runs

MIN_WALL, MAX_WALL = rules.WALL_T
TOLERANCE = 2  # mm, matching the rounded wall lines used for room outlines


@dataclass(frozen=True)
class Run:
    axis: int
    offset: float
    lo: float
    hi: float

    @property
    def length(self):
        return self.hi-self.lo

    def line(self):
        return axis_line(self.axis,self.offset,self.lo,self.hi)


def as_run(segment):
    a,b = segment
    for axis in (0,1):
        across = 1-axis
        lo,hi = sorted((round(a[axis]),round(b[axis])))
        if abs(a[across]-b[across])<=1 and hi-lo>1:
            return Run(axis,round((a[across]+b[across])/2),lo,hi)
    return None


def rectangle_edges(shape, axis):
    positions = shape.bounds
    cross = 1-axis
    return [Run(axis,offset,positions[axis],positions[axis+2])
            for offset in (positions[cross],positions[cross+2])]


def parallel_runs(run, runs, tree):
    near = run.line().buffer(MAX_WALL+TOLERANCE,cap_style='flat')
    for i in tree.query(near):
        face = runs[i]
        gap = abs(face.offset-run.offset)
        if face.axis==run.axis and MIN_WALL<=gap<=MAX_WALL:
            overlap = min(run.hi,face.hi)-max(run.lo,face.lo)
            if overlap>0:
                yield face,overlap


def outlined_symbols(entities):
    """Exclude inset rectangles attached to the free side of a separately paired wall."""
    rectangles = []
    independent = []
    for entity in entities:
        if (entity.typ in ('POLYLINE','LWPOLYLINE') and not entity.arcs and not entity.dash_pattern
                and len(entity.pts)==5 and dist(entity.pts[0],entity.pts[-1])<=1
                and not wall_kind(entity.blk or '')):
            shape = Polygon([tuple(round(v) for v in p) for p in entity.pts])
            if shape.is_valid and shape.equals(shape.envelope):
                rectangles.append((entity,shape))
                continue
        independent.append(entity)
    if len(rectangles)<2:
        return set()
    runs = [Run(*parts) for parts in source_runs(independent)]
    tree = STRtree([run.line() for run in runs])
    shapes = STRtree([shape for _,shape in rectangles])
    excluded = set()
    for outer_entity,outer in rectangles:
        x0,y0,x1,y1 = outer.bounds
        span = (x1-x0,y1-y0)
        axis = int(span[1]>span[0])
        depth = span[1-axis]
        if not MIN_WALL<=depth<=MAX_WALL or span[axis]<max(rules.PAIR_MIN_RUN,2*depth):
            continue
        for i in shapes.query(outer,predicate='contains_properly'):
            inner_entity,inner = rectangles[i]
            margins = [abs(a-b) for a,b in zip(outer.bounds,inner.bounds)]
            if min(margins)<TOLERANCE or max(margins)>MIN_WALL/2 or max(margins)>1.5*min(margins):
                continue
            for attached in rectangle_edges(outer,axis):
                free = 1 if outer.centroid.coords[0][1-axis]>attached.offset else -1
                if not covered(attached.line(),tree,TOLERANCE):
                    continue
                if not any((face.offset-attached.offset)*free<0 and overlap>=.75*attached.length
                           for face,overlap in parallel_runs(attached,runs,tree)):
                    continue
                # The wall is part of a drawn turn at both ends. A rectangle
                # with no independent structural attachment can itself be a wall core.
                ending = (attached.offset,attached.offset+free*MIN_WALL)
                starting = (attached.offset,attached.offset-free*MIN_WALL)
                ends = [[covered(axis_line(1-axis,at,*side),tree,TOLERANCE) for side in (ending,starting)]
                        for at in (attached.lo,attached.hi)]
                if (ends[0][0] and ends[1][1]) or (ends[0][1] and ends[1][0]):
                    excluded.update((id(outer_entity),id(inner_entity)))
                    break
    return excluded


def alcove_dividers(result, entities):
    """Find a drawn divider at the mouth of a shallow, unmarked three-wall alcove."""
    rooms = [Polygon(row['poly']) for row in result['unnamed'] if len(row['poly'])>=3]
    rooms = [shape for shape in rooms if shape.is_valid and shape.equals(shape.envelope)]
    if not rooms:
        return
    candidates = [Polygon(row['poly']) for row in result['unnamed']+result['rooms'] if len(row['poly'])>=3]
    candidates = [shape for shape in candidates if shape.is_valid]
    room_tree = STRtree(candidates)
    lines = [Run(*parts) for parts in source_runs(entities)]
    line_tree = STRtree([line.line() for line in lines])
    breaks = STRtree([LineString([item['a'],item['b']]) for item in result['openings']]
                     + [LineString(points) for points in result['inferred_windows']])
    notes = STRtree([Point(e.mid or e.pts[0]) for e in entities if e.text and e.pts])
    for strip in rooms:
        x0,y0,x1,y1 = strip.bounds
        sizes = (x1-x0,y1-y0)
        axis = int(sizes[1]>sizes[0])
        if sizes[1-axis]>min(2*MAX_WALL,sizes[axis]/2) or len(notes.query(strip,predicate='covers')):
            continue
        if len(breaks.query(strip.buffer(TOLERANCE),predicate='intersects')):
            continue
        room_mouths = []
        for i in room_tree.query(strip,predicate='touches'):
            host = candidates[i]
            if host.area<3*strip.area:
                continue
            seam = host.boundary.intersection(strip.boundary)
            if not isinstance(seam,LineString) or seam.length<sizes[axis]-TOLERANCE:
                continue
            mouth = as_run((seam.coords[0],seam.coords[-1]))
            if not mouth or mouth.axis!=axis or abs(mouth.length-seam.length)>TOLERANCE:
                continue
            # Require the same source stroke at the mouth and no wall face
            # parallel to it. Do not discard a door gap, a beam, or a paired wall.
            near = line_tree.query(mouth.line().buffer(TOLERANCE))
            drawn = [lines[j] for j in near if lines[j].axis==axis and abs(lines[j].offset-mouth.offset)<=TOLERANCE
                     and min(lines[j].hi,mouth.hi)-max(lines[j].lo,mouth.lo)>TOLERANCE]
            if (len(set(drawn))!=1 or abs(drawn[0].lo-mouth.lo)>TOLERANCE
                    or abs(drawn[0].hi-mouth.hi)>TOLERANCE):
                continue
            if any(overlap>=max(MIN_WALL,.25*mouth.length) for _,overlap in parallel_runs(mouth,lines,line_tree)):
                continue
            sides = rectangle_edges(strip,axis)+rectangle_edges(strip,1-axis)
            back = [side for side in sides if not (side.axis==axis and abs(side.offset-mouth.offset)<=TOLERANCE)]
            center = strip.centroid.coords[0]
            if all(any((face.offset-side.offset)*(side.offset-center[1-side.axis])>0
                       and overlap>=.75*side.length for face,overlap in parallel_runs(side,lines,line_tree))
                   for side in back):
                room_mouths.append(mouth)
        if len(room_mouths)==1:
            yield room_mouths[0].line()


def stepped_wall_faces(walls, entities, openings):
    """Recover a stepped wall face between a short return and a paired perpendicular wall."""
    accepted = list(dict.fromkeys(r for segment in walls if (r := as_run(segment))))
    wall_tree = STRtree([r.line() for r in accepted])
    raw = list(dict.fromkeys(Run(*parts) for parts in source_runs(entities)))
    source_tree = STRtree([run.line() for run in raw])
    stops = STRtree([LineString([opening['a'],opening['b']]) for opening in openings])

    def short_return(face, start, run_direction, depth_direction):
        end = Point(face.line().coords[0 if start==face.lo else 1])
        near = source_tree.query(end.buffer(TOLERANCE),predicate='intersects')
        for i in near:
            turn = raw[i]
            if turn.axis==face.axis or abs(turn.offset-start)>TOLERANCE or turn.length>MAX_WALL:
                continue
            near_end,far_end = sorted((turn.lo,turn.hi), key=lambda offset:abs(offset-face.offset))
            if abs(near_end-face.offset)>TOLERANCE or depth_direction*(far_end-face.offset)>=0:
                continue
            # The stub turns back into an already supported face. Mere
            # proximity to a transverse wall is insufficient.
            if covered(axis_line(face.axis,far_end,start,start-run_direction*MIN_WALL),wall_tree,TOLERANCE):
                return True
        return False

    for face in raw:
        if not MIN_WALL<=face.length<=2*MAX_WALL or covered(face.line(),wall_tree,TOLERANCE):
            continue
        candidates = []
        for back,overlap in parallel_runs(face,accepted,wall_tree):
            depth = abs(back.offset-face.offset)
            if overlap<max(100,.65*depth):
                continue
            depth_direction = 1 if back.offset>face.offset else -1
            for start,end,back_far,joint in ((face.lo,face.hi,back.lo,back.hi),(face.hi,face.lo,back.hi,back.lo)):
                run_direction = 1 if end>start else -1
                if (run_direction*(start-back_far)<MIN_WALL
                        or not MIN_WALL<=run_direction*(end-joint)<=MAX_WALL):
                    continue
                continuation = back.offset+depth_direction*rules.PAIR_MIN_RUN
                legs = (axis_line(1-face.axis,end,face.offset,continuation),
                        axis_line(1-face.axis,joint,back.offset,continuation))
                if not all(covered(leg,wall_tree,TOLERANCE) for leg in legs):
                    continue
                if not short_return(face,start,run_direction,depth_direction):
                    continue
                opposite = axis_line(face.axis,back.offset,start,end)
                patch = box(*LineString([*face.line().coords,*opposite.coords]).bounds).buffer(-TOLERANCE)
                if (len(stops.query(patch,predicate='intersects')) or
                        any(raw[i].line().intersection(patch).length>TOLERANCE
                            for i in source_tree.query(patch,predicate='intersects'))):
                    continue
                candidates.append(tuple(axis_line(face.axis,back.offset,joint,end).coords))
        if len(set(candidates))==1:
            yield tuple(face.line().coords), candidates[0]
