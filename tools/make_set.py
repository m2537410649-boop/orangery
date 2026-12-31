"""使用者已確認的布置稿 → 整套9張；自動初稿不能直接出整套。
.venv/bin/python tools/make_set.py --from-layout stage1.dxf --review layout.data.json --out 新資料夾

布置稿需有9張圖框，平面布置在第2張（既有stage1格式）。
先用place_layout設計／改圖；layout.data.json保存房名和潔具位置，使用者確認後才出後續圖。
確認綁DXF SHA256，CAD修改後舊確認失效。無確認、猜名、零潔具給水都停止。
--inlet/--heater仍用第1張底圖座標，給水會讀已確認資料，不再認一次家具。
輸出已有內容時拒絕覆蓋，來源只讀。研究最佳化與HTML3D已獨立到同層工程量计算。
"""
from pathlib import Path
import argparse, json, math, os, re, subprocess, sys, time
from concurrent.futures import ThreadPoolExecutor

from sheets import DRAFT_SHEET_PITCH as D

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, 'tools')]
PY = sys.executable


def find_win(path, pick=1):
    """the survey sheet: the leftmost cluster of wall lines, padded for the dims (bottom also for the notes).
    Every wall-like layer is clustered on its own; when the drawing has dimensions, only clusters carrying some count
    (2026-10-20: a table / legend on layer 0 out-scored the real wall layer 0-墙体 and was taken as the plan)"""
    import cad, plan
    E = cad.load(path)
    lays, score = plan.wall_layers(E)
    if not lays: return None, '找不到牆線（牆要畫成直線或多段線）'
    top = max(score.values())
    cand = sorted(ly for ly, v in score.items() if v >= 5000 and v >= 0.01 * top)
    dims = [e.pts[0] for e in E if e.typ == 'DIMENSION' and e.pts]
    groups = []
    for ly in cand:
        cells = {}
        for e in E:                         # wall segments on a 1.5 m grid; cells within 3 m are one plan
            if e.layer == ly and e.typ in ('LINE', 'LWPOLYLINE'):
                for (x0, y0), (x1, y1) in e.segs:
                    if abs(x1 - x0) + abs(y1 - y0) > 30000: continue          # frame borders, not walls
                    c = (int((x0 + x1) / 2 // 1500), int((y0 + y1) / 2 // 1500))
                    cells.setdefault(c, []).append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
        seen = set()
        for c in cells:
            if c in seen: continue
            seen.add(c); q = [c]; segs = []
            while q:
                u = q.pop(); segs += cells[u]
                for di in range(-2, 3):
                    for dj in range(-2, 3):
                        m = (u[0] + di, u[1] + dj)
                        if m in cells and m not in seen: seen.add(m); q.append(m)
            xs = sorted(v for s in segs for v in (s[0], s[2])); ys = sorted(v for s in segs for v in (s[1], s[3]))
            q2 = lambda v, f: v[int(f * (len(v) - 1))]                       # 2 %-98 %: a stray box or line does not widen it
            g = [q2(xs, .02), q2(xs, .98), q2(ys, .02), q2(ys, .98), len(segs), ly]
            g.append(sum(1 for x, y in dims if g[0] - 2500 <= x <= g[1] + 2500 and g[2] - 2500 <= y <= g[3] + 2500))
            groups.append(g)
    top = {ly: max([g[4] for g in groups if g[5] == ly] or [0]) for ly in cand}
    groups = [g for g in groups if g[4] >= max(20, 0.1 * top[g[5]]) and g[1] - g[0] > 3000 and g[3] - g[2] > 3000]
    md = max([g[6] for g in groups] or [0])
    if md >= 5: groups = [g for g in groups if g[6] >= max(5, 0.2 * md)]
    else: groups = [g for g in groups if g[5] in lays]                     # no dimensions anywhere: the old way
    rows = []                               # plans side by side (y ranges overlap) are one row of sheets
    for g in sorted(groups, key=lambda g: g[2]):
        r = next((r for r in rows if g[2] < max(h[3] for h in r) and g[3] > min(h[2] for h in r)), None)
        (r.append(g) if r else rows.append([g]))
    groups = sorted(max(rows, key=lambda r: sum(g[4] for g in r)), key=lambda g: g[0]) if rows else []
    if not groups: return None, '牆線太少，認不出平面'
    if pick > len(groups): return None, f'只找到 {len(groups)} 塊平面，沒有第 {pick} 塊'
    g = groups[pick - 1]
    if pick == 1:                           # a titled set (原始/量房): the plan inside that frame, wherever it sits (2026-10-27)
        import sheets
        s = sheets.find(E).get('survey')
        inside = [h for h in groups if s and s['win'][0] <= (h[0] + h[1]) / 2 <= s['win'][2] and s['win'][1] <= (h[2] + h[3]) / 2 <= s['win'][3]]
        if inside: g = inside[0]; pick = groups.index(g) + 1
    note = f'牆層 {g[5]}；找到 {len(groups)} 塊平面，用左起第 {pick} 塊（x {g[0]:.0f}–{g[1]:.0f}）' if len(groups) > 1 else f'牆層 {g[5]}'
    return [g[0] - 3000, g[2] - 6500, g[1] + 3000, g[3] + 3000], note


def anchor(e):
    """one point per entity, to decide whether it is on the survey sheet"""
    t = e.dxftype()
    try:
        if t == 'LINE': return e.dxf.start
        if t == 'LWPOLYLINE': return next(iter(e.get_points('xy')))
        if t in ('TEXT', 'MTEXT', 'INSERT'): return e.dxf.insert
        if t in ('CIRCLE', 'ARC', 'ELLIPSE'): return e.dxf.center
        if t == 'DIMENSION': return e.dxf.defpoint
        if t == 'HATCH':
            p = e.paths[0]
            return p.vertices[0] if hasattr(p, 'vertices') else p.edges[0].start
        if t == 'POLYLINE': return next(iter(e.points()))
        if t == 'SPLINE': return (e.control_points if len(e.control_points) else e.fit_points)[0]
    except Exception:
        return None
    return None


def norm_layers(doc, win):
    """the generators read the survey layers by name (walls 0, glass 玻璃, beams 房梁): map this drawing's own layers onto them"""
    import cad, plan
    ms = doc.modelspace()
    import tempfile; fd, tmp = tempfile.mkstemp(suffix='.dxf'); os.close(fd); doc.saveas(tmp)
    lays, _ = plan.wall_layers(cad.load(tmp)); os.remove(tmp)
    if not lays or set(lays) == {'0'}: return
    for e in ms:
        ly = e.dxf.layer
        new = '0' if ly in lays else '0-其他' if ly == '0' else '玻璃' if re.search('窗', ly) else '房梁' if re.search('梁', ly) else None
        if new and new != ly:
            if new not in doc.layers: doc.layers.add(new)
            e.dxf.layer = new


def extract(src, win, out):
    import ezdxf
    doc = ezdxf.readfile(src); ms = doc.modelspace(); n = 0
    for e in list(ms):
        p = anchor(e)
        if p is None or not (win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3]): ms.delete_entity(e)
        else: n += 1
    norm_layers(doc, win)
    import fonts; fonts.style(doc)
    doc.saveas(os.path.join(out, '量房.dxf'))
    json.dump({'name': os.path.basename(os.path.dirname(out)), 'win': win, 'source': os.path.abspath(src)},
              open(os.path.join(out, 'case.json'), 'w'), ensure_ascii=False)
    return n


BLOCK_SKIP = re.compile(r'^part of|unknown|chair|stool|lights|plant|kitchen counter')   # kitchen counter: model 把整段 U 形併成一個框，框不可信


def _inpoly(p, poly):
    c = False; n = len(poly)
    for k in range(n):
        (x1, y1), (x2, y2) = poly[k], poly[(k + 1) % n]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < x1 + (p[1] - y1) * (x2 - x1) / (y2 - y1): c = not c
    return c


def door_check(stage1, win, dx):
    """家具擋門（使用者 2026-10-20：蹲便器放到門的位置了）：平面布置圖上每個門洞（有沒有畫門都算）前後 600、有門弧的那側
    整個開門範圍，不能有家具 / 潔具。回傳 ['⚠ 擋門：…']"""
    import cad, model, plan
    w = (win[0] + dx, win[1], win[2] + dx, win[3])
    M = model.build(cad.load(stage1), w); out = []
    def is_window(o):
        a, b = o['a'], o['b']; x, y = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
        return any(v['box'][0] - 180 <= x <= v['box'][2] + 180 and v['box'][1] - 180 <= y <= v['box'][3] + 180 for v in M['windows'])
    walls = [s for e in cad.load(stage1) if e.layer in M['wall_layers'] and cad.inwin(e, w) for s in e.segs]
    ops = [d for d in M['doors'] if not is_window(d)] + [dict(o, leaf='no arc') for o in M['openings'] if 600 <= o['width'] <= 1200 and not is_window(o) and plan.opening_is_clear(o, walls)]
    zones = []
    import ezdxf                                   # door swings straight from the 门 layer arcs (model.py misses some doorways)
    for e in ezdxf.readfile(stage1).modelspace().query('ARC[layer=="门"]'):
        cx, cy, r = e.dxf.center[0], e.dxf.center[1], e.dxf.radius
        if not (w[0] <= cx <= w[2] and w[1] <= cy <= w[3]) or not 500 <= r <= 1300: continue
        P = [(cx, cy)] + [(cx + r * math.cos(math.radians(t)), cy + r * math.sin(math.radians(t))) for t in (e.dxf.start_angle, e.dxf.end_angle)]
        zones.append(((min(p[0] for p in P), min(p[1] for p in P), max(p[0] for p in P), max(p[1] for p in P)), '開門範圍', [cx, cy], round(r)))
    seen = []
    for d in ops:
        a, b = d['a'], d['b']
        if any(abs(a[0] - q[0]) + abs(a[1] - q[1]) + abs(b[0] - q2[0]) + abs(b[1] - q2[1]) < 100 for q, q2 in seen): continue
        seen.append((a, b))
        horiz = abs(a[1] - b[1]) < 1
        lo, hi = (min(a[0], b[0]) + 50, max(a[0], b[0]) - 50) if horiz else (min(a[1], b[1]) + 50, max(a[1], b[1]) - 50)
        c = a[1] if horiz else a[0]; m1 = m2 = 600                    # 600 clear on both sides of the doorway ...
        if d.get('hinge') and d.get('swings_into'):                   # ... and the whole swing on the side the leaf opens to
            poly = next((r['poly'] for r in M['rooms'] if r['name'] == d['swings_into']), None)
            mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            probe = (mid[0], mid[1] + 300) if horiz else (mid[0] + 300, mid[1])
            if poly and _inpoly(probe, poly): m2 = max(600, d['width'])
            elif poly: m1 = max(600, d['width'])
        zone = (lo, c - m1, hi, c + m2) if horiz else (c - m1, lo, c + m2, hi)
        zones.append((zone, '/'.join(r for r in d.get('rooms', []) if r) or '?', a, d['width']))
    for f in M['furniture']:
        if BLOCK_SKIP.search(f['type']) or min(f['size']) < 300: continue
        xs = [q[0] for q in f['box']]; ys = [q[1] for q in f['box']]; fb = (min(xs), min(ys), max(xs), max(ys))
        for zone, where, at, wd in zones:
            if fb[0] < zone[2] - 30 and zone[0] < fb[2] - 30 and fb[1] < zone[3] - 30 and zone[1] < fb[3] - 30:
                out.append(f"⚠ 擋門：{f['type']}（{f.get('room') or '?'}）在 {where}（{[round(at[0] - dx), round(at[1])]}，{wd}）"); break
    return out


def embed_modules(out, win):
    """廚衛 300x600 扣板燈嵌進吊頂（使用者 2026-10-20）：燈具圖（第 6 張）上的燈框 -> 框內的扣板格線剪掉（天花圖、燈具圖），
    框內畫燈板內框（燈具、開關圖），天花布置图（第 4 張）原來沒畫燈 -> 補上。回傳燈數"""
    import ezdxf
    path = os.path.join(out, '整套.dxf'); doc = ezdxf.readfile(path); ms = doc.modelspace()
    K_CEIL, K_LIGHT, K_SW = 3, 5, 6
    V = []
    for e in ms.query('LINE[layer=="块层"]'):
        a, b = e.dxf.start, e.dxf.end
        if abs(a[0] - b[0]) < 1 and abs(abs(a[1] - b[1]) - 600) < 2 and win[0] + K_LIGHT * D <= a[0] <= win[2] + K_LIGHT * D and win[1] <= a[1] <= win[3]:
            V.append((a[0] - K_LIGHT * D, min(a[1], b[1])))
    G = [(e.dxf.start, e.dxf.end) for e in ms.query('LINE[layer=="吊顶"]')]
    def on_grid(b):                                # a legend sample is not on a gusset ceiling: needs grid lines through it
        x0, y0, x1, y1 = b[0] + K_LIGHT * D, b[1], b[2] + K_LIGHT * D, b[3]
        return sum(1 for a, c in G if min(a[0], c[0]) <= x1 and max(a[0], c[0]) >= x0 and min(a[1], c[1]) <= y1 and max(a[1], c[1]) >= y0) >= 2
    boxes = []
    for x, y in V:
        if any(abs(x2 - x - 300) < 2 and abs(y2 - y) < 2 for x2, y2 in V) and on_grid((x, y, x + 300, y + 600)): boxes.append((x, y, x + 300, y + 600))
    def cut(k, b):
        x0, y0, x1, y1 = b[0] + k * D, b[1], b[2] + k * D, b[3]
        for e in list(ms.query('LINE[layer=="吊顶"]')):
            a, c = e.dxf.start, e.dxf.end
            if abs(a[0] - c[0]) < 1 and x0 + 1 < a[0] < x1 - 1 and min(a[1], c[1]) < y1 and max(a[1], c[1]) > y0:
                lo, hi = sorted((a[1], c[1]))
                for s_, t_ in ((lo, y0), (y1, hi)):
                    if t_ - s_ > 1: ms.add_line((a[0], s_), (a[0], t_), dxfattribs={'layer': '吊顶'})
                ms.delete_entity(e)
            elif abs(a[1] - c[1]) < 1 and y0 + 1 < a[1] < y1 - 1 and min(a[0], c[0]) < x1 and max(a[0], c[0]) > x0:
                lo, hi = sorted((a[0], c[0]))
                for s_, t_ in ((lo, x0), (x1, hi)):
                    if t_ - s_ > 1: ms.add_line((s_, a[1]), (t_, a[1]), dxfattribs={'layer': '吊顶'})
                ms.delete_entity(e)
    def panel(k, b, outer):
        x0, y0, x1, y1 = b[0] + k * D, b[1], b[2] + k * D, b[3]
        if outer: ms.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], close=True, dxfattribs={'layer': '块层'})
        ms.add_lwpolyline([(x0 + 40, y0 + 40), (x1 - 40, y0 + 40), (x1 - 40, y1 - 40), (x0 + 40, y1 - 40)], close=True, dxfattribs={'layer': '块层'})
    if '块层' not in doc.layers: doc.layers.add('块层')
    for b in boxes:
        cut(K_CEIL, b); cut(K_LIGHT, b)
        panel(K_LIGHT, b, False); panel(K_SW, b, False); panel(K_CEIL, b, True)
    doc.saveas(path)
    return len(boxes)


def merge_water(out, win):
    """g_water.dxf（畫在平面布置圖那張，量房 + D）-> 整套.dxf 的第 10 張（量房 + 9D）：整張平移 8D，圖框照第 2 張複製"""
    import ezdxf
    path = os.path.join(out, '整套.dxf'); doc = ezdxf.readfile(path); ms = doc.modelspace()
    wat = ezdxf.readfile(os.path.join(out, 'g_water.dxf'))
    for ly in wat.layers:
        if ly.dxf.name not in doc.layers: doc.layers.add(ly.dxf.name, color=ly.dxf.color)
    import fonts, marks; fonts.style(doc)
    if marks.APP not in doc.appids: doc.appids.add(marks.APP)
    for e in wat.modelspace():
        c = e.copy(); c.translate(8 * D, 0, 0); ms.add_entity(c)
    for e in list(ms.query('*[layer=="图框"]')):
        p = anchor(e)
        if p is not None and win[0] + D - 6000 <= p[0] < win[0] + 2 * D - 6000:      # this sheet's frame only, however wide the plan
            c = e.copy(); c.translate(8 * D, 0, 0); ms.add_entity(c)
    doc.saveas(path)


def sheet_rooms(stage1, win):
    """rooms [(name, polygon, seed)] and the drawn wall / window lines of 平面布置图, in survey coordinates"""
    import cad, plan
    E, w = cad.load(stage1), (win[0] + D, win[1], win[2] + D, win[3])
    P = plan.exact_rooms(plan.read_sheet(E, w), E, w, shafts=True)
    solid = [s for e in E if e.pts and cad.inwin(e, w) and e.layer != '区域' and (e.layer in P['wall_layers'] or re.search('窗(?!帘)|玻璃|yan ?dao|烟道', e.layer)) for s in e.segs]
    back = lambda p: (p[0] - D, p[1])
    return [(r['name'], [back(p) for p in r['poly']], back(r['seed'])) for r in P['rooms']], [(back(a), back(b)) for a, b in solid]


def run(out, name, args):
    t = time.time()
    with open(os.path.join(out, f'log_{name}.txt'), 'w') as f:
        r = subprocess.run([PY, *args], cwd=ROOT, stdout=f, stderr=subprocess.STDOUT)
    log = open(os.path.join(out, f'log_{name}.txt'), encoding='utf-8', errors='replace').read().strip().splitlines()
    tail = log[-1] if log else ''
    if r.returncode:                        # the last traceback line says what went wrong
        tail = next((l for l in reversed(log) if re.match(r'\w*(Error|Exception)', l)), tail)
    return name, r.returncode == 0, time.time() - t, tail


def main():
    a = argparse.ArgumentParser(description='已確認布置稿 DXF → 整套；自動初稿不可直接出整套')
    a.add_argument('dxf', nargs='?',help='舊入口只顯示停止原因；請改用--from-layout和--review')
    a.add_argument('--from-layout', help='使用者在 CAD 改好的布置稿（make_set 出的整套/stage1 改過平面布置图那張，存成 DXF）：直接當 stage1')
    a.add_argument('--out')
    a.add_argument('--mep', help='已核对的工作台水电快照')
    a.add_argument('--finish', help='工作台选定的地面材料（JSON，房名对应材料）')
    a.add_argument('--review', help='已確認的layout.data.json，綁定DXF內容、房名與潔具位置')
    a.add_argument('--inlet', nargs=2, type=float, help='進戶總閥（量房圖座標）：和 --heater 一起給才出第 10 張冷熱水')
    a.add_argument('--heater', nargs=2, type=float, help='熱水器靠牆那面的中點（量房圖座標）')
    a.add_argument('--heater-side', default='S', help='熱水器靠哪面牆 N/E/S/W（預設 S）')
    o = a.parse_args()
    if bool(o.inlet) != bool(o.heater) and not (o.mep and o.inlet): a.error('--inlet 和 --heater 需一起給')
    if o.from_layout and o.dxf: sys.exit('--from-layout 不和量房DXF位置參數一起用：它自己就是stage1')
    src = o.from_layout or o.dxf
    if not src: sys.exit('要給量房 DXF，或 --from-layout 布置稿.dxf')
    if not os.path.exists(src): sys.exit(f'找不到檔案：{src}')
    if not src.lower().endswith('.dxf'): sys.exit('要 DXF：在 AutoCAD 裡「另存為」選 AutoCAD 2018 DXF，再把那個檔給我')
    if not o.from_layout or not o.review:
        sys.exit('整套已停止：請先用place_layout出布置草稿，使用者確認或CAD改好後，提供 --from-layout 與 --review layout.data.json；不再從未確認的自動初稿出整套')
    import layout_data
    try: reviewed=layout_data.load(o.review,src,require_fixtures=bool(o.inlet))
    except (ValueError,KeyError,OSError) as e: sys.exit(f'整套已停止：{e}')
    linked, mep_notes = None, []
    if o.mep:
        import mep_sheets
        linked = json.loads(Path(o.mep).read_text())
        mep_sheets.validate(linked, reviewed, bool(o.inlet))
    # 房名必須已寫在來源布置圖，不把手改confirmed旗標當成圖上有名字。
    import cad,plan
    names=plan.room_names(cad.load(src),tuple(reviewed['win']))
    if not names:sys.exit('整套已停止：來源布置圖沒有房名，請先在CAD寫好')
    out = os.path.abspath(o.out or os.path.join(os.path.dirname(os.path.abspath(src)), '整套'))
    if os.path.isdir(out) and os.listdir(out):sys.exit('輸出資料夾已有內容，請換新路徑，保留既有圖紙')
    os.makedirs(out, exist_ok=True)
    t0 = time.time()
    build = ['tools/place_layout.py', '--from-layout', src, out]
    S = os.path.join(out, 'stage1.dxf'); FL = ['--furn-layers', '家具外框', '家具内线']
    w = lambda k: [str(win[0] + k * D), str(win[1]), str(win[2] + k * D), str(win[3])]
    n = lambda k: [str(win[2] - 7000 + k * D), str(win[1] + 3900)]
    g = lambda f: os.path.join(out, f)
    steps = [run(out, 'build', build)]
    if not steps[0][1]:
        print(f'✗ 平面布置初稿失敗：{steps[0][3]}（log_build.txt）'); sys.exit(1)
    with open(os.path.join(out, 'case.json'), encoding='utf-8') as fp:
        win = json.load(fp)['win']  # place_layout.from_layout found it
    try: layout_data.require_window(reviewed, tuple(map(float, w(1))))
    except ValueError as e: sys.exit(f'整套已停止：{e}')
    guessed = [l.strip() for l in open(os.path.join(out, 'log_build.txt'), encoding='utf-8', errors='replace') if 'NAMES GUESSED' in l]
    if guessed:
        sys.exit('整套已停止：同步後仍有猜測房名，請核對來源與布置資料')
    rooms, walls = sheet_rooms(S, win)
    if linked:
        import sheet_prepare
        lamps = [t['p'][:2] for t in linked['spec']['terminals'] if mep_sheets.kind(t) in ('main', 'pendant', 'down')]
        worktops = [[(x-D, y) for x, y in f['box']] for f in reviewed['items'] if f['type'] in ('counter', 'kitchen counter')]
        sheet_prepare.prepare(S, win, rooms, lamps, worktops)
    # 同步後只更新衍生檔hash，沿用本輪已核對的確切潔具位置，不再認一遍。
    layout_path=os.path.join(out,'layout.data.json')
    layout_data.derive(reviewed,S,layout_path)
    light_path = g('lights.data.json')
    gens = [('survey', ['tools/gen_survey.py', S, '--win', *w(0), '--out', g('g_survey.dxf')]),
            ('fd', ['tools/gen_furn_dims.py', S, '--win', *w(2), '--layout-data', layout_path, '--layout-dx', str(D), '--note-xy', *n(2), '--out', g('g_fd.dxf')]),
            ('cd', ['tools/gen_ceil_dims.py', S, '--win', *w(4), *FL, '--note-xy', *n(4), '--out', g('g_cd.dxf')]),
            ('l', ['tools/gen_lights.py', S, '--win', *w(3), '--dx', str(2 * D), *FL, '--layout-data', layout_path,
                   '--furn-win', *w(1), '--light-data', light_path, '--note-xy', *n(5), '--out', g('g_l.dxf')]),
            ('k', ['tools/gen_socket.py', S, '--win', *w(1), '--dx', str(6 * D), '--ceil-win', *w(3),
                   '--layout-data', layout_path, '--note-xy', *n(7), '--out', g('g_k.dxf')]),
            ('f', ['tools/gen_floor.py', S, '--win', *w(8), '--door-dx', str(-7 * D), '0', '--note-xy', *n(8), '--out', g('g_f.dxf'),
                   *(['--finish', o.finish] if o.finish else [])])]
    if linked:
        gens = [step for step in gens if step[0] not in ('l', 'k')]
        mep_notes += mep_sheets.electrical(linked['spec'], S, Path(out), win, rooms, walls)
        Path(out, 'mep.data.json').write_text(json.dumps(linked, ensure_ascii=False, allow_nan=False))
    cad.load(S)                          # parsed once here and cached: the generators below only unpickle it
    with ThreadPoolExecutor(6) as ex:
        steps += list(ex.map(lambda x: run(out, *x), gens))
    if not linked and next(ok for name, ok, *_ in steps if name == 'l'):
        steps.append(run(out, 's', ['tools/gen_switch.py', S, '--win', *w(5), '--dx', str(D), *FL,
                                    '--furn-win', *w(1), '--layout-data', layout_path, '--light-data', light_path,
                                    '--note-xy', *n(6), '--out', g('g_s.dxf')]))
    if all(s[1] for s in steps):
        steps.append(run(out, 'merge', ['tools/merge_set.py', out]))
    if all(s[1] for s in steps): print(f'廚衛扣板燈嵌進吊頂：{embed_modules(out, win)} 盞')
    blocked = door_check(S, win, D) if steps[0][1] else []
    for b in blocked: print(b)
    water_note = None
    if all(s[1] for s in steps) and o.inlet:   # 第 10 張冷熱水（使用者 2026-10-20：所有圖畫在一個項目裡）
        if linked:
            mep_notes += mep_sheets.draw_water(linked, Path(out), S, win)
            steps.append(('w',True,0,'沿用已核对的水电走向'))
        else:
            steps.append(run(out, 'w', ['tools/gen_water.py', S, '--layout-data', layout_path, '--win', *w(1), '--inlet', str(o.inlet[0] + D), str(o.inlet[1]),
                                    '--heater', str(o.heater[0] + D), str(o.heater[1]), '--heater-side', o.heater_side, '--out', g('g_water.dxf')]))
        if steps[-1][1]: merge_water(out, win)
    elif all(s[1] for s in steps):
        water_note = '冷热水：沒給 --inlet X Y --heater X Y（進戶總閥、熱水器的位置要設計判斷），第 10 張沒出'
    if all(s[1] for s in steps):
        import sheet_finish
        t1 = time.time()
        sheet_finish.finish(os.path.join(out, '整套.dxf'), win, rooms)
        steps.append(('finish', True, time.time() - t1, '文字避让、线宽、说明栏'))
    label = {'finish': '图面整理', 'build': '平面布置初稿', 'survey': '量房标注', 'fd': '家具尺寸', 'cd': '天花尺寸', 'l': '灯具',
             's': '开关', 'k': '插座', 'f': '地面', 'merge': '合成整套', 'w': '冷热水'}
    for name, ok, sec, tail in steps:
        print(f'{"✓" if ok else "✗"} {label[name]:<6} {sec:4.0f}s  {tail[:90]}')
    todo = list(mep_notes)
    for name, *_ in steps:
        log = os.path.join(out, f'log_{name}.txt')
        for l in open(log, encoding='utf-8', errors='replace') if os.path.exists(log) else ():
            if re.search(r'我判斷|待定|待量|待核|GUESSED|没放|沒放|放不下|找不到|没有标注的窗|x dropped|uncontrolled [1-9]', l):
                todo.append(f'[{label[name]}] {l.strip()}')
    if water_note: todo.append(f'[冷热水] {water_note}'); print(water_note)
    todo = [f'[平面布置] {b}' for b in blocked] + todo
    open(os.path.join(out, '待确认.txt'), 'w').write('\n'.join(todo) + '\n')
    bad = [s for s in steps if not s[1]]
    print(f'\n{"出錯" if bad else "完成"}，{time.time() - t0:.0f} 秒。', end='')
    if bad:
        print(f'失敗的看 {out}/log_<名>.txt 最後幾行。');sys.exit(1)
    else: print(f'\n  整套：{g("整套.dxf")}（在 AutoCAD 打开）\n  待核对 {len(todo)} 条：{g("待确认.txt")}')


if __name__ == '__main__':
    main()
