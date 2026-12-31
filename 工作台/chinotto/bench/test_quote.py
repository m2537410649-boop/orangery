"""Quantities, prices and the Excel file of the quotation, on a small flat whose numbers can be worked out by hand.

  .venv/bin/python -B 工作台/chinotto/bench/test_quote.py
"""
from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / '工作台'), str(ROOT / 'tools')]
os.environ['ATLAS_PROJECTS_DIR'] = tempfile.mkdtemp(prefix='atlas-quote-')

from openpyxl import load_workbook  # noqa: E402

import area_notes  # noqa: E402
import plan_groups  # noqa: E402
from quote import quantities  # noqa: E402
from quote_book import load_prices, save_prices, workbook  # noqa: E402
from recognition import DrawingError  # noqa: E402


def box(x0, y0, x1, y1):
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def flat() -> dict:
    """Living room 5 x 4 m, bathroom 2 x 2 m, bedroom 3 x 4 m; walls 200 mm; one door each, a window in the bedroom."""
    rooms = [('living', '客厅', box(0, 0, 5000, 4000)), ('bath', '卫生间', box(5200, 0, 7200, 2000)), ('bed', '主卧', box(5200, 2200, 8200, 6200))]
    walls = [box(-200, -200, 8400, 0), box(-200, 0, 0, 4200), box(0, 4000, 5000, 4200), box(5000, 4000, 5200, 6400), box(5200, 6200, 8400, 6400),
             box(8200, 2000, 8400, 6200), box(5000, 0, 5200, 500), box(5000, 1300, 5200, 2600), box(5000, 3500, 5200, 4000), box(5200, 2000, 8200, 2200), box(7200, 0, 7400, 2000)]
    openings = [{'id': 'd1', 'kind': 'door', 'points': [[5100, 500], [5100, 1300]]}, {'id': 'd2', 'kind': 'door', 'points': [[5100, 2600], [5100, 3500]]},
                {'id': 'w1', 'kind': 'window', 'points': box(8200, 3000, 8400, 5000), 'annotations': {'height': 1500, 'sill': 900}}]
    return {'rooms': [{'id': i, 'name': n, 'kind': 'room', 'points': p} for i, n, p in rooms], 'walls': [{'points': w} for w in walls], 'openings': openings, 'structures': []}


def qty(result, key):
    return next(r['qty'] for r in result['rows'] if r['key'] == key)


def near(value, wanted, tol=0.02):
    assert abs(value - wanted) <= tol, f'{value} != {wanted}'


def test_areas_and_walls():
    q = quantities(flat())
    near(qty(q, 'living_floor'), 20)
    near(qty(q, 'bed_floor'), 12)
    near(qty(q, 'guest_floor'), 4)
    near(qty(q, 'guest_wall'), 8 * 2.4 - 0.8 * 2.1)                       # round the bathroom, less its door
    near(qty(q, 'skirting'), 18 - 0.8 - 0.9)
    near(qty(q, 'window_frame'), 2 * 1.5 + 2.0)
    assert qty(q, 'bed_door') == 1 and qty(q, 'bath_door') == 1 and qty(q, 'toilet') == 1 and qty(q, 'squat') == 0
    near(qty(q, 'threshold'), 0.8 + 0.95)                                 # bathroom, and the entrance nobody drew
    assert not q['uncounted'], q['uncounted']
    faces = [f for f in q['faces'] if f['room'] == 'bath']
    assert len(faces) == 4 and abs(sum(f['net'] for f in faces) - qty(q, 'guest_wall')) < 0.02


def test_chosen_finishes():
    p, first = flat(), quantities(flat())
    wall = next(f for f in first['faces'] if f['room'] == 'living' and f['length'] > 4.9)
    tiled = max((f for f in first['faces'] if f['room'] == 'bath'), key=lambda f: f['net'])
    p['finishes'] = {'floors': {'living': {'mat': 'wood'}, 'bed': {'mat': 'tile', 'size': '600×600'}},
                     'faces': {wall['id']: {'mat': 'panel'}, tiled['id']: {'mat': 'tile', 'height': 1.2}}}
    q = quantities(p)
    near(qty(q, 'living_wood'), 20)
    near(qty(q, 'living_floor'), 0)
    near(qty(q, 'bed_tile@600×600'), 12)
    assert next(r for r in q['rows'] if r['key'] == 'bed_tile@600×600')['name'] == '地砖（600×600）'
    near(qty(q, 'panel'), wall['length'] * 2.6)
    near(qty(q, 'guest_wall'), qty(first, 'guest_wall') - 2 * 1.2)
    p['finishes'] = {'floors': {'living': {'mat': 'gold'}}, 'faces': {wall['id']: {'mat': 'tile', 'height': 99}}}     # nonsense is ignored
    assert abs(qty(quantities(p), 'living_floor') - 20) < 0.02


def test_ceilings_and_lamps():
    p = flat()
    p['ceilings'] = [{'name': '客厅', 'kind': 'band', 'levelM': 2.6}, {'name': '主卧', 'kind': 'full', 'levelM': 2.5}, {'name': '卫生间', 'kind': 'open'}]
    p['lights'] = [{'room': '客厅', 'type': 'downlight'}] * 6 + [{'room': '主卧', 'type': 'ceiling_light'}]
    q = quantities(p)
    near(qty(q, 'gypsum_band'), 20 - 4.2 * 3.2)
    near(qty(q, 'led_strip'), 2 * (4.2 + 3.2))
    near(qty(q, 'gypsum_flat'), 12)
    assert qty(q, 'downlight') == 6 and qty(q, 'main_light') == 1 and qty(q, 'bath_ceiling') == 0
    assert all(r['used'] for r in q['rows'] if r['key'] in ('gypsum_band', 'gypsum_flat', 'downlight'))


def test_designers_own_areas():
    p = flat()
    p['notes'] = [{'point': [2500, 2000], 'area': 20.4, 'perimeter': 18.2}, {'point': [6700, 4200], 'area': 11.8}, {'point': [6200, 1000], 'area': 4.1}]
    q = quantities(p)
    near(qty(q, 'living_floor'), 20.4)
    near(qty(q, 'bed_floor'), 11.8)
    p['notes'] = [{'point': [2500, 2000], 'area': 88}, {'point': [6700, 4200], 'area': 3}]           # notes of another drawing
    near(qty(quantities(p), 'living_floor'), 20)
    p['notes'] = [{'point': [2500, 2000], 'area': 20.4}, {'point': [6700, 4200], 'area': 11.8}]
    p['rooms'][0]['changed'] = True                                                                 # its size was changed here since
    near(qty(quantities(p), 'living_floor'), 20)


def test_missing_room_is_reported():
    p = flat()
    p['rooms'] = p['rooms'][:2]
    p['labels'] = [{'text': '主卧', 'point': [6700, 4200]}]
    (gap,) = quantities(p)['uncounted']
    near(gap['area'], 12, 0.3)
    assert gap['name'] == '主卧' and not gap['sure']
    p['notes'] = [{'point': [2500, 2000], 'area': 20}, {'point': [6200, 1000], 'area': 4}, {'point': [6700, 4200], 'area': 12}]
    assert quantities(p)['uncounted'][0]['sure']
    p['walls'] = [w for w in p['walls'] if w['points'] != box(8200, 2000, 8400, 6200)]                   # one whole side is only a drawn line
    p['openings'] = p['openings'][:2]
    p['notes'] = []
    assert not quantities(p)['uncounted']
    p['lines'] = [[8300, 2100, 8300, 6300]]
    assert len(quantities(p)['uncounted']) == 1


def test_uses_and_floors():
    p = flat()
    p['edits'] = {'bath': {'group': 'main'}, 'living': {'area': 25}, 'bed': {'group': 'skip'}}
    q = quantities(p)
    near(qty(q, 'main_floor'), 4)
    near(qty(q, 'living_floor'), 25)
    near(qty(q, 'bed_floor'), 0)
    upper = quantities({**flat(), 'entrance': False})
    near(qty(upper, 'entry_frame'), 0)
    p = flat()
    p['settings'] = {'loss': 5}
    near(qty(quantities(p), 'living_floor'), 21)
    for wrong in (None, {}, {'rooms': []}, {'rooms': [{'points': [[0, 0]]}]}):
        try:
            quantities(wrong)
        except DrawingError:
            continue
        raise AssertionError(wrong)


def test_prices_and_workbook():
    assert load_prices() == {'prices': {}, 'perSquare': None}
    save_prices({'prices': {'floor-tile-800': 55, 'bad': -3}, 'perSquare': 998})
    assert load_prices() == {'prices': {'floor-tile-800': 55.0}, 'perSquare': 998.0}
    save_prices({'prices': {'floor-tile-800': None}})
    assert load_prices()['prices'] == {}
    rows = [{'group': '瓷砖', 'place': '客餐厅', 'name': '地砖', 'unit': '平方米', 'qty': 64.3, 'price': 55, 'note': '', 'basis': [{'name': '客厅', 'qty': 64.3, 'how': ''}]},
            {'group': '洁具', 'place': '卫生间', 'name': '=1+1', 'unit': '个', 'qty': 2, 'price': None, 'note': '', 'basis': []}]
    data = {'name': '测试', 'rows': rows, 'rooms': [{'name': '客厅', 'area': 64.3, 'perimeter': 30, 'source': '按图测量'}], 'package': {'price': 998, 'area': 100}}
    content = workbook(data)
    seen, formulas = (load_workbook(BytesIO(content), data_only=flag).worksheets[0] for flag in (True, False))
    assert seen['H4'].value == 3536.5 and formulas['H4'].value.startswith('=')             # the result is there without calculating
    assert formulas['D5'].value == '=1+1' and formulas['D5'].data_type == 's'               # a name is never a formula
    assert seen['H5'].value in (None, '') and seen['H6'].value == 3536.5 and seen['H7'].value == 99800 and seen['H8'].value == 103336.5
    assert load_workbook(BytesIO(content), data_only=True).worksheets[1]['B3'].value == 64.3


def test_notes_and_sheets():
    note = area_notes._note
    assert note('面积23.3/周长20.3') == {'area': 23.3, 'perimeter': 20.3} and note('14.2㎡') == {'area': 14.2} and note('面積：8.5') == {'area': 8.5}
    assert note('{\\fSimSun|b0;面积4.2/周长8.8}') == {'area': 4.2, 'perimeter': 8.8}
    assert all(note(t) is None for t in ('125㎡户型', '套内面积98.5', '合计 96.3㎡', '主卧', '面积图', 'H=2800'))

    class Drawn:
        text, arcs, circles, pts, mid = '', [], [], [], None

        def __init__(self, x, y):
            self.b, self.segs = (x, y, x + 900, y + 10), [1]

        def bbox(self):
            return self.b
    plan = lambda dx, dy: [Drawn(dx + 1000 * i, dy + 1000 * k) for i in range(9) for k in range(9)]
    assert plan_groups.split(plan(0, 0)) == []                                              # one plan stays one plan
    many = plan_groups.split([*plan(40_000, 0), *plan(0, 0), *plan(80_000, 0)])
    assert [g['id'] for g in many] == ['plan-1', 'plan-2', 'plan-3'] and many[0]['bounds'][0] < 0 < many[1]['bounds'][0] < many[2]['bounds'][0]


if __name__ == '__main__':
    for name, test in [(n, t) for n, t in list(globals().items()) if n.startswith('test_')]:
        test()
        print(f'[PASS] {name}')
    print('\nALL QUOTATION TESTS PASSED.')
