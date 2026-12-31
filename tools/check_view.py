"""平面布置檢查圖：一張圖看出「人走不走得到、門開不開得了、櫃前站不站得下」（2026-10-27，使用者：檢查圖很好，拿來學好的布局）。

    .venv/bin/python tools/check_view.py 圖.dxf [--win X0 Y0 X1 Y1] [--out 資料夾]
不給 --win：按圖名找平面布置那張（sheets.find 的 plan）；找不到就要給 --win。
輸出（預設 out/check/<圖名>/）：检查图.png、检查结果.txt。

用的是圖上自己的東西：房間和門（model.build：門洞、門弧的鉸鏈和開向）、家具（model 認的）。檢查內容：
- 重疊、出房間、壓在門扇掃過的範圍上；
- 衣櫃前 700、馬桶 / 台盆前 600、床邊 650 站不站得下；
- 一個人（一般房間 600 寬，衛生間 450）從門口走進去，到不到得了每件家具的使用面。
分三種顏色：紅 = 布置問題；灰虛線 = 認圖沒把握的件（不參加檢查，不當障礙物）；藍 = 門扇和門口；黃 = 家具前要留的空間。
認圖會錯（尤其家具）：報告把「沒把握的件」列出來，別把它們當布置問題。
"""
import argparse, contextlib, io, math, os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import borders, cad, model, sheets
from home_rules import allowed_before, clearance, named
from shapely.geometry import Polygon, Point, box
from shapely.ops import unary_union, nearest_points
from layout_access import front_zone, room_access
from PIL import Image, ImageDraw, ImageFont

TYPE = {'bookcase': 'bookcase', 'sideboard': 'sideboard', 'bed': 'bed', 'bed set': 'bed', 'wardrobe': 'wardrobe',
        'cabinet': 'wardrobe', 'toilet': 'toilet', 'squat toilet': 'toilet', 'basin': 'basin', 'bathtub': 'bathtub',
        'sofa': 'sofa', 'sofa (L / with table)': 'sofa', 'dining set': 'dining set', 'tv cabinet': 'tv cabinet',
        'kitchen counter': 'counter', 'counter': 'counter', 'tall cabinet': 'shoe cabinet', 'shoe cabinet': 'shoe cabinet',
        'washing machine': 'washing machine', 'fridge': 'fridge', 'shower': 'shower', 'sink': 'counter', 'stove': 'counter',
        'desk': 'desk', 'nightstand': 'nightstand', 'coffee table': 'coffee table'}
ZH = {'bookcase': '书柜', 'sideboard': '餐边柜', 'bed': '床', 'wardrobe': '衣柜', 'toilet': '马桶', 'basin': '台盆',
      'bathtub': '浴缸', 'sofa': '沙发', 'dining set': '餐桌', 'tv cabinet': '电视柜', 'counter': '橱柜', 'shoe cabinet': '高柜',
      'washing machine': '洗衣机', 'fridge': '冰箱', 'shower': '淋浴', 'desk': '书桌', 'nightstand': '床头柜', 'coffee table': '茶几'}
FRONT = {t: clearance(t)[0] for t in ('wardrobe', 'toilet', 'basin', 'bed')}      # 前面要留多深（mm）
WALK, WALK_BATH = 600, 450        # 人的通行寬：一般 600（validate），衛生間 450（我判斷的：600 在衛生間幾乎都報，2026-10-27 112 試用）
SURE = 0.6                        # model 的把握 >= 這個才算數


def door_sector(d):
    """門扇掃過的範圍：鉸鏈為圓心、門寬為半徑、往開向那一側轉 90°"""
    h = d['hinge']; o = d['b'] if math.dist(d['a'], h) < math.dist(d['b'], h) else d['a']
    R = math.dist(h, o) or d['width']; u = ((o[0] - h[0]) / R, (o[1] - h[1]) / R)
    best = None
    for n in ((-u[1], u[0]), (u[1], -u[0])):
        pts = [tuple(h)] + [(h[0] + R * (math.cos(t) * u[0] + math.sin(t) * n[0]), h[1] + R * (math.cos(t) * u[1] + math.sin(t) * n[1]))
                            for t in [math.pi / 2 * k / 12 for k in range(13)]]
        best = best or []; best.append(Polygon(pts))
    return best                                     # 兩側都給：開向哪邊由房間決定（只留在 swings_into 那間裡的）


def check(E, win, layout_info=None, survey_info=None):
    use_fast = bool(layout_info and layout_info.get('items') is not None and survey_info and survey_info.get('rooms'))
    if use_fast:
        M = {'rooms': [], 'doors': [], 'openings': [], 'furniture': [], 'wall_layers': ['0']}
    else:
        with contextlib.redirect_stdout(io.StringIO()): M = model.build(E, win)
    rooms = []
    if survey_info and survey_info.get('rooms'):
        # Shift survey room polygons to match win if survey is in sheet-1 coords while win is sheet-2
        s_xs = [p[0] for r in survey_info['rooms'] for p in r.get('poly', [])]
        dx = 0.0
        if s_xs:
            s_mid = (min(s_xs) + max(s_xs)) / 2
            w_mid = (win[0] + win[2]) / 2
            if abs(w_mid - s_mid) > 10000:
                dx = round((w_mid - s_mid) / sheets.DRAFT_SHEET_PITCH) * sheets.DRAFT_SHEET_PITCH
        for r in survey_info['rooms']:
            poly = r.get('poly') or []
            if len(poly) < 3: continue
            g = Polygon([(p[0] + dx, p[1]) for p in poly]).buffer(0)
            if g.is_empty or g.area < 100: continue
            rooms.append({'name': r['name'], 'shape': g, 'blocked': [], 'ports': [], 'bath': named(r['name'], 'bathroom')})
        survey_dx = dx
    else:
        survey_dx = 0.0
        for r in M['rooms']:
            if not r.get('poly') or len(r['poly']) < 3: continue
            g = Polygon(r['poly']).buffer(0)
            rooms.append({'name': r['name'], 'shape': g, 'blocked': [], 'ports': [], 'bath': named(r['name'], 'bathroom')})
    for r in rooms:                                # 前面的空間可以越過只有分區線的邊
        ways = [o['shape'] for o in rooms if o is not r and borders.opens_to(r['shape'], o['shape'])]
        r['floor'] = unary_union([g.buffer(borders.SEAM / 2 + 1) for g in (r['shape'], *ways)])
    by_name = {r['name']: r for r in rooms}

    def add_port_pair(a, b):
        m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2); L = math.dist(a, b) or 1
        n = (-(b[1] - a[1]) / L, (b[0] - a[0]) / L)
        for s in (450, -450):
            p = (m[0] + n[0] * s, m[1] + n[1] * s)
            for r in rooms:
                if r['shape'].contains(Point(p)) and all(math.dist(p, q) > 200 for q in r['ports']):
                    r['ports'].append(p)

    for d in M['doors']:
        add_port_pair(d['a'], d['b'])
        if d.get('hinge') and d.get('swings_into') in by_name:
            r = by_name[d['swings_into']]
            for sec in door_sector(d):
                part = sec.intersection(r['shape'])
                if part.area > 0.3 * sec.area: r['blocked'].append(part)
    for o in M['openings']:                         # 没门弧的开口也是入口
        add_port_pair(o['a'], o['b'])
    if survey_info:
        for o in survey_info.get('openings', []):
            a, b = (o['a'][0] + survey_dx, o['a'][1]), (o['b'][0] + survey_dx, o['b'][1])
            add_port_pair(a, b)
    # Directly read swing door arcs on layer 门 so check_view never misses placed doors
    for e in E:
        if e.layer != '门' or not e.arcs or not cad.inwin(e, win): continue
        for cx, cy, rad, a0, a1 in e.arcs:
            if not 450 <= rad <= 1400: continue
            span = (a1 - a0) % (2 * math.pi)
            if span > math.pi: a0, a1 = a1, a0; span = (a1 - a0) % (2 * math.pi)
            if not 0.4 <= span <= 2.4: continue
            pts = [(cx, cy)] + [(cx + rad * math.cos(a0 + span * k / 12), cy + rad * math.sin(a0 + span * k / 12)) for k in range(13)]
            sec = Polygon(pts).buffer(0)
            if sec.is_empty: continue
            p1 = (cx + rad * math.cos(a0), cy + rad * math.sin(a0))
            p2 = (cx + rad * math.cos(a0 + span), cy + rad * math.sin(a0 + span))
            add_port_pair((cx, cy), p1); add_port_pair((cx, cy), p2)
            for r in rooms:
                part = sec.intersection(r['shape'])
                if part.area > 0.3 * sec.area and all(part.symmetric_difference(b).area > 0.2 * part.area for b in r['blocked']):
                    r['blocked'].append(part)

    items, doubt = [], []
    if layout_info and layout_info.get('items'):
        for f in layout_info['items']:
            pts = f.get('box') or []
            if len(pts) < 4: continue
            xs = [p[0] for p in pts]; ys = [p[1] for p in pts]; bx = (min(xs), min(ys), max(xs), max(ys))
            c = ((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2)
            room = by_name.get(f.get('room')) or next((r for r in rooms if r['shape'].contains(Point(c))), None)
            typ = TYPE.get(f.get('type'), f.get('type'))
            if not room or not typ: continue
            back = f.get('back')
            if back not in ('N', 'E', 'S', 'W'):
                x0, y0, x1, y1 = room['shape'].bounds
                back = min({'W': bx[0] - x0, 'E': x1 - bx[2], 'S': bx[1] - y0, 'N': y1 - bx[3]}.items(), key=lambda kv: kv[1])[0]
            items.append({'type': typ, 'raw_type': f.get('type'), 'label': ZH.get(typ, typ), 'room': room['name'], 'box': list(bx), 'back': back})
    else:
        for f in M['furniture']:
            if f['type'].startswith('part of'): continue
            xs = [p[0] for p in f['box']]; ys = [p[1] for p in f['box']]; bx = (min(xs), min(ys), max(xs), max(ys))
            c = ((bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2)
            room = next((r for r in rooms if r['shape'].contains(Point(c))), None)
            typ = TYPE.get(f['type'])
            if not room or not typ or f['conf'] < SURE or typ == 'counter':
                doubt.append({'box': bx, 'why': f"{f['type']}（把握 {f['conf']}）" + ('，不在任何房间里' if not room else '，L 形台面只有外框' if typ == 'counter' else '')}); continue
            x0, y0, x1, y1 = room['shape'].bounds
            back = min({'W': bx[0] - x0, 'E': x1 - bx[2], 'S': bx[1] - y0, 'N': y1 - bx[3]}.items(), key=lambda kv: kv[1])[0]
            items.append({'type': typ, 'raw_type': f.get('type'), 'label': ZH.get(typ, typ), 'room': room['name'], 'box': list(bx), 'back': back})
    probs = []                                       # (item index or None, room, text)
    for r in rooms:
        mine = [(i, it) for i, it in enumerate(items, 1) if it['room'] == r['name']]
        for i, it in mine:
            g = box(*it['box'])
            if g.difference(r['shape'].buffer(5)).area > 0.05 * g.area: probs.append((i, r['name'], f"#{i} {it['label']} 出了房間"))
            if any(g.intersection(b).area > 0.05 * g.area for b in r['blocked']): probs.append((i, r['name'], f"#{i} {it['label']} 擋門扇"))
            if it['type'] in FRONT:
                z = front_zone(it, FRONT[it['type']])
                hit = [j for j, o in mine if j != i and o['type'] not in allowed_before(it['type']) and z.intersection(box(*o['box'])).area > 100]
                if hit or not r['floor'].covers(z):
                    probs.append((i, r['name'], f"#{i} {it['label']} 前面要留 {FRONT[it['type']]}，" + (f"被 #{'、#'.join(map(str, hit))} 擋" if hit else '碰到牆')))
        for (i, a), (j, b) in [(p, q) for k, p in enumerate(mine) for q in mine[k + 1:]]:
            ba, bb = box(*a['box']), box(*b['box'])
            if ba.intersection(bb).area > 0.1 * min(ba.area, bb.area):
                # Built-in sink/stove inside a kitchen counter is expected, not an overlap
                if any(x.get('raw_type') in ('counter', 'cabinet') and y.get('raw_type') in ('sink', 'stove')
                       and box(*x['box']).buffer(25).covers(box(*y['box'])) for x, y in ((a, b), (b, a))):
                    continue
                probs.append((i, r['name'], f"#{i} {a['label']} 和 #{j} {b['label']} 重叠"))
        if mine:
            w = WALK_BATH if r['bath'] else WALK
            free = r['shape'].buffer(-w / 2, join_style=2).difference(unary_union([box(*it['box']) for _, it in mine]).buffer(w / 2, join_style=2))
            ports = []
            for p in r['ports']:                       # 入口點放到門口內最近能站人的地方（400 以內）：小衛生間門後常緊挨潔具
                if free.is_empty: break
                q = nearest_points(free, Point(p))[0]
                if q.distance(Point(p)) <= 400: ports.append((q.x, q.y))
            if not r['ports']: doubt.append({'box': r['shape'].bounds, 'why': f"{r['name']}：門沒認出來，通行沒檢查"}); continue
            acc = room_access(dict(r, ports=ports), [dict(it, label=it['label']) for _, it in mine], w)
            gidx = {k + 1: i for k, (i, _) in enumerate(mine)}         # validate 用房內編號
            for u in acc['unreachable']:
                k = re.search(r'#(\d+)$', u)
                if k: i = gidx[int(k.group(1))]; probs.append((i, r['name'], f"#{i} {items[i - 1]['label']} 走不到（人寬 {w}）"))
                else: probs.append((None, r['name'], f"{u}走不通（人寬 {w}）"))
    return M, rooms, items, doubt, probs


def draw(path, E, M, rooms, items, doubt, probs, win):
    bad = {i for i, _, _ in probs if i}
    xs = [p[0] for r in rooms for p in r['shape'].exterior.coords] or [win[0], win[2]]
    ys = [p[1] for r in rooms for p in r['shape'].exterior.coords] or [win[1], win[3]]
    X0, Y0, X1, Y1 = min(xs) - 800, min(ys) - 800, max(xs) + 800, max(ys) + 800
    PX = 1500; k = PX / (X1 - X0); H = int((Y1 - Y0) * k)
    img = Image.new('RGB', (PX, H), 'white'); d = ImageDraw.Draw(img, 'RGBA')
    T = lambda p: ((p[0] - X0) * k, H - (p[1] - Y0) * k)
    try: font = ImageFont.truetype('/System/Library/Fonts/STHeiti Light.ttc', 16)
    except Exception: font = ImageFont.load_default()
    WL = set(M['wall_layers'])
    for e in E:
        if e.pts and cad.inwin(e, win) and not e.text and e.layer in WL:
            for a, b in e.segs: d.line([T(a), T(b)], fill=(70, 70, 70), width=2)
    for r in rooms:
        for g in r['blocked']:
            for poly in (getattr(g, 'geoms', None) or [g]):
                if poly.geom_type == 'Polygon': d.polygon([T(p) for p in poly.exterior.coords], fill=(60, 120, 255, 55))
        c = r['shape'].representative_point(); d.text(T((c.x, c.y)), r['name'], fill=(130, 130, 130), font=font)
    for i, it in enumerate(items, 1):
        if it['type'] in FRONT: d.polygon([T(p) for p in front_zone(it, FRONT[it['type']]).exterior.coords], fill=(255, 200, 0, 70))
    for x in doubt:
        x0, y0, x1, y1 = x['box']
        for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
            n = max(1, int(math.dist(a, b) / 150))
            for s in range(0, n, 2): d.line([T((a[0] + (b[0] - a[0]) * s / n, a[1] + (b[1] - a[1]) * s / n)), T((a[0] + (b[0] - a[0]) * (s + 1) / n, a[1] + (b[1] - a[1]) * (s + 1) / n))], fill=(150, 150, 150), width=1)
    for i, it in enumerate(items, 1):
        x0, y0, x1, y1 = it['box']; col = (215, 30, 30) if i in bad else (20, 140, 70)
        d.rectangle([T((x0, y1)), T((x1, y0))], outline=col, width=3 if i in bad else 2)
        d.text(T((x0 + 60, y1 - 60)), f'#{i}', fill=col, font=font)
    img.save(path)


def main():
    import json
    ap = argparse.ArgumentParser(); ap.add_argument('dxf'); ap.add_argument('--win', nargs=4, type=float); ap.add_argument('--out')
    ap.add_argument('--layout-data', help='已记录的 layout.data.json（直接采用精确家具与背向，不重新猜线）')
    ap.add_argument('--survey', help='工作台输出的 workbench_survey.json（精确房间轮廓与门洞）')
    a = ap.parse_args()
    E = cad.load(a.dxf)
    if a.win: win = tuple(a.win)
    else:
        s = sheets.find(E).get('plan')
        if not s: sys.exit('找不到「平面布置」那张（图名要有平面布置 / 平面布局），请加 --win X0 Y0 X1 Y1')
        win = s['win']; print(f"平面布置：{s['title']}  win {' '.join(str(round(v)) for v in win)}")
    out = a.out or os.path.join(ROOT, 'out', 'check', os.path.splitext(os.path.basename(a.dxf))[0])
    os.makedirs(out, exist_ok=True)
    layout_info = json.loads(open(a.layout_data, encoding='utf-8').read()) if a.layout_data and os.path.isfile(a.layout_data) else None
    survey_info = json.loads(open(a.survey, encoding='utf-8').read()) if a.survey and os.path.isfile(a.survey) else None
    M, rooms, items, doubt, probs = check(E, win, layout_info=layout_info, survey_info=survey_info)
    L = [f'平面布置检查  {os.path.basename(a.dxf)}', f'房间 {len(rooms)} 间，参与检查的家具 {len(items)} 件，未确定 {len(doubt)} 件（灰虚线，不参加检查）', '']
    by = {}
    for i, r, t in probs: by.setdefault(r, []).append(t)
    L.append(f'布置问题 {len(probs)} 处' + ('' if probs else '：没有'))
    for r, ts in by.items(): L += [f'  {r}：'] + [f'    {t}' for t in ts]
    if M.get('names_from') == 'guessed' and not survey_info: L += ['', '注意：这张图上没有房名，房名是猜的（卫生间的通行宽按房名判断）。']
    if doubt: L += ['', '未确定的件（认图问题，不是布置问题）：'] + [f"  {x['why']} @ {[round(v) for v in x['box'][:2]]}" for x in doubt[:40]]
    L += ['', '家具编号：'] + [f"  #{i} {it['room']} {it['label']}" for i, it in enumerate(items, 1)]
    open(os.path.join(out, '检查结果.txt'), 'w', encoding='utf-8').write('\n'.join(L) + '\n')
    draw(os.path.join(out, '检查图.png'), E, M, rooms, items, doubt, probs, win)
    print('\n'.join(L[:3 + len(probs) + len(by) + 1])); print('->', out)


if __name__ == '__main__':
    main()
