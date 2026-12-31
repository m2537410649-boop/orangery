"""Check and repair a furniture layout with the SAME hard rules the drawing step enforces.

`tools/place_layout.hard_fails` decides whether a layout may be drawn at all. The browser used to judge with rules of
its own and the real verdict only came at the drawing step, on a layout the workbench had arranged itself. Here the
authoritative rules run on the live layout (geometry only, a few milliseconds):

- check: every failing piece with a plain-language reason (indices of the given items);
- fix:   the least change that passes - real library size, small move, narrower cabinet or next smaller piece, another
         place in the same room - and only as a last resort leave the piece out. Every change is reported.

A piece blocking a door swing or standing on a flue counts as failing too (the browser shows both as errors).
"""
from __future__ import annotations

import math
import re
from typing import Any

from shapely.geometry import Polygon, box
from shapely.ops import unary_union

import furnlib
import make_set
import modern_pieces
import place_layout
from layout_geometry import Room
from place_layout import BOX_TYPES, SIZE_TOL
from plain_text import TYPE_NAMES
from production import build_workbench_survey, checked_spec
from recognition import DrawingError

BUILT_IN = {'sink', 'stove'}
WORKTOP = {'counter', 'cabinet'}
MAY_NOTCH = {'counter'}                             # cut on site around a flue (LayoutEngine.NOTCHABLE_ITEMS)
# When two pieces collide the less important one gives way (first = gives way first)
YIELDS = ['nightstand', 'coffee table', 'armchair', 'lounge set', 'shoe cabinet', 'tv cabinet', 'bookcase', 'cabinet',
          'desk', 'desk set', 'wardrobe', 'fridge', 'washing machine', 'dining set', 'counter', 'basin', 'bathtub',
          'shower', 'sofa', 'sofa (L / with table)', 'sink', 'stove', 'toilet', 'bed', 'bed set']
MIN_WIDTH = {'nightstand': 350, 'counter': 900, 'shower': 750, 'basin': 500}
SWING_TOL, FLUE_TOL = 25, 18
SIDE_BY_SIDE, WALK = 200, 600                      # two pieces closer than this stand together; people walk through from here on


def _name(row: dict[str, Any]) -> str:
    return str(row.get('label') or TYPE_NAMES.get(row.get('type'), row.get('type')))


def _valid_row(row: Any) -> bool:
    return (isinstance(row, dict) and isinstance(row.get('type'), str) and isinstance(row.get('at'), list) and len(row['at']) == 2
            and all(isinstance(v, (int, float)) and math.isfinite(v) for v in [*row['at'], row.get('w'), row.get('d')]))


def _ring(points: Any) -> Polygon | None:
    try:
        shape = Polygon(points).buffer(0)
    except Exception:
        return None
    return shape if not shape.is_empty else None


class Layout:
    """Rooms, windows, doors and flues of one plan, and the verdict on furniture in it."""

    def __init__(self, features: list[dict[str, Any]], spec: dict[str, Any], door_polys: list[Any]):
        survey = build_workbench_survey(features, spec)
        self.rooms = [Room(r) for r in survey['rooms'] if len(r['poly']) >= 3]
        if not self.rooms:
            raise DrawingError('当前底图没有闭合房间，请先在「原图识别」核对房间。')
        self.plan = {'barriers': [tuple(map(tuple, s)) for s in survey['barriers']], 'openings': survey['openings']}
        self.doors = place_layout.resolve_doors(spec, {'openings': survey['openings']}, self.rooms, {'slide': [], 'leaves': [], 'doors': []}, [])
        # the final check of the set (make_set.door_check): the whole swing, and 600 on both sides of every doorway
        self.door_zones = [tuple(r) for _, kind, _, r, _ in self.doors if kind == 'swing' and r]
        for o in survey['openings']:
            (ax, ay), (bx, by) = o['a'], o['b']
            if 600 <= o['width'] <= 1200:
                flat = abs(ay - by) < abs(ax - bx)
                lo, hi = (min(ax, bx) + 50, max(ax, bx) - 50) if flat else (min(ay, by) + 50, max(ay, by) - 50)
                self.door_zones.append((lo, ay - 600, hi, ay + 600) if flat else (ax - 600, lo, ax + 600, hi))
        self.swings = unary_union([p for p in map(_ring, door_polys or []) if p is not None])
        flues = [_ring(f.get('points')) for f in features if f.get('kind') in ('flue', 'pipe') and len(f.get('points') or []) >= 3]
        self.flues = unary_union([p for p in flues if p is not None])

    def item(self, row: dict[str, Any]):
        return place_layout.resolve_item(row, self.rooms, [])

    def reasons(self, rows: list[dict[str, Any]], only: set[int] | None = None) -> dict[int, list[str]]:
        """Failing rows -> plain-language reasons; `only` limits the answer (not the rules) to some rows."""
        items = [self.item(r) for r in rows]
        index = {id(it): i for i, it in enumerate(items)}
        out: dict[int, list[str]] = {}
        for it, why in place_layout.hard_fails(self.plan, self.rooms, items):
            i = index[id(it)]
            if only is None or i in only:
                out.setdefault(i, []).append(self._plain(why, rows[i], it, items, rows))
        for i, it in enumerate(items):
            if only is not None and i not in only:
                continue
            shape = Polygon(it.rect)
            if not self.swings.is_empty and shape.buffer(-SWING_TOL).intersects(self.swings):
                out.setdefault(i, []).append(f'「{_name(rows[i])}」挡住开门')
            if it.typ not in MAY_NOTCH and not self.flues.is_empty and shape.buffer(-FLUE_TOL).intersects(self.flues):
                out.setdefault(i, []).append(f'「{_name(rows[i])}」压在烟道或立管上')
        return {i: list(dict.fromkeys(v)) for i, v in out.items()}

    def notes(self, rows: list[dict[str, Any]]) -> dict[int, list[str]]:
        """What the drawing step will remark on without refusing it (door range, narrow walkways): row -> sentences."""
        items = [self.item(r) for r in rows]
        for i, it in enumerate(items):
            it.label = f'⟦{i}⟧'
        out: dict[int, list[str]] = {}
        for text in place_layout.checks({}, self.plan, self.rooms, items, self.doors):
            who = [int(n) for n in re.findall(r'⟦(\d+)⟧', text)]
            if text.startswith('擋門扇') and who:
                out.setdefault(who[0], []).append(f'「{_name(rows[who[0]])}」占到开门的范围')
            elif text.startswith('通道') and len(who) == 2:
                gap = int(re.search(r'之間 (\d+)', text)[1])
                if SIDE_BY_SIDE <= gap < WALK:                               # closer than that nobody means to walk there
                    out.setdefault(who[0], []).append(f'「{_name(rows[who[0]])}」和「{_name(rows[who[1]])}」之间只有 {gap} mm，走道偏窄')
        for i, row in enumerate(rows):
            if self.in_door_range(row) and not any('开门的范围' in t for t in out.get(i, [])):
                out.setdefault(i, []).append(f'「{_name(row)}」挡在门口（门前后要留 600 mm）')
        return {i: list(dict.fromkeys(v)) for i, v in out.items()}

    def in_door_range(self, row: dict[str, Any]) -> bool:
        if make_set.BLOCK_SKIP.search(row['type']) or min(row['w'], row['d']) < 300:
            return False
        x0, y0, x1, y1 = self.item(row).bbox
        return any(x0 < r[2] - 30 and r[0] < x1 - 30 and y0 < r[3] - 30 and r[1] < y1 - 30 for r in self.door_zones)

    def _plain(self, why: str, row: dict[str, Any], it, items, rows) -> str:
        me, room = _name(row), it.room.name if it.room else ''
        if '重疊' in why or '重叠' in why:
            shape = Polygon(it.rect).buffer(-10)
            mates = [_name(rows[j]) for j, other in enumerate(items)
                     if other is not it and shape.intersects(Polygon(other.rect).buffer(-10)) and why.endswith(self._tool_name(other) + (' 重疊' if '重疊' in why else ' 重叠'))]
            return f'「{me}」和「{mates[0] if mates else "旁边的家具"}」重叠'
        if '不能在' in why:
            return f'「{me}」不适合放在{room}'
        if '窗' in why:
            return f'「{me}」压到窗户'
        return f'「{me}」超出{room}或压到墙' if room else f'「{me}」不在任何房间里'

    @staticmethod
    def _tool_name(it) -> str:
        return it.label or it.name or it.typ


def _real_size(row: dict[str, Any]) -> dict[str, Any]:
    """The size that will really be drawn: a library piece more than 10 % off is drawn at its own size."""
    if row.get('box') or row['type'] in BOX_TYPES:
        return row
    piece = furnlib.find(row['piece']) if row.get('piece') else furnlib.pick(row['type'], row['w'], row['d'])
    if piece is None:
        return row
    w, d = float(piece['w']), float(piece['d'])
    if abs(w - row['w']) / row['w'] <= SIZE_TOL and abs(d - row['d']) / row['d'] <= SIZE_TOL:
        return row
    return _resized(row, round(w), round(d), piece.get('name'))


def _tailored(row: dict[str, Any], w: float, d: float) -> str | None:
    """The name of a made-to-measure piece (open shower, vanity, sofa ...) at another size; None for a fixed block."""
    name = row.get('piece') or (f'{modern_pieces.OPEN_SHOWER}_{round(row["w"])}x{round(row["d"])}_FR' if row['type'] == 'shower' else '')
    piece = modern_pieces.resized(name, w, d)
    return piece['name'] if piece else None


def _axes(row: dict[str, Any]) -> tuple[tuple[float, float], tuple[float, float]]:
    """Unit vectors of a piece: along its back, and from its back to its front."""
    rot = place_layout.ROT[row['back']] if row.get('back') in place_layout.ROT else float(row.get('rot') or 0)
    r = math.radians(rot)
    return (math.cos(r), math.sin(r)), (math.sin(r), -math.cos(r))


def _resized(row: dict[str, Any], w: float, d: float, piece: str | None = None, side: int = 0) -> dict[str, Any]:
    """New size with the back staying on its wall; side -1 / 0 / 1 keeps the left end, the middle or the right end."""
    along, front = _axes(row)
    da, df = side * (row['w'] - w) / 2, (d - row['d']) / 2
    at = [round(row['at'][0] + along[0] * da + front[0] * df), round(row['at'][1] + along[1] * da + front[1] * df)]
    out = {**row, 'w': round(w), 'd': round(d), 'at': at}
    piece = piece or _tailored(row, w, d)
    if piece:
        out['piece'] = piece
    return out


def _moved(row: dict[str, Any], dx: float, dy: float) -> dict[str, Any]:
    return {**row, 'at': [round(row['at'][0] + dx), round(row['at'][1] + dy)]}


def _candidates(row: dict[str, Any], room):
    """(kind, row) from the smallest change to the largest."""
    along, front = _axes(row)
    for step in (15, 30, 50, 80, 120, 170, 230, 300):
        for a, f in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1)):
            yield 'moved', _moved(row, step * (a * along[0] + f * front[0]), step * (a * along[1] + f * front[1]))
    if row.get('box') or row['type'] in BOX_TYPES or _tailored(row, row['w'], row['d']):
        floor = max(MIN_WIDTH.get(row['type'], 600), row['w'] * 0.55)
        for cut in range(50, 1500, 50):
            if row['w'] - cut < floor:
                break
            for side in (-1, 1, 0):
                yield 'resized', _resized(row, row['w'] - cut, row['d'], side=side)
    else:
        squat = modern_pieces.is_squat(row.get('piece'))                 # a squat pan is not replaced by a seat
        smaller = sorted((p for p in furnlib.pieces() if p['type'] == row['type'] and modern_pieces.is_squat(p.get('name')) == squat and p['w'] * p['d'] < row['w'] * row['d'] * 0.97),
                         key=lambda p: -p['w'] * p['d'])
        for p in smaller[:6]:
            for side in (0, -1, 1):
                yield 'resized', _resized(row, float(p['w']), float(p['d']), p.get('name'), side)
    if room is None:
        return
    spots = []
    for back in 'NESW':
        wall, lo, hi, inward = room.side(back)
        half = row['w'] / 2
        for pos in range(round(lo + half + 10), round(hi - half - 10) + 1, 100):
            off = row['d'] / 2 + 5
            at = [pos, wall + inward[1] * off] if back in 'NS' else [wall + inward[0] * off, pos]
            spots.append((math.dist(at, row['at']) + (0 if back == row.get('back') else 400), {**{k: v for k, v in row.items() if k != 'rot'}, 'back': back, 'at': [round(v) for v in at]}))
    for _, spot in sorted(spots, key=lambda s: s[0]):
        yield 'relocated', spot


def _repair(layout: Layout, rows: list[dict[str, Any] | None], i: int) -> str:
    """Give row i the least change that makes it pass; returns what happened."""
    row = rows[i]
    room = layout.item(row).room
    # judge against the pieces of this room only: nothing elsewhere can touch it
    near = [j for j, r in enumerate(rows) if r is not None and j != i and (room is None or layout.item(r).room is room)]
    carried = []                                               # sink / stove standing in this worktop move along with it
    if row['type'] in WORKTOP:
        outline = Polygon(layout.item(row).rect).buffer(15)
        carried = [j for j in near if rows[j]['type'] in BUILT_IN and outline.covers(Polygon(layout.item(rows[j]).rect))]
    fixed = [rows[j] for j in near if j not in carried]
    area = None if room is None else Polygon(room.poly).buffer(400)
    for kind, cand in _candidates(row, room):
        if area is not None and not area.covers(box(cand['at'][0] - 1, cand['at'][1] - 1, cand['at'][0] + 1, cand['at'][1] + 1)):
            continue
        mates = [rows[j] for j in carried]
        if kind == 'moved':
            dx, dy = cand['at'][0] - row['at'][0], cand['at'][1] - row['at'][1]
            mates = [_moved(m, dx, dy) for m in mates]
        elif kind == 'relocated' and mates:
            continue
        trial = [cand, *mates, *fixed]
        if not layout.reasons(trial, only=set(range(1 + len(mates)))):
            rows[i] = cand
            for j, m in zip(carried, mates):
                rows[j] = m
            return kind
    rows[i] = None
    for j in carried:
        rows[j] = None
    return 'removed'


def _clear_door(layout: Layout, rows: list[dict[str, Any]], i: int, free: set[int]) -> bool:
    """Slide row i along its wall (with the pieces standing right beside it) until the whole door range is free."""
    row = rows[i]
    room, outline = layout.item(row).room, Polygon(layout.item(row).rect).buffer(40)
    beside = [j for j, r in enumerate(rows) if j != i and j in free and r.get('back') == row.get('back') and outline.intersects(Polygon(layout.item(r).rect))]
    same_room = [j for j, r in enumerate(rows) if layout.item(r).room is room]
    along, _ = _axes(row)
    for step in range(40, 641, 40):
        for sign in (1, -1):
            for group in ([i], [i, *beside]) if beside else ([i],):
                trial = {j: _moved(rows[j], sign * step * along[0], sign * step * along[1]) if j in group else rows[j] for j in same_room}
                if any(layout.in_door_range(trial[j]) for j in group) or layout.reasons(list(trial.values())):
                    continue
                for j in group:
                    rows[j] = trial[j]
                return True
    return False


def _order(rows: list[dict[str, Any]], i: int) -> int:
    kind = rows[i]['type']
    return YIELDS.index(kind) if kind in YIELDS else 0


def settle_layout(data: dict[str, Any]) -> dict[str, Any]:
    """{'features', 'spec', 'doorPolys', 'fix', 'fixOnly'} -> {'items', 'issues', 'changes'}; issue indices refer to the
    returned items. `fixOnly` (indices) limits what may be changed: the other pieces are the user's and stay put."""
    features = data.get('features')
    if not isinstance(features, list) or not features:
        raise DrawingError('缺少拆改底图，请先完成原图识别。')
    spec = checked_spec(data.get('spec'))
    layout = Layout(features, spec, data.get('doorPolys'))
    given = spec.get('items', [])
    rows: list[Any] = [dict(r) for r in given if _valid_row(r)]
    changes: list[dict[str, Any]] = []
    if data.get('fix'):
        only = data.get('fixOnly')
        free = set(range(len(given))) if only is None else {i for i in only if isinstance(i, int)}
        free = {k for k, i in enumerate(i for i, r in enumerate(given) if _valid_row(r)) if i in free}
        rows = [_real_size(r) if i in free else r for i, r in enumerate(rows)]
        note = {'moved': '已挪开', 'resized': '已改小', 'relocated': '已换位置', 'removed': '放不下，已移除'}
        for _ in range(3 * len(rows)):
            alive = [i for i, r in enumerate(rows) if r is not None]
            bad = [alive[k] for k in layout.reasons([rows[i] for i in alive]) if alive[k] in free]
            if not bad:
                break
            i = min(bad, key=lambda n: (_order(rows, n), n))
            before = rows[i]
            room = layout.item(before).room
            what = _repair(layout, rows, i)
            changes.append({'name': _name(before), 'room': room.name if room else '', 'what': what,
                            'text': f'{room.name if room else ""}「{_name(before)}」{note[what]}'})
        kept = [i for i, r in enumerate(rows) if r is not None]
        rows, free = [rows[i] for i in kept], {k for k, i in enumerate(kept) if i in free}
        for i in sorted(free):
            if layout.in_door_range(rows[i]) and not layout.reasons(rows, only={i}) and _clear_door(layout, rows, i, free):
                room = layout.item(rows[i]).room
                changes.append({'name': _name(rows[i]), 'room': room.name if room else '', 'what': 'moved',
                                'text': f'{room.name if room else ""}「{_name(rows[i])}」已让开门'})
    notes = layout.notes(rows)
    issues = [{'index': i, 'reasons': why} for i, why in sorted(layout.reasons(rows).items())]
    last = {(c['room'], c['name']): c for c in changes}
    return {'items': rows, 'issues': issues, 'changes': list(last.values()),
            'notes': [{'index': i, 'texts': t} for i, t in sorted(notes.items()) if not any(q['index'] == i for q in issues)]}
