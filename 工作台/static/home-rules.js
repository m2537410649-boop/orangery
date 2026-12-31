'use strict';

// What a room is, decided in one place. The front end uses HomeRules; the workbench, Chinotto, Citron and the drawing
// tools read the same table through tools/home_rules.py. The part between the two marks is plain JSON.
const HomeRules = (() => {
  const RULES = /*RULES*/{
    "simplified": {"廳": "厅", "臥": "卧", "廚": "厨", "衛": "卫", "廁": "厕", "陽": "阳", "書": "书", "兒": "儿", "儲": "储", "間": "间",
                   "過": "过", "關": "关", "門": "门", "戶": "户", "電": "电", "樓": "楼", "設": "设", "備": "备", "調": "调", "機": "机",
                   "煙": "烟", "飄": "飘", "雜": "杂", "園": "园", "長": "长", "輩": "辈"},
    "rooms": [
      ["master-bed", "主卧|主人房"],
      ["bedroom", "卧|儿童|孩|老人|长辈|父母|榻榻米|套房|客房|保姆|佣人"],
      ["living-dining", "客餐厨|客餐厅|客餐|餐客厅"],
      ["entry", "入户花园|玄关|入户|门厅"],
      ["living", "客厅|起居|厅"],
      ["dining", "餐厅|饭厅|餐"],
      ["kitchen", "厨|kitchen"],
      ["bathroom", "卫|浴|厕|洗手|盥洗"],
      ["laundry", "洗衣|家政"],
      ["study", "书房|办公|多功能|工作|电竞"],
      ["hallway", "过道|走廊|走道|通道"],
      ["storage", "储藏|储物|衣帽|更衣|杂物"],
      ["balcony", "阳台|露台|飘窗|花园|庭院|花池|balcony|terrace"]
    ],
    "separators": "[／/、,，+&]",
    "public": "电梯|消防|楼梯|步梯|公共|管井",
    "service": "设备(?!阳台)|空调|外机|烟道|柱|管井|飘窗",
    "groups": {
      "sleeping": ["master-bed", "bedroom"],
      "living": ["living-dining", "living", "dining"],
      "public": ["living-dining", "living", "dining", "entry", "hallway"],
      "gusset": ["bathroom", "kitchen"],
      "wet": ["bathroom", "kitchen", "balcony", "laundry"],
      "private": ["master-bed", "bedroom", "bathroom"]
    },
    "borders": {"seam": 45, "way": 500},
    "slab": 2.95,
    "ceilings": {
      "bathroom": ["full", 2.35], "kitchen": ["full", 2.40], "balcony": ["open", null],
      "public": ["full", 2.46], "public-central": ["full", 2.42], "other": ["full", 2.50]
    },
    "clearances": {
      "toilet": [
        {"side": "front", "depth": 600, "label": "前方腿部通行", "kind": "primary"},
        {"side": "left", "depth": 180, "label": "左侧肘部", "kind": "side"},
        {"side": "right", "depth": 180, "label": "右侧肘部/纸巾", "kind": "side"}
      ],
      "bed": [
        {"side": "front", "depth": 600, "label": "床尾通道", "kind": "primary"},
        {"side": "left", "depth": 480, "label": "左侧下床", "kind": "side", "either": true, "allowTypes": ["nightstand"]},
        {"side": "right", "depth": 480, "label": "右侧下床", "kind": "side", "either": true, "allowTypes": ["nightstand"]}
      ],
      "bed set": [
        {"side": "front", "depth": 600, "label": "床尾通道", "kind": "primary"},
        {"side": "left", "depth": 450, "label": "左侧通行", "kind": "side", "either": true},
        {"side": "right", "depth": 450, "label": "右侧通行", "kind": "side", "either": true}
      ],
      "wardrobe": [
        {"side": "front", "depth": 600, "label": "开门换衣", "kind": "primary", "allowTypes": ["nightstand"]}
      ],
      "basin": [
        {"side": "front", "depth": 600, "label": "洗漱操作", "kind": "primary"},
        {"side": "left", "depth": 80, "label": "左肘防撞", "kind": "side", "soft": true},
        {"side": "right", "depth": 80, "label": "右肘防撞", "kind": "side", "soft": true}
      ],
      "shower": [
        {"side": "front", "depth": 600, "label": "开关淋浴门", "kind": "primary"}
      ],
      "bathtub": [
        {"side": "front", "depth": 600, "label": "进出浴缸", "kind": "primary"}
      ],
      "washing machine": [
        {"side": "front", "depth": 650, "label": "开门取衣", "kind": "primary"},
        {"side": "left", "depth": 35, "label": "左减震隙", "kind": "side", "soft": true},
        {"side": "right", "depth": 35, "label": "右减震隙", "kind": "side", "soft": true}
      ],
      "fridge": [
        {"side": "front", "depth": 700, "label": "开门取物", "kind": "primary"},
        {"side": "left", "depth": 60, "label": "左散热/门轴", "kind": "side", "soft": true},
        {"side": "right", "depth": 60, "label": "右散热/门轴", "kind": "side", "soft": true}
      ],
      "counter": [
        {"side": "front", "depth": 800, "label": "备餐操作", "kind": "primary"}
      ],
      "stove": [
        {"side": "front", "depth": 800, "label": "烹饪站立", "kind": "primary", "allowTypes": ["counter", "cabinet"]},
        {"side": "left", "depth": 220, "label": "左锅柄安全距", "kind": "side", "allowTypes": ["counter", "cabinet"]},
        {"side": "right", "depth": 220, "label": "右锅柄安全距", "kind": "side", "allowTypes": ["counter", "cabinet"]}
      ],
      "sink": [
        {"side": "front", "depth": 800, "label": "洗菜操作", "kind": "primary", "allowTypes": ["counter", "cabinet"]}
      ],
      "sofa": [
        {"side": "front", "depth": 380, "label": "伸腿通行", "kind": "primary", "coffeeMinGap": 300}
      ],
      "sofa (L / with table)": [
        {"side": "front", "depth": 400, "label": "伸腿通行", "kind": "primary", "coffeeMinGap": 300}
      ],
      "tv cabinet": [
        {"side": "front", "depth": 500, "label": "抽屉/通道", "kind": "primary"}
      ],
      "dining set": [
        {"side": "front", "depth": 500, "label": "前侧拉椅", "kind": "side"},
        {"side": "back", "depth": 500, "label": "后侧拉椅", "kind": "side"},
        {"side": "left", "depth": 450, "label": "左侧拉椅", "kind": "side", "either": true},
        {"side": "right", "depth": 450, "label": "右侧拉椅", "kind": "side", "either": true}
      ],
      "desk": [
        {"side": "front", "depth": 700, "label": "拉椅入座", "kind": "primary"}
      ],
      "desk set": [
        {"side": "front", "depth": 600, "label": "拉椅通行", "kind": "primary"}
      ],
      "cabinet": [
        {"side": "front", "depth": 550, "label": "开门取物", "kind": "primary"}
      ],
      "shoe cabinet": [
        {"side": "front", "depth": 550, "label": "换鞋/开门", "kind": "primary"}
      ],
      "bookcase": [
        {"side": "front", "depth": 550, "label": "取书/开门", "kind": "primary"}
      ],
      "armchair": [
        {"side": "front", "depth": 480, "label": "落座通道", "kind": "primary"}
      ],
      "lounge set": [
        {"side": "front", "depth": 480, "label": "通行区", "kind": "primary"}
      ]
    }
  }/*END*/;

  const patterns = RULES.rooms.map(([kind, words]) => [kind, new RegExp(words, 'gi')]);
  const separators = new RegExp(RULES.separators), publicWords = new RegExp(RULES.public), serviceWords = new RegExp(RULES.service);
  const plain = name => [...String(name || '')].map(c => RULES.simplified[c] || c).join('').trim();

  /** The word that ends last says what a room is: 主卧卫生间 is a bathroom, 客厅阳台 a balcony. */
  function lastWord(text) {
    let best = null;
    for (const [kind, words] of patterns) {
      for (const m of text.matchAll(words)) {
        const end = m.index + m[0].length;
        if (!best || end > best.end || end === best.end && m[0].length > best.length) best = { kind, end, length: m[0].length };
      }
    }
    return best?.kind;
  }

  /** The kind of a room from its name; `shape` ('balcony') only counts when the name says nothing. Of several uses in
   *  one name (客餐厅／厨房) the first in the table is the main one. */
  function roomKind(name, shape) {
    const text = plain(name);
    if (publicWords.test(text)) return 'other';
    const kinds = new Set(text.split(separators).map(lastWord).filter(Boolean));
    if (kinds.has('living') && kinds.has('dining')) kinds.add('living-dining');
    return RULES.rooms.find(([kind]) => kinds.has(kind))?.[0] || (shape === 'balcony' ? 'balcony' : 'other');
  }

  const inGroup = (kind, group) => RULES.groups[group].includes(kind);
  /** Lifts, stairs and shafts belong to the building, not to this home. */
  const isPublicSpace = name => publicWords.test(plain(name));
  /** Ledges, ducts and bay windows: part of the home, but nothing is placed there. */
  const isServiceSpace = name => serviceWords.test(plain(name));

  /** The ceiling a room has until somebody chooses another one: { kind, levelM }. */
  function usualCeiling(kind, hvac) {
    const key = RULES.ceilings[kind] ? kind : inGroup(kind, 'public') ? (hvac === 'central' ? 'public-central' : 'public') : 'other';
    const [shape, levelM] = RULES.ceilings[key];
    return { kind: shape, levelM };
  }

  /** [{ name, shape }] -> the name shown everywhere: rooms without a name are numbered, the first of several equal names
   *  keeps it, a number never lands on a name another room really has (次卧 / 次卧 / 次卧2 -> 次卧 / 次卧3 / 次卧2) and never
   *  sticks to a trailing digit (新空间 1 -> 新空间 1-2). Names that are unique already pass unchanged. */
  function displayNames(rooms) {
    let unnamed = 1;
    const bases = rooms.map(r => (r.name || '').trim() || (r.shape === 'balcony' ? '阳台' : `房间${unnamed++}`));
    const reserved = new Set(bases), used = new Set();
    return bases.map(base => {
      let name = base;
      for (let n = 2; used.has(name) || (name !== base && reserved.has(name)); n++) {
        name = /\d$/.test(base) ? `${base}-${n}` : `${base}${n}`;
      }
      used.add(name);
      return name;
    });
  }

  return { BORDERS: RULES.borders, CLEARANCES: RULES.clearances, SLAB_M: RULES.slab, roomKind, displayNames, inGroup, isPublicSpace, isServiceSpace, usualCeiling, plain };
})();
