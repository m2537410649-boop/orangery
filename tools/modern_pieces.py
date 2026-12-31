"""Fitted and modern pieces drawn to any size, next to the fixed blocks of 素材库 (furnlib.find / pick / pieces use them).

An open shower floor, a vanity between two walls or a dining bench has the size of its place, so it is drawn from its name:

    开放淋浴_900x1650_LF     the sides without a wall (as seen with the back wall up: L left, F front, R right) get a water bar
    蹲便器_500x750           squat pan with a concealed cistern behind it
    一体盆浴室柜_1100x500    vanity with a moulded basin, two basins from 1500 on
    洗衣池柜_900x600         laundry sink with washboard            大单槽_750x430 (kitchen sink with one large bowl)
    现代沙发_2700x950        转角沙发组_3000x2050_L (corner sofa, tea tables, rug)    岩板茶几_1200x600
    餐桌椅_1800x1550_6人     卡座餐桌_1500x1500_4人 (bench against the wall)

A piece is what furnlib expects: origin at the middle of the back, body in y [-d, 0], 'o' outlines and 'i' inner lines as
flat coordinate lists.
"""
import math
import re

SQUAT = '蹲便'
OPEN_SHOWER = '开放淋浴'
BAR = 60                                  # water bar at the open sides of a shower floor
_NAME = re.compile(r'^(开放淋浴|蹲便器|一体盆浴室柜|洗衣池柜|大单槽|现代沙发|转角沙发组|岩板茶几|餐桌椅|卡座餐桌)_(\d{3,4})x(\d{3,4})(?:_([LFR]{1,3}|\d人))?$')
TYPE = {'开放淋浴': 'shower', '蹲便器': 'toilet', '一体盆浴室柜': 'basin', '洗衣池柜': 'basin', '大单槽': 'sink', '现代沙发': 'sofa',
        '转角沙发组': 'sofa (L / with table)', '岩板茶几': 'coffee table', '餐桌椅': 'dining set', '卡座餐桌': 'dining set'}
# offered in the workbench's piece list; any other size can be drawn as well
OFFERED = ('开放淋浴_900x900_FR', '开放淋浴_900x1200_FR', '开放淋浴_1200x900_F', '开放淋浴_1600x900_F', '蹲便器_500x750',
           '一体盆浴室柜_600x450', '一体盆浴室柜_800x500', '一体盆浴室柜_1000x500', '一体盆浴室柜_1200x500', '一体盆浴室柜_1500x500',
           '洗衣池柜_600x600', '洗衣池柜_900x600', '大单槽_600x430', '大单槽_750x430', '现代沙发_2100x950', '现代沙发_2700x950', '现代沙发_3000x950',
           '转角沙发组_3000x2050_L', '转角沙发组_3000x2050_R', '岩板茶几_1000x600', '岩板茶几_1200x600',
           '餐桌椅_1200x1450_4人', '餐桌椅_1400x1500_4人', '餐桌椅_1800x1550_6人', '卡座餐桌_1500x1500_4人', '卡座餐桌_1800x1500_6人')
_CACHE = {}


def is_squat(name):
    return bool(name) and SQUAT in str(name)


def is_open_shower(name):
    return bool(name) and str(name).startswith(OPEN_SHOWER)


def _box(x0, y0, x1, y1):
    return [x0, y0, x1, y0, x1, y1, x0, y1, x0, y0]


def _round(x0, y0, x1, y1, r, n=4):
    """Rectangle with rounded corners. A point halfway along every side keeps the sides straight: without it the outline
    is all small turns the same way round, which furnlib.is_curve takes for an arc and draws as a bulging spline."""
    r = min(r, (x1 - x0) / 2, (y1 - y0) / 2)
    out = []
    middle = {-90: (x1, (y0 + y1) / 2), 0: ((x0 + x1) / 2, y1), 90: (x0, (y0 + y1) / 2), 180: ((x0 + x1) / 2, y0)}
    for cx, cy, a in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
        for k in range(n + 1):
            t = math.radians(a + 90 * k / n)
            out += [cx + r * math.cos(t), cy + r * math.sin(t)]
        out += middle[a]
    return out + out[:2]


def _ring(cx, cy, rx, ry=None, n=24):
    ry = rx if ry is None else ry
    return [v for k in range(n + 1) for v in (cx + rx * math.cos(2 * math.pi * k / n), cy + ry * math.sin(2 * math.pi * k / n))]


def _turned(points, cx, cy, deg):
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return [v for x, y in zip(points[::2], points[1::2]) for v in (cx + x * c - y * s, cy + x * s + y * c)]


def _shower(w, d, code):
    code = code or 'FR'
    x0, x1, y0 = -w / 2, w / 2, -d
    o, i = [], []
    if 'F' in code:
        o.append(_box(x0, y0, x1, y0 + BAR))
    if 'L' in code:
        o.append(_box(x0, y0, x0 + BAR, 0))
    if 'R' in code:
        o.append(_box(x1 - BAR, y0, x1, 0))
    i += [_box(-130, -60, 130, 0), [0, -60, 0, -250], _ring(0, -370, 120), _ring(0, -370, 85)]       # mixer, arm, rain head
    # the drain in the closed corner farthest from where one steps in, the floor falling to it (LayoutEngine.showerDrain)
    dx = x1 - 160 if 'L' in code and 'R' not in code else x0 + 160
    dy = y0 + 160 if 'F' not in code else -160
    i += [_box(dx - 60, dy - 60, dx + 60, dy + 60), _ring(dx, dy, 42, n=12)]
    inner = (x0 + BAR * ('L' in code), y0 + BAR * ('F' in code), x1 - BAR * ('R' in code), 0)
    for cx, cy in ((inner[0], inner[1]), (inner[2], inner[1]), (inner[2], inner[3]), (inner[0], inner[3])):
        far = math.hypot(cx - dx, cy - dy)
        if far > 260:
            i.append([dx + (cx - dx) * 95 / far, dy + (cy - dy) * 95 / far, cx, cy])
    return o, i


def _squat(w, d):
    x, top = w / 2, -(d - 600)
    o = [_box(-x, top, x, 0), _round(-x, -d, x, top, 60)]
    i = [_box(-60, top / 2 - 20, 60, top / 2 + 20),
         [-75, top - 90, 75, top - 90, 105, -d + 150, 70, -d + 80, -70, -d + 80, -105, -d + 150, -75, top - 90],
         _ring(0, -d + 165, 45, n=16)]
    for k in range(5):
        y = top - 190 - 55 * k
        i += [[-x + 45, y, -130, y], [130, y, x - 45, y]]
    return o, i


def _vanity(w, d):
    n = 2 if w >= 1500 else 1
    o, i = [_box(-w / 2, -d, w / 2, 0)], []
    bowl = min(540, w / n - 120)
    for k in range(n):
        cx = (k - (n - 1) / 2) * w / n
        i += [_round(cx - bowl / 2, -d + 55, cx + bowl / 2, -120, 50), _ring(cx, -d / 2 - 25, 24, n=12),
              _box(cx - 18, -165, cx + 18, -45), _box(cx - 55, -75, cx + 55, -50)]
    return o, i


def _laundry_sink(w, d):
    bowl = min(620, w - 100)
    x = -w / 2 + 50
    o = [_box(-w / 2, -d, w / 2, 0)]
    i = [_round(x, -d + 60, x + bowl, -110, 40), _ring(x + bowl * 0.3, -d / 2 - 20, 26, n=12), _box(x + bowl * 0.3 - 15, -160, x + bowl * 0.3 + 15, -40)]
    for k in range(6):                                                # washboard
        y = -170 - k * (d - 290) / 6
        i.append([x + bowl * 0.58, y, x + bowl - 45, y])
    return o, i


def _sink(w, d):
    return [_round(-w / 2, -d, w / 2, 0, 30)], [_round(-w / 2 + 35, -d + 35, w / 2 - 35, -85, 45), _ring(w * 0.18, -d / 2 - 20, 40, n=16),
                                                _ring(0, -42, 22, n=12), _box(-11, -200, 11, -42)]


def _cushions(x0, x1, back, seat_front, count):
    step = (x1 - x0) / count
    return [_round(x0 + k * step + 8, seat_front + 15, x0 + (k + 1) * step - 8, back, 35) for k in range(count)]


def _pillow(cx, cy, deg, size=210):
    return _turned(_round(-size, -65, size, 65, 50), cx, cy, deg)


def _sofa(w, d):
    x = w / 2
    o = [_round(-x, -d, x, 0, 70)]
    i = [[-x + 20, -200, x - 20, -200], [-x + 170, -200, -x + 170, -d + 25], [x - 170, -200, x - 170, -d + 25]]
    i += _cushions(-x + 170, x - 170, -215, -d + 10, max(2, round((w - 340) / 780)))
    i += [_pillow(-x + 350, -290, 14), _pillow(x - 350, -290, -14)]
    return o, i


def _corner_group(w, d, hand):
    x, deep, chaise = w / 2, 950, min(1650, d - 200)
    outline = [-x, 0, x, 0, x, -deep, -x + 950, -deep, -x + 950, -chaise, -x, -chaise, -x, 0]
    i = [[-x + 20, -200, x - 20, -200], [x - 170, -200, x - 170, -deep + 20], [-x + 950, -200, -x + 950, -deep]]
    i += [_round(-x + 25, -chaise + 25, -x + 935, -215, 40)] + _cushions(-x + 950, x - 170, -215, -deep, max(1, round((w - 1120) / 780)))
    i += [_pillow(-x + 380, -290, 12), _pillow(x - 350, -290, -14)]
    # tea tables in the corner the sofa leaves, on a rug that reaches under it
    cx, cy = (-x + 950 + x) / 2 + 60, -d + 400
    i += [[-x + 950, -d + 10, x - 60, -d + 10, x - 60, -deep], [-x + 950, -d + 45, x - 95, -d + 45, x - 95, -deep]]
    o = [outline, _ring(cx, cy, 380), _ring(cx - 480, cy - 110, 220) if w >= 3000 else _ring(cx + 440, cy - 130, 200)]
    i.append(_ring(cx, cy, 350))
    if hand == 'R':
        o, i = ([[v * (-1 if k % 2 == 0 else 1) for k, v in enumerate(q)] for q in part] for part in (o, i))
    return o, i


def _tea_table(w, d):
    return [_round(-w / 2, -d, w / 2, 0, 90)], [_round(-w / 2 + 25, -d + 25, w / 2 - 25, -25, 70), _ring(-w / 5, -d / 2, 95), _box(w / 10, -d / 2 - 85, w / 3, -d / 2 + 85)]


def _chair(cx, y, down):
    """A chair pushed under the table; y = its back edge, down = seat towards smaller y."""
    s = 1 if down else -1
    seat = _round(cx - 225, min(y, y - s * 460), cx + 225, max(y, y - s * 460), 70)
    return seat, [cx - 195, y - s * 65, cx + 195, y - s * 65]


def _dining(w, d, seats):
    per = max(1, seats // 2)
    top, low = -350, -d + 350
    o, i = [_round(-w / 2, low, w / 2, top, 40)], [_round(-w / 2 + 30, low + 30, w / 2 - 30, top - 30, 25)]
    for k in range(per):
        cx = -w / 2 + w * (k + 0.5) / per
        for y, down in ((0, True), (-d, False)):
            seat, back = _chair(cx, y, down)
            edge = top if down else low
            # only the part of the chair outside the table is seen
            seat = [v for a, b in zip(seat[::2], seat[1::2]) for v in (a, max(b, edge) if down else min(b, edge))]
            o.append(seat)
            i.append(back)
        for y in (top - 200, low + 200):
            i.append(_ring(cx, y, 110, n=18))
    return o, i


def _bench(w, d, seats):
    per = max(1, seats // 2)
    low = -d + 350
    o = [_box(-w / 2, -480, w / 2, 0), _round(-w / 2 + 40, low, w / 2 - 40, -430, 40)]
    i = [[-w / 2, -110, w / 2, -110], _round(-w / 2 + 70, low + 30, w / 2 - 70, -460, 25)]
    for k in range(per):
        cx = -w / 2 + w * (k + 0.5) / per
        if k:
            i.append([-w / 2 + w * k / per, -110, -w / 2 + w * k / per, -430])
        seat, back = _chair(cx, -d, False)
        o.append([v for a, b in zip(seat[::2], seat[1::2]) for v in (a, min(b, low))])
        i += [back, _ring(cx, -600, 105, n=18), _ring(cx, low + 190, 105, n=18)]
    return o, i


def make(name):
    """The piece with this name, or None when it is not one of these."""
    hit = _NAME.match(str(name or ''))
    if not hit:
        return None
    if name not in _CACHE:
        kind, w, d, code = hit[1], int(hit[2]), int(hit[3]), hit[4] or ''
        if kind == '开放淋浴':
            o, i = _shower(w, d, code)
        elif kind == '转角沙发组':
            o, i = _corner_group(w, d, code or 'L')
        elif kind in ('餐桌椅', '卡座餐桌'):
            if '人' not in code:
                return None                                        # a block of 素材库 with a similar name
            o, i = (_dining if kind == '餐桌椅' else _bench)(w, d, int(code[0]))
        else:
            o, i = {'蹲便器': _squat, '一体盆浴室柜': _vanity, '洗衣池柜': _laundry_sink, '大单槽': _sink, '现代沙发': _sofa, '岩板茶几': _tea_table}[kind](w, d)
        tidy = lambda rows: [[round(v, 1) for v in q] for q in rows]
        _CACHE[name] = {'id': name, 'name': name, 'type': TYPE[kind], 'w': w, 'd': d, 'o': tidy(o), 'i': tidy(i), 'modern': True}
    return _CACHE[name]


def offered():
    return [make(n) for n in OFFERED]


def resized(name, w, d):
    """The same piece in another size (a shower floor or a vanity is made to measure); None for a fixed one."""
    hit = _NAME.match(str(name or ''))
    if not hit or hit[1] == '蹲便器':
        return None
    return make(f'{hit[1]}_{round(w)}x{round(d)}' + (f'_{hit[4]}' if hit[4] else ''))
