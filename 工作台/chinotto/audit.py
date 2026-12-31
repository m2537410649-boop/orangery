"""Chinotto v03 — strict self-audit with the SAME rules as 智能建造系統 `construction.model.evaluate()`.

No self-exemptions: clashes only skip pipes of the same asset; a terminal only exempts the segment that touches
its own fixture; beams follow the user's straight-through rule; concealment, balcony-water-on-floor, network
(2 mm), hanger-rod and bend straight-length (geometric floor) checks are all included. Issues on pipes that came
with the case (existing drainage) are kept in the counts and also listed under `input_conflicts`, never hidden.
"""
from __future__ import annotations

import csv
import io
import math
from collections import defaultdict
from typing import Any

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, unary_union

import numpy as np

from home_rules import room_kind

from .resolve import _seg_dist_3d, pipe_segments, seg_matrix
from .topology import MepTopology

SYSTEM_LABELS = {
    'cold': ('冷水', '#38bdf8'),
    'hot': ('热水', '#fb7185'),
    'drain': ('生活排水', '#34d399'),
    'power': ('强电线管', '#ffad4d'),
    'data': ('弱电线管', '#b78bfa'),
    'lighting': ('照明线管', '#fde047'),
}
DEFAULT_RULES = {'beam': 'straight_through', 'concealed': True, 'balcony_water': 'floor', 'columns': 'forbid'}
CLEARANCE = 0.010
WALL_BAND = 0.08
HEADER_FLOOR = 1.8
WALL_ZONE = 0.13
CEILING_BOARD = 0.02
ROD_RADIUS = 0.004
ELECTRIC = ('power', 'data', 'lighting')
CROSSOVER_OD = 16          # only two Φ16 conduits may cross over each other in the floor screed
CROSSOVER_R = 0.12         # plan radius around a declared node in which the crossover contact is judged
CROSSOVER_Z = 0.0          # ... and only below the finished floor (the node's own build-up, never a riser above it)
FLOOR_COVER = 0.015        # GB 50303: concealed conduit >= 15 mm below the finished surface


def radius(p: dict[str, Any]) -> float | None:
    if p.get('outer_mm') is None or p.get('insulation_mm') is None:
        return None
    return (p['outer_mm'] / 2 + p['insulation_mm']) / 1000


def _pt_seg(e: list[float], a: list[float], b: list[float]) -> float:
    return _seg_dist_3d(e, e, a, b)[0]


def _floor_under(floors: list[dict[str, Any]], xy) -> dict[str, Any] | None:
    """Floor build-up under a plan point; in a door opening (no floor record) the less favourable of the floors
    within 0.35 m: highest structure top, lowest finish."""
    pt = Point(xy[0], xy[1])
    near = []
    for f in floors or []:
        if f.get('structure_top') is None or f.get('finish') is None or not f.get('poly'):
            continue
        d = Polygon(f['poly']).distance(pt)
        if d <= 0.03:
            return f
        if d <= 0.35:
            near.append(f)
    if not near:
        return None
    return {'structure_top': max(float(f['structure_top']) for f in near), 'finish': min(float(f['finish']) for f in near)}


def _z_at(p: dict[str, Any], xy) -> tuple[float, tuple[float, float]] | None:
    """Centre height and plan direction of the horizontal piece of pipe p passing over plan point xy (1 mm)."""
    best = None
    for a, b in zip(p['points'], p['points'][1:]):
        if abs(a[2] - b[2]) > 1e-6:
            continue
        seg = LineString([a[:2], b[:2]])
        if seg.length < 1e-9:
            continue
        d = seg.distance(Point(xy))
        if d <= 1e-3 and (best is None or d < best[0]):
            best = (d, a[2], ((b[0] - a[0]) / seg.length, (b[1] - a[1]) / seg.length))
    return None if best is None else (best[1], best[2])


def crossover_nodes(pipes: list[dict[str, Any]], floors: list[dict[str, Any]]) -> tuple[dict[frozenset, list[tuple[float, float]]], dict[str, list[tuple[float, float]]], list[dict[str, Any]]]:
    """Declared floor crossovers (`crossovers` on both pipes), each checked on its own: two electrical Φ16 conduits,
    orthogonal in plan, the lower one resting on (not in) the structural slab, the upper one >= 15 mm below the
    finished floor, skins touching at most (never overlapping). Returns (valid nodes per pipe pair, valid nodes per
    lower pipe, issues for declared nodes that fail)."""
    by_id = {p['id']: p for p in pipes}
    pair_nodes: dict[frozenset, list[tuple[float, float]]] = {}
    lower_nodes: dict[str, list[tuple[float, float]]] = {}
    issues: list[dict[str, Any]] = []
    for p in pipes:
        for c in p.get('crossovers') or []:
            if c.get('role') != 'lower':
                continue
            q = by_id.get(c.get('with'))
            xy = (float(c['node'][0]), float(c['node'][1]))
            why = None
            mate = q and next((m for m in q.get('crossovers') or [] if m.get('with') == p['id'] and m.get('role') == 'upper'
                               and math.dist(m['node'], xy) < 1e-3), None)
            fl = _floor_under(floors, xy)
            zl, zu = _z_at(p, xy), q and _z_at(q, xy)
            rl, ru = radius(p), q and radius(q)
            if not mate:
                why = '两管未相互登记同一过桥节点'
            elif p.get('system') not in ELECTRIC or q.get('system') not in ELECTRIC:
                why = '只允许电线管过桥'
            elif (p.get('outer_mm') or 99) > CROSSOVER_OD or (q.get('outer_mm') or 99) > CROSSOVER_OD or p.get('insulation_mm') or q.get('insulation_mm'):
                why = '只允许 Φ16 与 Φ16 过桥'
            elif fl is None or fl.get('finish') is None:
                why = '节点不在有结构面标高的楼地面上'
            elif zl is None or zu is None:
                why = '节点处不是两段水平管'
            elif abs(zl[1][0] * zu[1][0] + zl[1][1] * zu[1][1]) > 0.05:
                why = '非正交交叉'
            elif zl[0] - rl < float(fl['structure_top']) - 1e-6:
                why = '下层管嵌入结构面'
            elif zu[0] + ru > float(fl['finish']) - FLOOR_COVER + 1e-6:
                why = f"上层管保护层 {round((float(fl['finish']) - zu[0] - ru) * 1000, 1)} mm < 15 mm"
            else:
                A0, A1 = pipe_segments(p)
                B0, B1 = pipe_segments(q)
                dm, sm, tm = seg_matrix(A0, A1, B0, B1)
                X = A0[:, None, :] + sm[..., None] * (A1 - A0)[:, None, :]
                Y = B0[None, :, :] + tm[..., None] * (B1 - B0)[None, :, :]
                fin = float(fl['finish'])
                near = ((np.hypot(X[..., 0] - xy[0], X[..., 1] - xy[1]) <= CROSSOVER_R) & (np.hypot(Y[..., 0] - xy[0], Y[..., 1] - xy[1]) <= CROSSOVER_R)
                        & (X[..., 2] <= fin) & (Y[..., 2] <= fin))
                if near.any() and float(dm[near].min()) < rl + ru - 1e-6:
                    why = '过桥处两管实体重叠'
            if why:
                issues.append(dict(kind='过桥节点不合格', pipe=p['id'], element=c.get('with'), system=p.get('system'), reason=why,
                                   clearance_mm=None, p=[xy[0], xy[1], zl[0] if zl else 0.0]))
                continue
            pair_nodes.setdefault(frozenset((p['id'], q['id'])), []).append(xy)
            lower_nodes.setdefault(p['id'], []).append(xy)
    return pair_nodes, lower_nodes, issues


def clashes(pipes: list[dict[str, Any]], clearance: float = CLEARANCE, crossovers: dict[frozenset, list[tuple[float, float]]] | None = None) -> list[dict[str, Any]]:
    """Same result as the pairwise scalar version: per pipe i one batched distance matrix against all pipes j < i.
    `crossovers` (from crossover_nodes): within CROSSOVER_R of a valid node the two conduits of that node may touch
    (distance >= r1 + r2, no overlap); everywhere else the normal r1 + r2 + clearance applies."""
    out = []
    segs = [pipe_segments(p) for p in pipes]
    rads = [radius(p) for p in pipes]
    owner, C, D = [], [], []
    for j, (S0, S1) in enumerate(segs):
        if len(S0):
            owner.append(np.full(len(S0), j))
            C.append(S0)
            D.append(S1)
    if not owner:
        return out
    owner = np.concatenate(owner)
    C = np.concatenate(C)
    D = np.concatenate(D)
    lo, hi = np.minimum(C, D), np.maximum(C, D)
    # Vectorize the broad phase once. A segment outside the expanded pipe bounds
    # cannot violate clearance. The exact distance and crossover tests below stay unchanged.
    valid = np.asarray([r is not None for r in rads])[owner]
    radii = np.asarray([r or 0.0 for r in rads])[owner]
    assets = np.asarray([p.get('asset') for p in pipes], dtype=object)[owner]
    expanded_lo = (lo - radii[:, None]).T.copy()
    expanded_hi = (hi + radii[:, None]).T.copy()
    for i, p in enumerate(pipes):
        rp = rads[i]
        A0, A1 = segs[i]
        if rp is None or not len(A0):
            continue
        margin = rp + clearance + 1e-8
        alo = np.minimum(A0, A1).min(0) - margin
        ahi = np.maximum(A0, A1).max(0) + margin
        mask = (owner < i) & valid
        if p.get('asset'):
            mask &= assets != p['asset']
        for k in range(3):
            mask &= (expanded_lo[k] <= ahi[k]) & (expanded_hi[k] >= alo[k])
        if not mask.any():
            continue
        C_near, D_near = C[mask], D[mask]
        dm, sm, tm = seg_matrix(A0, A1, C_near, D_near)
        own = owner[mask]
        for j in sorted(set(own.tolist())):
            q = pipes[j]
            rq = rads[j]
            cols = np.nonzero(own == j)[0]
            sub = dm[:, cols]
            nodes = crossovers.get(frozenset((p['id'], q['id']))) if crossovers else None
            if nodes:
                Cj, Dj = C_near[cols], D_near[cols]
                X = A0[:, None, :] + sm[:, cols][..., None] * (A1 - A0)[:, None, :]
                Y = Cj[None, :, :] + tm[:, cols][..., None] * (Dj - Cj)[None, :, :]
                near = np.zeros(sub.shape, dtype=bool)
                low = (X[..., 2] <= CROSSOVER_Z) & (Y[..., 2] <= CROSSOVER_Z)          # in the floor build-up only
                for nx, ny in nodes:
                    near |= low & (np.hypot(X[..., 0] - nx, X[..., 1] - ny) <= CROSSOVER_R) & (np.hypot(Y[..., 0] - nx, Y[..., 1] - ny) <= CROSSOVER_R)
                sub = np.where(near & (sub >= rp + rq - 1e-6), np.inf, sub)
                if not np.isfinite(sub).any():
                    continue
            k = int(np.argmin(sub))
            ii, jj = divmod(k, sub.shape[1])
            best = float(sub[ii, jj])
            thr = rp + rq + clearance
            if best < thr - 1e-8:
                cj = cols[jj]
                x = A0[ii] + sm[ii, cj] * (A1[ii] - A0[ii])
                y = C_near[cj] + tm[ii, cj] * (D_near[cj] - C_near[cj])
                out.append(dict(id='', pipes=[q['id'], p['id']], systems=[q['system'], p['system']],
                                clearance_mm=round((best - rp - rq) * 1000, 2), required_mm=clearance * 1000,
                                p=[float((x[m] + y[m]) / 2) for m in range(3)], kind='實體重疊' if best < rp + rq else '研究淨距不足'))
    for n, c in enumerate(out, start=1):
        c['id'] = f'C{n:02}'
    return out


def _prism_gap(a, b, r, poly, z0, z1, margin):
    lo, hi = 0.0, 1.0
    if abs(b[2] - a[2]) < 1e-12:
        if not z0 - margin <= a[2] <= z1 + margin:
            return None
    else:
        t0, t1 = (z0 - margin - a[2]) / (b[2] - a[2]), (z1 + margin - a[2]) / (b[2] - a[2])
        lo, hi = max(0, min(t0, t1)), min(1, max(t0, t1))
        if lo > hi:
            return None
    pa = [a[k] + (b[k] - a[k]) * lo for k in range(3)]
    pb = [a[k] + (b[k] - a[k]) * hi for k in range(3)]
    plan = Point(pa[:2]) if math.dist(pa[:2], pb[:2]) < 1e-9 else LineString([pa[:2], pb[:2]])
    near = nearest_points(plan, poly)[0]
    t = 0 if plan.geom_type == 'Point' else plan.project(near, normalized=True)
    at = [pa[k] + (pb[k] - pa[k]) * t for k in range(3)]
    dz = max(0, z0 - max(pa[2], pb[2]), min(pa[2], pb[2]) - z1)
    return max(plan.distance(poly), dz) - r, at


def _elements(scene):
    out = []
    for b in scene.get('beams', []):
        if b.get('bottom') is not None and b.get('top') is not None:
            out.append(('梁', b['id'], Polygon(b['poly']), b['bottom'], b['top']))
    for c in scene.get('columns', []):
        out.append(('承重柱', c['id'], Polygon(c['poly']), -math.inf, math.inf))
    roof = scene.get('roof') or {}
    for h in roof.get('headers', []):
        if h.get('bottom') is None and h.get('top_bound') is not None:
            out.append(('門頭梁', h['id'], Polygon(h['poly']), HEADER_FLOOR, h['top_bound']))
        elif h.get('bottom') is not None and h.get('top') is not None:
            out.append(('門頭梁', h['id'], Polygon(h['poly']), h['bottom'], h['top']))
    for s in roof.get('slabs', []):
        if s.get('slab') is not None:
            out.append(('頂板', s['name'], Polygon(s['poly']), s['slab'], s['slab'] + 1))
    for f in scene.get('furniture', []):
        if f.get('check', True) and f.get('height') is not None:
            out.append(('家具', f['id'], Polygon(f['poly']), 0, f['height']))
    for e in scene.get('equipment', []):
        (x, y, z), (w, d, h) = e['p'], e['size']
        out.append(('設備', e['id'], Polygon([[x - w / 2, y - d / 2], [x + w / 2, y - d / 2], [x + w / 2, y + d / 2], [x - w / 2, y + d / 2]]), z - h / 2, z + h / 2))
    for f in scene.get('floors', []):
        top = f.get('structure_top')
        if top is not None:
            out.append(('樓板', f['name'], Polygon(f['poly']), top - 1, top))
    band = unary_union([LineString([w[:2], w[2:]]).buffer(WALL_BAND) for w in scene.get('walls', [])]) if scene.get('walls') else None
    for c in scene.get('ceilings', []):
        if not c.get('level') or c.get('kind') in ('open', 'unknown'):
            continue
        poly = Polygon(c['poly'], [h for h in c.get('holes', []) if len(h) > 2])
        if band is not None:
            poly = poly.difference(band)
        if not poly.is_empty:
            out.append(('吊頂', c['name'], poly, c['level'] - CEILING_BOARD, c['level']))
    return out


def _beam_axis(poly):
    pts = list(Polygon(poly).minimum_rotated_rectangle.exterior.coords)
    a, b = max([(pts[i], pts[i + 1]) for i in range(2)], key=lambda e: math.dist(*e))
    L = math.dist(a, b)
    return ((b[0] - a[0]) / L, (b[1] - a[1]) / L)


def _straight_through(a, b, r, beam, clr):
    if beam.get('bottom') is None or beam.get('top') is None or abs(a[2] - b[2]) > 1e-9:
        return False
    if not beam['bottom'] + r + clr - 1e-9 <= a[2] <= beam['top'] - r - clr + 1e-9:
        return False
    L = math.dist(a[:2], b[:2])
    if L < 1e-9:
        return False
    u = _beam_axis(beam['poly'])
    d = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
    poly = Polygon(beam['poly'])
    return (abs(d[0] * u[0] + d[1] * u[1]) < .035 and LineString([a[:2], b[:2]]).crosses(poly)
            and min(poly.distance(Point(a[:2])), poly.distance(Point(b[:2]))) >= r + clr - 1e-9)


def _concealment(scene, start, rules, min_z=1.2, slot_max=0.8):
    walls = [LineString([w[:2], w[2:]]).buffer(WALL_ZONE) for w in scene.get('walls', [])]
    walls += [LineString([o['a'], o['b']]).buffer(WALL_ZONE) for o in scene.get('openings', [])]
    zone = unary_union(walls) if walls else Polygon()
    ceilings = [(c['level'], Polygon(c['poly'], [h for h in c.get('holes', []) if len(h) > 2])) for c in scene.get('ceilings', [])
                if c.get('level') and c.get('kind') not in ('open', 'unknown')]
    coverage: dict[tuple, tuple] = {}
    out = []
    import shapely
    shapely.prepare(zone)
    for p in scene['pipes']:
        r = radius(p)
        if r is None or p.get('scope') == 'existing':
            continue
        for a, b in zip(p['points'], p['points'][1:]):
            if abs(a[2] - b[2]) > .5 * math.dist(a, b) or min(a[2], b[2]) < min_z or math.dist(a[:2], b[:2]) < 1e-6:
                continue
            seg = LineString([a[:2], b[:2]])
            z = min(a[2], b[2]) - r
            active = tuple(i for i, (level, _) in enumerate(ceilings) if level < z)
            if active not in coverage:
                covered = unary_union([ceilings[i][1] for i in active])
                allowed_ = covered.union(zone) if not covered.is_empty else zone
                shapely.prepare(covered)
                shapely.prepare(allowed_)
                coverage[active] = (covered, allowed_)
            covered, allowed = coverage[active]
            # fully under a ceiling: nothing bare and nothing counted as in-wall (same result, no overlay needed)
            if not covered.is_empty and covered.covers(seg):
                continue
            bare = seg.difference(allowed)
            inwall = seg.intersection(zone).difference(covered) if not covered.is_empty else seg.intersection(zone)
            for kind, part, limit in (('露明', bare, 1e-3), ('牆內橫走', inwall, slot_max)):
                for g in getattr(part, 'geoms', [part]):
                    if g.is_empty or g.length <= limit:
                        continue
                    m = g.interpolate(.5, normalized=True)
                    t = seg.project(m, normalized=True)
                    out.append(dict(id=f'K{start + len(out) + 1:02}', kind=kind, pipe=p['id'], element='吊頂／牆身', system=p['system'],
                                    clearance_mm=None, length_mm=round(g.length * 1000, 1), limit_mm=0 if kind == '露明' else slot_max * 1000,
                                    p=[m.x, m.y, a[2] + (b[2] - a[2]) * t]))
    return out


class ConcealmentChecker:
    """Same coverage rule as `_concealment` for one horizontal segment (used to accept / reject local edits):
    returns (bare length, in-wall length not under a ceiling)."""

    def __init__(self, scene):
        walls = [LineString([w[:2], w[2:]]).buffer(WALL_ZONE) for w in scene.get('walls', [])]
        walls += [LineString([o['a'], o['b']]).buffer(WALL_ZONE) for o in scene.get('openings', []) if o.get('a') and o.get('b')]
        self.zone = unary_union(walls) if walls else Polygon()
        self.ceilings = [(c['level'], Polygon(c['poly'], [h for h in c.get('holes', []) if len(h) > 2])) for c in scene.get('ceilings', [])
                         if c.get('level') and c.get('kind') not in ('open', 'unknown')]
        self.cache: dict[tuple, tuple] = {}
        import shapely
        if not self.zone.is_empty:
            shapely.prepare(self.zone)

    def pieces(self, a, b, r):
        if abs(a[2] - b[2]) > .5 * math.dist(a, b) or min(a[2], b[2]) < 1.2 or math.dist(a[:2], b[:2]) < 1e-6:
            return 0.0, 0.0
        import shapely
        z = min(a[2], b[2]) - r
        active = tuple(i for i, (level, _) in enumerate(self.ceilings) if level < z)
        key = (round(a[0], 4), round(a[1], 4), round(b[0], 4), round(b[1], 4), active)
        memo = self.cache.setdefault('memo', {})
        if key in memo:
            return memo[key]
        memo[key] = self._pieces(a, b, active)
        return memo[key]

    def _pieces(self, a, b, active):
        import shapely
        seg = LineString([a[:2], b[:2]])
        if active not in self.cache:
            covered = unary_union([self.ceilings[i][1] for i in active])
            allowed = covered.union(self.zone) if not covered.is_empty else self.zone
            shapely.prepare(covered)
            shapely.prepare(allowed)
            self.cache[active] = (covered, allowed)
        covered, allowed = self.cache[active]
        if not covered.is_empty and covered.covers(seg):
            return 0.0, 0.0
        bare = seg.difference(allowed)
        inwall = seg.intersection(self.zone).difference(covered) if not covered.is_empty else seg.intersection(self.zone)
        return max((g.length for g in getattr(bare, 'geoms', [bare]) if not g.is_empty), default=0.0), \
            max((g.length for g in getattr(inwall, 'geoms', [inwall]) if not g.is_empty), default=0.0)


def _balcony_floor(scene, start):
    balconies = [(r['name'], Polygon(r['poly']).buffer(WALL_ZONE)) for r in scene.get('rooms', []) if room_kind(r['name']) == 'balcony']
    out = []
    for p in scene['pipes']:
        r = radius(p)
        if p['system'] not in ('cold', 'hot') or r is None or p.get('scope') == 'existing':
            continue
        for a, b in zip(p['points'], p['points'][1:]):
            if max(a[2], b[2]) + r <= 1e-9 or math.dist(a[:2], b[:2]) < 1e-6:
                continue
            seg = LineString([a[:2], b[:2]])
            above = seg
            if min(a[2], b[2]) + r < 0:
                t = (-r - a[2]) / (b[2] - a[2])
                cross = seg.interpolate(t, normalized=True)
                above = LineString([a[:2], cross]) if a[2] > b[2] else LineString([cross, b[:2]])
            for name, poly in balconies:
                hit = above.intersection(poly)
                if hit.length <= 1e-3:
                    continue
                at = hit.interpolate(.5, normalized=True)
                z = a[2] + (b[2] - a[2]) * seg.project(at, normalized=True)
                out.append(dict(id=f'K{start + len(out) + 1:02}', kind='陽台給水未走地', pipe=p['id'], element=name, system=p['system'], clearance_mm=None, p=[at.x, at.y, z]))
    return out


def _floor_cover(scene, start):
    """Electrical conduits in a floor build-up: the pipe top stays >= 15 mm under the finished floor."""
    floors = [(Polygon(f['poly']), float(f['finish']), f['name']) for f in scene.get('floors', [])
              if f.get('poly') and f.get('finish') is not None and f.get('structure_top') is not None]
    out = []
    for p in scene['pipes']:
        r = radius(p)
        if r is None or p.get('scope') == 'existing' or p.get('system') not in ELECTRIC:
            continue
        worst = None
        for a, b in zip(p['points'], p['points'][1:]):
            if abs(a[2] - b[2]) > 1e-6 or a[2] > 0.3 or math.dist(a[:2], b[:2]) < 1e-9:
                continue
            mid = Point((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            for poly, finish, name in floors:
                if poly.covers(mid):
                    if a[2] - r >= finish:
                        break                     # above the finished floor: an in-wall piece, not in the build-up
                    gap = finish - (a[2] + r)
                    if gap < FLOOR_COVER - 1e-9 and (worst is None or gap < worst[0]):
                        worst = (gap, name, [mid.x, mid.y, a[2]])
                    break
        if worst:
            out.append(dict(id=f'K{start + len(out) + 1:02}', kind='地面保护层不足', pipe=p['id'], element=worst[1], system=p['system'],
                            clearance_mm=round(worst[0] * 1000, 1), required_mm=FLOOR_COVER * 1000, p=worst[2]))
    return out


def space_issues(scene, clearance=CLEARANCE, lower_nodes=None):
    """`lower_nodes` (from crossover_nodes): the lower conduit of a valid floor crossover may rest on the structural
    slab within one dip of its node (contact, never below the slab top)."""
    rules = scene.get('rules') or {}
    issues, unknown = [], []
    elements = _elements(scene)
    beams = {b['id']: b for b in scene.get('beams', [])}
    straight = rules.get('beam') == 'straight_through'
    bound: dict[str, list] = {}
    for t in scene.get('terminals', []):
        if t.get('fixture'):
            bound.setdefault(t['asset'], []).append(t)
    ebox = [poly.bounds for _, _, poly, _, _ in elements]
    for p in scene['pipes']:
        r = radius(p)
        if r is None or p.get('scope') == 'existing':
            continue
        xs = [q[0] for q in p['points']]
        ys = [q[1] for q in p['points']]
        zs = [q[2] for q in p['points']]
        pad = r + clearance + 0.01
        px0, py0, px1, py1, pz0, pz1 = min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad, min(zs) - pad, max(zs) + pad
        for (kind, eid, poly, z0, z1), (ex0, ey0, ex1, ey1) in zip(elements, ebox):
            if ex1 < px0 or ex0 > px1 or ey1 < py0 or ey0 > py1 or z1 < pz0 or z0 > pz1:
                continue
            best = None
            for a, b in zip(p['points'], p['points'][1:]):
                if any(t['fixture'] == eid and min(math.dist(t['p'], a), math.dist(t['p'], b)) < 1e-6 for t in bound.get(p.get('asset'), [])):
                    continue
                if straight and kind == '梁' and _straight_through(a, b, r, beams[eid], clearance):
                    continue
                hit = _prism_gap(a, b, r, poly, z0, z1, r + clearance)
                if hit and kind == '樓板' and hit[0] >= -1e-9 and lower_nodes and min(a[2], b[2]) <= CROSSOVER_Z and all(
                        any(math.dist(e[:2], n) <= CROSSOVER_R for n in lower_nodes.get(p['id'], ())) for e in (a, b)):
                    continue                      # one dip (possibly shared by close nodes) resting on the slab
                if hit and hit[0] < clearance - 1e-9 and (best is None or hit[0] < best[0]):
                    best = hit
            if best:
                issues.append(dict(id=f'K{len(issues) + 1:02}', kind=kind, pipe=p['id'], element=eid, system=p['system'],
                                   clearance_mm=round(best[0] * 1000, 1), required_mm=clearance * 1000, p=best[1]))
    if rules.get('concealed'):
        by_id = {p['id']: p for p in scene['pipes']}
        pending = set()
        for issue in _concealment(scene, len(issues), rules):
            p = by_id[issue['pipe']]
            if issue['kind'] == '露明' and p.get('system') == 'lighting' and p.get('route_uncertain') and p.get('uncertainty_basis'):
                if p['id'] not in pending:
                    unknown.append(dict(kind='照明路徑', element=p['id'], reason=p['uncertainty_basis'], p=issue['p']))
                    pending.add(p['id'])
            else:
                issues.append(issue)
    if rules.get('balcony_water') == 'floor':
        issues += _balcony_floor(scene, len(issues))
    issues += _floor_cover(scene, len(issues))
    return issues, unknown


def network_issues(scene, tol=0.002):
    terminals = scene.get('terminals', [])
    issues = []

    def add(kind, asset, p, **kw):
        issues.append(dict(id=f'N{len(issues) + 1:02}', kind=kind, asset=asset, p=p, **kw))

    by_asset = defaultdict(list)
    for p in scene['pipes']:
        by_asset[p.get('asset') or p['id']].append(p)
    for t in terminals:
        by_asset.setdefault(t['asset'], [])

    def on(e, q):
        return any(_pt_seg(e, a, b) <= tol for a, b in zip(q['points'], q['points'][1:]))

    for asset, pipes in by_asset.items():
        ts = [t for t in terminals if t['asset'] == asset]
        adj = {p['id']: set() for p in pipes}
        attach: dict[str, set] = {}
        # batched point-to-segment distances (same maths as `_pt_seg`) for every pipe end against this asset
        segs = [pipe_segments(q) for q in pipes]
        non_empty = [(k, c, d) for k, (c, d) in enumerate(segs) if len(c)]
        owner = np.concatenate([np.full(len(c), k) for k, c, _ in non_empty]) if non_empty else np.zeros(0, int)
        SC = np.concatenate([c for _, c, _ in non_empty]) if non_empty else np.zeros((0, 3))
        SD = np.concatenate([d for _, _, d in non_empty]) if non_empty else np.zeros((0, 3))
        for k, p in enumerate(pipes):
            ends = [p['points'][0], p['points'][-1]]
            on_rows = np.zeros((2, len(pipes)), dtype=bool)
            if len(SC):
                dm = seg_matrix(ends, ends, SC, SD)[0] <= tol
                for row in range(2):
                    on_rows[row, np.unique(owner[dm[row]])] = True
            for row, end in enumerate(ends):
                hit = [t for t in ts if math.dist(t['p'], end) <= tol]
                for t in hit:
                    attach.setdefault(t['id'], set()).add(p['id'])
                others = [q for j, q in enumerate(pipes) if q is not p and on_rows[row, j]]
                for q in others:
                    adj[p['id']].add(q['id'])
                    adj[q['id']].add(p['id'])
                if not hit and not others:
                    add('未接端點', asset, list(end), pipe=p['id'])
        for t in ts:
            if t['id'] not in attach:
                add('終端未接', asset, t['p'], terminal=t['id'])
        roots = [t for t in ts if t['role'] in ('source', 'sink')]
        if pipes and not roots:
            add('缺少起點', asset, pipes[0]['points'][0], pipe=pipes[0]['id'])
            continue
        seen = set(x for t in roots for x in attach.get(t['id'], ()))
        todo = list(seen)
        while todo:
            for q in adj[todo.pop()] - seen:
                seen.add(q)
                todo.append(q)
        for p in pipes:
            if p['id'] not in seen:
                add('未連到起點', asset, p['points'][0], pipe=p['id'])
        for p in pipes:
            if not p.get('flow'):
                continue
            end = p['points'][-1]
            for q in pipes:
                if q is not p and on(end, q) and (q.get('outer_mm') or 0) < (p.get('outer_mm') or 0):
                    add('排水口徑倒縮', asset, list(end), pipe=p['id'], into=q['id'], sizes=[p['outer_mm'], q['outer_mm']])
    return issues


def support_issues(scene, clearance=CLEARANCE):
    pipes = scene['pipes']
    hosts = {p['id']: p for p in pipes}
    parts = [(q, *pipe_segments(q)) for q in pipes if radius(q) is not None]
    parts = [(q, C, D) for q, C, D in parts if len(C)]
    if not parts:
        return []
    C = np.concatenate([c for _, c, _ in parts])
    D = np.concatenate([d for _, _, d in parts])
    R = np.concatenate([np.full(len(c), radius(q)) for q, c, _ in parts])
    own = np.concatenate([np.full(len(c), k) for k, (_, c, _) in enumerate(parts)])
    assets = np.array([str(q.get('asset')) for q, _, _ in parts], dtype=object)
    lo, hi = np.minimum(C, D), np.maximum(C, D)
    out = []
    for c in scene.get('supports', []):
        host = hosts.get(c.get('host') or c.get('pipe'))
        if c.get('anchor_z') is None or host is None:
            continue
        a = [c['p'][0], c['p'][1], c['p'][2] + (radius(host) or 0)]
        b = [c['p'][0], c['p'][1], c['anchor_z']]
        if b[2] <= a[2]:
            continue
        reach = 0.2
        m = (assets[own] != str(host.get('asset'))) & (lo[:, 0] <= a[0] + reach) & (hi[:, 0] >= a[0] - reach) & (lo[:, 1] <= a[1] + reach) & (hi[:, 1] >= a[1] - reach) & (hi[:, 2] >= a[2] - reach)
        if not m.any():
            continue
        d = seg_matrix([a], [b], C[m], D[m])[0][0] - ROD_RADIUS - R[m]
        k = int(np.argmin(d))
        if float(d[k]) < clearance - 1e-9:
            out.append(dict(id=f'R{len(out) + 1:02}', support=c['id'], host=host['id'], pipe=parts[int(own[m][k])][0]['id'], clearance_mm=round(float(d[k]) * 1000, 1), p=list(c['p'])))
    return out


def slope_issues(pipes):
    out = []
    for p in pipes:
        if p.get('scope') == 'existing' or not p.get('flow'):
            continue
        for a, b in zip(p['points'], p['points'][1:]):
            xy = math.hypot(b[0] - a[0], b[1] - a[1])
            drop = a[2] - b[2]
            required = p.get('min_slope', 0)
            info = dict(pipe=p['id'], system=p['system'], p=[(x + y) / 2 for x, y in zip(a, b)])
            if xy <= 1e-8 and drop < -1e-9:
                out.append(dict(**info, kind='重力排水豎段逆流', rise_mm=round(-drop * 1000, 2)))
            elif xy > 1e-8 and drop / xy < required - 1e-9:
                out.append(dict(**info, kind='坡度不足', actual=drop / xy, required=required))
    return out


BEND_ANGLE_EPS = math.radians(.5)
BEND_JOIN_TOL = .002


def _bend_unit(a, b):
    L = math.dist(a, b)
    return tuple((y - x) / L for x, y in zip(a, b))


def _bend_angle(a, b, c):
    u, v = _bend_unit(a, b), _bend_unit(b, c)
    return math.acos(max(-1., min(1., sum(x * y for x, y in zip(u, v)))))


def _bend_stations(points, junctions):
    """Corners, ends and same-asset joints (same maths as the external bend audit's `_stations`; the junction
    search per segment is batched with numpy, every test is the same comparison)."""
    J = np.asarray(junctions, dtype=float).reshape(-1, 3)
    raw = [(points[0], True)]
    for i, (a, b) in enumerate(zip(points, points[1:])):
        splits = []
        if len(J):
            A, B = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
            lo, hi = np.minimum(A, B) - BEND_JOIN_TOL, np.maximum(A, B) + BEND_JOIN_TOL
            box = np.all((J >= lo) & (J <= hi), axis=1)
            for q0 in J[box].tolist():
                ab = [y - x for x, y in zip(a, b)]
                t = sum((x - y) * d for x, y, d in zip(q0, a, ab)) / sum(d * d for d in ab)
                q = [x + t * d for x, d in zip(a, ab)]
                if 1e-6 < t < 1 - 1e-6 and math.dist(q, q0) <= BEND_JOIN_TOL and min(math.dist(q, a), math.dist(q, b)) > 1e-6:
                    splits.append((t, q))
        for _, q in sorted(splits):
            if math.dist(raw[-1][0], q) > 1e-6:
                raw.append((q, True))
        near_b = bool(len(J)) and bool((np.sqrt(((J - np.asarray(b, dtype=float)) ** 2).sum(1)) <= BEND_JOIN_TOL).any())
        raw.append((b, i == len(points) - 2 or near_b))
    return [p for i, (p, keep) in enumerate(raw) if keep or _bend_angle(raw[i - 1][0], p, raw[i + 1][0]) > BEND_ANGLE_EPS]


def bend_issues(scene: dict[str, Any]) -> list[dict[str, Any]]:
    """Geometric straight-length floor between bends, same formula as the external strict audit (`bend_audit`
    status 'geometry'): a straight piece between turns must be longer than OD/2 * sum(tan(turn/2)); a 180° fold
    is always an issue. Same-asset pipe ends and terminals end a straight piece. Product radii are not checked."""
    if scene.get('source_kind') == 'real':
        return []
    pipes = scene.get('pipes') or []
    ends: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p in pipes:
        if p.get('asset'):
            ends[p['asset']].append(p)
    terms: dict[Any, list] = defaultdict(list)
    for t in scene.get('terminals') or []:
        terms[t.get('asset')].append(t['p'])
    out = []
    for p in pipes:
        if p.get('scope') == 'existing' or len(p.get('points') or []) < 2:
            continue
        asset = p.get('asset')
        js = [q for o in ends.get(asset, []) if o is not p for q in (o['points'][0], o['points'][-1])]
        if asset:
            js += terms.get(asset, [])
        pts = _bend_stations(p['points'], js)
        angles = [0., *(_bend_angle(a, b, c) for a, b, c in zip(pts, pts[1:], pts[2:])), 0.]
        for i, t in enumerate(angles):
            if t >= math.pi - BEND_ANGLE_EPS:
                out.append(dict(pipe=p['id'], system=p['system'], p=list(pts[i]), kind='180° 回折', status='geometry'))
        od = p.get('outer_mm')
        if od is None:
            continue
        for i, (a, b) in enumerate(zip(pts, pts[1:])):
            pair = [t for t in angles[i:i + 2] if BEND_ANGLE_EPS < t < math.pi - BEND_ANGLE_EPS]
            if not pair or any(t >= math.pi - BEND_ANGLE_EPS for t in angles[i:i + 2]):
                continue
            length = math.dist(a, b) * 1000
            floor = od / 2 * sum(math.tan(t / 2) for t in pair)
            if length <= floor + 1e-6:
                out.append(dict(pipe=p['id'], system=p['system'], p=[(x + y) / 2 for x, y in zip(a, b)], kind='彎折直段不足',
                                status='geometry', available_mm=round(length, 3), required_mm=round(floor, 3)))
    for n, b in enumerate(out, start=1):
        b['id'] = f'B{n:03}'
    return out


def _pipe_length(pts: list[list[float]]) -> float:
    return sum(math.dist(a, b) for a, b in zip(pts, pts[1:]))


def audit_and_quantify(scene: dict[str, Any], topo: MepTopology, unrouted: list[str], engine: str) -> tuple[dict[str, Any], str]:
    """Strict audit + same-source quantities and CSV."""
    pipes = scene['pipes']
    xo_pairs, xo_lower, xo_bad = crossover_nodes(pipes, scene.get('floors') or [])
    cl = clashes(pipes, crossovers=xo_pairs)
    space, space_unknown = space_issues(scene, lower_nodes=xo_lower)
    for n, it in enumerate(xo_bad, start=len(space) + 1):
        space.append(dict(it, id=f'K{n:02}'))
    net = network_issues(scene) if scene.get('terminals') else []
    sup = support_issues(scene)
    slope = slope_issues(pipes)
    bends = bend_issues(scene)

    case_ids = {p['id'] for p in pipes if p.get('status') != 'chinotto'}
    input_conflicts = [dict(i, source='既有排水穿板（输入条件冲突，按异层排水如实列出）') for i in space if i.get('pipe') in case_ids]
    input_conflicts += [dict(c, source='既有管线（输入条件冲突）') for c in cl if all(pid in case_ids for pid in c['pipes'])]

    by_id = {p['id']: p for p in pipes}
    sys_pipes: dict[str, list[dict[str, Any]]] = {}
    for p in pipes:
        if p.get('scope') == 'existing':
            continue
        sys_pipes.setdefault(p.get('system') or 'other', []).append(p)
    sup_count: dict[str, int] = {}
    for s in scene.get('supports') or []:
        sup_count[s.get('system') or 'other'] = sup_count.get(s.get('system') or 'other', 0) + 1
    quantities = []
    for sys_key in ('cold', 'hot', 'drain', 'power', 'data', 'lighting'):
        plist = sys_pipes.get(sys_key) or []
        if plist:
            quantities.append({'system': sys_key, 'name': SYSTEM_LABELS[sys_key][0], 'pipe_count': len(plist),
                               'support_count': sup_count.get(sys_key, 0), 'centerline_m': round(sum(_pipe_length(p['points']) for p in plist), 3)})
    wire_by_asset: dict[str, float] = {}
    for p in pipes:
        if p.get('system') in ('power', 'data', 'lighting') and p.get('scope') != 'existing':
            k = str(p.get('asset') or p.get('system'))
            wire_by_asset[k] = wire_by_asset.get(k, 0.0) + _pipe_length(p['points'])
    wire_quantities = []
    for asset, cond_m in sorted(wire_by_asset.items()):
        meta = topo.circuit_meta.get(asset) or {}
        n = int(meta.get('conductors') or (1 if asset.startswith('DT') else 2 if asset.startswith('LT') else 3))
        wire_quantities.append({'asset': asset, 'label': meta.get('label') or asset, 'wire_spec': meta.get('wire_spec') or '',
                                'conductors': n, 'conduit_m': round(cond_m, 3), 'wire_m': round(cond_m * n, 3)})

    engine_issues = len(cl) + len(space) + len(net) + len(sup) + len(slope) + len(bends) - len(input_conflicts)
    status = 'routed_candidate' if (pipes and engine_issues == 0 and not unrouted) else ('review_required' if pipes else 'needs_input')
    report = {
        'engine': engine,
        'routing_status': status,
        'rules': scene.get('rules') or {},
        'clashes': cl,
        'space_issues': space,
        'space_unknown': space_unknown,
        'support_issues': sup,
        'network_issues': net,
        'slope_issues': slope,
        'bend_issues': bends,
        'input_conflicts': input_conflicts,
        'unrouted': list(unrouted),
        'missing_inputs': [],
        'quantities': quantities,
        'wire_quantities': wire_quantities,
        'floor_crossovers': [
            {'pipes': sorted(k), 'p': [round(x, 4), round(y, 4)],
             'shield': len({'data' if by_id[i].get('system') == 'data' else 'strong' for i in k}) == 2}
            for k, v in xo_pairs.items() for x, y in v
        ],
        'audit_basis': '与智能建造系統 construction.model.evaluate() 同口径（碰撞/空间/网络/吊杆/坡度/弯折直段几何下限）；产品弯曲半径未选型、未核',
    }
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(['系统/回路', '规格说明', '中心线净长 m', '管路组数', '管卡数', '导线根数', '导线长 m', '状态'])
    for q in quantities:
        w.writerow([q['name'], '', round(q['centerline_m'], 2), q['pipe_count'], q['support_count'], '', '', status])
    for wq in wire_quantities:
        w.writerow([f"{wq['asset']} ({wq['label']})", wq['wire_spec'], round(wq['conduit_m'], 2), '', '', wq['conductors'], round(wq['wire_m'], 2), status])
    return report, '﻿' + buf.getvalue()
