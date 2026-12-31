"""Run the drafting tools on isolated copies of the workbench inputs."""
import base64
from io import BytesIO, StringIO
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

import ezdxf
from ezdxf.enums import TextEntityAlignment
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from export import export_dxf
from room_derivation import zone_names
from recognition import DrawingError
import cad
import furnlib
import gen_area
import layout_data
import marks
import model as cad_model
import modern_pieces
import plan as cad_plan
import sheet_finish
import sheet_view
import sheets
from plain_text import TYPE_NAMES, plain_report, plain_todo
from sheets import DRAFT_SHEET_PITCH, DRAFT_SHEET_TITLES


TOOLS = (Path(__file__).resolve().parents[1] / 'tools').resolve()
STRUCTURE = {
    'CAD-WALL': '0', 'CAD-WALL-LOAD': '0', 'CAD-WALL-PARTITION': '0',
    'CAD-WALL-PARTITION-INFERRED': '0', 'CAD-COLUMN': '0',
    'CAD-WINDOW': '玻璃', 'CAD-BEAM': '房梁', 'CAD-BEAM-EDGE': '房梁',
    'CAD-FLUE': 'yan dao', 'CAD-PIPE': 'yan dao',
}
LAYOUT_ROOMS = {'room', 'balcony'}
HVAC_OPTIONS = {'split', 'central', 'none', 'unknown'}
SIDES = {'N', 'E', 'S', 'W'}
MAX_DXF = 64 * 1024**2
_CATALOG_CACHE = None
_PIECE_SVG_CACHE = {}


def as_base64(content):
    return base64.b64encode(content).decode('ascii')


def decode_dxf(encoded):
    try:
        raw = base64.b64decode(encoded or '', validate=True)
    except (ValueError, TypeError):
        raise DrawingError('布置稿 DXF 无效。') from None
    if not 0 < len(raw) <= MAX_DXF:
        raise DrawingError('请提供 64 MB 以内的布置稿 DXF。')
    return raw


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding='utf-8')


def text_label(model, name, point):
    return model.add_text(name, dxfattribs={'layer': '文字标注层', 'height': 150}).set_placement(
        point, align=TextEntityAlignment.MIDDLE_CENTER)


def finite_point(point, message):
    if not isinstance(point, list) or len(point) != 2 or not all(
        type(value) in (int, float) and math.isfinite(value) and abs(value) <= 1e12 for value in point
    ):
        raise DrawingError(message)
    return [float(point[0]), float(point[1])]


def _polylines_to_svg_path(polylines, d, max_segs):
    """Convert normalized furnlib polylines (y in [-d, 0]) into a compact centered SVG path (y in [-d/2, d/2]).
    Long lines first: when a very detailed block is cut short it loses its smallest strokes, not half of the piece."""
    if not polylines:
        return ''
    half_d = float(d) / 2.0
    cmds = []
    count = 0
    span = lambda flat: max(max(flat[0::2]) - min(flat[0::2]), max(flat[1::2]) - min(flat[1::2]))
    for flat in sorted((q for q in polylines if len(q) >= 4), key=span, reverse=True):
        pts = [(round(flat[k]), round(-flat[k + 1] - half_d)) for k in range(0, len(flat) - 1, 2)]
        if len(set(pts)) < 2:
            continue
        kept = [(round(x), round(y)) for x, y in LineString(pts).simplify(4).coords]
        cmds.append(f'M{kept[0][0]} {kept[0][1]}' + ''.join(f'L{x} {y}' for x, y in kept[1:]))
        count += len(kept) - 1
        if count >= max_segs:
            break
    return ''.join(cmds)


def _piece_svg(piece):
    name = piece.get('name') or piece.get('id')
    if name in _PIECE_SVG_CACHE:
        return _PIECE_SVG_CACHE[name]
    w, d = round(float(piece['w'])), round(float(piece['d']))
    entry = {
        'name': name,
        'w': w,
        'd': d,
        'o': _polylines_to_svg_path(piece.get('o') or [], d, max_segs=1200),
        'i': _polylines_to_svg_path(piece.get('i') or [], d, max_segs=1800),
    }
    _PIECE_SVG_CACHE[name] = entry
    return entry


def furniture_piece_geometry(name):
    if not isinstance(name, str) or not name.strip():
        raise DrawingError('请指定素材件名称。')
    piece = furnlib.find(name.strip())
    if not piece:
        raise DrawingError(f'素材库中未找到：{name}')
    return _piece_svg(piece)


def furniture_catalog():
    """Return library furniture/fixture pieces grouped by type, plus default SVG linework per type."""
    global _CATALOG_CACHE
    if _CATALOG_CACHE is None:
        grouped = {}
        raw_by_type = {}
        seen = set()
        for piece in furnlib.pieces():
            kind = piece.get('type')
            name = piece.get('name') or piece.get('id')
            if not kind or not name or (kind, name) in seen:
                continue
            seen.add((kind, name))
            grouped.setdefault(kind, []).append({
                'name': name,
                'w': round(float(piece['w'])),
                'd': round(float(piece['d'])),
            })
            raw_by_type.setdefault(kind, []).append(piece)
        defaults = {}
        for kind, rows in grouped.items():
            rows.sort(key=lambda row: (row['w'], row['d'], row['name']))
            # Pick a clean mid-sized representative piece for instant SVG linework rendering
            candidates = sorted(raw_by_type[kind], key=lambda p: (round(float(p['w'])), round(float(p['d']))))
            rep = candidates[len(candidates) // 2]
            defaults[kind] = _piece_svg(rep)
        _CATALOG_CACHE = {'pieces': grouped, 'defaults': defaults}
    return _CATALOG_CACHE


def checked_spec(spec):
    if not isinstance(spec, dict):
        raise DrawingError('请载入布置规格 JSON。')
    for key in ('items', 'rooms', 'doors'):
        rows = spec.get(key, [])
        if not isinstance(rows, list) or len(rows) > 1000 or not all(isinstance(row, dict) for row in rows):
            raise DrawingError(f'布置规格的 {key} 格式无效。')
    if 'hvac' in spec and spec['hvac'] not in HVAC_OPTIONS:
        raise DrawingError('空调方案须为 split / central / none / unknown。')
    if 'notes' in spec:
        notes = spec['notes']
        if not isinstance(notes, list) or len(notes) > 200 or not all(isinstance(n, str) and len(n) <= 500 for n in notes):
            raise DrawingError('布置规格的 notes 格式无效。')
    ceilings = spec.get('ceilings', [])
    if not isinstance(ceilings, list) or len(ceilings) > 400 or not all(
            isinstance(c, dict) and isinstance(c.get('name'), str) and c.get('kind') in ('full', 'band', 'open')
            and all(c.get(k) is None or isinstance(c[k], (int, float)) and 1.8 <= c[k] <= 6 for k in ('levelM', 'slabM')) for c in ceilings):
        raise DrawingError('布置规格的吊顶格式无效。')
    if not any(spec.get(key) for key in ('rooms', 'items', 'doors')):
        raise DrawingError('请先在布置规格中指定房间、家具或门向。')
    return spec


def room_labels(spec):
    labels = []
    for room in spec.get('rooms', []):
        name, point = room.get('name'), room.get('label')
        if not isinstance(name, str) or not 0 < len(name.strip()) <= 80:
            raise DrawingError('布置规格的房间须有名称。')
        if point is None:
            continue
        pt = finite_point(point, '布置规格的房名位置无效。')
        labels.append((name.strip(), Point(pt)))
    return labels


def _polygon_of(row):
    pts = row.get('points') or []
    if len(pts) < 3:
        return None
    holes = [h for h in (row.get('holes') or []) if len(h) >= 3]
    try:
        shape = Polygon(pts, holes).buffer(0)
    except Exception:
        return None
    if shape.is_empty or shape.area < 1e4:
        return None
    if shape.geom_type == 'MultiPolygon':
        shape = max(shape.geoms, key=lambda g: g.area)
    return shape if shape.geom_type == 'Polygon' else None


def _extract_shared_openings(room_polys, wall_union, existing):
    """Detect interior doorway openings between touching room polygons when the DXF has no door symbols."""
    found = list(existing)

    def has_near(mid):
        return any(math.dist(mid, ((o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2)) < 450 for o in found)

    for i, a in enumerate(room_polys):
        ba = a.buffer(220)
        for b in room_polys[i + 1:]:
            inter = ba.intersection(b.buffer(220))
            if inter.is_empty:
                continue
            if wall_union is not None and not wall_union.is_empty:
                inter = inter.difference(wall_union.buffer(8))
            parts = [inter] if inter.geom_type == 'Polygon' else list(getattr(inter, 'geoms', []))
            for part in parts:
                if part.geom_type != 'Polygon' or part.area < 3e4:
                    continue
                x0, y0, x1, y1 = part.bounds
                dx, dy = x1 - x0, y1 - y0
                span = max(dx, dy)
                thick = min(dx, dy)
                if not (550 <= span <= 2600 and thick <= 550):
                    continue
                if dx >= dy:
                    ym = (y0 + y1) / 2
                    p0, p1 = [round(x0), round(ym)], [round(x1), round(ym)]
                else:
                    xm = (x0 + x1) / 2
                    p0, p1 = [round(xm), round(y0)], [round(xm), round(y1)]
                mid = ((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2)
                if not has_near(mid):
                    found.append({'a': p0, 'b': p1, 'width': round(span), 'kind': 'opening'})
    return found


def build_workbench_survey(features, spec=None):
    """Build exact survey rooms, openings, and window barriers directly from verified workbench features."""
    labels = room_labels(spec or {})
    new_walls = []
    all_walls = []
    for row in features or []:
        if row.get('kind') in ('wall', 'wall-load', 'wall-partition') and row.get('solid'):
            poly = _polygon_of(row)
            if poly is not None:
                all_walls.append(poly)
                if str(row.get('id', '')).startswith('new-wall-'):
                    new_walls.append(poly)
    new_wall_union = unary_union(new_walls) if new_walls else None
    all_wall_union = unary_union(all_walls) if all_walls else None

    outlines = []
    for row in features or []:
        if row.get('kind') not in LAYOUT_ROOMS:
            continue
        poly = _polygon_of(row)
        if poly is None:
            continue
        if new_wall_union is not None:
            clipped = poly.difference(new_wall_union)
            if clipped.is_empty:
                continue
            parts = [clipped] if clipped.geom_type == 'Polygon' else [g for g in getattr(clipped, 'geoms', []) if g.geom_type == 'Polygon' and g.area >= 5e5]
        else:
            parts = [poly]
        outlines += [(row.get('name'), row['kind'], part) for part in parts]

    rooms = []
    room_polys = []
    for (_, kind, part), final_name in zip(outlines, zone_names(outlines, (spec or {}).get('rooms'))):
        spot = next((pt for _, pt in labels if part.covers(pt)), None) or part.representative_point()
        seed_pt = [float(spot.x), float(spot.y)]
        coords = [[round(float(x), 1), round(float(y), 1)] for x, y in list(part.exterior.coords)[:-1]]
        rooms.append({
            'name': final_name,
            'poly': coords,
            'seed': [round(seed_pt[0], 1), round(seed_pt[1], 1)],
            'area': round(part.area / 1e6, 2),
            'perim': round(part.length / 1000, 2),
            'kind': kind,
        })
        room_polys.append(part)

    openings = []
    barriers = []
    for row in features or []:
        kind = row.get('kind')
        pts = row.get('points') or []
        if kind in ('door', 'opening') and len(pts) >= 2:
            a, b = [float(pts[0][0]), float(pts[0][1])], [float(pts[-1][0]), float(pts[-1][1])]
            w = math.dist(a, b)
            if 300 <= w <= 6000:
                openings.append({'a': a, 'b': b, 'width': round(w), 'kind': kind})
        elif kind == 'window' and len(pts) >= 2:
            if row.get('solid') and len(pts) >= 3:
                for p0, p1 in zip(pts, pts[1:] + pts[:1]):
                    if math.dist(p0, p1) >= 250:
                        barriers.append([[float(p0[0]), float(p0[1])], [float(p1[0]), float(p1[1])]])
            else:
                for p0, p1 in zip(pts, pts[1:]):
                    if math.dist(p0, p1) >= 200:
                        barriers.append([[float(p0[0]), float(p0[1])], [float(p1[0]), float(p1[1])]])

    openings = _extract_shared_openings(room_polys, all_wall_union, openings)
    return {
        'rooms': rooms,
        'openings': openings,
        'barriers': barriers,
        'problems': [],
    }


def note_windows(model, features):
    """Window height and sill read from the source drawing (or typed in) travel on the window outline to the survey sheet."""
    middle = lambda pts: tuple((min(p[k] for p in pts)+max(p[k] for p in pts))/2 for k in (0, 1))
    noted = [(middle(row['points']), row['annotations']) for row in features
             if row.get('kind') == 'window' and isinstance(row.get('annotations'), dict) and row.get('points')]
    for outline in model.query('LWPOLYLINE[layer=="玻璃"]') if noted else ():
        at = middle([p[:2] for p in outline.get_points('xy')])
        sizes = next((note for place, note in noted if math.dist(place, at) < 5), None)
        if sizes:
            clean = {k: v for k in ('height', 'sill') if type(v := sizes.get(k)) in (int, float) and 0 < v < 10_000}
            if clean:
                marks.note_window(outline, **clean)


def build_base(features, folder, spec=None):
    # The workbench's corrected points are already in millimetres. Use the
    # common export validator before mapping entities to the drafting layers.
    doc = ezdxf.read(StringIO(export_dxf(features, 'mm').decode('utf-8')))
    model = doc.modelspace()
    for layer in {*STRUCTURE.values(), '文字标注层', '区域'}:
        if layer not in doc.layers:
            ly = doc.layers.add(layer)
            if layer == '区域':
                ly.color = 253
                ly.dxf.plot = 0
    for entity in list(model):
        layer = entity.dxf.layer
        if layer in STRUCTURE and entity.dxftype() in ('LINE', 'LWPOLYLINE'):
            entity.dxf.layer = STRUCTURE[layer]
        elif layer not in ('CAD-DOOR', 'CAD-OPENING') or entity.dxftype() == 'TEXT':
            model.delete_entity(entity)

    note_windows(model, features)
    walls = [point for row in features if row['kind'] in ('wall', 'wall-load', 'wall-partition')
             for point in row['points']]
    if not walls:
        raise DrawingError('拆改后的底图缺少墙体，请先核对图面。')
    xs, ys = zip(*walls, *(point for row in features if row['kind'] in {'window', *LAYOUT_ROOMS} for point in row['points']))   # a glazed balcony reaches past the walls
    win = [min(xs)-3000, min(ys)-6500, max(xs)+3000, max(ys)+3000]
    if win[2]-win[0] >= DRAFT_SHEET_PITCH:
        raise DrawingError('拆改底图超出施工图的图框间距，请先选择一张平面。')

    wb_survey = build_workbench_survey(features, spec)
    explicit = room_labels(spec or {})
    written_rooms = set()
    for rm in wb_survey['rooms']:
        coords = rm['poly']
        if len(coords) >= 3:
            model.add_lwpolyline(coords, close=True, dxfattribs={'layer': '区域'})
        text_label(model, rm['name'][:80], rm['seed'])
        written_rooms.add(rm['name'])

    for name, point in explicit:
        if not win[0] < point.x < win[2] or not win[1] < point.y < win[3]:
            raise DrawingError(f'{name} 的房名位置超出拆改底图。')
        if name not in written_rooms:
            text_label(model, name, point.coords[0])

    path = folder / '量房.dxf'
    doc.saveas(path)
    write_json(folder / 'case.json', {'name': '拆改底图', 'win': win, 'source': path.name})
    write_json(folder / 'workbench_survey.json', wb_survey)
    return path


def run_tool(tool, args, temp, timeout=240, tick=None):
    """Run one drafting tool; `tick()` is called about twice a second while it works (progress reporting)."""
    env = {**os.environ, 'MPLBACKEND': 'Agg', 'MPLCONFIGDIR': str(temp / 'mpl'), 'PYTHONDONTWRITEBYTECODE': '1',
           'CAD_CACHE_DIR': str(temp / 'cache')}
    with subprocess.Popen([sys.executable, str(TOOLS / tool), *map(str, args)], cwd=TOOLS.parent,
                          env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding='utf-8', errors='replace', start_new_session=True) as process:
        try:
            end = time.monotonic() + timeout
            while True:
                try:
                    output, _ = process.communicate(timeout=min(0.5, timeout) if tick else timeout)
                    break
                except subprocess.TimeoutExpired:
                    if not tick or time.monotonic() > end:
                        raise
                    tick()
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.communicate()
            raise DrawingError('出图超时，请检查图面或缩小范围后重试。') from None
        return process.returncode, output


def detect_layout_window(dxf_path):
    """Locate sheet 2 (平面布置图) in a 9-sheet stage1/整套 DXF, or fall back to sheets.find."""
    doc = ezdxf.readfile(dxf_path)
    ms = doc.modelspace()
    frames = sorted(
        (min(p[0] for p in b), min(p[1] for p in b), max(p[0] for p in b), max(p[1] for p in b))
        for b in ([q[:2] for q in e.get_points()] for e in ms
                  if e.dxftype() == 'LWPOLYLINE' and e.dxf.layer == '图框')
        if len(b) == 4
    )
    count = len(DRAFT_SHEET_TITLES)
    if len(frames) >= count and not any(abs(frames[k][0] - frames[0][0] - k * DRAFT_SHEET_PITCH) > 5 for k in range(count)):
        base = frames[0]
        return [float(base[0] + DRAFT_SHEET_PITCH), float(base[1]),
                float(base[2] + DRAFT_SHEET_PITCH), float(base[3])]
    found = sheets.find(cad.load(str(dxf_path))).get('plan')
    if found:
        return [float(v) for v in found['win']]
    raise DrawingError('未在布置稿中找到「平面布置图」图框，请确认该 DXF 为工作台或 make_set 导出的布置稿。')


def layout_base(data):
    with TemporaryDirectory(prefix='cad-layout-base-') as temp:
        return build_base(data.get('features'), Path(temp)).read_bytes()


def cropped_plan(png):
    """The preview without the sheet frame and the empty paper around the plan."""
    from PIL import Image
    import numpy as np
    try:
        image = Image.open(BytesIO(png)).convert('RGB')
        ink = np.asarray(image.convert('L')) < 200
        ink[:, ink.mean(axis=0) > 0.85] = False                       # the long lines of the frame
        ink[ink.mean(axis=1) > 0.6, :] = False
        rows = np.flatnonzero(ink.any(axis=1))                        # the plan is the tallest block; the title stands apart
        blocks = np.split(rows, np.flatnonzero(np.diff(rows) > 0.04 * image.height) + 1)
        tall = max(blocks, key=len)
        ink[:tall[0]] = ink[tall[-1] + 1:] = False
        ys, xs = np.nonzero(ink)
        if len(xs) < 200:
            return png
        pad = round(0.03 * max(xs.max() - xs.min(), ys.max() - ys.min()))
        out = BytesIO()
        image.crop((max(0, xs.min() - pad), max(0, ys.min() - pad), min(image.width, xs.max() + pad), min(image.height, ys.max() + pad))).save(out, 'PNG')
        return out.getvalue()
    except (OSError, ValueError):
        return png


def layout_draft(data):
    spec = checked_spec(data.get('spec'))
    with TemporaryDirectory(prefix='cad-layout-draft-') as temp:
        folder = Path(temp)
        output = folder / 'draft'
        output.mkdir()
        build_base(data.get('features'), output, spec)
        settings = folder / '布置.json'
        write_json(settings, spec)
        code, log = run_tool('place_layout.py', [settings, output], folder)
        report = output / '检查清单.txt'
        preview = output / '预览_布置.png'
        if not report.is_file() or not preview.is_file():
            raise DrawingError('布置草稿生成失败。' + log.strip().split('\n')[-1][:400])
        result = {'report': plain_report(report.read_text(encoding='utf-8')), 'preview': as_base64(cropped_plan(preview.read_bytes()))}
        if code:
            return result
        dxf = output / 'stage1.dxf'
        if dxf.stat().st_size > MAX_DXF:
            raise DrawingError('布置稿超出 64 MB，请缩小单张平面的范围。')
        record = json.loads((output / 'layout.data.json').read_text(encoding='utf-8'))
        record['source_file'] = dxf.name
        _mark_squat_pans(record, spec)
        _all_drawn(record, spec)
        result.update(dxf=as_base64(dxf.read_bytes()), record=record)
        return result


def _mark_squat_pans(record, spec):
    """The layout record knows types only; the socket and water sheets must not treat a squat pan as a seat."""
    pans = [i['at'] for i in spec.get('items', []) if i.get('type') == 'toilet' and modern_pieces.is_squat(i.get('piece'))]
    for row in [*record.get('items', []), *record.get('fixtures', [])]:
        if row.get('type') == 'toilet':
            xs, ys = zip(*row['box'])
            at = ((min(xs) + max(xs)) / 2 - DRAFT_SHEET_PITCH, (min(ys) + max(ys)) / 2)
            if any(math.dist(at, p) < 30 for p in pans):
                row['squat'] = True


def _all_drawn(record, spec):
    """The drawing step only notes a piece it could not draw. A sheet with a piece missing must not go out."""
    drawn = [(row['type'], *(sum(axis) / 4 for axis in zip(*row['box']))) for row in record.get('items', [])]
    lost = [i for i in spec.get('items', []) if not any(
        t == i['type'] and math.dist((x - DRAFT_SHEET_PITCH, y), i['at']) < 30 for t, x, y in drawn)] if all(i.get('at') for i in spec.get('items', [])) else []
    if lost:
        names = '、'.join(dict.fromkeys(str(i.get('label') or TYPE_NAMES.get(i['type'], i['type'])) for i in lost))
        raise DrawingError(f'「{names}」没有画进图里，请移动一下或换一件再出图。')


def layout_check(data):
    """Run tools/check_view.py (clearance, door swing, walkability) using exact layout record & survey."""
    dxf = decode_dxf(data.get('dxf'))
    win = data.get('win')
    if win is not None:
        if not isinstance(win, list) or len(win) != 4 or not all(
            type(v) in (int, float) and math.isfinite(v) for v in win
        ):
            raise DrawingError('检查范围坐标无效。')
    record = data.get('record') if isinstance(data.get('record'), dict) else None
    features = data.get('features') if isinstance(data.get('features'), list) else None
    spec = data.get('spec') if isinstance(data.get('spec'), dict) else None
    with TemporaryDirectory(prefix='cad-layout-check-') as temp:
        folder = Path(temp)
        source = folder / 'stage1.dxf'
        out = folder / 'check'
        source.write_bytes(dxf)
        if win is None:
            win = detect_layout_window(source)
        args = [source, '--win', *map(str, win), '--out', out]
        if record:
            rec_path = folder / 'layout.data.json'
            write_json(rec_path, record)
            args += ['--layout-data', rec_path]
        if features:
            survey_path = folder / 'workbench_survey.json'
            write_json(survey_path, build_workbench_survey(features, spec))
            args += ['--survey', survey_path]
        code, log = run_tool('check_view.py', args, folder)
        image = out / '检查图.png'
        report = out / '检查结果.txt'
        if code or not image.is_file() or not report.is_file():
            tail = log.strip().splitlines()[-1][:400] if log.strip() else '未知错误'
            raise DrawingError('通行净空检查失败。' + tail)
        return {
            'image': as_base64(image.read_bytes()),
            'report': report.read_text(encoding='utf-8'),
        }


def rebuild_record(data):
    """Rebuild an unconfirmed layout.data.json from a CAD-edited layout DXF."""
    dxf = decode_dxf(data.get('dxf'))
    hvac = data.get('hvac')
    if hvac is not None and hvac not in HVAC_OPTIONS:
        raise DrawingError('空调方案须为 split / central / none / unknown。')
    with TemporaryDirectory(prefix='cad-layout-rebuild-') as temp:
        folder = Path(temp)
        source = folder / 'stage1.dxf'
        source.write_bytes(dxf)
        win = detect_layout_window(source)
        entities = cad.load(str(source))
        names = cad_plan.room_names(entities, tuple(win))
        if not names:
            raise DrawingError('布置稿的平面布置图中未找到房名文字，请先在 CAD 写好房名。')
        room_set = {name for name, _ in names}
        fixtures = []
        if data.get('keepFixtures') and isinstance(data.get('prevRecord'), dict):
            for f in data['prevRecord'].get('fixtures', []):
                if isinstance(f, dict) and f.get('type') in layout_data.TYPES and f.get('room') in room_set:
                    fixtures.append(f)
        else:
            built = cad_model.build(entities, tuple(win))
            for f in built.get('furniture', []):
                ftype = f.get('type')
                room = f.get('room')
                box = f.get('box')
                if ftype in layout_data.TYPES and room in room_set and isinstance(box, list) and len(box) == 4:
                    xs = [p[0] for p in box]
                    ys = [p[1] for p in box]
                    if max(xs) > min(xs) and max(ys) > min(ys):
                        fixtures.append({
                            'type': ftype,
                            'room': room,
                            'box': [[float(p[0]), float(p[1])] for p in box],
                            'centre': [float((min(xs) + max(xs)) / 2), float((min(ys) + max(ys)) / 2)],
                        })
        record = layout_data.draft(source, win, names, fixtures, guessed=False, hvac=hvac)
        record['source_file'] = 'stage1.dxf'
        return {
            'record': record,
            'rooms': [n for n, _ in names],
            'fixtures': [{'type': f['type'], 'room': f['room']} for f in fixtures],
            'summary': f'已从布置稿重建核对数据：{len(names)} 个房间、{len(fixtures)} 件洁具，请核对后填写确认信息。',
        }


def checked_water(water, linked=False):
    if water is None:
        return None
    if not isinstance(water, dict):
        raise DrawingError('给水点位参数无效。')
    inlet = finite_point(water.get('inlet'), '请指定有效的进户总阀坐标。')
    # a flat without a water heater still gets its cold water sheet; only the older coordinate workflow needs both
    heater = None if linked and water.get('heater') is None else finite_point(water.get('heater'), '请指定有效的燃气热水器坐标。')
    side = water.get('heater_side', 'S')
    if side not in SIDES:
        raise DrawingError('热水器靠墙方向须为 N / E / S / W。')
    return {'inlet': inlet, 'heater': heater, 'heater_side': side}


def build_area_sheet(stage1_path, win, output_dir):
    """Optionally generate standalone area/perimeter sheet (g_area.dxf) from confirmed stage1."""
    entities = cad.load(str(stage1_path))
    plan_win = (win[0] + DRAFT_SHEET_PITCH, win[1], win[2] + DRAFT_SHEET_PITCH, win[3])
    parsed = cad_plan.exact_rooms(cad_plan.read_sheet(entities, plan_win), entities, plan_win)
    if not parsed.get('rooms'):
        return None, '面积图：未读取到有效房间边界，已跳过。'
    out_path = output_dir / 'g_area.dxf'
    note_xy = (plan_win[2] - 7000, plan_win[1] + 3900)
    total, misfit = gen_area.build(parsed, str(out_path), note_xy=note_xy)
    sheet_finish.finish_area(out_path, stage1_path, win)
    summary = f'面积图：{len(parsed["rooms"])} 个房间，合计 {total:.1f} m²'
    if misfit:
        summary += f'（{len(misfit)} 处文字需微调）'
    return out_path, summary


SET_STEPS = [('log_build.txt', '整理平面布置'), ('g_survey.dxf', '量房标注'), ('g_fd.dxf', '家具尺寸'), ('g_cd.dxf', '天花尺寸'),
             ('g_l.dxf', '灯具'), ('g_f.dxf', '地面'), ('g_k.dxf', '插座'), ('g_s.dxf', '开关'), ('整套.dxf', '合成整套')]


def set_progress(output, report):
    """A tick() that reports the names of the sheets drawn so far: real files on disk, not an estimate."""
    seen = [0]

    def tick():
        done = [label for name, label in SET_STEPS if (output / name).is_file()]
        if len(done) != seen[0]:
            seen[0] = len(done)
            report(done, len(SET_STEPS))
    return tick


def checked_floors(rows):
    """{room name: {'mat', 'size'}} as chosen in the step of walls and floors, or None"""
    if not isinstance(rows, dict) or len(rows) > 400:
        return None
    return {str(name)[:80]: {'mat': row['mat'], 'size': str(row.get('size') or '')[:12]} for name, row in rows.items()
            if isinstance(row, dict) and row.get('mat') in ('tile', 'wood', 'none')}


def sheet_pictures(paths, pages, px=2600, thumb=560, inside=40):
    """The finished sheets as they print, one after the other: {'title', 'image', 'thumb'} for looking at them on the page.
    `pages` collects them for the PDF; `inside` leaves out the outermost line, which marks where the paper is cut."""
    def png(image):
        out = BytesIO()
        image.save(out, 'PNG')
        return as_base64(out.getvalue())
    plain = lambda image: image.quantize(48, dither=0)              # line work: 48 colours are plenty
    for path in filter(Path.is_file, paths):
        doc = ezdxf.readfile(path)
        for sheet in sheet_view.sheets(doc):
            x0, y0, x1, y1 = sheet.win
            image = sheet_view.image(doc, (x0 + inside, y0 + inside, x1 - inside, y1 - inside), px)
            pages.append((plain(image), x1 - x0 - 2 * inside))
            yield {'title': sheet.title, 'image': png(pages[-1][0]), 'thumb': png(plain(image.reduce(max(1, round(px / thumb)))))}


def construction_set(data, on_progress=None, on_sheet=None):
    dxf = decode_dxf(data.get('dxf'))
    record = data.get('record')
    if not isinstance(record, dict):
        raise DrawingError('请提供布置稿 DXF 和对应的核对数据。')
    water = checked_water(data.get('water'), linked=data.get('mep') is not None)
    include_area = bool(data.get('includeArea', True))
    linked = data.get('mep')
    approval = data.get('approval')
    if approval is not None:
        if not isinstance(approval, dict) or approval.get('checked') is not True:
            raise DrawingError('请先核对布置、房名及洁具位置。')
        by, basis = approval.get('by'), approval.get('basis')
        if not all(isinstance(value, str) and 0 < len(value.strip()) <= 300 for value in (by, basis)):
            raise DrawingError('请填写确认人和确认依据。')
        record = {**record, 'confirmation': {'layout': True, 'room_names': True,
                                              'by': by.strip(), 'basis': basis.strip()}}

    with TemporaryDirectory(prefix='cad-construction-') as temp:
        folder = Path(temp)
        source, review, output = folder/'stage1.dxf', folder/'layout.data.json', folder/'drawings'
        source.write_bytes(dxf)
        write_json(review, record)
        try:
            layout_data.load(review, source, require_fixtures=bool(water))
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise DrawingError(str(exc)) from None
        args = ['--from-layout', source, '--review', review, '--out', output]
        if linked is not None:
            import mep_sheets
            try:
                spec = mep_sheets.validate(linked, record, bool(water))
                write_json(folder/'mep.json', linked)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise DrawingError(f'水电资料有误。{exc}') from None
            args += ['--mep', folder/'mep.json']
        if floors := checked_floors(data.get('floors')):
            write_json(folder/'floors.json', floors)
            args += ['--finish', folder/'floors.json']
        if water:
            args += ['--inlet', str(water['inlet'][0]), str(water['inlet'][1])]
            if water['heater']:
                args += ['--heater', str(water['heater'][0]), str(water['heater'][1]), '--heater-side', water['heater_side']]
        code, log = run_tool('make_set.py', args, folder, timeout=300,
                             tick=set_progress(output, on_progress) if on_progress else None)
        plan_file = output / '整套.dxf'
        if code or not plan_file.is_file():
            tails = [path.read_text(errors='replace').strip().split('\n')[-1]
                     for path in sorted(output.glob('log_*.txt'))]
            errors = [line.strip() for line in log.splitlines() if line.startswith(('✗', '整套已停止'))]
            raise DrawingError('施工图生成失败。' + ' '.join(errors or tails[-2:] or log.strip().split('\n')[-2:])[:700])
        final_review = output / 'layout.data.json'
        reviewed = json.loads(final_review.read_text(encoding='utf-8'))
        reviewed['source_file'] = 'stage1.dxf'
        write_json(final_review, reviewed)

        extra_notes = []
        has_area = False
        if include_area:
            try:
                win = json.loads((output / 'case.json').read_text(encoding='utf-8'))['win']
                area_path, area_msg = build_area_sheet(output / 'stage1.dxf', win, output)
                has_area = bool(area_path and area_path.is_file())
                if area_msg:
                    extra_notes.append(area_msg)
            except Exception as exc:
                extra_notes.append(f'面积图生成跳过：{exc}')

        check_summary = ''
        with ThreadPoolExecutor(1) as aside:                       # the sheets are shown while they are being checked
            checking = aside.submit(run_tool, 'check_set.py', [output], folder, timeout=90)
            pages = []
            try:
                for picture in sheet_pictures((plan_file, output / 'g_area.dxf'), pages) if on_sheet else ():
                    on_sheet(picture)
                if pages:
                    sheet_view.pdf(pages, output / '整套.pdf')
            except (BrokenPipeError, ConnectionResetError):
                raise
            except Exception:                                      # a picture is for looking at; the drawings are in the package
                import traceback
                traceback.print_exc()
                extra_notes.append('有图纸没能显示预览，请打开压缩包里的「整套施工图.dxf」查看。')
            try:
                c_out = checking.result()[1].strip()
                if c_out:
                    (output / 'log_check_set.txt').write_text(c_out + '\n', encoding='utf-8')
                    check_summary = c_out
            except Exception:
                pass

        todo_path = output / '待确认.txt'
        raw_todo = todo_path.read_text(encoding='utf-8', errors='replace').strip() if todo_path.is_file() else ''
        if extra_notes:
            raw_todo = (raw_todo + '\n' if raw_todo else '') + '\n'.join(f'[附加输出] {line}' for line in extra_notes)
        todo = plain_todo(raw_todo)
        (output / '待确认_技术记录.txt').write_text(raw_todo + '\n', encoding='utf-8')
        todo_path.write_text('交付前请确认\n\n' + '\n'.join(f'□ {row["sheet"]}：{row["text"]}' for row in todo) + '\n', encoding='utf-8')

        has_water = (output / 'g_water.dxf').is_file()
        has_excel = any(p.suffix.lower() == '.xlsx' for p in output.iterdir() if p.is_file())
        # what the user opens lies on top under a plain name; everything the tools needed goes into one folder
        top = {'整套.dxf': '整套施工图.dxf', '整套.pdf': '整套施工图（可直接打印，1比100）.pdf', 'g_area.dxf': '面积周长图.dxf', '待确认.txt': '待确认.txt'}
        files = []
        package = BytesIO()
        with ZipFile(package, 'w', ZIP_DEFLATED) as archive:
            for path in sorted(output.iterdir(), key=lambda p: (p.name not in top and p.suffix.lower() != '.xlsx', p.name)):
                if path.is_file() and path.suffix.lower() in ('.dxf', '.pdf', '.txt', '.json', '.xlsx'):
                    name = top.get(path.name) or (path.name if path.suffix.lower() == '.xlsx' else f'过程文件/{path.name}')
                    archive.write(path, name)
                    files.append(name)
        if linked is not None:
            if water and (not has_water or not has_excel):
                raise DrawingError('缺少所选的冷热水图或工程量表，已停止打包。')
            try:
                count = mep_sheets.verify_zip(package.getvalue(), spec, has_water)
            except (ValueError, KeyError, ezdxf.DXFError) as exc:
                raise DrawingError(f'出图回读校验失败。{exc}') from None
            check_summary = f'已回读整套图，核对 {count} 处点位、灯组副本与线路。\n' + check_summary
        return {
            'zip': as_base64(package.getvalue()),
            'todo': todo,
            'files': files,
            'sheets': 10 if has_water else 9,
            'hasWater': has_water,
            'hasArea': has_area,
            'hasExcel': has_excel,
            'checkSummary': check_summary,
        }
