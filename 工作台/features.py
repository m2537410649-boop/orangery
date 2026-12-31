"""Extract reviewable structural features, with the evidence used for each."""
from collections import defaultdict
import math
import re

from shapely import set_precision
from shapely.geometry import LineString, Point, Polygon, box

import layers
import model
import plan
import rules
from structure import segments, structural_walls, wall_kind
from window_geometry import capped_frames, curve_ends, curved_frames, glazed_voids, miter_corners, sector, source_runs
from terrace import extend_to_door_thresholds
from solids import bearing_components, partition_between_openings, partition_components, plain_parts, polygons, wall_end_piers, wall_solids
from bearing import WALL_GRID, extend_core, nested_walls
from beam_recognition import detect_beams, pair_beams
from shapely.ops import unary_union
from shapely.strtree import STRtree

KINDS = ('room', 'wall', 'door', 'window', 'beam', 'balcony', 'opening', 'beam-edge', 'ac-outdoor', 'bay-window', 'column', 'wall-load', 'wall-partition', 'flue', 'pipe')
CLOSED = {'room', 'beam', 'balcony', 'ac-outdoor', 'bay-window', 'column', 'flue', 'pipe'}
DOORWAY = (600, 1200)   # a wall gap this wide is a doorway when the sheet draws no door leaves (我判斷的：室內門洞 700-1000，入戶門洞到 1200)
AC_OUTDOOR = re.compile(r'(?:空[调調]外[机機]|空[调調]室外[机機]|外[机機][位座平台]|空[调調][机機][位座]|A[./]?C\s+OUTDOOR|OUTDOOR\s+UNIT)', re.I)
BALCONY = re.compile(r'阳台|陽台|露台|balcony|terrace', re.I)
GLASS = re.compile(r'窗|玻璃|glass|window|chuang', re.I)
INNER_BEAM_LINES = re.compile(r'內線|内线|nei[ _-]*xian',re.I)
NOTE = {
    'height': r'(?:窗高|门高|門高|梁高|(?<![A-Z])(?:CH|DH|BH))',
    'sill': r'(?:窗台高|窗臺高|离地|離地|(?<![A-Z])LD)',
    'width': r'(?:窗宽|窗寬|门宽|門寬|梁宽|梁寬|(?<![A-Z])(?:CW|DW|BW))',
    'depth': r'(?:窗台深|窗臺深)',
}
NUM = r'\s*[:：=]\s*(\d+(?:\.\d+)?)\s*(mm|cm|m|毫米|厘米|米)?'


def middle(line):
    return tuple((a+b)/2 for a, b in zip(*line))


def feature(kind, points, evidence, *, name='', anchor=None, **fields):
    return dict(kind=kind, points=points, evidence=evidence, name=name or '',
                anchor=anchor if anchor is not None else middle(points), **fields)


def spanning_beams(entities,walls,occupied):
    """Find a pair of inner lines spanning between two transverse wall faces."""
    by_layer = defaultdict(list)
    for e in entities:
        if (e.typ=='LINE' and not e.blk and INNER_BEAM_LINES.search(e.layer)
                and not layers.BEAM.search(e.layer)):
            by_layer[e.layer].extend(e.segs)
    if not by_layer:
        return
    edges = [LineString(s) for s in walls if math.dist(*s)>=60]
    tree = STRtree(edges)
    for layer,runs in by_layer.items():
        for shape, ends, note in pair_beams(runs, walls):
            if shape.intersection(occupied).area>.15*shape.area:
                continue
            narrow, wide = sorted(math.dist(end.coords[0],end.coords[-1]) for end in ends)
            # Generic inner lines also draw narrow thresholds. Leave those to
            # the explicit beam-layer and opening rules.
            if not (200<=narrow<=wide<=rules.WALL_T[1] and shape.area>=2.5*wide**2):
                continue
            # Each end must lie across a structural face, not just touch one point.
            caps = [unary_union([edges[i] for i in tree.query(end.buffer(2))]).buffer(2) for end in ends]
            if not all(end.difference(cap).length<=3 for end,cap in zip(ends,caps)):
                continue
            at = shape.representative_point()
            yield feature('beam',list(shape.exterior.coords)[:-1],
                          f'两条内线跨接两端墙面，推定为梁：{layer}；高度待核'+note,anchor=(at.x,at.y))


def _noted_item(items, types, point, width):
    """The opening or beam a size note belongs to: the only one nearby as wide as the note says, else the one right
    beside the text. None when two would do."""
    rows = []
    for f in items:
        if f['kind'] not in types:
            continue
        shape = (Polygon if len(f['points']) > 2 else LineString)(f['points'])
        box_ = shape.minimum_rotated_rectangle
        ring = list(box_.exterior.coords if box_.geom_type == 'Polygon' else box_.coords)
        rows.append((min(shape.distance(Point(point)), math.dist(f['anchor'], point)),
                     max(math.dist(a, b) for a, b in zip(ring, ring[1:])), f))
    fits = [r for r in rows if width and abs(r[1]-width) <= 60 and r[0] <= 1500]
    near = sorted(fits or [r for r in rows if r[0] <= 550], key=lambda r: r[0])
    if not near or len(near) > 1 and near[1][0]-near[0][0] < 225:
        return None
    return near[0][2]


def add_annotations(items, entities):
    """Keep raw text; only report vertical dimensions whose meaning and link are explicit."""
    structural = [f for f in items if f['kind'] in ('door', 'window', 'beam')]
    for ent in entities:
        if not ent.text or not ent.pts or len(ent.text) > 250:
            continue
        text = re.sub(r'\\P|\n', ' ', ent.text).strip()
        # H alone can be a soffit elevation rather than a beam height.
        values = {}
        for name, key in NOTE.items():
            hit = re.search(key + NUM, text, re.I)
            if hit:
                num = float(hit[1]) * {'cm': 10, '厘米': 10, 'm': 1000, '米': 1000}.get((hit[2] or '').lower(), 1)
                if 0 <= num <= 50_000 and (hit[2] or float(hit[1]).is_integer() and num >= 20):
                    values[name] = num
        if not values and not re.search(r'(?<![A-Z])[HWDS]\s*[:：=]\s*\d', text, re.I):
            continue
        types = set()
        if re.search(r'窗|(?<![A-Z])(?:CH|CW|LD)\s*[:：=]', text, re.I) or GLASS.search(ent.layer):
            types.add('window')
        if re.search(r'梁|(?<![A-Z])(?:BH|BW)\s*[:：=]', text, re.I) or layers.BEAM.search(ent.layer):
            types.add('beam')
        if re.search(r'门高|門高|门宽|門寬|(?<![A-Z])(?:DH|DW)\s*[:：=]', text, re.I) or layers.DOOR.search(ent.layer):
            types.add('door')
        point = ent.mid or ent.pts[0]
        f = _noted_item(structural, types, point, values.get('width'))
        if f is None:
            continue
        f.setdefault('notes', []).append(text)
        dims = f.setdefault('annotations', {})
        for name, value in values.items():
            if name not in dims:
                dims[name] = value
            elif dims[name] != value:
                dims[name] = None


def crossed_boxes(walls):
    """Bounds of every axis rectangle among the wall lines that carries both corner-to-corner diagonals."""
    diagonals = {}
    straight = set()
    for a,b in walls:
        a,b = sorted((tuple(round(v) for v in a),tuple(round(v) for v in b)))
        if abs(a[0]-b[0])>=50 and abs(a[1]-b[1])>=50:
            key = (a[0],min(a[1],b[1]),b[0],max(a[1],b[1]))
            key = next((k for k in diagonals if all(abs(u-v)<=2 for u,v in zip(k,key))),key)   # the two diagonals may round 1 mm apart
            diagonals.setdefault(key,set()).add(b[1]>a[1])
        else:
            straight.add((a,b))
    found = []
    for (x0,y0,x1,y1),directions in diagonals.items():
        sides = [((x0,y0),(x1,y0)),((x0,y1),(x1,y1)),((x0,y0),(x0,y1)),((x1,y0),(x1,y1))]
        drawn = lambda side: any(all(abs(p[i]-q[i])<=2 for p,q in zip(side,line) for i in (0,1)) for line in straight)
        if len(directions)==2 and all(drawn(side) for side in sides):
            found.append((x0,y0,x1,y1))
    return found


def find_windows(result, entities, glazing=(), curves=()):
    """glazing: dashed lines; a frame's glass rails are often dashed (only the outer frame lines solid).
    curves: curved_frames of the same lines; a straight frame may run on into a curved one."""
    glass = model.inferred_glass(result)
    outlines = model._labelled_outlines([e for e in entities if GLASS.search(e.layer) or e.text])
    bounds = [window['box'] for window in model._windows(entities+glass, result['rooms'], result['walls'], excluded=outlines)]
    runs = list(source_runs([*entities,*glazing], dashed=True))
    for candidate in capped_frames(runs,result['walls'],curve_ends(curves)):
        frame = box(*candidate)
        matches = [i for i,b in enumerate(bounds) if box(*b).intersection(frame).area >= .95*box(*b).area
                   and box(*b).intersection(frame).area > 1]
        if len(matches)==1:
            bounds[matches[0]]=candidate
        elif not matches and all(frame.intersection(box(*b)).area <= .1*frame.area for b in bounds):
            bounds.append(candidate)
    pieces=[]
    for x0,y0,x1,y1 in bounds:
        x, y = (x0+x1)/2, (y0+y1)/2
        line = [(x0,y), (x1,y)] if x1-x0 >= y1-y0 else [(x,y0), (x,y1)]
        depth = min(x1-x0,y1-y0)
        points = [(x0,y0),(x1,y0),(x1,y1),(x0,y1)] if depth > 0 else line
        pieces.append(feature('window', points, '与墙端相接的窗框或玻璃线',
                              anchor=(x,y), solid=depth > 0, frameDepth=depth or None))
    solid = [f for f in pieces if f['solid']]
    points = [f['points'] for f in solid]
    miter_corners(points,runs)
    for f,outline in zip(solid,points):
        if outline is not f['points']:
            at = Polygon(outline).representative_point()
            f.update(points=outline, anchor=(at.x,at.y), evidence=f['evidence']+'；按相接原图框线收口')
    for kind,x,y,r0,r1,start,sweep in curves:
        if kind=='window':
            shape = sector(x,y,r0,r1,start,sweep)
            at = shape.representative_point()
            pieces.append(feature('window', [(round(px,1),round(py,1)) for px,py in shape.exterior.coords[:-1]],
                                  '同心圆弧窗框与玻璃线', anchor=(at.x,at.y), solid=True, frameDepth=round(r1-r0), curved=True))
    return pieces


def fit_to_curves(rooms, curves, reach=3*plan.G):
    """The room search is a 20 mm raster: along a curved frame or wall its edge steps. Fill the steps out to the
    curve's face on the room's side and take the frame or wall itself out."""
    for r in rooms:
        if space_kind(r) not in ('room','balcony') or len(r['polygon'])<3:
            continue
        floor = Polygon(r['polygon'])
        if not floor.is_valid:
            continue
        changed = False
        for _,x,y,r0,r1,start,sweep in curves:
            band = sector(x,y,r0,r1,start,sweep)
            if floor.distance(band)>reach:
                continue
            inner = sector(x,y,max(r0-4*reach,1),r0,start,sweep)
            outer = sector(x,y,r1,r1+4*reach,start,sweep)
            near = floor.buffer(reach)
            side = inner if floor.intersection(inner).area>=floor.intersection(outer).area else outer
            if floor.intersection(side).area<1:
                continue
            strip = sector(x,y,max(r0-reach,1),r0,start,sweep) if side is inner else sector(x,y,r1,r1+reach,start,sweep)
            fitted = floor.union(strip.intersection(near)).difference(band)
            parts = sorted(getattr(fitted,'geoms',[fitted]),key=lambda g:-g.area)
            if parts and parts[0].geom_type=='Polygon' and not parts[0].interiors and parts[0].area>=.9*floor.area:
                floor = parts[0].simplify(.5)
                changed = True
        if changed:
            at = Point(r['anchor'])
            if not floor.contains(at):
                at = floor.representative_point()
            r.update(polygon=[(round(px,1),round(py,1)) for px,py in floor.exterior.coords[:-1]], anchor=[at.x,at.y],
                     area=round(floor.area/1e6,2), perimeter=round(floor.length/1000,2))


def space_kind(room):
    name = room['name'] or ''
    return room.get('kind') or ('ac-outdoor' if AC_OUTDOOR.search(name) else 'balcony' if BALCONY.search(name) else 'room')


def space_evidence(room):
    return room.get('evidence') or ('墙线及开口形成的闭合区域' +
                                   ('；名称来自图面文字' if room['name'] else '；未找到房名'))


def clip_floor_at_windows(rooms, windows):
    """Remove the part of each frame actually inside a floor along its boundary.

    A centreline can close the room search, but the resulting rim inside the
    physical window is not floor. An interior frame cannot establish a floor edge.
    """
    frames = [Polygon(w['points']) for w in windows if w.get('solid')]
    if not frames:
        return 0
    index = STRtree(frames)
    # Window coordinates are rounded to whole mm; don't turn edge rounding
    # into a new notch along an already correctly drawn boundary.
    inner = [frame.buffer(-1) for frame in frames]
    conflicts = 0
    for r in rooms:
        if space_kind(r) not in ('room', 'balcony'):
            continue
        floor = Polygon(r['polygon'])
        cuts = [frames[i] for i in index.query(floor, predicate='intersects')
                if floor.boundary.intersects(frames[i]) and floor.intersection(inner[i]).area > 1]
        if not cuts:
            continue
        clipped = floor.difference(unary_union(cuts))
        # A space has one editable outline. Leave a conflicting cut for
        # review rather than throwing away a detached floor or cutting a hole.
        if clipped.geom_type != 'Polygon' or clipped.is_empty or clipped.interiors:
            conflicts += 1
            continue
        clipped = clipped.simplify(0)
        at = Point(r['anchor'])
        if not clipped.contains(at):
            at = clipped.representative_point()
        r.update(polygon=list(clipped.exterior.coords)[:-1], anchor=[at.x, at.y],
                 area=round(clipped.area/1e6, 2), perimeter=round(clipped.length/1000, 2),
                 evidence=space_evidence(r)+'；沿窗框内缘计算面积')
    return conflicts


def line_parts(shape):
    return (shape,) if shape.geom_type=='LineString' else (
        part for part in getattr(shape,'geoms',()) if part.geom_type=='LineString')


def swing_at_window(span, full_gap, clear_gap, frames):
    """Use the exact jamb-to-window span of a shared opening when the swing agrees."""
    for part in line_parts(full_gap.difference(frames)):
        if part.length < DOORWAY[0] or not part.buffer(.01).covers(clear_gap):
            continue
        # The padded clearance test keeps false gaps away from the window.
        # Measure against the unpadded frame, using the swing only to confirm
        # the door. A displaced hinge must not tilt its wall opening.
        if part.hausdorff_distance(LineString(span)) <= 50:
            ends = [part.coords[0],part.coords[-1]]
            return ends if math.dist(span[0],ends[0]) <= math.dist(span[0],ends[-1]) else ends[::-1]
    return None


def extract(result, rooms, entities, wall_entities=None, core=None, *, windows, beam_analysis=None):
    out = []
    for r in rooms:
        name = r['name'] or ''
        kind = space_kind(r)
        out.append(feature(kind, r['polygon'], space_evidence(r),
                           name=name, anchor=r['anchor'], drawnArea=r['drawnArea'], bayDepth=r.get('bayDepth'), identityKind=r.get('identityKind',kind)))
    wall_entities = entities if wall_entities is None else wall_entities
    wall_faces = [feature(kind, line, evidence, identityKind=identity,
                          **({'wallBasis':'marked'} if kind=='wall-partition' else {}))
                  for kind, line, evidence, identity in structural_walls(result['walls'], wall_entities)]
    out.extend(windows)
    # A short exterior wall layer may fail the room engine's layer scoring.
    # Its lines are eligible only as a counterpart to an already recognized wall face.
    extra_faces, edge_faces, raw_wall_lines = [], [], []
    chosen = set(result['wall_layers'])
    for ent in wall_entities:
        if ((ent.layer not in chosen and not layers.WALL.search(ent.layer))
                or layers.NOT_WALL.search(ent.layer) or layers.REMOVED_WALL.search(ent.layer)
                or layers.STRUCT_FURN.search(ent.layer)):
            continue
        kind = wall_kind(ent.layer) or wall_kind(ent.blk or '') or 'wall'
        for a,b in segments(ent):
            if math.dist(a,b)<5:
                continue
            if ent.layer in chosen and kind=='wall':
                points = [tuple(round(v,2) for v in p) for p in (a,b)]
                raw_wall_lines.append(LineString(points))
                edge_faces.append({'kind':kind,'points':[a,b]})
            if ent.layer not in chosen and math.dist(a,b)>=100:
                extra_faces.append({'kind':kind,'points':[a,b],'supplemental':True})
    # The two ends of a window frame are where the wall stops. When the jamb is drawn on a non-wall layer (or not at
    # all), the wall end beside the window has no face on that side and its corner stayed empty (2026-11-15).
    for a, b in result.get('window_jambs', []):
        extra_faces.append({'kind':'wall','points':[tuple(a),tuple(b)],'supplemental':True,'jamb':True})
    solid_faces = []
    ducts = [Polygon(r['polygon']) for r in rooms if r.get('kind') in ('flue','pipe')]
    duct_area = unary_union(ducts) if ducts else Polygon()
    if core is not None and not duct_area.is_empty:
        core = core.difference(duct_area.buffer(1.5), grid_size=WALL_GRID)
    blocking = [[o['a'],o['b']] for o in result['openings'] if o['kind']=='door' or o.get('sliding')]
    filled = extend_core(core, [*wall_faces,*edge_faces,*extra_faces], windows, rooms, blocking) if core is not None else Polygon()
    nested = nested_walls(raw_wall_lines, rooms, windows, filled, blocking)
    door_lines = [LineString(p) for p in blocking]
    # A closed rectangle drawn with both its diagonals is a marked object (a shaft, a void, a tall cabinet), never a
    # wall: its long sides are a wall's thickness apart and were filled as one (2026-11-15).
    crossed = crossed_boxes([seg for ent in wall_entities if ent.layer in chosen and ent.typ in ('LINE','LWPOLYLINE','POLYLINE')
                             for seg in segments(ent)])   # the room engine's wall list keeps no slanted lines
    def box_side(face):
        (ax,ay),(bx,by) = face['points']
        return any(all(min(abs(x-x0),abs(x-x1))<=2 and min(abs(y-y0),abs(y-y1))<=2 for x,y in ((ax,ay),(bx,by)))
                   and (abs(ax-bx)<=2 or abs(ay-by)<=2) for x0,y0,x1,y1 in crossed)
    wall_faces = [f for f in wall_faces if not box_side(f)]
    voids = list(glazed_voids(windows,list(source_runs(wall_entities))))
    bands = [(kind,shape,thickness,corner)
             for kind,shape,_,thickness,corner in
             wall_solids(wall_faces, windows, rooms, extra_faces,door_lines,voids=voids)]
    # A curved wall: two solid concentric arcs a wall's thickness apart, unmarked like any paired band.
    bands += [('wall-partition',sector(x,y,r0,r1,start,sweep),round(r1-r0),False)
              for kind,x,y,r0,r1,start,sweep in curved_frames(entities) if kind=='wall']
    if not filled.is_empty or not nested.is_empty:
        bands = [(k,set_precision(p,WALL_GRID),t,c) for k,p,t,c in bands]
    explicit = unary_union([p for k,p,_,_ in bands if k!='wall-partition'])
    hatch_bearing = unary_union([set_precision(filled,WALL_GRID),set_precision(nested,WALL_GRID)]).difference(explicit)
    marked = unary_union([p for k,p,_,_ in bands if k=='wall-load'])
    guards = [Polygon(r['polygon']) for r in rooms] + [Polygon(w['points']) for w in windows if w.get('solid')]
    guards += [p for k,p,_,_ in bands if k in ('wall','wall-partition-marked')]
    bearing_source = hatch_bearing.union(marked)
    if ducts:
        bearing_source = bearing_source.difference(duct_area,grid_size=WALL_GRID)
    if voids:
        bearing_source = bearing_source.difference(unary_union(voids),grid_size=WALL_GRID)
    bearing_parts = list(bearing_components(bearing_source,[*guards,*voids],door_lines))
    bearing = unary_union(bearing_parts)
    partition_bands = [row for row in bands if row[0] in ('wall-partition','wall-partition-marked')]
    protected = [Polygon(r['polygon']) for r in rooms] + [Polygon(w['points']) for w in windows if w.get('solid')]
    protected += [p for k,p,_,_ in bands if k=='wall'] + voids
    clear_spans = [LineString([o['a'],o['b']]) for o in result['openings']
                   if plan.opening_is_clear(o,result['walls'],use_jamb=True)]
    piers = list(partition_between_openings(wall_faces,partition_bands,[*protected,bearing],
                                            clear_spans,WALL_GRID))
    piers += list(wall_end_piers(wall_faces,[*partition_bands,*piers],[*protected,bearing],
                                 door_lines,WALL_GRID))
    partitions = partition_components([*partition_bands,*piers],bearing,protected,door_lines,WALL_GRID)
    for part,thickness,corner,labelled in partitions:
        evidence = '原图有明确非承重标记的墙体' if labelled else '原图两侧墙面配对，无承重标记'
        if corner:
            evidence += '；同类墙段与有原图边界支持的接合处已合并'
        at = part.representative_point()
        holes = [list(ring.coords)[:-1] for ring in part.interiors]
        solid_faces.append(part)
        out.append(feature('wall-partition',list(part.exterior.coords)[:-1],evidence,
                           anchor=(at.x,at.y),solid=True,thickness=thickness,identityKind='partition-body',
                           wallBasis='marked' if labelled else 'inferred',
                           **({'holes':holes} if holes else {})))
    for source_kind, shape, thickness, corner in bands:
        if source_kind!='wall':
            continue
        if ducts:
            shape = shape.difference(duct_area,grid_size=WALL_GRID)
        evidence = '原图两侧墙面配对；归入非承重墙'
        if corner:
            evidence='原图外侧墙线及相接墙体所围出的转角；'+evidence
        parts = sorted(plain_parts(shape), key=lambda part:-part.area)
        for i,part in enumerate(parts):
            if part.area<1:
                continue
            at = part.representative_point()
            solid_faces.append(part)
            out.append(feature('wall-partition', list(part.exterior.coords)[:-1], evidence,
                               anchor=(at.x,at.y), solid=True, thickness=thickness if part.equals(shape) else None,
                               identityKind='partition-body', wallBasis='inferred'))
    if not bearing.is_empty:
        # A room never covers load-bearing material; where its edge stopped short of the wall face, trim it back.
        for f in out:
            if f['kind'] not in ('room','balcony') or len(f['points'])<3:
                continue
            floor = Polygon(f['points'])
            if not floor.is_valid or floor.intersection(bearing).area<1:
                continue
            trimmed = floor.difference(bearing,grid_size=WALL_GRID)
            parts = sorted(polygons(trimmed),key=lambda p:-p.area)
            if parts and parts[0].area>=.95*floor.area and not parts[0].interiors:
                f['points'] = list(parts[0].exterior.coords)[:-1]
        for part in sorted(bearing_parts,key=lambda p:(p.bounds,p.area)):
            if part.area<1:
                continue
            at = part.representative_point()
            evidence = ('原图有明确承重标记的墙体' if part.intersection(marked).area>.99*part.area else
                        '原图实心填充的承重核心及有墙边线支持的窄带' if part.intersection(filled).area>1 else
                        '原图两道紧邻的封闭墙线；内侧核心及外缘窄带')
            widths = {t for k,p,t,c in bands if k=='wall-load' and t and p.intersection(part).area>1}
            holes = [list(ring.coords)[:-1] for ring in part.interiors]
            solid_faces.append(part)
            out.append(feature('wall-load', list(part.exterior.coords)[:-1], evidence,
                               anchor=(at.x,at.y), solid=True, identityKind='bearing-body',
                               thickness=next(iter(widths)) if len(widths)==1 and part.difference(marked).area<1 else None,
                               **({'holes':holes} if holes else {})))
    solid_faces.extend(ducts)
    if solid_faces:
        solids = STRtree(solid_faces)
        for f in wall_faces:
            segment = LineString(f['points'])
            nearby = [solid_faces[i] for i in solids.query(segment.buffer(3), predicate='intersects')]
            if nearby:
                covered = unary_union(nearby).buffer(3).intersection(segment).length
                f['referenceFace'] = covered >= .92 * segment.length
    if beam_analysis is None:
        beam_analysis = detect_beams(entities, result['walls'])
    found_beams = []
    for beam in beam_analysis.for_drawing:
        at = beam.shape.representative_point()
        found_beams.append(feature('beam', beam.points, beam.evidence, anchor=(at.x, at.y),
                                   **({'dashed':True} if beam.dashed else {}),
                                   **({'_trace':beam.traced_edges} if beam.traced_edges else {})))
    silhouettes = [Polygon(f['points']) for f in [*found_beams,*windows] if len(f['points'])>=3]
    solid_entities = [e for e in entities if not e.dash_pattern]
    inferred_beams = list(spanning_beams(solid_entities,result['walls'],unary_union([*solid_faces,*silhouettes])))
    beam_projection = unary_union([Polygon(f['points']).buffer(2) for f in [*found_beams,*inferred_beams]])
    span_list = list(plan.door_spans(solid_entities))
    # A sheet with no door leaf anywhere (a survey, a structure plan) still has its doors: they are the wall gaps.
    # A wall gap of door width needs support at both ends; a wider connection
    # between rooms can be an area boundary without being a displayed opening.
    # On a sheet that does draw door leaves, a gap
    # without one was left open on purpose (使用者的修正檔 2026-11-15: 11 個牆洞全改成門；門洞寬度上限我判斷的).
    # (An arc of door size can be something else -- the rounded corner of a terrace -- so what counts is a leaf at an opening.)
    no_leaves = not any(o['kind']=='door' or o.get('sliding') or any(
        math.dist(middle((o['a'],o['b'])),middle(span))<200 and abs(math.dist(o['a'],o['b'])-math.dist(*span))<175
        for span in span_list) for o in result['openings'])
    floors = [(Polygon(r['polygon']),r.get('kind') or ('balcony' if BALCONY.search(r.get('name') or '') else 'room'))
              for r in rooms if len(r['polygon'])>=3]
    def floor_sides(opening, width):
        (ax,ay),(bx,by) = opening['a'],opening['b']
        nx,ny = -(by-ay)/width,(bx-ax)/width
        sides = []
        for sign in (1,-1):
            at = Point((ax+bx)/2+sign*nx*400,(ay+by)/2+sign*ny*400)
            sides.append(next((kind for shape,kind in floors if shape.contains(at)),'outside'))
        return sides
    def doorway(opening, width, sides):
        if not no_leaves or width<DOORWAY[0]:
            return None
        if (opening.get('end_style')=='corner' and not opening.get('outside')
                and not (opening.get('drawn_jamb') and opening.get('aligned_return'))):
            return None
        if width<=DOORWAY[1]:
            return '门洞宽度的墙洞；这张图没有画门扇'
        if 'room' in sides and (set(sides)&{'balcony','outside'}):
            return '通往阳台、露台或户外的墙洞；这张图没有画门扇'
        return None
    placed = []
    window_frames = [Polygon(w['points']) for w in windows if len(w['points'])>=3]
    glazing = unary_union([frame.buffer(5) for frame in window_frames])
    frames = unary_union(window_frames)
    pieces = []
    for opening in result['openings']:
        if not plan.opening_is_clear(opening, result['walls'],use_jamb=True):
            continue
        if any(math.dist(middle([opening['a'], opening['b']]), w['anchor']) < 150 for w in windows):
            continue
        # A window can fill part of a wall gap (a door-and-window unit): what is left of the gap is the door.
        full_gap = LineString([opening['a'],opening['b']])
        for part in line_parts(full_gap.difference(glazing)):
            if part.length>=DOORWAY[0] and part.length<math.dist(opening['a'],opening['b'])-1:
                a,b = part.coords[0],part.coords[-1]
                pieces.append({**opening,'a':[round(v,1) for v in a],'b':[round(v,1) for v in b],
                               'width':round(part.length),'windowGap':(full_gap,part)})
            elif part.length>=math.dist(opening['a'],opening['b'])-1:
                pieces.append(opening)
    for opening in pieces:
        line = [opening['a'], opening['b']]
        center = middle(line)
        width = math.dist(*line)
        # The room engine can pair the same two wall ends twice, a few mm apart.
        if any(math.dist(center,c)<=100 and abs(math.dist(*line)-w)<=100 for c,w in placed):
            continue
        placed.append((center,math.dist(*line)))
        matching = [(math.dist(center, middle(span)), span) for span in span_list
                    if math.dist(center, middle(span)) < 200 and abs(math.dist(*line)-math.dist(*span)) < 175]
        if matching or opening.get('sliding') or opening['kind'] == 'door':
            evidence = '推拉门框与门扇' if opening.get('sliding') else '墙洞与门扇弧线'
            if matching:
                span = min(matching, key=lambda item: item[0])[1]
                span_list.remove(span)
                fitted = (swing_at_window(span,*opening['windowGap'],frames)
                          if 'windowGap' in opening and not opening.get('sliding') else None)
                if fitted is not None:
                    evidence = '门弧识别门扇；按墙端与相接窗框量测门洞'
                line = [[round(value, 3) for value in p] for p in (fitted or span)]
            out.append(feature('door', line, evidence))
        else:
            corner = opening.get('end_style')=='corner'
            if corner and not (opening.get('drawn_jamb') and opening.get('aligned_return')):
                continue
            under_beam = LineString(line).intersection(beam_projection).length>=.9*width
            if under_beam and (corner or width>DOORWAY[1] or opening.get('drawn_jambs',0)<2):
                if not corner:
                    out.append(feature('opening', line, '两侧墙端形成开口；上方有梁，未找到门扇符号'))
                continue
            sides = floor_sides(opening,width) if width>DOORWAY[1] else ()
            if evidence:=doorway(opening,width,sides):
                out.append(feature('door', line, evidence))
            elif no_leaves and sides==['room','room']:
                continue
            else:
                out.append(feature('opening', line, '有墙洞，但没有足够的门窗符号'))
    for a, b in span_list:
        if any(math.dist(middle((a,b)), f['anchor']) < 200 for f in out if f['kind'] in ('door', 'window')):
            continue
        # A standalone symbol needs a nearby wall at both ends to distinguish it from a legend.
        def near(p):
            return any(Point(p).distance(LineString(s)) < 180 for s in result['walls'])
        if near(a) and near(b):
            line = [[round(value, 3) for value in p] for p in (a,b)]
            out.append(feature('door', line, '贴合墙端的门扇与门弧'))
    out.extend(found_beams+inferred_beams)
    extend_to_door_thresholds(rooms,out,result['walls'])
    add_annotations(out, entities)
    counts = defaultdict(int)
    for f in out:
        identity_kind = f.pop('identityKind', f['kind'])
        counts[identity_kind] += 1
        f['id'] = f"{identity_kind}-{counts[identity_kind]}"
    return out
