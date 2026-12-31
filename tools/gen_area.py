"""Area sheet without AutoCAD: plan.json (from plan.py / model.py) -> a DXF with only the new content + the same
content as a LISP job. One set of draw calls feeds both, so what is checked in the DXF is what the job draws.

    import gen_area
    total, misfit = gen_area.build(P, 'out/x_area.dxf', job='dxm_x_area', names={...}, notes=[...], note_xy=(x, y))
    .venv/bin/python tools/gen_area.py plan.json out/x_area.dxf --job dxm_x_area --note-xy X Y [--dx DX]
    .venv/bin/python tools/gen_area.py --check out/x_area.dxf plan.json     # every label inside its frame, areas match

- Coordinates: P is already in the target sheet's drawing coordinates (plan.py read on that sheet); --dx moves it.
- Layers / style follow 知识/卡/面积.md: frames 面积框 (81), text 文字标注层 (2), style HZ (黑体 simhei.ttf, tools/fonts.py),
  centred text = ca-tx (72=1, 73=2), notes = ca-txl (left, baseline).
- Getting it into CAD: run the job, (ca-job "<name>")  (知识/08 「本地生成 → 導回 CAD」).
"""
import argparse, json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plan
from dxf import ezdxf
from job import Job

LAYERS = {'面积框': 81, '文字标注层': 2}
NOTES = ['面积说明：', '1. 面积单位平方米，周长单位米。', '2. 按墙体内边线计算，门洞处以门口为界。', '3. 相通的空间以墙角连线分界（见框线）。',
         '4. 飘窗不计入。', '5. 合计约 {total:.1f} 平方米。', '6. 以现场复核为准。']


class DxfOut:
    """the Job interface used by plan.draw_area (layer / pl / tx / txl), writing DXF entities"""
    def __init__(self):
        self.doc = ezdxf.new('R2018', setup=False); self.ms = self.doc.modelspace()
        import fonts; fonts.style(self.doc)
    def layer(self, name, color=7, ltype='Continuous'):
        if name not in self.doc.layers: self.doc.layers.add(name, color=color)
    def pl(self, ly, pts, closed=False):
        self.layer(ly); self.ms.add_lwpolyline(pts, close=closed, dxfattribs={'layer': ly})
    def ln(self, ly, x0, y0, x1, y1):
        self.layer(ly); self.ms.add_line((x0, y0), (x1, y1), dxfattribs={'layer': ly})
    def ci(self, ly, x, y, r):
        self.layer(ly); self.ms.add_circle((x, y), r, dxfattribs={'layer': ly})
    def tx(self, ly, s, x, y, h=200, rot=0):     # = ca-tx / ca-txr: middle centre
        self.layer(ly); t = self.last = self.ms.add_text(s, dxfattribs={'layer': ly, 'style': 'HZ', 'height': h, 'halign': 1, 'valign': 2, 'rotation': rot})
        t.dxf.insert = t.dxf.align_point = (x, y)
    def txl(self, ly, s, x, y, h=200):           # = ca-txl: left baseline
        self.layer(ly); self.last = self.ms.add_text(s, dxfattribs={'layer': ly, 'style': 'HZ', 'height': h, 'insert': (x, y)})


class Tee:
    def __init__(self, *outs): self.outs = outs
    def __getattr__(self, k): return lambda *a, **kw: [getattr(o, k)(*a, **kw) for o in self.outs]


def build(P, path, job=None, names=None, notes=NOTES, note_xy=None, dx=0, dy=0, note_h=150, note_gap=330):
    d = DxfOut(); outs = [d]
    for ly, c in LAYERS.items(): d.layer(ly, c)
    if job:
        j = Job(job); j.layer('文字标注层', 2); outs.append(j)
    t = Tee(*outs)
    total = plan.draw_area(t, P, names=names, dx=dx, dy=dy)
    if note_xy:
        for k, s in enumerate(notes):
            t.txl('文字标注层', s.format(total=total), note_xy[0] + dx, note_xy[1] + dy - note_gap * (k + 1), note_h)
    d.doc.saveas(path)
    if job: j.save(f'"rooms={len(P["rooms"])} total={total:.1f}"')
    return total, P['label_misfit']


def check(path, P, dx=0, dy=0):
    """re-read the DXF: each room has one frame, its name + numbers lie inside it, numbers = plan.py's"""
    doc = ezdxf.readfile(path); ms = doc.modelspace()
    frames = [[(p[0], p[1]) for p in e.get_points()] for e in ms.query('LWPOLYLINE[layer=="面积框"]')]
    texts = [(e.dxf.text, (e.dxf.align_point if e.dxf.halign else e.dxf.insert)) for e in ms.query('TEXT')]
    bad = []
    for r in P['rooms']:
        want = [f"{r['area']:.1f}", f"{r['perim']:.1f}"]
        fr = [(x + dx, y + dy) for x, y in plan.inset([tuple(v) for v in r["poly"]], 0)]
        inside = [s for s, p in texts if any(w in s for w in want) and plan._inside((p[0], p[1]), fr)]
        if not any(plan._inside((p[0], p[1]), fr) for s, p in texts if r['name'][0] in s): inside = []
        if not inside: bad.append(f"{r['name']}: numbers {want} not inside its frame")
    for e in ms.query('TEXT[layer=="文字标注层"]'):   # whole text box inside one frame, not crossing a line
        if not e.dxf.halign: continue
        p = e.dxf.align_point; w, h = plan._tw(e.dxf.text, e.dxf.height) / 2, e.dxf.height / 2
        if abs(e.dxf.rotation % 180 - 90) < 1: w, h = h, w
        if not any(plan._box_in(f, p[0] - w, p[1] - h, p[0] + w, p[1] + h) for f in frames):
            bad.append(f"text '{e.dxf.text}' crosses a frame line")
    a = sum(plan._area_perim(f)[0] for f in frames)
    return dict(frames=len(frames), rooms=len(P['rooms']), texts=len(texts), bad=bad,
                styles=sorted({e.dxf.style for e in ms.query('TEXT')}), frame_area_m2=round(a, 1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('plan'); ap.add_argument('out'); ap.add_argument('--job'); ap.add_argument('--dx', type=float, default=0)
    ap.add_argument('--note-xy', type=float, nargs=2); ap.add_argument('--check', action='store_true')
    a = ap.parse_args()
    P = json.load(open(a.plan, encoding='utf-8'))
    if not a.check:
        total, mis = build(P, a.out, a.job, note_xy=a.note_xy, dx=a.dx); print(f'total {total:.1f} m2  misfit {mis} -> {a.out}')
    print(check(a.out, P, a.dx))


if __name__ == '__main__':
    main()
