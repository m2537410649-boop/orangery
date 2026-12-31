"""Split recognised wall bodies into the pieces a person means by 「这道墙」.

Recognition joins touching walls into one body: right for areas, useless for picking one wall to take down. A segment is
the straight piece between two junctions (corner, T, change of thickness), i.e. the wall between one pair of rooms. The
body itself is not changed; a demolition is still a cut in it. What lies between the segments are the joints: a joint
goes only when every segment meeting there goes, so taking down one partition leaves the wall it met flush.
"""
from __future__ import annotations

import math
from typing import Any

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from recognition import DrawingError

MIN_T, MAX_T = 40.0, 420.0            # wall thickness (mm)
MIN_LEN = 150.0
PARALLEL = 0.02                       # sine of the largest angle still counted as parallel
SIDE_REACH = 260.0                    # a room this close to the face is the room on that side (door reveals, plaster)
MAX_WALLS, MAX_POINTS = 600, 120_000


def _polygon(points: Any, holes: Any = None) -> Polygon | None:
    try:
        shape = Polygon(points, [h for h in holes or [] if len(h) >= 3])
    except (TypeError, ValueError):
        return None
    if not shape.is_valid:
        shape = shape.buffer(0)
    if shape.geom_type == 'MultiPolygon':
        shape = max(shape.geoms, key=lambda g: g.area)
    return shape if shape.geom_type == 'Polygon' and shape.area > 1 else None


def _edges(body: Polygon) -> list[tuple[tuple[float, float], tuple[float, float], float]]:
    out = []
    for ring in (body.exterior, *body.interiors):
        pts = list(ring.simplify(2.0).coords)
        out += [(a, b, math.dist(a, b)) for a, b in zip(pts, pts[1:]) if math.dist(a, b) >= 30]
    return out


def _strips(body: Polygon) -> list[dict[str, Any]]:
    """Rectangles between two facing parallel faces of the body."""
    edges, found = _edges(body), []
    grown = body.buffer(3)
    for i, (a, b, la) in enumerate(edges):
        ux, uy = (b[0] - a[0]) / la, (b[1] - a[1]) / la
        for c, d, lc in edges[i + 1:]:
            vx, vy = (d[0] - c[0]) / lc, (d[1] - c[1]) / lc
            if abs(ux * vy - uy * vx) > PARALLEL or ux * vx + uy * vy > 0:
                continue                                                     # faces of one wall run in opposite directions
            off = (c[0] - a[0]) * -uy + (c[1] - a[1]) * ux
            t = abs(off)
            if not MIN_T <= t <= MAX_T:
                continue
            s = sorted(((c[0] - a[0]) * ux + (c[1] - a[1]) * uy, (d[0] - a[0]) * ux + (d[1] - a[1]) * uy))
            lo, hi = max(0.0, s[0]), min(la, s[1])
            if hi - lo < max(MIN_LEN, 0.9 * t):
                continue
            at = lambda k, w: (a[0] + ux * k - uy * w, a[1] + uy * k + ux * w)
            strip = Polygon([at(lo, 0), at(hi, 0), at(hi, off), at(lo, off)])
            if grown.covers(strip):
                found.append({'shape': strip, 't': t, 'len': hi - lo, 'dir': (ux, uy)})
    # a stub can be read two ways and a thick pier contains thinner pairs: the longer, thinner reading wins
    kept: list[dict[str, Any]] = []
    for strip in sorted(found, key=lambda s: (-(s['len'] / s['t']), s['t'])):
        rest = strip['shape'].area - sum(strip['shape'].intersection(k['shape']).area for k in kept)
        if rest > 0.9 * strip['shape'].area:
            kept.append(strip)
    return kept


def _side_rooms(strip: dict[str, Any], rooms: list[tuple[str, Polygon]]) -> list[str | None]:
    """The room along each face (the one touching most of it), None where there is none: outside or a neighbour."""
    (ux, uy), ring = strip['dir'], list(strip['shape'].exterior.coords)
    cx, cy = strip['shape'].centroid.coords[0]
    out: list[str | None] = []
    for sign in (1, -1):
        nx, ny = -uy * sign, ux * sign
        half = strip['len'] * 0.42
        off = strip['t'] / 2 + SIDE_REACH / 2
        probe = LineString([(cx - ux * half + nx * off, cy - uy * half + ny * off), (cx + ux * half + nx * off, cy + uy * half + ny * off)]).buffer(SIDE_REACH / 2 - 4, cap_style=2)
        best = max(((poly.intersection(probe).area, rid) for rid, poly in rooms if poly.intersects(probe)), default=(0.0, None))
        out.append(best[1] if best[0] > 0.25 * probe.area * 0.5 else None)
    return out


def _along(line: LineString, shape: Polygon) -> list[tuple[float, float]]:
    """Stretches of `line` inside `shape`, as distances from its start."""
    cut = line.intersection(shape)
    pieces = [g for g in getattr(cut, 'geoms', [cut]) if g.geom_type == 'LineString']
    return [tuple(sorted((line.project(Point(g.coords[0])), line.project(Point(g.coords[-1]))))) for g in pieces]


def _split_at_rooms(strip: dict[str, Any], rooms: list[tuple[str, Polygon]]) -> list[dict[str, Any]]:
    """Cut a strip where the room beside it changes: two rooms with only a door between them can share one straight wall,
    and taking down the wall of one must not open the other."""
    (ux, uy), length, t = strip['dir'], strip['len'], strip['t']
    cx, cy = strip['shape'].centroid.coords[0]
    x0, y0 = cx - ux * length / 2, cy - uy * length / 2
    cuts: set[float] = set()
    for sign in (1, -1):
        off = sign * (t / 2 + 60)
        line = LineString([(x0 - uy * off, y0 + ux * off), (x0 + ux * length - uy * off, y0 + uy * length + ux * off)])
        spans = sorted((lo, hi, rid) for rid, poly in rooms if poly.intersects(line) for lo, hi in _along(line, poly) if hi - lo >= MIN_LEN)
        cuts |= {round((a[1] + b[0]) / 2, 1) for a, b in zip(spans, spans[1:]) if a[2] != b[2]}
    marks = [0.0]
    for c in sorted(cuts):
        if c - marks[-1] >= MIN_LEN and length - c >= MIN_LEN:
            marks.append(c)
    if len(marks) == 1:
        return [strip]
    out = []
    for lo, hi in zip(marks, [*marks[1:], length]):
        at = lambda k, w: (x0 + ux * k - uy * w, y0 + uy * k + ux * w)
        out.append({**strip, 'len': hi - lo, 'shape': Polygon([at(lo, -t / 2), at(hi, -t / 2), at(hi, t / 2), at(lo, t / 2)])})
    return out


def segment_walls(data: Any) -> dict[str, Any]:
    """{'walls': [{id, points, holes}], 'rooms': [{id, points, holes}]} -> {'walls': {id: {'segments', 'joints'}}}"""
    walls = data.get('walls') if isinstance(data, dict) else None
    if not isinstance(walls, list) or len(walls) > MAX_WALLS or sum(len(w.get('points') or []) for w in walls if isinstance(w, dict)) > MAX_POINTS:
        raise DrawingError('墙体数据无效。')
    rooms = [(str(r.get('id')), p) for r in data.get('rooms') or [] if isinstance(r, dict) and (p := _polygon(r.get('points'), r.get('holes')))]
    ring = lambda shape: [[round(x, 1), round(y, 1)] for x, y in list(shape.exterior.coords)[:-1]]
    out = {}
    for wall in walls:
        body = _polygon(wall.get('points'), wall.get('holes')) if isinstance(wall, dict) else None
        if body is None:
            continue
        strips = sorted((part for whole in _strips(body) for part in _split_at_rooms(whole, rooms)), key=lambda s: (round(s['shape'].centroid.y / 200), s['shape'].centroid.x))
        segments = [{'points': ring(s['shape']), 'length': round(s['len']), 'thickness': round(s['t']), 'sides': _side_rooms(s, rooms)} for s in strips]
        rest = body.difference(unary_union([s['shape'].buffer(1.5, join_style=2) for s in strips])) if strips else body
        joints = []
        for piece in getattr(rest, 'geoms', [rest]):
            if piece.geom_type != 'Polygon' or piece.area < 200:
                continue
            meets = [k for k, s in enumerate(strips) if piece.distance(s['shape']) < 4]
            joints.append({'points': ring(piece.buffer(3, join_style=2)), 'segments': meets})
        out[str(wall.get('id'))] = {'segments': segments, 'joints': joints}
    return {'walls': out}
