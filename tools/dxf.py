"""Read a DXF saved from AutoCAD into entity records, without AutoCAD. The one DXF reader for drawing and takeoff.

    import dxf; D = dxf.load('参考图纸/x.dxf')     # cad.load('x.dxf') also lands here
    for e in D: ...                                # D is a list of cad.Ent (D.ents is the same list)
    D.inserts                                      # every block instance, nested ones too (id, name, x, y, rot, sx, sy, layer, parent, attribs)
    D.in_win(win), D.texts(win)

What each record carries (cad.Ent):
- loose entities: their own handle and color, inst = -1
- a model-space INSERT: one record typ 'INSERT' with its handle, block name and insertion point (inst = -1)
- lines inside blocks (nested ones too, up to MAX_DEPTH): handle '-' (cannot be edited by handle), color 'BL',
  inst = id of the innermost block instance (lines of one symbol share it: counting symbols), blk = its block name.
  Things drawn on layer 0 inside a block take the insert's layer (AutoCAD's rule).
- block attributes (ATTRIB) are texts like any other; text is cleaned of MTEXT formatting, %%c -> Φ etc.
Merged 2026-10-27 from tools/dxf.py (drawing) and 工程量/qto/load.py (takeoff: nested blocks, attributes, cache).
Big files are cached as pickles in out/cache/ (re-read when the file changes).
"""
import hashlib, logging, math, os, pickle, re, sys
import ezdxf
import cad

logging.getLogger('ezdxf').setLevel(logging.ERROR)
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.environ.get('CAD_CACHE_DIR') or os.path.join(ROOT, 'out', 'cache')
CACHE_MIN = 2_000_000           # files this big (bytes) are cached: re-reading a whole set takes ~10 s
VERSION = 'v7'                  # cached entities now include the resolved DXF stroke style
MAX_DEPTH = 6                   # nested blocks deeper than this are not expanded
SKIP_IN_BLOCK = ('HATCH', 'SOLID', 'POINT', 'VIEWPORT', 'WIPEOUT', 'IMAGE', 'ATTDEF')
FMT = re.compile(r'\\[fFCcHhWwQqAaTpLlOoKk][^;\\]*;?')


class Insert:
    __slots__ = ('id', 'name', 'x', 'y', 'rot', 'sx', 'sy', 'layer', 'parent', 'attribs')

    def __init__(self, **k):
        for a in self.__slots__: setattr(self, a, k.get(a))


class Drawing(list):
    """the entity list of one DXF, plus its block instances"""

    def __init__(self, path=None):
        super().__init__(); self.path, self.inserts = path, []

    @property
    def ents(self): return self

    def in_win(self, win, ents=None):
        x0, y0, x1, y1 = win
        return [e for e in (self if ents is None else ents) if e.pts and x0 <= e.pts[0][0] <= x1 and y0 <= e.pts[0][1] <= y1]

    def texts(self, win=None):
        return [e for e in (self if win is None else self.in_win(win)) if e.text]


def _arc(e):
    """ARC in WCS (start/end swapped when the arc is mirrored, extrusion -Z)"""
    c = e.dxf.center; r = e.dxf.radius
    ocs = e.ocs()
    p0 = ocs.to_wcs((c.x + r * math.cos(math.radians(e.dxf.start_angle)), c.y + r * math.sin(math.radians(e.dxf.start_angle)), c.z))
    p1 = ocs.to_wcs((c.x + r * math.cos(math.radians(e.dxf.end_angle)), c.y + r * math.sin(math.radians(e.dxf.end_angle)), c.z))
    cw = ocs.to_wcs(c)
    if e.dxf.extrusion.z < 0: p0, p1 = p1, p0
    return (cw.x, cw.y, r, math.atan2(p0.y - cw.y, p0.x - cw.x) % (2 * math.pi), math.atan2(p1.y - cw.y, p1.x - cw.x) % (2 * math.pi))


def clean(s):
    """MTEXT formatting off; %%c %%p %%d -> Φ ± °"""
    s = FMT.sub('', s or '').replace('\\P', '\n').replace('{', '').replace('}', '')
    return s.replace('%%c', 'Φ').replace('%%C', 'Φ').replace('%%p', '±').replace('%%d', '°')


def _tw(s, h):
    """drawn width of one line of text: a CJK character is about 0.92 h wide, the others 0.72 h (measured 2026-10-18)"""
    return sum(0.92 * h if ord(ch) > 127 else 0.72 * h for ch in s)


def _text_mid(e, t, p):
    """the middle of a text as drawn. p = its insertion point (WCS). TEXT / ATTRIB start at the left end of the baseline;
    an MTEXT hangs from its attachment point (1-9: top / middle / bottom x left / centre / right) -- 国瑞府's room names are
    attached top-right, so the old 'insertion point + half a width' was 400 mm off to the right (2026-11-10)"""
    if t == 'MTEXT':
        h = e.dxf.char_height; L = e.plain_text().split('\n')
        w = max(_tw(l, h) for l in L); H = h * (1 + (len(L) - 1) * 1.667 * (e.dxf.get('line_spacing_factor', 1) or 1))
        a = e.dxf.get('attachment_point', 1) - 1
        dx, dy = (w / 2, 0, -w / 2)[a % 3], (-H / 2, 0, H / 2)[a // 3]
        d = e.dxf.get('text_direction'); rot = math.atan2(d.y, d.x) if d is not None else math.radians(e.dxf.get('rotation', 0) or 0)
    else:
        h = e.dxf.height; dx, dy = _tw(e.dxf.text, h) * (e.dxf.get('width', 1) or 1) / 2, h / 2
        rot = math.radians(e.dxf.get('rotation', 0) or 0)
    c, s = math.cos(rot), math.sin(rot)
    return (p.x + dx * c - dy * s, p.y + dx * s + dy * c)


# What the last load() could not read: {'entities': n, 'by_type': {type: n}, 'blocks': n of INSERTs whose contents failed, 'first': 'type: message'}
SKIPPED = {'entities': 0, 'by_type': {}, 'blocks': 0, 'first': ''}


def _skip(S, e, err):
    S['entities'] += 1; S['by_type'][e.dxftype()] = S['by_type'].get(e.dxftype(), 0) + 1
    try: h = e.dxf.handle
    except Exception: h = '?'
    S['first'] = S['first'] or f'{e.dxftype()} {h}: {type(err).__name__} {err}'


def skipped_line():
    """one line for summaries; '' when nothing was skipped"""
    S = SKIPPED
    if not (S['entities'] or S['blocks']): return ''
    return (f"WARNING: {S['entities']} entities could not be read {S['by_type']}, {S['blocks']} blocks could not be expanded"
            f" (first: {S['first']}) -- the lines are missing from this data")


def _put(o, e):
    t = e.dxftype()
    try:
        if t == 'LINE':
            a, b = e.dxf.start, e.dxf.end
            o.segs.append(((a.x, a.y), (b.x, b.y))); o.pts += [(a.x, a.y), (b.x, b.y)]
        elif t in ('LWPOLYLINE', 'POLYLINE', 'SPLINE', 'ELLIPSE'):
            if t in ('LWPOLYLINE', 'POLYLINE') and e.has_arc:
                # Vertices alone join arc ends by a chord and erase the bowl/seat geometry.
                # Preserve the actual outline for drawing/grouping AND its curve evidence.
                from ezdxf.path import make_path
                pts = [(p.x, p.y) for p in make_path(e).flattening(20)]
                o.arcs += [_arc(v) for v in e.virtual_entities() if v.dxftype() == 'ARC']
            else:
                pts = [(p.x, p.y) for p in (e.flattening(20) if t in ('SPLINE', 'ELLIPSE') else
                                             (e.ocs().points_to_wcs(e.vertices_in_ocs()) if t == 'LWPOLYLINE' else e.points()))]
            if t in ('LWPOLYLINE', 'POLYLINE') and e.is_closed and pts and pts[-1] != pts[0]: pts.append(pts[0])
            o.segs += list(zip(pts, pts[1:])); o.pts += pts
        elif t == 'CIRCLE':
            c = e.ocs().to_wcs(e.dxf.center); o.circles.append((c.x, c.y, e.dxf.radius)); o.pts.append((c.x, c.y))
        elif t == 'ARC':
            a = _arc(e); o.arcs.append(a); o.pts.append(a[:2])
        elif t in ('TEXT', 'MTEXT', 'ATTRIB'):
            p = e.dxf.insert if t == 'MTEXT' else e.ocs().to_wcs(e.dxf.insert)      # MTEXT insert is WCS, TEXT insert is OCS (mirrored: extrusion -Z)
            o.pts.append((p.x, p.y)); o.h = e.dxf.char_height if t == 'MTEXT' else e.dxf.height
            o.text = clean(e.plain_text() if t == 'MTEXT' else e.dxf.text); o.rot = e.dxf.get('rotation', 0) or 0
            try: o.mid = _text_mid(e, t, p)
            except Exception: o.mid = None          # an odd text record: its position is still good
        elif t == 'INSERT':
            p = e.ocs().to_wcs(e.dxf.insert); o.pts.append((p.x, p.y)); o.block = e.dxf.name
        elif t == 'LEADER':
            pts = [(p[0], p[1]) for p in e.vertices]; o.segs += list(zip(pts, pts[1:])); o.pts += pts
        elif t == 'DIMENSION':
            p = e.dxf.get('defpoint2') or e.dxf.defpoint; o.pts.append((p.x, p.y))
        return True
    except Exception as err:
        _skip(SKIPPED, e, err); return False


def _stroke_reader(doc):
    by_layer = {layer.dxf.name.casefold(): layer.dxf.linetype for layer in doc.layers}
    patterns = {}
    for linetype in doc.linetypes:
        name = linetype.dxf.name
        pattern = tuple(linetype.simplified_line_pattern())
        lengths = tuple(tag.value for tag in linetype.pattern_tags.tags if tag.code == 49)
        if len(lengths) == 2 and lengths[0] > 0 > lengths[1] and pattern:
            # Preserve the dash/gap pair despite floating-point residuals in the declared total length.
            pattern = lengths[0], -lengths[1]
        if len(pattern) >= 2 and all(math.isfinite(v) and v >= 0 for v in pattern) and any(pattern[1::2]):
            patterns[name.casefold()] = pattern
    global_scale = doc.header.get('$LTSCALE', 1.0)

    def read_stroke(record, entity, block_linetype='Continuous'):
        name = entity.dxf.get('linetype', 'BYLAYER')
        if name.upper() == 'BYLAYER':
            name = by_layer.get(record.layer.casefold(), 'Continuous')
        elif name.upper() == 'BYBLOCK':
            name = block_linetype
        record.linetype = name
        pattern = patterns.get(name.casefold())
        if pattern:
            scale = global_scale * entity.dxf.get('ltscale', 1.0)
            if not math.isfinite(scale) or scale <= 0:
                scale = 1.0
            scaled = tuple(v*scale for v in pattern)
            if all(math.isfinite(v) and v <= 1e12 for v in scaled):
                record.dash_pattern = scaled

    return read_stroke


def _expand(D, ins, depth, parent, parent_layer, read_stroke, block_linetype):
    """one block instance: record it in D.inserts, its attributes and lines in D (nested instances recursively)"""
    layer = ins.dxf.layer if ins.dxf.layer != '0' or parent_layer is None else parent_layer
    p = ins.ocs().to_wcs(ins.dxf.insert)
    I = Insert(id=len(D.inserts), name=ins.dxf.name, x=p.x, y=p.y, rot=ins.dxf.get('rotation', 0), sx=ins.dxf.get('xscale', 1),
               sy=ins.dxf.get('yscale', 1), layer=layer, parent=parent, attribs={})
    D.inserts.append(I)
    for a in ins.attribs:
        o = cad.Ent('ATTRIB', a.dxf.layer if a.dxf.layer != '0' else layer, 'BL', '-', I.id, I.name)
        if _put(o, a): D.append(o); I.attribs[a.dxf.tag] = o.text
    if depth >= MAX_DEPTH: return
    try: V = list(ins.virtual_entities())
    except Exception as err:
        SKIPPED['blocks'] += 1; SKIPPED['first'] = SKIPPED['first'] or f'INSERT {I.name}: {type(err).__name__} {err}'
        return
    for v in V:
        t = v.dxftype(); ly = v.dxf.layer if v.dxf.layer != '0' else layer
        if t == 'INSERT':
            o = cad.Ent('INSERT', ly, 'BL', '-', -1, v.dxf.name); _put(o, v); D.append(o)     # nested insert's own record, as before
            read_stroke(o, v, block_linetype)
            v.dxf.layer = ly
            _expand(D, v, depth + 1, I.id, layer, read_stroke, o.linetype)
            continue
        if t in SKIP_IN_BLOCK: continue
        o = cad.Ent(t, ly, 'BL', '-', I.id, I.name)
        if _put(o, v):
            if o.segs or o.arcs or o.circles:
                read_stroke(o, v, block_linetype)
            D.append(o)


def _read(path, expand_blocks):
    doc = ezdxf.readfile(path); D = Drawing(path)
    SKIPPED.update(entities=0, by_type={}, blocks=0, first='')
    read_stroke = _stroke_reader(doc)
    for e in doc.modelspace():
        o = cad.Ent(e.dxftype(), e.dxf.layer, str(e.dxf.get('color', 'BL')), e.dxf.handle)
        _put(o, e); D.append(o)
        if o.segs or o.arcs or o.circles or o.typ == 'INSERT':
            read_stroke(o, e)
        if expand_blocks and o.typ == 'INSERT':
            _expand(D, e, 0, -1, None, read_stroke, o.linetype)
    return D


def load(path, expand_blocks=True, use_cache=True):
    path = os.path.abspath(path); st = os.stat(path)
    cp = None
    if use_cache and expand_blocks and st.st_size >= CACHE_MIN:
        key = hashlib.md5(f'{path}{st.st_mtime}{st.st_size}{VERSION}'.encode()).hexdigest()[:16]
        cp = os.path.join(CACHE, key + '.pkl')
        if os.path.exists(cp):
            try:
                with open(cp, 'rb') as f: return pickle.load(f)
            except Exception: pass
    D = _read(path, expand_blocks)
    if skipped_line(): print(skipped_line(), file=sys.stderr)
    if cp:
        os.makedirs(CACHE, exist_ok=True)
        with open(cp, 'wb') as f: pickle.dump(D, f)
    return D
