"""Beam footprints and the strength of their source geometry."""
from collections import defaultdict
import math
from typing import NamedTuple

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import unary_union

from beam_caps import beam_footprint, edge_index
import layers
import rules


class BeamCandidate(NamedTuple):
    shape: Polygon
    evidence: str
    inferred: bool = False
    dashed: bool = False
    traced_edges: tuple = ()

    @property
    def points(self):
        return list(self.shape.exterior.coords)[:-1]


class BeamAnalysis(NamedTuple):
    observed: tuple[BeamCandidate, ...]
    for_drawing: tuple[BeamCandidate, ...]


def pair_beams(segments, walls=()):
    """Pair two edges with matching extents within one layer."""
    candidates = defaultdict(list)
    for a, b in segments:
        length = math.dist(a, b)
        if length < 500:
            continue
        a, b = sorted((a, b))
        ux, uy = (b[0]-a[0])/length, (b[1]-a[1])/length
        angle = math.atan2(uy, ux)
        if abs(ux) < .01 and uy < 0:
            a, b = b, a
            angle += math.pi
        candidates[round(angle/.025)].append((a, b, length))
    ends = None
    for group in candidates.values():
        if len(group) < 2:
            continue
        base_a, base_b, length = group[0]
        ux, uy = (base_b[0]-base_a[0])/length, (base_b[1]-base_a[1])/length
        coords = sorted((-(a[0]-base_a[0])*uy+(a[1]-base_a[1])*ux, a, b, L) for a,b,L in group)
        pairs = defaultdict(list)
        for i, (c, a, b, length) in enumerate(coords):
            for j in range(i+1, len(coords)):
                d, p, q, other = coords[j]
                if d-c > 900:
                    break
                if not 90 <= d-c <= 850 or min(length, other) < 1.4*(d-c):
                    continue
                # The two edges of a beam over a doorway can stop at different jambs: half its width of slack.
                if max(abs((p[0]-a[0])*ux+(p[1]-a[1])*uy), abs((q[0]-b[0])*ux+(q[1]-b[1])*uy)) > max(75,.5*(d-c)):
                    continue
                if abs((b[0]-a[0])*(q[1]-p[1])-(b[1]-a[1])*(q[0]-p[0])) > .02*length*other:
                    continue
                pairs[i].append(j)
                pairs[j].append(i)
        for i, js in pairs.items():
            if len(js) == 1 and i < js[0] and len(pairs[js[0]]) == 1:
                _, a, b, _ = coords[i]
                _, p, q, _ = coords[js[0]]
                if ends is None:
                    ends = edge_index([*walls, *segments])
                footprint = beam_footprint(a, b, p, q, (ux, uy), ends)
                if footprint:
                    yield footprint


def marked_boxes(entities):
    """Closed rectangles on a beam layer that carry a corner-to-corner line: equipment or a void, not a beam."""
    diagonals = [(a,b) for ent in entities if layers.BEAM.search(ent.layer) for a,b in ent.segs
                 if abs(a[0]-b[0])>=50 and abs(a[1]-b[1])>=50]
    found = []
    for ent in entities:
        if (layers.BEAM.search(ent.layer) and ent.typ in ('LWPOLYLINE','POLYLINE') and len(ent.pts)>=4
                and math.dist(ent.pts[0],ent.pts[-1])<.1):
            shape = Polygon(ent.pts)
            if not shape.is_valid or shape.area<=0:
                continue
            x0,y0,x1,y1 = shape.bounds
            corners = [(x0,y0),(x1,y1),(x0,y1),(x1,y0)]
            if any(all(min(math.dist(p,c) for c in corners)<=5 for p in line) and math.dist(*line)>=.9*math.hypot(x1-x0,y1-y0)
                   for line in diagonals):
                found.append(shape)
    return found


def wall_backed_beams(segments, walls, taken):
    """A beam over a wall: one edge is drawn on the beam layer, the other lies under the wall face line. Pair a lone
    beam edge with the wall lines (and other beam edges) that run along it a wall's thickness away (2026-11-15)."""
    low,high = 90,rules.WALL_T[1]
    for a,b in segments:
        length = math.dist(a,b)
        if length<500 or any(shape.boundary.distance(Point((a[0]+b[0])/2,(a[1]+b[1])/2))<5 for shape in taken):
            continue
        ux,uy = (b[0]-a[0])/length,(b[1]-a[1])/length
        cover = []
        for p,q in [*walls,*segments]:
            other = math.dist(p,q)
            if other<50 or abs((q[0]-p[0])*uy-(q[1]-p[1])*ux)>.02*other:
                continue
            offset = -(p[0]-a[0])*uy+(p[1]-a[1])*ux
            if not low<=abs(offset)<=high:
                continue
            lo,hi = sorted(((p[0]-a[0])*ux+(p[1]-a[1])*uy,(q[0]-a[0])*ux+(q[1]-a[1])*uy))
            lo,hi = max(0,lo),min(length,hi)
            if hi>lo:
                cover.append((offset,lo,hi))
        # Group nearby parallel offsets (within 12 mm) so a slightly stepped wall/dashed face stays paired.
        cover.sort(key=lambda r: r[0])
        clusters = []
        for off,lo,hi in cover:
            if not clusters or abs(off - clusters[-1][0]) > 12:
                clusters.append([off, [(off, lo, hi)]])
            else:
                clusters[-1][1].append((off, lo, hi))
        supported = []
        for _, entries in clusters:
            # Pick the offset that contributes the most run length inside the cluster
            by_off = defaultdict(float)
            spans = []
            for off,lo,hi in entries:
                by_off[round(off,1)] += hi-lo
                spans.append((lo,hi))
            rep_off = max(by_off, key=by_off.get)
            reach,total = 0,0
            min_lo,max_hi = length,0
            for lo,hi in sorted(spans):
                min_lo = min(min_lo, lo); max_hi = max(max_hi, hi)
                if hi>reach:
                    total += hi-max(lo,reach); reach = hi
            # Full support (>=90%), OR anchored at both ends across a doorway/opening (>=62%).
            if total>=.9*length or (total>=.62*length and min_lo<=35 and max_hi>=length-35):
                supported.append(rep_off)
        if not supported:
            continue
        supported.sort(key=abs)
        best = supported[0]
        # The offsets are quantized to 5 mm. Identical distances on both
        # sides give no evidence as to which face bounds the beam.
        if len(supported)>1 and abs(best)==abs(supported[1]):
            continue
        shift = (-uy*best,ux*best)
        shape = Polygon((a,b,(b[0]+shift[0],b[1]+shift[1]),(a[0]+shift[0],a[1]+shift[1])))
        if shape.is_valid and shape.area>0:
            yield shape


def reconnect_beams(paired, crossing):
    """Join matching straight runs across a beam drawn through the break."""
    def rectangle(p):
        return p.area >= .9999*box(*p.bounds).area
    runs = [(shape,False) for shape in paired]
    transverses = [p for p in [*paired,*crossing] if rectangle(p)]
    while True:
        merge = None
        for i,(a,_) in enumerate(runs):
            x = a.bounds
            if not rectangle(a):
                continue
            axis = int(x[3]-x[1]>x[2]-x[0])
            normal = 1-axis
            depth = x[normal+2]-x[normal]
            for j,(b,_) in enumerate(runs[i+1:],i+1):
                y = b.bounds
                if not rectangle(b) or max(abs(x[n]-y[n]) for n in (normal,normal+2))>2:
                    continue
                start,end = sorted((x,y),key=lambda bounds:bounds[axis])
                gap = end[axis]-start[axis+2]
                if not 2<gap<=depth:
                    continue
                bounds = list(x)
                bounds[axis],bounds[axis+2] = start[axis+2],end[axis]
                seam = box(*bounds)
                if any(t.bounds[normal+2]-t.bounds[normal]>t.bounds[axis+2]-t.bounds[axis]
                       and t.bounds[normal]<x[normal]-depth/2 and t.bounds[normal+2]>x[normal+2]+depth/2
                       and t.intersection(seam).area>=.6*seam.area for t in transverses):
                    merge = (i,j,box(*a.union(b).bounds))
                    break
            if merge:
                break
        if merge is None:
            return runs
        i,j,shape = merge
        runs[i] = shape,True
        del runs[j]


def without_duplicates(candidates):
    """Give drawing evidence priority while preserving the order of survivors."""
    accepted = []
    for i in sorted(range(len(candidates)), key=lambda i: candidates[i].inferred):
        shape = candidates[i].shape
        if any(shape.intersection(other).area >= .85*min(shape.area, other.area)
               for _,other in accepted):
            continue
        accepted.append((i,shape))
    return tuple(candidates[i] for i,_ in sorted(accepted))


def paired_candidates(layer, runs, end_notes, dashed):
    return [BeamCandidate(shape, f'同宽且对齐的梁线，于交梁处接合：{layer}' if joined
                          else f'梁图层的成对平行线：{layer}'+end_notes.get(shape,''),
                          inferred=dashed,dashed=dashed)
            for shape,joined in runs]


def end_backing(cap, index, tolerance):
    """Count transverse backing; the two parallel faces alone cannot support their own end."""
    a, b = cap.coords[0], cap.coords[-1]
    dx, dy = (b[i]-a[i] for i in (0,1))
    width = math.hypot(dx, dy)
    backing = []
    for i in index.query(cap.buffer(tolerance)):
        line = index.geometries[i]
        p, q = line.coords[0], line.coords[-1]
        if abs(dx*(q[0]-p[0])+dy*(q[1]-p[1])) >= .9*width*line.length:
            backing.append(line)
    return backing


def end_coverage(cap, index, tolerance):
    backing = end_backing(cap,index,tolerance)
    return cap.intersection(unary_union(backing).buffer(tolerance)).length/cap.length


def joins_beam(cap, shape, tolerance):
    a, b = cap.coords[0], cap.coords[-1]
    corners = list(shape.minimum_rotated_rectangle.exterior.coords)
    p, q = max(zip(corners,corners[1:]), key=lambda edge: math.dist(*edge))
    parallel = abs((b[0]-a[0])*(q[0]-p[0])+(b[1]-a[1])*(q[1]-p[1]))
    return (parallel >= .9*math.dist(a,b)*math.dist(p,q)
            and cap.intersection(shape.buffer(tolerance)).length >= .9*cap.length)


def supported_dashed_beams(groups, walls, solid_lines, existing=()):
    """Require independent evidence for the two ends of an unlabelled overhead beam."""
    if not groups or not walls:
        return []
    tolerance = 65  # mm: allow a beam end drawn just short of the wall face
    wall_edges = edge_index(walls)
    dash_edges = edge_index([edge for edges in groups.values() for edge in edges])
    drawn_faces = edge_index(solid_lines)
    found, pending = [], []
    for name, edges in groups.items():
        for footprint in pair_beams(edges, walls):
            shape, caps, note, edges_used = footprint
            backing = [end_backing(cap,wall_edges,tolerance) for cap in caps]
            coverage = [cap.intersection(unary_union(lines).buffer(tolerance)).length/cap.length
                        for cap,lines in zip(caps,backing)]
            if min(coverage) >= .5 and max(coverage) >= .75:
                trace = (tuple((edge,True) for edge in edges_used) +
                         tuple((tuple(line.coords),False) for lines in backing for line in lines))
                found.append(BeamCandidate(shape, f'平行虚线和两端墙面支持，推测为梁（图层 {name}）'+note,
                                           True, True, trace))
            else:
                pending.append((name, footprint, coverage))

        taken = [candidate.shape for candidate in [*existing,*found]]
        backed = []
        for shape in wall_backed_beams(edges, [*walls,*solid_lines], taken):
            a,b,c,d = list(shape.exterior.coords)[:4]
            opposite = LineString((c,d))
            nearby = [drawn_faces.geometries[i] for i in drawn_faces.query(opposite.buffer(6))]
            width = math.dist(a,d)
            # A cap brushing the opposite face is not longitudinal support.
            # Require a sustained solid run in addition to the combined face.
            if opposite.intersection(unary_union(nearby).buffer(6)).length < max(2*width,.25*opposite.length):
                continue
            coverage = [end_coverage(LineString(cap), wall_edges, tolerance) for cap in ((a,d),(b,c))]
            if min(coverage) >= .5 and max(coverage) >= .75:
                backed.append(shape)
        # Fragments of an independently supported longer beam often survive
        # in the drawing on the opposite face. Keep the continuous envelope.
        found.extend(BeamCandidate(shape, f'虚线与原图墙面成对，两端有结构支持（图层 {name}）', True, True)
                     for shape in sorted(backed,key=lambda p:-p.area))

    # A junction can support an end only after another beam has independent
    # support. The opposite end needs its own wall or a transverse drawn cap.
    while pending:
        supported = [candidate.shape for candidate in [*existing,*found]]
        remaining = []
        for name, footprint, coverage in pending:
            shape, caps, note, _ = footprint
            joined = [any(joins_beam(cap, other, tolerance) for other in supported) for cap in caps]
            if any(joined[i] and (joined[1-i] or coverage[1-i]>=.5 or
                                 end_coverage(caps[1-i],dash_edges,3)>=.9) for i in (0,1)):
                found.append(BeamCandidate(shape, f'平行虚线接合已识别的横梁，另一端有原图封口（图层 {name}）'+note, True, True))
            else:
                remaining.append((name, footprint, coverage))
        if len(remaining)==len(pending):
            break
        pending = remaining
    return found


def detect_beams(entities, walls=()):
    """Read beam drawing evidence and keep overhead dashed edges out of room partitioning."""
    closed, loose, dashed_edges = [], defaultdict(list), defaultdict(list)
    marked = marked_boxes(entities)
    for ent in entities:
        if ent.arcs or ent.circles or not ent.segs:
            continue
        dashed = bool(ent.dash_pattern)
        if not layers.BEAM.search(ent.layer):
            # A repeating dash/gap is a candidate. Dot and centre-line patterns lack this evidence.
            if len(ent.dash_pattern)==2 and ent.dash_pattern[0]>0:
                dashed_edges[ent.linetype].extend(ent.segs)
            continue
        if ent.typ in ('LWPOLYLINE', 'POLYLINE') and len(ent.pts) >= 4 and math.dist(ent.pts[0], ent.pts[-1]) < .1:
            shape = Polygon(ent.pts)
            if shape.is_valid and shape.area > 0 and not any(shape.equals_exact(box,1) for box in marked):
                box = shape.minimum_rotated_rectangle
                corners = list(box.exterior.coords)
                short, long = sorted([math.dist(corners[0], corners[1]), math.dist(corners[1], corners[2])])
                if 90 <= short <= 850 and long >= max(500, 1.4*short) and shape.area > .9*box.area:
                    closed.append(BeamCandidate(shape, f'梁图层的闭合轮廓：{ent.layer}',inferred=dashed,dashed=dashed,
                                                traced_edges=tuple((edge,dashed) for edge in ent.segs)))
        elif not any(all(box.buffer(5).covers(Point(p)) for p in ent.pts) for box in marked):
            loose[ent.layer,dashed].extend(ent.segs)
    observed = [candidate for candidate in closed if not candidate.dashed]
    drawing = closed.copy()
    layers_to_check = []
    for (layer,dashed), edges in loose.items():
        footprints = list(pair_beams(edges,walls))
        paired = [run.shape for run in footprints]
        end_notes = {run.shape:run.note for run in footprints if run.note}
        runs = paired_candidates(layer, reconnect_beams(paired, ()), end_notes, dashed)
        if not dashed:
            observed.extend(runs)
        layers_to_check.append((layer, dashed, edges, paired, end_notes, runs))
    known = [candidate.shape for candidate in observed]
    for layer, dashed, edges, paired, end_notes, runs in layers_to_check:
        backed = list(wall_backed_beams(edges, walls, [*paired,*known]))
        # A wall-backed transverse can explain a break in the visible beam,
        # but is never passed to the room splitter as an observed boundary.
        drawing.extend(paired_candidates(layer, reconnect_beams(paired,backed), end_notes, dashed) if backed else runs)
        drawing.extend(BeamCandidate(shape, f'梁图层的一条边线，另一边在墙面线下：{layer}',inferred=True,dashed=dashed)
                       for shape in backed)
    solid_lines = [s for ent in entities if not ent.dash_pattern and not ent.arcs
                   and ent.typ in ('LINE','LWPOLYLINE','POLYLINE') for s in ent.segs]
    drawing.extend(supported_dashed_beams(dashed_edges,walls,solid_lines,drawing))
    return BeamAnalysis(without_duplicates(observed), without_duplicates(drawing))
