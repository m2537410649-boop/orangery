"""What a layer's name says it holds: one place for every layer-name rule (使用者 2026-10-28：圖層不統一要想辦法解決).

    import layers
    layers.WALL.search('0-墙体')        # the name says wall

A layer name is only a hint: many people draw everything on layer 0 (使用者 2026-10-28). Recognition must still work from
the drawing itself (plan._wall_skeleton, window_blocks, door_spans, _furniture_runs, model._shape).
"""
import re

# structure (plan.py)
WALL = re.compile(r'墙|牆|wall', re.I)
REMOVED_WALL = re.compile(r'拆|demo|remove', re.I)
NOT_WALL = re.compile(r'内线|內線|细线|細線|梁|beam|liang|吊顶|吊頂|天花|ceiling|diao ?ding|灯|燈|light|地面|铺|鋪|标注|標注|dim|文字|text|'
                      r'标高|標高|框|窗|玻璃|glass|window|立面|elev', re.I)   # paired lines that are not walls (立面: elevations pasted on a plan sheet, 2026-10-27)
ELEVATION = re.compile(r'立面|elev', re.I)   # not a wall layer, but 精工 drew the dining room's walls on 立面: chains that bridge wall ends count (plan.read)
ZONE = re.compile(r'^(區域|区域|房间区域|房間區域)$')   # the user's room outlines (2026-10-20): every edge splits rooms, like close=
BARRIER = re.compile(r'窗|玻璃|glass|window|烟道|煙道|yan ?dao|管井', re.I)   # closes a room like a wall: glazing, flues, shafts
BEAM = re.compile(r'梁|beam|liang', re.I)
KITCHEN = re.compile(r'燃气|燃氣|煤气|煤氣|天然气|天然氣|烟道|煙道|yan ?dao', re.I)   # gas / flue: the room is a kitchen
CEILING = re.compile(r'吊顶|吊頂|天花|ceiling|diao ?ding|灯|燈|light', re.I)

# furniture: two lists kept as they were (2026-10-28 move); STRUCT_FURN only lowers a layer's wall score
STRUCT_FURN = re.compile(r'家具|家私|家俱|furn|jia ?ju|活动|活動|设备|設備|洁具|潔具|hui ?se|灰', re.I)
FURN = re.compile(r'家具|家私|家俱|furn|jia ?ju|活动|活動|设备|設備|洁具|潔具|hui ?se|deng zi|zhuo zi|chuang(?! ?lian)|gui ?zi|ce ?suo|chu ?fang', re.I)
FURN_ANY = re.compile(FURN.pattern + r'|内线|內線|插座图家具', re.I)

# services and annotation (model.py)
LIGHT = re.compile(r'灯|燈|light|deng|吊顶|吊頂|天花|ceiling|diao ?ding', re.I)
SWITCH = re.compile(r'开关|開關|switch|kai ?guan', re.I)
SOCKET = re.compile(r'插座|socket|cha ?zuo', re.I)
WIRE = re.compile(r'连线|連線|wire|线路|線路', re.I)
DOOR = re.compile(r'(^|[^窗])门|門|door|^men', re.I)
FRAME = re.compile(r'图框|圖框|tukuang|frame|^TK', re.I)
NOT_FURN = re.compile(r'门窗|門窗|门洞|門洞|窗|玻璃|glass|window|dim|标注|標注|文字|text|标高|標高|面积|面積|梁|beam|liang|yan ?dao|烟道', re.I)
