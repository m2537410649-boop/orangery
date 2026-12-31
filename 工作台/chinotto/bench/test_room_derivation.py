"""Unit & real-DXF tests for the pure room derivation engine (`room_derivation.py`).

Covers:
  1. Zero drift on untouched Stage 1 recognition (synthetic + `参考图纸/量房圖3.dxf`)
  2. Demolishing a partition wall merges adjacent rooms (and keeps untouched rooms' geomHash stable)
  3. Partial doorway cut preserves two separate rooms and emits a cut-opening
  4. Building a new partition wall splits one room into two (including <=35mm end-gap sealing)
  5. Moving the new wall shifts net area dynamically between both rooms
  6. Undo restores original rooms, Room Pins, names, and exact geomHash
"""
from __future__ import annotations

import ast
import copy
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
WORKBENCH = ROOT / '工作台'
sys.path.insert(0, str(WORKBENCH))

from shapely.geometry import Polygon

from recognition import analyze
from room_derivation import derive_rooms


def _rect(x0: float, y0: float, x1: float, y1: float) -> list[list[float]]:
    return [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]


def _synthetic_apartment() -> dict:
    """Two-bedroom + living apartment:
    - Living: x in [0, 5000], y in [0, 4000]  (20.00 m2)
    - Partition wall W1 between Living and Study: x in [5000, 5120], y in [0, 4000] (0.48 m2)
    - Study: x in [5120, 8120], y in [0, 4000] (12.00 m2)
    - Load wall W2 between Living and Kitchen: x in [0, 5000], y in [4000, 4200]
    - Kitchen: x in [0, 5000], y in [4200, 6200] (10.00 m2)
    - Door D1 on W1 at x=5060, y=1500..2400; Door D2 on W2 at x=2000..2900, y=4100
    """
    return {
        'rev': 1,
        'baseSpaces': [
            {'id': 'room-living', 'kind': 'room', 'points': _rect(0, 0, 5000, 4000), 'holes': []},
            {'id': 'room-study', 'kind': 'room', 'points': _rect(5120, 0, 8120, 4000), 'holes': []},
            {'id': 'room-kitchen', 'kind': 'room', 'points': _rect(0, 4200, 5000, 6200), 'holes': []},
        ],
        'walls': [
            {'id': 'w-part-1', 'kind': 'wall-partition', 'status': 'existing', 'solid': True,
             'points': _rect(5000, 0, 5120, 4000), 'holes': []},
            {'id': 'w-load-2', 'kind': 'wall-load', 'status': 'existing', 'solid': True,
             'points': _rect(0, 4000, 5000, 4200), 'holes': []},
        ],
        'openings': [
            {'id': 'door-w1', 'kind': 'door', 'points': [[5060, 1500], [5060, 2400]], 'solid': False},
            {'id': 'door-w2', 'kind': 'door', 'points': [[2000, 4100], [2900, 4100]], 'solid': False},
            {'id': 'win-living', 'kind': 'window', 'points': _rect(1000, -180, 3500, 0), 'solid': True},
        ],
        'structures': [],
        'roomPins': [
            {'pinId': 'pin-living', 'xy': [2500, 2000], 'name': '客厅', 'kind': 'room', 'locked': False, 'sourceArea': 20.0},
            {'pinId': 'pin-study', 'xy': [6600, 2000], 'name': '书房', 'kind': 'room', 'locked': False, 'sourceArea': 12.0},
            {'pinId': 'pin-kitchen', 'xy': [2500, 5200], 'name': '厨房', 'kind': 'room', 'locked': False, 'sourceArea': 10.0},
        ],
    }


def _model_from_dxf(dxf_path: Path) -> tuple[dict, list[dict]]:
    res = analyze(dxf_path)
    feats = res['features']
    base_spaces, walls, openings, structures, pins = [], [], [], [], []
    for f in feats:
        k = f.get('kind')
        if k in ('room', 'balcony'):
            poly = Polygon(f['points'], f.get('holes') or [])
            base_spaces.append({'id': f['id'], 'kind': k, 'points': f['points'], 'holes': f.get('holes') or []})
            anchor = f.get('anchor') or [poly.representative_point().x, poly.representative_point().y]
            pins.append({
                'pinId': f"pin-{f['id']}",
                'xy': anchor,
                'name': f.get('name') or '',
                'kind': k,
                'locked': False,
                'sourceArea': round(poly.area / 1e6, 2),
            })
        elif k in ('wall', 'wall-load', 'wall-partition'):
            walls.append({
                'id': f['id'], 'kind': k, 'status': 'existing',
                'solid': bool(f.get('solid', True)),
                'points': f['points'], 'holes': f.get('holes') or [],
            })
        elif k in ('door', 'opening', 'window'):
            openings.append({'id': f['id'], 'kind': k, 'points': f['points'], 'solid': bool(f.get('solid'))})
        elif k in ('column', 'beam', 'beam-edge', 'flue', 'pipe', 'bay-window', 'ac-outdoor'):
            structures.append({'id': f['id'], 'kind': k, 'points': f['points'], 'solid': bool(f.get('solid'))})
    return {
        'rev': 1,
        'baseSpaces': base_spaces,
        'walls': walls,
        'openings': openings,
        'structures': structures,
        'roomPins': pins,
    }, feats


def test_1_zero_drift_and_canonical_hash() -> None:
    model = _synthetic_apartment()
    r1 = derive_rooms(model)
    assert len(r1['rooms']) == 3
    by_pin = {r['pinId']: r for r in r1['rooms']}
    assert by_pin['pin-living']['area'] == 20.0
    assert by_pin['pin-study']['area'] == 12.0
    assert by_pin['pin-kitchen']['area'] == 10.0

    # Vertex rotation & reversal must yield identical geomHash
    m_rot = copy.deepcopy(model)
    m_rot['baseSpaces'][0]['points'] = list(reversed(m_rot['baseSpaces'][0]['points'][2:] + m_rot['baseSpaces'][0]['points'][:2]))
    r2 = derive_rooms(m_rot)
    by_pin2 = {r['pinId']: r for r in r2['rooms']}
    assert by_pin2['pin-living']['geomHash'] == by_pin['pin-living']['geomHash'], 'geomHash drifted on ring rotation'

    # Real DXF zero drift check
    dxf_path = ROOT / '参考图纸' / '量房圖3.dxf'
    dxf_model, feats = _model_from_dxf(dxf_path)
    orig_rooms = [f for f in feats if f['kind'] in ('room', 'balcony')]
    out = derive_rooms(dxf_model)
    assert len(out['rooms']) == len(orig_rooms), f"room count mismatch: {len(out['rooms'])} vs {len(orig_rooms)}"
    for orig in orig_rooms:
        orig_poly = Polygon(orig['points'], orig.get('holes') or [])
        matched = next(r for r in out['rooms'] if r['pinId'] == f"pin-{orig['id']}")
        assert abs(matched['area'] - round(orig_poly.area / 1e6, 2)) < 1e-6, f"area drift on {orig['id']}"
        assert len(matched['points']) == len(orig['points']), f"vertex drift on {orig['id']}"
    print(f"[PASS] test_1_zero_drift_and_canonical_hash (量房圖3: {len(out['rooms'])} rooms, {out['stats']['elapsedMs']}ms)")


def test_2_demolish_merges_rooms_and_prunes_ghost_door() -> None:
    base = _synthetic_apartment()
    r_before = derive_rooms(base)
    kitchen_hash_before = next(r['geomHash'] for r in r_before['rooms'] if r['pinId'] == 'pin-kitchen')

    dem = copy.deepcopy(base)
    dem['rev'] = 2
    dem['walls'][0]['status'] = 'demolished'
    r_after = derive_rooms(dem)
    assert len(r_after['rooms']) == 2, f"expected 2 rooms after merge, got {len(r_after['rooms'])}"
    by_pin = {r['pinId']: r for r in r_after['rooms']}
    assert 'pin-living' in by_pin, '客厅 should win over 书房 as primary Room Pin'
    merged = by_pin['pin-living']
    assert abs(merged['area'] - 32.48) <= 0.02, f"expected ~32.48 m2, got {merged['area']}"
    assert set(merged['derivedFrom']) == {'pin-living', 'pin-study'}
    # Ghost door sitting on demolished wall must be pruned
    assert not any(op['id'] == 'door-w1' for op in r_after['activeOpenings'])
    # Untouched kitchen must keep exact geomHash
    assert by_pin['pin-kitchen']['geomHash'] == kitchen_hash_before
    # Secondary pin marked mergedInto
    study_pin = next(p for p in r_after['roomPins'] if p['pinId'] == 'pin-study')
    assert study_pin['mergedInto'] == 'pin-living'

    # Real DXF merge test on 量房圖3.dxf: demolish the partition wall between the living room and the first bathroom
    dxf_model, _ = _model_from_dxf(ROOT / '参考图纸' / '量房圖3.dxf')
    r_dxf0 = derive_rooms(dxf_model)
    room = {r['name']: r for r in r_dxf0['rooms']}
    beside = lambda w: {n for n, r in room.items() if Polygon(w['points'], w['holes']).buffer(20).intersects(Polygon(r['points']))}
    dxf_dem = copy.deepcopy(dxf_model)
    next(w for w in dxf_dem['walls'] if w['kind'] == 'wall-partition' and beside(w) == {'客厅', '客卫'})['status'] = 'demolished'
    r_dxf1 = derive_rooms(dxf_dem)
    assert len(r_dxf1['rooms']) == len(r_dxf0['rooms']) - 1, f"expected real DXF merge: {len(r_dxf1['rooms'])}"
    after = {r['pinId']: r for r in r_dxf1['rooms']}
    assert after[room['客卫2']['pinId']]['geomHash'] == room['客卫2']['geomHash'], 'untouched 客卫2 geomHash changed unexpectedly'
    merged_dxf = after[room['客厅']['pinId']]
    assert merged_dxf['name'] == '客厅', f"expected 客厅 to win over 客卫, got {merged_dxf['name']}"
    print(f"[PASS] test_2_demolish_merges_rooms_and_prunes_ghost_door (merged area={merged['area']}m2, 量房圖3 merged={merged_dxf['area']}m2)")


def test_3_partial_door_cut_keeps_separate_rooms() -> None:
    m = _synthetic_apartment()
    m['rev'] = 3
    # Cut a 900mm doorway in W1 at y in [1500, 2400], keeping top & bottom wall stubs
    m['walls'][0]['cuts'] = [_rect(4960, 1500, 5160, 2400)]
    m['walls'][0]['remaining'] = [
        {'points': _rect(5000, 0, 5120, 1500), 'holes': []},
        {'points': _rect(5000, 2400, 5120, 4000), 'holes': []},
    ]
    m['walls'][0]['removed'] = [{'points': _rect(5000, 1500, 5120, 2400), 'holes': []}]
    out = derive_rooms(m)
    assert len(out['rooms']) == 3, f"door cut must NOT merge rooms, got {len(out['rooms'])}"
    assert any(op.get('source') == 'wall-cut' for op in out['activeOpenings'])
    print('[PASS] test_3_partial_door_cut_keeps_separate_rooms')


def test_4_new_wall_splits_and_drag_adjusts_area() -> None:
    base = _synthetic_apartment()
    r0 = derive_rooms(base)
    study_hash0 = next(r['geomHash'] for r in r0['rooms'] if r['pinId'] == 'pin-study')

    # Add a vertical new wall at x=[2440, 2560] (right over pin-living at x=2500!) with 20mm end gaps (y in [20, 3980])
    m_split = copy.deepcopy(base)
    m_split['rev'] = 4
    m_split['walls'].append({
        'id': 'new-wall-1', 'kind': 'wall-partition', 'status': 'new', 'solid': True,
        'points': _rect(2440, 20, 2560, 3980), 'holes': [],
    })
    r_split = derive_rooms(m_split)
    assert len(r_split['rooms']) == 4, f"expected 4 rooms after split, got {len(r_split['rooms'])}"
    living_split = next(r for r in r_split['rooms'] if r['pinId'] == 'pin-living')
    auto_rooms = [r for r in r_split['rooms'] if r['pinId'].startswith('pin-auto-')]
    assert len(auto_rooms) == 1, 'split child should auto-generate 1 new Room Pin'
    assert abs((living_split['area'] + auto_rooms[0]['area']) - (20.0 - 0.12 * 3.96)) <= 0.08
    assert next(r['geomHash'] for r in r_split['rooms'] if r['pinId'] == 'pin-study') == study_hash0

    # Drag new-wall-1 east by +600mm (x=[3040, 3160]): left room grows by +2.40 m2, right shrinks by -2.40 m2
    m_drag = copy.deepcopy(m_split)
    m_drag['rev'] = 5
    m_drag['walls'][-1]['points'] = _rect(3040, 20, 3160, 3980)
    # Persist pins from previous derivation just like frontend BuildingModel does
    m_drag['roomPins'] = r_split['roomPins']
    r_drag = derive_rooms(m_drag)
    assert len(r_drag['rooms']) == 4
    areas_split = sorted([living_split['area'], auto_rooms[0]['area']])
    split_children_drag = [r for r in r_drag['rooms'] if r['pinId'] not in ('pin-study', 'pin-kitchen')]
    areas_drag = sorted(r['area'] for r in split_children_drag)
    # Before: ~9.76 & ~9.76; After moving +600mm: ~7.36 & ~12.16
    assert abs(areas_drag[1] - areas_drag[0] - 4.80) <= 0.10, f"expected ~4.80m2 diff, got {areas_drag}"
    assert abs(sum(areas_drag) - sum(areas_split)) <= 0.05
    # Both changed rooms got fresh geomHashes; untouched study stayed identical
    assert next(r['geomHash'] for r in r_drag['rooms'] if r['pinId'] == 'pin-study') == study_hash0
    old_hashes = {living_split['geomHash'], auto_rooms[0]['geomHash']}
    new_hashes = {r['geomHash'] for r in split_children_drag}
    assert old_hashes.isdisjoint(new_hashes), 'moved wall must invalidate both adjacent rooms geomHash'
    print(f'[PASS] test_4_new_wall_splits_and_drag_adjusts_area (split={areas_split} -> drag={areas_drag})')


def test_5_undo_restores_pins_and_hashes() -> None:
    base = _synthetic_apartment()
    r0 = derive_rooms(base)
    hashes0 = {r['pinId']: (r['name'], r['area'], r['geomHash']) for r in r0['rooms']}

    # Demolish W1 -> merges living & study, marking pin-study.mergedInto = 'pin-living'
    m_dem = copy.deepcopy(base)
    m_dem['walls'][0]['status'] = 'demolished'
    r_dem = derive_rooms(m_dem)
    assert len(r_dem['rooms']) == 2

    # Undo demolition while keeping the mutated roomPins array from r_dem: must fully restore both rooms!
    m_undo = copy.deepcopy(m_dem)
    m_undo['walls'][0]['status'] = 'existing'
    m_undo['roomPins'] = r_dem['roomPins']
    r_undo = derive_rooms(m_undo)
    hashes_undo = {r['pinId']: (r['name'], r['area'], r['geomHash']) for r in r_undo['rooms']}
    assert hashes_undo == hashes0, f'undo mismatch:\n  before={hashes0}\n  after ={hashes_undo}'
    print('[PASS] test_5_undo_restores_pins_and_hashes')


def test_7_removed_split_leaves_no_placeholder_merge() -> None:
    base = _synthetic_apartment()
    m_split = copy.deepcopy(base)
    m_split['walls'].append({
        'id': 'new-wall-1', 'kind': 'wall-partition', 'status': 'new', 'solid': True,
        'points': _rect(2440, 20, 2560, 3980), 'holes': [],
    })
    r_split = derive_rooms(m_split)
    auto_pin = next(p for p in r_split['roomPins'] if p['pinId'].startswith('pin-auto-'))

    # Removing the new wall while keeping the persisted pins: the placeholder pin is absorbed,
    # so the living room is NOT reported as a merge and no stale auto pin survives.
    m_back = copy.deepcopy(base)
    m_back['roomPins'] = r_split['roomPins']
    r_back = derive_rooms(m_back)
    living = next(r for r in r_back['rooms'] if r['pinId'] == 'pin-living')
    assert living['derivedFrom'] == ['pin-living'], f"placeholder counted as merge: {living['derivedFrom']}"
    assert not any(p['pinId'].startswith('pin-auto-') for p in r_back['roomPins']), 'stale auto pin persisted'

    # A user-renamed (locked) split room merging back is a genuine merge and keeps its pin.
    renamed = [dict(p, name='书房2', locked=True) if p['pinId'] == auto_pin['pinId'] else p for p in r_split['roomPins']]
    m_named = copy.deepcopy(base)
    m_named['roomPins'] = renamed
    r_named = derive_rooms(m_named)
    merged = next(r for r in r_named['rooms'] if auto_pin['pinId'] in r['derivedFrom'])
    assert len(merged['derivedFrom']) == 2, f"renamed split room should count as merge: {merged['derivedFrom']}"
    print('[PASS] test_7_removed_split_leaves_no_placeholder_merge')


def test_6_function_size_guard() -> None:
    src = (WORKBENCH / 'room_derivation.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    oversized = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            span = (node.end_lineno or node.lineno) - node.lineno + 1
            if span > 80:
                oversized.append((node.name, span))
    assert not oversized, f'functions exceeding 80 lines: {oversized}'
    print('[PASS] test_6_function_size_guard (all functions <= 80 lines)')


if __name__ == '__main__':
    test_1_zero_drift_and_canonical_hash()
    test_2_demolish_merges_rooms_and_prunes_ghost_door()
    test_3_partial_door_cut_keeps_separate_rooms()
    test_4_new_wall_splits_and_drag_adjusts_area()
    test_5_undo_restores_pins_and_hashes()
    test_7_removed_split_leaves_no_placeholder_merge()
    test_6_function_size_guard()
    print('\nALL 7 ROOM DERIVATION TESTS PASSED.')
