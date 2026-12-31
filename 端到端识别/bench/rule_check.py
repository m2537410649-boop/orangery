"""Every distance the program insists on, held against what designers really do.

A rule somebody typed in is an opinion until finished plans bear it out. This measures, in thousands of rooms furnished by
designers, the free space around every piece and compares it with the clearances in 工作台/static/home-rules.js and the other
limits of the layout. A limit that many designers do not keep is not a rule: make it milder or let taste.py weigh it. What a
thing needs to work (a door to open, a chair to be pulled out) stays, whatever the figures say: plans are not always practical.

    端到端识别/.venv/bin/python -B 端到端识别/bench/rule_check.py          about a minute
"""
from __future__ import annotations

import json
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parents[1] / 'tools')]

import numpy as np  # noqa: E402
import torch  # noqa: E402
from shapely.geometry import box  # noqa: E402

from citron.compose import gaps  # noqa: E402
from citron.designer_rooms import room  # noqa: E402
from citron.space import INWARD, OPPOSITE, Piece, Space  # noqa: E402
from citron.taxonomy import ROOM_CATEGORIES  # noqa: E402

ROOMS = {'bedroom': 500, 'master-bed': 500, 'living-dining': 700, 'living': 200, 'bathroom': 900, 'kitchen': 400, 'study': 200, 'balcony': 100}
PARTNERS = {'wardrobe': {'nightstand'}, 'sofa': {'coffee table', 'armchair'}, 'bed': {'nightstand'}, 'desk': {'armchair'}, 'counter': {'sink', 'stove', 'fridge', 'counter', 'cabinet'},
            'stove': {'counter', 'sink', 'cabinet', 'fridge'}, 'sink': {'counter', 'stove', 'cabinet', 'fridge', 'basin'}, 'tv cabinet': {'coffee table'},
            'fridge': {'counter', 'cabinet', 'stove', 'sink'}}
TOLD = {'front': '前面', 'back': '后面', 'side': '较窄一侧', 'other side': '较宽一侧'}
KIND = {'bed': '床', 'wardrobe': '衣柜', 'sofa': '沙发', 'tv cabinet': '电视柜', 'dining set': '餐桌', 'desk': '书桌', 'bookcase': '书柜', 'cabinet': '柜', 'counter': '台面',
        'sink': '水槽', 'stove': '灶', 'fridge': '冰箱', 'toilet': '马桶', 'basin': '洗手盆', 'shower': '淋浴', 'bathtub': '浴缸', 'washing machine': '洗衣机', 'armchair': '单椅'}


def rules() -> dict:
    text = (HERE.parents[1] / '工作台/static/home-rules.js').read_text(encoding='utf-8')
    return json.loads(re.search(r'/\*JSON\*/(.*?)/\*END\*/', text, re.S).group(1))['clearances'] if '/*JSON*/' in text else \
        json.loads(text[text.index('{', text.index('RULES')):text.index('/*END*/')])['clearances']


def measure() -> tuple[dict, dict]:
    free, more = defaultdict(list), defaultdict(list)
    material = torch.load(HERE.parent / '数据/citron/citron_v03_train.pt', weights_only=False)
    random.Random(9).shuffle(material)
    left = dict(ROOMS)
    for sample in material:
        category = ROOM_CATEGORIES[sample['room_cat']]
        if not left.get(category) or not (r := room(sample, '房间')):
            continue
        left[category] -= 1
        zone, placed, _ = r
        space = Space(zone, [], [])
        pieces = []
        for p, row in zip(placed, sample['cont'].tolist()):
            w, d = row[2] * 1000, row[3] * 1000
            a, b = (w, d) if p['back'] in 'NS' else (d, w)
            x, y = p['at']
            pieces.append(Piece(p['type'], p['back'], (x - a / 2, y - b / 2, x + a / 2, y + b / 2)))
        for p in pieces:
            partners = PARTNERS.get(p.type, set())
            g = gaps(space, p.rect, [o for o in pieces if o is not p and o.type not in partners])
            one, two = (g['W'], g['E']) if p.back in 'NS' else (g['S'], g['N'])
            free[p.type, 'front'].append(g[OPPOSITE[p.back]])
            free[p.type, 'back'].append(g[p.back])
            free[p.type, 'side'].append(min(one, two))
            free[p.type, 'other side'].append(max(one, two))
            glass = max((min(1.0, box(*p.rect).buffer(260).intersection(box(min(a, c), min(b, d), max(a, c), max(b, d)).buffer(5)).area
                             / max(1.0, 10 * p.w)) for a, b, c, d in space.panes if (abs(c - a) > abs(d - b)) == (p.back in 'NS')
                         and ((b + d) / 2 - p.centre[1] if p.back in 'NS' else (a + c) / 2 - p.centre[0]) * -(sum(INWARD[p.back])) > 0), default=0.0)
            more[f'{KIND.get(p.type, p.type)}背后是窗'].append(glass > .3)
        beds = [p for p in pieces if p.type == 'bed']
        if len(beds) == 1:
            stands = sum(p.type == 'nightstand' for p in pieces)
            more['床：两个床头柜'].append(stands >= 2)
        sofa, tv = (next((p for p in pieces if p.type == k), None) for k in ('sofa', 'tv cabinet'))
        if sofa and tv:
            facing = tv.back == OPPOSITE[sofa.back]
            more['沙发正对电视'].append(facing)
            if facing:
                i = 1 if sofa.back in 'NS' else 0
                more['沙发墙到电视墙（米）'].append(abs(sofa.centre[i] - tv.centre[i]) / 1000 + (sofa.d + tv.d) / 2000)
                more['沙发与电视中线错开（米）'].append(abs(sofa.centre[1 - i] - tv.centre[1 - i]) / 1000)
        table = next((p for p in pieces if p.type == 'coffee table'), None)
        if sofa and table:
            i = 1 if sofa.back in 'NS' else 0
            more['沙发到茶几（米）'].append(max(0, abs(sofa.centre[i] - table.centre[i]) - (sofa.d + (table.d if table.back in 'NS' == sofa.back in 'NS' else table.w)) / 2) / 1000)
    return free, more


if __name__ == '__main__':
    free, more = measure()
    print(f"{'规矩':<30}{'要求':>6}{'不遵守':>8}{'设计师：最紧一成':>10}{'中位':>8}   件数")
    odd = []
    for kind, rows in rules().items():
        for side in ('front', 'back', 'side'):
            limit = max((r['depth'] for r in rows if (r['side'] if r['side'] in ('front', 'back') else 'side') == side), default=0)
            mine = [r for r in rows if (r['side'] if r['side'] in ('front', 'back') else 'side') == side]
            told = 'other side' if side == 'side' and mine and all(r.get('either') for r in mine) else side        # one of the two is enough
            seen = np.array(free.get((kind, told), []))
            if not limit or len(seen) < 60:
                continue
            broken = 100 * float((seen < limit - 25).mean())
            soft = all(r.get('soft') for r in mine)
            mark = '规矩过严' if broken > 25 else '有例外' if broken > 10 else ''
            odd += [f'{KIND.get(kind, kind)}{TOLD[told]}'] if mark == '规矩过严' and not soft else []
            print(f"{KIND.get(kind, kind) + TOLD[told] + ('（仅提醒）' if soft else ''):<30}{limit:>6}{broken:>7.0f}%{np.percentile(seen, 10):>10.0f}{np.median(seen):>10.0f}   {len(seen)}  {mark}")
    print()
    for name, seen in sorted(more.items()):
        seen = np.array(seen, float)
        if len(seen) >= 60:
            print(f'{name:<22}', f'{100 * seen.mean():.0f}%' if set(np.unique(seen)) <= {0.0, 1.0} else '一成/中位/九成 ' + ' / '.join(f'{v:.2f}' for v in np.percentile(seen, [10, 50, 90])), f'  {len(seen)} 件')
    print('\n过严的规矩：', '、'.join(odd) or '无')
