"""Resolve paired beam ends against the edges drawn on the floor plan."""
from typing import NamedTuple

from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

TOL = 2.0  # Wall lines from plan.read may be rounded to the nearest millimetre.


class BeamFootprint(NamedTuple):
    shape: Polygon
    caps: tuple[LineString, LineString]
    note: str
    edges: tuple


def edge_index(segments):
    return STRtree([LineString((a, b)) for a, b in segments if a != b])


def supported_cap(a, p, tangent, edges):
    """An offset end may be a real diagonal, or may follow a wall step."""
    ux, uy = tangent

    def local(point):
        x, y = point[0] - a[0], point[1] - a[1]
        return x*ux + y*uy, y*ux - x*uy

    shift, width = local(p)
    if abs(shift) <= TOL:
        return (a, p), ''
    lo, hi = sorted((0, shift))
    x0, x1 = sorted((a[0], p[0]))
    y0, y1 = sorted((a[1], p[1]))
    nearby = [edges.geometries[i] for i in edges.query(box(x0-TOL, y0-TOL, x1+TOL, y1+TOL))]
    if not nearby:
        return None
    # Check a drawn connector, including a genuine diagonal if both ends match.
    supported = unary_union(nearby).buffer(TOL)
    def follows(points):
        return LineString(points).difference(supported).length <= TOL

    if follows((a, p)):
        return (a, p), '原图端线'
    ledges = []
    for edge in nearby:
        (t0, h0), (t1, h1) = map(local, edge.coords)
        h = (h0 + h1)/2
        if abs(h0-h1) <= TOL and TOL < h < width-TOL and min(t0,t1) < hi and max(t0,t1) > lo:
            ledges.append(h)
    matches = []
    for h in sorted(ledges):
        if matches and h - matches[-1][0] <= TOL:
            continue
        # Use the observed ledge elevation; keep the beam-side coordinates.
        corners = ((a[0]-uy*h, a[1]+ux*h),
                   (a[0]+ux*shift-uy*h, a[1]+uy*shift+ux*h))
        path = (a, *corners, p)
        if follows(path):
            matches.append((h, path))
    if len(matches) == 1:
        return matches[0][1], '原图墙线台阶'
    return None


def beam_footprint(a, b, p, q, tangent, edges):
    ux, uy = tangent
    def u(point):
        return (point[0]-a[0])*ux + (point[1]-a[1])*uy

    def at(first, last, t):
        ratio = (t-u(first))/(u(last)-u(first))
        return tuple(x+(y-x)*ratio for x,y in zip(first,last))

    def build_cap(first, second, t):
        supported = supported_cap(first, second, tangent, edges)
        if supported:
            return supported
        # Without a connector there is evidence for area only along the shared
        # span of the two beam edges. Keep the unpaired tails in the source DXF.
        return (at(a,b,t), at(p,q,t)), '两条梁线的共同范围'

    start, left_note = build_cap(a, p, max(u(a), u(p)))
    end, right_note = build_cap(b, q, min(u(b), u(q)))
    shape = Polygon((start[0], *end, *reversed(start[1:])))
    if shape.is_valid and shape.area > 0:
        notes = '与'.join(dict.fromkeys(note for note in (left_note,right_note) if note))
        return BeamFootprint(shape, (LineString(start), LineString(end)),
                             f'；端部按{notes}收口' if notes else '', ((a,b),(p,q)))
