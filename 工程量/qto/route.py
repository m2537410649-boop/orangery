"""冷熱水最省的走法：出圖（tools/gen_water.py）和算量（算水管.py）共用這一個，圖上的管就是採購單上的管（2026-10-27）。

    from qto import route
    N = route.best(R, outs, CEIL, ARCH, log=print)
    N['B']        # 走法：cold / hot 管段、cold_stats / hot_stats、crossings、miss、score、try
    N['NB']       # 數量：tw.network（吊頂內 / 陽台地下分段、管卡、轉下牆、rows = 採購清單）
    N['PB']       # 吊頂、碰梁檢查
    N['walls'], N['polys'], N['win'], N['floor_polys'], N['RT'], N['pipe_h']
R：rooms.Rooms / SeedRooms（房間表 + walls_sheet）；outs：出水口（takeoff_water.outlets_info 的格式，含 source 起點）；
CEIL：ceiling.from_sheet / from_config；ARCH：structure.read（沒有就 None）。座標 = R 的基準那張。
"""
import math, re
import rooms
import rules
from . import water, ceiling, structure, takeoff_water as tw
from . import scene as _sc

TRIES = [(o, t, 0, f) for f in ('hot', 'cold') for o in ('farthest', 'nearest', 'root') for t in (6, 10, 16)] + \
        [('random', 10, s, f) for f in ('hot', 'cold') for s in range(4)]


def dseg(p, s):
    (ax, ay), (bx, by) = s; L2 = (bx - ax) ** 2 + (by - ay) ** 2
    t = 0 if L2 == 0 else max(0, min(1, ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / L2))
    return math.dist(p, (ax + t * (bx - ax), ay + t * (by - ay)))


def best(R, outs, CEIL, ARCH=None, pipe_height='auto', log=print, tries=TRIES, src_c=None, src_h=None):
    """src_c / src_h：進水點、熱水器出水口（None = outs 裡的 source）"""
    Pw = R.walls_sheet; dx, dy = R.shift(R.poly_from); sh = lambda p: (p[0] + dx, p[1] + dy)
    walls = [(sh(a), sh(b)) for a, b in Pw['walls']]
    polys = [[sh(p) for p in r['poly']] for r in Pw['rooms'] + Pw['unnamed']]
    gates = [(sh(o['a']), sh(o['b'])) for o in Pw['openings']]
    beds = [r['poly'] for r in R.rooms if r['poly'] and re.search('卧|臥|衣帽|书房|客房', r['name'])]
    floor_polys = [r['poly'] for r in R.rooms if r['poly'] and re.search(rules.FLOOR_ROOMS, r['name'])]
    beds += floor_polys                               # 陽台走地下：只讓去陽台出水口的支管進去，主管不從陽台繞（4 倍長）
    xs = [p[0] for s in walls for p in s]; ys = [p[1] for s in walls for p in s]
    win = (min(xs) - 500, min(ys) - 500, max(xs) + 500, max(ys) + 500)
    edge_rooms = [P_ for P_ in polys if not any(rooms.inside(r['seed'], P_) and re.search(rules.FULL_CEILING_ROOMS, r['name']) for r in R.rooms)]
    RT = water.Router(walls, win, polys, gates, beds=beds, cell=50, edge_rooms=edge_rooms, ceiling=CEIL)
    RT.floor_polys = floor_polys                       # 只有陽台地下的冷熱交叉要過橋彎

    def rpoly(p):
        # 出水口只接它自己那間裡的格子：含它的那間；出水口畫在牆面上（不在任何一間裡）就取邊離它最近的那間——
        # 包括沒寫房名的空間（精工 主卫的淋浴間沒房名，2026-10-21 被硬塞到牆另一邊的房間，管子多繞一段）
        def d_edge(P):
            return min(dseg(p, (P[k], P[(k + 1) % len(P)])) for k in range(len(P)))
        if any(rooms.inside(p, P) for P in polys): return next(P for P in polys if rooms.inside(p, P))
        return min(polys, key=d_edge)

    src_c = src_c or next(o['pt'] for o in outs if o['source'] and o['kind'] == 'cold')
    src_h = src_h or next(o['pt'] for o in outs if o['source'] and o['kind'] == 'hot')
    ct = [('冷', o['pt'], rpoly(o['pt'])) for o in outs if o['kind'] == 'cold' and not o['source']]
    ht = [('热', o['pt'], rpoly(o['pt'])) for o in outs if o['kind'] == 'hot' and not o['source']]
    log(f'試 {len(tries)} 種接法：')
    B = water.optimise(RT, src_c, ct, src_h, ht, tries=tries, log=log)
    log('主管 + 直分支（從可以走主管的位置裡挑）：')
    BT = water.optimise_trunk(RT, src_c, ct, src_h, ht, log=log)
    log(f'逐個接法最好 {B["score"] / 1000:.2f} m，主管+直分支最好 {BT["score"] / 1000:.2f} m（總分 = 當量 + 位置加價）')
    if BT['score'] < B['score']: B = BT
    if B['miss']: log(f'！最優走法有接不到的出水口：{B["miss"]}')
    log(f'最好：{B["try"]}；冷 {B["cold_stats"]["length"] / 1000:.2f} m、熱 {B["hot_stats"]["length"] / 1000:.2f} m、交叉 {B["crossings"]}')
    bad = RT.in_wall(B['cold']) + RT.in_wall(B['hot'])
    log(f'檢查 最優：在牆身裡順著走 > 400 的管段 {len(bad)} 處' + ''.join(f'\n   {[round(v) for v in a]} → {[round(v) for v in b]} 長 {L:.0f}' for a, b, L in bad))

    # 吊頂：管高按吊頂算（使用者 2026-10-25：固定 2600 的冷水管在 -300 邊吊裡撞龍骨）
    log('吊頂：' + '；'.join(CEIL.notes))
    if pipe_height == 'auto':
        top_c = water.split_zones(B['cold'], floor_polys)[0]; top_h = water.split_zones(B['hot'], floor_polys)[0]
        zc, slab_min = ceiling.need_height(CEIL, top_c + top_h)
        if zc:
            top = zc + _sc.HOT_UP + ceiling.PIPE_R
            rules.CEILING_RUN_H = zc
            log(f'管高（按吊頂算）：冷水 {zc}、熱水 {zc + _sc.HOT_UP}（最低吊頂面 + 龍骨 {ceiling.KEEL} + 管半徑 {ceiling.PIPE_R}）；'
                + (f'熱管頂 {top}，最低樓板 {slab_min}，' + ('放得下' if top <= slab_min - ceiling.HANGER else f'！放不下：差 {top - (slab_min - ceiling.HANGER)}，要局部降吊頂或冷熱並排不疊') if slab_min else ''))
    else:
        rules.CEILING_RUN_H = pipe_height

    # 數量（走吊頂，陽台走地下）和吊頂、碰梁檢查
    NB = tw.network(B['cold'], B['hot'], outs, floor_polys, B['crossings'])
    PB = ceiling.check(CEIL, top_pipes(NB))
    if ARCH: PB += structure.check(ARCH, structure.network_pipes(NB, outs))
    return {'B': B, 'NB': NB, 'PB': PB, 'RT': RT, 'walls': walls, 'polys': polys, 'win': win, 'floor_polys': floor_polys,
            'pipe_h': {'cold': rules.CEILING_RUN_H, 'hot': rules.CEILING_RUN_H + _sc.HOT_UP}}


def top_pipes(N):
    """吊頂內的水平管 [(kind, a, b, 管頂高)]，給 ceiling.check"""
    return [(k, a, b, _sc._z(k, 'top')) for k in ('cold', 'hot') for a, b in N['zones'][k]['top']]
