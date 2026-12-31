"""Finished rooms from the training material, in the form the workbench hands a room over: what designers did, to learn from
(learn_taste.py) and to be examined on (bench/taste_exam.py)."""
from __future__ import annotations

import math

from shapely.geometry import Point, Polygon

from .taxonomy import FURN_TYPES, ROOM_CATEGORIES, angle_rad_to_back


def outline(walls: list) -> Polygon | None:
    """The room polygon from its wall lines; None when they do not close."""
    ring, end, left = [walls[0][0]], walls[0][1], walls[1:]
    while left:
        i = min(range(len(left)), key=lambda k: min(math.dist(end, left[k][0]), math.dist(end, left[k][1])))
        p, q = left.pop(i)
        if math.dist(end, q) < math.dist(end, p):
            p, q = q, p
        if math.dist(end, p) > 160:
            return None
        ring.append(p)
        end = q
    poly = Polygon(ring).buffer(0)
    return poly if poly.geom_type == 'Polygon' else None


def room(sample: dict, name: str) -> tuple[dict, list[dict], Polygon] | None:
    """A sample of the training material -> the zone the workbench hands over (mm), and what the designer placed."""
    k = sample['half_span'] * 1000
    walls, edges, windows, doors = [], [], [], []
    for row in sample['b_feats'].tolist():
        a, b = [row[0] * k, row[1] * k], [row[2] * k, row[3] * k]
        if row[9] > .5:
            nx, ny = row[6], row[7]
            if min(abs(nx), abs(ny)) > .05:
                return None
            back = ('W' if nx > 0 else 'E') if abs(nx) > abs(ny) else ('S' if ny > 0 else 'N')
            edges.append({'a': a, 'b': b, 'back': back, 'inward': [nx, ny]})
            walls.append((a, b))
        elif row[10] > .5 and math.dist(a, b) > 200:
            windows.append({'a': a, 'b': b})
        elif row[11] > .5:
            doors.append({'a': a, 'b': b, 'rooms': []})
    poly = outline(walls) if walls and doors else None
    category = ROOM_CATEGORIES[sample['room_cat']]
    if poly is None or poly.area < (1.5e6 if category == 'bathroom' else 4e6) or (category in ('bedroom', 'master-bed') and not windows):
        return None
    x0, y0, x1, y1 = poly.bounds
    placed = [{'type': FURN_TYPES[c], 'at': [r[0] * k, r[1] * k], 'back': angle_rad_to_back(math.atan2(r[4], r[5]))}
              for c, r in zip(sample['cls'].tolist(), sample['cont'].tolist())]
    zone = {'name': '主卧' if category == 'master-bed' else name, 'category': category, 'points': [list(p) for p in poly.exterior.coords[:-1]],
            'holes': [], 'edges': edges, 'openings': doors, 'windows': windows, 'area': poly.area / 1e6, 'center': [(x0 + x1) / 2, (y0 + y1) / 2],
            'bbox': {'minX': x0, 'minY': y0, 'maxX': x1, 'maxY': y1}}
    return zone, placed, poly


def leaf(door: dict, poly: Polygon) -> list | None:
    """The square a door leaf needs; the material does not say which side it hangs on, so always the same one."""
    (ax, ay), (bx, by) = door['a'], door['b']
    long = math.dist(door['a'], door['b'])
    if long < 300:
        return None
    ux, uy = (bx - ax) / long, (by - ay) / long
    nx, ny = -uy, ux
    if not poly.contains(Point((ax + bx) / 2 + nx * 200, (ay + by) / 2 + ny * 200)):
        nx, ny = -nx, -ny
    w = min(long, 900)
    return [[ax, ay], [ax + ux * w, ay + uy * w], [ax + ux * w + nx * w, ay + uy * w + ny * w], [ax + nx * w, ay + ny * w]]


def pick(items: list[dict], kind: str) -> dict | None:
    return next((i for i in items if i['type'] == kind or (kind == 'sofa' and i['type'].startswith('sofa'))), None)
