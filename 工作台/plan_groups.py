"""Several plans side by side in one drawing without sheet frames: find each plan, so that it can be picked by its picture.

Titled sheets are found by tools/sheets.py. This is for what designers draw while comparing schemes: the same flat four
times in a row, no frame, no title. Pure geometry: drawn things closer than GAP_MM belong together.
"""
from __future__ import annotations

import re
from typing import Any

CELL_MM = 600.0
GAP_CELLS = 2                         # up to about 1.2 m between two drawn things of one plan (dimension rows stay with it)
MAX_PIECE_MM = 30_000.0               # a longer single line is a construction line across the whole drawing
MIN_SIDE_MM, MAX_SIDE_MM = 4_000.0, 60_000.0
MIN_PIECES = 40
MAX_GROUPS = 24
TOO_LARGE_AREA, TOO_LARGE_SIDE = 2.5e9, 65_000.0
TITLE = re.compile(r'方案|平面|布置|布局|原始|量房|拆|一层|二层|一楼|二楼|负一|1F|2F|3F', re.I)


def too_large(view: Any) -> bool:
    """More than one dwelling can cover: recognising it as a single plan would be meaningless."""
    w, h = view[2] - view[0], view[3] - view[1]
    return w * h > TOO_LARGE_AREA or max(w, h) > TOO_LARGE_SIDE


def _cells(box: Any) -> list[tuple[int, int]]:
    x0, y0, x1, y1 = (int(v // CELL_MM) for v in box)
    return [(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


def _connect(marked: set[tuple[int, int]]) -> dict[tuple[int, int], int]:
    """Number the connected areas of marked cells; cells up to GAP_CELLS apart count as connected."""
    near = [(i, j) for i in range(-GAP_CELLS, GAP_CELLS + 1) for j in range(-GAP_CELLS, GAP_CELLS + 1) if i or j]
    group: dict[tuple[int, int], int] = {}
    for start in marked:
        if start in group:
            continue
        number = len(group)
        group[start] = number
        todo = [start]
        while todo:
            x, y = todo.pop()
            for i, j in near:
                cell = (x + i, y + j)
                if cell in marked and cell not in group:
                    group[cell] = number
                    todo.append(cell)
    return group


def _reading_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Top row first, left to right inside a row."""
    lines: list[list[dict[str, Any]]] = []
    for row in sorted(rows, key=lambda r: -r['bounds'][3]):
        y0, y1 = row['bounds'][1], row['bounds'][3]
        for line in lines:
            a, b = line[0]['bounds'][1], line[0]['bounds'][3]
            if min(b, y1) - max(a, y0) > 0.5 * min(b - a, y1 - y0):
                line.append(row)
                break
        else:
            lines.append([row])
    return [row for line in lines for row in sorted(line, key=lambda r: r['bounds'][0])]


def split(entities: list[Any]) -> list[dict[str, Any]]:
    """-> [{'id': 'plan-1', 'title', 'role': 'plan', 'bounds'}], empty unless the drawing is too large for one plan."""
    drawn = [(e, b) for e in entities if (e.segs or e.arcs or e.circles) and (b := e.bbox())]
    if not drawn:
        return []
    boxes = [b for _, b in drawn]
    whole = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
    if not too_large(whole):
        return []
    pieces = [b for b in boxes if max(b[2] - b[0], b[3] - b[1]) <= MAX_PIECE_MM]
    group = _connect({cell for b in pieces for cell in _cells(b)})
    found: dict[int, list[Any]] = {}
    for b in pieces:
        found.setdefault(group[(int(b[0] // CELL_MM), int(b[1] // CELL_MM))], []).append(b)
    plans = []
    for members in found.values():
        x0, y0 = min(b[0] for b in members), min(b[1] for b in members)
        x1, y1 = max(b[2] for b in members), max(b[3] for b in members)
        sides = sorted((x1 - x0, y1 - y0))
        if len(members) >= MIN_PIECES and sides[0] >= MIN_SIDE_MM and sides[1] <= MAX_SIDE_MM:
            plans.append({'bounds': [x0 - 400, y0 - 400, x1 + 400, y1 + 400], 'pieces': len(members)})
    if len(plans) < 2:
        return []
    texts = [(e.text.strip(), e.mid or e.pts[0]) for e in entities if e.text and e.pts and len(e.text) <= 24 and TITLE.search(e.text)]
    out = []
    for n, plan in enumerate(_reading_order(sorted(plans, key=lambda p: -p['pieces'])[:MAX_GROUPS]), 1):
        x0, y0, x1, y1 = plan['bounds']
        name = next((t for t, (x, y, *_) in texts if x0 <= x <= x1 and y0 - 1500 <= y <= y1 + 1500), '')
        out.append({'id': f'plan-{n}', 'title': f'平面 {n}' + (f' · {name}' if name else ''), 'role': 'plan', 'bounds': plan['bounds']})
    return out
