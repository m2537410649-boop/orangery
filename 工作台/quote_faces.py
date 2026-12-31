"""The walls of a room as single faces: how long, what stands in them, and how much finish each one takes.

A face is one straight side of a room between two corners. That is what a person points at ("this wall in tiles, that one
painted"), and what a tiler measures: length by height, less the doorway and the window in it.
"""
from __future__ import annotations

import math
from typing import Any

from shapely.geometry import LineString, Point, Polygon

import borders

SMOOTH_MM = 12.0                       # corners closer to a straight line than this are not corners
MIN_FACE_MM = 60.0
GRID_MM = 20.0
WALL_FINISHES = ('tile', 'paint', 'panel', 'none')
FLOOR_FINISHES = ('tile', 'wood', 'none')
HEIGHTS = (0.3, 4.5)


def _corners(poly: Polygon) -> list[tuple[float, float]]:
    ring = [tuple(p[:2]) for p in poly.exterior.simplify(SMOOTH_MM).coords[:-1]]
    out = []
    for i, p in enumerate(ring):                                       # the ring may start in the middle of a wall
        a, b = ring[i - 1], ring[(i + 1) % len(ring)]
        if len(ring) > 4 and LineString([a, b]).distance(Point(p)) < SMOOTH_MM:
            continue
        out.append(p)
    return out if len(out) >= 3 else ring


def _nearest(faces: list[dict[str, Any]], spot: Any, width: float) -> dict[str, Any] | None:
    fits = [f for f in faces if f['length'] >= 0.6 * width] or faces
    return min(fits, key=lambda f: (round(f['line'].distance(spot) / 50), -f['length']), default=None)


def _wall_parts(room: Polygon, a: tuple[float, float], b: tuple[float, float], neighbours: Any) -> list[LineString]:
    """The stretches of one side that are wall; where the room is open to the next one there is nothing to cover."""
    side, cuts = LineString([a, b]), [0.0]
    for span in borders.open_parts(room, a, b, neighbours):
        cuts += span
    ends = [*cuts, side.length]
    return [LineString([side.interpolate(lo), side.interpolate(hi)]) for lo, hi in zip(ends[::2], ends[1::2]) if hi - lo >= MIN_FACE_MM]


def faces_of(room: dict[str, Any], neighbours: Any) -> list[dict[str, Any]]:
    """`neighbours`: the rooms this one is open to somewhere, as one shape."""
    corners, faces = _corners(room['poly']), []
    for i, a in enumerate(corners):
        for piece in _wall_parts(room['poly'], a, corners[(i + 1) % len(corners)], neighbours):
            (ax, ay), (bx, by) = piece.coords[0], piece.coords[-1]
            spot = '|'.join(str(round(v / GRID_MM)) for v in ((ax + bx) / 2, (ay + by) / 2, piece.length))
            faces.append({'id': f'{room["id"]}|{spot}', 'room': room['id'], 'line': piece, 'a': (ax, ay), 'b': (bx, by),
                          'length': piece.length / 1000, 'doors': [], 'windows': []})
    return faces


def hang_openings(faces: list[dict[str, Any]], doors: list[dict[str, Any]], windows: list[dict[str, Any]]) -> None:
    """Give every doorway and window to the face it stands in. An opening wider than its face continues round the corner
    of a bay and is cut off there."""
    for kind, rows in (('doors', doors), ('windows', windows)):
        for row in rows:
            face = _nearest(faces, row['at'], row['width'])
            if face is None:
                continue
            along = face['line'].project(row['at']) / 1000
            width = min(row['width'], face['length'])
            face[kind].append({'width': width, 'height': row.get('height'), 'sill': row.get('sill'),
                               'from': max(0.0, min(face['length'] - width, along - width / 2))})


def finish(faces: list[dict[str, Any]], usual: str, heights: dict[str, float], chosen: Any, door_height: float) -> None:
    """Material, height and net area of every face; `chosen` is what the user picked: {face id: {'mat', 'height', 'size'}}"""
    for f in faces:
        own = chosen.get(f['id']) if isinstance(chosen, dict) else None
        own = own if isinstance(own, dict) else {}
        f['mat'] = own['mat'] if own.get('mat') in WALL_FINISHES else usual
        high = own.get('height')
        ok = isinstance(high, (int, float)) and math.isfinite(high) and HEIGHTS[0] <= high <= HEIGHTS[1]
        f['height'] = float(high) if ok else heights[f['mat']]
        f['size'] = own.get('size') if isinstance(own.get('size'), str) else None
        f['picked'] = bool(own.get('mat'))
        gross = f['length'] * f['height']
        holes = sum(d['width'] * min(door_height, f['height']) for d in f['doors'])
        for w in f['windows']:
            low = min(w['sill'], f['height'])
            holes += w['width'] * max(0.0, min(w['sill'] + w['height'], f['height']) - low)
        f['net'] = max(0.0, gross - holes) if f['mat'] != 'none' else 0.0


def as_rows(faces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    short = lambda rows: [{k: round(v, 3) if isinstance(v, float) else v for k, v in r.items()} for r in rows]
    return [{'id': f['id'], 'room': f['room'], 'a': [round(v, 1) for v in f['a']], 'b': [round(v, 1) for v in f['b']], 'length': round(f['length'], 3),
             'mat': f['mat'], 'size': f['size'], 'height': round(f['height'], 3), 'net': round(f['net'], 3),
             'picked': f['picked'], 'doors': short(f['doors']), 'windows': short(f['windows'])} for f in faces]
