"""Would a strict teacher find anything to mark on the exported sheets?

    .venv/bin/python -B 工作台/chinotto/bench/test_drawing_quality.py                    # a made-up flat, about a minute, no browser
    .venv/bin/python -B 工作台/chinotto/bench/test_drawing_quality.py 施工图.zip …       # and these real exports

1. The measure itself: every fault it is there for is put on a good sheet once and must be found (`tools/sheet_quality.py`).
2. The way out: a small flat, made here and in no project, goes through the workbench's own drawing chain (layout draft, whole
   set, area sheet), once with a water heater and once without. Nothing may be left to mark, and what has to be on the sheets is.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO
from pathlib import Path
import sys
from zipfile import ZipFile

WORKBENCH = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(WORKBENCH.parent / 'tools'), str(WORKBENCH)]

import ezdxf  # noqa: E402
from ezdxf.enums import TextEntityAlignment as TA  # noqa: E402
from shapely.geometry import box  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

import annotate  # noqa: E402
import cad  # noqa: E402
import dims  # noqa: E402
import marks  # noqa: E402
import geom  # noqa: E402
import plan  # noqa: E402
import production  # noqa: E402
import sheet_finish  # noqa: E402
from sheet_quality import problems  # noqa: E402

rect = lambda x0, y0, x1, y1: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]

# ---------- the flat ----------
ROOMS = {'客厅': (0, 0, 4200, 4500), '厨房': (0, 4620, 4200, 6600), '主卧': (4320, 2400, 8000, 6600), '卫生间': (4320, 0, 6000, 2280),
         '储藏间': (6120, 0, 8000, 2280), '阳台': (0, -1740, 4200, -240)}
DOORS = [((4260, 2600), (4260, 3500), dict(type='swing', hinge='S', open='E', width=900)),
         ((4260, 900), (4260, 1700), dict(type='swing', hinge='S', open='E', width=800)),
         ((6500, 2340), (7300, 2340), dict(type='swing', hinge='W', open='S', width=800)),
         ((-120, 3000), (-120, 3900), dict(type='swing', hinge='S', open='W', width=900)),
         ((1200, 4560), (2800, 4560), dict(type='slide', width=1600)), ((1000, -120), (3200, -120), dict(type='slide', width=2200))]
WINDOWS = [((8000, 3500, 8240, 5300), dict(height=1500, sill=900)), ((1200, 6600, 2600, 6840), {}), ((4700, -240, 5500, 0), dict(height=600, sill=1500)),
           ((0, -1980, 4200, -1740), {})]


def features() -> list[dict]:
    rooms = [box(*r) for r in ROOMS.values()]
    holes = [box(min(a[0], b[0])-(120 if a[0] == b[0] else 0), min(a[1], b[1])-(120 if a[1] == b[1] else 0),
                 max(a[0], b[0])+(120 if a[0] == b[0] else 0), max(a[1], b[1])+(120 if a[1] == b[1] else 0)) for a, b, _ in DOORS]
    solid = unary_union([box(-240, -240, 8240, 6840), box(-240, -1980, 4440, -240)]).difference(unary_union(rooms+holes+[box(*w) for w, _ in WINDOWS]))
    out = [{'id': f'w{i}', 'kind': 'wall', 'solid': True, 'points': [list(p) for p in g.exterior.coords[:-1]],
            'holes': [[list(p) for p in h.coords[:-1]] for h in g.interiors]} for i, g in enumerate(solid.geoms)]
    out += [{'id': f'r{i}', 'kind': 'balcony' if n == '阳台' else 'room', 'name': n, 'points': rect(*r)} for i, (n, r) in enumerate(ROOMS.items())]
    out += [{'id': f'd{i}', 'kind': 'door', 'points': [list(a), list(b)]} for i, (a, b, _) in enumerate(DOORS)]
    out += [{'id': f'g{i}', 'kind': 'window', 'solid': True, 'points': rect(*w), 'annotations': note} for i, (w, note) in enumerate(WINDOWS)]
    return out


ITEMS = [
    dict(type='bed', w=1800, d=2000, back='N', at=[6100, 5595]), dict(type='wardrobe', w=1600, d=600, back='W', at=[4625, 4800], tall=True, label='定制衣柜'),
    dict(type='nightstand', w=450, d=400, back='N', at=[7235, 6395]),
    dict(type='sofa', w=2400, d=900, back='S', at=[2000, 455]), dict(type='tv cabinet', w=1800, d=400, back='N', at=[3250, 4295], label='定制电视柜'),
    dict(type='toilet', w=400, d=700, back='S', at=[4900, 355]), dict(type='basin', w=600, d=500, back='S', at=[5650, 255]),
    dict(type='counter', w=1800, d=600, back='N', at=[1600, 6295], label='橱柜'),
    dict(type='wardrobe', w=1600, d=600, back='S', at=[7060, 305], tall=True, label='定制衣柜'),
]


def spec() -> dict:
    middle = lambda r: [(r[0]+r[2])/2, (r[1]+r[3])/2]
    return {'rooms': [{'name': n, 'label': middle(r)} for n, r in ROOMS.items()], 'items': ITEMS,
            'doors': [dict(d, at=[(a[0]+b[0])/2, (a[1]+b[1])/2]) for a, b, d in DOORS]}


def terminals(heater: bool) -> list[dict]:
    """Points as close together as real ones: three sockets behind a television, two switches back to back on one wall."""
    out = []

    def add(system, use, at, z, facing=(0, 1), role='outlet', **extra):
        room = use.split('·')[0]
        out.append(dict(id=extra.pop('id', f'T{len(out)}'), system=system, role=role, room=room, use=use, p=[*at, z], facing=list(facing), **extra))
    for use, at, z, n in (('主卧·左床头插座', (4960, 6600), 650, (0, -1)), ('主卧·右床头插座', (7220, 6600), 650, (0, -1)), ('主卧·衣柜灯带电源', (4320, 4800), 2150, (1, 0)),
                          ('客厅·电视柜强电主插', (3000, 4500), 450, (0, -1)), ('客厅·电视柜强电副插', (3500, 4500), 450, (0, -1)),
                          ('客厅·左沙发旁插座', (900, 0), 350, (0, 1)), ('厨房·台面小家电插座', (900, 6600), 1200, (0, -1)),
                          ('厨房·抽油烟机插座', (1250, 6600), 2150, (0, -1)), ('厨房·水槽下净水/厨余插座', (1650, 6600), 500, (0, -1)),
                          ('卫生间·智能马桶插座', (5250, 0), 400, (0, 1)), ('卫生间·镜旁防溅插座', (5900, 0), 1250, (0, 1)), ('阳台·洗衣机插座', (0, -1000), 1100, (1, 0))):
        add('power', use, at, z, n, device_type='socket')
    add('data', '客厅·电视柜网线口', (3250, 4500), 450, (0, -1), device_type='network')
    for use, at, kind in (('客厅·客厅主灯', (2100, 1500), 'chandelier'), ('客厅·餐厅吊灯', (1500, 3400), 'chandelier'), ('主卧·主灯', (6160, 4500), 'ceiling_light'),
                          ('卫生间·主灯', (5160, 1140), 'ceiling_light'), ('厨房·主灯', (2100, 5610), 'ceiling_light'), ('储藏间·主灯', (7060, 1140), 'ceiling_light'),
                          ('阳台·主灯', (2100, -990), 'ceiling_light')):
        add('lighting', use, at, 2600, device_type=kind)
    for use, at, n in (('客厅·照明开关', (0, 2700), (1, 0)), ('主卧·照明开关', (4320, 3700), (1, 0)), ('卫生间·照明开关', (4320, 1900), (1, 0)),
                       ('厨房·照明开关', (1000, 4620), (0, 1)), ('储藏间·照明开关', (6300, 2280), (0, -1))):
        add('lighting', use, at, 1300, n, device_type='switch')
    add('cold', '入户总进水', (150, 4300), 2700, id='W-IN', role='source')
    for use, at, z, n in (('卫生间·马桶冷水角阀', (4900, 0), 250, (0, 1)), ('卫生间·台盆冷水', (5725, 0), 500, (0, 1)), ('厨房·水槽冷水', (1725, 6600), 400, (0, -1)),
                          ('阳台·洗衣机冷水口', (0, -1200), 1100, (1, 0))):
        add('cold', use, at, z, n)
    if heater:
        add('hot', '热水器出水', (4200, 5700), 1400, (-1, 0), id='WH-H', role='source')
        add('cold', '热水器进水', (4200, 5550), 1400, (-1, 0))
        add('hot', '卫生间·台盆热水', (5575, 0), 500, (0, 1))
        add('hot', '厨房·水槽热水', (1575, 6600), 400, (0, -1))
    return out


def pipes(points: list[dict]) -> list[dict]:
    start = {t['system']: t['p'][:2] for t in points if t['role'] == 'source' and t['system'] in ('cold', 'hot')}
    out = []
    for i, t in enumerate(t for t in points if t['role'] == 'outlet' and t['system'] in start):
        a, b = start[t['system']], t['p'][:2]
        out.append(dict(id=f'P{i}', system=t['system'], points=[a, [a[0], b[1]], b] if a[0] != b[0] and a[1] != b[1] else [a, b], dn='DN20', targetId=t['id']))
    return out


def export(draft: dict, heater: bool) -> bytes:
    points = terminals(heater)
    at = lambda name: next((t['p'][:2] for t in points if t['id'] == name), None)
    out = production.construction_set({
        'dxf': draft['dxf'], 'record': draft['record'], 'approval': {'checked': True, 'by': '测试', 'basis': '测试图核对'}, 'includeArea': True,
        'water': {'inlet': at('W-IN'), 'heater': at('WH-H')},
        'mep': {'schema': 'atlas-mep/1', 'layout': draft['record']['source_sha256'], 'spec': {'terminals': points, 'waterPipes': pipes(points)}, 'runs': []}})
    return base64.b64decode(out['zip'])


# ---------- checks ----------
def opened(blob: bytes) -> dict[str, ezdxf.document.Drawing]:
    with ZipFile(BytesIO(blob)) as z:
        return {n: ezdxf.read(StringIO(z.read(n).decode('utf-8-sig'))) for n in ('整套施工图.dxf', '面积周长图.dxf') if n in z.namelist()}


def marked(name: str, docs: dict) -> None:
    found = [p for doc in docs.values() for p in problems(doc)]
    assert not found, f'{name}: {len(found)} left to mark\n  '+'\n  '.join(f'{p.sheet}｜{p.kind}｜{p.text}｜{p.at}' for p in found[:20])


def test_flat() -> None:
    draft = production.layout_draft({'features': features(), 'spec': spec()})
    assert draft.get('dxf'), draft['report']
    with ThreadPoolExecutor(2) as pool:
        with_heater, without = pool.map(lambda h: export(draft, h), (True, False))
    for name, blob, sheets in (('flat with a heater', with_heater, 10), ('flat without a heater', without, 10)):
        docs = opened(blob)
        assert len(docs) == 2, f'{name}: the area sheet is missing'
        marked(name, docs)
        words = [e.dxf.text for e in docs['整套施工图.dxf'].modelspace().query('TEXT')]
        titles = [w for w in words if w.startswith('- ') and w.endswith(' -')]
        assert len(titles) == sheets and '- 冷热水布置图 -' in titles, titles
        said = ' '.join(words)                                                             # a long label may stand in two lines
        for must in ('W:1800', 'H:1500', 'LD:900', '电视柜强电×2、网线', 'H450', '马桶 冷水', 'H250'):
            assert must in said, f'{name}: 「{must}」 is not on the sheets'
        assert any(w.startswith('S01（双联）控制') and '客厅' in w and '阳台' in w for w in words), f'{name}: the balcony lamp belongs on the living room panel'
        assert ('台盆 冷热水' in said) == ('热水管' in words) == ('without' not in name), f'{name}: hot water where there is none, or none where there is'
        print(f'[PASS] {name}: {len(titles)} sheets and the area sheet, nothing to mark')


def good_sheet() -> ezdxf.document.Drawing:
    """The smallest sheet without a fault: a room with a dimension, a lamp, its switch and the control line."""
    doc = ezdxf.new('R2018', setup=True)
    ms = doc.modelspace()
    for name in ('0', '图框', '文字标注层', '灯具点位', '灯具控制组', '开关', '开关连线层', '地面铺贴', 'A-DIMENSION', '家具外框'):
        if name not in doc.layers:
            doc.layers.add(name)
    sheet_finish.style_layers(doc)
    ms.add_lwpolyline(rect(0, 0, 14000, 16000), close=True, dxfattribs={'layer': '图框'})
    ms.add_lwpolyline(rect(3000, 6000, 9000, 11000), close=True, dxfattribs={'layer': '0'})
    text = lambda s, x, y, h=200, layer='文字标注层': ms.add_text(s, height=h, dxfattribs={'layer': layer}).set_placement((x, y), align=TA.MIDDLE_CENTER)
    text('- 灯具开关控制图 -', 7000, 850, 400)
    text('主 卧', 5000, 7000)
    text('S01（单联）控制 G01', 9000, 4000, 150)
    text('G01', 6500, 8300, 120, '灯具控制组')
    ms.add_circle((6000, 8300), 210, dxfattribs={'layer': '灯具点位'})
    ms.add_line((6000, 8510), (6000, 10800), dxfattribs={'layer': '开关连线层'})
    dims.add(ms, [dict(p0=(3000, 11000), p1=(9000, 11000), loc=(3000, 11400), h=True)])
    return doc


def faults() -> dict:
    """what the measure must call it -> how to spoil the sheet"""
    text = lambda s, x, y, h=200, **kw: lambda ms: ms.add_text(s, height=h, dxfattribs={'layer': '文字标注层', 'insert': (x, y), **kw})
    line = lambda layer, a, b: lambda ms: ms.add_line(a, b, dxfattribs={'layer': layer})

    def thin(ms): ms.doc.layers.get('0').dxf.lineweight = 5
    def unnamed(ms): [ms.delete_entity(e) for e in list(ms.query('TEXT')) if e.dxf.text.startswith('- ')]
    def tiny(ms):
        ms.doc.dimstyles.get(dims.STYLE).dxf.dimtxt = 2.5
        [ms.delete_entity(e) for e in list(ms.query('DIMENSION'))]
        ms.add_linear_dim(base=(3000, 11400), p1=(3000, 11000), p2=(9000, 11000), dimstyle=dims.STYLE, dxfattribs={'layer': 'A-DIMENSION'}).render()
    def next_room(ms): marks.tag(text('衣柜', 8000, 9500, 120)(ms), 'piece', (10000, 9500))
    def empty(ms): dims.add(ms, [dict(p0=(4000, 7500), p1=(4000, 7500), loc=(4000, 7600), h=True)])
    return {
        '文字重叠': text('客 厅', 4800, 6950), '文字重复': text('G01', 6500-129.6, 8240, 120), '文字压墙线': text('厨 房', 8700, 8000), '文字压符号': text('书 房', 5900, 8400),
        '文字出图框': text('说明写到图框外面', 13000, 5000), '图形出图框': line('玻璃', (9000, 11000), (9000, 16500)), '内部措辞': text('标高待定', 7000, 7000), '英文': text('fridge', 7000, 7000), '坐标数字': text('(12450, 3300)', 7000, 7000, 150),
        '繁体字': text('臥室燈', 7000, 7000), '没有图名': unnamed, '墙线不是最粗的': thin, '字太小': tiny, '空标注': empty,
        '控制线斜了': line('开关连线层', (6000, 9000), (7000, 9900)), '控制线穿墙': lambda ms: [line('0', (8000, 9000), (8000, 10000))(ms), line('开关连线层', (7000, 9500), (10000, 9500))(ms)],
        '灯没有开关': text('G07', 7500, 9000, 120, layer='灯具控制组'), '底图家具没有用灰线': line('家具外框', (4000, 9000), (4500, 9000)),
        '柜名隔着墙': next_room,
    }


def test_measure() -> None:
    assert not problems(good_sheet()), problems(good_sheet())
    for kind, spoil in faults().items():
        doc = good_sheet()
        spoil(doc.modelspace())
        found = {p.kind for p in problems(doc)}
        assert kind in found, f'{kind} was not noticed, only {found}'
    print(f'[PASS] the measure: a good sheet is clean, {len(faults())} kinds of fault are each found')


def test_parts() -> None:
    rows = [dict(p0=(a, 0), p1=(b, 0), loc=(a, -300), h=True) for a, b in zip((0, 240, 1500, 1590, 1720, 1850), (240, 1500, 1590, 1720, 1850, 4000))]
    spots = [r['text'] for r in dims.lay(rows)]
    assert spots[1] is None and spots[5] is None, 'a number that fits stays where the style puts it'
    small = [s for s in spots if s]
    assert len(set(small)) == 4 and len({round(y) for _, y in spots[2:5]}) == 3, f'narrow neighbours must stand in different rows: {spots}'
    room = [(0, 0), (1000, 0), (1000, -120), (1900, -120), (1900, 0), (4000, 0), (4000, 3000), (0, 3000)]
    assert min(y for _, y in geom.inner(room)) == 0 and geom.area2(geom.inner(room)) == 2*4000*3000, 'the doorway recess belongs to no wall face'
    pier = [(0, 0), (1000, 0), (1000, 120), (1900, 120), (1900, 0), (4000, 0), (4000, 3000), (0, 3000)]
    assert geom.inner(pier) == pier, 'a pier standing in the room stays'
    width = lambda s: sum(sheet_finish.run_length(c, 150) for c in s)
    note = '1. 只标定制、固定家具和洁具的尺寸及定位，成品家具（床头柜、椅子、茶几、电器）按成品尺寸 1200，不逐个标注。'
    lines = sheet_finish.wrap(note, 150, 3000)
    assert len(lines) > 1 and all(width(l) <= 3000 for l in lines) and ''.join(l.lstrip('　') for l in lines) == note, lines
    assert not any(l.lstrip('　')[0] in '，。、）' for l in lines[1:]), lines
    board = annotate.Board((0, 0, 4000, 4000))
    board.lines([[(0, 2000), (4000, 2000)]], 10)
    put = {}
    board.settle([annotate.Label([(-300, -100, 300, 100)], (2000, 2000), annotate.over((400, 400, 3600, 3600), 50), lambda x, y, k=k: put.update({k: (x, y)})) for k in 'ab'])
    (ax, ay), (bx, by) = put['a'], put['b']
    assert abs(ay-2000) >= 100 and abs(by-2000) >= 100 and (abs(ax-bx) >= 600 or abs(ay-by) >= 200), f'two labels and a line on one spot: {put}'
    # an L-shaped passage: its name was centred in the wall, and the reading gave it the 0.3 m2 hole there
    outline = cad.Ent('LWPOLYLINE', '区域')
    outline.pts = [(0, 0), (1000, 0), (1000, 2000), (3000, 2000), (3000, 3000), (0, 3000), (0, 0)]
    read = {'rooms': [dict(name='过道', seed=[1150, 1500], poly=[[1040, 1200], [1240, 1200], [1240, 1800], [1040, 1800]], area=.12, perim=1.6)], 'unnamed': []}
    hall = plan.exact_rooms(read, [outline], (-100, -100, 4000, 4000))['rooms'][0]
    assert abs(hall['area']-5) < 1e-6 and plan._inside(tuple(hall['seed']), outline.pts), hall
    print('[PASS] narrow dimensions step aside, doorways are closed, notes wrap, two labels never share a place')


def main() -> None:
    test_parts()
    test_measure()
    test_flat()
    for path in sys.argv[1:]:
        marked(path, opened(Path(path).read_bytes()))
        print(f'[PASS] {path}: nothing to mark')


if __name__ == '__main__':
    main()
