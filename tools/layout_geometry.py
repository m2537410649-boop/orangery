"""Room geometry and annotations used by the explicit layout specification."""
import math

import plan
from home_rules import named

ROT = {'N': 0, 'E': -90, 'S': 180, 'W': 90}


def rectangle(x0, y0, x1, y1):
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


class Room:
    def __init__(self, r):
        xs = [p[0] for p in r['poly']]; ys = [p[1] for p in r['poly']]
        self.name, self.poly = r['name'], r['poly']
        self.x0, self.y0, self.x1, self.y1 = min(xs), min(ys), max(xs), max(ys); self.full = (self.x0, self.y0, self.x1, self.y1)
        # the main rectangle: on each side the wall line with the most length (door recesses, wall bumps ignored)
        cx, cy = (self.x0 + self.x1) / 2, (self.y0 + self.y1) / 2; V, H = {}, {}
        for a, b in zip(r['poly'], r['poly'][1:] + r['poly'][:1]):
            if a[0] == b[0]: V[a[0]] = V.get(a[0], 0) + abs(a[1] - b[1])
            elif a[1] == b[1]: H[a[1]] = H.get(a[1], 0) + abs(a[0] - b[0])
        def pick(D, f, c):   # lines carrying >= 30% of the side; the innermost (an opening's closure line is not the wall)
            K = [k for k in D if f(k)]
            if not K: return None
            m = max(D[k] for k in K); return min((k for k in K if D[k] >= 0.3 * m), key=lambda k: abs(k - c))
        nz = lambda v, d: d if v is None else v                   # 0 is a coordinate, not "none"
        self.x0 = nz(pick(V, lambda k: k < cx, cx), self.x0); self.x1 = nz(pick(V, lambda k: k > cx, cx), self.x1)
        self.y0 = nz(pick(H, lambda k: k < cy, cy), self.y0); self.y1 = nz(pick(H, lambda k: k > cy, cy), self.y1)
        seed = r.get('seed', (cx, cy))
        if not (self.x0 <= seed[0] <= self.x1 and self.y0 <= seed[1] <= self.y1):
            # An L-shaped balcony's longest edges can select its narrow return,
            # away from the room label. Use a real interior rectangle instead.
            xs = {p[0] for a, p in zip(self.poly, self.poly[1:] + self.poly[:1]) if abs(p[1] - a[1]) >= 600} | {self.full[0], self.full[2]}
            ys = {p[1] for a, p in zip(self.poly, self.poly[1:] + self.poly[:1]) if abs(p[0] - a[0]) >= 600} | {self.full[1], self.full[3]}
            cand = [(a, b, c, d) for a in xs for c in xs for b in ys for d in ys
                    if a < seed[0] < c and b < seed[1] < d and c - a >= 1000 and d - b >= 1000]
            for a, b, c, d in sorted(cand, key=lambda q: -(q[2] - q[0]) * (q[3] - q[1])):
                if plan._box_in(self.poly, a + 8, b + 8, c - 8, d - 8):
                    self.x0, self.y0, self.x1, self.y1 = a, b, c, d; break
        self.win = {side: [] for side in 'NESW'}

    def side(self, s):    # (wall coordinate, lo, hi, inward unit normal)
        return {'N': (self.y1, self.x0, self.x1, (0, -1)), 'S': (self.y0, self.x0, self.x1, (0, 1)),
                'E': (self.x1, self.y0, self.y1, (-1, 0)), 'W': (self.x0, self.y0, self.y1, (1, 0))}[s]


def near_side(rm, a, b, tol=260):
    m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2); hz = abs(a[1] - b[1]) < 1
    if hz:
        if abs(m[1] - rm.y1) <= tol: s = 'N'
        elif abs(m[1] - rm.y0) <= tol: s = 'S'
        else: return None
        lo, hi = sorted((a[0], b[0]))
        return (s, max(lo, rm.x0), min(hi, rm.x1)) if min(hi, rm.x1) - max(lo, rm.x0) > 100 else None
    if abs(m[0] - rm.x1) <= tol: s = 'E'
    elif abs(m[0] - rm.x0) <= tol: s = 'W'
    else: return None
    lo, hi = sorted((a[1], b[1]))
    return (s, max(lo, rm.y0), min(hi, rm.y1)) if min(hi, rm.y1) - max(lo, rm.y0) > 100 else None


def sliding_leaves(a, b):
    """Two overlapping leaves, each 55% of the opening and offset 40 mm."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if not length:
        return
    for start, stop, offset in ((0, .55, -20), (.45, 1, 20)):
        yield tuple(
            (a[0] + dx * t - dy / length * offset, a[1] + dy * t + dx / length * offset)
            for t in (start, stop)
        )


def room_label(room, occupied):
    width = text_width(room.name)
    half_width = (width + 100) / 2
    half_height = 200

    def overlaps(x, y):
        return any(
            x - half_width < right and left < x + half_width
            and y - half_height < top and bottom < y + half_height
            for left, bottom, right, top in occupied
        )

    x, y = plan.label_point({'poly': room.poly, 'seed': room.poly[0]}, 250 * len(room.name), 300)
    if not overlaps(x, y):
        return x, y
    candidates = ((x + i * 100, y + j * 100) for i in range(-40, 41) for j in range(-40, 41))
    for cx, cy in sorted(candidates, key=lambda p: math.dist(p, (x, y))):
        if not overlaps(cx, cy) and plan._box_in(
            room.poly, cx - half_width, cy - half_height, cx + half_width, cy + half_height
        ):
            return cx, cy
    return x, y


def text_width(name):
    return 250 * .95 * (3 if len(name) == 2 else len(name))


def _clear_of_cabinets(rm, layout):
    """The main rectangle of a room, less the cabinets that reach the ceiling along its sides."""
    x0, y0, x1, y1 = rm.x0, rm.y0, rm.x1, rm.y1          # a to-ceiling cabinet along a side: the band starts at its front
    for box, _, kind, _ in layout['furn']:
        if kind != 'X': continue
        bx = (min(p[0] for p in box), min(p[1] for p in box), max(p[0] for p in box), max(p[1] for p in box))
        if not (rm.x0 - 5 <= bx[0] and bx[2] <= rm.x1 + 5 and rm.y0 - 5 <= bx[1] and bx[3] <= rm.y1 + 5): continue
        d = {'S': bx[1] - rm.y0, 'N': rm.y1 - bx[3], 'W': bx[0] - rm.x0, 'E': rm.x1 - bx[2]}; sd = min(d, key=d.get)
        if d[sd] > 50: continue
        if sd == 'S': y0 = max(y0, bx[3])
        elif sd == 'N': y1 = min(y1, bx[1])
        elif sd == 'W': x0 = max(x0, bx[2])
        else: x1 = min(x1, bx[0])
    return x0, y0, x1, y1


def _drafting_rule(rm):
    """The ceiling of a room nobody chose one for (sheets drawn without the workbench)."""
    if named(rm.name, 'gusset'):
        return {'kind': 'full', 'levelM': 2.5}
    if named(rm.name, 'hallway', 'entry'):
        return {'kind': 'full', 'levelM': 2.6}
    wide, deep = rm.x1 - rm.x0, rm.y1 - rm.y0
    if named(rm.name, 'living', 'sleeping', 'study') and min(wide, deep) >= 2400 and plan._area_perim(rm.poly)[0] >= 0.85 * wide * deep / 1e6:
        return {'kind': 'band', 'levelM': 2.6}
    return {'kind': 'open'}


def _draw_ceiling(rm, layout, row, at):
    """Lines and levels of one ceiling {'kind': full | band | open, 'levelM', 'slabM'} -> the kind that was drawn."""
    from shapely.geometry import Polygon
    mark = lambda x, y, v: layout['levels'].append((x, y, f'{v:.3f}'))
    slab, kind = row.get('slabM') or 2.8, row['kind'] if row.get('levelM') else 'open'
    if kind != 'open' and named(rm.name, 'gusset'):
        layout['grid'][rm.name] = (rm.x0, rm.y0, rm.x1, rm.y1)
        kind = 'gusset'
    if kind == 'band':
        x0, y0, x1, y1 = _clear_of_cabinets(rm, layout)
        inner = rectangle(x0 + 400, y0 + 400, x1 - 400, y1 - 400)
        # one clean rectangle in the main part of the room: niches and passages stay under the band
        if x1 - x0 > 1400 and y1 - y0 > 1400 and Polygon(inner).difference(Polygon(rm.poly).buffer(-150)).area < 0.02 * Polygon(inner).area:
            layout['ceil'].append(inner)
            mark(rm.x0 + 200, rm.y0 + 150, row['levelM'])
        else:
            layout['problems'].append(f'CEILING {rm.name}: no clear rectangle for a band, drawn flat')
            kind = 'full'
    mark(*at, slab if kind in ('open', 'band') else row['levelM'])
    return kind


CEILING_WORK = {'gusset': '300×300铝扣板集成吊顶', 'band': '轻钢龙骨石膏板边吊，中间保留原顶，涂刷白色乳胶漆', 'full': '轻钢龙骨石膏板平顶，涂刷白色乳胶漆', 'open': '保留原顶，涂刷白色乳胶漆'}


def _ceiling_note(drawn, slab):
    """The words beside the ceiling plan say what is drawn on it; the commonest kind covers 'the other rooms'."""
    groups = sorted(((kind, [n for n, k in drawn if k == kind]) for kind in CEILING_WORK), key=lambda g: len(g[1]))
    groups = [g for g in groups if g[1]]
    names = lambda i, g: '其余房间' if i == len(groups) - 1 and len(g) > 2 else '、'.join(g)
    return [f'天花说明（暂按层高 {slab:.3f}m 示意，最终以现场复测为准）：', *(f'{i + 1}. {names(i, g)}：{CEILING_WORK[kind]}。' for i, (kind, g) in enumerate(groups))]


def ceiling_annotations(rooms, layout, chosen=None):
    """Add ceiling lines and levels, allowing for cabinets drawn to the ceiling."""
    chosen, drawn = {row['name']: row for row in chosen or []}, []
    for rm in rooms:
        nx, ny = layout['names'][rm.name]; nw = text_width(rm.name)   # names are drawn spaced out ("书 房")
        # the level mark under the room name (600 down), or beside it in a narrow room (2026-10-19: it sat on the name)
        cx, cy = (nx, ny - 600 + 500) if min(rm.x1 - rm.x0, rm.y1 - rm.y0) >= 1800 else (nx + nw / 2 + 400, ny - 150 + 500)
        if not plan._inside((cx + 700, cy - 500), rm.poly): cx, cy = nx, ny - 450 + 500        # no room beside: just under the name
        drawn.append((rm.name, _draw_ceiling(rm, layout, chosen.get(rm.name) or _drafting_rule(rm), (cx, cy - 500))))
    layout['ceiling_note'] = _ceiling_note(drawn, next((r['slabM'] for r in chosen.values() if r.get('slabM')), 2.8))
