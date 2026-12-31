"""Validate corrected geometry and write it to a separate DXF in the source units."""
from io import StringIO
import math

import ezdxf
from shapely.geometry import Polygon
from ezdxf.lldxf.const import BOUNDARY_PATH_EXTERNAL, BOUNDARY_PATH_DEFAULT

from recognition import DXF_UNITS, UNITS, DrawingError
from features import CLOSED, KINDS

POLYLINE = {'wall','wall-load','wall-partition','beam-edge'}
HATCH_KINDS = {'wall','wall-load','wall-partition','window','column','flue','beam','bay-window','ac-outdoor'}
COLORS = dict(room=4, wall=7, door=30, window=140, beam=6, balcony=3, opening=8, pipe=182, **{'beam-edge': 6, 'ac-outdoor': 44, 'bay-window': 142, 'column': 210, 'flue': 32, 'wall-load': 21, 'wall-partition': 92})


def export_dxf(data, unit='mm'):
    if not isinstance(data, list) or not 1 <= len(data) <= 25_000:
        raise DrawingError('没有可导出的几何，或项目数超出上限。')
    if not isinstance(unit, str) or unit not in UNITS:
        raise DrawingError('导出图面单位无效。')
    scale = UNITS[unit]
    doc = ezdxf.new('R2018', units=next(k for k, v in DXF_UNITS.items() if v == unit))
    msp = doc.modelspace()
    for kind in KINDS:
        doc.layers.new(f'CAD-{kind.upper()}', dxfattribs={'color': COLORS[kind]})
    doc.layers.new('CAD-WALL-PARTITION-INFERRED', dxfattribs={'color': COLORS['wall-partition']})
    total = 0
    for row in data:
        if not isinstance(row, dict) or row.get('kind') not in KINDS:
            raise DrawingError('识别项目的分类无效。')
        kind, points = row['kind'], row.get('points')
        solid = bool(row.get('solid', False))
        draw_hatch = solid and kind in HATCH_KINDS
        closed = kind in CLOSED or solid
        holes = row.get('holes', [])
        if (not isinstance(holes,list) or len(holes)>1000 or (holes and not closed)
                or any(not isinstance(ring,list) or not 3<=len(ring)<=4000 for ring in holes)):
            raise DrawingError('孔洞格式无效。')
        if (not isinstance(points, list) or not (3 <= len(points) <= 4000 if closed else 2 <= len(points) <= (4000 if kind in POLYLINE else 2))
                or any(not isinstance(p, list) or len(p) != 2 or
                       any(type(v) not in (int, float) or not math.isfinite(v) or abs(v) > 1e12 for v in p)
                       for ring in [points,*holes] for p in ring)):
            raise DrawingError('识别项目的坐标无效。')
        total += len(points) + sum(map(len,holes))
        if total > 120_000:
            raise DrawingError('顶点数超出导出上限。')
        name = row.get('name', '')
        name = name if isinstance(name, str) else ''
        def source_xy(p):
            return tuple(v/scale for v in p)
        attr = {'layer': f'CAD-{kind.upper()}'}
        if kind in ('beam','beam-edge') and row.get('dashed') is True:
            name_of_pattern = 'CAD-BEAM-DASH'
            if name_of_pattern not in doc.linetypes:
                doc.linetypes.new(name_of_pattern, dxfattribs={'pattern':[120/scale,80/scale,-40/scale]})
            attr['linetype'] = name_of_pattern
        if kind=='wall-partition' and row.get('wallBasis') not in ('marked','manual'):
            attr['layer'] = 'CAD-WALL-PARTITION-INFERRED'
        if closed:
            shape = Polygon(points,holes)
            if not shape.is_valid:
                shape = shape.buffer(0)
            if shape.is_empty or shape.area < 1:
                raise DrawingError(f'{name or kind} 的边界交叉或面积为零。')
            coords = [source_xy(p) for p in points]
            msp.add_lwpolyline(coords, close=True, dxfattribs=attr)
            if draw_hatch:
                hatch = msp.add_hatch(color=COLORS[kind], dxfattribs=attr)
                hatch.paths.add_polyline_path(coords, is_closed=True, flags=BOUNDARY_PATH_EXTERNAL)
                for ring in holes:
                    hole_coords = [source_xy(p) for p in ring]
                    msp.add_lwpolyline(hole_coords, close=True, dxfattribs=attr)
                    hatch.paths.add_polyline_path(hole_coords,is_closed=True,flags=BOUNDARY_PATH_DEFAULT)
            else:
                for ring in holes:
                    msp.add_lwpolyline([source_xy(p) for p in ring], close=True, dxfattribs=attr)
            at = shape.representative_point()
            position = (at.x, at.y)
        else:
            if any(math.dist(a,b)<.1 for a,b in zip(points,points[1:])):
                raise DrawingError(f'{name or kind} 的相邻顶点不可重合。')
            if len(points) == 2:
                msp.add_line(*(source_xy(p) for p in points), dxfattribs=attr)
            else:
                msp.add_lwpolyline([source_xy(p) for p in points], dxfattribs=attr)
            position = tuple((a+b)/2 for a,b in zip(points[0],points[1]))
        name = ''.join(c for c in name[:80] if c.isprintable() and not 0xD800 <= ord(c) <= 0xDFFF)
        if name:
            msp.add_text(name, dxfattribs={**attr, 'height': 115/scale, 'insert': source_xy(position)})
    output = StringIO()
    doc.write(output)
    return output.getvalue().encode('utf-8')
