"""Stage 3 furniture design: a synthetic two-bathroom flat through the real page code, the real Citron process and the
real drawing rules.

What a client would refuse must not come back: a bathroom without a shower, a glass box, a seat in the guest bathroom, a
kitchen without a sink or with the stove under the window, a bedroom without a wardrobe, two fridges or none, a home without any
kitchen.

Usage: .venv/bin/python -B 工作台/chinotto/bench/test_layout_design.py   (about 10 s, no browser)
"""
from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile

BENCH = Path(__file__).resolve().parent
WORKBENCH = BENCH.parents[1]
STATIC = WORKBENCH / 'static'
JSC = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc'
for folder in (WORKBENCH.parent / 'tools', WORKBENCH):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import chinotto  # noqa: E402
from chinotto import floor  # noqa: E402
import furnlib  # noqa: E402
import modern_pieces  # noqa: E402
import place_layout  # noqa: E402
import production  # noqa: E402
from citron_bridge import run_citron_layout  # noqa: E402
from layout_geometry import Room  # noqa: E402
from layout_settle import settle_layout  # noqa: E402
from mep_bridge import solve_mep  # noqa: E402
from recognition import DrawingError  # noqa: E402

rect = lambda x0, y0, x1, y1: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def flat() -> list[dict]:
    """12.4 x 9 m: living room west with the front door, a corridor through the middle, kitchen and main suite south of it,
    two bedrooms and the guest bathroom north, a balcony before the living room."""
    rooms = {'客厅': rect(0, 0, 4000, 9000), '阳台': rect(0, -1700, 4000, -200), '厨房': rect(4200, 0, 6600, 3600),
             '主卧': rect(8800, 0, 12400, 3600), '主卫': rect(6800, 0, 8600, 3000), '过道': rect(4200, 3800, 12400, 5000),
             '次卧1': rect(4200, 5200, 7400, 9000), '客卫': rect(7600, 5200, 9300, 8000), '次卧2': rect(9500, 5200, 12400, 9000)}
    solids = [rect(-200, -200, 0, 7700), rect(-200, 8700, 0, 9200), rect(4000, -200, 4200, 3900), rect(4000, 4900, 4200, 9200), rect(6600, 0, 6800, 3600),
              rect(8600, 0, 8800, 1900), rect(8600, 2800, 8800, 3600), rect(6800, 3000, 8600, 3600), rect(4200, 3600, 4900, 3800), rect(6400, 3600, 9000, 3800),
              rect(9900, 3600, 12600, 3800), rect(4200, 5000, 5000, 5200), rect(5900, 5000, 7800, 5200), rect(8600, 5000, 9700, 5200), rect(10600, 5000, 12600, 5200),
              rect(7400, 5200, 7600, 9200), rect(9300, 5200, 9500, 9200), rect(7600, 8000, 9300, 8200), rect(12400, -200, 12600, 9200), rect(-200, 9000, 12600, 9200),
              rect(4200, -200, 12600, 0), rect(-200, -200, 600, 0), rect(3400, -200, 4000, 0)]
    out = [{'id': f'r{i}', 'kind': 'balcony' if n == '阳台' else 'room', 'name': n, 'points': p} for i, (n, p) in enumerate(rooms.items())]
    out += [{'id': f'w{i}', 'kind': 'wall-partition', 'solid': True, 'points': p} for i, p in enumerate(solids)]
    lines = {'window': [(4700, -100, 6100, -100), (9800, -100, 11600, -100), (7200, -100, 8000, -100), (4900, 9100, 6700, 9100), (10100, 9100, 11800, 9100), (0, -1800, 4000, -1800)],
             'opening': [(600, -100, 3400, -100)],
             'door': [(4900, 3700, 6400, 3700), (4100, 3900, 4100, 4900), (9000, 3700, 9900, 3700), (8700, 1900, 8700, 2800), (5000, 5100, 5900, 5100),
                      (7800, 5100, 8600, 5100), (9700, 5100, 10600, 5100), (-100, 7700, -100, 8700)]}
    for kind, rows in lines.items():
        out += [{'id': f'{kind}{i}', 'kind': kind, 'points': [[a, b], [c, d]]} for i, (a, b, c, d) in enumerate(rows)]
    return out


def page_code(expression: str, given: dict) -> dict:
    """Run an expression with the workbench's own layout-engine.js and mep-engine.js; `given` is in the variable GIVEN."""
    with tempfile.TemporaryDirectory(prefix='cad-design-') as temp:
        data, code = Path(temp) / 'given.json', Path(temp) / 'run.js'
        data.write_text(json.dumps(given), encoding='utf-8')
        code.write_text(f'const GIVEN = JSON.parse(readFile("{data}"));\nprint(JSON.stringify((() => {{ {expression} }})()));', encoding='utf-8')
        run = subprocess.run([JSC, 'home-rules.js', 'feature-geometry.js', 'layout-engine.js', 'mep-engine.js', str(code)], cwd=STATIC, capture_output=True, encoding='utf-8', timeout=30)
    assert run.returncode == 0, run.stdout[-800:] + run.stderr[-800:]
    return json.loads(run.stdout.strip().splitlines()[-1])


def ask(features: list[dict]) -> dict:
    """The request the page sends when stage 3 opens."""
    return page_code('''const plan = LayoutEngine.analyzePlan(GIVEN.features, []); let doors = [];
        for (const z of plan.zones) doors = doors.concat(LayoutEngine.suggestDoors(z, doors));
        return { doors, zones: plan.zones.map(z => LayoutEngine.zoneRequest(z, plan)), solids: plan.solids.map(s => ({ kind: s.kind, points: s.points })),
                 door_polys: doors.map(d => LayoutEngine.doorZoneGeom(d)?.poly).filter(Boolean) };''', {'features': features})


def furnish(request: dict, variant: int = 0) -> list[dict]:
    return run_citron_layout({'mode': 'apartment', 'variant': variant, **{k: request[k] for k in ('zones', 'solids', 'door_polys')}})['items']


def inside(zone: dict, items: list[dict]) -> list[dict]:
    xs, ys = zip(*zone['points'])
    return [i for i in items if min(xs) < i['at'][0] < max(xs) and min(ys) < i['at'][1] < max(ys)]


def check_home(zones: dict[str, dict], items: list[dict], what: str) -> None:
    kinds = {name: {i['type']: i for i in inside(z, items)} for name, z in zones.items()}
    for bath, squat in (('主卫', False), ('客卫', True)):
        have = kinds[bath]
        assert {'toilet', 'shower', 'basin'} <= set(have), f'{what}: {bath} 只有 {sorted(have)}'
        assert modern_pieces.is_squat(have['toilet']['piece']) == squat, f'{what}: {bath} 的便器不对 {have["toilet"]}'
        assert modern_pieces.is_open_shower(have['shower']['piece']), f'{what}: {bath} 不是开放淋浴'
    kitchen = kinds['厨房']
    assert {'counter', 'sink', 'stove'} <= set(kitchen), f'{what}: 厨房只有 {sorted(kitchen)}'
    stove = kitchen['stove']
    assert not (stove['back'] == 'S' and 4700 - 150 < stove['at'][0] < 6100 + 150), f'{what}: 灶台在窗下'
    for room in ('主卧', '次卧1', '次卧2'):
        assert {'bed', 'wardrobe'} <= set(kinds[room]), f'{what}: {room} 只有 {sorted(kinds[room])}'
        assert max(i['w'] for i in inside(zones[room], items) if i['type'] == 'wardrobe') >= 1500, f'{what}: {room} 衣柜太短'
    assert {'dining set', 'tv cabinet'} <= set(kinds['客厅']) and {'sofa', 'sofa (L / with table)'} & set(kinds['客厅']), f'{what}: 客厅 {sorted(kinds["客厅"])}'
    for only in ('fridge', 'washing machine', 'shoe cabinet'):
        assert sum(i['type'] == only for i in items) == 1, f'{what}: {only} × {sum(i["type"] == only for i in items)}'
    sofa = next(i for i in items if i['type'].startswith('sofa'))
    tv = kinds['客厅']['tv cabinet']
    axis = 0 if sofa['back'] in 'NS' else 1
    assert abs(sofa['at'][axis] - tv['at'][axis]) < 60 and {sofa['back'], tv['back']} in ({'N', 'S'}, {'E', 'W'}), f'{what}: 电视不对沙发'


def carried_through(features: list[dict], request: dict, items: list[dict], what: str, few: int = 0) -> list[str]:
    """What the later steps make of a layout: nothing to repair, at most `few` notes on the page, every outlet on a wall, no
    two pipes touching. Returns the uses of all outlets."""
    judged = settle_layout({'features': features, 'spec': {'rooms': [], 'doors': request['doors'], 'items': items}, 'doorPolys': request['door_polys'], 'fix': True})
    assert not judged['issues'] and not judged['changes'], f'{what} 还要修: {judged["changes"]} {judged["issues"]}'
    live = page_code('''const plan = LayoutEngine.analyzePlan(GIVEN.features, []); const v = LayoutEngine.validate(plan, GIVEN.doors, GIVEN.items);
        return [...v.roomStates.values()].flatMap(s => [...s.errors, ...s.warnings]).map(m => m.msg);''', {'features': features, 'doors': request['doors'], 'items': items})
    assert len(live) <= few, f'{what} 页面提醒: {live}'
    spec = page_code('const plan = LayoutEngine.analyzePlan(GIVEN.features, []); return MepEngine.derivePlan(plan, GIVEN.items, GIVEN.doors, {});',
                     {'features': features, 'doors': request['doors'], 'items': items})
    loose = page_code('''const plan = LayoutEngine.analyzePlan(GIVEN.features, []);
        return GIVEN.terminals.filter(t => t.facing && t.system !== 'lighting').filter(t => { const p = [t.p[0] - t.facing[0] * 60, t.p[1] - t.facing[1] * 60];
          const z = LayoutEngine.findZoneForPoint(plan, p); return z && z.name !== t.room; }).map(t => t.use);''', {'features': features, 'terminals': spec['terminals']})
    assert not loose, f'{what} 点位背后没有墙: {loose}'
    panes = [f['points'] for f in features if f['kind'] == 'window']
    high = [t['use'] for t in spec['terminals'] if t.get('device_type') == 'socket' and t['p'][2] > 850
            and any(min(a[0], b[0]) - 120 < t['p'][0] < max(a[0], b[0]) + 120 and min(a[1], b[1]) - 120 < t['p'][1] < max(a[1], b[1]) + 120 for a, b in panes)]
    assert not high, f'{what} 插座装在窗上: {high}'
    answer = solve_mep({'features': features, 'layoutSpec': {'items': items, 'doors': request['doors'], 'rooms': []}, 'mepSpec': spec, 'name': '测试'})
    solved, use = answer['summary'], {t['id']: t['use'] for t in spec['terminals']}
    stray = [use[p['target_terminal']] for p in answer['scene']['pipes'] if p['asset'] == 'EL-K' and '卧' in use.get(p.get('target_terminal'), '')]
    assert not stray, f'{what} 卧室插座接到了厨房专线: {stray}'
    assert not solved['clashes'] and not solved['unrouted'], f'{what} 管线: {solved}'
    return [t['use'] for t in spec['terminals']]


def test_home() -> None:
    features = flat()
    request = ask(features)
    zones = {z['name']: z for z in request['zones']}
    assert [zones[n]['squat'] for n in ('主卫', '客卫')] == [False, True], 'the guest bathroom gets the squat pan'
    seen = []
    for variant in range(3):
        items = furnish(request, variant)
        check_home(zones, items, f'方案{variant + 1}')
        carried_through(features, request, items, f'方案{variant + 1}', few=2 if variant else 0)
        seen.append(sorted((i['type'], i['back'], round(i['at'][0], -2), round(i['at'][1], -2)) for i in items))
    assert seen[0] != seen[1] != seen[2], '换一套方案没有变化'
    assert furnish(request) == furnish(request), '同一张图两次结果不同'
    print('[PASS] a two-bathroom flat is complete, needs no repair, its pipes do not meet, and another plan is another plan')


def test_open_kitchen() -> None:
    """A home drawn without a kitchen gets an open one in the living room, with its water, gas heater and sockets."""
    walled = (rect(4000, -200, 4200, 3900), rect(4200, 3600, 4900, 3800), rect(6400, 3600, 9000, 3800))
    base = [f for f in flat() if f.get('name') != '厨房' and f['points'] not in walled and f['points'] != [[4900, 3700], [6400, 3700]]]
    next(f for f in base if f.get('name') == '客厅')['points'] = [[0, 0], [6600, 0], [6600, 3600], [4000, 3600], [4000, 9000], [0, 9000]]
    base += [{'id': f'k{i}', 'kind': 'wall-partition', 'solid': True, 'points': p} for i, p in enumerate((rect(4000, 3600, 4200, 3900), rect(4200, 3600, 9000, 3800)))]
    shaft = {'id': 'flue', 'kind': 'flue', 'solid': True, 'points': rect(6250, 3200, 6600, 3600)}
    for what, features in (('没有烟道', base), ('有烟道', [*base, shaft])):
        request = ask(features)
        items = furnish(request)
        have = {i['type']: i for i in items}
        assert {'counter', 'sink', 'stove', 'fridge', 'dining set', 'tv cabinet'} <= set(have), f'{what}: 只有 {sorted(have)}'
        assert sum(i['type'] == 'fridge' for i in items) == 1 and all(have[t]['at'][0] > 3900 for t in ('sink', 'stove')), f'{what}: 厨房不在有窗的凹位 {items}'
        assert what == '没有烟道' or math.dist(have['stove']['at'], (6425, 3400)) < 1900, f'{what}: 灶台离烟道太远 {have["stove"]}'
        uses = carried_through(features, request, items, what, few=1)
        assert {'热水器出水', '客厅·水槽热水', '客厅·水槽冷水', '客厅·抽油烟机插座', '客厅·冰箱专用插座', '客厅·厨房灯'} <= set(uses), uses
    print('[PASS] a home without a kitchen gets an open one by the window or the flue, with hot water and its sockets')


def test_balcony_orders() -> None:
    """The balcony floor is laid in the best order: leaving hopeless orders unfinished must not change what comes out."""
    case, plan, tried = (BENCH / 'cases' / 'case_apt112.json').read_text(encoding='utf-8'), floor.FloorPlanner._plan_in_order, []

    def all_of_them(self, room, order, guests, reached, limit):
        tried.append(order)
        return plan(self, room, order, guests, {(): reached[()]}, None)
    quick = chinotto.solve_case(json.loads(case))['scene']['pipes']
    floor.FloorPlanner._plan_in_order = all_of_them
    try:
        full = chinotto.solve_case(json.loads(case))['scene']['pipes']
    finally:
        floor.FloorPlanner._plan_in_order = plan
    assert len(tried) > 3 and quick == full, f'剪枝改变了管线（试了 {len(tried)} 种）'
    print(f'[PASS] the quick search of the balcony floor gives the same pipes as trying all {len(tried)} orders to the end')


def test_one_room() -> None:
    """Redesigning one room keeps the rest of the home in mind."""
    features = flat()
    request = ask(features)
    zones = {z['name']: z for z in request['zones']}
    items = furnish(request)
    others = [i for i in items if i not in inside(zones['客卫'], items)]
    again = run_citron_layout({'mode': 'room', 'zone': zones['客卫'], 'zones': request['zones'], 'solids': request['solids'],
                               'door_polys': request['door_polys'], 'other_items': others, 'variant': 1})['items']
    kinds = {i['type']: i for i in again}
    assert {'toilet', 'shower', 'basin'} == set(kinds) and modern_pieces.is_squat(kinds['toilet']['piece']), again
    lone = ask([f for f in features if f.get('name') != '客卫'])
    assert not any(z['squat'] for z in lone['zones']), 'the only bathroom of a home keeps its seat'
    print('[PASS] one room again: same fixtures, no second washing machine; a single bathroom keeps its seat')


def test_fixtures_on_the_page() -> None:
    """Water, sockets and free space of a squat pan and an open shower, as the page derives them."""
    items = [{'type': 'toilet', 'piece': '蹲便器_500x750', 'label': '蹲便器', 'w': 500, 'd': 750, 'back': 'N', 'at': [8300, 7625]},
             {'type': 'shower', 'w': 900, 'd': 900, 'back': 'S', 'at': [7200, 450]},
             {'type': 'toilet', 'piece': '马桶_405x700', 'w': 400, 'd': 700, 'back': 'E', 'at': [8250, 2000]}]
    out = page_code('''const plan = LayoutEngine.analyzePlan(GIVEN.features, []); const spec = MepEngine.derivePlan(plan, GIVEN.items, [], {});
        const shower = { ...GIVEN.items[1], piece: LayoutEngine.tailoredPiece(GIVEN.items[1], plan) };
        return { uses: spec.terminals.map(t => t.use), piece: shower.piece, drain: LayoutEngine.showerDrain(shower),
                 moved: LayoutEngine.tailoredPiece({ ...shower, w: 1800, at: [7700, 450] }, plan), sides: LayoutEngine.itemClearanceZones(shower).map(z => z.side) };''',
                    {'features': flat(), 'items': items})
    guest = [u for u in out['uses'] if u.startswith('客卫·') and '灯' not in u and '开关' not in u]
    assert '客卫·蹲便器冷水角阀' in guest and not any('热水' in u or '马桶' in u for u in guest), guest
    assert '主卫·智能马桶插座' in out['uses'] and {'主卫·花洒冷水', '主卫·花洒热水'} <= set(out['uses']), out['uses']
    assert out['piece'] == '开放淋浴_900x900_LF' and set(out['sides']) == {'left', 'front'}, out      # back and right side stand on walls
    assert out['moved'] == '开放淋浴_1800x900_F', out['moved']
    x0, y0 = 7200 - 450, 0
    assert x0 < out['drain'][0] < x0 + 900 and y0 < out['drain'][1] < y0 + 900, out['drain']
    print('[PASS] a squat pan gets cold water and no socket, an open shower hot and cold, a drain and no glass door')


def test_pieces() -> None:
    """Every offered piece is drawn at the size in its name, by the same code that draws the sheets."""
    room = Room({'name': '客厅', 'poly': [(0, 0), (9000, 0), (9000, 9000), (0, 9000)]})
    names = [*modern_pieces.OFFERED, '开放淋浴_1129x1650_LR', '一体盆浴室柜_1637x450']
    for name in names:
        piece = furnlib.find(name)
        assert piece and piece['name'] == name, name
        row = {'type': piece['type'], 'piece': name, 'w': piece['w'], 'd': piece['d'], 'back': 'S', 'at': [4500, 4500]}
        said: list[str] = []
        item = place_layout.resolve_item(row, [room], said)
        xs, ys = zip(*(p for _, line in item.placed for p in line))
        assert item.placed and not said, f'{name}: {said or "没有画出来"}'
        assert max(xs) - min(xs) <= piece['w'] + 6 and max(ys) - min(ys) <= piece['d'] + 6, f'{name} 画出了自己的外框'
        for _, line in item.placed:                      # a long side must stay straight: only round things are arcs
            if furnlib.is_curve(line):
                size = [max(v) - min(v) for v in zip(*line)]
                assert max(size) < 900 and max(size) < 1.6 * max(1, min(size)), f'{name}: 直边会被画成弧线'
    assert modern_pieces.is_open_shower(furnlib.pick('shower', 1000, 1200)['name']), 'a shower without a name is an open one'
    assert furnlib.find('淋浴_900x900') and not modern_pieces.is_open_shower('淋浴_900x900'), 'the glass box can still be asked for'
    assert math.isclose(modern_pieces.resized('开放淋浴_900x900_FR', 1000, 800)['w'], 1000) and modern_pieces.resized('蹲便器_500x750', 600, 800) is None
    sofa = {'type': 'sofa', 'piece': '现代沙发_2400x950', 'w': 2400, 'd': 950, 'back': 'S', 'at': [2000, 500]}
    row = {'type': 'sofa', 'box': [[x + production.DRAFT_SHEET_PITCH, y] for x, y in rect(800, 25, 3200, 975)]}
    production._all_drawn({'items': [row]}, {'items': [sofa]})
    try:
        production._all_drawn({'items': []}, {'items': [sofa]})
    except DrawingError as exc:
        assert '沙发' in str(exc)
    else:
        raise AssertionError('a sheet with a piece missing went out')
    print(f'[PASS] {len(names)} modern pieces are drawn to size with straight sides, and none can be lost on the way to the sheet')


if __name__ == '__main__':
    test_pieces()
    test_fixtures_on_the_page()
    test_home()
    test_open_kitchen()
    test_balcony_orders()
    test_one_room()
    print('\nALL LAYOUT DESIGN CHECKS PASSED.')
