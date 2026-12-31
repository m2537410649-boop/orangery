"""一份 DXF 裡有很多張圖：找出每張圖的範圍（圖框）和它是什麼圖（看圖名），再用牆線把各張對齊。

    import dxf, sheets
    D = dxf.load('x.dxf'); S = sheets.find(D)        # {role: {'title', 'win', 'n'}}，role 見 ROLES
    a = sheets.align(D, S['area']['win'], S['ceiling']['win'], wall_layers)   # {'shift', 'correction', 'match', 'reliable'}
    .venv/bin/python tools/sheets.py x.dxf [--role plan] [--all]
    sheets.frame_linework(D, wins)                   # 圖框自己的線（邊框、圖簽欄）：識別時排除，不是牆

圖名 -> 角色。同一個角色有幾張時，取內容最多的那張（例：天花材質、天花高度都算 ceiling，材質那張優先）。
沒有圖名的圖（方案模板）手動指定範圍（find 的 manual）。
2026-10-27 從 工程量/qto/sheets.py、registration.py 搬來，出圖和算量共用。
"""
import argparse, math, re
from collections import defaultdict

DRAFT_SHEET_PITCH = 30000
DRAFT_SHEET_TITLES = (
    '量房图标注', '平面布置图', '平面布置图（标注尺寸）', '天花布置图', '天花高度和尺寸标注',
    '灯具定位图', '灯具开关控制图', '插座布置图', '地面铺装图',
)

ROLES = [   # (role, regex on the title)；順序 = 優先
    ('area', r'面积|面積'),
    ('floor', r'地面|地材|铺贴|鋪貼|铺装|鋪裝'),
    ('ceiling_h', r'天花高度|吊顶高度'),
    ('ceiling', r'天花材质|吊顶布置|天花布置|吊顶示意|天花设计|天花图'),
    ('light', r'灯具定位|灯位|灯具布置'),
    ('switch', r'开关|開關'),
    ('socket', r'插座|电源布置'),
    ('water', r'水路|给水|給水'),
    ('build', r'新建墙|砌墙|新建尺寸'),
    ('demolish', r'拆墙|拆除|拆改'),
    ('survey', r'原始|量房|勘测'),
    ('plan', r'平面布置|平面布局|居室平面'),
    ('dims', r'尺寸'),
]
SKIP = r'立面|剖面|节点|大样|目[录錄]|[说說]明|封面|索引|[图圖]例|[详詳][见見]|符[号號]'
INDEX_TITLE = re.compile(
    r'(?:装饰设计工程施工图)?(?:[图圖][纸紙])?目[录錄]表?'
    r'|[图圖][纸紙][类類][别別]及[编編][号號](?:[（(][^）)]+[）)])?'
)


def role_of(title):
    t = re.sub(r'[\s\-－—]', '', title)
    if re.search(SKIP, t) or len(t) > 14 or not t.endswith(('图', '圖')): return None
    for r, rx in ROLES:
        if re.search(rx, t): return r
    return None


def frames(D):
    """圖框候選：(a) 每個圖塊實例自己的線條外包矩形，(b) 大的閉合多段線；寬 > 8000、高 > 5000、像紙（寬高比 1.1–2.2）"""
    G = defaultdict(lambda: [1e18, 1e18, -1e18, -1e18]); C = []
    for e in D.ents:
        if not e.segs: continue
        b = e.bbox()
        if e.inst >= 0:
            g = G[e.inst]; g[0] = min(g[0], b[0]); g[1] = min(g[1], b[1]); g[2] = max(g[2], b[2]); g[3] = max(g[3], b[3])
        if len(e.segs) >= 4 and e.pts[0] == e.pts[-1]: C.append(b)
    ok = lambda b: b[2] - b[0] > 8000 and b[3] - b[1] > 5000 and 1.1 <= (b[2] - b[0]) / (b[3] - b[1]) <= 2.2
    out = {tuple(round(v) for v in b) for b in list(G.values()) + C if ok(b)}
    return sorted(out)


def find_all(D):
    """All titled frames, grouped by role. Ignore title text inside directories and drawing indexes."""
    F = frames(D)
    found = defaultdict(dict)
    indexes = set()
    for e in D.ents:
        if not e.text or len(e.text) > 30 or not e.pts:
            continue
        title = e.text.strip()
        role = role_of(title)
        index = INDEX_TITLE.fullmatch(re.sub(r'\s+', '', title))
        if not role and not index:
            continue
        x, y = e.pts[0]
        containing = [f for f in F if f[0] <= x <= f[2] and f[1] <= y <= f[3]]
        if not containing:
            continue
        frame = min(containing, key=lambda f: (f[2] - f[0]) * (f[3] - f[1]))
        if index:
            indexes.add(frame)
        if role:
            found[role][frame] = {'title': title, 'win': frame}
    return {
        role: [sheet for frame, sheet in by_frame.items() if frame not in indexes]
        for role, by_frame in found.items()
        if by_frame.keys() - indexes
    }


def drawing_area(E, frame, share=.7, snap=5):
    """The plan area of a sheet: the largest cell enclosed by lines that run at least `share` of the frame's width or
    height (outer border, inner border, title-block divider). A plan's own lines never run border to border, so they
    cannot split this cell. `snap` closes hairline gaps where those lines meet. -> (x0, y0, x1, y1); the frame itself
    when its lines enclose no cell."""
    from shapely.geometry import LineString
    from shapely.ops import polygonize, unary_union
    x0, y0, x1, y1 = frame
    lines = []
    for e in E:
        for (ax, ay), (bx, by) in e.segs:
            if abs(ax - bx) <= 1 and abs(ay - by) >= share * (y1 - y0):
                lo, hi = sorted((ay, by)); lines.append(LineString(((ax, lo - snap), (ax, hi + snap))))
            elif abs(ay - by) <= 1 and abs(ax - bx) >= share * (x1 - x0):
                lo, hi = sorted((ax, bx)); lines.append(LineString(((lo - snap, ay), (hi + snap, ay))))
    faces = list(polygonize(unary_union(lines))) if lines else []
    return max(faces, key=lambda f: f.area).exterior.bounds if faces else tuple(frame)


def frame_linework(E, frames, inset=5):
    """Entities drawn by the sheet frames themselves: border, margin and title block. They lie inside a frame and wholly
    outside its plan area; long parallel border lines a wall's thickness apart must never be read as building.
    -> set of id(entity)."""
    out = set()
    boxes = [(e, e.bbox()) for e in E]
    for f in frames:
        inside = [(e, b) for e, b in boxes if b and f[0] - 1 <= b[0] and b[2] <= f[2] + 1 and f[1] - 1 <= b[1] and b[3] <= f[3] + 1]
        a0, b0, a1, b1 = drawing_area([e for e, _ in inside], f)
        a0, b0, a1, b1 = a0 + inset, b0 + inset, a1 - inset, b1 - inset

        def clear(x0, y0, x1, y1):
            return x1 < a0 or x0 > a1 or y1 < b0 or y0 > b1
        for e, b in inside:
            parts = [(min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1])) for p, q in e.segs]
            parts += [(x - r, y - r, x + r, y + r) for x, y, r, *_ in (*e.arcs, *e.circles)]
            if all(clear(*part) for part in parts or [b]):
                out.add(id(e))
    return out


def find(D, manual=None):
    """-> {role: {'title', 'win', 'n'}}；manual = {role: [x0, y0, x1, y1]} 覆蓋自動找的"""
    out = {}
    for role, candidates in find_all(D).items():
        best = max(candidates, key=lambda s: len(D.in_win(s['win'])))
        out[role] = {**best, 'n': len(candidates)}
    for role, win in (manual or {}).items():
        out[role] = {'title': '(手動指定)', 'win': tuple(win), 'n': 1}
    return out


def _lines(E, layers, win):
    out = []
    for e in E:
        if e.layer not in layers or e.dash_pattern:
            continue
        for a, b in e.segs:
            if not all(win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3] for p in (a, b)):
                continue
            if abs(a[0] - b[0]) < 1 and abs(a[1] - b[1]) >= 700:
                out.append((0, (a[0] + b[0]) / 2, min(a[1], b[1]), max(a[1], b[1])))
            elif abs(a[1] - b[1]) < 1 and abs(a[0] - b[0]) >= 700:
                out.append((1, (a[1] + b[1]) / 2, min(a[0], b[0]), max(a[0], b[0])))
    return list(set(tuple(round(v, 2) for v in s) for s in out))


def _length(intervals):
    end, total = -math.inf, 0
    for lo, hi in sorted(intervals):
        total += max(0, hi - max(lo, end))
        end = max(end, hi)
    return total


def align(D, base, target, layers, max_adjust=2500):
    """Register a sheet onto the base sheet by structural wall geometry, never by paper position alone.
    -> shift (target + shift = base), correction vs the frame offset, match (wall length covered), reliable"""
    initial = (base[0] - target[0], base[1] - target[1])
    if tuple(base) == tuple(target):
        return {'shift': [0, 0], 'correction': [0, 0], 'match': 1.0, 'reliable': True}
    ref, src = _lines(D.in_win(base), layers, base), _lines(D.in_win(target), layers, target)
    def candidates(axis):
        votes = defaultdict(float)
        for k, c, lo, hi in src:
            if k != axis:
                continue
            for j, d, a, b in ref:
                if j != k:
                    continue
                v = round(d - c, 1)
                if abs(v - initial[axis]) <= max_adjust:
                    votes[v] += min(hi - lo, b - a)
        return [initial[axis]] + [v for v, _ in sorted(votes.items(), key=lambda it: -it[1])[:10]]
    def score(dx, dy):
        covered, total = 0, 0
        for k, c, lo, hi in ref:
            total += hi - lo
            intervals = []
            for j, d, a, b in src:
                if j == k and abs(d + (dx if k == 0 else dy) - c) <= 3:
                    a += dy if k == 0 else dx
                    b += dy if k == 0 else dx
                    if min(hi, b) > max(lo, a):
                        intervals.append((max(lo, a), min(hi, b)))
            covered += _length(intervals)
        return covered / total if total else 0
    choices = [(score(dx, dy), dx, dy) for dx in candidates(0) for dy in candidates(1)]
    best = max(choices, key=lambda x: (round(x[0], 5), -math.dist(x[1:], initial)))
    reliable = best[0] >= 0.55
    delta = best[1:] if reliable else initial
    return {'shift': list(delta), 'correction': [round(delta[k] - initial[k], 1) for k in (0, 1)],
            'match': round(best[0], 3), 'reliable': reliable}


def main():
    import dxf

    parser = argparse.ArgumentParser(description='按圖名列出模型空間的圖框範圍')
    parser.add_argument('file')
    parser.add_argument('--role', choices=[role for role, _ in ROLES], help='只列這類圖')
    parser.add_argument('--all', action='store_true', help='保留每一張同類圖')
    args = parser.parse_args()
    drawing = dxf.load(args.file)
    if args.all:
        matches = [(role, sheet) for role, sheets in find_all(drawing).items() for sheet in sheets]
    else:
        matches = list(find(drawing).items())
    for role, sheet in sorted(matches, key=lambda item: item[1]['win']):
        if args.role and role != args.role:
            continue
        window = ' '.join(str(round(v)) for v in sheet['win'])
        count = f"  (同類 {sheet['n']} 張)" if sheet.get('n', 1) > 1 else ''
        print(f"{role:10s} {sheet['title']:16s} win {window}{count}")


if __name__ == '__main__':
    main()
