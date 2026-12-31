"""Room areas the designer wrote on the drawing ("面积23.3/周长20.3", "14.2㎡"): his own figures are what a quotation uses.

They often stand on a separate area sheet, while the layout sheet has the doors. Sheets of one set share the same frame,
so a note is carried over by the offset of the two frames; quote.py checks that the notes really fit before using them.
"""
from __future__ import annotations

import re
from typing import Any

NUM = r'(\d{1,3}(?:\.\d{1,3})?)'
AREA = re.compile(r'面[积積]\s*[:：=]?\s*' + NUM)
PLAIN = re.compile(r'(?<![\d.])' + NUM + r'\s*(?:㎡|m²|m2|平方米|平米)', re.I)
PERIMETER = re.compile(r'周[长長]\s*[:：=]?\s*' + NUM)
WHOLE = re.compile(r'户型|戶型|建筑|建築|套内|套內|合计|合計|总|總|共|公摊|使用面')
MAX_NOTES = 200


def _note(text: str) -> dict[str, float] | None:
    clean = re.sub(r'\\[A-Za-z][^;\\]*;|[{}]', '', text).replace('\\P', ' ')
    clean = clean.replace('\\U+00B2', '²').replace('%%178', '²').strip()
    if not clean or len(clean) > 40 or WHOLE.search(clean):
        return None
    hit = AREA.search(clean) or PLAIN.search(clean)
    if not hit or not 0.5 <= float(hit[1]) <= 500:
        return None
    around = PERIMETER.search(clean)
    return {'area': float(hit[1]), **({'perimeter': float(around[1])} if around else {})}


def _inside(entities: list[Any], win: Any) -> list[dict[str, Any]]:
    out = []
    for e in entities:
        if not e.text or not e.pts or (note := _note(e.text)) is None:
            continue
        x, y = (e.mid or e.pts[0])[:2]
        if win is None or (win[0] <= x <= win[2] and win[1] <= y <= win[3]):
            out.append({'point': [round(x, 1), round(y, 1)], **note})
    return out


def collect(entities: list[Any], scopes: list[dict[str, Any]], selection: dict[str, Any], win: Any) -> list[dict[str, Any]]:
    """Notes on the chosen sheet, or else on an area sheet of the same set."""
    own = _inside(entities, win)
    base = selection.get('bounds')
    if own or not base:
        return own[:MAX_NOTES]
    size = (base[2] - base[0], base[3] - base[1])
    for sheet in scopes:
        b = sheet.get('bounds')
        if sheet.get('role') != 'area' or not b or any(abs((b[i + 2] - b[i]) - size[i]) > 0.01 * size[i] for i in (0, 1)):
            continue
        dx, dy = base[0] - b[0], base[1] - b[1]
        notes = [{**n, 'point': [round(n['point'][0] + dx, 1), round(n['point'][1] + dy, 1)]} for n in _inside(entities, b)]
        if notes:
            return notes[:MAX_NOTES]
    return []
