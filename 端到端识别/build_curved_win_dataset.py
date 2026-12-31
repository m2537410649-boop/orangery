"""Synthesize realistic Chinese CAD vector graphs (.npz) featuring curved balcony & bay windows
(U-shaped dual-fillet balconies, L-shaped corner-fillet windows, and wide circular bow windows)
attached cleanly onto real ResPlan/CubiCasa5K apartment plans.

Crucially includes:
- 2-line (outer + inner solid arcs, mimicking dashed middle glass rails skipped at inference),
  3-line, and 4-line concentric arc window styles across r_in = 250..3500 mm & thick = 100..280 mm;
- Contrastive 90-deg interior single-door arcs (r = 600..950 mm) in the SAME tiles so the network
  learns the exact distinction between concentric window arcs (inner + outer) vs isolated door arcs;
- Realistic corner `+` crosshair drain pipes, optional indoor curtain waves, and AntPlan clutter.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from pathlib import Path

import numpy as np
from shapely.geometry import Polygon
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
from build_resplan_cad_dataset import (
    _inject_entrance_arrow_and_mascot,
    _rect_poly,
    load_antplan_furniture_pool,
)
from build_survey_dataset import save_shard
from dxf_predict import build_tile_graph, tile_windows
from vector_net import TARGET_CLASSES


def _add_crosshair_pipe(prims: list, cx: float, cy: float, r: float) -> None:
    """Drain pipe circle with `+` crosshair (exact match to Chinese survey CAD)."""
    _add_circle(prims, cx, cy, r, OTHER_CLS)
    _add_line(prims, (cx - r, cy), (cx + r, cy), OTHER_CLS)
    _add_line(prims, (cx, cy - r), (cx, cy + r), OTHER_CLS)


def _draw_curtain_wave(
    prims: list, a: tuple[float, float], b: tuple[float, float],
    nx: float, ny: float, offset_mm: float, rng: random.Random,
) -> None:
    """Optional indoor curtain wavy polyline parallel to a window (OTHER_CLS)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    if L < 600.0:
        return
    ux, uy = dx / L, dy / L
    amp = rng.uniform(25.0, 55.0)
    step = rng.uniform(75.0, 140.0)
    n_pts = max(6, int(L / step))
    pts = []
    for k in range(n_pts + 1):
        t = L * k / n_pts
        w = amp * (1.0 if k % 2 == 0 else -1.0)
        pts.append((a[0] + ux * t + nx * (offset_mm + w), a[1] + uy * t + ny * (offset_mm + w)))
    for k in range(len(pts) - 1):
        _add_line(prims, pts[k], pts[k + 1], OTHER_CLS)


def _attach_u_balcony(
    prims: list,
    a: tuple[float, float],
    b: tuple[float, float],
    out_n: tuple[float, float],
    thick: float,
    fracs: tuple[float, ...],
    rng: random.Random,
) -> None:
    """Attach a rounded U-shaped curved balcony window protruding outward from wall segment a->b.

    Exact geometry matching Chinese curved balconies:
      a -> left straight -> 90° left fillet arc -> front straight -> 90° right fillet arc -> right straight -> b
    """
    dx, dy = b[0] - a[0], b[1] - a[1]
    span = math.hypot(dx, dy)
    if span < 2000.0:
        return
    ux, uy = dx / span, dy / span
    nx, ny = out_n

    # Local frame: origin at a; +X along u (0..span), +Y along out_n (0..depth)
    # Determine orientation sign so local CCW arcs map cleanly
    det = ux * ny - uy * nx  # +1 if (u, n) is right-handed, -1 if left-handed

    def to_world(lx: float, ly: float) -> tuple[float, float]:
        return (a[0] + ux * lx + nx * ly, a[1] + uy * lx + ny * ly)

    def add_local_arc(cx_l: float, cy_l: float, r: float, ang0_l: float, sweep_l: float) -> None:
        wcx, wcy = to_world(cx_l, cy_l)
        base_ang = math.atan2(uy, ux)
        if det >= 0:
            wa0 = base_ang + ang0_l
            wsw = sweep_l
        else:
            wa0 = base_ang - ang0_l
            wsw = -sweep_l
        _add_arc(prims, wcx, wcy, r, wa0, wsw, WIN_CLS)

    max_r = min(1350.0, span * 0.34)
    r_in = rng.uniform(260.0, max(320.0, max_r))
    depth_in = rng.uniform(r_in + 500.0, r_in + 2600.0)
    # Inner path corners: (0,0)->(0, depth_in - r_in) -> arc around (r_in, depth_in - r_in) ->
    # (r_in, depth_in)->(span - r_in, depth_in) -> arc around (span - r_in, depth_in - r_in) ->
    # (span, depth_in - r_in)->(span, 0)
    # Note: thick expands OUTWARD from inner contour (so inner edge is at offset 0, outer at offset +thick!)
    c_left = (r_in, depth_in - r_in)
    c_right = (span - r_in, depth_in - r_in)
    if c_right[0] - c_left[0] < 350.0:
        return

    for f in fracs:
        off = f * thick
        r_cur = r_in + off
        # Left vertical run: x = -off, y: 0 .. (depth_in - r_in)
        _add_line(prims, to_world(-off, 0.0), to_world(-off, depth_in - r_in), WIN_CLS, rng)
        # Top-left 90° arc: center (r_in, depth_in - r_in), from angle pi (180°) to pi/2 (90°), sweep = -pi/2
        add_local_arc(c_left[0], c_left[1], r_cur, math.pi, -math.pi * 0.5)
        # Top horizontal run: y = depth_in + off, x: r_in .. span - r_in
        _add_line(prims, to_world(r_in, depth_in + off), to_world(span - r_in, depth_in + off), WIN_CLS, rng)
        # Top-right 90° arc: center (span - r_in, depth_in - r_in), from pi/2 (90°) to 0, sweep = -pi/2
        add_local_arc(c_right[0], c_right[1], r_cur, math.pi * 0.5, -math.pi * 0.5)
        # Right vertical run: x = span + off, y: (depth_in - r_in) .. 0
        _add_line(prims, to_world(span + off, depth_in - r_in), to_world(span + off, 0.0), WIN_CLS, rng)

    # End caps where balcony window meets apartment wall piers
    _add_line(prims, to_world(0.0, 0.0), to_world(-thick, 0.0), WIN_CLS)
    _add_line(prims, to_world(span, 0.0), to_world(span + thick, 0.0), WIN_CLS)

    # Optional `+` crosshair drain pipes just inside one corner (like real Chinese balconies!)
    if rng.random() < 0.55:
        pr = rng.uniform(50.0, 80.0)
        _add_crosshair_pipe(prims, *to_world(pr + 70.0, pr + 70.0), pr)
        if rng.random() < 0.65:
            _add_crosshair_pipe(prims, *to_world(pr * 3.3 + 90.0, pr + 70.0), pr)

    # Optional indoor curtain wave inside the front straight window
    if rng.random() < 0.30:
        _draw_curtain_wave(
            prims,
            to_world(r_in + 80.0, depth_in),
            to_world(span - r_in - 80.0, depth_in),
            -nx, -ny,
            rng.uniform(110.0, 210.0),
            rng,
        )


def _attach_bow_window(
    prims: list,
    a: tuple[float, float],
    b: tuple[float, float],
    out_n: tuple[float, float],
    thick: float,
    fracs: tuple[float, ...],
    rng: random.Random,
) -> None:
    """Attach a sweeping circular bay / bow window (sweep 50°..165°) across wall span a->b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    span = math.hypot(dx, dy)
    if span < 1500.0:
        return
    ux, uy = dx / span, dy / span
    nx, ny = out_n
    det = ux * ny - uy * nx

    half_sw = math.radians(rng.uniform(28.0, 82.0))
    r_in = (span * 0.5) / math.sin(half_sw)
    if not (650.0 <= r_in <= 4500.0):
        return
    cy_l = -r_in * math.cos(half_sw)  # center sits inward behind chord
    cx_l = span * 0.5

    def to_world(lx: float, ly: float) -> tuple[float, float]:
        return (a[0] + ux * lx + nx * ly, a[1] + uy * lx + ny * ly)

    wcx, wcy = to_world(cx_l, cy_l)
    base_ang = math.atan2(uy, ux)
    ang_start_l = math.pi * 0.5 + half_sw
    sweep_l = -2.0 * half_sw
    if det >= 0:
        wa0, wsw = base_ang + ang_start_l, sweep_l
    else:
        wa0, wsw = base_ang - ang_start_l, -sweep_l

    for f in fracs:
        _add_arc(prims, wcx, wcy, r_in + f * thick, wa0, wsw, WIN_CLS)

    # Radial end jamb caps
    for ang_end in (wa0, wa0 + wsw):
        p_in = (wcx + r_in * math.cos(ang_end), wcy + r_in * math.sin(ang_end))
        p_out = (wcx + (r_in + thick) * math.cos(ang_end), wcy + (r_in + thick) * math.sin(ang_end))
        _add_line(prims, p_in, p_out, WIN_CLS)


def synthesize_curved_plan(obj: dict, rng: random.Random) -> list[dict]:
    gt = obj.get('gt') or {}
    walls = gt.get('walls') or []
    rooms = gt.get('rooms') or []
    if len(walls) < 4:
        return []
    frame = float(obj.get('frame') or 1024.0)

    thicks = sorted(float(w.get('thickness') or 0) for w in walls if float(w.get('thickness') or 0) > 0.5)
    med_t = thicks[len(thicks) // 2] if thicks else 12.0
    target_mm = rng.uniform(140.0, 240.0)
    scale = max(8.0, min(38.0, target_mm / max(med_t, 2.0)))

    def _pt(p) -> tuple[float, float]:
        return (float(p[0]) * scale, (frame - float(p[1])) * scale)

    wall_polys: list[Polygon] = []
    win_polys: list[Polygon] = []
    door_polys: list[Polygon] = []
    ext_spans: list[tuple[tuple[float, float], tuple[float, float], float]] = []

    for w in walls:
        a = _pt(w['start'])
        b = _pt(w['end'])
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        if L < 10.0:
            continue
        ux, uy = dx / L, dy / L
        thick = max(90.0, min(380.0, float(w.get('thickness') or med_t) * scale))
        ext = thick * 0.5
        wp = _rect_poly((a[0] - ux * ext, a[1] - uy * ext), (b[0] + ux * ext, b[1] + uy * ext), thick)
        if wp is not None:
            wall_polys.append(wp)
        if w.get('type') == 'exterior' and L >= 2200.0:
            ext_spans.append((a, b, thick))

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
            if (op.get('type') or 'door').lower() == 'window':
                win_polys.append(op_poly)
            else:
                door_polys.append(op_poly)

    if not wall_polys or not ext_spans:
        return []

    wall_u = unary_union(wall_polys)
    all_rooms_u = unary_union([
        Polygon([_pt(p) for p in rm['polygon']]).buffer(0)
        for rm in rooms if len(rm.get('polygon') or []) >= 3
    ]) if rooms else wall_u.convex_hull

    cutters = list(win_polys) + list(door_polys)
    wall_final = wall_u.difference(unary_union(cutters)) if cutters else wall_u
    if wall_final.is_empty:
        return []

    prims: list = []

    # 1. Watertight apartment walls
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

    # 2. Standard straight windows (with occasional indoor curtain waves!)
    win_style = rng.choices(['4line', '3line', '2line'], weights=[0.40, 0.30, 0.30])[0]
    for wp in win_polys:
        _draw_window(prims, wp, win_style, rng)

    # 3. Contrastive interior 90° single doors (50% swing arcs so model contrasts r=650 door arc vs r=650 inner window arc!)
    for dp in door_polys:
        r = rng.random()
        if r < 0.50:
            _draw_door(prims, dp, 'single', rng)
        elif r < 0.62:
            _draw_door(prims, dp, 'sliding', rng)

    # 4. Attach 1-2 curved balcony / bow windows onto exterior wall spans!
    rng.shuffle(ext_spans)
    attached = 0
    for a, b, thick in ext_spans:
        if attached >= 2:
            break
        dx, dy = b[0] - a[0], b[1] - a[1]
        L = math.hypot(dx, dy)
        ux, uy = dx / L, dy / L
        # Pick outward normal (away from rooms union)
        mid = ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5)
        n1 = (-uy, ux)
        n2 = (uy, -ux)
        p1 = Polygon([(mid[0] + n1[0] * 400 - 10, mid[1] + n1[1] * 400 - 10),
                      (mid[0] + n1[0] * 400 + 10, mid[1] + n1[1] * 400 - 10),
                      (mid[0] + n1[0] * 400 + 10, mid[1] + n1[1] * 400 + 10),
                      (mid[0] + n1[0] * 400 - 10, mid[1] + n1[1] * 400 + 10)])
        out_n = n2 if all_rooms_u.intersects(p1) else n1

        # Sub-span along exterior wall (leave wall jamb piers at ends)
        margin = min(400.0, L * 0.12)
        sub_len = min(L - 2 * margin, rng.uniform(2200.0, 5600.0))
        if sub_len < 1600.0:
            continue
        t0 = rng.uniform(margin, max(margin, L - margin - sub_len))
        sa = (a[0] + ux * t0, a[1] + uy * t0)
        sb = (a[0] + ux * (t0 + sub_len), a[1] + uy * (t0 + sub_len))

        # Offset starting point slightly to outer face of wall
        off_w = thick * 0.5
        sa_out = (sa[0] + out_n[0] * off_w, sa[1] + out_n[1] * off_w)
        sb_out = (sb[0] + out_n[0] * off_w, sb[1] + out_n[1] * off_w)

        c_thick = rng.uniform(110.0, 260.0)
        # 48% 2-line (outer+inner solid only — matching dashed-middle-line drawings!), 32% 4-line, 20% 3-line
        c_style = rng.choices(['2line', '4line', '3line'], weights=[0.48, 0.32, 0.20])[0]
        fracs = (0.0, 1.0) if c_style == '2line' else ((0.0, 0.34, 0.66, 1.0) if c_style == '4line' else (0.0, 0.5, 1.0))

        if rng.random() < 0.68:
            _attach_u_balcony(prims, sa_out, sb_out, out_n, c_thick, fracs, rng)
        else:
            _attach_bow_window(prims, sa_out, sb_out, out_n, c_thick, fracs, rng)
        attached += 1

    if attached == 0 or len(prims) < 16:
        return []

    # Occasional floating entrance arrow/mascot hard negative
    if rng.random() < 0.25:
        bx0, by0, bx1, by1 = all_rooms_u.bounds
        _inject_entrance_arrow_and_mascot(
            prims, (bx0 + bx1) * 0.5, (by0 + by1) * 0.5, rng.uniform(0, math.tau), rng, with_mascot=True,
        )

    pts_arr = np.array([p[0] for p in prims], dtype=np.float64)
    ptype_arr = np.array([p[1] for p in prims], dtype=np.int8)
    len_arr = np.array([p[2] for p in prims], dtype=np.float64)
    rad_arr = np.array([p[3] for p in prims], dtype=np.float64)
    sw_arr = np.array([p[4] for p in prims], dtype=np.float64)
    y_arr = np.array([p[5] for p in prims], dtype=np.int16)

    # Random dihedral augmentation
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
    src_id = str(obj.get('id') or 'curved')
    tiles_out: list[dict] = []
    for win, tidx in tile_windows(mid):
        yi = y_arr[tidx]
        pti = ptype_arr[tidx]
        # Keep ONLY tiles that actually contain curved window arcs!
        if int(((pti == 1) & (yi == WIN_CLS)).sum()) < 2:
            continue
        x, ei, ea = build_tile_graph(P, tidx, win)
        ne = ei.shape[1]
        same_struct = ((yi[ei[0]] == yi[ei[1]]) & (yi[ei[0]] != OTHER_CLS)).astype(np.uint8) if ne else np.zeros(0, dtype=np.uint8)
        emask = ((yi[ei[0]] != OTHER_CLS) | (yi[ei[1]] != OTHER_CLS)) if ne else np.zeros(0, dtype=bool)
        tiles_out.append({
            'x': x.astype(np.float32),
            'pts': pts_arr[tidx].astype(np.float32),
            'ptype': pti.astype(np.int8),
            'y': yi.astype(np.int16),
            'inst': np.full(len(tidx), -1, dtype=np.int32),
            'raw': np.full(len(tidx), -1, dtype=np.int16),
            'edge_index': ei.astype(np.int32),
            'edge_attr': ea.astype(np.float32),
            'edge_y': same_struct,
            'edge_mask': emask,
            'source': f'curved_{src_id}',
            'human_corrected': False,
        })
    return tiles_out


def build_split(jsonl_path: Path, max_plans: int, out_dir: Path, seed: int) -> None:
    rng = random.Random(seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob('curved-*.npz'):
        old.unlink()

    rows = []
    with jsonl_path.open('r', encoding='utf-8') as f:
        for ln in f:
            if not ln.strip():
                continue
            o = json.loads(ln)
            if o.get('watertight', False):
                rows.append(o)
    rng.shuffle(rows)

    buf: list[dict] = []
    shard_idx = 0
    total_plans = 0
    total_tiles = 0
    win_arcs = 0
    door_arcs = 0

    for o in rows:
        if total_plans >= max_plans:
            break
        tiles = synthesize_curved_plan(o, rng)
        if not tiles:
            continue
        total_plans += 1
        for t in tiles:
            buf.append(t)
            total_tiles += 1
            am = t['ptype'] == 1
            win_arcs += int((t['y'][am] == WIN_CLS).sum())
            door_arcs += int((t['y'][am] == DOOR_SINGLE_CLS).sum())
            if len(buf) >= 500:
                save_shard(buf, out_dir / f'curved-{shard_idx:05d}.npz')
                buf.clear()
                shard_idx += 1

    if buf:
        save_shard(buf, out_dir / f'curved-{shard_idx:05d}.npz')
    print(
        f'[{out_dir.name}] plans={total_plans} tiles={total_tiles} | '
        f'win_arcs={win_arcs} door_arcs={door_arcs}',
        flush=True,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--train-plans', type=int, default=900)
    ap.add_argument('--val-plans', type=int, default=160)
    ap.add_argument('--out', default=str(BASE_DIR / '数据/curved_cad'))
    args = ap.parse_args()

    t0 = time.time()
    out_root = Path(args.out)
    build_split(BASE_DIR / '数据/resplan/train.jsonl', args.train_plans, out_root / 'train', seed=3026)
    build_split(BASE_DIR / '数据/resplan/val.jsonl', args.val_plans, out_root / 'val', seed=3027)
    print(f'Done in {time.time() - t0:.1f}s -> {out_root}', flush=True)


if __name__ == '__main__':
    main()
