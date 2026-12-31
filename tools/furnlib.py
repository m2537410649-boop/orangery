"""furniture library: the pieces in 素材库/常用/常用家具.json (made from the reference drawings by tools/reslib.py build); pick and place.

    import furnlib; p = furnlib.pick('bed', w=1800, d=2000)
    L = furnlib.place(p, x, y, rot=0, mirror=False)    # [(layer, pts), ...]  layer = 家具外框 / 家具内线
    furnlib.draw(ms, L)                                 # ms = DXF modelspace

a piece is normalised: origin = middle of its back (the side against the wall), body in y in [-d, 0], front faces -y,
width w along x. place(rot=0) puts the back on the wall above the point (x, y); rot turns it counter-clockwise (degrees).
(2026-11-14: the old library build -- 目录 / 分类 / 公司块 / 符号, all deleted with the old 素材库 on 2026-11-04 -- was taken out.)
"""
import json, math, os

import modern_pieces

HERE = os.path.dirname(os.path.abspath(__file__))
COMMON = os.path.join(HERE, '..', '素材库', '常用', '常用家具.json')
OUTER, INNER = '家具外框', '家具内线'
_P = []


def pieces():
    """every library piece, turned so its back is up (_orient), and the modern ones drawn to size (modern_pieces)"""
    if not _P:
        if os.path.exists(COMMON):
            with open(COMMON, encoding='utf-8') as f: _P.extend(_orient(p) for p in json.load(f).values())
        _P.extend(modern_pieces.offered())
    return _P


def find(name):
    """the piece with this block name (exact first, then one drawn to the size in its name, then containing it)"""
    return (next((p for p in pieces() if p.get('name') == name), None) or modern_pieces.make(name)
            or next((p for p in pieces() if name in (p.get('name') or '')), None))


def pick(type, w=None, d=None):
    """the piece of this type closest in size (w along the wall, d out from it); None when the library has none.
    a shower is an open floor made to measure: the glass boxes of the library are only drawn when asked for by name"""
    if type == 'shower' and w and d: return modern_pieces.make(f'{modern_pieces.OPEN_SHOWER}_{round(w)}x{round(d)}_FR')
    size = lambda p: (abs(p['w'] - w) / w if w else 0) + (abs(p['d'] - d) / d if d else 0)
    return min((p for p in pieces() if p['type'] == type), key=size, default=None)


def _cover(p, side):
    """share of a side of a stored piece (back at y = 0, body below) covered by straight lines lying on it"""
    w, d = p['w'], p['d']; e = max(15, 0.02 * max(w, d)); L = 0
    for q in p['o'] + p['i']:
        for k in range(0, len(q) - 2, 2):
            ax, ay, bx, by = q[k:k + 4]
            if side in 'NS':
                y = 0 if side == 'N' else -d
                if abs(ay - y) < e and abs(by - y) < e and abs(ay - by) < 2: L += abs(ax - bx)
            else:
                x = w / 2 if side == 'E' else -w / 2
                if abs(ax - x) < e and abs(bx - x) < e and abs(ax - bx) < 2: L += abs(ay - by)
    return L / (w if side in 'NS' else d)


def _turn(p, side):
    """make `side` (N E S W of the stored piece) the back: rotate o / i, swap w / d"""
    w, d = p['w'], p['d']
    f = {'E': lambda x, y: (-(y + d / 2), x - w / 2), 'W': lambda x, y: (y + d / 2, -x - w / 2), 'S': lambda x, y: (-x, -y - d)}[side]
    for k in ('o', 'i'):
        p[k] = [[round(v) for i in range(0, len(q), 2) for v in f(q[i], q[i + 1])] for q in p[k]]
    if side in 'EW': p['w'], p['d'] = d, w


def _orient(p):
    """the back the library build found by 'longest straight side' is wrong for some 潔具 / 家電 (2026-10-20, 112: a toilet
    side-on to the wall, a fridge with its door to the wall): a toilet is deeper than wide, its back the straighter short side
    (the tank); a fridge's front is the side with the least straight line (door gaps, handles), its back the opposite one"""
    if 'o' not in p or p.get('_ori') or p.get('hand'): return p        # hand: its back was set by looking at it (tools/reslib.py)
    p['_ori'] = True
    if p.get('type') == 'toilet' and p['w'] > 1.2 * p['d']:
        s = max('EW', key=lambda k: _cover(p, k))
        if _cover(p, s) > 0.5: _turn(p, s)
    elif p.get('type') == 'fridge':
        c = {k: _cover(p, k) for k in 'NESW'}; front = min(c, key=c.get)
        back = {'N': 'S', 'S': 'N', 'E': 'W', 'W': 'E'}[front]
        if back != 'N' and c[front] < 0.5: _turn(p, back)
    return p


def place(piece, x, y, rot=0, mirror=False, sx=1.0, sy=1.0):
    """-> [(layer, [(x, y), ...]), ...] in drawing coordinates; back-middle on (x, y), rot degrees CCW, mirror flips x"""
    c, s = math.cos(math.radians(rot)), math.sin(math.radians(rot)); out = []
    for ly, polys in ((OUTER, piece['o']), (INNER, piece['i'])):
        for q in polys:
            pts = []
            for k in range(0, len(q), 2):
                px, py = q[k] * sx * (-1 if mirror else 1), q[k + 1] * sy
                pts.append((round(x + px * c - py * s, 1), round(y + px * s + py * c, 1)))
            out.append((ly, pts))
    return out


def is_curve(pts):
    """a sampled arc / ellipse (stored as points): >= 5 points, every turn small (< 50 deg) and the same way round"""
    if len(pts) < 5: return False
    T = []
    for a, b, c in zip(pts, pts[1:], pts[2:]):
        u = (b[0] - a[0], b[1] - a[1]); v = (c[0] - b[0], c[1] - b[1])
        if not any(u) or not any(v): continue
        T.append(math.degrees(math.atan2(u[0] * v[1] - u[1] * v[0], u[0] * v[0] + u[1] * v[1])))
    return len(T) >= 3 and all(0.5 < abs(t) < 50 for t in T) and (all(t > 0 for t in T) or all(t < 0 for t in T))


def draw(modelspace, placed):
    """Write the placed outlines, preserving smooth curves as splines."""
    for layer, points in placed:
        attrs = {'layer': layer}
        if is_curve(points):
            modelspace.add_spline(fit_points=[(x, y, 0) for x, y in points], dxfattribs=attrs)
        else:
            modelspace.add_lwpolyline(points, dxfattribs=attrs)
