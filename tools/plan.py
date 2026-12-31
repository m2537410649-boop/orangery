"""Recognise walls, openings and rooms in a plan dump -- no AutoCAD, no manual seeds.

    .venv/bin/python tools/plan.py out/plan.txt [--win x0 y0 x1 y1] [--json 项目/X/plan.json] [--close x0 y0 x1 y1 ...]

    import plan
    P = plan.read('out/plan.txt')          # optional: win=, wall_layers=, close=[((x0,y0),(x1,y1))]
    P['wall_layers'], P['openings'], P['rooms'], P['unnamed'], P['problems']
    room: {'name', 'seed', 'poly' [(x, y)...], 'area' m2, 'perim' m, 'names' (all labels found inside)}

How it works (the method is written up in 知识/01):
1. Wall layers: the layers whose axis-aligned lines come in parallel pairs 60-400 apart (two faces of a wall),
   weighted by length. Furniture also has parallel lines, but much shorter, so walls win by a wide margin.
2. Wall ends: a short segment (60-400) joining two parallel faces that run the same way is a capped end;
   two face lines that stop side by side with nothing joining them are an open end (the cap is added).
3. Openings: two ends facing each other on the same wall line (300-3600 apart) are a doorway, passage or
   window; an end facing a perpendicular wall face (500-1800) is a doorway at a corner. A line is added
   across the middle of each opening, so rooms split "at the door" (门洞以门口为界).
4. Rooms: walls + openings are rasterised (20 mm); each room-name text is flood-filled. Each edge of the traced
   outline then takes its coordinate exactly from the parallel real line beside it (wall face, cap, window,
   door closure, split line), so frames lie on the wall inner faces; edges with none are reported (OFFWALL).
   No names on the sheet: read_sheet() borrows them from the sheet with the same base (borrow_names).
5. Problems are reported instead of guessed: a fill that escapes (with the escape point), two names in one
   region (a missing split), and large regions with no name.
"""
import argparse, json, math, re
from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
import numpy as np
import cad, layers, rules, shapes, symbols
layers_ = layers                 # read() has a local named layers

ROOM_WORDS = re.compile(r'[卧臥厅廳厨廚卫衛储儲]|房[间間]|儿童|兒童|老人|阳台|陽台|书房|書房|衣帽|玄关|玄關|餐|过道|過道|走廊|客房|茶室|洗衣|保姆|影音|健身|多功能|露台|花园|楼梯|樓梯|工作间|棋牌|休闲|门厅|門廳|阁楼|卫生间|洗手间')
NOT_ROOM = re.compile(r'架|柜|櫃|机|機|水|灯|燈|插座|开关|開關|床|桌|椅|盆|马桶|馬桶|沙发|沙發|镜|鏡|帘|簾|图|圖|面积|周长|吊顶|吊頂|地面|說明|说明')
NOTWALL, WALL_NAME, REMOVED_WALL, ZONE, FURN = layers.NOT_WALL, layers.WALL, layers.REMOVED_WALL, layers.ZONE, layers.STRUCT_FURN   # layer-name rules: tools/layers.py
G = rules.GRID_MM           # raster cell (mm)
T0, T1 = rules.WALL_T     # wall thickness range
AX = rules.AXIS_TOL         # axis tolerance


def _axis(s):
    (a, b), (c, d) = s
    if abs(b - d) < AX and abs(a - c) >= AX: return 'h'
    if abs(a - c) < AX and abs(b - d) >= AX: return 'v'
    return None


def _norm(s):
    (a, b), (c, d) = s
    return ((a, b), (c, d)) if (a, b) <= (c, d) else ((c, d), (a, b))


def _pair_len(S, k):
    """total overlap length of parallel pairs T0..T1 apart; S axis-aligned along k ('h' or 'v')"""
    if k == 'h': L = sorted((s[0][1], min(s[0][0], s[1][0]), max(s[0][0], s[1][0])) for s in S)
    else: L = sorted((s[0][0], min(s[0][1], s[1][1]), max(s[0][1], s[1][1])) for s in S)
    keys = [l[0] for l in L]; tot = 0.0
    lows, highs = np.array([l[1] for l in L], dtype=float), np.array([l[2] for l in L], dtype=float)
    for c, a0, a1 in L:
        i, j = bisect_left(keys, c + T0), bisect_right(keys, c + T1); best = 0.0
        if j - i > 24:                                   # same arithmetic in one pass: furniture linework has thousands of neighbours
            best = max(0.0, float((np.minimum(a1, highs[i:j]) - np.maximum(a0, lows[i:j])).max()))
        else:
            for k in range(i, j):
                o = min(a1, L[k][2]) - max(a0, L[k][1])
                if o > best: best = o
        if best >= rules.PAIR_MIN_RUN: tot += best              # walls run long; most furniture pairs are short
    return tot


def _edge_share(poly, G, step=100, near=350):
    """share of a polygon's outline that runs along barrier lines (glass, railing): points every step mm, each counts when
    a barrier segment is within near mm"""
    pts = []
    for k in range(len(poly)):
        a, b = poly[k], poly[(k + 1) % len(poly)]; n = max(1, int(math.dist(a, b) / step))
        pts += [(a[0] + (b[0] - a[0]) * t / n, a[1] + (b[1] - a[1]) * t / n) for t in range(n)]
    if not pts: return 0.0
    x0 = min(p[0] for p in pts) - near; x1 = max(p[0] for p in pts) + near; y0 = min(p[1] for p in pts) - near; y1 = max(p[1] for p in pts) + near
    S = [g for g in G if x0 <= max(g[0][0], g[1][0]) and min(g[0][0], g[1][0]) <= x1 and y0 <= max(g[0][1], g[1][1]) and min(g[0][1], g[1][1]) <= y1]
    return sum(any(_dseg_pt(p, g) <= near for g in S) for p in pts) / len(pts)


def _dseg_pt(p, s):
    (ax, ay), (bx, by) = s; L2 = (bx - ax) ** 2 + (by - ay) ** 2
    t = 0 if L2 == 0 else max(0, min(1, ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / L2))
    return math.dist(p, (ax + t * (bx - ax), ay + t * (by - ay)))


def _arc_segs(a, step=150):
    """an ARC (x, y, r, a0, a1; radians, counter-clockwise) as short chords about step long"""
    x, y, r, a0, a1 = a; sw = (a1 - a0) % (2 * math.pi) or 2 * math.pi
    n = max(2, int(r * sw / step))
    P = [(x + r * math.cos(a0 + sw * k / n), y + r * math.sin(a0 + sw * k / n)) for k in range(n + 1)]
    return list(zip(P, P[1:]))



def _handle(e):
    try: return int(e.handle, 16)
    except (TypeError, ValueError): return None


def _furniture_runs(E, gap=4, reach=1000, rmax=300):
    """ids of entities in an exploded furniture block: consecutive handles (gap <= 4: an INSERT and its attributes use handles too) next to each other (<= reach mm),
    together < FURN_MAX and holding >= 2 small curves (pillows, basins; a door swing is bigger). Their lines on the
    wall layer are furniture, not walls (国瑞府 次卧的床畫在牆層 0, 把房間切成 1.3 m², 2026-10-28)"""
    L = sorted((e for e in E if e.pts and _handle(e) is not None), key=_handle)
    runs, cur, bb = [], [], None
    for e in L:
        xs = [p[0] for p in e.pts]; ys = [p[1] for p in e.pts]
        if cur and (_handle(e) - _handle(cur[-1]) > gap or min(xs) > bb[2] + reach or max(xs) < bb[0] - reach
                    or min(ys) > bb[3] + reach or max(ys) < bb[1] - reach):
            runs.append(cur); cur = []
        if not cur: bb = [min(xs), min(ys), max(xs), max(ys)]
        bb = [min(bb[0], min(xs)), min(bb[1], min(ys)), max(bb[2], max(xs)), max(bb[3], max(ys))]
        cur.append(e)
    if cur: runs.append(cur)
    out = set()
    for r in runs:
        # Small round survey symbols can be plumbing risers. They are not
        # independent furniture evidence, even in a consecutive drawing run.
        low, high = rules.RISER_R
        curves = (sum(a[2] <= rmax for e in r for a in e.arcs)
                  + sum(not low<=radius<=high for e in r for _,_,radius in e.circles)
                  + sum(e.typ=='ELLIPSE' for e in r))
        pts = [p for e in r for p in e.pts]
        size = max(max(p[0] for p in pts) - min(p[0] for p in pts), max(p[1] for p in pts) - min(p[1] for p in pts))
        if curves >= 2 and size <= rules.FURN_MAX: out |= {id(e) for e in r}
    return out

def _stepped_wall_faces(walls, keep, paired, parallel, at, key):
    """Recover a solid return where two paired perpendicular walls change sides."""
    def perpendicular_legs(point, axis):
        for line in at[key(point)]:
            if line in paired and _axis(line) not in (None,axis):
                yield line[1] if key(line[0])==key(point) else line[0]

    for line in walls:
        axis = _axis(line)
        if line in keep or not axis or math.dist(*line)>rules.PAIR_MIN_RUN:
            continue
        run = int(axis=='v')
        off = 1-run
        a,b = line
        legs_a = list(perpendicular_legs(a,axis))
        legs_b = list(perpendicular_legs(b,axis))
        if not legs_a or not legs_b:
            continue
        face = a[off]
        rails, offsets = parallel[axis]
        for lo,hi in ((face-T1,face-T0),(face+T0,face+T1)):
            for offset,_,_,opposite in rails[bisect_left(offsets,lo):bisect_right(offsets,hi)]:
                if opposite not in paired:
                    continue
                direction = 1 if offset>face else -1
                for start,end,near_legs,far_legs in ((a,b,legs_a,legs_b),(b,a,legs_b,legs_a)):
                    if not any(direction*(leg[off]-face)<0 for leg in far_legs):
                        continue
                    along = 1 if end[run]>start[run] else -1
                    joint,far = sorted(opposite,key=lambda p:along*p[run])
                    step = along*(joint[run]-start[run])
                    supported = along*(end[run]-joint[run])
                    depth = abs(offset-face)
                    if not (T0<=step<=T1 and supported>=depth and along*(far[run]-end[run])>=-1):
                        continue
                    # The opposite rail starts at the inner face of the same
                    # perpendicular wall. Require overlap on both sides of that wall.
                    reached = [direction*(p[off]-offset) for p in near_legs]
                    continued = [direction*(p[off]-offset) for p in perpendicular_legs(joint,axis)]
                    if reached and continued and min(max(reached),max(continued))>=T0:
                        keep.add(line)
                        break
                if line in keep:
                    break
            if line in keep:
                break


def _direction(s):
    (ax, ay), (bx, by) = s
    return math.atan2(by - ay, bx - ax) % math.pi


def _same_direction(s, t, tol=.02):
    d = abs(_direction(s) - _direction(t))
    return min(d, math.pi - d) <= tol


def _slanted_pairs(W, tol=.02):
    """The pair test of _wall_skeleton for walls that are neither horizontal nor vertical (a 45-degree bay, a cut
    corner): a parallel face T0..T1 away on one side covers half of the line, or PAIR_MIN_RUN of it."""
    rows = []
    for s in W:
        if not _axis(s) and math.dist(*s) >= T0:
            a = _direction(s)
            rows += [(a + k * math.pi, s) for k in (-1, 0, 1)]   # 0 and pi are the same direction
    rows.sort(key=lambda r: r[0])
    angles = [r[0] for r in rows]
    keep = set()
    for a, s in rows:
        if not 0 <= a < math.pi:
            continue
        (ax, ay), (bx, by) = s
        length = math.dist(*s)
        ux, uy = (bx - ax) / length, (by - ay) / length
        cover = {1: 0.0, -1: 0.0}
        for _, t in rows[bisect_left(angles, a - tol):bisect_right(angles, a + tol)]:
            if t is s: continue
            offsets = [(x - ax) * -uy + (y - ay) * ux for x, y in t]
            if offsets[0] * offsets[1] <= 0 or not all(T0 <= abs(o) <= T1 for o in offsets): continue
            lo, hi = sorted((x - ax) * ux + (y - ay) * uy for x, y in t)
            cover[1 if offsets[0] > 0 else -1] += max(0, min(length, hi) - max(0, lo))
        if max(cover.values()) >= min(rules.PAIR_MIN_RUN, 0.5 * length) - 1:
            keep.add(s)
    return keep


def _wall_skeleton(W):
    """the wall layer's name does not say 'wall' (layer 0, someone who does not use layers): every line on it may be furniture.
    Keep the walls: lines with a parallel face a wall's thickness away, then -- repeatedly -- short lines (<= a wall's
    thickness: caps, jambs) touching a kept line, and lines running straight on from a kept line's end. A counter, a bed
    or a sofa touches a wall only with longer lines that turn away from it (2026-10-28, 不分圖層的圖)"""
    keep = set()
    parallel = {}
    for k, i in (('h', 1), ('v', 0)):
        j = 1 - i
        L = sorted(((s[0][i], min(s[0][j], s[1][j]), max(s[0][j], s[1][j]), s) for s in W if _axis(s) == k), key=lambda t: t[0])
        keys = [t[0] for t in L]
        parallel[k] = L,keys
        for c, a0, a1, s in L:                # faces a wall's thickness away cover half of it (an opening splits the far face):
            for lo, hi in ((c + T0, c + T1), (c - T1, c - T0)):     # a 3.5 m counter edge beside a 320 mm stub is no wall (国瑞府 厨房)
                cover = sum(max(0, min(a1, L[m][2]) - max(a0, L[m][1])) for m in range(bisect_left(keys, lo), bisect_right(keys, hi)))
                if cover >= min(rules.PAIR_MIN_RUN, 0.5 * (a1 - a0)) - 1:
                    keep.add(s); break
    keep |= _slanted_pairs(W)
    key = lambda p: (round(p[0]), round(p[1]))
    at = defaultdict(list)
    for s in W:
        at[key(s[0])].append(s); at[key(s[1])].append(s)
    _stepped_wall_faces(W,keep,keep.copy(),parallel,at,key)
    todo = list(keep)
    while todo:
        s = todo.pop()
        for p in s:
            for t in at[key(p)]:
                if t in keep: continue
                straight = _axis(t) == _axis(s) if _axis(t) else not _axis(s) and _same_direction(s, t)
                if math.dist(*t) <= T1 + 10 or straight:
                    keep.add(t); todo.append(t)
    # A long back face can be shared by two short wall ends. Its opposite
    # face is interrupted between them, so overlap alone misses it.
    returns = defaultdict(list)
    for s in keep:
        ax = _axis(s)
        if not ax or not T0<=math.dist(*s)<=T1:
            continue
        k = int(ax=='v')
        for p,q in (s,s[::-1]):
            face = any(_axis(t) not in (None,ax) and t in keep and math.dist(*t)>=T0
                       for t in at[key(q)])
            if face:
                returns[1-k,round(p[k]),round(q[k])].append(p[1-k])
    by_face = defaultdict(list)
    for (k,c,_), positions in returns.items():
        if len(positions)>=2:
            by_face[k,c].append(positions)
    for s in W:
        ax = _axis(s)
        if s in keep or not ax:
            continue
        k = int(ax=='v')
        a,b = (p[k] for p in s)
        lo,hi = sorted((a,b))
        for positions in by_face.get((k,round(s[0][1-k])),()):
            anchored = [v for v in positions if lo-1<=v<=hi+1]
            if (anchored and max(anchored)-min(anchored)>=max(T1,.60*(hi-lo))
                    and max(abs(min(anchored)-lo),abs(max(anchored)-hi))<=T1):
                keep.add(s)
                break
    return [s for s in W if s in keep]


def _bridges(W, weak, tol=3):
    """chains of lines on a non-wall layer that run from a wall end to another wall end: they fill a gap in the walls
    (walls drawn on the wrong layer). Chains touching the walls once or not at all -- furniture, elevations -- stay out."""
    key = lambda p: (round(p[0] / tol), round(p[1] / tol))
    wall_ends = defaultdict(int)
    for s in W:
        for p in s: wall_ends[key(p)] += 1
    at = defaultdict(list)
    for i, s in enumerate(weak):
        for p in s: at[key(p)].append(i)
    seen, out = set(), []
    for i in range(len(weak)):
        if i in seen: continue
        comp, todo = [], [i]; seen.add(i)
        while todo:
            j = todo.pop(); comp.append(j)
            for p in weak[j]:
                for k in at[key(p)]:
                    if k not in seen: seen.add(k); todo.append(k)
        ends = {key(p) for j in comp for p in weak[j] if len(at[key(p)]) == 1}   # the chain's own loose ends
        if len(ends) >= 2 and all(wall_ends.get(e) for e in ends): out += [weak[j] for j in comp]
    return out


def wall_layers(E, win=None):
    """wall layers among the entities inside win (score only the sheet being read)"""
    by = defaultdict(lambda: {'h': [], 'v': []})
    for e in E:
        if e.typ not in ('LINE', 'LWPOLYLINE'): continue
        if win and not all(win[0] <= x <= win[2] and win[1] <= y <= win[3] for x, y in e.pts[:1]): continue
        for s in e.segs:
            k = _axis(s)
            if k: by[e.layer][k].append(s)
    score = {ly: 0.0 if NOTWALL.search(ly) else (_pair_len(d['h'], 'h') + _pair_len(d['v'], 'v')) * (0.2 if FURN.search(ly) else 1) for ly, d in by.items()}
    top = max(score.values() or [0])
    # A small added-wall layer need not occupy 40% of the whole structural base.
    # Its name only supports the actual face-pair evidence (_pair_len still requires >=900mm).
    named = {ly for ly, v in score.items() if v > 0 and WALL_NAME.search(ly)
             and not (NOTWALL.search(ly) or FURN.search(ly) or REMOVED_WALL.search(ly))}
    chosen = named | {ly for ly, v in score.items() if v >= rules.WALL_LAYER_FRAC * top and v >= rules.WALL_LAYER_MIN}
    return sorted(chosen, key=lambda l: -score[l]), score


def _window_frames(W, other=(), *, cap_lines=()):
    """-> [(axis, c0, c1, lo, hi)]: glazing between c0 and c1 across, from lo to hi along. Glazing found from the lines themselves, whatever their layers. Two kinds of evidence:

    1. Three evenly spaced parallel wall-layer lines (50-110 mm apart, shared run >= 500 mm). This excludes the
       25/190/25 mm plaster/wall-face pattern without relying on layer names.
    2. A frame in a wall gap (2026-11-14): >= 3 parallel lines with the same run, no thicker together than a wall, whose
       two ends both sit on a wall-line end or a wall end cap (the jambs). `other` = straight lines on any
       other layer: people draw the glass, the face lines and even the jambs on whatever layer is current (two surveys:
       glass on 外线 + faces on 内线; everything on 家具外线 / 家具内线, 90 / 60 / 90 apart). Furniture has no wall end at
       every corner; a threshold has only its two face lines.
    """
    by = {'h': [], 'v': []}
    for a, b in W:
        ax = _axis((a, b))
        if not ax or math.dist(a, b) < 500: continue
        c = a[1] if ax == 'h' else a[0]
        lo, hi = sorted((a[0], b[0]) if ax == 'h' else (a[1], b[1]))
        by[ax].append((c, lo, hi))
    found = []
    def add(ax, c, e, left, right):
        for k, (ax2, c0, c1, a0, a1) in enumerate(found):
            if ax2 == ax and max(c, c0) <= min(e, c1) + 1 and min(right, a1) - max(left, a0) >= .7 * min(right - left, a1 - a0):
                found[k] = (ax, min(c, c0), max(e, c1), min(left, a0), max(right, a1)); return
        found.append((ax, c, e, left, right))
    for ax, S in by.items():
        S = sorted(set(S))
        for i, (c, lo, hi) in enumerate(S):
            for j in range(i + 1, len(S)):
                d, l, h = S[j]
                if d - c > 110: break
                if d - c < 50: continue
                for e, l2, h2 in S[j + 1:]:
                    if e - d > 110: break
                    if e - d < 50 or abs((d - c) - (e - d)) > 20: continue
                    left, right = max(lo, l, l2), min(hi, h, h2)
                    if right - left >= 500: add(ax, c, e, left, right)
    if other:
        tol = 30
        short = [s for s in W if math.dist(*s) <= T1 + 2 * tol]
        # Use original perpendicular jamb evidence even if wall-skeleton
        # pruning dropped a short individual stroke.
        cap_index = defaultdict(list)
        for s, recovered in ([(s, False) for s in (*short, *other)] +
                             [(s, True) for s in cap_lines]):
            axis = _axis(s)
            if axis:
                k = int(axis=='v')
                c = s[0][1-k]
                cap_index[axis, math.floor(c/tol)].append((c, *sorted((s[0][k],s[1][k])), recovered))
        def anchored(q, ax, away, c0=None, c1=None):
            """the wall goes on from this corner of the frame: a wall face line ends here and runs on away from the frame
            (away = -1 / +1 along the frame), or a wall end cap (a jamb) runs through here. A wall line merely passing,
            ending or lying along the frame does not count: a cabinet in a niche, in a corner or against a wall touches
            wall lines too"""
            k = 1 if ax == 'h' else 0
            for s in W:
                if _axis(s) != ax or abs(s[0][k] - q[k]) > 8: continue   # the same line as the frame's, not one 20 off (a cabinet's inner outline)
                near, far = sorted(s, key=lambda p: math.dist(p, q))
                if math.dist(near, q) <= tol and (far[1 - k] - q[1 - k]) * away > tol: return True
            # an end cap closes the frame only when it is as long as the frame is thick: a jamb across a 240 wall does not
            # close a group of lines that takes up 160 of it
            return any(_dseg_pt(q, s) <= tol and (c0 is None or (c0 - tol <= min(s[0][k], s[1][k]) and max(s[0][k], s[1][k]) <= c1 + tol)) for s in short)
        def side_wall(ax, q, r, lo, hi):
            """a wall line square to the frame ends at corner q and passes corner r (the side wall of a bay or a ledge,
            longer than an end cap), and no wall line runs along the frame from q: the wall turns into the frame there.
            With a wall face along it, it is a cabinet filling an alcove"""
            k = 1 if ax == 'h' else 0
            if not any(_axis(s) not in (None, ax) and math.dist(*s) > T1 + 2 * tol and min(math.dist(s[0], q), math.dist(s[1], q)) <= tol and _dseg_pt(r, s) <= tol for s in W): return False
            return not any(_axis(s) == ax and abs(s[0][k] - q[k]) <= 8 and
                           min(hi, max(s[0][1 - k], s[1][1 - k])) - max(lo, min(s[0][1 - k], s[1][1 - k])) > 0.5 * (hi - lo) for s in W)
        lines = defaultdict(list)                 # a face line drawn in pieces is one line
        for src, S in enumerate((W, other)):      # ... but a wall face running on past the window is not part of its frame
            for a, b in S:
                ax = _axis((a, b))
                if not ax: continue
                k = 0 if ax == 'h' else 1; lines[ax, round(a[1 - k]), src].append((*sorted((a[k], b[k])), a[1 - k]))
        runs = defaultdict(list)
        for (ax, _, src), I in lines.items():
            I.sort(); c = I[0][2]; I = [t[:2] for t in I]; lo, hi = I[0]   # c: as drawn, not rounded -- the frame's corners must fall exactly on the wall lines (工作台 closes wall corners with them)
            for l, h in I[1:] + [(1e18, 1e18)]:
                if l <= hi + 1: hi = max(hi, h); continue
                if hi - lo >= 300: runs[ax].append((c, lo, hi, src))
                lo, hi = l, h
        def distinct(V):                          # a plaster line 20-25 from the wall face is the same face
            C = []
            for v in sorted(V):
                if not C or v - C[-1] >= 40: C.append(v)
            return C
        for ax, L in runs.items():
            L.sort(); i = 0
            while i < len(L):
                c, lo, hi, _ = L[i]               # the lines beside this one, within a wall's thickness, that run with it
                M = [t for t in L[i:] if t[0] - c <= T1 and min(hi, t[2]) - max(lo, t[1]) >= 0.9 * max(hi - lo, t[2] - t[1])]
                lo = max(t[1] for t in M); hi = min(t[2] for t in M); own = distinct({t[0] for t in M})
                # One face of the wall may be drawn straight through the window instead of stopping at it: the nearest wall
                # line that covers the whole run, on either side, can be that face (2026-11-15: such a window came out 160
                # deep and 40 off centre in a 240 wall)
                through = {t[0]: t[3] for t in sorted(L, key=lambda t: -t[3]) if t not in M and t[1] <= lo + tol and t[2] >= hi - tol}
                below = max([v for v in through if own[0] - T1 <= v <= own[0] - 40], default=None)
                above = min([v for v in through if own[-1] + 40 <= v <= own[-1] + T1], default=None)
                def capped(t, c0, c1):                # a line of any layer across the frame at t, as long as it is thick
                    axis = 'v' if ax=='h' else 'h'
                    cell = math.floor(t/tol)
                    # A jamb may continue into an adjoining wall, but at
                    # least one of its ends must meet a corner of the frame.
                    return any(abs(c-t)<=tol and lo<=c0+tol and hi>=c1-tol
                               and (min(abs(lo-c0),abs(hi-c1))<=tol if recovered
                                    else lo>=c0-tol and hi<=c1+tol)
                               for i in range(cell-1,cell+2)
                               for c,lo,hi,recovered in cap_index.get((axis,i),()))
                done = False
                for extra in ((), (below,), (above,), (below, above)):
                    if None in extra or (not extra and len(own) < 3): continue
                    C = distinct(own + list(extra))
                    gaps = [q - p for p, q in zip(C, C[1:])]
                    # glass sits in the middle of its frame: 80 / 80 / 80, 90 / 60 / 90, 120 / 120. A cabinet under a window
                    # mixes its own outline with the glass: 340 / 60
                    if len(C) < 3 or C[-1] - C[0] > T1 or abs(gaps[0] - gaps[-1]) > 25 or max(gaps) > 3 * min(gaps): continue
                    c0, e = C[0], C[-1]
                    P = [(lo, c0), (lo, e), (hi, c0), (hi, e)] if ax == 'h' else [(c0, lo), (e, lo), (c0, hi), (e, hi)]
                    # both faces run through, or the one that does is not a wall-layer line (a door-and-window unit drawn
                    # on one layer: its faces run on past the window along the door): only the jambs say where the window is
                    if len(extra) == 2 or any(through[v] for v in extra):
                        ok = capped(lo, c0, e) and capped(hi, c0, e)
                    else:
                        A = [anchored(P[0], ax, -1, c0, e), anchored(P[1], ax, -1, c0, e), anchored(P[2], ax, 1, c0, e), anchored(P[3], ax, 1, c0, e)]
                        for n in (0, 2):          # a side wall that ends on this end of the frame closes it like a jamb
                            if side_wall(ax, P[n], P[n + 1], lo, hi) or side_wall(ax, P[n + 1], P[n], lo, hi): A[n] = A[n + 1] = True
                        if extra:                 # the wall face that runs through goes on at both its corners
                            k = 0 if extra[0] == c0 else 1; A[k] = A[k + 2] = True
                        # both ends in the wall, and as thick as the wall at one of them (both its faces go on from the
                        # frame). A cabinet flush in a recess under a window continues one face only (2026-11-14)
                        ok = (A[0] or A[1]) and (A[2] or A[3]) and ((A[0] and A[1]) or (A[2] and A[3]))
                    if ok:
                        add(ax, c0, e, lo, hi); L = [t for t in L if t not in M or t[0] > e]; done = True; break
                if not done: i += 1
    return found


def infer_windows(W, other=()):
    """the centre line of each window frame (_window_frames)"""
    return [((lo, (c0 + c1) / 2), (hi, (c0 + c1) / 2)) if ax == 'h' else
            (((c0 + c1) / 2, lo), ((c0 + c1) / 2, hi)) for ax, c0, c1, lo, hi in _window_frames(W, other)]


def _frame_jambs(frames):
    """the two ends of each window frame, across its thickness: the wall is open there when the jamb is not on a wall layer"""
    out = []
    for ax, c0, c1, lo, hi in frames:
        out += [((t, c0), (t, c1)) if ax == 'h' else ((c0, t), (c1, t)) for t in (lo, hi)]
    return out


def window_blocks(E):
    """block instances drawn like a window, whatever their layer: their own lines are >= 3 evenly spaced glazing lines
    (infer_windows) along the block, and the block is no thicker than a wall. Someone who does not use layers still draws
    the window symbol (使用者 2026-10-28: 很多人不分圖層)"""
    by = defaultdict(list)
    for e in E:
        if e.inst >= 0 and e.handle == '-': by[e.inst].append(e)
    out = set()
    for i, L in by.items():
        S = [_norm(s) for e in L for s in e.segs]
        if not S or len(S) > 40: continue
        xs = [p[0] for s in S for p in s]; ys = [p[1] for s in S for p in s]
        if min(max(xs) - min(xs), max(ys) - min(ys)) > T1 + 20: continue
        if any(math.dist(a, b) >= 0.8 * max(max(xs) - min(xs), max(ys) - min(ys)) for a, b in infer_windows(S)): out.add(i)
    return out


def door_spans(E, rmin=550, rmax=1300):
    """closed positions of swing doors, whatever the layer: an arc of about 90 degrees (r = leaf width) whose centre is the
    hinge; the leaf is drawn from the centre towards one end of the arc, so the other end is where the door shuts -- the
    doorway. -> [(hinge, shut end)] (2026-10-28, 不分圖層的圖)"""
    segs = [s for e in E for s in e.segs]
    by_inst = defaultdict(list)
    for e in E:
        if e.inst >= 0: by_inst[e.inst] += e.segs
    out = []
    for e in E:
        for x, y, r, a0, a1 in e.arcs:
            sweep = (a1 - a0) % (2 * math.pi)
            if not (rmin <= r <= rmax and abs(sweep - math.pi / 2) < 0.26): continue
            ends = [(x + r * math.cos(a), y + r * math.sin(a)) for a in (a0, a1)]
            own = by_inst[e.inst] if e.inst >= 0 else segs     # a door block holds its own leaf; a threshold drawn beside it looks the same
            leaf = [any(min(math.dist(p, (x, y)) for p in s) < 60 and math.dist(*s) >= 0.8 * r and
                        min(math.dist(p, q) for p in s) < 80 for s in own) for q in ends]
            if leaf.count(True) == 1: out.append(((x, y), ends[1 - leaf.index(True)]))
    return out


def in_doorway(e, spans, half=45):
    """every line of e lies on a doorway's shut position (threshold, frame, door stop): not a wall"""
    if not e.segs or e.arcs: return False
    def on(p, c, q):
        L = math.dist(c, q); ux, uy = (q[0] - c[0]) / L, (q[1] - c[1]) / L
        t = (p[0] - c[0]) * ux + (p[1] - c[1]) * uy; n = abs((p[0] - c[0]) * uy - (p[1] - c[1]) * ux)
        return -30 <= t <= L + 30 and n <= half
    return any(all(on(p, c, q) for s in e.segs for p in s) for c, q in spans)


def _panel_edges(E, t=(25, 65)):
    """long edges of closed thin rectangles (25-65 mm): sliding door panels, door leaves, frames. Glazing is drawn as
    separate lines, so these are left out when inferring windows from parallel lines (2026-10-28, 不分圖層的圖)"""
    out = set()
    for e in E:
        if e.typ != 'LWPOLYLINE' or len(e.segs) != 4: continue
        a, b, c, d = e.pts[:4]
        if math.dist(e.pts[0], e.pts[-1]) > 1 and len(e.pts) != 4: continue
        w1, w2 = math.dist(a, b), math.dist(b, c)
        if min(w1, w2) < t[0] or min(w1, w2) > t[1] or max(w1, w2) < 300: continue
        out |= {_norm(s) for s in e.segs if math.dist(*s) >= 300}
    return out


def opening_is_clear(o, W, reach=190, *, use_jamb=False):
    """A door needs a gap in both wall faces over its whole width.

    A window jamb or a corner-to-wall ray can look like an opening even when
    a parallel wall face continues through it. Ignore a 50 mm jamb tolerance.
    """
    a, b = o['a'], o['b']; hz = abs(a[1] - b[1]) < 1
    c = a[1] if hz else a[0]
    lo, hi = sorted((a[0], b[0]) if hz else (a[1], b[1]))
    if use_jamb and o.get('outside') and o.get('drawn_jamb') and o.get('end_style')=='corner':
        # At an exterior corner, a line on the very edge of the drawn
        # jamb is a reveal/threshold edge; only lines inside it can block.
        reach = min(reach, o['jamb_depth']/2-2)
    for p, q in W:
        if _axis((p, q)) != ('h' if hz else 'v'): continue
        cc = p[1] if hz else p[0]
        left, right = sorted((p[0], q[0]) if hz else (p[1], q[1]))
        if abs(cc - c) < reach and min(hi - 50, right) - max(lo + 50, left) > 40: return False
    return True


def _diag_boxes(E, win=None, tol=30):
    """the boxes that slanted lines cross corner to corner, as a lookup: corner cell -> box ids. A box with a diagonal is
    a flue, a shaft or a cabinet (知识/01), whatever layer it is on. The diagonal may be bent (the broken line that marks a
    void: 国瑞府's flue is two slanted lines meeting inside the box), so slanted lines joined end to end count as one"""
    S = []
    for e in E:
        if e.typ not in ('LINE', 'LWPOLYLINE', 'POLYLINE') or e.arcs or len(e.segs) > 4: continue
        for a, b in e.segs:
            if abs(a[0] - b[0]) < 20 or abs(a[1] - b[1]) < 20 or math.dist(a, b) < 80: continue
            if win and not (win[0] <= a[0] <= win[2] and win[1] <= a[1] <= win[3]): continue
            S.append((a, b))
    key = lambda p: (round(p[0] / 2), round(p[1] / 2)); par = list(range(len(S))); at = {}
    def f(i):
        while par[i] != i: par[i] = par[par[i]]; i = par[i]
        return i
    for i, s in enumerate(S):
        for p in s:
            j = at.setdefault(key(p), i)
            if j != i: par[f(i)] = f(j)
    G = defaultdict(list)
    for i in range(len(S)): G[f(i)].append(S[i])
    C = defaultdict(set); k = 0
    for g in G.values():
        if len(g) > 3: continue                   # a curve drawn as short lines, a hatch: not a diagonal
        n = defaultdict(int)
        for s in g:
            for p in s: n[key(p)] += 1
        free = [p for s in g for p in s if n[key(p)] == 1]
        if len(free) != 2: continue
        a, b = free
        if abs(a[0] - b[0]) < 150 or abs(a[1] - b[1]) < 150: continue
        x0, x1 = sorted((a[0], b[0])); y0, y1 = sorted((a[1], b[1]))
        if not all(x0 - tol <= p[0] <= x1 + tol and y0 - tol <= p[1] <= y1 + tol for s in g for p in s): continue
        for c in ((x0, y0), (x0, y1), (x1, y1), (x1, y0)): C[(round(c[0] / tol), round(c[1] / tol))].add(k)
        k += 1
    return C


def _box_side(s, C, tol=30):
    """s is a whole side of a box crossed by a diagonal (_diag_boxes)"""
    at = lambda p: set().union(*(C.get((round(p[0] / tol) + i, round(p[1] / tol) + j), ()) for i in (-1, 0, 1) for j in (-1, 0, 1)))
    return bool(C) and bool(at(s[0]) & at(s[1]))


def _ends(W, boxes=None):
    """wall ends: (mid point, outward unit dir, thickness, cap segment or None if it had to be added).
    boxes (_diag_boxes): a side of a box with a diagonal is not a wall end -- the sides of a flue in a kitchen corner read
    as four wall ends, and the 'openings' from them to the walls around cut the kitchen up (国瑞府 厨房 5.0 of 6.5, 2026-11-10)"""
    P = defaultdict(list)                        # endpoint -> segments
    key = lambda p: (round(p[0]), round(p[1]))
    for s in W:
        P[key(s[0])].append(s); P[key(s[1])].append(s)
    ends, added = [], []
    for s in W:                                   # capped ends
        k = _axis(s); n = math.dist(*s)
        if not k or not (T0 <= n <= T1): continue
        if boxes and _box_side(s, boxes): continue
        c = 1 if k == 'h' else 0                  # a "cap" lying on a longer wall face is part of that face
        lo, hi = min(s[0][1 - c], s[1][1 - c]), max(s[0][1 - c], s[1][1 - c])
        if any(t is not s and _axis(t) == k and abs(t[0][c] - s[0][c]) < AX and math.dist(*t) > n
               and min(t[0][1 - c], t[1][1 - c]) <= lo + 1 and max(t[0][1 - c], t[1][1 - c]) >= hi - 1 for t in W): continue
        dirs = []                                 # the faces leaving each end of the cap, per end
        for p in s:
            here = set()
            for t in P[key(p)]:
                if t is s or _axis(t) in (None, k) or math.dist(*t) < 30: continue
                q = t[1] if key(t[0]) == key(p) else t[0]
                here.add((round((q[0] - p[0]) / math.dist(p, q)), round((q[1] - p[1]) / math.dist(p, q))))
            dirs.append(here)
        both = dirs[0] & dirs[1]                  # one face at EACH end, running the same way (2026-11-10: two lines drawn over
        if len(both) == 1:                        # each other at one end counted as both faces -- a window jamb became a wall end)
            d = next(iter(both)); m = ((s[0][0] + s[1][0]) / 2, (s[0][1] + s[1][1]) / 2)
            ends.append((m, (-d[0], -d[1]), n, s))
    free = [p for p, L in P.items() if len(L) == 1]  # open ends: two free face ends side by side
    fset = set(free); used = set()
    for p in free:
        if p in used: continue
        s = P[p][0]; k = _axis(s)
        if not k: continue
        q = s[1] if key(s[0]) == p else s[0]
        u = (round((p[0] - q[0]) / math.dist(p, q)), round((p[1] - q[1]) / math.dist(p, q)))   # outward
        for o in fset:
            if o == p or o in used: continue
            t = P[o][0]
            if _axis(t) != k: continue
            if k == 'h': ok = abs(o[0] - p[0]) <= 5 and T0 <= abs(o[1] - p[1]) <= T1
            else: ok = abs(o[1] - p[1]) <= 5 and T0 <= abs(o[0] - p[0]) <= T1
            r = t[1] if key(t[0]) == o else t[0]
            if ok and (round((o[0] - r[0]) / math.dist(o, r)), round((o[1] - r[1]) / math.dist(o, r))) == u:
                used |= {p, o}; cap = (p, o); added.append(cap)
                ends.append((((p[0] + o[0]) / 2, (p[1] + o[1]) / 2), u, math.dist(p, o), None)); break
    return ends, added


def _crossed(a, b, t, V, H, *, past=rules.CROSS_PAST):
    """a wall runs across the line a-b between its ends: it goes through the band of the wall (thickness t) and out on
    both sides. Two wall ends facing each other with a wall between them are not the two sides of one opening
    (精工 新建墙体: a 3.7 m 'opening' from a wall stub ran across the dining room and through the wall behind it, cutting
    the room in two, 2026-11-10). V / H: the vertical / horizontal wall lines as (position, low, high), sorted by position"""
    hz = abs(a[1] - b[1]) < abs(a[0] - b[0]); k = 0 if hz else 1
    lo, hi = sorted((a[k], b[k])); c = a[1 - k]; L = V if hz else H; r = t / 2 + past
    for p, s0, s1 in L[bisect_right(L, (lo + rules.CROSS_END,)):bisect_left(L, (hi - rules.CROSS_END,))]:
        if s0 <= c - r and s1 >= c + r: return True
    return False


def _openings(W, ends, arcs):
    out, paired = [], set()
    cand = []; relax = set()
    V = sorted((s[0][0], min(s[0][1], s[1][1]), max(s[0][1], s[1][1])) for s in W if _axis(s) == 'v')
    H = sorted((s[0][1], min(s[0][0], s[1][0]), max(s[0][0], s[1][0])) for s in W if _axis(s) == 'h')
    def has_door_arc(a, b, distance):
        return any(abs(r-distance)<rules.DOOR_ARC_TOL
                   and min(math.dist((x,y),a),math.dist((x,y),b))<rules.DOOR_ARC_TOL
                   for x,y,r,*_ in arcs)

    for i, (m, u, t, cap) in enumerate(ends):
        for j, (m2, u2, t2, cap2) in enumerate(ends):
            if j <= i or (u2[0] != -u[0] or u2[1] != -u[1]): continue
            d = (m2[0] - m[0]) * u[0] + (m2[1] - m[1]) * u[1]
            off = abs((m2[0] - m[0]) * u[1] - (m2[1] - m[1]) * u[0])
            if rules.OPEN_FACING[0] <= d <= rules.OPEN_FACING[1] and off <= max(t, t2) / 2:
                b = (m2[0], m[1]) if u[1] == 0 else (m[0], m2[1])
                if _crossed(m, b, max(t,t2), V, H):
                    relax |= {i,j}  # Each end may open onto the intervening wall.
                    continue
                # No drawn end fixes the gap. A transverse face that crosses
                # both wall bands, beyond grid tolerance, contradicts the join.
                if (cap is None and cap2 is None and _crossed(m,b,max(t,t2),V,H,past=G+off)
                        and not has_door_arc(m,b,d)):
                    continue
                cand.append((d,i,j))
    for d, i, j in sorted(cand):
        if i in paired or j in paired: continue
        paired |= {i, j}; m, u = ends[i][0], ends[i][1]
        b = (ends[j][0][0], m[1]) if u[1] == 0 else (m[0], ends[j][0][1])   # keep the closure axis-aligned
        out.append((m, b, d, {'end_style': 'facing', 'drawn_jambs': sum(ends[k][3] is not None for k in (i,j))}))
    segs = [s for s in W if _axis(s)]
    for i, (m, u, t, drawn) in enumerate(ends):      # end facing a perpendicular wall face
        if i in paired: continue
        best = None; far = rules.OPEN_CROSSED_MAX if i in relax else rules.OPEN_CORNER[1]
        for s in segs:
            k = _axis(s)
            if (k == 'v' and u[0] == 0) or (k == 'h' and u[1] == 0): continue
            if k == 'v':
                d = (s[0][0] - m[0]) * u[0]
                if rules.OPEN_CORNER[0] <= d <= far and min(s[0][1], s[1][1]) - t / 2 <= m[1] <= max(s[0][1], s[1][1]) + t / 2:
                    if best is None or d < best[0]: best = (d, (s[0][0], m[1]), s)
            else:
                d = (s[0][1] - m[1]) * u[1]
                if rules.OPEN_CORNER[0] <= d <= far and min(s[0][0], s[1][0]) - t / 2 <= m[0] <= max(s[0][0], s[1][0]) + t / 2:
                    if best is None or d < best[0]: best = (d, (m[0], s[0][1]), s)
        if best:
            d,b,face = best
            # The far wall starts at one edge of the jamb, as opposed to
            # a virtual line hitting the middle of a continuous wall face.
            normal = 0 if u[1] else 1
            aligned = any(abs(abs(p[normal]-m[normal])-t/2)<=10 for p in face)
            out.append((m, b, d, {'end_style': 'corner', 'jamb_depth': round(t, 2),
                                  'drawn_jamb': bool(drawn), 'aligned_return': aligned}))
    res = []
    for a, b, d, evidence in out:
        door = has_door_arc(a,b,d)
        res.append({'a': a, 'b': b, 'width': round(d), 'kind': 'door' if door else 'opening', **evidence})
    return res


def _glazed(o, X, off=200):
    """glass runs along this opening (a wall gap filled by a window): it is not a way out, however wide (2026-11-14: three
    windows of a survey were entrance doors)"""
    a, b = o['a'], o['b']; ax = _axis((a, b))
    if not ax: return False
    k = 0 if ax == 'h' else 1; lo, hi = sorted((a[k], b[k])); c = a[1 - k]
    return any(_axis(s) == ax and abs(s[0][1 - k] - c) <= off and
               min(hi, max(s[0][k], s[1][k])) - max(lo, min(s[0][k], s[1][k])) >= 0.5 * (hi - lo) for s in X)


def _leads_outside(g, o, reach=900):
    """an opening with a room on one side and the outdoors (outside the flat: the common corridor is not drawn) right on
    the other: what an entrance door is. Sampled square to the opening at its middle (2026-10-28)"""
    a, b = o['a'], o['b']; L = math.dist(a, b) or 1
    m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2); nx, ny = -(b[1] - a[1]) / L, (b[0] - a[0]) / L
    sides = []
    for sgn in (1, -1):
        found = None; d = G
        while d <= reach and found is None:
            i, j = g.cell(m[0] + sgn * nx * d, m[1] + sgn * ny * d)
            if not (0 <= i < g.nx and 0 <= j < g.ny): found = 'out'
            elif not g.B[j * g.nx + i]:
                rid = g.lab[j * g.nx + i]
                found = 'out' if rid < 0 or g.outside[rid] else 'in'
            d += G
        sides.append(found)
    return sorted(sides, key=str) == ['in', 'out']


class _Grid:
    def __init__(self, win):
        self.x0, self.y0 = win[0], win[1]
        self.nx, self.ny = int((win[2] - win[0]) // G) + 1, int((win[3] - win[1]) // G) + 1
        self.B = bytearray(self.nx * self.ny)

    def cell(self, x, y): return int((x - self.x0) // G), int((y - self.y0) // G)

    def line(self, a, b):
        n = int(math.dist(a, b) / (G / 2)) + 1
        for k in range(n + 1):
            i, j = self.cell(a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
            if 0 <= i < self.nx and 0 <= j < self.ny: self.B[j * self.nx + i] = 1

    def label(self):
        """connected free regions: lab[cell] = region id; outside[id] = touches the window border"""
        nx, ny, B = self.nx, self.ny, self.B
        lab = [-1] * (nx * ny); size, outside = [], []
        for st in range(nx * ny):
            if B[st] or lab[st] >= 0: continue
            rid = len(size); lab[st] = rid; q = [st]; n = 0; out = False
            while q:
                c = q.pop(); n += 1
                i, j = c % nx, c // nx
                if i == 0 or j == 0 or i == nx - 1 or j == ny - 1: out = True
                for d in ((1 if i < nx - 1 else 0), (-1 if i > 0 else 0), (nx if j < ny - 1 else 0), (-nx if j > 0 else 0)):
                    if d and not B[c + d] and lab[c + d] < 0: lab[c + d] = rid; q.append(c + d)
            size.append(n); outside.append(out)
        self.lab, self.size, self.outside = lab, size, outside

    def cells(self, rid):
        nx = self.nx
        return {(c % nx, c // nx) for c, l in enumerate(self.lab) if l == rid}


def _unsupported_interior_corners(grid, openings):
    """Keep guessed corners for leak repair, not to cut off enclosed floor."""
    weak = [o for o in openings if o['kind']=='opening' and o.get('end_style')=='corner'
            and not any(o.get(name) for name in ('drawn_jamb','aligned_return','sliding'))]
    if not weak:
        return set()
    weak_ids = {id(o) for o in weak}
    for o in openings:
        if id(o) not in weak_ids:
            grid.line(o['a'],o['b'])
    grid.label()
    rejected = set()
    for o in weak:
        a,b = o['a'],o['b']
        x,y = (a[0]+b[0])/2,(a[1]+b[1])/2
        horizontal = abs(b[0]-a[0])>=abs(b[1]-a[1])
        regions = []
        for direction in (-1,1):
            offset = 2*G*direction
            i,j = grid.cell(x,y+offset) if horizontal else grid.cell(x+offset,y)
            if 0<=i<grid.nx and 0<=j<grid.ny:
                regions.append(grid.lab[j*grid.nx+i])
        if len(regions)==2 and regions[0]==regions[1]>=0 and not grid.outside[regions[0]]:
            rejected.add(id(o))
    return rejected


def _fill_holes(S):
    xs = [i for i, _ in S]; ys = [j for _, j in S]
    a0, a1, b0, b1 = min(xs) - 1, max(xs) + 1, min(ys) - 1, max(ys) + 1
    out = {(a0, b0)}; q = deque([(a0, b0)])
    while q:
        i, j = q.popleft()
        for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            a, b = i + di, j + dj
            if a0 <= a <= a1 and b0 <= b <= b1 and (a, b) not in out and (a, b) not in S: out.add((a, b)); q.append((a, b))
    return {(i, j) for i in range(a0, a1 + 1) for j in range(b0, b1 + 1) if (i, j) not in out}


def _outline(S):
    """outer boundary of a cell set as an orthogonal polygon (cell-corner coordinates, CCW)"""
    E = {}
    for i, j in S:
        if (i, j - 1) not in S: E[(i, j)] = (i + 1, j)
        if (i + 1, j) not in S: E[(i + 1, j)] = (i + 1, j + 1)
        if (i, j + 1) not in S: E[(i + 1, j + 1)] = (i, j + 1)
        if (i - 1, j) not in S: E[(i, j + 1)] = (i, j)
    # with holes filled there is one loop; start from the lowest-left corner
    start = min(E); poly = [start]; p = E[start]
    while p != start and len(poly) <= len(E): poly.append(p); p = E[p]
    out = []
    for k, p in enumerate(poly):                 # drop collinear points
        a, c = poly[k - 1], poly[(k + 1) % len(poly)]
        if (p[0] - a[0]) * (c[1] - p[1]) - (p[1] - a[1]) * (c[0] - p[0]) != 0: out.append(p)
    return out


def _split(g, S, seeds, maxlen=4500):
    """Open-plan spaces: one region holding several room names. Rays from the region's inside corners
    (wall ends and corners sticking into the space), shortest first, are kept when they separate names --
    the same way a designer puts the boundary at the narrowest opening. Returns the lines drawn (cells)."""
    S = set(S); cand = _rays(S, maxlen); cut = set(); kept = []

    def parts():
        """(number of separate groups of seeds, the cells of one path between the seeds of every group)"""
        left = set(seeds); groups = 0; links = set(seeds)      # a name standing on the line needs the full check too
        while left:
            st = left.pop(); groups += 1; came = {st: None}; q = deque([st]); found = set()
            while q and len(found) < len(left):
                c = q.popleft()
                for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    m = (c[0] + a, c[1] + b)
                    if m in came or m not in S or m in cut: continue
                    came[m] = c; q.append(m)
                    if m in left:
                        found.add(m)
                        while m is not None: links.add(m); m = came[m]
            left -= found
        return groups, links
    base, links = parts()
    for _, line, p, d, n in cand:
        if base == len(seeds): break
        new = set(line) - cut
        if links.isdisjoint(new): continue              # every path stays open: this line separates nothing
        cut |= new; k, now = parts()
        if k > base: base, links = k, now; kept.append((p, d, n))
        else: cut -= new; links = now if now.isdisjoint(new) else links
    return cut, kept


def _rays(S, maxlen, g=None):
    """cut candidates from a cell region's inside corners: rays along both walls of each reflex corner until they
    leave the region, at most maxlen mm; [(cells crossed, cells, corner, direction, steps)], shortest first"""
    g = g or G; poly = _outline(_fill_holes(S)); n = len(poly); cand = []
    for k, p in enumerate(poly):
        a, c = poly[k - 1], poly[(k + 1) % n]
        din = ((p[0] > a[0]) - (p[0] < a[0]), (p[1] > a[1]) - (p[1] < a[1]))
        dout = ((c[0] > p[0]) - (c[0] < p[0]), (c[1] > p[1]) - (c[1] < p[1]))
        if din[0] * dout[1] - din[1] * dout[0] >= 0: continue          # convex corner (CCW outline)
        for d in (din, (-dout[0], -dout[1])):
            # walk cells from the corner along d until leaving the region
            line, x, y = [], p[0], p[1]
            for step in range(1, 1 + int(maxlen // g)):
                cx, cy = x + d[0] * step, y + d[1] * step
                # the corner is a cell corner: the two cells on either side of the ray
                c1 = (cx - (1 if d[0] > 0 else 0) if d[0] else cx, cy - (1 if d[1] > 0 else 0) if d[1] else cy)
                c2 = (c1[0] - (1 if d[1] else 0), c1[1] - (1 if d[0] else 0))
                if c1 not in S and c2 not in S: break
                line += [c for c in (c1, c2) if c in S]
            else: continue
            if line: cand.append((len(line), line, p, d, step))
    cand.sort(key=lambda c: c[0])
    return cand


def zones(poly, cell=100, beams=()):
    """an open plan with no names -> functional zones (我判斷的, 2026-10-20): the same inside-corner rays as the
    named split, shortest first, kept while every piece stays >= rules.ZONE_MIN (m2, mm wide) -- the narrow points
    of an open space are where 客厅 / 餐厅 / 书房 / an open kitchen meet. Returns ([zone polys mm], [cut segments mm])."""
    xs = [p[0] for p in poly]; ys = [p[1] for p in poly]; x0, y0 = min(xs), min(ys)
    S = {(i, j) for i in range(int((max(xs) - x0) // cell) + 1) for j in range(int((max(ys) - y0) // cell) + 1)
         if _inside((x0 + (i + .5) * cell, y0 + (j + .5) * cell), poly)}
    amin, wmin = rules.ZONE_MIN; nmin = amin * 1e6 / cell ** 2

    def comps(cut):
        left = S - cut; out = []
        while left:
            st = left.pop(); comp = {st}; q = deque([st])
            while q:
                c = q.popleft()
                for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    m = (c[0] + a, c[1] + b)
                    if m in left: left.discard(m); comp.add(m); q.append(m)
            if len(comp) > 4: out.append(comp)          # crumbs along a cut do not count
        return out
    wide = lambda C: min(max(i for i, _ in C) - min(i for i, _ in C), max(j for _, j in C) - min(j for _, j in C)) + 1 >= wmin / cell
    rays = _rays(S, rules.ZONE_CUT_MAX, cell) if S else []
    corners = {r[2] for r in rays}
    paired = lambda p, d, k: any(abs(q[0] - p[0] - d[0] * k) + abs(q[1] - p[1] - d[1] * k) <= 3 for q in corners if q != p)
    # wall end to wall end (an opening) first; a ray from one corner only across a narrow passage
    cand = [(set(line), ((x0 + p[0] * cell, y0 + p[1] * cell), (x0 + (p[0] + d[0] * k) * cell, y0 + (p[1] + d[1] * k) * cell)))
            for _, line, p, d, k in rays if paired(p, d, k) or k * cell <= rules.ZONE_RAY_FREE]
    for a, b in beams:                            # a beam across the space is where a designer ends a zone (LH 梁)
        if not _axis((a, b)) or math.dist(a, b) < wmin: continue
        m = int(math.dist(a, b) // (cell / 2)) + 1
        L = {(int(((a[0] + (b[0] - a[0]) * t / m) - x0) // cell) + di, int(((a[1] + (b[1] - a[1]) * t / m) - y0) // cell) + dj)
             for t in range(m + 1) for di, dj in ((0, 0), (1, 0) if a[0] == b[0] else (0, 1))}
        L &= S                                    # only the part inside this space: a beam running on must not cut the next room
        if not L: continue
        if a[0] == b[0]: j0, j1 = min(j for _, j in L), max(j for _, j in L); seg = ((a[0], y0 + j0 * cell), (a[0], y0 + (j1 + 1) * cell))
        else: i0, i1 = min(i for i, _ in L), max(i for i, _ in L); seg = ((x0 + i0 * cell, a[1]), (x0 + (i1 + 1) * cell, a[1]))
        cand.append((L, seg))
    cut, segs, n = set(), [], 1

    def tryc(new, seg):
        nonlocal cut, n
        new = new - cut
        if not new: return
        P = comps(cut | new)
        if len(P) > n and all(len(C) >= nmin and wide(C) for C in P):
            cut |= new; n = len(P); segs.append(seg)
    for _ in range(3):                            # a cut can only separate once an earlier one is in: a few passes
        k = n
        for new, seg in sorted(cand, key=lambda c: len(c[0])): tryc(new, seg)
        if n == k: break
    # (2026-10-27) deleted: halving a long open space with no narrow point into 客厅 + 餐厅. The user's drawings (112, 图纸Y)
    # draw the living-dining as one 客餐厅; the exam got better without it.
    if n == 1: return [poly], []
    return [[(x0 + i * cell, y0 + j * cell) for i, j in _outline(_fill_holes(C))] for C in comps(cut)], segs


def _dpoly(p, poly):
    """distance from a point to a polygon (0 inside)"""
    if _inside(p, poly): return 0.0
    best = 1e18
    for a, b in zip(poly, poly[1:] + poly[:1]):
        dx, dy = b[0] - a[0], b[1] - a[1]; L = dx * dx + dy * dy
        t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L)) if L else 0.0
        best = min(best, math.dist(p, (a[0] + t * dx, a[1] + t * dy)))
    return best


BEAM, KITCHEN = layers.BEAM, layers.KITCHEN


def _flues(E, inw):
    """A structural box with one diagonal is a flue; furniture / ceiling symbols are not.
    Deduplicate the two diagonal directions before deciding: copied lines must not toggle X into /.
    """
    E = [e for e in E if KITCHEN.search(e.layer) or not (FURN.search(e.layer) or CEIL.search(e.layer))]
    lo, hi = rules.FLUE_SIDE
    ax = [s for e in E for s in e.segs if _axis(s) and math.dist(*s) >= lo * 0.9]
    near = lambda p, q: abs(p[0] - q[0]) + abs(p[1] - q[1]) < 30
    groups = []
    for e in E:
        for a, b in e.segs:
            dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
            if _axis((a, b)) or not (lo <= dx <= hi and lo <= dy <= hi) or not inw(a): continue
            corners = (a, b, (a[0], b[1]), (b[0], a[1]))
            if sum(any(near(p, q) for seg in ax for q in seg) for p in corners) < 4: continue
            m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            g = next((g for g in groups if math.dist(m, g[0]) < 50), None)
            if g is None:
                g = (m, set()); groups.append(g)
            g[1].add(1 if (b[0] - a[0]) * (b[1] - a[1]) > 0 else -1)
    return [m for m, directions in groups if len(directions) == 1]


def evidence(E, win):
    """what a survey marks for wet rooms (2026-10-20): drain stacks (circles of rules.RISER_R), kitchen marks (烟道 /
    燃气 texts, a 烟道 layer) and shafts drawn as a box with both diagonals (电梯井 / 管井) -- {'risers', 'kitchen', 'diag'}"""
    inw = lambda p: win is None or (win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3])
    r0, r1 = rules.RISER_R
    ris = [(x, y) for e in E if not CEIL.search(e.layer) for x, y, r in e.circles if r0 <= r <= r1 and inw((x, y))]   # downlights are the same size (2026-10-27)
    kit = [e.pts[0] for e in E if e.pts and inw(e.pts[0]) and ((e.text and KITCHEN.search(e.text)) or KITCHEN.search(e.layer))]
    diag = [s for e in E for s in e.segs if inw(s[0]) and not _axis(s) and math.dist(*s) > rules.DIAG_MIN]
    kit += _flues(E, inw)
    # fixtures, often blocks (2026-10-27): a hob = 2-4 rings in a row -> kitchen; a toilet bowl (ellipse) -> wet room
    h0, h1 = rules.HOB_RING_R
    rings = [(x, y, r) for e in E if not CEIL.search(e.layer) for x, y, r in e.circles if h0 <= r <= h1 and inw((x, y))]
    for i, (x, y, r) in enumerate(rings):
        if any(j != i and abs(r - q[2]) < 40 and 180 <= math.dist((x, y), q[:2]) <= 550 for j, q in enumerate(rings)): kit.append((x, y))
    for e in E:
        if e.typ == 'ELLIPSE' and e.pts and inw(e.pts[0]) and not CEIL.search(e.layer):       # ceiling lamps are ellipses too
            xs = [p[0] for p in e.pts]; ys = [p[1] for p in e.pts]; L, S = max(max(xs) - min(xs), max(ys) - min(ys)), min(max(xs) - min(xs), max(ys) - min(ys))
            if 300 <= L <= 650 and 200 <= S <= 480: ris.append(((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2))
    beams = [s for e in E if BEAM.search(e.layer) for s in e.segs if inw(s[0]) and inw(s[1])]
    wc = symbols.wc_evidence(E, win)
    return {'risers': ris, 'kitchen': kit, 'diag': diag, 'beams': beams, 'bath': [r['centre'] for r in wc], 'fixture_sources': wc}


def _open(S, r=8):
    """drop parts narrower than 2r+1 cells (wall bodies reached through an open wall end, slivers);
    square erosion then dilation, so square room corners survive; keeps the largest piece"""
    xs = [i for i, _ in S]; ys = [j for _, j in S]; i0, j0 = min(xs), min(ys)
    w, h = max(xs) - i0 + 1, max(ys) - j0 + 1
    M = bytearray(w * h)
    for i, j in S: M[(j - j0) * w + i - i0] = 1

    def erode(A, horiz):
        out = bytearray(w * h)
        lines = range(h) if horiz else range(w)
        for L in lines:
            idx = [L * w + k for k in range(w)] if horiz else [k * w + L for k in range(h)]
            run = 0; vals = [A[c] for c in idx]; n = len(vals)
            left = [0] * n; right = [0] * n
            for k in range(n): run = run + 1 if vals[k] else 0; left[k] = run
            run = 0
            for k in range(n - 1, -1, -1): run = run + 1 if vals[k] else 0; right[k] = run
            for k in range(n):
                if left[k] > r and right[k] > r: out[idx[k]] = 1
        return out

    def dilate(A, horiz):
        out = bytearray(w * h)
        lines = range(h) if horiz else range(w)
        for L in lines:
            idx = [L * w + k for k in range(w)] if horiz else [k * w + L for k in range(h)]
            last = -10 ** 9
            for k, c in enumerate(idx):
                if A[c]: last = k
                if k - last <= r: out[c] = 1
            last = 10 ** 9
            for k in range(len(idx) - 1, -1, -1):
                if A[idx[k]]: last = k
                if last - k <= r: out[idx[k]] = 1
        return out
    O = dilate(dilate(erode(erode(M, True), False), True), False)
    T = {(i0 + c % w, j0 + c // w) for c in range(w * h) if O[c] and M[c]}
    if not T: return S
    best, left = set(), set(T)
    while left:
        st = left.pop(); comp = {st}; q = deque([st])
        while q:
            c = q.popleft()
            for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                m = (c[0] + a, c[1] + b)
                if m in left: left.discard(m); comp.add(m); q.append(m)
        if len(comp) > len(best): best = comp
    return best


def _clean(poly, tol=50):
    """merge coordinates closer than tol (snapping jitter), drop repeated and collinear points"""
    for k in ((0, 1) if tol else ()):
        vals = sorted({p[k] for p in poly}); groups = []
        for v in vals:
            if groups and v - groups[-1][-1] < tol: groups[-1].append(v)
            else: groups.append([v])
        rep = {v: max(g, key=lambda u: sum(1 for p in poly if p[k] == u)) for g in groups for v in g}
        poly = [(rep[p[0]], p[1]) if k == 0 else (p[0], rep[p[1]]) for p in poly]
    out = []
    for p in poly:
        if not out or p != out[-1]: out.append(p)
    if len(out) > 1 and out[0] == out[-1]: out.pop()
    changed = True
    while changed and len(out) > 3:
        changed = False
        for k in range(len(out)):
            a, p, c = out[k - 1], out[k], out[(k + 1) % len(out)]
            if (p[0] - a[0]) * (c[1] - p[1]) - (p[1] - a[1]) * (c[0] - p[0]) == 0:
                out.pop(k); changed = True; break
    return out


class _Faces:
    """the real lines a room outline may lie on: wall faces, caps, barriers (windows), opening closures
    (wall centre line across a door) and open-plan split lines, indexed by axis for edge snapping"""
    def __init__(self, segs):
        self.h, self.v = [], []
        for a, b in segs:
            k = _axis((a, b))
            if k == 'h': self.h.append(((a[1] + b[1]) / 2, min(a[0], b[0]), max(a[0], b[0])))
            elif k == 'v': self.v.append(((a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1])))
        self.h.sort(); self.v.sort(); self.hk = [l[0] for l in self.h]; self.vk = [l[0] for l in self.v]

    def snap(self, horiz, c, lo, hi, tol=2.6 * G, minov=None):
        """coordinate of the nearest parallel line within tol that runs alongside [lo, hi]
        (overlaps it by a cell or half its length; minov=-d: passes within d of it); None when there is none"""
        L, K = (self.h, self.hk) if horiz else (self.v, self.vk)
        need = min(G, (hi - lo) / 2) - 1 if minov is None else minov
        best = None
        for k in range(bisect_left(K, c - tol), bisect_right(K, c + tol)):
            v, a, b = L[k]
            if min(hi, b) - max(lo, a) < need: continue
            if best is None or abs(v - c) < abs(best - c) - 0.01: best = v
        return best

    def end(self, horiz, c, lo, hi, tol=2.6 * G):
        """no parallel line: an open wall end. The edge then closes the end, so take the end coordinate
        of a perpendicular face that stops at one of the edge's two ends"""
        L, K = (self.v, self.vk) if horiz else (self.h, self.hk)
        best = None
        for e in (lo, hi):
            for k in range(bisect_left(K, e - tol), bisect_right(K, e + tol)):
                for v in L[k][1:]:
                    if abs(v - c) <= tol and (best is None or abs(v - c) < abs(best - c)): best = v
        return best


def _poly_mm(cp, g, F, miss=None):
    """cell outline -> drawing outline. Every edge takes its coordinate exactly from a real line (F), so
    the frame lies on the wall inner face / door closure (2026-10-18: the 20 mm raster left steps and
    10-30 mm offsets). Vertices are rebuilt from neighbouring edges, so the outline stays orthogonal."""
    pts = [(g.x0 + i * G, g.y0 + j * G) for i, j in cp]
    n = len(pts); co = []
    for k in range(n):                            # edge k: pts[k] -> pts[k+1]
        a, b = pts[k], pts[(k + 1) % n]; h = abs(a[1] - b[1]) < 1e-6
        c, lo, hi = (a[1], min(a[0], b[0]), max(a[0], b[0])) if h else (a[0], min(a[1], b[1]), max(a[1], b[1]))
        v = F.snap(h, c, lo, hi)
        if v is None: v = F.end(h, c, lo, hi)
        co.append((h, c if v is None else v, v is None, (a, b)))
    out = []
    for k in range(n):                            # vertex k+1 = end of edge k = start of edge k+1
        (h1, c1, *_), (h2, c2, *_) = co[k], co[(k + 1) % n]
        out.append((c2, c1) if h1 else (c1, c2))
    if miss is not None:                          # unsnapped edges that still have a length (raster steps collapse)
        for k in range(n):
            if co[k][2] and math.dist(out[k - 1], out[k]) > 1: miss.append(co[k][3])
    return _clean(out, tol=0)


def _area_perim(poly):
    a = sum(poly[k - 1][0] * p[1] - p[0] * poly[k - 1][1] for k, p in enumerate(poly)) / 2
    return abs(a) / 1e6, sum(math.dist(poly[k - 1], p) for k, p in enumerate(poly)) / 1000


def _thin(S, r=12):
    """True when no cell is r cells away from the outside (wall bodies, gaps)"""
    d = {c: 0 for c in S if any((c[0] + a, c[1] + b) not in S for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)))}
    q = deque(d)
    while q:
        c = q.popleft()
        for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            n = (c[0] + a, c[1] + b)
            if n in S and n not in d:
                d[n] = d[c] + 1
                if d[n] >= r: return False
                q.append(n)
    return True


BARRIER = layers.BARRIER


def _debug(path, g, groups, ends, ops, step=2):
    """small picture for finding leaks: walls black, outside light grey, named rooms tinted,
    other enclosed regions yellow, openings blue, wall ends red"""
    import subprocess
    nx, ny = g.nx // step, g.ny // step
    px = bytearray(b'\xff' * (nx * ny * 3))
    tint = {rid: ((70 * k) % 200 + 40, (130 * k) % 200 + 40, 230) for k, rid in enumerate(groups)}
    for j in range(ny):
        for i in range(nx):
            c = (j * step) * g.nx + i * step; o = ((ny - 1 - j) * nx + i) * 3
            if g.B[c]: px[o:o + 3] = b'\x00\x00\x00'
            elif g.outside[g.lab[c]]: px[o:o + 3] = b'\xe8\xe8\xe8'
            elif g.lab[c] in tint: px[o:o + 3] = bytes(tint[g.lab[c]])
            else: px[o:o + 3] = b'\xff\xe0\x40'
    def dot(x, y, col, r=2):
        i, j = int((x - g.x0) / G / step), int((y - g.y0) / G / step)
        for a in range(-r, r + 1):
            for b in range(-r, r + 1):
                if 0 <= i + a < nx and 0 <= j + b < ny: o = ((ny - 1 - j - b) * nx + i + a) * 3; px[o:o + 3] = bytes(col)
    for o in ops:
        for k in range(11): dot(o['a'][0] + (o['b'][0] - o['a'][0]) * k / 10, o['a'][1] + (o['b'][1] - o['a'][1]) * k / 10, (0, 90, 255), 1)
    for m, *_ in ends: dot(m[0], m[1], (230, 0, 0))
    ppm = path.rsplit('.', 1)[0] + '.ppm'
    open(ppm, 'wb').write(b'P6 %d %d 255\n' % (nx, ny) + bytes(px))
    subprocess.run(['sips', '-s', 'format', 'png', ppm, '--out', path], capture_output=True)


def clean_name(t):
    """a room-name text without spaces, MTEXT codes and a trailing English name: '主 卧 Master Bedroom' -> '主卧'
    (国瑞府 writes every name in Chinese + English; 2026-10-27 they were all dropped as too long)"""
    t = re.sub(r'\\P|{[^}]*}', '', t or '')
    if re.search(r'[\u4e00-\u9fff]', t): t = re.sub(r'(?<=[\u4e00-\u9fff\d])\s*[A-Za-z][A-Za-z\s&\'.-]*$', '', t.strip())
    return re.sub(r'\s', '', t)


_AREA = r'(?:建筑|建築|使用|套内|套內)?(?:面[积積]|周[长長]|[SCLAP])?[:：=≈]?[\d.,]+(?:m²|㎡|m2|M2|平方米|平米|m|M|米)?[/／,，;；]?'
AREA_LINE = re.compile('^(?:' + _AREA + '){1,3}$')     # one line of a room label that is its area / perimeter (spaces taken out): 面积8.23m², S:15.0C:16.2, 34.5㎡


def _is_name(t):
    """t (cleaned): a room name -- a room word, not a furniture / drawing word, no number but a trailing 1-2 digits (书房2 is
    a name, 2.800 is not: 2026-10-20 numbered names were dropped downstream), at most 8 characters"""
    return bool(t) and bool(ROOM_WORDS.search(t)) and not NOT_ROOM.search(t) and not re.search(r'\d', re.sub(r'(?<=\D)\d{1,2}$', '', t)) and len(t) <= 8


def room_name(text):
    """the room name a text holds, or None. The whole text ('主 卧 Master Bedroom', '电梯 / 门厅' on two lines), or its first
    line when every other line is the room's area or perimeter: 图纸Y writes '卧室 / 面积8.23m² / 周长11.48m' as one text,
    and such a drawing read as having no names at all -- every room was guessed (2026-11-10)"""
    t = clean_name(text)
    if _is_name(t): return t
    L = [l.strip() for l in re.split(r'\n|\\P| / ', text or '') if l.strip()]
    if len(L) >= 2 and all(AREA_LINE.match(re.sub(r'\s', '', l)) for l in L[1:]):
        t = clean_name(L[0])
        if _is_name(t): return t
    return None


def room_names(E, win):
    """room-name texts inside win -> [(name, seed = middle of the text)]"""
    names = []
    for e in E:
        if not e.text: continue
        t = room_name(e.text)
        if t:
            x, y = e.pts[0]
            if win[0] < x < win[2] and win[1] < y < win[3]:
                names.append((t, getattr(e, 'mid', None) or (x + len(t) * e.h * 0.5, y + e.h * 0.5)))   # mid: DXF texts (dxf._text_mid); a dump has only the start point
    return names


def _axes(E, layers, win, min_len=rules.AXIS_RUN_MIN):
    """long wall lines by position (as cad.py align): {x: length} for vertical, {y: length} for horizontal"""
    vx, hy = defaultdict(float), defaultdict(float)
    S = {tuple((round(x), round(y)) for x, y in _norm(s)) for e in E if e.layer in layers for s in e.segs}   # a base pasted twice counts once
    for (x0, y0), (x1, y1) in S:
        if not (win[0] <= x0 <= win[2] and win[1] <= y0 <= win[3]): continue
        if abs(x0 - x1) < 1 and abs(y0 - y1) > min_len: vx[round(x0)] += abs(y0 - y1)
        elif abs(y0 - y1) < 1 and abs(x0 - x1) > min_len: hy[round(y0)] += abs(x0 - x1)
    return vx, hy


def borrow_names(E, win, layers=None, min_match=0.6):
    """Sheets with no room names (original structure, ceiling, lighting...) sharing the base of a named
    sheet: find that sheet by wall alignment and move its names over. The offset is the one that lines up the
    most wall length (cad.py align); it is only used when >= min_match of this sheet's long wall lines
    land on the other sheet's (dy found the same way). Returns {'names', 'from_win', 'dx', 'dy', 'match'} or None."""
    layers = layers or wall_layers(E, win)[0]
    ax, ay = _axes(E, layers, win)
    tot = sum(ax.values()) + sum(ay.values())
    if not tot: return None
    allx, ally = _axes(E, layers, (-1e18, -1e18, 1e18, 1e18))
    cand = defaultdict(float)                     # dx -> vertical wall length lined up
    for a, la in ax.items():
        for b, lb in allx.items():
            if abs(b - a) > rules.AXIS_GAP_MIN: cand[b - a] += min(la, lb)
    seen, found = set(), []
    for dx, _ in sorted(cand.items(), key=lambda kv: (-round(kv[1], -3), abs(kv[0])))[:40]:   # best lined up, nearest sheet first
        src = (win[0] + dx - 3000, win[1] - 3000, win[2] + dx + 3000, win[3] + 3000)   # the plan may sit a little elsewhere in its frame
        bx, by = _axes(E, layers, src)
        dys = defaultdict(float)
        for a, la in ay.items():
            for b, lb in by.items(): dys[b - a] += min(la, lb)
        dy = max(dys, key=dys.get) if dys else 0
        if (round(dx / 500), round(dy / 500)) in seen: continue
        seen.add((round(dx / 500), round(dy / 500)))
        m = sum(min(l, bx.get(x + dx, 0)) for x, l in ax.items()) + sum(min(l, by.get(y + dy, 0)) for y, l in ay.items())
        if m / tot < min_match: continue
        nm = room_names(E, (win[0] + dx, win[1] + dy, win[2] + dx, win[3] + dy))
        if not nm: continue
        found.append({'names': [(t, (x - dx, y - dy)) for t, (x, y) in nm], 'from_win': [round(v) for v in (win[0] + dx, win[1] + dy, win[2] + dx, win[3] + dy)],
                      'dx': -dx, 'dy': -dy, 'match': round(m / tot, 2)})
    if not found: return None
    most = max(len(f['names']) for f in found)    # a sheet with a stray name or two is not a source
    return min((f for f in found if len(f['names']) >= most / 2), key=lambda f: (-len(f['names']), -f['match'], abs(f['dx'])))   # most names, then best match, then nearest


def shared(W, R, tol=2):
    """the wall lines of W that also lie on a wall line of R (R already moved onto W's sheet).
    Ceiling outlines on a ceiling / lighting sheet drawn on the wall layer are not on the plan sheet's walls."""
    F = _Faces(R); out = []
    for s in W:
        k = _axis(s)
        if not k: out.append(s); continue            # slanted / curved walls are kept
        h = k == 'h'; c, lo, hi = (s[0][1], min(s[0][0], s[1][0]), max(s[0][0], s[1][0])) if h else (s[0][0], min(s[0][1], s[1][1]), max(s[0][1], s[1][1]))
        if F.snap(h, c, lo, hi, tol=tol, minov=0.8 * (hi - lo)) is not None: out.append(s)
    return out


def _sliding_rails(E, W, win):
    """Full door-frame rails with at least two stacked panels, supported at both wall ends.
    A swing leaf or two loose auxiliary lines are insufficient evidence (我判斷的).
    """
    def distance(p, a, b):
        dx, dy = b[0] - a[0], b[1] - a[1]; ll = dx * dx + dy * dy
        t = max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll)) if ll else 0
        return math.dist(p, (a[0] + t * dx, a[1] + t * dy))

    by = [[], []]; out = []; tol = rules.CELL_JOIN
    for e in E:
        if not re.search('门|門|door', e.layer, re.I): continue
        for a, b in e.segs:
            axis = _axis((a, b))
            if not axis or not all(win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3] for p in (a, b)): continue
            hv = 0 if axis == 'h' else 1
            by[hv].append((min(a[hv], b[hv]), max(a[hv], b[hv]), (a[1-hv] + b[1-hv]) / 2))
    for hv, segments in enumerate(by):
        candidates = []
        for i, (lo, hi, c) in enumerate(segments):
            length = hi - lo
            if not rules.OPEN_FACING[0] <= length <= rules.OPEN_FACING[1]: continue
            for start, end, d in segments[i+1:]:
                gap = abs(c - d)
                if abs(lo - start) > tol or abs(hi - end) > tol: continue
                if not rules.SLIDING_FRAME_GAP_MIN <= gap <= rules.WALL_T[1]: continue
                f0, f1 = rules.SLIDING_PANEL_FRAC
                tracks = {round(v, 1) for a, b, v in segments if min(c, d) < v < max(c, d)
                          and f0 * length <= b-a <= f1 * length
                          and (abs(a-lo) <= tol or abs(b-hi) <= tol)}
                if len(tracks) < rules.SLIDING_PANEL_RAILS: continue
                mid = (c + d) / 2
                a = (lo, mid) if hv == 0 else (mid, lo)
                b = (hi, mid) if hv == 0 else (mid, hi)
                if all(any(distance(p, u, v) <= gap / 2 + G for u, v in W) for p in (a, b)):
                    candidates.append((length, gap, a, b))
        for length, gap, a, b in sorted(candidates, reverse=True):
            same = any(_axis((u, v)) == ('h' if hv == 0 else 'v')
                       and abs(u[1-hv] - a[1-hv]) <= rules.WALL_T[1] / 2
                       and min(v[hv], b[hv]) - max(u[hv], a[hv]) >= 0.8 * length for u, v in out)
            if not same: out.append((a, b))
    return out


def read(dump, win=None, wall_layers_=None, close=(), extra_layers=None, debug=None, names=None, ref_walls=None, labels=None, ref_verified=False, *, opening_filter=None, block=()):
    """labels: the designer's area labels (shapes.area_labels) in this sheet's coordinates; None = read them from the window.
    When there are some, open-plan cuts are moved to fit them (P['recognition_notes'] says which).
    names: [(name, (x, y))] seeds to use instead of this sheet's texts (borrow_names).
    ref_walls: wall segments of the plan sheet, moved onto this sheet: only wall lines lying on them count
    (ceiling / lighting sheets). ref_verified means a titled plan shares >=80% structural walls;
    otherwise ignored when it would drop more than half the walls (a different base).
    opening_filter: optional validation against additional drawing evidence before closing room boundaries.
    block: segments that only stop the room flood (a solid fill's outline): never a face for a room edge to snap to.
    """
    E = dump if isinstance(dump, list) else cad.load(dump)      # a path, or entities already loaded (model.py)
    if extra_layers is None: extra_layers = sorted({e.layer for e in E if BARRIER.search(e.layer) and 'lian' not in e.layer and '帘' not in e.layer})
    layers, score = (list(wall_layers_), {}) if wall_layers_ else wall_layers(E, win)
    drawn_with = _furniture_runs([e for e in E if win is None or (e.pts and win[0] <= e.pts[0][0] <= win[2] and win[1] <= e.pts[0][1] <= win[3])])
    W = [_norm(s) for e in E if e.layer in layers and id(e) not in drawn_with for s in e.segs]
    leaves = {id(e) for e in E if e.layer in layers and e.typ == 'LWPOLYLINE' and _panel_edges([e])}
    if leaves:                                    # sliding door leaves drawn on the wall layer (国瑞府 厨房): their gap read as a doorway and cut the kitchen (2026-10-28)
        W = [_norm(s) for e in E if e.layer in layers and id(e) not in drawn_with and id(e) not in leaves for s in e.segs]
    inferred_wall_layer = bool(layers) and not any(WALL_NAME.search(l) for l in layers)
    if inferred_wall_layer: W = _wall_skeleton(W)
    weak = [_norm(s) for e in E if layers and e.layer not in layers and layers_.ELEVATION.search(e.layer) for s in e.segs if _axis(s)]
    if weak: W += _bridges(W, weak)               # walls drawn on an elevation layer (精工 餐厅, 2026-10-28)
    X = [s for e in E if e.layer in extra_layers for s in e.segs]
    # rounded railing / glass corners are ARCs: without them a terrace edged by curved railings leaks out (新块 露台, 2026-10-28)
    X += [s for e in E if e.layer in extra_layers for a in e.arcs for s in _arc_segs(a)]
    if win is None:
        xs = [p[0] for s in W for p in s]; ys = [p[1] for s in W for p in s]
        win = (min(xs) - 600, min(ys) - 600, max(xs) + 600, max(ys) + 600)
    W = [s for s in W if all(win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3] for p in s)]
    U = list({tuple((round(x, 1), round(y, 1)) for x, y in s): s for s in W}.values())
    if len(U) < 0.7 * len(W): W = U               # the base pasted twice (seen 2026-10-18) doubles every end; a few stray copies are left alone
    if ref_walls:
        K = shared(W, [tuple(map(tuple, r)) for r in ref_walls])
        if ref_verified or len(K) >= 0.5 * len(W): W = K
    sliding_rails = _sliding_rails(E, W, win)
    X += sliding_rails
    panels = _panel_edges([e for e in E if e.layer in layers])
    other = [_norm(s) for e in E if e.layer not in layers and e.typ in ('LINE', 'LWPOLYLINE') and e.handle != '-'
             and not (e.typ == 'LWPOLYLINE' and _panel_edges([e])) for s in e.segs   # the leaves of a sliding door stand side by side like glass lines
             if all(win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3] for p in s)]
    frame_caps = [s for e in E if e.layer in layers and e.typ in ('LINE','LWPOLYLINE','POLYLINE')
                  and id(e) not in leaves and id(e) not in drawn_with and not e.arcs for s in e.segs
                  if all(win[0]<=p[0]<=win[2] and win[1]<=p[1]<=win[3] for p in s)] if other and inferred_wall_layer else ()
    frames = _window_frames([s for s in W if s not in panels], other, cap_lines=frame_caps)
    inferred_windows = [((lo, (c0 + c1) / 2), (hi, (c0 + c1) / 2)) if ax == 'h' else (((c0 + c1) / 2, lo), ((c0 + c1) / 2, hi)) for ax, c0, c1, lo, hi in frames]
    X += inferred_windows
    close = list(close) + [s for e in E if ZONE.match(e.layer) for s in e.segs
                           if all(win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3] for p in s)]
    arcs = [a for e in E for a in e.arcs]
    ends, caps = _ends(W, _diag_boxes(E, win))
    ops = _openings(W, ends, arcs)
    for a, b in sliding_rails:
        mid = tuple((a[k] + b[k]) / 2 for k in (0, 1))
        found = next((o for o in ops if _axis((o['a'], o['b'])) == _axis((a, b))
                      and math.dist(mid, tuple((o['a'][k] + o['b'][k]) / 2 for k in (0, 1))) < rules.DOOR_ARC_TOL), None)
        if found is None:
            found = {'a': a, 'b': b, 'width': round(math.dist(a, b)), 'kind': 'opening'}
            ops.append(found)
        found['sliding'] = True
    # An apparent gap proven to be solid is not an unexplained wall end.
    paired = {tuple(round(v) for v in o[k]) for o in ops for k in ('a', 'b')}
    if opening_filter is not None:
        ops = opening_filter(ops, W)
    g = _Grid(win)
    for s in W + X + caps + list(close) + _frame_jambs(frames) + list(block): g.line(*s)
    for e in E:                                   # curved walls
        if e.layer in layers:
            for x, y, r, a0, a1 in e.arcs:
                if a1 < a0: a1 += 2 * math.pi
                n = max(2, int(r * (a1 - a0) / G))
                pts = [(x + r * math.cos(a0 + (a1 - a0) * k / n), y + r * math.sin(a0 + (a1 - a0) * k / n)) for k in range(n + 1)]
                for a, b in zip(pts, pts[1:]): g.line(a, b)
    rejected = _unsupported_interior_corners(g,ops)
    ops = [o for o in ops if id(o) not in rejected]
    for o in ops:
        g.line(o['a'],o['b'])
    base = W + X + caps + _frame_jambs(frames) + [tuple(map(tuple, c)) for c in close] + [(tuple(o['a']), tuple(o['b'])) for o in ops]
    F0 = _Faces(base); split_mm = []; miss = []
    if names is None: names = room_names(E, win)
    g.label(); problems = []
    for o in ops: o['outside'] = _leads_outside(g, o) and not _glazed(o, X)
    groups = defaultdict(list)                    # region id -> [(name, seed)]
    for t, (x, y) in names:
        c = g.cell(x, y)
        for di, dj in ((0, 0), (0, -3), (0, 3), (-3, 0), (3, 0), (0, -6), (0, 6)):   # text sitting on a line
            cc = (c[0] + di, c[1] + dj)
            if 0 <= cc[0] < g.nx and 0 <= cc[1] < g.ny and not g.B[cc[1] * g.nx + cc[0]]: c = cc; break
        rid = g.lab[c[1] * g.nx + c[0]]
        if rid < 0: continue
        if g.outside[rid]: problems.append(f'LEAK {t}: its region reaches outside the plan -- an opening is not closed (see unpaired wall ends)'); continue
        groups[rid].append((t, (x, y)))
    rooms, splits = [], []
    for rid, L in groups.items():
        cells = g.cells(rid); parts = [(cells, L)]
        if len(L) > 1:
            seeds = {}
            for t, (x, y) in L:
                c = g.cell(x, y)
                c = min(cells, key=lambda q: abs(q[0] - c[0]) + abs(q[1] - c[1])) if c not in cells else c
                seeds[c] = (t, (x, y))
            cut, kept = _split(g, cells, list(seeds))
            for (pi, pj), d, n in kept:               # split line: from the wall corner, on that corner's face
                cx, cy = g.x0 + pi * G, g.y0 + pj * G; ex, ey = cx + d[0] * n * G, cy + d[1] * n * G
                if d[1] == 0:
                    y = F0.snap(True, cy, cx, cx, minov=-G); y = cy if y is None else y
                    x = F0.snap(False, ex, y, y, minov=-G); x = ex if x is None else x; seg = ((cx, y), (x, y))
                else:
                    x = F0.snap(False, cx, cy, cy, minov=-G); x = cx if x is None else x
                    y = F0.snap(True, ey, x, x, minov=-G); y = ey if y is None else y; seg = ((x, cy), (x, y))
                split_mm.append(seg); splits.append([[round(v) for v in seg[0]], [round(v) for v in seg[1]]])
            rest = cells - cut; parts = []
            for c, tl in seeds.items():
                if c not in rest or any(c in P for P, _ in parts): continue
                seen = {c}; q = deque([c])
                while q:
                    u = q.popleft()
                    for a2, b2 in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        m = (u[0] + a2, u[1] + b2)
                        if m in rest and m not in seen: seen.add(m); q.append(m)
                parts.append((seen, [seeds[k] for k in seeds if k in seen]))
            free = (cut & cells) - set().union(*[P for P, _ in parts]) if parts else set()
            while free:                           # give the cut cells back to the side they touch
                moved = set()
                for c in free:
                    for P, _ in parts:
                        if any((c[0] + a2, c[1] + b2) in P for a2, b2 in ((1, 0), (-1, 0), (0, 1), (0, -1))):
                            P.add(c); moved.add(c); break
                if not moved: break
                free -= moved
            if any(len(Lp) > 1 for _, Lp in parts):
                problems.append('MERGED ' + ' / '.join('+'.join(t for t, _ in Lp) for _, Lp in parts if len(Lp) > 1) + ': no short split line found, add one with close=')
            problems.append(f'SPLIT {"+".join(t for t, _ in L)}: open-plan boundaries chosen automatically ({len(kept)} lines, see splits) -- my judgement, say so')
        for P, Lp in parts:
            m0 = len(miss); poly = _poly_mm(_outline(_fill_holes(_open(P))), g, _Faces(base + split_mm), miss); a, p = _area_perim(poly)
            for e in miss[m0:]: problems.append(f'OFFWALL {Lp[0][0]}: frame edge {[round(v) for v in e[0]]}-{[round(v) for v in e[1]]} has no wall face / closure within {2.6 * G:.0f} mm -- kept on the raster')
            rooms.append({'name': Lp[0][0], 'names': [t for t, _ in Lp], 'seed': [round(v) for v in Lp[0][1]],
                          'poly': [[round(x), round(y)] for x, y in poly], 'area': round(a, 2), 'perim': round(p, 2)})
    # 同名房間（三間都寫「卧室」）：下游按名字對房間，同名只處理一間而且不報錯（2026-10-20 新測試：燈、地板、吊頂漏了好幾間）
    # -> 按位置編號（上到下、左到右）卧室1、卧室2…，並報出來
    by = defaultdict(list)
    for r in rooms: by[r['name']].append(r)
    for nm, R in by.items():
        if len(R) < 2: continue
        R.sort(key=lambda r: (-r['seed'][1], r['seed'][0]))
        for k, r in enumerate(R, 1): r['name'] = f'{nm}{k}'
        problems.append(f'DUPLICATE NAME {nm} x{len(R)}: numbered ' + '、'.join(r['name'] for r in R) + ' by position (top to bottom, left to right) -- rename them on the drawing (主卧/次卧…) if you can')
    unnamed = []
    for rid, n in enumerate(g.size):
        if rid in groups or g.outside[rid] or n * G * G / 1e6 < 1.0: continue
        S = g.cells(rid)
        if _thin(S): continue
        poly = _poly_mm(_outline(_fill_holes(_open(S))), g, _Faces(base + split_mm)); a, p = _area_perim(poly)
        unnamed.append({'poly': [[round(x), round(y)] for x, y in poly], 'area': round(a, 2), 'perim': round(p, 2)})
        problems.append(f'UNNAMED region {round(a, 2)} m2 at {unnamed[-1]["poly"][0]} -- a space with no name text (corridor, bay window?)')
    if debug: _debug(debug, g, groups, ends, ops)
    loose = [e for e in ends if tuple(round(v) for v in e[0]) not in paired]
    for m, u, t, _ in loose: problems.append(f'UNPAIRED wall end at ({m[0]:.0f}, {m[1]:.0f}) facing {u} -- if a room leaks, the gap is usually next to one of these')
    P = {'wall_layers': layers, 'barrier_layers': list(extra_layers), 'inferred_windows': inferred_windows, 'window_depths': [round(c1 - c0) for _, c0, c1, _, _ in frames], 'window_jambs': [[[round(v) for v in a], [round(v) for v in b]] for a, b in _frame_jambs(frames)],   # rounded like 'walls': they must meet the wall lines exactly
            'sliding_rails': sliding_rails, 'layer_scores': {k: round(v) for k, v in sorted(score.items(), key=lambda kv: -kv[1])[:6]},
            'win': win, 'openings': [{**o, 'a': [round(v) for v in o['a']], 'b': [round(v) for v in o['b']]} for o in ops],
            'caps_added': len(caps), 'barriers': [[[round(v, 1) for v in a], [round(v, 1) for v in b]] for a, b in X if _axis((a, b))], 'caps': [[[round(v) for v in a], [round(v) for v in b]] for a, b in caps], 'splits': splits, 'walls': [[[round(v) for v in a], [round(v) for v in b]] for a, b in W], 'rooms': rooms, 'unnamed': unnamed, 'problems': problems}
    if labels is None: labels = shapes.area_labels(E, win)
    P['recognition_notes'] = shapes.fit_area_labels(P, labels) if labels and rooms else []
    problems += [f'AREA LABELS: {n}' for n in P['recognition_notes']]
    return P


CEIL = layers.CEILING


def _wall_reference(E, win, layers):
    """Match a titled ceiling/lighting sheet to the plan geometry, independently of room labels.
    Use full entities for frames/titles: model.py filters expanded block lines from structural input.
    """
    import dxf, sheets
    titles = [e for e in E if e.text and e.pts and win[0] <= e.pts[0][0] <= win[2]
              and win[1] <= e.pts[0][1] <= win[3]
              and sheets.role_of(e.text) in ('ceiling', 'ceiling_h', 'light', 'switch')]
    if not titles: return None
    D = dxf.Drawing(); D.extend(E); known = sheets.find(D)
    if 'plan' not in known: return None
    frames = sheets.frames(D); p = titles[0].pts[0]
    frames = [f for f in frames if f[0] <= p[0] <= f[2] and f[1] <= p[1] <= f[3]]
    if not frames: return None
    target = min(frames, key=lambda f: (f[2]-f[0]) * (f[3]-f[1])); base = known['plan']['win']
    aligned = sheets.align(D, base, target, layers)
    if not aligned['reliable'] or aligned['match'] < rules.REFERENCE_WALL_MATCH or aligned['shift'] == [0, 0]: return None
    dx, dy = aligned['shift']
    walls = [((a[0]-dx, a[1]-dy), (b[0]-dx, b[1]-dy)) for e in D.in_win(base) if e.layer in layers
             for a, b in e.segs if all(base[0] <= p[0] <= base[2] and base[1] <= p[1] <= base[3] for p in (a, b))]
    return dict(aligned, walls=walls, from_win=base, target_win=target)


SHAFT = re.compile(r'[井梯]$|管井|电梯')              # has a name on the sheet, but no floor, ceiling or area of its own


def exact_rooms(P, E, win, shafts=False):
    """Sheets made by the workbench carry every room outline on 「区域」 (not printed): use it instead of the outline read back
    from the walls, which may cut a corner behind a curtain or lose the end of a passage. Areas follow. An outline speaks for
    a room only when it holds that one room name; other drawings stay as read. A name written half over a wall (an L-shaped
    passage) stands in no outline: it takes the nearest one that has no name yet. A room too narrow to be read back from its
    walls comes in by its outline and name; a lift shaft or a duct only when asked for (`shafts`)."""
    from shapely.geometry import Point, Polygon
    areas = [[tuple(q) for q in e.pts] for e in E if e.layer == '区域' and e.typ == 'LWPOLYLINE' and len(e.pts) > 3
             and all(win[0] <= x <= win[2] and win[1] <= y <= win[3] for x, y in e.pts)]
    areas = [a[:-1] if a[0] == a[-1] else a for a in areas]
    holds = lambda a, r: _inside(tuple(r['seed']), a)
    free = [a for a in areas if not any(holds(a, r) for r in P['rooms'])]
    for r in P['rooms']:
        own = [a for a in areas if holds(a, r)]
        if not own and free:
            near = min(free, key=lambda a: Polygon(a).distance(Point(r['seed'])))
            if Polygon(near).distance(Point(r['seed'])) < 600:
                free.remove(near); own = [near]
                p = Polygon(near).representative_point(); r['seed'] = [p.x, p.y]
        own = [a for a in own if sum(holds(a, q) for q in P['rooms']) == 1]
        if not own: continue
        poly = min(own, key=lambda a: _area_perim(a)[0])
        area, perim = _area_perim(poly)
        r.update(poly=[list(p) for p in poly], area=area, perim=perim)
    known = {r['name'] for r in P['rooms']}
    for e in E:
        name = re.sub(r'\s', '', e.text or '')
        if not (free and name and e.pts and 200 <= e.h <= 300 and name not in known and win[0] <= e.pts[0][0] <= win[2] and win[1] <= e.pts[0][1] <= win[3]): continue
        at = Point(e.mid or e.pts[0]); near = min(free, key=lambda a: Polygon(a).distance(at))
        if Polygon(near).distance(at) >= 600: continue
        free.remove(near); known.add(name)
        area, perim = _area_perim(near); p = Polygon(near).representative_point()
        P['rooms'].append({'name': name, 'names': [name], 'seed': [p.x, p.y], 'poly': [list(q) for q in near], 'area': area, 'perim': perim})
    if not shafts: P['rooms'] = [r for r in P['rooms'] if not SHAFT.search(r['name'])]
    return P


def read_sheet(E, win, ev_src=None, **kw):
    """read(), but a sheet with no (or only a stray couple of) room names borrows them from the sheet with the
    same base (borrow_names). On a ceiling / lighting sheet only the wall lines shared with that sheet count.
    P['names_from'] = {'win', 'dx', 'dy', 'match'} says where the names came from (None: its own)."""
    own = room_names(E, win); B = None
    ref_kw = dict(kw)
    R = None if kw.get('ref_walls') else _wall_reference(ev_src or E, win, kw.get('wall_layers_') or wall_layers(E, win)[0])
    if R: ref_kw.update(ref_walls=R['walls'], ref_verified=True)
    def note_reference(P):
        if R:
            P['wall_reference'] = {k: v for k, v in R.items() if k != 'walls'}
            P['problems'].insert(0, f"WALL REFERENCE (我判斷的): plan at x {R['from_win'][0]}, structural match {R['match']:.0%}; ceiling lines excluded")
        return P
    if len(own) < 3:
        B = borrow_names(E, win)
        if B and len(B['names']) < 2 * max(1, len(own)): B = None
    if not B:
        P = read(E, win, **ref_kw); P['names_from'] = None
        if len(own) < 2 and len(P['unnamed']) >= 3:          # a survey with no room names at all: guess them (我判斷的)
            ev = evidence(ev_src or E, win)
            G = guess_names(P, ev); cuts = P.get('zone_cuts', [])
            kw2 = dict(ref_kw, close=tuple(ref_kw.get('close', ())) + tuple(cuts)) if cuts else ref_kw
            P = read(E, win, names=G, **kw2); P['names_from'] = 'guessed'; P['zone_cuts'] = [[list(a), list(b)] for a, b in cuts]
            P['name_evidence'] = ev.get('fixture_sources', [])
            P['problems'].insert(0, 'NAMES GUESSED (我判斷的, no name texts on the sheet): ' + ', '.join(n for n, _ in G))
        return note_reference(P)
    ref = ref_kw.pop('ref_walls', None)
    if ref is None and any(CEIL.search(e.layer) for e in E if e.pts and win[0] <= e.pts[0][0] <= win[2] and win[1] <= e.pts[0][1] <= win[3]):
        layers = kw.get('wall_layers_') or wall_layers(E, win)[0]; fw = B['from_win']; m = 3000
        ref = [((a[0] + B['dx'], a[1] + B['dy']), (b[0] + B['dx'], b[1] + B['dy'])) for e in E if e.layer in layers for a, b in e.segs
               if fw[0] - m <= a[0] <= fw[2] + m and fw[1] - m <= a[1] <= fw[3] + m]
    P = read(E, win, names=B['names'], ref_walls=ref, **ref_kw)
    P['names_from'] = {k: B[k] for k in ('from_win', 'dx', 'dy', 'match')}
    P['problems'].insert(0, f"NAMES borrowed from the sheet at x {B['from_win'][0]} (moved {B['dx']}, {B['dy']}; walls line up {B['match']:.0%})"
                            + (' -- only walls shared with it' if ref else ''))
    return note_reference(P)



def _glass_run(G, bb, near=300):
    """length of glazing along a room's sides: the lines of one window (2, 3 or 4 rails, or the single centre line of an
    inferred window) count once. Was total length / 4, right only for 4-rail windows: a 1.8 m inferred window counted as
    0.45 m and no bedroom or balcony passed its glass test (2026-11-14)"""
    total = 0
    for k in (0, 1):                              # 0: lines running along x
        S = sorted((a[1 - k], min(a[k], b[k]), max(a[k], b[k])) for a, b in G if abs(a[1 - k] - b[1 - k]) < 2 and abs(a[k] - b[k]) >= 2
                   and bb[0] - near <= (a[0] + b[0]) / 2 <= bb[2] + near and bb[1] - near <= (a[1] + b[1]) / 2 <= bb[3] + near)
        groups = []
        for c, lo, hi in S:
            if groups and c - groups[-1][0] <= near: groups[-1][0] = c; groups[-1][1].append((lo, hi))
            else: groups.append([c, [(lo, hi)]])
        for _, I in groups:
            end = -1e18
            for lo, hi in sorted(I):
                if hi > end: total += hi - max(lo, end); end = hi
    return total


def guess_names(P, ev=None):
    """no name texts: name the regions from size, shape, windows and what opens into what (我判斷的, 2026-10-19).
    过道 = narrow and long, or narrow with 3+ openings; 客厅 = the largest; 阳台 = shallow, glass along most of a long side;
    餐厅 = the largest region wide open (>= 1400, no door) to the 客厅, 厨房 = wide open to that (else the nearest
    3.5-12 m2 with a window); bedrooms >= 6 m2, >= 2100 deep, with a window (largest 主卧); a wet-size room
    opening into the 主卧 = 主卫, a second one = 衣帽间; other 1.8-7 m2 = 卫生间; leftovers 书房 / 储藏间."""
    G = P['barriers']; R = []; U = []; ops = list(P['openings']); ev = ev or {'risers': [], 'kitchen': [], 'diag': []}
    for u in P['unnamed']:                        # a big open plan: one region per zone (2026-10-20)
        Z, C = zones(u['poly'], beams=ev.get('beams', ())) if u['area'] >= rules.ZONE_REGION_M2 else ([u['poly']], [])
        if len(Z) == 1: U.append(u); continue
        gid = 1 + max([v.get('zone', 0) for v in U] or [0])
        for z in Z: U.append({'poly': z, 'area': round(_area_perim(z)[0], 2), 'zone': gid})   # zone = which open plan
        ops += [{'a': a, 'b': b, 'width': round(math.dist(a, b)), 'kind': 'opening'} for a, b in C]
        P.setdefault('zone_cuts', []).extend(C)  # read_sheet closes them, so each zone is its own room
    for u in U:
        xs = [p[0] for p in u['poly']]; ys = [p[1] for p in u['poly']]
        w, h = max(xs) - min(xs), max(ys) - min(ys); bb = (min(xs), min(ys), max(xs), max(ys))
        gl = _glass_run(G, bb)
        dg = [d for d in ev['diag'] if all(bb[0] - 100 <= q[0] <= bb[2] + 100 and bb[1] - 100 <= q[1] <= bb[3] + 100 for q in d)
              and math.dist(*d) >= 0.6 * math.hypot(w, h)]
        if len(dg) >= 2 and u['area'] < 10: continue             # a box crossed both ways: lift / duct shaft, not a room
        R.append(dict(u=u, bb=bb, w=min(w, h), l=max(w, h), a=u['area'], glass=gl, c=((bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2), name=None, nb={},
                      zone=u.get('zone', False), wet=0, kit=0, bath=0))
    for key, pts in (('wet', ev['risers']), ('kit', ev['kitchen'])):     # each mark belongs to the nearest room
        for q in pts:
            d, r = min(((_dpoly(q, r['u']['poly']), r) for r in R), key=lambda t: t[0], default=(1e18, None))
            if r is not None and d <= (rules.RISER_NEAR if key == 'wet' else rules.WET_NEAR): r[key] += 1
    # A fully matched WC identifies a wet room only when the fixture lies inside it, never through a nearby wall.
    for q in ev.get('bath', []):
        for r in R:
            if _inside(q, r['u']['poly']): r['bath'] += 1; r['wet'] += 1
    glazed = lambda m: any(abs((a[0] + b[0]) / 2 - m[0]) + abs((a[1] + b[1]) / 2 - m[1]) < 400 or
                           (min(a[0], b[0]) - 50 <= m[0] <= max(a[0], b[0]) + 50 and min(a[1], b[1]) - 50 <= m[1] <= max(a[1], b[1]) + 50) for a, b in G)
    for r in R: r['entry'] = 0
    for o in ops:                                 # neighbours across each opening: {region index: widest opening}
        m = ((o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2)
        T = [i for i, r in enumerate(R) if r['bb'][0] - 200 <= m[0] <= r['bb'][2] + 200 and r['bb'][1] - 200 <= m[1] <= r['bb'][3] + 200]
        if len(T) == 1 and o.get('outside', True) and rules.ENTRY_DOOR_W[0] <= o['width'] <= rules.ENTRY_DOOR_W[1] and not glazed(m): R[T[0]]['entry'] += 1     # a door through the outside wall: room on one side, outdoors on the other
        for i in T:
            for j in T:
                if i != j: R[i]['nb'][j] = max(R[i]['nb'].get(j, 0), o['width'] if o['kind'] == 'opening' else 0)
    left = sorted(R, key=lambda r: -r['a'])
    def take(r, n): r['name'] = n; left.remove(r)
    for r in list(left):                          # a bay window: tiny, shallow, glazed; its glass counts for the room it opens to
        if r['a'] < 1.6 and r['w'] <= 800 and r['glass'] > 0:
            take(r, '凸窗')
            for j in r['nb']: R[j]['glass'] += r['glass']
    for r in list(left):                          # edged mostly by railing / glass, not walls: a balcony or terrace, whatever its size
        if not r['wet'] and not r['kit'] and not r['zone'] and r['a'] >= 2 and _edge_share(r['u']['poly'], G) >= rules.TERRACE_EDGE: take(r, '阳台')   # (2026-10-28, 新块 露台)
    ent = [r for r in left if r['entry'] and 2 <= r['a'] <= (5 if r['zone'] else 10) and not r['wet'] and not r['kit']]
    if ent: take(max(ent, key=lambda r: r['entry']), '玄关')
    named = lambda n: next((r for r in R if r['name'] == n), None)
    for r in list(left):
        if r['glass'] < 300 and r['w'] <= 1600 and (r['l'] >= 2.2 * r['w'] or len(r['nb']) >= 3) and not r['wet'] and not r['kit']: take(r, '过道')
    lv = [r for r in left if not r['kit'] and not (r['wet'] and r['a'] < 9)]
    if lv:                                        # of the big ones: not beside the kitchen, more window, larger
        tot = defaultdict(float)
        for r in R:
            if r['zone']: tot[r['zone']] += r['a']
        if tot:                                   # an open plan was cut into zones: the living room is one of them
            gz = max(tot, key=tot.get); zs = [r for r in lv if r['zone'] == gz] or lv[:1]
            lv = [r for r in zs if r['a'] >= 0.6 * zs[0]['a']]
        lv = min(lv[:1] if not tot else lv, key=lambda r: (any(R[j]['kit'] for j in r['nb']), -r['glass'], -r['a']))
        take(lv, '客厅' if lv['a'] < 28 or lv['zone'] else '客餐厅')
    liv = named('客厅') or named('客餐厅')
    for r in list(left):
        if not r['bath'] and not r['kit'] and r['w'] <= 2400 and r['glass'] >= 0.4 * r['l']: take(r, '阳台')   # a long glazed side and no toilet: a riser and a door make a 生活阳台 (washer), not a bathroom (公司 1P01, 2026-10-28; was w <= 1900 and wet only behind a >= 1400 opening)
    wide = lambda r: [R[j] for j, w in r['nb'].items() if w >= 1400 and R[j] in left]
    k = [r for r in left if r['kit'] and 3 <= r['a'] <= 15]        # 烟道 / 燃气 marked: that is the kitchen
    if k: take(max(k, key=lambda r: (r['kit'], r['wet'])), '厨房')
    if liv:
        kn = named('厨房'); d = [r for r in wide(liv) if r['a'] >= 5 and not r['wet']]
        if d and liv['name'] != '客餐厅': take(max(d, key=lambda r: (bool(kn) and R.index(kn) in r['nb'], r['a'])), '餐厅')   # next to the kitchen first
        k = sorted([r for r in wide(named('餐厅') or liv) if 3.5 <= r['a'] <= 12], key=lambda r: not r['wet'])
        if k and not named('厨房'): take(k[0], '厨房')
    if liv and not named('厨房'):            # before the bedrooms: every flat has one kitchen, and a kitchen with a window is bedroom-sized (2026-11-14)
        k = [r for r in left if 3.5 <= r['a'] <= 12 and r['w'] >= 1300 and r['glass'] > 0 and not (ev['risers'] and r['wet'] and r['a'] < 7 and not r['zone'])]
        if k: take(min(k, key=lambda r: math.dist(r['c'], liv['c'])), '厨房')
    beds = [r for r in left if not r['zone'] and not (r['wet'] and r['a'] < 9) and not r['kit'] and
            ((r['a'] >= 6 and r['glass'] >= 800 and r['w'] >= 1900) or (r['a'] >= 5 and r['glass'] >= 1000 and r['w'] >= 2000))]
    ens = lambda r: any(R[j] in left and R[j] not in beds and 1.8 <= R[j]['a'] <= 7 and not R[j]['glass'] and not R[j]['zone']
                        and (R[j]['wet'] or not ev['risers']) for j in r['nb'])
    beds.sort(key=lambda r: (not ens(r), -r['a']))          # the bedroom with its own bathroom is the 主卧
    for k, r in enumerate(beds): take(r, '次卧' if k else '主卧')   # 儿童房 / 客房 are the designer's call, not something the walls show (2026-11-10)
    mb = named('主卧')
    if mb:
        nb = [R[j] for j in mb['nb'] if R[j] in left and 1.2 <= R[j]['a'] <= 8 and not R[j]['zone']]
        if ev['risers']:                          # stacks drawn: the wet one is the bathroom, a dry one the walk-in
            w_ = [r for r in nb if r['wet'] and r['a'] >= 1.8]; d_ = [r for r in nb if not r['wet']]
            if w_: take(max(w_, key=lambda r: r['wet']), '主卫')
            if d_: take(d_[0], '衣帽间')
        else:
            for r, n in zip(sorted(nb, key=lambda r: r['a'] < 2), ('主卫', '衣帽间')): take(r, n)   # < 2 m2 is too small for a bathroom
    for r in [r for r in left if r['wet'] and 1.8 <= r['a'] <= 9 and r['w'] >= 900 and not r['zone']]: take(r, '卫生间')
    for r in list(left):                          # stacks drawn: only a room with a stack is a bathroom (使用者 2026-10-20)
        pub = r['nb'] and all(R[j]['name'] in ('餐厅', '厨房', '客厅', '客餐厅') for j in r['nb'])
        balc = any(R[j]['name'] == '阳台' for j in r['nb'])          # a room with its own balcony is not a bathroom (2026-11-14)
        if 1.8 <= r['a'] <= 7 and r['w'] >= 900 and not pub and not balc and not r['zone'] and not ev['risers']: take(r, '卫生间')      # off the dining room / kitchen only: storage
    for r in list(left):                          # a zone of an open plan has no walls of its own: never a closed room
        # bedroom-sized leftovers are bedrooms: most of them are, and windows (which the bedroom rule above needs) are often
        # not recognised (2026-10-27 exam: 10 bedrooms came out as 书房)
        take(r, '过道' if r['zone'] else '次卧' if r['a'] >= 7 and r['w'] >= 2400 else '书房' if r['a'] >= 5 and r['glass'] >= 600 else '储藏间')
    seen, out = {}, []
    for r in R:
        n = r['name']; seen[n] = seen.get(n, 0) + 1
        out.append((n + (str(seen[n]) if seen[n] > 1 else ''), tuple(label_point(dict(r['u'], seed=r['u']['poly'][0])))))
    return out


def inset(poly, d):
    """orthogonal polygon moved inward by d (so a frame drawn on it shows inside the walls)"""
    a = sum(poly[k - 1][0] * p[1] - p[0] * poly[k - 1][1] for k, p in enumerate(poly))
    sgn = 1 if a > 0 else -1                      # CCW: inward normal of edge (dx, dy) is (-dy, dx)
    out, n = [], len(poly)
    for k, p in enumerate(poly):
        a0, c = poly[k - 1], poly[(k + 1) % n]
        e1 = ((p[0] > a0[0]) - (p[0] < a0[0]), (p[1] > a0[1]) - (p[1] < a0[1]))
        e2 = ((c[0] > p[0]) - (c[0] < p[0]), (c[1] > p[1]) - (c[1] < p[1]))
        n1, n2 = (-e1[1] * sgn, e1[0] * sgn), (-e2[1] * sgn, e2[0] * sgn)
        out.append((p[0] + d * (n1[0] + n2[0]), p[1] + d * (n1[1] + n2[1])))
    return out


def _inside(pt, poly):
    x, y = pt; c = False
    for k, p in enumerate(poly):
        a = poly[k - 1]
        if (a[1] > y) != (p[1] > y) and x < a[0] + (y - a[1]) * (p[0] - a[0]) / (p[1] - a[1]): c = not c
    return c


def _box_in(poly, x0, y0, x1, y1):
    """axis box fully inside an orthogonal polygon (corners inside, no edge through it)"""
    if not all(_inside(p, poly) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))): return False
    for k, p in enumerate(poly):
        a = poly[k - 1]
        if a[0] == p[0] and x0 < a[0] < x1 and min(a[1], p[1]) < y1 and max(a[1], p[1]) > y0: return False
        if a[1] == p[1] and y0 < a[1] < y1 and min(a[0], p[0]) < x1 and max(a[0], p[0]) > x0: return False
    return True


def label_point(room, w=0, h=0, frame=None):
    """where to write a room's name: the point nearest the middle where a w x h text block fits inside
    `frame` (default the room outline); else the bounding-box centre / name text (2026-10-18: labels must
    sit inside their frame -- the bounding-box centre of an L-shaped corridor put the text over the line)"""
    poly = frame or room['poly']
    xs = [p[0] for p in poly]; ys = [p[1] for p in poly]
    c = ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
    if w and h:
        fits = [(x, y) for x in range(int(min(xs)), int(max(xs)), 50) for y in range(int(min(ys)), int(max(ys)), 50)
                if _box_in(poly, x - w / 2, y - h / 2, x + w / 2, y + h / 2)]
        if fits: return min(fits, key=lambda p: math.dist(p, c))
    return c if _inside(c, room['poly']) else tuple(room['seed'])


def _tw(s, h): return sum(0.92 * h if ord(ch) > 127 else 0.72 * h for ch in s)   # text width, measured 2026-10-18 (CJK 0.9h, digits 0.7h)


def draw_area(j, P, names=None, dx=0, dy=0, layer='面积框', color=81, text_layer='文字标注层', d=0):
    """area sheet: every room framed by a closed outline just inside its walls, name + 面积x/周长x inside.
    names: {name found -> name to print}. Returns the total area (m2, rounded per room)."""
    j.layer(layer, color); total = 0.0; P['label_misfit'] = []
    for r in P['rooms']:
        fr = inset([tuple(p) for p in r['poly']], d)
        j.pl(layer, [(x + dx, y + dy) for x, y in fr], closed=True)
        big = r['area'] >= 8
        name = (names or {}).get(r['name'], r['name'])
        hn, hs = (200, 150) if big else (150, 120)
        # tries in order (2026-10-18: narrow rooms overlapped their frames): one line, three lines,
        # smaller text, then turned 90 deg (reads bottom-up) for long thin rooms; never leave the frame
        tries = []
        for k in (1, 0.8, 0.67):
            a, b = round(hn * k), round(hs * k)
            tries += [([(name, a), (f"面积{r['area']:.1f}/周长{r['perim']:.1f}", b)], 0),
                      ([(name, a), (f"面积{r['area']:.1f}", b), (f"周长{r['perim']:.1f}", b)], 0)]
        tries += [(t, 90) for t, _ in tries]
        for lines, rot in tries:
            w = max(_tw(t, h) for t, h in lines) + 80
            hh = sum(h * 1.6 for t, h in lines) + 60
            bw, bh = (hh, w) if rot else (w, hh)
            x, y = label_point(r, bw, bh, fr)
            if _box_in(fr, x - bw / 2, y - bh / 2, x + bw / 2, y + bh / 2): break
        else: P['label_misfit'].append(r['name']); lines, rot = tries[0]
        off = sum(h * 1.6 for t, h in lines) / 2      # first line on the top (rot 0) / left (rot 90) side
        for t, h in lines:
            o = off - h * 0.8
            if rot: j.tx(text_layer, t, x + dx - o, y + dy, h, rot=90)
            else: j.tx(text_layer, t, x + dx, y + dy + o, h)
            off -= h * 1.6
        total += round(r['area'], 1)
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dump'); ap.add_argument('--win', type=float, nargs=4)
    ap.add_argument('--walls', nargs='*'); ap.add_argument('--extra', nargs='*', default=None, help='more barrier layers (default: window / glass / shaft layers by name)')
    ap.add_argument('--close', type=float, nargs='*', default=[], help='x0 y0 x1 y1 ... extra split lines')
    ap.add_argument('--json'); ap.add_argument('--png', help='debug picture (leaks, openings, wall ends)')
    ap.add_argument('--borrow', action='store_true', help='no room names on this sheet: take them from the sheet with the same base (needs --win)')
    a = ap.parse_args()
    c = a.close; close = [((c[k], c[k + 1]), (c[k + 2], c[k + 3])) for k in range(0, len(c) - 3, 4)]
    if a.borrow: P = read_sheet(cad.load(a.dump), a.win, wall_layers_=a.walls, close=close, extra_layers=a.extra, debug=a.png)
    else: P = read(a.dump, a.win, a.walls, close, a.extra, a.png)
    print('wall layers:', P['wall_layers'], ' barrier layers:', P['barrier_layers'], ' scores:', P['layer_scores'])
    print(f"openings: {len(P['openings'])} ({sum(o['kind'] == 'door' for o in P['openings'])} with door arcs), caps added: {P['caps_added']}")
    for r in sorted(P['rooms'], key=lambda r: -r['area']):
        print(f"  {r['name']:<8} {r['area']:6.2f} m2  {r['perim']:6.2f} m  {len(r['poly'])} pts")
    for p in P['problems']: print('  !', p)
    if a.json:
        json.dump(P, open(a.json, 'w', encoding='utf-8'), ensure_ascii=False, indent=1); print('->', a.json)


if __name__ == '__main__':
    main()
