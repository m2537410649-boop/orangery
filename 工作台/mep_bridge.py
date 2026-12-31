"""Bridge between ATLAS Workbench (CAD自动化) and native Chinotto v03 3D MEP solver.

Translates ATLAS 2D/2.5D millimeter geometry (walls, rooms, openings, beams, columns, furniture,
ceilings, water/electrical/lighting terminals) into `construction-case/1` (meters, local origin),
solves via `chinotto.solve_case()`, and caches the resulting 3D viewer data, report, CSV BOM, and offline HTML.
"""
from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any, NamedTuple

from chinotto import DISPLAY_NAME as CHINOTTO_NAME, engine_info as chinotto_info, solve_case as chinotto_solve
from home_rules import SLAB_M, room_kind, usual_ceiling
from mep_html_export import render_standalone_html
from room_derivation import _to_poly, zone_names

MEP_CATALOG = Path(__file__).resolve().parent / 'data' / 'catalog' / '管材.json'

WALL_KINDS = {'wall', 'wall-load', 'wall-partition'}
ZONE_KINDS = {'room', 'balcony'}

FURN_HEIGHT_M = {
    'bed': 0.55,
    'bed set': 0.55,
    'sofa': 0.80,
    'sofa (L / with table)': 0.80,
    'coffee table': 0.42,
    'dining set': 0.75,
    'desk': 0.75,
    'desk set': 0.75,
    'wardrobe': 2.35,
    'cabinet': 0.90,
    'tv cabinet': 0.45,
    'shoe cabinet': 1.10,
    'bookcase': 2.10,
    'nightstand': 0.50,
    'counter': 0.85,
    'stove': 0.88,
    'fridge': 1.85,
    'sink': 0.85,
    'toilet': 0.75,
    'basin': 0.85,
    'shower': 2.00,
    'bathtub': 0.60,
    'washing machine': 0.85,
    'armchair': 0.78,
    'lounge set': 0.72,
}

BACK_ANGLES_DEG = {'N': 0.0, 'E': -90.0, 'S': 180.0, 'W': 90.0}

ATLAS_SYSTEMS = {
    'cold': ['冷水', '#38bdf8'],
    'hot': ['热水', '#fb7185'],
    'drain': ['生活排水', '#34d399'],
    'power': ['强电线管', '#ffad4d'],
    'data': ['弱电线管', '#b78bfa'],
    'lighting': ['照明线管', '#fde047'],
    'refrigerant': ['空调冷媒', '#51d1ac'],
    'condensate': ['空调冷凝水', '#96d96b'],
}


class SolveSnapshot(NamedTuple):
    version: int
    project_name: str
    case_data: dict | None
    viewer_data: dict | None
    csv_text: str
    summary: dict | None


class MepStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current = SolveSnapshot(0, '机电综合', None, None, '', None)
        self._html = ''

    def save(
        self,
        *,
        project_name: str,
        case_data: dict[str, Any],
        viewer_data: dict[str, Any],
        csv_text: str,
        summary: dict[str, Any],
    ) -> int:
        with self._lock:
            self._current = SolveSnapshot(self._current.version + 1, project_name, case_data,
                                          viewer_data, csv_text, summary)
            self._html = ''
            return self._current.version

    def snapshot(self, wanted: str = '') -> SolveSnapshot | None:
        with self._lock:
            current = self._current
            return current if not wanted or wanted == str(current.version) else None

    def is_version(self, wanted: str) -> bool:
        return self.snapshot(wanted) is not None

    def get_viewer_data_bytes(self) -> bytes | None:
        data = self.snapshot().viewer_data
        return None if data is None else json.dumps(data, ensure_ascii=False).encode('utf-8')

    def get_or_render_standalone_html(self, result: SolveSnapshot | None = None) -> str:
        result = result or self.snapshot()
        with self._lock:
            if result is self._current and self._html:
                return self._html
        if result.viewer_data is None:
            return ''
        html = render_standalone_html(result.viewer_data, result.project_name)
        with self._lock:
            if result is self._current:
                self._html = html
        return html

MEP_STORE = MepStore()


def _load_catalog() -> dict[str, Any]:
    try:
        return json.loads(MEP_CATALOG.read_text(encoding='utf-8'))
    except OSError:
        return {'profiles': {}, 'sources': []}


def build_preview_scene(payload: dict[str, Any]) -> dict[str, Any]:
    """Instant (<20ms) 3D architectural + terminal + 2D-water preview scene for immediate rendering."""
    case_data = build_construction_case(payload)
    # Include auto-marked 2D cold/hot pipes as lightweight preview lines if not already in explicit pipes
    existing_ids = {p.get('id') for p in case_data.get('pipes') or []}
    ox, oy = (case_data.get('provenance') or {}).get('origin_mm') or [0.0, 0.0]
    mep_spec = payload.get('mepSpec') or {}
    layers = case_data.get('layers') or {}
    preview_pipes = list(case_data.get('pipes') or [])
    for idx, raw_p in enumerate(mep_spec.get('waterPipes') or [], start=1):
        if not isinstance(raw_p, dict):
            continue
        sys_name = str(raw_p.get('system') or '')
        pid = str(raw_p.get('id') or f'PREV-{idx}')
        if sys_name not in ('cold', 'hot') or pid in existing_ids:
            continue
        pts_mm = raw_p.get('points') or []
        if len(pts_mm) < 2:
            continue
        z_m = round(float(layers.get(sys_name, 2.55)), 4)
        pts3 = [[round((float(p[0]) - ox) / 1000.0, 4), round((float(p[1]) - oy) / 1000.0, 4), z_m] for p in pts_mm if len(p) >= 2]
        if len(pts3) >= 2:
            preview_pipes.append({
                'id': pid,
                'asset': 'CW' if sys_name == 'cold' else 'HW',
                'system': sys_name,
                'profile': 'ppr20',
                'points': pts3,
                'outer_mm': 25 if raw_p.get('dn') == 'DN25' else 20,
                'insulation_mm': 10 if sys_name == 'hot' else 0,
                'status': 'preview',
                'basis': f"{raw_p.get('label') or '预览管路'}（正在求解三维精准路由…）",
            })
    case_data['pipes'] = preview_pipes
    return {
        'ok': True,
        'preview': True,
        'scene': case_data,
        'systems': ATLAS_SYSTEMS,
        'catalog': _load_catalog(),
    }


def mep_status() -> dict[str, Any]:
    info = chinotto_info()
    result = MEP_STORE.snapshot()
    return {
        'available': True,
        'engine': info['engine'],
        'version': info['version'],
        'displayName': info['displayName'],
        'hasResult': result.viewer_data is not None,
        'storeVersion': result.version,
        'summary': result.summary,
    }


def _window_levels(f: dict[str, Any], wall_h: float) -> tuple[float, float]:
    """(sill, head) in metres: what the drawing says beside the window, else the usual levels."""
    noted = f.get('annotations') or {}
    level = lambda key: noted[key] / 1000 if isinstance(noted.get(key), (int, float)) and noted[key] >= 0 else None
    sill, height = level('sill'), level('height')
    if sill is None or sill > wall_h - 0.6:
        sill = 0.45 if f.get('kind') == 'bay-window' else 0.90
    head = min(2.38, wall_h - 0.35) if height is None or height < 0.3 else min(sill + height, wall_h - 0.05)
    return round(sill, 3), round(max(head, sill + 0.3), 3)


def _poly_area_signed(pts: list[list[float]]) -> float:
    s = 0.0
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        s += a[0] * b[1] - b[0] * a[1]
    return s * 0.5


def _poly_centroid(pts: list[list[float]]) -> list[float]:
    if not pts:
        return [0.0, 0.0]
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    return [round(cx, 4), round(cy, 4)]


def _point_in_poly(x: float, y: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i][0], poly[i][1]
        xj, yj = poly[j][0], poly[j][1]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _item_rect_corners_mm(item: dict[str, Any]) -> list[list[float]] | None:
    at = item.get('at')
    if not (isinstance(at, list) and len(at) >= 2):
        return None
    w = float(item.get('w') or 0)
    d = float(item.get('d') or 0)
    if w <= 10 or d <= 10:
        return None
    back = item.get('back')
    deg = BACK_ANGLES_DEG.get(back, float(item.get('rot') or 0.0))
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    cx, cy = float(at[0]), float(at[1])
    hw, hd = w * 0.5, d * 0.5
    local = [(-hw, hd), (hw, hd), (hw, -hd), (-hw, -hd)]
    return [[cx + lx * c - ly * s, cy + lx * s + ly * c] for lx, ly in local]


def _dedup_wall_segments(segs: list[list[float]]) -> list[list[float]]:
    seen: set[tuple[int, int, int, int]] = set()
    out: list[list[float]] = []
    for s in segs:
        ax, ay, bx, by = s
        if math.hypot(bx - ax, by - ay) < 0.08:
            continue
        p0 = (round(ax * 200), round(ay * 200))
        p1 = (round(bx * 200), round(by * 200))
        key = (*p0, *p1) if p0 <= p1 else (*p1, *p0)
        if key in seen:
            continue
        seen.add(key)
        out.append([round(ax, 4), round(ay, 4), round(bx, 4), round(by, 4)])
    return out


def build_construction_case(payload: dict[str, Any]) -> dict[str, Any]:
    """Translate ATLAS workbench state (mm) into a valid `construction-case/1` (m) payload."""
    features = payload.get('features') or []
    layout_spec = payload.get('layoutSpec') or {}
    mep_spec = payload.get('mepSpec') or {}
    project_name = str(payload.get('name') or '户型').strip() or '户型'

    def _opt_float(key: str, default: float) -> float:
        val = mep_spec.get(key)
        return default if val is None or val == '' else float(val)

    wall_h = max(2.60, min(4.20, _opt_float('slabHeightM', SLAB_M)))
    bath_drop = max(0.0, min(0.45, _opt_float('bathDropM', 0.25)))
    beam_drop = max(0.12, min(0.60, _opt_float('beamDropM', 0.28)))

    # 1. Compute local millimeter origin from all rooms and walls
    all_pts: list[tuple[float, float]] = []
    for f in features:
        if f.get('kind') in ZONE_KINDS or f.get('kind') in WALL_KINDS:
            for p in f.get('points') or []:
                if isinstance(p, (list, tuple)) and len(p) >= 2:
                    all_pts.append((float(p[0]), float(p[1])))
    if not all_pts:
        raise ValueError('缺少房间或墙体几何，无法生成三维机电模型。')
    ox = round(min(p[0] for p in all_pts), 1)
    oy = round(min(p[1] for p in all_pts), 1)

    def to_m_pt(pt: list[float] | tuple[float, float]) -> list[float]:
        return [round((float(pt[0]) - ox) / 1000.0, 4), round((float(pt[1]) - oy) / 1000.0, 4)]

    def to_m_ring(pts: list[list[float]]) -> list[list[float]]:
        ring = [to_m_pt(p) for p in pts]
        if len(ring) >= 3 and _poly_area_signed(ring) < 0:
            ring.reverse()
        return ring

    # 2. Rooms (with custom user room names from layout_spec.rooms or mep_spec.ceilings)
    raw_ceilings_by_name = {
        str(c.get('name') or ''): c
        for c in (mep_spec.get('ceilings') or [])
        if isinstance(c, dict) and c.get('name')
    }
    rooms: list[dict[str, Any]] = []
    floors: list[dict[str, Any]] = []
    slabs: list[dict[str, Any]] = []
    ceilings: list[dict[str, Any]] = []

    zones = [(f, poly) for f in features if f.get('kind') in ZONE_KINDS and (poly := _to_poly(f.get('points'))) is not None]
    names = zone_names([(f.get('name'), f['kind'], poly) for f, poly in zones], layout_spec.get('rooms'))
    room_kinds: dict[str, str] = {}
    for (f, _), rname in zip(zones, names):
        poly = to_m_ring(f['points'])
        area_m2 = abs(_poly_area_signed(poly))
        if area_m2 < 0.3:
            continue
        seed = to_m_pt(f['anchor']) if isinstance(f.get('anchor'), list) and len(f['anchor']) >= 2 else _poly_centroid(poly)

        room_kinds[rname] = use = room_kind(rname, f['kind'])
        is_bath = use == 'bathroom'

        rooms.append({
            'name': rname,
            'poly': poly,
            'seed': seed,
            'S': round(area_m2, 3),
        })

        slab_z = round(wall_h - bath_drop, 3) if is_bath else round(wall_h, 3)
        slabs.append({
            'name': rname,
            'poly': poly,
            'slab': slab_z,
            'height_confirmed': False,
            'basis': '卫生间降板参考值，施工前须现场实测核定' if is_bath else '按工作台设定层高推导，施工前须复测板底',
        })
        floors.append({
            'name': rname,
            'poly': poly,
            'finish': 0.0,
            'structure_top': round(-max(0.05, bath_drop), 3) if is_bath else -0.05,
            'basis': '卫生间降板回填参考，待现场复测' if is_bath else '默认 50mm 地坪找平层参考，待现场复测',
        })

        # Ceiling specification (user-editable in Stage 4)
        c_cfg = raw_ceilings_by_name.get(rname) or {}
        usual_kind, usual_level = usual_ceiling(use)
        ckind = str(c_cfg.get('kind') or usual_kind)
        clevel = float(c_cfg.get('levelM') or usual_level or usual_ceiling('other')[1])
        if ckind == 'open':
            ceilings.append({
                'name': rname,
                'kind': 'open',
                'level': None,
                'slab': slab_z,
                'poly': poly,
                'holes': [],
                'confidence': 'workbench',
            })
        else:
            # Keep ceiling below slab with >= 140mm plenum so pipes/conduits can actually fit cleanly!
            clevel = round(min(clevel, slab_z - 0.14), 3)
            ceilings.append({
                'name': rname,
                'kind': 'band' if ckind == 'band' else 'full',
                'level': clevel,
                'slab': slab_z,
                'poly': poly,
                'holes': [],
                'confidence': 'workbench',
            })

    if not rooms:
        raise ValueError('未找到有效闭合房间轮廓，请先完成原图识别与墙体拆改。')

    # 3. Wall segments, solid wall polygons, windows, openings, columns & beams
    raw_wall_segs: list[list[float]] = []
    wall_solids: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []
    columns: list[dict[str, Any]] = []
    beams: list[dict[str, Any]] = []
    openings: list[dict[str, Any]] = []
    headers: list[dict[str, Any]] = []

    for f in features:
        kind = f.get('kind')
        pts = f.get('points') or []
        if kind in WALL_KINDS and len(pts) >= 2:
            mpts = [to_m_pt(p) for p in pts]
            closed = bool(f.get('solid')) and len(mpts) >= 3
            if closed and abs(_poly_area_signed(mpts)) >= 0.02:
                wall_solids.append({'poly': to_m_ring(pts), 'kind': kind})
            cnt = len(mpts) if closed else len(mpts) - 1
            for i in range(cnt):
                a, b = mpts[i], mpts[(i + 1) % len(mpts)]
                raw_wall_segs.append([a[0], a[1], b[0], b[1]])
        elif kind in ('window', 'bay-window') and len(pts) >= 2:
            mpts = [to_m_pt(p) for p in pts]
            xs = [p[0] for p in mpts]
            ys = [p[1] for p in mpts]
            dx_w, dy_w = max(xs) - min(xs), max(ys) - min(ys)
            if max(dx_w, dy_w) >= 0.35:
                if dx_w >= dy_w:
                    wa, wb = [min(xs), round((min(ys) + max(ys)) * 0.5, 4)], [max(xs), round((min(ys) + max(ys)) * 0.5, 4)]
                    thick = max(0.14, min(0.42, dy_w))
                else:
                    wa, wb = [round((min(xs) + max(xs)) * 0.5, 4), min(ys)], [round((min(xs) + max(xs)) * 0.5, 4), max(ys)]
                    thick = max(0.14, min(0.42, dx_w))
                sill, head = _window_levels(f, wall_h)
                windows.append({'kind': kind, 'a': wa, 'b': wb, 'thick': round(thick, 3), 'sill': sill, 'head': head})
                if kind == 'window':                       # the wall below the sill: outlets on a glazed balcony side sit in it
                    x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
                    raw_wall_segs.extend([[x0, y0, x1, y0], [x0, y1, x1, y1]] if dx_w >= dy_w else [[x0, y0, x0, y1], [x1, y0, x1, y1]])
        elif kind == 'column' and len(pts) >= 3:
            cpoly = to_m_ring(pts)
            columns.append({
                'id': f.get('id') or f'COL-{len(columns) + 1}',
                'name': '承重柱',
                'poly': cpoly,
                'basis': '来自识别结构柱（禁穿）',
            })
        elif kind == 'beam' and len(pts) >= 3:
            bpoly = to_m_ring(pts)
            b_bottom = round(wall_h - beam_drop, 3)
            beams.append({
                'id': f.get('id') or f'B{len(beams) + 1}',
                'poly': bpoly,
                'top': round(wall_h, 3),
                'bottom': b_bottom,
                'height_confirmed': False,
                'basis': f'梁底按默认下挂 {int(round(beam_drop * 1000))}mm 估算，施工前须实测梁底标高',
            })
        elif kind in ('door', 'opening') and len(pts) >= 2:
            mpts = [to_m_pt(p) for p in pts]
            xs = [p[0] for p in mpts]
            ys = [p[1] for p in mpts]
            if (max(xs) - min(xs)) >= (max(ys) - min(ys)):
                a, b = [min(xs), round((min(ys) + max(ys)) * 0.5, 4)], [max(xs), round((min(ys) + max(ys)) * 0.5, 4)]
            else:
                a, b = [round((min(xs) + max(xs)) * 0.5, 4), min(ys)], [round((min(xs) + max(xs)) * 0.5, 4), max(ys)]
            if math.dist(a, b) >= 0.45:
                openings.append({
                    'kind': 'door' if kind == 'door' else 'opening',
                    'a': a,
                    'b': b,
                    'height': 2.10,
                    'sill': 0.0,
                })
                dx, dy = b[0] - a[0], b[1] - a[1]
                L = max(math.hypot(dx, dy), 1e-4)
                nx, ny = -dy / L * 0.09, dx / L * 0.09
                hpoly = [
                    [round(a[0] + nx, 4), round(a[1] + ny, 4)],
                    [round(b[0] + nx, 4), round(b[1] + ny, 4)],
                    [round(b[0] - nx, 4), round(b[1] - ny, 4)],
                    [round(a[0] - nx, 4), round(a[1] - ny, 4)],
                ]
                headers.append({
                    'id': f'L{len(headers) + 1}',
                    'name': f'门头梁 {len(headers) + 1}',
                    'poly': hpoly,
                    'bottom': 2.10,
                    'top': 2.30,
                    'height_confirmed': False,
                    'source': '按门高 2100mm / 门头梁 200mm 估算，待现场核对',
                })

    walls = _dedup_wall_segments(raw_wall_segs)
    if not walls:
        # Fallback: derive walls from room perimeter edges
        for r in rooms:
            rp = r['poly']
            for i in range(len(rp)):
                a, b = rp[i], rp[(i + 1) % len(rp)]
                walls.append([a[0], a[1], b[0], b[1]])
        walls = _dedup_wall_segments(walls)

    # 4. Furniture blocks + detailed 3D pose metadata & doors from Stage 3 layoutSpec
    furniture: list[dict[str, Any]] = []
    for idx, it in enumerate(layout_spec.get('items') or [], start=1):
        corners_mm = _item_rect_corners_mm(it)
        if not corners_mm:
            continue
        fpoly = to_m_ring(corners_mm)
        ftype = str(it.get('type') or 'cabinet')
        at_m = to_m_pt(it['at'])
        w_m = round(float(it.get('w') or 800) / 1000.0, 4)
        d_m = round(float(it.get('d') or 600) / 1000.0, 4)
        back = it.get('back')
        rot_deg = BACK_ANGLES_DEG.get(back, float(it.get('rot') or 0.0))
        is_builtin = ftype in ('sink', 'stove')
        h_m = 2.40 if it.get('tall') else FURN_HEIGHT_M.get(ftype, 0.85)
        h_m = round(min(h_m, wall_h - 0.05), 3)
        furniture.append({
            'id': f'F{idx}',
            'name': str(it.get('label') or ftype),
            'type': ftype,
            'piece': str(it.get('piece') or ''),
            'at_m': at_m,
            'w_m': w_m,
            'd_m': d_m,
            'rot_deg': rot_deg,
            'tall': bool(it.get('tall')),
            'poly': fpoly,
            'height': h_m,
            'check': not is_builtin,
            'height_confirmed': False,
            'status': 'workbench',
            'basis': '来自平面布置方案（到顶柜已按吊顶/层高占位）',
        })

    layout_doors: list[dict[str, Any]] = []
    for dr in layout_spec.get('doors') or []:
        at = dr.get('at')
        if not (isinstance(at, list) and len(at) >= 2):
            continue
        layout_doors.append({
            'at': to_m_pt(at),
            'type': str(dr.get('type') or 'swing'),
            'width': round(float(dr.get('width') or 860) / 1000.0, 3),
            'hinge': str(dr.get('hinge') or 'W'),
            'open': str(dr.get('open') or 'N'),
            'label': str(dr.get('label') or ''),
        })

    # 5. Compute clean non-overlapping vertical routing layers from active ceilings & slab height
    # Keep cold/hot STRICTLY below bathroom drop-slab (`wall_h - bath_drop - 0.05`) and above ceilings!
    active_ceil_levels = [c['level'] for c in ceilings if c.get('level') is not None and c.get('kind') != 'open']
    max_ceil = max(active_ceil_levels) if active_ceil_levels else round(wall_h - 0.45, 3)
    bath_slab = round(wall_h - bath_drop, 3)

    z_cold = round(min(max_ceil + 0.045, bath_slab - 0.145), 3)
    z_hot = round(min(z_cold + 0.050, bath_slab - 0.095), 3)
    z_data = round(z_hot + 0.055, 3)
    z_power = round(z_data + 0.055, 3)
    z_power_b = round(min(wall_h - 0.11, z_power + 0.05), 3)
    z_light = round(wall_h - 0.065, 3)
    # Keep lighting_low & lighting_wall_low strictly ABOVE max_ceil (+35mm) and BELOW bath_slab (-45mm)
    # so bathroom & drop-slab lights/switches can transition smoothly without clipping ceilings!
    z_light_low = round(min(bath_slab - 0.050, max(max_ceil + 0.085, z_hot + 0.045)), 3)
    z_light_wall = round(max(max_ceil + 0.038, z_light_low - 0.042), 3)
    if len({z_light, z_light_low, z_light_wall}) < 3:
        z_light_low = round(z_light - 0.05, 3)
        z_light_wall = round(z_light_low - 0.05, 3)

    layers = {
        'cold': z_cold,
        'hot': z_hot,
        'data': z_data,
        'power': z_power,
        'power_b': z_power_b,
        'lighting': z_light,
        'lighting_low': z_light_low,
        'lighting_wall_low': z_light_wall,
    }

    # 6. Convert MEP terminals & equipment from mm -> meters
    terminals: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw_t in mep_spec.get('terminals') or []:
        if not isinstance(raw_t, dict):
            continue
        tid = str(raw_t.get('id') or '').strip()
        if not tid:
            continue
        if tid in seen_ids:                        # never drop an outlet the user can see in 2D: give it its own id
            tid = next(f'{tid}-{n}' for n in range(2, len(seen_ids) + 3) if f'{tid}-{n}' not in seen_ids)
        p_mm = raw_t.get('p')
        if not (isinstance(p_mm, list) and len(p_mm) >= 3):
            continue
        xy_m = to_m_pt(p_mm[:2])
        z_m = round(float(p_mm[2]) / 1000.0, 4)
        sys_name = str(raw_t.get('system') or '')
        if sys_name not in ('cold', 'hot', 'power', 'data', 'lighting'):
            continue

        # Clamp source Z for water main if set to ceiling height
        if sys_name == 'cold' and raw_t.get('role') == 'source' and z_m >= max_ceil - 0.05:
            z_m = z_cold

        term: dict[str, Any] = {
            'id': tid,
            'asset': str(raw_t.get('asset') or sys_name.upper()),
            'system': sys_name,
            'role': str(raw_t.get('role') or 'outlet'),
            'p': [xy_m[0], xy_m[1], z_m],
            'use': str(raw_t.get('use') or tid),
            'basis': str(raw_t.get('basis') or '水电层阶段推导点位，施工前须核定'),
        }
        if raw_t.get('fixture'):
            term['fixture'] = str(raw_t['fixture'])
        if isinstance(raw_t.get('facing'), list) and len(raw_t['facing']) >= 2:
            term['facing'] = [round(float(raw_t['facing'][0]), 4), round(float(raw_t['facing'][1]), 4)]
        if isinstance(raw_t.get('wall_line'), list) and len(raw_t['wall_line']) == 2:
            wa = to_m_pt(raw_t['wall_line'][0])
            wb = to_m_pt(raw_t['wall_line'][1])
            if math.dist(wa, wb) >= 0.08:
                term['wall_line'] = [wa, wb]
        if raw_t.get('device_type'):
            dt = str(raw_t['device_type'])
            dt = {'data': 'network', 'light': 'ceiling_light'}.get(dt, dt)
            if dt in ('socket', 'network', 'tv', 'switch', 'downlight', 'chandelier', 'ceiling_light', 'junction_box'):
                term['device_type'] = dt
        if raw_t.get('conductors') and term['role'] == 'source' and sys_name in ('power', 'data', 'lighting'):
            term['conductors'] = max(1, int(raw_t['conductors']))
        if sys_name == 'lighting' and term['role'] == 'outlet' and term.get('device_type') == 'switch':
            # Embed switch vertical chase 32mm INTO the solid wall (outside room ceiling polygons!)
            # and keep it clear of door lintel headers so 智能建造系統 lighting router connects 100% of switches.
            fx, fy = term.get('facing') or [0.0, 0.0]
            flen = math.hypot(fx, fy)
            if flen > 1e-4:
                ux, uy = fx / flen, fy / flen
                sx, sy = term['p'][0], term['p'][1]
                # Try pushing into the solid wall (-facing) so the vertical conduit clears ceiling polygons by >=25mm
                ceil_polys = [c['poly'] for c in ceilings if c.get('kind') != 'open' and len(c.get('poly') or []) >= 3]
                hdr_polys = [h['poly'] for h in headers if len(h.get('poly') or []) >= 3]

                def _pt_clear_of_ceil_and_hdr(px: float, py: float) -> bool:
                    # Check 22mm square around point against ceiling polygons and 30mm against door headers
                    for ox_c, oy_c in ((0.0, 0.0), (0.022, 0.0), (-0.022, 0.0), (0.0, 0.022), (0.0, -0.022)):
                        if any(_point_in_poly(px + ox_c, py + oy_c, cp) for cp in ceil_polys):
                            return False
                    for ox_h, oy_h in ((0.0, 0.0), (0.04, 0.0), (-0.04, 0.0), (0.0, 0.04), (0.0, -0.04)):
                        if any(_point_in_poly(px + ox_h, py + oy_h, hp) for hp in hdr_polys):
                            return False
                    return True

                wl = term.get('wall_line')
                chosen = None
                for depth in (0.035, 0.050, 0.065, 0.025):
                    cx, cy = sx - ux * depth, sy - uy * depth
                    if _pt_clear_of_ceil_and_hdr(cx, cy):
                        chosen = (cx, cy, depth)
                        break
                if chosen is None and wl and len(wl) == 2:
                    wa, wb = wl[0], wl[1]
                    wlen = math.hypot(wb[0] - wa[0], wb[1] - wa[1])
                    if wlen >= 0.15:
                        tx, ty = (wb[0] - wa[0]) / wlen, (wb[1] - wa[1]) / wlen
                        for shift in (0.15, -0.15, 0.30, -0.30, 0.45, -0.45, 0.60, -0.60):
                            for depth in (0.035, 0.050, 0.065):
                                cx = sx + tx * shift - ux * depth
                                cy = sy + ty * shift - uy * depth
                                if _pt_clear_of_ceil_and_hdr(cx, cy):
                                    chosen = (cx, cy, depth)
                                    break
                            if chosen is not None:
                                break
                if chosen is not None:
                    cx, cy, depth = chosen
                    term['p'][0] = round(cx, 4)
                    term['p'][1] = round(cy, 4)
                    if wl and len(wl) == 2:
                        term['wall_line'] = [
                            [round(wl[0][0] - ux * depth, 4), round(wl[0][1] - uy * depth, 4)],
                            [round(wl[1][0] - ux * depth, 4), round(wl[1][1] - uy * depth, 4)],
                        ]
        if sys_name == 'lighting' and term['role'] == 'outlet' and term.get('device_type') != 'switch':
            rm_name = str(raw_t.get('room') or '')
            c_match = next((c for c in ceilings if c['name'] == rm_name), None)
            has_ceil = bool(c_match and c_match.get('kind') != 'open' and c_match.get('level'))
            surf_z = float(c_match['level']) if has_ceil else round(wall_h, 3)
            term['mount'] = {
                'level': surf_z,
                'has_ceiling': has_ceil,
                'basis': '取自工作台吊顶/板底标高',
            }
            term['p'][2] = round(surf_z + 0.025 if has_ceil else surf_z - 0.025, 4)

        seen_ids.add(tid)
        terminals.append(term)

    equipment: list[dict[str, Any]] = []
    for raw_eq in mep_spec.get('equipment') or []:
        if not isinstance(raw_eq, dict):
            continue
        p_mm = raw_eq.get('p')
        sz_mm = raw_eq.get('size')
        if not (isinstance(p_mm, list) and len(p_mm) >= 3 and isinstance(sz_mm, list) and len(sz_mm) >= 3):
            continue
        xy_m = to_m_pt(p_mm[:2])
        eq_row: dict[str, Any] = {
            'id': str(raw_eq.get('id') or f'EQ-{len(equipment) + 1}'),
            'name': str(raw_eq.get('name') or '设备'),
            'p': [xy_m[0], xy_m[1], round(float(p_mm[2]) / 1000.0, 4)],
            'size': [round(float(v) / 1000.0, 4) for v in sz_mm[:3]],
            'system': str(raw_eq.get('system') or 'power'),
            'basis': str(raw_eq.get('basis') or '工作台定位设备，待现场复核'),
        }
        if isinstance(raw_eq.get('facing'), list) and len(raw_eq['facing']) >= 2:
            eq_row['facing'] = [round(float(raw_eq['facing'][0]), 4), round(float(raw_eq['facing'][1]), 4)]
        equipment.append(eq_row)

    requested_services = [
        s for s in (mep_spec.get('services') or ['cold', 'hot', 'power', 'data', 'lighting'])
        if s in ('cold', 'hot', 'power', 'data', 'lighting')
    ]
    if not requested_services:
        requested_services = ['cold', 'hot', 'power', 'data', 'lighting']

    # 7. Translate kitchen/bathroom drainage pipes and user-specified custom water pipes into explicit 3D `pipes`
    explicit_pipes: list[dict[str, Any]] = []
    water_route_mode = str(mep_spec.get('waterRouteMode') or 'ceiling')
    custom_water_systems: set[str] = set()
    user_paths: dict[str, dict[str, Any]] = {}
    riser_by_room: dict[str, dict[str, Any]] = {}
    for raw_r in mep_spec.get('drainRisers') or []:
        if isinstance(raw_r, dict) and raw_r.get('room') and isinstance(raw_r.get('p'), list) and len(raw_r['p']) >= 2:
            riser_by_room[str(raw_r['room'])] = raw_r

    def _parse_dn_mm(dn_str: Any, default_mm: int) -> int:
        m = re.search(r'(\d+)', str(dn_str or ''))
        return max(16, min(160, int(m.group(1)))) if m else default_mm

    def _dedup_3d_pts(pts3: list[list[float]]) -> list[list[float]]:
        out: list[list[float]] = []
        for p in pts3:
            if not out or math.dist(out[-1], p) > 1e-4:
                out.append([round(p[0], 4), round(p[1], 4), round(p[2], 4)])
        return out

    # Emit drainage riser sink terminals on demand per riser asset
    emitted_riser_sinks: dict[str, list[float]] = {}
    taps: dict[str, list[tuple[float, float]]] = {}          # per riser: height and size of the branches already tapped in
    for p_idx, raw_p in enumerate(mep_spec.get('waterPipes') or [], start=1):
        if not isinstance(raw_p, dict):
            continue
        sys_name = str(raw_p.get('system') or '')
        pts_mm = raw_p.get('points') or []
        if len(pts_mm) < 2:
            continue
        is_custom = bool(raw_p.get('custom'))
        if sys_name not in ('drain', 'cold', 'hot'):
            continue
        # Only pass explicit pipes for: (a) kitchen/bathroom drainage pipes, and (b) user-specified custom water pipes
        if sys_name in ('cold', 'hot') and not is_custom:
            continue

        pts_xy = [to_m_pt(p) for p in pts_mm if isinstance(p, (list, tuple)) and len(p) >= 2]
        if len(pts_xy) < 2:
            continue
        room_name = str(raw_p.get('room') or '')

        if sys_name == 'drain':
            outer_mm = _parse_dn_mm(raw_p.get('dn'), 50)
            outer_m = outer_mm / 1000.0
            is_bath_rm = (room_kinds.get(room_name) or room_kind(room_name)) == 'bathroom'
            total_xy = sum(math.dist(a, b) for a, b in zip(pts_xy, pts_xy[1:]))
            if total_xy < 0.08:
                continue
            slope = 0.02
            if is_bath_rm:
                # Keep inside bathroom drop-slab backfill safely above structure_top (-bath_drop) and below finish (0.0)
                z_min = -bath_drop + outer_m * 0.5 + 0.015
                z_max = -outer_m * 0.5 - 0.015
                if z_max < z_min:
                    z_start = round(-bath_drop * 0.5, 4)
                    slope = 0.015
                else:
                    z_start = round(min(z_max, max(z_min + slope * total_xy, -0.075)), 4)
                    if z_start - slope * total_xy < z_min:
                        slope = max(0.012, (z_start - z_min) / max(total_xy, 0.1))
            elif str(raw_p.get('mount') or '') == 'floor':
                # Kitchen/balcony recessed floor-drain / kickspace pipe safely below finished floor (z < 0, no furniture clipping!)
                z_start = -0.040
                slope = 0.015
            else:
                # Kitchen/balcony cabinet-back wall drain sloping gently into riser
                z_start = round(max(0.16, float(raw_p.get('z') or 180) / 1000.0), 4)
                if z_start - slope * total_xy < 0.06:
                    z_start = round(0.06 + slope * total_xy, 4)

            pts3: list[list[float]] = []
            acc = 0.0
            for i, xy in enumerate(pts_xy):
                if i > 0:
                    acc += math.dist(pts_xy[i - 1], xy)
                pts3.append([xy[0], xy[1], round(z_start - slope * acc, 4)])
            pts3 = _dedup_3d_pts(pts3)
            if len(pts3) < 2:
                continue

            riser = riser_by_room.get(room_name)
            asset_id = str(riser.get('id') if riser else f'DR-{p_idx:02d}')
            riser_dn = _parse_dn_mm(riser.get('dn') if riser else None, 110 if is_bath_rm else 75)
            riser_dn = max(riser_dn, outer_mm)
            riser_z_low = round(-bath_drop + 0.065, 4) if (is_bath_rm and bath_drop >= 0.14) else (-0.12 if (is_bath_rm or str(raw_p.get('mount') or '') == 'floor') else 0.04)
            riser_z_top = round(wall_h - 0.10, 4)
            riser_xy = to_m_pt(riser['p']) if riser else pts3[-1][:2]
            sink_pt = emitted_riser_sinks.get(asset_id)
            if sink_pt is None:
                sink_pt = [riser_xy[0], riser_xy[1], min(riser_z_low, round(pts3[-1][2] - 0.03, 4))]
                emitted_riser_sinks[asset_id] = sink_pt
                sink_id = f'{asset_id}-立管'
                if sink_id not in seen_ids:
                    seen_ids.add(sink_id)
                    terminals.append({
                        'id': sink_id,
                        'asset': asset_id,
                        'system': 'drain',
                        'role': 'sink',
                        'p': list(sink_pt),
                        'use': f'{room_name}·排水立管',
                        'basis': '厨卫自动标记/用户指定排水立管',
                    })
                # Emit the vertical riser stack pipe itself so DN50 & DN110 branches tap into DN110/DN75 stack without diameter reduction!
                top_pt = [riser_xy[0], riser_xy[1], riser_z_top]
                top_id = f'{asset_id}-顶'
                if top_id not in seen_ids:
                    seen_ids.add(top_id)
                    terminals.append({
                        'id': top_id,
                        'asset': asset_id,
                        'system': 'drain',
                        'role': 'outlet',
                        'p': list(top_pt),
                        'use': f'{room_name}·立管上穿板',
                        'basis': '排水立管上穿顶板端',
                    })
                explicit_pipes.append({
                    'id': f'{asset_id}-STACK',
                    'asset': asset_id,
                    'system': 'drain',
                    'profile': f'pvc{riser_dn}',
                    'points': [top_pt, list(sink_pt)],
                    'outer_mm': riser_dn,
                    'insulation_mm': 0,
                    'flow': True,
                    'min_slope': 0.01,
                    'scope': 'existing',
                    'status': 'workbench_auto',
                    'basis': f'{room_name}·排水立管主干 DN{riser_dn}（厨卫自动标记）',
                })
            # Tap branch cleanly onto the vertical riser stack at its own elevation (no DN110-into-DN50 collision!)
            tap_z = round(pts3[-1][2] - (0.005 if outer_mm < riser_dn else 0.015), 4)
            if tap_z <= sink_pt[2]:
                tap_z = round(sink_pt[2] + (0.02 if outer_mm < riser_dn else 0.005), 4)
                # Shift the whole branch upward by the same delta to guarantee monotonic downward slope (never reverse slope!)
                dz_lift = tap_z - pts3[-1][2]
                if dz_lift > 0:
                    for q in pts3:
                        q[2] = round(q[2] + dz_lift, 4)
            if math.dist(pts3[-1][:2], sink_pt[:2]) <= 0.25:
                if math.dist(pts3[-1][:2], sink_pt[:2]) > 1e-4:
                    pts3.append([sink_pt[0], sink_pt[1], tap_z])
                else:
                    pts3[-1] = [sink_pt[0], sink_pt[1], pts3[-1][2]]
                pts3 = _dedup_3d_pts(pts3)
                # Every branch has its own tee: no two of them enter the stack at one height (the larger one goes lower)
                used = taps.setdefault(asset_id, [])
                step = 0.0
                while any(abs(pts3[-1][2] - step - z) < 0.012 for z, od in used if od != outer_mm) and abs(step) < 0.08:
                    step += 0.004 if outer_mm >= max(od for _, od in used) else -0.004
                if step and pts3[-1][2] - step > sink_pt[2]:
                    for q in (pts3 if step < 0 else pts3[-1:]):
                        q[2] = round(q[2] - step, 4)
                used.append((pts3[-1][2], outer_mm))

            start_id = f'DR-IN-{p_idx:02d}'
            if start_id not in seen_ids:
                seen_ids.add(start_id)
                terminals.append({
                    'id': start_id,
                    'asset': asset_id,
                    'system': 'drain',
                    'role': 'outlet',
                    'p': list(pts3[0]),
                    'use': str(raw_p.get('label') or f'{room_name}·排水口'),
                    'basis': '厨卫自动标记排水起点',
                })

            explicit_pipes.append({
                'id': str(raw_p.get('id') or f'DR-{p_idx:02d}'),
                'asset': asset_id,
                'system': 'drain',
                'profile': f'pvc{outer_mm}',
                'points': pts3,
                'outer_mm': outer_mm,
                'insulation_mm': 0,
                'flow': True,
                'min_slope': 0.01,
                'status': 'user_specified' if is_custom else 'workbench_auto',
                'basis': f"{raw_p.get('label') or '厨卫排水管'}（坡度 {slope * 100:.1f}%，自动标记）",
            })
        else:
            # User-specified custom cold or hot water pipe
            outer_mm = _parse_dn_mm(raw_p.get('dn'), 25 if sys_name == 'cold' else 20)
            if raw_p.get('targetId') in seen_ids and water_route_mode != 'custom-only':
                # it serves one outlet: the solver takes this route instead of its own, never both
                user_paths[str(raw_p['targetId'])] = {'points': pts_xy, 'outer_mm': outer_mm}
                continue
            custom_water_systems.add(sys_name)
            insul_mm = 10 if sys_name == 'hot' else 0
            default_z_m = z_cold if sys_name == 'cold' else z_hot
            z_m = round(float(raw_p.get('z')) / 1000.0, 4) if raw_p.get('z') is not None else default_z_m
            pts3 = _dedup_3d_pts([[xy[0], xy[1], z_m] for xy in pts_xy])
            if len(pts3) < 2:
                continue
            if water_route_mode == 'custom-only':
                asset_id = f"{'CW' if sys_name == 'cold' else 'HW'}-USR-{p_idx:02d}"
                for tid, role, pt3 in ((f'{asset_id}-起', 'source', pts3[0]), (f'{asset_id}-终', 'outlet', pts3[-1])):
                    if tid not in seen_ids:
                        seen_ids.add(tid)
                        terminals.append({
                            'id': tid,
                            'asset': asset_id,
                            'system': sys_name,
                            'role': role,
                            'p': list(pt3),
                            'use': str(raw_p.get('label') or f'用户指定{sys_name}'),
                            'basis': '用户在水电层手动指定的水管路径',
                        })
            else:
                # Coexist cleanly with auto-routed CW/HW tree on the same asset without double-routing
                asset_id = 'CW' if sys_name == 'cold' else 'HW'
            explicit_pipes.append({
                'id': str(raw_p.get('id') or f'{asset_id}-U{p_idx:02d}'),
                'asset': asset_id,
                'system': sys_name,
                'profile': f'ppr{outer_mm}',
                'points': pts3,
                'outer_mm': outer_mm,
                'insulation_mm': insul_mm,
                'status': 'user_specified',
                'basis': f"{raw_p.get('label') or '用户指定水管'}（手动指定走向，已纳入三维碰撞与算量）",
            })

    if water_route_mode == 'custom-only':
        requested_services = [s for s in requested_services if s not in custom_water_systems]
        if not requested_services:
            requested_services = ['power', 'data', 'lighting']

    fingerprint = sha256(json.dumps({'name': project_name, 'ox': ox, 'oy': oy, 'rooms': len(rooms)}, sort_keys=True).encode()).hexdigest()

    return {
        'schema': 'construction-case/1',
        'units': 'm',
        'id': 'atlas-project',
        'name': project_name,
        'source_kind': 'real_plan',
        'wall_h': round(wall_h, 3),
        'walls': walls,
        'wall_solids': wall_solids,
        'windows': windows,
        'layout_doors': layout_doors,
        'rooms': rooms,
        'openings': openings,
        'ceilings': ceilings,
        'beams': beams,
        'columns': columns,
        'floors': floors,
        'roof': {
            'slabs': slabs,
            'headers': headers,
            'unknown_steps': [],
            'status': '层高、梁底与卫生间降板按工作台预设推导，施工前须实测确认',
        },
        'furniture': furniture,
        'equipment': equipment,
        'pipes': explicit_pipes,
        'user_paths': user_paths,
        'terminals': terminals,
        'layers': layers,
        'services': requested_services,
        'pending': [
            f'本三维机电方案由 水电层点位与用户指定/厨卫自动管路推导并经 {CHINOTTO_NAME} 引擎求解；层高、梁底、降板与管材选型施工前须现场核定',
        ],
        'provenance': {
            'source': f'工作台 · {project_name}',
            'source_sha256': fingerprint,
            'origin_mm': [ox, oy],
        },
    }


def solve_mep(payload: dict[str, Any], on_progress=None) -> dict[str, Any]:
    """Build `construction-case/1` and solve via native `Chinotto v03` engine ."""
    def notify(pct: int, label: str) -> None:
        if callable(on_progress):
            try:
                on_progress(pct, label)
            except Exception:
                pass

    t0 = time.monotonic()
    notify(6, f'{CHINOTTO_NAME} 正在转换户型墙体、吊顶与家具水电点位…')
    case_data = build_construction_case(payload)
    mep_spec = payload.get('mepSpec') or {}
    water_mode = str(mep_spec.get('waterRouteMode') or 'ceiling')

    solved = chinotto_solve(case_data, water_route_mode=water_mode, on_progress=notify)

    scene = solved['scene']
    report = solved['report']
    viewer_data = solved['viewerData']
    csv_text = solved['csv']
    engine_name = solved.get('engine') or CHINOTTO_NAME

    clashes = len(report.get('clashes') or [])
    space_issues = len(report.get('space_issues') or [])
    support_issues = len(report.get('support_issues') or [])
    network_issues = len(report.get('network_issues') or [])
    slope_issues = len(report.get('slope_issues') or [])
    bend_geom = sum(1 for b in (report.get('bend_issues') or []) if b.get('status') == 'geometry')
    unrouted = list(report.get('unrouted') or [])
    missing = list(report.get('missing_inputs') or [])
    quantities = list(report.get('quantities') or [])
    total_m = round(sum(float(q.get('centerline_m') or 0.0) for q in quantities), 2)
    total_supports = sum(int(q.get('support_count') or 0) for q in quantities)

    summary = {
        'engine': engine_name,
        'status': report.get('routing_status', 'review_required'),
        'elapsedMs': round((time.monotonic() - t0) * 1000),
        'pipes': len(scene.get('pipes') or []),
        'terminals': len(scene.get('terminals') or []),
        'supports': total_supports,
        'totalMeters': total_m,
        'clashes': clashes,
        'spaceIssues': space_issues,
        'supportIssues': support_issues,
        'networkIssues': network_issues,
        'slopeIssues': slope_issues,
        'bendIssues': bend_geom,
        'issueTotal': clashes + space_issues + support_issues + network_issues + slope_issues + bend_geom,
        'unrouted': unrouted,
        'missing': missing,
        'quantities': quantities,
        'wireQuantities': report.get('wire_quantities') or [],
        'pending': (scene.get('pending') or [])[:12],
    }

    ver = MEP_STORE.save(
        project_name=case_data['name'],
        case_data=case_data,
        viewer_data=viewer_data,
        csv_text=csv_text,
        summary=summary,
    )
    return {
        'ok': True,
        'version': ver,
        'engine': engine_name,
        'scene': scene,
        'report': report,
        'systems': ATLAS_SYSTEMS,
        'catalog': solved.get('catalog') or _load_catalog(),
        'summary': summary,
    }
