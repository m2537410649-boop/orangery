"""Where a piece looks right: one learned judgement for the main pieces of every room.

Three parties decide a layout, and none does the work of another:
    rules    (space.py, compose.py)   what is possible: it fits, doors open, people get through, nothing essential is missing;
    taste    (this file)              what is good: learned from finished plans of designers, nothing typed in by hand;
    search   (space.search)           which possible combination is best as a whole.

`see` describes a place in the room in the same words for every kind of piece, among them what the Citron network proposed;
taste.json holds how much each word counts for each kind (written by learn_taste.py). A layout that comes out wrong is a reason
to learn from more plans or to describe the room better, not to add a cost for one case.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

import numpy as np

from .space import INWARD, Cand, Space

WORDS = ('vote here', 'vote near', 'vote this side of the room', 'narrow side', 'uneven sides', 'in a corner', 'free in front', 'tight in front',
         'glass behind', 'window ahead', 'window beside', 'far from daylight', 'door ahead', 'door in the same wall', 'near a door', 'far from the main door',
         'long wall', 'length of wall', 'off the middle of the room', 'free behind', 'narrow side in a small room')
SHARE = 1.0                                                           # beside the costs of what works badly; taste_exam.py shows what more or less does
WORST = 15.0                                                          # below compose.APART: taste alone never outweighs a need
VOTES = 3                                                             # the first words are the network's
WEIGHTS = Path(__file__).with_name('taste.json')
_weights: dict[str, np.ndarray] = {}


def weights(kind: str) -> np.ndarray | None:
    if not _weights:
        table = json.loads(WEIGHTS.read_text(encoding='utf-8')) if WEIGHTS.exists() else {}
        _weights.update({k: np.array([row.get(w, 0.0) for w in WORDS]) for k, row in table.items()})
    return _weights.get(kind)


def _edges(shape) -> np.ndarray:
    rings = [r for g in getattr(shape, 'geoms', [shape]) for r in (g.exterior, *g.interiors)]
    return np.concatenate([np.stack([c[:-1], c[1:]], 1) for c in (np.asarray(r.coords)[:, :2] for r in rings)])


def _reach(edges: np.ndarray, start: np.ndarray, way: np.ndarray, limit: float = 9000) -> np.ndarray:
    """How far one can go from each point in its direction before a wall."""
    a, s = edges[None, :, 0] - start[:, None], (edges[:, 1] - edges[:, 0])[None]
    cross = way[:, None, 0] * s[..., 1] - way[:, None, 1] * s[..., 0]
    safe = np.where(np.abs(cross) < 1e-6, 1.0, cross)
    t = (a[..., 0] * s[..., 1] - a[..., 1] * s[..., 0]) / safe
    q = (a[..., 0] * way[:, None, 1] - a[..., 1] * way[:, None, 0]) / safe
    hit = (np.abs(cross) > 1e-6) & (t > -20) & (q > -1e-3) & (q < 1.001)
    return np.clip(np.where(hit, t, limit).min(1), 0, limit)


def see(space: Space, kinds: Sequence[str], rects: np.ndarray, backs: Sequence[str], votes: Sequence[Sequence[dict]]) -> np.ndarray:
    """One row of WORDS for every place: a rectangle whose back is turned to `backs`."""
    n = np.array([INWARD[b] for b in backs], float)
    t = np.abs(n[:, ::-1])
    centre, size = (rects[:, :2] + rects[:, 2:]) / 2, rects[:, 2:] - rects[:, :2]
    w, d = (size * t).sum(1), (size * np.abs(n)).sum(1)
    edges = _edges(space.clean)
    front, behind = (_reach(edges, centre + k * n * (d / 2)[:, None], k * n) / 1000 for k in (1, -1))
    left, right = (_reach(edges, centre + k * t * (w / 2)[:, None], k * t) / 1000 for k in (-1, 1))
    narrow, wall = np.minimum(left, right), left + right + w / 1000
    x0, y0, x1, y1 = space.poly.bounds
    extent = np.where(t[:, 0] > 0, x1 - x0, y1 - y0) / 1000
    zero = np.zeros(len(rects))
    glass, ahead, beside, face, same, near = zero.copy(), zero.copy(), zero.copy(), zero.copy(), zero.copy(), zero + 3
    for ax, ay, bx, by in space.panes:
        mid, half = np.array([(ax + bx) / 2, (ay + by) / 2]), np.array([abs(bx - ax), abs(by - ay)]) / 2
        u, v, along = ((mid - centre) * n).sum(1), np.abs(((mid - centre) * t).sum(1)), (half * t).sum(1)
        flat = along > (half * np.abs(n)).sum(1)
        glass = np.maximum(glass, np.where(flat & (np.abs(u + d / 2) < 350), np.clip(w / 2 + along - v, 0, w) / w, 0))
        ahead = np.maximum(ahead, flat & (u > d / 2) & (v < u))
        beside = np.maximum(beside, np.where(~flat & (u > -d / 2), np.clip(1.5 - (v - w / 2) / 1000, 0, 1.5), 0))
    for g in space.gates:
        rel = np.asarray(g['mid']) - centre
        u, v = (rel * n).sum(1), np.abs((rel * t).sum(1))
        flat = g['flat'] == (t[:, 0] > 0)
        face = np.maximum(face, np.where(flat & (u > d / 2), np.clip(1 - np.clip(v - w * .2, 0, None) / (w / 2 + 200), 0, 1), 0))
        same = np.maximum(same, flat & (np.abs(u + d / 2) < 250))
        near = np.minimum(near, np.hypot(np.clip(np.abs(u) - d / 2, 0, None), np.clip(v - w / 2, 0, None)) / 1000)
    door = space.door
    reach = np.hypot(x1 - x0, y1 - y0)
    far = np.linalg.norm(centre - np.asarray(door['mid']), axis=1) / reach if door else zero
    day = np.array([space.daylight(c) for c in centre])
    said = np.zeros((3, len(rects)))
    for rows in votes:
        best = np.zeros((3, len(rects)))
        for r in rows:
            if r['type'] in kinds:
                gone = np.linalg.norm(centre - np.asarray(r['at'], float)[:2], axis=1)
                turned = np.array([b == r['back'] for b in backs])
                best = np.maximum(best, [np.exp(-(gone / 400) ** 2 / 2) * turned, np.exp(-(gone / 1100) ** 2 / 2) * turned, np.exp(-(gone / 1500) ** 2 / 2)])
        said += best / len(votes)
    middle = np.linalg.norm(centre - np.asarray(space.poly.centroid.coords[0]), axis=1) / reach
    return np.stack([*said, np.clip(narrow, 0, 1.2), np.clip(np.abs(left - right), 0, 3), narrow < .12, np.clip(front, 0, 3), np.clip(.7 - front, 0, None),
                     glass, ahead, beside, np.clip(day, 0, 5), face, same, near, far, wall >= .92 * extent, np.clip(wall, 0, 8), middle,
                     np.clip(behind - .1, 0, 2), np.clip(narrow, 0, 1.2) * (space.area < 9)], 1).astype(float)


def by_taste(space: Space, votes: Sequence[Sequence[dict]], kinds: Sequence[str], cands: list[Cand], piece: int = 0) -> list[Cand]:
    """Add to every candidate how much less designers would like the place of one of its pieces than the best place of the
    room. What is learned only compares places: the best one costs nothing, and none costs as much as a need left unmet."""
    rows = weights(kinds[0])
    if rows is None or not cands:
        return cands
    spots = [c.pieces[piece] for c in cands]
    words = see(space, kinds, np.array([p.rect for p in spots], float), [p.back for p in spots], votes)
    liked = words @ rows
    for c, less in zip(cands, np.minimum(liked.max() - liked, WORST)):
        c.cost += SHARE * float(less)
    return cands
