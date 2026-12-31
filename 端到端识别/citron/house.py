"""What each room must do for the whole home: which bathroom is the guest one, where the washing goes, who keeps the fridge.

A room is designed on its own (`compose.py`), but a home needs exactly one fridge, one washing place and one entrance
cabinet, and those depend on the other rooms.
"""
from __future__ import annotations

import math
import re
from typing import Any, Optional, Sequence

from home_rules import RULES, off_limits

from .compose import Brief

SLEEP, LIVE = (tuple(RULES['groups'][g]) for g in ('sleeping', 'living'))
ORDER = {'kitchen': 0, 'laundry': 1, 'balcony': 1, 'living-dining': 2, 'living': 2, 'dining': 2, 'entry': 3, 'hallway': 3, 'bathroom': 4, 'storage': 6}


def _mids(zone: dict) -> list[Sequence[float]]:
    out = []
    for o in zone.get('openings') or []:
        if o.get('mid'):
            out.append(o['mid'])
        elif o.get('a') and o.get('b'):
            out.append([(o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2])
    return out


class House:
    """The rooms of one home and what has been provided so far."""

    def __init__(self, zones: Sequence[dict], placed: Sequence[dict] = ()):
        self.zones = [z for z in zones if not off_limits(z.get('name'))]
        self.have = {str(i.get('type')) for i in placed or []}
        self.dry: set[str] = set()                                       # bathrooms without a basin
        self.links = {str(z.get('name')): self._next_to(z) for z in self.zones}
        self.baths = [z for z in self.zones if z.get('category') == 'bathroom' and float(z.get('area') or 0) >= 1.6]
        self.people = 1 + sum(z.get('category') in SLEEP for z in self.zones)
        self.washing = self._washing_place()
        self.entry = next((z.get('name') for z in self.zones if z.get('entryAnchor') or any(o.get('isEntry') for o in z.get('openings') or [])), None)
        self.master = self._main_bedroom()
        live = [z for z in self.zones if z.get('category') in LIVE]
        own = any(z.get('category') == 'kitchen' for z in self.zones) or 'stove' in self.have
        self.cooking = None if own or not live else str(max(live, key=lambda z: float(z.get('area') or 0)).get('name'))      # an open kitchen

    def _next_to(self, zone: dict) -> list[dict]:
        mine = _mids(zone)
        return [z for z in self.zones if z is not zone and any(math.dist(a, b) < 380 for a in mine for b in _mids(z))]

    def order(self) -> list[dict]:
        """Rooms whose result others wait for come first: kitchen (fridge), balcony (washing), larger bathrooms (shower),
        and storage rooms last (they may stand in for what a bathroom had no room for)."""
        return sorted(self.zones, key=lambda z: (ORDER.get(z.get('category'), 5), -float(z.get('area') or 0)))

    def _main_bedroom(self) -> Optional[str]:
        """The one called so, else the one with its own bathroom, else the largest."""
        rows = [z for z in self.zones if z.get('category') in SLEEP]
        own = lambda z: any(n.get('category') == 'bathroom' and self.links[str(n.get('name'))] == [z] for n in self.links[str(z.get('name'))])
        top = max(rows, key=lambda z: (z.get('category') == 'master-bed', own(z), float(z.get('area') or 0)), default=None)
        return str(top.get('name')) if top else None

    def _closet(self, zone: dict) -> bool:
        """A storage room that belongs to a bedroom, not the porch behind the front door (which has a door to the outside)."""
        if zone.get('category') != 'storage' or float(zone.get('area') or 0) < 1.5 or zone.get('name') == self.entry:
            return False
        others = [m for n in self.zones if n is not zone for m in _mids(n)]
        near = {n.get('category') for n in self.links[str(zone.get('name'))]}
        return bool(near & set(SLEEP)) and all(any(math.dist(a, b) < 380 for b in others) for a in _mids(zone))

    def _washing_place(self) -> Optional[str]:
        """A laundry room, else the balcony that is not the living room's view, else the only balcony."""
        def rank(z: dict) -> tuple:
            open_to = {n.get('category') for n in self.links[str(z.get('name'))]}
            return (z.get('category') != 'laundry', not re.search('洗衣|家政|生活', str(z.get('name'))), bool(open_to & {'living', 'living-dining'}),
                    bool(open_to & set(SLEEP)), float(z.get('area') or 0))
        rows = [z for z in self.zones if z.get('category') in ('laundry', 'balcony') and float(z.get('area') or 0) >= 1.2]
        return str(min(rows, key=rank).get('name')) if rows else None

    def brief(self, zone: dict) -> Brief:
        name, kind = str(zone.get('name') or ''), zone.get('category')
        # a storage room opening off a bedroom is its walk-in closet, also when one passes through it to the bathroom
        closet = any(self._closet(z) for z in self.links.get(name, []))
        spare = max(self.baths, key=lambda z: float(z.get('area') or 0), default=None)
        return Brief(squat=bool(zone.get('squat')), fridge=kind in LIVE and 'fridge' not in self.have,
                     washer=kind == 'bathroom' and zone is spare and self.washing is None and 'washing machine' not in self.have,
                     laundry=name == self.washing, dressing=self._closet(zone) or (kind in SLEEP and closet), master=name == self.master,
                     kitchen=name == self.cooking, entry=name == self.entry, people=self.people, shower=kind == 'bathroom' and 'shower' not in self.have, pan='toilet' in self.have,
                     lobby=kind == 'storage' and float(zone.get('area') or 0) < 3 and any(n.get('name') in self.dry for n in self.links[name]),
                     rooms=self.zones)

    def done(self, items: Sequence[dict[str, Any]], zone: Optional[dict] = None) -> None:
        kinds = {str(i.get('type')) for i in items}
        self.have |= kinds
        if zone and zone.get('category') == 'bathroom' and 'toilet' in kinds and 'basin' not in kinds:
            self.dry.add(str(zone.get('name')))
