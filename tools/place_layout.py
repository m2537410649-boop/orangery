"""平面布置規格 -> stage1.dxf（設計師寫 布置.json，工具照規格畫；下游 7 個生成器照常讀）。

  .venv/bin/python tools/place_layout.py --info 项目/<名>/量房.dxf        列出房間、牆、門洞、窗：寫規格前看這個（座標都在量房圖那張）
  .venv/bin/python tools/place_layout.py 项目/<名>/布置.json 项目/<名>/量房.dxf [--allow-fail]   -> 项目/<名>/整套/stage1.dxf + 预览_布置.png + 检查清单.txt
  .venv/bin/python tools/place_layout.py 布置.json <case 資料夾>            資料夾裡已有 量房.dxf + case.json（make_set 切好的）時用這個
  .venv/bin/python tools/place_layout.py --from-layout 平面布置.dxf <out>   使用者在 CAD 改好的稿 -> 同步到各張 -> stage1.dxf（見 from_layout）

單位 mm，座標 = 量房圖那一張（第 1 張）的繪圖座標；+x 向右、+y 向上。方位 N=圖上方(+y) E=右(+x) S=下 W=左。
檢查清單只報告、不自動改；改規格再跑一次。

布置.json（所有欄位都可省的標「可選」）
{
  "rooms": [ {"name": "客厅", "label": [x, y]} ],            # 房名文字放的點（中心）；label 可選，不寫就由工具避開家具自己找
  "doors": [ {"at": [x, y], "type": "swing|slide|none",      # at = 開口中心附近任一點（取最近的門洞）；none = 不裝門（開敞/門洞）
              "hinge": "W", "open": "N", "label": "入户门"} ],  # swing 才要：hinge = 鉸鏈在開口的哪一端（橫牆上的洞寫 W/E，直牆上的洞寫 N/S）、
                                                              # open = 門扇往哪邊開（N/E/S/W，朝向的是房間那一側）；label 可選；width 可選（門扇寬，預設 = 洞寬）
  "items": [ {
      "type": "bed",             # 素材庫類型（bed sofa toilet basin sink stove fridge shower 'washing machine' 'dining set' 'coffee table' ...），
                                 # 或定制柜類（見 BOX_TYPES：wardrobe 'tv cabinet' cabinet desk 'shoe cabinet' bookcase nightstand counter），畫成框
      "w": 1800, "d": 2000,      # w = 沿牆的寬（靠牆那一面的長）、d = 從靠牆面往前的深。素材件只在差距 ≤ 10 % 時縮放，否則用件的原尺寸並在清單提醒
      # ---- 方向：二選一 ----
      "back": "N",               #   靠哪面牆：背（靠牆那面）貼在 N/E/S/W 牆，正面朝相反方向（back N = 靠上牆、朝下）
      "rot": 0,                  #   或角度：逆時針度數，0 = 背在上、朝下（= back N），-90 = back E，180 = back S，90 = back W
      # ---- 位置：二選一 ----
      "at": [x, y],              #   件的外框中心（轉完以後的外框）
      "along": 1800,             #   或 back + along + room：貼著該房間那面牆，along = 沿牆的中心座標（N/S 牆寫 x，E/W 牆寫 y）；gap 可選 = 離牆 mm（預設 0）
      "room": "主卧",            # 所在房間；along 要寫；可選（at 的話按中心落在哪間算）
      "piece": "床_1800x2000",   # 可選：指定素材件名（目录裡的 name），不寫就按 type + 尺寸挑
      "tall": false,             # 可選：到頂（定制柜畫對角線、天花避開）；wardrobe / bookcase / 'shoe cabinet' 預設 true
      "label": "定制衣柜",       # 可選：框裡的文字；定制柜類有預設
      "box": false               # 可選：true = 不用素材件，畫成框
  } ],
  "notes": ["我判斷的：…"]       # 備註，會原樣寫進檢查清單
}
素材件找不到才畫框，清單裡標「沒有素材件」。天花帶、標高、柜子到頂的吊頂避讓以規格中的家具計算。

硬性 FAIL（回傳非 0、不輸出 stage1，預覽圖上出錯的件畫紅叉並編號，原因在檢查清單；--allow-fail 才照樣輸出）：
  每件外框完整落在所屬房間室內（牆內面、窗/玻璃線以內、不進別間；房名和外框中心對得上）、和其他家具/潔具/灶/水槽重疊、
  床/衣柜/沙發在衛生間/廚房/陽台/過道。
其餘檢查只報告：擋門扇/推拉門、高柜擋窗、床頭靠窗、兩件大家具面對面淨距 < 900（通道，近似）、
私密房（卧、卫、客房、儿童）沒有門、沒對上門洞的門、沒素材件的件。
"""
import json
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

import borders
import cad
import furnlib
from home_rules import named
import layout_data
import plan
from layout_geometry import Room, ROT, ceiling_annotations, near_side, room_label, sliding_leaves
from sheets import DRAFT_SHEET_PITCH as D, DRAFT_SHEET_TITLES
from stage1 import DR, FI, FO, TX, StageOne

SIDES = 'NESW'
VEC = {'N': (0, 1), 'E': (1, 0), 'S': (0, -1), 'W': (-1, 0)}
BOX_TYPES = {'wardrobe': ('定制衣柜', True), 'tv cabinet': ('定制电视柜', False), 'cabinet': ('定制柜', False), 'desk': ('定制书桌', False),
             'shoe cabinet': ('定制鞋柜', True), 'bookcase': ('定制书柜', True), 'nightstand': ('', False), 'counter': ('橱柜', False)}
MAJOR = {'bed', 'sofa', 'dining set', 'wardrobe', 'desk', 'cabinet', 'tv cabinet', 'fridge', 'counter', 'bookcase', 'shoe cabinet'}
SIZE_TOL = 0.10


# ---------------------------------------------------------------- reading the survey
def survey(dxf, win):
    wb_path = Path(dxf).with_name('workbench_survey.json')
    if wb_path.is_file():
        data = json.loads(wb_path.read_text(encoding='utf-8'))
        rooms = [Room(r) for r in data.get('rooms', []) if len(r.get('poly', [])) >= 3]
        if rooms:
            P = {
                'rooms': data.get('rooms', []),
                'openings': list(data.get('openings', [])),
                'barriers': [tuple(map(tuple, s)) for s in data.get('barriers', [])],
                'problems': list(data.get('problems', [])),
                'wall_layers': ['0'],
            }
            # Merge any wall-end openings found by plan.read_sheet that workbench didn't mark explicitly
            try:
                fallback = plan.read_sheet(cad.load(dxf), tuple(win))
                for o in fallback.get('openings', []):
                    m = ((o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2)
                    if not any(math.dist(m, ((q['a'][0] + q['b'][0]) / 2, (q['a'][1] + q['b'][1]) / 2)) < 450
                               for q in P['openings']):
                        P['openings'].append(o)
            except Exception:
                pass
            for a, b in P['barriers']:
                for rm in rooms:
                    h = near_side(rm, a, b)
                    if h and (h[1], h[2]) not in rm.win[h[0]]:
                        rm.win[h[0]].append((h[1], h[2]))
            return P, rooms
    P = plan.read_sheet(cad.load(dxf), tuple(win))
    rooms = [Room(r) for r in P['rooms']]
    for a, b in P['barriers']:
        for rm in rooms:
            h = near_side(rm, a, b)
            if h and (h[1], h[2]) not in rm.win[h[0]]: rm.win[h[0]].append((h[1], h[2]))
    return P, rooms


def info(dxf, win):
    P, rooms = survey(dxf, win)
    print(f'量房圖範圍 {" ".join(f"{v:.0f}" for v in win)}（座標 x 右 y 上，N=+y）')
    for rm in rooms:
        print(f'房間 {rm.name}: 主矩形 x {rm.x0:.0f}–{rm.x1:.0f}  y {rm.y0:.0f}–{rm.y1:.0f}  ({(rm.x1 - rm.x0) / 1000:.2f} × {(rm.y1 - rm.y0) / 1000:.2f} m)  '
              f'窗: ' + (', '.join(f'{s} {lo:.0f}–{hi:.0f}' for s in SIDES for lo, hi in rm.win[s]) or '無'))
    for o in P['openings']:
        a, b = o['a'], o['b']; m = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        hit = [rm.name for rm in rooms if near_side(rm, a, b)]
        glass = any(min(a[0], b[0]) - 200 <= (g[0] + h[0]) / 2 <= max(a[0], b[0]) + 200 and min(a[1], b[1]) - 200 <= (g[1] + h[1]) / 2 <= max(a[1], b[1]) + 200
                    for g, h in P['barriers'])
        print(f'開口 中心 ({m[0]:.0f}, {m[1]:.0f}) 寬 {o["width"]:.0f} {"橫牆(鉸鏈 W/E)" if abs(a[1] - b[1]) < 1 else "直牆(鉸鏈 N/S)"} 挨著 {"/".join(hit) or "—"}{"  [有玻璃：窗]" if glass else ""}')
    for pr in P['problems']: print('  注意', pr[:150])


# ---------------------------------------------------------------- spec -> geometry
class Item:
    pass


def resolve_item(raw, rooms, probs):
    """spec item -> Item with .rect (4 corners), .bbox, .placed (library pieces), .box (box kinds), .typ, .room"""
    it = Item()
    it.raw = raw
    it.typ = raw['type']
    it.name = None
    it.placed = []
    typ = it.typ; box = raw.get('box') or typ in BOX_TYPES
    w, d = raw.get('w'), raw.get('d'); piece = None; sx = sy = 1.0
    if not box:
        piece = furnlib.find(raw['piece']) if raw.get('piece') else furnlib.pick(typ, w, d)
        if piece is None:
            probs.append(f'沒有素材件：{typ} {w}×{d}，畫成框（可改 box 或指定 piece）'); box = True
        else:
            pw, pd = piece['w'], piece['d']
            if w and d and abs(pw - w) / w <= SIZE_TOL and abs(pd - d) / d <= SIZE_TOL: sx, sy = w / pw, d / pd; w, d = w, d
            else:
                if w and d and (abs(pw - w) / w > SIZE_TOL or abs(pd - d) / d > SIZE_TOL):
                    probs.append(f'{typ}：素材件 {piece.get("name", piece["id"])} {pw:.0f}×{pd:.0f}，和規格 {w}×{d} 差超過 10 %，用件的原尺寸')
                w, d = pw, pd
            it.name = piece.get('name', piece['id'])
    if not w or not d: raise ValueError(f'{typ}: 要寫 w 和 d')
    if 'back' in raw: back = raw['back']; rot = ROT[back]
    elif 'rot' in raw:
        rot = raw['rot']; n = (rot + 180) % 360 - 180; n = 180 if n == -180 else n
        back = {v: k for k, v in ROT.items()}.get(n)      # None for a free angle (not on a wall)
    else: raise ValueError(f'{typ}: 方向要寫 back 或 rot')
    it.rot, it.back = rot, back
    r = math.radians(rot); v = (math.sin(r), -math.cos(r)); u = (math.cos(r), math.sin(r))       # v: back -> front, u: along the back
    rm = next((x for x in rooms if x.name == raw.get('room')), None)
    if 'along' in raw:
        if rm is None or back is None: raise ValueError(f'{typ}: along 要配 room 和 back')
        c, lo, hi, n = rm.side(back); g = raw.get('gap', 0)
        B = (raw['along'], c + n[1] * g) if back in 'NS' else (c + n[0] * g, raw['along'])
    elif 'at' in raw: B = (raw['at'][0] - v[0] * d / 2, raw['at'][1] - v[1] * d / 2)
    else: raise ValueError(f'{typ}: 位置要寫 at 或 along')
    pts = [(B[0] - u[0] * w / 2, B[1] - u[1] * w / 2), (B[0] + u[0] * w / 2, B[1] + u[1] * w / 2)]
    it.rect = [pts[0], pts[1], (pts[1][0] + v[0] * d, pts[1][1] + v[1] * d), (pts[0][0] + v[0] * d, pts[0][1] + v[1] * d)]
    xs = [p[0] for p in it.rect]; ys = [p[1] for p in it.rect]; it.bbox = (min(xs), min(ys), max(xs), max(ys))
    cx, cy = (it.bbox[0] + it.bbox[2]) / 2, (it.bbox[1] + it.bbox[3]) / 2
    it.room = rm or next((x for x in rooms if plan._inside((cx, cy), x.poly)), None)
    lab, tall = BOX_TYPES.get(typ, ('', False)); it.tall = raw.get('tall', tall); it.label = raw.get('label', lab)
    if piece is not None and not box:
        it.placed = furnlib.place(piece, B[0], B[1], rot, False, sx, sy)
    else:
        it.kind = 'X' if it.tall else 'D' if typ in ('wardrobe', 'tv cabinet', 'cabinet', 'shoe cabinet', 'counter', 'bookcase') else None
        inner = []
        if typ == 'desk': inner = [('r', _inset(it.rect, 30))]
        if typ == 'nightstand': inner = [('c', ((it.bbox[0] + it.bbox[2]) / 2, (it.bbox[1] + it.bbox[3]) / 2), 120)]
        it.inner = inner
    it.box = box
    return it


def _inset(rect, k):
    xs = [p[0] for p in rect]; ys = [p[1] for p in rect]
    return [(min(xs) + k, min(ys) + k), (max(xs) - k, min(ys) + k), (max(xs) - k, max(ys) - k), (min(xs) + k, max(ys) - k)]


def resolve_doors(spec, P, rooms, out, probs):
    """doors: nearest opening to `at`; swing -> (hinge, leaf end, a0, a1, label); slide -> two leaves + text"""
    res = []                                            # (opening index, type, room hits, swing rect)
    for dr in spec.get('doors', []):
        at = dr['at']
        o = min(P['openings'], key=lambda o: math.dist(at, ((o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2)), default=None)
        m = ((o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2) if o else None
        if o is None or math.dist(at, m) > 700:
            probs.append(f'門 at {at}: 附近沒有門洞（最近 {None if o is None else [round(v) for v in m]}），沒畫'); continue
        a, b = o['a'], o['b']; typ = dr.get('type', 'swing'); hz = abs(a[1] - b[1]) < 1
        sides = {room: side for room in rooms if (side := near_side(room, a, b))}
        hits = list(sides)
        rect = None
        if typ == 'slide':
            out['slide'].append((dr.get('label', '推拉门'), m)); out['leaves'].extend(sliding_leaves(a, b))
        elif typ == 'swing':
            h, op_dir = dr.get('hinge'), dr.get('open')
            ends = {'W': min((a, b), key=lambda p: p[0]), 'E': max((a, b), key=lambda p: p[0])} if hz else {'N': max((a, b), key=lambda p: p[1]), 'S': min((a, b), key=lambda p: p[1])}
            if h not in ends: probs.append(f'門 at {at}: 這個洞在{"橫" if hz else "直"}牆上，hinge 要寫 {"W/E" if hz else "N/S"}，沒畫'); continue
            if op_dir not in VEC or (VEC[op_dir][1] != 0 if hz else VEC[op_dir][0] != 0) is False:
                probs.append(f'門 at {at}: open 要垂直於牆（{"N/S" if hz else "E/W"}），沒畫'); continue
            hp = ends[h]; op = b if hp == a else a
            inward_side = {'N': 'S', 'S': 'N', 'E': 'W', 'W': 'E'}[op_dir]
            rin = next((room for room, side in sides.items() if side[0] == inward_side), None)
            if rin is not None:
                c = rin.side(inward_side)[0]
                hp, op = ((hp[0], c), (op[0], c)) if hz else ((c, hp[1]), (c, op[1]))
            w = dr.get('width') or o['width']; n = VEC[op_dir]
            ux, uy = (op[0] - hp[0]) / (math.dist(a, b) or 1), (op[1] - hp[1]) / (math.dist(a, b) or 1)
            op = (hp[0] + ux * w, hp[1] + uy * w); lp = (hp[0] + n[0] * w, hp[1] + n[1] * w)
            ac = math.degrees(math.atan2(op[1] - hp[1], op[0] - hp[0])) % 360; ao = math.degrees(math.atan2(n[1], n[0])) % 360
            cr = (op[0] - hp[0]) * n[1] - (op[1] - hp[1]) * n[0]
            a0, a1 = (ac, ao) if cr > 0 else (ao, ac)
            out['doors'].append((hp, lp, a0, a1, dr.get('label')))
            rect = (min(hp[0], op[0], lp[0]), min(hp[1], op[1], lp[1]), max(hp[0], op[0], lp[0]), max(hp[1], op[1], lp[1]))
        res.append((o, typ, hits, rect, m))
    return res


def apply_spec(spec, dxf, win, problems):
    """Resolve the specified furniture and doors against a single survey read."""
    survey_plan, rooms = survey(dxf, win)
    items = []
    for raw in spec.get('items', []):
        try:
            items.append(resolve_item(raw, rooms, problems))
        except (KeyError, TypeError, ValueError) as exc:
            problems.append(f'件 {raw.get("type")}: {exc}，沒畫')
    layout = dict(names={}, furn=[], placed=[], leaves=[], doors=[], slide=[], ceil=[], grid={}, levels=[],
                  problems=list(survey_plan['problems']), items=[], fixtures=[])
    occupied = {room: [] for room in rooms}
    for index, item in enumerate(items, 1):
        room = item.room
        if room is None:
            problems.append(f'{item.typ} {[round(v) for v in item.bbox]}: 不在任何房間裡')
            continue
        occupied[room].append(item.bbox)
        if item.placed:
            layout['placed'].extend(item.placed)
        else:
            layout['furn'].append((list(item.rect), item.inner, item.kind, item.label or None))
        footprint = [list(point) for point in item.rect]
        layout['items'].append({
            'id': item.raw.get('id', f'F{index:03}'), 'type': item.typ, 'room': room.name,
            'box': footprint, 'back': item.back, 'tall': bool(item.tall),
        })
        if item.typ in layout_data.TYPES:
            x0, y0, x1, y1 = item.bbox
            layout['fixtures'].append({
                'type': item.typ, 'room': room.name, 'box': footprint,
                'centre': [(x0 + x1) / 2, (y0 + y1) / 2],
            })
    if 'hvac' in spec:
        layout['hvac'] = spec['hvac']
    doors = resolve_doors(spec, survey_plan, rooms, layout, problems)
    for _, _, hits, swing, _ in doors:
        if swing is not None:
            for room in hits:
                occupied[room].append(swing)
    layout['names'].update((room.name, room_label(room, occupied[room])) for room in rooms)
    ceiling_annotations(rooms, layout, spec.get('ceilings'))
    for room in spec.get('rooms', []):
        name = room['name']
        if name not in layout['names']:
            problems.append(f'規格裡的房間 {name} 量房圖上沒有（有：{", ".join(layout["names"])}）')
        elif room.get('label'):
            layout['names'][name] = tuple(room['label'])
    return layout, survey_plan, rooms, items, doors


MUST_DRY = ('bed', 'wardrobe', 'sofa')                 # never in a wet room or a corridor


def _open_floor(room, rooms, doors):
    """The room together with those it is one floor with (borders.opens_to)."""
    own = Polygon(room.poly)
    ways = [o for r in rooms if r is not room and borders.opens_to(own, o := Polygon(r.poly), doors)]
    return unary_union([p.buffer(borders.SEAM / 2 + 1) for p in (own, *ways)])


def hard_fails(P, rooms, items):
    """FAIL rules (使用者 2026-10-20): every piece wholly inside its own room (inner wall faces, window / glass lines, not in another room;
    2026-12-25: a line that only divides an open floor is no wall, a table may stand across it, a bed or sofa may not),
    no overlap with fixtures / stove / sink / other furniture, no bed / wardrobe / sofa in a bathroom, kitchen, balcony or corridor.
    -> [(item or None, reason)]"""
    F = []
    doors = [((o['a'][0] + o['b'][0]) / 2, (o['a'][1] + o['b'][1]) / 2) for o in P.get('openings', ()) if o.get('kind') == 'door']
    nm = lambda it: it.label or it.name or it.typ
    footprints = {it: Polygon(it.rect) for it in items}
    shapes = {id(r): Polygon(r.poly).buffer(8) for r in rooms}
    glass = [LineString((a, b)) for a, b in P['barriers'] if a != b]
    for it, shape in footprints.items():
        rm = it.room
        if rm is None:
            F.append((it, f'{nm(it)} 不在任何房間裡'))
            continue
        if not shapes[id(rm)].covers(shape) and (it.typ in MUST_DRY or not _open_floor(rm, rooms, doors).covers(shape)):
            F.append((it, f'{nm(it)} 沒有完整落在 {rm.name} 室內（壓牆或進了別間）外框 {[round(v) for v in it.bbox]}'))
        if any(shape.buffer(-10).intersects(line) for line in glass):
            F.append((it, f'{nm(it)} 壓到窗/玻璃線'))
        if it.typ in MUST_DRY and named(rm.name, 'wet', 'hallway'):
            F.append((it, f'{nm(it)} 放在 {rm.name}：床、衣柜、沙發不能在衛生間/廚房/陽台/過道'))
    for i, a in enumerate(items):
        for b in items[i + 1:]:
            sa, sb = footprints[a], footprints[b]
            if not sa.buffer(-10).intersects(sb.buffer(-10)): continue
            # Worktop and its built-in equipment can share their footprint.
            if any(x.typ in ('counter', 'cabinet') and y.typ in ('sink', 'stove')
                   and footprints[x].buffer(15).covers(footprints[y]) for x, y in ((a,b),(b,a))):
                continue
            F.append((a, f'{nm(a)} 與 {nm(b)} 重疊'))
            F.append((b, f'{nm(b)} 與 {nm(a)} 重疊'))
    return F


def checks(spec, P, rooms, items, doors):
    out = []; rep = out.append
    ov = lambda a, b, m=20: a[0] < b[2] - m and b[0] < a[2] - m and a[1] < b[3] - m and b[1] < a[3] - m
    nm = lambda it: f'{it.label or it.name or it.typ}'
    for o, typ, hits, rect, m in doors:                  # door leaves
        for it in items:
            if typ == 'swing' and rect and ov(it.bbox, rect, 30): rep(f'擋門扇：{nm(it)} 在 {"/".join(r.name for r in hits)} 的門扇範圍裡（門 {[round(v) for v in m]}）')
            if typ == 'slide':
                a, b = o['a'], o['b']
                band = (min(a[0], b[0]) - 300, min(a[1], b[1]) - 300,
                        max(a[0], b[0]) + 300, max(a[1], b[1]) + 300)
                if ov(it.bbox, band, 30): rep(f'擋推拉門：{nm(it)}（門 {[round(v) for v in m]}）')
    for it in items:                                     # windows
        rm = it.room
        if rm is None: continue
        for s in SIDES:
            c, lo, hi, n = rm.side(s); x0, y0, x1, y1 = it.bbox
            gap = abs((y1 if s == 'N' else y0 if s == 'S' else x1 if s == 'E' else x0) - c)
            a0, a1 = (x0, x1) if s in 'NS' else (y0, y1)
            hit = [(l, h) for l, h in rm.win[s] if a0 < h - 50 and l + 50 < a1]
            if gap > 150 or not hit: continue
            if it.typ == 'bed' and it.back == s: rep(f'床頭靠窗：{nm(it)}（{rm.name} {s} 牆有窗）')
            elif it.tall and it.back != {'N': 'S', 'S': 'N', 'E': 'W', 'W': 'E'}[s]: rep(f'高柜擋窗：{nm(it)}（{rm.name} {s} 牆有窗 {hit[0][0]:.0f}–{hit[0][1]:.0f}）')
    maj = [it for it in items if it.typ in MAJOR]        # walkways between two big pieces facing each other
    for i, a in enumerate(maj):
        for b in maj[i + 1:]:
            if a.room is not b.room: continue
            gx = max(b.bbox[0] - a.bbox[2], a.bbox[0] - b.bbox[2]); gy = max(b.bbox[1] - a.bbox[3], a.bbox[1] - b.bbox[3])
            px = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0]); py = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
            for g, p in ((gx, py), (gy, px)):
                if 20 < g < 900 and p >= 300 and (gx <= 0 or gy <= 0):
                    rep(f'通道 < 900：{nm(a)} 與 {nm(b)} 之間 {g:.0f}（{a.room.name if a.room else ""}）')
    for rm in rooms:                                     # private rooms need a way in
        if not named(rm.name, 'private'): continue
        if not any(t in ('swing', 'slide') and rm in hits for o, t, hits, rect, m in doors):
            rep(f'私密房沒有門：{rm.name}（規格裡沒有 swing/slide 的門落在它的牆上）')
    for it in items:
        if it.box and it.typ not in BOX_TYPES: rep(f'沒有素材件：{nm(it)} 畫成框')
    out += [f'備註：{n}' for n in spec.get('notes', [])]
    return out


def write_draft_record(path, final_dxf, win, layout):
    """Bind the explicit furniture and fixtures to the exported DXF."""
    def shift(points):
        return [[x + D, y] for x, y in points]

    record = layout_data.draft(
        path, (win[0] + D, win[1], win[2] + D, win[3]),
        [(name, (x + D, y)) for name, (x, y) in layout['names'].items()],
        [dict(item, box=shift(item['box']), centre=shift([item['centre']])[0])
         for item in layout['fixtures']],
        guessed=any('GUESSED' in problem for problem in layout['problems']),
        items=[dict(item, box=shift(item['box'])) for item in layout['items']],
        hvac=layout.get('hvac'),
    )
    record['source_file'] = str(final_dxf.resolve())
    path.with_name('layout.data.json').write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding='utf-8'
    )


def mark_failed_preview(stage, fails):
    import ezdxf

    doc = ezdxf.readfile(stage)
    space = doc.modelspace()
    marked = set()
    for index, (item, _) in enumerate((row for row in fails if row[0] is not None), 1):
        left, bottom, right, top = item.bbox
        left += D
        right += D
        if item not in marked:
            marked.add(item)
            attrs = {'color': 1, 'layer': '0', 'lineweight': 50}
            space.add_line((left, bottom), (right, top), dxfattribs=attrs)
            space.add_line((left, top), (right, bottom), dxfattribs=attrs)
        space.add_text(f'FAIL {index}', dxfattribs={
            'color': 1, 'height': 160, 'insert': ((left + right) / 2 - 300, (bottom + top) / 2 + 150 * ((index - 1) % 3))
        })
    preview = stage.with_name('fail.dxf')
    doc.saveas(preview)
    return preview


def run(spec_path, target, allow_fail=False):
    spec = json.loads(Path(spec_path).read_text(encoding='utf-8'))
    target = Path(target)
    is_dxf = target.suffix.lower() == '.dxf'
    out = target.resolve().parent / '整套' if is_dxf else target
    if is_dxf:
        out.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(prefix='.layout-', dir=out) as temp:
        staging = Path(temp)
        inputs = out
        if is_dxf:
            import make_set

            win, note = make_set.find_win(target)
            if win is None:
                raise ValueError(note)
            print(f'量房圖範圍 {win} （{note}）')
            make_set.extract(target, win, staging)
            inputs = staging
        win = json.loads((inputs / 'case.json').read_text(encoding='utf-8'))['win']
        source = inputs / '量房.dxf'
        problems = []
        layout, survey_plan, rooms, items, doors = apply_spec(spec, source, win, problems)
        advisory = checks(spec, survey_plan, rooms, items, doors)
        fails = hard_fails(survey_plan, rooms, items)
        publish = not fails or allow_fail

        stage = staging / 'stage1.dxf'
        StageOne(win, layout).write(source, stage)
        view = mark_failed_preview(stage, fails) if fails else stage
        window = (win[0] + D, win[1], win[2] + D, win[3])
        png = staging / '预览_布置.png'
        cad.render(str(view), window, png, labels=True)          # room names are part of what gets confirmed
        report = [f'布置檢查（{Path(spec_path).name}）：{len(items)} 件，{len(doors)} 個門洞']
        report.extend(f'· {message}' for message in [*problems, *advisory])
        report.extend(f'· FAIL {index}：{why}' for index, (_, why) in
                      enumerate((row for row in fails if row[0] is not None), 1))
        report.extend(f'· FAIL：{why}' for item, why in fails if item is None)
        if len(report) == 1:
            report.append('· 沒有發現問題')
        if fails:
            outcome = '已指定 --allow-fail，輸出未確認草稿' if publish else '請按預覽紅叉修正規格'
            report.append(f'FAIL {len(fails)} 處：{outcome}')
        checklist = staging / '检查清单.txt'
        checklist.write_text('\n'.join(report) + '\n', encoding='utf-8')
        if publish:
            write_draft_record(stage, out / stage.name, win, layout)
            artifacts = ['layout.data.json', stage.name]
            if is_dxf:
                manifest = staging / 'case.json'
                case = json.loads(manifest.read_text(encoding='utf-8'))
                case['name'] = out.parent.name
                manifest.write_text(json.dumps(case, ensure_ascii=False), encoding='utf-8')
                artifacts += ['量房.dxf', manifest.name]
            for name in artifacts:
                (staging / name).replace(out / name)
        for artifact in (png, checklist):
            artifact.replace(out / artifact.name)

    print('\n'.join(report))
    print(f'預覽 {out / png.name}\n檢查清單 {out / checklist.name}')
    if fails and not allow_fail:
        raise SystemExit(1)
    for problem in layout['problems']:
        if not problem.startswith('UNPAIRED'):
            print('  ', problem[:160])
    return str(out)


# ---------------------------------------------------------------- user's CAD edit -> stage1
def from_layout(dxf, out):
    """a stage1 / 整套 style DXF (from make_set) in which the user edited the 平面布置图 sheet (sheet 2 of 9, = 量房 window + 30000):
    furniture (家具外框/家具内线), doors (门), door / furniture labels and room names on that sheet are copied onto the sheets that
    carry them (平面布置图（标注尺寸）, grey copies on 灯具开关/插座/地面, to-ceiling cabinets on the three ceiling sheets, room names
    on the rest) -> out/stage1.dxf. The ceiling lines (吊顶) are NOT redrawn: move them in CAD if a cabinet moved."""
    import ezdxf, make_set
    os.makedirs(out, exist_ok=True)
    doc = ezdxf.readfile(dxf); ms = doc.modelspace()
    fr = sorted((min(p[0] for p in b), min(p[1] for p in b), max(p[0] for p in b), max(p[1] for p in b))
                for b in ([q[:2] for q in e.get_points()] for e in ms if e.dxftype() == 'LWPOLYLINE' and e.dxf.layer == '图框') if len(b) == 4)
    count = len(DRAFT_SHEET_TITLES)
    if len(fr) < count or any(abs(fr[k][0] - fr[0][0] - k * D) > 5 for k in range(count)):
        sys.exit('這不是 make_set 出的整套/stage1（要有 9 個圖框並排，間距 30000）。先 make_set 跑一次，再在 CAD 改「平面布置图」那張')
    win = [float(v) for v in fr[0]]                      # sheet 1 is the survey
    def sheet(k):
        x0, y0, x1, y1 = win[0] + k * D, win[1], win[2] + k * D, win[3]
        r = []
        for e in ms:
            p = make_set.anchor(e)
            if p is not None and x0 <= p[0] <= x1 and y0 <= p[1] <= y1: r.append(e)
        return r
    src = sheet(1); fy = win[1] + 900
    def carries_layout(entity):
        return entity.dxf.layer in (FO, FI, DR) or (
            entity.dxftype() == 'TEXT' and entity.dxf.layer == TX and entity.dxf.insert[1] > fy
        )
    for lay in (FO, FI, DR):
        if lay not in doc.layers: doc.layers.add(lay)
    def corners(e):
        if e.dxftype() != 'LWPOLYLINE' or e.dxf.layer != FO or not e.closed: return None
        P = [(p[0], p[1]) for p in e.get_points('xy')]
        if len(P) != 4: return None
        xs = [p[0] for p in P]; ys = [p[1] for p in P]
        return (min(xs), min(ys), max(xs), max(ys)) if all(abs(p[0] - min(xs)) < 2 or abs(p[0] - max(xs)) < 2 for p in P) and all(abs(p[1] - min(ys)) < 2 or abs(p[1] - max(ys)) < 2 for p in P) else None
    X = []                                               # to-ceiling cabinets: a box with both diagonals
    for e in src:
        b = corners(e)
        if not b: continue
        n = 0; tol = 6
        for l in (e2 for e2 in src if e2.dxftype() == 'LINE' and e2.dxf.layer == FI):
            s, t = l.dxf.start, l.dxf.end
            cs = lambda p, q: (abs(p[0] - q[0]) < tol and abs(p[1] - q[1]) < tol)
            if (cs(s, (b[0], b[1])) and cs(t, (b[2], b[3]))) or (cs(t, (b[0], b[1])) and cs(s, (b[2], b[3]))) or \
               (cs(s, (b[0], b[3])) and cs(t, (b[2], b[1]))) or (cs(t, (b[0], b[3])) and cs(s, (b[2], b[1]))): n += 1
        if n >= 2:
            ins = lambda q: b[0] - 3 <= q[0] <= b[2] + 3 and b[1] - 3 <= q[1] <= b[3] + 3
            X.append((b, [l for l in src if l.dxftype() == 'LINE' and l.dxf.layer == FI and ins(l.dxf.start) and ins(l.dxf.end)
                          and 'DASH' not in (l.dxf.linetype or '').upper()]))
    def put(k, pred, src_es, grey=False):
        for e in sheet(k):
            if pred(e): ms.delete_entity(e)
        for e in src_es:
            c = e.copy(); c.translate((k - 1) * D, 0, 0)
            if grey and c.dxf.layer == FO: c.dxf.layer = FI
            ms.add_entity(c)
    put(2, carries_layout, [e for e in src if carries_layout(e)])
    for k in (6, 7): put(k, lambda e: e.dxf.layer in (FO, FI, DR), [e for e in src if e.dxf.layer in (FO, FI, DR)], grey=True)
    put(5, lambda e: e.dxf.layer in (FO, FI, DR), [e for e in src if e.dxf.layer == DR])
    for k in (3, 4, 5):
        for e in sheet(k):
            if e.dxf.layer in (FO, FI) : ms.delete_entity(e)
        for b, lines in X:                               # the box, its diagonals and door divisions (not the dashed rail), grey
            dx = (k - 1) * D; pts = [(b[0] + dx, b[1]), (b[2] + dx, b[1]), (b[2] + dx, b[3]), (b[0] + dx, b[3])]
            ms.add_lwpolyline(pts, close=True, dxfattribs={'layer': FI})
            for l in lines: ms.add_line((l.dxf.start[0] + dx, l.dxf.start[1]), (l.dxf.end[0] + dx, l.dxf.end[1]), dxfattribs={'layer': FI})
    names = [e for e in src if e.dxftype() == 'TEXT' and e.dxf.layer == TX and 200 <= e.dxf.height <= 300 and e.dxf.insert[1] > fy]
    for k in (3, 4, 5, 6, 7, 8):
        put(k, lambda e: e.dxftype() == 'TEXT' and e.dxf.layer == TX and 200 <= e.dxf.height <= 300 and e.dxf.insert[1] > fy, names)
    import fonts; fonts.style(doc)
    doc.saveas(os.path.join(out, 'stage1.dxf'))
    json.dump({'name': os.path.basename(os.path.dirname(os.path.abspath(out))), 'win': win, 'source': os.path.abspath(dxf), 'from_layout': True},
              open(os.path.join(out, 'case.json'), 'w'), ensure_ascii=False)
    print(f'stage1 <- {dxf}：{len(X)} 個到頂柜；門/家具/名字已同步到各張 -> {os.path.join(out, "stage1.dxf")}')
    return win


def main():
    a = sys.argv[1:]
    if a[:1] == ['--info']:
        import make_set; dxf = a[1]; win, note = make_set.find_win(dxf); info(dxf, win); return
    if a[:1] == ['--from-layout']: from_layout(a[1], a[2]); return
    if len(a) < 2: sys.exit(__doc__)
    af = '--allow-fail' in a; a = [x for x in a if x != '--allow-fail']
    try:
        run(a[0], a[1], allow_fail=af)
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from None


if __name__ == '__main__':
    main()
