"""Chinotto v03 routing kit: shared constants, the Anchor / Tree records and plan-geometry helpers.

Split out of router.py without any change of behaviour (same code, same constants).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

from shapely.geometry import LineString

from .ortho import clean_ortho_2d

VERSION_TAG = 'Chinotto v03'
CLR = 0.010            # envelope clearance required by the acceptance audit
MARGIN = 0.005         # numeric margin: nothing sits exactly on a limit
PORTAL_W = 0.30
PORTAL_PITCH = 0.60
WALL_BAND = 0.08       # ceiling board stops this far from every wall line
BALCONY_ZONE = 0.13
CORR_DEPTH = 0.22      # plenum approach point in front of a wall drop (default lane)
LANE_BASE = 0.16       # approach lanes in front of a wall: 0.16 m + k x BUS_PITCH (k from greedy colouring per wall)
BUS_PITCH = 0.046      # libavoid nudging distance >= hot(20) + cold(12.5) + 10 mm clearance + margin
Z_STEP = 0.0025

PROFILES = {
    'power': ('conduit20', 20, 0),
    'data': ('data20', 20, 0),
    'lighting': ('lighting20', 20, 0),
    'cold': ('ppr25', 25, 0),
    'hot': ('ppr20_ins', 20, 10),
}
# Φ16 conduits (floor_first sizing): 2.5 mm² socket circuits, 1.5 mm² lighting and single data links;
# 4 mm² and larger circuits (air conditioner, kitchen, bathroom) keep Φ20.
SMALL_PROFILES = {
    'power': ('conduit16', 16, 0),
    'data': ('data16', 16, 0),
    'lighting': ('lighting16', 16, 0),
}


def _radius(system: str) -> float:
    _, od, ins = PROFILES[system]
    return (od / 2.0 + ins) / 1000.0


def _sep(ra: float, rb: float) -> float:
    return ra + rb + CLR + 0.003


def _r4(v: float) -> float:
    return round(float(v), 4)


def _clean_3d(pts: list[list[float]], eps: float = 1e-4) -> list[list[float]]:
    """Remove duplicates, collinear midpoints and 180° spikes (fixed point)."""
    cur = [[_r4(p[0]), _r4(p[1]), _r4(p[2])] for p in pts]
    for _ in range(8):
        dedup: list[list[float]] = []
        for q in cur:
            if not dedup or math.dist(q, dedup[-1]) > eps:
                dedup.append(q)
        if len(dedup) <= 2:
            return dedup
        nxt = [dedup[0]]
        changed = len(dedup) != len(cur)
        for i in range(1, len(dedup) - 1):
            a, b, c = nxt[-1], dedup[i], dedup[i + 1]
            v1 = [b[k] - a[k] for k in range(3)]
            v2 = [c[k] - b[k] for k in range(3)]
            l1 = math.sqrt(sum(x * x for x in v1))
            l2 = math.sqrt(sum(x * x for x in v2))
            if l1 <= eps or l2 <= eps:
                changed = True
                continue
            dot = sum(x * y for x, y in zip(v1, v2)) / (l1 * l2)
            if dot > 0.9995 or dot < -0.95:
                changed = True
                continue
            nxt.append(b)
        nxt.append(dedup[-1])
        cur = nxt
        if not changed:
            break
    return cur


def _ortho_bridge(a: tuple[float, float], b: tuple[float, float], first_axis: str = 'x') -> list[tuple[float, float]]:
    if abs(a[0] - b[0]) < 1e-4 or abs(a[1] - b[1]) < 1e-4:
        return [a, b]
    return [a, (b[0], a[1]), b] if first_axis == 'x' else [a, (a[0], b[1]), b]


def _ensure_ortho(pts: list[tuple[float, float]], start: tuple[float, float], goal: tuple[float, float]) -> list[tuple[float, float]]:
    if not pts or len(pts) < 2:
        return clean_ortho_2d(_ortho_bridge(start, goal))
    out = [pts[0]]
    for q in pts[1:]:
        prev = out[-1]
        if abs(prev[0] - q[0]) > 1e-3 and abs(prev[1] - q[1]) > 1e-3:
            out.append((prev[0], q[1]))
        out.append(q)
    return clean_ortho_2d(out)


def _dejog(pts: list[tuple[float, float]], inside: Any = None, min_len: float = 0.025, start_tee: bool = False) -> list[tuple[float, float]]:
    """Remove plan pieces shorter than `min_len` that sit between two bends (below the strict straight-length floor
    OD + margin, so they cannot be built): a Z jog is collapsed by moving the neighbouring run that does not end at a
    path end onto the other lane, or widened to `min_len` when the other lane is not free; a short first / last piece
    (path end = riser bend) is collapsed by moving the next run onto the end point. Moved runs stay in `inside`."""
    cur = clean_ortho_2d(pts)

    def ok_len(nl: float, same: bool) -> bool:
        return (nl >= min_len and same) or nl < 1e-4

    def shift_run(lst, k0, k1, dx, dy):
        """Move points k0..k1 by (dx, dy); returns (new list, moved geometry incl. neighbours) or None."""
        new = list(lst)
        for k in range(k0, k1 + 1):
            new[k] = (_r4(lst[k][0] + dx), _r4(lst[k][1] + dy))
        for k in (k0 - 1, k1 + 1):                      # the neighbouring runs only change length
            if 0 <= k < len(lst):
                nb = lst[k]
                inner = lst[k0] if k == k0 - 1 else lst[k1]
                moved = new[k0] if k == k0 - 1 else new[k1]
                nl = math.dist(nb, moved)
                same = (moved[0] - nb[0]) * (inner[0] - nb[0]) + (moved[1] - nb[1]) * (inner[1] - nb[1]) > 0
                if not ok_len(nl, same):
                    return None
        # a piece ending at a fixed path end (riser / feed / tee) is required geometry: judge only the moved runs
        g0 = max(0, k0 - 1) if k0 - 1 > 0 else k0
        g1 = min(len(new), k1 + 2) if k1 + 1 < len(lst) - 1 else k1 + 1
        if g1 - g0 < 2:
            g0, g1 = max(0, k0 - 1), min(len(new), k1 + 2)
        geom = LineString(new[g0:g1])
        orig = LineString(lst[g0:g1])
        return new, (geom, orig)

    for _ in range(24):
        n = len(cur)
        if n < 3:
            break
        hit = False
        for i in range(0, n - 1):
            b, c = cur[i], cur[i + 1]
            L = math.dist(b, c)
            if L >= min_len or L < 1e-9:
                continue
            jx, jy = c[0] - b[0], c[1] - b[1]
            opts = []
            ext = (min_len - L + 0.001) / L
            if i == 0 and n >= 3 and i + 2 < n - 1:          # short first piece: next run moves onto the start
                got = shift_run(cur, 1, 2, -jx, -jy)
                if got:
                    opts.append((math.dist(cur[1], cur[2]), got))
                got = shift_run(cur, 1, 2, jx * ext, jy * ext)   # ... or away from it, to a full-length piece
                if got:
                    opts.append((1e3 + math.dist(cur[1], cur[2]), got))
            elif i == n - 2 and i - 1 == 0 and start_tee and L > 0.014:
                # branch: tap -> run -> short step -> riser. A tee is not a bend, so the step may sit at the tap
                # end (needs > OD/2 only): tap -> step -> straight run onto the riser
                new = [cur[0], (_r4(cur[0][0] + jx), _r4(cur[0][1] + jy)), cur[-1]]
                opts.append((0.0, (new, (LineString(new), LineString(cur)))))
            elif i == n - 2 and n >= 3 and i - 1 > 0:        # short last piece: previous run moves onto the end
                got = shift_run(cur, n - 3, n - 2, jx, jy)
                if got:
                    opts.append((math.dist(cur[n - 3], cur[n - 2]), got))
                got = shift_run(cur, n - 3, n - 2, -jx * ext, -jy * ext)
                if got:
                    opts.append((1e3 + math.dist(cur[n - 3], cur[n - 2]), got))
            elif 0 < i < n - 2:
                a_, d_ = cur[i - 1], cur[i + 2]
                ux, uy = b[0] - a_[0], b[1] - a_[1]
                wx, wy = d_[0] - c[0], d_[1] - c[1]
                lu, lw = math.hypot(ux, uy), math.hypot(wx, wy)
                if lu < 1e-9 or lw < 1e-9:
                    continue
                cos = (ux * wx + uy * wy) / (lu * lw)
                if cos < -0.99:                              # U hook (run out, short step, run back): cut it off
                    if lw >= lu and i - 1 > 0:               # back-run is longer: shift the corner a by the step
                        a2 = (_r4(a_[0] + jx), _r4(a_[1] + jy))
                        new = cur[:i - 1] + [a2] + cur[i + 2:]
                        geom, orig = LineString(new[max(0, i - 2):i + 1]), LineString(cur[max(0, i - 2):i + 3])
                    elif lw < lu and i + 2 < n - 1:          # back-run is shorter: end the out-run early
                        b2 = (_r4(b[0] + wx), _r4(b[1] + wy))
                        new = cur[:i] + [b2] + cur[i + 3:]
                        geom, orig = LineString(new[i - 1:i + 2]), LineString(cur[i - 1:i + 4])
                    elif lw < lu and i - 1 > 0:              # back-run ends at a fixed end: move the out-run onto it
                        a2 = (_r4(a_[0] + jx), _r4(a_[1] + jy))
                        new = cur[:i - 1] + [a2] + cur[i + 1:]
                        geom, orig = LineString(new[max(0, i - 2):]), LineString(cur[max(0, i - 2):])
                    elif lw >= lu and i + 2 < n - 1:          # out-run starts at a fixed end: move the back-run onto it
                        d2 = (_r4(d_[0] - jx), _r4(d_[1] - jy))
                        new = cur[:i + 1] + [d2] + cur[i + 3:]
                        geom, orig = LineString(new[:i + 4]), LineString(cur[:i + 4])
                    else:
                        continue
                    if inside is None or inside.covers(geom) or geom.difference(inside).length <= orig.difference(inside).length + 1e-4:
                        cur = clean_ortho_2d(new)
                        hit = True
                        break
                    continue
                if cos < 0.99:
                    continue
                if i - 1 > 0:                                # run a-b onto the far lane
                    got = shift_run(cur, i - 1, i, jx, jy)
                    if got:
                        opts.append((lu, got))
                if i + 2 < n - 1:                            # run c-d onto the near lane
                    got = shift_run(cur, i + 1, i + 2, -jx, -jy)
                    if got:
                        opts.append((lw, got))
                # fallback (tried last): widen the jog to min_len when neither lane can be shared
                ext = (min_len - L + 0.001) / L
                if i + 2 < n - 1:
                    got = shift_run(cur, i + 1, i + 2, jx * ext, jy * ext)
                    if got:
                        opts.append((lw + 1e3, got))
                if i - 1 > 0:
                    got = shift_run(cur, i - 1, i, -jx * ext, -jy * ext)
                    if got:
                        opts.append((lu + 1e3, got))
            for _, (new, (geom, orig)) in sorted(opts, key=lambda o: o[0]):
                # the moved runs may not leave `inside` any more than the original ones did
                if inside is None or inside.covers(geom) or geom.difference(inside).length <= orig.difference(inside).length + 1e-4:
                    cur = clean_ortho_2d(new)
                    hit = True
                    break
            if hit:
                break
        if not hit:
            break
    return cur


def _pin_ends(path: list[tuple[float, float]], start: tuple[float, float], end: tuple[float, float]) -> list[tuple[float, float]]:
    """clean_ortho_2d merges points closer than 1 mm and may keep a neighbour instead of the exact drop / tee; put
    the exact end points back (moving the adjacent run by that sub-millimetre amount, never adding a stub)."""
    out = list(path)
    for idx, nb, want in ((0, 1, start), (-1, -2, end)):
        if len(out) < 2 or math.dist(out[idx], want) < 1e-6 or math.dist(out[idx], want) > 0.0015:
            continue
        q, r = out[idx], out[nb]
        if abs(q[0] - r[0]) < 1e-6:                  # run along y: keep it straight on the exact x
            out[nb] = (want[0], r[1])
        elif abs(q[1] - r[1]) < 1e-6:
            out[nb] = (r[0], want[1])
        out[idx] = want
    return out


def _snap_corner(tap: tuple[float, float], polylines: list[list[tuple[float, float]]], reach: float = 0.03) -> tuple[float, float]:
    """A tee closer than `reach` to a bend of the run it taps is moved onto that bend (no sub-OD straight piece)."""
    best, best_d = tap, reach
    for poly in polylines:
        for q in poly[1:-1]:
            d = math.dist(q, tap)
            if 1e-6 < d < best_d:
                best, best_d = (q[0], q[1]), d
    return best


def _nearest_on(pt: tuple[float, float], polylines: list[list[tuple[float, float]]]) -> tuple[float, float]:
    best, best_q = 1e18, polylines[0][0]
    for poly in polylines:
        for a, b in zip(poly, poly[1:]):
            dx, dy = b[0] - a[0], b[1] - a[1]
            ll = dx * dx + dy * dy
            t = 0.0 if ll < 1e-12 else max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / ll))
            q = (a[0] + dx * t, a[1] + dy * t)
            d = (pt[0] - q[0]) ** 2 + (pt[1] - q[1]) ** 2
            if d < best:
                best, best_q = d, (_r4(q[0]), _r4(q[1]))
    return best_q


def _unit(facing: Any) -> tuple[float, float]:
    if facing and len(facing) >= 2:
        fx, fy = float(facing[0]), float(facing[1])
        n = math.hypot(fx, fy)
        if n > 1e-6:
            return fx / n, fy / n
    return 0.0, 0.0


def _pt_seg(p, a, b) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 < 1e-18 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - a[0] - dx * t, p[1] - a[1] - dy * t)


def _seg_seg(a, b, c, d) -> float:
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-15 else (1 if v > 0 else -1)
    o1, o2, o3, o4 = orient(a, b, c), orient(a, b, d), orient(c, d, a), orient(c, d, b)
    if o1 != o2 and o3 != o4 and o1 * o2 <= 0 and o3 * o4 <= 0 and not (o1 == o2 == 0):
        return 0.0
    return min(_pt_seg(a, c, d), _pt_seg(b, c, d), _pt_seg(c, a, b), _pt_seg(d, a, b))


def _slant_short_jogs(
    pts: list[tuple[float, float]],
    od_m: float,
    keep: list[tuple[float, float]] = (),
    allow: Any = None,
) -> list[tuple[float, float]]:
    """An orthogonal jog shorter than one OD between two runs in the same direction (an S with a sub-OD middle leg,
    which the straight-length floor rejects) becomes one gentle slanted piece (offset over twice its length, ~27 deg),
    as a fitter bends it on site; also a sub-OD first / last leg at a run end (a riser or tee) and a hook (overshoot, sidestep
    and back) onto the run end. Points in `keep` (branch tees)
    are never on a moved piece; with `allow`, the new path leaves it by no more than the old one did."""
    from shapely.geometry import LineString, Point

    def unit(a, b):
        d = math.dist(a, b)
        return ((b[0] - a[0]) / d, (b[1] - a[1]) / d) if d > 1e-12 else (0.0, 0.0)

    def outside(p):
        return LineString(p).difference(allow).length if allow is not None and len(p) >= 2 else 0.0

    def keeps_clear(p, q):
        seg = LineString([p, q])
        return all(seg.distance(Point(t)) > 1e-4 for t in keep)

    out = [tuple(q) for q in pts]
    if len(out) >= 3:                                           # sub-OD first leg after the run start (a riser / tee)
        S, A, N = out[0], out[1], out[2]
        j = math.dist(S, A)
        u = unit(A, N)
        L = max(2 * j, 0.02)
        if 1e-6 < j <= od_m + 0.002 and abs(u[0] * (A[0] - S[0]) + u[1] * (A[1] - S[1])) < 1e-6 * max(1.0, j) and math.dist(A, N) > L + 0.03:
            A2 = (round(A[0] + u[0] * L, 4), round(A[1] + u[1] * L, 4))
            cand = [S, A2] + out[2:]
            if keeps_clear(S, A) and keeps_clear(A, A2) and outside(cand) <= outside(out) + 1e-4:
                out = cand
    i = 1
    while i < len(out) - 1:
        A, B = out[i], out[i + 1]
        j = math.dist(A, B)
        P0 = out[i - 1]
        u1 = unit(P0, A)
        if 1e-6 < j <= od_m + 0.002 and abs(u1[0] * (B[0] - A[0]) + u1[1] * (B[1] - A[1])) < 1e-6 * max(1.0, j):
            L = max(2 * j, 0.02)
            if i + 3 == len(out) and unit(B, out[-1])[0] * u1[0] + unit(B, out[-1])[1] * u1[1] < -0.999:
                # hook at the run end: overshoot, sidestep, come back -> stop short and slant onto the end
                Q = out[-1]
                t = (Q[0] - P0[0]) * u1[0] + (Q[1] - P0[1]) * u1[1]
                if t - L > 0.03:
                    A2 = (round(P0[0] + u1[0] * (t - L), 4), round(P0[1] + u1[1] * (t - L), 4))
                    cand = out[:i] + [A2, Q]
                    if keeps_clear(A2, A) and keeps_clear(A, B) and keeps_clear(B, Q) and outside(cand) <= outside(out) + 1e-4:
                        out = cand
                        break
            if i + 2 < len(out):                                   # S-jog in the middle
                Q = out[i + 2]
                u2 = unit(B, Q)
                # a run end (riser) after the jog needs only the straight piece before its own 90 deg turn (> 10 mm)
                tail = 0.012 if i + 3 == len(out) else 0.03
                if u1[0] * u2[0] + u1[1] * u2[1] > 0.999 and math.dist(P0, A) > L / 2 + 0.03 and math.dist(B, Q) > L / 2 + tail:
                    A2 = (round(A[0] - u1[0] * L / 2, 4), round(A[1] - u1[1] * L / 2, 4))
                    B2 = (round(B[0] + u2[0] * L / 2, 4), round(B[1] + u2[1] * L / 2, 4))
                    cand = out[:i] + [A2, B2] + out[i + 2:]
                    if keeps_clear(A2, A) and keeps_clear(A, B) and keeps_clear(B, B2) and outside(cand) <= outside(out) + 1e-4:
                        out = cand
                        i += 2
                        continue
            elif math.dist(P0, A) > L + 0.03:                        # short last leg before the run end
                A2 = (round(A[0] - u1[0] * L, 4), round(A[1] - u1[1] * L, 4))
                cand = out[:i] + [A2, B]
                if keeps_clear(A2, A) and keeps_clear(A, B) and outside(cand) <= outside(out) + 1e-4:
                    out = cand
        i += 1
    return out


def _exit_path(p: tuple[float, float], drop: tuple[float, float], facing: tuple[float, float]) -> list[tuple[float, float]]:
    """In-wall exit from an outlet to its riser, built in the WALL frame (normal = -facing, then along the wall):
    a sideways offset shorter than an OD-length straight piece is taken as one slightly slanted straight run
    instead of an L with a sub-OD leg (strict straight-length floor)."""
    fx, fy = facing
    if not (fx or fy):
        return [p, drop] if math.dist(p, drop) > 1e-4 else [drop]
    dx, dy = drop[0] - p[0], drop[1] - p[1]
    dn = -(dx * fx + dy * fy)                  # depth into the wall
    dt = dx * fy - dy * fx                     # offset along the wall
    if abs(dt) < 0.026 or abs(dn) < 1e-4:
        return [p, drop] if math.dist(p, drop) > 1e-4 else [drop]
    knee = (p[0] - fx * dn, p[1] - fy * dn)
    return [p, knee, drop]


def _poly_dist(P, Q) -> float:
    """Plan distance between two polylines (a single point is a 1-point polyline); same as shapely's distance."""
    if len(P) == 1 and len(Q) == 1:
        return math.dist(P[0], Q[0])
    if len(P) == 1:
        return min(_pt_seg(P[0], a, b) for a, b in zip(Q, Q[1:]))
    if len(Q) == 1:
        return min(_pt_seg(Q[0], a, b) for a, b in zip(P, P[1:]))
    return min(_seg_seg(a, b, c, d) for a, b in zip(P, P[1:]) for c, d in zip(Q, Q[1:]))


@dataclass
class Anchor:
    tid: str
    p: list[float]
    drop: tuple[float, float]
    corr: tuple[float, float]
    facing: tuple[float, float]
    mode: str = 'ceiling'                      # 'ceiling' | 'floor' (open balcony, fed through the screed)
    room: str = ''
    up: bool = False                           # vertical leg rises from the plenum (balcony lamp above the plenum)
    conflict: str = ''                         # input-data conflict found while placing this terminal's drop
    box: str = ''                              # equipment whose top-face knockout row this riser belongs to
    depth: float = CORR_DEPTH                  # this asset's approach lane in front of the wall
    face: tuple[float, float, float, float] | None = None   # wall face the outlet sits on: point + inward normal
    embed: float = 0.0                         # riser centre must be at least this far behind that face
    max_embed: float = 9.0                     # ... and no deeper than the wall allows (thickness - r - cover)
    exit_dz: float = 0.0                       # in-wall exit raised above the outlet (pipes side by side in a thin wall)


@dataclass
class Tree:
    key: str
    asset: str
    system: str
    root: Anchor
    targets: list[Anchor]
    walk: str = 'ceil'                         # 'ceil' | 'light'
    ids: dict[str, str] = field(default_factory=dict)       # target tid -> pipe id
    labels: dict[str, str] = field(default_factory=dict)    # target tid -> basis text
    paths: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    taps: dict[str, tuple[float, float]] = field(default_factory=dict)
    order: list[str] = field(default_factory=list)
    profile: tuple[str, int, int] | None = None              # conduit override (material, OD mm, insulation mm)


def conduit_od(tr: 'Tree') -> int:
    """Outer diameter (mm) of the conduit this tree is built with."""
    return (tr.profile or PROFILES[tr.system])[1]
