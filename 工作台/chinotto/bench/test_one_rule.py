"""One question, one answer: the same room names put to every module that has to judge a room.

A bathroom called 洗手间 used to be a bathroom on the page, a dry room for the pipes and a room for beds on the drawing.
Each rule looked right on its own, so only asking all of them the same thing shows it. Run after any change to
static/home-rules.js or to a module that asks what a room is.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
STATIC = ROOT / '工作台' / 'static'
JSC = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc'
sys.path[:0] = [str(ROOT / '工作台'), str(ROOT / 'tools')]

from shapely.geometry import Polygon  # noqa: E402

import borders  # noqa: E402
import gen_floor  # noqa: E402
import home_rules  # noqa: E402
import mep_bridge  # noqa: E402
import place_layout  # noqa: E402
from chinotto.geometry import build_arch_model  # noqa: E402
from production import build_workbench_survey  # noqa: E402
from quote import quantities  # noqa: E402
from room_derivation import derive_rooms  # noqa: E402

NAMES = {
    'bathroom': '卫生间 主卫 客卫 公卫 洗手间 厕所 浴室 淋浴间 衛生間 主卧卫生间',
    'kitchen': '厨房 中厨 西厨 开放式厨房 餐厨 廚房',
    'master-bed': '主卧 主臥', 'bedroom': '次卧 卧室 客卧 儿童房 老人房 客房 保姆房 兒童房',
    'living': '客厅 起居室 客廳', 'living-dining': '客餐厅 客厅／餐厅', 'dining': '餐厅 餐廳', 'entry': '玄关 门厅 入户花园 玄關',
    'hallway': '过道 走廊 過道', 'study': '书房 多功能房 主卧书房 書房', 'storage': '衣帽间 储藏间 主卧衣帽间 儲藏間', 'laundry': '洗衣房 家政间',
    'balcony': '阳台 露台 生活阳台 家政阳台 主卧阳台 客厅阳台 厨房阳台 陽台', 'other': '茶室 电梯厅 楼梯间 管井',
}
ROOMS = [(kind, name) for kind, names in NAMES.items() for name in names.split()]
QUOTED = {'bathroom': 'bath', 'kitchen': 'kitchen', 'master-bed': 'bed', 'bedroom': 'bed', 'balcony': 'balcony'}
FLOORS = {'bathroom': 'wet', 'balcony': 'wet', 'laundry': 'wet', 'kitchen': 'kitchen', 'master-bed': 'warm', 'bedroom': 'warm', 'study': 'warm',
          'storage': 'warm', 'other': None}


def square(k: int, name: str) -> dict:
    x = k * 4000
    return {'id': f'r{k}', 'kind': 'room', 'name': name, 'points': [[x, 0], [x + 3000, 0], [x + 3000, 3000], [x, 3000]]}


def in_browser(expression: str, given) -> list:
    with tempfile.TemporaryDirectory(prefix='cad-rule-') as temp:
        data, code = Path(temp) / 'given.json', Path(temp) / 'run.js'
        data.write_text(json.dumps(given), encoding='utf-8')
        code.write_text(f'const GIVEN = JSON.parse(readFile("{data}"));\nprint(JSON.stringify({expression}));', encoding='utf-8')
        run = subprocess.run([JSC, 'home-rules.js', 'feature-geometry.js', 'layout-engine.js', 'mep-engine.js', str(code)], cwd=STATIC,
                             capture_output=True, encoding='utf-8', timeout=30)
    assert run.returncode == 0, run.stdout[-600:] + run.stderr[-600:]
    return json.loads(run.stdout.strip().splitlines()[-1])


def expect(what: str, answers: dict[str, object], wanted) -> None:
    wrong = {name: (answers.get(name), wanted(kind)) for kind, name in ROOMS if name in answers and answers[name] != wanted(kind)}
    print(f'[{"FAIL" if wrong else "PASS"}] {what}' + (f': {wrong}' if wrong else f' ({len(answers)} names)'))
    assert not wrong


def test_every_module_agrees() -> None:
    features = [square(k, name) for k, (_, name) in enumerate(ROOMS)]
    shown = in_browser('GIVEN.map(n => HomeRules.roomKind(n))', [name for _, name in ROOMS])
    expect('the page', dict(zip([n for _, n in ROOMS], shown)), lambda kind: kind)

    served = derive_rooms({'baseSpaces': features, 'walls': [], 'openings': [], 'fixed': [],
                           'roomPins': [{'pinId': f['id'], 'name': f['name'], 'kind': 'room', 'xy': [f['points'][0][0] + 1500, 1500]} for f in features]})
    expect('rooms after a change of walls', {r['name']: r['category'] for r in served['rooms']}, lambda kind: kind)

    case = mep_bridge.build_construction_case({'features': features, 'mepSpec': {}, 'layoutSpec': {}})
    ceilings = {c['name']: (c['kind'], c['level']) for c in case['ceilings']}
    drawn = in_browser('GIVEN.map(n => HomeRules.usualCeiling(HomeRules.roomKind(n)))', [name for _, name in ROOMS])
    page = {name: (c['kind'], c.get('levelM')) for (_, name), c in zip(ROOMS, drawn)}
    expect('usual ceilings of the pipes', ceilings, home_rules.usual_ceiling)
    expect('usual ceilings of the page', page, home_rules.usual_ceiling)

    arch = build_arch_model(case)
    expect('wet rooms of the pipes', {r.name: (r.is_bath, r.is_kitchen) for r in arch.rooms}, lambda kind: (kind == 'bathroom', kind == 'kitchen'))

    bill = quantities({'rooms': features, 'features': [], 'settings': {}})
    expect('the quotation', {r['name']: r['group'] for r in bill['rooms'] if home_rules.room_kind(r['name']) in QUOTED}, QUOTED.get)

    expect('floors on the drawing', {n: gen_floor.kind(n) for _, n in ROOMS}, lambda kind: FLOORS.get(kind, 'public'))
    refused = {}
    for (_, name), f in zip(ROOMS, features):
        rooms = [place_layout.Room(r) for r in build_workbench_survey([f])['rooms']]
        x = f['points'][0][0]
        bed = place_layout.resolve_item({'type': 'bed', 'w': 1500, 'd': 2000, 'back': 'N', 'at': [x + 1500, 1900]}, rooms, [])
        refused[name] = any('不能在' in why for _, why in place_layout.hard_fails({'barriers': []}, rooms, [bed]))
    expect('where the drawing refuses a bed', refused, lambda kind: kind in ('bathroom', 'kitchen', 'balcony', 'laundry', 'hallway'))


def test_names_are_the_same_everywhere() -> None:
    """Rooms are matched by name between the page, the pipes and the drawing: a number off by one loses what the user set."""
    given = [square(0, ''), {**square(1, ''), 'kind': 'balcony'}, square(2, ''), square(3, '次卧'), square(4, '次卧'), square(5, '次卧2'), square(6, '房间1')]
    page = in_browser('LayoutEngine.analyzePlan(GIVEN, []).zones.map(z => z.name)', given)
    pipes = [r['name'] for r in mep_bridge.build_construction_case({'features': given, 'mepSpec': {}, 'layoutSpec': {}})['rooms']]
    sheet = [r['name'] for r in build_workbench_survey(given)['rooms']]
    assert sorted(page) == sorted(pipes) == sorted(sheet), (page, pipes, sheet)
    print(f'[PASS] page, pipes and drawing call the rooms alike: {"、".join(pipes)}')


def test_open_borders_agree() -> None:
    """A kitchen corner in a living room: where the page sees no wall, the quotation and the drawing see none either."""
    for gap, seen in ((0, 6000), (30, 6000), (100, 0)):                 # drawn on one line, drawn a little apart, a wall between
        k = 3000 + gap
        living = {'id': 'a', 'kind': 'room', 'name': '客厅', 'points': [[0, 0], [6000 + gap, 0], [6000 + gap, 3000], [3000, 3000], [3000, 6000 + gap], [0, 6000 + gap]]}
        kitchen = {'id': 'b', 'kind': 'room', 'name': '厨房', 'points': [[k, k], [k + 3000, k], [k + 3000, k + 3000], [k, k + 3000]]}
        page = in_browser("LayoutEngine.analyzePlan(GIVEN, []).zones.map(z => [z.edges.filter(e => e.isOpen).reduce((s, e) => s + e.len, 0), z.openTo.length])", [living, kitchen])
        a, b = Polygon(living['points']), Polygon(kitchen['points'])
        assert abs(borders.open_length(b, a) - seen) < 90 and abs(page[1][0] - seen) < 90, (gap, borders.open_length(b, a), page)
        assert borders.opens_to(a, b) == borders.opens_to(b, a) == bool(page[0][1]) == bool(page[1][1]) == bool(seen), (gap, page)
    print('[PASS] page, quotation and drawing agree where a room has no wall')


def test_shared_functions_exist() -> None:
    """The page has no build step to notice that a module still calls a shared function by its old name."""
    modules = ('HomeRules', 'FeatureGeometry', 'LayoutEngine', 'MepEngine')
    offered = in_browser(f'({{{", ".join(modules)}}})' + ' && Object.fromEntries(Object.entries({' + ', '.join(modules) + '}).map(([k, v]) => [k, Object.keys(v)]))', [])
    callers = [*STATIC.glob('*.js'), *(ROOT / '工作台' / 'chinotto' / 'bench').glob('*.*s'), *(ROOT / '工作台' / 'chinotto' / 'bench').glob('*.py')]
    lost = {f'{f.name}: {m[1]}.{m[2]}' for f in callers for m in re.finditer(rf'\b({"|".join(modules)})\??\.(\w+)', f.read_text(encoding='utf-8'))
            if m[2] not in offered[m[1]]}
    print(f'[{"FAIL" if lost else "PASS"}] every shared function the page calls exists' + (f': {sorted(lost)}' if lost else ''))
    assert not lost


def test_nobody_keeps_words_of_his_own() -> None:
    """A second list of room words is how it started. Raw text on a drawing is read by plan.py and the recognition; names of
    rooms are only ever judged by home_rules."""
    own = re.compile(r"(re\.(search|compile|match)\(|/\.test\(| in \()[^#\n]*(卫\|浴|卧\||'卫'|'厨'|阳台\|露台|厨\|卫|卧\|书房)")
    files = [*(ROOT / 'tools').glob('*.py'), *(ROOT / '工作台').glob('*.py'), *(ROOT / '工作台' / 'chinotto').glob('*.py'), *STATIC.glob('*.js'),
             *(ROOT / '端到端识别' / 'citron').glob('*.py')]
    reads_text = {'plan.py', 'features.py', 'reslib.py', 'build_dataset.py', 'build_v02_dataset.py', 'build_v03_dataset.py'}
    found = [f'{f.name}:{i}' for f in files if f.name not in reads_text for i, line in enumerate(f.read_text(encoding='utf-8').splitlines(), 1) if own.search(line)]
    print(f'[{"FAIL" if found else "PASS"}] no other list of room words' + (f': {found}' if found else ''))
    assert not found


if __name__ == '__main__':
    test_every_module_agrees()
    test_names_are_the_same_everywhere()
    test_open_borders_agree()
    test_shared_functions_exist()
    test_nobody_keeps_words_of_his_own()
    print('ALL ONE-RULE TESTS PASSED')
