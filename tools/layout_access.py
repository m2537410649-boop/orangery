"""Furniture clearance and usable-width checks for a plan in millimetres."""

from shapely.geometry import Point, Polygon, box
from shapely.ops import unary_union


def front_zone(item, depth, inset=40):
    """Return the clearance rectangle in front of an item's footprint."""
    x0, y0, x1, y1 = item['box']
    back = item['back']
    if back == 'N':
        return box(x0 + inset, y0 - depth, x1 - inset, y0)
    if back == 'S':
        return box(x0 + inset, y1, x1 - inset, y1 + depth)
    if back == 'W':
        return box(x1, y0 + inset, x1 + depth, y1 - inset)
    return box(x0 - depth, y0 + inset, x0, y1 - inset)


def _polygons(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type == 'Polygon':
        return [geometry]
    return [part for part in getattr(geometry, 'geoms', []) if part.geom_type == 'Polygon']


def room_access(room, items, width=600):
    """Check that room entrances and furniture fronts share usable free space."""
    bodies = [
        Polygon(item['poly']) if 'poly' in item else box(*item['box'])
        for item in items
        if not item.get('embedded')
    ]
    obstacles = unary_union(bodies)
    interior = room['shape'].buffer(-width / 2, join_style=2)
    free = interior.difference(obstacles.buffer(width / 2, join_style=2))
    components = _polygons(free)
    ports = room.get('ports', [])
    if not ports:
        return {'width_mm': width, 'unreachable': [], 'ports': 0, 'status': '入口需核对'}

    # Several probes can represent one door. Check the components reached by those probes.
    mapped = []
    for raw in ports:
        point = Point(raw)
        for index, component in enumerate(components):
            if component.buffer(2).covers(point):
                mapped.append(index)
                break
    component = max(set(mapped), key=mapped.count) if mapped else None
    unreachable = []
    if component is None:
        unreachable.append('门口到室内')
    if len(set(mapped)) > 1:
        unreachable.append('房间各入口之间')

    for index, item in enumerate(items, 1):
        if item.get('embedded') or item['type'] in ('counter', 'tv cabinet', 'coffee table', 'nightstand'):
            continue
        if 'back' not in item:
            continue
        x0, y0, x1, y1 = front_zone(item, 700).bounds
        north_south = item['back'] in 'NS'
        if north_south:
            points = [Point(x0 + (x1 - x0) * step / 10, (y0 + y1) / 2) for step in range(11)]
        else:
            points = [Point((x0 + x1) / 2, y0 + (y1 - y0) * step / 10) for step in range(11)]
        if item['type'] in ('sofa', 'chair / stool', 'dining set'):
            x0, y0, x1, y1 = item['box']
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            if north_south:
                points.extend([Point(x0 - 350, cy), Point(x1 + 350, cy)])
            else:
                points.extend([Point(cx, y0 - 350), Point(cx, y1 + 350)])
        if component is None or not any(components[component].buffer(2).covers(point) for point in points):
            unreachable.append(f"{item.get('label') or item['type']}#{index}")

    return {
        'width_mm': width,
        'unreachable': unreachable,
        'ports': len(ports),
        'components': len(components),
        'status': '有阻断' if unreachable else '通过',
    }
