"""Room designers: how a lead designer furnishes each kind of room, as candidates and costs for `space.search`.

Every designer lists the ways each part of the room can be done and what is not ideal about each; the search picks the
best whole room. One cost point is a fault a client would mention, three or more is one they would refuse. The network's
proposals (`Brief.prior`) decide between ways that are otherwise about equally good.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Callable, Optional, Sequence

import numpy as np

from home_rules import off_limits, uses

from .space import INWARD, OPPOSITE, Cand, Piece, Space, Wall, box, front, overlap, search, shapely, sides, standing, steps, strip, unary_union
from .taste import by_taste

BEDS = {1800: '双人床_1800x2000', 1500: '双人床_1500x2000', 1200: '单人床_1200x2000'}
FRIDGES = {900: ('冰箱_900x630', 630), 610: ('冰箱_610x631', 631)}
SINKS = {750: ('大单槽_750x430', 430), 600: ('大单槽_600x430', 430)}
STOVE = (780, 450, '灶_780x450')
WASHER = (600, 600, '洗衣机_600x600_3')
COUNTER_D = 600
SLIDING = '移门衣柜'                   # LayoutEngine gives a wardrobe with this label 600 instead of 700 in front


@dataclass
class Brief:
    """What the rest of the home asks of this room."""
    votes: list[list[dict]] = field(default_factory=list)       # what the network proposed, one list per sample
    squat: bool = False                                          # guest bathroom of a home with two or more
    fridge: bool = False                                         # no kitchen has room for it
    kitchen: bool = False                                        # the home has no kitchen of its own: it is part of this room
    washer: bool = False                                         # no balcony or laundry has room for it
    laundry: bool = True                                         # this balcony is the one for washing
    dressing: bool = False                                       # a walk-in closet opens off this bedroom
    master: bool = False                                         # the main bedroom, whatever it is called
    shower: bool = False                                         # no other bathroom has a shower
    pan: bool = False                                            # another bathroom has a toilet
    lobby: bool = False                                          # the way into a bathroom that has no room for a basin
    rooms: list = field(default_factory=list)                    # all rooms, to know where two meet without a wall
    entry: bool = False                                          # the front door opens into this room
    people: int = 4
    have: frozenset = frozenset()                                # pieces the user placed and wants to keep


Design = tuple[float, list[Piece]]
APART = 20.0                                                     # a plan this much worse than the best is no alternative to it
MAIN = {'bed', 'wardrobe', 'sofa', 'sofa (L / with table)', 'dining set', 'toilet', 'shower', 'counter', 'washer', 'bookcase'}


# ---- shared parts ------------------------------------------------------------------------------------------------------
def run(space: Space, wall: Wall, depth: float, notch: bool = False, tall: bool = False) -> list[Wall]:
    """The parts of a wall where something `depth` deep can stand clear of doors, columns and (tall) windows."""
    rect = box(*wall.rect(wall.lo, wall.hi, depth))
    floor = space.floor if notch else space.clean
    off = [space.keep.buffer(-20)] + ([space.glass.buffer(-20)] if tall else [])        # `admit` forgives 25
    bad = unary_union([rect.difference(floor.buffer(2)), *(rect.intersection(o) for o in off)])
    holes = []
    for g in getattr(bad, 'geoms', [bad]):
        if g.area > 200:
            x0, y0, x1, y1 = g.bounds
            holes.append((x0, x1) if wall.back in 'NS' else (y0, y1))
    spans = [(wall.lo, wall.hi)]
    for a, b in sorted(holes):
        spans = [s for x, y in spans for s in ((x, min(y, a)), (max(x, b), y)) if s[1] - s[0] > 1]
    out = []
    for lo, hi in spans:
        if hi - lo >= 300:
            wins = [(max(a, lo), min(b, hi)) for a, b in wall.wins if min(b, hi) - max(a, lo) > 60]
            out.append(Wall(wall.back, wall.c, lo, hi, wins, wall.corner_lo and lo - wall.lo < 5, wall.corner_hi and wall.hi - hi < 5))
    return out


def cabinets(space: Space, kind: str, depth: float, target: float, label: str, cap: float = 3600, least: float = 800,
             weight: float = 2.2, tall: bool = True, front_clear: Optional[float] = None, step: float = 100, worse: float = 0.0) -> list[Cand]:
    """Fitted cabinets: from end to end of a wall where possible, else closed against one end of it."""
    out = []
    for wall in space.walls:
        for part in (wall.blank() if tall else [wall]):
            for r in run(space, part, depth, tall=tall):
                size = r.length
                if size < least:
                    continue
                spans = {(r.lo, r.hi)} if size <= cap else set()
                for w in np.arange(least, min(size, cap), step):
                    spans |= {(r.lo, r.lo + w), (r.hi - w, r.hi)}
                for lo, hi in spans:
                    w, rest_lo, rest_hi = hi - lo, lo - r.lo, r.hi - hi
                    cost = worse + weight * max(0.0, target - w) / 1000 - 0.15 * min(w - target, 1200) / 1000 * (w > target)
                    for rest, closed in ((rest_lo, r.corner_lo), (rest_hi, r.corner_hi)):
                        if 1 < rest < 650 and closed:
                            cost += 0.7                       # a gap nobody can use or clean
                    if not (rest_lo < 1 and r.corner_lo) and not (rest_hi < 1 and r.corner_hi):
                        cost += 0.35                          # closes against no wall
                    p = Piece(kind, r.back, r.rect(lo, hi, depth), label, '', tall)
                    out.append(Cand((p,), standing(p, front_clear), cost, {'w': w, 'full': rest_lo < 1 and rest_hi < 1}))
    return space.admit(out)


def wardrobes(space: Space, target: float, least: float = 800) -> list[Cand]:
    """Hinged doors need 600 in front, sliding ones 500: those are for rooms without the 100 mm to spare."""
    out = (cabinets(space, 'wardrobe', 600, target, '定制衣柜', least=least)
           + cabinets(space, 'wardrobe', 600, target, SLIDING, least=max(least, 1200), front_clear=500, worse=0.45))
    for c in out:                                                         # room for clothes is a need: less only in a recess it fills, or where no plan has more
        c.cost += APART * (c.note['w'] < (1450 if c.note['full'] else 1500)) + 8.0 * max(0.0, 1500 - c.note['w']) / 1000
    return out


def best(cands: Sequence[Cand], count: int) -> list[Cand]:
    return sorted(cands, key=lambda c: c.cost)[:count]


def spread(cands: Sequence[Cand], count: int) -> list[Cand]:
    """The best ones, with a share for every wall and every part of the room: the favourite place may leave no room for the
    other pieces, and then the search needs somewhere else to go."""
    ranked, shares = best(cands, len(cands)), {}
    part = 700 if ranked and ranked[0].pieces[0].type in ('toilet', 'basin', 'shower') else 3500
    for c in ranked:
        p = c.pieces[0]
        shares.setdefault((p.back, int(p.centre[0] // part), int(p.centre[1] // part)), []).append(c)
    each = max(2, count // (2 * max(1, len(shares))))
    first = [c for group in shares.values() for c in group[:each]][:count]
    chosen = {id(c) for c in first}
    return best(first + [c for c in ranked if id(c) not in chosen][:count - len(first)], count)


def passable(space: Space, cands: list[Cand], half: float = 300) -> list[Cand]:
    """A piece near a door that closes the way on its own is out of the question in every combination."""
    base = None
    for c in cands:
        near = any(math.hypot(max(0, p.rect[0] - g['at'][0], g['at'][0] - p.rect[2]), max(0, p.rect[1] - g['at'][1], g['at'][1] - p.rect[3])) < 1100
                   for p in c.pieces for g in space.gates)
        if near:
            base = space.walk.ways((), half) if base is None else base
            c.cost += 3.0 * max(0.0, space.walk.ways(c.pieces, half) - base)
    return cands


def without(cost: float) -> Cand:
    """Going without a piece the room is used for costs more than all that could be said about where it stands; where not
    everything fits, the piece with the higher cost stays."""
    return none(60 + 4 * cost)


def none(cost: float) -> Cand:
    return Cand(cost=cost)


def gaps(space: Space, rect: Sequence[float], others: Sequence[Piece], limit: float = 4000) -> dict[str, float]:
    """Free distance from each side of a rectangle to the next wall or piece."""
    x0, y0, x1, y1 = rect
    out = {}
    blocks = [box(*o.rect) for o in others]
    for side, reach in (('W', (x0 - limit, y0 + 60, x0, y1 - 60)), ('E', (x1, y0 + 60, x1 + limit, y1 - 60)),
                        ('S', (x0 + 60, y0 - limit, x1 - 60, y0)), ('N', (x0 + 60, y1, x1 - 60, y1 + limit))):
        area = box(*reach)
        hits = [area.difference(space.clean.buffer(8))] + [area.intersection(b) for b in blocks]
        gap = limit
        for h in hits:
            if h.is_empty or h.area < 400:
                continue
            for g in getattr(h, 'geoms', [h]):
                if g.area > 400:
                    a, b, c, d = g.bounds
                    gap = min(gap, {'W': x0 - c, 'E': a - x1, 'S': y0 - d, 'N': b - y1}[side])
        out[side] = max(0.0, gap)
    return out


def shift(space: Space, pieces: list[Piece], group: Sequence[int], dx: float, dy: float) -> list[Piece]:
    """Move some pieces together when they still fit; else leave everything as it was."""
    if abs(dx) + abs(dy) < 5:
        return pieces
    moved = [p.moved(dx, dy) if i in group else p for i, p in enumerate(pieces)]
    part = [Cand((moved[i],), _needs(moved[i])) for i in group]
    if len(space.admit(part)) < len(part):
        return pieces
    block = [Cand(tuple(moved[i] for i in group), tuple(c for i in group for c in _needs(moved[i])))]
    rest = [Cand((p,), _needs(p)) for i, p in enumerate(moved) if i not in group and p.type != 'shower']
    hard = [Cand((p,)) for i, p in enumerate(moved) if i not in group and p.type == 'shower']
    if rest and overlap(block, rest).any() or hard and overlap(block, hard, through=True).any():
        return pieces
    return moved


def _needs(piece: Piece) -> tuple:
    """Free space a piece keeps while others are moved around it."""
    if piece.type == 'dining set':
        ends = [front(piece.rect, piece.back, 500)]
        return tuple(ends if '卡座' in piece.piece else ends + [front(piece.rect, OPPOSITE[piece.back], 500)])
    if piece.type == 'bed':                                     # the nightstands stand in the strips beside it
        return (front(piece.rect, piece.back, 480),)
    if piece.type == 'wardrobe' and piece.label == SLIDING:
        return standing(piece, 600)
    return () if piece.type in ('coffee table', 'nightstand') else standing(piece)


def finish(space: Space, combos: list[tuple[float, list[Cand]]], judge: Callable[[list[Piece]], tuple[float, list[Piece]]],
           count: int = 24, half: float = 300) -> list[Design]:
    """Refine the best combinations, check that people can still walk everywhere, and rank them again."""
    out: list[Design] = []
    alike: dict[tuple, int] = {}
    walls: dict[str, int] = {}
    good, looked = 0, 0
    for cost, parts in combos:                           # a few of every arrangement of the main pieces, not thirty of the best one
        key = tuple((c.pieces[0].back, round(c.pieces[0].along / 1500)) if c.pieces else None for c in parts[:2])
        wall = parts[0].pieces[0].back if parts[0].pieces else ''
        done = good >= count or looked >= 3 * count or (out and cost > min(o[0] for o in out) + 6)
        if alike.get(key, 0) >= max(4, count // 5) or (done and walls.get(wall, 0) >= 3):
            continue
        if out and cost > min(o[0] for o in out) + APART:
            break
        looked += 1
        extra, pieces = judge([p for c in parts for p in c.pieces])
        lost = space.walk.ways(pieces, half)
        if not lost:                                     # one that blocks the way does not use up a place
            good += 1
            alike[key] = alike.get(key, 0) + 1
            walls[wall] = walls.get(wall, 0) + 1
        out.append((cost + extra + 3.0 * lost, pieces))
    out.sort(key=lambda o: o[0])
    return out


def crossed(space: Space, cands: list[Cand], weight: float) -> list[Cand]:
    """Standing on the floor people walk across costs `weight` per m2."""
    rows = [(i, p.rect) for i, c in enumerate(cands) for p in c.pieces]
    if rows:
        area = space.walk.crossed(np.asarray([r for _, r in rows], float))
        for (i, _), a in zip(rows, area):
            cands[i].cost += weight * float(a)
    return cands


# ---- bedrooms ----------------------------------------------------------------------------------------------------------
def bed_groups(space: Space, brief: Brief, sizes: dict[int, float], foot: float = 600, side: float = 480) -> list[Cand]:
    out = []
    for wall in space.walls:
        for part in wall.blank():
            for w, worse in sizes.items():
                for a, b in ((500, 500), (450, 450), (400, 400), (500, 0), (0, 500), (450, 0), (0, 450), (0, 0)):
                    total = a + w + b
                    if total > part.length + 1:
                        continue
                    for lo in steps(part.lo, part.hi - total, 100):
                        bed = Piece('bed', part.back, part.rect(lo + a, lo + a + w, 2000), '', BEDS[w])
                        group = [bed]
                        for left, size in ((lo, a), (lo + a + w, b)):
                            if size:
                                group.append(Piece('nightstand', part.back, part.rect(left, left + size, 450)))
                        tuck = w < 1600 and ((a == 0 and part.corner_lo and lo - part.lo < 1) or (b == 0 and part.corner_hi and part.hi - lo - total < 1))
                        beside = [r for r, size, end in zip(sides(bed.rect, bed.back, side), (a, b), ((lo - part.lo < 1), (part.hi - lo - total < 1)))
                                  if not (tuck and size == 0 and end)]
                        cost = worse + (0.0 if a and b else 0.25 if w < 1400 else 0.9 if a or b else 1.8) + (0.1 if a and a < 500 else 0)
                        # nightstands stand inside the strip beside the bed: ask only for the floor in front of them
                        n = INWARD[part.back]
                        free = [front(bed.rect, bed.back, foot)]
                        for r in beside:
                            x0, y0, x1, y1 = r
                            if n[1] < 0: y1 -= 470
                            elif n[1] > 0: y0 += 470
                            elif n[0] < 0: x1 -= 470
                            else: x0 += 470
                            free.append((x0, y0, x1, y1))
                        out.append(Cand(tuple(group), tuple(free), cost, {'w': w, 'wall': part}))
    return by_taste(space, brief.votes, ['bed'], space.admit(out))


def desks(space: Space, widths: Sequence[int], depth: float, label: str, want: float) -> list[Cand]:
    out = []
    for wall in space.walls:
        for r in run(space, wall, depth):
            for w in widths:
                if w > r.length:
                    continue
                for lo in steps(r.lo, r.hi - w, 200):
                    p = Piece('desk', r.back, r.rect(lo, lo + w, depth), label)
                    gap = min(lo - r.lo if r.corner_lo else 900, r.hi - lo - w if r.corner_hi else 900)
                    cost = 0.28 * space.daylight(p.centre) + 0.0004 * (max(widths) - w) + (0.3 if 1 < gap < 500 else 0.0) - want
                    out.append(Cand((p,), standing(p), cost + (0.0 if gap < 1 else 0.12)))
    return best(space.admit(out), 90)


def _complete(space: Space, brief: Brief, designer: Callable[[Space, Brief], list[Design]], must: set[str]) -> list[Design]:
    """A small room may use the corner of the door square the leaf never touches before it goes without an essential piece."""
    plans = designer(space, brief)
    if plans and must <= {p.type for p in plans[0][1]}:
        return plans
    return sorted(plans + [(c + 0.8, p) for c, p in designer(space.only_swept(), brief)], key=lambda d: d[0])


def bedroom(space: Space, brief: Brief) -> list[Design]:
    return _complete(space, brief, _bedroom, {'bed'} if brief.dressing else {'bed', 'wardrobe'})


def _bedroom(space: Space, brief: Brief) -> list[Design]:
    master, area = brief.master or space.category == 'master-bed', space.area
    study = 'study' in uses(space.name)
    sizes = {1800: 0.0, 1500: 1.3} if master else {1500: 0.3 if area > 15 else 0.0, 1800: 0.0 if area > 15 else 0.5 if area > 13 else 1.0, 1200: 1.4 if area > 7.4 else 0.6}
    beds = spread(bed_groups(space, brief, sizes), 320)
    if not beds:                                                          # a small room: less space at the foot
        beds = spread(bed_groups(space, brief, {1500: 0.0, 1200: 0.4}, 480, 400), 320)
    if not beds:                                                          # 2.4 m deep or less: across the room all the same, as 33 of 35 designers do
        beds = spread(bed_groups(space, brief, {1500: 0.0, 1200: 0.4}, 60, 400), 320)
    target = 1600 if brief.dressing and area < 12 else 2800 if master and area > 13 else 2200 if master else 2000 if area > 9 else 1600
    robes = by_taste(space, brief.votes, ['wardrobe'], wardrobes(space, target, 1600 if brief.dressing else 800))
    robes = passable(space, spread(robes, 130)) + [none(0.3) if brief.dressing else without(9.0)]
    want = 2.0 if study else 1.1 if area > 9.5 else 0.5 if area > 8 else -0.2
    tables = desks(space, (1400, 1200, 1000) if not master else (1200, 1000), 550, '书桌' if not master else '梳妆台', want) + [none(0.0)]
    combos = search([beds or [without(20)], robes, tables])

    def judge(pieces: list[Piece]) -> tuple[float, list[Piece]]:
        bed = next((i for i, p in enumerate(pieces) if p.type == 'bed'), None)
        if bed is None:
            return 0.0, pieces
        group = [bed] + [i for i, p in enumerate(pieces) if p.type == 'nightstand']
        rest = [p for i, p in enumerate(pieces) if i not in group]
        lo_side, hi_side = ('W', 'E') if pieces[bed].back in 'NS' else ('S', 'N')
        block = _hull([pieces[i].rect for i in group])
        g = gaps(space, block, rest)
        lean = (g[hi_side] - g[lo_side]) / 2
        if pieces[bed].w > 1400 and len(group) == 3 and abs(lean) < 900:       # both sides alike
            pieces = shift(space, pieces, group, *((lean, 0) if pieces[bed].back in 'NS' else (0, lean)))
            block = _hull([pieces[i].rect for i in group])
            g = gaps(space, block, rest)
        off = abs(g[hi_side] - g[lo_side]) / 1000
        cost = 0.5 * min(off, 2.0) if pieces[bed].w > 1400 else 0.0
        foot = g[OPPOSITE[pieces[bed].back]]
        cost += 0.5 * max(0.0, 900 - foot) / 300
        return cost, pieces

    return finish(space, combos, judge)


def _hull(rects: Sequence[Sequence[float]]) -> tuple[float, float, float, float]:
    return min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)


def reading_corner(space: Space, pieces: list[Piece]) -> list[Piece]:
    """An easy chair by the window of a large room, where it stands in nobody's way."""
    out = []
    for wall in space.walls:
        for r in run(space, wall, 900):
            for lo in steps(r.lo + 80, r.hi - 880, 200):
                p = Piece('armchair', r.back, r.rect(lo, lo + 800, 836, 60), '休闲椅', '单人沙发_801x836')
                out.append(Cand((p,), standing(p), space.daylight(p.centre) + 0.4 * (not (r.corner_lo and lo - r.lo < 200 or r.corner_hi and r.hi - lo < 1000))))
    held = Cand(tuple(pieces), tuple(c for p in pieces if p.type not in ('nightstand', 'coffee table', 'dining set') for c in standing(p)))
    for _, (_, c) in search([[held], best(space.admit(out), 80)]):
        if min(_apart(c.pieces[0].rect, p.rect) for p in pieces) < 350:       # squeezed in is worse than none
            continue
        if c.cost > 1.6:
            break
        if space.walk.ways([*pieces, *c.pieces]) == 0:
            return [*pieces, *c.pieces]
    return pieces


def second_place(space: Space, pieces: list[Piece]) -> list[Piece]:
    """A large room has floor left for a second use: a book wall with a tea table, where nothing else stands."""
    hulls = np.asarray([p.rect for p in pieces], float).reshape(-1, 4)

    def lonely(rect: Sequence[float]) -> float:
        dx = np.maximum(0, np.maximum(hulls[:, 0] - rect[2], rect[0] - hulls[:, 2]))
        dy = np.maximum(0, np.maximum(hulls[:, 1] - rect[3], rect[1] - hulls[:, 3]))
        return float(np.hypot(dx, dy).min()) if len(hulls) else 9000.0

    books = [c for c in cabinets(space, 'bookcase', 350, 2400, '书柜', cap=3600, least=1600, weight=0.4) if lonely(c.pieces[0].rect) > 1300]
    x0, y0, x1, y1 = space.poly.bounds
    grid = 300 if space.area < 45 else 450
    sets = []
    for name, w, d, worse in (('休闲桌椅_2734x1850', 2734, 1850, 0.0), ('休闲桌椅_1923x805', 1923, 805, 0.5)):
        for back in 'NE':
            a, b = (w, d) if back == 'N' else (d, w)
            for cx in np.arange(x0 + a / 2 + 300, x1 - a / 2 - 299, grid):
                for cy in np.arange(y0 + b / 2 + 300, y1 - b / 2 - 299, grid):
                    p = Piece('lounge set', back, (cx - a / 2, cy - b / 2, cx + a / 2, cy + b / 2), '', name)
                    if w > 2000 and any(o.type == 'dining set' and _apart(p.rect, o.rect) < 4000 for o in pieces):
                        continue                                  # a second table for six beside the dining table
                    if lonely(p.rect) > 1000:
                        around = (p.rect[0] - 580, p.rect[1] - 580, p.rect[2] + 580, p.rect[3] + 580)
                        sets.append(Cand((p,), (around,), worse + 0.2 * space.daylight(p.centre)))
    sets = crossed(space, space.admit(sets), 1.2)
    books = best(crossed(space, books, 1.0), 40) + [none(1.0)]

    def together(i: int, j: int):
        return np.array([[0.4 * abs(1000 - _apart(a.pieces[0].rect, b.pieces[0].rect)) / 1000 if a.pieces and b.pieces else 0.0 for b in books] for a in tables])

    tables = best(sets, 60) + [none(1.8)]
    for cost, parts in search([tables, books], together)[:12]:
        extra = [p for c in parts for p in c.pieces]
        if cost > 2.4 or not extra:
            return pieces
        if space.walk.ways([*pieces, *extra]) == 0:
            return [*pieces, *extra]
    return pieces


# ---- living and dining -------------------------------------------------------------------------------------------------
def sofa_groups(space: Space, brief: Brief) -> list[Cand]:
    """Sofa, tea table and media wall on one axis."""
    out = []
    blank = [b for w in space.walls for b in w.blank()]
    for tv in blank:
        if tv.length < 1500:
            continue
        n = INWARD[tv.back]
        for sofa in [w for w in space.walls if w.back == OPPOSITE[tv.back]] + [None]:
            if sofa:
                dist = abs(sofa.c - tv.c)
                lo, hi = max(tv.lo, sofa.lo), min(tv.hi, sofa.hi)
                options = [(dist, sofa.c, 0.0)] if 2700 <= dist <= 5400 else []
            else:                                                             # sofa as a divider, a walkway behind it
                lo, hi = tv.lo, tv.hi
                options = [(d, tv.c + (n[0] + n[1]) * d, 1.7) for d in (3300, 3800)]
            if hi - lo < 1800:
                continue
            for dist, line, worse in options:
                for t in steps(lo + 900, hi - 900, 150):
                    out += _group(space, brief, tv, OPPOSITE[tv.back], line, dist, t, lo, hi, worse, free=sofa is None)
    out = by_taste(space, brief.votes, ['sofa', 'sofa (L / with table)'], space.admit(out))
    out = by_taste(space, brief.votes, ['tv cabinet'], out, piece=-1)
    if out:
        area = space.walk.crossed(np.asarray([c.note['core'] for c in out], float))
        for c, a in zip(out, area):
            c.cost += 0.55 * float(a)
    return crossed(space, out, 0.6)


def _group(space, brief, tv, back, line, dist, t, lo, hi, worse, free) -> list[Cand]:
    room = min(t - lo, hi - t) * 2
    out = []
    for w in (3400, 3000, 2700, 2400, 2100, 1800):
        if w > room + 1:
            continue
        corner = dist >= 3500 and w >= 2700
        tv_w = max((s for s in (3600, 3200, 2800, 2400, 2000, 1800, 1500) if s <= 2 * min(t - tv.lo, tv.hi - t) + 1 and s <= w * 1.2), default=0)
        if not tv_w:
            continue
        cost = worse + 0.9 * max(0, min(3000, (hi - lo) * 0.72) - w) / 1000
        cost += 6.0 * max(0, (2400 if space.area > 25 else 2100 if space.area > 16 else 0) - w) / 1000       # nine designers in ten take 2.3 m or more
        cost += 1.2 * max(0.0, 3.1 - dist / 1000) + 0.5 * max(0.0, dist / 1000 - 4.4) + 0.5 * max(0, 0.7 * w - tv_w) / 1000
        media = Piece('tv cabinet', tv.back, tv.rect(t - tv_w / 2, t + tv_w / 2, 350), '电视柜')
        variants = [('', 950)] + ([('L', 2050), ('R', 2050)] if corner else [])
        for hand, deep in variants:
            rect = strip(back, line, t - w / 2, t + w / 2, deep)
            if hand:
                pieces = (Piece('sofa (L / with table)', back, rect, '', f'转角沙发组_{w}x{deep}_{hand}'), media)
                extra = -0.45
                # the long seat goes to the window end: the other end stays open for people coming in
                left = {'N': -1, 'E': 1, 'S': 1, 'W': -1}[back] * (1 if hand == 'L' else -1)
                far = [space.daylight((t + k * w / 2, line) if back in 'NS' else (line, t + k * w / 2)) for k in (left, -left)]
                extra += 0.3 if far[0] > far[1] + 0.3 else 0.0
            else:
                sofa = Piece('sofa', back, rect, '', f'现代沙发_{w}x{deep}')
                tw = 1200 if w >= 2400 else 1000
                pieces = (sofa, Piece('coffee table', back, strip(back, line, t - tw / 2, t + tw / 2, 600, deep + 380), '', f'岩板茶几_{tw}x600'), media)
                extra = 0.0
            zone = _hull([rect, media.rect])
            c = ((zone[0] + zone[2]) / 2, (zone[1] + zone[3]) / 2)
            # people walking between the seats and the screen: the same strip for every size of sofa
            core = (c[0] - 1000, zone[1], c[0] + 1000, zone[3]) if back in 'NS' else (zone[0], c[1] - 1000, zone[2], c[1] + 1000)
            clear = [zone] if not free else [zone, front(rect, OPPOSITE[back], 900)]
            # the zone between sofa and media wall is one space: only this group stands in it
            out.append(Cand(pieces, tuple(clear), cost + extra, {'core': core}))
    return out


def dining_sets(space: Space, brief: Brief, big: bool, cook: Optional[Cand] = None) -> list[Cand]:
    # the kitchen, or the flue that says where an open one is
    kitchen = space.zone.get('kitchenAnchor') or next((f.centroid.coords[0] for f in space.flues), None)
    shapes = [(1800, 1550, 6, 0.0 if big else 0.5), (1400, 1500, 4, 0.6 if big else 0.0), (1200, 1450, 4, 0.9)]
    out = []
    x0, y0, x1, y1 = space.poly.bounds
    grid = 150 if space.area < 45 else 250 if space.area < 80 else 350
    for w, d, seats, worse in shapes:
        for back in 'NE':
            a, b = (w, d) if back == 'N' else (d, w)
            for cx in np.arange(x0 + a / 2, x1 - a / 2 + 1, grid):
                for cy in np.arange(y0 + b / 2, y1 - b / 2 + 1, grid):
                    p = Piece('dining set', back, (cx - a / 2, cy - b / 2, cx + a / 2, cy + b / 2), '', f'餐桌椅_{w}x{d}_{seats}人')
                    out.append(Cand((p,), (front(p.rect, back, 500), front(p.rect, OPPOSITE[back], 500)), worse))
        # built-in bench against a wall: the same seats in less floor
    for w, seats, worse in ((1800, 6, 0.35), (1500, 4, 0.55), (1300, 4, 0.9)):
        for wall in space.walls:
            for part in wall.blank():
                for r in run(space, part, 1500):
                    for lo in steps(r.lo, r.hi - w, 150):
                        p = Piece('dining set', r.back, r.rect(lo, lo + w, 1500), '', f'卡座餐桌_{w}x1500_{seats}人')
                        out.append(Cand((p,), (front(p.rect, r.back, 500),), worse, {'bench': True}))
    out = space.admit(out)
    if cook:                                                                  # beside the open kitchen, not in its place
        kitchen = None
        out = [c for c, hit in zip(out, overlap([cook], out)[0]) if not hit]
    for c in out:
        p = c.pieces[0]
        if cook:
            c.cost += 0.5 * max(0.0, _apart(cook.note['hull'], p.rect) / 1000 - 1.5)
        if kitchen:
            c.cost += 0.55 * max(0.0, math.dist(p.centre, kitchen) / 1000 - 2.0)
    return crossed(space, by_taste(space, brief.votes, ['dining set'], out), 1.6)


def sideboards(space: Space, brief: Brief) -> list[Cand]:
    rows = cabinets(space, 'cabinet', 400, 1600, '餐边柜', cap=2800, least=1000, weight=0.9, step=200)
    if not brief.fridge:
        return best(rows, 120)
    out = []
    for wall in space.walls:
        for part in wall.blank():
            for r in run(space, part, 650):
                for fw, (name, fd) in FRIDGES.items():
                    bay = fw + 130
                    for total in {min(r.length, 3000), 2400, 2000, 1600, bay}:
                        rest = total - bay
                        if total > r.length + 1 or (0 < rest < 500):
                            continue
                        for lo in {r.lo, r.hi - total, (r.lo + r.hi - total) / 2}:
                            for low in ((True, False) if rest else (True,)):
                                at = lo if low else lo + rest
                                fridge = Piece('fridge', r.back, r.rect(at + 65, at + 65 + fw, fd), '', name)
                                pieces = [fridge]
                                if rest:
                                    a = lo + bay if low else lo
                                    pieces.append(Piece('cabinet', r.back, r.rect(a, a + rest, 600), '餐边柜', '', True))
                                clear = [front(fridge.rect, fridge.back, 700), *(front(p.rect, p.back, 550) for p in pieces[1:])]
                                cost = 0.9 * max(0, 2100 - total) / 1000 + (0.5 if fw < 900 else 0.0) - 2.5
                                gap_lo, gap_hi = lo - r.lo, r.hi - lo - total
                                cost += 0.6 * ((1 < gap_lo < 600 and r.corner_lo) + (1 < gap_hi < 600 and r.corner_hi))
                                out.append(Cand(tuple(pieces), tuple(clear), cost))
    return best(space.admit(out), 100) + best(rows, 30)


def entry_storage(space: Space, target: float = 1600) -> list[Cand]:
    gate = next((g for g in space.gates if g['entry']), None)
    if gate is None:
        return []
    out = []
    for depth, worse in ((350, 0.0), (300, 0.25)):
        for c in cabinets(space, 'shoe cabinet', depth, target, '玄关柜', cap=2400, least=800, weight=1.3):
            p = c.pieces[0]
            x0, y0, x1, y1 = p.rect
            px, py = min(max(gate['at'][0], x0), x1), min(max(gate['at'][1], y0), y1)
            far = math.dist(gate['at'], (px, py)) / 1000
            seen = space.poly.buffer(5).covers(shapely.LineString([gate['at'], p.centre]))
            c.cost += worse + 0.9 * max(0.0, far - 0.9) + (0.0 if seen else 1.6)
            if far < 5:
                out.append(c)
    return out


def living(space: Space, brief: Brief) -> list[Design]:
    cook = open_kitchens(space, brief) if brief.kitchen else []
    if cook:                                                                  # the fridge stands with the worktop
        brief = replace(brief, fridge=False)
    dining = space.category in ('living-dining', 'dining')                      # LayoutEngine.analyzePlan knows whether the home has a dining room
    lounge = space.category != 'dining'
    big = brief.people >= 5 or space.area > 32
    slots: list[list[Cand]] = [spread(sofa_groups(space, brief), 170) + [without(12)] if lounge else [none(0)]]
    sets = dining_sets(space, brief, big, cook[0] if cook else None) if dining else []
    slots.append(spread(sets, 200) + [without(9)] if dining else [none(0)])
    slots.append(passable(space, best(sideboards(space, brief), 90)) + [none(1.8 + (2.5 if brief.fridge else 0))] if dining else [none(0)])
    slots.append(passable(space, best(entry_storage(space), 70)) + [without(4.5)] if brief.entry else [none(0)])
    tables, boards = slots[1], slots[2]
    near = {(1, 2): np.array([[_serve(t, b) for b in boards] for t in tables])}
    if cook:                                                                  # the kitchen first, the table within reach of it
        slots.insert(0, cook + [without(14)])
        near = {(2, 3): near[1, 2], (0, 2): np.array([[0.7 * max(0.0, _apart(k.note['hull'], t.pieces[0].rect) / 1000 - 1.2) if k.pieces and t.pieces else 0.0
                                                      for t in tables] for k in slots[0]])}

    combos = search(slots, lambda i, j: near.get((i, j)), keep=320)

    def judge(pieces: list[Piece]) -> tuple[float, list[Piece]]:
        cost = 0.0
        k = next((i for i, p in enumerate(pieces) if p.type == 'dining set'), None)
        if k is not None:
            others = [p for i, p in enumerate(pieces) if i != k]
            bench = '卡座' in pieces[k].piece
            for axis in ((0,) if pieces[k].back in 'NS' else (1,)) if bench else (0, 1):
                g = gaps(space, pieces[k].rect, others)
                a, b = (g['W'], g['E']) if axis == 0 else (g['S'], g['N'])
                if a + b < 4200 and abs(a - b) > 20:                         # centre the table in its bay
                    pieces = shift(space, pieces, [k], *(((b - a) / 2, 0) if axis == 0 else (0, (b - a) / 2)))
            g = gaps(space, pieces[k].rect, others)
            for a, b in (('W', 'E'), ('S', 'N')):
                if bench and (a in 'WE') != (pieces[k].back in 'NS'):
                    continue
                if g[a] + g[b] < 4200:
                    cost += 0.35 * abs(g[a] - g[b]) / 1000
            ends = ('W', 'E') if pieces[k].back in 'NS' else ('S', 'N')
            cost += sum(0.5 for s in ends if 60 < g[s] < 600) + sum(0.3 for s in 'NESW' if 500 <= g[s] < 800)
        return cost, pieces

    return finish(space, combos, judge, count=30)


def _serve(table: Cand, board: Cand) -> float:
    """A sideboard belongs beside the table, on its axis."""
    if not table.pieces or not board.pieces:
        return 0.0
    t, b = table.pieces[0], board.pieces[-1]
    n = INWARD[b.back]
    dx, dy = t.centre[0] - b.centre[0], t.centre[1] - b.centre[1]
    ahead, aside = dx * n[0] + dy * n[1], abs(dx * n[1]) + abs(dy * n[0])
    if ahead <= 0:
        return 2.0
    half = (t.w if (t.back in 'NS') == (b.back in 'NS') else t.d)
    deep = (t.d if (t.back in 'NS') == (b.back in 'NS') else t.w)
    gap = ahead - b.d / 2 - deep / 2
    return min(2.2, 0.55 * max(0.0, aside - 150) / 1000 + 0.6 * max(0.0, gap - 1100) / 1000 + (0.35 if gap < 900 else 0.0) + (0.4 if aside > half else 0.0))


def easy_chair(space: Space, pieces: list[Piece]) -> list[Piece]:
    """One easy chair closing the open side of a straight sofa, turned to the tea table."""
    sofa = next((p for p in pieces if p.type == 'sofa'), None)
    table = next((p for p in pieces if p.type == 'coffee table'), None)
    if sofa is None or table is None:
        return pieces
    x0, y0, x1, y1 = table.rect
    best_one = None
    held = Cand(tuple(pieces), tuple(c for p in pieces if p.type in ('tv cabinet', 'cabinet', 'shoe cabinet', 'fridge') for c in standing(p)))
    for back in (('W', 'E') if sofa.back in 'NS' else ('N', 'S')):
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        off = 450 + 400
        at = {'W': (x0 - off, cy), 'E': (x1 + off, cy), 'N': (cx, y1 + off), 'S': (cx, y0 - off)}[back]
        half = 400
        chair = Piece('armchair', back, (at[0] - half, at[1] - half, at[0] + half, at[1] + half), '', '单人沙发_801x836')
        chair = Piece('armchair', back, strip(back, {'N': at[1] + 418, 'S': at[1] - 418, 'E': at[0] + 418, 'W': at[0] - 418}[back],
                                              (at[0] if back in 'NS' else at[1]) - 400, (at[0] if back in 'NS' else at[1]) + 400, 836), '', '单人沙发_801x836')
        ok = space.admit([Cand((chair,))])
        if not ok or not search([[held], ok]):
            continue
        cost = 2.0 * float(space.walk.crossed(np.asarray([chair.rect], float))[0]) + 3 * space.walk.ways([*pieces, chair])
        if cost < 0.35 and (best_one is None or cost < best_one[0]):
            best_one = (cost, chair)
    return [*pieces, best_one[1]] if best_one else pieces


# ---- kitchen -----------------------------------------------------------------------------------------------------------
def kitchen(space: Space, brief: Brief) -> list[Design]:
    parts = [r for w in space.walls for r in run(space, w, COUNTER_D, notch=True) if r.length >= 600]
    target = 2400 if space.area < 4.5 else 3300 if space.area < 7 else 4200
    ways = []
    for picked in _worktop_shapes(parts):
        for tops, fridge, cost in _with_fridge(space, picked, parts, brief):
            ways.append((cost + _worktop_cost(tops, target), tops, fridge))
    out = []
    for cost, pieces in _equipped(space, ways)[:40]:
        solid = [Cand((p,), standing(p)[:1]) for p in pieces if p.type != 'counter'] + [Cand((p,), ()) for p in pieces if p.type == 'counter']
        if len(space.admit(solid)) < len(solid):
            continue
        cost += 3.0 * space.walk.ways(pieces) + 0.6 * _narrow(pieces)
        out.append((cost, pieces))
    out.sort(key=lambda d: d[0])
    return out


def open_kitchens(space: Space, brief: Brief) -> list[Cand]:
    """A home drawn without a kitchen has an open one: a compact worktop where the flue comes down, else in the recess
    with a window, close to the other wet rooms and out of the best view."""
    parts = []
    for r in (r for w in space.walls for r in run(space, w, COUNTER_D, notch=True) if r.length >= 600):
        spans = {(r.lo, r.hi)} if r.length <= 3700 else {(r.lo, r.lo + 3600), (r.lo, r.lo + 2700), (r.hi - 3600, r.hi), (r.hi - 2700, r.hi)}
        parts += [Wall(r.back, r.c, lo, hi, [(max(a, lo), min(b, hi)) for a, b in r.wins if min(b, hi) - max(a, lo) > 60],
                       r.corner_lo and lo == r.lo, r.corner_hi and hi == r.hi) for lo, hi in sorted(spans)]
    baths = [p for p in (z.get('center') or z.get('anchor') for z in brief.rooms if z.get('category') == 'bathroom') if p]
    entry = next((g['mid'] for g in space.gates if g['entry']), None)
    view = max(space.panes, key=lambda p: math.dist(p[:2], p[2:]), default=None)

    def compact(tops: Sequence[Wall]) -> bool:
        x0, y0, x1, y1 = _hull([t.rect(t.lo, t.hi, COUNTER_D) for t in tops])
        return max(x1 - x0, y1 - y0) <= 4300 and min(x1 - x0, y1 - y0) <= 3700

    def place(tops: Sequence[Wall]) -> float:
        rects = [t.rect(t.lo, t.hi, COUNTER_D) for t in tops]
        hull = _hull(rects)
        c = ((hull[0] + hull[2]) / 2, (hull[1] + hull[3]) / 2)
        n = INWARD[max(tops, key=lambda t: t.length).back]
        if len(tops) == 1:
            c = (c[0] + 900 * n[0], c[1] + 900 * n[1])
        if space.flues:
            duct = min(_apart(r, f.bounds) for r in rects for f in space.flues) / 1000
            cost = 1.1 * max(0.0, duct - 0.3) + APART * (duct > 1.5)          # the kitchen is where the flue is
        else:
            away = min((_apart(hull, (min(p[0], p[2]), min(p[1], p[3]), max(p[0], p[2]), max(p[1], p[3]))) for p in space.panes), default=9000)
            cost = min(3.5, 1.6 * max(0.0, away / 1000 - 0.4))                # a kitchen needs a window of its own (GB 50096)
            free = gaps(space, (c[0] - 5, c[1] - 5, c[0] + 5, c[1] + 5), [])
            cost += 0.5 * min(3.0, max(0.0, min(free['W'] + free['E'], free['S'] + free['N']) / 1000 - 2.4))
            if view and math.dist(view[:2], view[2:]) > 2400:                 # the living room keeps the best window
                cost += 4.0 * max(0.0, 1 - math.dist(c, ((view[0] + view[2]) / 2, (view[1] + view[3]) / 2)) / 3500)
        for i, a in enumerate(tops):                                          # two runs too far apart to work between
            cost += sum(0.9 * max(0.0, abs(a.c - b.c) - 2 * COUNTER_D - 1700) / 1000 for b in tops[i + 1:] if a.back == OPPOSITE[b.back])
        cost += 0.12 * min((math.dist(c, b) for b in baths), default=0) / 1000
        return cost + (0.06 * math.dist(c, entry) / 1000 if entry else 0.0)

    ways = []
    for picked in _worktop_shapes(parts, compact):
        here = place(picked)
        for tops, fridge, cost in _with_fridge(space, picked, [t for t in parts if compact([*picked, t])], brief):
            ways.append((here + cost + _worktop_cost(tops, 3600), tops, fridge))
    out, alike = [], {}
    for cost, pieces in _equipped(space, ways, 60):
        hull = _hull([p.rect for p in pieces])
        if space.flues:                                                       # the duct of the hood stays short
            stove = next(p for p in pieces if p.type == 'stove')
            cost += 0.6 * max(0.0, min(_apart(stove.rect, f.bounds) for f in space.flues) / 1000 - 0.9)
        key = (round((hull[0] + hull[2]) / 3000), round((hull[1] + hull[3]) / 3000))
        clear = [front(p.rect, p.back, 900) for p in pieces if p.type in ('counter', 'fridge', 'cabinet')]
        clear += [s for p in pieces if p.type == 'fridge' for s in sides(p.rect, p.back, 63)]
        cand = Cand(tuple(pieces), tuple(clear), cost + 0.6 * _narrow(pieces), {'hull': hull})
        if alike.get(key, 0) < 8 and space.admit([cand]):
            alike[key] = alike.get(key, 0) + 1
            out.append(cand)
    return passable(space, best(out, 40))


def _worktop_cost(tops: Sequence[Wall], target: float) -> float:
    total = sum(t.length for t in tops)
    return 1.3 * max(0, target - total) / 1000 - 0.1 * min(1500, max(0, total - target)) / 1000 + 0.12 * len(tops)


def _equipped(space: Space, ways: list[tuple[float, list[Wall], Optional[Piece]]], count: int = 0) -> list[Design]:
    """The best worktops with sink and stove in them; `count`: look at so many instead of only at the best few."""
    designs: list[Design] = []
    ways.sort(key=lambda w: w[0])
    for base, tops, fridge in ways:
        if designs and (len(designs) >= count if count else base > min(d[0] for d in designs) + 2.0):     # sink and stove only add to the cost
            break
        fit = _sink_and_stove(space, tops, fridge)
        if fit is None:
            continue
        extra, sink, stove = fit
        pieces = []
        for t in tops:
            rect = t.rect(t.lo, t.hi, COUNTER_D)
            alone = not any(o is not t and _apart(rect, o.rect(o.lo, o.hi, COUNTER_D)) < 20 for o in tops)
            if alone and t.length < 1100 and not any(_hit(rect, q.rect) for q in (sink, stove)):
                if fridge is None or _apart(rect, fridge.rect) > 150 or t.wins:
                    extra += 0.8                                       # a worktop of its own that nobody uses
                else:                                                  # beside the fridge: ovens and stores, full height
                    pieces.append(Piece('cabinet', t.back, rect, '电器高柜', '', True))
                    continue
            pieces.append(Piece('counter', t.back, rect, '橱柜'))
        designs.append((base + extra, pieces + [sink, stove] + ([fridge] if fridge else [])))
    return sorted(designs, key=lambda d: d[0])


def _worktop_shapes(parts: list[Wall], fits: Callable[[list[Wall]], bool] = lambda rows: True) -> list[list[Wall]]:
    """One run, an L, a galley or a U; where two runs meet, one of them stops at the other."""
    out: list[list[Wall]] = []

    def join(rows: list[Wall], extra: Wall) -> list[list[Wall]]:
        """`extra` added to the runs, cut (or cutting) where they share a corner."""
        options = [[*rows, extra]]
        for i, r in enumerate(rows):
            if r.back == extra.back:
                return []
            if r.back == OPPOSITE[extra.back]:
                if abs(r.c - extra.c) < 2 * COUNTER_D + 880:
                    return []
                continue
            a, b = r.rect(r.lo, r.hi, COUNTER_D), extra.rect(extra.lo, extra.hi, COUNTER_D)
            if a[0] < b[2] - 5 and b[0] < a[2] - 5 and a[1] < b[3] - 5 and b[1] < a[3] - 5:
                options = [o for opt in options for o in (_trim(opt, i, len(rows)), _trim(opt, len(rows), i)) if o]
        return options

    for i, a in enumerate(parts):
        out.append([a])
        for j in range(i + 1, len(parts)):
            pairs = join([a], parts[j]) if fits([a, parts[j]]) else []
            out += pairs
            for p in pairs:
                for k in range(j + 1, len(parts)):
                    if fits([*p, parts[k]]):
                        out += join(p, parts[k])
    return out


def _trim(rows: list[Wall], cut: int, by: int) -> Optional[list[Wall]]:
    """rows[cut] stops where rows[by] stands."""
    r, o = rows[cut], rows[by]
    x0, y0, x1, y1 = o.rect(o.lo, o.hi, COUNTER_D)
    lo, hi = (x0, x1) if r.back in 'NS' else (y0, y1)
    spans = [(r.lo, min(r.hi, lo)), (max(r.lo, hi), r.hi)]
    lo, hi = max(spans, key=lambda s: s[1] - s[0])
    if hi - lo < 500:
        return None
    new = Wall(r.back, r.c, lo, hi, [(max(a, lo), min(b, hi)) for a, b in r.wins if min(b, hi) - max(a, lo) > 60],
               r.corner_lo and lo == r.lo, r.corner_hi and hi == r.hi)
    return [new if k == cut else w for k, w in enumerate(rows)]


def _with_fridge(space, picked, parts, brief):
    """The same worktops without a fridge, with one closing a run, or with one on a wall of its own."""
    yield picked, None, 2.6
    door = space.door
    for fw, (name, fd) in FRIDGES.items():
        bay, small = fw + 130, 0.45 if fw < 900 else 0.0
        for i, t in enumerate(picked):
            for low in (True, False):
                a, b = (t.lo, t.lo + bay) if low else (t.hi - bay, t.hi)
                rest = t.length - bay
                if rest < 0 or (0 < rest < 550) or any(min(b, y) - max(a, x) > 60 for x, y in t.wins):
                    continue
                if rest == 0 and len(picked) == 1:
                    continue
                piece = Piece('fridge', t.back, t.rect(a + 65, a + 65 + fw, fd), '', name)
                if any(_hit(piece.rect, o.rect(o.lo, o.hi, COUNTER_D)) or _hit(front(piece.rect, piece.back, 700), o.rect(o.lo, o.hi, COUNTER_D))
                       for k, o in enumerate(picked) if k != i):
                    continue
                left = Wall(t.back, t.c, b if low else t.lo, t.hi if low else a, t.wins, t.corner_lo and not low, t.corner_hi and low)
                tops = [left if k == i else o for k, o in enumerate(picked) if k != i or rest > 0]
                far = 0.18 * math.dist(piece.centre, door['mid']) / 1000 if door else 0.0
                touching = sum(_apart(piece.rect, o.rect(o.lo, o.hi, COUNTER_D)) < 150 for o in tops)
                far += 1.2 * (touching > 1)                      # it would cut the worktop in two
                yield tops, piece, small + far
        for t in parts:                                         # a wall of its own
            if t.length < bay:
                continue
            for lo in {t.lo, t.hi - bay}:
                piece = Piece('fridge', t.back, t.rect(lo + 65, lo + 65 + fw, fd), '', name)
                if any(_hit(piece.rect, o.rect(o.lo, o.hi, COUNTER_D)) or _hit(front(piece.rect, piece.back, 700), o.rect(o.lo, o.hi, COUNTER_D)) for o in picked):
                    continue
                if any(min(lo + bay, y) - max(lo, x) > 60 for x, y in t.wins):
                    continue
                yield picked, piece, small + 0.25


def _hit(a, b, slack: float = 8) -> bool:
    return a[0] < b[2] - slack and b[0] < a[2] - slack and a[1] < b[3] - slack and b[1] < a[3] - slack


def _sink_and_stove(space, tops, fridge):
    """Sink by the window, stove by the flue, room to cut between them: (cost, sink, stove)."""
    solids = [t.rect(t.lo, t.hi, COUNTER_D) for t in tops] + ([fridge.rect] if fridge else [])
    cut = [s.bounds for k, s in space.solids if k in ('flue', 'pipe')]

    def places(w, d, name, kind, ends):
        for t in tops:
            for lo in steps(t.lo + ends, t.hi - ends - w, 100):
                p = Piece(kind, t.back, t.rect(lo, lo + w, d, (COUNTER_D - d) / 2), '', name)
                if any(_hit(p.rect, c) for c in cut):
                    continue
                ahead = front(p.rect, t.back, 780 + (COUNTER_D - d) / 2)
                a, b = lo, lo + w                                         # the width left to stand in
                for s in solids:
                    if s != t.rect(t.lo, t.hi, COUNTER_D) and _hit(ahead, s):
                        u, v = (s[0], s[2]) if t.back in 'NS' else (s[1], s[3])
                        a, b = max(((a, min(b, u)), (max(a, v), b)), key=lambda q: q[1] - q[0])
                if b - a >= 500:
                    yield t, lo, p, 0.0 if b - a > w - 60 else 0.6

    stoves = []
    for t, lo, p, tight in places(*STOVE, 'stove', 60):
        w = STOVE[0]
        if any(min(lo + w, b) - max(lo, a) > -150 for a, b in t.wins):
            continue                                                       # no flame under a window
        wall_lo, wall_hi = (lo - t.lo if t.corner_lo else 999), (t.hi - lo - w if t.corner_hi else 999)
        if min(wall_lo, wall_hi) < 225:
            continue                                                       # pan handles against the wall
        cost = tight + 0.4 * min((math.dist(p.centre, f.centroid.coords[0]) for f in space.flues), default=0) / 1000
        for g in space.gates:
            cost += 0.8 * max(0.0, 1 - math.dist(p.centre, g['mid']) / 1300)
        if fridge:
            cost += 1.2 * max(0.0, 1 - _apart(p.rect, fridge.rect) / 350)
        stoves.append((cost, t, lo, p))
    sinks = []
    for w, (name, d) in SINKS.items():
        for t, lo, p, tight in places(w, d, name, 'sink', 60):
            cost = tight + (0.0 if w == 750 else 0.45)
            mid = lo + w / 2
            seen = [abs(mid - (a + b) / 2) for a, b in t.wins if a - 200 < mid < b + 200]
            cost += 0.25 * min(seen) / 1000 if seen else 0.55 if any(o.wins for o in tops) else 0.25
            sinks.append((cost, t, lo, p))
    top = None
    stoves = sorted(stoves, key=lambda s: s[0])[:16]
    sinks = sorted(sinks, key=lambda s: s[0])[:28]
    for c1, t1, a, stove in stoves:
        for c2, t2, b, sink in sinks:
            if top is not None and c1 + c2 >= top[0]:                       # everything below only adds to the cost
                break
            apart = _apart(stove.rect, sink.rect)
            if apart < 200:
                continue
            cost = c1 + c2 + (0.0 if apart >= 700 else 1.1 * (700 - apart) / 500) + 0.12 * max(0, apart - 1500) / 1000
            if t1 is not t2:
                cost += 0.0 if t1.back != OPPOSITE[t2.back] else 0.35       # carrying wet food across the aisle
            if fridge:
                cost += 0.12 * math.dist(fridge.centre, sink.centre) / 1000
                if math.dist(fridge.centre, stove.centre) < math.dist(fridge.centre, sink.centre):
                    cost += 0.35                                            # store, wash, cut, cook
            if top is None or cost < top[0]:
                top = (cost, sink, stove)
    return top


def _apart(a, b) -> float:
    return math.hypot(max(0, a[0] - b[2], b[0] - a[2]), max(0, a[1] - b[3], b[1] - a[3]))


def _narrow(pieces: list[Piece]) -> int:
    """Pairs of big pieces facing each other across less than 900."""
    rows = [p for p in pieces if p.type in ('counter', 'fridge', 'cabinet', 'wardrobe', 'bed', 'desk')]
    count = 0
    for i, a in enumerate(rows):
        for b in rows[i + 1:]:
            if a.back == OPPOSITE[b.back]:
                gx, gy = max(a.rect[0] - b.rect[2], b.rect[0] - a.rect[2]), max(a.rect[1] - b.rect[3], b.rect[1] - a.rect[3])
                gap, along = (gy, gx) if a.back in 'NS' else (gx, gy)
                count += 20 < gap < 900 and along < -300
    return count


# ---- bathroom ----------------------------------------------------------------------------------------------------------
def shower_name(space: Space, rect: Sequence[float], back: str) -> tuple[str, list[str]]:
    """Open shower floor: the sides without a wall get the water bar. Sides as seen with the back up: L, F, R."""
    x0, y0, x1, y1 = rect
    ring = {'N': (x0 + 60, y1 + 50, x1 - 60, y1 + 60), 'S': (x0 + 60, y0 - 60, x1 - 60, y0 - 50),
            'W': (x0 - 60, y0 + 60, x0 - 50, y1 - 60), 'E': (x1 + 50, y0 + 60, x1 + 60, y1 - 60)}
    turn = {'N': 'WSE', 'E': 'NWS', 'S': 'ENW', 'W': 'SEN'}[back]              # world side of L, F, R for each back
    shut = {side: box(*r).intersection(space.poly).area < 0.35 * box(*r).area for side, r in ring.items()}
    return ''.join(k for k, side in zip('LFR', turn) if not shut[side]), [side for side in turn if not shut[side]]


def showers(space: Space, small: bool) -> list[Cand]:
    out = []
    door = space.door
    far = max((math.dist(door['mid'], p) for p in space.poly.exterior.coords), default=1) if door else 1
    for wall in space.walls:
        for r in run(space, wall, 750):
            widths = {w for w in (750, 800, 900, 1000, 1200, 1400) if w <= r.length} | ({r.length} if 750 <= r.length <= 2000 else set())
            for w in widths:
                for lo in {r.lo, r.hi - w}:
                    if any(min(lo + w * 0.75, b) - max(lo + w * 0.25, a) > 0 for a, b in r.wins):
                        continue                                          # the shower set needs wall behind it
                    deep = space.depth(r, lo, lo + w, 2200)
                    for d in {750, 800, 900, 1000, 1200, 1500} | ({deep} if deep <= 2000 else set()):
                        if d > deep + 1 or w * d < 0.6e6 or w * d > 2.6e6 or max(w, d) / min(w, d) > 2.4:
                            continue
                        rect = r.rect(lo, lo + w, d)
                        code, open_sides = shower_name(space, rect, r.back)
                        if not code:
                            continue
                        p = Piece('shower', r.back, rect, '开放淋浴区', f'开放淋浴_{round(w)}x{round(d)}_{code}')
                        area = w * d / 1e6
                        cost = 0.55 * (len(code) - 1) + 1.6 * max(0, 0.9 - area) + 0.5 * max(0, area - (1.1 if small else 1.7)) + (0.5 if min(w, d) < 800 else 0)
                        cost += 1.8 * (1 - math.dist(door['mid'], p.centre) / far) if door else 0
                        rest = r.length - w
                        cost += 0.5 if 1 < rest < 250 else 0
                        for side in open_sides[:]:                        # one side to step in by
                            x0, y0, x1, y1 = rect
                            step_in = {'N': (x0 + 30, y1, x1 - 30, y1 + 550), 'S': (x0 + 30, y0 - 550, x1 - 30, y0),
                                       'E': (x1, y0 + 30, x1 + 550, y1 - 30), 'W': (x0 - 550, y0 + 30, x0, y1 - 30)}[side]
                            out.append(Cand((p,), (step_in,), cost, {'code': code}))
    return space.admit(out)


def pans(space: Space, brief: Brief) -> list[Cand]:
    w, d, name, label = (500, 750, '蹲便器_500x750', '蹲便器') if brief.squat else (400, 700, '马桶_405x700', '坐便器')
    beside = 180
    out = []
    for wall in space.walls:
        for r in run(space, wall, d):
            for lo in steps(r.lo + (beside if r.corner_lo else 0), r.hi - w - (beside if r.corner_hi else 0), 50):
                p = Piece('toilet', r.back, r.rect(lo, lo + w, d), label, name)
                cost = 0.35 * min((math.dist(p.centre, s.centroid.coords[0]) for s in space.pipes), default=0) / 1000
                loose = min(lo - r.lo if r.corner_lo else 9999, r.hi - lo - w if r.corner_hi else 9999)
                cost += 0.35 if 230 < loose < 600 else 0
                cost += 0.3 if any(min(lo + w, b) - max(lo, a) > 100 for a, b in r.wins) else 0      # no pipe comes down through a window
                out.append(Cand((p,), standing(p), cost))
    return by_taste(space, brief.votes, ['toilet'], space.admit(out))


def vanities(space: Space, brief: Brief, target: float) -> list[Cand]:
    out = []
    for wall in space.walls:
        for depth in (500, 450, 400):
            for r in run(space, wall, depth):
                for w in [x for x in range(500, 1650, 50) if x <= r.length] + ([r.length] if 500 <= r.length <= 1650 else []):
                    for lo in steps(r.lo, r.hi - w, 150):
                        p = Piece('basin', r.back, r.rect(lo, lo + w, depth), '', f'一体盆浴室柜_{round(w)}x{depth}')
                        cost = 1.6 * max(0, target - w) / 1000 + 0.3 * max(0, w - target) / 1000 + (500 - depth) / 250
                        ends = [(lo - r.lo, r.corner_lo), (r.hi - lo - w, r.corner_hi)]
                        cost += 0.35 * sum(1 < gap < 350 and closed for gap, closed in ends)
                        cost += 0.0 if any(gap < 1 and closed for gap, closed in ends) else 0.15
                        cost += 0.8 if any(min(lo + w, b) - max(lo, a) > 100 for a, b in r.wins) else 0.0      # no mirror over a window
                        out.append(Cand((p,), standing(p), cost))
    return by_taste(space, brief.votes, ['basin'], space.admit(out))


def bathroom(space: Space, brief: Brief) -> list[Design]:
    must = {'toilet', 'basin'} | ({'shower'} if brief.shower or space.area > 2.8 else set())
    return _complete(space, brief, _bathroom, must if space.area >= 1.6 else set())


def _bathroom(space: Space, brief: Brief) -> list[Design]:
    area = space.area
    if len(space.gates) > 1 and area < 2.2:                               # a washing lobby in front of the bathroom
        rows = best(vanities(space, brief, 900), 40)
        return finish(space, [(c.cost, [c]) for c in rows], lambda p: (0.0, p))
    target = 1400 if area > 6 else 1100 if area > 4.6 else 900 if area > 3.4 else 750 if area > 2.6 else 600
    wet = spread(showers(space, area < 3.6), 110) + [without(8.0 if brief.shower else 5.0 if area > 2.4 else 2.2)]
    seats = spread(pans(space, brief), 80) + [without(7.0 if brief.pan else 12.0)]          # the only pan of the home goes before everything else
    basins = spread(vanities(space, brief, target), 140) + [without(6.0)]
    slots, through = [seats, wet, basins], [(0, 1), (1, 2)]
    if brief.washer:
        slots.append(best(washers(space), 60) + [without(2.0)])
        through.append((1, len(slots) - 1))
    if area > 6.4:
        slots.append(best(tubs(space), 60) + [none(0.0)])
    step_over = np.array([[0.9 if _enters(s, w) else 0.0 for w in wet] for s in seats])
    splash = np.array([[(0.45 if _beside(w, b) else 0.0) + (1.0 if _enters(b, w) else 0.0) for b in basins] for w in wet])
    in_line = np.array([[-0.25 if s.pieces and b.pieces and s.pieces[0].back == b.pieces[0].back else 0.0 for b in basins] for s in seats])
    combos = search(slots, lambda i, j: {(0, 1): step_over, (1, 2): splash, (0, 2): in_line}.get((i, j)), through)

    def judge(pieces: list[Piece]) -> tuple[float, list[Piece]]:
        cost = 0.0
        shower = next((p for p in pieces if p.type == 'shower'), None)
        for p in pieces:
            if p.type != 'toilet':
                continue
            others = [o for o in pieces if o is not p]
            g = gaps(space, p.rect, others, 1500)
            a, b = (g['W'], g['E']) if p.back in 'NS' else (g['S'], g['N'])
            if a + b < 1100 and abs(a - b) > 20:                         # the pan in the middle of its bay
                pieces = shift(space, pieces, [pieces.index(p)], *(((b - a) / 2, 0) if p.back in 'NS' else (0, (b - a) / 2)))
        if shower:                                                       # 550 left to step in by, after everything is in place
            cost += 2.0 * (_way_in(space, shower, [p for p in pieces if p is not shower]) < 550)
        return cost, pieces

    return finish(space, combos, judge, half=200)


def tubs(space: Space) -> list[Cand]:
    out = []
    for wall in space.walls:
        for r in run(space, wall, 720):
            for lo in {r.lo, r.hi - 1500} if r.length >= 1500 else ():
                p = Piece('bathtub', r.back, r.rect(lo, lo + 1500, 720), '', '浴缸_1500x720')
                far = math.dist(space.door['mid'], p.centre) / 1000 if space.door else 0
                out.append(Cand((p,), standing(p), -0.7 - 0.15 * far + 0.15 * space.daylight(p.centre)))
    return space.admit(out)


def _way_in(space: Space, shower: Piece, others: Sequence[Piece]) -> float:
    """The widest gap in the open sides of a shower floor."""
    x0, y0, x1, y1 = shower.rect
    best_gap = 0.0
    for side in shower_name(space, shower.rect, shower.back)[1]:
        lo, hi = (x0, x1) if side in 'NS' else (y0, y1)
        zone = {'N': (x0, y1, x1, y1 + 550), 'S': (x0, y0 - 550, x1, y0), 'E': (x1, y0, x1 + 550, y1), 'W': (x0 - 550, y0, x0, y1)}[side]
        spans = [(lo, hi)]
        for o in others:
            if _hit(zone, o.rect, 26):
                a, b = (o.rect[0], o.rect[2]) if side in 'NS' else (o.rect[1], o.rect[3])
                spans = [s for u, v in spans for s in ((u, min(v, a)), (max(u, b), v)) if s[1] > s[0]]
        best_gap = max([best_gap, *(b - a for a, b in spans)])
    return best_gap


def _enters(a: Cand, b: Cand) -> bool:
    """The free space in front of a crosses the floor of b."""
    return bool(a.pieces and b.pieces and _hit(a.clear[0], b.pieces[0].rect, 26))


def _beside(a: Cand, b: Cand) -> bool:
    return bool(a.pieces and b.pieces and _apart(a.pieces[0].rect, b.pieces[0].rect) < 60)


# ---- balcony, laundry, storage, study ----------------------------------------------------------------------------------
def washers(space: Space) -> list[Cand]:
    out = []
    for wall in space.walls:
        for r in run(space, wall, 620):
            for lo in steps(r.lo + 20, r.hi - 620, 200):
                p = Piece('washing machine', r.back, r.rect(lo, lo + 600, 600), '', WASHER[2])
                loose = min(lo - r.lo if r.corner_lo else 999, r.hi - lo - 600 if r.corner_hi else 999)
                out.append(Cand((p,), standing(p)[:1], (0.0 if loose < 40 else 0.6) + (0.5 if r.wins else 0.0)))
    return space.admit(out)


def laundries(space: Space) -> list[Cand]:
    """Washing machine, a sink cabinet and a tall cabinet as one fitted run."""
    out = []
    lounge = max(space.gates, key=lambda g: g['width'], default=None)
    for wall in space.walls:
        for r in run(space, wall, 600):
            for total in {min(r.length, 2600), 2200, 1900, 1600, 1400, 1200, 640}:
                if total > r.length + 1 or total < 620:
                    continue
                for lo in {r.lo, r.hi - total}:
                    glazed = sum(max(0, min(b, lo + total) - max(a, lo)) for a, b in r.wins) > 0.25 * total
                    for flip in (False, True):
                        rows, rest = [('washer', 640)], total - 640
                        if rest >= 1250 and not glazed:
                            rows = [('tall', rest - 750), *rows, ('basin', 750)]
                        elif rest >= 500:
                            rows = [*rows, ('basin', rest)] if rest <= 1100 else [('cabinet', rest - 800), *rows, ('basin', 800)]
                        elif rest >= 300 and not glazed:
                            rows = [('tall', rest), *rows]
                        elif rest > 1:
                            continue
                        pieces, at = [], lo
                        for kind, w in reversed(rows) if flip else rows:
                            rect = r.rect(at, at + w, 600)
                            if kind == 'washer':
                                pieces.append(Piece('washing machine', r.back, r.rect(at + 20, at + 620, 600), '', WASHER[2]))
                            elif kind == 'basin':
                                pieces.append(Piece('basin', r.back, rect, '洗衣池', f'洗衣池柜_{round(w)}x600'))
                            else:
                                pieces.append(Piece('cabinet', r.back, rect, '家政柜', '', kind == 'tall'))
                            at += w
                        cost = 0.9 * max(0, 1900 - total) / 1000 + (3.0 if glazed else 0.0) + (0.6 if len(rows) == 1 else 0.0)
                        cost += 0.0 if (lo == r.lo and r.corner_lo) or (lo + total >= r.hi - 1 and r.corner_hi) else 0.5
                        # Wires, water and waste lie in one layer of screed. From the door inwards: cabinet (wire), washer (wire,
                        # water), sink (water), waste stack; any other order makes them cross.
                        inward = [min(math.dist(p.centre, g['mid']) for g in space.gates) if space.gates else 0
                                  for k in ('cabinet', 'washing machine', 'basin') for p in pieces if p.type == k]
                        cost += 3.0 * sum(a > b for a, b in zip(inward, inward[1:]))
                        rest_gap = r.length - total
                        cost += 0.5 if 1 < rest_gap < 600 else 0
                        cost += 0.3 * min((math.dist(pieces[0].centre, s.centroid.coords[0]) for s in space.pipes), default=0) / 1000
                        if lounge:                                        # out of sight from the living room
                            cost += 0.9 * max(0.0, 1 - math.dist(lounge['mid'], ((pieces[0].centre[0] + pieces[-1].centre[0]) / 2, (pieces[0].centre[1] + pieces[-1].centre[1]) / 2)) / 2500)
                        out.append(Cand(tuple(pieces), tuple(standing(p)[0] for p in pieces), cost))
    return space.admit(out)


LOUNGES = [('休闲桌椅_1976x609', 1976, 609), ('休闲桌椅_1734x632', 1734, 632)]


def lounges(space: Space) -> list[Cand]:
    """Two chairs and a small table with a view."""
    out = []
    for wall in space.walls:
        for name, w, d in LOUNGES:
            for r in run(space, wall, d + 60):
                for lo in steps(r.lo + 60, r.hi - w - 60, 150):
                    p = Piece('lounge set', r.back, r.rect(lo, lo + w, d, 60), '', name)
                    off = abs(lo + w / 2 - (r.lo + r.hi) / 2) / 1000
                    out.append(Cand((p,), standing(p), 0.35 * min(off, 1.5) + (0.0 if r.wins else 0.4) + (0.1 if w < 1900 else 0) - 1.6))
    return crossed(space, space.admit(out), 1.0)


def balcony(space: Space, brief: Brief) -> list[Design]:
    wash = best(laundries(space) + ([] if space.area > 4 else washers(space)), 120) + [none(4.0)] if brief.laundry else [none(0.0)]
    slots = [wash, best(lounges(space), 90) + [none(0.0)]]
    if not brief.laundry and space.area > 3:
        slots.append(best(cabinets(space, 'cabinet', 400, 1200, '阳台柜', cap=2000, weight=0.4), 60) + [none(0.9)])

    def crowded(i: int, j: int):
        """Chairs keep off the washing."""
        if (i, j) != (0, 1):
            return None
        return np.array([[1.2 if a.pieces and b.pieces and min(_apart(p.rect, b.pieces[0].rect) for p in a.pieces) < 400 else 0.0 for b in slots[1]] for a in slots[0]])

    return finish(space, search(slots, crowded), lambda p: (0.0, p), half=200)


def storage(space: Space, brief: Brief) -> list[Design]:
    """Shelves along one or two walls, all the way."""
    if brief.lobby:                                                        # washing place outside the bathroom door
        rows = best(vanities(space, 800), 40)
        return finish(space, [(c.cost, [c]) for c in rows], lambda p: (0.0, p), half=200)
    closet = brief.dressing
    kind, label = ('wardrobe', '定制衣柜') if closet else ('cabinet', '储物柜')
    width = min(space.poly.bounds[2] - space.poly.bounds[0], space.poly.bounds[3] - space.poly.bounds[1])
    deep = 600 if width >= 1500 else 400
    rows = cabinets(space, kind, deep, 2400, label, cap=4200, least=600, front_clear=650 if deep == 600 else 550)
    first = best(rows, 60) + [none(5.0)]
    second = best([Cand(c.pieces, c.clear, c.cost * 0.4 - 0.6 + 0.4) for c in rows], 60) + [none(0.0)]
    combos = search([first, second])
    return finish(space, combos, lambda p: (0.0, p))


def study(space: Space, brief: Brief) -> list[Design]:
    tables = desks(space, (1800, 1600, 1400, 1200), 650, '书桌', 3.0) + [none(3.0)]
    books = best(cabinets(space, 'bookcase', 350, 2400, '书柜', cap=4200, weight=1.0), 90) + [none(2.4)]
    rest = [none(0.0)]
    if space.area > 7.5:                                                   # a sofa for reading, a bed for guests
        for wall in space.walls:
            for part in wall.blank():
                for r in run(space, part, 900):
                    for w in (2100, 1800, 1600):
                        for lo in steps(r.lo, r.hi - w, 200):
                            p = Piece('sofa', r.back, r.rect(lo, lo + w, 900), '', f'现代沙发_{w}x900')
                            rest.append(Cand((p,), standing(p), -0.9 + 0.3 * (w < 1800)))
        rest = [rest[0]] + space.admit(rest[1:])
    return finish(space, search([tables, books, best(rest, 90)]), lambda p: (0.0, p))


def entry(space: Space, brief: Brief) -> list[Design]:
    if not brief.entry:                                                    # the dead end of a corridor: shelves across it
        ends = [c for d in (600, 400) for c in cabinets(space, 'cabinet', d, 800, '储物柜', cap=2400, least=700, weight=0.5)
                if any(w.corner_lo and w.corner_hi and abs(w.length - c.note['w']) < 5 and w.back == c.pieces[0].back for w in space.walls)]
        rows = [c for c in best(crossed(space, ends, 8.0), 30) if c.cost < 0.8]
        return [d for d in finish(space, [(c.cost, [c]) for c in rows], lambda p: (0.0, p), half=400) if d[0] < 1]
    rows = best(entry_storage(space, 1500), 60)
    # in a corridor the way past the cabinet counts more than its size
    return finish(space, [(c.cost, [c]) for c in rows], lambda p: (0.0, p), half=400)


DESIGNERS: dict[str, Callable[[Space, Brief], list[Design]]] = {
    'master-bed': bedroom, 'bedroom': bedroom, 'living-dining': living, 'living': living, 'dining': living, 'kitchen': kitchen,
    'bathroom': bathroom, 'balcony': balcony, 'laundry': balcony, 'storage': storage, 'study': study, 'entry': entry, 'hallway': entry,
}


def design(space: Space, brief: Brief, variant: int = 0) -> Optional[Design]:
    """The best plan for one room; higher variants are the next best plans that differ in where a main piece stands."""
    designer = DESIGNERS.get(space.category)
    if designer is None or off_limits(space.name) or space.poly.area < 0.9e6 or not space.walls:
        return None
    plans = designer(space, brief)
    ways: dict[frozenset, Design] = {}                                    # the best plan of every arrangement of the main pieces ...
    rest: list[Design] = []                                               # ... and after them those that differ in a smaller thing
    for cost, pieces in plans:
        if cost > plans[0][0] + APART:
            break
        key = frozenset((p.type, p.back) for p in pieces if p.type in MAIN)
        rest.append((cost, pieces)) if key in ways else ways.setdefault(key, (cost, pieces))
    if not ways:
        return None
    marks: list[set] = []
    kept = list(ways.values())
    for cost, pieces in [*kept, *rest]:
        mark = {(p.type, p.back, round(p.centre[0] / 1500), round(p.centre[1] / 1500)) for p in pieces if p.type != 'nightstand'}
        if len(marks) >= len(ways) and cost < plans[0][0] + 5 and all(len(mark ^ s) > 1 for s in marks):
            kept.append((cost, pieces))
        marks.append(mark)
    cost, pieces = kept[variant % min(len(kept), 6)]
    return cost, enrich(space, pieces)


def enrich(space: Space, pieces: list[Piece]) -> list[Piece]:
    """What a room gets once its main pieces stand: an easy chair, a second use for floor nobody needs."""
    kind, area = space.category, space.area
    if kind in ('master-bed', 'bedroom'):
        return second_place(space, pieces) if area > 24 else reading_corner(space, pieces) if area > 17 else pieces
    if kind in ('living-dining', 'living', 'dining'):
        pieces = easy_chair(space, pieces)
        return second_place(space, pieces) if area > 30 else pieces
    return second_place(space, pieces) if kind == 'balcony' and area > 18 else pieces
