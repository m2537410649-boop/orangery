"""The approved DXF's actual drawn light groups, in the ceiling sheet's coordinates."""
import json
import math
from pathlib import Path

from layout_data import digest

SCHEMA = 'cad-lights/1'
NAMES = {'main': '主灯', 'pendant': '餐桌吊灯', 'down': '射灯', 'module': '扣板照明',
         'existing': '既有设备（功能待核）', 'strip': '灯带'}


def groups(lights, kept, slots):
    by = {}
    for light in lights:
        by.setdefault((light['room'], light['kind']), []).append((light['x'], light['y']))
    for room, p in kept:
        by.setdefault((room, 'existing'), []).append(p)
    for room, p in slots:
        by.setdefault((room, 'strip'), []).append(p)
    return [{'id': f'G{i:02}', 'room': room, 'kind': kind,
             'points': sorted({tuple(map(float, p)) for p in by[room, kind]})}
            for i, (room, kind) in enumerate(sorted(by), 1)]


def save(path, source, win, records):
    Path(path).write_text(json.dumps({'schema': SCHEMA, 'sha256': digest(source),
                                      'win': list(map(float, win)), 'groups': records},
                                     ensure_ascii=False, indent=2), encoding='utf-8')


def load(path, source, win):
    d = json.loads(Path(path).read_text(encoding='utf-8'))
    if d.get('schema') != SCHEMA or d.get('sha256') != digest(source):
        raise ValueError('燈具資料不是目前這份 DXF，請重出燈具圖')
    src = d['win']
    if len(src) != 4 or any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in src):
        raise ValueError('燈具圖範圍無效')
    dx, dy = win[0] - src[0], win[1] - src[1]
    if not math.isclose(win[2] - src[2], dx, abs_tol=1) or not math.isclose(win[3] - src[3], dy, abs_tol=1):
        raise ValueError('燈具圖和開關圖的範圍不一致')
    records = {}
    ids = set()
    for g in d['groups']:
        key = g['room'], g['kind']
        if key in records or g['id'] in ids or key[1] not in NAMES or not key[0] or not g['points']:
            raise ValueError('燈具組號、用途或點位無效')
        for x, y in g['points']:
            if not all(map(math.isfinite, (x, y))) or not (src[0] <= x <= src[2] and src[1] <= y <= src[3]):
                raise ValueError(f'燈位超出來源圖框：{g["id"]}')
        ids.add(g['id'])
        records[key] = (g['id'], [(x + dx, y + dy) for x, y in g['points']])
    return records
