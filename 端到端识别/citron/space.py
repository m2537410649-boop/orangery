"""Room geometry and combination search for the Citron designer (`compose.py`).

The network says roughly where the main pieces belong; a drawing needs exact positions that satisfy every rule at once.
Here a room becomes walls (real wall only, with its windows), door ranges and a walking grid. Candidates for each part of
a room (bed group, wardrobe, ...) are checked in bulk and combined by a beam search, so pieces are chosen together instead
of one after another. All sizes in mm, all furniture parallel to the walls.
"""
from __future__ import annotations

import math
from collections import deque
from copy import copy
from dataclasses import dataclass, field, replace
from typing import Any, Callable, Iterable, Optional, Sequence

import numpy as np
import shapely
from shapely.geometry import LineString, Polygon, box
from shapely.ops import unary_union

from borders import SEAM
from home_rules import allowed_before, clearance

INWARD = {'N': (0, -1), 'E': (-1, 0), 'S': (0, 1), 'W': (1, 0)}
OPPOSITE = {'N': 'S', 'S': 'N', 'E': 'W', 'W': 'E'}
CASING = 80                         # door casing: a cabinet next to a doorway keeps this much from the opening
DOOR_KEEP = 600                     # nothing stands this close in front of a doorway (tools/make_set.door_check)
CURTAIN = 260                       # tall cabinets stay out of this strip in front of a window (curtain and daylight)
NOTCHED = {'flue', 'pipe'}          # a worktop is cut around these
FAR = 1e8

@dataclass(frozen=True)
class Piece:
    type: str
    back: str
    rect: tuple[float, float, float, float]
    label: str = ''
    piece: str = ''
    tall: bool = False

    @property
    def w(self) -> float:
        x0, y0, x1, y1 = self.rect
        return x1 - x0 if self.back in 'NS' else y1 - y0

    @property
    def d(self) -> float:
        x0, y0, x1, y1 = self.rect
        return y1 - y0 if self.back in 'NS' else x1 - x0

    @property
    def centre(self) -> tuple[float, float]:
        x0, y0, x1, y1 = self.rect
        return (x0 + x1) / 2, (y0 + y1) / 2

    @property
    def along(self) -> float:
        return self.centre[0] if self.back in 'NS' else self.centre[1]

    def moved(self, dx: float, dy: float) -> 'Piece':
        x0, y0, x1, y1 = self.rect
        return replace(self, rect=(x0 + dx, y0 + dy, x1 + dx, y1 + dy))

    def item(self) -> dict[str, Any]:
        out: dict[str, Any] = {'type': self.type, 'w': round(self.w), 'd': round(self.d), 'back': self.back,
                               'at': [round(v) for v in self.centre]}
        if self.tall:
            out['tall'] = True
        if self.label:
            out['label'] = self.label
        if self.piece:
            out['piece'] = self.piece
        return out


@dataclass
class Cand:
    """One way to do one part of a room: its pieces, the floor that must stay free, and what is not ideal about it."""
    pieces: tuple[Piece, ...] = ()
    clear: tuple[tuple[float, float, float, float], ...] = ()
    cost: float = 0.0
    note: dict[str, Any] = field(default_factory=dict)


def strip(back: str, c: float, lo: float, hi: float, d: float, off: float = 0.0) -> tuple[float, float, float, float]:
    """Rectangle standing with its back `off` away from the wall line c, from lo to hi along the wall, d deep."""
    if back == 'N':
        return lo, c - off - d, hi, c - off
    if back == 'S':
        return lo, c + off, hi, c + off + d
    if back == 'E':
        return c - off - d, lo, c - off, hi
    return c + off, lo, c + off + d, hi


def front(rect: Sequence[float], back: str, depth: float, inset: float = 35.0) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = rect
    return {'N': (x0 + inset, y0 - depth, x1 - inset, y0), 'S': (x0 + inset, y1, x1 - inset, y1 + depth),
            'E': (x0 - depth, y0 + inset, x0, y1 - inset), 'W': (x1, y0 + inset, x1 + depth, y1 - inset)}[back]


def sides(rect: Sequence[float], back: str, depth: float, inset: float = 30.0) -> list[tuple[float, float, float, float]]:
    """The strips at the low and the high end along the wall."""
    x0, y0, x1, y1 = rect
    if back in 'NS':
        return [(x0 - depth, y0 + inset, x0, y1 - inset), (x1, y0 + inset, x1 + depth, y1 - inset)]
    return [(x0 + inset, y0 - depth, x1 - inset, y0), (x0 + inset, y1, x1 - inset, y1 + depth)]


def standing(piece: Piece, depth: Optional[float] = None) -> tuple[tuple[float, float, float, float], ...]:
    """The free space the piece needs in front of it and beside it."""
    ahead, beside = clearance(piece.type)
    out = [front(piece.rect, piece.back, ahead if depth is None else depth)]
    return tuple(out + (sides(piece.rect, piece.back, beside) if beside else []))


@dataclass
class Wall:
    back: str
    c: float
    lo: float
    hi: float
    wins: list[tuple[float, float]] = field(default_factory=list)
    corner_lo: bool = False                 # another wall meets this end (a cabinet can close against it)
    corner_hi: bool = False

    @property
    def length(self) -> float:
        return self.hi - self.lo

    def at(self, t: float, out: float = 0.0) -> tuple[float, float]:
        n = INWARD[self.back]
        return (t, self.c + n[1] * out) if self.back in 'NS' else (self.c + n[0] * out, t)

    def rect(self, lo: float, hi: float, d: float, off: float = 0.0) -> tuple[float, float, float, float]:
        return strip(self.back, self.c, lo, hi, d, off)

    def blank(self) -> list['Wall']:
        """The parts without a window behind them."""
        spans, lo = [], self.lo
        for a, b in sorted(self.wins):
            spans.append((lo, a - 30))
            lo = max(lo, b + 30)
        spans.append((lo, self.hi))
        return [Wall(self.back, self.c, a, b, [], self.corner_lo and a == self.lo, self.corner_hi and b == self.hi)
                for a, b in spans if b - a >= 300]


def _cut(lo: float, hi: float, holes: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    out = [(lo, hi)]
    for a, b in holes:
        out = [s for x, y in out for s in ((x, min(y, a)), (max(x, b), y)) if s[1] - s[0] > 1]
    return out


def _ring(points: Any) -> Optional[Polygon]:
    try:
        shape = Polygon([(float(p[0]), float(p[1])) for p in points]).buffer(0)
    except (TypeError, ValueError, IndexError):
        return None
    return None if shape.is_empty else shape


def _flat(a: Sequence[float], b: Sequence[float], back: str) -> Optional[tuple[float, float, float]]:
    """A line parallel to a wall with this back -> (coordinate across, low, high); None when it runs the other way."""
    along, across = (0, 1) if back in 'NS' else (1, 0)
    if abs(b[across] - a[across]) > 0.3 * abs(b[along] - a[along]):
        return None
    lo, hi = sorted((float(a[along]), float(b[along])))
    return (float(a[across]) + float(b[across])) / 2, lo, hi


class Space:
    """One room of the plan as a designer needs it."""

    def __init__(self, zone: dict, solids: Sequence[dict] = (), doors: Sequence[Any] = (), others: Sequence[dict] = (), rooms: Sequence[dict] = ()):
        self.zone, self.name, self.category = zone, str(zone.get('name') or ''), str(zone.get('category') or 'other')
        poly = Polygon([(float(p[0]), float(p[1])) for p in zone.get('points') or []],
                       [h for h in zone.get('holes') or [] if len(h) >= 3]).buffer(0)
        self.poly = max(poly.geoms, key=lambda g: g.area) if poly.geom_type == 'MultiPolygon' else poly
        self.area = self.poly.area / 1e6
        self.openings = [o for o in zone.get('openings') or [] if o.get('a') and o.get('b')]
        self.solids: list[tuple[str, Polygon]] = []
        for s in solids or []:
            shape = _ring(s.get('points') or [])
            if shape is not None and shape.intersects(self.poly):
                kind = str(s.get('kind') or 'wall')
                if kind in ('column', 'flue', 'pipe') or shape.intersection(self.poly).area > 4e4:
                    self.solids.append((kind, shape))
        self.flues = [s for k, s in self.solids if k == 'flue']
        self.pipes = [s for k, s in self.solids if k == 'pipe']
        near = [r for r in (_ring(z.get('points') or []) for z in rooms if z.get('name') != zone.get('name')) if r is not None]
        self.beyond = unary_union([r for r in near if r.distance(self.poly) < 100])
        self.walls = self._walls()
        self.panes = [(*map(float, o['a']), *map(float, o['b'])) for o in zone.get('windows') or [] if o.get('a') and o.get('b')
                      and LineString((o['a'], o['b'])).distance(self.poly) < 400]
        self._keep(doors)
        taken = [footprint(o) for o in others or []]
        hard = unary_union([s for k, s in self.solids if k not in NOTCHED] + taken)
        inner = self.poly.buffer(6, join_style=2)
        self.floor = inner.difference(hard)                                               # worktops
        self.clean = self.floor.difference(unary_union([s for k, s in self.solids if k in NOTCHED]))   # everything else
        # a chair may be pulled out over a line that only divides two rooms: free space goes on into a room open to this one
        ways = [r for z in rooms if z.get('name') in (zone.get('openTo') or []) and (r := _ring(z.get('points') or [])) is not None]
        self.free = unary_union([self.poly, *(r.buffer(6, join_style=2) for r in ways)]).difference(hard) if ways else self.poly
        self.free = unary_union([self.free, self.poly])
        for shape in (self.floor, self.clean, self.keep, self.glass, self.poly, self.free):
            shapely.prepare(shape)
        self._grid: Optional[Walk] = None

    # ---- walls -------------------------------------------------------------------------------------------------
    def _walls(self) -> list[Wall]:
        rows: list[Wall] = []
        for e in self.zone.get('edges') or []:
            back = e.get('back')
            flat = _flat(e['a'], e['b'], back) if back in INWARD else None
            if flat is None or e.get('setBack') or (e.get('isOpen') and self.beyond.is_empty) or abs(e['a'][1] - e['b'][1] if back in 'NS' else e['a'][0] - e['b'][0]) > 25:
                continue
            rows.append(Wall(back, *flat))
        rows.sort(key=lambda w: (w.back, w.lo))
        merged: list[Wall] = []
        for w in rows:
            mate = next((m for m in merged if m.back == w.back and abs(m.c - w.c) <= 25 and w.lo - m.hi <= 25 and w.lo >= m.lo), None)
            if mate:
                mate.hi = max(mate.hi, w.hi)
                mate.c = (min if w.back in 'NE' else max)(mate.c, w.c)
            else:
                merged.append(w)
        holes, wins = self.openings, self.zone.get('windows') or []
        out = []
        for w in merged:
            gaps = [(f[1] - CASING, f[2] + CASING) for o in holes for f in [_flat(o['a'], o['b'], w.back)]
                    if f and abs(f[0] - w.c) < 340]
            glass = [(f[1], f[2]) for o in wins for f in [_flat(o['a'], o['b'], w.back)]
                     if f and abs(f[0] - w.c) < 340 and min(f[2], w.hi) - max(f[1], w.lo) >= 180]
            # two rooms that touch without a wall between them: nothing can lean on that line
            line = LineString([w.at(w.lo, -SEAM), w.at(w.hi, -SEAM)]).intersection(self.beyond)
            for part in getattr(line, 'geoms', [line]):
                if not part.is_empty and part.length > 60:
                    x0, y0, x1, y1 = part.bounds
                    gaps.append((x0, x1) if w.back in 'NS' else (y0, y1))
            for lo, hi in _cut(w.lo, w.hi, sorted(gaps)):
                if hi - lo < 250:
                    continue
                part = Wall(w.back, w.c, lo, hi, [(max(a, lo), min(b, hi)) for a, b in glass if min(b, hi) - max(a, lo) > 60])
                part.corner_lo, part.corner_hi = self._closed(part, lo, -1), self._closed(part, hi, 1)
                out.append(part)
        return out

    def _closed(self, wall: Wall, t: float, sign: int) -> bool:
        return not self.poly.covers(shapely.Point(wall.at(t + sign * 60, 250)))

    def depth(self, wall: Wall, lo: float, hi: float, limit: float = 9000.0) -> float:
        """How far a strip lo..hi can reach from the wall before it meets something."""
        near, far = 0.0, limit
        for _ in range(12):
            mid = (near + far) / 2
            x0, y0, x1, y1 = wall.rect(lo + 5, hi - 5, mid)
            if self.clean.covers(box(x0, y0, x1, y1)):
                near = mid
            else:
                far = mid
        return float(round(max(0.0, near - 6))) if near < limit - 10 else limit        # `clean` reaches 6 into the walls

    # ---- doors and windows ---------------------------------------------------------------------------------------
    def _keep(self, doors: Sequence[Any]) -> None:
        ranges, self.gates = [], []
        for o in self.openings:
            a, b = o['a'], o['b']
            flat = abs(a[1] - b[1]) < abs(a[0] - b[0])
            lo, hi = sorted((a[0], b[0]) if flat else (a[1], b[1]))
            c = (a[1] + b[1]) / 2 if flat else (a[0] + b[0]) / 2
            deep = 1000 if o.get('isEntry') else DOOR_KEEP
            for reach in (300, 500, 800):
                inside = [s for s in (1, -1) if self.poly.covers(shapely.Point(((lo + hi) / 2, c + s * reach) if flat else (c + s * reach, (lo + hi) / 2)))]
                if inside:
                    break
            side = inside[0] if len(inside) == 1 else 0
            ranges.append(box(lo + 20, c - deep, hi - 20, c + deep) if flat else box(c - deep, lo + 20, c + deep, hi - 20))
            step = side * 450
            self.gates.append({'at': ((lo + hi) / 2, c + step) if flat else (c + step, (lo + hi) / 2), 'width': hi - lo, 'flat': flat,
                               'line': c, 'lo': lo, 'hi': hi, 'entry': bool(o.get('isEntry')), 'side': side, 'mid': ((lo + hi) / 2, c) if flat else (c, (lo + hi) / 2)})
        swings = [p for p in map(_ring, doors or []) if p is not None and p.intersects(self.poly)]
        self.keep = unary_union(ranges + [self._leaf_square(p) for p in swings]).buffer(0)
        self.swept = unary_union([box(*r.bounds) for r in ranges] + swings).buffer(0)
        strips = [box(*w.rect(a - 20, b + 20, CURTAIN)) for w in self.walls for a, b in w.wins]
        lines = [LineString((o['a'], o['b'])).buffer(150) for o in self.zone.get('windows') or [] if o.get('a') and o.get('b')]
        self.glass = unary_union(strips + lines).buffer(0)

    def only_swept(self) -> 'Space':
        """The same room where a piece may stand in the corner of the door square that the leaf never touches."""
        other = copy(self)
        other.keep = self.swept
        shapely.prepare(other.keep)
        return other

    def _leaf_square(self, swing: Polygon) -> Polygon:
        """The whole square a door leaf passes through, from the face of the wall (layout_settle, make_set.door_check):
        the page draws the leaf as a quarter circle from the middle of the wall."""
        x0, y0, x1, y1 = swing.bounds
        for g in self.gates:
            lo, hi, c = g['lo'], g['hi'], g['line']
            (u0, u1), (v0, v1) = ((x0, x1), (y0, y1)) if g['flat'] else ((y0, y1), (x0, x1))
            if min(hi, u1) - max(lo, u0) < 0.6 * (hi - lo) or not (abs(v0 - c) < 60 or abs(v1 - c) < 60):
                continue
            side, mid = (1 if v1 - c > c - v0 else -1), (lo + hi) / 2
            face = next((t for t in range(0, 260, 10) if self.poly.covers(shapely.Point((mid, c + side * t) if g['flat'] else (c + side * t, mid)))), 0)
            near, far = sorted((c, c + side * (face + hi - lo + 10)))
            return box(lo, near, hi, far) if g['flat'] else box(near, lo, far, hi)
        return swing.envelope.buffer(40, join_style=2)

    @property
    def door(self) -> Optional[dict]:
        """The way in: the entrance of the home, else the narrowest doorway (a wide opening leads on to a balcony)."""
        return min(self.gates, key=lambda g: (not g['entry'], g['width'])) if self.gates else None

    def daylight(self, point: Sequence[float]) -> float:
        """Distance to the nearest window or wide glazed opening, in m."""
        px, py = point
        best = 6000.0
        for ax, ay, bx, by in self.panes:
            dx, dy = bx - ax, by - ay
            t = min(1.0, max(0.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy or 1.0)))
            best = min(best, math.hypot(px - ax - t * dx, py - ay - t * dy))
        return best / 1000

    # ---- candidates ------------------------------------------------------------------------------------------------
    def admit(self, cands: list[Cand], strict: bool = True) -> list[Cand]:
        """Keep the candidates that stand inside the room, off the doors, the flues and (when tall) the windows, with their
        free space inside the room."""
        rects, owner, tall, notch, clear, cowner = [], [], [], [], [], []
        for i, c in enumerate(cands):
            for p in c.pieces:
                rects.append(p.rect), owner.append(i), tall.append(p.tall), notch.append(p.type == 'counter')
            for r in c.clear:
                clear.append(r), cowner.append(i)
        ok = np.ones(len(cands), bool)
        if rects:
            r, who = np.asarray(rects, float), np.asarray(owner)
            boxes = shapely.box(r[:, 0] + 3, r[:, 1] + 3, r[:, 2] - 3, r[:, 3] - 3)
            inner = shapely.box(r[:, 0] + 25, r[:, 1] + 25, r[:, 2] - 25, r[:, 3] - 25)
            good = np.where(np.asarray(notch), shapely.covers(self.floor, boxes), shapely.covers(self.clean, boxes))
            good &= ~shapely.intersects(self.keep, inner)
            good &= ~(np.asarray(tall) & shapely.intersects(self.glass, inner))
            np.logical_and.at(ok, who, good)
        if clear and strict:
            r, who = np.asarray(clear, float), np.asarray(cowner)
            boxes = shapely.box(r[:, 0] + 18, r[:, 1] + 18, np.maximum(r[:, 2] - 18, r[:, 0] + 19), np.maximum(r[:, 3] - 18, r[:, 1] + 19))
            np.logical_and.at(ok, who, shapely.covers(self.free, boxes))
        return [c for c, k in zip(cands, ok) if k]

    @property
    def walk(self) -> 'Walk':
        if self._grid is None:
            self._grid = Walk(self)
        return self._grid


def footprint(row: dict) -> Polygon:
    """The floor under a piece of furniture of the page, 10 less on every side: touching is no overlap."""
    w, d = (float(row.get(k) or 0) for k in ('w', 'd'))
    if row.get('back') in ('E', 'W'):
        w, d = d, w
    x, y = map(float, row['at'][:2])
    return box(x - w / 2 + 10, y - d / 2 + 10, x + w / 2 - 10, y + d / 2 - 10)


# ---- combination search --------------------------------------------------------------------------------------------
def _stack(rows: Sequence[Sequence[Sequence[float]]]) -> np.ndarray:
    size = max((len(r) for r in rows), default=0) or 1
    out = np.full((len(rows), size, 4), FAR)
    for i, r in enumerate(rows):
        if r:
            out[i, :len(r)] = r
    return out


def _touch(a: np.ndarray, b: np.ndarray, slack: float) -> np.ndarray:
    """(n, p, 4) x (m, q, 4) -> (n, m): any rectangle of a overlapping any rectangle of b by more than `slack`."""
    a, b = a[:, None, :, None, :], b[None, :, None, :, :]
    hit = ((a[..., 0] < b[..., 2] - slack) & (b[..., 0] < a[..., 2] - slack)
           & (a[..., 1] < b[..., 3] - slack) & (b[..., 1] < a[..., 3] - slack) & (a[..., 0] < FAR / 2) & (b[..., 0] < FAR / 2))
    return hit.any(axis=(2, 3))


def overlap(a: Sequence[Cand], b: Sequence[Cand], through: bool = False) -> np.ndarray:
    """Which pairs cannot stand together. `through`: free space of one may cross the other (an open shower floor)."""
    sa, sb = _stack([[p.rect for p in c.pieces] for c in a]), _stack([[p.rect for p in c.pieces] for c in b])
    out = _touch(sa, sb, 8)

    def before(those: Sequence[Cand], kinds: set[str]) -> np.ndarray:
        """What of `those` counts as in the way in front of pieces of these kinds."""
        fine = frozenset.intersection(*(allowed_before(k) for k in kinds)) if kinds else frozenset()
        return _stack([[p.rect for p in c.pieces if p.type not in fine] for c in those])
    if not through:
        ka, kb = ({p.type for c in those for p in c.pieces} for those in (a, b))
        out |= _touch(_stack([c.clear for c in a]), before(b, ka), 26) | _touch(before(a, kb), _stack([c.clear for c in b]), 26)
    return out


def search(slots: Sequence[Sequence[Cand]], pair: Optional[Callable[[int, int], Any]] = None,
           through: Iterable[tuple[int, int]] = (), keep: int = 240) -> list[tuple[float, list[Cand]]]:
    """Best combinations taking one candidate from each slot, best first. pair(i, j) -> cost matrix between two slots.

    The pieces are chosen one after the other, looking ahead: what counts is not the cost so far but that plus the least every
    piece still to come would cost beside the ones chosen. A pan and a shower that leave no place for a basin are dropped
    before the basin's turn. Every wall the first piece can stand on keeps a share of the places: a room usually has more than
    one good answer."""
    slots = [list(s) for s in slots]
    if any(not s for s in slots):
        return []
    through = {tuple(sorted(t)) for t in through}
    own = [np.array([c.cost for c in s]) for s in slots]
    wall = np.array([hash(c.pieces[0].back) if c.pieces else 0 for c in slots[0]])
    beside = {}
    for j in range(1, len(slots)):
        for i in range(j):
            beside[i, j] = np.where(overlap(slots[i], slots[j], (i, j) in through), np.inf, 0.0)
            extra = pair(i, j) if pair else None
            if extra is not None:
                beside[i, j] = beside[i, j] + extra

    def leading(cost: np.ndarray, side: np.ndarray, count: int) -> np.ndarray:
        order = np.argsort(cost, kind='stable')
        order = order[np.isfinite(cost[order])]
        chosen = np.zeros(len(order), bool)
        chosen[:count] = True
        for w in np.unique(side):
            chosen[np.flatnonzero(side[order] == w)[:count // 6]] = True
        return order[chosen]

    def ahead(pick: np.ndarray) -> np.ndarray:
        """The least the pieces still to come will cost, each looked at by itself."""
        done, least = pick.shape[1], np.zeros(len(pick))
        for k in range(done, len(slots)):
            least += (own[k][None, :] + sum(beside[i, k][pick[:, i]] for i in range(done))).min(1)
        return least
    cost, pick = own[0], np.arange(len(slots[0]))[:, None]
    for j in range(len(slots)):
        if j:
            flat = (cost[:, None] + own[j][None, :] + sum(beside[i, j][pick[:, i]] for i in range(j))).ravel()
            order = leading(flat, np.repeat(wall[pick[:, 0]], len(own[j])), 5 * keep)
            rows, cols = np.unravel_index(order, (len(cost), len(own[j])))
            cost, pick = flat[order], np.concatenate([pick[rows], cols[:, None]], axis=1)
        order = leading(cost + ahead(pick), wall[pick[:, 0]], keep)
        cost, pick = cost[order], pick[order]
        if not len(cost):
            return []
    return [(float(c), [slots[k][n] for k, n in enumerate(p)]) for c, p in zip(cost, pick)]


# ---- walking ---------------------------------------------------------------------------------------------------------
class Walk:
    """The room as a grid of 100 mm cells (150 in a very large room): can a person still get from every door to every piece, and which floor do
    people cross on their way through?"""

    def __init__(self, space: Space):
        self.space = space
        self.cell = 100.0 if space.area < 50 else 150.0
        x0, y0, x1, y1 = space.poly.bounds
        self.x0, self.y0 = x0, y0
        self.nx, self.ny = int((x1 - x0) / self.cell) + 1, int((y1 - y0) / self.cell) + 1
        self.xs = x0 + (np.arange(self.nx) + 0.5) * self.cell
        self.ys = y0 + (np.arange(self.ny) + 0.5) * self.cell
        gx, gy = np.meshgrid(self.xs, self.ys, indexing='ij')
        self.open = shapely.contains_xy(space.clean, gx, gy)
        for g in space.gates:                                    # the doorways themselves belong to the way
            lo, hi, c = g['lo'], g['hi'], g['line']
            along, across = (gx, gy) if g['flat'] else (gy, gx)
            self.open |= (along > lo + 40) & (along < hi - 40) & (abs(across - c) < 260)
        self.traffic = self._traffic()
        self._sum = np.pad(self.traffic.astype(float).cumsum(0).cumsum(1), ((1, 0), (1, 0)))

    def _shrink(self, free: np.ndarray, half: float) -> np.ndarray:
        """Cells a person of this half width can stand on."""
        cells = max(1, round(half / self.cell))
        for axis in (0, 1):
            out = free.copy()
            for k in range(1, cells + 1):
                for sign in (1, -1):
                    moved = np.zeros_like(free)
                    src = [slice(None), slice(None)]
                    dst = [slice(None), slice(None)]
                    src[axis], dst[axis] = (slice(k, None), slice(None, -k)) if sign > 0 else (slice(None, -k), slice(k, None))
                    moved[tuple(dst)] = free[tuple(src)]
                    out &= moved
            free = out
        return free

    def _near(self, mask: np.ndarray, point: Sequence[float], reach: float = 700.0) -> list[tuple[int, int]]:
        ix, iy = np.nonzero(mask)
        if not len(ix):
            return []
        far = np.hypot(self.xs[ix] - point[0], self.ys[iy] - point[1])
        k = int(np.argmin(far))
        return [(int(ix[k]), int(iy[k]))] if far[k] <= reach else []

    def _ways_from(self, mask: np.ndarray, start: tuple[int, int]) -> dict[tuple[int, int], tuple[int, int]]:
        """Shortest ways from start: every cell with the cell before it."""
        seen, before, todo = mask.copy(), {}, deque([start])
        seen[start] = False
        nx, ny = mask.shape
        while todo:
            cell = todo.popleft()
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
                nxt = (cell[0] + dx, cell[1] + dy)
                if 0 <= nxt[0] < nx and 0 <= nxt[1] < ny and seen[nxt]:
                    seen[nxt] = False
                    before[nxt] = cell
                    todo.append(nxt)
        return before

    @staticmethod
    def _reach(mask: np.ndarray, start: tuple[int, int]) -> np.ndarray:
        """All cells connected with start."""
        out = np.zeros_like(mask)
        out[start] = True
        count = 1
        while True:
            for _ in range(6):
                grown = out.copy()
                grown[1:] |= out[:-1]
                grown[:-1] |= out[1:]
                grown[:, 1:] |= grown[:, :-1].copy()
                grown[:, :-1] |= grown[:, 1:].copy()
                out = grown & mask
            now = int(out.sum())
            if now == count:
                return out
            count = now

    def _traffic(self) -> np.ndarray:
        """Floor people cross between the doors of the empty room, about 900 wide."""
        out = np.zeros_like(self.open)
        gates = self.space.gates
        if len(gates) < 2:
            return out
        free = self._shrink(self.open, 300)
        start = self._near(free, max(gates, key=lambda g: (g['entry'], g['width']))['at'])
        if not start:
            return out
        before = self._ways_from(free, start[0])
        wide = round(400 / self.cell)
        for g in gates:
            for cell in self._near(free, g['at']):
                while cell in before:
                    out[max(0, cell[0] - wide):cell[0] + wide + 1, max(0, cell[1] - wide):cell[1] + wide + 1] = True
                    cell = before[cell]
        return out & self.open

    def crossed(self, rects: np.ndarray) -> np.ndarray:
        """m2 of walking floor each rectangle (n, 4) stands on."""
        ix0 = np.clip(((rects[:, 0] - self.x0) / self.cell).round().astype(int), 0, self.nx)
        ix1 = np.clip(((rects[:, 2] - self.x0) / self.cell).round().astype(int), 0, self.nx)
        iy0 = np.clip(((rects[:, 1] - self.y0) / self.cell).round().astype(int), 0, self.ny)
        iy1 = np.clip(((rects[:, 3] - self.y0) / self.cell).round().astype(int), 0, self.ny)
        s = self._sum
        return (s[ix1, iy1] - s[ix0, iy1] - s[ix1, iy0] + s[ix0, iy0]) * (self.cell / 1000) ** 2

    def ways(self, pieces: Sequence[Piece], half: float = 300) -> float:
        """0 when every doorway still reaches every other one and every piece, plus 1 for each that does not."""
        free = self.open.copy()
        for p in pieces:
            if p.type in ('sink', 'stove', 'shower'):
                continue
            x0, y0, x1, y1 = p.rect
            free[(self.xs > x0)[:, None] & (self.xs < x1)[:, None] & (self.ys > y0)[None, :] & (self.ys < y1)[None, :]] = False
        gates = self.space.gates
        if not gates:
            return 0.0
        free = self._shrink(free, half)
        start = self._near(free, max(gates, key=lambda g: (g['entry'], g['width']))['at'])
        if not start:
            return float(len(gates))
        reached = self._reach(free, start[0])
        lost = float(sum(not self._near(reached, g['at'], 750) for g in gates))
        for p in pieces:
            if p.type in ('sink', 'stove', 'nightstand', 'coffee table', 'counter', 'dining set', 'shower'):
                continue
            x0, y0, x1, y1 = front(p.rect, p.back, 750, 0)
            window = reached[(self.xs > x0) & (self.xs < x1)][:, (self.ys > y0) & (self.ys < y1)]
            lost += not window.any()
        return lost


def steps(lo: float, hi: float, step: float) -> list[float]:
    """Both ends, the middle and every `step` between."""
    if hi < lo:
        return []
    out = [lo, hi, (lo + hi) / 2] + list(np.arange(math.ceil(lo / step) * step, hi, step))
    return sorted(set(round(v, 1) for v in out))
