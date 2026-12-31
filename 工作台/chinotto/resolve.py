"""Chinotto v03 — Smooth radius bends, rod-clear pipe supports and real-port junction boxes."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .geometry import ArchModel


def _pipe_radius(p: dict[str, Any]) -> float:
    return (float(p.get('outer_mm') or 20) * 0.5 + float(p.get('insulation_mm') or 0)) / 1000.0


def _seg_dist_3d(a: list[float], b: list[float], c: list[float], d: list[float]) -> tuple[float, float, float]:
    """Exact 3D segment-to-segment distance + closest parameters (s, t) in [0, 1]."""
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = d[0] - c[0], d[1] - c[1], d[2] - c[2]
    wx, wy, wz = a[0] - c[0], a[1] - c[1], a[2] - c[2]
    aa = ux * ux + uy * uy + uz * uz
    bb = vx * vx + vy * vy + vz * vz
    ab = ux * vx + uy * vy + uz * vz
    aw = ux * wx + uy * wy + uz * wz
    bw = vx * wx + vy * wy + vz * wz
    denom = aa * bb - ab * ab
    eps = 1e-12

    if aa <= eps and bb <= eps:
        return math.sqrt(wx * wx + wy * wy + wz * wz), 0.0, 0.0
    if aa <= eps:
        t = max(0.0, min(1.0, bw / bb))
        dx, dy, dz = a[0] - (c[0] + t * vx), a[1] - (c[1] + t * vy), a[2] - (c[2] + t * vz)
        return math.sqrt(dx * dx + dy * dy + dz * dz), 0.0, t
    if bb <= eps:
        s = max(0.0, min(1.0, -aw / aa))
        dx, dy, dz = (a[0] + s * ux) - c[0], (a[1] + s * uy) - c[1], (a[2] + s * uz) - c[2]
        return math.sqrt(dx * dx + dy * dy + dz * dz), s, 0.0

    if denom > eps:
        s = max(0.0, min(1.0, (ab * bw - bb * aw) / denom))
    else:
        s = 0.0
    t = (ab * s + bw) / bb
    if t < 0.0:
        t = 0.0
        s = max(0.0, min(1.0, -aw / aa))
    elif t > 1.0:
        t = 1.0
        s = max(0.0, min(1.0, (ab - aw) / aa))
    dx = (a[0] + s * ux) - (c[0] + t * vx)
    dy = (a[1] + s * uy) - (c[1] + t * vy)
    dz = (a[2] + s * uz) - (c[2] + t * vz)
    return math.sqrt(dx * dx + dy * dy + dz * dz), s, t


def seg_matrix(A0, A1, B0, B1):
    """Exact n x m segment-to-segment distance matrix (broadcast; same maths as `_seg_dist_3d`)."""
    A0 = np.asarray(A0, dtype=float).reshape(-1, 3)
    U = np.asarray(A1, dtype=float).reshape(-1, 3) - A0
    B0 = np.asarray(B0, dtype=float).reshape(-1, 3)
    V = np.asarray(B1, dtype=float).reshape(-1, 3) - B0
    W = A0[:, None, :] - B0[None, :, :]
    aa = np.einsum('ik,ik->i', U, U)[:, None]
    bb = np.einsum('jk,jk->j', V, V)[None, :]
    ab = U @ V.T
    aw = np.einsum('ijk,ik->ij', W, U)
    bw = np.einsum('ijk,jk->ij', W, V)
    eps = 1e-12
    a_pt = aa <= eps
    b_pt = bb <= eps
    safe_aa = np.where(a_pt, 1.0, aa)
    safe_bb = np.where(b_pt, 1.0, bb)
    denom = aa * bb - ab * ab
    s = np.where(denom > eps, np.clip((ab * bw - bb * aw) / np.where(denom > eps, denom, 1.0), 0.0, 1.0), 0.0)
    t = (ab * s + bw) / safe_bb
    s = np.where(t < 0.0, np.clip(-aw / safe_aa, 0.0, 1.0), s)
    s = np.where(t > 1.0, np.clip((ab - aw) / safe_aa, 0.0, 1.0), s)
    t = np.clip(t, 0.0, 1.0)
    # degenerate cases exactly like the scalar version
    s = np.where(b_pt & ~a_pt, np.clip(-aw / safe_aa, 0.0, 1.0), s)
    t = np.where(b_pt, 0.0, t)
    t = np.where(a_pt & ~b_pt, np.clip(bw / safe_bb, 0.0, 1.0), t)
    s = np.where(a_pt, 0.0, s)
    d = (W + s[..., None] * U[:, None, :]) - t[..., None] * V[None, :, :]
    return np.sqrt(np.einsum('ijk,ijk->ij', d, d)), s, t


def pipe_segments(p: dict[str, Any]):
    pts = np.asarray(p.get('points') or [], dtype=float)
    if len(pts) < 2:
        return np.zeros((0, 3)), np.zeros((0, 3))
    return pts[:-1], pts[1:]


def _simplify_pts(pts: list[list[float]]) -> list[list[float]]:
    """Fixed-point cleanup: remove duplicates, collinear points, 180° backtracking spikes, and short acute hairpins."""
    cur = [[round(float(q[0]), 4), round(float(q[1]), 4), round(float(q[2]), 4)] for q in pts]
    for _ in range(8):
        dedup: list[list[float]] = []
        for q in cur:
            if not dedup or math.dist(q, dedup[-1]) > 1e-4:
                dedup.append(q)
        if len(dedup) <= 2:
            return dedup
        out = [dedup[0]]
        changed = len(dedup) != len(cur)
        for i in range(1, len(dedup) - 1):
            a, b, c = out[-1], dedup[i], dedup[i + 1]
            v1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            v2 = (c[0] - b[0], c[1] - b[1], c[2] - b[2])
            l1 = math.sqrt(v1[0] ** 2 + v1[1] ** 2 + v1[2] ** 2)
            l2 = math.sqrt(v2[0] ** 2 + v2[1] ** 2 + v2[2] ** 2)
            if l1 < 1e-4 or l2 < 1e-4:
                changed = True
                continue
            dot = (v1[0] * v2[0] + v1[1] * v2[1] + v1[2] * v2[2]) / (l1 * l2)
            # Drop straight collinear points, 180° dead-end spikes, or tiny acute hairpins (< 14cm)
            if dot > 0.9995 or dot < -0.95 or (dot < -0.60 and min(l1, l2) < 0.14):
                changed = True
                continue
            out.append(b)
        out.append(dedup[-1])
        cur = out
        if not changed:
            break
    return cur


def round_smooth_bends(
    pipes: list[dict[str, Any]],
    locked_junctions: list[list[float]] | None = None,
    elements: list[tuple] | None = None,
) -> None:
    """Replace crisp 90° corners on Chinotto pipes with n=8 arcs. An arc is kept only if it clears every other
    pipe (r1 + r2 + 12 mm) and every fixed element (same prism test as the acceptance audit); tee corners stay crisp
    so branches never detach."""
    from .audit import _prism_gap

    locked = np.asarray(locked_junctions or [], dtype=float).reshape(-1, 3)
    radii = [_pipe_radius(p) for p in pipes]
    segs = [pipe_segments(p) for p in pipes]
    boxes = np.array([[*np.minimum(C, D).min(0), *np.maximum(C, D).max(0)] if len(C) else [9e9] * 3 + [-9e9] * 3
                      for C, D in segs], dtype=float)
    elems = [(kind, poly, z0, z1, poly.bounds) for kind, _, poly, z0, z1 in (elements or []) if kind != '樓板']

    def _arc_clear(p_idx: int, own_r: float, arc_pts: list[list[float]]) -> bool:
        A = np.asarray(arc_pts, dtype=float)
        lo, hi = A.min(0) - (own_r + 0.04), A.max(0) + (own_r + 0.04)
        cand = np.nonzero(~(np.any(boxes[:, 3:] < lo, axis=1) | np.any(boxes[:, :3] > hi, axis=1)))[0]
        cand = [int(k) for k in cand if k != p_idx and len(segs[k][0])]
        if cand:
            C = np.concatenate([segs[k][0] for k in cand])
            D = np.concatenate([segs[k][1] for k in cand])
            R = np.concatenate([np.full(len(segs[k][0]), radii[k]) for k in cand])
            d = seg_matrix(A[:-1], A[1:], C, D)[0]
            if float((d - R[None, :]).min()) < own_r + 0.012:
                return False
        for kind, poly, z0, z1, (ex0, ey0, ex1, ey1) in elems:
            if ex1 < lo[0] or ex0 > hi[0] or ey1 < lo[1] or ey0 > hi[1] or z1 < lo[2] or z0 > hi[2]:
                continue
            for a, b in zip(arc_pts, arc_pts[1:]):
                hit = _prism_gap(a, b, own_r, poly, z0, z1, own_r + 0.012)
                if hit and hit[0] < 0.012:
                    return False
        return True

    for p_idx, p in enumerate(pipes):
        if p.get('status') != 'chinotto':
            continue
        pts = _simplify_pts(p.get('points') or [])
        if len(pts) < 3:
            p['points'] = pts
            continue
        own_r = radii[p_idx]
        is_water = p.get('system') in ('cold', 'hot')
        target_r = 0.055 if is_water else 0.095
        n_arc = 8
        new_pts: list[list[float]] = [pts[0]]
        elbows: list[dict[str, Any]] = []

        for i in range(1, len(pts) - 1):
            a, b, c = new_pts[-1], pts[i], pts[i + 1]
            # NEVER round a corner where a branch T-junction is anchored!
            if len(locked) and float(np.min(np.linalg.norm(locked - np.asarray(b), axis=1))) < 0.13:
                new_pts.append(b)
                continue
            v1 = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
            v2 = (c[0] - b[0], c[1] - b[1], c[2] - b[2])
            l1 = math.sqrt(v1[0] ** 2 + v1[1] ** 2 + v1[2] ** 2)
            l2 = math.sqrt(v2[0] ** 2 + v2[1] ** 2 + v2[2] ** 2)
            if l1 < 0.03 or l2 < 0.03:
                new_pts.append(b)
                continue
            u1 = (v1[0] / l1, v1[1] / l1, v1[2] / l1)
            u2 = (v2[0] / l2, v2[1] / l2, v2[2] / l2)
            dot = u1[0] * u2[0] + u1[1] * u2[1] + u1[2] * u2[2]
            # Round ~90° horizontal turns smoothly; keep floor-to-wall-rise elbows tight so they stay inside the wall chase!
            is_horiz_turn = abs(u1[2]) < 0.15 and abs(u2[2]) < 0.15
            if abs(dot) < 0.15 and (is_horiz_turn or b[2] > 0.25):
                r_max = min(target_r, l1 * 0.42, l2 * 0.42)
                if not is_horiz_turn:
                    r_max = min(r_max, 0.045)
                chosen_arc = None
                chosen_r = 0.0
                for cand_r in (r_max, min(r_max, 0.045), min(r_max, 0.030)):
                    if cand_r < 0.028:
                        continue
                    p_start = [b[k] - u1[k] * cand_r for k in range(3)]
                    center = [p_start[k] + u2[k] * cand_r for k in range(3)]
                    arc = []
                    for step in range(n_arc + 1):
                        ang = (math.pi * 0.5) * (step / n_arc)
                        ca, sa = math.cos(ang), math.sin(ang)
                        arc.append([round(center[k] + (-u2[k] * ca + u1[k] * sa) * cand_r, 4) for k in range(3)])
                    if _arc_clear(p_idx, own_r, arc):
                        chosen_arc = arc
                        chosen_r = cand_r
                        break
                if chosen_arc is not None:
                    for q in chosen_arc:
                        if math.dist(q, new_pts[-1]) > 1e-4:
                            new_pts.append(q)
                    if is_water:
                        elbows.append({'p': [round(b[0], 4), round(b[1], 4), round(b[2], 4)], 'radius_mm': round(chosen_r * 1000)})
                    continue
            new_pts.append(b)
        if math.dist(pts[-1], new_pts[-1]) > 1e-4:
            new_pts.append(pts[-1])
        p['points'] = new_pts
        if elbows:
            p['water_elbows'] = elbows
        segs[p_idx] = pipe_segments(p)
        C, D = segs[p_idx]
        if len(C):
            boxes[p_idx] = [*np.minimum(C, D).min(0), *np.maximum(C, D).max(0)]


ROD_RADIUS = 0.004   # M8 hanger rod, same as the acceptance audit


def _rod_clear(near, p: list[float], top: float, r_host: float) -> float:
    """Smallest clearance (m) between a vertical hanger rod (host pipe top -> slab) and the other assets' segments
    `near` = (C, D, R) already filtered to this run's neighbourhood."""
    a = [p[0], p[1], p[2] + r_host]
    b = [p[0], p[1], top]
    if b[2] <= a[2]:
        return float('inf')
    C, D, R = near
    if not len(C):
        return float('inf')
    d = seg_matrix([a], [b], C, D)[0][0]
    return float((d - ROD_RADIUS - R).min())


def generate_supports(pipes: list[dict[str, Any]], arch: ArchModel) -> list[dict[str, Any]]:
    """Clamps + ceiling hangers on plenum horizontal runs; every rod is slid along its run until it clears
    every other asset's pipe envelope by >= 10 mm (+ margin) all the way up to the slab."""
    supports: list[dict[str, Any]] = []
    radii = {p['id']: _pipe_radius(p) for p in pipes if p.get('id')}
    parts = [(str(p.get('asset')), *pipe_segments(p), radii[p['id']]) for p in pipes if p.get('id')]
    parts = [x for x in parts if len(x[1])]
    if not parts:
        return []
    allA = np.concatenate([np.full(len(C), a, dtype=object) for a, C, D, r in parts])
    allC = np.concatenate([C for a, C, D, r in parts])
    allD = np.concatenate([D for a, C, D, r in parts])
    allR = np.concatenate([np.full(len(C), r) for a, C, D, r in parts])
    lo_all, hi_all = np.minimum(allC, allD), np.maximum(allC, allD)
    for p in pipes:
        sys_name = p.get('system') or ''
        pts = p.get('points') or []
        if len(pts) < 2 or p.get('scope') == 'existing' or p.get('status') != 'chinotto':
            continue
        r = radii[p['id']]
        step = 0.65 if sys_name in ('cold', 'hot') else 0.90
        for a, b in zip(pts, pts[1:]):
            if min(a[2], b[2]) < 1.80 or abs(a[2] - b[2]) > 0.003:
                continue
            L = math.hypot(b[0] - a[0], b[1] - a[1])
            if L < 0.35:
                continue
            count = max(1, int(L // step))
            used: list[float] = []
            # every other asset's segment that a rod on this run could come near (rods rise to <= wall height)
            m = (allA != str(p.get('asset'))) & (hi_all[:, 0] >= min(a[0], b[0]) - 0.6) & (lo_all[:, 0] <= max(a[0], b[0]) + 0.6) \
                & (hi_all[:, 1] >= min(a[1], b[1]) - 0.6) & (lo_all[:, 1] <= max(a[1], b[1]) + 0.6) & (hi_all[:, 2] >= a[2] - 0.1)
            near = (allC[m], allD[m], allR[m])
            for k in range(1, count + 1):
                t0 = k / (count + 1)
                placed = None
                for dt in [0.0] + [s * j * 0.04 / L for j in range(1, 12) for s in (1, -1)]:
                    t = t0 + dt
                    if not (0.06 / L <= t <= 1 - 0.06 / L) or any(abs(t - u) * L < 0.2 for u in used):
                        continue
                    q = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2]]
                    rm = arch.room_at(q[0], q[1])
                    slab_z = rm.slab_z if rm else arch.wall_h
                    top = slab_z if slab_z > q[2] + 0.02 else None
                    if top is None or _rod_clear(near, q, top, r) >= 0.012:
                        placed = (t, q, top)
                        break
                if placed is None:
                    continue
                t, q, top = placed
                used.append(t)
                supports.append({
                    'id': f'S{len(supports) + 1:03d}',
                    'host': p['id'],
                    'pipe': p['id'],
                    'kind': '吊顶吊卡',
                    'system': sys_name,
                    'p': [round(q[0], 4), round(q[1], 4), round(q[2], 4)],
                    'radius_m': round(r, 4),
                    'anchor_z': round(top, 3) if top is not None else None,
                })
    return supports


def build_junction_boxes(pipes: list[dict[str, Any]], taps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One 86 box at every real branch point of an electrical tree; `ports` counts the conduit mouths that
    actually meet there (through-run = 2, each branch +1). A box with only 2 mouths is a pull box."""
    boxes: list[dict[str, Any]] = []
    for tp in taps:
        if tp['system'] not in ('power', 'lighting', 'data'):
            continue
        p = tp['p']
        hit = next((b for b in boxes if b['circuit'] == tp['asset'] and math.dist(b['p'], p) < 0.14), None)
        if hit is None:
            hit = {'id': f'JB-{len(boxes) + 1:02d}', 'p': [round(v, 4) for v in p], 'size': [0.086, 0.086, 0.052],
                   'system': tp['system'], 'circuit': tp['asset'], 'pipes': [], 'mouths': 0}
            boxes.append(hit)
        for q in pipes:
            if q.get('asset') != tp['asset'] or q['id'] in hit['pipes']:
                continue
            pts = q.get('points') or []
            ends = [pts[0], pts[-1]] if pts else []
            if any(math.dist(e, p) < 0.003 for e in ends):
                hit['pipes'].append(q['id'])
                hit['mouths'] += 1
            elif any(_seg_dist_3d(p, p, x, y)[0] < 0.003 for x, y in zip(pts, pts[1:])):
                hit['pipes'].append(q['id'])
                hit['mouths'] += 2
    for b in boxes:
        b['ports'] = int(b.pop('mouths'))
        b['name'] = '兩通拉線盒' if b['ports'] == 2 else ('三通分線盒' if b['ports'] == 3 else f"{b['ports']}通分線盒")
        b['basis'] = 'Chinotto v03 吊顶 86 分线盒：按实际交汇管口数计 ports'
    return boxes
