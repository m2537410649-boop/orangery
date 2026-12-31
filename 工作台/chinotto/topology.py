"""Chinotto v03 — Chinese Residential MEP Circuit & Real Switch-Light Topology Planner."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import re
from typing import Any

from home_rules import named

from .geometry import ArchModel, RoomInfo


@dataclass
class LightingGroup:
    switch: dict[str, Any]
    lights: list[dict[str, Any]]
    room_name: str


@dataclass
class MepTopology:
    terminals: list[dict[str, Any]]
    power_circuits: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = field(default_factory=dict)
    data_links: list[tuple[dict[str, Any], dict[str, Any]]] = field(default_factory=list)
    lighting_source: dict[str, Any] | None = None
    lighting_groups: list[LightingGroup] = field(default_factory=list)
    orphan_lights: list[dict[str, Any]] = field(default_factory=list)
    cold_circuit: tuple[dict[str, Any], list[dict[str, Any]]] | None = None
    hot_circuit: tuple[dict[str, Any], list[dict[str, Any]]] | None = None
    control_relations: list[dict[str, Any]] = field(default_factory=list)
    circuit_meta: dict[str, dict[str, Any]] = field(default_factory=dict)


def _dist2(a: list[float], b: list[float]) -> float:
    return math.hypot(float(a[0]) - float(b[0]), float(a[1]) - float(b[1]))


def _classify_power_circuit(t: dict[str, Any], room: RoomInfo | None) -> tuple[str, str, int, str]:
    """Classify a power socket into GB-compliant residential circuit (asset_id, label, conductors, wire_spec)."""
    use = str(t.get('use') or '')
    where = room.name if room else use.split('·')[0]
    if re.search(r'冰箱', use):
        return 'EL-FR', '冰箱独立专线', 3, 'BV-3×2.5mm²'
    if re.search(r'空调', use):
        return 'EL-AC', '空调专用回路', 3, 'BV-3×4.0mm²'
    if named(where, 'kitchen') or re.search(r'烟机|灶|水槽|台面小家电|热水器|净水', use):
        return 'EL-K', '厨房大功率专线', 3, 'BV-3×4.0mm²'
    if (room and room.is_bath) or named(where, 'bathroom') or re.search(r'马桶|蹲便|镜旁', use):
        return 'EL-B', '卫浴防溅专线', 3, 'BV-3×4.0mm²'
    if named(where, 'sleeping', 'study', 'storage') or re.search(r'床头|书桌|衣柜', use):
        return 'EL-P2', '卧室书房插座回路', 3, 'BV-3×2.5mm²'
    return 'EL-P1', '客餐厅公共插座回路', 3, 'BV-3×2.5mm²'


def _order_daisy_chain(source: dict[str, Any], outlets: list[dict[str, Any]], arch: ArchModel) -> list[dict[str, Any]]:
    """Order outlets in a clean perimeter-friendly nearest-neighbor sequence starting from source."""
    if len(outlets) <= 1:
        return list(outlets)
    # Group by room first (visiting rooms in nearest-neighbor order), then nearest-neighbor inside each room
    by_room: dict[str, list[dict[str, Any]]] = {}
    for o in outlets:
        rm = arch.room_at(o['p'][0], o['p'][1])
        by_room.setdefault(rm.name if rm else '_', []).append(o)

    cur_p = list(source['p'][:2])
    ordered: list[dict[str, Any]] = []
    remaining_rooms = list(by_room.keys())
    while remaining_rooms:
        # Pick room whose closest outlet is nearest to cur_p
        best_r = min(
            remaining_rooms,
            key=lambda rn: min(_dist2(cur_p, o['p']) for o in by_room[rn]),
        )
        remaining_rooms.remove(best_r)
        pool = list(by_room[best_r])
        while pool:
            nxt = min(pool, key=lambda o: _dist2(cur_p, o['p']))
            pool.remove(nxt)
            ordered.append(nxt)
            cur_p = list(nxt['p'][:2])
    return ordered


CEILING_LIGHTS = ('chandelier', 'ceiling_light', 'downlight')
KNOCKOUT_PITCH = 0.036   # 36 mm knockout pitch on the box face (>= 2 x r + 10 mm clearance for 20 mm conduit)


def _knockouts(eq: dict[str, Any] | None, fallback_p: list[float], n: int, *, top: bool = True) -> list[list[float]]:
    """One knockout per conduit on the box face (top face by default), spread along the wall tangent and kept
    inside the box width so every riser starts on the box and never runs through it."""
    if n <= 0:
        return []
    if eq and eq.get('p'):
        cx, cy, cz = (float(v) for v in eq['p'])
        sx, sy, h = (float(v) for v in (eq.get('size') or [0.3, 0.14, 0.3]))
        ef = eq.get('facing') or [0.0, 1.0]
    else:
        cx, cy, cz = (float(v) for v in fallback_p)
        sx, sy, h, ef = 0.3, 0.3, 0.3, [0.0, 1.0]
    flen = math.hypot(float(ef[0]), float(ef[1])) or 1.0
    tx, ty = float(ef[1]) / flen, -float(ef[0]) / flen
    w = abs(tx) * sx + abs(ty) * sy          # box extent along the wall (size is given on the x / y axes)
    d_perp = abs(tx) * sy + abs(ty) * sx
    if w < 0.20 and d_perp >= 0.28:          # fallback if caller passed local [width, depth, h] on a vertical wall
        w = d_perp
    usable = max(0.0, w - 2 * 0.02)
    pitch = KNOCKOUT_PITCH if n == 1 or usable / (n - 1) >= KNOCKOUT_PITCH else usable / (n - 1)
    z = round(cz + (h / 2 + 0.01) * (1 if top else -1), 4)
    out = []
    for i in range(n):
        off = (i - (n - 1) * 0.5) * pitch
        out.append([round(cx + tx * off, 4), round(cy + ty * off, 4), z])
    return out


def build_topology(case_data: dict[str, Any], arch: ArchModel) -> MepTopology:
    """Partition circuits per Chinese residential MEP practice and build real switch->light control pairs."""
    raw_terminals = [dict(t) for t in (case_data.get('terminals') or []) if isinstance(t, dict) and t.get('p')]
    equipment = list(case_data.get('equipment') or [])
    db01 = next((e for e in equipment if e.get('id') == 'DB-01'), None)
    db_facing = (db01.get('facing') if db01 else None) or [0.0, 1.0]

    # Collect non-power sources & outlets first
    power_outlets: list[dict[str, Any]] = []
    power_fallback_src: dict[str, Any] | None = None
    data_src: dict[str, Any] | None = None
    data_outlets: list[dict[str, Any]] = []
    light_src: dict[str, Any] | None = None
    switches: list[dict[str, Any]] = []
    lights: list[dict[str, Any]] = []
    cold_src: dict[str, Any] | None = None
    cold_outlets: list[dict[str, Any]] = []
    hot_src: dict[str, Any] | None = None
    hot_outlets: list[dict[str, Any]] = []
    other_terms: list[dict[str, Any]] = []

    for t in raw_terminals:
        sys_name = t.get('system')
        role = t.get('role')
        if sys_name == 'power':
            if role == 'source':
                if power_fallback_src is None:
                    power_fallback_src = t
            elif role == 'outlet':
                power_outlets.append(t)
        elif sys_name == 'data':
            if role == 'source':
                data_src = t
            elif role == 'outlet':
                data_outlets.append(t)
        elif sys_name == 'lighting':
            if role == 'source':
                light_src = t
            elif role == 'outlet':
                if t.get('device_type') == 'switch':
                    switches.append(t)
                else:
                    lights.append(t)
        elif sys_name == 'cold':
            if role == 'source':
                cold_src = t
            elif role == 'outlet':
                cold_outlets.append(t)
        elif sys_name == 'hot':
            if role == 'source':
                hot_src = t
            elif role == 'outlet':
                hot_outlets.append(t)
        else:
            other_terms.append(t)

    # 1. Partition power outlets into GB-aligned residential breaker circuits
    grouped_power: dict[str, list[dict[str, Any]]] = {}
    circuit_meta: dict[str, dict[str, Any]] = {}
    for o in power_outlets:
        rm = arch.room_at(o['p'][0], o['p'][1])
        asset_id, label, conductors, wire_spec = _classify_power_circuit(o, rm)
        o['asset'] = asset_id
        grouped_power.setdefault(asset_id, []).append(o)
        circuit_meta[asset_id] = {
            'system': 'power',
            'label': label,
            'conductors': conductors,
            'wire_spec': wire_spec,
        }

    # Every DB-01 circuit leaves through its own knockout on the TOP face (all runs go up into the ceiling
    # plenum and drop to outlets in wall chases); River order left -> right along the wall tangent.
    db02 = next((e for e in equipment if e.get('id') == 'DB-02'), None)
    db_base_p = list(db01['p']) if (db01 and db01.get('p')) else (list(power_fallback_src['p']) if power_fallback_src else [1.0, 1.0, 1.75])
    ef_len = math.hypot(float(db_facing[0]), float(db_facing[1])) or 1.0
    r_tx, r_ty = float(db_facing[1]) / ef_len, -float(db_facing[0]) / ef_len

    def _river_key_for_outlets(outs: list[dict[str, Any]]) -> float:
        if not outs:
            return 0.0
        return sum((float(o['p'][0]) - db_base_p[0]) * r_tx + (float(o['p'][1]) - db_base_p[1]) * r_ty for o in outs) / len(outs)

    circuit_ids = sorted(grouped_power, key=lambda cid: _river_key_for_outlets(grouped_power[cid]))
    has_lighting = bool(lights or switches)
    slots = _knockouts(db01, db_base_p, len(circuit_ids) + (1 if has_lighting else 0))

    power_circuits: dict[str, tuple[dict[str, Any], list[dict[str, Any]]]] = {}
    final_terminals: list[dict[str, Any]] = []
    for idx, cid in enumerate(circuit_ids):
        meta = circuit_meta[cid]
        src_t = {
            'id': f'{cid}-箱',
            'asset': cid,
            'system': 'power',
            'role': 'source',
            'fixture': 'DB-01',
            'p': slots[idx],
            'facing': list(db_facing),
            'conductors': meta['conductors'],
            'use': f"{meta['label']}（{meta['wire_spec']}）",
            'basis': f"Chinotto v03 配电箱顶面敲落孔出线：{meta['label']}（{meta['wire_spec']}）",
        }
        ordered = _order_daisy_chain(src_t, grouped_power[cid], arch)
        power_circuits[cid] = (src_t, ordered)
        final_terminals.append(src_t)
        final_terminals.extend(ordered)

    # 2. Data: star topology, one knockout (own source terminal) per CAT6 conduit on DB-02's top face
    data_links: list[tuple[dict[str, Any], dict[str, Any]]] = []
    if data_outlets:
        d_eq = db02 or (data_src and {'p': data_src['p'], 'size': [0.3, 0.12, 0.36], 'facing': data_src.get('facing') or db_facing})
        ef = (d_eq or {}).get('facing') or db_facing
        dlen = math.hypot(float(ef[0]), float(ef[1])) or 1.0
        dr_tx, dr_ty = float(ef[1]) / dlen, -float(ef[0]) / dlen
        base = (d_eq or {}).get('p') or db_base_p
        ordered_data = sorted(data_outlets, key=lambda o: (float(o['p'][0]) - float(base[0])) * dr_tx + (float(o['p'][1]) - float(base[1])) * dr_ty)
        d_slots = _knockouts(d_eq, list(base), len(ordered_data))
        circuit_meta['DT-01'] = {'system': 'data', 'label': '千兆弱电星型', 'conductors': 1, 'wire_spec': 'CAT6-UTP'}
        for i, (o, kp) in enumerate(zip(ordered_data, d_slots), start=1):
            o['asset'] = 'DT-01'
            src_i = {
                'id': f'DT-01-箱-{i:02d}',
                'asset': 'DT-01',
                'system': 'data',
                'role': 'source',
                'fixture': 'DB-02',
                'p': kp,
                'facing': list(ef),
                'conductors': 1,
                'use': f"弱电箱敲落孔 {i}（超六类网线）",
                'basis': 'Chinotto v03 弱电箱顶面独立敲落孔，星型一管一线',
            }
            data_links.append((src_i, o))
            final_terminals.append(src_i)
            final_terminals.append(o)

    # 3. Lighting: REAL Switch -> Light control pairing per room!
    lighting_groups: list[LightingGroup] = []
    orphan_lights: list[dict[str, Any]] = []
    control_relations: list[dict[str, Any]] = []
    if lights or switches:
        lt_slot = slots[-1]
        if light_src is None:
            light_src = {
                'id': 'LT-01-箱',
                'asset': 'LT-01',
                'system': 'lighting',
                'role': 'source',
                'fixture': 'DB-01',
                'p': lt_slot,
                'facing': list(db_facing),
                'conductors': 2,
                'use': '照明独立回路（BV-2×1.5mm²）',
                'basis': 'Chinotto 照明独立顶面回路：配电箱 → 房间开关 → 受控灯具',
            }
        else:
            light_src['p'] = lt_slot
            light_src['fixture'] = 'DB-01'
            light_src['conductors'] = 2
        circuit_meta['LT-01'] = {'system': 'lighting', 'label': '全屋照明回路', 'conductors': 2, 'wire_spec': 'BV-2×1.5mm²'}
        final_terminals.append(light_src)

        sw_by_room: dict[str, list[dict[str, Any]]] = {}
        for sw in switches:
            rm = arch.room_at(sw['p'][0], sw['p'][1])
            rname = rm.name if rm else '_'
            sw_by_room.setdefault(rname, []).append(sw)
            final_terminals.append(sw)

        assigned_by_sw: dict[str, list[dict[str, Any]]] = {sw['id']: [] for sw in switches}
        for lt in lights:
            final_terminals.append(lt)
            rm = arch.room_at(lt['p'][0], lt['p'][1])
            # A ceiling-mounted lamp sits on its room's ceiling board: the last drop may legally pass that board.
            if lt.get('device_type') in CEILING_LIGHTS and rm is not None and rm.has_ceiling:
                lt['fixture'] = rm.name
            rname = rm.name if rm else '_'
            candidates = sw_by_room.get(rname) or []
            if candidates:
                best_sw = min(candidates, key=lambda sw: _dist2(lt['p'], sw['p']))
                assigned_by_sw[best_sw['id']].append(lt)
            elif switches:
                # Balcony / corridor without dedicated switch -> controlled by nearest adjacent switch
                best_sw = min(switches, key=lambda sw: _dist2(lt['p'], sw['p']))
                assigned_by_sw[best_sw['id']].append(lt)
            else:
                orphan_lights.append(lt)

        for sw in switches:
            rm = arch.room_at(sw['p'][0], sw['p'][1])
            rname = rm.name if rm else ''
            ctrl_lights = assigned_by_sw.get(sw['id']) or []
            lighting_groups.append(LightingGroup(switch=sw, lights=ctrl_lights, room_name=rname))
            control_relations.append({
                'switch': sw['id'],
                'room': rname,
                'lights': [lt['id'] for lt in ctrl_lights],
            })

    # 4. Water circuits (CW / HW)
    cold_circuit = None
    if cold_src and cold_outlets:
        ordered_c = _order_daisy_chain(cold_src, cold_outlets, arch)
        cold_circuit = (cold_src, ordered_c)
        final_terminals.append(cold_src)
        final_terminals.extend(ordered_c)
    else:
        if cold_src:
            final_terminals.append(cold_src)
        final_terminals.extend(cold_outlets)

    hot_circuit = None
    if hot_src and hot_outlets:
        ordered_h = _order_daisy_chain(hot_src, hot_outlets, arch)
        hot_circuit = (hot_src, ordered_h)
        final_terminals.append(hot_src)
        final_terminals.extend(ordered_h)
    else:
        if hot_src:
            final_terminals.append(hot_src)
        final_terminals.extend(hot_outlets)

    final_terminals.extend(other_terms)

    return MepTopology(
        terminals=final_terminals,
        power_circuits=power_circuits,
        data_links=data_links,
        lighting_source=light_src,
        lighting_groups=lighting_groups,
        orphan_lights=orphan_lights,
        cold_circuit=cold_circuit,
        hot_circuit=hot_circuit,
        control_relations=control_relations,
        circuit_meta=circuit_meta,
    )
