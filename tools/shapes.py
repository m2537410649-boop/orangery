"""Polygons (shapely) shared by recognition, takeoff checks and the 3D export, and the designer's area labels.

    import shapes
    p = shapes.polygon(points)                    # valid shapely Polygon
    L = shapes.area_labels(E, win)                # [{'S', 'C', 'at', 'text'}] from 'S:12.3 C:14.2' / '面积 12.3 / 周长 14.2'
    notes = shapes.fit_area_labels(P, L)          # plan.read result: open-plan cuts moved to match the labels
Moved here 2026-10-27 from 工程量/qto/geometry.py and qto/rooms.py, so drawing and takeoff read rooms the same way.
"""
import re
from shapely.geometry import Polygon, Point, LineString
from shapely.ops import unary_union, split

# 設計師的面積 / 周長標注。見過的寫法：S:12.3 C:14.2（新块）、S:56.2 L:47.5（国瑞府，L = 周長）、
# 面积18.4/周长18.0（精工）、面积3.19m² 周长7.17m（图纸Y，數字後帶單位）。2026-10-27 補 L 和單位：之前後兩種一個都讀不到
UNIT = r'\s*(?:m²|㎡|m2|M2|平方米|平米|m|M|米)?'
LABEL = [re.compile(r'S\s*[:：]\s*([\d.]+)' + UNIT + r'\s*[CL]\s*[:：]\s*([\d.]+)', re.S),
         re.compile(r'面积\s*[:：]?\s*([\d.]+)' + UNIT + r'\s*[/／,，;；\s]*周长\s*[:：]?\s*([\d.]+)', re.S)]


def polygon(points):
    p = Polygon(points)
    return p if p.is_valid else p.buffer(0)


def polygons(g):
    if g.is_empty:
        return []
    if g.geom_type == 'Polygon':
        return [g]
    return [p for part in getattr(g, 'geoms', ()) for p in polygons(part)]


def coords(g):
    return [(round(x, 3), round(y, 3)) for x, y in list(g.exterior.coords)[:-1]]


def area_labels(E, win=None):
    """the designer's area / perimeter labels (m2, m) on a sheet; 'at' is the text position"""
    out = []
    for e in E:
        if not e.text or not e.pts: continue
        if win and not (win[0] <= e.pts[0][0] <= win[2] and win[1] <= e.pts[0][1] <= win[3]): continue
        for rx in LABEL:
            m = rx.search(e.text)
            if m:
                try: out.append({'S': float(m.group(1)), 'C': float(m.group(2)), 'at': e.pts[0], 'text': e.text.replace('\n', ' ')})
                except ValueError: pass
                break
    return out


def fit_area_labels(P, labels):
    """Correct automatic open-plan cuts of plan.read (P, changed in place) using the designer's area/perimeter labels
    (same coordinates as P). Candidates come from actual polygon corners. Only cuts separating two labels and
    materially improving the fit replace the old cut. -> notes on what changed."""
    R = P['rooms']
    cuts = [LineString([tuple(a), tuple(b)]) for a, b in P.get('splits', [])]
    shapes = [polygon(r['poly']) for r in R]
    graph = {i: set() for i in range(len(R))}
    for i, a in enumerate(shapes):
        for j in range(i):
            common = a.boundary.intersection(shapes[j].boundary)
            if any(common.intersection(c.buffer(55)).length > 200 for c in cuts):
                graph[i].add(j); graph[j].add(i)
    visited, changes = set(), []
    for i in graph:
        if i in visited or not graph[i]:
            continue
        stack, group = [i], set()
        while stack:
            j = stack.pop()
            if j in group:
                continue
            group.add(j); stack.extend(graph[j])
        visited |= group
        if len(group) != 2:
            continue
        ids = sorted(group); targets = []
        for j in ids:
            matches = [l for l in labels if shapes[j].covers(Point(l['at']))]
            if len(matches) != 1:
                break
            targets.append(matches[0])
        if len(targets) != 2:
            continue
        whole = unary_union([shapes[j] for j in ids])
        if whole.geom_type != 'Polygon':
            continue
        def error(parts):
            return sum(abs(p.area / 1e6 - t['S']) / max(t['S'], 1) +
                       0.15 * abs(p.length / 1000 - t['C']) / max(t['C'], 1)
                       for p, t in zip(parts, targets))
        old = [shapes[j] for j in ids]; best = (error(old), old, None)
        x0, y0, x1, y1 = whole.bounds
        for axis in (0, 1):
            for value in sorted({q[axis] for q in whole.exterior.coords}):
                line = LineString([(value, y0 - 100), (value, y1 + 100)] if axis == 0 else
                                  [(x0 - 100, value), (x1 + 100, value)])
                parts = polygons(split(whole, line))
                if len(parts) != 2 or min(p.area for p in parts) < 1e6:
                    continue
                ordered = []
                for t in targets:
                    found = [p for p in parts if p.covers(Point(t['at']))]
                    if len(found) != 1:
                        break
                    ordered.append(found[0])
                if len(ordered) != 2 or ordered[0].equals(ordered[1]):
                    continue
                score = error(ordered)
                if score < best[0]:
                    best = (score, ordered, line)
        if best[2] is None or error(old) - best[0] < 0.1:
            continue
        for j, shape in zip(ids, best[1]):
            R[j].update(poly=coords(shape), area=round(shape.area / 1e6, 2), perim=round(shape.length / 1000, 2))
        common = best[1][0].boundary.intersection(best[1][1].boundary)
        segments = [common] if common.geom_type == 'LineString' else list(getattr(common, 'geoms', ()))
        P['splits'] = [s for s in P.get('splits', []) if not whole.buffer(60).covers(LineString([tuple(a) for a in s]))]
        for seg in segments:
            if seg.geom_type == 'LineString' and seg.length > 100:
                a, b = list(seg.coords)[0], list(seg.coords)[-1]
                P['splits'].append([[a[0], a[1]], [b[0], b[1]]])
        changes.append('、'.join(R[j]['name'] for j in ids) + '：按设计师面积/周长校核开放区域分界')
    return changes
