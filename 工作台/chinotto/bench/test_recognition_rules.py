"""Rules of the Stage 1 geometry kernel, each on a small drawing made for it (no model, a few seconds).

Usage: .venv/bin/python -B 工作台/chinotto/bench/test_recognition_rules.py
"""
from __future__ import annotations

from pathlib import Path
import sys

WORKBENCH = Path(__file__).resolve().parents[2]
for folder in (WORKBENCH.parent / 'tools', WORKBENCH):
    sys.path.insert(0, str(folder))

from shapely.geometry import GeometryCollection, LineString, MultiPolygon, Polygon, box  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

import ai_bridge  # noqa: E402
import citrange_kernel as kernel  # noqa: E402
from features import add_annotations  # noqa: E402
import cad  # noqa: E402
import plan  # noqa: E402
from wall_segments import segment_walls  # noqa: E402

line = lambda *c: LineString([c[:2], c[2:]])


def test_nested_shapes_are_kept() -> None:
    nested = GeometryCollection([MultiPolygon([box(0, 0, 10, 10), box(20, 0, 50, 30)]), line(0, 0, 5, 5)])
    assert sorted(p.area for p in kernel._clean_polys(nested)) == [100, 900]
    print('[PASS] a repaired outline keeps its rooms')


def test_window_drawn_in_a_wall() -> None:
    wall = box(0, 0, 2000, 240)
    panes = [line(0, 80, 2000, 80), line(0, 160, 2000, 160)]
    assert len(kernel._glazing_lines(wall, 214, panes)) == 2                         # two glass lines
    assert len(kernel._glazing_lines(wall, 214, [line(0, 120, 2000, 120)])) == 1      # one along the middle
    assert not kernel._glazing_lines(wall, 214, [])                                  # an empty body is a wall
    assert not kernel._glazing_lines(wall, 214, [line(-900, 120, 2900, 120)])         # an axis runs on
    assert not kernel._glazing_lines(wall, 214, [line(0, 15, 2000, 15), line(0, 225, 2000, 225)])     # plaster
    assert not kernel._glazing_lines(wall, 214, [line(0, 80, 700, 80), line(0, 160, 700, 160)])       # only a part of it
    print('[PASS] glass lines make a window, plaster and axes do not')


def test_window_without_its_end_line() -> None:
    # a wall 240 thick from 0 to 5000, glass from 1000 to 3000, the closing line at 3000 was never drawn
    faces = [line(0, 0, 5000, 0), line(0, 240, 5000, 240), line(0, 0, 0, 240), line(5000, 0, 5000, 240), line(1000, 0, 1000, 240)]
    glass = [line(1000, 80, 3000, 80), line(1000, 160, 3000, 160)]
    seen = glass + [line(1000, 0, 3000, 0), line(1000, 240, 3000, 240)]
    drawn = [*faces, line(1000, 0, 3000, 0), line(1000, 240, 3000, 240), *glass]
    jambs = kernel._missing_jambs(seen, drawn)
    assert any(j.equals_exact(line(3000, 0, 3000, 240), 1.0) or j.equals_exact(line(3000, 240, 3000, 0), 1.0) for j in jambs), jambs
    print('[PASS] a window whose end line is missing is closed')


def test_long_face_with_several_opposite() -> None:
    outer = line(0, 0, 9000, 0)
    inner = [line(0, 240, 2500, 240), line(3400, 240, 6000, 240), line(6900, 240, 9000, 240)]
    walls = kernel._fallback_pair_walls([outer, *inner], Polygon())
    assert len(walls) == 3 and abs(sum(w.area for w in walls) - 240 * 7200) < 10
    assert kernel._facing_line(line(0, 240, 2500, 240), [outer], 0.8) and not kernel._facing_line(line(0, 900, 2500, 900), [outer], 0.8)
    print('[PASS] every stretch of a wall broken by doors is found')


def test_slivers_go_back_to_the_room() -> None:
    room = Polygon([(0, 0), (4000, 0), (4000, 1000), (3900, 1000), (3900, 2500), (4000, 2500), (4000, 3000), (0, 3000)])
    walls = unary_union([box(-240, -240, 4240, 3240).difference(box(0, 0, 4000, 3000))])
    healed, = kernel._reclaim_slivers([room], walls)
    assert abs(healed.area - 12e6) < 2e4
    niche = Polygon([(0, 0), (4000, 0), (4000, 1000), (3600, 1000), (3600, 2500), (4000, 2500), (4000, 3000), (0, 3000)])
    assert kernel._reclaim_slivers([niche], walls)[0].equals(niche)                   # 400 mm is a real recess
    print('[PASS] narrow gaps beside the wall belong to the room, recesses stay')


def test_lift_is_not_a_bathroom() -> None:
    shaft = box(0, 0, 2000, 2200)
    cross = [line(200, 200, 1800, 2000), line(200, 2000, 1800, 200)]
    assert kernel._is_lift(shaft, cross) and not kernel._is_lift(shaft, cross[:1])
    assert not kernel._is_lift(shaft, [line(100, 100, 900, 900), line(100, 900, 900, 100)])               # a shower tray
    print('[PASS] a box crossed corner to corner is a lift')


def test_size_notes_reach_their_window() -> None:
    def note(text: str, x: float, y: float):
        e = cad.Ent('MTEXT', '0')
        e.text, e.pts, e.mid = text, [(x, y)], (x, y)
        return e

    def windows():
        return [{'kind': 'window', 'points': [[x, 0], [x + w, 0], [x + w, 240], [x, 240]], 'anchor': [x + w / 2, 120]} for x, w in ((0, 1800), (2600, 900))]
    rows = windows()
    add_annotations(rows, [note('CW:900 CH:1500 LD:950', 1900, 900)])                  # nearer to the wide one, but 900 wide
    assert 'annotations' not in rows[0] and rows[1]['annotations'] == {'width': 900.0, 'height': 1500.0, 'sill': 950.0}, rows
    rows = windows()
    add_annotations(rows, [note('LD:950', 2200, 120)])                                # halfway between two: nobody's
    assert not any('annotations' in r for r in rows)
    print('[PASS] window notes go to the window they describe')


def test_names_fit_the_size() -> None:
    top = [{'cls': 'corridor', 'zh': '过道', 'prob': 0.42}, {'cls': 'living', 'zh': '客厅', 'prob': 0.21}, {'cls': 'bedroom', 'zh': '卧室', 'prob': 0.15}]
    pred = {'cls_name': 'corridor', 'name': '过道', 'prob': 42.0, 'top3': top}
    assert ai_bridge._believable(pred, 5.0) is pred
    assert ai_bridge._believable(pred, 22.9)['name'] == '客厅' and ai_bridge._believable(pred, 22.9, has_living=True)['name'] == '卧室'
    print('[PASS] no corridor of 23 m2')


def test_wall_segment_ends_where_the_room_beside_it_changes() -> None:
    # living along the whole wall; behind it kitchen and hall, with only a door between those two
    ring = lambda x0, y0, x1, y1: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    out = segment_walls({'walls': [{'id': 'w', 'points': ring(0, 0, 5000, 120)}], 'rooms': [
        {'id': 'living', 'points': ring(0, -3000, 5000, 0)}, {'id': 'kitchen', 'points': ring(0, 120, 3000, 2500)}, {'id': 'hall', 'points': ring(3000, 120, 5000, 2500)}]})
    got = [(s['length'], set(s['sides'])) for s in out['walls']['w']['segments']]
    assert sorted(got, key=lambda g: g[0]) == [(2000, {'living', 'hall'}), (3000, {'living', 'kitchen'})], got
    print('[PASS] a wall is taken down room by room')


def test_open_plan_split_is_unchanged() -> None:
    region = {(i, j) for i in range(60) for j in range(20)} | {(i, j) for i in range(25, 35) for j in range(20, 60)}
    cut, kept = plan._split(None, region, [(5, 5), (30, 50), (55, 10)])
    left = region - cut
    seen, queue = {(30, 50)}, [(30, 50)]
    while queue:
        x, y = queue.pop()
        for m in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)):
            if m in left and m not in seen:
                seen.add(m)
                queue.append(m)
    assert kept and (5, 5) not in seen
    print('[PASS] an open plan is still divided at its narrowest place')


if __name__ == '__main__':
    for name, check in list(globals().items()):
        if name.startswith('test_'):
            check()
    print('\nALL RECOGNITION RULE TESTS PASSED.')
