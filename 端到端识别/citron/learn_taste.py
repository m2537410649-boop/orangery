"""Learn from finished rooms where designers put the main pieces -> taste.json.

    端到端识别/.venv/bin/python -m citron.learn_taste              every kind (run in 端到端识别/, a minute or two each)
    端到端识别/.venv/bin/python -m citron.learn_taste bed sofa     some of them

The places a piece can choose from are the ones the layout itself considers, so what is learned is what will be asked. First the
words about the room are weighed on rooms of the training part; the network knows those rooms by heart, so how much its votes
count beside them is weighed on rooms it has never seen, and the figures printed come from rooms left out of that weighing.
"""
from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT.parent / 'tools')]

import numpy as np  # noqa: E402
import torch  # noqa: E402

from citron import compose, taste  # noqa: E402
from citron.designer_rooms import leaf, pick, room  # noqa: E402
from citron.infer import propose  # noqa: E402
from citron.space import Space  # noqa: E402
from citron.taxonomy import ROOM_CATEGORIES  # noqa: E402

BED, LIVING, BATH = ('bedroom', 'master-bed'), ('living-dining', 'living'), ('bathroom',)
B = compose.Brief
# kind: rooms it stands in, the places the layout considers for it, which piece of the group it is
KINDS = {
    'bed': (BED, lambda s: compose.bed_groups(s, B(), {1500: 0.0}) or compose.bed_groups(s, B(), {1200: 0.0}, 480, 400), 0),
    'wardrobe': (BED, lambda s: compose.wardrobes(s, 2000), 0),
    'sofa': (LIVING, lambda s: compose.sofa_groups(s, B()), 0),
    'tv cabinet': (LIVING, lambda s: compose.sofa_groups(s, B()), -1),
    'dining set': (LIVING + ('dining',), lambda s: compose.dining_sets(s, B(), s.area > 16), 0),
    'toilet': (BATH, lambda s: compose.pans(s, B()), 0),
    'basin': (BATH, lambda s: compose.vanities(s, B(), 900), 0),
}
ROUND = {'dining set'}                                                # which side is its back does not matter
ROOMS = 600
NAMES = {BED: '次卧', LIVING: '客厅', LIVING + ('dining',): '客厅', BATH: '客卫'}              # the network also reads what a room is called


def lessons(kind: str, part: str, count: int, voted: bool, skip: set[str] = frozenset()) -> list[tuple]:
    """(words of every place, distance of every place to the designer's choice, on his wall?) of rooms with such a piece."""
    categories, places, which = KINDS[kind]
    material = torch.load(ROOT / f'数据/citron/citron_v03_{part}.pt', weights_only=False)
    random.Random(5).shuffle(material)
    out = []
    for sample in material:
        if len(out) >= count:
            break
        if ROOM_CATEGORIES[sample['room_cat']] not in categories or sample['id'] in skip or not (r := room(sample, NAMES[categories])):
            continue
        zone, placed, poly = r
        his = pick(placed, kind)
        if not his:
            continue
        space = Space(zone, [], [d for o in zone['openings'] if (d := leaf(o, poly))])
        spots = {(p.back, round(p.centre[0] / 50), round(p.centre[1] / 50)): p for c in places(space) for p in [c.pieces[which]]}
        if len(spots) < 4:
            continue
        rows = list(spots.values())
        if len(rows) > 400:
            rows = random.Random(1).sample(rows, 400)
        votes = propose([zone]).get(zone['name'], []) if voted else []
        kinds = (kind, 'sofa (L / with table)') if kind == 'sofa' else (kind,)
        words = taste.see(space, kinds, np.array([p.rect for p in rows], float), [p.back for p in rows], votes)
        gone = np.array([math.dist(p.centre, his['at']) for p in rows])
        wall = np.array([kind in ROUND or p.back == his['back'] for p in rows])
        if (gone + 1e5 * ~wall).min() < 700:                          # the layout knows a place like the one he chose
            out.append((words, gone, wall))
    return out


def weigh(rows: list[tuple], held: float, steps: int = 400) -> np.ndarray:
    """Weights under which the designer's choice is the likeliest of all places (conditional logit)."""
    most, width = max(len(r[0]) for r in rows), rows[0][0].shape[1]
    scale = np.maximum(np.concatenate([r[0] for r in rows]).std(0), .1)          # a word that hardly varies must not decide
    x, there, y = torch.zeros(len(rows), most, width), torch.zeros(len(rows), most, dtype=torch.bool), torch.zeros(len(rows), most)
    for i, (words, gone, wall) in enumerate(rows):
        near = np.exp(-(gone / 300) ** 2 / 2) * wall
        x[i, :len(words)], there[i, :len(words)] = torch.from_numpy(words / scale).float(), True
        y[i, :len(words)] = torch.from_numpy(near / max(near.sum(), 1e-9)).float()
    w = torch.zeros(width, requires_grad=True)
    best = torch.optim.Adam([w], lr=0.05)
    for _ in range(steps):
        log = torch.log_softmax((x @ w).masked_fill(~there, -1e9), 1)
        loss = -(y * log.clamp(min=-60)).sum(1).mean() + held * (w ** 2).sum()
        best.zero_grad()
        loss.backward()
        best.step()
    return w.detach().numpy() / scale


def agreement(rows: list[tuple], value) -> tuple[float, float, float]:
    """How often the best place is on the designer's wall, within 0.5 m and within 1 m of his."""
    top = [(int(np.argmax(value(r[0]))), r) for r in rows]
    return tuple(100 * float(np.mean(v)) for v in ([r[2][i] for i, r in top], [r[2][i] and r[1][i] < 500 for i, r in top], [r[1][i] < 1000 for i, r in top]))


def learn(kind: str) -> None:
    known = lessons(kind, 'train', ROOMS, False)
    unseen = lessons(kind, 'val', 400, True)
    v = taste.VOTES
    room_words = np.zeros(len(taste.WORDS))
    room_words[v:] = weigh([(r[0][:, v:], *r[1:]) for r in known], 1e-3)
    short = [(np.column_stack([r[0][:, :v], r[0] @ room_words]), *r[1:]) for r in unseen]
    print(f'{kind}：教材 {len(known)} 间，没见过的 {len(unseen)} 间', flush=True)
    say = lambda name, a: print('   {:12} 同一面墙 {:.0f}%  差半米内 {:.0f}%  差一米内 {:.0f}%'.format(name, *a), flush=True)
    say('只看房间', agreement(short, lambda x: x[:, v]))
    say('只听网络', agreement(short, lambda x: x[:, 0] * 2 + x[:, 1] + .3 * x[:, 2]))
    parts = [weigh([q for j, q in enumerate(short) if j % 5 != k], 3e-3, 250) for k in range(5)]
    left = [agreement([r], lambda x, w=parts[i % 5]: x @ w) for i, r in enumerate(short)]
    say('两者合用', tuple(np.mean(left, 0)))
    final = weigh(short, 3e-3)
    total = room_words * final[v]
    total[:v] = final[:v]
    table = json.loads(taste.WEIGHTS.read_text(encoding='utf-8')) if taste.WEIGHTS.exists() else {}
    table[kind] = {word: round(float(x), 3) for word, x in zip(taste.WORDS, total)}
    taste.WEIGHTS.write_text(json.dumps(table, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')


if __name__ == '__main__':
    for each in sys.argv[1:] or KINDS:
        learn(each)
