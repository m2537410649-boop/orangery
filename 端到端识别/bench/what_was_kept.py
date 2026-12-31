"""What the user made of the furniture the program proposed: the only evidence of what this user likes.

"Correct" can be tested without asking anybody (it fits, doors open, people get through). "What the user wants" shows only in
what he keeps and what he changes. Every saved project holds both: `offers` (each arrangement proposed for a room, in order)
and the furniture that stands there now.

    端到端识别/.venv/bin/python -B 端到端识别/bench/what_was_kept.py [folder with projects]

About 50 rooms with changes are enough to learn from (learn_taste.py reached 89 % with 150 rooms of other designers).
"""
from __future__ import annotations

import json
import math
import sys
from collections import Counter
from pathlib import Path

MAIN = ('bed', 'wardrobe', 'sofa', 'tv cabinet', 'dining set', 'toilet', 'basin', 'shower', 'desk')


def same(mine: list[dict], kept: list[dict]) -> tuple[bool, list[str]]:
    """Is every main piece still where it was proposed, and which were moved, turned or taken away?"""
    moved = []
    for kind in MAIN:
        a, b = (next((i for i in rows if i['type'].startswith(kind)), None) for rows in (mine, kept))
        if a and not b:
            moved.append(f'{kind} 删掉')
        elif a and b and (a['back'] != b['back'] or math.dist(a['at'], b['at']) > 300):
            moved.append(f"{kind} {'换墙' if a['back'] != b['back'] else '挪动'}")
    return not moved, moved


def read(folder: Path) -> Counter:
    total = Counter()
    for path in sorted(folder.glob('p-*/work.json')):
        saved = json.loads(path.read_text(encoding='utf-8'))
        work = saved.get('production') or {}
        rooms, now = work.get('offers') or {}, ((work.get('spec') or {}).get('data') or {}).get('items') or []
        for name, offers in rooms.items():
            # the pieces standing in the room are those nearest to anything ever proposed there
            spots = [i['at'] for o in offers for i in o]
            kept = [i for i in now if i.get('at') and min(math.dist(i['at'], s) for s in spots) < 1500]
            hit = next((k for k, o in reversed(list(enumerate(offers))) if same(o, kept)[0]), None)
            total['房间'] += 1
            total['第一个方案就留下' if hit == 0 else '换到别的方案后留下' if hit else '动手改过'] += 1
            if hit is None:
                total.update(same(offers[-1], kept)[1])
    return total


if __name__ == '__main__':
    found = read(Path(sys.argv[1]) if sys.argv[1:] else Path(__file__).resolve().parents[2] / '工作台/projects')
    print('、'.join(f'{k} {v}' for k, v in found.most_common()) if found else '还没有带记录的项目：在工作台里做完一套就会有。')
