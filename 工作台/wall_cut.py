"""Clip proposed demolition masks to existing wall solids."""
import math

from shapely.geometry import Polygon
from shapely.ops import unary_union

from recognition import DrawingError

MAX_TARGETS = 300
MAX_RINGS = 100
MAX_VERTICES = 120_000


def preview_cuts(jobs):
    if not isinstance(jobs, list) or not 1 <= len(jobs) <= MAX_TARGETS:
        raise DrawingError('墙体拆改范围无效。')
    count = 0

    def polygon(ring, holes=()):
        nonlocal count
        for points in (ring, *holes):
            if not isinstance(points, list) or not 3 <= len(points) <= 4000 or any(
                not isinstance(p, list) or len(p) != 2 or any(
                    type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e12 for v in p
                ) for p in points
            ):
                raise DrawingError('墙体轮廓坐标无效。')
            count += len(points)
            if count > MAX_VERTICES:
                raise DrawingError('拆改轮廓超出顶点上限。')
        shape = Polygon(ring, holes)
        if not shape.is_valid:
            shape = shape.buffer(0)
        if shape.is_empty or shape.area < 1:
            raise DrawingError('墙体轮廓交叉或面积过小。')
        return shape

    def parts(shape):
        if shape.geom_type == 'Polygon' and not shape.is_empty:
            yield {'points': list(shape.exterior.coords)[:-1],
                   'holes': [list(r.coords)[:-1] for r in shape.interiors]}
        elif hasattr(shape, 'geoms'):
            for part in shape.geoms:
                yield from parts(part)

    result = []
    for job in jobs:
        if not isinstance(job, dict) or not isinstance(job.get('wall'), dict):
            raise DrawingError('请先选取原有墙体。')
        wall = job['wall']
        cuts = job.get('cuts')
        holes = wall.get('holes', [])
        if not isinstance(cuts, list) or not 1 <= len(cuts) <= MAX_RINGS or not isinstance(holes, list) or len(holes) > MAX_RINGS:
            raise DrawingError('拆改范围数量无效。')
        shape = polygon(wall.get('points'), holes)
        clip = unary_union([polygon(ring) for ring in cuts])
        removal = shape.intersection(clip)
        if removal.area < 1:
            raise DrawingError('框选未覆盖这道墙，请框住拟拆部分。')
        result.append({'removed': list(parts(removal)), 'remaining': list(parts(shape.difference(clip)))})
    return result
