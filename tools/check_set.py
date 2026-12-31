"""整套檢查: per sheet layer counts, plain furniture rectangles, recognition on 平面布置, text clashes.
.venv/bin/python tools/check_set.py 项目/<名>/整套   （make_set 的輸出資料夾：有 整套.dxf 和 case.json）"""
import os, sys, subprocess
from collections import Counter
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, 'tools')]
import ezdxf, model
import json
CASE = sys.argv[1]; SRC = os.path.join(CASE, '整套.dxf')
W = tuple(json.load(open(os.path.join(CASE, 'case.json')))['win']); D = 30000
NAMES = ['量房', '平面布置', '平面尺寸', '天花', '天花尺寸', '灯具', '开关', '插座', '地面']
doc = ezdxf.readfile(SRC); a = doc.audit(); ms = doc.modelspace()
print('audit errors', len(a.errors), 'fixes', len(a.fixes), '| 家具外框 color', doc.layers.get('家具外框').color, '家具内线', doc.layers.get('家具内线').color)
def cx(e):
    try:
        if e.dxftype() == 'LWPOLYLINE': P = [p[:2] for p in e.get_points()]; return sum(p[0] for p in P) / len(P), sum(p[1] for p in P) / len(P)
        if e.dxftype() == 'LINE': return (e.dxf.start.x + e.dxf.end.x) / 2, e.dxf.start.y
        if e.dxftype() in ('TEXT', 'MTEXT', 'INSERT', 'CIRCLE', 'ARC'): p = e.dxf.insert if e.dxf.hasattr('insert') else e.dxf.center; return p.x, p.y
        if e.dxftype() == 'SPLINE': p = e.fit_points[0] if len(e.fit_points) else e.control_points[0]; return p[0], p[1]
        if e.dxftype() == 'DIMENSION': p = e.dxf.defpoint; return p.x, p.y
    except Exception: return None
per = [Counter() for _ in NAMES]
for e in ms:
    p = cx(e)
    if not p: continue
    k = int((p[0] - W[0]) // D)
    if 0 <= k < 9 and W[1] <= p[1] <= W[3]: per[k][e.dxf.layer] += 1
for k, n in enumerate(NAMES):
    c = per[k]; print(f'{k} {n:6s} wall(0) {c["0"]:3d}  外框 {c["家具外框"]:3d}  内线 {c["家具内线"]:4d}  dims {sum(1 for e in ms.query("DIMENSION") if (cx(e) or (0, 0))[0] // 1 and 0 <= int(((cx(e) or (1e9, 0))[0] - W[0]) // D) == k):3d}')
# plain rectangles on 平面布置: a closed 4-corner outline with nothing inside
win = tuple(v + (D if i % 2 == 0 else 0) for i, v in enumerate(W))
M = model.build(SRC, win)
plain = [i for i in M['furniture'] if i['n'] == 1 and not i['type'].startswith('part')]
print('plain rectangles', len(plain), [(i['type'], i['room'], i['size']) for i in plain])
print('recognised:', ', '.join(f"{i['type']}@{i['room']}" for i in M['furniture'] if not i['type'].startswith('part') and i['type'] != 'unknown'))
print('unknown:', [(i['room'], i['size']) for i in M['furniture'] if i['type'] == 'unknown'])
for k in range(9):
    w = [str(v + (k * D if i % 2 == 0 else 0)) for i, v in enumerate(W)]
    r = subprocess.run([sys.executable, os.path.join(ROOT, 'tools/cad.py'), 'clash', SRC, '--win', *w], capture_output=True, text=True).stdout.strip().splitlines()
    print(k, NAMES[k], 'clash:', r[0] if r else '-')
