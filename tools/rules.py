"""Thresholds and design numbers in one place -- drawing (tools/) and takeoff (工程量/) both read this file.
(2026-10-19 moved here from the modules; 2026-10-27 merged with 工程量/qto/rules.py and the water numbers scattered in qto.)

Three kinds:
- RECOGNITION: how plan.py / model.py read a drawing. Tuned on the user's real drawings and synthetic ones; no outside source.
- DESIGN: numbers that decide what the generators draw. They come from 知识/经验参数表.md; the source is noted per number.
- WATER (給水，出圖和算量共用): pipes, outlets, ceiling space, fittings, takeoff losses.
出處分量：使用者說 > 規範（寫編號，沒核原文的標「待核」）> 使用者圖 > 我判斷 > 網上。"我判斷的" = my own call, not the user's.
A design number changes only together with its source (and the 經驗參數表 row when it has one).
"""

# ---------------- RECOGNITION (plan.py, model.py, furnlib.py) -- 出處：在真圖紙上調的，沒有外部出處 ----------------
GRID_MM = 20                  # plan: raster cell for flood fill
WALL_T = (50, 400)            # plan: wall thickness range (distance between two parallel faces)
REFERENCE_WALL_MATCH = 0.8  # a titled plan must share most structural walls before filtering ceiling geometry (我判斷的 2026-10-27)
AXIS_TOL = 1.0                # plan: a line is horizontal / vertical within this
PAIR_MIN_RUN = 900            # plan: parallel face pairs shorter than this are furniture, not wall
OPEN_FACING = (300, 6000)     # plan: two wall ends facing each other this far apart are a doorway / passage / window
OPEN_CORNER = (500, 1800)     # plan: a wall end facing a perpendicular wall face this far away is a doorway at a corner
OPEN_CROSSED_MAX = 2400       # plan._openings: two facing wall ends with a wall across between them: each end still opens onto that wall when it is no wider than a balcony door (3 leaves; 我判斷的 2026-11-10, 精工 阳台門 1970). Wider is a room, not an opening
CROSS_END = 30                # plan._crossed: a line this close to an opening's end is its own jamb, not a wall across it
CROSS_PAST = 100              # plan._crossed: ... and a wall across it runs this far past the wall band on both sides (a mullion or threshold stays inside the band; 我判斷的 2026-11-10)
SLIDING_FRAME_GAP_MIN = 20   # distinct frame rails, at least one raster cell apart (我判斷的 2026-10-27)
SLIDING_PANEL_FRAC = (0.2, 0.8)  # stacked panels span a fraction of the full opening; a full swing leaf is not evidence
SLIDING_PANEL_RAILS = 4       # at least two panel outlines, each with two distinct rails (我判斷的)
DOOR_ARC_TOL = 250            # plan: a door arc's radius within this of the opening width, centred within this of an end
FURN_MAX = 6000                # model: a furniture piece longer than this is not one piece (sheet outlines, merged clutter; 我判斷的 2026-10-27)
FIXTURE_CONTEXT_CONF = 0.85    # only independently confirmed squat pans / complete hob rings supply unnamed-region context (2026-10-27，我判斷的)
FIXTURE_CONTEXT_MAX_AREA = 12.0  # a single fixture must not type a large merged/open region; matches the existing residential kitchen-size range (我判斷的)
# Rectangular table and repeated seat footprints; combine only when opposing seats abut the table (我判斷的 2026-10-27).
DINING_TOP_LONG = (900, 2200)  # same footprint range as model.RULES dining table
DINING_TOP_SHORT = (700, 1300)
DINING_SEAT_LONG = (300, 700)
DINING_SEAT_SHORT = (200, 650)  # simplified CAD seat outlines may show only the back / partial depth
CELL_JOIN = 30                # model, furnlib: lines closer than this belong to one furniture piece
ZONE_REGION_M2 = 40.0         # plan.guess_names: an unnamed region this big is an open plan, cut into zones (我判斷的; 25 -> 40 on 2026-10-27: a single room is rarely > 40 m2, the exam +1)
ZONE_MIN = (4.0, 2000)        # plan.zones: every zone keeps at least this many m2 and this width (mm); narrower strips stay with the room
ZONE_CUT_MAX = 4500           # plan.zones: longest cut from an inside corner (same as the named split)
ZONE_RAY_FREE = 3000          # plan.zones: a ray that does not end at another wall end is a cut only up to this long (a narrow passage)
TERRACE_EDGE = 0.6            # plan.guess_names: a region whose outline runs along glass / railing for this share is a balcony / terrace (我判斷的, 2026-10-28: on 3 sets balconies 0.65-0.98, rooms with big windows <= 0.49)
RISER_R = (45, 65)            # plan.guess_names: a circle this radius is a drain stack (Φ90–Φ130) -> its nearest room is wet
RISER_NEAR = 200              # plan.guess_names: a stack belongs to a room only this close (drawn in its corner); 500 caught the room next door (112, 2026-10-20)
FLUE_SIDE = (250, 800)        # plan._flues: 烟道 box side (mm), one diagonal
WET_NEAR = 500                # plan.guess_names: a stack / flue / gas text this close to a room outline belongs to it

# model._shape / model._counter_parts: what a curve cluster inside a furniture piece says it is (mm)
RING_ROUND = 1.2              # model._shape: ... and is round when long side <= this x short side
RING_GAP = 150                # model._shape: two gas rings need centres at least this far apart
TOUCH_TOL = 20                # model._shape, _counter_parts: curves / boxes this close touch (one cluster, or one box inside another)
CURVE_NOISE = 60              # model._shape: clusters smaller than this (taps, knobs, screws) do not outline the bowl
BOWL_MIN = (200, 300)         # model._shape: the curves together outline a bowl / tub when short side >= first, long side >= second
# Squat pans: paired footrest ridges and a small end drain (新块、国瑞府真圖；我判斷的 2026-10-27).
SQUAT_LONG = (450, 800)
SQUAT_SHORT = (300, 600)
SQUAT_RIDGE_FRAC = (0.1, 0.4)  # ridge length / pan width; both sets stay in the outer thirds
SQUAT_PAIRS = 4
SQUAT_DRAIN_D = (20, 100)
BURNER = (90, 320)            # model._shape: complete round rings, including 国瑞府 109 mm rings; curve clusters alone are not burners (2026-10-27)
# Visible cistern plus concentric seat rims; independent of room name (真圖幾何，我判斷的 2026-10-28).
TOILET_LONG = (550, 820)     # existing model WC footprint, shared with independent symbol evidence
TOILET_SHORT = (330, 560)
SYMBOL_CURVE_STEP = 10        # mm: sufficiently dense for 10mm complete-linework comparison (我判斷的 2026-10-28)
SYMBOL_SIZE_TOL = (5, 0.01)   # library integer rounding: max(5mm, 1% of side)
SYMBOL_MATCH_MM = 10          # maximum two-way Hausdorff distance; any category conflict abstains
SEATED_PAN = dict(tank_width=0.65, tank_depth=(0.15, 0.35), tank_fill=0.85, tank_end=0.1,
                  curve_step=10, curve_radius=0.12, tank_join_tol=10, rim_gap=(3, 30),
                  rim_centres=3, rim_span=(0.5, 0.45), rim_reach=0.8, angle_tol=0.01,
                  oval_reach=0.45, oval_long=1.15, oval_fill=(0.6, 0.88), oval_gap=0.2)   # tank_fill 0.94 -> 0.85: a cistern with rounded corners fills ~0.88 (新測試 2026-10-28). bowl outline: starts within oval_gap x length after the cistern (seat hinge between), >= 45% of the length, longer than wide, an oval fills ~pi/4 of its box (我判斷的 2026-10-28)
# Top-view clothes: paired rail crossed by several clipped strips at varied angles (新块真圖；我判斷的 2026-10-28).
HANGING_CLOTHES = dict(rail_span=.7, rail_centre=.1, rail_gap=(8,40), rail_end_tol=10,
                       clothes_span=(.5,.85), clothes_depth=(8,35), clothes_tilt=20, clothes_centre=.05,
                       clothes_gap=40, clothes_count=3, clothes_spread=.4, angle_spread=5,
                       clip_span=(.15,.35), clip_inset=.3, clip_count=2)
DRAIN_D = (70, 150)           # model._shape: a lone circle this wide is a floor drain
DRUM_MIN = 300                # model._shape: a round curve at least this wide is a washing-machine drum
DRUM_ROUND = 1.2              # model._shape: ... round = long side < this x short side
WASHER_SQUARE = 1.15          # model._shape: a top-view washer is nearly square (long < this x short)
WASHER_KNOB = 120             # model._shape: ... with only curves smaller than this (knobs, feet)
# Independent washer symbols: controls outside an inset lid (国瑞府 / 新块 / 精工真圖，2026-10-27；我判斷的).
WASHER_BLOCK_EXTENT = 1200    # includes a rotated 800 mm appliance; excludes whole-room blocks
WASHER_LID_MIN = 300
WASHER_LID_AREA = (0.3, 0.85)
WASHER_BUTTON_MIN = 5
WASHER_KNOB_MIN = 10
WASHER_PANEL_BUTTONS = 2
WASHER_PANEL_SPAN = 1 / 3
SYMBOL_DUP_OVERLAP = 0.9      # identical primitive geometry; designer confirmed duplicate copies in the real drawing
PART_LONG = (350, 1100)       # model._counter_parts: long side of a sink / hob / fridge box on a counter; longer lines are the counter outline
PART_SHORT_MIN = 300          # model._counter_parts: short side of such a box
OUTLINE_FRAC = 0.9            # model._counter_parts: a box this share of the whole piece in both directions is the outline itself
HOB_RING_R = (45, 160)        # model._counter_parts: radius of a hob ring drawn as a circle
FRIDGE_END = (640, 850)       # model._counter_parts: deeper than a 600 counter: a fridge set at its end (a dishwasher stays inside)
WALL_LAYER_FRAC = 0.4         # plan.wall_layers: a layer is a wall layer when its line length is at least this share of the best layer's ...
WALL_LAYER_MIN = 5000         # plan.wall_layers: ... and at least this long (mm)
DIAG_MIN = 800                # plan evidence: a slanted line longer than this inside a room outline counts (flue / bay diagonal)
AXIS_RUN_MIN = 800            # plan._axes: shortest line that counts when reading the grid axes
AXIS_GAP_MIN = 1000           # plan._axes: two parallel lines closer than this are not a pair of axes
ENTRY_DOOR_W = (800, 1300)    # plan.guess_names: an opening this wide through the outside wall is the entrance door

# ---------------- DESIGN ----------------
FLOOR_DROP = 20               # gen_floor: wet rooms lower than the public area. 經驗參數表 / 我判斷的
# gen_socket heights above floor (mm). 350 / 600 / 500 / 1300 / 2200: 經驗參數表 (使用者圖);
# hood 2200 (was 2500 from 新块): the kitchen ceiling is 2.40, a 2500 socket sits above it (我判斷的, 2026-10-20);
# bedside 750, desk 1050: from the table's "其他見過的高度" list, where each goes is 我判斷的; under-sink 500: 我判斷的.
SOCKET_H = dict(base=350, fridge=600, toilet=500, splash=1300, ac=2200, hood=2200, bedside=750, desk=1050, sink=500)

# ---------------- WATER（給水：出圖 gen_water 和算量 算水管 共用）----------------
# 管材（PPR，4 分 = dn20）
PIPE = 'PPR 热水管 dn20（4分）'                      # 使用者圖（公司施工說明：冷熱水都用 4 分熱水管）
PIPE_STICK = 4000                                   # 每根 4 m（市售常見規格，我判斷）
LOSS_PIPE = 0.05                                    # 管材損耗 5%（切口、熱熔插入深度、試裝，我判斷；家裝常見 3–5%）
LOSS_FIT = 0.10                                     # 管件備用 10%（我判斷）

# 管卡間距（mm）：使用者2026-10-28確認公司冷熱管卡均600，水平及立管統一；舊熱管300、立管900記憶不採用
CLAMP_COLD, CLAMP_HOT, CLAMP_RISER = 600, 600, 600  # 使用者2026-10-28確認公司冷熱管卡均600；水平及立管統一
CLAMP_END = 150                                     # 管卡離彎頭、三通等管件 150（家裝常見做法 150–300，我判斷取小值）

# 出水口距地（mm）：知识/经验参数表（我判斷，待使用者確認）
OUTLET_H = {'台盆': 550, '马桶': 250, '蹲便器': 250, '淋浴': 1100, '浴缸': 750, '厨房水槽': 500, '洗衣机': 1100,
            '台盆或淋浴': 1100,                     # 分不出是台盆還是淋浴：按高的算（採購寧多不少，我判斷）
            '阳台水龙头': 800, '其他用水点': 800, '进水/热水器': 1400}
# 起點的接口高度（我判斷）：進戶閥 / 水錶常在 300–600，取 500；壁掛熱水器出水口約 1400
SOURCE_H = {'cold': 500, 'hot': 1400}
CEILING_RUN_H = 2600                                # 走頂時冷水管的高度（吊頂內，我判斷）；qto/route.best 按吊頂算出來後改寫它
# 走法（使用者 2026-10-21 問了領導）：水管一般走吊頂，陽台走地下（陽台沒吊頂、管子不能曬太陽受凍）
RUN = 'ceiling'
CEILING_EDGE = 600                                  # 其他房間：管子走在離牆 600 以內（四周邊吊的寬度，常見 300–600，我判斷取寬的）

# 當量長度（mm）：局部阻力折成直管長，用來比較「多一個彎頭」和「多一段管」哪個划算。
# dn20 彎頭約 30d ≈ 600、三通（分支）約 60d ≈ 1200（水力計算手冊的常用值，記憶，待核）；交叉一次要一個過橋彎 ≈ 2 個彎頭
EQ_ELBOW, EQ_TEE, EQ_CROSS = 600, 1200, 1200

# 每個出水口的管件（我判斷，家裝常見做法）：
# 走地：地面轉上牆 1 個 90° 彎頭 + 出水口 1 個內絲彎頭；走頂：頂上轉下牆 1 個 90° 彎頭 + 內絲彎頭
FIT_PER_OUTLET = {'彎頭': 1, '內絲彎頭': 1}
PLUGS_PER_OUTLET = 1                                # 打壓用堵頭，每個出水口 1 個（我判斷）

# 出水口、管位（mm）
OUT_LEN = 140                                       # 出水口從管端畫到牆 140（使用者圖：公司範本；經驗參數表）
PAIR = 150                                          # 出水口左熱右冷間距 150（使用者圖：公司範本；經驗參數表）
HOT_UP = 80                                         # 吊頂內熱管在冷管上方 80，交叉不用過橋彎（使用者 2026-10-21；間距我判斷）
# 吊頂裡放不放得下（mm）
KEEL = 70                                           # 吊頂龍骨 + 石膏板厚：主龍骨 UC38 + 副龍骨 C50×19 + 9.5 板 ≈ 70（常見做法，我判斷）
HANGER = 30                                         # 管頂到樓板至少留給吊卡、膨脹螺栓（我判斷）
PIPE_R = 13                                         # dn20 PPR 外徑 20–25，取 13 半徑（含保溫可再加，我判斷）
FULL_DEFAULT = 2500                                 # 集成吊頂沒寫高度時（使用者圖：精工 廚衛集成吊頂 +2500，参考图纸/README）
