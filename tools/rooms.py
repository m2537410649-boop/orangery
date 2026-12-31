"""成套圖的房間表：名字、面積 S、周長 C 以設計師在面積圖上標的為準；房間外形（用來判斷東西在哪一間）從牆線算。

    import dxf, sheets, rooms
    D = dxf.load('x.dxf'); R = rooms.Rooms(D, sheets.find(D))
    R.rooms        # [{'name', 'S', 'C', 'poly', 'geo_S', 'geo_C', 'seed', 'src', ...}]，座標 = 面積圖那張
    R.at(p, role), R.nearest(p, role), R.by_name(name), R.to_base(role, p)
座標：所有張的東西都換到面積圖那張的座標（sheets.align 用牆線對齊，不只按圖框平移）。
外形從哪張算：面積圖、平面布置、地面圖各跑一次 plan.read（帶上面積標注校正開放空間的分界），取「算出的面積和設計師標的最接近」那張。
2026-10-27 從 工程量/qto/rooms.py 搬來，出圖和算量共用。
"""
import io, contextlib, math, re
import plan, shapes, sheets
from home_rules import is_public, named


def norm(t): return plan.room_name(t) or plan.clean_name(t)      # room_name: also the first line of '卧室 / 面积 8.2 / 周长 11.5'


EXTRA = re.compile(r'干区|湿区|露台|门厅|門廳|休闲|衣帽|储藏|洗衣')


def is_room_name(t):
    t = norm(t)
    return bool(t) and len(t) <= 9 and bool(plan.ROOM_WORDS.search(t) or EXTRA.search(t)) and not plan.NOT_ROOM.search(t) \
        and not re.search(r'[:：\d]{3}|定制|柜|另行', t)


def inside(p, poly):
    return plan._inside(tuple(p), [tuple(q) for q in poly])


class Rooms:
    def __init__(self, D, S):
        self.D, self.S = D, S
        self.base = S['area']['win'] if 'area' in S else S['plan']['win']
        self.alignment = {}
        self._wall_layers = plan.wall_layers(D.in_win(self.base), self.base)[0]
        self.rooms, self.notes = [], []
        self._build()

    # ---- coordinates
    def shift(self, role):
        """平移量：那張的座標 + shift = 面積圖座標"""
        if role not in self.alignment:
            self.alignment[role] = sheets.align(self.D, self.base, self.S[role]['win'], self._wall_layers)
        return tuple(self.alignment[role]['shift'])

    def to_base(self, role, p):
        dx, dy = self.shift(role); return (p[0] + dx, p[1] + dy)

    def names_on(self, role):
        return [(norm(e.text), self.to_base(role, e.pts[0])) for e in self.D.texts(self.S[role]['win']) if is_room_name(e.text)]

    # ---- build
    def _labels(self):
        return shapes.area_labels(self.D.texts(self.base))

    def _polys(self, role):
        w = self.S[role]['win']
        dx, dy = self.shift(role)
        seeds = plan.room_names(self.D.in_win(w), w)
        for n, p in self._extra_names:
            q = (p[0]-dx, p[1]-dy)
            if not any(math.dist(q, v) < 300 for _, v in seeds):
                seeds.append((n, q))
        labels = [dict(l, at=(l['at'][0] - dx, l['at'][1] - dy)) for l in self._labels()]     # 面積圖的標注搬到這張
        try:
            with contextlib.redirect_stdout(io.StringIO()): P = plan.read(self.D.in_win(w), w, names=seeds, labels=labels)
        except Exception as ex:
            return None
        regions = [{'name': r['name'], 'poly': [(x + dx, y + dy) for x, y in r['poly']], 'area': r['area'], 'perim': r['perim']} for r in P['rooms']]
        return regions, P

    def _build(self):
        self._extra_names = []
        for role in ('plan', 'area'):
            if role not in self.S: continue
            for n, q in self.names_on(role):
                if re.fullmatch(r'干区|湿区|淋浴间|淋浴区', n) and not any(math.dist(q,p)<300 for _,p in self._extra_names):
                    self._extra_names.append((n,q))
        L = self._labels(); names = self.names_on('area' if 'area' in self.S else 'plan') + self._extra_names
        if not L: self.notes.append('面積圖上沒有找到 S:/C: 或「面积/周长」標注，面積改用牆線算的（誤差較大）')
        best = None
        for role in ('area', 'plan', 'floor'):
            if role not in self.S: continue
            R = self._polys(role)
            if not R: continue
            polys = R[0]; err = 0; hit = 0
            for l in L:
                p = next((r for r in polys if inside(l['at'], r['poly'])), None)
                if p: hit += 1; err += abs(p['area'] - l['S']) / max(l['S'], 1)
                else: err += 1
            score = err + (0 if L else -len(polys))
            if best is None or score < best[0]: best = (score, role, polys, R[1])
        self.poly_from = best[1] if best else None
        polys = best[2] if best else []
        self.walls_sheet = best[3] if best else None
        if best:
            self.notes += self.walls_sheet.get('recognition_notes', [])
        used = set()
        for l in L:
            p = next((i for i, r in enumerate(polys) if inside(l['at'], r['poly'])), None)
            if p is not None and p not in used:
                r = polys[p]; used.add(p)
                inn = sorted({n for n, q in names if inside(q, r['poly'])}, key=lambda n: n != r['name']) or [r['name']]
                name = '/'.join(re.sub(r'\d+$', '', n) if len(inn) > 1 else n for n in inn)
                self.rooms.append({'name': name, 'S': l['S'], 'C': l['C'], 'poly': r['poly'], 'geo_S': r['area'], 'geo_C': r['perim'], 'seed': l['at'], 'src': '設計師標注'})
            else:
                # 沒有外形：用最近的房名（名字在標注上方或左邊為主）
                n = min(names, key=lambda nq: math.dist(nq[1], l['at']) + (600 if nq[1][1] < l['at'][1] - 300 else 0), default=('?', l['at']))
                self.rooms.append({'name': n[0], 'S': l['S'], 'C': l['C'], 'poly': None, 'geo_S': None, 'geo_C': None, 'seed': n[1], 'src': '設計師標注'})
        if not L:
            for r in polys:
                self.rooms.append({'name': r['name'], 'S': r['area'], 'C': r['perim'], 'poly': r['poly'], 'geo_S': r['area'], 'geo_C': r['perim'], 'seed': r['poly'][0], 'src': '牆線計算'})
        # 有名字、沒標面積的空間：牆線圍得出來就用算的面積（標「牆線計算」），否則列進說明
        for n, q in names:
            if any(r['poly'] and inside(q, r['poly']) for r in self.rooms): continue
            if any(not r['poly'] and math.dist(q, r['seed']) < 800 for r in self.rooms): continue
            if is_public(n): self.notes.append(f'「{n}」是公共部分，不算量'); continue
            k = next((i for i, r in enumerate(polys) if i not in used and inside(q, r['poly'])), None)
            if k is None:
                self.notes.append(f'「{n}」沒有面積標注、也圍不出房間，不算量（圖上可能寫了另行設計）'); continue
            r = polys[k]; used.add(k)
            self.rooms.append({'name': n, 'S': r['area'], 'C': r['perim'], 'poly': r['poly'], 'geo_S': r['area'], 'geo_C': r['perim'], 'seed': q, 'src': '牆線計算（圖上沒標面積）'})
            self.notes.append(f'「{n}」圖上沒標面積，用牆線算的 {r["area"]} m² / {r["perim"]} m，請核對')
        seen = {}
        for r in self.rooms: seen.setdefault(r['name'], []).append(r)
        for n, R in seen.items():
            if len(R) > 1:
                R.sort(key=lambda r: (-r['seed'][1], r['seed'][0]))
                for k, r in enumerate(R, 1): r['name'] = f'{n}{k}'
        for r in self.rooms:
            if r['name'] in ('湿区','干区','淋浴间','淋浴区'):
                polygon = shapes.polygon
                wet = [v for v in self.rooms if named(v['name'], 'bathroom')]
                if wet:
                    dx,dy=self.shift(self.poly_from)
                    from shapely.geometry import Point
                    def door_link(v):
                        A,B=polygon(r['poly']),polygon(v['poly'])
                        for o in self.walls_sheet.get('openings',[]):
                            a,b=o['a'],o['b'];mx=(a[0]+b[0])/2+dx;my=(a[1]+b[1])/2+dy
                            nx,ny=(500,0) if abs(a[0]-b[0])<1 else (0,500)
                            p,q=Point(mx+nx,my+ny),Point(mx-nx,my-ny)
                            if (A.covers(p) and B.covers(q)) or (A.covers(q) and B.covers(p)):return True
                        return False
                    parent = min(wet,key=lambda v:(not door_link(v),polygon(v['poly']).distance(polygon(r['poly']))+0.35*polygon(v['poly']).centroid.distance(polygon(r['poly']).centroid)))
                    if polygon(parent['poly']).distance(polygon(r['poly'])) < 500:
                        r['parent'] = parent['name']; r['name'] = parent['name'] + r['name']
                        r['space_type'] = 'wet'; r['src'] += '；湿区文字来自平面图，关联相邻卫生间'
        # Preserve unlabelled enclosed spaces (especially shower compartments).
        # A missing label must not silently remove their geometry from the model.
        if self.walls_sheet:
            dx, dy = self.shift(self.poly_from)
            for k, u in enumerate(self.walls_sheet.get('unnamed', []), 1):
                poly = [(x + dx, y + dy) for x, y in u['poly']]
                seed = plan.label_point(dict(u, seed=u['poly'][0]))
                seed = (seed[0] + dx, seed[1] + dy)
                shallow = min(max(p[a] for p in poly)-min(p[a] for p in poly) for a in (0,1)) < 900
                name = f'未命名区域{k}'
                self.rooms.append({'name': name, 'S': u['area'], 'C': u['perim'], 'poly': poly,
                                   'geo_S': u['area'], 'geo_C': u['perim'], 'seed': seed,
                                   'src': '封闭区域，图上未标房名', 'unconfirmed': True,
                                   'space_type': 'bay' if shallow else 'unknown'})
                self.notes.append(f'{name} {u["area"]} m²：保留边界，名称/用途待确认')
        for r in self.rooms:
            if r['geo_S'] is not None and r['src'] == '設計師標注' and abs(r['geo_S']-r['S']) > max(0.5, r['S']*0.08):
                r['boundary_unconfirmed'] = True
                self.notes.append(f'{r["name"]} 边界待核：标注 {r["S"]} m²，几何 {r["geo_S"]} m²')

    # ---- lookup
    def at(self, p, role=None):
        """點（role 那張的座標；None = 已經是面積圖座標）-> 房間 dict 或 None"""
        q = self.to_base(role, p) if role else p
        for r in self.rooms:
            if r['poly'] and inside(q, r['poly']): return r
        return None

    def nearest(self, p, role=None, maxd=2500):
        q = self.to_base(role, p) if role else p
        r = self.at(q)
        if r: return r
        c = min(self.rooms, key=lambda r: math.dist(q, r['seed']), default=None)
        return c if c and math.dist(q, c['seed']) <= maxd else None

    def by_name(self, name, near=None):
        name = norm(name); C = [r for r in self.rooms if name and (name in r['name'].split('/') or re.sub(r'\d+$', '', r['name']) == name or r['name'] == name)]
        if not C: C = [r for r in self.rooms if name and name in r['name']]
        if near and len(C) > 1: return min(C, key=lambda r: math.dist(near, r['seed']))
        return C[0] if C else None


class SeedRooms(Rooms):
    """沒有成套圖（單張平面、沒有房名字）：房名和位置寫在 projects/*.json 的 "rooms"（我判斷的），外形從牆線算。
    面積、周長用算的（沒有設計師標注）。介面同 Rooms，座標就是這張圖的座標。"""
    def __init__(self, D, win, names):
        self.D, self.S, self.base = D, {}, tuple(win)
        self.rooms, self.notes = [], []
        with contextlib.redirect_stdout(io.StringIO()):
            P = plan.read(D.in_win(win), tuple(win), names=[(n, tuple(p)) for n, p in names])
        self.poly_from = 'plan'; self.walls_sheet = P
        for r in P['rooms']:
            self.rooms.append({'name': r['name'], 'S': r['area'], 'C': r['perim'], 'poly': [tuple(p) for p in r['poly']], 'geo_S': r['area'],
                               'geo_C': r['perim'], 'seed': tuple(r['seed']), 'src': '牆線計算（房名是我判斷的）'})
        self.notes += [p for p in P['problems'] if p.startswith(('SPLIT', 'MERGED', 'LEAK'))]

    def shift(self, role): return (0, 0)
