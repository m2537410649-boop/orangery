"""Step 1 room edits: move a side of a room, divide a room with a line, join two rooms.

Pure geometry on outlines. Rooms that are open to each other share an edge (there is no wall between them), so moving
that edge moves both: the neighbour gives up what the room takes, and takes over what the room gives up.
"""
from __future__ import annotations

import math
from typing import Any

from shapely import make_valid
from shapely.geometry import LineString, Polygon
from shapely.ops import split, unary_union

from citrange_kernel import _clean_polys
from recognition import DrawingError

MIN_ROOM_MM2 = 0.35e6                 # the same lower limit as room_derivation
OPEN_EDGE_MM = 6.0                    # outlines this close share an edge, nothing stands between them
WALL_REACH_MM = 500.0
HEAL_MM = 3.0
MAX_ROOMS, MAX_POINTS = 400, 4000


def _outline(room: Any) -> Polygon:
    points, holes = room.get('points'), room.get('holes') or []
    for ring in (points, *holes):
        if (not isinstance(ring, list) or not 3 <= len(ring) <= MAX_POINTS
                or any(not isinstance(p, (list, tuple)) or len(p) != 2
                       or any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e12 for v in p) for p in ring)):
            raise DrawingError('空间边界的坐标无效。')
    shape = Polygon(points, holes)
    if not shape.is_valid:
        shape = _largest(make_valid(shape))
    if shape is None or shape.area < 1:
        raise DrawingError('空间边界无效，请先修正轮廓。')
    return shape


def _parts(geom: Any) -> list[Polygon]:
    return _clean_polys(geom, min_area=1.0)


def _largest(geom: Any) -> Polygon | None:
    return max(_parts(geom), key=lambda g: g.area, default=None)


def _join(a: Polygon, b: Polygon) -> Polygon | None:
    """One outline from two that touch (gaps up to 2 x HEAL_MM closed), None when they stay apart or enclose a hole."""
    merged = a.union(b)
    if merged.geom_type != 'Polygon':
        grown = [g.buffer(HEAL_MM, join_style=2) for g in (a, b)]
        merged = unary_union(grown).buffer(-HEAL_MM, join_style=2)
    if merged.geom_type != 'Polygon' or not merged.is_valid:
        return None
    real = [r for r in merged.interiors if Polygon(r).area > 2e4]
    return Polygon(merged.exterior, real) if len(real) <= len(a.interiors) + len(b.interiors) else None


def _pulled(room: Polygon, strip: Any, add: bool) -> Polygon:
    """A side pulled past a small corner: the strip it swept is added to the room or cut off it."""
    swept = _outline({'points': strip})
    if add:
        shape = _join(room, swept)
        if shape is None:
            raise DrawingError('这条边不能再往外移了。')
        return shape
    parts = sorted(_parts(room.difference(swept)), key=lambda g: -g.area)
    if not parts or parts[0].area < MIN_ROOM_MM2:
        raise DrawingError('这样房间就太小了，请少移一点。')
    if len(parts) > 1 and parts[1].area > MIN_ROOM_MM2:
        raise DrawingError('这样会把房间切成两块；要分开，请用「分成两间」。')
    return parts[0]


def _reshape(target: Any, shapes: dict[Any, Polygon], names: dict[Any, str], op: dict[str, Any]) -> dict[Any, Polygon]:
    old = shapes[target]
    new = _pulled(old, op['strip'], bool(op.get('add'))) if op.get('strip') else \
        _outline({'points': op.get('points'), 'holes': [[list(p) for p in r.coords[:-1]] for r in old.interiors]})
    changed = {target: new}
    for key, other in shapes.items():
        if key == target or other.intersection(new).area < 500:
            continue
        rest = _largest(other.difference(new))
        if rest is None or rest.area < MIN_ROOM_MM2:
            raise DrawingError(f'这样会把「{names[key]}」整间盖住；要并成一间，请用「合并空间」。')
        changed[key] = rest
    for freed in _parts(old.difference(new)):
        if freed.area < 1000:
            continue
        side = max((math.dist(a, b) for a, b in zip(freed.exterior.coords, freed.exterior.coords[1:])), default=1.0)
        shared = [(changed.get(k, s).boundary.intersection(freed.buffer(OPEN_EDGE_MM)).length, k) for k, s in shapes.items() if k != target]
        length, key = max(shared, key=lambda t: t[0], default=(0.0, None))
        if key is not None and length >= 0.6 * side and (joined := _join(changed.get(key, shapes[key]), freed)):
            changed[key] = joined
    return changed


def _split(shape: Polygon, line: Any) -> list[Polygon]:
    try:
        (ax, ay), (bx, by) = [(float(p[0]), float(p[1])) for p in line]
    except (TypeError, ValueError, IndexError):
        raise DrawingError('分间线无效。') from None
    length = math.hypot(bx - ax, by - ay)
    if length < 50:
        raise DrawingError('分间线太短，请从房间一边画到另一边。')
    reach = shape.length
    ux, uy = (bx - ax) / length * reach, (by - ay) / length * reach
    drawn = LineString([(ax, ay), (bx, by)])
    across = LineString([(ax - ux, ay - uy), (bx + ux, by + uy)]).intersection(shape)
    # a concave room is crossed several times: divide only where the line was drawn, past a free-standing pier if need be
    at = lambda x, y: (x - ax) * (bx - ax) / length + (y - ay) * (by - ay) / length
    drawn_on = [g for g in getattr(across, 'geoms', [across]) if g.geom_type == 'LineString' and g.intersection(drawn.buffer(1)).length >= 50]
    if not drawn_on:
        raise DrawingError('分间线没有穿过这间房，请画在房间里面。')
    ends = sorted((c for g in drawn_on for c in (g.coords[0], g.coords[-1])), key=lambda c: at(*c))
    (x0, y0), (x1, y1) = ends[0], ends[-1]
    ex, ey = (bx - ax) / length, (by - ay) / length
    # a line drawn along a door reveal leaves strips that hang on by a corner only: they go to the side they lie against
    pieces = sorted((g for p in split(shape, LineString([(x0 - ex, y0 - ey), (x1 + ex, y1 + ey)])).geoms
                     for g in _parts(p.buffer(-2, join_style=2).buffer(2, join_style=2))), key=lambda g: -g.area)
    parts, strips = pieces[:2], pieces[2:]
    if strips and strips[0].area > MIN_ROOM_MM2:
        raise DrawingError('这条线把房间切成了三块，请只从一边画到对面。')
    for strip in strips:
        k = max((0, 1), key=lambda i: parts[i].intersection(strip.buffer(HEAL_MM)).area)
        parts[k] = _join(parts[k], strip) or parts[k]
    if len(parts) != 2 or min(p.area for p in parts) < MIN_ROOM_MM2:
        raise DrawingError('分出来的空间太小，请换个位置再画。')
    return sorted(parts, key=lambda p: -p.area)


def _row(key: Any, shape: Polygon, as_drawn: bool = False) -> dict[str, Any]:
    if not as_drawn:                                                         # a corner the user has just added stays
        shape = shape.simplify(0.5)
    ring = lambda r: [[round(x, 1), round(y, 1)] for x, y in r.coords[:-1]]
    at = shape.representative_point()
    return {'id': key, 'points': ring(shape.exterior), 'holes': [ring(r) for r in shape.interiors],
            'anchor': [round(at.x, 1), round(at.y, 1)], 'area': round(shape.area / 1e6, 2)}


def edit_rooms(data: Any) -> dict[str, Any]:
    """{'rooms': [{id, name, points, holes}], 'op': {...}} -> {'rooms': [changed or new (id None)], 'removed': [ids]}

    op: {'type': 'reshape', 'id', 'points'} | {'type': 'reshape', 'id', 'strip': [4 corners], 'add': bool} |
         {'type': 'split', 'id', 'line': [a, b]} | {'type': 'merge', 'ids': [a, b]}
    """
    rooms, op = (data.get('rooms'), data.get('op')) if isinstance(data, dict) else (None, None)
    if not isinstance(rooms, list) or not 0 < len(rooms) <= MAX_ROOMS or not isinstance(op, dict) or any(not isinstance(r, dict) for r in rooms):
        raise DrawingError('空间数据无效。')
    shapes = {r.get('id'): _outline(r) for r in rooms}
    names = {r.get('id'): str(r.get('name') or '相邻空间') for r in rooms}
    ids = op.get('ids') if op.get('type') == 'merge' else [op.get('id')]
    if not isinstance(ids, list) or any(i not in shapes for i in ids):
        raise DrawingError('找不到要修改的空间。')
    if op['type'] == 'reshape':
        changed = _reshape(ids[0], shapes, names, op)
        return {'rooms': [_row(k, s, k == ids[0] and not op.get('strip')) for k, s in changed.items()], 'removed': []}
    if op['type'] == 'split':
        first, second = _split(shapes[ids[0]], op.get('line'))
        return {'rooms': [_row(ids[0], first), _row(None, second)], 'removed': []}
    if op['type'] == 'merge' and len(ids) == 2 and ids[0] != ids[1]:
        a, b = shapes[ids[0]], shapes[ids[1]]
        joined = _join(a, b)
        if joined is None:
            raise DrawingError('这两间中间还隔着墙，先在「墙体拆改」拆掉那道墙，再合并。' if a.distance(b) < WALL_REACH_MM
                               else '这两间不挨着，不能合并。')
        return {'rooms': [_row(ids[0], joined)], 'removed': [ids[1]]}
    raise DrawingError('空间数据无效。')
