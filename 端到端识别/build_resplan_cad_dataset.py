"""Synthesize realistic Chinese CAD vector graphs (.npz) from ResPlan (CC BY 4.0) + CubiCasa5K (skv4),
enriched with real AntPlan furniture footprints and CAD floating-symbol hard negatives (entrance arrows,
mascot/logo clusters, north arrows, threshold lines, corner pipes).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))

from build_msd_cad_dataset import (
    DOOR_SINGLE_CLS,
    DOOR_SLIDING_CLS,
    FLUE_CLS,
    OTHER_CLS,
    WALL_CLS,
    WIN_CLS,
    _add_arc,
    _add_circle,
    _add_line,
    _draw_door,
    _draw_window,
    _iter_polys,
)
from build_survey_dataset import save_shard
from dxf_predict import build_tile_graph, tile_windows
from vector_net import TARGET_CLASSES


def _rect_poly(a: tuple[float, float], b: tuple[float, float], thick: float) -> Polygon | None:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    if L < 5.0:
        return None
    ht = max(thick * 0.5, 25.0)
    nx, ny = -dy / L * ht, dx / L * ht
    p = Polygon([
        (a[0] + nx, a[1] + ny),
        (b[0] + nx, b[1] + ny),
        (b[0] - nx, b[1] - ny),
        (a[0] - nx, a[1] - ny),
    ])
    return p if p.is_valid and p.area > 100.0 else None


def load_antplan_furniture_pool(antplan_dir: Path, max_files: int = 120) -> list[tuple[float, float, str]]:
    """Extract real (width_mm, height_mm, name) furniture dimensions from AntPlan SVGs."""
    pool: list[tuple[float, float, str]] = []
    svg_dir = antplan_dir / 'svg'
    if not svg_dir.exists():
        return pool
    for svg_p in sorted(svg_dir.glob('*.svg'))[:max_files]:
        try:
            root = ET.parse(svg_p).getroot()
        except Exception:
            continue
        wall_ts = []
        for g in root:
            if g.attrib.get('id') == 'structure':
                for el in g:
                    if el.tag.endswith('rect') and el.attrib.get('fill') == 'rgb(40, 40, 40)':
                        t = min(float(el.attrib.get('width', 0)), float(el.attrib.get('height', 0)))
                        if t > 2.0:
                            wall_ts.append(t)
        wall_ts.sort()
        med_t = wall_ts[len(wall_ts) // 2] if wall_ts else 35.0
        scale = max(2.0, min(18.0, 200.0 / max(med_t, 5.0)))
        for g in root:
            if g.attrib.get('id') == 'furniture':
                for el in g:
                    if el.tag.endswith('rect'):
                        w = float(el.attrib.get('width', 0)) * scale
                        h = float(el.attrib.get('height', 0)) * scale
                        if 250.0 <= min(w, h) <= 2400.0 and max(w, h) <= 3200.0:
                            pool.append((w, h, 'furn'))
    return pool


def _inject_entrance_arrow_and_mascot(
    prims: list, cx: float, cy: float, ang: float, rng: random.Random, with_mascot: bool = True,
) -> None:
    """Inject realistic Chinese CAD entrance arrow (||>) + optional dense cartoon mascot/icon cluster."""
    ca, sa = math.cos(ang), math.sin(ang)

    def tf(lx: float, ly: float) -> tuple[float, float]:
        return (cx + lx * ca - ly * sa, cy + lx * sa + ly * ca)

    # 1. Double parallel vertical bars + chevron triangle (||>) — exact hard negative for wall bars!
    bar_h = rng.uniform(320.0, 620.0)
    bar_w = rng.uniform(35.0, 85.0)
    gap = rng.uniform(35.0, 75.0)
    n_bars = rng.choice([1, 2, 2])
    cur_x = -bar_w * n_bars - gap
    for _ in range(n_bars):
        x0, x1 = cur_x, cur_x + bar_w
        y0, y1 = -bar_h * 0.5, bar_h * 0.5
        corners = [tf(x0, y0), tf(x1, y0), tf(x1, y1), tf(x0, y1)]
        for k in range(4):
            _add_line(prims, corners[k], corners[(k + 1) % 4], OTHER_CLS)
        cur_x += bar_w + gap

    # Chevron / arrowhead
    tip_len = rng.uniform(180.0, 380.0)
    base_x = cur_x
    pts_tri = [tf(base_x, -bar_h * 0.5), tf(base_x + tip_len, 0.0), tf(base_x, bar_h * 0.5)]
    _add_line(prims, pts_tri[0], pts_tri[1], OTHER_CLS)
    _add_line(prims, pts_tri[1], pts_tri[2], OTHER_CLS)
    _add_line(prims, pts_tri[2], pts_tri[0], OTHER_CLS)
    if rng.random() < 0.6:
        # Double-outlined arrowhead
        off = rng.uniform(25.0, 55.0)
        pts_in = [tf(base_x + off, -bar_h * 0.36), tf(base_x + tip_len - off * 1.2, 0.0), tf(base_x + off, bar_h * 0.36)]
        _add_line(prims, pts_in[0], pts_in[1], OTHER_CLS)
        _add_line(prims, pts_in[1], pts_in[2], OTHER_CLS)
        _add_line(prims, pts_in[2], pts_in[0], OTHER_CLS)

    # 2. Dense short-polyline cartoon mascot / logo cluster beside the arrow
    if with_mascot:
        mx = -bar_w * n_bars - gap - rng.uniform(160.0, 280.0)
        my = rng.uniform(-60.0, 60.0)
        n_loops = rng.randint(2, 4)
        for _ in range(n_loops):
            rx = rng.uniform(45.0, 145.0)
            ry = rng.uniform(40.0, 130.0)
            ox = mx + rng.uniform(-90.0, 90.0)
            oy = my + rng.uniform(-90.0, 90.0)
            n_v = rng.randint(8, 16)
            ring = []
            for k in range(n_v):
                th = math.tau * k / n_v
                jit = rng.uniform(0.72, 1.28)
                ring.append(tf(ox + rx * jit * math.cos(th), oy + ry * jit * math.sin(th)))
            for k in range(n_v):
                _add_line(prims, ring[k], ring[(k + 1) % n_v], OTHER_CLS)
        for _ in range(rng.randint(2, 5)):
            _add_circle(prims, *tf(mx + rng.uniform(-100, 100), my + rng.uniform(-100, 100)), rng.uniform(18.0, 65.0), OTHER_CLS)


def _inject_compass_or_index(prims: list, cx: float, cy: float, rng: random.Random) -> None:
    """Inject floating north arrow / elevation mark / index bubble (OTHER_CLS)."""
    r = rng.uniform(120.0, 260.0)
    _add_circle(prims, cx, cy, r, OTHER_CLS)
    ang = rng.uniform(0.0, math.tau)
    ca, sa = math.cos(ang), math.sin(ang)
    # Crosshairs + pointer triangle
    _add_line(prims, (cx - r * 1.3 * ca, cy - r * 1.3 * sa), (cx + r * 1.3 * ca, cy + r * 1.3 * sa), OTHER_CLS)
    _add_line(prims, (cx + r * 1.3 * sa, cy - r * 1.3 * ca), (cx - r * 1.3 * sa, cy + r * 1.3 * ca), OTHER_CLS)
    tip = (cx + r * 1.0 * ca, cy + r * 1.0 * sa)
    bl = (cx - r * 0.45 * ca - r * 0.45 * sa, cy - r * 0.45 * sa + r * 0.45 * ca)
    br = (cx - r * 0.45 * ca + r * 0.45 * sa, cy - r * 0.45 * sa - r * 0.45 * ca)
    _add_line(prims, tip, bl, OTHER_CLS)
    _add_line(prims, tip, br, OTHER_CLS)
    _add_line(prims, bl, br, OTHER_CLS)


def _inject_furniture_box(
    prims: list, cx: float, cy: float, w: float, h: float, ang: float, rng: random.Random,
) -> None:
    """Render a realistic CAD furniture block (outer box + inner cushion/frame lines) as OTHER_CLS."""
    ca, sa = math.cos(ang), math.sin(ang)

    def tf(lx: float, ly: float) -> tuple[float, float]:
        return (cx + lx * ca - ly * sa, cy + lx * sa + ly * ca)

    hw, hh = w * 0.5, h * 0.5
    c = [tf(-hw, -hh), tf(hw, -hh), tf(hw, hh), tf(-hw, hh)]
    for k in range(4):
        _add_line(prims, c[k], c[(k + 1) % 4], OTHER_CLS)
    # Add internal CAD details (double-line armrest/headboard/table-frame — classic wall false-positive trap!)
    style = rng.choice(['double_border', 'bed', 'sofa', 'cabinet'])
    if style == 'double_border':
        ins = min(w, h) * rng.uniform(0.10, 0.22)
        if w - 2 * ins > 120.0 and h - 2 * ins > 120.0:
            ic = [tf(-hw + ins, -hh + ins), tf(hw - ins, -hh + ins), tf(hw - ins, hh - ins), tf(-hw + ins, hh - ins)]
            for k in range(4):
                _add_line(prims, ic[k], ic[(k + 1) % 4], OTHER_CLS)
    elif style == 'bed':
        hb = h * 0.14
        _add_line(prims, tf(-hw, hh - hb), tf(hw, hh - hb), OTHER_CLS)
        _add_line(prims, tf(-hw, hh * 0.2), tf(hw, hh * 0.2), OTHER_CLS)
        # Two pillows
        pw, ph = w * 0.36, h * 0.16
        for sx in (-0.25, 0.25):
            px0, px1 = sx * w - pw * 0.5, sx * w + pw * 0.5
            py0, py1 = hh - hb - ph - 30.0, hh - hb - 30.0
            if py0 > -hh:
                pc = [tf(px0, py0), tf(px1, py0), tf(px1, py1), tf(px0, py1)]
                for k in range(4):
                    _add_line(prims, pc[k], pc[(k + 1) % 4], OTHER_CLS)
    elif style == 'sofa':
        arm = min(w, h) * 0.18
        _add_line(prims, tf(-hw + arm, -hh), tf(-hw + arm, hh - arm), OTHER_CLS)
        _add_line(prims, tf(hw - arm, -hh), tf(hw - arm, hh - arm), OTHER_CLS)
        _add_line(prims, tf(-hw + arm, hh - arm), tf(hw - arm, hh - arm), OTHER_CLS)
    else:
        # Cabinet cross or shelf divider
        _add_line(prims, c[0], c[2], OTHER_CLS)


def synthesize_wallfirst_plan(
    obj: dict,
    rng: random.Random,
    furn_pool: list[tuple[float, float, str]],
) -> list[dict]:
    """Convert one ResPlan / CubiCasa5K JSONL record into CAD vector graph tiles."""
    gt = obj.get('gt') or {}
    walls = gt.get('walls') or []
    rooms = gt.get('rooms') or []
    if len(walls) < 4:
        return []
    frame = float(obj.get('frame') or 1024.0)

    # Randomize realistic architectural wall thickness target (135..240 mm)
    thicks = sorted(float(w.get('thickness') or 0) for w in walls if float(w.get('thickness') or 0) > 0.5)
    med_t = thicks[len(thicks) // 2] if thicks else 12.0
    target_mm = rng.uniform(135.0, 240.0)
    scale = max(8.0, min(38.0, target_mm / max(med_t, 2.0)))

    def _pt(p) -> tuple[float, float]:
        return (float(p[0]) * scale, (frame - float(p[1])) * scale)

    wall_polys: list[Polygon] = []
    win_polys: list[Polygon] = []
    door_polys: list[Polygon] = []
    door_centers: list[tuple[float, float, float]] = []

    for w in walls:
        a = _pt(w['start'])
        b = _pt(w['end'])
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        if L < 10.0:
            continue
        ux, uy = dx / L, dy / L
        ang = math.atan2(dy, dx)
        thick = max(80.0, min(420.0, float(w.get('thickness') or med_t) * scale))
        # Extend wall ends slightly by half-thickness so T/L wall corners fuse cleanly with zero notch!
        ext = thick * 0.5
        wp = _rect_poly((a[0] - ux * ext, a[1] - uy * ext), (b[0] + ux * ext, b[1] + uy * ext), thick)
        if wp is not None:
            wall_polys.append(wp)

        for op in w.get('openings') or []:
            c = _pt(op['center'])
            ow = float(op.get('width') or 0) * scale
            if not (250.0 <= ow <= 4800.0):
                continue
            t_c = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy
            t0 = max(0.0, t_c - ow * 0.5)
            t1 = min(L, t_c + ow * 0.5)
            if t1 - t0 < 240.0:
                continue
            oa = (a[0] + ux * t0, a[1] + uy * t0)
            ob = (a[0] + ux * t1, a[1] + uy * t1)
            op_poly = _rect_poly(oa, ob, thick + 8.0)
            if op_poly is None:
                continue
            ot = (op.get('type') or 'door').lower()
            if ot == 'window':
                win_polys.append(op_poly)
            else:
                door_polys.append(op_poly)
                door_centers.append(((oa[0] + ob[0]) * 0.5, (oa[1] + ob[1]) * 0.5, ang))

    if not wall_polys:
        return []

    wall_u = unary_union(wall_polys)
    room_polys: list[tuple[Polygon, str]] = []
    for rm in rooms:
        raw_poly = rm.get('polygon') or []
        if len(raw_poly) < 3:
            continue
        rp = Polygon([_pt(p) for p in raw_poly])
        if not rp.is_valid:
            rp = rp.buffer(0)
        if rp.geom_type == 'Polygon' and rp.area >= 0.8e6:
            room_polys.append((rp, str(rm.get('label') or '').upper()))

    # Optional corner pipe-shaft flues in bath/kitchen corners (30% of eligible rooms)
    flue_polys: list[Polygon] = []
    for rp, lbl in room_polys:
        if lbl in ('BATH', 'BATHROOM', 'TOILET', 'KITCHEN') and rng.random() < 0.30:
            minx, miny, maxx, maxy = rp.bounds
            fw = rng.uniform(320.0, 580.0)
            fh = rng.uniform(280.0, 500.0)
            # Place snugly inside one corner of room
            for cx, cy in [(minx + fw * 0.5, miny + fh * 0.5), (maxx - fw * 0.5, maxy - fh * 0.5)]:
                cand = Polygon([
                    (cx - fw * 0.5, cy - fh * 0.5), (cx + fw * 0.5, cy - fh * 0.5),
                    (cx + fw * 0.5, cy + fh * 0.5), (cx - fw * 0.5, cy + fh * 0.5),
                ])
                if rp.contains(cand.buffer(-10.0)):
                    flue_polys.append(cand)
                    break

    cutters = list(win_polys) + list(door_polys) + list(flue_polys)
    wall_final = wall_u.difference(unary_union(cutters)) if cutters else wall_u
    if wall_final.is_empty:
        return []

    prims: list = []

    # 1. Watertight wall rings (including clean wall-end jambs!)
    for poly in _iter_polys(wall_final):
        if poly.area < 4000.0:
            continue
        simp = poly.simplify(1.5, preserve_topology=True)
        for p2 in _iter_polys(simp):
            if p2.area < 4000.0:
                continue
            for ring in [p2.exterior, *p2.interiors]:
                coords = list(ring.coords)
                for k in range(len(coords) - 1):
                    _add_line(prims, coords[k], coords[k + 1], WALL_CLS, rng)

    # 2. Chinese CAD multi-line windows
    win_style = rng.choices(['4line', '3line', '2line'], weights=[0.50, 0.35, 0.15])[0]
    for wp in win_polys:
        _draw_window(prims, wp, win_style, rng)

    # 3. Doors: 68% bare-shell open doorway, 32% swing/sliding symbol; 30% of bare doorways get a single threshold line (OTHER_CLS)
    for dp in door_polys:
        r = rng.random()
        if r < 0.22:
            _draw_door(prims, dp, 'single', rng)
        elif r < 0.32:
            _draw_door(prims, dp, 'sliding', rng)
        elif r < 0.52:
            # Bare doorway with single thin threshold/sill line (OTHER_CLS) — matches real Chinese survey drawings!
            mrr = dp.minimum_rotated_rectangle
            if mrr.geom_type == 'Polygon':
                c = list(mrr.exterior.coords)[:-1]
                if len(c) == 4:
                    e0 = math.hypot(c[1][0] - c[0][0], c[1][1] - c[0][1])
                    e1 = math.hypot(c[2][0] - c[1][0], c[2][1] - c[1][1])
                    if e0 >= e1:
                        _add_line(prims, c[0], c[1], OTHER_CLS)
                    else:
                        _add_line(prims, c[1], c[2], OTHER_CLS)

    # 4. Flues with box + X or / diagonal
    for fp in flue_polys:
        coords = list(fp.exterior.coords)[:-1]
        for k in range(len(coords)):
            _add_line(prims, coords[k], coords[(k + 1) % len(coords)], FLUE_CLS)
        if len(coords) == 4:
            _add_line(prims, coords[0], coords[2], FLUE_CLS)
            if rng.random() < 0.7:
                _add_line(prims, coords[1], coords[3], FLUE_CLS)

    # 5. Hard-negative CAD clutter & floating symbols (ALL OTHER_CLS!)
    # 5a. Floating entrance arrow ||> + mascot cluster (55% of plans!)
    if door_centers and rng.random() < 0.55:
        dcx, dcy, dang = rng.choice(door_centers)
        # Place right near doorway center or offset 300-700mm perpendicular into foyer
        off = rng.uniform(-550.0, 550.0)
        nx, ny = -math.sin(dang), math.cos(dang)
        _inject_entrance_arrow_and_mascot(
            prims,
            dcx + nx * off,
            dcy + ny * off,
            dang + rng.choice([0.0, math.pi * 0.5, math.pi, -math.pi * 0.5]),
            rng,
            with_mascot=(rng.random() < 0.70),
        )

    # 5b. Floating north arrow / index bubble inside largest room or outside plan (45% of plans)
    if room_polys and rng.random() < 0.45:
        rp, _ = rng.choice(room_polys)
        pt = rp.representative_point()
        _inject_compass_or_index(prims, pt.x, pt.y, rng)

    # 5c. Real AntPlan furniture footprints inside rooms (45% of plans — teaches furniture != wall!)
    if furn_pool and room_polys and rng.random() < 0.45:
        n_rooms_furn = min(len(room_polys), rng.randint(1, 3))
        for rp, _ in rng.sample(room_polys, n_rooms_furn):
            inner = rp.buffer(-220.0)
            if inner.is_empty or inner.area < 1.2e6:
                continue
            for _ in range(rng.randint(1, 3)):
                fw, fh, _ = rng.choice(furn_pool)
                minx, miny, maxx, maxy = inner.bounds
                if maxx - minx < fw * 0.8 or maxy - miny < fh * 0.8:
                    continue
                fx = rng.uniform(minx + fw * 0.3, maxx - fw * 0.3)
                fy = rng.uniform(miny + fh * 0.3, maxy - fh * 0.3)
                fbox = Polygon([
                    (fx - fw * 0.5, fy - fh * 0.5), (fx + fw * 0.5, fy - fh * 0.5),
                    (fx + fw * 0.5, fy + fh * 0.5), (fx - fw * 0.5, fy + fh * 0.5),
                ])
                if not fbox.intersects(wall_final.buffer(20.0)):
                    _inject_furniture_box(prims, fx, fy, fw, fh, rng.choice([0.0, math.pi * 0.5]), rng)

    # 5d. Corner drain-pipe circles (40% of plans)
    if room_polys and rng.random() < 0.40:
        for rp, lbl in room_polys:
            if lbl in ('BATH', 'BATHROOM', 'TOILET', 'KITCHEN', 'BALCONY') and rng.random() < 0.6:
                c0 = list(rp.exterior.coords)[0]
                pt = rp.representative_point()
                dx, dy = pt.x - c0[0], pt.y - c0[1]
                d = math.hypot(dx, dy) + 1e-6
                _add_circle(prims, c0[0] + dx / d * 130.0, c0[1] + dy / d * 130.0, rng.uniform(45.0, 85.0), OTHER_CLS)

    if len(prims) < 12:
        return []

    pts_arr = np.array([p[0] for p in prims], dtype=np.float64)
    ptype_arr = np.array([p[1] for p in prims], dtype=np.int8)
    len_arr = np.array([p[2] for p in prims], dtype=np.float64)
    rad_arr = np.array([p[3] for p in prims], dtype=np.float64)
    sw_arr = np.array([p[4] for p in prims], dtype=np.float64)
    y_arr = np.array([p[5] for p in prims], dtype=np.int16)

    # Random dihedral augmentation (90 deg rotation + flip)
    rot_k = rng.randint(0, 3)
    for _ in range(rot_k):
        pts_arr = np.stack([-pts_arr[..., 1], pts_arr[..., 0]], axis=-1)
    if rng.random() < 0.5:
        pts_arr[..., 0] = -pts_arr[..., 0]

    P = {
        'pts': pts_arr,
        'ptype': ptype_arr,
        'length': len_arr,
        'radius': rad_arr,
        'sweep': sw_arr,
        'dash': np.zeros(len(prims), dtype=bool),
    }
    mid = pts_arr.mean(1)
    src_id = str(obj.get('id') or 'resplan')
    tiles_out: list[dict] = []
    for win, tidx in tile_windows(mid):
        yi = y_arr[tidx]
        if int((yi == WALL_CLS).sum()) < 12:
            continue
        x, ei, ea = build_tile_graph(P, tidx, win)
        ne = ei.shape[1]
        same_struct = ((yi[ei[0]] == yi[ei[1]]) & (yi[ei[0]] != OTHER_CLS)).astype(np.uint8) if ne else np.zeros(0, dtype=np.uint8)
        emask = ((yi[ei[0]] != OTHER_CLS) | (yi[ei[1]] != OTHER_CLS)) if ne else np.zeros(0, dtype=bool)
        tiles_out.append({
            'x': x.astype(np.float32),
            'pts': pts_arr[tidx].astype(np.float32),
            'ptype': ptype_arr[tidx].astype(np.int8),
            'y': yi.astype(np.int16),
            'inst': np.full(len(tidx), -1, dtype=np.int32),
            'raw': np.full(len(tidx), -1, dtype=np.int16),
            'edge_index': ei.astype(np.int32),
            'edge_attr': ea.astype(np.float32),
            'edge_y': same_struct,
            'edge_mask': emask,
            'source': src_id,
            'human_corrected': False,
        })
    return tiles_out


def build_split(
    jsonl_items: list[tuple[Path, int]],
    out_dir: Path,
    prefix: str,
    furn_pool: list[tuple[float, float, str]],
    seed: int = 42,
    shard_size: int = 500,
) -> tuple[int, int]:
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob(f'{prefix}-*.npz'):
        old.unlink()

    buf: list[dict] = []
    shard_idx = 0
    total_plans = 0
    total_tiles = 0
    cls_counts = np.zeros(len(TARGET_CLASSES), dtype=np.int64)

    for jp, max_n in jsonl_items:
        if not jp.exists():
            continue
        rows = []
        with jp.open('r', encoding='utf-8') as f:
            for ln in f:
                if not ln.strip():
                    continue
                obj = json.loads(ln)
                if obj.get('watertight', False):
                    rows.append(obj)
        rng.shuffle(rows)
        rows = rows[:max_n]
        for obj in rows:
            tiles = synthesize_wallfirst_plan(obj, rng, furn_pool)
            if not tiles:
                continue
            total_plans += 1
            for t in tiles:
                buf.append(t)
                total_tiles += 1
                for c in range(len(TARGET_CLASSES)):
                    cls_counts[c] += int((t['y'] == c).sum())
                if len(buf) >= shard_size:
                    save_shard(buf, out_dir / f'{prefix}-{shard_idx:05d}.npz')
                    buf.clear()
                    shard_idx += 1

    if buf:
        save_shard(buf, out_dir / f'{prefix}-{shard_idx:05d}.npz')
    print(
        f'[{prefix}] plans={total_plans} tiles={total_tiles} | '
        f'wall={cls_counts[WALL_CLS]} win={cls_counts[WIN_CLS]} '
        f'door={cls_counts[DOOR_SINGLE_CLS]+cls_counts[DOOR_SLIDING_CLS]} '
        f'flue={cls_counts[FLUE_CLS]} other={cls_counts[OTHER_CLS]}',
        flush=True,
    )
    return total_plans, total_tiles


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--resplan-train', type=int, default=2400)
    ap.add_argument('--resplan-val', type=int, default=250)
    ap.add_argument('--cubicasa-train', type=int, default=600)
    ap.add_argument('--cubicasa-val', type=int, default=100)
    ap.add_argument('--out', default=str(BASE_DIR / '数据/resplan_cad'))
    args = ap.parse_args()

    t0 = time.time()
    furn_pool = load_antplan_furniture_pool(BASE_DIR / '数据/antplan')
    print(f'Loaded {len(furn_pool)} AntPlan real furniture footprints.', flush=True)

    out_root = Path(args.out)
    build_split(
        [
            (BASE_DIR / '数据/resplan/train.jsonl', args.resplan_train),
            (BASE_DIR / '数据/cubicasa5k/train.jsonl', args.cubicasa_train),
        ],
        out_root / 'train', 'resplan', furn_pool, seed=2026,
    )
    build_split(
        [
            (BASE_DIR / '数据/resplan/val.jsonl', args.resplan_val),
            (BASE_DIR / '数据/cubicasa5k/val.jsonl', args.cubicasa_val),
        ],
        out_root / 'val', 'resplan', furn_pool, seed=2027,
    )
    print(f'Done in {time.time() - t0:.1f}s -> {out_root}', flush=True)


if __name__ == '__main__':
    main()
