"""Recover full glazing outlines from source rails and jambs."""
from collections import Counter, defaultdict
from itertools import combinations
import math

from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

import plan


def source_runs(entities, dashed=False):
    """Straight axis runs. dashed: also dashed lines, which may be glazing but are never a wall or a room edge."""
    for entity in entities:
        if entity.typ not in ('LINE','LWPOLYLINE','POLYLINE') or entity.arcs or (entity.dash_pattern and not dashed):
            continue
        for a,b in entity.segs:
            axis = plan._axis((a,b))
            if axis:
                along = 0 if axis=='h' else 1
                lo,hi = sorted((round(a[along]),round(b[along])))
                if hi>lo:
                    yield along,round((a[1-along]+b[1-along])/2),lo,hi


def sector(x, y, r0, r1, start, sweep, sag=2):
    """The ring between radii r0 < r1 over an arc, its chords within `sag` mm of the true curve."""
    n = max(2, math.ceil(sweep/(2*math.acos(max(-1, 1-sag/r1)))))
    angles = [start+sweep*i/n for i in range(n+1)]
    return Polygon([(x+r1*math.cos(a), y+r1*math.sin(a)) for a in angles]
                   + [(x+r0*math.cos(a), y+r0*math.sin(a)) for a in reversed(angles)])


def concentric_arcs(entities):
    """ARC entities sharing a centre (2 mm) and a span (about 1 degree): [[x, y, start, sweep, [(r, dashed)]]]."""
    groups = []
    for e in entities:
        if e.typ!='ARC':
            continue
        for x,y,r,a0,a1 in e.arcs:
            sweep = (a1-a0) % math.tau or math.tau
            for g in groups:
                if (abs(g[0]-x)<=2 and abs(g[1]-y)<=2 and abs((g[2]-a0+math.pi) % math.tau-math.pi)<=.02
                        and abs(g[3]-sweep)<=.02):
                    g[4].append((r, bool(e.dash_pattern)))
                    break
            else:
                groups.append([x, y, a0, sweep, [(r, bool(e.dash_pattern))]])
    return groups


def curved_frames(entities):
    """Curved glazing and curved walls drawn as concentric arcs. A window is three or four arcs evenly 40..140 apart,
    no deeper than a wall (the straight rule of capped_frames); a wall is two solid arcs a wall's thickness apart.
    -> [(kind, x, y, r_in, r_out, start, sweep)], kind 'window' or 'wall'."""
    out = []
    for x,y,start,sweep,rows in concentric_arcs(entities):
        radii = sorted({round(r,1) for r,_ in rows})
        solid = {round(r,1) for r,dashed in rows if not dashed}
        used = set()
        for count in (4,3):
            for i in range(len(radii)-count+1):
                package = radii[i:i+count]
                if used & set(package):
                    continue
                gaps = [b-a for a,b in zip(package,package[1:])]
                if (min(gaps)>=40 and max(gaps)<=140 and abs(gaps[0]-gaps[-1])<=25 and max(gaps)<=2.5*min(gaps)
                        and package[-1]-package[0]<=plan.T1 and package[0] in solid and package[-1] in solid):
                    out.append(('window', x, y, package[0], package[-1], start, sweep))
                    used |= set(package)
        rest = sorted(solid-used)
        for a,b in zip(rest,rest[1:]):
            if plan.T0<=b-a<=plan.T1 and not any(a<r<b for r in radii):
                out.append(('wall', x, y, a, b, start, sweep))
    return out


def curve_ends(curves):
    """End points of every arc of the curved frames, rounded to the mm."""
    ends = set()
    for _,x,y,r0,r1,start,sweep in curves:
        for r in (r0,r1):
            for a in (start,start+sweep):
                ends.add((round(x+r*math.cos(a)),round(y+r*math.sin(a))))
    return ends


def axis_line(axis, offset, lo, hi):
    return LineString(((lo,offset),(hi,offset)) if axis==0 else ((offset,lo),(offset,hi)))


def covered(line, tree, tolerance=2):
    near = [tree.geometries[i] for i in tree.query(line.buffer(tolerance))]
    return line.difference(unary_union(near).buffer(tolerance)).length<=2*tolerance


def capped_frames(runs, walls, curve_ends=()):
    """Recover coextensive rails with independent evidence at both jambs. A frame may also run on into a curved frame
    (curve_ends), or stop against a wall face that crosses its whole end. Rails of one frame may end up to 25 mm
    apart (an outer frame line drawn on past the glass)."""
    groups = []
    caps = defaultdict(list)
    for along,offset,lo,hi in runs:
        caps[along,offset].append((lo,hi))
        if hi-lo>=500:
            for g in groups:
                if g[0]==along and abs(g[1]-lo)<=25 and abs(g[2]-hi)<=25:
                    g[3].setdefault(offset,(lo,hi))
                    break
            else:
                groups.append([along,lo,hi,{offset:(lo,hi)}])
    wall_tree = STRtree([LineString(wall) for wall in walls])
    for axis,lo,hi,rails in groups:
        values = sorted(rails)
        # Consecutive rails avoid joining separate packages. A single
        # central rail needs both outside faces to continue past both jambs.
        count = min(4,len(values))
        if count<3:
            continue
        for i in range(len(values)-count+1):
            package = values[i:i+count]
            c0,c3 = package[0],package[-1]
            gaps = [b-a for a,b in zip(package,package[1:])]
            depth = c3-c0
            three = len(package)==3
            if not (min(gaps)>=40 and max(gaps)<=140 and abs(gaps[0]-gaps[-1])<=25
                    and max(gaps)<=2.5*min(gaps) and depth<=plan.T1 and hi-lo>=2*depth):
                continue
            if three and abs(gaps[0]-gaps[1])>2:
                continue

            def closed(end, direction):
                ends = [(end,c) if axis==0 else (c,end) for c in (c0,c3)]
                if all(any(abs(p[0]-q[0])<=2 and abs(p[1]-q[1])<=2 for q in curve_ends) for p in ends):
                    return True
                if not any(abs(a-c0)<=2 and abs(b-c3)<=2 for a,b in caps[1-axis,end]):
                    return (any(a<=c0+2 and b>=c3-2 for a,b in caps[1-axis,end])
                            and covered(axis_line(1-axis,end,c0,c3),wall_tree))
                if covered(axis_line(1-axis,end,c0,c3),wall_tree) and not three:
                    return True
                # A short jamb can be pruned by the wall search. In that
                # case both outside wall faces must continue from the jamb,
                # and at least one must be part of the recognized wall.
                start,stop = sorted((end,end+direction*min(depth,100)))
                adjacent = [axis_line(axis,c,start,stop) for c in (c0,c3)]
                return (all(any(a<=start+2 and b>=stop-2 for a,b in caps[axis,c]) for c in (c0,c3))
                        and (all(covered(line,wall_tree) for line in adjacent) if three else
                             any(covered(line,wall_tree) for line in adjacent)))
            low = next((e for e in sorted({rails[c][0] for c in package}) if closed(e,-1)), None)
            high = next((e for e in sorted({rails[c][1] for c in package}, reverse=True) if closed(e,1)), None)
            if low is not None and high is not None:
                yield (low,c0,high,c3) if axis==0 else (c0,low,c3,high)


def glazed_voids(windows, runs):
    """A closed lightwell between two independent windows is free space."""
    rects = [p for f in windows if f.get('solid')
             if (p:=Polygon(f['points'])).equals(p.envelope)]
    lines = [STRtree([axis_line(axis,c,lo,hi) for k,c,lo,hi in runs if k==axis]) for axis in (0,1)]
    for first,second in combinations(rects,2):
        b1,b2 = first.bounds,second.bounds
        axis = int(b1[3]-b1[1]>b1[2]-b1[0])
        side = 1-axis
        if b2[axis+2]-b2[axis]<=b2[side+2]-b2[side]:
            continue
        left,right = sorted((b1,b2),key=lambda b:b[side])
        near,far = left[side+2],right[side]
        gap = far-near
        overlap = min(b1[axis+2],b2[axis+2])-max(b1[axis],b2[axis])
        if not plan.T0<=gap<=plan.T1 or overlap<max(gap, .8*min(b1[axis+2]-b1[axis],b2[axis+2]-b2[axis])):
            continue
        lo,hi = min(b1[axis],b2[axis]),max(b1[axis+2],b2[axis+2])
        cross = [c for k,c,a,b in runs if k==side and a<=near+2 and b>=far-2]
        starts = [c for c in cross if c<lo-2]
        stops = [c for c in cross if hi+2<c]
        if not starts or not stops:
            continue
        a,b = max(starts),min(stops)
        if all(covered(axis_line(axis,c,a,b),lines[axis]) for c in (near,far)):
            yield box(a,near,b,far) if axis==0 else box(near,a,far,b)


def miter_corners(windows, runs):
    """Join separate perpendicular window outputs only where all four rails meet."""
    index = [STRtree([axis_line(axis,c,lo,hi) for k,c,lo,hi in runs if k==axis]) for axis in (0,1)]
    sides = []
    for points in windows:
        x0,y0,x1,y1=Polygon(points).bounds
        sides.append((x0,y0,x1,y1))
    candidates = []
    for i,j in combinations(range(len(sides)),2):
        h,v=sides[i],sides[j]
        if (h[2]-h[0]>=h[3]-h[1]) == (v[2]-v[0]>=v[3]-v[1]):
            continue
        if h[2]-h[0]<h[3]-h[1]:
            i,j,h,v=j,i,v,h
        for hd in (0,1):
            for vd in (0,1):
                # The outer and inner rail intersections form the one shared bevel.
                outer=(v[2*hd],h[1+2*vd])
                inner=(v[2*(1-hd)],h[1+2*(1-vd)])
                if not (min(outer[0],inner[0])-2<=h[2*hd]<=max(outer[0],inner[0])+2
                        and min(outer[1],inner[1])-2<=v[1+2*vd]<=max(outer[1],inner[1])+2):
                    continue
                test = [axis_line(axis,p[1-axis],*sorted((p[axis],p[axis]+offset)))
                        for p in (outer,inner) for axis,offset in ((0,60 if hd==0 else -60),(1,60 if vd==0 else -60))]
                if all(covered(line,index[t%2]) for t,line in enumerate(test)):
                    candidates.append(((i,hd),(j,vd),outer,inner))
    uses = Counter(side for row in candidates for side in row[:2])
    for (i,hd),(j,vd),outer,inner in candidates:
        if uses[i,hd]!=1 or uses[j,vd]!=1:
            continue
        for target,axis,direction in ((i,0,hd),(j,1,vd)):
            bounds=sides[target]
            end = bounds[axis+2*direction]
            points=[(outer if abs(p[1-axis]-outer[1-axis])<2 else inner) if abs(p[axis]-end)<2 else p
                    for p in windows[target]]
            poly=Polygon(points)
            if poly.is_valid and poly.area>1:
                windows[target]=points
