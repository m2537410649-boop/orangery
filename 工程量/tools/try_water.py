import sys, json, time, os, math
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qto import water, pipes_in, paths
from dxf import load
import sheets, rooms
cfg = json.load(open(sys.argv[1])); W = cfg['water']
D = load(os.path.join(paths.CAD, cfg['dxf'])); S = sheets.find(D); R = rooms.Rooms(D, S)
P = pipes_in.drawn(D, R, W); st = {}; O = {}
for k in ('cold', 'hot'):
    st[k] = water.stats(P[k]['segs'])
    O[k] = pipes_in.outlets(st[k]['ends'], pipes_in.marks(D, R, W.get(k[0] == 'c' and 'cold_marks' or 'hot_marks', [])))
    print(k, round(st[k]['length']), 'outlets', len(O[k]), 'of ends', len(st[k]['ends']))
    for p in O[k]:
        r = R.nearest(p); print('   ', [round(v) for v in p], r and r['name'])
# ---- optimise
Pw = R.walls_sheet; dx, dy = R.shift(R.poly_from)
sh = lambda p: (p[0] + dx, p[1] + dy)
walls = [(sh(a), sh(b)) for a, b in Pw['walls']]
polys = [[sh(p) for p in r['poly']] for r in Pw['rooms'] + Pw['unnamed']]
gates = [(sh(o['a']), sh(o['b'])) for o in Pw['openings']]
import re
beds = [r['poly'] for r in R.rooms if r['poly'] and re.search('卧|臥|衣帽|书房|客房', r['name'])]
xs = [p[0] for s in walls for p in s]; ys = [p[1] for s in walls for p in s]
win = (min(xs) - 500, min(ys) - 500, max(xs) + 500, max(ys) + 500)
t0 = time.time(); RT = water.Router(walls, win, polys, gates, beds=beds, cell=50); print('grid', RT.G.nx, RT.G.ny, round(time.time() - t0, 1), 's')
def kind(p): r = R.nearest(p); return water.room_kind(r and r['name'])
src = lambda L: [p for p in L if kind(p) == 'other']
rc = src(O['cold']); rh = src(O['hot']); print('roots', rc, rh)
ct = [('c', p) for p in O['cold'] if p not in rc]; ht = [('h', p) for p in O['hot'] if p not in rh]
t0 = time.time()
B = water.optimise(RT, rc[0], ct, rh[0], ht)
print('best', B['try'], round(B['score']), round(time.time() - t0), 's')
import pickle; pickle.dump({'B': B, 'st': st, 'O': O, 'win': win, 'walls': walls}, open('out/jg_water.pkl', 'wb'))
