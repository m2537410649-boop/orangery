"""水管算量：一個網絡（原圖或最優）-> 材料數量表 + 管卡位置。

走法（rules.RUN，使用者 2026-10-21）：水平管走吊頂；陽台（rules.FLOOR_ROOMS）走地下——
管子在吊頂裡走到陽台邊，在牆裡轉下到地面，地下走到出水口再轉上。
"""
import math, re
import rules
from . import water


def outlets_info(O, R):
    """每個出水口：房間、用途（我判斷的）、冷/熱、高度、走頂還是走地"""
    out = []
    for kind in ('cold', 'hot'):
        other = O['hot' if kind == 'cold' else 'cold']
        for p in O[kind]:
            r = R.nearest(p); name = r['name'] if r else '?'; rk = water.room_kind(name)
            pair = any(math.dist(p, q) < 400 for q in other)
            use = '进水/热水器' if rk == 'other' else water.classify(p, r, pair, rk)
            out.append({'kind': kind, 'room': name, 'use': use, 'pt': p, 'H': rules.OUTLET_H.get(use, 800), 'source': rk == 'other',
                        'floor': bool(re.search(rules.FLOOR_ROOMS, name))})
    return out


def riser(o):
    """出水口那段豎管長：走頂 = 吊頂高 − 出水口高；陽台走地 = 出水口高"""
    return o['H'] if o['floor'] else rules.CEILING_RUN_H - o['H']


def vcount(V, spacing=None):
    """一段豎管的管卡數（兩端離管件 150，中間 ≤ spacing）"""
    return len(water.clamp_points([{'a': (0, 0), 'b': (0, V)}], spacing or rules.CLAMP_RISER)) if V > 0 else 0


def vnodes(segs, pts, tol=8):
    """立管從平面管網哪裡轉下去：每個點 -> 'elbow'（管子在這裡到頭，轉下＝彎頭）/ 'tee'（管子還往前走或在這裡拐彎，
    轉下的那根是分支＝三通）/ 'tee+'（這裡本來就是平面三通，再加一根往下＝四通，按多 1 個三通算）。
    回傳 [(點, 類型, 平面上是不是彎頭)]：平面彎頭的點加了往下那根就變三通，平面彎頭要少算 1 個（使用者 2026-10-25：垂直方向的彎頭、三通都沒算）"""
    S = water.split_at_tees(list(segs), tol); nbr = {}
    for a, b in S:
        for p, q in ((a, b), (b, a)): nbr.setdefault(water._key(p, tol), []).append((q[0] - p[0], q[1] - p[1]))
    out = []
    for p in pts:
        D = nbr.get(water._key(p, tol))
        if D is None:                                   # 不在節點上：在某段管子中間 -> 直通，三通
            on = any(_dseg(p, s) < tol for s in S)
            out.append((p, 'tee' if on else 'elbow', False)); continue
        if len(D) == 1: out.append((p, 'elbow', False))
        elif len(D) == 2:
            u, v = D; bend = abs(u[0] * v[1] - u[1] * v[0]) > 1e-6 * math.hypot(*u) * math.hypot(*v)
            out.append((p, 'tee', bend))
        else: out.append((p, 'tee+', False))
    return out


def _dseg(p, s):
    (ax, ay), (bx, by) = s; L2 = (bx - ax) ** 2 + (by - ay) ** 2
    t = 0 if L2 == 0 else max(0, min(1, ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / L2))
    return math.dist(p, (ax + t * (bx - ax), ay + t * (by - ay)))


def network(cold, hot, outs, floor_polys, hops=None):
    """cold / hot: 平面管段 -> {'rows': 數量表, 'clamps': {名稱: [點]}, 'trans': [轉換點], 'zones': {...}}"""
    taps = [o for o in outs if not o['source']]
    X_top, X_low = water.split_cross(water.crossings(cold, hot), floor_polys)
    Z = {}; CL = {}; T = []
    for k, segs in (('cold', cold), ('hot', hot)):
        top, low, tr = water.split_zones(segs, floor_polys)
        st_all = water.stats(segs); st_top = water.stats(top) if top else None; st_low = water.stats(low) if low else None
        sp = rules.CLAMP_COLD if k == 'cold' else rules.CLAMP_HOT
        Z[k] = {'all': st_all, 'top': top, 'low': low, 'trans': tr}
        CL[f'{k}_top'] = water.merge_close(water.clamp_points(st_top['runs'], sp)) if st_top else []
        CL[f'{k}_low'] = water.merge_close(water.clamp_points(st_low['runs'], sp)) if st_low else []
        T += [(k, p) for p in tr]
    L = lambda segs: sum(math.dist(a, b) for a, b in segs) / 1000
    rc = sum(riser(o) for o in taps if o['kind'] == 'cold') / 1000; rh = sum(riser(o) for o in taps if o['kind'] == 'hot') / 1000
    drop = len(T) * rules.CEILING_RUN_H / 1000                       # 陽台：吊頂轉下牆到地面
    total = L(cold) + L(hot) + rc + rh + drop
    alt_floor = L(cold) + L(hot) + sum(o['H'] for o in taps) / 1000  # 全部走地（比較用）
    nc = sum(o['kind'] == 'cold' for o in taps); nh = len(taps) - nc
    st_c, st_h = Z['cold']['all'], Z['hot']['all']
    riser_cl = sum(vcount(riser(o)) for o in taps) + sum(vcount(rules.CEILING_RUN_H) for _ in T)
    nfl = sum(o['floor'] for o in taps)
    # 立管接口：出水口和起點（進水、熱水器）在平面管網上的位置決定是彎頭還是三通
    srcs = [o for o in outs if o['source']]
    VN = []
    for k, segs in (('cold', cold), ('hot', hot)):
        pts = [o for o in taps + srcs if o['kind'] == k]
        for (p, t, bend), o in zip(vnodes(segs, [o['pt'] for o in pts]), pts): VN.append({'pt': p, 'type': t, 'bend': bend, 'kind': k, 'o': o})
    v_elbow = sum(v['type'] == 'elbow' for v in VN); v_tee = sum(v['type'] in ('tee', 'tee+') for v in VN); fix = sum(v['bend'] for v in VN)
    src_rise = sum(rules.CEILING_RUN_H - rules.SOURCE_H[o['kind']] for o in srcs) / 1000
    total += src_rise
    rows = [
        ('冷水管 吊顶内水平', rules.PIPE, 'm', L(Z['cold']['top']), '平面上量的'),
        ('热水管 吊顶内水平', rules.PIPE, 'm', L(Z['hot']['top']), '平面上量的'),
        ('冷水管 阳台地下水平', rules.PIPE, 'm', L(Z['cold']['low']), '阳台走地（使用者 2026-10-21）'),
        ('热水管 阳台地下水平', rules.PIPE, 'm', L(Z['hot']['low']), ''),
        ('冷水管 立管', rules.PIPE, 'm', rc, f'{nc} 个冷水出水口：吊顶 {rules.CEILING_RUN_H} 转下到出水口（阳台：地面转上）'),
        ('热水管 立管', rules.PIPE, 'm', rh, f'{nh} 个热水出水口'),
        ('阳台转下墙（吊顶→地面）', rules.PIPE, 'm', drop, f'{len(T)} 处，每处 {rules.CEILING_RUN_H / 1000:.1f} m'),
        ('进水 / 热水器 上到吊顶', rules.PIPE, 'm', src_rise, f'进水口 {rules.SOURCE_H["cold"]}、热水器出水 {rules.SOURCE_H["hot"]} 上到吊顶（高度我判断）'),
        ('管材合计', rules.PIPE, 'm', total, '水平 + 立管 + 转下墙 + 起点上到吊顶'),
        ('（比较）全部走地的管材合计', rules.PIPE, 'm', alt_floor, '不采用，只给你看差多少'),
        ('90°弯头（平面拐弯）', 'dn20', '个', st_c['bends'] + st_h['bends'] - fix, '平面上方向改变的点' + (f'（其中 {fix} 处同时有立管往下，算成三通）' if fix else '')),
        ('90°弯头（垂直：立管上下转弯）', 'dn20', '个', v_elbow + 2 * len(T),
         f'管子到头转下/转上：出水口和起点 {v_elbow} 个；阳台转下墙每处 2 个（共 {len(T)} 处）'),
        ('三通（平面分支）', 'dn20', '个', st_c['tees'] + st_h['tees'] + 2 * (st_c['crosses'] + st_h['crosses']), '平面上的分支点（四通按 2 个三通算）'),
        ('三通（垂直：立管从直管上分出）', 'dn20', '个', v_tee, '管子经过出水口还往前走（或在那里拐弯），往下那根是分支'),
        ('过桥弯（阳台地下冷热交叉）', 'dn20', '个', len(X_low), '地下同一层，交叉要过桥弯'),
        ('（不用管件）吊顶内冷热交叉', '', '处', len(X_top), '热水管吊在冷水管上方过去，不用过桥弯（GB 50242：上下平行时热水管在上，条号待核）'),
        ('内丝弯头', 'dn20×1/2"', '个', len(taps), '每个出水口 1 个'),
        ('堵头（打压用）', '1/2"', '个', len(taps) * rules.PLUGS_PER_OUTLET, '每个出水口 1 个'),
        ('吊卡（吊顶内水平管）', 'dn20 + 吊杆', '套', len(CL['cold_top']) + len(CL['hot_top']),
         f'每段直管离管件 {rules.CLAMP_END} 各 1，中间间距 ≤ 冷 {rules.CLAMP_COLD} / 热 {rules.CLAMP_HOT}；相距 <100 的合成 1 个'),
        ('管卡（阳台地面）', 'dn20', '个', len(CL['cold_low']) + len(CL['hot_low']), '同上间距'),
        ('管卡（墙内立管）', 'dn20', '个', riser_cl, f'立管间距 ≤ {rules.CLAMP_RISER}，两端离管件 {rules.CLAMP_END}'),
        ('出水口', '', '个', len(taps), f'冷 {nc} / 热 {nh}；阳台（走地）{nfl} 个'),
    ]
    return {'rows': rows, 'clamps': CL, 'trans': T, 'zones': Z, 'cross_top': X_top, 'cross_low': X_low, 'vnodes': VN}


def purchase(qty, unit, item):
    """採購數：管材加損耗後換成整根；管件加備用後取整"""
    if unit == 'm':
        m = qty * (1 + rules.LOSS_PIPE); return m, math.ceil(m * 1000 / rules.PIPE_STICK), '根（4 m）'
    n = math.ceil(qty * (1 + rules.LOSS_FIT)) if '出水口' not in item else qty
    return n, n, '个'
