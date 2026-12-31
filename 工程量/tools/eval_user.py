"""使用者在 DXF 的 0 層畫的水管方案，用同一套規則算量、檢查，和原圖、最優比。
.venv/bin/python 工程量/tools/eval_user.py projects/x.json out/x_水管最优.dxf"""
import sys, os, json, math, re
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qto import water, pipes_in, paths, takeoff_water as tw
import rules
from dxf import load
import sheets, rooms
import ezdxf
cfg = json.load(open(sys.argv[1])); W = cfg['water']
D = load(os.path.join(paths.CAD, cfg['dxf'])); S = sheets.find(D); R = rooms.Rooms(D, S)
P = pipes_in.drawn(D, R, W); O = {}; st = {}
for k in ('cold', 'hot'):
    st[k] = water.stats(P[k]['segs']); O[k] = pipes_in.outlets(st[k]['ends'], pipes_in.marks(D, R, W.get(f'{k}_marks', [])))
outs = tw.outlets_info(O, R)
doc = ezdxf.readfile(sys.argv[2]); ms = doc.modelspace()
U = {'cold': [], 'hot': []}; amb = []
for e in ms.query('LINE[layer=="0"]'):
    s = ((e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)); c = e.dxf.color
    if c == 1: U['hot'].append(s)
    elif c == 5: U['cold'].append(s)
    else: amb.append(s)
for s in amb:                                     # 隨層顏色的短線：看它接的是冷還是熱出水口
    o = min(outs, key=lambda o: min(math.dist(o['pt'], p) for p in s))
    U[o['kind']].append(s); print(f'  隨層的線 {[round(v) for v in s[0]]} → {[round(v) for v in s[1]]} 接 {o["room"]}{o["use"]}（{"冷" if o["kind"] == "cold" else "热"}），算成{"冷" if o["kind"] == "cold" else "热"}水管')
# 出水口有沒有接上：每個出水口離同色的管 < 30
def dseg(p, s):
    (ax, ay), (bx, by) = s; L2 = (bx - ax) ** 2 + (by - ay) ** 2
    t = 0 if L2 == 0 else max(0, min(1, ((p[0] - ax) * (bx - ax) + (p[1] - ay) * (by - ay)) / L2)); return math.dist(p, (ax + t * (bx - ax), ay + t * (by - ay)))
for o in outs:
    d_same = min(dseg(o['pt'], s) for s in U[o['kind']]); d_other = min(dseg(o['pt'], s) for s in U['hot' if o['kind'] == 'cold' else 'cold'])
    flag = '' if d_same < 30 else f'  ← 沒接到{"冷" if o["kind"] == "cold" else "热"}水管（最近 {d_same:.0f}）' + (f'，接到的是{"热" if o["kind"] == "cold" else "冷"}水管' if d_other < 30 else '')
    if flag: print(f'  {o["room"]} {o["use"]} {"冷" if o["kind"] == "cold" else "热"} {[round(v) for v in o["pt"]]}{flag}')
# 牆身、交叉
Pw = R.walls_sheet; dx, dy = R.shift(R.poly_from); sh = lambda p: (p[0] + dx, p[1] + dy)
walls = [(sh(a), sh(b)) for a, b in Pw['walls']]; polys = [[sh(p) for p in r['poly']] for r in Pw['rooms'] + Pw['unnamed']]
gates = [(sh(o['a']), sh(o['b'])) for o in Pw['openings']]
xs = [p[0] for s in walls for p in s]; ys = [p[1] for s in walls for p in s]
win = (min(xs) - 500, min(ys) - 500, max(xs) + 500, max(ys) + 500)
RT = water.Router(walls, win, polys, gates, cell=50)
bad = RT.in_wall(U['cold']) + RT.in_wall(U['hot'])
X = water.crossings(U['cold'], U['hot'])
floor_polys = [r['poly'] for r in R.rooms if r['poly'] and re.search(rules.FLOOR_ROOMS, r['name'])]
N = tw.network(U['cold'], U['hot'], outs, floor_polys, len(X))
sc, sh_ = water.stats(U['cold']), water.stats(U['hot'])
eq = water.equiv(sc) + water.equiv(sh_) + len(X) * rules.EQ_CROSS
print(f'在牆身裡順著走 > 400：{len(bad)} 處' + ''.join(f'\n   {[round(v) for v in a]} → {[round(v) for v in b]} 長 {L:.0f}' for a, b, L in bad))
print(f'冷熱交叉 {len(X)} 處：' + ' '.join(str([round(v) for v in p]) for p in X))
# 經過哪些房間（主管）
for k in ('cold', 'hot'):
    L = max(U[k], key=lambda s: math.dist(*s)); seen = []
    n = int(math.dist(*L) / 200)
    for i in range(n + 1):
        p = (L[0][0] + (L[1][0] - L[0][0]) * i / n, L[0][1] + (L[1][1] - L[0][1]) * i / n); r = R.at(p); nm = r['name'] if r else '（牆/房外）'
        if not seen or seen[-1] != nm: seen.append(nm)
    print(f'{"冷" if k == "cold" else "热"}水主管經過：' + ' → '.join(seen))
print('\n項目 | 你的方案')
for it, spec, u, q, why in N['rows']: print(f'{it} | {q:.2f}' if u == 'm' else f'{it} | {q}')
print(f'當量長度 | {eq / 1000:.2f}')

# 檢查標記：另存一份，不動使用者的檔
if '检查' not in doc.layers: doc.layers.add('检查', color=6)
import fonts; HZ = fonts.style(doc)
T = lambda t, p: ms.add_text(t, height=120, dxfattribs={'layer': '检查', 'style': HZ, 'insert': (p[0] + 150, p[1] + 150)})
for p in X: ms.add_circle(p, 120, dxfattribs={'layer': '检查'}); T('冷热交叉', p)
for a, b, L in bad:
    m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2); ms.add_line(a, b, dxfattribs={'layer': '检查', 'lineweight': 50}); T(f'在墙身里顺着走 {L:.0f}', m)
for o in outs:
    if min(dseg(o['pt'], s) for s in U[o['kind']]) >= 30:
        ms.add_circle(o['pt'], 200, dxfattribs={'layer': '检查'}); T(('冷' if o['kind'] == 'cold' else '热') + '水没接到' + ('（进水点）' if o['source'] else f'（{o["use"]}）'), o['pt'])
out = sys.argv[2].replace('.dxf', '_你的方案检查.dxf'); doc.saveas(out)
a = ezdxf.readfile(out).audit(); print(f'-> {out}（檢查：錯 {len(a.errors)}、修 {len(a.fixes)}）')
