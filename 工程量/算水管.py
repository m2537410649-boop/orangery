#!/usr/bin/env python3
"""水管工程量：量設計師畫的冷熱水管，再算同樣出水口最省的走法，出 Excel + DXF。

    .venv/bin/python 工程量/算水管.py 工程量/projects/精工艺匠图框施工图A.json      （在倉庫根目錄跑）
輸出在 out/：<圖名>_水管工程量.xlsx、<圖名>_水管最优.dxf（AutoCAD 打開看走法）、<圖名>_水管最优.png
"""
import json, math, os, re, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
from qto import water, pipes_in, paths, takeoff_water as tw, excel, render
from dxf import load
import sheets, rooms, rules

cfg_path = sys.argv[1]; cfg = json.load(open(cfg_path)); W = cfg['water']
name = os.path.splitext(os.path.basename(cfg['dxf']))[0]
OUT = os.path.join(HERE, 'out'); os.makedirs(OUT, exist_ok=True)
log_lines = []
def log(*a):
    s = ' '.join(str(x) for x in a); print(s); log_lines.append(s)

t0 = time.time()
D = load(os.path.join(paths.CAD, cfg['dxf']))
DRAWN = W.get('mode') != 'fixtures'                # fixtures：圖上沒畫水管，從潔具推出水口（新新图1，2026-10-22）
if DRAWN:
    S = sheets.find(D, cfg.get('sheets'))
    if 'water' not in S: sys.exit('找不到水路圖（圖名要有「水路」或「给水」），或在 projects/*.json 的 "sheets" 指定 water 的範圍；沒畫水管的圖用 water.mode = "fixtures"')
    R = rooms.Rooms(D, S)
    log(f'讀圖 {time.time() - t0:.0f} s；水路圖「{S["water"]["title"]}」；房間 {len(R.rooms)} 間（外形取自 {R.poly_from}）')
    # ---- 原圖
    P = pipes_in.drawn(D, R, W); st = {}; O = {}
    for k in ('cold', 'hot'):
        st[k] = water.stats(P[k]['segs'])
        O[k] = pipes_in.outlets(st[k]['ends'], pipes_in.marks(D, R, W.get(f'{k}_marks', [])))
    outs = tw.outlets_info(O, R)
else:
    from qto import fixtures
    R = rooms.SeedRooms(D, cfg['win'], cfg['rooms'])
    log(f'讀圖 {time.time() - t0:.0f} s；沒有水路圖，從潔具推出水口；房間 {len(R.rooms)} 間（房名是我判斷的）：' + '、'.join(f"{r['name']} {r['S']}" for r in R.rooms))
    for n in R.notes: log('  ' + n)
    walls0 = [tuple(map(tuple, w)) for w in R.walls_sheet['walls']]
    outs = fixtures.outlets(D, R, W, walls0, log=log)
    P = {k: {'segs': [], 'hops': []} for k in ('cold', 'hot')}; st = {k: water.stats([]) for k in ('cold', 'hot')}
    O = {k: [o['pt'] for o in outs if o['kind'] == k] for k in ('cold', 'hot')}
    for o in outs: log(f"  出水口 {o['room']} {o['use']} {'冷' if o['kind'] == 'cold' else '热'} {[round(v) for v in o['pt']]}" + ('（起點，我判斷的位置）' if o['source'] else ''))
from qto import ceiling, scene as _sc, structure
CEIL = (ceiling.from_sheet(D, R) if DRAWN else None) or ceiling.from_config(R, cfg.get('ceiling', {}))
ARCH = structure.read(D,R,CEIL,cfg.get('structure')) if DRAWN else {'beams':[],'openings':[],'notes':[]}
for note in R.notes + ARCH['notes']: log('识别：'+note)
src_c = [o['pt'] for o in outs if o['source'] and o['kind'] == 'cold']; src_h = [o['pt'] for o in outs if o['source'] and o['kind'] == 'hot']
if W.get('source_cold'): src_c = [tuple(W['source_cold'])]
if W.get('source_hot'): src_h = [tuple(W['source_hot'])]
if not src_c or not src_h: sys.exit('認不出進水點 / 熱水器：在 projects/*.json 的 water 裡寫 source_cold、source_hot（面積圖座標）')
if DRAWN:
    log(f'原圖：冷 {st["cold"]["length"] / 1000:.2f} m、熱 {st["hot"]["length"] / 1000:.2f} m；出水口 冷 {len(O["cold"]) - 1} 熱 {len(O["hot"]) - 1}；'
        f'過橋彎 {len(P["cold"]["hops"]) + len(P["hot"]["hops"])}')

# ---- 最優（qto/route.py，水路圖 tools/gen_water.py 也用它：圖上的管就是採購單上的管）
from qto import route
N = route.best(R, outs, CEIL, ARCH, W.get('pipe_height', 'auto'), log=log, src_c=src_c[0], src_h=src_h[0])
B, NB, PB, RT = N['B'], N['NB'], N['PB'], N['RT']
walls, polys, win, floor_polys = N['walls'], N['polys'], N['win'], N['floor_polys']
_dseg = route.dseg
log(f'（{time.time() - t0:.0f} s）')
if DRAWN:
    bad = RT.in_wall(st['cold']['segs']) + RT.in_wall(st['hot']['segs'])
    log(f'檢查 原圖：在牆身裡順著走 > 400 的管段 {len(bad)} 處' + ''.join(f'\n   {[round(v) for v in a]} → {[round(v) for v in b]} 長 {L:.0f}' for a, b, L in bad))

# ---- 原圖的數量，和最優比（走吊頂，陽台走地下）
hops_drawn = len(P['cold']['hops']) + len(P['hot']['hops'])
NA = tw.network(st['cold']['segs'], st['hot']['segs'], outs, floor_polys, hops_drawn)
QA, QB = NA['rows'], NB['rows']
eqA = water.equiv(st['cold']) + water.equiv(st['hot']) + len(NA['cross_low']) * rules.EQ_CROSS
eqB = water.equiv(B['cold_stats']) + water.equiv(B['hot_stats']) + len(NB['cross_low']) * rules.EQ_CROSS   # 只算管和管件（位置加價只用來挑方案）
qa = {r[0]: r[3] for r in QA}; qb = {r[0]: r[3] for r in QB}
log((f'走吊頂、陽台走地下：原圖 {qa["管材合计"]:.2f} m → ' if DRAWN else '走吊頂、陽台走地下：') + f'最優 {qb["管材合计"]:.2f} m；吊卡 {qa["吊卡（吊顶内水平管）"]} → {qb["吊卡（吊顶内水平管）"]}，陽台轉下牆 {len(NA["trans"])} → {len(NB["trans"])} 處')
PA = (ceiling.check(CEIL, route.top_pipes(NA)) + structure.check(ARCH, structure.network_pipes(NA, outs))) if DRAWN else []
from collections import Counter as _C
log(f'吊頂檢查 最優：' + ('、'.join(f'{t} {n} 處' for t, n in _C(q['type'] for q in PB).items()) or '沒有問題') +
    (f'；原圖：' + ('、'.join(f'{t} {n} 處' for t, n in _C(q['type'] for q in PA).items()) or '沒有問題') if DRAWN else ''))
for q in PB: log(f"   {q['type']} {q['room']} {'冷' if q['kind'] == 'cold' else '热'}水 {q['len'] / 1000:.2f} m：{q['detail']}")

# ---- Excel
bk = excel.Book()
rows = []
for (it, spec, u, a, why), (_, _, _, b, whyb) in zip(QA, QB):
    buy, n, nu = tw.purchase(b, u, it)
    loss = rules.LOSS_PIPE if u == 'm' else (rules.LOSS_FIT if it != '出水口' else 0)
    rows.append([it, spec, u, round(a, 2) if DRAWN else '', round(b, 2), round(b - a, 2) if DRAWN else '', f'{loss:.0%}', round(buy, 2) if u == 'm' else buy, f'{n} {nu}' if u == 'm' else '', whyb])
rows.append(['当量长度（比较用）', '管长 + 弯头×0.6 m + 三通×1.2 m + 地下交叉×1.2 m', 'm', round(eqA / 1000, 2) if DRAWN else '', round(eqB / 1000, 2), round((eqB - eqA) / 1000, 2) if DRAWN else '', '', '', '', '局部阻力折成直管长；越小越省、水压损失越小'])
bk.sheet('采购清单', ['项目', '规格', '单位', '原图数量', '最优数量', '差（最优−原图）', '损耗/备用', '最优采购数量', '折合', '说明'], rows,
         widths=[22, 26, 6, 11, 11, 13, 10, 13, 12, 46], title_line=f'{name} 给水管工程量（冷热水，PPR dn20）  {time.strftime("%Y-%m-%d")}',
         fill_col={5: excel.BEST, 8: excel.BEST})
bk.sheet('出水口', ['房间', '用途（我判断的）', '冷/热', '距地 mm', '走法', '立管 m', '立管管卡', 'X', 'Y'],
         [[o['room'], o['use'], '冷' if o['kind'] == 'cold' else '热', o['H'] if not o['source'] else '', '' if o['source'] else ('地面转上' if o['floor'] else '吊顶转下'),
           round(tw.riser(o) / 1000, 2) if not o['source'] else '', tw.vcount(tw.riser(o)) if not o['source'] else '', round(o['pt'][0]), round(o['pt'][1])]
          for o in sorted(outs, key=lambda o: (o['room'], o['kind']))],
         widths=[14, 16, 7, 9, 10, 9, 9, 13, 13])
seg_rows = []
for lab, N in (('原图', NA), ('最优', NB)):
    for k, kn in (('cold', '冷'), ('hot', '热')):
        sp = rules.CLAMP_COLD if k == 'cold' else rules.CLAMP_HOT
        for zone, zn in (('top', '吊顶内'), ('low', '阳台地下')):
            segs = N['zones'][k][zone]
            if not segs: continue
            for r in sorted(water.stats(segs)['runs'], key=lambda r: -r['L']):
                seg_rows.append([lab, kn, zn, round(r['L'] / 1000, 3), len(water.clamp_points([r], sp)), round(r['a'][0]), round(r['a'][1]), round(r['b'][0]), round(r['b'][1])])
bk.sheet('直管段和管卡', ['方案', '冷/热', '位置', '直管段长 m', '管卡/吊卡 个', '起点 X', '起点 Y', '终点 X', '终点 Y'], seg_rows, widths=[8, 7, 10, 11, 12, 13, 13, 13, 13], num_fmt='0.000')
bk.sheet('吊顶检查', ['方案', '问题', '房间', '冷/热', '长 m', '管高 mm', '说明', '起点 X', '起点 Y', '终点 X', '终点 Y'],
         [[lab, q['type'], q['room'], '冷' if q['kind'] == 'cold' else '热', round(q['len'] / 1000, 2), q['z'], q['detail'],
           round(q['a'][0]), round(q['a'][1]), round(q['b'][0]), round(q['b'][1])] for lab, L in (('最优', PB), ('原图', PA)) for q in L] +
         [['吊顶', '', o['name'], '', '', '', o['src'] + f"；楼板 {o['slab']}" + (f"，吊顶面 {o['level']}" if o['level'] else ''), '', '', '', ''] for o in CEIL.rooms],
         widths=[7, 9, 12, 7, 8, 9, 60, 12, 12, 12, 12])
bk.sheet('试过的接法', ['记录'], [[l] for l in log_lines], widths=[150])
basis = [
    ['管材', rules.PIPE, '使用者圖（公司施工說明：冷熱水都用 4 分熱水管）；进户主管是否用 6 分待确认'],
    ['管材损耗', f'{rules.LOSS_PIPE:.0%}，每根 {rules.PIPE_STICK / 1000:.0f} m', '我判断（家装常见 3–5%）'],
    ['管件备用', f'{rules.LOSS_FIT:.0%}', '我判断'],
    ['管卡最大间距', f'水平冷 {rules.CLAMP_COLD}、水平热 {rules.CLAMP_HOT}、立管 {rules.CLAMP_RISER} mm', 'GB 50242-2002 表 3.3.8 塑料管 dn20（记忆，待核原文）'],
    ['管卡位置', f'每段直管离两端管件 {rules.CLAMP_END} 各 1 个，中间等分、间距不超过上面的最大值；短于 {2 * rules.CLAMP_END} 的放中间 1 个', '家装常见做法 150–300（我判断取 150）'],
    ['出水口距地', '、'.join(f'{k} {v}' for k, v in rules.OUTLET_H.items()), '知识/經驗參數表（我判断，待确认）；台盆和淋浴分不出时按 1100 算（宁多不少）'],
    ['出水口用途', '卫生间单冷=马桶、冷热=台盆或淋浴；厨房=水槽；阳台单冷=洗衣机', '我判断（图上出水口没写用途）'],
    ['进水点 / 热水器', '图上管子起点（门厅那一端）' if DRAWN else W.get('source_note', ''), '我判断，位置以现场为准' + ('：原图冷热管都从这里出，没有画热水器' if DRAWN else '')],
    ['最优走法规则', '直角走；可以穿房间、垂直穿墙（一次 ≤400）；不在墙身里顺着走；不出户外；卧室、书房、衣帽间算 4 倍长', 'CAD自动化 知识/卡/水路.md（使用者 2026-10-20「省材料，不绕着墙边画」）'],
    ['比较方法', f'当量长度 = 管长 + 弯头×{rules.EQ_ELBOW} + 三通×{rules.EQ_TEE} + 地下交叉×{rules.EQ_CROSS}（mm）；吊顶内交叉不算（热管在上方过去）', 'dn20 弯头约 30d、三通约 60d 的局部阻力当量（记忆，待核）；没有单价时用它代表「材料 + 管件」的总量'],
    ['管高', f'冷水 {rules.CEILING_RUN_H}、热水 {rules.CEILING_RUN_H + _sc.HOT_UP}', f'按吊顶算：最低吊顶面 + 龙骨层 {ceiling.KEEL} + 管半径 {ceiling.PIPE_R}；热管在冷管上方（GB 50242，条号待核）；龙骨层厚是我判断的'],
    ['走法', f'水平管走吊顶（{rules.CEILING_RUN_H} 高）；阳台走地下：吊顶内走到阳台边，在墙里转下到地面，地下走到出水口再转上', '使用者 2026-10-21（问了领导）。全部走地的合计另列一行，只作比较'],
    ['卧室、书房上方', '主管尽量不从卧室、书房、衣帽间吊顶上过（算 4 倍长），阳台也一样（只进去接阳台出水口）', '我判断：漏水不落在床上；阳台没有吊顶'],
    ['水压试验', '工作压力 1.5 倍且 ≥0.6 MPa', 'GB 50242-2002 第 4.2.1 条（记忆，待核）'],
    (['原图读法', f'冷水层 {W["cold_layers"]}、热水层 {W["hot_layers"]}，只算模型空间的散线（底图在图块里）', 'projects/' + os.path.basename(cfg_path)] if DRAWN else
     ['出水口来源', '图上没画水管：按洁具（图块）推出水口，背靠最近的墙，左热右冷间距 150；房名、进水点、热水器位置是我判断的', 'projects/' + os.path.basename(cfg_path)]),
] + [['房间说明', n, ''] for n in R.notes]
bk.sheet('依据与假设', ['项目', '取值', '出处 / 说明'], basis, widths=[16, 60, 70])
xlsx = bk.save(os.path.join(OUT, f'{name}_水管工程量.xlsx'))

# ---- DXF（面積圖座標）
import ezdxf
doc = ezdxf.new('R2018', setup=True); ms = doc.modelspace()      # setup：帶標準線型（DASHED），不帶的話 AutoCAD 打不開（2026-10-21）
LY = (('底图', 8), ('最优冷水管', 4), ('最优热水管', 1), ('最优冷水管-地下', 4), ('最优热水管-地下', 1), ('原图冷水管', 151), ('原图热水管', 11),
      ('最优吊卡', 6), ('最优地面管卡', 30), ('原图吊卡', 211), ('转下墙', 2), ('出水口', 3), ('文字', 2))
for ly, col in LY: doc.layers.add(ly, color=col)
doc.layers.get('最优冷水管-地下').dxf.linetype = doc.layers.get('最优热水管-地下').dxf.linetype = 'DASHED'
doc.layers.get('原图吊卡').off()                  # 原圖的管卡預設關著，要比再打開
import fonts; HZ = fonts.style(doc)
T = lambda t, p, h=80, ly='文字': ms.add_text(t, height=h, dxfattribs={'layer': ly, 'style': HZ, 'insert': p})
for a, b in walls: ms.add_line(a, b, dxfattribs={'layer': '底图'})
for k, kn in (('cold', '冷'), ('hot', '热')):
    for a, b in NB['zones'][k]['top']: ms.add_line(a, b, dxfattribs={'layer': f'最优{kn}水管'})
    for a, b in NB['zones'][k]['low']: ms.add_line(a, b, dxfattribs={'layer': f'最优{kn}水管-地下'})
for ly, segs in (('原图冷水管', st['cold']['segs']), ('原图热水管', st['hot']['segs'])):
    for a, b in segs: ms.add_line(a, b, dxfattribs={'layer': ly})
def clamp_marks(N, layer_top, layer_low):
    # 管卡畫成跨在管上的短橫（長 120），方向和管子垂直
    for key, ly in (('cold_top', layer_top), ('hot_top', layer_top), ('cold_low', layer_low), ('hot_low', layer_low)):
        k = key.split('_')[0]; zone = 'top' if key.endswith('top') else 'low'
        segs = N['zones'][k][zone]
        for p in N['clamps'][key]:
            s0 = min(segs, key=lambda s: _dseg(p, s)); horiz = abs(s0[0][1] - s0[1][1]) < 1
            ms.add_line((p[0], p[1] - 60) if horiz else (p[0] - 60, p[1]), (p[0], p[1] + 60) if horiz else (p[0] + 60, p[1]), dxfattribs={'layer': ly})
clamp_marks(NB, '最优吊卡', '最优地面管卡'); clamp_marks(NA, '原图吊卡', '原图吊卡')
for k, p in NB['trans']:
    ms.add_circle(p, 50, dxfattribs={'layer': '转下墙'}); T('吊顶转下到地面', (p[0] + 70, p[1] + 70), 70, '转下墙')
for o in outs:
    ms.add_circle(o['pt'], 60, dxfattribs={'layer': '出水口'})
    lab = o['use'] if o['source'] else f"{o['use']} {'冷' if o['kind'] == 'cold' else '热'} H{o['H']} 立管卡×{tw.vcount(tw.riser(o))}"
    T(lab, (o['pt'][0] + 80, o['pt'][1] + (40 if o['kind'] == 'cold' else -120)))
lx, ly0 = win[0], win[1] - 800
for i, t in enumerate(['图例：青 = 冷水管，红 = 热水管；实线 = 吊顶内，虚线 = 阳台地下；紫色短横 = 吊卡，橙色短横 = 地面管卡；黄圈 = 吊顶转下到地面',
                       f'管卡：每段直管离管件 {rules.CLAMP_END} 各 1，中间间距 ≤ 冷 {rules.CLAMP_COLD} / 热 {rules.CLAMP_HOT}；立管 ≤ {rules.CLAMP_RISER}（数量写在出水口旁）',
                       '「原图*」图层是设计师原来画的管，「原图吊卡」图层默认关闭']):
    T(t, (lx, ly0 - i * 220), 120)
dxf = os.path.join(OUT, f'{name}_水管最优.dxf')
if os.path.exists(dxf):                            # 使用者可能在這份上畫過東西：不是我的圖層上有物件，就先另存一份，不覆蓋（2026-10-21 蓋掉過使用者的 0 層方案）
    import shutil
    _old = ezdxf.readfile(dxf); mine = {ly for ly, _ in LY}
    theirs = [e for e in _old.modelspace() if e.dxf.layer not in mine]
    if theirs:
        keep = os.path.join(OUT, f'{name}_水管最优_你的修改_{time.strftime("%m%d-%H%M")}.dxf'); shutil.copy2(dxf, keep)
        log(f'！{os.path.basename(dxf)} 裡有你畫的 {len(theirs)} 個物件（圖層 {sorted({e.dxf.layer for e in theirs})}），先另存成 {os.path.basename(keep)} 再寫新的')
doc.saveas(dxf)
_a = ezdxf.readfile(dxf).audit()                   # 存完讀回來檢查：有要修的就是 AutoCAD 可能打不開
if _a.errors or _a.fixes: log(f'！DXF 檢查：錯 {len(_a.errors)}、要修 {len(_a.fixes)}：' + '；'.join(e.message for e in (_a.errors + _a.fixes)[:5]))

class _E: pass
e = _E(); e.segs = walls; e.circles = []
dot = lambda P, c: [((p[0] - 45, p[1] - 45), (p[0] + 45, p[1] + 45)) for p in P] + [((p[0] - 45, p[1] + 45), (p[0] + 45, p[1] - 45)) for p in P]
CLB = NB['clamps']
png = render.png(os.path.join(OUT, f'{name}_水管最优.png'), [e], win, px=1600, style=lambda e: (0, 0, 0),
                 extra=[(NB['zones']['cold']['top'], (0, 110, 240), 3), (NB['zones']['hot']['top'], (220, 0, 0), 3),
                        (NB['zones']['cold']['low'], (0, 200, 220), 3), (NB['zones']['hot']['low'], (255, 120, 0), 3),
                        (dot(CLB['cold_top'] + CLB['hot_top'], 0), (150, 0, 180), 2), (dot(CLB['cold_low'] + CLB['hot_low'], 0), (230, 140, 0), 2),
                        (dot([p for _, p in NB['trans']], 0), (0, 160, 0), 4)])
from qto import scene                              # 3D 檢查頁（使用者 2026-10-25）
S3 = scene.build(name, walls, R, outs, NB, NA if DRAWN else None, ceil=CEIL, probs=PB, architecture=ARCH)
from qto import check3d                            # 3D 檢查：斷開、穿模（使用者 2026-10-25）
G3, X3 = check3d.run(S3)
S3['gaps'] = G3
S3['clashes'] = [{'a': c['a']['a'] if c['a']['zone'] == 'riser' else c['b']['a'], 'b': c['a']['b'] if c['a']['zone'] == 'riser' else c['b']['b'], 'd': round(c['d'] * 1000),
                  'what': f"{'冷' if c['a']['kind'] == 'cold' else '热'}水{ {'top': '水平管', 'riser': '立管', 'low': '地下管', 'drop': '转下墙'}[c['a']['zone']] } × {'冷' if c['b']['kind'] == 'cold' else '热'}水{ {'top': '水平管', 'riser': '立管', 'low': '地下管', 'drop': '转下墙'}[c['b']['zone']] }"} for c in X3]
log(f'3D 檢查：斷開 {len(G3)} 處、穿模 {len(X3)} 處' + ''.join(f"\n   斷開 {'冷' if g['kind'] == 'cold' else '熱'}水 {g['zone']} {g['p']}" for g in G3) + ''.join(f"\n   穿模 {c['what']} 淨距 {c['d']} mm" for c in S3['clashes']))
html = scene.write_html(os.path.join(OUT, f'{name}_水管3D.html'), S3)
json.dump(S3,open(os.path.join(OUT,f'{name}_识别模型.json'),'w',encoding='utf-8'),ensure_ascii=False,indent=2)
log(f'-> {xlsx}\n-> {dxf}\n-> {png}\n-> {html}')

# ---- 給網頁版用的摘要（app/server.py 讀這份，2026-10-25）
json.dump({'name': name, 'time': time.strftime('%Y-%m-%d %H:%M'), 'purchase_header': ['项目', '规格', '单位', '原图数量', '最优数量', '差', '损耗/备用', '最优采购数量', '折合', '说明'],
           'purchase': rows, 'ceiling_problems': [{k: (v if not isinstance(v, tuple) else list(v)) for k, v in q.items()} for q in PB],
           'gaps': len(G3), 'clashes': len(X3), 'pipe_height': {'cold': rules.CEILING_RUN_H, 'hot': rules.CEILING_RUN_H + _sc.HOT_UP},
           'recognition':S3['recognition'],'beam_count':len(ARCH['beams']),
           'files': {'xlsx': os.path.basename(xlsx), 'dxf': os.path.basename(dxf), 'png': os.path.basename(png), 'html': os.path.basename(html)},
           'log': log_lines}, open(os.path.join(OUT, f'{name}_summary.json'), 'w', encoding='utf-8'), ensure_ascii=False, default=str)
