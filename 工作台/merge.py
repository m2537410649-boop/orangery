"""Join touching space contours without inventing floor area."""
import math

from shapely.geometry import Polygon

from recognition import DrawingError


def merge_spaces(data):
    if not isinstance(data, list) or len(data) != 2:
        raise DrawingError('请选择两个空间。')
    shapes = []
    for points in data:
        if (not isinstance(points, list) or not 3 <= len(points) <= 4000
                or any(not isinstance(p, list) or len(p) != 2 or
                       any(type(v) not in (int, float) or not math.isfinite(v) or abs(v)>1e12 for v in p)
                       for p in points)):
            raise DrawingError('空间边界的坐标无效。')
        p = Polygon(points)
        if not p.is_valid:
            p = p.buffer(0)
        if p.is_empty or p.area < 1:
            raise DrawingError('空间边界无效，请先修正轮廓。')
        shapes.append(p)
    merged = shapes[0].union(shapes[1])
    if merged.geom_type != 'Polygon':
        # Heal tiny <=3mm CAD floating gaps between adjacent rooms without inventing area
        healed = shapes[0].buffer(3.0, join_style=2).union(shapes[1].buffer(3.0, join_style=2)).buffer(-3.0, join_style=2)
        if healed.geom_type == 'Polygon' and healed.is_valid and not healed.interiors:
            merged = healed
    if merged.geom_type != 'Polygon' or merged.interiors or not merged.is_valid:
        raise DrawingError('无法合并：边界须相邻或重叠，且合并后不能留下孔洞。请先核对边界。')
    points = list(merged.simplify(0).exterior.coords)[:-1]
    if len(points) > 4000:
        raise DrawingError('合并后的顶点数超出上限。')
    p = merged.representative_point()
    return {'points': points, 'anchor': (p.x, p.y)}
