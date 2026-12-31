"""Bounded local adjustments for short straights and ceiling drops.

Only automatic interiors move. Endpoints, tees, manual routes and floor bridges stay fixed.
Every proposal must pass the original geometric checks; the final solution is audited again.
"""
from collections import Counter, defaultdict
from shapely.geometry import Point
import math
from .audit import _pt_seg, _bend_angle, _bend_stations, radius, ConcealmentChecker
from .layering import Layering


def _score(points, joints, outer):
    pts = _bend_stations(points, joints)
    angles = [0, *(_bend_angle(a, b, c) for a, b, c in zip(pts, pts[1:], pts[2:])), 0]
    bad = []
    for i, (a, b) in enumerate(zip(pts, pts[1:])):
        turns = angles[i:i+2]
        if max(turns) > math.pi - 0.009 or math.dist(a, b) <= outer/2000 * sum(math.tan(t/2) for t in turns)+1e-6:
            bad.append([(x+y)/2 for x, y in zip(a, b)])
    return bad


def _adjustments(pts, target):
    # A short offset beside a straight section can often be taken out, without moving either connection.
    near = sorted(range(1, len(pts)-1), key=lambda i: math.dist(pts[i], target))
    for i in near[:3]:
        a, b, c = pts[i-1:i+2]
        if min(math.dist(a, b), math.dist(b, c)) < .032 and math.dist(a, c) > .04:
            if abs(a[2]-c[2]) < .001 or math.dist(a[:2], c[:2]) < .003:
                yield pts[:i]+pts[i+1:], [a, c]
    # Translate an interior segment parallel to itself while preserving the two adjoining directions.
    for i in sorted(range(1, len(pts)-2), key=lambda j: _pt_seg(target, pts[j], pts[j+1]))[:3]:
        a, b, c, d = pts[i-1:i+3]
        for k in range(3):
            if abs(b[k]-c[k]) > .001 or abs(a[k]-b[k]) < .0001 or abs(c[k]-d[k]) < .0001:
                continue
            if k == 2 and min(b[k], c[k]) < 1.8:
                continue
            if any(abs(a[j]-b[j]) > .001 or abs(c[j]-d[j]) > .001 for j in range(3) if j != k):
                continue
            for off in (.012, -.012, .025, -.025, .04, -.04, .065, -.065, .10, -.10, .16, -.16):
                u, v = b.copy(), c.copy()
                u[k] = round(b[k]+off, 4)
                v[k] = round(c[k]+off, 4)
                if (u[k]-a[k])*(b[k]-a[k]) <= 0 or (v[k]-d[k])*(c[k]-d[k]) <= 0:
                    continue
                yield pts[:i]+[u, v]+pts[i+2:], [a, u, v, d]


def _riser_moves(pts, target, zone):
    """Move a wall drop and its elbows as one unit. Keep the run orthogonal up to both fixed ends."""
    for i in range(1, len(pts) - 2):
        b, c = pts[i:i + 2]
        if abs(b[2] - c[2]) < .35 or min(b[2], c[2]) < .2 or math.dist(b[:2], c[:2]) > .001:
            continue
        if _pt_seg(target, b, c) > 1.0 or not zone.covers(Point(b[:2])):
            continue
        for k in range(2):
            lo, hi = i, i + 1
            while lo > 0 and abs(pts[lo - 1][k] - b[k]) < .0001:
                lo -= 1
            while hi + 1 < len(pts) and abs(pts[hi + 1][k] - b[k]) < .0001:
                hi += 1
            if lo == 0 or hi + 1 == len(pts) or hi - lo > 3:
                continue
            a, d = pts[lo - 1], pts[hi + 1]
            if any(abs(a[j] - pts[lo][j]) > .001 or abs(d[j] - pts[hi][j]) > .001 for j in range(3) if j != k):
                continue
            # Only shorten long wall runs. For a board conflict try recessing a switch riser further into the wall.
            bottom = a if b[2] < c[2] else d
            old = abs(bottom[k] - b[k])
            if old > .8:
                offsets = [math.copysign(old - length, bottom[k] - b[k]) for length in (.68, .48, .28, .12)]
            else:
                offsets = [.035, -.035, .065, -.065, .105, -.105, .14, -.14]
            for off in offsets:
                moved = [q.copy() for q in pts[lo:hi + 1]]
                for q in moved:
                    q[k] = round(q[k] + off, 4)
                if not zone.covers(Point(moved[i - lo][:2])):
                    continue
                if min(abs(moved[0][k] - a[k]), abs(moved[-1][k] - d[k])) < .025:
                    continue
                if abs(bottom[k] - moved[0][k]) > .8:
                    continue
                yield pts[:lo] + moved + pts[hi + 1:], [a, *moved, d]


def _keeps(points, fixed):
    return all(any(_pt_seg(j, a, b) <= .0002 for a, b in zip(points, points[1:])) for j in fixed)


def improve(original, info, scene, report):
    targets = defaultdict(list)
    for issue in report['bend_issues']:
        targets[issue['pipe']].append(('bend', issue['p']))
    for issue in report['space_issues']:
        if issue['kind'] in ('吊頂', '露明', '牆內橫走') and (issue.get('length_mm') or 100) > 8:
            targets[issue['pipe']].append((issue['kind'], issue['p']))
    if not targets:
        return False
    lay = Layering(original, info['elements'], info['taps'], conceal=ConcealmentChecker(scene))
    joints = defaultdict(list)
    for p in original:
        joints[p.get('asset')].extend([p['points'][0], p['points'][-1]])
    for t in scene['terminals']+info['taps']:
        joints[t.get('asset')].append(t['p'])
    changed = False
    for p in original:
        issues = targets.get(p['id'])
        if not issues or p.get('status') != 'chinotto' or p.get('target_terminal') in info['user_routes']:
            continue
        if p.get('crossovers') or p.get('floor_crossovers') or len(p['points']) < 3:
            continue
        if adjust(p, issues, lay, joints[p.get('asset')]):
            lay.rebuild()
            changed = True
    return changed


def adjust(p, issues, lay, joints):
    pts = p['points']
    r = radius(p)
    if r is None or any(math.dist(a, b) < 1e-6 for a, b in zip(pts, pts[1:])):
        return False
    js = [j for j in joints if j != pts[0] and j != pts[-1]]
    fixed = [j for j in js if _keeps(pts, [j])]
    scores = _score(pts, js, p['outer_mm'])
    for kind, target in issues[:2]:
        bend = kind == 'bend'
        if bend and not scores:
            continue
        candidates = (_riser_moves(pts, target, lay.conceal.zone) if kind in ('吊頂', '牆內橫走')
                      else _adjustments(pts, target))
        for candidate, local in candidates:
            if any(math.dist(a, b) < 1e-5 for a, b in zip(local, local[1:])):
                continue
            if not _keeps(candidate, fixed):
                continue
            if not lay.clear(p, local):
                continue
            if len(_score(candidate, js, p['outer_mm'])) > len(scores)-int(bend):
                continue
            if kind == '露明':
                old = lay.bare_of(pts, r)
                if old > .001 and lay.bare_of(candidate, r) >= old-.001:
                    continue
            p['points'] = candidate
            p['corners'] = [list(q) for q in candidate]
            return True
    return False


def better(before, after):
    """No new defects on any pipe/asset; never trade a space issue for a bend, clash or lost connection."""
    def counts(rep):
        return Counter((group, x.get('kind'), x.get('pipe'), x.get('asset'), x.get('element'), tuple(sorted(x.get('pipes', []))))
                       for group in ('clashes', 'space_issues', 'bend_issues', 'network_issues', 'support_issues', 'slope_issues')
                       for x in rep[group])
    old, new = counts(before), counts(after)
    return new < old and not after['network_issues'] and not after['support_issues']
