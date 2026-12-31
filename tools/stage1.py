"""Render a resolved layout into the nine drafting sheets."""
import math

import ezdxf
from ezdxf.enums import TextEntityAlignment as TA

import fonts
import furnlib
import geom
import model
from sheets import DRAFT_SHEET_PITCH as D, DRAFT_SHEET_TITLES

FO, FI, TX, CL, EL, DR = '家具外框', '家具内线', '文字标注层', '吊顶', '标高及字', '门'
class StageOne:
    def __init__(self, window, layout):
        self.window = window
        self.layout = layout

    def lib_draw(self, ms, dx, grey=False):
        furnlib.draw(ms, ((FI if grey else layer, [(x + dx, y) for x, y in points])
                          for layer, points in self.layout['placed']))

    def frame(self, ms, k, title):
        x0, y0, x1, y1 = self.window; dx = k * D
        ms.add_lwpolyline([(x0 + dx, y0), (x1 + dx, y0), (x1 + dx, y1), (x0 + dx, y1)], close=True, dxfattribs={'layer': '图框'})
        t = ms.add_text(f'- {title} -', dxfattribs={'layer': TX, 'height': 400, 'style': 'HZ'})
        t.set_placement(((x0 + x1) / 2 + dx, y0 + 500), align=TA.MIDDLE_CENTER)
        t = ms.add_text('比例 1:100　本图尺寸仅供参考，如有误按实际现场而定', dxfattribs={'layer': TX, 'height': 180, 'style': 'HZ'})
        t.set_placement(((x0 + x1) / 2 + dx, y0 + 100), align=TA.MIDDLE_CENTER)

    def text(self, ms, s, x, y, h=150, layer=TX, center=True):
        t = ms.add_text(s, dxfattribs={'layer': layer, 'height': h, 'style': 'HZ'})
        t.set_placement((x, y), align=TA.MIDDLE_CENTER if center else TA.LEFT)

    def names(self, ms, dx):
        for n, (x, y) in self.layout['names'].items(): self.text(ms, ' '.join(n) if len(n) == 2 else n, x + dx, y, 250)

    def furniture(self, ms, dx, grey=False, only_x=False):
        o, i = (FI, FI) if grey else (FO, FI)
        sh = lambda p: (p[0] + dx, p[1])
        for box, inner, kind, label in self.layout['furn']:
            if only_x and kind != 'X': continue
            ms.add_lwpolyline([sh(p) for p in box], close=True, dxfattribs={'layer': o})
            b = [sh(p) for p in box]
            if kind == 'X': ms.add_line(b[0], b[2], dxfattribs={'layer': i}); ms.add_line(b[1], b[3], dxfattribs={'layer': i})
            if kind == 'D': ms.add_line(b[0], b[2], dxfattribs={'layer': i})
            if kind and label and not any(w in label for w in ('书桌', '橱柜')):                        # 定制 pieces: a door every ~600 across the long side (卡/平面布置), a rail in a wardrobe
                xs = [p[0] for p in b]; ys = [p[1] for p in b]; X0, X1, Y0, Y1 = min(xs), max(xs), min(ys), max(ys); hz = X1 - X0 >= Y1 - Y0
                L = (X1 - X0) if hz else (Y1 - Y0); n = max(1, round(L / 600))
                for j in range(1, n):
                    t = j * L / n
                    ms.add_line((X0 + t, Y0) if hz else (X0, Y0 + t), (X0 + t, Y1) if hz else (X1, Y0 + t), dxfattribs={'layer': i})
                if '衣柜' in (label or '') and not only_x:
                    ms.add_line((X0, (Y0 + Y1) / 2) if hz else ((X0 + X1) / 2, Y0), (X1, (Y0 + Y1) / 2) if hz else ((X0 + X1) / 2, Y1), dxfattribs={'layer': i, 'linetype': 'DASHED'} if 'DASHED' in ms.doc.linetypes else {'layer': i})
            if only_x: continue
            for it in inner:
                if it[0] == 'l': ms.add_line(sh(it[1]), sh(it[2]), dxfattribs={'layer': i})
                elif it[0] == 'r': ms.add_lwpolyline([sh(p) for p in it[1]], close=True, dxfattribs={'layer': i})
                elif it[0] == 'c': ms.add_circle(sh(it[1]), it[2], dxfattribs={'layer': i})
                elif it[0] == 'e': ms.add_ellipse(sh(it[1]) + (0,), (it[2] / 2, 0, 0), it[3] / it[2], dxfattribs={'layer': i})
            if label and not grey:
                cx = sum(p[0] for p in b) / 4; cy = sum(p[1] for p in b) / 4
                w = max(p[0] for p in b) - min(p[0] for p in b); h = max(p[1] for p in b) - min(p[1] for p in b)
                if any(abs(cx - nx - dx) < max(900, len(label) * 80) and abs(cy - ny) < 500 for nx, ny in self.layout['names'].values()):
                    cy = min(p[1] for p in b) + 350
                t = ms.add_text(label, dxfattribs={'layer': TX, 'height': 120, 'style': 'HZ', 'rotation': 90 if h > w * 1.5 else 0})
                t.set_placement((cx + (150 if h > w * 1.5 and kind else 0), cy + (0 if h > w * 1.5 else 150 if kind else 0)), align=TA.MIDDLE_CENTER)

    def doors(self, ms, dx, labels=True):
        for (hx, hy), (lx, ly), a0, a1, lab in self.layout['doors']:
            r = math.dist((hx, hy), (lx, ly))
            ms.add_lwpolyline([(x + dx, y) for x, y in geom.door_leaf((hx, hy), (lx, ly), a0, a1)], close=True, dxfattribs={'layer': DR})   # leaf = 40 board
            ms.add_arc((hx + dx, hy), r, a0, a1, dxfattribs={'layer': DR})
            if lab and labels: self.text(ms, lab, hx + dx - r / 2, hy - 200, 120)
        for a, b in self.layout['leaves']: ms.add_line((a[0] + dx, a[1]), (b[0] + dx, b[1]), dxfattribs={'layer': DR})
        if labels:
            for s, (x, y) in self.layout['slide']: self.text(ms, s, x + dx, y, 120)

    def ceiling(self, ms, dx):
        for p in self.layout['ceil']: ms.add_lwpolyline([(x + dx, y) for x, y in p], close=len(p) > 2, dxfattribs={'layer': CL})
        for x0, y0, x1, y1 in self.layout['grid'].values():
            x = x0 + 300
            while x < x1 - 50: ms.add_line((x + dx, y0), (x + dx, y1), dxfattribs={'layer': CL}); x += 300
            y = y0 + 300
            while y < y1 - 50: ms.add_line((x0 + dx, y), (x1 + dx, y), dxfattribs={'layer': CL}); y += 300
        for x, y, s in self.layout['levels']:
            x += dx
            ms.add_lwpolyline([(x, y), (x - 150, y + 150), (x + 150, y + 150)], close=True, dxfattribs={'layer': EL})
            ms.add_line((x - 150, y + 150), (x + 650, y + 150), dxfattribs={'layer': EL})
            ms.add_text(s, dxfattribs={'layer': EL, 'height': 150, 'insert': (x + 20, y + 200), 'style': 'HZ'})
        if dx == 3 * D:                   # the ceiling note only on the ceiling sheet (the next sheets carry their own)
            for n, s in enumerate(self.layout['ceiling_note']): self.text(ms, s, self.window[2] - 7000 + dx, self.window[1] + 3900 - n * 330, 150, TX, False)

    def write(self, source, output):
        doc = ezdxf.readfile(source)
        ms = doc.modelspace()
        fonts.style(doc)
        for layer, color in ((FO, 1), (FI, 8), (TX, 2), (CL, 6), (EL, 3), (DR, 4), ('图框', 7), ('空调风口', 5), ('区域', 253)):
            if layer not in doc.layers:
                ly = doc.layers.add(layer, color=color)
                if layer == '区域':
                    ly.dxf.plot = 0
        source_entities = list(ms)
        plan_layers = {'0', '玻璃', 'yan dao', '区域'}
        ceiling_layers = plan_layers | {'房梁'}
        for sheet, title in enumerate(DRAFT_SHEET_TITLES):
            dx = sheet * D
            if sheet:
                layers = ceiling_layers if sheet in (3, 4) else plan_layers
                for entity in source_entities:
                    if entity.dxf.layer in layers:
                        copy = entity.copy()
                        copy.translate(dx, 0, 0)
                        ms.add_entity(copy)
            self.frame(ms, sheet, title)
            if sheet:
                self.names(ms, dx)
            if sheet in (1, 2):
                self.furniture(ms, dx)
                self.lib_draw(ms, dx)
                self.doors(ms, dx)
            if sheet in (3, 4, 5):
                self.furniture(ms, dx, grey=True, only_x=True)
                self.ceiling(ms, dx)
            if sheet == 5:
                self.doors(ms, dx, labels=False)
            if sheet in (6, 7):
                self.furniture(ms, dx, grey=True)
                self.lib_draw(ms, dx, grey=True)
                self.doors(ms, dx, labels=False)

        doc.saveas(output)
        x0, y0, x1, y1 = self.window
        curtains = list(model.curtains(model.build(output, (x0 + D, y0, x1 + D, y1))))
        if '窗帘' not in doc.layers:
            doc.layers.add('窗帘', color=30)
        for _, (start, end), normal in curtains:
            self.curtain(ms, start, end, normal)
        doc.saveas(output)

    def curtain(self, ms, start, end, normal):
        a, b = (start[0] - D, start[1]), (end[0] - D, end[1])
        horizontal = normal[0] == 0
        count = max(2, int(math.dist(a, b) // 100))
        wave = []
        for index in range(count + 1):
            offset = 25 if index % 2 else -25
            x = a[0] + (b[0] - a[0]) * index / count
            y = a[1] + (b[1] - a[1]) * index / count
            wave.append((x, y + offset) if horizontal else (x + offset, y))
        ceiling_box = [(x + normal[0] * 100, y + normal[1] * 100) for x, y in (a, b)]
        for sheet in (1, 2):
            ms.add_lwpolyline([(x + sheet * D, y) for x, y in wave], dxfattribs={'layer': '窗帘'})
        for sheet in (3, 4):
            ms.add_lwpolyline([(x + sheet * D, y) for x, y in ceiling_box], dxfattribs={'layer': CL})
