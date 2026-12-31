"""Chinotto v03 — Native ATLAS residential MEP engine (ceiling-first parallel buses, strict self-audit).

- libavoid orthogonal buses in the ceiling plenum (46 mm pitch, trunks + branches nudged in one batch), vertical
  drops in wall chases ("走顶下墙"); each circuit approaches a wall in its own lane
- One plenum elevation per circuit from a conflict graph inside [ceiling + r + 15 mm, beam/drop-slab - r - 15 mm]
- Open-balcony outlets fed through ONE screed layer (structure_top + r + 15 mm); nothing below the slab
- One knockout per conduit on the box face, exact 2 mm tree taps, real-port junction boxes, rod-clear hangers
- Self-audit with the same rules as 智能建造系統 `evaluate()` (clash / space / network / support / slope / bend floor)
"""
from __future__ import annotations

import copy
import math
from pathlib import Path
import sys
import time
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'tools'))      # home_rules: what a room is

from .audit import DEFAULT_RULES, SYSTEM_LABELS, audit_and_quantify
from .geometry import build_arch_model, build_electrical_devices
from .resolve import build_junction_boxes, generate_supports, round_smooth_bends
from .router import route_all_systems
from .topology import build_topology

VERSION = 'v03'
DISPLAY_NAME = f'Chinotto {VERSION}'


def engine_info() -> dict[str, Any]:
    return {
        'available': True,
        'engine': 'chinotto',
        'version': VERSION,
        'displayName': DISPLAY_NAME,
    }


def solve_case(
    case_data: dict[str, Any],
    *,
    water_route_mode: str = 'ceiling',
    on_progress: Callable[[int, str], None] | None = None,
    drop_solver: str | None = None,
) -> dict[str, Any]:
    """Run Chinotto in-process on a `construction-case/1` dict and return scene, report, catalog, CSV."""
    t0 = time.monotonic()

    def emit(pct: int, label: str) -> None:
        if callable(on_progress):
            try:
                on_progress(pct, label)
            except Exception:
                pass

    emit(15, f'{DISPLAY_NAME} 正在构建户型 Hanan 正交骨架与实墙槽…')
    arch = build_arch_model(case_data)

    emit(32, f'{DISPLAY_NAME} 正在划分住宅电气分路与开关-灯具实控拓扑…')
    topo = build_topology(case_data, arch)

    emit(52, f'{DISPLAY_NAME} 正在吊顶内建立平行排管总线并按冲突图分层…')
    pipes, info, unrouted = route_all_systems(
        case_data,
        arch,
        topo,
        water_route_mode=water_route_mode,
        requested_services=case_data.get('requested_services'),
        drop_solver=drop_solver,
    )

    emit(72, f'{DISPLAY_NAME} 正在圆弧煨弯、设置分线盒与吊杆避让…')
    original = [dict(p, points=[list(q) for q in p['points']]) for p in pipes]
    for p in pipes:
        if p.get('status') == 'chinotto':
            p['corners'] = [list(q) for q in p['points']]
    round_smooth_bends(pipes, locked_junctions=[t['p'] for t in info['taps']], elements=info['elements'])
    junction_boxes = build_junction_boxes(pipes, info['taps'])
    supports = generate_supports(pipes, arch)

    scene = copy.deepcopy(case_data)
    scene['engine'] = DISPLAY_NAME
    scene['rules'] = {**DEFAULT_RULES, **(case_data.get('rules') or {})}
    scene['layers'] = {**arch.layers, 'elevations': info['elevations'], 'bands': {k: list(v) for k, v in info['bands'].items()}}
    scene['terminals'] = topo.terminals
    scene['pipes'] = pipes
    scene['supports'] = supports
    scene['junction_boxes'] = junction_boxes
    scene['electrical_devices'] = build_electrical_devices(topo.terminals)
    scene['penetrations'] = []
    scene['user_routes'] = info['user_routes']

    emit(88, f'{DISPLAY_NAME} 正在按严格口径自审（碰撞/空间/网络/吊杆）并汇总工程量…')
    report, csv_text = audit_and_quantify(scene, topo, unrouted, DISPLAY_NAME)
    if report['bend_issues'] or report['space_issues']:
        from .refine import improve, better
        if improve(original, info, scene, report):
            for p in original:
                if p.get('status') == 'chinotto':
                    p['corners'] = [list(q) for q in p['points']]
            round_smooth_bends(original, locked_junctions=[t['p'] for t in info['taps']], elements=info['elements'])
            trial = dict(scene, pipes=original, supports=generate_supports(original, arch),
                         junction_boxes=build_junction_boxes(original, info['taps']))
            checked, csv = audit_and_quantify(trial, topo, unrouted, DISPLAY_NAME)
            if better(report, checked):
                scene, report, csv_text, pipes = trial, checked, csv, original
                supports, junction_boxes = scene['supports'], scene['junction_boxes']
    report['input_origin_mm'] = (case_data.get('provenance') or {}).get('origin_mm')
    # Issues caused by an input position (outlet inside a window opening / inside another box / over an existing
    # drain) are still counted above; here they are traced to the terminal and its reason, never hidden.
    # Only issues within 1 m (plan) of a conflicting outlet that the pipe actually starts or ends at are traced to
    # it (a lamp control leg starts at its switch); anything farther along the pipe stays an engine issue.
    reasons = {c['terminal']: c['reason'] for c in info['input_conflicts']}
    bad_terms = [(t['p'], reasons[t['id']]) for t in topo.terminals if t['id'] in reasons]
    ends_of = {p['id']: (p['points'][0], p['points'][-1]) for p in pipes if p.get('points')}
    report['terminal_conflicts'] = info['input_conflicts']
    listed = {(i.get('id'), i.get('pipe')) for i in report['input_conflicts']}
    for kind, items in (('space', report['space_issues']), ('clash', report['clashes'])):
        for it in items:
            why = None
            for pid in it.get('pipes') or [it.get('pipe')]:
                for tp, reason in bad_terms:
                    if any(math.dist(e, tp) < 0.01 for e in ends_of.get(pid, ())) and math.dist(tp[:2], it['p'][:2]) <= 1.0:
                        why = reason
                        break
                if why:
                    break
            if why and (it.get('id'), it.get('pipe')) not in listed:
                report['input_conflicts'].append(dict(it, source=why))

    lt_switches = sum(1 for t in topo.terminals if t.get('system') == 'lighting' and t.get('device_type') == 'switch')
    lt_lights = sum(1 for t in topo.terminals if t.get('system') == 'lighting' and t.get('role') == 'outlet' and t.get('device_type') != 'switch')
    lt_unrouted = [u for u in report['unrouted'] if u.startswith(('LT-', 'SW-'))]
    scene['lighting'] = {
        'light_count': lt_lights,
        'switch_count': lt_switches,
        'routed_count': lt_lights + lt_switches - len(lt_unrouted),
        'unrouted': lt_unrouted,
        'schematic_only': False,
        'control_relations': topo.control_relations,
        'note': f'{DISPLAY_NAME} 已按房间建立开关→灯具真实控制拓扑（共 {len(topo.control_relations)} 组开关控制关系）',
    }
    floor_ids = []
    for pp in pipes:
        if pp.get('status') == 'chinotto' and pp.get('system') in ('power', 'data', 'lighting') and any(q[2] < 0 for q in pp['points']):
            pp['floor_electric'] = True
            floor_ids.append(pp['id'])
    scene['routing'] = {
        'electric_floor': {
            'pipes': floor_ids,
            'fallback': {},
            'basis': (
                f'{DISPLAY_NAME} 强弱电默认走地（箱底出线 → 50mm 找平层 → 墙内上翻）；厨卫专线与湿区末端走顶；照明按用料择优走地或走顶；'
                'Φ16 与 Φ16 正交交叉按过桥处理（底管贴结构面、上管贴靠跨越，保护层 ≥15mm，强弱电交叉处锡箔屏蔽）'
            ),
            'center_z': arch.layers.get('floor_conduit20'),
            'changes': [],
        },
        'engine': DISPLAY_NAME,
        'strategy': 'floor_first',
        'order': ['power', 'data', 'lighting', 'cold', 'hot', 'drain'],
        'unrouted': report['unrouted'],
        'elevations': info['elevations'],
        'floor': info['floor_meta'],
    }
    scene['pending'] = [
        f'{DISPLAY_NAME} 已完成住宅水电求解（吊顶内 46mm 平行排管总线 + 冲突图分层 + 墙内竖向落管 + 阳台找平层单层给水）；施工前须现场复测吊顶标高、梁底、找平层厚度与主立管位置',
    ]
    xo = report.get('floor_crossovers') or []
    scene['pending'].append(
        f'强弱电走地：地面过桥 {len(xo)} 处（其中强弱电交叉 {sum(1 for x in xo if x.get("shield"))} 处须锡箔屏蔽）；'
        '找平层按 50mm 计，Φ16 过桥保护层 18mm，施工前须复测找平层实际厚度'
    )

    catalog = {
        'profiles': {
            'ppr25': {'name': 'PP-R 给水管 DN25', 'outer_mm': 25},
            'ppr20': {'name': 'PP-R 给水管 DN20', 'outer_mm': 20},
            'ppr20_ins': {'name': 'PP-R 热水保温管 DN20 (+10mm 保温)', 'outer_mm': 20, 'insulation_mm': 10},
            'conduit20': {'name': 'PVC-U 强电穿线管 Φ20', 'outer_mm': 20},
            'data20': {'name': 'PVC-U 弱电穿线管 Φ20', 'outer_mm': 20},
            'lighting20': {'name': 'PVC-U 照明穿线管 Φ20', 'outer_mm': 20},
            'conduit16': {'name': 'PVC-U 强电穿线管 Φ16', 'outer_mm': 16},
            'data16': {'name': 'PVC-U 弱电穿线管 Φ16', 'outer_mm': 16},
            'lighting16': {'name': 'PVC-U 照明穿线管 Φ16', 'outer_mm': 16},
            'pvc50': {'name': 'PVC-U 排水支管 DN50', 'outer_mm': 50},
            'pvc75': {'name': 'PVC-U 排水立管/支管 DN75', 'outer_mm': 75},
            'pvc110': {'name': 'PVC-U 排水立管/主支管 DN110', 'outer_mm': 110},
        },
    }

    viewer_data = {
        'version': VERSION,
        'name': DISPLAY_NAME,
        'systems': SYSTEM_LABELS,
        'catalog': catalog,
        'entries': [{'key': 'project', 'scene': scene, 'report': report}],
    }
    elapsed_ms = round((time.monotonic() - t0) * 1000)
    emit(100, f'{DISPLAY_NAME} 三维机电综合求解完成（{elapsed_ms}ms）')

    return {
        'scene': scene,
        'report': report,
        'systems': SYSTEM_LABELS,
        'catalog': catalog,
        'viewerData': viewer_data,
        'csv': csv_text,
        'elapsedMs': elapsed_ms,
        'engine': DISPLAY_NAME,
    }
