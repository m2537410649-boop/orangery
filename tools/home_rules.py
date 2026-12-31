"""What a room is, decided in one place: the table in 工作台/static/home-rules.js, which the front end uses as it stands.

Every module that needs to know whether a room is a bathroom, a bedroom or a balcony asks here; none keeps words of its own.
"""
from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from typing import Any, Iterable

SOURCE = Path(__file__).resolve().parents[1] / '工作台' / 'static' / 'home-rules.js'
RULES: dict[str, Any] = json.loads(re.search(r'/\*RULES\*/(.*?)/\*END\*/', SOURCE.read_text(encoding='utf-8'), re.S)[1])

SLAB_M: float = RULES['slab']

_ROOMS = [(kind, re.compile(words, re.I)) for kind, words in RULES['rooms']]
_SEPARATORS, _PUBLIC, _SERVICE = (re.compile(RULES[k]) for k in ('separators', 'public', 'service'))
_PLAIN = str.maketrans(RULES['simplified'])


def plain(name: Any) -> str:
    return str(name or '').translate(_PLAIN).strip()


def _last_word(text: str) -> str | None:
    """The word that ends last says what a room is: 主卧卫生间 is a bathroom, 客厅阳台 a balcony."""
    best, at = None, (0, 0)
    for kind, words in _ROOMS:
        for m in words.finditer(text):
            if (m.end(), m.end() - m.start()) > at:
                best, at = kind, (m.end(), m.end() - m.start())
    return best


@functools.lru_cache(maxsize=4096)
def uses(name: str) -> frozenset[str]:
    """Everything a name says the room is used for: 书房/次卧 -> study and bedroom."""
    text = plain(name)
    kinds = set() if _PUBLIC.search(text) else {k for k in map(_last_word, _SEPARATORS.split(text)) if k}
    return frozenset({'living-dining'} | kinds if {'living', 'dining'} <= kinds else kinds)


@functools.lru_cache(maxsize=4096)
def room_kind(name: str, shape: str = 'room') -> str:
    """The kind of a room from its name; `shape` ('balcony') only counts when the name says nothing. Of several uses the
    first in the table is the main one."""
    return next((k for k, _ in _ROOMS if k in uses(name)), 'balcony' if shape == 'balcony' and not is_public(name) else 'other')


def in_group(kind: str, group: str) -> bool:
    return kind in RULES['groups'][group]


def named(name: str, *kinds: str) -> bool:
    """Is a room of this name one of these kinds or groups? named('洗手间', 'gusset') -> True"""
    kind = room_kind(name or '')
    return any(kind == k or kind in RULES['groups'].get(k, ()) for k in kinds)


def is_public(name: Any) -> bool:
    """Lifts, stairs and shafts belong to the building, not to this home."""
    return bool(_PUBLIC.search(plain(name)))


def is_service(name: Any) -> bool:
    """Ledges, ducts and bay windows: part of the home, but nothing is placed there."""
    return bool(_SERVICE.search(plain(name)))


def off_limits(name: Any) -> bool:
    return is_public(name) or is_service(name)


def usual_ceiling(kind: str, hvac: str = '') -> tuple[str, float | None]:
    """The ceiling a room has until somebody chooses another one: (kind, level in m)."""
    table = RULES['ceilings']
    key = kind if kind in table else ('public-central' if hvac == 'central' else 'public') if in_group(kind, 'public') else 'other'
    return table[key][0], table[key][1]


def clearance(item: str) -> tuple[float, float]:
    """(in front, on each side): the free space a piece of furniture needs, in mm. A side marked soft is only advice."""
    zones = {z['side']: z['depth'] for z in RULES['clearances'].get(item, ()) if not z.get('soft')}
    return zones.get('front', 500), zones.get('left', 0)


def allowed_before(item: str) -> frozenset[str]:
    """Pieces that may stand in the free space in front of it: a nightstand before the end of a wardrobe."""
    return frozenset(t for z in RULES['clearances'].get(item, ()) if z['side'] == 'front' for t in z.get('allowTypes', ()))


def display_names(rooms: Iterable[tuple[Any, Any]]) -> list[str]:
    """(name, shape) of every room -> the name shown everywhere (LayoutEngine.uniqueRoomNames): rooms without a name are
    numbered, the first of several equal names keeps it, and a number never lands on a name another room really has."""
    count, bases = 0, []
    for name, shape in rooms:
        base = str(name or '').strip()
        if not base and shape == 'balcony':
            base = '阳台'
        elif not base:
            count += 1
            base = f'房间{count}'
        bases.append(base)
    reserved, used, out = set(bases), set(), []
    for base in bases:
        name, n = base, 2
        while name in used or (name != base and name in reserved):
            name, n = f'{base}-{n}' if base[-1].isdigit() else f'{base}{n}', n + 1
        used.add(name)
        out.append(name)
    return out
