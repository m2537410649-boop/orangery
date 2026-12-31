"""素材库: furniture and kitchen / bathroom fixtures from the reference drawings (参考图纸/), made into real AutoCAD blocks,
plus the same pieces in the furnlib format (素材库/常用/常用家具.json) for the drawing tools.

    .venv/bin/python tools/reslib.py scan              every furniture-sized block and loose furniture-layer cluster -> out/reslib/cands.json
    .venv/bin/python tools/reslib.py sheet [from]      contact sheets of the unlabelled candidates -> out/reslib/sheet_NN.png (index on each cell)
    .venv/bin/python tools/reslib.py label 12=床 13=x 14=马桶,b ...   hand labels (素材库/标注.json; see label())
    .venv/bin/python tools/reslib.py build             素材库/<类>.dxf (block definitions + a labelled grid), 素材库/目录.json, 素材库/常用/常用家具.json

Candidates come from two places: block definitions (named or anonymous, at the scale they are inserted with) and loose lines on
furniture layers grouped by touching. Copies across sheets and files are merged by shape (any 90-degree turn or mirror).
What a candidate is, I decide by looking at the sheets (scan only guesses from words); labels are the only way into the library.
"""
import hashlib, json, logging, math, os, re, sys
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE]
import ezdxf
from ezdxf import bbox, disassemble, path as ezpath, xref

logging.getLogger('ezdxf').setLevel(logging.ERROR)
ROOT = os.path.dirname(HERE)
REF = os.path.join(ROOT, '参考图纸')
LIB = os.path.join(ROOT, '素材库')
WORK = os.path.join(ROOT, 'out', 'reslib')
CANDS = os.path.join(WORK, 'cands.json')
LABELS = os.path.join(LIB, '标注.json')
# 公司標準/精工艺匠图框施工图A.dxf is an older copy of 精工艺匠图框施工图A.dxf: left out
SOURCES = ['新块.dxf', '精工艺匠图框施工图A.dxf', '参考图C.dxf', '图纸Y.dxf', '东来居  143㎡_(1).dxf', 'cad方案模板.dxf',
           '公司標準/01.封面目录    20120309.dxf', '公司標準/02  E1-兰 平面类图纸  20120309.dxf', '公司標準/03  E1-兰 立面类图纸1  20120309.dxf',
           '公司標準/04  E1-兰 大样类图纸  20120309.dxf']
SHORT = {'新块.dxf': '新块', '精工艺匠图框施工图A.dxf': '精工', '参考图C.dxf': '国瑞府', '图纸Y.dxf': '图纸Y',
         '东来居  143㎡_(1).dxf': '东来居', 'cad方案模板.dxf': '方案模板'}
MIN_L, MAX_L, MIN_S = 280, 4800, 100     # furniture-sized: longest side 280..4800 mm, shortest >= 100 mm
FURN_LAYER = re.compile(r'家具|家私|家俱|furn|fur\b|jia ?ju|活动|活動|设备|設備|洁具|潔具|厨|廚|卫|衛|橱|櫥|电器|電器|fixt|FF-|hui ?se|deng zi|zhuo zi|'
                        r'chuang(?! ?lian)|gui ?zi|ce ?suo|chu ?fang|柜', re.I)
NOT_FURN_LAYER = re.compile(r'门|門|door|窗|window|灯|燈|light|插座|开关|開關|标注|標注|dim|文字|text|标高|索引|图框|圖框|轴|axis|梁|填充|hatch|'
                            r'地面|铺|天花|吊顶|植物|plant|tree|配景|wire|连线', re.I)


def short(src): return SHORT.get(src) or ('标准' + re.sub(r'\D', '', os.path.basename(src))[:2])


def flat(ents, dist=4.0):
    """-> [[x0, y0, x1, y1, ...]] drawable polylines of entities (nested blocks exploded, hatches as their boundaries)"""
    out = []
    for e in disassemble.recursive_decompose(ents):
        t = e.dxftype()
        try:
            if t == 'LINE': out.append([e.dxf.start.x, e.dxf.start.y, e.dxf.end.x, e.dxf.end.y])
            elif t in ('LWPOLYLINE', 'POLYLINE', 'ARC', 'CIRCLE', 'ELLIPSE', 'SPLINE', 'HATCH', 'SOLID'):
                ps = ezpath.make_path(e).sub_paths() if t != 'HATCH' else [ezpath.from_hatch_boundary_path(b) for b in e.paths]
                for p in ps:
                    P = [c for v in p.flattening(dist, segments=8) for c in (v.x, v.y)]
                    if len(P) >= 4: out.append(P)
        except Exception: pass
    return out


def box(P):
    xs = [v for q in P for v in q[0::2]]; ys = [v for q in P for v in q[1::2]]
    return min(xs), min(ys), max(xs), max(ys)


TURNS = [lambda x, y: (x, y), lambda x, y: (-x, y), lambda x, y: (x, -y), lambda x, y: (-x, -y),
         lambda x, y: (y, x), lambda x, y: (-y, x), lambda x, y: (y, -x), lambda x, y: (-y, -x)]


def signature(P):
    """same shape, wherever it sits and however it is turned (90 degrees) or mirrored -> same string"""
    x0, y0, x1, y1 = box(P); cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    pts = [(q[k] - cx, q[k + 1] - cy) for q in P for k in range(0, len(q), 2)]
    best = None
    for f in TURNS:
        s = hashlib.md5(repr(sorted({(round(a / 20), round(b / 20)) for a, b in map(lambda p: f(*p), pts)})).encode()).hexdigest()[:12]
        best = s if best is None or s < best else best
    return best


def _scales(doc):
    """block name -> Counter of the (x, y) scale it is drawn at in the end (product down the nesting from model / paper space)"""
    res = defaultdict(Counter); seen = set()

    def walk(name, s, depth):
        if depth > 6 or (name, s) in seen: return
        seen.add((name, s)); b = doc.blocks.get(name)
        if b is None: return
        for e in b.query('INSERT'):
            s2 = (round(s[0] * abs(e.dxf.xscale), 3), round(s[1] * abs(e.dxf.yscale), 3))
            res[e.dxf.name][s2] += 1; walk(e.dxf.name, s2, depth + 1)
    for lay in doc.layouts:
        for e in lay.query('INSERT'):
            s = (round(abs(e.dxf.xscale), 3), round(abs(e.dxf.yscale), 3)); res[e.dxf.name][s] += 1; walk(e.dxf.name, s, 1)
    return res


def _texts(ents):
    out = []
    for e in ents:
        try:
            if e.dxftype() in ('TEXT', 'ATTDEF'): out.append(e.dxf.get('text', '') or e.dxf.get('tag', ''))
            elif e.dxftype() == 'MTEXT': out.append(e.plain_text()[:30])
        except Exception: pass
    return [t.strip() for t in out if t and t.strip()]


def _ins_layers(doc):
    """block name -> Counter of the layers its inserts sit on (any layout or block)"""
    res = defaultdict(Counter)
    for lay in list(doc.layouts) + list(doc.blocks):
        for e in lay.query('INSERT'): res[e.dxf.name][e.dxf.layer] += 1
    return res


def scan_blocks(doc, src):
    sc = _scales(doc); il = _ins_layers(doc); out = []
    for b in doc.blocks:
        nm = b.name
        if nm[:2] in ('*D', '*X', '*T') or nm.upper().startswith(('*MODEL', '*PAPER')) or nm.upper() == 'ARCHTICK': continue
        ents = [e for e in b if e.dxftype() not in ('ATTDEF',)]
        if not ents: continue
        texts = _texts(list(b))
        if len(texts) >= 8 or sum(e.dxftype() == 'ATTDEF' for e in b) >= 2: continue      # sheets, legends, tagged symbols
        s = sc[nm].most_common(1)[0][0] if sc[nm] else (1.0, 1.0)
        if not s[0] or not s[1]: continue
        try:
            ext = bbox.extents(ents, fast=True)
        except Exception: continue
        if not ext.has_data: continue
        w, d = ext.size.x * s[0], ext.size.y * s[1]
        if not (MIN_L <= max(w, d) <= MAX_L and min(w, d) >= MIN_S): continue
        P = flat(ents)
        if not P or len(P) > 6000: continue
        P = [[round(v * (s[0] if k % 2 == 0 else s[1]), 1) for k, v in enumerate(q)] for q in P]
        layers = Counter(e.dxf.layer for e in ents)
        out.append(dict(src=src, kind='blk', block=nm, scale=list(s), uses=sum(sc[nm].values()), ins_layers=dict(il[nm].most_common(3)),
                        layers=dict(layers.most_common(3)), texts=texts[:4], n=len(P), P=P))
    return out


def _uf(n):
    p = list(range(n))

    def f(i):
        while p[i] != i: p[i] = p[p[i]]; i = p[i]
        return i
    return p, f


def scan_loose(doc, src, gap=3.0):
    """loose (not block) lines on furniture layers in model space, grouped by touching boxes -> candidates"""
    ms = doc.modelspace(); items = []
    for e in ms:
        if e.dxftype() in ('INSERT', 'TEXT', 'MTEXT', 'DIMENSION', 'LEADER', 'MULTILEADER', 'VIEWPORT', 'POINT', 'IMAGE', 'WIPEOUT'): continue
        ly = e.dxf.layer
        if not FURN_LAYER.search(ly) or NOT_FURN_LAYER.search(ly): continue
        try: ext = bbox.extents([e], fast=True)
        except Exception: continue
        if not ext.has_data or max(ext.size.x, ext.size.y) > MAX_L: continue
        items.append((e, (ext.extmin.x, ext.extmin.y, ext.extmax.x, ext.extmax.y)))
    p, f = _uf(len(items)); G = defaultdict(list); C = 500.0
    for i, (_, b) in enumerate(items):
        for gx in range(int((b[0] - gap) // C), int((b[2] + gap) // C) + 1):
            for gy in range(int((b[1] - gap) // C), int((b[3] + gap) // C) + 1): G[(gx, gy)].append(i)
    for cell in G.values():
        for a in range(len(cell)):
            ba = items[cell[a]][1]
            for b_ in cell[a + 1:]:
                bb = items[b_][1]
                if ba[0] - gap <= bb[2] and bb[0] - gap <= ba[2] and ba[1] - gap <= bb[3] and bb[1] - gap <= ba[3]:
                    ra, rb = f(cell[a]), f(b_)
                    if ra != rb: p[ra] = rb
    groups = defaultdict(list)
    for i in range(len(items)): groups[f(i)].append(i)
    out = []
    for g in groups.values():
        xs0 = min(items[i][1][0] for i in g); ys0 = min(items[i][1][1] for i in g); xs1 = max(items[i][1][2] for i in g); ys1 = max(items[i][1][3] for i in g)
        w, d = xs1 - xs0, ys1 - ys0
        if len(g) < 3 or not (MIN_L <= max(w, d) <= MAX_L and min(w, d) >= MIN_S): continue
        ents = [items[i][0] for i in g]; P = flat(ents)
        if not P: continue
        out.append(dict(src=src, kind='loose', handles=[e.dxf.handle for e in ents], scale=[1, 1], uses=1, ins_layers={},
                        layers=dict(Counter(e.dxf.layer for e in ents).most_common(3)), texts=[], n=len(P), P=[[round(v, 1) for v in q] for q in P]))
    return out


def scan():
    os.makedirs(WORK, exist_ok=True); allc = []
    for src in SOURCES:
        doc = ezdxf.readfile(os.path.join(REF, src))
        B = scan_blocks(doc, src); L = scan_loose(doc, src)
        print(src, 'blocks', len(B), 'loose', len(L), flush=True); allc += B + L
    by = {}; dup = 0
    for c in allc:
        x0, y0, x1, y1 = box(c['P']); c['w'], c['d'] = round(x1 - x0), round(y1 - y0); c['box'] = [round(v, 1) for v in (x0, y0, x1, y1)]
        c['P'] = [[round(v - (x0 if k % 2 == 0 else y0), 1) for k, v in enumerate(q)] for q in c['P']]   # lower left at (0, 0)
        c['sig'] = signature(c['P'])
        if c['sig'] in by:
            k = by[c['sig']]; k['copies'].append(f"{short(c['src'])}::{c.get('block') or 'loose'}"); k['uses'] += c['uses']; dup += 1
            if k['kind'] == 'loose' and c['kind'] == 'blk':       # a real block beats loose lines of the same shape
                for a in ('src', 'kind', 'block', 'handles', 'scale', 'ins_layers', 'layers', 'texts', 'P', 'w', 'd', 'box'): k[a] = c.get(a)
            continue
        c['copies'] = []; by[c['sig']] = c
    C = sorted(by.values(), key=lambda c: (SOURCES.index(c['src']), c['kind'], -c['uses']))
    for i, c in enumerate(C): c['id'] = c['sig']
    json.dump(C, open(CANDS, 'w'), ensure_ascii=False, separators=(',', ':'))
    print(len(allc), 'found,', dup, 'copies merged ->', len(C), 'candidates ->', CANDS)


if __name__ == '__main__' and sys.argv[1:2] == ['scan']: scan()


# ------------------------------------------------------------------ look and label
FONT = '/System/Library/Fonts/Supplemental/Arial Unicode.ttf'


def labels():
    return json.load(open(LABELS)) if os.path.exists(LABELS) else {}


def draw_sheet(C, path, cols=8, cell=140):
    """contact sheet: each candidate fitted in a cell, its index (big, top left), size and source (bottom)"""
    from PIL import Image, ImageDraw, ImageFont
    rows = max(1, -(-len(C) // cols)); img = Image.new('RGB', (cols * cell, rows * cell), 'white'); g = ImageDraw.Draw(img)
    big, small = ImageFont.truetype(FONT, 18), ImageFont.truetype(FONT, 11)
    for n, c in enumerate(C):
        ox, oy = (n % cols) * cell, (n // cols) * cell; pad = 22
        k = (cell - 2 * pad + 10) / max(c['w'], c['d'], 1); dx = ox + (cell - c['w'] * k) / 2; dy = oy + pad + (cell - 2 * pad + 10 + c['d'] * k) / 2 - 6
        g.rectangle([ox, oy, ox + cell - 1, oy + cell - 1], outline=(215, 215, 215))
        for q in c['P']:
            g.line([(dx + q[j] * k, dy - q[j + 1] * k) for j in range(0, len(q), 2)], fill=(0, 0, 0), width=1)
        g.text((ox + 3, oy + 1), str(c['idx']), fill=(200, 0, 0), font=big)
        g.text((ox + 3, oy + cell - 14), f"{c['w']}x{c['d']} {short(c['src'])}{'' if c['kind'] == 'blk' else ' L'}", fill=(0, 0, 160), font=small)
        hint = ' '.join(c['texts'][:2])[:14]
        if hint: g.text((ox + 40, oy + 4), hint, fill=(0, 130, 0), font=small)
    img.save(path)
    return path


def todo():
    """unlabelled candidates in review order (small to big), each with its index in cands.json"""
    C = json.load(open(CANDS)); L = labels()
    for i, c in enumerate(C): c['idx'] = i
    return [c for c in C if c['id'] not in L], C


def sheet_cmd(n=1, per=48):
    """the next n sheets of unlabelled candidates, small to big; out/reslib/sheet_NN.json lists the indices on each"""
    T, _ = todo(); T.sort(key=lambda c: c['w'] * c['d'])
    for s in range(n):
        part = T[s * per:(s + 1) * per]
        if not part: break
        p = draw_sheet(part, os.path.join(WORK, f'sheet_{s:02d}.png'))
        json.dump([c['idx'] for c in part], open(os.path.join(WORK, f'sheet_{s:02d}.json'), 'w'))
        print(p, len(part))
    print(len(T), 'unlabelled')


if __name__ == '__main__' and sys.argv[1:2] == ['sheet']: sheet_cmd(int(sys.argv[2]) if sys.argv[2:] else 1)
if __name__ == '__main__' and sys.argv[1:2] == ['look']:      # look 12 30 ...: those candidates big -> out/reslib/look.png
    _, C = todo(); print(draw_sheet([C[int(i)] for i in sys.argv[2:]], os.path.join(WORK, 'look.png'), cols=min(4, len(sys.argv) - 2), cell=300))

# type -> library file (category). Only these go into the library; 'x' = not furniture / not wanted.
TYPES = {'床': '床', '上下床': '床', '婴儿床': '床', '床头柜': '床',
         '沙发': '沙发茶几', '单人沙发': '沙发茶几', '沙发组': '沙发茶几', '茶几': '沙发茶几', '边几': '沙发茶几', '贵妃椅': '沙发茶几',
         '餐桌椅': '餐桌椅', '餐桌': '餐桌椅', '餐椅': '餐桌椅',
         '书桌椅': '书桌椅凳', '书桌': '书桌椅凳', '椅子': '书桌椅凳', '凳': '书桌椅凳', '梳妆台': '书桌椅凳', '休闲桌椅': '书桌椅凳',
         '衣柜': '柜', '电视柜': '柜', '柜': '柜', '钢琴': '柜',
         '灶': '厨房', '水槽': '厨房', '冰箱': '厨房', '洗碗机': '厨房', '橱柜': '厨房',
         '马桶': '卫浴', '蹲便': '卫浴', '小便器': '卫浴', '台盆': '卫浴', '浴室柜': '卫浴', '浴缸': '卫浴', '淋浴': '卫浴', '拖把池': '卫浴',
         '洗衣机': '洗衣家电', '烘干机': '洗衣家电', '洗衣机组': '洗衣家电', '电视': '洗衣家电'}
BACK = {'t': 'top', 'b': 'bottom', 'l': 'left', 'r': 'right', 'c': 'centre'}


def label_cmd(sheet, spec):
    """label NN 12=马桶,t 30=床,l,1500床 ...   on sheet NN: idx=type[,back][,name]; every other index on that sheet -> x (not wanted).
    back = which edge AS DRAWN ON THE SHEET goes against the wall (t b l r); none or c = no back (base point at the middle)."""
    C = json.load(open(CANDS)); L = labels(); on = json.load(open(os.path.join(WORK, f'sheet_{int(sheet):02d}.json')))
    given = {}
    for it in spec:
        i, v = it.split('=', 1); parts = v.split(',')
        if parts[0] != 'x' and parts[0] not in TYPES: sys.exit(f'unknown type {parts[0]} (see TYPES)')
        given[int(i)] = dict(type=parts[0], back=BACK.get(parts[1], 'centre') if len(parts) > 1 and parts[1] in BACK else 'centre',
                             name=next((p for p in parts[1:] if p not in BACK), ''))
    for i in set(given) - set(on): print('warning: index', i, 'not on sheet', sheet)
    for i in on + [i for i in given if i not in on]:
        c = C[i]; L[c['id']] = dict(given.get(i, dict(type='x', back='centre', name='')), src=short(c['src']) + '::' + (c.get('block') or 'loose'), size=f"{c['w']}x{c['d']}")
    os.makedirs(LIB, exist_ok=True); json.dump(L, open(LABELS, 'w'), ensure_ascii=False, indent=0)
    print(len(L), 'labelled;', Counter(v['type'] for v in L.values()).most_common(12))


if __name__ == '__main__' and sys.argv[1:2] == ['label']: label_cmd(sys.argv[2], sys.argv[3:])


# ------------------------------------------------------------------ build the library
CATS = ['床', '沙发茶几', '餐桌椅', '书桌椅凳', '柜', '厨房', '卫浴', '洗衣家电']
SETS = ('沙发组', '休闲桌椅', '餐桌椅')          # groups on a rug: an enclosed area over 3.5 m2 is floor, not furniture
OUTER_LAYER, LABEL_LAYER = '家具外框', '素材库标签'
GREYS = {8, 9, 250, 251, 252, 253, 254, 255}
DROP = ('DIMENSION', 'LEADER', 'MULTILEADER', 'ATTDEF', 'IMAGE', 'VIEWPORT', 'ACAD_PROXY_ENTITY', 'POINT', 'TOLERANCE',
        'REGION', '3DSOLID', 'BODY', 'SURFACE')          # ACIS bodies cannot be exploded or turned: ezdxf wraps them in a new block every time


def block_name(v, w, d):
    t = v['name'] or v['type']
    if v['type'] == '床' and not v['name'].startswith('床+'): t = '单人床' if w < 1300 else '双人床'
    elif v['type'] == '床': t = ('单人床' if w < 2000 else '双人床') + v['name'][1:]
    return re.sub(r'[<>/\\":;?*|,=`]', '_', f'{t}_{w}x{d}')


def _place(c, back):
    """-> (insert point, rotation): the candidate turned so its back is on top and the middle of the back sits at (0, 0)"""
    x0, y0, x1, y1 = c['box']; cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    b, a = {'top': ((cx, y1), 0), 'bottom': ((cx, y0), 180), 'left': ((x0, cy), -90), 'right': ((x1, cy), 90), 'centre': ((cx, cy), 0)}[back]
    r = math.radians(a)
    return (-(b[0] * math.cos(r) - b[1] * math.sin(r)), -(b[0] * math.sin(r) + b[1] * math.cos(r))), a


def _samples(e, step):
    """points along an entity every ~step (None: not a line, e.g. hatch or text)"""
    t = e.dxftype()
    try:
        if t == 'LINE': P = [(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)]
        elif t in ('LWPOLYLINE', 'POLYLINE', 'ARC', 'CIRCLE', 'ELLIPSE', 'SPLINE'):
            P = [(v.x, v.y) for p in ezpath.make_path(e).sub_paths() for v in p.flattening(step / 2, segments=8)]
        else: return None
    except Exception: return None
    out = []
    for a, b in zip(P, P[1:] or P):
        n = max(1, int(math.dist(a, b) / step))
        out += [(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n) for k in range(n)]
    return out + P[-1:]


def outer_lines(ents, rug_floor):
    """which entities are the outer frame: >= 30 % of their length next to floor (as tools/furn.py does for loose lines)"""
    S = [_samples(e, 50) for e in ents]
    pts = [p for s in S if s for p in s]
    if not pts: return [False] * len(ents)
    x0, y0 = min(p[0] for p in pts), min(p[1] for p in pts); x1, y1 = max(p[0] for p in pts), max(p[1] for p in pts)
    cs = max(5.0, max(x1 - x0, y1 - y0) / 160); pad = 3
    S = [_samples(e, cs / 2) for e in ents]          # finer than a cell, or lines leak
    nx, ny = int((x1 - x0) / cs) + 2 * pad + 1, int((y1 - y0) / cs) + 2 * pad + 1
    cell = lambda p: (int((p[0] - x0) / cs) + pad, int((p[1] - y0) / cs) + pad)
    occ = bytearray(nx * ny)
    for s in S:
        for p in s or ():
            i, j = cell(p); occ[j * nx + i] = 1
    lab = [-1] * (nx * ny); floor = []
    for st in range(nx * ny):
        if occ[st] or lab[st] >= 0: continue
        rid = len(floor); lab[st] = rid; q = [st]; n = 0; edge = False
        while q:
            k = q.pop(); n += 1; i, j = k % nx, k // nx
            if i in (0, nx - 1) or j in (0, ny - 1): edge = True
            for dd in ((1 if i < nx - 1 else 0), (-1 if i > 0 else 0), (nx if j < ny - 1 else 0), (-nx if j > 0 else 0)):
                if dd and not occ[k + dd] and lab[k + dd] < 0: lab[k + dd] = rid; q.append(k + dd)
        floor.append(edge or (rug_floor and n * cs * cs / 1e6 > 3.5))
    res = []
    for s in S:
        if not s: res.append(False); continue
        hit = 0
        for p in s:
            i, j = cell(p)
            if any(0 <= i + a < nx and 0 <= j + b < ny and lab[(j + b) * nx + i + a] >= 0 and floor[lab[(j + b) * nx + i + a]]
                   for a in (-1, 0, 1) for b in (-1, 0, 1)): hit += 1
        res.append(hit >= 0.3 * len(s))
    return res


def _colour(doc, e):
    c = e.dxf.get('color', 256)
    if c == 256:
        ly = doc.layers.get(e.dxf.layer) if e.dxf.layer in doc.layers else None
        c = abs(ly.color) if ly else 7
    return c


def make_block(tdoc, sdoc, c, name, back, rug_floor):
    """the candidate as a real block `name` in tdoc: nested blocks exploded, turned and placed (see _place), outer frame ByBlock, the rest grey 8, all on layer 0"""
    tmp = tdoc.blocks.new('__tmp_' + c['id'])
    ld = xref.Loader(sdoc, tdoc, conflict_policy=xref.ConflictPolicy.NUM_PREFIX)
    if c['kind'] == 'blk': ld.load_block_layout_into(sdoc.blocks.get(c['block']), tmp)
    else:
        hs = set(c['handles']); ld.load_modelspace(tmp, filter_fn=lambda e: e.dxf.handle in hs)
    ld.execute()
    for e in list(tmp):
        if e.dxftype() in DROP: tmp.delete_entity(e)
    B = tdoc.blocks.new(name); p, a = _place(c, back); bad = 0
    B.add_blockref(tmp.name, p, dxfattribs=dict(xscale=c['scale'][0], yscale=c['scale'][1], rotation=a))
    for _ in range(10):
        ins = B.query('INSERT')
        if not len(ins): break
        for i in ins:
            try: i.explode()
            except Exception: B.delete_entity(i); bad += 1
    for e in list(B):
        if e.dxftype() in DROP: B.delete_entity(e)
    ents = list(B); cols = [_colour(tdoc, e) for e in ents]
    for e, o, col in zip(ents, outer_lines(ents, rug_floor), cols):
        lt = e.dxf.get('linetype', 'BYLAYER')
        if lt.upper() == 'BYLAYER':
            ly = tdoc.layers.get(e.dxf.layer) if e.dxf.layer in tdoc.layers else None
            lt = ly.dxf.linetype if ly else 'Continuous'
        e.dxf.layer = '0'
        if e.dxftype() == 'POLYLINE':
            for v in list(e.vertices) + [e.seqend]: v.dxf.layer = '0'
        e.dxf.linetype = lt if lt.upper() not in ('CONTINUOUS', 'BYLAYER', 'BYBLOCK') and lt in tdoc.linetypes else 'BYBLOCK'
        e.dxf.lineweight = -2
        if e.dxftype() in ('HATCH', 'SOLID', 'WIPEOUT', 'MPOLYGON'): e.dxf.color = col if col in GREYS else 8
        else: e.dxf.color = 0 if o else 8
        if e.dxf.hasattr('true_color'): e.dxf.discard('true_color')
    return dict(n=len(B), outer=sum(e.dxf.color == 0 for e in B), bad=bad)


def _tidy(doc, keep):
    """drop the temporary and imported block definitions, imported dimension styles (their arrow blocks go too) and the layers nothing is on any more"""
    for ds in list(doc.dimstyles):
        if ds.dxf.name not in ('Standard', 'EZDXF'):
            try: doc.dimstyles.remove(ds.dxf.name)
            except Exception: pass
    for ds in doc.dimstyles:
        for a in ('dimblk', 'dimblk1', 'dimblk2', 'dimldrblk'):
            if ds.dxf.hasattr(a) and ds.dxf.get(a) not in keep: ds.dxf.discard(a)
    for b in list(doc.blocks):
        if b.name not in keep and not b.name.upper().startswith(('*MODEL', '*PAPER')): doc.blocks.delete_block(b.name, safe=False)
    used = {e.dxf.layer for e in doc.entitydb.values() if e.is_alive and e.dxf.hasattr('layer')}
    for ly in list(doc.layers):
        if ly.dxf.name not in used and ly.dxf.name not in ('0', 'Defpoints', OUTER_LAYER, LABEL_LAYER):
            try: doc.layers.remove(ly.dxf.name)
            except Exception: pass


def _grid(doc, rows, gap=600):
    """inserts in rows (one type per row, widest first), the name and source under each; furniture on 家具外框 (red): outer frame red, inner lines grey"""
    ms = doc.modelspace(); y = 0
    for typ, items in rows:
        x = 0; h = max(r['d'] for r in items)
        ms.add_text(typ, height=200, dxfattribs=dict(layer=LABEL_LAYER, insert=(-2600, y - 200)))
        for r in items:
            cx = x + r['w'] / 2
            ms.add_blockref(r['name'], (cx, y - (r['d'] / 2 if r['back'] == 'centre' else 0)), dxfattribs=dict(layer=OUTER_LAYER))
            ms.add_text(r['name'], height=70, dxfattribs=dict(layer=LABEL_LAYER, insert=(x, y - h - 140)))
            ms.add_text(r['src'].split('::')[0], height=50, dxfattribs=dict(layer=LABEL_LAYER, insert=(x, y - h - 230)))
            x += max(r['w'], 900) + gap
        y -= h + 900


def new_doc():
    doc = ezdxf.new('R2018', setup=True); doc.header['$INSUNITS'] = 4
    doc.layers.add(OUTER_LAYER, color=1); doc.layers.add(LABEL_LAYER, color=3)
    return doc


def build():
    import fonts
    C = {c['id']: c for c in json.load(open(CANDS))}; L = labels()
    keep = [(C[k], v) for k, v in L.items() if v['type'] != 'x' and not v.get('drop') and k in C]
    print(len(keep), 'labelled pieces;', sum(1 for k in L if k not in C), 'labels without a candidate (rescan changed?)')
    docs = {cat: new_doc() for cat in CATS}; alld = new_doc(); rows = []; used = Counter()
    by_src = defaultdict(list)
    for c, v in keep: by_src[c['src']].append((c, v))
    for src in SOURCES:
        if not by_src[src]: continue
        sdoc = ezdxf.readfile(os.path.join(REF, src))
        for c, v in by_src[src]:
            w, d = (c['w'], c['d']) if v['back'] in ('top', 'bottom', 'centre') else (c['d'], c['w'])
            nm = block_name(v, w, d); used[nm] += 1
            if used[nm] > 1: nm += f'_{used[nm]}'
            cat = TYPES[v['type']]; rug = v['type'] in SETS or '地毯' in v['name']
            info = make_block(docs[cat], sdoc, c, nm, v['back'], rug); make_block(alld, sdoc, c, nm, v['back'], rug)
            rows.append(dict(name=nm, type=v['type'], cat=cat, w=w, d=d, back=v['back'], src=f"{short(src)}::{c.get('block') or '散线'}",
                             sig=c['id'], **info))
        print(src, len(by_src[src]), flush=True)
    os.makedirs(LIB, exist_ok=True)
    for f in os.listdir(LIB):
        if f.endswith('.dxf'): os.remove(os.path.join(LIB, f))
    order = lambda r: (list(TYPES).index(r['type']), -r['w'] * r['d'])
    for cat, doc in list(docs.items()) + [('全部', alld)]:
        R = sorted([r for r in rows if cat == '全部' or r['cat'] == cat], key=order)
        if not R: continue
        types = list(dict.fromkeys(r['type'] for r in R))
        _grid(doc, [(t, [r for r in R if r['type'] == t]) for t in types])
        _tidy(doc, {r['name'] for r in R}); fonts.style(doc)
        doc.saveas(os.path.join(LIB, f'{cat}.dxf'))
        print(cat, len(R))
    json.dump(sorted(rows, key=lambda r: (CATS.index(r['cat']), order(r))), open(os.path.join(LIB, '目录.json'), 'w'), ensure_ascii=False, indent=0)
    bad = [r['name'] for r in rows if r['bad'] or not r['n']]
    print(len(rows), 'blocks;', 'problems:', bad[:20])
    export()


# ------------------------------------------------------------------ the tools' library (素材库) from the built blocks
POOL = os.path.join(LIB, '常用', '常用家具.json')     # furnlib.COMMON: furnlib.pick / place, symbols.py (WC evidence)
ENG = {'床': 'bed', '上下床': 'bunk bed', '婴儿床': 'crib', '床头柜': 'nightstand', '沙发': 'sofa', '单人沙发': 'armchair',
       '沙发组': 'sofa (L / with table)', '茶几': 'coffee table', '边几': 'side table', '贵妃椅': 'chaise', '餐桌椅': 'dining set',
       '餐桌': 'dining table', '餐椅': 'chair / stool', '书桌椅': 'desk set', '书桌': 'desk', '椅子': 'chair / stool', '凳': 'chair / stool',
       '梳妆台': 'dresser', '休闲桌椅': 'lounge set', '衣柜': 'wardrobe', '电视柜': 'tv cabinet', '柜': 'cabinet', '钢琴': 'piano',
       '灶': 'stove', '水槽': 'sink', '冰箱': 'fridge', '洗碗机': 'dishwasher', '橱柜': 'counter', '马桶': 'toilet', '蹲便': 'squat toilet',
       '小便器': 'urinal', '台盆': 'basin', '浴室柜': 'basin', '浴缸': 'bathtub', '淋浴': 'shower', '拖把池': 'mop sink',
       '洗衣机': 'washing machine', '烘干机': 'dryer', '洗衣机组': 'washer set', '电视': 'tv'}


def export():
    """素材库/全部.dxf -> 素材库/常用/常用家具.json in the furnlib piece format: back middle at (0, 0), body below, o = outer frame
    (ByBlock lines), i = the rest (grey), hatches and text left out. A bed with bedside tables is 'bed set', not 'bed':
    the layout tools put the bedside tables in themselves."""
    doc = ezdxf.readfile(os.path.join(LIB, '全部.dxf')); rows = json.load(open(os.path.join(LIB, '目录.json'))); out = {}
    for r in rows:
        O, I = [], []
        for e in doc.blocks.get(r['name']):
            if e.dxftype() in ('HATCH', 'SOLID', 'WIPEOUT', 'TEXT', 'MTEXT', 'MPOLYGON'): continue
            for q in flat([e]): (O if e.dxf.color == 0 else I).append(q)
        if not O + I: continue
        x0, y0, x1, y1 = box(O + I); dx, dy = -(x0 + x1) / 2, -y1          # 'centre' pieces: the top edge counts as the back
        sh = lambda q: [round(v + (dx if k % 2 == 0 else dy)) for k, v in enumerate(q)]
        typ = ENG[r['type']] if not (r['type'] == '床' and '床头柜' in r['name']) else 'bed set'
        out[r['sig']] = dict(id=r['sig'], name=r['name'], label=r['name'].rsplit('_', 1)[0], type=typ, cat=r['cat'], w=round(x1 - x0), d=round(y1 - y0),
                             o=[sh(q) for q in O], i=[sh(q) for q in I], view='plan', conf=1.0, why='label', hand=True, kind='fur',
                             src='素材库/' + r['cat'] + '.dxf::' + r['name'], n=len(O) + len(I), geom='常用', at=[0, 0])
    os.makedirs(os.path.dirname(POOL), exist_ok=True)
    json.dump(out, open(POOL, 'w'), ensure_ascii=False, separators=(',', ':'))
    print(len(out), 'pieces ->', POOL, dict(Counter(p['type'] for p in out.values()).most_common()))


if __name__ == '__main__' and sys.argv[1:2] == ['export']: export()



if __name__ == '__main__' and sys.argv[1:2] == ['build']: build()


# ------------------------------------------------------------------ look at what was built
def preview(cat='全部', per=48, cols=8, cell=150, out=None):
    """contact sheets of the BUILT blocks read back from 素材库/<cat>.dxf: red = outer frame (ByBlock), grey = inner; + = base point"""
    from PIL import Image, ImageDraw, ImageFont
    doc = ezdxf.readfile(os.path.join(LIB, f'{cat}.dxf')); rows = json.load(open(os.path.join(LIB, '目录.json')))
    rows = [r for r in rows if cat == '全部' or r['cat'] == cat]; paths = []
    f1, f2 = ImageFont.truetype(FONT, 12), ImageFont.truetype(FONT, 10)
    for s in range(0, len(rows), per):
        part = rows[s:s + per]; nr = -(-len(part) // cols)
        img = Image.new('RGB', (cols * cell, nr * cell), 'white'); g = ImageDraw.Draw(img)
        for n, r in enumerate(part):
            ox, oy = (n % cols) * cell, (n // cols) * cell
            ents = list(doc.blocks.get(r['name']))
            lines = [(e.dxf.color == 0, q) for e in ents for q in flat([e])]
            if not lines: continue
            x0, y0, x1, y1 = box([q for _, q in lines]); k = (cell - 40) / max(x1 - x0, y1 - y0, 1)
            tx = lambda x, y: (ox + 20 + (x - x0) * k + (cell - 40 - (x1 - x0) * k) / 2, oy + 8 + (cell - 40) - (y - y0) * k - (cell - 40 - (y1 - y0) * k) / 2)
            g.rectangle([ox, oy, ox + cell - 1, oy + cell - 1], outline=(215, 215, 215))
            for o, q in sorted(lines, key=lambda a: a[0]):
                g.line([tx(q[j], q[j + 1]) for j in range(0, len(q), 2)], fill=(220, 0, 0) if o else (150, 150, 150), width=1)
            bx, by = tx(0, 0); g.line([(bx - 5, by), (bx + 5, by)], fill=(0, 0, 255)); g.line([(bx, by - 5), (bx, by + 5)], fill=(0, 0, 255))
            g.text((ox + 2, oy + cell - 28), f"{s + n} {r['name']}", fill=(0, 0, 0), font=f1)
            g.text((ox + 2, oy + cell - 13), r['src'][:24], fill=(0, 0, 160), font=f2)
        p = out or os.path.join(WORK, f'built_{cat}_{s // per}.png'); img.save(p); paths.append(p)
    return paths


if __name__ == '__main__' and sys.argv[1:2] == ['preview']: print(preview(*sys.argv[2:3]))
if __name__ == '__main__' and sys.argv[1:2] == ['drop']:     # drop 3 7 12 ...: preview numbers (目录.json order) out of the library (label x)
    rows = json.load(open(os.path.join(LIB, '目录.json'))); L = labels()
    for i in sys.argv[2:]: L[rows[int(i)]['sig']]['drop'] = True
    json.dump(L, open(LABELS, 'w'), ensure_ascii=False, indent=0); print(len(sys.argv) - 2, 'dropped')
