"""Chinotto v03 大规模多户型压力测试（10 套修正集真值 + RPLAN 中国住宅 + ResPlan 户型）。

用法：
    .venv/bin/python 工作台/chinotto/bench/stress_test.py --source truth
    .venv/bin/python 工作台/chinotto/bench/stress_test.py --source rplan --n 60
    .venv/bin/python 工作台/chinotto/bench/stress_test.py --source resplan --n 40
    .venv/bin/python 工作台/chinotto/bench/stress_test.py --source all --rplan-n 60 --resplan-n 40
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import math
from pathlib import Path
import random
import re
import sys
import time
import traceback
import zipfile

from PIL import Image
import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parents[3]
WORKBENCH = ROOT / '工作台'
AI_DIR = ROOT / '端到端识别'
OUT_DIR = Path(__file__).resolve().parent / 'out'
FAIL_DIR = OUT_DIR / 'stress_failures'

sys.path.insert(0, str(WORKBENCH))
sys.path.insert(0, str(AI_DIR))

from chinotto import solve_case  # noqa: E402
from clementine.rplan_cn_loader import parse_rplan_cn_image  # noqa: E402
from clementine.taxonomy import ROOM_CLASSES, ROOM_CLASS_ZH  # noqa: E402


def _poly_area_signed(ring: list[list[float]]) -> float:
    a = 0.0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        a += x1 * y2 - x2 * y1
    return 0.5 * a


def _ensure_ccw(ring: list[list[float]]) -> list[list[float]]:
    if len(ring) >= 3 and _poly_area_signed(ring) < 0:
        ring = list(reversed(ring))
    return [[round(float(x), 4), round(float(y), 4)] for x, y in ring]


def _poly_to_ring(poly: Polygon) -> list[list[float]]:
    coords = list(poly.exterior.coords)
    if len(coords) > 1 and coords[0] == coords[-1]:
        coords = coords[:-1]
    return _ensure_ccw([[c[0], c[1]] for c in coords])


def _inward_edge_candidates(poly: Polygon, windows: list[dict], min_len: float = 0.70):
    """Return room wall segments with inward unit normal that do not overlap windows."""
    coords = list(poly.exterior.coords)
    win_lines = [LineString([w['a'], w['b']]).buffer(0.25) for w in windows]
    cands = []
    for a, b in zip(coords, coords[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        if L < min_len:
            continue
        mx, my = (a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5
        nx, ny = -dy / L, dx / L
        if not poly.contains(Point(mx + nx * 0.08, my + ny * 0.08)):
            nx, ny = -nx, -ny
        if not poly.contains(Point(mx + nx * 0.05, my + ny * 0.05)):
            continue
        seg = LineString([a, b])
        # Compute how much of seg is covered by windows
        win_cov = sum(seg.intersection(wl).length for wl in win_lines if seg.intersects(wl))
        if win_cov > L * 0.45:
            continue
        cands.append({
            'a': [round(a[0], 4), round(a[1], 4)],
            'b': [round(b[0], 4), round(b[1], 4)],
            'L': L,
            'nx': round(nx, 4),
            'ny': round(ny, 4),
        })
    cands.sort(key=lambda c: -c['L'])
    return cands


def _pt_on_edge(edge: dict, frac: float, inset: float = 0.025) -> list[float]:
    ax, ay = edge['a']
    bx, by = edge['b']
    x = ax + (bx - ax) * frac + edge['nx'] * inset
    y = ay + (by - ay) * frac + edge['ny'] * inset
    return [round(x, 4), round(y, 4)]


def _shift_edge(edge: dict, inset: float = 0.025) -> list[list[float]]:
    ax, ay = edge['a']
    bx, by = edge['b']
    nx, ny = edge['nx'], edge['ny']
    return [
        [round(ax + nx * inset, 4), round(ay + ny * inset, 4)],
        [round(bx + nx * inset, 4), round(by + ny * inset, 4)],
    ]


def synthesize_mep_case(
    *,
    case_id: str,
    name: str,
    room_items: list[dict],   # [{'name': str, 'role': 'living'|'kitchen'|'bathroom'|'bedroom'|'balcony'|'hall', 'poly': Polygon}]
    wall_segs: list[list[float]],
    wall_solids: list[dict],
    windows: list[dict],
    beams: list[dict],
    columns: list[dict] | None = None,
    wall_h: float = 2.95,
    bath_drop: float = 0.25,
) -> dict:
    """Build a realistic `construction-case/1` with full 5-system MEP terminals, ceilings, slabs, beams."""
    # Translate everything so min x,y = (0, 0)
    all_x, all_y = [], []
    for rm in room_items:
        bx0, by0, bx1, by1 = rm['poly'].bounds
        all_x.extend([bx0, bx1])
        all_y.extend([by0, by1])
    for s in wall_segs:
        all_x.extend([s[0], s[2]])
        all_y.extend([s[1], s[3]])
    ox, oy = min(all_x), min(all_y)

    def tx_pt(x: float, y: float) -> list[float]:
        return [round(x - ox, 4), round(y - oy, 4)]

    def tx_poly(poly: Polygon) -> Polygon:
        from shapely.affinity import translate
        return translate(poly, xoff=-ox, yoff=-oy)

    rooms_t = []
    used_names: dict[str, int] = {}
    for rm in room_items:
        p = tx_poly(rm['poly'])
        if not p.is_valid:
            p = p.buffer(0)
        if p.geom_type == 'MultiPolygon':
            p = max(p.geoms, key=lambda g: g.area)
        if p.geom_type != 'Polygon' or p.area < 0.8:
            continue
        base = rm['name']
        cnt = used_names.get(base, 0) + 1
        used_names[base] = cnt
        rname = base if cnt == 1 else f'{base}{cnt}'
        rooms_t.append({'name': rname, 'role': rm['role'], 'poly': p})

    if not rooms_t:
        raise ValueError('无有效闭合房间')

    walls_t = [[round(s[0] - ox, 4), round(s[1] - oy, 4), round(s[2] - ox, 4), round(s[3] - oy, 4)] for s in wall_segs]
    solids_t = [{'poly': _ensure_ccw([tx_pt(p[0], p[1]) for p in ws['poly']]), 'kind': ws.get('kind', 'wall-partition')}
                for ws in wall_solids if len(ws.get('poly') or []) >= 3]
    wins_t = []
    for w in windows:
        wins_t.append({
            'kind': 'window',
            'a': tx_pt(w['a'][0], w['a'][1]),
            'b': tx_pt(w['b'][0], w['b'][1]),
            'thick': float(w.get('thick') or 0.24),
            'sill': float(w.get('sill') or 0.9),
            'head': float(w.get('head') or 2.38),
        })
    beams_t = []
    for idx, b in enumerate(beams, 1):
        beams_t.append({
            'id': b.get('id') or f'beam-{idx}',
            'poly': _ensure_ccw([tx_pt(p[0], p[1]) for p in b['poly']]),
            'top': round(wall_h, 3),
            'bottom': round(float(b.get('bottom') or (wall_h - 0.28)), 3),
            'height_confirmed': False,
        })
    cols_t = []
    for idx, c in enumerate(columns or [], 1):
        cols_t.append({
            'id': c.get('id') or f'col-{idx}',
            'poly': _ensure_ccw([tx_pt(p[0], p[1]) for p in c['poly']]),
        })

    # If source dataset had no beams, synthesize 1 realistic cross-beam in the largest living room
    if not beams_t:
        livs = [r for r in rooms_t if r['role'] == 'living'] or sorted(rooms_t, key=lambda r: -r['poly'].area)
        big = livs[0]['poly']
        x0, y0, x1, y1 = big.bounds
        if (x1 - x0) >= 3.2 and (y1 - y0) >= 2.6:
            if (x1 - x0) >= (y1 - y0):
                bx = (x0 + x1) * 0.5
                bpoly = Polygon([[bx - 0.12, y0], [bx + 0.12, y0], [bx + 0.12, y1], [bx - 0.12, y1]]).intersection(big)
            else:
                by = (y0 + y1) * 0.5
                bpoly = Polygon([[x0, by - 0.12], [x1, by - 0.12], [x1, by + 0.12], [x0, by + 0.12]]).intersection(big)
            if bpoly.geom_type == 'MultiPolygon':
                bpoly = max(bpoly.geoms, key=lambda g: g.area)
            if bpoly.geom_type == 'Polygon' and bpoly.area > 0.2:
                beams_t.append({
                    'id': 'beam-synth-1',
                    'poly': _poly_to_ring(bpoly),
                    'top': round(wall_h, 3),
                    'bottom': round(wall_h - 0.28, 3),
                    'height_confirmed': False,
                })

    # Build rooms, slabs, floors, ceilings
    rooms_out, slabs_out, floors_out, ceilings_out = [], [], [], []
    for rm in rooms_t:
        ring = _poly_to_ring(rm['poly'])
        rp = rm['poly'].representative_point()
        seed = [round(rp.x, 4), round(rp.y, 4)]
        is_bath = rm['role'] == 'bathroom'
        is_kit = rm['role'] == 'kitchen'
        is_bal = rm['role'] == 'balcony'
        slab_z = round(wall_h - bath_drop, 3) if is_bath else round(wall_h, 3)
        rooms_out.append({'name': rm['name'], 'poly': ring, 'seed': seed, 'S': round(rm['poly'].area, 3)})
        slabs_out.append({'name': rm['name'], 'poly': ring, 'slab': slab_z, 'height_confirmed': False})
        floors_out.append({
            'name': rm['name'],
            'poly': ring,
            'finish': 0.0,
            'structure_top': round(-bath_drop, 3) if is_bath else -0.05,
        })
        if is_bal:
            ceilings_out.append({'name': rm['name'], 'kind': 'open', 'level': None, 'slab': slab_z, 'poly': ring, 'holes': []})
        else:
            lvl = 2.35 if is_bath else (2.40 if is_kit else (2.46 if rm['role'] in ('living', 'hall') else 2.50))
            lvl = round(min(lvl, slab_z - 0.14), 3)
            ceilings_out.append({'name': rm['name'], 'kind': 'full', 'level': lvl, 'slab': slab_z, 'poly': ring, 'holes': []})

    active_ceils = [c['level'] for c in ceilings_out if c['level'] is not None]
    max_ceil = max(active_ceils) if active_ceils else round(wall_h - 0.45, 3)
    bath_slab = round(wall_h - bath_drop, 3)
    z_cold = round(min(max_ceil + 0.045, bath_slab - 0.145), 3)
    z_hot = round(min(z_cold + 0.050, bath_slab - 0.095), 3)
    z_data = round(z_hot + 0.055, 3)
    z_power = round(z_data + 0.055, 3)
    z_power_b = round(min(wall_h - 0.11, z_power + 0.05), 3)
    z_light = round(wall_h - 0.065, 3)
    z_light_low = round(min(bath_slab - 0.050, max(max_ceil + 0.085, z_hot + 0.045)), 3)
    z_light_wall = round(max(max_ceil + 0.038, z_light_low - 0.042), 3)
    layers = {
        'cold': z_cold, 'hot': z_hot, 'data': z_data, 'power': z_power, 'power_b': z_power_b,
        'lighting': z_light, 'lighting_low': z_light_low, 'lighting_wall_low': z_light_wall,
    }

    # Find entry/living room for DB-01 / DB-02 / W-IN
    entry_rm = next((r for r in rooms_t if r['role'] == 'hall'), None) \
        or next((r for r in rooms_t if r['role'] == 'living'), None) \
        or max(rooms_t, key=lambda r: r['poly'].area)
    entry_edges = _inward_edge_candidates(entry_rm['poly'], wins_t, min_len=0.80)
    if not entry_edges:
        entry_edges = _inward_edge_candidates(entry_rm['poly'], [], min_len=0.40)
    if not entry_edges:
        raise ValueError('找不到可放配电箱的墙边')
    db_edge = entry_edges[0]

    def _edge_tangent(edge):
        dx = edge['b'][0] - edge['a'][0]
        dy = edge['b'][1] - edge['a'][1]
        L = max(1e-6, math.hypot(dx, dy))
        return dx / L, dy / L

    def _wall_box_size(along_w: float, depth_n: float, h_z: float, edge: dict) -> list[float]:
        horiz = abs(edge['b'][0] - edge['a'][0]) >= abs(edge['b'][1] - edge['a'][1])
        return [along_w, depth_n, h_z] if horiz else [depth_n, along_w, h_z]

    tx, ty = _edge_tangent(db_edge)
    nx, ny = db_edge['nx'], db_edge['ny']
    # Place DB-01 / DB-02 slightly embedded on wall face (-0.015m) like real recessed boxes so risers sit in wall chase
    db_base = _pt_on_edge(db_edge, 0.45, inset=-0.015)
    db2_base = [round(db_base[0] + tx * 0.44, 4), round(db_base[1] + ty * 0.44, 4)]
    win_base = [round(db_base[0] - tx * 0.42, 4), round(db_base[1] - ty * 0.42, 4)]
    if db_edge['L'] < 1.2:
        db2_base = _pt_on_edge(db_edge, 0.78, inset=-0.015)
        win_base = _pt_on_edge(db_edge, 0.18, inset=0.04)

    equipment = [
        {'id': 'DB-01', 'name': '强电箱', 'p': [db_base[0], db_base[1], 1.75], 'size': _wall_box_size(0.38, 0.14, 0.28, db_edge), 'system': 'power', 'facing': [nx, ny]},
        {'id': 'DB-02', 'name': '弱电箱', 'p': [db2_base[0], db2_base[1], 0.50], 'size': _wall_box_size(0.30, 0.12, 0.36, db_edge), 'system': 'data', 'facing': [nx, ny]},
    ]
    terminals = [
        {'id': 'W-IN', 'asset': 'CW', 'system': 'cold', 'role': 'source', 'p': [win_base[0], win_base[1], z_cold], 'use': '入户总进水', 'facing': [nx, ny]},
        {'id': 'DT-01-箱', 'asset': 'DT-01', 'system': 'data', 'role': 'source', 'p': [db2_base[0], db2_base[1], 0.70], 'use': '弱电箱出线', 'fixture': 'DB-02', 'facing': [nx, ny], 'conductors': 1},
        {'id': 'LT-01-箱', 'asset': 'LT-01', 'system': 'lighting', 'role': 'source', 'p': [round(db_base[0] - tx * 0.14, 4), round(db_base[1] - ty * 0.14, 4), 1.90], 'use': '照明出线', 'fixture': 'DB-01', 'facing': [nx, ny], 'conductors': 2},
    ]
    for ci, asset in enumerate(('EL-01', 'EL-02', 'EL-03')):
        off = (ci - 1) * 0.10
        terminals.append({
            'id': f'{asset}-箱', 'asset': asset, 'system': 'power', 'role': 'source',
            'p': [round(db_base[0] + tx * off, 4), round(db_base[1] + ty * off, 4), 1.90],
            'use': f'{asset} 强电出线', 'fixture': 'DB-01', 'facing': [nx, ny], 'conductors': 3,
        })

    # Place water heater in kitchen (or bathroom / largest room fallback)
    kit_rm = next((r for r in rooms_t if r['role'] == 'kitchen'), None) \
        or next((r for r in rooms_t if r['role'] == 'bathroom'), None) \
        or entry_rm
    kit_edges = _inward_edge_candidates(kit_rm['poly'], wins_t, min_len=0.70) or _inward_edge_candidates(kit_rm['poly'], [], min_len=0.40)
    if kit_edges:
        ke = kit_edges[0]
        ktx, kty = _edge_tangent(ke)
        knx, kny = ke['nx'], ke['ny']
        wh_p = _pt_on_edge(ke, 0.35, inset=0.03)
        kwl = _shift_edge(ke, inset=0.03)
        equipment.append({'id': 'WH-01', 'name': '燃气热水器', 'p': [wh_p[0], wh_p[1], 1.85], 'size': _wall_box_size(0.35, 0.18, 0.60, ke), 'system': 'hot', 'facing': [knx, kny]})
        terminals.append({'id': 'WH-H', 'asset': 'HW', 'system': 'hot', 'role': 'source', 'p': [round(wh_p[0] + ktx * 0.075, 4), round(wh_p[1] + kty * 0.075, 4), 1.40], 'use': '热水器出水', 'fixture': 'WH-01', 'facing': [knx, kny], 'wall_line': kwl})
        terminals.append({'id': 'CW-WH', 'asset': 'CW', 'system': 'cold', 'role': 'outlet', 'p': [round(wh_p[0] - ktx * 0.075, 4), round(wh_p[1] - kty * 0.075, 4), 1.40], 'use': '热水器冷水', 'fixture': 'WH-01', 'facing': [knx, kny], 'wall_line': kwl})
        terminals.append({'id': 'EL-WH', 'asset': 'EL-01', 'system': 'power', 'role': 'outlet', 'p': [round(wh_p[0] + ktx * 0.25, 4), round(wh_p[1] + kty * 0.25, 4), 1.36], 'use': '热水器插座', 'fixture': 'WH-01', 'facing': [knx, kny], 'wall_line': kwl, 'device_type': 'socket'})

    # Per-room terminals (water, power, data, lighting + switch)
    cw_i = hw_i = el_i = dt_i = lt_i = sw_i = st_i = 0
    explicit_pipes = []
    ceil_polys = [Polygon(c['poly']) for c in ceilings_out if c['kind'] != 'open']
    ceil_map = {c['name']: c for c in ceilings_out}

    for rm in rooms_t:
        rname = rm['name']
        role = rm['role']
        poly = rm['poly']
        edges = _inward_edge_candidates(poly, wins_t, min_len=0.65) or _inward_edge_candidates(poly, [], min_len=0.35)
        cinfo = ceil_map[rname]
        has_ceil = cinfo['kind'] != 'open' and cinfo['level'] is not None
        surf_z = float(cinfo['level']) if has_ceil else wall_h

        # Ceiling light at representative point
        lt_i += 1
        rp = poly.representative_point()
        terminals.append({
            'id': f'LT-{lt_i:02d}', 'asset': 'LT-01', 'system': 'lighting', 'role': 'outlet',
            'p': [round(rp.x, 4), round(rp.y, 4), round(surf_z + 0.025 if has_ceil else surf_z - 0.025, 4)],
            'use': f'{rname}·主灯', 'device_type': 'chandelier' if role == 'living' else 'ceiling_light',
            'mount': {'level': surf_z, 'has_ceiling': has_ceil},
        })

        if not edges:
            continue

        # Switch embedded into wall (outside ceiling polygons)
        sw_edge = edges[-1]
        sw_xy = _pt_on_edge(sw_edge, 0.25, inset=-0.038)
        # Ensure outside all ceilings if possible
        if any(cp.contains(Point(sw_xy)) for cp in ceil_polys):
            sw_xy = _pt_on_edge(sw_edge, 0.25, inset=-0.065)
        sw_i += 1
        terminals.append({
            'id': f'SW-{sw_i:02d}', 'asset': 'LT-01', 'system': 'lighting', 'role': 'outlet',
            'p': [sw_xy[0], sw_xy[1], 1.30], 'use': f'{rname}·开关',
            'facing': [sw_edge['nx'], sw_edge['ny']],
            'wall_line': _shift_edge(sw_edge, inset=-0.038),
            'device_type': 'switch',
        })

        if role == 'kitchen':
            e = edges[0]
            etx, ety = _edge_tangent(e)
            sink_p = _pt_on_edge(e, 0.68, inset=0.03)
            ewl = _shift_edge(e, inset=0.03)
            cw_i += 1; hw_i += 1; el_i += 1
            terminals.append({'id': f'CW-{cw_i:02d}', 'asset': 'CW', 'system': 'cold', 'role': 'outlet', 'p': [round(sink_p[0] + etx * 0.075, 4), round(sink_p[1] + ety * 0.075, 4), 0.40], 'use': f'{rname}·水槽冷水', 'facing': [e['nx'], e['ny']], 'wall_line': ewl})
            terminals.append({'id': f'HW-{hw_i:02d}', 'asset': 'HW', 'system': 'hot', 'role': 'outlet', 'p': [round(sink_p[0] - etx * 0.075, 4), round(sink_p[1] - ety * 0.075, 4), 0.40], 'use': f'{rname}·水槽热水', 'facing': [e['nx'], e['ny']], 'wall_line': ewl})
            terminals.append({'id': f'EL-{el_i:02d}', 'asset': 'EL-01', 'system': 'power', 'role': 'outlet', 'p': [sink_p[0], sink_p[1], 1.25], 'use': f'{rname}·台面插座', 'facing': [e['nx'], e['ny']], 'wall_line': ewl, 'device_type': 'socket'})
            # Kitchen drain riser + matching top/bottom stack terminals
            st_i += 1
            rp_r = _pt_on_edge(e, 0.88, inset=0.10)
            st_top = round(wall_h - 0.10, 3)
            explicit_pipes.append({
                'id': f'ST-{st_i:02d}-STACK', 'asset': f'ST-{st_i:02d}', 'system': 'drain', 'profile': 'pvc75',
                'points': [[rp_r[0], rp_r[1], st_top], [rp_r[0], rp_r[1], -0.12]],
                'outer_mm': 75, 'insulation_mm': 0, 'flow': True, 'min_slope': 0.01, 'scope': 'existing',
            })
            terminals.append({'id': f'ST-{st_i:02d}-顶', 'asset': f'ST-{st_i:02d}', 'system': 'drain', 'role': 'outlet', 'p': [rp_r[0], rp_r[1], st_top], 'use': f'{rname}·立管顶'})
            terminals.append({'id': f'ST-{st_i:02d}-立管', 'asset': f'ST-{st_i:02d}', 'system': 'drain', 'role': 'sink', 'p': [rp_r[0], rp_r[1], -0.12], 'use': f'{rname}·排水立管'})

        elif role == 'bathroom':
            e = edges[0]
            etx, ety = _edge_tangent(e)
            ewl = _shift_edge(e, inset=0.03)
            bas_p = _pt_on_edge(e, 0.35, inset=0.03)
            cw_i += 1; hw_i += 1; el_i += 1
            terminals.append({'id': f'CW-{cw_i:02d}', 'asset': 'CW', 'system': 'cold', 'role': 'outlet', 'p': [round(bas_p[0] + etx * 0.075, 4), round(bas_p[1] + ety * 0.075, 4), 0.50], 'use': f'{rname}·台盆冷水', 'facing': [e['nx'], e['ny']], 'wall_line': ewl})
            terminals.append({'id': f'HW-{hw_i:02d}', 'asset': 'HW', 'system': 'hot', 'role': 'outlet', 'p': [round(bas_p[0] - etx * 0.075, 4), round(bas_p[1] - ety * 0.075, 4), 0.50], 'use': f'{rname}·台盆热水', 'facing': [e['nx'], e['ny']], 'wall_line': ewl})
            terminals.append({'id': f'EL-{el_i:02d}', 'asset': 'EL-01', 'system': 'power', 'role': 'outlet', 'p': [bas_p[0], bas_p[1], 1.25], 'use': f'{rname}·防溅插座', 'facing': [e['nx'], e['ny']], 'wall_line': ewl, 'device_type': 'socket'})
            e2 = edges[1] if len(edges) > 1 else e
            sh_p = _pt_on_edge(e2, 0.65, inset=0.03)
            e2tx, e2ty = _edge_tangent(e2)
            e2wl = _shift_edge(e2, inset=0.03)
            cw_i += 1; hw_i += 1
            terminals.append({'id': f'CW-{cw_i:02d}', 'asset': 'CW', 'system': 'cold', 'role': 'outlet', 'p': [round(sh_p[0] + e2tx * 0.075, 4), round(sh_p[1] + e2ty * 0.075, 4), 1.05], 'use': f'{rname}·花洒冷水', 'facing': [e2['nx'], e2['ny']], 'wall_line': e2wl})
            terminals.append({'id': f'HW-{hw_i:02d}', 'asset': 'HW', 'system': 'hot', 'role': 'outlet', 'p': [round(sh_p[0] - e2tx * 0.075, 4), round(sh_p[1] - e2ty * 0.075, 4), 1.05], 'use': f'{rname}·花洒热水', 'facing': [e2['nx'], e2['ny']], 'wall_line': e2wl})
            # Toilet cold
            cw_i += 1
            tl_p = _pt_on_edge(e, 0.72, inset=0.03)
            terminals.append({'id': f'CW-{cw_i:02d}', 'asset': 'CW', 'system': 'cold', 'role': 'outlet', 'p': [tl_p[0], tl_p[1], 0.25], 'use': f'{rname}·马桶角阀', 'facing': [e['nx'], e['ny']], 'wall_line': ewl})
            # Bath drain riser + matching top/bottom stack terminals
            st_i += 1
            rp_r = _pt_on_edge(e, 0.88, inset=0.10)
            st_top = round(wall_h - bath_drop - 0.08, 3)
            explicit_pipes.append({
                'id': f'ST-{st_i:02d}-STACK', 'asset': f'ST-{st_i:02d}', 'system': 'drain', 'profile': 'pvc110',
                'points': [[rp_r[0], rp_r[1], st_top], [rp_r[0], rp_r[1], -0.18]],
                'outer_mm': 110, 'insulation_mm': 0, 'flow': True, 'min_slope': 0.01, 'scope': 'existing',
            })
            terminals.append({'id': f'ST-{st_i:02d}-顶', 'asset': f'ST-{st_i:02d}', 'system': 'drain', 'role': 'outlet', 'p': [rp_r[0], rp_r[1], st_top], 'use': f'{rname}·立管顶'})
            terminals.append({'id': f'ST-{st_i:02d}-立管', 'asset': f'ST-{st_i:02d}', 'system': 'drain', 'role': 'sink', 'p': [rp_r[0], rp_r[1], -0.18], 'use': f'{rname}·排水立管'})

        elif role == 'balcony':
            e = edges[0]
            ewl = _shift_edge(e, inset=0.03)
            wm_p = _pt_on_edge(e, 0.50, inset=0.03)
            cw_i += 1; el_i += 1
            terminals.append({'id': f'CW-{cw_i:02d}', 'asset': 'CW', 'system': 'cold', 'role': 'outlet', 'p': [wm_p[0], wm_p[1], 1.10], 'use': f'{rname}·洗衣机水口', 'facing': [e['nx'], e['ny']], 'wall_line': ewl})
            terminals.append({'id': f'EL-{el_i:02d}', 'asset': 'EL-02', 'system': 'power', 'role': 'outlet', 'p': [wm_p[0], wm_p[1], 1.25], 'use': f'{rname}·洗衣机插座', 'facing': [e['nx'], e['ny']], 'wall_line': ewl, 'device_type': 'socket'})

        else:  # living / bedroom / hall
            e = edges[0]
            ewl = _shift_edge(e, inset=0.03)
            p1 = _pt_on_edge(e, 0.45, inset=0.03)
            el_i += 1
            terminals.append({'id': f'EL-{el_i:02d}', 'asset': 'EL-02', 'system': 'power', 'role': 'outlet', 'p': [p1[0], p1[1], 0.35], 'use': f'{rname}·普通插座', 'facing': [e['nx'], e['ny']], 'wall_line': ewl, 'device_type': 'socket'})
            if role in ('living', 'bedroom'):
                dt_i += 1
                p_dt = _pt_on_edge(e, 0.60, inset=0.03)
                terminals.append({'id': f'DT-{dt_i:02d}', 'asset': 'DT-01', 'system': 'data', 'role': 'outlet', 'p': [p_dt[0], p_dt[1], 0.45], 'use': f'{rname}·网线口', 'facing': [e['nx'], e['ny']], 'wall_line': ewl, 'device_type': 'network'})
                e_ac = edges[1] if len(edges) > 1 else e
                p_ac = _pt_on_edge(e_ac, 0.55, inset=0.03)
                el_i += 1
                terminals.append({'id': f'EL-{el_i:02d}', 'asset': 'EL-03', 'system': 'power', 'role': 'outlet', 'p': [p_ac[0], p_ac[1], 2.15], 'use': f'{rname}·空调插座', 'facing': [e_ac['nx'], e_ac['ny']], 'wall_line': _shift_edge(e_ac, inset=0.03), 'device_type': 'socket'})

    has_hot_out = any(t['system'] == 'hot' and t['role'] == 'outlet' for t in terminals)
    has_cold_out = any(t['system'] == 'cold' and t['role'] == 'outlet' for t in terminals)
    services = ['power', 'lighting']
    if any(t['system'] == 'data' and t['role'] == 'outlet' for t in terminals):
        services.append('data')
    if has_cold_out:
        services.append('cold')
    if has_hot_out:
        services.append('hot')

    return {
        'schema': 'construction-case/1',
        'units': 'm',
        'id': case_id,
        'name': name,
        'source_kind': 'real_plan',
        'wall_h': wall_h,
        'walls': walls_t,
        'wall_solids': solids_t,
        'windows': wins_t,
        'layout_doors': [],
        'rooms': rooms_out,
        'openings': [],
        'ceilings': ceilings_out,
        'beams': beams_t,
        'columns': cols_t,
        'floors': floors_out,
        'roof': {'slabs': slabs_out, 'headers': [], 'unknown_steps': [], 'status': 'estimated'},
        'furniture': [],
        'equipment': equipment,
        'pipes': explicit_pipes,
        'terminals': terminals,
        'layers': layers,
        'services': services,
        'pending': [],
    }


def load_truth_cases() -> list[tuple[str, dict]]:
    """Build 10 realistic construction cases from 端到端识别/修正集/*.truth.json."""
    dev_dir = AI_DIR / '修正集'
    out = []
    for tp in sorted(dev_dir.glob('*.truth.json')):
        d = json.loads(tp.read_text(encoding='utf-8'))
        feats = d.get('features') or []
        flues = []
        for f in feats:
            if f.get('kind') == 'flue' and len(f.get('points') or []) >= 3:
                flues.append(Polygon([(p[0] / 1000.0, p[1] / 1000.0) for p in f['points']]).buffer(0.25))

        raw_rooms = []
        for f in feats:
            if f.get('kind') not in ('room', 'balcony'):
                continue
            pts = f.get('points') or []
            if len(pts) < 3:
                continue
            p = Polygon([(pt[0] / 1000.0, pt[1] / 1000.0) for pt in pts])
            if not p.is_valid:
                p = p.buffer(0)
            if p.geom_type == 'MultiPolygon':
                p = max(p.geoms, key=lambda g: g.area)
            if p.geom_type != 'Polygon' or p.area < 1.0:
                continue
            raw_rooms.append({'poly': p, 'kind': f['kind'], 'name': (f.get('name') or '').strip()})

        # Assign realistic semantic roles using flue anchor + area heuristics
        # Largest -> living, flue-adjacent -> kitchen, smallest 1-2 enclosed -> bathroom, balconies -> balcony, rest -> bedroom/hall
        n = len(raw_rooms)
        roles = ['bedroom'] * n
        areas = [r['poly'].area for r in raw_rooms]
        # Living = largest
        liv_i = max(range(n), key=lambda i: areas[i])
        roles[liv_i] = 'living'
        # Kitchen = room touching flue (excluding living unless only 1)
        kit_i = None
        for i, r in enumerate(raw_rooms):
            if i == liv_i:
                continue
            if any(r['poly'].intersects(fl) for fl in flues) and 2.0 <= r['poly'].area <= 18.0:
                kit_i = i
                break
        # Sort remaining by area ascending to pick bathroom(s) & kitchen fallback
        rem = sorted([i for i in range(n) if i != liv_i and i != kit_i], key=lambda i: areas[i])
        bath_count = 0
        for i in rem:
            if raw_rooms[i]['kind'] == 'balcony':
                roles[i] = 'balcony'
            elif bath_count < (2 if n >= 8 else 1) and 1.8 <= areas[i] <= 8.5:
                roles[i] = 'bathroom'
                bath_count += 1
            elif kit_i is None and 3.0 <= areas[i] <= 12.0:
                roles[i] = 'kitchen'
                kit_i = i
        if kit_i is not None:
            roles[kit_i] = 'kitchen'

        zh_map = {'living': '客餐厅', 'kitchen': '厨房', 'bathroom': '卫生间', 'bedroom': '卧室', 'balcony': '阳台', 'hall': '玄关'}
        room_items = [{'name': zh_map[roles[i]], 'role': roles[i], 'poly': raw_rooms[i]['poly']} for i in range(n)]

        wall_segs, wall_solids, windows, beams, columns = [], [], [], [], []
        for f in feats:
            k = f.get('kind')
            pts = f.get('points') or []
            if k == 'wall' and len(pts) >= 2:
                for a, b in zip(pts, pts[1:]):
                    wall_segs.append([a[0] / 1000.0, a[1] / 1000.0, b[0] / 1000.0, b[1] / 1000.0])
            elif k in ('wall-load', 'wall-partition') and len(pts) >= 3:
                wall_solids.append({'poly': [[p[0] / 1000.0, p[1] / 1000.0] for p in pts], 'kind': k})
            elif k == 'window' and len(pts) >= 3:
                wp = Polygon([(p[0] / 1000.0, p[1] / 1000.0) for p in pts])
                r = wp.minimum_rotated_rectangle
                if r.geom_type == 'Polygon':
                    rc = list(r.exterior.coords)
                    e1 = math.dist(rc[0], rc[1])
                    e2 = math.dist(rc[1], rc[2])
                    if e1 >= e2:
                        a = ((rc[0][0] + rc[3][0]) * 0.5, (rc[0][1] + rc[3][1]) * 0.5)
                        b = ((rc[1][0] + rc[2][0]) * 0.5, (rc[1][1] + rc[2][1]) * 0.5)
                        th = e2
                    else:
                        a = ((rc[0][0] + rc[1][0]) * 0.5, (rc[0][1] + rc[1][1]) * 0.5)
                        b = ((rc[2][0] + rc[3][0]) * 0.5, (rc[2][1] + rc[3][1]) * 0.5)
                        th = e1
                    windows.append({'a': list(a), 'b': list(b), 'thick': max(0.18, min(0.50, th))})
            elif k == 'beam' and len(pts) >= 3:
                beams.append({'poly': [[p[0] / 1000.0, p[1] / 1000.0] for p in pts]})
            elif k == 'column' and len(pts) >= 3:
                columns.append({'poly': [[p[0] / 1000.0, p[1] / 1000.0] for p in pts]})

        stem = tp.stem.replace('.truth', '')
        case = synthesize_mep_case(
            case_id=f'truth:{stem}',
            name=f'真值-{stem}',
            room_items=room_items,
            wall_segs=wall_segs,
            wall_solids=wall_solids,
            windows=windows,
            beams=beams,
            columns=columns,
        )
        out.append((f'truth:{stem}', case))
    return out


def load_rplan_cases(n_samples: int, seed: int = 2026) -> list[tuple[str, dict]]:
    zpath = AI_DIR / '数据' / 'rplan_cn' / 'processed_dataset.zip'
    rng = random.Random(seed)
    out = []
    with zipfile.ZipFile(zpath) as zf:
        pngs = [nm for nm in zf.namelist() if nm.endswith('.png')]
        rng.shuffle(pngs)
        for nm in pngs:
            if len(out) >= n_samples:
                break
            with zf.open(nm) as fh:
                arr = np.array(Image.open(fh).convert('RGB'))
            samp = parse_rplan_cn_image(arr, rng, keep_doors=True)
            if not samp or len(samp['gt_rooms']) < 4:
                continue
            cls_to_role = {
                'living': ('客餐厅', 'living'),
                'bedroom': ('卧室', 'bedroom'),
                'kitchen': ('厨房', 'kitchen'),
                'bathroom': ('卫生间', 'bathroom'),
                'storage': ('阳台', 'balcony'),
                'balcony': ('阳台', 'balcony'),
                'hall': ('玄关', 'hall'),
                'dining': ('餐厅', 'living'),
                'study': ('书房', 'bedroom'),
            }
            room_items = []
            for poly, cid in zip(samp['gt_rooms'], samp['gt_labels']):
                cname = ROOM_CLASSES[cid]
                zh, role = cls_to_role.get(cname, ('卧室', 'bedroom'))
                room_items.append({'name': zh, 'role': role, 'poly': poly})
            # Build tight wall solids directly from room-complement shell (flush with room walls, no air gaps!)
            rooms_u = unary_union(samp['gt_rooms'])
            shell = unary_union([p.buffer(0.22, join_style=2) for p in samp['gt_rooms']])
            wall_geom = shell.difference(rooms_u)
            wall_solids = []
            w_geoms = list(wall_geom.geoms) if hasattr(wall_geom, 'geoms') else [wall_geom]
            for wg in w_geoms:
                if wg.geom_type == 'Polygon' and wg.area > 0.02:
                    wall_solids.append({'poly': _poly_to_ring(wg), 'kind': 'wall-partition'})
            wall_segs = []
            for ls in samp['wall_lines']:
                c = list(ls.coords)
                for a, b in zip(c, c[1:]):
                    wall_segs.append([a[0], a[1], b[0], b[1]])
            # Real workbench cases carry wall FACE lines; RPLAN only gives centre lines of ~0.28 m walls, which
            # leaves the strict audit's 0.13 m wall zone short of both faces. Add the faces of the wall solids.
            for wg in w_geoms:
                if wg.geom_type != 'Polygon' or wg.area <= 0.02:
                    continue
                for ring in [wg.exterior, *wg.interiors]:          # room faces are the holes of the wall shell
                    c = list(ring.coords)
                    for a, b in zip(c, c[1:]):
                        if math.dist(a, b) > 0.05:
                            wall_segs.append([a[0], a[1], b[0], b[1]])
            windows = []
            for ls in samp['window_lines']:
                c = list(ls.coords)
                if len(c) >= 2:
                    windows.append({'a': list(c[0]), 'b': list(c[-1]), 'thick': 0.24})
            pid = Path(nm).stem
            try:
                case = synthesize_mep_case(
                    case_id=f'rplan:{pid}',
                    name=f'RPLAN-{pid}',
                    room_items=room_items,
                    wall_segs=wall_segs,
                    wall_solids=wall_solids,
                    windows=windows,
                    beams=[],
                )
                out.append((f'rplan:{pid}', case))
            except Exception:
                continue
    return out


def load_resplan_cases(n_samples: int, seed: int = 2026) -> list[tuple[str, dict]]:
    jpath = AI_DIR / '数据' / 'resplan' / 'test.jsonl'
    lines = jpath.read_text(encoding='utf-8').splitlines()
    rng = random.Random(seed + 17)
    rng.shuffle(lines)
    role_map = {
        'LIVING': ('客餐厅', 'living'),
        'KITCHEN': ('厨房', 'kitchen'),
        'BATH': ('卫生间', 'bathroom'),
        'BATHROOM': ('卫生间', 'bathroom'),
        'BEDROOM': ('卧室', 'bedroom'),
        'BALCONY': ('阳台', 'balcony'),
        'HALL': ('玄关', 'hall'),
        'CORRIDOR': ('过道', 'hall'),
        'DINING': ('餐厅', 'living'),
        'STORAGE': ('储藏间', 'bedroom'),
    }
    out = []
    for line in lines:
        if len(out) >= n_samples:
            break
        rec = json.loads(line)
        gt = rec.get('gt') or {}
        gt_rooms = gt.get('rooms') or []
        gt_walls = gt.get('walls') or []
        if len(gt_rooms) < 4 or not gt_walls:
            continue
        thks = [float(w['thickness']) for w in gt_walls if w.get('thickness') and w['thickness'] > 1.0]
        if not thks:
            continue
        med_thk = float(np.median(thks))
        scale = max(0.010, min(0.022, 0.20 / med_thk))

        room_items = []
        for rm in gt_rooms:
            pts = rm.get('polygon') or []
            if len(pts) < 3:
                continue
            p = Polygon([(pt[0] * scale, pt[1] * scale) for pt in pts])
            if not p.is_valid:
                p = p.buffer(0)
            if p.geom_type == 'MultiPolygon':
                p = max(p.geoms, key=lambda g: g.area)
            if p.geom_type != 'Polygon' or p.area < 1.2:
                continue
            lbl = str(rm.get('label') or 'BEDROOM').upper()
            zh, role = role_map.get(lbl, ('卧室', 'bedroom'))
            room_items.append({'name': zh, 'role': role, 'poly': p})
        if len(room_items) < 4:
            continue
        tot_area = sum(r['poly'].area for r in room_items)
        if tot_area < 28.0 or tot_area > 280.0:
            continue

        wall_segs, wall_solids, windows = [], [], []
        for w in gt_walls:
            st, ed = w.get('start'), w.get('end')
            if not (st and ed):
                continue
            a = [st[0] * scale, st[1] * scale]
            b = [ed[0] * scale, ed[1] * scale]
            wall_segs.append([a[0], a[1], b[0], b[1]])
            th = max(0.12, min(0.35, float(w.get('thickness') or med_thk) * scale))
            buf = LineString([a, b]).buffer(th * 0.5, cap_style=2, join_style=2)
            if buf.geom_type == 'Polygon' and buf.area > 0.01:
                wall_solids.append({'poly': _poly_to_ring(buf), 'kind': 'wall-load' if w.get('type') == 'exterior' else 'wall-partition'})
            for op in w.get('openings') or []:
                if op.get('type') == 'window' and op.get('center') and op.get('width'):
                    cx, cy = op['center'][0] * scale, op['center'][1] * scale
                    ww = float(op['width']) * scale
                    dx, dy = b[0] - a[0], b[1] - a[1]
                    L = math.hypot(dx, dy)
                    if L > 1e-4 and ww >= 0.4:
                        ux, uy = dx / L, dy / L
                        windows.append({
                            'a': [cx - ux * ww * 0.5, cy - uy * ww * 0.5],
                            'b': [cx + ux * ww * 0.5, cy + uy * ww * 0.5],
                            'thick': th,
                        })
        cid = str(rec.get('id') or len(out))
        try:
            case = synthesize_mep_case(
                case_id=cid,
                name=f'ResPlan-{cid}',
                room_items=room_items,
                wall_segs=wall_segs,
                wall_solids=wall_solids,
                windows=windows,
                beams=[],
            )
            out.append((cid, case))
        except Exception:
            continue
    return out


def load_3dfront_cases(n_samples: int, seed: int = 2026) -> list[tuple[str, dict]]:
    """Extract real Chinese furnished apartment polygons from 3D-FRONT.zip (6,813 houses)."""
    zpath = AI_DIR / '数据' / '3dfront' / '3D-FRONT.zip'
    if not zpath.exists():
        return []
    rng = random.Random(seed + 31)
    type_map = {
        'LivingDiningRoom': ('客餐厅', 'living'),
        'LivingRoom': ('客厅', 'living'),
        'DiningRoom': ('餐厅', 'living'),
        'MasterBedroom': ('主卧', 'bedroom'),
        'SecondBedroom': ('次卧', 'bedroom'),
        'Bedroom': ('卧室', 'bedroom'),
        'KidsRoom': ('儿童房', 'bedroom'),
        'ElderlyRoom': ('老人房', 'bedroom'),
        'Library': ('书房', 'bedroom'),
        'Kitchen': ('厨房', 'kitchen'),
        'Bathroom': ('卫生间', 'bathroom'),
        'MasterBathroom': ('主卫', 'bathroom'),
        'SecondBathroom': ('客卫', 'bathroom'),
        'Balcony': ('阳台', 'balcony'),
        'Aisle': ('过道', 'hall'),
        'Hallway': ('玄关', 'hall'),
        'CloakRoom': ('衣帽间', 'bedroom'),
    }
    out = []
    with zipfile.ZipFile(zpath) as zf:
        jsons = [nm for nm in zf.namelist() if nm.endswith('.json')]
        rng.shuffle(jsons)
        for nm in jsons:
            if len(out) >= n_samples:
                break
            try:
                d = json.loads(zf.read(nm))
            except Exception:
                continue
            meshes = {m['uid']: m for m in (d.get('mesh') or []) if m.get('uid')}
            room_items = []
            for rm in (d.get('scene') or {}).get('room') or []:
                tris = []
                for c in rm.get('children') or []:
                    m = meshes.get(c.get('ref'))
                    if not m or m.get('type') != 'Floor':
                        continue
                    xyz = m.get('xyz') or []
                    faces = m.get('faces') or []
                    pts = [(float(xyz[i]), float(xyz[i + 2])) for i in range(0, len(xyz) - 2, 3)]
                    for i in range(0, len(faces) - 2, 3):
                        i0, i1, i2 = faces[i], faces[i + 1], faces[i + 2]
                        if max(i0, i1, i2) >= len(pts):
                            continue
                        p = Polygon([pts[i0], pts[i1], pts[i2]])
                        if p.is_valid and p.area > 1e-4:
                            tris.append(p)
                if not tris:
                    continue
                u = unary_union(tris).simplify(0.03, preserve_topology=True)
                if u.geom_type == 'MultiPolygon':
                    u = max(u.geoms, key=lambda g: g.area)
                if u.geom_type != 'Polygon' or u.area < 1.5 or u.area > 120.0:
                    continue
                rtype = str(rm.get('type') or '')
                zh, role = type_map.get(rtype, ('卧室', 'bedroom'))
                room_items.append({'name': zh, 'role': role, 'poly': u})
            if len(room_items) < 4:
                continue
            tot_area = sum(r['poly'].area for r in room_items)
            if tot_area < 30.0 or tot_area > 260.0:
                continue
            # Ensure connected rooms (skip multi-floor disconnected shells)
            u_all = unary_union([r['poly'].buffer(0.35, join_style=2) for r in room_items])
            if u_all.geom_type == 'MultiPolygon':
                continue
            # Build clean walls around rooms
            rooms_u = unary_union([r['poly'] for r in room_items])
            shell = unary_union([r['poly'].buffer(0.22, join_style=2) for r in room_items])
            wall_geom = shell.difference(rooms_u)
            wall_solids = []
            for wg in (list(wall_geom.geoms) if hasattr(wall_geom, 'geoms') else [wall_geom]):
                if wg.geom_type == 'Polygon' and wg.area > 0.02:
                    wall_solids.append({'poly': _poly_to_ring(wg), 'kind': 'wall-partition'})
            wall_segs = []
            for r in room_items:
                coords = list(r['poly'].exterior.coords)
                for a, b in zip(coords, coords[1:]):
                    if math.dist(a, b) >= 0.20:
                        wall_segs.append([a[0], a[1], b[0], b[1]])
            pid = Path(nm).stem[:8]
            try:
                case = synthesize_mep_case(
                    case_id=f'3dfront:{pid}',
                    name=f'3DFRONT-{pid}',
                    room_items=room_items,
                    wall_segs=wall_segs,
                    wall_solids=wall_solids,
                    windows=[],
                    beams=[],
                )
                out.append((f'3dfront:{pid}', case))
            except Exception:
                continue
    return out


def run_cases(cases: list[tuple[str, dict]], save_top_failures: int = 8) -> dict:
    FAIL_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    clash_reasons = Counter()
    space_reasons = Counter()
    unrouted_sys = Counter()
    error_types = Counter()
    worst_cases = []

    for idx, (cid, case) in enumerate(cases, 1):
        t0 = time.perf_counter()
        try:
            res = solve_case(case)
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            rep = res.get('report') or {}
            clashes = rep.get('clashes') or []
            # Distinguish clashes involving existing drain pipes vs purely new pipes
            existing_ids = {p['id'] for p in (case.get('pipes') or []) if p.get('scope') == 'existing'}
            new_clashes = [
                c for c in clashes
                if not any(pid in existing_ids for pid in (c.get('pipes') or []))
            ]
            spaces = rep.get('space_issues') or []
            # issues the engine traced to an input position (outlet off the wall / in a window / over a drain,
            # existing pipe through the slab) are reported apart; everything else is the engine's own defect
            inp = rep.get('input_conflicts') or []
            inp_space = {i.get('id') for i in inp if 'pipe' in i and 'pipes' not in i}
            inp_clash = {i.get('id') for i in inp if 'pipes' in i}
            engine_clashes = [c for c in clashes if c.get('id') not in inp_clash]
            engine_spaces = [x for x in spaces if x.get('id') not in inp_space]
            nets = rep.get('network_issues') or []
            sups = rep.get('support_issues') or []
            slopes = rep.get('slope_issues') or []
            bends = [b for b in (rep.get('bend_issues') or []) if b.get('status', 'geometry') == 'geometry']
            unr = rep.get('unrouted') or []

            for c in clashes:
                syss = c.get('systems') or ['?', '?']
                kind = '+'.join(sorted(str(x) for x in syss))
                if any(pid in existing_ids for pid in (c.get('pipes') or [])):
                    kind += '(含既有立管)'
                if c.get('id') in inp_clash:
                    kind += '(输入冲突)'
                clash_reasons[kind] += 1
            for sp in spaces:
                tag = '' if sp.get('id') not in inp_space else '(输入冲突)'
                space_reasons[str(sp.get('kind') or sp.get('reason') or sp.get('issue') or 'unknown') + tag] += 1
            for u in unr:
                unrouted_sys[str(u.get('system') or u.get('id') or 'unknown')] += 1

            elec = [p for p in (res.get('scene') or {}).get('pipes') or [] if p.get('system') in ('power', 'data', 'lighting') and p.get('status') == 'chinotto']
            elec_m = sum(sum(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2) ** 0.5 for a, b in zip(p['points'], p['points'][1:])) for p in elec)
            floor_m = sum(sum(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 for a, b in zip(p['points'], p['points'][1:]) if max(a[2], b[2]) < 0.0)
                          for p in elec)
            wire_m = sum(float(w.get('wire_m') or 0) for w in rep.get('wire_quantities') or [])
            total_m = sum(float(q.get('centerline_m') or 0) for q in rep.get('quantities') or [])
            severity = len(unr) * 50 + len(engine_clashes) * 20 + len(nets) * 20 + len(sups) * 15 + len(bends) * 5 + len(engine_spaces) * 3 + len(spaces)
            row = {
                'id': cid,
                'status': 'OK',
                'rooms': len(case['rooms']),
                'terminals': len(case['terminals']),
                'ms': ms,
                'unrouted': len(unr),
                'clash': len(clashes),
                'new_clash': len(new_clashes),
                'engine_clash': len(engine_clashes),
                'space': len(spaces),
                'engine_space': len(engine_spaces),
                'net': len(nets),
                'sup': len(sups),
                'slope': len(slopes),
                'bend': len(bends),
                'severity': severity,
                'total_m': round(total_m, 2),
                'elec_m': round(elec_m, 2),
                'floor_elec_m': round(floor_m, 2),
                'wire_m': round(wire_m, 2),
                'crossovers': len(rep.get('floor_crossovers') or []),
                'sample_clashes': clashes[:3],
                'sample_spaces': spaces[:3],
                'sample_unrouted': unr[:3],
                'sample_nets': nets[:3],
                'sample_sups': sups[:3],
            }
            rows.append(row)
            if severity > 0:
                worst_cases.append((severity, cid, case, row))
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000.0, 1)
            tb_last = traceback.format_exc().strip().splitlines()[-3:]
            err_key = f'{type(exc).__name__}: {str(exc)[:80]}'
            error_types[err_key] += 1
            row = {
                'id': cid, 'status': 'ERROR', 'ms': ms,
                'rooms': len(case['rooms']), 'terminals': len(case['terminals']),
                'error': err_key, 'trace': tb_last, 'severity': 1000,
            }
            rows.append(row)
            worst_cases.append((1000, cid, case, row))

        if idx <= 12 or idx % 10 == 0 or idx == len(cases):
            r = rows[-1]
            if r['status'] == 'ERROR':
                print(f'[{idx:03d}/{len(cases):03d}] {cid:<24} ERROR ({r["ms"]}ms) {r["error"]}', flush=True)
            else:
                print(
                    f'[{idx:03d}/{len(cases):03d}] {cid:<24} {r["ms"]:6.1f}ms '
                    f'房{r["rooms"]:>2} 点{r["terminals"]:>2}  unr={r["unrouted"]} clash={r["clash"]}(新{r["new_clash"]}) '
                    f'net={r["net"]} sup={r["sup"]} bend={r["bend"]} space={r["space"]}(引擎{r["engine_space"]})',
                    flush=True,
                )

    # Save worst cases for debugging
    worst_cases.sort(key=lambda x: -x[0])
    saved = []
    for sev, cid, case, row in worst_cases[:save_top_failures]:
        safe = re.sub(r'[^0-9A-Za-z_\u4e00-\u9fff-]+', '_', cid)
        fp = FAIL_DIR / f'{safe}.json'
        fp.write_text(json.dumps(case, ensure_ascii=False, indent=1), encoding='utf-8')
        saved.append({'id': cid, 'severity': sev, 'file': str(fp.relative_to(ROOT))})

    ok_rows = [r for r in rows if r['status'] == 'OK']
    ms_list = [r['ms'] for r in ok_rows]
    summary = {
        'total': len(rows),
        'ok': len(ok_rows),
        'error': len(rows) - len(ok_rows),
        # strict: every engine-caused defect counts (clashes incl. existing stacks, bends, space issues not traced to
        # an input position); input-position conflicts are listed apart in top_spaces / top_clashes
        'zero_hard_defect': sum(
            1 for r in ok_rows
            if r['unrouted'] == 0 and r['engine_clash'] == 0 and r['net'] == 0 and r['sup'] == 0 and r['slope'] == 0
            and r['bend'] == 0 and r['engine_space'] == 0
        ),
        'zero_engine_clash': sum(1 for r in ok_rows if r['engine_clash'] == 0),
        'zero_bend': sum(1 for r in ok_rows if r['bend'] == 0),
        'zero_engine_space': sum(1 for r in ok_rows if r['engine_space'] == 0),
        'bend_total': sum(r['bend'] for r in ok_rows),
        'zero_any_clash': sum(1 for r in ok_rows if r['clash'] == 0),
        'zero_unrouted': sum(1 for r in ok_rows if r['unrouted'] == 0),
        'zero_net': sum(1 for r in ok_rows if r['net'] == 0),
        'zero_sup': sum(1 for r in ok_rows if r['sup'] == 0),
        'over_1s': sum(1 for r in ok_rows if r['ms'] > 1000.0),
        'ms_median': round(float(np.median(ms_list)), 1) if ms_list else 0.0,
        'ms_p95': round(float(np.percentile(ms_list, 95)), 1) if ms_list else 0.0,
        'ms_max': round(max(ms_list), 1) if ms_list else 0.0,
        'top_errors': error_types.most_common(10),
        'total_m': round(sum(r['total_m'] for r in ok_rows), 1),
        'elec_m': round(sum(r['elec_m'] for r in ok_rows), 1),
        'floor_elec_m': round(sum(r['floor_elec_m'] for r in ok_rows), 1),
        'wire_m': round(sum(r['wire_m'] for r in ok_rows), 1),
        'crossovers': sum(r['crossovers'] for r in ok_rows),
        'top_clashes': clash_reasons.most_common(10),
        'top_spaces': space_reasons.most_common(10),
        'top_unrouted': unrouted_sys.most_common(10),
        'saved_worst': saved,
    }
    return {'summary': summary, 'rows': rows}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--source', choices=['truth', 'rplan', 'resplan', '3dfront', 'all'], default='all')
    ap.add_argument('--rplan-n', type=int, default=60)
    ap.add_argument('--resplan-n', type=int, default=40)
    ap.add_argument('--front-n', type=int, default=30)
    ap.add_argument('--seed', type=int, default=2026)
    ap.add_argument('--min-clean', type=int, help='要求通过全部硬指标的最少案例数')
    ap.add_argument('--tag', default='latest')
    args = ap.parse_args()

    cases: list[tuple[str, dict]] = []
    if args.source in ('truth', 'all'):
        t_cases = load_truth_cases()
        print(f'加载 修正集真值：{len(t_cases)} 套')
        cases.extend(t_cases)
    if args.source in ('rplan', 'all'):
        r_cases = load_rplan_cases(args.rplan_n, seed=args.seed)
        print(f'加载 RPLAN 中国住宅：{len(r_cases)} 套')
        cases.extend(r_cases)
    if args.source in ('resplan', 'all'):
        rp_cases = load_resplan_cases(args.resplan_n, seed=args.seed)
        print(f'加载 ResPlan 户型：{len(rp_cases)} 套')
        cases.extend(rp_cases)
    if args.source in ('3dfront', 'all'):
        f_cases = load_3dfront_cases(args.front_n, seed=args.seed)
        print(f'加载 3D-FRONT 真实中国精装户型：{len(f_cases)} 套')
        cases.extend(f_cases)

    expected = {'truth': 10, 'rplan': args.rplan_n, 'resplan': args.resplan_n, '3dfront': args.front_n}
    if args.source != 'all':
        expected = {args.source: expected[args.source]}
    counts = Counter(re.split(r'[:/]', name)[0] for name in {name for name, _ in cases})
    if not cases or any(n < 1 or counts[source] < n for source, n in expected.items()):
        raise SystemExit(f'压测样本不全，预期至少 {expected}，实际 {dict(counts)}。')
    print(f'\n共 {len(cases)} 套户型，开始 Chinotto v03 压力测试...\n')
    result = run_cases(cases)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out_file = OUT_DIR / f'stress_{args.source}_{args.tag}.json'
    out_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')

    s = result['summary']
    print('\n================ Chinotto v03 压测总览 ================')
    print(f'总套数: {s["total"]} | 成功: {s["ok"]} | 崩溃: {s["error"]}')
    print(f'全硬指标零缺陷(未布通/引擎碰撞[含撞既有立管]/断连/吊杆/坡度/弯折/引擎空间问题 全为0): {s["zero_hard_defect"]}/{s["ok"]}')
    print(f'0引擎碰撞: {s["zero_engine_clash"]}/{s["ok"]} | 0弯折: {s["zero_bend"]}/{s["ok"]}（共 {s["bend_total"]} 处）| 0引擎空间问题: {s["zero_engine_space"]}/{s["ok"]}')
    print(f'0未布通: {s["zero_unrouted"]}/{s["ok"]} | 0碰撞(含既有): {s["zero_any_clash"]}/{s["ok"]} | 0断连: {s["zero_net"]}/{s["ok"]} | 0吊杆碰管: {s["zero_sup"]}/{s["ok"]}')
    print(f'耗时: 中位 {s["ms_median"]}ms | P95 {s["ms_p95"]}ms | 最大 {s["ms_max"]}ms | 超1秒: {s["over_1s"]}套')
    print(f'用料: 管线中心线 {s["total_m"]}m | 电线管 {s["elec_m"]}m（走地 {s["floor_elec_m"]}m）| 导线 {s["wire_m"]}m | 地面过桥 {s["crossovers"]} 处')
    if s['top_errors']:
        print('TOP 崩溃:', s['top_errors'])
    if s['top_unrouted']:
        print('TOP 未布通:', s['top_unrouted'])
    if s['top_clashes']:
        print('TOP 碰撞:', s['top_clashes'])
    if s['top_spaces']:
        print('TOP 空间问题:', s['top_spaces'])
    print(f'详细报告：{out_file.relative_to(ROOT)}')
    if s['error'] or (args.min_clean is not None and s['zero_hard_defect'] < args.min_clean):
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
