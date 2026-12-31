'use strict';

// Pure frontend real-time layout engine:
// room analysis, doorway inference, wall snapping, per-room smart arrangement (with variants),
// and zero-latency geometric collision / clearance validation.
const LayoutEngine = (() => {
  const WALL_KINDS = new Set(['wall', 'wall-load', 'wall-partition']);
  const SOLID_KINDS = new Set(['wall', 'wall-load', 'wall-partition', 'column', 'flue', 'pipe']);
  const ZONE_KINDS = new Set(['room', 'balcony']);
  const BACK_ANGLES_CAD = { N: 0, E: -90, S: 180, W: 90 };
  const BACK_CYCLE = ['N', 'E', 'S', 'W'];

  // The free space every piece needs on its sides (local frame: +Y = back/wall, -Y = front/use side, -X = left, +X = right)
  const CLEARANCE_SPECS = HomeRules.CLEARANCES;

  // Preferred ergonomic side-wall standoff distances when dragging furniture near a perpendicular wall
  const ERGO_SIDE_SNAP_MM = {
    toilet: 200,
    fridge: 60,
    'washing machine': 40,
    stove: 250,
    basin: 100,
  };

  // --- Fixtures drawn to measure (tools/modern_pieces.py): the piece name says what they are ---
  const TAILORED = /^(开放淋浴|一体盆浴室柜|洗衣池柜|大单槽|现代沙发|岩板茶几)_\d+x\d+(?:_([LFR]+))?$/;
  const isSquat = item => item?.type === 'toilet' && /蹲便/.test(item.piece || '');
  /** A shower is an open floor with a water bar; only a block of 素材库 (淋浴_…) picked by name has glass and a door. */
  const isOpenShower = item => item?.type === 'shower' && !/^淋浴_/.test(item.piece || '');
  /** The sides of an open shower without a wall, seen with its back wall up: L, F, R. */
  const openSides = item => TAILORED.exec(item?.piece || '')?.[2] || 'FR';

  /** Where the floor drain of an open shower lies (the same corner as in the drawn piece). */
  function showerDrain(item) {
    const code = openSides(item), w = Number(item.w), d = Number(item.d);
    const x = code.includes('L') && !code.includes('R') ? w / 2 - 160 : -w / 2 + 160;
    const y = code.includes('F') ? d / 2 - 160 : -d / 2 + 160;
    const rad = (itemCadAngleDeg(item) * Math.PI) / 180, cos = Math.cos(rad), sin = Math.sin(rad);
    return [Math.round(item.at[0] + x * cos - y * sin), Math.round(item.at[1] + x * sin + y * cos)];
  }

  /** The piece name an item should have at its size and place: made-to-measure pieces are redrawn after every change. */
  function tailoredPiece(item, plan) {
    const kind = TAILORED.exec(item?.piece || '')?.[1] || (item?.type === 'shower' && !item.piece ? '开放淋浴' : '');
    if (!kind || !pointOK(item.at)) return item?.piece;
    const size = `${kind}_${Math.round(item.w)}x${Math.round(item.d)}`;
    if (kind !== '开放淋浴') return size;
    const zone = findZoneForPoint(plan, item.at);
    if (!zone) return `${size}_${openSides(item)}`;
    const rad = (itemCadAngleDeg(item) * Math.PI) / 180, cos = Math.cos(rad), sin = Math.sin(rad);
    const w = item.w / 2, d = item.d / 2, spots = [-0.8, -0.4, 0, 0.4, 0.8];
    const open = points => points.filter(([x, y]) => pointInZone([item.at[0] + x * cos - y * sin, item.at[1] + x * sin + y * cos], zone)).length >= 2;
    const code = [['L', spots.map(k => [-w - 55, k * d])], ['F', spots.map(k => [k * w, -d - 55])], ['R', spots.map(k => [w + 55, k * d])]]
      .filter(([, points]) => open(points)).map(([side]) => side).join('');
    return `${size}_${code || 'F'}`;
  }

  /** Free space that depends on the piece itself, not only on its type. */
  function clearanceSpecs(item) {
    const specs = CLEARANCE_SPECS[item.type] || [];
    if (isOpenShower(item)) {                                  // one steps in over any side without a wall (see validate)
      return [...openSides(item)].map(k => ({ side: { L: 'left', F: 'front', R: 'right' }[k], depth: 550, label: '进出淋浴区', kind: 'primary' }));
    }
    if (item.type === 'wardrobe' && /移门/.test(item.label || '')) {
      return [{ side: 'front', depth: 600, label: '取衣站立', kind: 'primary' }];
    }
    if (item.type === 'dining set' && /_\d人$/.test(item.piece || '')) {    // chairs on the long sides only; a bench has its back to the wall
      const bench = /^卡座/.test(item.piece);
      return specs.filter(sp => !(bench && sp.side === 'back')).map(sp => (sp.side === 'left' || sp.side === 'right') ? { ...sp, soft: true } : sp);
    }
    return specs;
  }

  const DRY_ONLY_ITEMS = new Set(['bed', 'bed set', 'wardrobe', 'sofa', 'sofa (L / with table)', 'tv cabinet', 'bookcase']);
  const WET_ONLY_ITEMS = new Set(['toilet', 'shower', 'bathtub']);
  const BUILTIN_ITEMS = new Set(['sink', 'stove']);
  const COUNTER_ITEMS = new Set(['counter', 'cabinet']);
  // Kitchen countertops can be notched/cut on-site to wrap cleanly around corner flues & riser pipes
  const NOTCHABLE_ITEMS = new Set(['counter']);
  const NOTCHABLE_SOLIDS = new Set(['flue', 'pipe']);
  // Furniture types that naturally orient their back against nearby walls during placement & drag
  const WALL_ORIENT_TYPES = new Set([
    'bed', 'bed set', 'wardrobe', 'cabinet', 'shoe cabinet', 'bookcase', 'tv cabinet',
    'counter', 'stove', 'sink', 'fridge', 'toilet', 'basin', 'shower', 'bathtub',
    'washing machine', 'desk', 'desk set', 'sofa', 'sofa (L / with table)', 'nightstand', 'armchair',
  ]);

  const TYPE_LABELS = {
    bed: '床',
    'bed set': '床+床头柜',
    sofa: '沙发',
    'sofa (L / with table)': 'L形沙发组',
    'coffee table': '茶几',
    'dining set': '餐桌椅',
    desk: '书桌',
    'desk set': '书桌椅',
    wardrobe: '衣柜',
    cabinet: '定制柜',
    'tv cabinet': '电视柜',
    'shoe cabinet': '鞋柜',
    bookcase: '书柜',
    nightstand: '床头柜',
    counter: '厨房台面',
    stove: '灶具',
    fridge: '冰箱',
    sink: '水槽',
    toilet: '马桶',
    basin: '洗手盆',
    shower: '淋浴区',
    bathtub: '浴缸',
    'washing machine': '洗衣机',
    armchair: '单人沙发',
    'lounge set': '休闲桌椅',
  };

  const RECOMMENDED = {
    'master-bed': [
      { type: 'bed', label: '1.8m 双人床', w: 1800, d: 2000 },
      { type: 'bed set', label: '床+床头柜', w: 2800, d: 2000 },
      { type: 'wardrobe', label: '到顶衣柜', w: 2000, d: 600, tall: true },
      { type: 'nightstand', label: '床头柜', w: 500, d: 450 },
      { type: 'desk', label: '梳妆/书桌', w: 1200, d: 600 },
      { type: 'tv cabinet', label: '卧室电视柜', w: 1800, d: 400 },
    ],
    bedroom: [
      { type: 'bed', label: '1.5m 双人床', w: 1500, d: 2000 },
      { type: 'bed', label: '1.2m 单人床', w: 1200, d: 2000 },
      { type: 'wardrobe', label: '到顶衣柜', w: 1600, d: 600, tall: true },
      { type: 'desk', label: '书桌', w: 1200, d: 600 },
      { type: 'nightstand', label: '床头柜', w: 480, d: 450 },
    ],
    'living-dining': [
      { type: 'sofa', label: '三人沙发', w: 2400, d: 950 },
      { type: 'sofa (L / with table)', label: 'L形沙发组', w: 3200, d: 2100 },
      { type: 'tv cabinet', label: '电视柜', w: 2000, d: 400 },
      { type: 'coffee table', label: '茶几', w: 1200, d: 650 },
      { type: 'dining set', label: '六人餐桌椅', w: 1600, d: 1350 },
      { type: 'dining set', label: '四人餐桌椅', w: 1400, d: 1250 },
      { type: 'cabinet', label: '餐边柜', w: 1400, d: 380, tall: true },
      { type: 'shoe cabinet', label: '玄关鞋柜', w: 1200, d: 380, tall: true },
    ],
    living: [
      { type: 'sofa', label: '三人沙发', w: 2400, d: 950 },
      { type: 'sofa (L / with table)', label: 'L形沙发组', w: 3200, d: 2100 },
      { type: 'tv cabinet', label: '电视柜', w: 2000, d: 400 },
      { type: 'coffee table', label: '茶几', w: 1200, d: 650 },
      { type: 'armchair', label: '单人沙发', w: 850, d: 850 },
      { type: 'shoe cabinet', label: '玄关鞋柜', w: 1200, d: 380, tall: true },
      { type: 'cabinet', label: '收纳柜', w: 1400, d: 400, tall: true },
    ],
    dining: [
      { type: 'dining set', label: '六人餐桌椅', w: 1600, d: 1350 },
      { type: 'dining set', label: '四人餐桌椅', w: 1400, d: 1250 },
      { type: 'cabinet', label: '餐边柜', w: 1400, d: 380, tall: true },
      { type: 'fridge', label: '双开门冰箱', w: 850, d: 680 },
    ],
    kitchen: [
      { type: 'counter', label: '操作台面', w: 2000, d: 600 },
      { type: 'sink', label: '水槽', w: 750, d: 450 },
      { type: 'stove', label: '燃气灶', w: 750, d: 450 },
      { type: 'fridge', label: '冰箱', w: 750, d: 650 },
      { type: 'cabinet', label: '高柜/电器柜', w: 600, d: 600, tall: true },
    ],
    bathroom: [
      { type: 'toilet', label: '坐便器', w: 400, d: 700, piece: '马桶_405x700' },
      { type: 'toilet', label: '蹲便器', w: 500, d: 750, piece: '蹲便器_500x750' },
      { type: 'basin', label: '一体盆浴室柜', w: 1000, d: 500, piece: '一体盆浴室柜_1000x500' },
      { type: 'shower', label: '开放淋浴区', w: 900, d: 1200, piece: '开放淋浴_900x1200_FR' },
      { type: 'bathtub', label: '浴缸', w: 1600, d: 780 },
      { type: 'washing machine', label: '洗衣机', w: 600, d: 600 },
    ],
    study: [
      { type: 'desk', label: '书桌', w: 1400, d: 650 },
      { type: 'bookcase', label: '到顶书柜', w: 1600, d: 350, tall: true },
      { type: 'bed', label: '单人床', w: 1200, d: 2000 },
      { type: 'sofa', label: '双人沙发', w: 1600, d: 880 },
      { type: 'wardrobe', label: '衣柜', w: 1500, d: 600, tall: true },
    ],
    entry: [
      { type: 'shoe cabinet', label: '玄关鞋柜', w: 1200, d: 380, tall: true },
      { type: 'shoe cabinet', label: '超薄鞋柜', w: 1000, d: 320, tall: true },
      { type: 'cabinet', label: '玄关柜', w: 1000, d: 360, tall: true },
      { type: 'armchair', label: '换鞋凳', w: 700, d: 380 },
    ],
    hallway: [
      { type: 'shoe cabinet', label: '玄关鞋柜', w: 1200, d: 380, tall: true },
      { type: 'shoe cabinet', label: '超薄鞋柜', w: 1000, d: 320, tall: true },
      { type: 'cabinet', label: '过道收纳柜', w: 1200, d: 360, tall: true },
      { type: 'armchair', label: '换鞋凳', w: 700, d: 380 },
    ],
    balcony: [
      { type: 'washing machine', label: '洗衣机', w: 600, d: 600 },
      { type: 'cabinet', label: '阳台家政柜', w: 1000, d: 550, tall: true },
      { type: 'basin', label: '阳台洗手池', w: 600, d: 500 },
      { type: 'lounge set', label: '休闲桌椅', w: 1400, d: 800 },
    ],
    laundry: [
      { type: 'washing machine', label: '洗衣机', w: 600, d: 600 },
      { type: 'cabinet', label: '家政高柜', w: 1000, d: 550, tall: true },
      { type: 'basin', label: '洗衣槽', w: 700, d: 500 },
    ],
    storage: [
      { type: 'wardrobe', label: '到顶衣柜', w: 1800, d: 600, tall: true },
      { type: 'cabinet', label: '收纳定制柜', w: 1400, d: 450, tall: true },
      { type: 'bookcase', label: '置物架/书柜', w: 1200, d: 350, tall: true },
      { type: 'desk', label: '梳妆台', w: 1000, d: 500 },
    ],
    other: [
      { type: 'cabinet', label: '到顶定制柜', w: 1400, d: 450, tall: true },
      { type: 'wardrobe', label: '衣柜', w: 1600, d: 600, tall: true },
      { type: 'desk', label: '书桌', w: 1200, d: 600 },
      { type: 'bed', label: '床', w: 1500, d: 2000 },
      { type: 'washing machine', label: '洗衣机', w: 600, d: 600 },
    ],
  };

  // Interactive on-canvas drag-to-resize bounds [minW, maxW, minD, maxD] in mm
  const RESIZE_BOUNDS = {
    shower: [750, 2400, 750, 2200],
    wardrobe: [600, 4800, 450, 750],
    cabinet: [400, 4800, 280, 750],
    'shoe cabinet': [500, 3600, 280, 480],
    bookcase: [500, 4200, 260, 500],
    counter: [600, 5200, 500, 800],
    'tv cabinet': [1000, 4200, 320, 550],
    desk: [800, 2800, 480, 850],
    basin: [500, 2200, 400, 620],
    sofa: [1400, 4200, 780, 1200],
    'coffee table': [600, 2000, 450, 1000],
    'dining set': [1000, 2600, 900, 1800],
    bed: [1000, 2200, 1900, 2200],
  };

  // --- Geometry primitives ---
  const { dist, inRing, netArea } = FeatureGeometry;

  function pointOK(p) {
    return Array.isArray(p) && p.length >= 2 && Number.isFinite(p[0]) && Number.isFinite(p[1]);
  }

  function ringBBox(pts) {
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const p of pts) {
      if (p[0] < minX) minX = p[0];
      if (p[0] > maxX) maxX = p[0];
      if (p[1] < minY) minY = p[1];
      if (p[1] > maxY) maxY = p[1];
    }
    return {
      minX, maxX, minY, maxY,
      w: Math.max(0, maxX - minX),
      h: Math.max(0, maxY - minY),
      cx: (minX + maxX) / 2,
      cy: (minY + maxY) / 2,
    };
  }

  /** Inside or on the outline: a corner 2 mm off the line still belongs to the ring. */
  function pointInRing(pt, ring) {
    if (!ring || ring.length < 3) return false;
    return ring.some((p, i) => segDistSq(pt, p, ring[(i + 1) % ring.length]) <= 4) || inRing(pt, ring);
  }

  function pointInZone(pt, zone) {
    if (!zone || !zone.points || zone.points.length < 3) return false;
    const b = zone.bbox;
    if (b && (pt[0] < b.minX - 2 || pt[0] > b.maxX + 2 || pt[1] < b.minY - 2 || pt[1] > b.maxY + 2)) {
      return false;
    }
    if (!pointInRing(pt, zone.points)) return false;
    if (zone.holes && zone.holes.length) {
      for (const hole of zone.holes) {
        if (pointInRing(pt, hole)) return false;
      }
    }
    return true;
  }

  function segProject(pt, a, b) {
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const lenSq = dx * dx + dy * dy;
    if (lenSq < 1e-6) return { t: 0, x: a[0], y: a[1], d: dist(pt, a) };
    let t = ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / lenSq;
    t = Math.max(0, Math.min(1, t));
    const x = a[0] + t * dx, y = a[1] + t * dy;
    return { t, x, y, d: Math.hypot(pt[0] - x, pt[1] - y) };
  }

  function segDistSq(pt, a, b) {
    const p = segProject(pt, a, b);
    return p.d * p.d;
  }

  function segIntersect(a, b, c, d) {
    const cross = (p, q, r) => (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
    const onSeg = (p, q, r) =>
      Math.min(p[0], q[0]) - 1e-3 <= r[0] && r[0] <= Math.max(p[0], q[0]) + 1e-3 &&
      Math.min(p[1], q[1]) - 1e-3 <= r[1] && r[1] <= Math.max(p[1], q[1]) + 1e-3;
    const d1 = cross(a, b, c), d2 = cross(a, b, d);
    const d3 = cross(c, d, a), d4 = cross(c, d, b);
    if (((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0))) {
      return true;
    }
    if (Math.abs(d1) < 1e-3 && onSeg(a, b, c)) return true;
    if (Math.abs(d2) < 1e-3 && onSeg(a, b, d)) return true;
    if (Math.abs(d3) < 1e-3 && onSeg(c, d, a)) return true;
    if (Math.abs(d4) < 1e-3 && onSeg(c, d, b)) return true;
    return false;
  }

  function segStrictIntersect(a, b, c, d) {
    const cross = (p, q, r) => (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
    const d1 = cross(a, b, c), d2 = cross(a, b, d);
    const d3 = cross(c, d, a), d4 = cross(c, d, b);
    return ((d1 > 1e-2 && d2 < -1e-2) || (d1 < -1e-2 && d2 > 1e-2)) &&
      ((d3 > 1e-2 && d4 < -1e-2) || (d3 < -1e-2 && d4 > 1e-2));
  }

  function bboxesOverlap(a, b, pad = 0) {
    return a.minX < b.maxX + pad && a.maxX > b.minX - pad && a.minY < b.maxY + pad && a.maxY > b.minY - pad;
  }

  // Shrink polygon slightly toward its center so mere edge-touching is not flagged as overlap
  function insetPoly(pts, margin = 12) {
    let cx = 0, cy = 0;
    for (const p of pts) { cx += p[0]; cy += p[1]; }
    cx /= pts.length; cy /= pts.length;
    return pts.map(p => {
      const dx = p[0] - cx, dy = p[1] - cy;
      const len = Math.hypot(dx, dy);
      if (len <= margin) return [cx, cy];
      const k = (len - margin) / len;
      return [cx + dx * k, cy + dy * k];
    });
  }

  function polyIntersectsPoly(polyA, polyB, tolerance = 12) {
    if (!polyA || !polyB || polyA.length < 3 || polyB.length < 3) return false;
    const a = tolerance > 0 ? insetPoly(polyA, tolerance) : polyA;
    const b = tolerance > 0 ? insetPoly(polyB, tolerance) : polyB;
    const ba = ringBBox(a), bb = ringBBox(b);
    if (!bboxesOverlap(ba, bb, 0)) return false;
    for (let i = 0; i < a.length; i++) {
      if (pointInRing(a[i], b)) return true;
    }
    for (let i = 0; i < b.length; i++) {
      if (pointInRing(b[i], a)) return true;
    }
    for (let i = 0; i < a.length; i++) {
      const a1 = a[i], a2 = a[(i + 1) % a.length];
      for (let j = 0; j < b.length; j++) {
        if (segStrictIntersect(a1, a2, b[j], b[(j + 1) % b.length])) return true;
      }
    }
    return false;
  }

  function polyIntersectsSegment(poly, s1, s2, tolerance = 10) {
    if (!poly || poly.length < 3) return false;
    const p = tolerance > 0 ? insetPoly(poly, tolerance) : poly;
    if (pointInRing(s1, p) || pointInRing(s2, p)) return true;
    for (let i = 0; i < p.length; i++) {
      if (segIntersect(p[i], p[(i + 1) % p.length], s1, s2)) return true;
    }
    return false;
  }

  function interiorCenter(pts, holes, bbox) {
    const c = [bbox.cx, bbox.cy];
    const tmp = { points: pts, holes: holes || [], bbox };
    if (pointInZone(c, tmp)) return c.map(Math.round);
    // Sample a 7x7 grid and pick the interior point farthest from any ring edge
    let best = null, bestScore = -1;
    const steps = 7;
    for (let ix = 1; ix < steps; ix++) {
      for (let iy = 1; iy < steps; iy++) {
        const cand = [
          bbox.minX + (bbox.w * ix) / steps,
          bbox.minY + (bbox.h * iy) / steps,
        ];
        if (!pointInZone(cand, tmp)) continue;
        let minD = Infinity;
        for (let k = 0; k < pts.length; k++) {
          const d = segProject(cand, pts[k], pts[(k + 1) % pts.length]).d;
          if (d < minD) minD = d;
        }
        if (minD > bestScore) { bestScore = minD; best = cand; }
      }
    }
    return (best || pts[0] || [0, 0]).map(Math.round);
  }

  // --- Item & Door geometry (CAD coordinate system: +X right, +Y up) ---
  function itemCadAngleDeg(item) {
    if (item.back && item.back in BACK_ANGLES_CAD) return BACK_ANGLES_CAD[item.back];
    return Number(item.rot || 0);
  }

  function itemCorners(item, shrink = 0) {
    if (!item || !pointOK(item.at)) return null;
    const w = Math.max(10, Number(item.w) - shrink * 2);
    const d = Math.max(10, Number(item.d) - shrink * 2);
    const rad = (itemCadAngleDeg(item) * Math.PI) / 180;
    const cos = Math.cos(rad), sin = Math.sin(rad);
    const [cx, cy] = item.at;
    const hw = w / 2, hd = d / 2;
    // Order: back-left, back-right, front-right, front-left (local +Y is back, -Y is front)
    const local = [[-hw, hd], [hw, hd], [hw, -hd], [-hw, -hd]];
    return local.map(([lx, ly]) => [cx + lx * cos - ly * sin, cy + lx * sin + ly * cos]);
  }

  function itemBackEdge(item) {
    const c = itemCorners(item);
    return c ? [c[0], c[1]] : null;
  }

  function itemClearanceZones(item) {
    if (!item || !pointOK(item.at)) return [];
    const specs = clearanceSpecs(item);
    if (!specs.length) return [];
    const w = Number(item.w), d = Number(item.d);
    if (!(w > 0 && d > 0)) return [];
    const rad = (itemCadAngleDeg(item) * Math.PI) / 180;
    const cos = Math.cos(rad), sin = Math.sin(rad);
    const [cx, cy] = item.at;
    const toWorld = ([lx, ly]) => [cx + lx * cos - ly * sin, cy + lx * sin + ly * cos];

    const out = [];
    for (const sp of specs) {
      const clearD = sp.depth;
      if (!(clearD > 0)) continue;
      let local;
      let centerLocal;
      if (sp.side === 'front') {
        const hw = Math.max(120, w / 2 - 35);
        const y0 = -d / 2 - 12;
        const y1 = -d / 2 - clearD;
        local = [[-hw, y0], [hw, y0], [hw, y1], [-hw, y1]];
        centerLocal = [0, (y0 + y1) / 2];
      } else if (sp.side === 'back') {
        const hw = Math.max(120, w / 2 - 35);
        const y0 = d / 2 + 12;
        const y1 = d / 2 + clearD;
        local = [[-hw, y0], [hw, y0], [hw, y1], [-hw, y1]];
        centerLocal = [0, (y0 + y1) / 2];
      } else if (sp.side === 'left') {
        const hd = Math.max(120, d / 2 - 30);
        const x0 = -w / 2 - 10;
        const x1 = -w / 2 - clearD;
        local = [[x0, hd], [x0, -hd], [x1, -hd], [x1, hd]];
        centerLocal = [(x0 + x1) / 2, 0];
      } else if (sp.side === 'right') {
        const hd = Math.max(120, d / 2 - 30);
        const x0 = w / 2 + 10;
        const x1 = w / 2 + clearD;
        local = [[x0, hd], [x0, -hd], [x1, -hd], [x1, hd]];
        centerLocal = [(x0 + x1) / 2, 0];
      } else {
        continue;
      }
      out.push({
        side: sp.side,
        depth: clearD,
        label: sp.label,
        kind: sp.kind || 'primary',
        soft: Boolean(sp.soft),
        allowTypes: sp.allowTypes || null,
        either: Boolean(sp.either),
        coffeeMinGap: sp.coffeeMinGap || 0,
        poly: local.map(toWorld),
        center: toWorld(centerLocal),
      });
    }
    return out;
  }

  function doorZoneGeom(door) {
    if (!door || !pointOK(door.at)) return null;
    const type = door.type || 'swing';
    if (type === 'none') return null;
    const [x, y] = door.at;
    const r = Math.max(550, Math.min(1300, Number(door.width) || 850));
    if (type === 'slide') {
      const horiz = !door.hinge || door.hinge === 'W' || door.hinge === 'E';
      const hw = horiz ? r / 2 - 40 : 260;
      const hh = horiz ? 260 : r / 2 - 40;
      return {
        kind: 'slide',
        poly: [[x - hw, y - hh], [x + hw, y - hh], [x + hw, y + hh], [x - hw, y + hh]],
      };
    }
    const hinge = door.hinge || 'W';
    const open = door.open || (hinge === 'W' || hinge === 'E' ? 'N' : 'E');
    const horiz = hinge === 'W' || hinge === 'E';
    const hx = horiz ? (hinge === 'W' ? x - r / 2 : x + r / 2) : x;
    const hy = horiz ? y : (hinge === 'S' ? y - r / 2 : y + r / 2);
    const closedVec = horiz ? [hinge === 'W' ? 1 : -1, 0] : [0, hinge === 'S' ? 1 : -1];
    const openVec = { N: [0, 1], S: [0, -1], E: [1, 0], W: [-1, 0] }[open] || [0, 1];
    const a0 = Math.atan2(closedVec[1], closedVec[0]);
    const a1 = Math.atan2(openVec[1], openVec[0]);
    let delta = a1 - a0;
    while (delta > Math.PI) delta -= 2 * Math.PI;
    while (delta < -Math.PI) delta += 2 * Math.PI;
    const poly = [[hx, hy]];
    const steps = 8;
    const rad = r * 0.94;
    for (let i = 0; i <= steps; i++) {
      const ang = a0 + (delta * i) / steps;
      poly.push([hx + Math.cos(ang) * rad, hy + Math.sin(ang) * rad]);
    }
    return { kind: 'swing', hinge: [hx, hy], radius: r, poly };
  }

  // --- Room classification ---
  const { roomKind, inGroup, isPublicSpace } = HomeRules;

  function categoryLabel(cat) {
    return {
      'master-bed': '主卧',
      bedroom: '卧室',
      'living-dining': '客餐厅',
      living: '客厅',
      dining: '餐厅',
      kitchen: '厨房',
      bathroom: '卫生间',
      laundry: '洗衣房',
      study: '书房',
      entry: '玄关',
      balcony: '阳台',
      hallway: '过道',
      storage: '储藏/衣帽间',
      other: '功能区',
    }[cat] || '功能区';
  }

  // --- Wall edge analysis ---
  function normalToBack(nx, ny) {
    // Inward normal points INTO the room. Back of furniture faces wall (opposite of inward normal).
    const bx = -nx, by = -ny;
    if (Math.abs(bx) >= Math.abs(by)) return bx > 0 ? 'E' : 'W';
    return by > 0 ? 'N' : 'S';
  }

  const { seam: SEAM_MM, way: WAY_MM } = HomeRules.BORDERS;      // rooms that meet without a wall are closer than any wall is thick

  const SET_BACK_MM = [60, 700];      // a side somebody pulled into the room: the wall stands this far behind it

  /** How far it is from p in direction (nx, ny) to the nearest barrier; 0 when p stands in or at one. */
  function clearTo(p, nx, ny, barriers) {
    let best = Infinity;
    const near = [p[0] + nx * SEAM_MM, p[1] + ny * SEAM_MM], q = [p[0] + nx * SET_BACK_MM[1], p[1] + ny * SET_BACK_MM[1]];
    for (const ring of barriers) {
      if (pointInRing(near, ring) || pointInRing(p, ring)) return 0;
      for (let i = 0; i < ring.length; i++) {
        const [cx, cy] = ring[i], [dx, dy] = ring[(i + 1) % ring.length];
        const den = (q[0] - p[0]) * (dy - cy) - (q[1] - p[1]) * (dx - cx);
        if (Math.abs(den) < 1e-6) continue;
        const t = ((cx - p[0]) * (dy - cy) - (cy - p[1]) * (dx - cx)) / den, u = ((cx - p[0]) * (q[1] - p[1]) - (cy - p[1]) * (q[0] - p[0])) / den;
        if (t >= 0 && t <= 1 && u >= 0 && u <= 1) best = Math.min(best, t * SET_BACK_MM[1]);
      }
    }
    return best;
  }

  /** One side of a room is often a wall for part of its length and open to the next room for the rest; or it was pulled in
   *  and stands in front of its wall. -> its pieces: `isOpen`, nothing stands on that line; `setBack`, how far behind it
   *  the wall is (0 = the line is the wall, or no wall is known there). */
  function sidePieces(a, b, neighbours, barriers, nx, ny) {
    const len = dist(a, b), cuts = [0, len];
    for (const ring of [...neighbours.map(o => o.points), ...barriers]) {
      for (const p of ring) {
        const at = segProject(p, a, b);
        if (at.d <= SEAM_MM && at.t > 0 && at.t < 1) cuts.push(at.t * len);
      }
    }
    cuts.sort((x, y) => x - y);
    const at = d => [a[0] + (b[0] - a[0]) * d / len, a[1] + (b[1] - a[1]) * d / len], pieces = [];
    for (let i = 0; i + 1 < cuts.length; i++) {
      const from = cuts[i], to = cuts[i + 1];
      if (to - from < 1) continue;
      const on = [0.2, 0.5, 0.8].map(t => at(from + (to - from) * t));
      const shared = on.filter(([x, y]) => neighbours.some(o => pointInZone([x - nx * SEAM_MM, y - ny * SEAM_MM], o))).length >= 2;
      const gaps = shared ? [0] : on.map(p => clearTo(p, -nx, -ny, barriers));
      const behind = Math.max(...gaps), setBack = Math.min(...gaps) > SET_BACK_MM[0] && behind < SET_BACK_MM[1] && behind - Math.min(...gaps) < 60 ? Math.round(gaps[1]) : 0;
      const isOpen = shared || setBack > 0, last = pieces[pieces.length - 1];
      if (last && (to - from < 60 || last.isOpen === isOpen && Math.abs(last.setBack - setBack) < 60)) last.to = to;
      else pieces.push({ from, to, isOpen, setBack });
    }
    return pieces.map(p => ({ a: p.from ? at(p.from).map(Math.round) : a, b: p.to < len - 0.5 ? at(p.to).map(Math.round) : b, isOpen: p.isOpen, setBack: p.setBack }));
  }

  /** The sides of a room that are walls: what furniture leans on and outlets go into. */
  const wallsOf = zone => (zone?.edges || []).filter(e => !e.isOpen);

  function buildZoneEdges(zone, windowSegs, openings, neighbours = [], barriers = []) {
    const pts = zone.points;
    const edges = [], sides = [];
    for (let i = 0; i < pts.length; i++) {
      const a = pts[i], b = pts[(i + 1) % pts.length], len = dist(a, b);
      if (len < 120) continue;
      let nx = -(b[1] - a[1]) / len, ny = (b[0] - a[0]) / len;
      const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      if (!pointInZone([mid[0] + nx * 60, mid[1] + ny * 60], zone) && pointInZone([mid[0] - nx * 60, mid[1] - ny * 60], zone)) { nx = -nx; ny = -ny; }
      sides.push(...sidePieces(a, b, neighbours, barriers, nx, ny));
    }
    for (const { a, b, isOpen, setBack } of sides) {
      const len = dist(a, b);
      if (len < 120) continue;
      const dx = (b[0] - a[0]) / len, dy = (b[1] - a[1]) / len;
      const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      // Test which perpendicular points inside the zone
      let nx = -dy, ny = dx;
      const testA = [mid[0] + nx * 60, mid[1] + ny * 60];
      const testB = [mid[0] - nx * 60, mid[1] - ny * 60];
      if (!pointInZone(testA, zone) && pointInZone(testB, zone)) {
        nx = -nx; ny = -ny;
      }
      const horiz = Math.abs(dx) >= 0.85;
      const vert = Math.abs(dy) >= 0.85;
      const axis = horiz ? 'H' : vert ? 'V' : 'S';
      const back = normalToBack(nx, ny);
      // Measure window overlap along this edge
      let winCover = 0;
      for (const ws of windowSegs) {
        const pa = segProject(ws[0], a, b), pb = segProject(ws[1], a, b);
        if (Math.max(pa.d, pb.d) < 320) {
          winCover += Math.abs(pb.t - pa.t) * len;
        }
      }
      const hasWindow = winCover > Math.min(350, len * 0.25);
      const edgeOpenings = openings.filter(op => segProject(op.mid, a, b).d < 340);
      edges.push({
        a, b, mid, len, dx, dy, nx, ny, axis, back, isOpen, setBack,
        winCover: Math.min(len, winCover),
        hasWindow,
        hasOpening: edgeOpenings.length > 0,
        openings: edgeOpenings,
      });
    }
    return edges;
  }

  // Detect shared interior doorways between adjacent rooms ONLY when room polygons directly touch with NO wall between them
  function detectSharedOpenings(zones, explicitOpenings, solids) {
    const out = [...explicitOpenings];
    const wallSolids = (solids || []).filter(s => WALL_KINDS.has(s.kind) && s.points && s.points.length >= 3);
    const hitsWallAt = (pt) => {
      for (const s of wallSolids) {
        if (pt[0] < s.bbox.minX - 35 || pt[0] > s.bbox.maxX + 35 || pt[1] < s.bbox.minY - 35 || pt[1] > s.bbox.maxY + 35) continue;
        if (pointInRing(pt, s.points)) return true;
        for (let k = 0; k < s.points.length; k++) {
          if (segProject(pt, s.points[k], s.points[(k + 1) % s.points.length]).d < 35) return true;
        }
      }
      return false;
    };

    for (let i = 0; i < zones.length; i++) {
      for (let j = i + 1; j < zones.length; j++) {
        const za = zones[i], zb = zones[j];
        if (!bboxesOverlap(za.bbox, zb.bbox, 340)) continue;
        for (let ei = 0; ei < za.points.length; ei++) {
          const a1 = za.points[ei], a2 = za.points[(ei + 1) % za.points.length];
          const la = dist(a1, a2);
          if (la < 520) continue;
          const da = [(a2[0] - a1[0]) / la, (a2[1] - a1[1]) / la];
          for (let ej = 0; ej < zb.points.length; ej++) {
            const b1 = zb.points[ej], b2 = zb.points[(ej + 1) % zb.points.length];
            const lb = dist(b1, b2);
            if (lb < 520) continue;
            const db = [(b2[0] - b1[0]) / lb, (b2[1] - b1[1]) / lb];
            const dot = Math.abs(da[0] * db[0] + da[1] * db[1]);
            if (dot < 0.96) continue;
            // Allow touching rooms OR rooms whose intervening partition wall (100-320mm) was demolished/cut in Stage 2
            const perp = Math.abs((b1[0] - a1[0]) * (-da[1]) + (b1[1] - a1[1]) * da[0]);
            if (perp > 320) continue;
            const t1 = (b1[0] - a1[0]) * da[0] + (b1[1] - a1[1]) * da[1];
            const t2 = (b2[0] - a1[0]) * da[0] + (b2[1] - a1[1]) * da[1];
            const lo = Math.max(0, Math.min(t1, t2));
            const hi = Math.min(la, Math.max(t1, t2));
            const overlap = hi - lo;
            if (overlap < 580 || overlap > 2400) continue;
            const tMid = (lo + hi) / 2;
            const pOnA = [a1[0] + da[0] * tMid, a1[1] + da[1] * tMid];
            const projB = segProject(pOnA, b1, b2);
            const mid = [Math.round((pOnA[0] + projB.x) / 2), Math.round((pOnA[1] + projB.y) / 2)];
            // Verify across 3 sample points that NO remaining solid wall occupies the gap
            let blockedByWall = hitsWallAt(mid);
            if (!blockedByWall && perp > 55) {
              for (const frac of [0.25, 0.75]) {
                const tS = lo + overlap * frac;
                const pA = [a1[0] + da[0] * tS, a1[1] + da[1] * tS];
                const pB = segProject(pA, b1, b2);
                const probe = [(pA[0] + pB.x) / 2, (pA[1] + pB.y) / 2];
                if (hitsWallAt(probe)) { blockedByWall = true; break; }
              }
            }
            if (blockedByWall) continue;
            if (out.some(op => dist(op.mid, mid) < 700)) continue;
            const horiz = Math.abs(da[0]) >= Math.abs(da[1]);
            // a doorway stands between two pieces of wall; a line somebody drew across an open floor ends in the room
            const freeEnd = [lo - 45, hi + 45].some(t => !hitsWallAt([a1[0] + da[0] * t, a1[1] + da[1] * t]));
            out.push({
              mid,
              width: Math.max(700, Math.min(1800, Math.round(overlap))),
              horiz,
              a: [a1[0] + da[0] * lo, a1[1] + da[1] * lo],
              b: [a1[0] + da[0] * hi, a1[1] + da[1] * hi],
              inferred: true,
              freeEnd,
              rooms: [za.name, zb.name],
            });
          }
        }
      }
    }
    return out;
  }

  /** With two or more bathrooms the main bedroom's keeps a seat and the ones guests use get a squat pan (zone.squat).
   *  Decided by how the rooms connect, since the names on a survey are often just 客卫 and 客卫2. */
  function assignToilets(zones) {
    for (const z of zones) z.squat = false;
    const baths = zones.filter(z => z.category === 'bathroom' && z.area >= 1.6 && !isPublicSpace(z.name));
    if (baths.length < 2) return;
    const byName = new Map(zones.map(z => [z.name, z]));
    const sleeps = z => inGroup(z.category, 'sleeping');
    /** Rooms reached from a bathroom through corridors and closets only -> steps. */
    const reach = bath => {
      const seen = new Map([[bath, 0]]), out = new Map(), todo = [bath];
      while (todo.length) {
        const z = todo.shift();
        for (const n of z.openings.flatMap(o => o.rooms || []).map(name => byName.get(name))) {
          if (!n || seen.has(n)) continue;
          seen.set(n, seen.get(z) + 1);
          if (n.category === 'hallway' || n.category === 'storage' || n.autoEntry) todo.push(n);
          else out.set(n, seen.get(n));
        }
      }
      return out;
    };
    const ways = new Map(baths.map(b => [b, reach(b)]));
    const own = b => ways.get(b).size > 0 && [...ways.get(b).keys()].every(sleeps);
    let seats = baths.filter(b => /主卫|套卫/.test(b.name) || own(b));
    if (!seats.length) {
      const steps = b => Math.min(...[...ways.get(b)].filter(([z]) => z.category === 'master-bed').map(([, n]) => n), 99);
      seats = [[...baths].sort((a, b) => steps(a) - steps(b) || b.area - a.area)[0]];
    }
    for (const b of baths) b.squat = !seats.includes(b);
  }

  function analyzePlan(features, specRooms) {
    const rawZones = (features || []).filter(f => ZONE_KINDS.has(f.kind) && f.points && f.points.length >= 3 && !isPublicSpace(f.name));
    const names = HomeRules.displayNames(rawZones.map(f => {
      const bbox = ringBBox(f.points);
      const featureName = (f.name && f.name.trim()) || '';
      // Feature name from Stage 1 / synced edits is the single source of truth;
      // only apply specRooms when it carries an explicit override (e.g. imported JSON) or feature is unnamed
      let override = '';
      if (Array.isArray(specRooms)) {
        const hit = specRooms.find(r => r && r.name && pointOK(r.label) &&
          (r.override === true || !featureName) &&
          pointInZone(r.label, { points: f.points, holes: f.holes || [], bbox }));
        if (hit) override = hit.name.trim();
      }
      return { name: override || featureName, shape: f.kind };
    }));
    const zones = rawZones.map((f, idx) => {
      const bbox = ringBBox(f.points);
      const center = interiorCenter(f.points, f.holes, bbox);
      const name = names[idx];
      // Net clear-floor area: BuildingModel's derived rooms already carry it (holes such as columns and shafts
      // excluded); otherwise compute the same net figure here so Stage 2/3/4 never disagree on one room.
      const area = Number.isFinite(f.area) ? f.area
        : netArea(f.points, f.holes);
      return {
        index: idx,
        id: f.id || `zone-${idx}`,
        pinId: f.pinId || f.id || `zone-${idx}`,
        geomHash: f.geomHash || '',
        derivedFrom: f.derivedFrom || null,
        name,
        kind: f.kind,
        category: roomKind(name, f.kind),
        points: f.points,
        holes: f.holes || [],
        bbox,
        center,
        area,
        edges: [],
        openings: [],
      };
    });

    // Extract solids (walls, columns, flues, pipes)
    const solids = [];
    for (const f of (features || [])) {
      if (!SOLID_KINDS.has(f.kind) || !f.points || f.points.length < 3) continue;
      if (f.solid === false && f.points.length < 3) continue;
      const bbox = ringBBox(f.points);
      if (bbox.w < 10 && bbox.h < 10) continue;
      solids.push({ kind: f.kind, points: f.points, bbox, isNewWall: String(f.id || '').startsWith('new-wall-') });
    }

    // Extract window segments
    const windowSegs = [];
    for (const f of (features || [])) {
      if ((f.kind !== 'window' && f.kind !== 'bay-window') || !f.points || f.points.length < 2) continue;
      const b = ringBBox(f.points);
      const seg = f.points.length === 2 ? [f.points[0], f.points[1]]
        : b.w >= b.h ? [[b.minX, b.cy], [b.maxX, b.cy]] : [[b.cx, b.minY], [b.cx, b.maxY]];
      seg.sill = Number.isFinite(f.annotations?.sill) ? f.annotations.sill : null;       // mm, where the drawing says so
      windowSegs.push(seg);
    }

    // Extract explicit doors & openings
    const explicitOpenings = [];
    for (const f of (features || [])) {
      if ((f.kind !== 'door' && f.kind !== 'opening') || !f.points || f.points.length < 2) continue;
      const b = ringBBox(f.points);
      const horiz = b.w >= b.h;
      const a = horiz ? [b.minX, b.cy] : [b.cx, b.minY];
      const end = horiz ? [b.maxX, b.cy] : [b.cx, b.maxY];
      const width = Math.max(600, Math.round(dist(a, end)));
      explicitOpenings.push({
        kind: f.kind,
        mid: [Math.round(b.cx), Math.round(b.cy)],
        width,
        horiz,
        a,
        b: end,
        inferred: false,
        evidence: `${f.name || ''} ${f.evidence || ''}`.trim(),
        rooms: [],
      });
    }

    const openings = detectSharedOpenings(zones, explicitOpenings, solids);

    const barriers = (features || []).filter(f => (SOLID_KINDS.has(f.kind) || f.kind === 'window' || f.kind === 'bay-window') && f.points?.length >= 3)
      .map(f => ({ points: f.points, bbox: ringBBox(f.points) }));

    // Attach openings & edges to each zone
    for (const z of zones) {
      z.openings = openings.filter(op => {
        if (op.rooms && op.rooms.includes(z.name)) return true;
        if (!bboxesOverlap(z.bbox, { minX: op.mid[0], maxX: op.mid[0], minY: op.mid[1], maxY: op.mid[1] }, 420)) {
          return false;
        }
        for (let i = 0; i < z.points.length; i++) {
          if (segProject(op.mid, z.points[i], z.points[(i + 1) % z.points.length]).d < 400) {
            if (!op.rooms.includes(z.name)) op.rooms.push(z.name);
            return true;
          }
        }
        return false;
      });
      z.edges = buildZoneEdges(z, windowSegs, z.openings, zones.filter(o => o !== z && bboxesOverlap(o.bbox, z.bbox, 80)),
        barriers.filter(r => bboxesOverlap(r.bbox, z.bbox, SET_BACK_MM[1])).map(r => r.points));
      // floor between a side that was pulled in and its wall: nobody's room, but free to step on
      z.slack = z.edges.filter(e => e.setBack).map(e => [e.a, e.b, [e.b[0] - e.nx * e.setBack, e.b[1] - e.ny * e.setBack], [e.a[0] - e.nx * e.setBack, e.a[1] - e.ny * e.setBack]]);
    }
    // Rooms one can walk straight into: nothing but a line on the plan between them, no wall and no door
    for (const z of zones) {
      const ways = z.edges.filter(e => e.isOpen && e.len >= WAY_MM && !e.openings.some(op => op.kind === 'door'));
      z.openTo = zones.filter(o => o !== z && ways.some(e => [0.25, 0.5, 0.75].some(t =>
        pointInZone([e.a[0] + (e.b[0] - e.a[0]) * t - e.nx * SEAM_MM, e.a[1] + (e.b[1] - e.a[1]) * t - e.ny * SEAM_MM], o))));
    }

    // Whole-apartment semantic inference:
    // 1. If there is NO dedicated `dining` room, promote large `living` (>=15.5m2) to `living-dining` (客餐厅一体)!
    // 2. Attach `kitchenAnchor` (kitchen centroid / doorway) so both Rule & AI place dining zone near kitchen!
    // 3. Detect the exterior entry door (`入户门`) & entryway sub-zone (`玄关`) for automatic shoe-cabinet placement!
    const hasDedicatedDining = zones.some(z => z.category === 'dining');
    const kitchenZone = zones.find(z => z.category === 'kitchen') || null;
    const kitchenCenter = kitchenZone ? kitchenZone.center : null;
    for (const z of zones) {
      if (!hasDedicatedDining && z.category === 'living' && (z.area >= 15.5 || (z.area >= 13.0 && Math.max(z.bbox.w, z.bbox.h) >= 4800))) {
        z.category = 'living-dining';
        z.autoDining = true;
      }
      if (z.category === 'living-dining' && kitchenCenter) {
        const sharedOp = z.openings.find(op => op.rooms && kitchenZone && op.rooms.includes(kitchenZone.name));
        z.kitchenAnchor = sharedOp ? sharedOp.mid : kitchenCenter;
      }
    }

    // Detect apartment entry door (exterior perimeter opening on a public/entry zone, width 680-1500mm)
    const balconyZones = zones.filter(z => z.category === 'balcony');
    const entryCatScore = {
      entry: 520,
      hallway: 340,
      'living-dining': 310,
      living: 290,
      dining: 250,
      other: 150,
      storage: 120,                                              // a porch between the front door and the living room
    };
    // An entrance leads into the home: a small closet whose only door opens to the corridor is a shaft of the building
    const leadsInside = (host, door) => host.area >= 3 || host.openings.some(o => o !== door && o.rooms?.length > 1)
      || host.points.some((a, i) => {
        const b = host.points[(i + 1) % host.points.length], len = dist(a, b);
        if (len < 300) return false;
        const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], n = [(b[1] - a[1]) / len * 60, -(b[0] - a[0]) / len * 60];
        return [1, -1].some(k => zones.some(z => z !== host && pointInZone([mid[0] + n[0] * k, mid[1] + n[1] * k], z)));
      });
    let entryOpening = null;
    let bestEntryScore = -Infinity;
    for (const op of openings) {
      if (op.inferred || !op.rooms || op.rooms.length !== 1) continue;
      const host = zones.find(z => z.name === op.rooms[0]);
      const passage = host && ['entry', 'hallway'].includes(host.category);         // old homes: a 640 leaf in the corridor
      if (op.width < (passage ? 600 : 680) || op.width > 1550) continue;
      if (host?.category === 'storage' && !host.openings.some(o => o.rooms?.some(n => ['living', 'living-dining', 'hallway'].includes(zones.find(z => z.name === n)?.category)))) continue;
      if (!host || !(host.category in entryCatScore) || !leadsInside(host, op)) continue;
      // Exclude doors adjacent to balconies (terrace/balcony doors)
      const nearBalcony = balconyZones.some(bz =>
        bboxesOverlap(bz.bbox, { minX: op.mid[0], maxX: op.mid[0], minY: op.mid[1], maxY: op.mid[1] }, 460)
      );
      if (nearBalcony) continue;
      // Check that the outward side of this door actually leads OUTSIDE all apartment rooms
      const probeDist = 520;
      const probes = op.horiz
        ? [[op.mid[0], op.mid[1] + probeDist], [op.mid[0], op.mid[1] - probeDist]]
        : [[op.mid[0] + probeDist, op.mid[1]], [op.mid[0] - probeDist, op.mid[1]]];
      const hasOutsideSide = probes.some(pt => !zones.some(z => pointInZone(pt, z)));
      if (!hasOutsideSide) continue;

      let sc = entryCatScore[host.category];
      if (op.width >= 820 && op.width <= 1250) sc += 220;
      else if (op.width >= 720) sc += 70;
      if (/入户|玄关|户门|防盗/.test(op.evidence || '')) sc += 420;
      // Prefer widths close to standard 950mm Chinese security entry door
      sc -= Math.abs(op.width - 960) * 0.15;
      if (sc > bestEntryScore) {
        bestEntryScore = sc;
        entryOpening = op;
      }
    }
    if (entryOpening) {
      entryOpening.isEntry = true;
      const host = zones.find(z => z.name === entryOpening.rooms[0]);
      if (host) {
        host.entryAnchor = entryOpening.mid;
        host.entryOpening = entryOpening;
        host.hasEntry = true;
        // Small foyer/corridor owning the entry door -> auto-promote to dedicated `entry` (玄关)
        if (['other', 'hallway', 'storage'].includes(host.category) && host.area <= 6.8) {
          host.category = 'entry';
          host.autoEntry = true;
        }
      }
    }

    assignToilets(zones);

    // Global bounds
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const f of (features || [])) {
      if (!f.points) continue;
      for (const p of f.points) {
        if (!pointOK(p)) continue;
        if (p[0] < minX) minX = p[0];
        if (p[0] > maxX) maxX = p[0];
        if (p[1] < minY) minY = p[1];
        if (p[1] > maxY) maxY = p[1];
      }
    }
    const bounds = Number.isFinite(minX)
      ? { minX, maxX, minY, maxY, w: maxX - minX, h: maxY - minY }
      : { minX: 0, maxX: 10000, minY: 0, maxY: 8000, w: 10000, h: 8000 };

    // Sort rooms in intuitive design order: 客餐厅/客厅 -> 餐厅 -> 厨房 -> 主卧 -> 次卧/卧室 -> 书房 -> 卫生间 -> 玄关 -> 阳台 -> 其他
    const order = {
      'living-dining': 1, living: 2, dining: 3, entry: 4, kitchen: 5,
      'master-bed': 6, bedroom: 7, study: 8, bathroom: 9, laundry: 10, balcony: 11,
      storage: 12, hallway: 13, other: 14,
    };
    zones.sort((a, b) => (order[a.category] || 99) - (order[b.category] || 99) || b.area - a.area);

    return {
      zones,
      solids,
      windowSegs,
      openings,
      bounds,
      entryOpening,
      entryAnchor: entryOpening ? entryOpening.mid : null,
    };
  }

  function findZoneForPoint(plan, pt) {
    if (!plan || !pointOK(pt)) return null;
    for (const z of plan.zones) {
      if (pointInZone(pt, z)) return z;
    }
    // Nearest zone within 600mm
    let best = null, bestD = 600;
    for (const z of plan.zones) {
      for (let i = 0; i < z.points.length; i++) {
        const d = segProject(pt, z.points[i], z.points[(i + 1) % z.points.length]).d;
        if (d < bestD) { bestD = d; best = z; }
      }
    }
    return best;
  }

  function pointInNotchableSolid(pt, solids) {
    if (!Array.isArray(solids) || !solids.length) return false;
    for (const s of solids) {
      if (!NOTCHABLE_SOLIDS.has(s.kind) || !s.points || s.points.length < 3) continue;
      if (s.bbox && (pt[0] < s.bbox.minX - 15 || pt[0] > s.bbox.maxX + 15 || pt[1] < s.bbox.minY - 15 || pt[1] > s.bbox.maxY + 15)) {
        continue;
      }
      if (pointInRing(pt, s.points)) return true;
    }
    return false;
  }

  /** On the floor of this room or of one that is open to it. The hairline between two rooms belongs to both. */
  const onOpenFloor = (p, zone) => (zone.slack || []).some(quad => pointInRing(p, quad)) || [zone, ...(zone.openTo || [])].some(z => [[0, 0], [6, 0], [-6, 0], [0, 6], [0, -6]].some(([x, y]) => pointInZone([p[0] + x, p[1] + y], z)));

  /** Like itemInsideZone, but a line on the plan is no wall: the space may reach into a room that is open to this one. */
  function fitsOpenFloor(corners, zone, plan) {
    if (itemInsideZone(corners, zone)) return true;
    if (!corners || !zone || !(zone.openTo?.length || zone.slack?.length)) return false;
    const inset = insetPoly(corners, 18), points = inset.flatMap((a, i) => { const b = inset[(i + 1) % inset.length]; return [a, [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2]]; });
    return points.every(p => onOpenFloor(p, zone)) && !cornersHitSolid(inset, (plan?.solids || []).filter(s => WALL_KINDS.has(s.kind) || s.kind === 'column'));
  }

  function itemInsideZone(corners, zone, solids = null, itemType = '') {
    if (!corners || !zone) return false;
    const allowNotch = NOTCHABLE_ITEMS.has(itemType) && Array.isArray(solids) && solids.length > 0;
    const ptOK = (p) => pointInZone(p, zone) || (allowNotch && pointInNotchableSolid(p, solids));
    // Check 4 corners (inset slightly by 18mm so touching a wall doesn't falsely fail) + 4 edge midpoints + center
    const inset = insetPoly(corners, 18);
    let cx = 0, cy = 0;
    let inZoneCount = 0;
    for (let i = 0; i < inset.length; i++) {
      const a = inset[i], b = inset[(i + 1) % inset.length];
      cx += a[0]; cy += a[1];
      if (!ptOK(a)) return false;
      if (pointInZone(a, zone)) inZoneCount++;
      const mid = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      if (!ptOK(mid)) return false;
      if (pointInZone(mid, zone)) inZoneCount++;
    }
    const center = [cx / inset.length, cy / inset.length];
    if (!ptOK(center)) return false;
    if (pointInZone(center, zone)) inZoneCount++;
    // Countertop notched around a flue must still have meaningful usable countertop inside the room!
    return allowNotch ? inZoneCount >= 3 : true;
  }

  function cornersHitSolid(corners, solids, itemType = '') {
    const bb = ringBBox(corners);
    const allowNotch = NOTCHABLE_ITEMS.has(itemType);
    for (const s of solids) {
      if (allowNotch && NOTCHABLE_SOLIDS.has(s.kind)) continue;
      if (!bboxesOverlap(bb, s.bbox, -15)) continue;
      if (polyIntersectsPoly(corners, s.points, 22)) return true;
    }
    return false;
  }

  /** The longest stretch in front of a long piece (or of an open shower side) where a person can stand, in mm. A worktop
   *  that turns the corner, or a pan beside the way into the shower, takes some of the length and not the use. */
  function freeStretch(item, cz, zone, others) {
    const side = cz.side === 'left' || cz.side === 'right', length = Number(side ? item.d : item.w), steps = 24;
    const [a, b, c, d] = cz.poly, mix = (p, q, t) => [p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t];
    let run = 0, best = 0;
    for (let i = 0; i < steps; i++) {
      const t = (i + 0.5) / steps, near = mix(a, b, t), far = mix(d, c, t);
      const free = [0.15, 0.5, 0.92].every(k => {
        const p = mix(near, far, k);
        return onOpenFloor(p, zone) && !others.some(o => pointInRing(p, o));
      });
      run = free ? run + 1 : 0;
      best = Math.max(best, run);
    }
    return (best / steps) * length;
  }

  // --- Real-time validation (< 3ms) ---
  /** `verdict` (optional): per item the reasons it may not be drawn, judged by the drawing step itself
   *  (/api/settle-layout). When present it replaces the errors found here, so the screen and the drawing never disagree. */
  function validate(plan, doors, items, verdict = null, notes = null) {
    const itemList = Array.isArray(items) ? items : [];
    const doorList = Array.isArray(doors) ? doors : [];
    const itemStates = itemList.map(() => ({ status: 'ok', errors: [], warnings: [], room: null }));
    const doorStates = doorList.map(() => ({ status: 'ok', errors: [], warnings: [], rooms: [] }));
    const roomStates = new Map();
    const clearances = [];
    const doorZones = [];

    if (!plan) {
      return { itemStates, doorStates, roomStates, clearances, doorZones, totals: { errors: 0, warnings: 0, items: 0, doors: 0 } };
    }

    for (const z of plan.zones) {
      roomStates.set(z.name, {
        status: 'empty',
        errors: [],
        warnings: [],
        itemIndices: [],
        doorIndices: [],
      });
    }

    // Build door zones
    doorList.forEach((door, di) => {
      const dz = doorZoneGeom(door);
      if (dz) {
        doorZones.push({ index: di, ...dz });
      }
      if (pointOK(door.at)) {
        for (const z of plan.zones) {
          const touches = pointInZone(door.at, z) || z.edges.some(e => segProject(door.at, e.a, e.b).d < 420);
          if (touches) {
            doorStates[di].rooms.push(z.name);
            roomStates.get(z.name)?.doorIndices.push(di);
          }
        }
      }
    });

    // Precompute item geometries
    const geomList = itemList.map((item, idx) => {
      const corners = itemCorners(item);
      const bbox = corners ? ringBBox(corners) : null;
      const zone = item && pointOK(item.at) ? findZoneForPoint(plan, item.at) : null;
      if (zone) {
        itemStates[idx].room = zone.name;
        roomStates.get(zone.name)?.itemIndices.push(idx);
      }
      const clearZones = itemClearanceZones(item);
      return { item, corners, bbox, zone, clearZones };
    });

    // Validate each item
    for (let i = 0; i < geomList.length; i++) {
      const g = geomList[i];
      const st = itemStates[i];
      if (!g.corners) continue;
      const label = g.item.label || TYPE_LABELS[g.item.type] || g.item.type;

      // 1. Inside room / wall check (countertops may notch/cut around corner flues & riser pipes!)
      if (!g.zone) {
        st.errors.push(`「${label}」位于房间边界之外`);
      } else if (!itemInsideZone(g.corners, g.zone, plan.solids, g.item.type) && !fitsOpenFloor(g.corners, g.zone, plan)) {
        st.errors.push(`「${label}」超出「${g.zone.name}」边界或压到墙体`);
      }

      // 1b. Non-notchable appliances/furniture (stove, sink, fridge, toilet, etc.) must NOT overlap flues/pipes
      if (!NOTCHABLE_ITEMS.has(g.item.type)) {
        for (const s of plan.solids) {
          if (!NOTCHABLE_SOLIDS.has(s.kind)) continue;
          if (bboxesOverlap(g.bbox, s.bbox, -10) && polyIntersectsPoly(g.corners, s.points, 18)) {
            st.errors.push(`「${label}」压在${s.kind === 'flue' ? '烟道' : '立管'}上`);
            break;
          }
        }
      }

      // 2. Dry/wet function sanity
      if (g.zone) {
        if (DRY_ONLY_ITEMS.has(g.item.type) && (inGroup(g.zone.category, 'wet') || g.zone.category === 'hallway')) {
          st.errors.push(`「${label}」不宜放在${g.zone.name}`);
        }
        if (WET_ONLY_ITEMS.has(g.item.type) && g.zone.category !== 'bathroom' && g.zone.category !== 'balcony') {
          st.warnings.push(`「${label}」通常布置在卫生间`);
        }
      }

      // 3. Door swing conflict
      for (const dz of doorZones) {
        if (!polyIntersectsPoly(g.corners, dz.poly, 25)) continue;
        if (dz.kind === 'swing') {
          st.errors.push(`「${label}」挡住平开门开启扇区`);
        } else {
          st.warnings.push(`「${label}」紧贴推拉门通道`);
        }
      }

      // 4. Window blockage for bed head or tall cabinets
      if (g.item.tall || g.item.type === 'bed' || g.item.type === 'bed set') {
        const backEdge = itemBackEdge(g.item);
        if (backEdge) {
          for (const ws of plan.windowSegs) {
            const p0 = segProject(backEdge[0], ws[0], ws[1]);
            const p1 = segProject(backEdge[1], ws[0], ws[1]);
            if (Math.min(p0.d, p1.d) < 220 && polyIntersectsSegment(insetPoly(g.corners, -150), ws[0], ws[1], 0)) {
              st.warnings.push(`「${label}」靠窗遮挡采光`);
              break;
            }
          }
        }
      }

      // 5. Multi-sided ergonomic clearance checks (front, left, right, back)
      const oneOfTwo = [];                                                        // sides of which one is enough
      const enough = g.item.type === 'counter' ? Math.min(750, g.item.w * 0.55) : isOpenShower(g.item) ? 540 : 0;
      const stretch = cz => freeStretch(g.item, cz, g.zone, geomList.filter((o, j) => j !== i && o.corners && !BUILTIN_ITEMS.has(o.item.type)).map(o => o.corners));
      let toCheck = g.clearZones;
      if (isOpenShower(g.item) && g.zone && toCheck.length > 1) {                    // the way in is the side with most room
        toCheck = [toCheck.map(cz => [stretch(cz), cz]).sort((a, b) => b[0] - a[0])[0][1]];
      }
      for (const cz of toCheck) {
        let blocked = false;
        let reason = '';
        const roomy = Boolean(enough && g.zone) && stretch(cz) >= enough;
        if (!roomy && g.zone && !fitsOpenFloor(cz.poly, g.zone, plan)) {
          blocked = true;
          reason = `${cz.label}碰墙`;
        }
        if (!blocked && !roomy) {
          for (let j = 0; j < geomList.length; j++) {
            if (i === j || !geomList[j].corners) continue;
            const other = geomList[j].item;
            if (BUILTIN_ITEMS.has(other.type)) continue;
            if (cz.allowTypes && cz.allowTypes.includes(other.type)) continue;
            if (isOpenShower(other) && (WET_ONLY_ITEMS.has(g.item.type) || g.item.type === 'basin')) continue;     // an open floor is there to stand on
            // Smart sofa <-> coffee table gap rule: allow coffee table in front of sofa if gap >= coffeeMinGap
            if (cz.coffeeMinGap && other.type === 'coffee table') {
              const sCorners = g.corners;
              const cCorners = geomList[j].corners;
              // Measure approximate front-face distance along sofa inward normal
              const rad = (itemCadAngleDeg(g.item) * Math.PI) / 180;
              const fx = Math.sin(rad), fy = -Math.cos(rad);
              let sFrontMax = -Infinity, cNearMin = Infinity;
              for (const p of sCorners) sFrontMax = Math.max(sFrontMax, p[0] * fx + p[1] * fy);
              for (const p of cCorners) cNearMin = Math.min(cNearMin, p[0] * fx + p[1] * fy);
              const gapMm = Math.round(cNearMin - sFrontMax);
              if (gapMm >= cz.coffeeMinGap) continue;
              blocked = true;
              reason = `距茶几仅 ${Math.max(0, gapMm)}mm`;
              break;
            }
            if (polyIntersectsPoly(cz.poly, geomList[j].corners, 26)) {
              const otherLabel = other.label || TYPE_LABELS[other.type] || other.type;
              blocked = true;
              reason = `${cz.label}被「${otherLabel}」占用`;
              break;
            }
          }
        }
        const rec = {
          index: i,
          room: g.zone ? g.zone.name : null,
          side: cz.side,
          kind: cz.kind,
          label: cz.label,
          depth: cz.depth,
          poly: cz.poly,
          center: cz.center,
          blocked,
          soft: cz.soft,
        };
        clearances.push(rec);
        if (blocked) {
          if (cz.either) {
            oneOfTwo.push(rec);
          } else if (!cz.soft) {
            st.warnings.push(`「${label}」${reason}（建议净空 ≥${cz.depth}mm）`);
          }
        }
      }
      if (oneOfTwo.length === 1) oneOfTwo[0].blocked = false;
      else if (oneOfTwo.length) st.warnings.push(`「${label}」两侧都过不去人（至少一侧留 ${oneOfTwo[0].depth} mm）`);
    }

    // 6. Pairwise item overlap
    for (let i = 0; i < geomList.length; i++) {
      const ga = geomList[i];
      if (!ga.corners) continue;
      for (let j = i + 1; j < geomList.length; j++) {
        const gb = geomList[j];
        if (!gb.corners || !bboxesOverlap(ga.bbox, gb.bbox, -15)) continue;
        // Built-in sink/stove allowed inside counter/cabinet
        if ((BUILTIN_ITEMS.has(ga.item.type) && COUNTER_ITEMS.has(gb.item.type)) ||
            (BUILTIN_ITEMS.has(gb.item.type) && COUNTER_ITEMS.has(ga.item.type))) {
          continue;
        }
        if (polyIntersectsPoly(ga.corners, gb.corners, 22)) {
          const la = ga.item.label || TYPE_LABELS[ga.item.type] || ga.item.type;
          const lb = gb.item.label || TYPE_LABELS[gb.item.type] || gb.item.type;
          itemStates[i].errors.push(`「${la}」与「${lb}」重叠`);
          itemStates[j].errors.push(`「${lb}」与「${la}」重叠`);
        }
      }
    }

    // Finalize item statuses & roll up into roomStates
    let totalErrors = 0, totalWarnings = 0;
    itemStates.forEach((st, idx) => {
      if (verdict) st.errors = verdict[idx] || [];
      if (notes?.[idx]) st.warnings.push(...notes[idx]);
      st.status = st.errors.length ? 'error' : st.warnings.length ? 'warn' : 'ok';
      totalErrors += st.errors.length;
      totalWarnings += st.warnings.length;
      if (st.room && roomStates.has(st.room)) {
        const rs = roomStates.get(st.room);
        rs.errors.push(...st.errors.map(msg => ({ msg, mark: `items:${idx}` })));
        rs.warnings.push(...st.warnings.map(msg => ({ msg, mark: `items:${idx}` })));
      }
    });

    // Check private rooms missing doors (warning only)
    for (const z of plan.zones) {
      const rs = roomStates.get(z.name);
      if (inGroup(z.category, 'private') && z.openings.length > 0 && rs.doorIndices.length === 0) {
        const msg = `「${z.name}」尚未标注门向`;
        rs.warnings.push({ msg, mark: null });
        totalWarnings += 1;
      }
      if (rs.errors.length) rs.status = 'error';
      else if (rs.warnings.length) rs.status = 'warn';
      else if (rs.itemIndices.length > 0 || rs.doorIndices.length > 0) rs.status = 'ok';
      else rs.status = 'empty';
    }

    return {
      itemStates,
      doorStates,
      roomStates,
      clearances,
      doorZones,
      totals: {
        errors: totalErrors,
        warnings: totalWarnings,
        items: itemList.length,
        doors: doorList.length,
      },
    };
  }

  // Collect all axis-aligned wall & interior-solid snap planes inside/around a zone
  function collectWallSnapPlanes(zone, plan) {
    const hWalls = []; // { y, minX, maxX, len, ny, isSolid }
    const vWalls = []; // { x, minY, maxY, len, nx, isSolid }
    if (zone && zone.edges) {
      for (const e of wallsOf(zone)) {
        if (e.len < 160) continue;
        if (e.axis === 'H') {
          hWalls.push({ y: e.mid[1], minX: Math.min(e.a[0], e.b[0]), maxX: Math.max(e.a[0], e.b[0]), len: e.len, ny: e.ny, isSolid: false });
        } else if (e.axis === 'V') {
          vWalls.push({ x: e.mid[0], minY: Math.min(e.a[1], e.b[1]), maxY: Math.max(e.a[1], e.b[1]), len: e.len, nx: e.nx, isSolid: false });
        }
      }
    }
    // Also include interior columns/flues/walls so cabinets snap cleanly to pillars & flues!
    if (zone && plan && plan.solids) {
      for (const s of plan.solids) {
        if (!s.bbox || !bboxesOverlap(zone.bbox, s.bbox, 60)) continue;
        if (s.kind !== 'column' && s.kind !== 'flue' && s.kind !== 'pipe' && !s.isNewWall) continue;
        const b = s.bbox;
        hWalls.push({ y: b.minY, minX: b.minX, maxX: b.maxX, len: b.w, ny: -1, isSolid: true });
        hWalls.push({ y: b.maxY, minX: b.minX, maxX: b.maxX, len: b.w, ny: 1, isSolid: true });
        vWalls.push({ x: b.minX, minY: b.minY, maxY: b.maxY, len: b.h, nx: -1, isSolid: true });
        vWalls.push({ x: b.maxX, minY: b.minY, maxY: b.maxY, len: b.h, nx: 1, isSolid: true });
      }
    }
    return { hWalls, vWalls };
  }

  // --- Pro CAD magnetic wall, corner, ergonomic-clearance, centerline & furniture snapping (60fps) ---
  function snapItem(item, plan, allItems, ignoreIndex, opts = {}) {
    const snapOn = opts.enabled !== false;
    const autoOrient = Boolean(opts.autoOrient);
    const smartOrient = Boolean(opts.smartOrient);
    const useHysteresis = opts.hysteresis !== false;
    if (!snapOn || !plan || !item || !pointOK(item.at)) {
      return { item, guides: [], snappedX: false, snappedY: false, autoRotated: false };
    }
    let next = { ...item, at: [Math.round(item.at[0]), Math.round(item.at[1])] };
    const origBack = next.back || 'N';
    let autoRotated = false;
    const guides = [];
    // Stay locked to caller's zone when near walls so dragging into a wall never jumps rooms
    const ptZone = findZoneForPoint(plan, next.at);
    const zone = opts.zone || ptZone;
    if (!zone) return { item: next, guides, snappedX: false, snappedY: false, autoRotated: false };

    const wallGap = 0; // Crisp 0mm flush wall contact!
    const wallSnapRadius = autoOrient ? 5000 : 260;
    const ergoSideGap = ERGO_SIDE_SNAP_MM[next.type] || 0;

    if (autoOrient) {
      let bestEdge = null, bestD = Infinity;
      for (const e of wallsOf(zone)) {
        if (e.len < 220) continue;
        const p = segProject(next.at, e.a, e.b);
        if (p.d < bestD) { bestD = p.d; bestEdge = e; }
      }
      if (bestEdge) {
        next.back = bestEdge.back;
        delete next.rot;
        autoRotated = next.back !== origBack;
      }
    } else if (smartOrient) {
      // 1. Built-in stove/sink auto-aligns with underlying kitchen counter orientation
      if (BUILTIN_ITEMS.has(next.type) && Array.isArray(allItems)) {
        let bestC = null, bestD = 420;
        allItems.forEach((other, idx) => {
          if (idx === ignoreIndex || !other || !COUNTER_ITEMS.has(other.type) || !pointOK(other.at)) return;
          const oc = itemCorners(other);
          if (oc && pointInRing(next.at, insetPoly(oc, -140))) {
            const d = dist(next.at, other.at);
            if (d < bestD + 2000) { bestD = d; bestC = other; }
          }
        });
        if (bestC && bestC.back) {
          next.back = bestC.back;
          delete next.rot;
          autoRotated = next.back !== origBack;
        }
      } else if (next.type === 'coffee table' && Array.isArray(allItems)) {
        // 2. Coffee table aligns naturally with nearby sofa orientation
        let bestS = null, bestD = 1800;
        allItems.forEach((other, idx) => {
          if (idx === ignoreIndex || !other || !pointOK(other.at)) return;
          if (other.type !== 'sofa' && other.type !== 'sofa (L / with table)') return;
          const d = dist(next.at, other.at);
          if (d < bestD) { bestD = d; bestS = other; }
        });
        if (bestS && bestS.back) {
          next.back = bestS.back;
          delete next.rot;
          autoRotated = next.back !== origBack;
        }
      } else if (WALL_ORIENT_TYPES.has(next.type)) {
        // 3. Wall-hugging furniture smoothly turns its back to the nearest fitting wall (with anti-jitter hysteresis!)
        const orientRadius = Math.max(460, Math.min(920, Number(next.d) * 0.65 + 260));
        const avoidWin = Boolean(next.tall || next.type === 'bed' || next.type === 'bed set' ||
          next.type === 'wardrobe' || next.type === 'tv cabinet' || next.type === 'shoe cabinet');
        let bestEdge = null, bestScore = Infinity;
        for (const e of wallsOf(zone)) {
          if ((e.axis !== 'H' && e.axis !== 'V') || e.len < 320) continue;
          const p = segProject(next.at, e.a, e.b);
          if (p.d > orientRadius) continue;
          let sc = p.d;
          if (useHysteresis && e.back === origBack) sc -= 220;
          if (e.len < Number(next.w) * 0.72) sc += 340;
          if (avoidWin && e.hasWindow) sc += 180;
          if (sc < bestScore) {
            bestScore = sc;
            bestEdge = e;
          }
        }
        if (bestEdge && bestEdge.back !== origBack) {
          next.back = bestEdge.back;
          delete next.rot;
          autoRotated = true;
        }
      }
    }

    const back = next.back || 'N';
    const horizSpan = (back === 'N' || back === 'S') ? Number(next.w) : Number(next.d);
    const vertSpan = (back === 'N' || back === 'S') ? Number(next.d) : Number(next.w);
    const hx = horizSpan / 2, hy = vertSpan / 2;

    // Priority-tiered snapping: Tier 0 (flush wall/solid) beats Tier 1 (ergo/center/furniture align)
    let bestDx = null, bestDxScore = Infinity, guideX = null;
    let bestDy = null, bestDyScore = Infinity, guideY = null;

    const trySnapX = (tx, maxR, tier, guide) => {
      const d = Math.abs(tx - next.at[0]);
      if (d > maxR) return;
      const score = tier * 1000 + d;
      if (score < bestDxScore) {
        bestDxScore = score;
        bestDx = tx - next.at[0];
        guideX = guide;
      }
    };
    const trySnapY = (ty, maxR, tier, guide) => {
      const d = Math.abs(ty - next.at[1]);
      if (d > maxR) return;
      const score = tier * 1000 + d;
      if (score < bestDyScore) {
        bestDyScore = score;
        bestDy = ty - next.at[1];
        guideY = guide;
      }
    };

    const { hWalls, vWalls } = collectWallSnapPlanes(zone, plan);

    for (const w of hWalls) {
      if (next.at[0] < w.minX - hx - 120 || next.at[0] > w.maxX + hx + 120) continue;
      // 1. Flush inner wall snap (Tier 0 — strongest magnetic lock!)
      const targetY = w.ny < 0 ? w.y - hy - wallGap : w.y + hy + wallGap;
      trySnapY(targetY, wallSnapRadius, 0, {
        x1: w.minX, y1: w.y, x2: w.maxX, y2: w.y, kind: 'wall', label: autoRotated ? '贴墙转向' : '贴墙吸附',
      });
      // Also snap if item's opposite side approaches an interior wall face
      const altY = w.ny < 0 ? w.y + hy + wallGap : w.y - hy - wallGap;
      if (w.isSolid) {
        trySnapY(altY, 160, 0, { x1: w.minX, y1: w.y, x2: w.maxX, y2: w.y, kind: 'wall', label: '贴柱/烟道' });
      }
      // 2. Ergonomic side-wall clearance snap (Tier 1)
      if (!w.isSolid && ergoSideGap > 0 && (back === 'E' || back === 'W') && !autoOrient) {
        const ergoY = w.ny < 0 ? w.y - hy - ergoSideGap : w.y + hy + ergoSideGap;
        trySnapY(ergoY, 110, 1, {
          x1: next.at[0], y1: w.y, x2: next.at[0], y2: ergoY + (w.ny < 0 ? hy : -hy),
          kind: 'ergo', label: `净空 ${ergoSideGap}mm`,
        });
      }
      // 3. Wall midpoint centering snap along X (Tier 1)
      if (!w.isSolid && !autoOrient && w.maxX - w.minX >= horizSpan + 160) {
        const wallMidX = (w.minX + w.maxX) / 2;
        trySnapX(wallMidX, 90, 1, {
          x1: wallMidX, y1: w.y, x2: wallMidX, y2: next.at[1],
          kind: 'center', label: '墙中线',
        });
      }
    }

    for (const w of vWalls) {
      if (next.at[1] < w.minY - hy - 120 || next.at[1] > w.maxY + hy + 120) continue;
      // 1. Flush inner wall snap (Tier 0)
      const targetX = w.nx < 0 ? w.x - hx - wallGap : w.x + hx + wallGap;
      trySnapX(targetX, wallSnapRadius, 0, {
        x1: w.x, y1: w.minY, x2: w.x, y2: w.maxY, kind: 'wall', label: autoRotated ? '贴墙转向' : '贴墙吸附',
      });
      const altX = w.nx < 0 ? w.x + hx + wallGap : w.x - hx - wallGap;
      if (w.isSolid) {
        trySnapX(altX, 160, 0, { x1: w.x, y1: w.minY, x2: w.x, y2: w.maxY, kind: 'wall', label: '贴柱/烟道' });
      }
      // 2. Ergonomic side-wall clearance snap (Tier 1)
      if (!w.isSolid && ergoSideGap > 0 && (back === 'N' || back === 'S') && !autoOrient) {
        const ergoX = w.nx < 0 ? w.x - hx - ergoSideGap : w.x + hx + ergoSideGap;
        trySnapX(ergoX, 110, 1, {
          x1: w.x, y1: next.at[1], x2: ergoX + (w.nx < 0 ? hx : -hx), y2: next.at[1],
          kind: 'ergo', label: `净空 ${ergoSideGap}mm`,
        });
      }
      // 3. Wall midpoint centering snap along Y (Tier 1)
      if (!w.isSolid && !autoOrient && w.maxY - w.minY >= vertSpan + 160) {
        const wallMidY = (w.minY + w.maxY) / 2;
        trySnapY(wallMidY, 90, 1, {
          x1: w.x, y1: wallMidY, x2: next.at[0], y2: wallMidY,
          kind: 'center', label: '墙中线',
        });
      }
    }

    // Align with nearby furniture edges, centerlines & companion ergonomic spacing (Tier 1)
    if (Array.isArray(allItems) && !autoOrient) {
      const alignRadius = 95;
      allItems.forEach((other, idx) => {
        if (idx === ignoreIndex || !other || !pointOK(other.at)) return;
        if (dist(other.at, next.at) > 5200) return;
        const ob = other.back || 'N';
        const ohx = ((ob === 'N' || ob === 'S') ? Number(other.w) : Number(other.d)) / 2;
        const ohy = ((ob === 'N' || ob === 'S') ? Number(other.d) : Number(other.w)) / 2;
        const yMin = Math.min(other.at[1] - ohy, next.at[1] - hy) - 350;
        const yMax = Math.max(other.at[1] + ohy, next.at[1] + hy) + 350;
        const xMin = Math.min(other.at[0] - ohx, next.at[0] - hx) - 350;
        const xMax = Math.max(other.at[0] + ohx, next.at[0] + hx) + 350;

        trySnapX(other.at[0], alignRadius, 1, { x1: other.at[0], y1: yMin, x2: other.at[0], y2: yMax, kind: 'center', label: '居中对齐' });
        trySnapY(other.at[1], alignRadius, 1, { x1: xMin, y1: other.at[1], x2: xMax, y2: other.at[1], kind: 'center', label: '居中对齐' });

        const sideGap = (next.type === 'nightstand' || other.type === 'nightstand') ? 25 : 0;
        const candX = [
          [other.at[0] - ohx + hx, other.at[0] - ohx, 'align'],
          [other.at[0] + ohx - hx, other.at[0] + ohx, 'align'],
          [other.at[0] + ohx + hx + sideGap, other.at[0] + ohx, 'align'],
          [other.at[0] - ohx - hx - sideGap, other.at[0] - ohx, 'align'],
        ];
        for (const [tx, gx, kind] of candX) {
          trySnapX(tx, alignRadius, 1, { x1: gx, y1: yMin, x2: gx, y2: yMax, kind });
        }
        const candY = [
          [other.at[1] - ohy + hy, other.at[1] - ohy, 'align'],
          [other.at[1] + ohy - hy, other.at[1] + ohy, 'align'],
          [other.at[1] + ohy + hy + sideGap, other.at[1] + ohy, 'align'],
          [other.at[1] - ohy - hy - sideGap, other.at[1] - ohy, 'align'],
        ];
        for (const [ty, gy, kind] of candY) {
          trySnapY(ty, alignRadius, 1, { x1: xMin, y1: gy, x2: xMax, y2: gy, kind });
        }

        if ((next.type === 'coffee table' && (other.type === 'sofa' || other.type === 'sofa (L / with table)')) ||
            (other.type === 'coffee table' && (next.type === 'sofa' || next.type === 'sofa (L / with table)'))) {
          const gap = 450;
          if (ob === 'N' || ob === 'S') {
            const sign = ob === 'N' ? -1 : 1;
            const ty = other.at[1] + sign * (ohy + hy + gap);
            trySnapY(ty, 130, 1, { x1: other.at[0], y1: other.at[1] + sign * ohy, x2: other.at[0], y2: ty - sign * hy, kind: 'ergo', label: '茶几距 450mm' });
          } else {
            const sign = ob === 'E' ? -1 : 1;
            const tx = other.at[0] + sign * (ohx + hx + gap);
            trySnapX(tx, 130, 1, { x1: other.at[0] + sign * ohx, y1: other.at[1], x2: tx - sign * hx, y2: other.at[1], kind: 'ergo', label: '茶几距 450mm' });
          }
        }
      });
    }

    const snappedX = bestDx !== null;
    const snappedY = bestDy !== null;
    if (snappedX) {
      next.at[0] = Math.round(next.at[0] + bestDx);
      if (guideX) guides.push(guideX);
    } else {
      next.at[0] = Math.round(next.at[0] / 10) * 10;
    }
    if (snappedY) {
      next.at[1] = Math.round(next.at[1] + bestDy);
      if (guideY) guides.push(guideY);
    } else {
      next.at[1] = Math.round(next.at[1] / 10) * 10;
    }
    return { item: next, guides, snappedX, snappedY, autoRotated };
  }

  // --- Interactive edge drag-to-resize with wall/corner/neighbor snapping (opposite edge stays locked!) ---
  function resizeItemEdge(origItem, edgeSide, pointerPt, plan, allItems, ignoreIndex, opts = {}) {
    if (!origItem || !pointOK(origItem.at) || !pointOK(pointerPt)) return { item: origItem, guides: [] };
    const [minW, maxW, minD, maxD] = RESIZE_BOUNDS[origItem.type] || [300, 4800, 280, 2400];
    const rad = (itemCadAngleDeg(origItem) * Math.PI) / 180;
    const cos = Math.cos(rad), sin = Math.sin(rad);
    // Local unit vectors in world CAD coords: local +X (right), local +Y (back)
    const rx = cos, ry = sin;
    const bx = -sin, by = cos;
    const [cx, cy] = origItem.at;
    const w0 = Number(origItem.w), d0 = Number(origItem.d);

    // Express pointer in item's local frame
    const dxW = pointerPt[0] - cx, dyW = pointerPt[1] - cy;
    const lx = dxW * rx + dyW * ry;
    const ly = dxW * bx + dyW * by;

    // Outward normal of the dragged edge in world coords & signed local coordinate of dragged edge
    let isWidth = (edgeSide === 'left' || edgeSide === 'right');
    let sign = (edgeSide === 'right' || edgeSide === 'back') ? 1 : -1;
    let rawSize = isWidth ? (w0 / 2 + sign * lx) : (d0 / 2 + sign * ly);
    const lo = isWidth ? minW : minD;
    const hi = isWidth ? maxW : maxD;
    let newSize = Math.max(lo, Math.min(hi, rawSize));

    // Snap the moving edge to room walls, columns/flues, and adjacent furniture edges!
    const guides = [];
    const snapOn = opts.enabled !== false;
    const zone = opts.zone || findZoneForPoint(plan, origItem.at);
    const ex = isWidth ? sign * rx : sign * bx; // unit outward direction of dragged edge in world coords
    const ey = isWidth ? sign * ry : sign * by;

    let snapped = false;
    if (snapOn && plan && zone) {
      const { hWalls, vWalls } = collectWallSnapPlanes(zone, plan);
      // Anchor edge position (opposite of dragged edge) in world coords
      const half0 = (isWidth ? w0 : d0) / 2;
      const anchorX = cx - ex * half0;
      const anchorY = cy - ey * half0;
      const curEdgeX = anchorX + ex * newSize;
      const curEdgeY = anchorY + ey * newSize;

      let bestDist = 180, bestSize = null, bestGuide = null;
      if (Math.abs(ex) > 0.85) {
        // Dragged edge moves horizontally along X
        for (const w of vWalls) {
          if (cy < w.minY - 400 || cy > w.maxY + 400) continue;
          const d = Math.abs(w.x - curEdgeX);
          const candSize = (w.x - anchorX) * ex;
          if (d < bestDist && candSize >= lo && candSize <= hi) {
            bestDist = d; bestSize = candSize;
            bestGuide = { x1: w.x, y1: w.minY, x2: w.x, y2: w.maxY, kind: 'wall', label: '贴墙拉伸' };
          }
        }
        // Adjacent furniture vertical edges
        if (Array.isArray(allItems)) {
          allItems.forEach((other, idx) => {
            if (idx === ignoreIndex || !other || !pointOK(other.at)) return;
            const oc = itemCorners(other); if (!oc) return;
            const ob = ringBBox(oc);
            if (cy < ob.minY - 300 || cy > ob.maxY + 300) return;
            for (const tx of [ob.minX, ob.maxX]) {
              const d = Math.abs(tx - curEdgeX);
              const candSize = (tx - anchorX) * ex;
              if (d < Math.min(110, bestDist) && candSize >= lo && candSize <= hi) {
                bestDist = d; bestSize = candSize;
                bestGuide = { x1: tx, y1: Math.min(cy, ob.minY) - 200, x2: tx, y2: Math.max(cy, ob.maxY) + 200, kind: 'align', label: '齐边' };
              }
            }
          });
        }
      } else if (Math.abs(ey) > 0.85) {
        // Dragged edge moves vertically along Y
        for (const w of hWalls) {
          if (cx < w.minX - 400 || cx > w.maxX + 400) continue;
          const d = Math.abs(w.y - curEdgeY);
          const candSize = (w.y - anchorY) * ey;
          if (d < bestDist && candSize >= lo && candSize <= hi) {
            bestDist = d; bestSize = candSize;
            bestGuide = { x1: w.minX, y1: w.y, x2: w.maxX, y2: w.y, kind: 'wall', label: '贴墙拉伸' };
          }
        }
        if (Array.isArray(allItems)) {
          allItems.forEach((other, idx) => {
            if (idx === ignoreIndex || !other || !pointOK(other.at)) return;
            const oc = itemCorners(other); if (!oc) return;
            const ob = ringBBox(oc);
            if (cx < ob.minX - 300 || cx > ob.maxX + 300) return;
            for (const ty of [ob.minY, ob.maxY]) {
              const d = Math.abs(ty - curEdgeY);
              const candSize = (ty - anchorY) * ey;
              if (d < Math.min(110, bestDist) && candSize >= lo && candSize <= hi) {
                bestDist = d; bestSize = candSize;
                bestGuide = { x1: Math.min(cx, ob.minX) - 200, y1: ty, x2: Math.max(cx, ob.maxX) + 200, y2: ty, kind: 'align', label: '齐边' };
              }
            }
          });
        }
      }
      if (bestSize !== null) {
        newSize = Math.round(bestSize);
        snapped = true;
        if (bestGuide) guides.push(bestGuide);
      }
    }

    if (!snapped) {
      const step = opts.coarse ? 50 : 10;
      newSize = Math.max(lo, Math.min(hi, Math.round(newSize / step) * step));
    }

    const delta = newSize - (isWidth ? w0 : d0);
    const nextAt = [Math.round(cx + ex * delta * 0.5), Math.round(cy + ey * delta * 0.5)];
    const nextItem = {
      ...origItem,
      w: isWidth ? newSize : w0,
      d: isWidth ? d0 : newSize,
      at: nextAt,
    };
    return { item: nextItem, guides };
  }

  // --- Live 4-direction millimeter distance measurement to nearest walls / adjacent furniture ---
  function measureDistances(item, plan, allItems, ignoreIndex) {
    if (!item || !plan || !pointOK(item.at)) return [];
    const zone = findZoneForPoint(plan, item.at);
    if (!zone) return [];
    const corners = itemCorners(item);
    if (!corners) return [];
    const bb = ringBBox(corners);
    const cx = bb.cx, cy = bb.cy;

    const best = {
      N: { d: Infinity, pt: null, target: 'wall' },
      S: { d: Infinity, pt: null, target: 'wall' },
      E: { d: Infinity, pt: null, target: 'wall' },
      W: { d: Infinity, pt: null, target: 'wall' },
    };

    // Raycast against room polygon exterior edges
    // (where the room is open to the next one the distance goes on to the wall behind)
    const pts = zone.points, faces = zone.openTo?.length ? [zone, ...zone.openTo].flatMap(z => wallsOf(z).map(e => [e.a, e.b]))
      : pts.map((a, i) => [a, pts[(i + 1) % pts.length]]);
    for (const [a, b] of faces) {
      const [x1, y1] = a, [x2, y2] = b;
      // Vertical rays at x = cx (hit segments spanning cx)
      if ((x1 <= cx && x2 >= cx) || (x2 <= cx && x1 >= cx)) {
        if (Math.abs(x2 - x1) > 1e-3) {
          const yHit = y1 + ((cx - x1) / (x2 - x1)) * (y2 - y1);
          if (yHit >= bb.maxY - 5 && yHit - bb.maxY < best.N.d) {
            best.N = { d: yHit - bb.maxY, pt: [cx, yHit], target: 'wall' };
          }
          if (yHit <= bb.minY + 5 && bb.minY - yHit < best.S.d) {
            best.S = { d: bb.minY - yHit, pt: [cx, yHit], target: 'wall' };
          }
        }
      }
      // Horizontal rays at y = cy (hit segments spanning cy)
      if ((y1 <= cy && y2 >= cy) || (y2 <= cy && y1 >= cy)) {
        if (Math.abs(y2 - y1) > 1e-3) {
          const xHit = x1 + ((cy - y1) / (y2 - y1)) * (x2 - x1);
          if (xHit >= bb.maxX - 5 && xHit - bb.maxX < best.E.d) {
            best.E = { d: xHit - bb.maxX, pt: [xHit, cy], target: 'wall' };
          }
          if (xHit <= bb.minX + 5 && bb.minX - xHit < best.W.d) {
            best.W = { d: bb.minX - xHit, pt: [xHit, cy], target: 'wall' };
          }
        }
      }
    }

    // Also measure distance to other furniture in the same room
    if (Array.isArray(allItems)) {
      allItems.forEach((other, idx) => {
        if (idx === ignoreIndex || !other || !pointOK(other.at)) return;
        if (BUILTIN_ITEMS.has(other.type) || BUILTIN_ITEMS.has(item.type)) return;
        const oc = itemCorners(other);
        if (!oc) return;
        const ob = ringBBox(oc);
        if (ob.minX < bb.maxX - 20 && ob.maxX > bb.minX + 20) {
          if (ob.minY >= bb.maxY - 10 && ob.minY - bb.maxY < best.N.d) {
            best.N = { d: ob.minY - bb.maxY, pt: [cx, ob.minY], target: 'item' };
          }
          if (ob.maxY <= bb.minY + 10 && bb.minY - ob.maxY < best.S.d) {
            best.S = { d: bb.minY - ob.maxY, pt: [cx, ob.maxY], target: 'item' };
          }
        }
        if (ob.minY < bb.maxY - 20 && ob.maxY > bb.minY + 20) {
          if (ob.minX >= bb.maxX - 10 && ob.minX - bb.maxX < best.E.d) {
            best.E = { d: ob.minX - bb.maxX, pt: [ob.minX, cy], target: 'item' };
          }
          if (ob.maxX <= bb.minX + 10 && bb.minX - ob.maxX < best.W.d) {
            best.W = { d: bb.minX - ob.maxX, pt: [ob.maxX, cy], target: 'item' };
          }
        }
      });
    }

    const dims = [];
    const origins = {
      N: [cx, bb.maxY],
      S: [cx, bb.minY],
      E: [bb.maxX, cy],
      W: [bb.minX, cy],
    };
    for (const dir of ['N', 'S', 'E', 'W']) {
      const hit = best[dir];
      if (!hit.pt || !Number.isFinite(hit.d) || hit.d > 6500) continue;
      const distMm = Math.max(0, Math.round(hit.d));
      if (distMm < 65) continue; // skip flush walls / tight nightstand seams to keep dim labels uncluttered
      dims.push({
        dir,
        x1: origins[dir][0],
        y1: origins[dir][1],
        x2: hit.pt[0],
        y2: hit.pt[1],
        distMm,
        target: hit.target,
      });
    }
    return dims;
  }

  // --- Center item neatly on the wall it currently backs against ---
  function centerOnNearestWall(item, plan) {
    if (!item || !plan || !pointOK(item.at)) return item;
    const zone = findZoneForPoint(plan, item.at);
    if (!wallsOf(zone).length) return item;
    const back = item.back || 'N';
    let bestEdge = null, bestD = Infinity;
    for (const e of wallsOf(zone)) {
      if (e.back !== back) continue;
      const p = segProject(item.at, e.a, e.b);
      if (p.d < bestD) { bestD = p.d; bestEdge = e; }
    }
    if (!bestEdge) {
      for (const e of wallsOf(zone)) {
        const p = segProject(item.at, e.a, e.b);
        if (p.d < bestD) { bestD = p.d; bestEdge = e; }
      }
    }
    if (!bestEdge) return item;
    const next = { ...item, at: [...item.at] };
    if (bestEdge.axis === 'H') {
      next.at[0] = Math.round((bestEdge.a[0] + bestEdge.b[0]) / 2);
    } else if (bestEdge.axis === 'V') {
      next.at[1] = Math.round((bestEdge.a[1] + bestEdge.b[1]) / 2);
    }
    return next;
  }

  // --- Doors ---
  function suggestDoorForOpening(op, zone) {
    // Chinese residential security entry doors (`入户门`) swing outward and carry explicit label
    if (op.isEntry) {
      let openDir = 'N';
      if (op.horiz) {
        const testN = [op.mid[0], op.mid[1] + 450];
        const testS = [op.mid[0], op.mid[1] - 450];
        openDir = !pointInZone(testN, zone) ? 'N' : (!pointInZone(testS, zone) ? 'S' : (zone.center[1] >= op.mid[1] ? 'S' : 'N'));
      } else {
        const testE = [op.mid[0] + 450, op.mid[1]];
        const testW = [op.mid[0] - 450, op.mid[1]];
        openDir = !pointInZone(testE, zone) ? 'E' : (!pointInZone(testW, zone) ? 'W' : (zone.center[0] >= op.mid[0] ? 'W' : 'E'));
      }
      let hinge = op.horiz ? 'W' : 'S';
      if (op.horiz) {
        hinge = Math.abs(op.mid[0] - zone.bbox.minX) <= Math.abs(zone.bbox.maxX - op.mid[0]) ? 'W' : 'E';
      } else {
        hinge = Math.abs(op.mid[1] - zone.bbox.minY) <= Math.abs(zone.bbox.maxY - op.mid[1]) ? 'S' : 'N';
      }
      return {
        at: [Math.round(op.mid[0]), Math.round(op.mid[1])],
        type: 'swing',
        hinge,
        open: openDir,
        width: Math.min(1150, Math.max(820, op.width)),
        label: '入户门',
      };
    }
    const isSlide = op.width >= 1350 || zone.category === 'kitchen' || zone.category === 'balcony';
    if (isSlide) {
      return {
        at: [Math.round(op.mid[0]), Math.round(op.mid[1])],
        type: 'slide',
        hinge: op.horiz ? 'W' : 'S',
        width: op.width,
      };
    }
    // Swing inward into the room
    let openDir = 'N';
    if (op.horiz) {
      const testN = [op.mid[0], op.mid[1] + 450];
      const testS = [op.mid[0], op.mid[1] - 450];
      openDir = pointInZone(testN, zone) ? 'N' : (pointInZone(testS, zone) ? 'S' : (zone.center[1] >= op.mid[1] ? 'N' : 'S'));
    } else {
      const testE = [op.mid[0] + 450, op.mid[1]];
      const testW = [op.mid[0] - 450, op.mid[1]];
      openDir = pointInZone(testE, zone) ? 'E' : (pointInZone(testW, zone) ? 'W' : (zone.center[0] >= op.mid[0] ? 'E' : 'W'));
    }
    // Put hinge on the side closer to the nearest wall corner so door swings neatly against wall
    let hinge = op.horiz ? 'W' : 'S';
    if (op.horiz) {
      hinge = Math.abs(op.mid[0] - zone.bbox.minX) <= Math.abs(zone.bbox.maxX - op.mid[0]) ? 'W' : 'E';
    } else {
      hinge = Math.abs(op.mid[1] - zone.bbox.minY) <= Math.abs(zone.bbox.maxY - op.mid[1]) ? 'S' : 'N';
    }
    return {
      at: [Math.round(op.mid[0]), Math.round(op.mid[1])],
      type: 'swing',
      hinge,
      open: openDir,
      width: Math.min(1000, Math.max(700, op.width)),
    };
  }

  /** Doors for the openings of a room that have none yet; those of other rooms and the ones the user set stay. */
  function suggestDoors(zone, doors = []) {
    const wanted = op => !op.freeEnd && !doors.some(d => pointOK(d.at) && dist(d.at, op.mid) < 480)
      && (!op.inferred || inGroup(zone.category, 'private') || ['kitchen', 'balcony'].includes(zone.category));
    return zone.openings.filter(wanted).map(op => suggestDoorForOpening(op, zone));
  }

  /** One room as Citron is asked about it. */
  function zoneRequest(z, plan) {
    const b = z.bbox || { minX: -1e9, maxX: 1e9, minY: -1e9, maxY: 1e9 };
    const zoneWindows = [];
    for (const ws of (plan?.windowSegs || [])) {
      if (!ws || ws.length < 2) continue;
      const [a, e] = ws;
      const mx = (a[0] + e[0]) / 2, my = (a[1] + e[1]) / 2;
      if (mx < b.minX - 420 || mx > b.maxX + 420 || my < b.minY - 420 || my > b.maxY + 420) continue;
      zoneWindows.push({ a, b: e });
    }
    return {
      name: z.name,
      category: z.category,
      area: z.area,
      squat: Boolean(z.squat),
      points: z.points,
      holes: z.holes || [],
      edges: (z.edges || []).map(e => ({
        a: e.a,
        b: e.b,
        len: e.len,
        inward: (Number.isFinite(e.nx) && Number.isFinite(e.ny)) ? [e.nx, e.ny] : (e.inward || null),
        back: e.back,
        hasWindow: Boolean(e.hasWindow),
        winCover: Number(e.winCover || 0),
        hasDoor: Boolean(e.hasOpening || e.hasDoor),
        isOpen: Boolean(e.isOpen),
        setBack: e.setBack || 0,
      })),
      openTo: (z.openTo || []).map(o => o.name),
      windows: zoneWindows,
      kitchenAnchor: z.kitchenAnchor || null,
      entryAnchor: z.entryAnchor || null,
      entryOpening: z.entryOpening ? {
        a: z.entryOpening.a,
        b: z.entryOpening.b,
        mid: z.entryOpening.mid,
        width: z.entryOpening.width,
        horiz: Boolean(z.entryOpening.horiz),
      } : null,
      openings: (z.openings || []).map(op => ({
        a: op.a, b: op.b, mid: op.mid, width: op.width, inferred: Boolean(op.inferred), isEntry: Boolean(op.isEntry),
      })),
    };
  }

  function recommendedFor(category) {
    return RECOMMENDED[category] || RECOMMENDED.other;
  }

  return {
    TYPE_LABELS,
    CLEARANCE_SPECS,
    ERGO_SIDE_SNAP_MM,
    RESIZE_BOUNDS,
    BACK_CYCLE,
    dist,
    segProject,
    pointOK,
    ringBBox,
    pointInZone,
    itemCorners,
    itemClearanceZones,
    doorZoneGeom,
    categoryLabel,
    recommendedFor,
    analyzePlan,
    findZoneForPoint,
    validate,
    snapItem,
    resizeItemEdge,
    measureDistances,
    centerOnNearestWall,
    suggestDoors,
    zoneRequest,
    isSquat,
    isOpenShower,
    showerDrain,
    tailoredPiece,
  };
})();
