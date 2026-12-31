"""Chinotto v03 plenum elevations: one z per asset from elevation bands and a greedy conflict-graph
assignment (runs closer than r1 + r2 + 10 mm are separated vertically; a run passing over another asset's drop
stays above it).

Split out of router.route_all_systems() without any change of behaviour.
"""
from __future__ import annotations

import time
from typing import Any, Callable

from shapely.geometry import LineString
from shapely.ops import unary_union

from .cpsat import cp_model, make_solver
from .geometry import ArchModel
from .routekit import CLR, MARGIN, Z_STEP, Tree, _radius, _sep


def asset_geometry(trees: list[Tree]) -> tuple[dict[str, Any], dict[str, float], dict[str, list[tuple[float, float]]]]:
    """Plan geometry, pipe radius and riser positions of every asset."""
    plan: dict[str, list[list[tuple[float, float]]]] = {}
    for tr in trees:
        for tid in tr.order:
            plan.setdefault(tr.asset, []).append(tr.paths[tid])
    radius = {tr.asset: _radius(tr.system) for tr in trees}
    verticals: dict[str, list[tuple[float, float]]] = {}
    for tr in trees:
        for a in [tr.root, *tr.targets]:
            if a.mode in ('ceiling', 'feed') and not a.up:
                verticals.setdefault(tr.asset, []).append(a.drop)
    geoms = {k: unary_union([LineString(p) for p in v if len(p) >= 2]) for k, v in plan.items()}
    return geoms, radius, verticals


def elevation_bands(geoms: dict[str, Any], radius: dict[str, float], arch: ArchModel, headers: list[tuple], elements: list[tuple]) -> dict[str, tuple[float, float]]:
    """Each asset's band [highest ceiling crossed + r + 15 mm, lowest beam / drop slab above - r - 15 mm]."""
    bands: dict[str, tuple[float, float]] = {}
    for asset, g in geoms.items():
        r = radius[asset]
        lo = max((float(rm.ceiling_z) for rm in arch.rooms if rm.has_ceiling and rm.ceiling_z is not None and rm.poly.intersects(g)), default=2.3) + r + CLR + MARGIN
        lo = max([lo] + [top + r + CLR + MARGIN for _, poly, _, top in headers if poly.distance(g) < r + CLR])
        caps = [bot for _, poly, bot, _ in arch.beam_polys if poly.distance(g) < r + CLR + MARGIN]
        caps += [rm.slab_z for rm in arch.rooms if rm.poly.intersects(g)]
        caps += [z0 for kind, _, poly, z0, _ in elements if kind == '頂板' and poly.distance(g) < r + CLR + MARGIN]
        hi = min(caps, default=arch.wall_h) - r - CLR - MARGIN
        bands[asset] = (round(lo, 4), round(hi, 4))
    return bands


def conflict_graph(geoms: dict[str, Any], radius: dict[str, float], verticals: dict[str, list[tuple[float, float]]]):
    """near_h: runs closer than sep in plan (near_len = length of that stretch); over_v[(B, A)]: B passes over A's drop."""
    assets = list(geoms)
    near_len: dict[tuple[str, str], float] = {}
    near_h: dict[tuple[str, str], bool] = {}
    over_v: dict[tuple[str, str], bool] = {}     # (B, A): B's run passes over A's drop -> B must be above A
    import shapely as _shp3
    for g in geoms.values():
        _shp3.prepare(g)
    buf_cache: dict[tuple[str, float], Any] = {}
    for i, a in enumerate(assets):
        for b in assets[i + 1:]:
            s = _sep(radius[a], radius[b])
            near_h[(a, b)] = near_h[(b, a)] = geoms[a].distance(geoms[b]) < s
            if near_h[(a, b)]:
                key = (b, round(s, 5))
                if key not in buf_cache:
                    buf_cache[key] = geoms[b].buffer(s)
                near_len[(a, b)] = near_len[(b, a)] = max(0.05, geoms[a].intersection(buf_cache[key]).length)
    vpts = {a: _shp3.points([list(v) for v in verticals.get(a, [])]) for a in assets if verticals.get(a)}
    for b in assets:
        for a in assets:
            if a == b:
                continue
            s = _sep(radius[a], radius[b])
            over_v[(b, a)] = bool(a in vpts and (_shp3.distance(geoms[b], vpts[a]) < s).any())
    return near_h, near_len, over_v


def assign_levels(assets: list[str], bands: dict[str, tuple[float, float]], radius: dict[str, float],
                  near_h: dict, near_len: dict, over_v: dict) -> tuple[dict[str, float], float]:
    """Greedy assignment over fixed + 160 seeded random orders; the order with least violation (then lowest z) wins."""
    # violation weight of putting asset i at z while asset j sits at zo (vectorised over the z grid):
    #   runs closer than sep in plan  -> |z - zo| >= sep   (weight = length of the close stretch)
    #   i's run passes over j's drop  -> z >= zo + sep     (0.05)
    #   j's run passes over i's drop  -> zo >= z + sep     (0.05)
    import numpy as np
    aidx = {k: i for i, k in enumerate(assets)}
    rad = np.array([radius[k] for k in assets])
    SEP = rad[:, None] + rad[None, :] + CLR + 0.003
    NEAR = np.zeros((len(assets), len(assets)))
    OVER = np.zeros((len(assets), len(assets)))
    for a_ in assets:
        for b_ in assets:
            if a_ != b_:
                NEAR[aidx[a_], aidx[b_]] = near_len.get((a_, b_), 0.05) if near_h.get((a_, b_)) else 0.0
                OVER[aidx[a_], aidx[b_]] = 0.05 if over_v.get((a_, b_)) else 0.0
    zgrid: dict[str, np.ndarray] = {}
    for a_ in assets:
        lo, hi = bands[a_]
        zl, z = [], lo
        while z <= hi + 1e-9:
            zl.append(z)
            z += Z_STEP
        zgrid[a_] = np.asarray(zl)

    def greedy(order: list[str]) -> tuple[float, float, dict[str, float]]:
        assigned: dict[str, float] = {}
        J: list[int] = []
        ZO: list[float] = []
        total = 0.0
        for asset in order:
            i = aidx[asset]
            zs = zgrid[asset]
            if not len(zs):
                best, best_bad = bands[asset][0], 1e18
            elif not J:
                best, best_bad = float(zs[0]), 0.0
            else:
                jj = np.asarray(J)
                d = zs[:, None] - np.asarray(ZO)[None, :]
                s_ = SEP[i, jj][None, :] - 1e-9
                bad = ((np.abs(d) < s_) * NEAR[i, jj]).sum(1) + ((d < s_) * OVER[i, jj]).sum(1) + ((-d < s_) * OVER[jj, i]).sum(1)
                k = int(np.argmin(bad))
                best, best_bad = float(zs[k]), float(bad[k])
            assigned[asset] = round(best, 4)
            J.append(i)
            ZO.append(assigned[asset])
            total += best_bad
        return total, sum(assigned.values()), assigned

    import random
    degree = {k: sum(bool(near_h.get((k, o))) + bool(over_v.get((k, o))) + bool(over_v.get((o, k))) for o in assets) for k in assets}
    width = {k: bands[k][1] - bands[k][0] for k in assets}
    over_out = {k: sum(1 for o in assets if over_v.get((k, o))) for k in assets}
    orders = [
        sorted(assets, key=lambda k: (width[k], -radius[k], -degree[k])),
        sorted(assets, key=lambda k: (-radius[k], width[k])),
        sorted(assets, key=lambda k: (-degree[k], width[k])),
        sorted(assets, key=lambda k: (0 if k.startswith('LT') else 1, width[k])),
        sorted(assets, key=lambda k: (over_out[k], width[k], -radius[k])),
    ]
    rng = random.Random(7)
    for _ in range(160):
        o = list(assets)
        rng.shuffle(o)
        orders.append(o)
    best_sol = None
    for o in orders:
        sol = greedy(o)
        if best_sol is None or sol[:2] < best_sol[:2]:
            best_sol = sol
        if best_sol[0] == 0 and len(orders) > 4 and o is orders[3]:
            break
    z_of: dict[str, float] = best_sol[2] if best_sol else {}
    z_violations = best_sol[0] if best_sol else 0
    return z_of, z_violations


LAST_ELEVATION_META: dict[str, Any] = {}


def _z_grid_values(lo: float, hi: float) -> list[float]:
    zl, z = [], lo
    while z <= hi + 1e-9:
        zl.append(round(z, 4))
        z += Z_STEP
    return zl


def _eval_elevation_violation(
    assets: list[str],
    z_of: dict[str, float],
    radius: dict[str, float],
    near_h: dict,
    near_len: dict,
    over_v: dict,
) -> float:
    viol = 0.0
    for i, a in enumerate(assets):
        za = z_of[a]
        for b in assets[i + 1:]:
            s = radius[a] + radius[b] + CLR + 0.003 - 1e-9
            d = za - z_of[b]
            if near_h.get((a, b)) and abs(d) < s:
                viol += float(near_len.get((a, b), 0.05))
            if over_v.get((a, b)) and d < s:
                viol += 0.05
            if over_v.get((b, a)) and -d < s:
                viol += 0.05
    return viol


def _canonical_tier_offset(asset: str) -> float:
    """Canonical residential MEP ceiling tier fraction in [0, 0.75] ('电上水下': CW < HW < LT < DT < EL),
    leaving >= 25% top headroom below band_hi so local hop repair never hits the slab."""
    if asset.startswith('CW'):
        return 0.0
    if asset.startswith('HW'):
        return 0.22
    if asset.startswith('LT'):
        return 0.42
    if asset.startswith('DT'):
        return 0.58
    return 0.72


def assign_levels_tiered(
    assets: list[str],
    bands: dict[str, tuple[float, float]],
    radius: dict[str, float],
    near_h: dict,
    near_len: dict,
    over_v: dict,
) -> tuple[dict[str, float], float]:
    """CP-SAT elevation solver with canonical system base tiers ('电上水下') and graceful narrow-band yield --
    zero random shuffles (the router's ceiling levels)."""
    t0 = time.perf_counter()
    if not assets:
        LAST_ELEVATION_META.clear()
        LAST_ELEVATION_META.update({'solver': 'tiered', 'status': 'TRIVIAL', 'infeasible': False, 'empty_bands': [], 'ms': 0.0})
        return {}, 0.0

    scale = 10000
    z_domains: dict[str, list[int]] = {}
    targets: dict[str, int] = {}
    empty_bands: list[str] = []
    for a in assets:
        lo, hi = bands[a]
        zl = _z_grid_values(lo, hi)
        if not zl:
            empty_bands.append(a)
            zl = [round(lo, 4)]
        dom = sorted({int(round(v * scale)) for v in zl})
        # Avoid 0 < (z - band_lo) <= 11mm for lighting so lamp drops never hit the 10mm OD/2 bend floor
        if a.startswith('LT') and len(dom) > 2:
            lo_i = dom[0]
            filtered = [v for v in dom if v == lo_i or v - lo_i > 110]
            if filtered:
                dom = filtered
        z_domains[a] = dom
        span = max(0.0, hi - lo)
        # Scale tier target within [lo, lo + min(0.15, span * 0.80)] to leave headroom for hops
        tgt_raw = int(round((lo + min(0.16, span * 0.80) * _canonical_tier_offset(a)) * scale))
        targets[a] = min(dom, key=lambda v: abs(v - tgt_raw))

    model = cp_model.CpModel()
    zvar = {
        a: model.NewIntVarFromDomain(cp_model.Domain.FromValues(z_domains[a]), f'zt_{i}')
        for i, a in enumerate(assets)
    }

    penalty_terms = []
    for i, a in enumerate(assets):
        for b in assets[i + 1:]:
            sep = int(round((radius[a] + radius[b] + CLR + 0.003) * scale))
            has_near = bool(near_h.get((a, b)))
            ov_ab = bool(over_v.get((a, b)))
            ov_ba = bool(over_v.get((b, a)))
            if not (has_near or ov_ab or ov_ba):
                continue
            if has_near:
                w = max(1, int(round(float(near_len.get((a, b), 0.05)) * 1000)))
                c_var = model.NewBoolVar(f'tnc_{i}_{b}')
                above = model.NewBoolVar(f'tab_{i}_{b}')
                model.Add(zvar[a] - zvar[b] >= sep).OnlyEnforceIf([above, c_var.Not()])
                model.Add(zvar[b] - zvar[a] >= sep).OnlyEnforceIf([above.Not(), c_var.Not()])
                penalty_terms.append(w * c_var)
            if ov_ab:
                bv = model.NewBoolVar(f'tov_{a}_{b}')
                model.Add(zvar[a] - zvar[b] >= sep).OnlyEnforceIf(bv.Not())
                penalty_terms.append(50 * bv)
            if ov_ba:
                bv = model.NewBoolVar(f'tov_{b}_{a}')
                model.Add(zvar[b] - zvar[a] >= sep).OnlyEnforceIf(bv.Not())
                penalty_terms.append(50 * bv)

    # Tie-breaker: stay close to canonical tier target (narrow bands yield gracefully) + tiny low-z preference
    tier_dev = []
    for i, a in enumerate(assets):
        dev = model.NewIntVar(0, max(1, z_domains[a][-1] - z_domains[a][0]), f'dev_{i}')
        model.AddAbsEquality(dev, zvar[a] - targets[a])
        tier_dev.append(dev * 4 + (zvar[a] - z_domains[a][0]))

    if penalty_terms:
        model.Minimize(sum(penalty_terms) * 1000000 + sum(tier_dev))
    else:
        model.Minimize(sum(tier_dev))

    solver = make_solver(0.35)
    status = solver.Solve(model)
    dt_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        LAST_ELEVATION_META.clear()
        LAST_ELEVATION_META.update({
            'solver': 'tiered', 'status': solver.StatusName(status),
            'infeasible': True, 'empty_bands': empty_bands, 'ms': dt_ms,
        })
        return assign_levels(assets, bands, radius, near_h, near_len, over_v)

    z_of = {a: round(solver.Value(zvar[a]) / scale, 4) for a in assets}
    z_viol = _eval_elevation_violation(assets, z_of, radius, near_h, near_len, over_v)
    # In tight infeasible bands (z_viol > 0), compare with greedy (which packs toward band_lo, giving try_hop max headroom)
    if z_viol > 1e-6:
        z_g, v_g = assign_levels(assets, bands, radius, near_h, near_len, over_v)
        if v_g <= z_viol + 1e-6 and sum(z_g.values()) < sum(z_of.values()):
            z_of, z_viol = z_g, v_g
    LAST_ELEVATION_META.clear()
    LAST_ELEVATION_META.update({
        'solver': 'tiered', 'status': solver.StatusName(status),
        'infeasible': bool(empty_bands or z_viol > 1e-6),
        'empty_bands': empty_bands, 'penalty': round(z_viol, 4), 'ms': dt_ms,
    })
    return z_of, z_viol


ElevationSolver = Callable[[list[str], dict[str, tuple[float, float]], dict[str, float], dict, dict, dict], tuple[dict[str, float], float]]

ELEVATION_SOLVERS: dict[str, ElevationSolver] = {
    'greedy': assign_levels,
    'tiered': assign_levels_tiered,
}
DEFAULT_ELEVATION_SOLVER = 'greedy'


def solve_elevations(
    assets: list[str],
    bands: dict[str, tuple[float, float]],
    radius: dict[str, float],
    near_h: dict,
    near_len: dict,
    over_v: dict,
    *,
    solver: str | None = None,
) -> tuple[dict[str, float], float]:
    name = solver or DEFAULT_ELEVATION_SOLVER
    if name not in ELEVATION_SOLVERS:
        raise ValueError(f'Unknown elevation solver: {name!r}')
    fn = ELEVATION_SOLVERS[name]
    res = fn(assets, bands, radius, near_h, near_len, over_v)
    if name == 'greedy':
        LAST_ELEVATION_META.clear()
        LAST_ELEVATION_META.update({'solver': 'greedy', 'infeasible': res[1] > 1e-6})
    return res
