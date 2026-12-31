"""給水管（冷、熱水）：量設計師畫的管，再用同樣的出水口算最省的走法，兩個比較。

量什麼（每個網絡）：水平管長、立管長（出水口高度）、90° 彎頭、三通、出水口（內絲彎頭）、過橋彎、管卡。
最省怎麼算：牆畫在格子上，管子直角走，可以垂直穿牆（一次最多 400），不在牆身裡順著走，不出戶外。
  從進水點長一棵樹（Steiner 樹的貪心法）：每次把「離目前的樹最近」的出水口接上去，接到樹上任何一點都行（這樣自然出三通、共用主管）。
  試幾種接法（接的順序、拐彎的代價），用「當量長度」比：管長 + 彎頭 × 彎頭當量 + 三通 × 三通當量（局部阻力的當量長度，規則見 rules.py），取最小的。
  熱水樹接完再接冷水樹，熱水壓在冷水上加價，所以兩根自然並排、少交叉。
"""
import heapq, math, random, sys
from collections import defaultdict, deque
import geom
import rules

# ------------------------------------------------------------------ graph of drawn pipes
def _key(p, tol=8): return (round(p[0] / tol), round(p[1] / tol))


def split_at_tees(segs, tol=8):
    """端點落在別段中間（T 接）就把那段切開"""
    pts = [p for s in segs for p in s]; out = []
    for a, b in segs:
        cuts = [a, b]
        for p in pts:
            if math.dist(p, a) < tol or math.dist(p, b) < tol: continue
            L = math.dist(a, b)
            if L < 1: continue
            t = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / L / L
            if 0 < t < 1:
                q = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
                if math.dist(p, q) < tol: cuts.append(p)
        cuts.sort(key=lambda p: math.dist(p, a))
        out += [(cuts[k], cuts[k + 1]) for k in range(len(cuts) - 1) if math.dist(cuts[k], cuts[k + 1]) > 1]
    return out


def stats(segs, tol=8):
    """-> {'length' mm, 'bends', 'tees', 'crosses'(四通), 'ends' [pts], 'runs' [直線段長]}；彎頭 = 兩段相接且方向不同；三通 = 3 段相接"""
    segs = split_at_tees(segs, tol)
    nbr = defaultdict(list); P = {}
    for a, b in segs:
        ka, kb = _key(a, tol), _key(b, tol); P[ka] = a; P[kb] = b
        nbr[ka].append((b[0] - a[0], b[1] - a[1])); nbr[kb].append((a[0] - b[0], a[1] - b[1]))
    bends = tees = crosses = 0; ends = []
    for k, D in nbr.items():
        n = len(D)
        if n == 1: ends.append(P[k])
        elif n == 2:
            u, v = D; c = (u[0] * v[0] + u[1] * v[1]) / (math.hypot(*u) * math.hypot(*v) + 1e-9)
            if c > -0.99: bends += 1                 # 不是一直線
        elif n == 3: tees += 1
        else: crosses += 1
    runs = _runs(segs, nbr, tol)
    return {'length': sum(math.dist(a, b) for a, b in segs), 'bends': bends, 'tees': tees, 'crosses': crosses, 'ends': ends, 'runs': runs, 'segs': segs}


def _runs(segs, nbr, tol):
    """直管段（兩個管件之間的一段直管）-> [{'a', 'b', 'L'}]：相鄰兩段共線、且那點只接這兩段，就併成一段"""
    left = list(segs); runs = []
    straight = lambda k: len(nbr[k]) == 2 and abs(nbr[k][0][0] * nbr[k][1][1] - nbr[k][0][1] * nbr[k][1][0]) < 1e-3 * math.hypot(*nbr[k][0]) * math.hypot(*nbr[k][1])
    by = defaultdict(list)
    for i, (a, b) in enumerate(left): by[_key(a, tol)].append(i); by[_key(b, tol)].append(i)
    seen = set()
    for i in range(len(left)):
        if i in seen: continue
        seen.add(i); grp = [i]; stack = [i]
        while stack:
            j = stack.pop()
            for p in left[j]:
                k = _key(p, tol)
                if not straight(k): continue
                for m in by[k]:
                    if m not in seen: seen.add(m); grp.append(m); stack.append(m)
        pts = [p for m in grp for p in left[m]]
        a, b = max(((u, v) for u in pts for v in pts), key=lambda uv: math.dist(*uv))
        runs.append({'a': a, 'b': b, 'L': sum(math.dist(*left[m]) for m in grp)})
    return runs


def clamp_points(runs, spacing, end=None):
    """每段直管：離兩端（管件）各 end 一個，中間等分、間距不超過 spacing；短管（< 2 end）中間一個"""
    end = rules.CLAMP_END if end is None else end; out = []
    for r in runs:
        a, b, L = r['a'], r['b'], math.dist(r['a'], r['b'])
        if L < 1: continue
        at = lambda t: (a[0] + (b[0] - a[0]) * t / L, a[1] + (b[1] - a[1]) * t / L)
        if L <= 2 * end: out.append(at(L / 2)); continue
        inner = L - 2 * end; n = max(1, math.ceil(inner / spacing))
        out += [at(end + inner * k / n) for k in range(n + 1)]
    return out


def merge_close(P, r=100):
    """管件密的地方（幾個三通挨著）各段兩端的管卡會擠在一起：相距 < r 的只留一個，一個卡同時固定兩邊"""
    out = []
    for p in P:
        if not any(math.dist(p, q) < r for q in out): out.append(p)
    return out


def clamps(runs, spacing): return len(merge_close(clamp_points(runs, spacing)))


def split_zones(segs, floor_polys):
    """管網分成「吊頂內」和「地面下」（陽台），在陽台邊界切開 -> (頂上 segs, 地下 segs, 轉換點)；轉換點 = 管子從吊頂轉下牆到地面的地方"""
    from rooms import inside
    if not floor_polys: return list(segs), [], []
    edges = [(P[k], P[(k + 1) % len(P)]) for P in floor_polys for k in range(len(P))]
    top, low, trans = [], [], []
    for a, b in segs:
        cuts = [0.0, 1.0]; L = math.dist(a, b)
        for c, d in edges:                                   # 線段和多邊形邊的交點
            den = (b[0] - a[0]) * (d[1] - c[1]) - (b[1] - a[1]) * (d[0] - c[0])
            if abs(den) < 1e-9: continue
            t = ((c[0] - a[0]) * (d[1] - c[1]) - (c[1] - a[1]) * (d[0] - c[0])) / den
            u = ((c[0] - a[0]) * (b[1] - a[1]) - (c[1] - a[1]) * (b[0] - a[0])) / den
            if 0 < t < 1 and 0 <= u <= 1: cuts.append(t)
        cuts.sort()
        for t0, t1 in zip(cuts, cuts[1:]):
            if (t1 - t0) * L < 1: continue
            p = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0); q = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
            m = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
            (low if any(inside(m, P) for P in floor_polys) else top).append((p, q))
    tk = {_key(p) for s in top for p in s}
    trans = list({_key(p): p for s in low for p in s if _key(p) in tk}.values())
    return top, low, trans


# ------------------------------------------------------------------ outlets and the source
def classify(end, room, is_hot_pair, room_kind):
    """出水口是什麼（決定高度），我判斷的：衛生間單冷 = 馬桶，冷熱 = 台盆/淋浴，廚房 = 水槽，陽台單冷 = 洗衣機"""
    if room_kind == 'kitchen': return '厨房水槽'
    if room_kind == 'bath': return '台盆或淋浴' if is_hot_pair else '马桶'
    if room_kind == 'balcony': return '洗衣机' if not is_hot_pair else '阳台水龙头'
    return '其他用水点'


def room_kind(name):
    import re
    n = name or ''
    if re.search(r'卫|衛|浴|厕', n): return 'bath'
    if re.search(r'厨|廚', n): return 'kitchen'
    if re.search(r'阳台|陽台|露台|洗衣', n): return 'balcony'
    return 'other'


# ------------------------------------------------------------------ grid (2026-10-27 從 tools/gen_water.py 搬來)
class Pipes:
    """牆畫在 geom.WallGrid 上：穿房間、垂直穿牆、不在牆身裡順著走、不出戶外；臥室 4 倍長"""
    def __init__(self, W, win, cell=50, rooms=(), gates=(), beds=(), wall_cost=10):
        """shortest pipes (使用者 2026-10-20「省材料，不繞著牆邊畫」): through rooms, across walls at right angles (卡/水路 可垂直穿牆),
        never along inside a wall or outside the flat; bedrooms cost 4 x (主管不穿臥室，除非沒別的路)"""
        self.G = geom.WallGrid(W, win, cell); g = self.G
        self.dist = [255] * (g.nx * g.ny); Q = deque()
        for k, b in enumerate(g.B):
            if b: self.dist[k] = 0; Q.append(k)
        while Q:                                           # cells from the nearest wall line (up to 20)
            k = Q.popleft(); d = self.dist[k]
            if d >= 20: continue
            i, j = k % g.nx, k // g.nx
            for ni, nj in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
                if 0 <= ni < g.nx and 0 <= nj < g.ny and self.dist[nj * g.nx + ni] > d + 1:
                    self.dist[nj * g.nx + ni] = d + 1; Q.append(nj * g.nx + ni)
        room = g.mask(rooms)
        for (a, b) in gates:
            L = math.dist(a, b); n = max(1, int(L / (cell / 2)))
            for k in range(n + 1):
                i, j = g.ij((a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n))
                if 0 <= i < g.nx and 0 <= j < g.ny: room[j * g.nx + i] = 1
        # wall body = not a room but within 400 of a wall line; outside the flat = the rest (blocked)
        self.wall = bytearray(1 if (not room[k] or g.B[k]) and self.dist[k] <= 8 else 0 for k in range(g.nx * g.ny))
        self.out = bytearray(1 if not room[k] and not self.wall[k] else 0 for k in range(g.nx * g.ny))
        self.bed = g.mask(beds); self.wall_cost = wall_cost

    def ok(self, i, j):
        g = self.G
        return 0 <= i < g.nx and 0 <= j < g.ny and not self.out[j * g.nx + i]

    def cost(self, i, j, avoid):
        k = j * self.G.nx + i
        c = 4 if self.bed[k] else 1
        if self.wall[k]: c += self.wall_cost
        return c + (40 if k in avoid else 0)

    def connect(self, a, net, avoid=(), turn=10, wall_run=8):
        """cheapest orthogonal path from point a to any cell of net (set of cell ids) -> list of cells (i, j), a first.
        In a wall: straight on only, at most wall_run cells (400) in a row -- across a wall, never along inside it"""
        g = self.G; s = g.ij(a)
        if not self.ok(*s): s = g.near_free(a)
        if not s: return None
        D = ((1, 0), (0, 1), (-1, 0), (0, -1)); best, came, Q = {}, {}, []
        for d in range(4): best[(s[0], s[1], d, 0)] = 0; heapq.heappush(Q, (0, s[0], s[1], d, 0))
        end = None
        while Q:
            c, i, j, d, w = heapq.heappop(Q)
            if c > best.get((i, j, d, w), 1e18): continue
            if j * g.nx + i in net: end = (i, j, d, w); break
            for nd, (di, dj) in enumerate(D):
                if nd == (d + 2) % 4 or (w and nd != d): continue
                ni, nj = i + di, j + dj
                if not self.ok(ni, nj): continue
                nw = w + 1 if self.wall[nj * g.nx + ni] else 0
                if nw > wall_run: continue
                nc = c + self.cost(ni, nj, avoid) + (turn if nd != d else 0)
                st = (ni, nj, nd, nw)
                if nc < best.get(st, 1e18): best[st] = nc; came[st] = (i, j, d, w); heapq.heappush(Q, (nc, ni, nj, nd, nw))
        if not end: return None
        cells = [end]
        while cells[-1] in came: cells.append(came[cells[-1]])
        return [(t[0], t[1]) for t in reversed(cells)]

    def segs(self, cells):
        g = self.G; pts = [g.xy(i, j) for i, j in cells]
        if len(pts) < 2: return []
        keep = [pts[0]] + [pts[k] for k in range(1, len(pts) - 1)
                           if (pts[k][0] - pts[k - 1][0], pts[k][1] - pts[k - 1][1]) != (pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1])] + [pts[-1]]
        return list(zip(keep, keep[1:]))



# ------------------------------------------------------------------ optimiser
class Router:
    def __init__(self, walls, win, rooms, gates, beds=(), cell=50, edge_rooms=(), edge=None, ceiling=None):
        self.P = Pipes(walls, win, cell=cell, rooms=rooms, gates=gates, beds=beds)
        self.G = self.P.G
        # 門洞、開口（plan.py 認的 opening，也包括大片窗、陽台開口）只准垂直穿過，不准沿著它走：
        # gen_water 把它們整條當成房間，管子就順著牆身（門頭、窗頭）走了（使用者 2026-10-21 看圖指出：陽台下面一段走進牆裡）。
        # 改成「牆身」：能穿，但一次最多 400、只能直著穿
        room_only = self.G.mask(rooms); P = self.P; n = 0
        for k in range(self.G.nx * self.G.ny):
            if not room_only[k] and not P.wall[k] and not P.out[k]: P.wall[k] = 1; n += 1
        self.gate_cells = n
        # 走吊頂：客廳、臥室這類房間一般只做四周邊吊，中間是原頂，管子藏不住 -> 離牆超過 edge 的格子貴 3 倍，管子沿邊吊走。
        # 廚房、衛生間是滿鋪扣板，不受限（使用者 2026-10-21 看圖：冷水主管橫穿客廳）
        edge = rules.CEILING_EDGE if edge is None else edge
        self.center = bytearray(self.G.nx * self.G.ny)
        if ceiling:
            for k in range(self.G.nx*self.G.ny):
                if not P.out[k] and not P.wall[k]:
                    ck,_,_,_=ceiling.at(self.G.xy(k%self.G.nx,k//self.G.nx))
                    if ck in ('open','unknown','none'):self.center[k]=1
        elif edge_rooms:
            m = self.G.mask(edge_rooms); far = edge / cell
            for k in range(self.G.nx * self.G.ny):
                if m[k] and P.dist[k] > far: self.center[k] = 1
        # 冷熱並排：後接的那根，貼著先接那根旁邊 100–150（2–3 格）走比較便宜，兩根走同一條通道，不各繞各的
        # （使用者 2026-10-21 看圖：熱水佔了進衛生間的窄通道，冷水繞衣帽間一圈）
        self.near = set()
        # 不准走的格子（另一路的立管位置）：熱水立管從熱管高度往下，會穿過下面的冷水管（使用者 2026-10-25 看 3D：穿模）
        self.block = set(); _ok = P.ok
        P.ok = lambda i, j, _o=_ok, _s=self, _nx=self.G.nx: _o(i, j) and (j * _nx + i) not in _s.block
        base = P.cost
        P.cost = lambda i, j, avoid, _b=base, _c=self.center, _nx=self.G.nx, _s=self: \
            _b(i, j, avoid) + (2 if _c[j * _nx + i] else 0) - (0.6 if (j * _nx + i) in _s.near else 0)

    def cid(self, c): return c[1] * self.G.nx + c[0]

    def in_wall(self, segs, limit=450, step=25):
        """檢查：管子在牆身裡連續走超過 limit（垂直穿牆一般 ≤ 牆厚）-> [(起點, 終點, 長)]"""
        G, P = self.G, self.P; bad = []
        for a, b in segs:
            L = math.dist(a, b); n = max(1, int(L / step)); run = None
            for k in range(n + 1):
                p = (a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n); i, j = G.ij(p)
                w = 0 <= i < G.nx and 0 <= j < G.ny and P.wall[j * G.nx + i]
                if w and run is None: run = p
                if (not w or k == n) and run is not None:
                    if math.dist(run, p) > limit: bad.append((run, p, math.dist(run, p)))
                    run = None
        return bad

    def snap(self, p, poly=None, r=40):
        """出水口、進水點常畫在牆面上或戶外一點點：找最近一個能走管的格子（在戶內、不在牆身）-> 格子中心。
        poly = 出水口所在房間：格子一定要在這間裡。不限的話會找到牆另一邊的格子，管子就繞到隔壁去接
        （使用者 2026-10-21 看圖：冷水左邊、熱水進水處奇怪的拐彎，冷水主管繞客廳一大圈）"""
        from rooms import inside
        G, P = self.G, self.P; i, j = G.ij(p)
        good = lambda a, b: P.ok(a, b) and not P.wall[b * G.nx + a] and (poly is None or inside(G.xy(a, b), poly))
        if good(i, j): return G.xy(i, j)
        for d in range(1, r + 1):                     # 先找正前後左右（出水口那段管才是直的，不多兩個彎）
            C = [c for c in ((i + d, j), (i - d, j), (i, j + d), (i, j - d)) if good(*c)]
            if C:
                c = min(C, key=lambda c: math.dist(G.xy(*c), p)); q = G.xy(*c)
                return (q[0], p[1]) if c[1] == j else (p[0], q[1])     # 對齊出水口那條線，不留小折
        for d in range(1, r + 1):
            C = [(i + a, j + b) for a in range(-d, d + 1) for b in (-d, d)] + [(i + a, j + b) for b in range(-d + 1, d) for a in (-d, d)]
            C = [c for c in C if good(*c)]
            if C: return G.xy(*min(C, key=lambda c: math.dist(G.xy(*c), p)))
        return None

    def drop_cells(self, pts, r=2):
        """立管位置（出水口、熱水器出水）四周 r 格（100）：另一路的水平管不能從這裡過。
        用出水口的真位置（在牆面上），不是挪進房間的格子——不然冷管貼著牆、正好從熱水立管底下過（2026-10-25 客卫）"""
        G = self.G; out = set()
        for p in pts:
            i, j = G.ij(p)
            for di in range(-r, r + 1):
                for dj in range(-r, r + 1): out.add((j + dj) * G.nx + i + di)
        return out

    def tree(self, root, targets, order='nearest', turn=10, avoid=(), seed=0, block=()):
        """從 root 長樹接 targets -> (cells 路徑表, 接不到的)；block = 不准走的格子"""
        G = self.G; self.block = set(block); s0 = G.ij(self.snap(root))
        self.near = set()
        if avoid:                                         # 先接那根旁邊 2–3 格
            for k in avoid:
                i, j = k % G.nx, k // G.nx
                for di in range(-3, 4):
                    for dj in range(-3, 4):
                        if 2 <= max(abs(di), abs(dj)) <= 3 and (di == 0 or dj == 0): self.near.add((j + dj) * G.nx + i + di)
            self.near -= set(avoid)
        net = {self.cid(s0)}; paths = [('root', root, [s0])]; miss = []
        T = [(t[0], t[1], self.snap(t[1], t[2] if len(t) > 2 else None) or self.snap(t[1]), i) for i, t in enumerate(targets)]
        miss += [lab for lab, p, q, i in T if q is None]; T = [t for t in T if t[2]]
        if isinstance(order, list): T = sorted(T, key=lambda t: order.index(t[3]) if t[3] in order else 99)   # 指定順序（改進用）
        elif order == 'random': random.Random(seed).shuffle(T)
        elif order == 'farthest': T.sort(key=lambda t: -math.dist(t[1], root))
        elif order == 'root': T.sort(key=lambda t: math.dist(t[1], root))
        while T:
            if order == 'nearest' and not isinstance(order, list):    # 離目前的樹最近的先接（Prim 式）
                pts = [G.xy(k % G.nx, k // G.nx) for k in net]
                T.sort(key=lambda t: min(abs(t[1][0] - q[0]) + abs(t[1][1] - q[1]) for q in pts))
            lab, p, q, idx = T.pop(0)
            cells = self.P.connect(q, net, avoid=avoid, turn=turn)
            if not cells: miss.append(lab); continue
            paths.append((lab, p, cells, idx)); net |= {self.cid(c) for c in cells}
        self.last_order = [t[3] for t in paths[1:]]; self.near = set(); self.block = set()
        return [t[:3] for t in paths], net, miss

    def segs(self, paths):
        out = []
        for lab, p, cells in paths:
            S = self.P.segs(cells) or [(self.G.xy(*cells[0]), self.G.xy(*cells[0]))]
            if S:                                     # 格子中心 -> 出水口的真位置，補一小段直角
                q = S[0][0]
                if math.dist(q, p) > 1:
                    if abs(q[0] - p[0]) > 1 and abs(q[1] - p[1]) > 1: out += [(p, (q[0], p[1])), ((q[0], p[1]), q)]
                    else: out.append((p, q))
            out += [x for x in S if math.dist(*x) > 1]
        return out


def equiv(st):
    """當量長度（mm）= 管長 + 彎頭、三通的局部阻力當量"""
    return st['length'] + st['bends'] * rules.EQ_ELBOW + st['tees'] * rules.EQ_TEE + st['crosses'] * 2 * rules.EQ_TEE


def optimise(router, root_c, cold_t, root_h, hot_t, tries=None, log=print):
    """試幾種接法，取冷 + 熱的當量長度最小的 -> dict"""
    tries = tries or [('nearest', 10), ('nearest', 20), ('nearest', 4), ('root', 10), ('farthest', 10)] + [('random', 10, s) for s in range(4)]
    cands = []
    HB = router.drop_cells([root_h] + [x[1] for x in hot_t])     # 熱水立管的位置，冷水管不准從這裡過
    for t in tries:
        order, turn = t[0], t[1]; seed = t[2] if len(t) > 2 else 0; first = t[3] if len(t) > 3 else 'hot'
        # 先接的那根先挑路，後接的避開它（壓在上面加價）；兩種先後都試，進水點的上下關係不同時差很多
        if first == 'hot':
            hp, hnet, hm = router.tree(root_h, hot_t, order, turn, seed=seed); oh = router.last_order
            cp, cnet, cm = router.tree(root_c, cold_t, order, turn, avoid=hnet, seed=seed, block=HB); oc = router.last_order
        else:
            cp, cnet, cm = router.tree(root_c, cold_t, order, turn, seed=seed, block=HB); oc = router.last_order
            hp, hnet, hm = router.tree(root_h, hot_t, order, turn, avoid=cnet, seed=seed); oh = router.last_order
        Cs = attach(tidy(router.segs(cp), [root_c] + [x[1] for x in cold_t]), [root_c] + [x[1] for x in cold_t])
        Hs = attach(tidy(router.segs(hp), [root_h] + [x[1] for x in hot_t]), [root_h] + [x[1] for x in hot_t])
        sc, sh = stats(Cs), stats(Hs)
        x = len(crossings(Cs, Hs))
        score = equiv(sc) + equiv(sh) + cross_cost(router, Cs, Hs) + placement(router, Cs + Hs)
        log(f'  {"冷" if first == "cold" else "熱"}先 接法 {order:8s} 拐彎代價 {turn:2d}{" 種子 " + str(seed) if order == "random" else ""}: 冷 {sc["length"] / 1000:.2f} m 彎 {sc["bends"]} 三通 {sc["tees"]} | '
            f'熱 {sh["length"] / 1000:.2f} m 彎 {sh["bends"]} 三通 {sh["tees"]} | 交叉 {x} -> 當量 {score / 1000:.2f} m' + (f' 接不到 {cm + hm}' if cm or hm else ''))
        if (cm or hm): score += 1e9
        cands.append({'score': score, 'try': t, 'cold': Cs, 'hot': Hs, 'cold_stats': sc, 'hot_stats': sh, 'crossings': x, 'miss': cm + hm,
                      'oc': oc, 'oh': oh, 'first': first, 'turn': turn})
    cands.sort(key=lambda c: c['score']); best = cands[0]
    seen = set()
    for c in cands[:3]:                                  # 前幾名各做一次局部改進
        key = (c['first'], c['turn'], tuple(c['oc']), tuple(c['oh']))
        if key in seen: continue
        seen.add(key)
        log(f"  改進 {c['try']}：")
        b = improve(router, root_c, cold_t, root_h, hot_t, c['first'], c['turn'], c['oc'], c['oh'], log=log)
        if b['score'] < best['score']: best = dict(b); best['try'] = (c['try'], '改進')
    return best


def improve(router, root_c, cold_t, root_h, hot_t, first, turn, order_c, order_h, log=print, rounds=3):
    """局部改進：把某個出水口挪到最後接（拆掉它那支、接到已經長好的整棵樹上），總當量變小就留下；直到沒有改進。
    貪心法先接的出水口走的是「從進水點到它」的最短路，可能橫穿客廳；其他出水口再接上去就整棵樹都歪了（2026-10-21 精工 主卫馬桶）"""
    HB=router.drop_cells([root_h]+[x[1] for x in hot_t])
    def build(oc, oh):
        if first == 'hot':
            hp, hnet, hm = router.tree(root_h, hot_t, oh, turn); cp, cnet, cm = router.tree(root_c, cold_t, oc, turn, avoid=hnet, block=HB)
        else:
            cp, cnet, cm = router.tree(root_c, cold_t, oc, turn, block=HB); hp, hnet, hm = router.tree(root_h, hot_t, oh, turn, avoid=cnet)
        Cs = attach(tidy(router.segs(cp), [root_c] + [x[1] for x in cold_t]), [root_c] + [x[1] for x in cold_t])
        Hs = attach(tidy(router.segs(hp), [root_h] + [x[1] for x in hot_t]), [root_h] + [x[1] for x in hot_t])
        sc, sh = stats(Cs), stats(Hs); x = len(crossings(Cs, Hs))
        score = equiv(sc) + equiv(sh) + cross_cost(router, Cs, Hs) + placement(router, Cs + Hs) + (1e9 if cm or hm else 0)
        return {'score': score, 'cold': Cs, 'hot': Hs, 'cold_stats': sc, 'hot_stats': sh, 'crossings': x, 'miss': cm + hm, 'oc': oc, 'oh': oh}
    best = build(order_c, order_h); n0 = best['score']
    for _ in range(rounds):
        better = False
        for which in ('c', 'h'):
            O = best['oc'] if which == 'c' else best['oh']
            for k in range(len(O) - 1):
                O2 = O[:k] + O[k + 1:] + [O[k]]
                cand = build(O2, best['oh']) if which == 'c' else build(best['oc'], O2)
                if cand['score'] < best['score'] - 1: best = cand; better = True; break
        if not better: break
    log(f'  局部改進：當量 {n0 / 1000:.2f} → {best["score"] / 1000:.2f} m')
    return best


def split_cross(X, floor_polys):
    """交叉點分成 (吊頂內, 地下)：吊頂內熱管吊在冷管上方就過去了，不用過橋彎；地下同一層才要（使用者 2026-10-21）"""
    from rooms import inside
    low = [p for p in X if any(inside(p, P) for P in floor_polys)]
    return [p for p in X if p not in low], low


def placement(router, segs, step=50):
    """位置的代價（mm 當量）：臥室、書房、衣帽間、陽台吊頂上每走 1 mm 加 3；客廳、臥室離牆超過 600（邊吊外）加 2。
    和走管時的格子代價同一套規則，最後比方案時也要算，不然穿臥室中間的方案只要短就會贏（2026-10-21 主管橫穿臥室）"""
    G, P = router.G, router.P; extra = 0.0
    for a, b in segs:
        L = math.dist(a, b); n = max(1, int(L / step))
        for k in range(n):
            t = (k + 0.5) / n; i, j = G.ij((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            if not (0 <= i < G.nx and 0 <= j < G.ny): continue
            kk = j * G.nx + i
            extra += (3 if P.bed[kk] else 0) * L / n + (2 if router.center[kk] else 0) * L / n
    return extra


def cross_cost(router, Cs, Hs):
    """交叉的代價：只有地下（陽台）的交叉要過橋彎，算當量；吊頂內不算"""
    top, low = split_cross(crossings(Cs, Hs), getattr(router, 'floor_polys', []))
    return len(low) * rules.EQ_CROSS


def crossings(A, B):
    """冷熱管十字交叉的點（要過橋彎）"""
    out = []
    for a, b in A:
        for c, d in B:
            h1 = abs(a[1] - b[1]) < 1; h2 = abs(c[1] - d[1]) < 1
            if h1 == h2: continue
            (p, q), (r, s) = ((a, b), (c, d)) if h1 else ((c, d), (a, b))
            y = p[1]; x = r[0]
            if min(p[0], q[0]) + 1 < x < max(p[0], q[0]) - 1 and min(r[1], s[1]) + 1 < y < max(r[1], s[1]) - 1: out.append((x, y))
    return out


def tidy(segs, keep=(), tol=60):
    """格子路徑的收尾：差不到 tol 的平行線併成一條（格子中心和出水口真位置差半格造成的小折），重疊的去掉。
    keep = 不能動的點（出水口、進水點）：它們的 x、y 優先當代表值"""
    def groups(vals, pref):
        vals = sorted(set(vals)); out = {}; cur = []
        def flush():
            if not cur: return
            P = [v for v in pref if cur[0] - tol <= v <= cur[-1] + tol]
            rep = P[0] if P else sum(cur) / len(cur)
            for v in cur: out[v] = rep
        for v in vals:
            if cur and v - cur[-1] > tol: flush(); cur = []
            cur.append(v)
        flush(); return out
    V = [a[0] for a, b in segs if abs(a[0] - b[0]) < 1]; H = [a[1] for a, b in segs if abs(a[1] - b[1]) < 1]
    gx = groups(V + [p[0] for p in keep], [p[0] for p in keep]); gy = groups(H + [p[1] for p in keep], [p[1] for p in keep])
    fx = lambda x: min(gx.items(), key=lambda kv: abs(kv[0] - x))[1] if gx and min(abs(k - x) for k in gx) <= tol else x
    fy = lambda y: min(gy.items(), key=lambda kv: abs(kv[0] - y))[1] if gy and min(abs(k - y) for k in gy) <= tol else y
    S = [((fx(a[0]), fy(a[1])), (fx(b[0]), fy(b[1]))) for a, b in segs]
    S = [s for s in S if math.dist(*s) > 1]
    # 重疊：每條水平線 / 豎線上把區間合併，再在所有節點處切開
    nodes = {p for s in S for p in s}
    out = []
    for horiz in (True, False):
        lines = defaultdict(list)
        for a, b in S:
            if horiz and abs(a[1] - b[1]) < 1: lines[a[1]].append(tuple(sorted((a[0], b[0]))))
            elif not horiz and abs(a[0] - b[0]) < 1: lines[a[0]].append(tuple(sorted((a[1], b[1]))))
        for c, iv in lines.items():
            iv.sort(); merged = []
            for lo, hi in iv:
                if merged and lo <= merged[-1][1] + 1: merged[-1][1] = max(merged[-1][1], hi)
                else: merged.append([lo, hi])
            for lo, hi in merged:
                cuts = sorted({lo, hi} | {(p[0] if horiz else p[1]) for p in nodes if abs((p[1] if horiz else p[0]) - c) < 1 and lo < (p[0] if horiz else p[1]) < hi})
                for u, v in zip(cuts, cuts[1:]):
                    out.append(((u, c), (v, c)) if horiz else ((c, u), (c, v)))
    out += [s for s in S if abs(s[0][0] - s[1][0]) >= 1 and abs(s[0][1] - s[1][1]) >= 1]
    return out


# ------------------------------------------------------------------ 主管 + 直分支（使用者 2026-10-21 的思路）
# 先定一對筆直的冷熱主管（並排，間距 PAIR_GAP），每個出水口從主管直直拉一根支管；彎頭最少、接口最少、好施工好檢修。
# 做法：橫的、豎的主管位置每 100 試一次，先用格子代價快速估分（主管 + 每根直支管），不合法的（出戶外、在牆身裡順著走）丟掉；
# 估分前幾名再用格子最短路真的接（主管當成已經長好的樹，出水口接上去，接不直的會自己繞），和其他接法一起比。
PAIR_GAP = 150


def _line_cells(G, a, b):
    """直線（橫或豎）經過的格子"""
    (i0, j0), (i1, j1) = G.ij(a), G.ij(b)
    if j0 == j1: return [(i, j0) for i in range(min(i0, i1), max(i0, i1) + 1)]
    return [(i0, j) for j in range(min(j0, j1), max(j0, j1) + 1)]


def _walk_cost(R, cells):
    """沿一串格子的代價；出戶外或在牆身裡連走超過 wall_run -> None"""
    G, P = R.G, R.P; c = 0; w = 0
    for i, j in cells:
        if not P.ok(i, j): return None
        k = j * G.nx + i
        w = w + 1 if P.wall[k] else 0
        if w > 8: return None
        c += P.cost(i, j, ())
    return c


def _trunk_est(R, horiz, c, root, pts):
    """主管在 y=c（horiz）或 x=c，從進水點的投影拉到最遠出水口的投影 -> (估分, 主管兩端) 或 None"""
    G = R.G
    along = [root[0 if horiz else 1]] + [p[0 if horiz else 1] for p in pts]
    a = (min(along), c) if horiz else (c, min(along)); b = (max(along), c) if horiz else (c, max(along))
    tc = _walk_cost(R, _line_cells(G, a, b))
    if tc is None: return None
    total = tc
    for p in [root] + list(pts):
        q = (p[0], c) if horiz else (c, p[1])
        bc = _walk_cost(R, _line_cells(G, p, q))
        if bc is None: bc = 3 * (abs(p[0] - q[0]) + abs(p[1] - q[1])) / G.c + 40   # 直的過不去：真接時會繞，估貴一點
        total += bc + R.P.wall_cost * 0                                              # 每根支管一個三通，各方案一樣多，不加
    return total, (a, b)


def trunk_candidates(R, root_c, cold_pts, root_h, hot_pts, step=100, keep=8):
    """-> 前 keep 名 [(估分, horiz, 冷主管 (a, b), 熱主管 (a, b))]"""
    xs = [p[0] for p in cold_pts + hot_pts + [root_c, root_h]]; ys = [p[1] for p in cold_pts + hot_pts + [root_c, root_h]]
    out = []
    for horiz in (True, False):
        lo, hi = (min(ys), max(ys)) if horiz else (min(xs), max(xs))
        c = lo - 1000
        while c <= hi + 1000:
            for side in (1, -1):                       # 熱管在冷管哪一邊（平面上）
                ec = _trunk_est(R, horiz, c, root_c, cold_pts); eh = _trunk_est(R, horiz, c + side * PAIR_GAP, root_h, hot_pts)
                if ec and eh: out.append((ec[0] + eh[0], horiz, ec[1], eh[1]))
            c += step
    out.sort(key=lambda t: t[0])
    pick = []
    for t in out:                                      # 太近的（< 400）只留一個，候選才有差別
        if all(t[1] != u[1] or abs(t[2][0][1 if t[1] else 0] - u[2][0][1 if u[1] else 0]) >= 400 for u in pick): pick.append(t)
        if len(pick) >= keep: break
    return pick


def _tree_from(R, trunk, root, targets, turn, avoid=(), block=()):
    """主管（直線 (a, b) 或一串格子）當成已經長好的樹，進水點和出水口接上去（離主管近的先接）"""
    G = R.G
    cells = list(trunk) if isinstance(trunk, list) else [c for c in _line_cells(G, *trunk)]
    net = {R.cid(c) for c in cells}
    near_save = R.near
    if avoid:                                          # 冷熱並排的優惠，照 tree() 的做法
        R.near = set()
        for k in avoid:
            i, j = k % G.nx, k // G.nx
            for d in (2, 3):
                for di, dj in ((d, 0), (-d, 0), (0, d), (0, -d)): R.near.add((j + dj) * G.nx + i + di)
        R.near -= set(avoid)
    paths = [('trunk', G.xy(*cells[0]), cells)]; miss = []
    R.block = set(block)
    T = [('root', root, None)] + list(targets)
    pts = [G.xy(*c) for c in cells[::4]] or [G.xy(*cells[0])]
    T.sort(key=lambda t: min(abs(t[1][0] - q[0]) + abs(t[1][1] - q[1]) for q in pts))
    for t in T:
        q = R.snap(t[1], t[2] if len(t) > 2 else None) or R.snap(t[1])
        if not q: miss.append(t[0]); continue
        cl = R.P.connect(q, net, avoid=avoid, turn=turn)
        if not cl: miss.append(t[0]); continue
        paths.append((t[0], t[1], cl)); net |= {R.cid(c) for c in cl}
    R.near = near_save if not avoid else set(); R.block = set()
    return paths, net, miss


def path_trunks(R, root_c, cold_t, root_h, hot_t, far=4, turns=(60, 150)):
    """沿走得通的路拉主管（像人一樣順著走廊）：從進水點到最遠的幾個出水口走最便宜的路，拐彎代價很大，所以只在必要時拐；
    熱水主管跟著冷水主管並排。-> [(名稱, 冷主管格子, 熱主管格子)]"""
    G = R.G; out = []
    sc0 = G.ij(R.snap(root_c)); sh0 = G.ij(R.snap(root_h))
    F = sorted(cold_t, key=lambda t: -(abs(t[1][0] - root_c[0]) + abs(t[1][1] - root_c[1])))[:far]
    for t in F:
        q = R.snap(t[1], t[2] if len(t) > 2 else None) or R.snap(t[1])
        if not q: continue
        for turn in turns:
            cc = R.P.connect(q, {R.cid(sc0)}, turn=turn)
            if not cc: continue
            # 熱水主管：從熱水進水點，接到「冷水主管旁邊那一排」最遠的那頭，並排優惠
            avoid = {R.cid(c) for c in cc}
            R.near = set()
            for k in avoid:
                i, j = k % G.nx, k // G.nx
                for d in (2, 3):
                    for di, dj in ((d, 0), (-d, 0), (0, d), (0, -d)): R.near.add((j + dj) * G.nx + i + di)
            R.near -= avoid
            end = cc[0]                                   # 冷主管在出水口那頭
            hq = min((c for c in R.near if R.P.ok(c % G.nx, c // G.nx) and not R.P.wall[c]), key=lambda c: abs(c % G.nx - end[0]) + abs(c // G.nx - end[1]), default=None)
            hc = R.P.connect(G.xy(hq % G.nx, hq // G.nx), {R.cid(sh0)}, avoid=avoid, turn=turn) if hq is not None else None
            R.near = set()
            if hc: out.append((f'順路主管 到{t[0]} 拐彎代價{turn}', cc, hc))
    return out


def optimise_trunk(R, root_c, cold_t, root_h, hot_t, log=print, keep=4, turn=16):
    """主管 + 直分支：直線主管（估分前 keep 名）+ 順路主管，各自真的接，回傳最好的（格式同 optimise）"""
    C = [(f'{"橫" if h else "豎"}直主管 {"y" if h else "x"}={tc[0][1 if h else 0]:.0f}', tc, th)
         for est, h, tc, th in trunk_candidates(R, root_c, [t[1] for t in cold_t], root_h, [t[1] for t in hot_t], keep=keep)]
    C += path_trunks(R, root_c, cold_t, root_h, hot_t)
    best = None; HB = R.drop_cells([root_h] + [x[1] for x in hot_t])
    for where, tc, th in C:
        tcells = list(tc) if isinstance(tc, list) else _line_cells(R.G, *tc)
        if any(R.cid(c) in HB for c in tcells): log(f'  {where}: 冷水主管經過熱水立管位置（會穿模），不用'); continue
        hp, hnet, hm = _tree_from(R, th, root_h, hot_t, turn)
        cp, cnet, cm = _tree_from(R, tc, root_c, cold_t, turn, avoid=hnet, block=HB)
        Cs = tidy(R.segs(cp), [root_c] + [x[1] for x in cold_t]); Hs = tidy(R.segs(hp), [root_h] + [x[1] for x in hot_t])
        Cs = attach(prune(Cs, [root_c] + [x[1] for x in cold_t]), [root_c] + [x[1] for x in cold_t])
        Hs = attach(prune(Hs, [root_h] + [x[1] for x in hot_t]), [root_h] + [x[1] for x in hot_t])
        sc, sh = stats(Cs), stats(Hs); x = len(crossings(Cs, Hs))
        pl = placement(R, Cs + Hs)
        score = equiv(sc) + equiv(sh) + cross_cost(R, Cs, Hs) + pl + (1e9 if cm or hm else 0)
        log(f'  {where}: 冷 {sc["length"] / 1000:.2f} m 彎 {sc["bends"]} 三通 {sc["tees"]} | 熱 {sh["length"] / 1000:.2f} m 彎 {sh["bends"]} 三通 {sh["tees"]} | '
            f'交叉 {x} | 位置加價 {pl / 1000:.2f} -> 總分 {score / 1000:.2f} m' + (f' 接不到 {cm + hm}' if cm or hm else ''))
        if best is None or score < best['score']:
            best = {'score': score, 'try': ('主管+直分支', where), 'cold': Cs, 'hot': Hs, 'cold_stats': sc, 'hot_stats': sh, 'crossings': x, 'miss': cm + hm}
    return best


def prune(segs, keep, tol=8):
    """主管兩頭超出最後一個分支的那段（沒有出水口接在上面）剪掉：反覆刪掉「端點不是出水口」的管段"""
    # 「是不是出水口」按距離判斷，不按取整格：管端離出水口 1–2 mm 剛好跨格時會被當成死頭，整支被剝掉（2026-10-25 测试图 卫生间2）
    keep = list(keep)
    S = split_at_tees(list(segs) + [(k, k) for k in keep], tol)   # 出水口在管身上：先在那裡切開，只剪掉超出最後一個出水口的那一小截（2026-10-25 测试图 卫生间2 整支被剪掉）
    S = [x for x in S if x[0] != x[1]]
    kept = lambda p: any(abs(p[0] - k[0]) <= tol and abs(p[1] - k[1]) <= tol for k in keep)
    reps = {}                                           # 距離 tol 以內算同一點（不用取整格：跨格的兩個端點會被當成不相連）
    def canon(p):
        gx, gy = int(p[0] // tol), int(p[1] // tol)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for q in reps.get((gx + dx, gy + dy), ()):
                    if abs(p[0] - q[0]) <= tol and abs(p[1] - q[1]) <= tol: return q
        reps.setdefault((gx, gy), []).append(p); return p
    S = [(canon(a), canon(b)) for a, b in S]; S = [x for x in S if x[0] != x[1]]
    while True:
        deg = defaultdict(int)
        for a, b in S: deg[a] += 1; deg[b] += 1
        dead = [s for s in S if any(deg[p] == 1 and not kept(p) for p in s)]
        if not dead: return S
        S = [s for s in S if s not in dead]


def attach(segs, pts, tol=2):
    """每個出水口、起點一定要接在管上（使用者 2026-10-25 看 3D：管子斷開）：格子取整、收尾併線後，
    有的端點離出水口差幾公分；離最近的管 > tol 就補一段直角管接上"""
    S = list(segs)
    def near(p):
        best = None
        for a, b in S:
            L2 = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2
            t = 0 if L2 == 0 else max(0, min(1, ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / L2))
            q = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])); d = math.dist(p, q)
            if best is None or d < best[0]: best = (d, q)
        return best
    for p in pts:
        nb = near(p)
        if not nb or nb[0] <= tol: continue
        q = nb[1]
        if abs(p[0] - q[0]) < 1 or abs(p[1] - q[1]) < 1: S.append((p, q))
        else: S += [(p, (q[0], p[1])), ((q[0], p[1]), q)]
    return prune(S, pts)                                # 接上之後，原來那頭多出的一小截（不接任何出水口）剪掉
