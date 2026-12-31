"""Quantities for a renovation quotation, from the rooms of the current plan.

Follows the list in data/quote_items.json (groups, wording, units, order): a plain example, put your own in its place. Every number
carries the rooms it came from, so that whoever prices it can check it on the plan. What the drawing does not say is
counted the usual way and said so in the note; nothing is left for the user to look up.

House rule for areas (知识/卡/面积.md): inside the walls, built-in cupboards included, bay windows not included.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, unary_union

import borders
from quote_faces import FLOOR_FINISHES, as_rows, faces_of, finish, hang_openings
from quote_gaps import find_uncounted
from recognition import DrawingError
from home_rules import is_public, is_service, plain, room_kind
from room_derivation import _to_poly

ITEMS = json.loads((Path(__file__).with_name('data') / 'quote_items.json').read_text(encoding='utf-8'))
DEFAULTS = {'tileHeight': 2.4, 'doorHeight': 2.1, 'windowHeight': 1.5, 'sill': 0.9, 'roomHeight': 2.6, 'loss': 0.0}
LIMITS = {'tileHeight': (1.0, 4.5), 'doorHeight': (1.8, 3.5), 'windowHeight': (0.3, 3.5), 'sill': (0.0, 2.0),
          'roomHeight': (2.0, 6.0), 'loss': (0.0, 30.0)}
GROUP_OF = {'living': 'living', 'living-dining': 'living', 'dining': 'living', 'entry': 'living', 'hallway': 'living',
            'other': 'living', 'storage': 'living', 'master-bed': 'bed', 'bedroom': 'bed', 'study': 'bed',
            'kitchen': 'kitchen', 'bathroom': 'bath', 'laundry': 'balcony', 'balcony': 'balcony'}
BAY_DEPTH_MM, BAY_AREA = 950.0, 2.5
USES = ('living', 'bed', 'kitchen', 'main', 'guest', 'balcony', 'bay', 'skip')   # what the user can count a room as
REACH_MM = 340.0                       # the same distance at which room_derivation links an opening to a room
USUAL_DOOR = {'bed': 0.9, 'bath': 0.8, 'kitchen': 0.9, 'balcony': 1.8, 'entry': 0.95}
SLIDING_FROM_M = 1.2
BED_SLIDING_FROM_M = 1.5               # bedrooms have hinged doors; a wide reading is usually a door with its side panel
NOTE_CLOSE, NOTE_USABLE = 0.10, 0.25    # how well a note must fit to show it belongs here, and to be taken over


def _settings(given: Any) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for key, (low, high) in LIMITS.items():
        value = (given or {}).get(key)
        if isinstance(value, (int, float)) and math.isfinite(value) and low <= value <= high:
            out[key] = float(value)
    return out


def _sides(poly: Polygon) -> tuple[float, float]:
    ring = list(poly.minimum_rotated_rectangle.exterior.coords)
    a, b = math.dist(ring[0], ring[1]), math.dist(ring[1], ring[2])
    return min(a, b), max(a, b)


def _group(name: str, category: str, kind: str, poly: Polygon) -> str:
    if is_public(name) or (is_service(name) and '飘窗' not in plain(name)):
        return 'skip'
    if '衣帽' in plain(name):
        return 'bed'
    group = GROUP_OF.get(category, 'living')
    if group == 'balcony' or kind == 'balcony':
        short, _ = _sides(poly)
        return 'bay' if '飘窗' in name or (short < BAY_DEPTH_MM and poly.area / 1e6 < BAY_AREA) else 'balcony'
    return group


def _rooms(payload: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for r in payload.get('rooms') or []:
        poly = _to_poly(r.get('points'), r.get('holes')) if isinstance(r, dict) else None
        if poly is None:
            continue
        name = str(r.get('name') or '房间')
        out.append({'id': str(r.get('id') or ''), 'name': name, 'poly': poly, 'doors': [], 'weak': [], 'windows': [], 'changed': bool(r.get('changed')),
                    'group': _group(name, room_kind(name, str(r.get('kind') or 'room')), str(r.get('kind') or 'room'), poly),
                    'area': poly.area / 1e6, 'perimeter': poly.length / 1000, 'noted': None})
    if not out:
        raise DrawingError('还没有认出房间，暂时算不了报价。')
    for r in out:                                      # rooms that meet without a wall share an edge: how long, and with whom
        beside = {i: borders.open_length(r['poly'], o['poly']) / 1000 for i, o in enumerate(out) if o is not r}
        r['beside'] = {i: length for i, length in beside.items() if length >= 0.4}
        r['open'] = sum(r['beside'].values())
        r['faces'] = faces_of(r, unary_union([out[i]['poly'] for i, length in beside.items() if length]))
    return out


def _use_notes(rooms: list[dict[str, Any]], notes: Any) -> list[dict[str, Any]]:
    """Put the designer's own areas on the rooms they stand in. -> notes that stand in no room.
    Notes that do not fit this plan (another sheet, another scheme) are left out altogether."""
    rows = [n for n in notes or [] if isinstance(n, dict) and isinstance(n.get('area'), (int, float)) and len(n.get('point') or []) == 2]
    inside: dict[int, list[dict[str, Any]]] = {}
    outside = []
    for n in rows:
        spot = Point(n['point'])
        k = next((i for i, r in enumerate(rooms) if r['poly'].buffer(60).contains(spot)), None)
        if k is None:
            outside.append(n)
        else:
            inside.setdefault(k, []).append(n)
    off = lambda k: abs(sum(n['area'] for n in inside[k]) - rooms[k]['area']) / rooms[k]['area']
    if len(rows) < 2 or sum(off(k) <= NOTE_CLOSE for k in inside) < 0.5 * len(rows):
        return []
    for k, found in inside.items():
        if rooms[k]['changed']:                                         # its size was changed in the workbench since
            continue
        total = round(sum(n['area'] for n in found), 2)
        rooms[k]['noted'] = total
        if off(k) <= NOTE_USABLE:
            rooms[k]['area'] = total
            if len(found) == 1 and found[0].get('perimeter'):
                rooms[k]['perimeter'] = float(found[0]['perimeter'])
    return outside


def _apply_edits(rooms: list[dict[str, Any]], edits: Any) -> None:
    for r in rooms:
        own = (edits or {}).get(r['id']) if isinstance(edits, dict) else None
        for key in ('area', 'perimeter'):
            value = own.get(key) if isinstance(own, dict) else None
            if isinstance(value, (int, float)) and math.isfinite(value) and 0 < value < 2000:
                r[key], r['edited'] = float(value), True
        use = own.get('group') if isinstance(own, dict) else None
        if use in USES:
            r['group'], r['bath'] = ('bath', use) if use in ('main', 'guest') else (use, None)
            r['told'] = True


def _spots(a: Any, b: Any) -> list[Point]:
    """Where the doorway of a door symbol can be: on the line itself, or beside it when the open leaf was drawn."""
    dx, dy = (b[0] - a[0]) / 2, (b[1] - a[1]) / 2
    return [Point(a[0] + dx, a[1] + dy)] + [Point(x + side * -dy, y + side * dx) for x, y in (a[:2], b[:2]) for side in (1, -1)]


def _join_rooms(rooms: list[dict[str, Any]], pair: list[tuple[float, int]], width: float, spot: Point, weak: bool = False) -> None:
    for (_, i), (_, k) in (pair, pair[::-1]):
        rooms[i]['weak' if weak else 'doors'].append({'to': k, 'width': width, 'at': spot})


def _add_doors(rooms: list[dict[str, Any]], openings: Any, solid: Any) -> list[dict[str, Any]]:
    """Doorways between two rooms, only where the wall is really open: a television or a curtain that was taken for a
    door has solid wall behind it. Such a one is kept as `weak`, for a room that would otherwise have no door at all.
    -> doorways that lead out of the flat"""
    outward = []
    for op in openings or []:
        pts = op.get('points') or [] if isinstance(op, dict) else []
        if not pts or op.get('kind') not in ('door', 'opening') or len(pts) < 2:
            continue
        width = math.dist(pts[0], pts[-1]) / 1000
        if not 0.5 <= width <= 4.5:
            continue
        behind_wall = None
        for n, spot in enumerate(_spots(pts[0], pts[-1])):
            near = sorted((r['poly'].distance(spot), i) for i, r in enumerate(rooms) if r['poly'].distance(spot) < REACH_MM)[:2]
            if len(near) == 2 and near[1][0] > 1:
                feet = [nearest_points(rooms[i]['poly'], spot)[0] for _, i in near]
                if LineString([feet[0], spot, feet[1]]).intersection(solid).length <= 40:
                    behind_wall = None
                    _join_rooms(rooms, near, width, spot)
                    break
                behind_wall = behind_wall or (near, spot)
            elif n == 0 and len(near) == 1 and near[0][0] > 1 and spot.buffer(30).intersection(solid).area < 1000:
                outward.append({'room': near[0][1], 'width': width, 'at': spot})
        if behind_wall:
            _join_rooms(rooms, behind_wall[0], width, behind_wall[1], weak=True)
    return outward


def _add_windows(rooms: list[dict[str, Any]], openings: Any, s: dict[str, Any]) -> None:
    bays = [r['poly'].buffer(REACH_MM) for r in rooms if r['group'] == 'bay']
    near_bay = unary_union(bays) if bays else Polygon()
    for op in openings or []:
        if not isinstance(op, dict) or op.get('kind') != 'window' or (poly := _to_poly(op.get('points'))) is None or near_bay.intersects(poly):
            continue
        _, long_side = _sides(poly)
        noted = op.get('annotations') or {}
        known = lambda key, low, high, usual: noted[key] / 1000 if isinstance(noted.get(key), (int, float)) and low <= noted[key] <= high else usual
        height, sill = known('height', 300, 3500, s['windowHeight']), known('sill', 0, 2000, s['sill'])
        around = poly.buffer(REACH_MM - 20, join_style=2)
        for r in rooms:
            length = min(r['poly'].exterior.intersection(around).length, long_side) / 1000
            if length >= 0.3:
                r['windows'].append({'width': length, 'height': height, 'sill': sill, 'at': poly.representative_point()})
    for bay in (r for r in rooms if r['group'] == 'bay'):               # a bay window is one window of the room behind it
        behind = max((r for r in rooms if r['group'] != 'bay'), key=lambda r: r['poly'].exterior.intersection(bay['poly'].buffer(REACH_MM)).length,
                     default=None)
        if behind and behind['poly'].distance(bay['poly']) < REACH_MM:
            behind['windows'].append({'width': _sides(bay['poly'])[1] / 1000, 'height': s['windowHeight'], 'sill': s['sill'], 'bay': True,
                                      'at': bay['poly'].representative_point()})


def _links(rooms: list[dict[str, Any]], i: int) -> set[int]:
    return {d['to'] for d in rooms[i]['doors']} | set(rooms[i]['beside'])


def _wet_parts(rooms: list[dict[str, Any]]) -> None:
    """A shower cubicle, whatever it was named: a small space without use of its own that only leads into a bathroom."""
    for i, r in enumerate(rooms):
        if r['group'] == 'living' and not r.get('told') and r['area'] < 2.5 and not re.search(r'厅|玄关|过道|走廊|门', r['name']):
            links = _links(rooms, i)
            if links and all(rooms[k]['group'] == 'bath' for k in links):
                r['group'] = 'bath'


RANK = {'bath': 4, 'kitchen': 3, 'balcony': 2, 'bed': 1}


def _door_of(rooms: list[dict[str, Any]], i: int) -> dict[str, Any]:
    """The door this room is counted with -> {'width', 'at', 'open': wall missing altogether, 'guess': note when not measured}.
    A bathroom's own door is never charged to the bedroom beside it."""
    r = rooms[i]
    if 'door' in r:
        return r['door']
    mine = RANK[r['group']]
    outer = lambda k: RANK.get(rooms[k]['group'], 0) < mine and rooms[k]['group'] not in ('bay', 'skip')
    seen = [d for d in r['doors'] if outer(d['to'])]
    side = max((length for k, length in r['beside'].items() if outer(k)), default=0.0)
    if r['group'] == 'bed' and side > BED_SLIDING_FROM_M:                    # open to a dressing area, that is no doorway
        side = 0.0
    leaves = [d for d in seen if 0.6 <= d['width'] <= 1.1] if r['group'] in ('bed', 'bath') else []
    widest = max(seen, key=lambda d: d['width'], default=None)
    if leaves:
        door = {**min(leaves, key=lambda d: abs(d['width'] - 0.9)), 'open': False, 'guess': ''}
    elif side >= 0.6 and side >= (widest['width'] if widest else 0.0):
        door = {'width': side, 'at': None, 'open': True, 'guess': ''}
    elif widest or (seen := [d for d in r['weak'] if outer(d['to'])]):
        door = {**(widest or max(seen, key=lambda d: d['width'])), 'open': False, 'guess': ''}
    else:
        usual = USUAL_DOOR[r['group']]
        inner = min((o for k, o in enumerate(rooms) if k != i and o['group'] not in ('bay', 'skip')), key=lambda o: o['poly'].distance(r['poly']), default=None)
        door = {'width': usual, 'at': nearest_points(r['poly'].exterior, inner['poly'])[0] if inner else r['poly'].representative_point(),
                'open': False, 'guess': f'{r["name"]}的门没有认到，按常见的 {usual:g} 米宽算'}
    r['door'] = door
    return door


def _doorways(rooms: list[dict[str, Any]], i: int) -> list[dict[str, Any]]:
    """All doorways in the walls of one room, one per neighbour, the one it is counted with included."""
    r, best = rooms[i], {}
    for d in r['doors']:
        if d['to'] not in best or d['width'] > best[d['to']]['width']:
            best[d['to']] = d
    if r['group'] in RANK:
        own = _door_of(rooms, i)
        if not own['open']:
            best[own.get('to', -1)] = own
    return list(best.values())


class _Bill:
    """Collects amounts per item together with where they come from."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def add(self, key: str, amount: float, room: dict[str, Any] | None = None, how: str = '', assumed: str = '') -> None:
        row = self.rows.setdefault(key, {'qty': 0.0, 'basis': [], 'notes': []})
        row['qty'] += amount
        if room is not None or how:
            row['basis'].append({'room': room['id'] if room else None, 'name': room['name'] if room else '', 'qty': round(amount, 2), 'how': how})
        if assumed and assumed not in row['notes']:
            row['notes'].append(assumed)


def _finish_faces(rooms: list[dict[str, Any]], outward: list[dict[str, Any]], s: dict[str, Any], chosen: Any, ceilings: dict[str, Any]) -> None:
    for i, r in enumerate(rooms):
        own = r['faces']
        if r['group'] in ('skip', 'bay'):
            r['faces'] = []
            continue
        front = [d for d in outward if d['room'] == i and r['group'] == 'living' and 0.8 <= d['width'] <= 1.6][:1]
        hang_openings(own, _doorways(rooms, i) + front, r['windows'])
        level = (ceilings.get(r['name']) or {}).get('levelM')
        room_height = float(level) if isinstance(level, (int, float)) and 2 <= level <= 6 else s['roomHeight']
        usual = 'tile' if r['group'] in ('bath', 'kitchen', 'balcony') else 'paint'
        finish(own, usual, {'tile': s['tileHeight'], 'paint': room_height, 'panel': room_height, 'none': room_height}, chosen, s['doorHeight'])
        if r.get('edited') and r['poly'].length > 0:                       # he typed another perimeter: every wall in proportion
            k = r['perimeter'] / (r['poly'].length / 1000)
            for f in own:
                f['net'] *= k


def _walls(bill: _Bill, rooms: list[dict[str, Any]]) -> None:
    for r in rooms:
        wet = {'kitchen': 'kitchen_wall', 'balcony': 'balcony_wall'}.get(r['group']) or (f'{r.get("bath") or "guest"}_wall' if r['group'] == 'bath' else 'feature_wall')
        for mat, key in (('tile', wet), ('paint', 'paint'), ('panel', 'panel')):
            by_size: dict[str | None, list[dict[str, Any]]] = {}
            for f in r['faces']:
                if f['mat'] == mat and f['net'] > 0:
                    by_size.setdefault(f['size'] if mat == 'tile' else None, []).append(f)
            for size, faces in by_size.items():
                bill.add(f'{key}@{size}' if size else key, sum(f['net'] for f in faces), r, f'{len(faces)} 面墙，已扣门窗')


FLOOR_KEY = {('living', 'tile'): 'living_floor', ('living', 'wood'): 'living_wood', ('bed', 'tile'): 'bed_tile', ('bed', 'wood'): 'bed_floor'}


def _floor(bill: _Bill, r: dict[str, Any], chosen: Any, tile_key: str) -> None:
    own = chosen.get(r['id']) if isinstance(chosen, dict) and isinstance(chosen.get(r['id']), dict) else {}
    usual = 'wood' if r['group'] == 'bed' else 'tile'
    r['floor'] = own['mat'] if own.get('mat') in FLOOR_FINISHES else usual
    r['floorSize'] = own.get('size') if r['floor'] == 'tile' and isinstance(own.get('size'), str) else None
    if r['floor'] == 'none':
        return
    key = FLOOR_KEY.get((r['group'], r['floor'])) or (tile_key if r['floor'] == 'tile' else 'living_wood')
    bill.add(f'{key}@{r["floorSize"]}' if r['floorSize'] else key, r['area'], r)


def _dry_rooms(bill: _Bill, rooms: list[dict[str, Any]], chosen: Any) -> None:
    living = [r for r in rooms if r['group'] == 'living']
    noted, measured = sum(r['noted'] or 0 for r in living), sum(r['poly'].area / 1e6 for r in living)
    covered = noted >= 0.97 * measured            # his figures already take in the passages he did not label separately
    for r in living:
        if covered and not r.get('edited'):
            r['area'], r['within'] = r['noted'] or 0.0, not r['noted']
    for r in rooms:
        if r['group'] not in ('living', 'bed'):
            continue
        _floor(bill, r, chosen, 'living_floor')
        length = sum(max(0.0, f['length'] - sum(d['width'] for d in f['doors'])) for f in r['faces'] if f['mat'] != 'tile')
        bill.add('skirting' if r['group'] == 'living' else 'bed_skirting', length, r, '墙边总长，已扣门洞和敞开的一边')


def _frame(width: float, s: dict[str, Any]) -> float:
    return 2 * s['doorHeight'] + width


def _bedrooms(bill: _Bill, rooms: list[dict[str, Any]], s: dict[str, Any]) -> None:
    for i, r in enumerate(rooms):
        if r['group'] != 'bed':
            continue
        for w in r['windows']:
            bill.add('window_frame', 2 * w['height'] + w['width'], r, f'窗 {w["width"]:.2f} 宽，两侧加上沿')
        if '衣帽' in r['name']:
            continue
        door = _door_of(rooms, i)
        width, guess = door['width'], door['guess']
        if width > BED_SLIDING_FROM_M:
            bill.add('bed_slide', width * s['doorHeight'], r, f'{width:.2f} × {s["doorHeight"]:g}', guess)
            bill.add('bed_slide_frame', _frame(width, s), r)
        else:
            bill.add('bed_door', 1, r, f'门洞 {width:.2f} 米', guess)


def _kitchens(bill: _Bill, rooms: list[dict[str, Any]], s: dict[str, Any], chosen: Any) -> None:
    for i, r in enumerate(rooms):
        if r['group'] != 'kitchen':
            continue
        _floor(bill, r, chosen, 'kitchen_floor')
        door = _door_of(rooms, i)
        width, guess = door['width'], door['guess']
        if door['open'] and width > SLIDING_FROM_M:
            bill.add('kitchen_door', 0, r, '开放式厨房，不算门')
            continue
        bill.add('threshold', width, r, '门洞宽', guess)
        if width > SLIDING_FROM_M:
            bill.add('kitchen_slide', width * s['doorHeight'], r, f'{width:.2f} × {s["doorHeight"]:g}', guess)
            bill.add('kitchen_slide_frame', _frame(width, s), r)
        else:
            bill.add('kitchen_door', 1, r, f'门洞 {width:.2f} 米', guess)


def _main_bath(rooms: list[dict[str, Any]], baths: list[int]) -> int | None:
    """The bathroom that belongs to the master bedroom: by its name, else by the room its door leads to."""
    named = [i for i in baths if rooms[i].get('bath') == 'main'] or [i for i in baths if '主' in rooms[i]['name'] and not rooms[i].get('bath')]
    if named or len(baths) < 2:
        return named[0] if named else None
    baths = [i for i in baths if rooms[i].get('bath') != 'guest']
    ensuite = [i for i in baths if (links := _links(rooms, i)) and all(rooms[k]['group'] in ('bed', 'bath') for k in links)
               and any(rooms[k]['group'] == 'bed' for k in links)]
    return ensuite[0] if ensuite else None


def _bathrooms(bill: _Bill, rooms: list[dict[str, Any]], s: dict[str, Any], fixtures: Any, chosen: Any) -> None:
    baths = [i for i, r in enumerate(rooms) if r['group'] == 'bath']
    main = _main_bath(rooms, baths)
    # a shower cubicle or washing area that only opens into another bathroom is part of it, not a second bathroom
    parts = {i for i in baths if rooms[i]['area'] < 2.5 and (links := _links(rooms, i)) and all(rooms[k]['group'] == 'bath' for k in links)}
    whole = [i for i in baths if i not in parts] or baths
    for i in baths:
        r, kind = rooms[i], 'main' if i == main else 'guest'
        r['bath'] = kind
        door = _door_of(rooms, i) if i in whole else None
        _floor(bill, r, chosen, f'{kind}_floor')
        if door is None:
            continue
        width, guess = door['width'], door['guess']
        bill.add('threshold', width, r, '门洞宽', guess)
        bill.add('bath_frame', _frame(width, s), r, f'两侧 {s["doorHeight"]:g} 米加门洞 {width:.2f}', guess)
        bill.add('bath_door', 1, r, f'门洞 {width:.2f} 米', guess)
        for key in (f'{kind}_vanity', 'hardware', 'shower', 'bath_heater'):
            bill.add(key, 1, r, assumed='每个卫生间 1 套')
    if whole:
        given = fixtures if isinstance(fixtures, dict) else {}
        drawn = {k: v for k in ('toilet', 'squat') if isinstance(v := given.get(k), int) and 0 <= v <= 20}
        if sum(drawn.values()):
            counts, why = drawn, '按平面布置里放的洁具'
        else:
            counts, why = ({'toilet': 1, 'squat': len(whole) - 1}, '客卫按蹲便、主卫按马桶') if len(whole) > 1 else ({'toilet': 1}, '每个卫生间 1 个')
        for key, count in counts.items():
            if count:
                bill.add(key, count, None, why, why)


def _balconies(bill: _Bill, rooms: list[dict[str, Any]], s: dict[str, Any], chosen: Any) -> None:
    for i, r in enumerate(rooms):
        if r['group'] == 'bay':
            bill.add('bay_stone', _sides(r['poly'])[1] / 1000, r, '飘窗长边')
        if r['group'] != 'balcony':
            continue
        door = _door_of(rooms, i)
        width, guess = door['width'], door['guess']
        _floor(bill, r, chosen, 'balcony_floor')
        bill.add('threshold', width, r, '门洞宽', guess)
        bill.add('balcony_frame', _frame(width, s), r, f'两侧 {s["doorHeight"]:g} 米加门洞 {width:.2f}', guess)


def _entrance(bill: _Bill, rooms: list[dict[str, Any]], outward: list[dict[str, Any]], s: dict[str, Any]) -> None:
    likely = [d['width'] for d in outward if rooms[d['room']]['group'] == 'living' and 0.8 <= d['width'] <= 1.6]
    width = max(likely, default=USUAL_DOOR['entry'])
    guess = '' if likely else f'进户门没有认到，按常见的 {width:g} 米宽算'
    bill.add('entry_frame', _frame(width, s), None, f'进户门：两侧 {s["doorHeight"]:g} 米加门洞 {width:.2f}', guess)
    bill.add('threshold', width, None, '进户门门洞宽', guess)


def _sills(bill: _Bill, rooms: list[dict[str, Any]]) -> None:
    for r in rooms:
        for w in r['windows'] if r['group'] not in ('bay', 'balcony', 'skip') else ():
            if not w.get('bay'):
                bill.add('sill_stone', w['width'], r, '窗宽')


BAND_MM = 400.0


def _ceilings(bill: _Bill, rooms: list[dict[str, Any]], ceilings: dict[str, Any], lights: Any) -> None:
    """Panels over kitchen and bathrooms as on the company list; elsewhere what was drawn in the ceiling step."""
    drawn = [t for t in lights or [] if isinstance(t, dict)]
    for r in rooms:
        kind = (ceilings.get(r['name']) or {}).get('kind')
        here = [t for t in drawn if t.get('room') == r['name']]
        if r['group'] in ('kitchen', 'bath'):
            if kind != 'open':
                bill.add('kitchen_ceiling' if r['group'] == 'kitchen' else 'bath_ceiling', r['area'], r)
            if r['group'] == 'kitchen':
                bill.add('kitchen_led', len(here) or max(1, math.ceil(r['area'] / 6)), r, '图上放的灯' if here else '每 6 平方米 1 个灯片')
            continue
        if r['group'] in ('living', 'bed', 'balcony'):
            if kind == 'full':
                bill.add('gypsum_flat', r['area'], r)
            elif kind == 'band':
                inner = r['poly'].buffer(-BAND_MM, join_style=2)
                bill.add('gypsum_band', max(0.0, (r['poly'].area - inner.area) / 1e6), r, f'四周 {BAND_MM / 1000:g} 米宽')
                bill.add('led_strip', inner.length / 1000, r, '边吊内沿一圈')
            for key, of in (('downlight', ('downlight',)), ('main_light', ('chandelier', 'ceiling_light'))):
                if count := sum(t.get('type') in of for t in here):
                    bill.add(key, count, r, '图上放的灯')


def _finish(bill: _Bill, s: dict[str, Any], touched: set[str]) -> list[dict[str, Any]]:
    """The list in the company's order. What is not on that list is offered; it counts once somebody chose it."""
    out = []
    for item in ITEMS:
        sizes = sorted(k for k in bill.rows if k.startswith(item['key'] + '@'))
        for key in [item['key'], *sizes]:
            row = bill.rows.get(key, {'qty': 0.0, 'basis': [], 'notes': []})
            net, qty, notes = row['qty'], row['qty'], list(row['notes'])
            if s['loss'] and item['group'] in ('瓷砖', '地板') and net:
                qty = net * (1 + s['loss'] / 100)
                notes.append(f'净量 {net:.2f}，含损耗 {s["loss"]:g}%')
            name = re.sub(r'（.*?）', '', item['name']) + f'（{key.split("@")[1]}）' if '@' in key else item['name']
            out.append({**item, 'key': key, 'name': name, 'extra': bool(item.get('extra')), 'qty': round(qty, 2),
                        'used': qty > 0 and (not item.get('extra') or item['key'] in touched), 'basis': row['basis'], 'note': '；'.join(notes)})
    return out


def _touched(rooms: list[dict[str, Any]], ceilings: dict[str, Any]) -> set[str]:
    """Extras that belong in the quotation because somebody picked that very finish."""
    picked = {'tile': 'feature_wall', 'paint': 'paint', 'panel': 'panel'}
    out = {picked[f['mat']] for r in rooms for f in r['faces'] if f['picked'] and f['mat'] in picked}
    out |= {'living_wood'} if any(r.get('floor') == 'wood' and r['group'] != 'bed' for r in rooms) else set()
    return out | ({'gypsum_flat', 'gypsum_band', 'led_strip', 'main_light', 'downlight'} if ceilings else set())


def _open_questions(rooms: list[dict[str, Any]], gaps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A strip at the front door is already in the hall's area when the designer's own figures are used."""
    if not any(r.get('within') for r in rooms):
        return gaps
    hall = unary_union([r['poly'] for r in rooms if r['group'] == 'living'])
    return [g for g in gaps if g['noted'] or g['area'] >= 3 or Polygon(g['points']).distance(hall) > 400]


def quantities(payload: Any) -> dict[str, Any]:
    """{'rooms', 'walls', 'openings', 'structures', 'labels', 'notes', 'lines', 'fixtures', 'ceilings', 'lights', 'finishes',
    'edits', 'settings', 'entrance'} -> rows of the list, rooms, wall faces, floor that belongs to no room"""
    if not isinstance(payload, dict):
        raise DrawingError('报价数据无效。')
    s = _settings(payload.get('settings'))
    rooms = _rooms(payload)
    loose = _use_notes(rooms, payload.get('notes'))
    _apply_edits(rooms, payload.get('edits'))
    walls = [p for w in payload.get('walls') or [] if isinstance(w, dict) and (p := _to_poly(w.get('points'), w.get('holes')))]
    outward = _add_doors(rooms, payload.get('openings'), unary_union(walls))
    _wet_parts(rooms)
    _add_windows(rooms, payload.get('openings'), s)
    given = payload.get('finishes') if isinstance(payload.get('finishes'), dict) else {}
    floors, faces = given.get('floors') or {}, given.get('faces') or {}
    ceilings = {str(c.get('name')): c for c in payload.get('ceilings') or [] if isinstance(c, dict)}
    _finish_faces(rooms, outward, s, faces, ceilings)
    bill = _Bill()
    _dry_rooms(bill, rooms, floors)
    _bedrooms(bill, rooms, s)
    _kitchens(bill, rooms, s, floors)
    _bathrooms(bill, rooms, s, payload.get('fixtures'), floors)
    _balconies(bill, rooms, s, floors)
    _walls(bill, rooms)
    _ceilings(bill, rooms, ceilings, payload.get('lights'))
    if payload.get('entrance') is not False:                            # an upper floor has none
        _entrance(bill, rooms, outward, s)
    _sills(bill, rooms)
    return {
        'rows': _finish(bill, s, _touched(rooms, ceilings)), 'settings': s, 'faces': as_rows([f for r in rooms for f in r['faces']]),
        'rooms': [{'id': r['id'], 'name': r['name'], 'group': r['group'],
                   'counts': r.get('bath') if r['group'] == 'bath' else r['group'], 'area': round(r['area'], 2), 'perimeter': round(r['perimeter'], 2),
                   'measured': round(r['poly'].area / 1e6, 2), 'noted': r['noted'], 'edited': bool(r.get('edited')),
                   'within': bool(r.get('within')), 'floor': r.get('floor'), 'floorSize': r.get('floorSize')} for r in rooms],
        'uncounted': _open_questions(rooms, find_uncounted(payload, [r['poly'] for r in rooms], walls, loose)),
        'fromNotes': sum(r['noted'] is not None for r in rooms),
    }
