"""網頁版：讀一份 DXF，給頁面畫平面、讓使用者修正（房名、潔具、進水點、熱水器）。

兩種圖：
- 成套圖、有水路圖、而且 projects/ 裡已經有設定（精工）：照設定算，頁面只顯示平面和「計算」；
- 單張平面布置圖（新新图1）：自動找牆、房間（沒房名就猜）、潔具（看圖塊名），使用者在頁面上改完再算。
"""
import contextlib, glob, io, json, math, os, re, sys
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path.insert(0, ROOT)
from qto import paths
from dxf import load
import plan, sheets, rooms

USES = ['淋浴', '台盆', '马桶', '厨房水槽', '洗衣机', '浴缸']
SUGGEST = [('淋浴', r'淋浴头|花洒|淋浴'), ('台盆', r'洗手台|台盆|面盆|洗脸|洗手盆'), ('马桶', r'马桶|坐便|蹲厕|蹲便|座便'),
           ('厨房水槽', r'水槽|洗菜|洗碗盆'), ('洗衣机', r'洗衣机'), ('浴缸', r'浴缸')]


def find_config(path):
    """projects/*.json 裡 dxf 指向同一個檔的設定"""
    b = os.path.basename(path)
    for f in glob.glob(os.path.join(ROOT, 'projects', '*.json')):
        try: c = json.load(open(f, encoding='utf-8'))
        except Exception: continue
        if os.path.basename(c.get('dxf', '')) == b: return f, c
    return None, None


def _win(D):
    """單張平面：牆層的外包範圍（不用整個檔，圖塊裡常有很遠的雜線）"""
    layers, _ = plan.wall_layers(D.ents)
    P = [p for e in D.ents if e.layer in layers for p in e.pts]
    if not P: P = [p for e in D.ents for p in e.pts]
    xs = sorted(p[0] for p in P); ys = sorted(p[1] for p in P); n = len(xs)
    lo = lambda v: v[int(n * 0.002)]; hi = lambda v: v[int(n * 0.998) - 1]
    return [lo(xs) - 1500, lo(ys) - 1500, hi(xs) + 1500, hi(ys) + 1500]


def fixtures(D, win):
    """可能是用水潔具的圖塊（看名字），每個一筆 {id, name, use, box}；巢狀的同用途只留裡面那個"""
    box = {}
    for e in D.ents:
        if e.inst < 0: continue
        b = e.bbox()
        if not b: continue
        g = box.setdefault(e.inst, [1e18, 1e18, -1e18, -1e18])
        g[0] = min(g[0], b[0]); g[1] = min(g[1], b[1]); g[2] = max(g[2], b[2]); g[3] = max(g[3], b[3])
    byid = {i.id: i for i in D.inserts}
    def full(iid):                                      # 圖塊自己 + 裡面巢狀圖塊的外包
        kids = [iid] + [i.id for i in D.inserts if i.parent == iid]
        B = [box[k] for k in kids if k in box]
        return [min(b[0] for b in B), min(b[1] for b in B), max(b[2] for b in B), max(b[3] for b in B)] if B else None
    out = []
    for i in D.inserts:
        use = next((u for u, rx in SUGGEST if re.search(rx, i.name)), None)
        if not use: continue
        b = full(i.id)
        if not b or not (win[0] <= (b[0] + b[2]) / 2 <= win[2] and win[1] <= (b[1] + b[3]) / 2 <= win[3]): continue
        if b[2] - b[0] > 4000 or b[3] - b[1] > 4000: continue
        out.append({'id': i.id, 'name': i.name, 'use': use, 'box': [round(v) for v in b], 'parent': i.parent})
    ids = {f['id']: f for f in out}
    keep = []
    for f in out:                                       # 淋浴間裡有淋浴頭：留淋浴頭
        if any(g['parent'] == f['id'] and g['use'] == f['use'] for g in out): continue
        keep.append(f)
    # 同名圖塊在同一處重複（複製兩次）的去掉
    uniq = {}
    for f in keep: uniq.setdefault((f['name'], tuple(round(v / 50) for v in f['box'])), f)
    return list(uniq.values())


def analyze(path):
    path = os.path.abspath(path)
    D = load(path); S = sheets.find(D)
    cfg_path, cfg = find_config(path)
    res = {'path': path, 'name': os.path.splitext(os.path.basename(path))[0], 'sheets': {k: v['title'] for k, v in S.items()},
           'config': os.path.basename(cfg_path) if cfg_path else None}
    if cfg and cfg.get('water', {}).get('mode') != 'fixtures':
        # 成套圖、照已有設定：平面用面積圖座標（和計算一樣）
        R = rooms.Rooms(D, S); Pw = R.walls_sheet; dx, dy = R.shift(R.poly_from)
        from qto import ceiling,structure
        C=ceiling.from_sheet(D,R);M=structure.read(D,R,C,cfg.get('structure'))
        res.update(mode='drawn', walls=[[[a[0] + dx, a[1] + dy], [b[0] + dx, b[1] + dy]] for a, b in Pw['walls']],
                   rooms=[{'name': r['name'], 'seed': list(r['seed']), 'poly': [list(p) for p in r['poly']], 'area': r['S'],
                           'geometry_area':r['geo_S'],'source':r['src'],'unconfirmed':r.get('unconfirmed',False),'boundary_unconfirmed':r.get('boundary_unconfirmed',False)} for r in R.rooms if r.get('poly')],
                   beams=M['beams'],openings=M['openings'],recognition_notes=R.notes+M['notes'],
                   ceilings=[{'name':c['name'],'source':c['src'],'levels':sorted({s['level'] for s in c.get('surfaces',[]) if s['level'] is not None}),
                              'unconfirmed':c.get('level_assumed') or c['kind']=='unknown'} for c in C.rooms] if C else [],
                   alignment=R.alignment,
                   fixtures=[], sources={k: cfg['water'].get(k) for k in ('source_cold', 'source_hot')}, cfg=cfg,
                   note='房名优先读原图；跨图按墙体校准，开放区按面积/周长校核。橙色表示待核；梁底标高和未标吊顶高度不能判为检查通过。')
        return res
    win = cfg['win'] if cfg else _win(D)
    E = D.in_win(win)
    with contextlib.redirect_stdout(io.StringIO()):
        if cfg and cfg.get('rooms'):
            P = plan.read(E, tuple(win), names=[(n, tuple(p)) for n, p in cfg['rooms']]); guessed = False
        else:
            P = plan.read_sheet(E, tuple(win)); guessed = P.get('names_from') == 'guessed'
    rs = [{'name': r['name'], 'seed': r['seed'], 'poly': r['poly'], 'area': r['area'],
           'source':'按面积、形状和连通关系推测，需确认' if guessed else '图纸文字/已保存配置',
           'unconfirmed':guessed} for r in P['rooms']]
    if cfg and cfg.get('water', {}).get('fixtures'):
        fx = []
        for k, s in enumerate(cfg['water']['fixtures']):
            from qto import fixtures as F
            for b in F._box(D, s): fx.append({'id': f'cfg{k}-{len(fx)}', 'name': s.get('block') or f"{s.get('layer')} 的线", 'use': s['use'], 'box': [round(v) for v in b], 'spec': s})
    else:
        fx = fixtures(D, win)
    W = cfg.get('water', {}) if cfg else {}
    res.update(mode='fixtures', win=[round(v) for v in win], walls=P['walls'], rooms=rs, fixtures=fx,
               sources={k: W.get(k) for k in ('source_cold', 'source_hot', 'heater_cold_in')}, cfg=cfg,
               names_guessed=guessed,
               note=('房名是猜的，请点房间改名；' if guessed else '') + '出水口按洁具推：点洁具可以改用途或去掉；进水点、热水器要在图上点出来')
    return res


def make_config(a, edits):
    """頁面改完的東西 -> projects/_网页_<名>.json（fixtures 模式）"""
    fx = []
    for f in edits['fixtures']:
        if f.get('use') in (None, '', '不算'): continue
        if f.get('spec'): s = dict(f['spec']); s['use'] = f['use']; fx.append(s)
        elif f.get('near'): fx.append({'use': f['use'], 'near': f['near'], 'layer': f.get('layer'), 'r': f.get('r', 450)})
        else: fx.append({'use': f['use'], 'box': f['box']})
    src = edits['sources']
    hc = src.get('heater_cold_in') or ([src['source_hot'][0] - 150, src['source_hot'][1]] if src.get('source_hot') else None)
    cfg = {'dxf': a['path'], '_说明': '网页版生成（房名、洁具、进水点、热水器都是使用者在网页上确认的）', 'win': a['win'],
           'rooms': [[r['name'], r['seed']] for r in edits['rooms']],
           'water': {'mode': 'fixtures', 'fixtures': fx, 'source_cold': src['source_cold'], 'source_hot': src['source_hot'], 'heater_cold_in': hc,
                     'source_note': '网页上点的位置'},
           'ceiling': edits.get('ceiling') or (a.get('cfg') or {}).get('ceiling') or {}}
    return cfg
