"""Chinotto v03 floor crossovers (过桥): orthogonal crossings of two Φ16 conduits in the floor screed.

Physical model (50 mm build-up: structure top -50 mm, finish 0):
- every floor conduit runs on the screed layer zf = structure_top + r20 + 10 mm + 5 mm (centre -25 mm);
- at a crossing the LOWER conduit lies on the structural slab (centre = structure_top + r) under the UPPER one, which
  runs straight on at zf and rests on it (skins touching). Φ16 + Φ16 stack 32 mm and leave 18 mm cover (GB 50303:
  >= 15 mm); a crossing with a Φ20 conduit would leave < 15 mm, so it is never a crossover: the router avoids it or
  moves one circuit to the ceiling;
- the lower conduit is on the slab for DIP_FLAT either side of the node and climbs back to zf over DIP_RAMP of run
  length (a site-bent 过桥弯, ~12° for the 17 mm offset). The dip follows the run (it may turn a corner) and may run
  into the conduit's own vertical leg (a conduit leaving a box bottom simply comes down to the slab), but never
  through a branch tee, which stays at zf; dips closer than one dip length on the same conduit share one flat piece.

`plan_crossovers()` is used twice on the same geometry: by the floor planner to decide which crossings are acceptable
(anything else between two circuits keeps the normal clearance), and by the assembler to build the dips. The
acceptance audit (audit.crossover_nodes) re-validates every node from the 3D pipes on its own.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
import math
from typing import Any

from shapely.geometry import LineString, MultiPoint, Point
from shapely.ops import unary_union

SMALL_OD = 16
DIP_FLAT = 0.015
DIP_RAMP = 0.080
DIP_HALF = DIP_FLAT + DIP_RAMP
BEND_CLEAR = 0.012      # a node sits at least this far from any corner of either run (clean orthogonal crossing)
END_CLEAR = 0.020       # ... and from the ends (vertical legs / tees) of the upper run
LOW_END_CLEAR = 0.030   # the lower run's own vertical legs pass the upper's level: r + r + 10 mm + margin away
TEE_CLEAR = 0.020       # ... and from the upper run's own branch tees
SNAP = 0.012            # dip break points this close to a corner move onto it (no stub between two bends)
NODE_EXCL = 0.040       # neighbourhood of a node left out of the residual clearance check
XO_CLEAR = 0.015        # plan gap between two floor circuits beyond r_a + r_b: audit 10 mm + 3 mm + 2 mm margin


@dataclass
class FloorRun:
    """One horizontal floor-layer polyline of a circuit: trunk (line 0, starts at the box riser) or branch (starts
    at a tee on the trunk)."""
    owner: str
    line: int
    pts: list[tuple[float, float]]
    od: int
    asset: str


@dataclass
class Node:
    p: tuple[float, float]
    lower: tuple[str, int]
    upper: tuple[str, int]
    s: float                                   # arc length of the node along the lower run
    s_up: float                                # ... and along the upper run


@dataclass
class CrossoverPlan:
    nodes: list[Node] = field(default_factory=list)
    bad: list[tuple[str, str]] = field(default_factory=list)      # owner pairs that conflict, in check order
    why: dict[frozenset, str] = field(default_factory=dict)        # first reason each pair was rejected

    def zones(self, owner: str, line: int) -> list[tuple[float, float]]:
        """Merged dips of one run as (first node s, last node s); nodes closer than one dip share the flat piece."""
        ss = sorted(n.s for n in self.nodes if n.lower == (owner, line))
        out: list[tuple[float, float]] = []
        for s in ss:
            if out and s - out[-1][1] < 2 * DIP_HALF:
                out[-1] = (out[-1][0], s)
            else:
                out.append((s, s))
        return out


def _cum(pts: list[tuple[float, float]]) -> list[float]:
    acc = [0.0]
    for a, b in zip(pts, pts[1:]):
        acc.append(acc[-1] + math.dist(a, b))
    return acc


def _seg_cross(a0, a1, b0, b1, eps: float = 1e-9):
    """Intersection of two segments: ('point', (x, y)) / ('overlap', None) / None."""
    rx, ry = a1[0] - a0[0], a1[1] - a0[1]
    sx, sy = b1[0] - b0[0], b1[1] - b0[1]
    den = rx * sy - ry * sx
    qx, qy = b0[0] - a0[0], b0[1] - a0[1]
    if abs(den) < eps:
        if abs(qx * ry - qy * rx) > 1e-7:
            return None
        la = rx * rx + ry * ry
        if la < eps:
            return None
        t0 = (qx * rx + qy * ry) / la
        t1 = t0 + (sx * rx + sy * ry) / la
        return ('overlap', None) if max(t0, t1) > 1e-6 and min(t0, t1) < 1 - 1e-6 else None
    t = (qx * sy - qy * sx) / den
    u = (qx * ry - qy * rx) / den
    if -1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9:
        return ('point', (a0[0] + t * rx, a0[1] + t * ry))
    return None


def _unit(a, b):
    d = math.dist(a, b)
    return ((b[0] - a[0]) / d, (b[1] - a[1]) / d) if d > 1e-12 else (0.0, 0.0)


def plan_crossovers(
    runs: list[FloorRun],
    tees: dict[str, list[tuple[float, float]]],
    risers: dict[str, list[tuple[float, float]]],
    clear: float,
) -> CrossoverPlan:
    """Accept orthogonal Φ16 crossings as crossover nodes; return them plus every owner pair that still conflicts.

    `tees[owner]`: branch tee points of that circuit (a dip never passes one); `risers[owner]`: plan points of its
    vertical legs. Away from accepted nodes two different circuits keep r_a + r_b + `clear` apart in plan -- also
    two conduits of the same asset (the star data links are separate conduits in one screed layer).

    Roles: on one run, nodes closer than one dip (DIP_HALF + SNAP) are either all on the slab or all at zf (a dip
    cannot stop in between); at every node exactly one of the two runs is on the slab. Each connected group of such
    constraints is 2-coloured, taking the feasible colouring with fewer dips; a group with no feasible colouring
    rejects all of its circuit pairs (the router then re-routes or moves one circuit to the ceiling)."""
    plan = CrossoverPlan()
    order: dict[str, int] = {}
    for r in runs:
        order.setdefault(r.owner, len(order))
    od_of = {r.owner: r.od for r in runs}
    cum = [_cum(r.pts) for r in runs]
    bad: set[frozenset[str]] = set()

    def reject(key: frozenset, reason: str) -> None:
        bad.add(key)
        plan.why.setdefault(key, reason)

    seg_box = [[(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])) for a, b in zip(r.pts, r.pts[1:])] for r in runs]
    run_box = [(min(b[0] for b in bx), min(b[1] for b in bx), max(b[2] for b in bx), max(b[3] for b in bx)) if bx else None for bx in seg_box]

    def apart(p, q, pad: float = 1e-7) -> bool:
        return p[2] < q[0] - pad or q[2] < p[0] - pad or p[3] < q[1] - pad or q[3] < p[1] - pad

    def corner_gap(i: int, s: float) -> float:
        return min((abs(c - s) for c in cum[i][1:-1]), default=9.0)

    def can_dip(i: int, s: float, p) -> bool:
        r, L = runs[i], cum[i][-1]
        if corner_gap(i, s) < BEND_CLEAR or min(s, L - s) < LOW_END_CLEAR:
            return False
        if r.line > 0 and s < DIP_HALF + SNAP:
            return False                                   # a branch starts at a tee on its trunk: tee stays at zf
        return all(math.dist(p, t) >= DIP_HALF + SNAP for t in tees.get(r.owner, ()))

    def can_cross(i: int, s: float, p) -> bool:
        L = cum[i][-1]
        return (corner_gap(i, s) >= BEND_CLEAR and min(s, L - s) >= END_CLEAR
                and all(math.dist(p, t) >= TEE_CLEAR for t in tees.get(runs[i].owner, ())))

    # 1. crossings
    xs: list[tuple[tuple[float, float], int, float, int, float]] = []
    for i, ra in enumerate(runs):
        for j in range(i + 1, len(runs)):
            rb = runs[j]
            if ra.owner == rb.owner or run_box[i] is None or run_box[j] is None or apart(run_box[i], run_box[j]):
                continue
            key = frozenset((ra.owner, rb.owner))
            for k in range(len(ra.pts) - 1):
                if apart(seg_box[i][k], run_box[j]):
                    continue
                for m in range(len(rb.pts) - 1):
                    if apart(seg_box[i][k], seg_box[j][m]):
                        continue
                    hit = _seg_cross(ra.pts[k], ra.pts[k + 1], rb.pts[m], rb.pts[m + 1])
                    if hit is None:
                        continue
                    if hit[0] == 'overlap':
                        reject(key, 'collinear overlap')
                        continue
                    p = hit[1]
                    ua, ub = _unit(ra.pts[k], ra.pts[k + 1]), _unit(rb.pts[m], rb.pts[m + 1])
                    if ra.od > SMALL_OD or rb.od > SMALL_OD:
                        reject(key, f'Φ{max(ra.od, rb.od)} crossing at {p[0]:.3f},{p[1]:.3f}')
                        continue
                    if abs(ua[0] * ub[0] + ua[1] * ub[1]) > 0.05:
                        reject(key, f'oblique crossing at {p[0]:.3f},{p[1]:.3f}')
                        continue
                    xs.append((p, i, cum[i][k] + math.dist(ra.pts[k], p), j, cum[j][m] + math.dist(rb.pts[m], p)))
    xs = [x for x in xs if frozenset((runs[x[1]].owner, runs[x[3]].owner)) not in bad]

    # 2. clusters: nodes of one run closer than one dip share the slab / zf state
    on_run: dict[int, list[tuple[float, int]]] = {}
    for c, (_p, i, si, j, sj) in enumerate(xs):
        on_run.setdefault(i, []).append((si, c))
        on_run.setdefault(j, []).append((sj, c))
    cluster: dict[tuple[int, int], int] = {}                  # (run, crossing) -> cluster id
    members: list[list[tuple[int, int, float]]] = []          # cluster -> [(run, crossing, s)]
    for i, lst in on_run.items():
        lst.sort()
        prev = None
        for s_, c in lst:
            if prev is None or s_ - prev > DIP_HALF + SNAP:
                members.append([])
            members[-1].append((i, c, s_))
            cluster[(i, c)] = len(members) - 1
            prev = s_
    can_low = [all(can_dip(i, s_, xs[c][0]) for i, c, s_ in mem) for mem in members]
    can_high = [all(can_cross(i, s_, xs[c][0]) for i, c, s_ in mem) for mem in members]
    adj: dict[int, list[int]] = {}
    for c, (_p, i, _si, j, _sj) in enumerate(xs):
        a_, b_ = cluster[(i, c)], cluster[(j, c)]
        adj.setdefault(a_, []).append(b_)
        adj.setdefault(b_, []).append(a_)

    # 3. two-colour each group (True = on the slab)
    low: dict[int, bool] = {}
    for start in sorted(adj):
        if start in low:
            continue
        best = None
        for first in (True, False):
            col = {start: first}
            queue, ok = [start], True
            while queue and ok:
                u = queue.pop()
                for v in adj[u]:
                    if v not in col:
                        col[v] = not col[u]
                        queue.append(v)
                    elif col[v] == col[u]:
                        ok = False
                        break
            ok = ok and all(can_low[u] if col[u] else can_high[u] for u in col)
            if ok and (best is None or sum(col.values()) < sum(best.values())):
                best = col
        if best is None:
            group = set(col)
            for c, (p, i, _si, j, _sj) in enumerate(xs):
                if cluster[(i, c)] in group:
                    reject(frozenset((runs[i].owner, runs[j].owner)), f'no consistent crossover at {p[0]:.3f},{p[1]:.3f}')
            for u in group:
                low[u] = False
        else:
            low.update(best)
    for c, (p, i, si, j, sj) in enumerate(xs):
        if frozenset((runs[i].owner, runs[j].owner)) in bad:
            continue
        if low[cluster[(i, c)]]:
            plan.nodes.append(Node(p, (runs[i].owner, runs[i].line), (runs[j].owner, runs[j].line), si, sj))
        else:
            plan.nodes.append(Node(p, (runs[j].owner, runs[j].line), (runs[i].owner, runs[i].line), sj, si))

    # 4. residual plan clearance between two circuits away from their accepted nodes
    geom: dict[str, Any] = {}
    for o in order:
        parts: list[Any] = [LineString(r.pts) for r in runs if r.owner == o and len(r.pts) >= 2]
        if risers.get(o):
            parts.append(MultiPoint(list(risers[o])))
        geom[o] = unary_union(parts)
    owners = list(order)
    for i, a in enumerate(owners):
        for b in owners[i + 1:]:
            key = frozenset((a, b))
            if key in bad:
                continue
            sep = (od_of[a] + od_of[b]) / 2000.0 + clear
            ga, gb = geom[a], geom[b]
            if ga.distance(gb) >= sep:
                continue
            here = [Point(n.p).buffer(NODE_EXCL) for n in plan.nodes if {n.lower[0], n.upper[0]} == {a, b}]
            if not here:
                reject(key, f'too close ({ga.distance(gb):.3f} < {sep:.3f})')
                continue
            hole = unary_union(here)
            d = min(ga.difference(hole).distance(gb), gb.difference(hole).distance(ga))
            if d < sep:
                reject(key, f'too close beside nodes ({d:.3f} < {sep:.3f})')

    # nodes of a rejected pair go (the roles of the rest stay consistent: clusters never reach each other)
    plan.nodes = [n for n in plan.nodes if frozenset((n.lower[0], n.upper[0])) not in bad]
    plan.bad = sorted((tuple(sorted(k, key=order.get)) for k in bad), key=lambda t: (order[t[0]], order[t[1]]))
    return plan


def dip_points(
    pts: list[tuple[float, float]],
    zf: float,
    zones: list[tuple[float, float]],
    z_low: list[float],
) -> list[list[float]]:
    """Floor-layer polyline at zf with every crossover dip of this run inserted (zones from CrossoverPlan.zones,
    one slab-contact centre height per zone). z is piecewise linear along the run; corners keep their exact plan
    points; a dip reaching the run's own end leaves that end (its vertical leg) at the dip height."""
    cum = _cum(pts)
    L = cum[-1]
    if not zones or L <= 0:
        return [[q[0], q[1], zf] for q in pts]
    corners = cum                      # interior corners and both run ends (the vertical legs bend there too)

    def snap(s: float) -> float:
        c = min(corners, key=lambda c: abs(c - s), default=None)
        return c if c is not None and abs(c - s) < SNAP else s

    dips = [(snap(lo - DIP_HALF), snap(lo - DIP_FLAT), snap(hi + DIP_FLAT), snap(hi + DIP_HALF), zl) for (lo, hi), zl in zip(zones, z_low)]

    def z_at(s: float) -> float:
        for b0, b1, b2, b3, zl in dips:
            if b1 <= s <= b2:
                return zl
            if b0 < s < b1:
                return zf + (zl - zf) * (s - b0) / (b1 - b0)
            if b2 < s < b3:
                return zl + (zf - zl) * (s - b2) / (b3 - b2)
        return zf

    stations = sorted({*cum, *(min(max(b, 0.0), L) for d in dips for b in d[:4])})
    out: list[list[float]] = []
    for s in stations:
        k = min(max(bisect_right(cum, s) - 1, 0), len(pts) - 2)
        a, b = pts[k], pts[k + 1]
        seg = cum[k + 1] - cum[k]
        if abs(s - cum[k]) < 1e-9:
            xy = a
        elif abs(s - cum[k + 1]) < 1e-9:
            xy = b
        else:
            t = (s - cum[k]) / seg
            xy = (round(a[0] + (b[0] - a[0]) * t, 4), round(a[1] + (b[1] - a[1]) * t, 4))
        q = [xy[0], xy[1], round(z_at(s), 4)]
        if not out or math.dist(out[-1], q) > 1e-6:
            out.append(q)
    return out
