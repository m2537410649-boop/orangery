"""Bridge the existing DXF reader and room recognizer to the workbench."""
from copy import copy
from drawing_errors import DrawingError
from pathlib import Path
import math
import sys

import ezdxf
from ezdxf.filemanagement import dxf_file_info
from ezdxf.lldxf.validator import binary_dxf_info
from shapely.affinity import translate
from shapely.geometry import LineString, Point, Polygon, box

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import dxf
import plan
import shapes
import sheets

import plan_groups
from area_notes import collect as area_notes
from beam_recognition import detect_beams
from ai_bridge import build_pure_ai_features, enrich_citrange_rooms, run_ai_inference
from citrange_kernel import build_from_ai as build_citrange_from_ai
from features import BALCONY, add_annotations, extract
from flue import flue_footprints
from bearing import hatch_cores, inferred_corner, opening_inside_core, solid_fills
from structure import segments, survey_markers, wall_kind
from terrace import match_terraces, terrace_outlines, unlabelled_balconies, unmatched_labels
from floor_geometry import (equipment_outlines, finish_boundaries, resolve_bays_and_columns,
                            resolve_equipment, room_candidates)
from pipe_duct import candidates as pipe_candidates, containing_floor, without_exposed_edges
from open_rooms import area_zones, partition_open_rooms
from recess import recess_guides, without_recess_guides
from plan_linework import alcove_dividers, outlined_symbols, stepped_wall_faces

UNITS = {'mm': 1, 'cm': 10, 'm': 1000, 'in': 25.4, 'ft': 304.8}
DXF_UNITS = {1: 'in', 2: 'ft', 4: 'mm', 5: 'cm', 6: 'm'}
MAX_GRID = 5_000_000
MAX_PREVIEW = 20_000


def read(path, requested='auto'):
    try:
        with path.open('rb') as source:
            binary = source.read(22) == b'AutoCAD Binary DXF\r\n\x1a\x00'
        header = binary_dxf_info(path.read_bytes()) if binary else dxf_file_info(path)
        drawing = dxf.load(path, use_cache=False)
    except (ezdxf.DXFError, UnicodeError, ValueError, IndexError, TypeError, StopIteration):
        raise DrawingError('无法读取这份 DXF。请在 CAD 中另存为 AutoCAD 2018 DXF 后重试。') from None

    declared = DXF_UNITS.get(header.insert_units)
    if requested != 'auto' and requested not in UNITS:
        raise DrawingError('不支持该图面单位。')
    unit = declared if requested == 'auto' else requested
    info = {'declaredUnit': declared, 'unit': unit, 'unitSource': 'header' if requested == 'auto' else 'manual'}
    if not unit:
        return drawing, info
    factor = UNITS[unit]
    if factor != 1:
        def point(p):
            return (p[0] * factor, p[1] * factor)
        for ent in drawing:
            ent.pts = [point(p) for p in ent.pts]
            ent.segs = [(point(a), point(b)) for a, b in ent.segs]
            ent.arcs = [(x*factor, y*factor, r*factor, a, b) for x, y, r, a, b in ent.arcs]
            ent.circles = [(x*factor, y*factor, r*factor) for x, y, r in ent.circles]
            ent.h *= factor
            ent.dash_pattern = tuple(value*factor for value in ent.dash_pattern)
            if ent.mid is not None:
                ent.mid = point(ent.mid)
    if any(not math.isfinite(v) or abs(v) > 1e12 for e in drawing for p in e.pts for v in p):
        raise DrawingError('图面含有无效或超出可处理范围的坐标。')
    return drawing, info


def visible_in(ent, win):
    box = ent.bbox()
    return bool(box and box[0] <= win[2] and box[2] >= win[0]
                and box[1] <= win[3] and box[3] >= win[1])


def choices(drawing, found=None):
    recognized = []
    for role, group in (sheets.find_all(drawing) if found is None else found).items():
        if role in ('survey', 'plan', 'area', 'build', 'demolish'):
            recognized.extend((role, s) for s in group)
    priority = {'survey': 0, 'plan': 1, 'area': 2, 'build': 3, 'demolish': 4}
    recognized.sort(key=lambda row: (priority[row[0]], row[1]['win']))
    out = [{'id': str(i), 'title': s['title'], 'role': role, 'bounds': list(s['win'])}
           for i, (role, s) in enumerate(recognized)]
    out.append({'id': 'model', 'title': '整个模型空间', 'role': 'model', 'bounds': None})
    if len(out) == 1:                                                  # no titled sheet: several plans may lie side by side
        out.extend(plan_groups.split(drawing))
    return out


def bounds(boxes, margin=0):
    return [min(b[0] for b in boxes)-margin, min(b[1] for b in boxes)-margin,
            max(b[2] for b in boxes)+margin, max(b[3] for b in boxes)+margin]


def preview(entities, win, original_entities=None, *, line_limit=MAX_PREVIEW):
    lines, labels, sources = [], [], []
    for stroke, ent in enumerate(entities):
        if original_entities is not None:
            ent = original_entities.get(id(ent), ent)
        if ent.typ in ('DIMENSION', 'LEADER', 'MLEADER'):
            continue
        if ent.text and ent.pts:
            label = plan.room_name(ent.text)
            if label and len(labels) < 250:
                labels.append({'text': label, 'point': ent.mid or ent.pts[0]})
        for a, b in segments(ent):
            if (max(a[0], b[0]) >= win[0] and min(a[0], b[0]) <= win[2]
                    and max(a[1], b[1]) >= win[1] and min(a[1], b[1]) <= win[3]):
                if len(lines) >= line_limit:
                    return lines, labels, sources, True
                lines.append([[round(v, 2) for v in p] for p in (a, b)])
                sources.append([ent.layer, ent.typ, ent.handle if ent.handle != '-' else None, ent.blk,
                                bool(ent.arcs or ent.circles), ent.linetype, ent.dash_pattern, stroke])
    return lines, labels, sources, False


def cropped_walls(entities, layers, win):
    """Clip wall faces at the analysis boundary instead of discarding a crossing entity."""
    frame = box(*win)
    for ent in entities:
        if ent.layer not in layers or not ent.segs:
            yield ent
            continue
        if all(win[0] <= x <= win[2] and win[1] <= y <= win[3] for a,b in ent.segs for x,y in (a,b)):
            yield ent
            continue
        parts = []
        for a,b in ent.segs:
            if a == b:
                continue
            cut = frame.intersection(LineString((a,b)))
            if cut.geom_type == 'LineString' and not cut.is_empty and cut.length >= .1:
                a,b = cut.coords
                parts.append((a,b))
        if parts:
            clipped = copy(ent)
            clipped.segs = parts
            clipped.pts = list(dict.fromkeys(p for edge in parts for p in edge))
            yield clipped


def on_layer_zero(drawing):
    """Return a separate linework view and the originals needed by the preview."""
    normalized = dxf.Drawing(drawing.path)
    normalized.inserts = drawing.inserts
    originals = {}
    for entity in drawing:
        if (entity.layer != '0' and (entity.segs or entity.arcs or entity.circles)
                and entity.typ not in ('LEADER', 'MLEADER', 'DIMENSION')):
            clone = copy(entity)
            clone.layer = '0'
            originals[id(clone)] = entity
            entity = clone
        normalized.append(entity)
    return normalized, originals


def analyze(path, requested='auto', scope='', region=None, *, on_preview=None, engine='hybrid', prefer=''):
    """`engine`: 'hybrid' is the product; 'ai' shows the raw lines of the model while it is being trained; 'rule' is the old
    recognition, kept only because the corrected training drawings are stored as differences from its result."""
    drawing, info = read(path, requested)
    info['layerMode'] = 'layer0'
    info['engine'] = engine
    if not info['unit']:
        return {**info, 'needsUnit': True}
    found = sheets.find_all(drawing)
    scopes = choices(drawing, found)
    if prefer and not scope and not region:            # e.g. the layout sheet of a finished set instead of the first survey
        scope = next((s['id'] for s in scopes if s['role'] == prefer and s['bounds'] and not s['id'].startswith('plan-')), '')
    if on_preview:
        selection, crop = select_scope(scopes,scope,region)
        on_preview(import_preview(drawing,selection,scopes,crop))
    drawing, originals = on_layer_zero(drawing)
    # Every titled frame, not only the selectable ones: a crop or the whole model space can cross any of them.
    frames = sorted({tuple(s['win']) for group in found.values() for s in group})
    run = {'hybrid': analyze_hybrid, 'ai': analyze_pure_ai, 'rule': analyze_scope}[engine]
    return run(path, drawing, info, scopes, scope, region, original_entities=originals, frames=frames)


def analyze_hybrid(path, drawing, info, scopes, scope, region=None, *, original_entities=None, frames=()):
    """Citrus AI-Led Hybrid Engine:
      1. Calamansi (1st Citrus AI) classifies all clean CAD primitives (walls, straight/curved windows, doors, flues)
         and naturally strips furniture/clutter/layer-0 noise.
      2. Minimal Citrange Geometry Kernel (`citrange_kernel.py`) turns Calamansi primitives + native DXF HATCH
         load-bearing cores + dashed beams into solid load/partition walls, window frames, flues & watertight rooms.
      3. Clementine (2nd Citrus AI) fills all remaining unnamed rooms & balconies in ~15 ms.
    """
    raw_region = region
    selection, crop = select_scope(scopes, scope, region)
    win = crop or selection['bounds']
    scope_id = 'region:' + ','.join(f'{v:.3f}' for v in crop) if crop else selection['id']

    shown_entities = [e for e in drawing if not win or visible_in(e, win)]
    framework = frame_linework(drawing, frames, win)
    scoped_entities = [e for e in shown_entities if id(e) not in framework] if framework else shown_entities
    boxes = [b for e in scoped_entities if (b := e.bbox()) and (e.segs or e.arcs or e.circles)]
    view = win or (bounds(boxes, 500) if boxes else [0, 0, 6000, 4500])
    if not crop and not selection['bounds'] and plan_groups.too_large(view):
        original, labels, sources, clipped = preview(shown_entities, view, original_entities)
        plans = sum(s['id'].startswith('plan-') for s in scopes)
        return {**info, 'scopes': scopes, 'scope': scope_id, 'baseScope': selection['id'],
                'bounds': view, 'features': [], 'original': original, 'originalSources': sources, 'needsRegion': True,
                'warnings': [f'这份图里有 {plans} 张平面，请点选要用的那一张。' if plans else
                             '此范围太大。请在原图点击「框选范围」圈出单张平面图后再用协同引擎识别。']
                            + (['原图总览已省略部分线条。'] if clipped else [])}

    # Step 1: Calamansi AI primitive perception
    ai_data = run_ai_inference(path, unit=info['unit'], scope=selection['id'], region=raw_region)
    ai_stats = ai_data.get('stats') or {}

    # Step 2: Minimal Citrange Geometry Kernel (solid walls + HATCH bearing cores + windows/doors/flues + rooms + dashed beams)
    k_res = build_citrange_from_ai(path, UNITS[info['unit']], ai_data, scoped_entities, view)
    features = k_res['features']
    rooms = k_res['rooms']
    openings = k_res['openings']

    add_annotations(features, scoped_entities)          # window heights and sills the designer wrote beside them

    # Step 3: Clementine Room-GNN fills all unnamed rooms & balconies
    clem_summary = enrich_citrange_rooms(features, rooms, openings)

    # Tighten viewport cleanly around constructed geometry if whole model space was open
    struct_pts = [pt for f in features for pt in (f.get('points') or [])]
    if struct_pts and not win:
        xs = [p[0] for p in struct_pts]
        ys = [p[1] for p in struct_pts]
        view = [min(xs) - 900, min(ys) - 900, max(xs) + 900, max(ys) + 900]
    original, labels, sources, clipped = preview([e for e in shown_entities if visible_in(e, view)], view, original_entities)

    warnings = []
    if not rooms:
        warnings.append('协同引擎未能围合出闭合房间，请核对原图的墙线是否完整，或框选单张平面再试。')
    if clipped:
        warnings.append('原图预览已省略部分线条；协同识别已覆盖选定范围内的全部图元。')

    k_stats = k_res['stats']
    return {
        **info,
        'features': features,
        'scopes': scopes,
        'scope': scope_id,
        'baseScope': selection['id'],
        'bounds': view,
        'rooms': rooms,
        'walls': k_res['wall_segs'],
        'wallLayers': ['WALL_AI'],
        'openings': openings,
        'barriers': [],
        'splits': [],
        'original': original,
        'labels': labels,
        'originalSources': sources,
        'warnings': warnings,
        'diagnostics': [],
        'clementineSummary': clem_summary,
        'areaNotes': area_notes(shown_entities if win is None else drawing, scopes, selection, win or view),
        'hybridSummary': {
            'fusionMode': 'citrange-kernel',
            'aiModel': (ai_data.get('model') or 'v17').replace('cad_vector_', ''),
            'aiInferMs': ai_stats.get('infer_ms', 0),
            'kernelStats': k_stats,
        },
    }


def analyze_pure_ai(path, drawing, info, scopes, scope, region=None, *, original_entities=None, frames=()):
    """100% Pure-AI recognition pipeline — completely bypasses rule-based wall/window/room heuristics."""
    raw_region = region
    selection, crop = select_scope(scopes, scope, region)
    win = crop or selection['bounds']
    scope_id = 'region:' + ','.join(f'{v:.3f}' for v in crop) if crop else selection['id']

    shown_entities = [e for e in drawing if not win or visible_in(e, win)]
    framework = frame_linework(drawing, frames, win)
    entities = [e for e in shown_entities if id(e) not in framework] if framework else shown_entities
    boxes = [b for e in entities if (b := e.bbox()) and (e.segs or e.arcs or e.circles)]
    view = win or (bounds(boxes, 500) if boxes else [0, 0, 6000, 4500])

    # Guard against huge multi-sheet model space without a crop region
    vw, vh = view[2] - view[0], view[3] - view[1]
    if not crop and not selection['bounds'] and (vw * vh > 2.5e9 or max(vw, vh) > 65_000):
        original, labels, sources, clipped = preview(shown_entities, view, original_entities)
        return {**info, 'scopes': scopes, 'scope': scope_id, 'baseScope': selection['id'],
                'bounds': view, 'features': [], 'original': original, 'originalSources': sources, 'needsRegion': True,
                'warnings': ['此范围太大。请在原图点击「框选范围」圈出单张平面图后再用纯 AI 识别。']
                            + (['原图总览已省略部分线条。'] if clipped else [])}

    original, labels, sources, clipped = preview(shown_entities, view, original_entities)
    ai_data = run_ai_inference(path, unit=info['unit'], scope=selection['id'], region=raw_region)

    # Zero post-processing: pass raw CADVectorNet predictions straight to the canvas (no HATCH/text/room synthesis)
    features, rooms, ai_summary = build_pure_ai_features(ai_data)

    # Tighten viewport around AI-recognized primitives if model space had stray distant geometry
    struct_pts = [pt for f in features for pt in (f.get('points') or [])]
    if struct_pts and not win:
        xs = [p[0] for p in struct_pts]
        ys = [p[1] for p in struct_pts]
        view = [min(xs) - 900, min(ys) - 900, max(xs) + 900, max(ys) + 900]
        original, labels, sources, clipped = preview([e for e in shown_entities if visible_in(e, view)], view, original_entities)

    warnings = []
    if not ai_summary.get('walls'):
        warnings.append('纯 AI 引擎未在此范围内预测出墙体线段，请检查单位或框选清晰平面图。')
    if clipped:
        warnings.append('原图预览已省略部分线条；纯 AI 识别已覆盖选定范围内的全部图元。')

    openings = [
        {'kind': 'door', 'a': f['points'][0], 'b': f['points'][-1]}
        for f in features
        if f.get('kind') == 'door' and len(f.get('points') or []) >= 2
    ]
    return {
        **info,
        'features': features,
        'scopes': scopes,
        'scope': scope_id,
        'baseScope': selection['id'],
        'bounds': view,
        'rooms': rooms,
        'walls': ai_data.get('wall_segs') or [],
        'wallLayers': ['0'],
        'openings': openings,
        'barriers': [],
        'splits': [],
        'original': original,
        'labels': labels,
        'originalSources': sources,
        'warnings': warnings,
        'diagnostics': [],
        'aiSummary': ai_summary,
    }


def select_scope(scopes, scope, region):
    selection = next((s for s in scopes if s['id'] == (scope or scopes[0]['id'])), None)
    if not selection:
        raise DrawingError('找不到所选图面，请重新选择。')
    if region:
        try:
            region = [float(v) for v in region.split(',')]
        except ValueError:
            raise DrawingError('选取范围的坐标无效。') from None
        if len(region) != 4 or any(not math.isfinite(v) or abs(v)>1e12 for v in region) or any(
                region[i+2]-region[i] < 100 for i in (0,1)):
            raise DrawingError('请框选宽、高至少 100 mm 的范围。')
    return selection, region


def import_preview(drawing, selection, scopes, crop):
    view = crop or selection['bounds']
    if view is None:
        boxes = [b for entity in drawing if (b := entity.bbox()) and (entity.segs or entity.arcs or entity.circles)]
        view = bounds(boxes,400) if boxes else None
    lines, _, sources, _ = preview(drawing,view) if view else ([],[],[],False)
    frames = [scope for scope in scopes if scope['bounds']]
    thumbnails = []
    if len(frames)>1:
        for frame in frames:
            # variants of one flat differ in their furniture, which comes late in the file: show more of them
            edges, _, _, _ = preview(drawing,frame['bounds'],line_limit=5000 if frame['id'].startswith('plan-') else 650)
            if edges:
                thumbnails.append({'id':frame['id'],'lines':edges})
    return {'bounds':view,'original':lines,'originalSources':sources,'thumbnails':thumbnails}


def attach_source_evidence(features, preview_lines, sources):
    # Match traces to visible DXF linework. Synthesized cap or clipped
    # strokes without an original counterpart are omitted from the display.
    def key(points):
        return tuple(sorted(tuple(round(v) for v in p) for p in points))

    by_source = {}
    for points,source in zip(preview_lines,sources):
        by_source.setdefault((key(points),bool(source[6])),points)
    for item in features:
        trace = item.pop('_trace',())
        if item['kind']=='wall' and not item.get('solid') and len(item['points'])==2:
            trace = [(item['points'],False)]
        recorded = list(dict.fromkeys((key(edge),dashed) for edge,dashed in trace))
        hits = [{'points':by_source[entry],'dash':entry[1]} for entry in recorded if entry in by_source]
        if hits:
            item['evidenceLines'] = hits


def frame_linework(drawing, frames, win):
    """ids of the border, margin and title-block linework of every titled frame the window touches."""
    touched = tuple(f for f in frames if win is None or (f[0] <= win[2] and f[2] >= win[0]
                                                         and f[1] <= win[3] and f[3] >= win[1]))
    if not touched:
        return set()
    cache = drawing.__dict__.setdefault('frame_linework', {})
    if touched not in cache:
        around = bounds(touched)
        cache[touched] = sheets.frame_linework([e for e in drawing if visible_in(e, around)], touched)
    return cache[touched]


def analyze_scope(path, drawing, info, scopes, scope, region=None, local_only=False, *, original_entities=None, frames=()):
    selection, region = select_scope(scopes,scope,region)
    win = region or selection['bounds']
    scope = 'region:' + ','.join(f'{v:.3f}' for v in region) if region else selection['id']
    entities = drawing if win is None else [e for e in drawing if visible_in(e, win)]
    # The original-drawing preview keeps the frame; recognition never reads it.
    shown_entities = entities
    framework = frame_linework(drawing, frames, win)
    if framework:
        entities = [e for e in entities if id(e) not in framework]
    sheet_entities = entities
    boundary_entities = [e for e in entities if not e.dash_pattern]
    layers, _ = plan.wall_layers(boundary_entities, None if region else win)
    layers = set(layers) | {e.layer for e in boundary_entities if wall_kind(e.layer)}
    if region:
        # An isolated crop may not contain enough length to score a layer; an
        # explicitly named existing wall layer can still supply geometric faces.
        layers.update(e.layer for e in boundary_entities if plan.WALL_NAME.search(e.layer)
                      and not (plan.NOTWALL.search(e.layer) or plan.REMOVED_WALL.search(e.layer) or plan.FURN.search(e.layer)))
    layers = sorted(layers)
    wall_boxes = [e.bbox() for e in boundary_entities if e.layer in layers and (e.segs or e.arcs)]
    wall_boxes = [b for b in wall_boxes if b]
    marks = []
    pipes = []
    filled = False
    core = None
    analysis_entities = boundary_entities
    if not wall_boxes:
        result = {'walls': [], 'rooms': [], 'unnamed': [], 'problems': [], 'openings': [],
                  'wall_layers': [], 'barriers': [], 'splits': []}
        boxes = [b for e in entities if (b := e.bbox()) and (e.segs or e.arcs or e.circles)]
        view = win or (bounds(boxes, 400) if boxes else [0, 0, 6000, 4500])
    else:
        # A solid fill on any layer may mark load-bearing material; hatch_cores keeps it only where wall faces bound it.
        filled = any(e.typ=='HATCH' for e in drawing)

        def source_core(walls, limits):
            # Use the same precision for the hatch check before and after
            # the room engine returns its wall segments.
            rounded = ([(round(x),round(y)) for x,y in wall] for wall in walls)
            edges = (LineString(edge) for edge in rounded if math.dist(*edge)>5)
            x0,y0,x1,y1 = limits
            outlines = (LineString((a,b)) for e in analysis_entities for a,b in e.segs if math.dist(a,b)>5
                        and max(a[0],b[0])>=x0 and min(a[0],b[0])<=x1 and max(a[1],b[1])>=y0 and min(a[1],b[1])<=y1)
            return hatch_cores(path, UNITS[info['unit']], box(*limits), edges, outlines)

        def filter_openings(openings, walls):
            nonlocal core
            core = None
            if filled and any(inferred_corner(o) for o in openings):
                core = source_core(walls, focus)
                openings = [o for o in openings if not opening_inside_core(o, core)]
            corners = [o for o in openings if o['kind']=='opening' and o.get('end_style')=='corner'
                       and not o.get('sliding') and o.get('drawn_jamb')]
            if not corners:
                return openings
            rounded = [[tuple(round(v) for v in p) for p in wall] for wall in walls]
            shafts = flue_footprints(analysis_entities,rounded,set(layers),box(*focus))
            edges = [shape.boundary for shape,_,_ in shafts]
            rejected = {id(o) for o in corners if any(edge.distance(Point(o['a']))<=1 for edge in edges)}
            return [o for o in openings if id(o) not in rejected]

        focus = bounds(wall_boxes, 1100)
        if win:
            focus = [max(focus[0], win[0]), max(focus[1], win[1]),
                     min(focus[2], win[2]), min(focus[3], win[3])]
        if (focus[2] <= focus[0] or focus[3] <= focus[1]
                or math.prod((int((focus[i+2]-focus[i])//plan.G)+1) for i in (0,1)) > MAX_GRID):
            if local_only:
                return []
            view = win or focus
            original, labels, sources, clipped = preview(shown_entities, view, original_entities)
            return {**info, 'scopes': scopes, 'scope': scope, 'baseScope': selection['id'],
                    'bounds': view, 'features': [], 'original': original, 'originalSources': sources, 'needsRegion': True,
                    'warnings': ['此范围太大。请在原图点击「框选范围」圈出单张平面图，或核对单位。']
                                + (['原图总览已省略部分线条。'] if clipped else [])}
        view = focus
        entities = [e for e in entities if visible_in(e, focus)]
        boundary_entities = [e for e in entities if not e.dash_pattern]
        symbols = outlined_symbols(boundary_entities)
        if symbols:
            boundary_entities = [e for e in boundary_entities if id(e) not in symbols]
        marks = shapes.area_labels(entities, focus)
        wall_source_layers = set(layers) | {e.layer for e in boundary_entities if plan.WALL_NAME.search(e.layer)}
        marker_entities = list(survey_markers(boundary_entities))
        markers = {id(e) for e in marker_entities}
        structural_entities = [e for e in boundary_entities if id(e) not in markers] if markers else boundary_entities
        # A solid fill is never floor. The wall search keeps only paired faces, so a fill's own outline drawn a few
        # mm inside the wall faces can drop out, and the room then floods the fill and the gap around it.
        fill_edges = [edge for fill in (solid_fills(path, UNITS[info['unit']], focus) if filled else ())
                      for ring in (fill.exterior, *fill.interiors) for edge in zip(ring.coords, ring.coords[1:])]
        pipes = list(pipe_candidates(structural_entities, set(layers), marker_entities, box(*focus)))
        while True:
            source = list(without_exposed_edges(structural_entities,pipes)) if pipes else structural_entities
            analysis_entities = list(cropped_walls(source, wall_source_layers, focus)) if region else source
            result = plan.read(analysis_entities, win=tuple(focus), wall_layers_=layers, labels=marks,
                               block=fill_edges, opening_filter=filter_openings)
            if not pipes:
                break
            floors = [(i,Polygon(r['poly'])) for i,r in enumerate(result['rooms']+result['unnamed']) if len(r['poly'])>=3]
            floors = [(i,p) for i,p in floors if p.is_valid]
            supported = [c for c in pipes if containing_floor(c[0],floors) is not None]
            if len(supported)==len(pipes):
                break
            pipes = supported
        guides = (*recess_guides(result,entities,analysis_entities), *alcove_dividers(result,analysis_entities))
        if guides:
            analysis_entities = list(without_recess_guides(analysis_entities,guides))
            result = plan.read(analysis_entities, win=tuple(focus), wall_layers_=layers, labels=marks,
                               block=fill_edges, opening_filter=filter_openings)
        returns = tuple(stepped_wall_faces(result['walls'], analysis_entities, result['openings']))
        if returns:
            result = plan.read(analysis_entities, win=tuple(focus), wall_layers_=layers, labels=marks,
                               close=[face for face,_ in returns], block=fill_edges, opening_filter=filter_openings)
            # Only the drawn face participates in room closure. Its back
            # face extension is inside the adjoining wall, for solids only.
            result['walls'].extend([list(map(list,edge)) for pair in returns for edge in pair])
    ac_shapes = equipment_outlines(entities)
    items, ac_text, bad_contours = room_candidates(result['rooms'] + result['unnamed'], entities, marks, ac_shapes)
    overlap_count = resolve_equipment(items, ac_shapes, ac_text, analysis_entities, set(result['wall_layers']))
    bay_overlap = resolve_bays_and_columns(items, entities, result['walls'])

    # The outer glazing can sit several metres beyond the walls that define
    # the room search. Keep that search unchanged and enlarge only the view.
    exterior_view = [view[0]-4000,view[1]-4000,view[2]+4000,view[3]+4000]
    if win:
        exterior_view = [max(win[0],exterior_view[0]),max(win[1],exterior_view[1]),
                         min(win[2],exterior_view[2]),min(win[3],exterior_view[3])]
    exterior_box = box(*exterior_view)
    exterior_entities = [e for e in sheet_entities if visible_in(e, exterior_view)]
    exterior_boundaries = [e for e in exterior_entities if not e.dash_pattern]
    view_bounds = box(*view)
    wall_layers = set(result['wall_layers'])
    alignments = {}
    def alignment_for(source):
        if source['id'] not in alignments:
            alignments[source['id']] = sheets.align(drawing,selection['bounds'],source['bounds'],wall_layers)
        return alignments[source['id']]

    beam_analysis = None
    if not local_only and not region and selection['role']=='survey' and wall_layers:
        layouts = None
        beam_outlines = None
        def layouts_for(name):
            nonlocal layouts
            if layouts is None:
                layouts = {}
                for reference in (s for s in scopes if s['role']=='plan'):
                    alignment = alignment_for(reference)
                    if not alignment['reliable']:
                        continue
                    planned = analyze_scope(path,drawing,info,scopes,reference['id'],local_only=True,frames=frames)
                    for item in planned:
                        if item.get('name') and item.get('identityKind')=='room' and item.get('kind','room')=='room':
                            shape = translate(Polygon(item['polygon']),*alignment['shift'])
                            layouts.setdefault(item['name'],[]).append(shape)
            return layouts.get(name,())

        for source in (s for s in scopes if s['role']=='area' and s['id']!=selection['id']):
            alignment = alignment_for(source)
            if not alignment['reliable']:
                continue
            source_frame = frame_linework(drawing,frames,source['bounds'])
            source_entities = [e for e in drawing if visible_in(e,source['bounds']) and id(e) not in source_frame]
            source_labels = shapes.area_labels(source_entities,source['bounds'])
            names = plan.room_names(source_entities,source['bounds'])
            dx,dy = alignment['shift']
            shifted = [(name,Point(x+dx,y+dy)) for name,(x,y) in names]
            zones = list(area_zones(source_entities,source_labels,names,(dx,dy)))
            if not zones:
                continue
            if beam_outlines is None:
                beam_analysis = detect_beams(entities, result['walls'])
                beam_outlines = [beam.points for beam in beam_analysis.observed]
            dividers = partition_open_rooms(items,zones,result['walls'],shifted,layouts_for,beam_outlines=beam_outlines)
            if dividers:
                result['splits'].extend([list(seam) for seam in dividers])
                break
    def add_outdoor(shape,evidence,name='露台'):
        nonlocal view_bounds
        at = shape.representative_point()
        items.append(dict(kind='balcony', name=name, identityKind='terrace' if name=='露台' else 'balcony', evidence=evidence,
                          polygon=list(shape.exterior.coords)[:-1], anchor=[at.x,at.y],
                          drawnArea=None, area=shape.area/1e6, perimeter=shape.length/1000))
        view_bounds = view_bounds.union(shape.buffer(350))
    for shape,evidence in terrace_outlines(exterior_boundaries, wall_layers, items):
        if exterior_box.covers(shape):
            add_outdoor(shape,evidence)
    if not local_only and selection['bounds'] and wall_layers:
        sources = [s for s in scopes if s['id']!=selection['id'] and s['role'] in ('survey','area')]
        for source in sources:
            # A guardrail can be an internal void. Only an explicitly annotated
            # area sheet may corroborate a guardrail-only note in this sheet.
            labels = unmatched_labels(exterior_entities,items,guardrails=source['role']=='area')
            if not labels:
                continue
            alignment = alignment_for(source)
            if not alignment['reliable']:
                continue
            reference = analyze_scope(path,drawing,info,scopes,source['id'],local_only=True,frames=frames)
            candidates = [Polygon(r['polygon']) for r in reference
                          if r.get('kind')=='balcony' or (not r.get('kind') and BALCONY.search(r.get('name') or ''))]
            for shape in match_terraces(candidates,alignment['shift'],exterior_boundaries,wall_layers,items,labels,exterior_box):
                add_outdoor(shape,f'原图外侧边界及露台或护栏标注；以相符墙线对齐「{source["title"]}」补齐轮廓')
    for shape,evidence in unlabelled_balconies(exterior_boundaries,wall_layers,items,result['openings']):
        if exterior_box.covers(shape):
            add_outdoor(shape,evidence,'阳台')
    if local_only:
        return items
    windows, window_conflicts = finish_boundaries(items, result, boundary_entities, analysis_entities, view, pipes,
                                                  [e for e in entities if e.dash_pattern])
    if not box(*view).equals(view_bounds):
        view = [max(exterior_view[0],view_bounds.bounds[0]),max(exterior_view[1],view_bounds.bounds[1]),
                min(exterior_view[2],view_bounds.bounds[2]),min(exterior_view[3],view_bounds.bounds[3])]
    warnings = []
    if bay_overlap:
        warnings.append('部分外飘窗台与房间重叠，请核对净面积。')
    if window_conflicts:
        warnings.append(f'有 {window_conflicts} 个空间无法沿窗框内缘形成单一轮廓，请核对净面积。')
    if not wall_boxes:
        warnings.append('找不到足够的墙线。请选择平面图框，或检查 DXF 是否包含双线墙。')
    elif not any(item.get('kind') != 'ac-outdoor' for item in items):
        warnings.append('找到墙线，但没有可量算的房间。请检查开口或未闭合边界。')
    if not info['declaredUnit']:
        warnings.append('DXF 未标注可用单位；面积按手动选择的单位计算。')
    elif info['unit'] != info['declaredUnit']:
        warnings.append('手动单位与 DXF 标注不同，请核对已知尺寸。')
    if overlap_count:
        warnings.append('部分外机位与房间重叠，无法自动扣除，请核对房间轮廓与面积。')
    if bad_contours:
        warnings.append(f'有 {bad_contours} 个不规则房间边界未采用，请核对原图并补画。')
    skipped = dxf.SKIPPED
    if skipped['entities'] or skipped['blocks']:
        warnings.append(f"有 {skipped['entities']} 个图元或 {skipped['blocks']} 个图块无法读取，请核对原图。")
    original, labels, sources, clipped = preview([e for e in shown_entities if visible_in(e, exterior_view)], view, original_entities)
    if clipped:
        warnings.append('原图预览已省略部分线条；识别仍使用选定范围内的全部图元。')
    if filled and wall_layers and (core is None or view!=focus):
        core = source_core(result['walls'], view)
    features = extract(result, items, entities, analysis_entities, core, windows=windows, beam_analysis=beam_analysis)
    attach_source_evidence(features,original,sources)
    supplemented = {'windows': 0, 'doors': 0, 'flues': 0}
    clem_summary = enrich_citrange_rooms(features, items, result.get('openings') or [])
    return {**info, 'features': features, 'scopes': scopes, 'scope': scope, 'baseScope': selection['id'], 'bounds': view, 'rooms': [item for item in items if item.get('kind') not in ('flue','pipe')],
            'walls': result['walls'], 'wallLayers': result['wall_layers'], 'openings': result['openings'],
            'barriers': result['barriers'], 'splits': result['splits'], 'original': original,
            'labels': labels, 'originalSources': sources, 'warnings': warnings, 'diagnostics': result['problems'],
            'clementineSummary': clem_summary}
