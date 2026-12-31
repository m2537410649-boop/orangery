"""吊頂：每間是什麼頂、多高，管子放不放得進去（使用者 2026-10-25「把吊頂加上去，然後檢查問題」）。

讀吊頂布置圖（精工的畫法）：
- 打叉的矩形 + 裡面寫「+2870MM 原顶白乳胶漆」= 原頂（沒有吊頂，管子藏不住）；打叉但沒寫標高的是到頂櫃，不算。
- 大圓 + 裡面寫標高 = 圓形原頂。
- 房間裡其他部分 = 邊吊，下吊多少看房間裡的「-300」「-350」（取最大）。
- 寫「集成吊顶 / 桑拿木吊顶 / 满顶」的房間整間是吊頂；集成吊頂沒寫高度的用 FULL_DEFAULT。
沒有吊頂圖（新新图1）：照 projects/*.json 的 "ceiling"（我判斷的）：層高、濕區整間吊頂高、其他房間邊吊寬和下吊。

檢查（每根吊頂內的水平管，每 50 取一點）：
- 原頂下面 -> 管子露明；
- 管子底 < 吊頂面 + 龍骨層 KEEL -> 撞龍骨（吊頂封不上）；
- 管子頂 > 樓板 - HANGER -> 吊卡裝不下。
"""
import math, re
from rooms import inside

from rules import KEEL, HANGER, PIPE_R, FULL_DEFAULT          # 數字和出處在 tools/rules.py（2026-10-27 搬過去）




class Ceiling:
    """rooms: [{'name', 'poly', 'kind': 'band'|'full'|'none', 'level', 'slab', 'holes': [原頂多邊形], 'src'}]"""
    def __init__(self, rooms, notes=()):
        self.rooms = rooms; self.notes = list(notes)
        self._surfaces = []
        from shapes import polygon
        from shapely.prepared import prep
        for r in rooms:
            for s in r.get('surfaces',[]):
                g=polygon(s['poly'])
                for h in s.get('holes',[]): g=g.difference(polygon(h))
                self._surfaces.append((prep(g),s,r['name']))

    def at(self, p):
        """-> (kind, 吊頂面高, 樓板高, 房名)；kind: 'band' 'full' 'open'（原頂下）'none'（不在任何房間）"""
        if self._surfaces:
            from shapely.geometry import Point
            q=Point(p)
            for g,s,name in self._surfaces:
                if g.covers(q):
                    kind='unknown' if s['confidence']=='unconfirmed' else s['kind']
                    return kind,s['level'],s['slab'],name
        for r in self.rooms:
            if r['poly'] and inside(p, r['poly']):
                if r['kind'] == 'none' or any(inside(p, h) for h in r['holes']): return 'open', None, r['slab'], r['name']
                return r['kind'], r['level'], r['slab'], r['name']
        return 'none', None, None, None


def from_sheet(D, R, slab_default=2870, drop_default=300):
    """Read registered ceiling faces, retaining local levels and uncertain data."""
    if 'ceiling' not in R.S: return None
    from collections import Counter
    from shapely.geometry import LineString, Point
    from shapely.ops import unary_union, polygonize
    from shapes import polygon, polygons, coords
    E = D.in_win(R.S['ceiling']['win']); tb = lambda p: R.to_base('ceiling', p)
    T = [(e.text.replace('\n', ' ').strip(), tb(e.pts[0])) for e in E if e.text]
    # Ignore cabinet symbols, luminaires, and diagonals. Their internal lines
    # must not create additional ceiling openings.
    lines = []
    for e in E:
        if e.text or e.layer in ('图框','家具内线','文字+内线','块层','标高及字','文字标注层'): continue
        for a, b in e.segs:
            if abs(a[0]-b[0]) < 1 or abs(a[1]-b[1]) < 1:
                lines.append(LineString([tb(a),tb(b)]))
        for x,y,r in e.circles:
            if r > 400: lines.append(Point(tb((x,y))).buffer(r,48).exterior)
    faces = list(polygonize(unary_union(lines)))
    def containing(p):
        hits = [f for f in faces if f.covers(Point(p))]
        return min(hits,key=lambda f:f.area) if hits else None
    drops, original = [], []
    for t,p in T:
        m = re.fullmatch(r'[-－]\s*(\d{3})',t)
        if m:
            f = containing(p)
            if f is not None and f.area > 150000: drops.append((int(m.group(1)),p,f,t))
        m = re.fullmatch(r'\+\s*(\d{4})\s*(?:MM|毫米)?',t,re.I)
        if m and any('原顶' in u and math.dist(p,q)<700 for u,q in T):
            f = containing(p)
            if f is not None and not any(f.equals(g) for _,_,g in original): original.append((int(m.group(1)),p,f))
    out, notes = [], []
    all_original = unary_union([f for _,_,f in original]) if original else None
    for r in R.rooms:
        if not r['poly']: continue
        shape=polygon(r['poly']); inn=[t for t,p in T if shape.covers(Point(p))]
        levels=[v for v,p,f in original if shape.covers(Point(p))]
        slab=max(levels) if levels else slab_default
        local=[v for v,p,f,t in drops if shape.covers(Point(p))]
        text=' '.join(inn); assumed=False; parent_material=False
        if r.get('parent'):
            parent=next((q for q in R.rooms if q['name']==r['parent']),None)
            if parent:
                pt=polygon(parent['poly'])
                parent_material=any(re.search('集成吊顶|铝扣板',t) and pt.covers(Point(p)) for t,p in T)
        material=re.search('集成吊顶|铝扣板|桑拿木|满顶|悬浮满顶',text)
        intersecting=[v for v,p,f,t in drops if f.intersection(shape).area>100000]
        if material or parent_material:
            kind='full'
            if re.search('桑拿木|满顶',material.group(0) if material else ''):
                level=slab-(Counter(local).most_common(1)[0][0] if local else drop_default);assumed=not bool(local)
            else:
                level=slab-Counter(local).most_common(1)[0][0] if local else FULL_DEFAULT;assumed=not bool(local)
            src=(material.group(0) if material else '相邻卫生间集成吊顶材质（湿区关联）')
            if assumed:src+=f'，标高未标，{level} 仅供预览/待确认'
        elif local or intersecting:
            kind='band'; d=Counter(local or intersecting).most_common(1)[0][0];level=slab-d
            src=f'按吊顶实际分区读取，下吊 -{d}（局部标高另列）'
        elif levels or (all_original is not None and all_original.intersection(shape).area>shape.area*0.5):
            kind='none';level=None;src='原顶（按原顶标高及闭合轮廓识别）'
        else:
            kind='unknown';level=None;src='吊顶类型/标高待确认，未按房名自动补顶'
        holes=[]
        if kind=='band' and all_original is not None:
            holes=[coords(f) for f in polygons(shape.intersection(all_original)) if f.area>10000]
        surfaces=[]; remaining=shape
        # Original surface has priority over surrounding decorative rings.
        for v,p,f in original:
            part=remaining.intersection(f)
            for q in polygons(part):
                if q.area>10000:surfaces.append({'poly':coords(q),'holes':[],'kind':'open','level':None,'slab':v,'source':f'原顶 +{v}，闭合轮廓','confidence':'drawing'})
            remaining=remaining.difference(f)
        # Each annotated face is a separate level; never collapse -280/-300/-350.
        for v,p,f,t in drops:
            part=remaining.intersection(f)
            for q in polygons(part):
                if q.area>10000:surfaces.append({'poly':coords(q),'holes':[list(h.coords)[:-1] for h in q.interiors],
                    'kind':'band','level':slab-v,'slab':slab,'source':t+'，闭合吊顶分区','confidence':'drawing'})
            remaining=remaining.difference(f)
        for q in polygons(remaining):
            if q.area>10000:surfaces.append({'poly':coords(q),'holes':[list(h.coords)[:-1] for h in q.interiors],
                'kind':'open' if kind=='none' else kind,'level':level,'slab':slab,'source':src,
                'confidence':'unconfirmed' if assumed or kind=='unknown' else 'inferred'})
        out.append({'name':r['name'],'poly':r['poly'],'kind':kind,'level':level,'slab':slab,'holes':holes,'src':src,
                    'surfaces':surfaces,'level_assumed':assumed,'slab_assumed':not bool(levels)})
        notes.append(f"{r['name']}：{src}；局部标高 " + '、'.join(str(v) for v in sorted({s['level'] for s in surfaces if s['level'] is not None})))
    result=Ceiling(out,notes);result.registration=R.alignment.get('ceiling',{})
    return result


def from_config(R, cfg):
    """沒有吊頂圖：設定裡的 ceiling（我判斷的）"""
    import plan
    slab = cfg.get('slab', 2800); full = cfg.get('full_level', 2400); band_w = cfg.get('band_width', 600); drop = cfg.get('drop', 300)
    wet = cfg.get('full_rooms', '卫|厨'); none = cfg.get('none_rooms', '阳台')
    out = []
    for r in R.rooms:
        if not r['poly']: continue
        if re.search(none, r['name']): k, lv, H, src = 'none', None, [], '没有吊顶（我判断）'
        elif re.search(wet, r['name']): k, lv, H, src = 'full', full, [], f'整间吊顶 {full}（我判断）'
        else:
            hole = plan.inset([tuple(p) for p in r['poly']], band_w)
            k, lv, H, src = 'band', slab - drop, ([hole] if hole and len(hole) >= 3 else []), f'四周边吊 宽 {band_w} 下吊 {drop}，中间原顶（我判断）'
        out.append({'name': r['name'], 'poly': r['poly'], 'kind': k, 'level': lv, 'slab': slab, 'holes': [list(map(tuple, h)) for h in H], 'src': src})
    return Ceiling(out, [f"{o['name']}：{o['src']}；楼板 {o['slab']}" for o in out])


def check(C, pipes, step=50):
    """pipes: [(kind, a, b, z)] 吊頂內水平管 -> 問題 [{'type', 'kind', 'room', 'a', 'b', 'len', 'z', 'detail'}]（連續的點併成一段）"""
    probs = []
    for kind, a, b, z in pipes:
        L = math.dist(a, b); n = max(1, int(L / step)); cur = None
        for k in range(n + 1):
            p = (a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
            ck, lv, slab, room = C.at(p)
            t = None; det = ''
            if ck == 'open': t, det = '露明', f'原顶下面没有吊顶，管子藏不住（楼板 {slab}）'
            elif ck == 'unknown': t, det = '吊顶待核', '此处吊顶类型或标高没有明确图纸依据，不能判为通过'
            elif ck in ('band', 'full'):
                if z - PIPE_R < lv + KEEL: t, det = '撞龙骨', f'管底 {z - PIPE_R:.0f} 低于吊顶面 {lv} + 龙骨 {KEEL} = {lv + KEEL}，吊顶封不上'
                elif z + PIPE_R > slab - HANGER: t, det = '贴楼板', f'管顶 {z + PIPE_R:.0f} 离楼板 {slab} 不到 {HANGER}，吊卡装不下'
            if t and cur and cur['type'] == t and cur['room'] == room: cur['b'] = p
            else:
                if cur: probs.append(cur)
                cur = {'type': t, 'kind': kind, 'room': room, 'a': p, 'b': p, 'z': z, 'detail': det} if t else None
        if cur: probs.append(cur)
    for q in probs: q['len'] = math.dist(q['a'], q['b'])
    return [q for q in probs if q['len'] >= 100]                      # 不到 100 的是轉角處取樣碰到的點，不算


def need_height(C, segs, step=100):
    """管子走過的吊頂裡，最低能放冷水管的高度：max(吊頂面 + 龍骨 + 管半徑)，取整到 10；和最緊的樓板 -> (冷管高, 樓板最低處)"""
    need, slab = 0, 1e9
    for a, b in segs:
        L = math.dist(a, b); n = max(1, int(L / step))
        for k in range(n + 1):
            p = (a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n)
            ck, lv, sl, _ = C.at(p)
            if ck in ('band', 'full'): need = max(need, lv + KEEL + PIPE_R); slab = min(slab, sl)
    return (math.ceil(need / 10) * 10 if need else None), (slab if slab < 1e9 else None)
