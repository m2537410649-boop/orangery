"""Geometry helpers that do not depend on any one drawing (coordinates in drawing mm).

    import cad, geom
    W = geom.walls('out/plan.txt', layers=('0',))   # wall segments from a dump
    p = geom.snap(W, x, y, 90)                      # point moved onto the wall behind it, or None
    segs = geom.chain(p, 90, [(x1, y1), (x2, y2)])  # orthogonal wiring from p through the points
    lines, arcs = geom.hops(segs)                   # split horizontals where they cross verticals
"""
import math
import cad

U = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def walls(dump, layers=('0',)):
    """Wall segments ((x0, y0), (x1, y1)) on the given layers of a dump file."""
    return [s for e in cad.load(dump) if e.layer in layers for s in e.segs]


def snap(W, x, y, normal, reach=450):
    """Move (x, y) onto the wall face behind it. normal = direction into the room (0/90/180/270).
    Returns None when there is no wall within reach -- then the spot needs a real wall elsewhere."""
    best = None
    for (a, b), (c, d) in W:
        if normal in (0, 180) and abs(a - c) < 1 and min(b, d) - 1 <= y <= max(b, d) + 1:
            gap = (x - a) if normal == 0 else (a - x)
            if -60 <= gap <= reach and (best is None or gap < best[0]): best = (gap, a, y)
        if normal in (90, 270) and abs(b - d) < 1 and min(a, c) - 1 <= x <= max(a, c) + 1:
            gap = (y - b) if normal == 90 else (b - y)
            if -60 <= gap <= reach and (best is None or gap < best[0]): best = (gap, x, b)
    return (best[1], best[2]) if best else None


def route(a, b, hfirst):
    """Two axis-aligned segments from a to b (horizontal first when hfirst)."""
    m = (b[0], a[1]) if hfirst else (a[0], b[1])
    return [(p, q) for p, q in ((a, m), (m, b)) if abs(p[0] - q[0]) > 1 or abs(p[1] - q[1]) > 1]


def chain(start, normal, pts, stub=250):
    """Leave start along normal for `stub`, then visit pts nearest-first with orthogonal segments."""
    if not pts: return []
    n = U[normal]; cur = (start[0] + n[0] * stub, start[1] + n[1] * stub)
    segs, left, hfirst = [(start, cur)], list(pts), normal in (90, 270)
    while left:
        nxt = min(left, key=lambda p: abs(p[0] - cur[0]) + abs(p[1] - cur[1]))
        segs += route(cur, nxt, hfirst); cur = nxt; left.remove(nxt)
    return segs


def hops(segs, r=80, gap=120):
    """Verticals stay whole; each horizontal is broken where a vertical crosses it, with a half circle
    of radius r over the crossing. Crossings closer than `gap` to a segment end are joints, not hops.
    Returns (lines, arcs): lines [((x0, y0), (x1, y1))], arcs [(cx, cy, r, 0, 180)]."""
    H = [s for s in segs if abs(s[0][1] - s[1][1]) < 1]
    V = [s for s in segs if abs(s[0][0] - s[1][0]) < 1]
    lines, arcs = list(V), []
    for a, b in H:
        x0, x1, y = min(a[0], b[0]), max(a[0], b[0]), a[1]
        cross = sorted({round(v[0][0]) for v in V
                        if x0 + gap < v[0][0] < x1 - gap and min(v[0][1], v[1][1]) + gap < y < max(v[0][1], v[1][1]) - gap})
        cx = x0
        for c in cross:
            lines.append(((cx, y), (c - r, y))); arcs.append((c, y, r, 0, 180)); cx = c + r
        lines.append(((cx, y), (x1, y)))
    return lines, arcs


def inner(poly):
    """A room outline without its doorway recesses: openings closed off along the wall face."""
    pts, changed = [tuple(p) for p in poly], True
    while changed and len(pts) > 5:
        changed = False
        for i in range(len(pts)):
            a, b, c, d = (pts[(i+k) % len(pts)] for k in range(4))
            u, v = (b[0]-a[0], b[1]-a[1]), (c[0]-d[0], c[1]-d[1])                  # both jambs, from the wall face into the opening
            du, dv = math.hypot(*u), math.hypot(*v)
            if not (20 < du < 300 and 20 < dv < 300 and math.dist(b, c) > 500) or u[0]*v[0]+u[1]*v[1] < .999*du*dv:
                continue
            turn = (b[0]-a[0])*(c[1]-b[1])-(b[1]-a[1])*(c[0]-b[0])
            if turn*area2(pts) <= 0:                                               # a pier standing into the room, not an opening
                continue
            new = [(c[0]-u[0], c[1]-u[1])] if du <= dv else [(b[0]-v[0], b[1]-v[1])]
            ring = [a]+new+[d]+[pts[(i+k) % len(pts)] for k in range(4, len(pts))]
            pts = [p for k, p in enumerate(ring) if math.dist(p, ring[k-1]) > 1]
            changed = True
            break
    return pts


def area2(pts):
    """twice the signed area (positive = counter-clockwise)"""
    return sum(a[0]*b[1]-b[0]*a[1] for a, b in zip(pts, pts[1:]+pts[:1]))


def door_leaf(h, l, a0, a1, t=40):
    """the open door leaf as a t-thick rectangle (使用者 2026-10-20「門換好看的」: the company door blocks draw the leaf as a board,
    not a line). h = hinge, l = leaf end (open), a0/a1 = the swing arc in degrees (CCW); the board lies on the swing side."""
    r = math.dist(h, l); u = ((l[0] - h[0]) / r, (l[1] - h[1]) / r)
    ao = math.degrees(math.atan2(u[1], u[0])) % 360
    ac = a1 if abs((a0 - ao + 180) % 360 - 180) < abs((a1 - ao + 180) % 360 - 180) else a0      # the end of the arc away from the leaf = closed
    c = (math.cos(math.radians(ac)), math.sin(math.radians(ac)))
    n = (-u[1], u[0]) if (-u[1]) * c[0] + u[0] * c[1] > 0 else (u[1], -u[0])                   # perpendicular towards the closed side
    return [h, l, (l[0] + n[0] * t, l[1] + n[1] * t), (h[0] + n[0] * t, h[1] + n[1] * t)]


class WallGrid:
    """walls rasterised on a cell grid so wires can be routed without crossing them (使用者 2026-10-20「電線不穿牆」).
    A door opening has no wall line across it, so a wire may pass through it."""
    def __init__(self, W, win, cell=50):
        self.c = cell; self.x0, self.y0 = win[0], win[1]
        self.nx = int((win[2] - win[0]) / cell) + 2; self.ny = int((win[3] - win[1]) / cell) + 2
        self.B = bytearray(self.nx * self.ny)
        for (a, b) in W:
            L = math.dist(a, b); n = max(1, int(L / (cell / 2)))
            for k in range(n + 1):
                i, j = self.ij((a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n))
                if 0 <= i < self.nx and 0 <= j < self.ny: self.B[j * self.nx + i] = 1

    def mask(self, polys):
        """cells whose centre lies inside any of the polygons"""
        inside = bytearray(self.nx * self.ny)
        for poly in polys:
            P = list(poly); n = len(P)
            for j in range(self.ny):
                y = self.y0 + (j + 0.5) * self.c; xs = []
                for k in range(n):
                    (x1, y1), (x2, y2) = P[k], P[(k + 1) % n]
                    if (y1 > y) != (y2 > y): xs.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
                xs.sort()
                for a, b in zip(xs[0::2], xs[1::2]):
                    for i in range(max(0, int((a - self.x0) / self.c)), min(self.nx, int((b - self.x0) / self.c) + 1)): inside[j * self.nx + i] = 1
        return inside

    def ij(self, p): return int((p[0] - self.x0) / self.c), int((p[1] - self.y0) / self.c)
    def xy(self, i, j): return (self.x0 + (i + 0.5) * self.c, self.y0 + (j + 0.5) * self.c)
    def free(self, i, j): return 0 <= i < self.nx and 0 <= j < self.ny and not self.B[j * self.nx + i]

    def near_free(self, p, r=6):
        i, j = self.ij(p)
        if self.free(i, j): return (i, j)
        for d in range(1, r + 1):
            for di in range(-d, d + 1):
                for dj in (-d, d):
                    for q in ((i + di, j + dj), (i + dj, j + di)):
                        if self.free(*q): return q
        return None

    def route(self, a, b, turn=10, limit=400000):
        """orthogonal path a -> b not crossing a wall cell: A* over (cell, heading), a turn costs `turn` cells.
        Returns [(p, q), ...] in drawing coordinates (ends at exactly a and b), or None"""
        import heapq
        s, t = self.near_free(a), self.near_free(b)
        if not s or not t: return None
        D = ((1, 0), (0, 1), (-1, 0), (0, -1))
        h = lambda i, j: abs(i - t[0]) + abs(j - t[1])
        best = {}; came = {}; Q = []
        for d in range(4): heapq.heappush(Q, (h(*s), 0, s[0], s[1], d)); best[(s[0], s[1], d)] = 0
        n = 0; end = None
        while Q:
            f, g, i, j, d = heapq.heappop(Q); n += 1
            if (i, j) == t: end = (i, j, d); break
            if n > limit: return None
            if g > best.get((i, j, d), 1e18): continue
            for nd, (di, dj) in enumerate(D):
                if nd == (d + 2) % 4: continue
                ni, nj = i + di, j + dj
                if not self.free(ni, nj): continue
                ng = g + 1 + (turn if nd != d else 0)
                if ng < best.get((ni, nj, nd), 1e18):
                    best[(ni, nj, nd)] = ng; came[(ni, nj, nd)] = (i, j, d); heapq.heappush(Q, (ng + h(ni, nj), ng, ni, nj, nd))
        if not end: return None
        cells = [end]
        while cells[-1] in came: cells.append(came[cells[-1]])          # start states have no parent
        cells.reverse()
        pts = [self.xy(i, j) for i, j, _ in cells]
        corners = [pts[0]] + [pts[k] for k in range(1, len(pts) - 1)
                              if (pts[k][0] - pts[k - 1][0], pts[k][1] - pts[k - 1][1]) != (pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1])] + [pts[-1]]
        # snap the ends onto a and b with straight legs (the grid centre is up to half a cell off)
        corners[0] = (a[0], corners[0][1]) if len(corners) > 1 and abs(corners[1][1] - corners[0][1]) < 1 else (corners[0][0], a[1])
        corners[-1] = (b[0], corners[-1][1]) if len(corners) > 1 and abs(corners[-2][1] - corners[-1][1]) < 1 else (corners[-1][0], b[1])
        P = [a] + corners + [b]
        segs = []
        for p, q in zip(P, P[1:]):
            if math.dist(p, q) < 1: continue
            if abs(p[0] - q[0]) > 1 and abs(p[1] - q[1]) > 1: segs += route(p, q, True)   # tiny jog at an end: keep it orthogonal
            else: segs.append((p, q))
        return segs
