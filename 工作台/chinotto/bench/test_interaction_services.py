"""Services behind the workbench's interactions: layout settling, wall pieces, project files and plain wording.

Usage: .venv/bin/python -B 工作台/chinotto/bench/test_interaction_services.py   (a few seconds, no browser)
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import sys
import tempfile

WORKBENCH = Path(__file__).resolve().parents[2]
for folder in (WORKBENCH.parent / 'tools', WORKBENCH):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

import project_store as store  # noqa: E402
from layout_settle import settle_layout  # noqa: E402
from plain_text import plain_report, plain_todo, simplified  # noqa: E402
from recognition import DrawingError  # noqa: E402
from room_derivation import derive_rooms  # noqa: E402
from wall_cut import preview_cuts  # noqa: E402
from wall_segments import segment_walls  # noqa: E402

rect = lambda x0, y0, x1, y1: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _bedroom(items, **extra):
    features = [{'id': 'r1', 'kind': 'room', 'name': '主卧', 'points': rect(0, 0, 4200, 3600)},
                {'id': 'w1', 'kind': 'wall-partition', 'solid': True, 'points': rect(-200, -200, 0, 3800)}]
    spec = {'rooms': [{'name': '主卧', 'label': [2100, 1800]}], 'doors': [], 'items': items}
    return settle_layout({'features': features, 'spec': spec, **extra})


def test_settle() -> None:
    bed = {'type': 'bed', 'w': 1800, 'd': 2000, 'back': 'N', 'at': [2100, 2595]}
    robe = {'type': 'wardrobe', 'w': 1800, 'd': 600, 'back': 'N', 'at': [600, 3295]}           # through the wall and the bed
    found = _bedroom([bed, robe])
    assert found['issues'] and found['items'] == [bed, robe] and not found['changes'], found
    assert all('「' in r and not any(c in r for c in '與牆壓') for i in found['issues'] for r in i['reasons']), found['issues']
    fixed = _bedroom([bed, robe], fix=True)
    assert not fixed['issues'] and len(fixed['items']) == 2 and fixed['changes'], fixed
    assert fixed['items'][0]['at'] == bed['at'], 'the bed must not give way to the wardrobe'
    mine = _bedroom([bed, robe], fix=True, fixOnly=[0])
    assert mine['items'][1]['at'] == robe['at'], 'a piece outside fixOnly was changed'
    clean = _bedroom([bed], fix=True)
    assert clean['items'] == [bed] and not clean['changes'], 'a valid layout must come back unchanged'
    door = {'at': [600, -100], 'type': 'swing', 'hinge': 'W', 'open': 'N', 'width': 900}                     # range x 150-1050, y 0-900
    opening = {'id': 'd1', 'kind': 'door', 'points': [[150, -100], [1050, -100]]}
    low = {'type': 'desk', 'w': 1200, 'd': 600, 'back': 'S', 'at': [1500, 305]}                             # its corner stands in that range
    base = [{'id': 'r1', 'kind': 'room', 'name': '主卧', 'points': rect(0, 0, 4200, 3600)},
            {'id': 'w1', 'kind': 'wall-partition', 'solid': True, 'points': rect(-200, -200, 0, 3800)}, opening]
    ask = lambda **kw: settle_layout({'features': base, 'spec': {'rooms': [], 'doors': [door], 'items': [low]}, **kw})
    told = ask()
    assert told['items'] == [low] and '开门的范围' in told['notes'][0]['texts'][0], told
    eased = ask(fix=True)
    assert not eased['notes'] and eased['items'][0]['at'][1] == 305 and eased['items'][0]['at'][0] - 600 >= 1020, eased
    print('[PASS] layout settling: finds, repairs with the least change, leaves the rest alone')


def _flat():
    # one recognised wall body shaped like a T: a long wall over three rooms with a partition hanging from it
    body = [[0, 3000], [8000, 3000], [8000, 3200], [0, 3200]]
    body = [[0, 3000], [3900, 3000], [3900, 0], [4100, 0], [4100, 3000], [8000, 3000], [8000, 3200], [0, 3200]]
    rooms = [('a', '主卧', rect(0, 0, 3900, 3000)), ('b', '次卧', rect(4100, 0, 8000, 3000)), ('c', '客厅', rect(0, 3200, 8000, 7000))]
    return body, rooms


def test_wall_pieces() -> None:
    body, rooms = _flat()
    out = segment_walls({'walls': [{'id': 'w', 'points': body}], 'rooms': [{'id': i, 'points': p} for i, _, p in rooms]})['walls']['w']
    pairs = sorted(tuple(sorted(s['sides'])) for s in out['segments'])
    assert pairs == [('a', 'b'), ('a', 'c'), ('b', 'c')], out['segments']
    pins = [{'pinId': f'pin-{i}', 'baseSpaceId': i, 'xy': [p[0][0] + 500, p[0][1] + 500], 'name': n, 'kind': 'room'} for i, n, p in rooms]
    for seg in out['segments']:
        cut = preview_cuts([{'wall': {'points': body, 'holes': []}, 'cuts': [seg['points']]}])[0]
        wall = {'id': 'w', 'kind': 'wall-partition', 'solid': True, 'status': 'existing', 'points': body, 'cuts': [seg['points']],
                'cutTags': ['wall'], 'remaining': cut['remaining'], 'removed': cut['removed']}
        model = {'rev': 1, 'baseSpaces': [{'id': i, 'kind': 'room', 'points': p} for i, _, p in rooms], 'walls': [wall],
                 'openings': [], 'structures': [], 'roomPins': pins}
        areas = {r['pinId']: r['area'] for r in derive_rooms(model)['rooms']}
        third = next(f'pin-{i}' for i, _, _ in rooms if i not in seg['sides'])
        assert len(areas) == 2 and third in areas, (seg['sides'], areas)
        doors = derive_rooms({**model, 'walls': [{**wall, 'cutTags': ['door']}]})['rooms']
        assert len(doors) == 3, 'a door, however wide, never merges rooms'
    print('[PASS] wall pieces: one per pair of rooms; removing one joins exactly those two')


def test_projects() -> None:
    with tempfile.TemporaryDirectory() as folder:
        os.environ['ATLAS_PROJECTS_DIR'] = folder
        try:
            base = {'dxf': base64.b64encode(b'0\nEOF\n').decode(), 'drawing': {'source': 's'}, 'unit': 'mm'}
            row = {'id': 'p-test-0001', 'meta': {'name': '我家', 'stage': 'wall', 'rooms': 3, 'source': 's'}}
            store.save_project({**row, 'work': {'n': 1}, 'base': base})
            store.save_project({**row, 'work': {'n': 2}})
            assert store.load_project('p-test-0001')['work'] == {'n': 2} and store.list_projects()[0]['name'] == '我家'
            from unittest.mock import patch
            directory = Path(folder) / row['id']
            write = store._write
            def fail_index(path, data):
                if path.name == 'project.json':
                    raise OSError('interrupted')
                write(path, data)
            with patch.object(store, '_write', side_effect=fail_index):
                try:
                    store.save_project({**row, 'meta': {'name': 'changed'}, 'work': {'n': 3}})
                except OSError:
                    pass
                else:
                    raise AssertionError('expected interrupted save')
            saved = store.load_project(row['id'])
            assert saved['work'] == {'n': 2} and saved['meta']['name'] == store.list_projects()[0]['name'] == '我家'
            manifest = store._read(directory / 'project.json')
            (directory / manifest['_slot']).write_text('{"n": 3', encoding='utf-8')
            assert store.load_project(row['id'])['work'] == {'n': 1}
            # Pre-snapshot projects have a plain metadata file and work.json.
            write(directory / 'project.json', store._json(row['meta']))
            assert store.load_project(row['id'])['work'] == {'n': 1}
            store.save_project({**row, 'work': {'n': 4}})
            assert store.load_project(row['id'])['work'] == {'n': 4}
            for bad in ('../x', 'a', 'P-TEST-0001/..', None):
                try:
                    store.load_project(bad)
                    raise AssertionError(f'accepted {bad!r}')
                except DrawingError:
                    pass
            assert store.delete_project({'id': 'p-test-0001'})['projects'] == []
            assert list((Path(folder) / store.TRASH).glob('p-test-0001-*/source.dxf')), 'deleting must only move the project'
        finally:
            del os.environ['ATLAS_PROJECTS_DIR']
    print('[PASS] projects: saved, reopened, recovered, moved to the trash')


def test_wording() -> None:
    rows = plain_todo('\n'.join([
        '[灯具] x dropped down 客厅 (99485,5862): within 100 of a wall / partition',
        '[灯具] x dropped down 客厅 (101245,5862): within 100 of a wall / partition',
        '[插座] ! washing machine@阳台 (F025) 插座未落位，待核',
        '[插座] note: 洗衣机: washing machine @43548,6122 後面沒有牆，沒放',
        '[插座] note: 某個以前沒見過的提醒 @43548,6122',
        '[附加输出] 面积图：12 个房间，合计 98.2 m²']))
    texts = [r['text'] for r in rows]
    assert '有灯离墙太近，没有画：客厅（2 处）' in texts and '阳台的洗衣机没有插座，请指定位置' in texts, texts
    assert '某个以前没见过的提醒' in texts, 'an unknown line must still come through'
    assert len(texts) == 3, texts
    report = plain_report('布置檢查（布置.json）：29 件\n· 擋推拉門：沙发_2716x900（門 [8715, 10660]）\n· FAIL 1：nightstand 沒有完整落在 主卧 室內（壓牆或進了別間）外框 [1, 2, 3, 4]\nFAIL 1 處：請')
    assert report.splitlines() == ['✕ 床头柜 没有完整落在 主卧 室内（压墙或进了别间）'], report
    assert simplified('強電線管離牆') == '强电线管离墙', simplified('強電線管離牆')
    print('[PASS] wording: grouped, readable, nothing hidden')


if __name__ == '__main__':
    test_settle()
    test_wall_pieces()
    test_projects()
    test_wording()
    print('\nALL INTERACTION SERVICE TESTS PASSED.')
