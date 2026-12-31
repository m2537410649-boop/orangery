"""Floor that lies inside the flat but belongs to no room: a wall was not recognised and the room did not close.

A quotation that silently misses a bedroom is worse than one that asks. Gaps of up to 1.4 m in the outline are bridged,
wider ones where the drawing itself has a line from wall to wall (a glass front that was not read as a window). What is
then enclosed, large enough to stand in and not covered by a room, is reported with its outline and a name.
"""
from __future__ import annotations

from typing import Any

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from room_derivation import _to_poly

BRIDGE_MM = 700.0
SLIVER_MM = 250.0
MIN_AREA_MM2 = 1.2e6
MIN_CONTACT = 0.7                      # share of its outline that runs along walls, windows or rooms
SAME_AREA = 0.15
CLOSER_MIN_MM = 600.0                  # shorter drawn lines close nothing that the bridge would not
AT_WALL_MM = 150.0                     # a line ends at a wall when it stops this close to it
CORNER_MM = 60.0
MAX_LINES = 6000


def _parts(geom: Any) -> list[Polygon]:
    return [g for g in getattr(geom, 'geoms', [geom]) if g.geom_type == 'Polygon' and not g.is_empty]


def _name(spot: Polygon, labels: Any) -> str:
    for row in labels or []:
        at = row.get('point') if isinstance(row, dict) else None
        if at and len(at) >= 2 and spot.contains(Point(at[0], at[1])):
            return str(row.get('text') or '')[:20]
    return ''


def _closers(lines: Any, solid: Any) -> list[LineString]:
    """Drawn lines that run from wall to wall, alone or as two that meet at a corner. Furniture ends in the room."""
    found: list[LineString] = []
    loose: list[tuple[Point, Point, LineString]] = []                  # (end at the wall, free end, line)
    for row in (lines or [])[:MAX_LINES]:
        if not isinstance(row, (list, tuple)) or len(row) != 4 or not all(isinstance(v, (int, float)) for v in row):
            continue
        a, b = Point(row[:2]), Point(row[2:])
        line = LineString([a, b])
        if line.length < CLOSER_MIN_MM or line.intersection(solid).length > 0.5 * line.length:
            continue
        held = [p.distance(solid) <= AT_WALL_MM for p in (a, b)]
        if all(held):
            found.append(line)
        elif any(held):
            loose.append((a, b, line) if held[0] else (b, a, line))
    for i, (_, end, line) in enumerate(loose):
        for _, other, second in loose[i + 1:]:
            if end.distance(other) <= CORNER_MM:
                found += [line, second]
    return found


def find_uncounted(payload: dict[str, Any], rooms: list[Polygon], walls: list[Polygon], notes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """-> [{'points', 'at', 'area', 'name', 'noted', 'sure'}], largest first. `sure`: the designer wrote that very area there."""
    others = [p for item in [*(payload.get('openings') or []), *(payload.get('structures') or [])]
              if isinstance(item, dict) and item.get('kind') in ('window', 'column', 'flue', 'pipe', 'bay-window')
              and (p := _to_poly(item.get('points'), item.get('holes')))]
    solid = unary_union([*walls, *others])
    fronts = [g.buffer(15, cap_style=3) for g in _closers(payload.get('lines'), solid)] if not solid.is_empty else []
    known = unary_union([*(g.buffer(12, join_style=2) for g in (*rooms, *walls, *others)), *fronts])
    closed = known.buffer(BRIDGE_MM, join_style=2)
    whole = unary_union([Polygon(g.exterior) for g in _parts(closed)]).buffer(-BRIDGE_MM, join_style=2)
    left = whole.difference(known).buffer(-SLIVER_MM, join_style=2).buffer(SLIVER_MM, join_style=2)
    out = []
    for piece in _parts(left):
        shape = piece.simplify(8)
        if shape.area < MIN_AREA_MM2 or shape.boundary.intersection(known.buffer(60)).length < MIN_CONTACT * shape.length:
            continue
        note = next((n['area'] for n in notes if shape.contains(Point(n['point']))), None)
        at, area = shape.representative_point(), shape.area / 1e6
        out.append({'points': [[round(x, 1), round(y, 1)] for x, y in shape.exterior.coords[:-1]], 'at': [round(at.x, 1), round(at.y, 1)],
                    'area': round(area, 2), 'name': _name(shape, payload.get('labels')), 'noted': note,
                    'sure': note is not None and abs(area - note) <= SAME_AREA * note})
    return sorted(out, key=lambda r: -r['area'])
