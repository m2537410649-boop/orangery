"""Where a room has no wall: a line that only divides an open floor. The same definition as LayoutEngine.sidePieces on the page.

Rooms with a wall between them stand at least its thickness apart, so a side is open wherever another room lies just
behind it. Furniture leans on, outlets go into and tiles cover the rest of the side only.
"""
from __future__ import annotations

import math
from typing import Any, Iterable

from shapely.geometry import LineString, Point, Polygon

from home_rules import RULES

SEAM: float = RULES['borders']['seam']          # rooms closer than this have no wall between them
WAY: float = RULES['borders']['way']            # open for at least this much: one floor, unless a door stands there
SHORT = 60.0


def sides(room: Polygon) -> Iterable[tuple[tuple[float, float], tuple[float, float]]]:
    ring = [tuple(p[:2]) for p in room.exterior.coords]
    return zip(ring, ring[1:])


def open_parts(room: Polygon, a: tuple[float, float], b: tuple[float, float], others: Any) -> list[tuple[float, float]]:
    """The stretches [(from, to)] of the side a-b, in mm from a, behind which `others` begin."""
    length = math.dist(a, b)
    if length < 1 or others is None or others.is_empty:
        return []
    ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    nx, ny = (uy, -ux) if not room.covers(Point(mid[0] + uy * 5, mid[1] - ux * 5)) else (-uy, ux)
    behind = LineString([(p[0] + nx * SEAM, p[1] + ny * SEAM) for p in (a, b)]).intersection(others)
    along = lambda p: (p[0] - a[0]) * ux + (p[1] - a[1]) * uy
    spans = [sorted((along(g.coords[0]), along(g.coords[-1]))) for g in getattr(behind, 'geoms', [behind]) if g.geom_type == 'LineString' and not g.is_empty]
    return [(lo, hi) for lo, hi in sorted(spans) if hi - lo >= SHORT]


def open_length(room: Polygon, other: Polygon) -> float:
    """How far two rooms meet without a wall, in mm."""
    if room.distance(other) > SEAM:
        return 0.0
    return sum(hi - lo for a, b in sides(room) for lo, hi in open_parts(room, a, b, other))


def opens_to(room: Polygon, other: Polygon, doors: Iterable[Any] = ()) -> bool:
    """One floor with the other room: `doors` are the middles of the doors, and a doorway is no open floor."""
    return open_length(room, other) >= WAY and not any(room.distance(Point(d)) < SEAM and other.distance(Point(d)) < SEAM for d in doors)
