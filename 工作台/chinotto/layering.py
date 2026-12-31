"""Chinotto v03 — local crossing repair in the ceiling plenum ("交叉处局部翻弯").

Every asset first gets one base elevation (router conflict graph). Where a run still comes closer than
r1 + r2 + 10 mm to another ASSET (all of its pipes, so a hop clears a whole tee cluster at once), the run is lifted
or lowered over just that stretch, with vertical transitions outside the conflict zone. A candidate is accepted
only if every changed piece clears every other asset's pipe and every fixed element (beam / header / ceiling
board / drop slab) with the same rules as the acceptance audit.

Tee points stay connected: a branch tapped inside the lifted stretch is lifted with it (its tap moves to the new
level and the branch returns to its own level after a short run), and a branch whose own start lies in the
stretch rises vertically right at its tap. Transitions are at least 30 mm tall and never closer than the strict
straight-length floor to an existing corner, so hops do not create "彎折直段不足".

Local edits (hops and sidesteps) are also checked with the audit's concealment rule: they may not add bare (露明)
length nor an in-wall run longer than 0.8 m. A stretch that was already bare (e.g. crossing the core of a wall
thicker than the 0.13 m wall zone) is not blamed on the hop. Candidate levels are pre-filtered exactly against
the other assets beside the lifted run before the full check.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from shapely.geometry import LineString, Point

from .audit import _prism_gap, _straight_through, radius
from .resolve import pipe_segments, seg_matrix

CLR = 0.010
MARGIN = 0.005
STEP = 0.005
MIN_DZ = 0.030           # a vertical transition must be longer than the pipe OD (strict bend floor)


def _chains(pts):
    """Maximal runs of horizontal plenum segments (same z, z >= 1.8) as (start index, end index)."""
    out, i = [], 0
    while i < len(pts) - 1:
        a, b = pts[i], pts[i + 1]
        if abs(a[2] - b[2]) < 1e-6 and a[2] >= 1.8 and math.dist(a[:2], b[:2]) > 1e-6:
            j = i
            while j < len(pts) - 1 and abs(pts[j][2] - pts[j + 1][2]) < 1e-6 and math.dist(pts[j][:2], pts[j + 1][:2]) > 1e-6:
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def _cut(chain_pts, s):
    """Point at arclength s along a 3D polyline (z constant)."""
    acc = 0.0
    for a, b in zip(chain_pts, chain_pts[1:]):
        L = math.dist(a[:2], b[:2])
        if acc + L >= s - 1e-9:
            t = 0.0 if L < 1e-12 else (s - acc) / L
            return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2]]
        acc += L
    return list(chain_pts[-1])


def _stations(chain_pts):
    out, acc = [0.0], 0.0
    for a, b in zip(chain_pts, chain_pts[1:]):
        acc += math.dist(a[:2], b[:2])
        out.append(acc)
    return out


def _lift(chain_pts, s0, s1, z_new, keep_start, keep_end):
    """Rebuild a chain with [s0, s1] at z_new and vertical transitions (an end transition is dropped when that end
    is a riser/drop top that may simply move)."""
    st = _stations(chain_pts)
    L = st[-1]
    s0, s1 = max(0.0, s0), min(L, s1)
    z0 = chain_pts[0][2]
    marks = sorted({0.0, L, s0, s1, *st})
    out = []
    for s in marks:
        q = _cut(chain_pts, s)
        inside = s0 - 1e-9 <= s <= s1 + 1e-9
        if abs(s - s0) < 1e-9 and (s0 > 1e-9 or keep_start):
            out.append([q[0], q[1], z0])
            out.append([q[0], q[1], z_new])
        elif abs(s - s1) < 1e-9 and (s1 < L - 1e-9 or keep_end):
            out.append([q[0], q[1], z_new])
            out.append([q[0], q[1], z0])
        else:
            out.append([q[0], q[1], z_new if inside else z0])
    clean = [out[0]]
    for q in out[1:]:
        if math.dist(q, clean[-1]) > 1e-7:
            clean.append(q)
    return clean


def _bend_ok(pts, od_mm: float, junctions=()) -> bool:
    """Strict straight-length floor (same formula as the external bend audit): a straight piece between turns
    must be longer than OD/2 * sum(tan(turn/2)) at its ends. Tee points end a straight piece without a turn."""
    q = [pts[0]]
    for p in pts[1:]:
        if math.dist(p, q[-1]) > 1e-7:
            q.append(p)
    keep = [q[0]]
    for i in range(1, len(q) - 1):
        a, b, c = keep[-1], q[i], q[i + 1]
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - b[k] for k in range(3)]
        lu, lv = math.sqrt(sum(x * x for x in u)), math.sqrt(sum(x * x for x in v))
        if lu < 1e-9 or lv < 1e-9:
            continue
        cos = sum(x * y for x, y in zip(u, v)) / (lu * lv)
        if cos > 1 - 1e-6 and not any(math.dist(b, j) <= 0.002 for j in junctions):
            continue
        keep.append(b)
    keep.append(q[-1])
    if len(keep) < 3:
        return True
    ang = [0.0]
    for a, b, c in zip(keep, keep[1:], keep[2:]):
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - b[k] for k in range(3)]
        lu, lv = math.sqrt(sum(x * x for x in u)), math.sqrt(sum(x * x for x in v))
        cos = max(-1.0, min(1.0, sum(x * y for x, y in zip(u, v)) / (lu * lv)))
        ang.append(math.acos(cos))
    ang.append(0.0)
    r = od_mm / 2000.0
    for i, (a, b) in enumerate(zip(keep, keep[1:])):
        pair = [t for t in ang[i:i + 2] if 0.009 < t < math.pi - 0.009]
        if pair and math.dist(a, b) <= r * sum(math.tan(t / 2) for t in pair) + 0.001:
            return False
    return True


class Layering:
    def __init__(self, pipes: list[dict[str, Any]], elements: list[tuple], taps: list[dict[str, Any]], walk_geom: Any = None,
                 conceal: Any = None):
        self.conceal = conceal                   # ConcealmentChecker: local edits may not create 露明 / long in-wall runs
        self.pipes = pipes
        self.by_id = {p['id']: p for p in pipes}
        self.elements = [(kind, eid, poly, z0, z1, poly.bounds) for kind, eid, poly, z0, z1 in elements
                         if kind not in ('樓板', '設備', '家具', '承重柱')]
        self.taps = taps
        self.boards = [(eid, poly, z0, z1) for kind, eid, poly, z0, z1 in elements if kind == '吊頂']
        self.caps = [(poly, z0) for kind, eid, poly, z0, z1 in elements if kind == '頂板']
        self.beams = {eid: {'poly': list(poly.exterior.coords), 'bottom': z0, 'top': z1} for kind, eid, poly, z0, z1 in elements if kind == '梁'}
        self.headers = [(poly, z1) for kind, eid, poly, z0, z1 in elements if kind == '門頭梁']
        self.walk_geom = walk_geom.buffer(0.02) if walk_geom is not None and not walk_geom.is_empty else None
        self.rebuild()

    def rebuild(self) -> None:
        owners, assets, R, C, D = [], [], [], [], []
        for k, q in enumerate(self.pipes):
            rq = radius(q)
            S0, S1 = pipe_segments(q)
            if rq is None or not len(S0):
                continue
            owners.append(np.full(len(S0), k))
            assets.append(np.full(len(S0), str(q.get('asset') or q['id']), dtype=object))
            R.append(np.full(len(S0), rq))
            C.append(S0)
            D.append(S1)
        if not owners:
            self.owner = np.zeros(0, dtype=int)
            self.asset = np.empty(0, dtype=object)
            self.R = np.zeros(0, dtype=float)
            self.C = np.zeros((0, 3), dtype=float)
            self.D = np.zeros((0, 3), dtype=float)
        else:
            self.owner = np.concatenate(owners)
            self.asset = np.concatenate(assets)
            self.R = np.concatenate(R)
            self.C = np.concatenate(C)
            self.D = np.concatenate(D)
        self.lo = np.minimum(self.C, self.D)
        self.hi = np.maximum(self.C, self.D)
        self.index = {q['id']: k for k, q in enumerate(self.pipes)}

    def band(self, plan, r):
        lo = max([z1 + r + CLR + MARGIN for _, poly, _, z1 in self.boards if poly.distance(plan) < r + CLR]
                 + [z1 + r + CLR + MARGIN for poly, z1 in self.headers if poly.distance(plan) < r + CLR] + [1.8])
        hi = min([z0 - r - CLR - MARGIN for poly, z0 in self.caps if poly.distance(plan) < r + CLR + MARGIN] + [9.0])
        return lo, hi

    def clear(self, pipe, changed, bare_allow: float = 1e-3) -> bool:
        r = radius(pipe) or 0.0
        A = np.asarray(changed, dtype=float)
        blo = A.min(0) - (r + 0.06)
        bhi = A.max(0) + (r + 0.06)
        mask = self.asset != str(pipe.get('asset') or pipe['id'])
        mask &= ~(np.any(self.lo > bhi, axis=1) | np.any(self.hi < blo, axis=1))
        if mask.any():
            d = seg_matrix(A[:-1], A[1:], self.C[mask], self.D[mask])[0]
            if float((d - r - self.R[mask][None, :]).min()) < CLR + 0.001:
                return False
        x0, y0, x1, y1 = blo[0], blo[1], bhi[0], bhi[1]
        for kind, eid, poly, z0, z1, (ex0, ey0, ex1, ey1) in self.elements:
            if ex1 < x0 or ex0 > x1 or ey1 < y0 or ey0 > y1:
                continue
            for a, b in zip(changed, changed[1:]):
                if kind == '梁' and _straight_through(a, b, r, self.beams[eid], CLR):
                    continue
                hit = _prism_gap(a, b, r, poly, z0, z1, r + CLR)
                if hit and hit[0] < CLR + 0.001:
                    return False
        if self.conceal is not None:                # same rule as the audit: nothing (new) bare, in-wall runs <= 0.8 m
            total = 0.0
            for a, b in zip(changed, changed[1:]):
                bare, inwall = self.conceal.pieces(a, b, r)
                total += bare
                if total > bare_allow or inwall > 0.8:
                    return False
        return True

    def bare_of(self, pts, r) -> float:
        """Bare (露明) length already present along a stretch: a hop may not add to it, but is not blamed for it."""
        if self.conceal is None:
            return 0.0
        return sum(self.conceal.pieces(a, b, r)[0] for a, b in zip(pts, pts[1:]))

    def _branches_at(self, asset, p, z0, exclude):
        """Pipes of `asset` whose first point is the tee at p (same level)."""
        out = []
        for q in self.pipes:
            if q is exclude or q.get('asset') != asset or q.get('status') != 'chinotto':
                continue
            s = q['points'][0]
            if math.dist(s[:2], p[:2]) < 0.003 and abs(s[2] - z0) < 1e-4:
                out.append(q)
        return out

    def _carry_branch(self, br, zn, pad):
        """Branch starting at a lifted tee: start at zn, keep zn for `pad`, then return to its own level."""
        pts = br['points']
        ch = _chains(pts)
        if not ch or ch[0][0] != 0:
            return None
        ci, cj = ch[0]
        chain = pts[ci:cj + 1]
        L = _stations(chain)[-1]
        keep_end = cj == len(pts) - 1 or math.dist(pts[cj + 1][:2], pts[cj][:2]) > 1e-6
        s1 = min(L, pad)
        st = _stations(chain)
        for v in st[1:-1]:                       # never leave a transition just short of a corner
            if abs(s1 - v) < 0.03:
                s1 = v
        new_chain = _lift(chain, 0.0, s1, zn, False, keep_end)
        return new_chain + pts[cj + 1:], new_chain + pts[cj + 1:cj + 2]

    def _free_levels(self, pipe, stretch, r, cands):
        """Exact pre-filter for the lifted horizontal run: drop every level at which some other asset's segment
        lying beside that run (in plan) would be closer than r1 + r2 + CLR + 1 mm in 3D. Pipes are orthogonal at
        this stage, so the 3D gap is sqrt(plan gap^2 + vertical gap^2); `clear()` still checks every survivor."""
        if not cands or len(stretch) < 2:
            return cands
        P = np.asarray([q[:2] for q in stretch], dtype=float)
        mask = self.asset != str(pipe.get('asset') or pipe['id'])
        lo2 = P.min(0) - (r + 0.08)
        hi2 = P.max(0) + (r + 0.08)
        mask &= ~((self.hi[:, 0] < lo2[0]) | (self.lo[:, 0] > hi2[0]) | (self.hi[:, 1] < lo2[1]) | (self.lo[:, 1] > hi2[1]))
        if not mask.any():
            return cands
        C, D, R = self.C[mask], self.D[mask], self.R[mask]
        A0 = np.column_stack([P[:-1], np.zeros(len(P) - 1)])
        A1 = np.column_stack([P[1:], np.zeros(len(P) - 1)])
        B0 = np.column_stack([C[:, :2], np.zeros(len(C))])
        B1 = np.column_stack([D[:, :2], np.zeros(len(D))])
        dplan = seg_matrix(A0, A1, B0, B1)[0].min(axis=0)          # plan gap of each other segment to the run
        need = r + R + CLR + 0.001
        sel = dplan < need
        if not sel.any():
            return cands
        zlo = np.minimum(C[sel, 2], D[sel, 2])
        zhi = np.maximum(C[sel, 2], D[sel, 2])
        reach = np.sqrt(np.maximum(need[sel] ** 2 - dplan[sel] ** 2, 0.0))
        out = []
        for zn in cands:
            gap = np.maximum(0.0, np.maximum(zlo - zn, zn - zhi))
            if not (gap < reach - 1e-9).any():
                out.append(zn)
        return out

    def try_hop(self, pipe, others: list[dict[str, Any]], focus=None) -> bool:
        pts = pipe['points']
        r = radius(pipe) or 0.0
        od = float(pipe.get('outer_mm') or 20)
        ro = max(radius(o) or 0.0 for o in others)
        need = r + ro + CLR + 0.002
        pad = need + 0.01
        segs_o = [pipe_segments(o) for o in others]
        segs_o = [sg for sg in segs_o if len(sg[0])]
        if not segs_o:
            return False
        OC = np.concatenate([sg[0] for sg in segs_o])
        OD = np.concatenate([sg[1] for sg in segs_o])
        P = np.asarray(pts, dtype=float)
        blo, bhi = P.min(0) - need - 0.01, P.max(0) + need + 0.01
        keep = ~(np.any(np.minimum(OC, OD) > bhi, axis=1) | np.any(np.maximum(OC, OD) < blo, axis=1))
        OC, OD = OC[keep], OD[keep]
        if not len(OC):
            return False
        asset = pipe.get('asset')
        tees = [t['p'] for t in self.taps if t.get('asset') == asset]
        for ci, cj in _chains(pts):
            chain = pts[ci:cj + 1]
            z0 = chain[0][2]
            st = _stations(chain)
            L = st[-1]
            CA = np.asarray(chain, dtype=float)
            seg_near = seg_matrix(CA[:-1], CA[1:], OC, OD)[0].min(axis=1) < need + 0.001
            close: list[float] = []
            underpass_z_cap: float | None = None
            if seg_near.any():
                n = max(2, int(L / 0.01))
                sa = np.arange(n + 1) * (L / n)
                # only the 1 cm samples on chain segments that come close at all
                seg_of = np.clip(np.searchsorted(np.asarray(st), sa, side='right') - 1, 0, len(chain) - 2)
                sa = sa[seg_near[seg_of] | seg_near[np.clip(seg_of - 1, 0, len(chain) - 2)]]
                Q = np.column_stack([np.interp(sa, st, CA[:, 0]), np.interp(sa, st, CA[:, 1]), np.full(len(sa), z0)])
                dmin = seg_matrix(Q, Q, OC, OD)[0].min(axis=1)
                close = [float(sk) for sk, dk in zip(sa, dmin) if dk < need + 0.001]
            if not close and focus is not None:
                fz_hit = float(focus[2])
                end_drop = (
                    cj + 1 < len(pts)
                    and math.dist(pts[cj][:2], pts[cj + 1][:2]) < 1e-4
                    and pts[cj + 1][2] < z0 - 0.1
                    and math.dist(pts[cj][:2], focus[:2]) < need + 0.05
                    and pts[cj + 1][2] - 0.05 <= fz_hit < z0 - 0.01
                )
                start_drop = (
                    ci > 0
                    and math.dist(pts[ci - 1][:2], pts[ci][:2]) < 1e-4
                    and pts[ci - 1][2] < z0 - 0.1
                    and math.dist(pts[ci][:2], focus[:2]) < need + 0.05
                    and pts[ci - 1][2] - 0.05 <= fz_hit < z0 - 0.01
                )
                if end_drop or start_drop:
                    n = max(4, int(L / 0.02))
                    sa = np.arange(n + 1) * (L / n)
                    Q = np.column_stack([np.interp(sa, st, CA[:, 0]), np.interp(sa, st, CA[:, 1]), np.full(len(sa), fz_hit)])
                    dmin = seg_matrix(Q, Q, OC, OD)[0].min(axis=1)
                    hit_s = [float(sk) for sk, dk in zip(sa, dmin) if dk < need + 0.003]
                    if hit_s:
                        # Drop early before reaching the lower horizontal pipe so the vertical leg never pierces it
                        if end_drop:
                            # walk backwards from L through the contiguous clash zone near the drop
                            c_start = L
                            for sk, dk in zip(reversed(sa), reversed(dmin)):
                                if dk < need + 0.003:
                                    c_start = float(sk)
                                elif c_start < L and c_start - float(sk) > 2 * pad + 0.03:
                                    break
                            close = [c_start, L]
                        else:
                            c_end = 0.0
                            for sk, dk in zip(sa, dmin):
                                if dk < need + 0.003:
                                    c_end = float(sk)
                                elif c_end > 0.0 and float(sk) - c_end > 2 * pad + 0.03:
                                    break
                            close = [0.0, c_end]
                        underpass_z_cap = fz_hit - 0.005
            if not close:
                continue
            clusters = [[close[0], close[-1]]] if underpass_z_cap is not None else [[close[0], close[0]]]
            if underpass_z_cap is None:
                for sk in close[1:]:
                    if sk - clusters[-1][1] < 2 * pad + 0.03:
                        clusters[-1][1] = sk
                    else:
                        clusters.append([sk, sk])
            if focus is not None:
                sub0 = LineString([q[:2] for q in chain])
                fs = sub0.project(Point(focus[:2]))
                clusters.sort(key=lambda c: 0 if c[0] - pad <= fs <= c[1] + pad else min(abs(fs - c[0]), abs(fs - c[1])))
            keep_start = ci == 0 or math.dist(pts[ci - 1][:2], pts[ci][:2]) > 1e-6
            keep_end = cj == len(pts) - 1 or math.dist(pts[cj + 1][:2], pts[cj][:2]) > 1e-6
            sub = LineString([q[:2] for q in chain])
            for c0, c1 in clusters:
                seen_spans: set[tuple[float, float]] = set()
                for extra in (0.0, 0.12, 0.28):
                    s0, s1 = max(0.0, c0 - pad - extra), min(L, c1 + pad + extra)
                    # transitions never sit just short of a corner (strict straight-length floor)
                    for v in st[1:-1]:
                        if s0 - 0.03 < v < s0 + 0.03:
                            s0 = min(s0, v)
                        if s1 - 0.03 < v < s1 + 0.03:
                            s1 = max(s1, v)
                    if s0 < 0.03:
                        s0 = 0.0
                    if s1 > L - 0.03:
                        s1 = L
                    span_key = (round(s0, 4), round(s1, 4))
                    if span_key in seen_spans:
                        continue
                    seen_spans.add(span_key)
                    # tees inside the stretch: this pipe's own start rises at its tee; other branches are carried along
                    carried = []
                    blocked = False
                    for p in tees:
                        if sub.distance(Point(p[:2])) > 0.003 or abs(p[2] - z0) > 1e-4:
                            continue
                        sp = sub.project(Point(p[:2]))
                        if ci == 0 and sp < 1e-4:
                            continue
                        if s0 - 0.005 <= sp <= s1 + 0.005:
                            if abs(sp - s0) < 0.03 or abs(sp - s1) < 0.03:
                                blocked = True
                                break
                            brs = self._branches_at(asset, p, z0, pipe)
                            if not brs:
                                blocked = True
                                break
                            carried.append((p, brs))
                    if blocked:
                        continue
                    stretch = [_cut(chain, max(0.0, s0))] + [q for q, sq in zip(chain, st) if max(0.0, s0) < sq < min(L, s1)] + [_cut(chain, min(L, s1))]
                    plan = LineString([q[:2] for q in stretch]) if LineString([q[:2] for q in stretch]).length > 1e-6 else Point(stretch[0][:2]).buffer(0.01)
                    lo, hi = self.band(plan, r)
                    if underpass_z_cap is not None:
                        hi = min(hi, underpass_z_cap)
                    cands = []
                    z_step = STEP if extra == 0.0 else 0.02
                    z = lo
                    while z <= hi + 1e-9:
                        if abs(z - z0) >= MIN_DZ - 1e-9:
                            cands.append(round(z, 4))
                        z += z_step
                    cands.sort(key=lambda zz: abs(zz - z0))
                    cands = self._free_levels(pipe, stretch, r, cands)
                    allow = self.bare_of(stretch, r) + 1e-3
                    fallback = None
                    for zn in cands:
                        new_chain = _lift(chain, s0, s1, zn, keep_start, keep_end)
                        new_pts = pts[:ci] + new_chain + pts[cj + 1:]
                        idx = [k for k, q in enumerate(new_chain) if abs(q[2] - zn) < 1e-6]
                        if not idx:
                            continue
                        k0, k1 = max(0, idx[0] - 1), min(len(new_chain) - 1, idx[-1] + 1)
                        changed = new_chain[k0:k1 + 1]
                        if k0 == 0 and ci > 0:
                            changed = [pts[ci - 1], *changed]
                        if k1 == len(new_chain) - 1 and cj + 1 < len(pts):
                            changed = [*changed, pts[cj + 1]]
                        if len(changed) < 2 or not self.clear(pipe, changed, bare_allow=allow):
                            continue
                        br_new = []
                        ok = True
                        for p, brs in carried:
                            for br in brs:
                                got = self._carry_branch(br, zn, pad + 0.02)
                                if got is None or not self.clear(br, got[1]):
                                    ok = False
                                    break
                                br_new.append((br, got[0]))
                            if not ok:
                                break
                        if not ok:
                            continue
                        bend_fine = _bend_ok(new_pts, od, tees) and all(_bend_ok(bp, float(br.get('outer_mm') or 20), tees) for br, bp in br_new)
                        if not bend_fine:
                            if fallback is None:
                                fallback = (zn, new_pts, br_new)
                            continue
                        self._apply(pipe, zn, new_pts, br_new, carried, others)
                        return True
                    if fallback is not None:
                        self._apply(pipe, fallback[0], fallback[1], fallback[2], carried, others)
                        return True
        return False

    def try_sidestep(self, pipe, others: list[dict[str, Any]], focus=None) -> bool:
        """Local horizontal sidestep in the ceiling plenum to clear vertical risers / drain stacks or tight Z crossings."""
        pts = pipe['points']
        if len(pts) < 2 or focus is None:
            return False
        r = radius(pipe) or 0.0
        od = float(pipe.get('outer_mm') or 20)
        ro = max(radius(o) or 0.0 for o in others)
        need = r + ro + CLR + 0.004
        pad = need + 0.015
        segs_o = [pipe_segments(o) for o in others]
        segs_o = [sg for sg in segs_o if len(sg[0])]
        if not segs_o:
            return False
        OC = np.concatenate([sg[0] for sg in segs_o])
        OD = np.concatenate([sg[1] for sg in segs_o])
        asset = pipe.get('asset')
        tees = [t['p'] for t in self.taps if t.get('asset') == asset]

        # Candidate straight horizontal ceiling segments closest to focus
        cand_segs = []
        fx, fy, fz = float(focus[0]), float(focus[1]), float(focus[2])
        for i in range(len(pts) - 1):
            a, b = pts[i], pts[i + 1]
            if abs(a[2] - b[2]) > 1e-5 or a[2] < 1.8:
                continue
            L = math.dist(a[:2], b[:2])
            if L < 0.09:
                continue
            if abs(a[2] - fz) > need + 0.04:
                continue
            d_f = LineString([a[:2], b[:2]]).distance(Point(fx, fy))
            if d_f <= need + 0.08:
                cand_segs.append((d_f, i, L))
        cand_segs.sort(key=lambda x: x[0])

        for _, seg_i, L in cand_segs:
            a, b = pts[seg_i], pts[seg_i + 1]
            z0 = a[2]
            dx, dy = b[0] - a[0], b[1] - a[1]
            ux, uy = dx / L, dy / L
            nx, ny = -uy, ux

            # Sample along segment to locate local conflict clusters near focus
            n = max(4, int(L / 0.01))
            sa = np.arange(n + 1) * (L / n)
            Q = np.column_stack([a[0] + ux * sa, a[1] + uy * sa, np.full(len(sa), z0)])
            dmin = seg_matrix(Q, Q, OC, OD)[0].min(axis=1)
            close = [float(sk) for sk, dk in zip(sa, dmin) if dk < need + 0.002]
            if not close:
                continue
            clusters = [[close[0], close[0]]]
            for sk in close[1:]:
                if sk - clusters[-1][1] < 2 * pad + 0.03:
                    clusters[-1][1] = sk
                else:
                    clusters.append([sk, sk])
            seg_ls = LineString([a[:2], b[:2]])
            fs = seg_ls.project(Point(fx, fy))
            clusters.sort(key=lambda c: 0.0 if c[0] - pad <= fs <= c[1] + pad else min(abs(fs - c[0]), abs(fs - c[1])))

            # Keep straight-length clearance from segment ends (or absorb to end if prev/next seg runs along normal)
            prev_perp = (
                seg_i > 0
                and abs(pts[seg_i - 1][2] - z0) < 1e-5
                and math.dist(pts[seg_i - 1][:2], a[:2]) >= 0.03
                and abs((pts[seg_i - 1][0] - a[0]) * ux + (pts[seg_i - 1][1] - a[1]) * uy) < 1e-3
            )
            next_perp = (
                seg_i + 2 < len(pts)
                and abs(pts[seg_i + 2][2] - z0) < 1e-5
                and math.dist(b[:2], pts[seg_i + 2][:2]) >= 0.03
                and abs((pts[seg_i + 2][0] - b[0]) * ux + (pts[seg_i + 2][1] - b[1]) * uy) < 1e-3
            )
            orig_out = seg_ls.difference(self.walk_geom).length if self.walk_geom is not None else 0.0

            for c0, c1 in clusters:
                for cur_pad in (pad, need + 0.003):
                    s0 = max(0.0, c0 - cur_pad)
                    s1 = min(L, c1 + cur_pad)
                    if s0 < 0.038:
                        s0 = 0.0 if prev_perp else 0.038
                    if s1 > L - 0.038:
                        s1 = L if next_perp else L - 0.038
                    if s1 - s0 < 0.020:
                        continue

                    # Do not move a stretch that carries a same-asset tee
                    has_tee = False
                    for tp in tees:
                        if abs(tp[2] - z0) < 1e-4 and seg_ls.distance(Point(tp[:2])) < 0.004:
                            sp = seg_ls.project(Point(tp[:2]))
                            if s0 - 0.032 <= sp <= s1 + 0.032:
                                has_tee = True
                                break
                    if has_tee:
                        continue

                    whole_shift = (s0 <= 1e-4 and s1 >= L - 1e-4)
                    if whole_shift:
                        mags = (0.014, 0.028, 0.048, need + 0.015, need + 0.055)
                    else:
                        mags = (0.036, need + 0.008, need + 0.035, need + 0.085)
                    seen_mags = []
                    for m in mags:
                        mr = round(max(0.010 if whole_shift else 0.032, m), 4)
                        if mr not in seen_mags:
                            seen_mags.append(mr)

                    for off_mag in seen_mags:
                        for sgn in (1.0, -1.0):
                            d_off = off_mag * sgn
                            ox, oy = nx * d_off, ny * d_off
                            p0 = [round(a[0] + ux * s0, 4), round(a[1] + uy * s0, 4), z0]
                            p1 = [round(a[0] + ux * s1, 4), round(a[1] + uy * s1, 4), z0]
                            q0 = [round(p0[0] + ox, 4), round(p0[1] + oy, 4), z0]
                            q1 = [round(p1[0] + ox, 4), round(p1[1] + oy, 4), z0]

                            # Cheap pre-check: sidestepped core segment must actually clear `others` first
                            if float(seg_matrix([q0], [q1], OC, OD)[0].min()) < r + ro + CLR + 0.001:
                                continue

                            mid = []
                            changed = []
                            if s0 > 1e-4:
                                mid.extend([a, p0, q0])
                                changed.extend([p0, q0])
                            else:
                                mid.append(q0)
                                if seg_i > 0:
                                    changed.append(pts[seg_i - 1])
                                changed.append(q0)
                            mid.append(q1)
                            changed.append(q1)
                            if s1 < L - 1e-4:
                                mid.extend([p1, b])
                                changed.append(p1)
                            elif seg_i + 2 < len(pts):
                                changed.append(pts[seg_i + 2])

                            new_pts = pts[:seg_i] + mid + pts[seg_i + 2:]
                            clean = [new_pts[0]]
                            for q in new_pts[1:]:
                                if math.dist(q, clean[-1]) > 1e-6:
                                    clean.append(q)
                            if len(clean) < 2 or len(changed) < 2:
                                continue
                            if self.walk_geom is not None:
                                new_ls = LineString([q[:2] for q in changed])
                                old_sub = LineString([p0[:2], p1[:2]])
                                old_out = old_sub.difference(self.walk_geom).length
                                tol_out = 0.25 if (pipe.get('system') == 'lighting' and old_out > 0.02) else 0.02
                                if new_ls.difference(self.walk_geom).length > old_out + tol_out:
                                    continue
                            if not _bend_ok(clean, od, tees):
                                continue
                            if not self.clear(pipe, changed):
                                continue

                            pipe['points'] = clean
                            pipe.setdefault('local_sidesteps', []).append({'offset': round(d_off, 4), 'around': others[0].get('asset') or others[0]['id']})
                            self.rebuild()
                            return True
        return False

    def _apply(self, pipe, zn, new_pts, br_new, carried, others):
        pipe['points'] = new_pts
        pipe.setdefault('local_hops', []).append({'z': zn, 'over': others[0].get('asset') or others[0]['id']})
        for br, bp in br_new:
            br['points'] = bp
        for p, _ in carried:
            p[2] = zn                           # the tee moves with the run (junction boxes / locks follow)
        self.rebuild()


def repair(pipes: list[dict[str, Any]], elements: list[tuple], taps: list[dict[str, Any]], find_clashes, rounds: int = 30, walk_geom: Any = None,
           conceal: Any = None) -> dict[str, int]:
    lay = Layering(pipes, elements, taps, walk_geom=walk_geom, conceal=conceal)
    by_asset: dict[str, list[dict[str, Any]]] = {}
    for p in pipes:
        by_asset.setdefault(str(p.get('asset') or p['id']), []).append(p)
    fixed = 0
    sidesteps = 0
    failures: dict[tuple[str, str], int] = {}      # a pair that failed twice is left for the report
    cl = find_clashes(pipes)
    for _ in range(rounds):
        if not cl:
            break
        progress = False
        tried: set[tuple[str, str]] = set()
        for c in cl:
            a, b = (lay.by_id[c['pipes'][0]], lay.by_id[c['pipes'][1]])
            order = [x for x in (b, a) if x.get('status') == 'chinotto']
            order.sort(key=lambda x: (x.get('system') in ('cold', 'hot'), -len(x['points'])))
            for mover in order:
                other = a if mover is b else b
                key = (mover['id'], str(other.get('asset') or other['id']))
                if key in tried or failures.get(key, 0) >= 2:
                    continue
                tried.add(key)
                # When colliding with a vertical riser / feed drop / drain stack spanning the clash elevation,
                # horizontal sidestep is far more effective than Z-hop.
                o_pts = other.get('points') or []
                fz_c = float(c['p'][2])
                is_vert_hit = any(
                    math.dist(pa[:2], pb[:2]) < 0.01
                    and abs(pb[2] - pa[2]) >= 0.5
                    and min(pa[2], pb[2]) - 0.05 <= fz_c <= max(pa[2], pb[2]) + 0.05
                    for pa, pb in zip(o_pts, o_pts[1:])
                )
                if is_vert_hit:
                    if lay.try_sidestep(mover, by_asset[key[1]], c['p']):
                        sidesteps += 1
                        progress = True
                        break
                    if lay.try_hop(mover, by_asset[key[1]], c['p']):
                        fixed += 1
                        progress = True
                        break
                else:
                    if lay.try_hop(mover, by_asset[key[1]], c['p']):
                        fixed += 1
                        progress = True
                        break
                    if lay.try_sidestep(mover, by_asset[key[1]], c['p']):
                        sidesteps += 1
                        progress = True
                        break
                failures[key] = failures.get(key, 0) + 1
        if not progress:
            break
        cl = find_clashes(pipes)
    return {'hops': fixed, 'sidesteps': sidesteps, 'remaining': len(cl)}
