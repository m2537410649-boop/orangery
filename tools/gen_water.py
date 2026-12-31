"""冷熱水（給水）圖：布置圖上的用水點 -> 冷水從進戶總閥、熱水從熱水器，最省的走法 + 出水口 + 中文標注 + 採購清單（知识/卡/水路.md）。

.venv/bin/python tools/gen_water.py stage1.dxf --win X0 Y0 X1 Y1 --inlet X Y --heater X Y [--heater-side S] --layout-data layout.data.json --out 水路.dxf
  --win      平面布置圖那張的範圍（用水點、牆都從這張讀）
  --inlet    進戶總閥的位置（同一張圖的座標）；--heater 熱水器靠牆那面的中點；--heater-side 它靠哪面牆 N/E/S/W（預設 S）
輸出：水路.dxf，旁邊一份 水路_工程量.xlsx（採購清單、出水口）。
走管（2026-10-27 起和 工程量/算水管.py 同一套，qto/route.py）：直角走、可穿房間、垂直穿牆、不在牆身裡順著走；
水平管走吊頂（廚衛滿鋪扣板隨便走，其他房間沿四周邊吊），陽台走地下；主管不從臥室、書房、衣帽間上過；
試多種接法和「主管 + 直分支」，挑管長 + 彎頭三通當量最小的。圖上的管就是採購單上的管。
吊頂按房名判斷（我判斷的：廚衛整間吊頂，陽台沒有，其他四周邊吊 600）。吊頂內冷熱交叉不畫過橋彎（熱管在上方），陽台地下的交叉畫半圓。
出水口：管端到牆畫 140，近管端一條短橫；熱水端加小圓。
"""
import argparse, math, os, sys
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), '工程量')]
import ezdxf, cad, dxf, rooms, layout_data
import rules
from home_rules import named
from qto import route, ceiling, excel, takeoff_water as tw
from qto.fixtures import NEED, OUT_LEN, SIDES, outlets_of

COLD, HOT, BASE, TX = '冷水管', '热水管', '底图', '文字标注层'
COLD_LOW, HOT_LOW = '冷水管-地下', '热水管-地下'
NOTES = ['说明：', '1. 本图只画给水；排水按原有立管和地漏。', '2. 冷热水管均用 4 分热水管（PPR），水平管走吊顶内（吊卡固定），阳台走地下（虚线），管卡固定牢固。',
         f'3. 出水口面对墙左热右冷，间距 {rules.PAIR}；出水口距地参考：' + '、'.join(f'{k} {rules.OUTLET_H[k]}' for k in ('台盆', '马桶', '淋浴', '厨房水槽', '洗衣机')) + '（具体高度以现场洁具样品及水电交底为准）。',
         '4. 进户总阀、燃气热水器位置为暂定示意，最终以现场定位为准。', '5. 试压要求：试验压力为工作压力的 1.5 倍且不小于 0.6 MPa，具体按现行施工验收规范执行。',
         '6. 本图尺寸仅供参考，如有误按实际现场而定。管材、管件数量见同名工程量表。']


def hop_against(H, V, r=40, gap=60):
    """horizontals of H broken where a vertical of V crosses (half circle over it)"""
    lines, arcs = [], []
    for a, b in H:
        if abs(a[1] - b[1]) > 1: lines.append((a, b)); continue
        x0, x1, y = min(a[0], b[0]), max(a[0], b[0]), a[1]
        cross = sorted({round(v[0][0]) for v in V if abs(v[0][0] - v[1][0]) < 1 and x0 + gap < v[0][0] < x1 - gap and min(v[0][1], v[1][1]) + gap < y < max(v[0][1], v[1][1]) - gap})
        cx = x0
        for c in cross: lines.append(((cx, y), (c - r, y))); arcs.append((c, y, r)); cx = c + r
        lines.append(((cx, y), (x1, y)))
    return lines, arcs


def fixtures(M):
    """用水的家具（model 認的）。2026-10-28 刪了「馬桶台盆按大小對調」的補丁：根因在 model 修好（水箱＋長圓座盆、
    多段線排水孔、一間一個馬桶），補丁還會把新块 1000 寬的雙盆檯面換成馬桶"""
    return [f for f in M['furniture'] if f['type'] in NEED and f.get('room')]          # room None = misread (posts, corners)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument('dxf'); ap.add_argument('--win', nargs=4, type=float, required=True)
    ap.add_argument('--inlet', nargs=2, type=float, required=True); ap.add_argument('--heater', nargs=2, type=float, required=True)
    ap.add_argument('--layout-data',required=True,help='布置時記錄且已確認的房名和潔具資料')
    ap.add_argument('--heater-side', default='S'); ap.add_argument('--out', required=True)
    r = ap.parse_args(); win = tuple(r.win)
    if os.path.exists(r.out) or os.path.exists(os.path.splitext(r.out)[0]+'_工程量.xlsx'):sys.exit('給水輸出已存在，請換新檔名，保留既有圖紙')
    data=layout_data.load(r.layout_data,r.dxf,require_fixtures=True)
    if any(abs(a-b)>1 for a,b in zip(win,data['win'])):raise ValueError('水路範圍和已確認布置資料不一致')
    E = cad.load(r.dxf)
    F = dxf.Drawing(r.dxf); F.extend(e for e in E if e.handle != '-' or e.typ == 'INSERT')
    R = rooms.SeedRooms(F,win,[(m['name'],m['seed']) for m in data['rooms']])
    W = R.walls_sheet['walls']
    fx=data['fixtures']
    missing={f['room'] for f in fx}-{q['name'] for q in R.rooms}
    if missing:raise ValueError('已確認潔具的房間沒有可靠外形：'+','.join(sorted(missing)))
    print(f'rooms {len(R.rooms)}: ' + ', '.join(f"{x['name']} {x['S']}" for x in R.rooms))
    # heater: wall-hung, 400 x 250, cold in / hot out 140 off its wall (n points at the wall it hangs on)
    n = SIDES[r.heater_side]; hx, hy = r.heater
    along = (abs(n[1]), abs(n[0]))
    heat_c = (hx - along[0] * 75 - n[0] * OUT_LEN, hy - along[1] * 75 - n[1] * OUT_LEN)
    heat_h = (hx + along[0] * 75 - n[0] * OUT_LEN, hy + along[1] * 75 - n[1] * OUT_LEN)
    outs, marks = [], []                              # marks: (label, room, kind, wall pt, end pt, side) for drawing
    room_of = lambda p: (R.nearest(p) or {}).get('name', '?')
    for f in fx:
        lab = '蹲便器' if f.get('squat') else NEED[f['type']][0]
        points=outlets_of(f,W)
        if not points:raise ValueError(f"{lab} @ {f['room']} 找不到背牆，請核對布置資料；沒有略過")
        for k, wp, pe, s in points:
            marks.append((lab, f['room'], k, wp, pe, s)); rn = f['room']
            outs.append({'kind': 'cold' if k == 'C' else 'hot', 'room': rn, 'use': lab, 'pt': pe, 'H': rules.OUTLET_H.get(lab, 800),
                         'source': False, 'floor': named(rn, 'balcony')})
    outs.append({'kind': 'cold', 'room': room_of(r.inlet), 'use': '进水', 'pt': tuple(r.inlet), 'H': 0, 'source': True, 'floor': False})
    outs.append({'kind': 'hot', 'room': room_of(heat_h), 'use': '热水器出水', 'pt': heat_h, 'H': 0, 'source': True, 'floor': False})
    outs.append({'kind': 'cold', 'room': room_of(heat_c), 'use': '热水器进水', 'pt': heat_c, 'H': rules.OUTLET_H['进水/热水器'], 'source': False, 'floor': False})
    CEIL = ceiling.from_config(R, {})
    N = route.best(R, outs, CEIL, log=print)
    NB, B = N['NB'], N['B']
    # ---- draw
    doc = ezdxf.new('R2018', setup=True); ms = doc.modelspace()       # setup：帶 DASHED 線型
    for nm, col in ((BASE, 8), (COLD, 4), (HOT, 1), (COLD_LOW, 4), (HOT_LOW, 1), (TX, 2)): doc.layers.add(nm, color=col)
    doc.layers.get(COLD_LOW).dxf.linetype = doc.layers.get(HOT_LOW).dxf.linetype = 'DASHED'
    import fonts; fonts.style(doc)
    T = lambda t, x, y, h=120: ms.add_text(t, height=h, dxfattribs={'layer': TX, 'style': 'HZ', 'insert': (x, y)})
    for a,b in W:ms.add_line(a,b,dxfattribs={'layer':BASE})
    for f in fx:ms.add_lwpolyline(f['box'],close=True,dxfattribs={'layer':BASE})
    Z = NB['zones']
    hz = lambda S: [s for s in S if abs(s[0][1] - s[1][1]) < 1]; vt = lambda S: [s for s in S if abs(s[0][0] - s[1][0]) < 1]
    Hl, Ha = hop_against(hz(Z['hot']['low']), vt(Z['cold']['low']))       # only underfloor crossings get a bridge bend
    Cl, Ca = hop_against(hz(Z['cold']['low']), vt(Z['hot']['low']))
    Hl += [s for s in Z['hot']['low'] if abs(s[0][1] - s[1][1]) >= 1]; Cl += [s for s in Z['cold']['low'] if abs(s[0][1] - s[1][1]) >= 1]
    for ly, L, A in ((COLD, Z['cold']['top'], []), (HOT, Z['hot']['top'], []), (COLD_LOW, Cl, Ca), (HOT_LOW, Hl, Ha)):
        for a, b in L:
            if math.dist(a, b) > 1: ms.add_line(a, b, dxfattribs={'layer': ly})
        for x, y, rr in A: ms.add_arc((x, y), rr, 0, 180, dxfattribs={'layer': ly})
    done = set()
    for lab, room, k, wp, pe, s in marks:
        ly = HOT if k == 'H' else COLD; n2 = SIDES[s]
        ms.add_line(pe, wp, dxfattribs={'layer': ly})
        tk = (pe[0] + n2[0] * 30, pe[1] + n2[1] * 30); perp = (n2[1] * 40, n2[0] * 40)
        ms.add_line((tk[0] - perp[0], tk[1] - perp[1]), (tk[0] + perp[0], tk[1] + perp[1]), dxfattribs={'layer': ly})
        if k == 'H': ms.add_circle(wp, 25, dxfattribs={'layer': ly})
        if (lab, room) not in done:
            done.add((lab, room)); need = '冷热水' if any(o[0] == lab and o[1] == room and o[2] == 'H' for o in marks) else '冷水'
            T(f'{lab} {need}', pe[0] - n2[0] * 250 - 300, pe[1] - n2[1] * 250 - 60)
    for k, p in NB['trans']: ms.add_circle(p, 50, dxfattribs={'layer': COLD if k == 'cold' else HOT})   # 吊顶转下到地面
    # inlet, heater
    ix, iy = r.inlet; ms.add_circle((ix, iy), 60, dxfattribs={'layer': COLD}); T('进户总阀（按现场定位）', ix + 120, iy - 60)
    w2 = 200; d = 250
    c0 = (hx - along[0] * w2, hy - along[1] * w2); c1 = (hx + along[0] * w2, hy + along[1] * w2)
    box = [c0, c1, (c1[0] - n[0] * d, c1[1] - n[1] * d), (c0[0] - n[0] * d, c0[1] - n[1] * d)]
    ms.add_lwpolyline(box, close=True, dxfattribs={'layer': HOT}); T('燃气热水器（按现场定位）', hx - 500, hy - n[1] * 450 - 60)
    for p, k in ((heat_c, COLD), (heat_h, HOT)): ms.add_line(p, (p[0] + n[0] * OUT_LEN, p[1] + n[1] * OUT_LEN), dxfattribs={'layer': k})
    # legend + notes under the plan
    lx, ly0 = win[0] + 1500, win[1] + 2500
    for k, (ly, t) in enumerate(((COLD, '冷水管（吊顶内）'), (HOT, '热水管（吊顶内）'), (COLD_LOW, '冷水管（阳台地下）'), (HOT_LOW, '热水管（阳台地下）'))):
        ms.add_line((lx, ly0 - k * 300), (lx + 600, ly0 - k * 300), dxfattribs={'layer': ly}); T(t, lx + 750, ly0 - k * 300 - 60)
    for k, t in enumerate(NOTES): T(t, lx + 3500, ly0 - k * 260, 110)
    T('- 冷热水布置图 -', (win[0] + win[2]) / 2 - 1200, win[1] + 600, 300)
    doc.saveas(r.out)
    # ---- 採購清單：就是圖上這套管
    bk = excel.Book(); rows = []
    for it, spec, u, q, why in NB['rows']:
        buy, k, ku = tw.purchase(q, u, it)
        rows.append([it, spec, u, round(q, 2), round(buy, 2) if u == 'm' else buy, f'{k} {ku}' if u == 'm' else '', why])
    bk.sheet('采购清单', ['项目', '规格', '单位', '数量', '采购数量', '折合', '说明'], rows, widths=[22, 26, 6, 11, 13, 12, 46],
             title_line=f'{os.path.splitext(os.path.basename(r.out))[0]} 给水管工程量（冷热水，PPR dn20；和冷热水布置图同一套管）')
    bk.sheet('出水口', ['房间', '用途', '冷/热', '距地 mm', '走法', '立管 m', 'X', 'Y'],
             [[o['room'], o['use'], '冷' if o['kind'] == 'cold' else '热', o['H'] if not o['source'] else '', '' if o['source'] else ('地面转上' if o['floor'] else '吊顶转下'),
               round(tw.riser(o) / 1000, 2) if not o['source'] else '', round(o['pt'][0]), round(o['pt'][1])] for o in sorted(outs, key=lambda o: (o['room'], o['kind']))],
             widths=[14, 16, 7, 9, 10, 9, 13, 13])
    bk.sheet('吊顶检查', ['问题', '房间', '冷/热', '长 m', '说明'],
             [[q['type'], q['room'], '冷' if q['kind'] == 'cold' else '热', round(q['len'] / 1000, 2), q['detail']] for q in N['PB']] +
             [['吊顶', o['name'], '', '', o['src']] for o in CEIL.rooms], widths=[10, 12, 7, 8, 70])
    xlsx = bk.save(os.path.splitext(r.out)[0] + '_工程量.xlsx')
    q = {row[0]: row[3] for row in NB['rows']}
    print(f'outlets {sum(not o["source"] for o in outs)} ({sum(o["kind"] == "cold" and not o["source"] for o in outs)} cold / {sum(o["kind"] == "hot" and not o["source"] for o in outs)} hot) '
          f'from {len(fx)} fixtures; pipe {q["管材合计"]:.2f} m, crossings {B["crossings"]}, missed {B["miss"]}; ceiling problems {len(N["PB"])} -> {r.out}, {xlsx}')
    for f in fx: print(f"  {NEED[f['type']][0]} @ {f['room']} {[round(sum(p[k] for p in f['box'])/4) for k in (0,1)]}")


if __name__ == '__main__':
    main()
