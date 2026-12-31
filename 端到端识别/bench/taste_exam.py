"""How often the layout puts the main pieces where the designer of the room put them.

The rooms come from the validation part of Citron's own material (never trained on; homes and shapes that also occur in the
training part are left out: taste_rooms.json lists the bedrooms that remain). Rules cannot pass this by themselves: with the
votes of the network switched off the bed stands on the right wall in 43 % of the rooms, with them in 82 %.

    端到端识别/.venv/bin/python -B 端到端识别/bench/taste_exam.py            the company's homes and three kinds of rooms, about a minute
    端到端识别/.venv/bin/python -B 端到端识别/bench/taste_exam.py 卧室        one kind
"""
from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / 'tools')]

import torch  # noqa: E402

from citron.designer_rooms import leaf, pick, room  # noqa: E402
from citron.infer import plan_rooms  # noqa: E402
from citron.taxonomy import ROOM_CATEGORIES  # noqa: E402

# room kind: categories, name on the plan, rooms asked, {piece: (least % on the designer's wall, least % within a metre)}, rooms allowed to lack one
EXAM = {
    '卧室': (('bedroom', 'master-bed'), '次卧', 198, {'bed': (80, 87), 'wardrobe': (70, 70)}, 8),
    '客厅': (('living-dining', 'living'), '客厅', 100, {'sofa': (62, 58), 'tv cabinet': (60, 58), 'dining set': (26, 47)}, 4),
    # 95 % of the bathrooms in the material were drawn without any shower: only the few with one can be asked, and they only inform
    '卫生间': (('bathroom',), '客卫', 84, {'toilet': (0, 0), 'basin': (0, 0), 'shower': (0, 0)}, 2),
}
FAR = {'name': '厨房', 'category': 'kitchen', 'points': [[9e4, 9e4], [9.3e4, 9e4], [9.3e4, 9.3e4], [9e4, 9.3e4]], 'holes': [], 'edges': [],
       'openings': [], 'windows': [], 'area': 9, 'center': [9.1e4, 9.1e4]}


def ask(kind: str, samples: list) -> bool:
    categories, name, count, pieces, may_lack = EXAM[kind]
    listed = set(json.loads((HERE / 'taste_rooms.json').read_text(encoding='utf-8')))
    rooms = [r for s in samples if ROOM_CATEGORIES[s['room_cat']] in categories and (kind != '卧室' or s['id'] in listed) and (r := room(s, name))
             and (kind != '卫生间' or pick(r[1], 'shower') or pick(r[1], 'bathtub'))][:count]
    score = {k: [0, 0, 0] for k in pieces}
    lacking = 0
    for zone, placed, poly in rooms:
        doors = [d for o in zone['openings'] if (d := leaf(o, poly))]
        mine = plan_rooms([zone] if kind == '卧室' else [zone, FAR], [zone], [], doors, [], 0)[zone['name']]['items']
        wanted = [k for k in pieces if pick(placed, k)]
        lacking += any(not pick(mine, k) for k in wanted)
        for k in wanted:
            a, b = pick(mine, k), pick(placed, k)
            score[k][0] += 1
            score[k][1] += bool(a) and a['back'] == b['back']
            score[k][2] += bool(a) and math.dist(a['at'], b['at']) < 1000
    good = lacking <= may_lack
    parts = []
    for k, (n, wall, near) in score.items():
        wall, near = 100 * wall / max(1, n), 100 * near / max(1, n)
        good &= n > 0 and wall >= pieces[k][0] and near >= pieces[k][1]
        parts.append(f'{k} 同一面墙 {wall:.0f}%（≥{pieces[k][0]}）、差 1 米内 {near:.0f}%（≥{pieces[k][1]}）')
    print(f"[{'PASS' if good else 'FAIL'}] {kind} {len(rooms)} 间：{'；'.join(parts)}；缺主件 {lacking} 间（≤{may_lack}）", flush=True)
    return good


def company() -> bool:
    """The user's own finished drawings, the only ones that show his taste: company_homes.json holds six homes and the wall the
    head of the bed and the wardrobe stand on, read from the sheets room by room. The same designer drew one of these rooms
    twice with the bed on different walls, so what matters is that his choice is among the first plans offered."""
    first = three = robes = count = robes_asked = 0
    for home in json.loads((HERE / 'company_homes.json').read_text(encoding='utf-8')):
        plans = [plan_rooms(home['zones'], home['zones'], home['solids'], home['door_polys'], [], v) for v in range(3)]
        for name, his in home['rooms'].items():
            mine = [{i['type']: i['back'] for i in p[name]['items']} for p in plans]
            count += 1
            first += mine[0].get('bed') == his['bed']
            three += any(m.get('bed') == his['bed'] for m in mine)
            if his['wardrobe']:
                robes_asked += 1
                robes += any(m.get('wardrobe') == his['wardrobe'] for m in mine)
    good = first >= 11 and three >= 13
    print(f"[{'PASS' if good else 'FAIL'}] 公司成图 {count} 间卧室：床与原图同一面墙，第一个方案 {first} 间（≥11）、前三个方案里有 {three} 间（≥13）；衣柜 {robes} / {robes_asked}（只作参考）", flush=True)
    return good


if __name__ == '__main__':
    material = torch.load(HERE.parent / '数据/citron/citron_v03_val.pt', weights_only=False)
    random.Random(3).shuffle(material)
    results = [company() if kind == '公司' else ask(kind, material) for kind in (sys.argv[1:] or ['公司', *EXAM])]
    print('与设计师一致：全部达标' if all(results) else '与设计师一致：未达标')
    sys.exit(not all(results))
