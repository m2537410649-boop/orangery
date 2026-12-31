'use strict';

// Pure frontend real-time Ceiling, Lighting, Plumbing & Electrical (MEP) derivation and editing engine.
// Automatically derives:
//   1. Room ceilings (平顶 / 边吊 / 原顶)
//   2. Comprehensive behind-furniture power sockets & TV/desk network ports
//   3. Water outlets (left-hot / right-cold 150mm) + kitchen & bathroom cold/hot/drain pipe routes with auto labels
//   4. User-specified water sources (W-IN, WH-01, drain risers) and custom water pipe polylines
// Ready for immediate 2D CAD blueprint review and 智能建造系統 3D coordination & QTO.
const MepEngine = (() => {
  const BACK_ANGLES_DEG = { N: 0, E: -90, S: 180, W: 90 };

  const SYSTEM_META = {
    cold: { label: '冷水', color: 'var(--cold)', defaultZ: 500 },
    hot: { label: '热水', color: 'var(--hot)', defaultZ: 500 },
    drain: { label: '排水', color: 'var(--drain)', defaultZ: -120 },
    power: { label: '强电', color: 'var(--power)', defaultZ: 350 },
    data: { label: '弱电', color: 'var(--data)', defaultZ: 450 },
    lighting: { label: '照明', color: 'var(--light)', defaultZ: 2500 },
  };

  const CEILING_KINDS = {
    full: '平顶',
    band: '边吊',
    open: '原顶（无吊顶）',
  };

  const WATER_ROUTE_MODES = {
    ceiling: '全屋走顶（推荐）',
    'wet-ceiling': '厨卫走顶·干区走地',
    'custom-only': '自定义管路优先',
  };

  const QUICK_POINTS = [
    { key: 'coldhot', system: 'coldhot', asset: 'CW', role: 'outlet', z: 500, label: '冷热双口', use: '冷热给水双口' },
    { key: 'cold', system: 'cold', asset: 'CW', role: 'outlet', z: 500, label: '冷水口', use: '新增冷水口' },
    { key: 'hot', system: 'hot', asset: 'HW', role: 'outlet', z: 500, label: '热水口', use: '新增热水口' },
    { key: 'power350', system: 'power', asset: 'EL-02', role: 'outlet', z: 350, device_type: 'socket', label: '强电插座 350', use: '强电插座', shortTag: '插座' },
    { key: 'power1200', system: 'power', asset: 'EL-01', role: 'outlet', z: 1200, device_type: 'socket', label: '台面插座 1200', use: '台面防溅插座', shortTag: '台面插' },
    { key: 'data', system: 'data', asset: 'DT-01', role: 'outlet', z: 450, device_type: 'network', label: '弱电网线口', use: '千兆网线口', shortTag: '网线' },
    { key: 'light', system: 'lighting', asset: 'LT-01', role: 'outlet', z: 2500, device_type: 'ceiling_light', label: '主灯/吸顶灯', use: '主灯', shortTag: '主灯' },
    { key: 'downlight', system: 'lighting', asset: 'LT-01', role: 'outlet', z: 2500, device_type: 'downlight', label: '筒灯', use: '筒灯', shortTag: '筒灯' },
    { key: 'switch', system: 'lighting', asset: 'LT-01', role: 'outlet', z: 1300, device_type: 'switch', label: '墙面开关', use: '照明开关', shortTag: '开关' },
  ];

  const { dist, segProject } = LayoutEngine;

  function isWallMounted(term) {
    if (!term) return false;
    if (term.system === 'lighting') return term.role === 'source' || term.device_type === 'switch';
    return true;
  }

  // The room people cook in: the kitchen, or the living room a home without one has its open kitchen in
  function cookingZone(plan, items) {
    const stove = (items || []).find(it => it && it.type === 'stove' && LayoutEngine.pointOK(it.at));
    return plan.zones.find(z => z.category === 'kitchen') || (stove && LayoutEngine.findZoneForPoint(plan, stove.at)) || null;
  }

  function isWetZone(zone) {
    if (!zone) return false;
    return HomeRules.inGroup(zone.category, 'gusset');
  }

  function polyCentroid(pts) {
    if (!pts || !pts.length) return [0, 0];
    let sx = 0, sy = 0;
    for (const p of pts) { sx += p[0]; sy += p[1]; }
    return [Math.round(sx / pts.length), Math.round(sy / pts.length)];
  }

  // Project a candidate 2D point onto the nearest solid wall edge of `zone`
  function projectToZoneWall(pt, zone, opts = {}) {
    if (!zone || !zone.edges || !zone.edges.length) return null;
    const insetMm = opts.insetMm ?? 25;
    const avoidOpening = opts.avoidOpening !== false;
    let best = null, bestScore = Infinity;
    for (const e of zone.edges.filter(e => !e.isOpen || e.setBack)) {      // never onto a line that only divides two rooms
      if (e.len < 200) continue;
      if (opts.preferBack && e.back !== opts.preferBack && e.len < 380) continue;
      const p = segProject(pt, e.a, e.b), off = insetMm - (e.setBack || 0);  // a side pulled into the room: onto the wall behind it
      let sc = p.d + (e.setBack || 0);
      if (opts.preferBack && e.back === opts.preferBack) sc -= 280;
      if (avoidOpening && e.openings && e.openings.some(op => dist([p.x, p.y], op.mid) < op.width * 0.5 + 120)) {
        sc += 650;
      }
      if (opts.avoidWindow && e.hasWindow) sc += 320;
      if (sc < bestScore) {
        bestScore = sc;
        const margin = Math.min(110, e.len * 0.2);
        const along = Math.max(margin, Math.min(e.len - margin, p.t * e.len));
        const wx = e.a[0] + e.dx * along + e.nx * off;
        const wy = e.a[1] + e.dy * along + e.ny * off;
        best = {
          pt: [Math.round(wx), Math.round(wy)],
          wall_line: [
            [Math.round(e.a[0] + e.nx * off), Math.round(e.a[1] + e.ny * off)],
            [Math.round(e.b[0] + e.nx * off), Math.round(e.b[1] + e.ny * off)],
          ],
          facing: [Number(e.nx.toFixed(4)), Number(e.ny.toFixed(4))],
          edge: e,
          along,
          dist: p.d + (e.setBack || 0),
        };
      }
    }
    return best;
  }

  // Compute point along the back wall behind a furniture/fixture item (local -X = left when facing wall = HOT!)
  function itemBackPoint(item, lateralLocalMm = 0) {
    const deg = item.back in BACK_ANGLES_DEG ? BACK_ANGLES_DEG[item.back] : Number(item.rot || 0);
    const rad = (deg * Math.PI) / 180;
    const c = Math.cos(rad), s = Math.sin(rad);
    const lx = lateralLocalMm;
    const ly = Number(item.d) * 0.5;
    return [
      Math.round(item.at[0] + lx * c - ly * s),
      Math.round(item.at[1] + lx * s + ly * c),
    ];
  }

  /** A place on the wall that a piece of furniture stands in front of. */
  function insideItem(item, [x, y]) {
    const o = itemBackPoint(item, 0), u = itemBackPoint(item, 1000);
    const ux = (u[0] - o[0]) / 1000, uy = (u[1] - o[1]) / 1000;
    const along = (x - o[0]) * ux + (y - o[1]) * uy, across = Math.abs((x - o[0]) * uy - (y - o[1]) * ux);
    return Math.abs(along) < Number(item.w) * 0.5 && across < 250;
  }

  /** On which side of the fixture a place lies, seen facing its wall: 1 = local +X, -1 = local -X. */
  function sideOf(item, [x, y]) {
    const o = itemBackPoint(item, 0), u = itemBackPoint(item, 100);
    return (x - o[0]) * (u[0] - o[0]) + (y - o[1]) * (u[1] - o[1]) > 0 ? 1 : -1;
  }

  /** The window behind a point, if any: there only the wall below the sill can carry pipes and outlets. */
  function windowBehind(plan, pt) {
    return (plan.windowSegs || []).find(([a, b]) => segProject(pt, a, b).d < 260) || null;
  }

  /** Where a wall-hung water heater can really hang: on solid wall near the window (its flue goes out there), clear of the
   *  window itself, the stove, the fridge and tall cabinets, with room for its socket beside it. */
  function heaterPlace(plan, zone, items, seed) {
    const tall = items.filter(it => it.type === 'fridge' || it.tall), stove = items.find(it => it.type === 'stove');
    let best = null;
    for (const e of zone.edges || []) {
      if (e.isOpen || e.len < 700) continue;
      const at = along => [e.a[0] + e.dx * along, e.a[1] + e.dy * along];
      for (let along = 360; along <= e.len - 220; along += 60) {                   // the socket stands 280 on one side
        const spots = [-300, -180, 0, 180].map(k => at(along + k));
        if (spots.some(p => windowBehind(plan, p) || (zone.openings || []).some(op => segProject(p, op.a, op.b).d < 200))) continue;
        const p = at(along);
        if (tall.some(it => pointToPolyClearance([p[0] + e.nx * 90, p[1] + e.ny * 90], LayoutEngine.itemCorners(it)) < 230)) continue;
        if (stove && dist(p, itemBackPoint(stove, 0)) < (Number(stove.w) || 750) / 2 + 330) continue;
        // the flue goes straight out through an outer wall; from an inner one it would have to cross the room
        const inner = [150, 250, 350].some(k => { const z = LayoutEngine.findZoneForPoint(plan, [p[0] - e.nx * k, p[1] - e.ny * k]); return z && z !== zone && z.category !== 'balcony'; });
        const cost = dist(p, seed) + (inner ? 1800 : 0);
        if (!best || cost < best.cost) best = { cost, along, edge: e };
      }
    }
    if (!best) return null;
    const { edge: e, along } = best, inset = 35;
    return {
      edge: e, along, pt: [Math.round(e.a[0] + e.dx * along + e.nx * inset), Math.round(e.a[1] + e.dy * along + e.ny * inset)],
      facing: [Number(e.nx.toFixed(4)), Number(e.ny.toFixed(4))],
      wall_line: [e.a, e.b].map(q => [Math.round(q[0] + e.nx * inset), Math.round(q[1] + e.ny * inset)]),
    };
  }

  const usualCeilings = (plan, hvac) => plan.zones.map(z => ({ name: z.name, ...HomeRules.usualCeiling(z.category, hvac) }));

  /** The height a ceiling gets when a room that had none is given one. */
  function usualLevel(plan, name, spec) {
    const usual = HomeRules.usualCeiling(plan?.zones.find(z => z.name === name)?.category || 'other', spec.hvac).levelM;
    return Math.min(usual ?? HomeRules.usualCeiling('other').levelM, Math.round((slabOf(spec) - 0.25) * 100) / 100);
  }

  function powerAssetForZone(zone) {
    if (!zone) return 'EL-02';
    if (HomeRules.inGroup(zone.category, 'wet')) return 'EL-01';
    if (HomeRules.inGroup(zone.category, 'public')) return 'EL-02';
    return 'EL-03';
  }

  // --- Drainage Risers (立管) Derivation for Kitchen & Bathrooms ---
  function pointToPolyClearance(pt, poly) {
    if (!poly || poly.length < 3) return Infinity;
    let minD = Infinity;
    for (let i = 0; i < poly.length; i++) {
      const a = poly[i], b = poly[(i + 1) % poly.length];
      minD = Math.min(minD, segProject(pt, a, b).d);
    }
    return FeatureGeometry.inRing(pt, poly) ? -minD : minD;
  }

  function pickClearRiserPoint(zone, zoneItems, anchor, riserRadMm, plan) {
    const furnPolys = (zoneItems || []).map(it => LayoutEngine.itemCorners(it)).filter(Boolean);
    const minClear = riserRadMm + 30;
    const seed = anchor ? itemBackPoint(anchor, 0) : zone.center;
    const cands = [];
    // a fixture under a window gets its water beside the window: that bit of wall stays free of the stack
    const beside = (zoneItems || []).filter(it => ['toilet', 'basin', 'shower', 'bathtub', 'sink', 'washing machine'].includes(it.type)).map(it => {
      const back = itemBackPoint(it, 0), win = windowBehind(plan, back);
      return win ? (dist(back, win[0]) < dist(back, win[1]) ? win[0] : win[1]) : null;
    }).filter(Boolean);

    const addCand = (pt, bonus = 0) => {
      if (!pt || !Number.isFinite(pt[0]) || !Number.isFinite(pt[1])) return;
      const p = [Math.round(pt[0]), Math.round(pt[1])];
      if (!LayoutEngine.pointInZone(p, zone)) return;
      // Avoid doorway openings
      const nearOpen = (zone.openings || []).some(op => segProject(p, op.a, op.b).d < 220);
      if (nearOpen) return;
      let clr = Infinity;
      for (const poly of furnPolys) clr = Math.min(clr, pointToPolyClearance(p, poly));
      if (beside.some(end => dist(p, end) < 380)) bonus -= 900;
      cands.push({ p, clr, dSeed: dist(p, seed), bonus });
    };

    // 1. All room corners tucked cleanly into the wall corner (like real architectural 包管立管)
    const edges = zone.edges || [];
    for (let i = 0; i < edges.length; i++) {
      const e1 = edges[i];
      const e2 = edges[(i + 1) % edges.length];
      if (e1.isOpen || e2.isOpen) continue;
      const vx = e1.b[0], vy = e1.b[1];
      const inset = Math.max(95, riserRadMm + 45);
      // Try bisector + individual inward edge offsets
      addCand([vx + (e1.nx + e2.nx) * inset, vy + (e1.ny + e2.ny) * inset], 320);
      addCand([vx - e1.dx * inset + e1.nx * inset, vy - e1.dy * inset + e1.ny * inset], 260);
      addCand([vx + e2.dx * inset + e2.nx * inset, vy + e2.dy * inset + e2.ny * inset], 260);
    }

    // 2. Left/right flanks immediately outside the wet anchor furniture along its wall
    if (anchor) {
      const flankOff = (anchor.w || 600) * 0.5 + riserRadMm + 65;
      for (const side of [-flankOff, flankOff, -flankOff - 140, flankOff + 140]) {
        const fp = itemBackPoint(anchor, side);
        const proj = projectToZoneWall(fp, zone, { avoidOpening: true, insetMm: Math.max(90, riserRadMm + 35) });
        if (proj) addCand(proj.pt, 180);
      }
    }

    // 3. Dense wall-edge samples around the room perimeter as fallback
    for (const e of edges) {
      if (e.hasOpening || e.isOpen || e.len < 240) continue;
      const steps = Math.max(2, Math.min(10, Math.floor(e.len / 280)));
      const inset = Math.max(90, riserRadMm + 35);
      for (let k = 0; k <= steps; k++) {
        const t = (k / steps) * (e.len - 180) + 90;
        addCand([e.a[0] + e.dx * t + e.nx * inset, e.a[1] + e.dy * t + e.ny * inset], k === 0 || k === steps ? 140 : 0);
      }
    }

    if (!cands.length) {
      const proj = projectToZoneWall(seed, zone, { avoidOpening: true, insetMm: 105 });
      return proj ? proj.pt : [Math.round(zone.center[0]), Math.round(zone.center[1])];
    }

    const clearCands = cands.filter(c => c.clr >= minClear);
    if (clearCands.length) {
      clearCands.sort((a, b) => (a.dSeed - a.bonus) - (b.dSeed - b.bonus));
      return clearCands[0].p;
    }
    // If room is extremely packed, pick maximum clearance first, then closest to wet fixture
    cands.sort((a, b) => (b.clr - a.clr) || (a.dSeed - b.dSeed));
    return cands[0].p;
  }

  function deriveDrainRisers(plan, items) {
    const risers = [];
    const pipeSolids = (plan?.solids || []).filter(s => s.kind === 'pipe' && s.points?.length >= 3);
    const itemList = Array.isArray(items) ? items : [];
    let seq = 0;

    for (const z of plan?.zones || []) {
      const zoneItems = itemList.filter(it => it && LayoutEngine.pointOK(it.at) && LayoutEngine.findZoneForPoint(plan, it.at)?.name === z.name);
      const hasDrainFixture = zoneItems.some(it => ['sink', 'toilet', 'basin', 'shower', 'bathtub', 'washing machine'].includes(it.type));
      if (!isWetZone(z) && !hasDrainFixture) continue;

      // Prefer an actual recognized `pipe` solid inside or immediately bordering this zone
      let bestPipe = null, bestD = Infinity;
      for (const ps of pipeSolids) {
        const c = polyCentroid(ps.points);
        const inside = LayoutEngine.pointInZone(c, z);
        let d = inside ? 0 : Infinity;
        if (!inside) {
          for (const e of z.edges || []) {
            d = Math.min(d, segProject(c, e.a, e.b).d);
          }
        }
        if (d < 420 && d < bestD) {
          bestD = d;
          bestPipe = c;
        }
      }

      seq++;
      if (bestPipe) {
        const proj = projectToZoneWall(bestPipe, z, { avoidOpening: false, insetMm: 95 });
        const pt = LayoutEngine.pointInZone(bestPipe, z) ? bestPipe : (proj ? proj.pt : bestPipe);
        risers.push({
          id: `ST-${String(seq).padStart(2, '0')}`,
          room: z.name,
          p: [Math.round(pt[0]), Math.round(pt[1])],
          dn: z.category === 'bathroom' ? 'DN110' : 'DN75',
          fromDrawing: true,
          use: `${z.name}·排水立管`,
        });
      } else {
        // Infer unobstructed wet wall-corner riser outside all furniture footprints (包管立管位)
        const anchor = zoneItems.find(it => it.type === 'toilet')
          || zoneItems.find(it => it.type === 'sink')
          || zoneItems.find(it => it.type === 'basin')
          || zoneItems.find(it => it.type === 'washing machine');
        const dnStr = z.category === 'bathroom' ? 'DN110' : 'DN75';
        const radMm = dnStr === 'DN110' ? 55 : 38;
        const pt = pickClearRiserPoint(z, zoneItems, anchor, radMm, plan);
        risers.push({
          id: `ST-${String(seq).padStart(2, '0')}`,
          room: z.name,
          p: [Math.round(pt[0]), Math.round(pt[1])],
          dn: dnStr,
          fromDrawing: false,
          use: `${z.name}·排水立管（待核）`,
        });
      }
    }
    return risers;
  }

  // --- Lightweight Orthogonal Room-to-Room & Intra-Room 2D Pipe Router ---
  function cleanPolyline(pts) {
    const out = [];
    for (const raw of pts || []) {
      if (!Array.isArray(raw) || raw.length < 2) continue;
      const p = [Math.round(raw[0]), Math.round(raw[1])];
      if (!out.length || dist(out[out.length - 1], p) >= 15) {
        out.push(p);
      }
    }
    // Collapse collinear middle points
    const simp = [];
    for (let i = 0; i < out.length; i++) {
      if (i > 0 && i < out.length - 1) {
        const a = simp[simp.length - 1], b = out[i], c = out[i + 1];
        const cross = Math.abs((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]));
        const len = dist(a, b) * dist(b, c);
        if (len > 1 && cross / len < 0.02) continue;
      }
      simp.push(out[i]);
    }
    return simp;
  }

  function orthoConnect(a, b, preferXFirst = true) {
    const ax = Math.round(a[0]), ay = Math.round(a[1]);
    const bx = Math.round(b[0]), by = Math.round(b[1]);
    if (Math.abs(ax - bx) < 25 || Math.abs(ay - by) < 25) return [[ax, ay], [bx, by]];
    const corner = preferXFirst ? [bx, ay] : [ax, by];
    return [[ax, ay], corner, [bx, by]];
  }

  function orthoChain(waypoints, shiftX = 0, shiftY = 0) {
    if (!waypoints || waypoints.length < 2) return [];
    const pts = [];
    for (let i = 0; i < waypoints.length - 1; i++) {
      const a = i === 0 ? waypoints[i] : [waypoints[i][0] + shiftX, waypoints[i][1] + shiftY];
      const b = i === waypoints.length - 2 ? waypoints[i + 1] : [waypoints[i + 1][0] + shiftX, waypoints[i + 1][1] + shiftY];
      const preferX = Math.abs(b[0] - a[0]) >= Math.abs(b[1] - a[1]);
      const seg = orthoConnect(a, b, preferX);
      for (const p of seg) pts.push(p);
    }
    return cleanPolyline(pts);
  }

  // Build room adjacency graph via shared doorways so 2D water trunks route cleanly through doorways/hallways!
  function buildZoneGraph(plan) {
    const adj = new Map();
    for (const z of plan?.zones || []) adj.set(z.name, []);
    const zones = plan?.zones || [];
    for (let i = 0; i < zones.length; i++) {
      const zi = zones[i];
      for (const op of zi.openings || []) {
        for (let j = i + 1; j < zones.length; j++) {
          const zj = zones[j];
          const hit = (zj.openings || []).some(op2 => dist(op.mid, op2.mid) < 480)
            || (zj.edges || []).some(e => segProject(op.mid, e.a, e.b).d < 360);
          if (hit) {
            if (!adj.get(zi.name).some(n => n.to === zj.name)) {
              adj.get(zi.name).push({ to: zj.name, gate: [Math.round(op.mid[0]), Math.round(op.mid[1])] });
            }
            if (!adj.get(zj.name).some(n => n.to === zi.name)) {
              adj.get(zj.name).push({ to: zi.name, gate: [Math.round(op.mid[0]), Math.round(op.mid[1])] });
            }
          }
        }
      }
    }
    return adj;
  }

  function roomWaypoints(plan, adj, fromRoom, fromPt, toRoom, toPt) {
    if (!fromRoom || !toRoom || fromRoom === toRoom) return [fromPt, toPt];
    const zoneByName = new Map((plan?.zones || []).map(z => [z.name, z]));
    const q = [[fromRoom, []]];
    const seen = new Set([fromRoom]);
    while (q.length) {
      const [cur, gates] = q.shift();
      if (cur === toRoom) {
        const pts = [fromPt];
        for (const g of gates) pts.push(g);
        pts.push(toPt);
        return pts;
      }
      for (const nxt of adj.get(cur) || []) {
        if (seen.has(nxt.to)) continue;
        seen.add(nxt.to);
        const midPts = [...gates, nxt.gate];
        const nz = zoneByName.get(nxt.to);
        if (nz && nxt.to !== toRoom) midPts.push([Math.round(nz.center[0]), Math.round(nz.center[1])]);
        q.push([nxt.to, midPts]);
      }
    }
    return [fromPt, toPt];
  }

  function zoneManifoldPoint(zone, adj, fallbackPt) {
    if (!zone) return fallbackPt;
    // Place the room water manifold 280mm inside the room's primary doorway, or near room center
    const op = (zone.openings || [])[0];
    if (op) {
      const dx = zone.center[0] - op.mid[0];
      const dy = zone.center[1] - op.mid[1];
      const L = Math.hypot(dx, dy) || 1;
      const pt = [Math.round(op.mid[0] + (dx / L) * Math.min(360, L * 0.45)), Math.round(op.mid[1] + (dy / L) * Math.min(360, L * 0.45))];
      if (LayoutEngine.pointInZone(pt, zone)) return pt;
    }
    return [Math.round(zone.center[0]), Math.round(zone.center[1])];
  }

  // Number from a field or spec value; 0 is a real value (e.g. a bathroom without a drop slab), only blanks fall back
  function numOr(value, fallback) {
    if (value === '' || value === null || value === undefined) return fallback;
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  }

  /** Floor to slab in m: what the user typed, else the usual height. */
  const slabOf = spec => numOr(spec?.slabHeightM, HomeRules.SLAB_M);

  function computeWaterPipes(plan, items, mepSpec) {
    if (!plan || !mepSpec) return [];
    const existingCustom = (mepSpec.waterPipes || []).filter(p => p && p.custom);
    const routeMode = mepSpec.waterRouteMode || 'ceiling';
    if (routeMode === 'custom-only' && existingCustom.length) {
      return existingCustom;
    }

    const slabH = slabOf(mepSpec);
    const bathDrop = numOr(mepSpec.bathDropM, 0.25);
    const ceilMap = new Map((mepSpec.ceilings || []).map(c => [c.name, c]));
    const activeCeils = (mepSpec.ceilings || []).filter(c => c.kind !== 'open' && c.levelM).map(c => Number(c.levelM));
    const maxCeil = activeCeils.length ? Math.max(...activeCeils) : (slabH - 0.45);
    const bathSlab = slabH - bathDrop;
    const zColdMm = Math.round(Math.min(maxCeil + 0.045, bathSlab - 0.12) * 1000);
    const zHotMm = Math.round(Math.min(zColdMm / 1000 + 0.055, bathSlab - 0.055) * 1000);

    const mountForRoom = (roomName) => {
      if (routeMode === 'wet-ceiling') {
        const z = (plan.zones || []).find(r => r.name === roomName);
        return isWetZone(z) ? 'ceiling' : 'floor';
      }
      const c = ceilMap.get(roomName);
      return (c && c.kind === 'open') ? 'floor' : 'ceiling';
    };

    const adj = buildZoneGraph(plan);
    const zoneByName = new Map((plan.zones || []).map(z => [z.name, z]));
    const terms = mepSpec.terminals || [];
    const autoPipes = [];
    let pSeq = 0;
    // An automatic pipe the user bent keeps its id as a custom pipe, so new automatic ids must skip it
    const customIds = new Set(existingCustom.map(p => p.id));
    const nextPipeId = (pfx) => {
      let id;
      do { id = `${pfx}-A${String(++pSeq).padStart(2, '0')}`; } while (customIds.has(id));
      return id;
    };

    // Pipes of the last calculation stay as long as both their ends are still where they were; what is generated here is
    // only a sketch for outlets that have no pipe yet, until the next calculation routes them
    const at = (p, q) => dist(p, q) < 90;
    const sources = new Map(terms.filter(t => t.role === 'source').map(t => [t.system, t.p]));
    const routed = (mepSpec.waterPipes || []).filter(p => {
      if (!p?.routed || p.custom || existingCustom.some(c => c.targetId === p.targetId)) return false;
      const out = terms.find(t => t.id === p.targetId), src = sources.get(p.system);
      return out && src && at(p.points[p.points.length - 1], out.p) && p.sourceAt && at(p.sourceAt, src);
    });
    const served = new Set([...routed, ...existingCustom].map(p => p.targetId).filter(Boolean));
    // Skip auto-generating a system in a room if the user drew a pipe of that system there that serves no single outlet
    const hasCustomFor = (sys, roomName) => existingCustom.some(p => !p.targetId && p.system === sys && (!roomName || p.room === roomName));

    // 1. Cold Water Pipes (`W-IN` -> Kitchen & Bathroom manifolds -> individual cold outlets)
    const coldSrc = terms.find(t => t.system === 'cold' && t.role === 'source');
    const coldOuts = terms.filter(t => t.system === 'cold' && t.role === 'outlet' && !served.has(t.id));
    if (coldSrc && coldOuts.length) {
      const byRoom = new Map();
      for (const t of coldOuts) {
        const rn = t.room || LayoutEngine.findZoneForPoint(plan, t.p)?.name || '全屋';
        if (!byRoom.has(rn)) byRoom.set(rn, []);
        byRoom.get(rn).push(t);
      }
      // Order kitchen first, then bathrooms, then other rooms
      const orderedRooms = [...byRoom.keys()].sort((a, b) => {
        const za = zoneByName.get(a), zb = zoneByName.get(b);
        const rank = z => z?.category === 'kitchen' ? 0 : z?.category === 'bathroom' ? 1 : 2;
        return rank(za) - rank(zb);
      });

      const srcPt = [Math.round(coldSrc.p[0]), Math.round(coldSrc.p[1])];
      const srcRoom = coldSrc.room || LayoutEngine.findZoneForPoint(plan, srcPt)?.name;

      for (const rn of orderedRooms) {
        const outs = byRoom.get(rn);
        const zone = zoneByName.get(rn);
        const manifold = zoneManifoldPoint(zone, adj, outs[0].p.slice(0, 2));
        const mount = mountForRoom(rn);
        const zMm = mount === 'floor' ? -30 : zColdMm;

        // Trunk from W-IN -> room manifold (unless user drew custom cold trunk)
        if (!hasCustomFor('cold', rn)) {
          const trunkWps = roomWaypoints(plan, adj, srcRoom, srcPt, rn, manifold);
          const trunkPts = orthoChain(trunkWps, -35, -35);
          if (trunkPts.length >= 2) {
            autoPipes.push({
              id: nextPipeId('CW'),
              system: 'cold',
              kind: 'trunk',
              room: rn,
              dn: 'DN25',
              mount,
              z: zMm,
              auto: true,
              custom: false,
              label: `${rn}·冷水干管 DN25`,
              points: trunkPts,
            });
          }

          // Room branches from manifold -> each cold outlet (kitchen & bathroom auto-marked!)
          outs.forEach((out, idx) => {
            const outPt = [Math.round(out.p[0]), Math.round(out.p[1])];
            const bPts = cleanPolyline(orthoConnect(manifold, outPt, idx % 2 === 0));
            if (bPts.length >= 2) {
              const shortUse = (out.use || '冷水').replace(/^.+?·/, '');
              autoPipes.push({
                id: nextPipeId('CW'),
                system: 'cold',
                kind: 'branch',
                room: rn,
                targetId: out.id,
                dn: 'DN20',
                mount,
                z: zMm,
                auto: true,
                custom: false,
                label: `${rn}·${shortUse} DN20`,
                points: bPts,
              });
            }
          });
        }
      }
    }

    // 2. Hot Water Pipes (`WH-H` -> Kitchen & Bathroom manifolds -> individual hot outlets)
    const hotSrc = terms.find(t => t.system === 'hot' && t.role === 'source');
    const hotOuts = terms.filter(t => t.system === 'hot' && t.role === 'outlet' && !served.has(t.id));
    if (hotSrc && hotOuts.length) {
      const byRoom = new Map();
      for (const t of hotOuts) {
        const rn = t.room || LayoutEngine.findZoneForPoint(plan, t.p)?.name || '全屋';
        if (!byRoom.has(rn)) byRoom.set(rn, []);
        byRoom.get(rn).push(t);
      }
      const srcPt = [Math.round(hotSrc.p[0]), Math.round(hotSrc.p[1])];
      const srcRoom = hotSrc.room || LayoutEngine.findZoneForPoint(plan, srcPt)?.name;

      for (const [rn, outs] of byRoom.entries()) {
        if (hasCustomFor('hot', rn)) continue;
        const zone = zoneByName.get(rn);
        const rawMan = zoneManifoldPoint(zone, adj, outs[0].p.slice(0, 2));
        // Offset hot manifold +75mm from cold manifold so parallel cold/hot runs stay visually distinct!
        const manifold = [rawMan[0] + 75, rawMan[1] + 75];
        const mount = mountForRoom(rn);
        const zMm = mount === 'floor' ? -30 : zHotMm;

        if (rn !== srcRoom) {
          const trunkWps = roomWaypoints(plan, adj, srcRoom, srcPt, rn, manifold);
          const trunkPts = orthoChain(trunkWps, 40, 40);
          if (trunkPts.length >= 2) {
            autoPipes.push({
              id: nextPipeId('HW'),
              system: 'hot',
              kind: 'trunk',
              room: rn,
              dn: 'DN20',
              mount,
              z: zMm,
              auto: true,
              custom: false,
              label: `${rn}·热水干管 DN20`,
              points: trunkPts,
            });
          }
        }

        const branchOrigin = rn === srcRoom ? srcPt : manifold;
        outs.forEach((out, idx) => {
          const outPt = [Math.round(out.p[0]), Math.round(out.p[1])];
          const bPts = cleanPolyline(orthoConnect(branchOrigin, outPt, idx % 2 === 1));
          if (bPts.length >= 2) {
            const shortUse = (out.use || '热水').replace(/^.+?·/, '');
            autoPipes.push({
              id: nextPipeId('HW'),
              system: 'hot',
              kind: 'branch',
              room: rn,
              targetId: out.id,
              dn: 'DN20',
              mount,
              z: zMm,
              auto: true,
              custom: false,
              label: `${rn}·${shortUse} DN20`,
              points: bPts,
            });
          }
        });
      }
    }

    // 3. Kitchen & Bathroom Automatic Drainage Pipes (`sink`/`toilet`/`basin`/`shower`/`bathtub`/`washer` -> `drainRiser`)
    const risers = mepSpec.drainRisers || [];
    const itemList = Array.isArray(items) ? items : [];
    const DRAIN_SPECS = {
      toilet: { dn: 'DN110', title: '马桶排污' },
      sink: { dn: 'DN50', title: '水槽排水' },
      basin: { dn: 'DN50', title: '台盆排水' },
      shower: { dn: 'DN50', title: '淋浴地漏排水' },
      bathtub: { dn: 'DN50', title: '浴缸排水' },
      'washing machine': { dn: 'DN50', title: '洗衣机排水' },
    };

    for (const riser of risers) {
      if (hasCustomFor('drain', riser.room)) continue;
      const zone = zoneByName.get(riser.room);
      if (!zone) continue;
      const zItems = itemList.filter(it => it && LayoutEngine.pointOK(it.at) && LayoutEngine.findZoneForPoint(plan, it.at)?.name === riser.room);
      const isBath = zone.category === 'bathroom';
      const drainZ = isBath ? Math.round(-Math.min(0.14, bathDrop * 0.55) * 1000) : 120;

      zItems.forEach((it, idx) => {
        const ds = DRAIN_SPECS[it.type];
        if (!ds) return;
        const rawBack = itemBackPoint(it, 0);
        const wallBack = !isBath ? projectToZoneWall(rawBack, zone, { avoidOpening: false, insetMm: 30 }) : null;
        const offWall = ['basin', 'washing machine'].includes(it.type);
        const startPt = it.type === 'toilet'
          ? [Math.round(it.at[0]), Math.round(it.at[1])]
          : LayoutEngine.isOpenShower(it) ? LayoutEngine.showerDrain(it)          // the floor drain, not the wall
          : (wallBack ? wallBack.pt : rawBack);
        const endPt = [Math.round(riser.p[0]), Math.round(riser.p[1])];
        if (dist(startPt, endPt) < 80) return;
        // For non-bathroom (kitchen/balcony) above-floor drains, pick the L-bend that stays tight to wall & outside furniture!
        let pts = cleanPolyline(orthoConnect(startPt, endPt, idx % 2 === 0));
        if (!isBath) {
          const pA = cleanPolyline(orthoConnect(startPt, endPt, true));
          const pB = cleanPolyline(orthoConnect(startPt, endPt, false));
          const furnPolys = zItems.map(x => LayoutEngine.itemCorners(x)).filter(Boolean);
          if (wallBack && offWall) {                          // leave the wall free for the taps: run 130 mm in front of it
            const [nx, ny] = wallBack.facing, [ax, ay] = [startPt[0] + nx * 100, startPt[1] + ny * 100];
            const along = Math.abs(nx) > Math.abs(ny) ? [ax, endPt[1]] : [endPt[0], ay];
            pts = cleanPolyline([[Math.round(ax), Math.round(ay)], along.map(Math.round), endPt]);
          }
          const scorePath = (path) => {
            if (path.length < 2) return 1e9;
            let hit = 0;
            for (let s = 0; s < path.length - 1; s++) {
              const a = path[s], b = path[s + 1];
              for (let k = 1; k <= 5; k++) {
                const t = k / 6;
                const q = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t];
                for (const fp of furnPolys) if (FeatureGeometry.inRing(q, fp)) hit++;
              }
            }
            return hit;
          };
          if (!(wallBack && offWall)) pts = scorePath(pA) <= scorePath(pB) ? pA : pB;
        }
        if (pts.length >= 2) {
          autoPipes.push({
            id: nextPipeId('DR'),
            system: 'drain',
            kind: 'branch',
            room: riser.room,
            dn: ds.dn,
            mount: isBath ? 'floor' : 'floor',
            z: isBath ? drainZ : -40,
            auto: true,
            custom: false,
            label: `${riser.room}·${ds.title} ${ds.dn}`,
            points: pts,
          });
        }
      });
    }

    return [...routed, ...autoPipes, ...existingCustom];
  }

  /** Plan view of one solved run: corner points in drawing mm, without the vertical parts and the points on a straight
      piece. Where the run turns back on itself (along the wall to a free drop and back to the outlet) the corner stays. */
  function planLine(points, origin) {
    const pts = [];
    for (const q of points || []) {
      const xy = [Math.round(origin[0] + q[0] * 1000), Math.round(origin[1] + q[1] * 1000)];
      if (pts.length && dist(pts[pts.length - 1], xy) <= 12) continue;
      const a = pts[pts.length - 2], b = pts[pts.length - 1];
      if (a) {
        const u = [b[0] - a[0], b[1] - a[1]], v = [xy[0] - b[0], xy[1] - b[1]], len = dist(a, b) * dist(b, xy);
        if (Math.abs(u[0] * v[1] - u[1] * v[0]) < 0.02 * len && u[0] * v[0] + u[1] * v[1] > 0) pts.pop();
      }
      pts.push(xy);
    }
    return pts;
  }

  /** Where a solved run lies along most of its length: in the ceiling, the wall or the floor, and at what level (mm). */
  function runLevel(points) {
    const share = { ceiling: 0, wall: 0, floor: 0 }, level = { ceiling: 0, wall: 0, floor: 0 };
    for (let i = 1; i < (points || []).length; i++) {
      const a = points[i - 1], b = points[i], len = dist(a, b);
      if (len < 0.01) continue;
      const z = (a[2] + b[2]) / 2, mount = z < 0.05 ? 'floor' : z > 1.9 ? 'ceiling' : 'wall';
      share[mount] += len;
      level[mount] += len * z;
    }
    const mount = Object.keys(share).reduce((m, k) => (share[k] > share[m] ? k : m), 'ceiling');
    return { mount, z: share[mount] ? Math.round(level[mount] / share[mount] * 1000) : 0 };
  }

  /**
   * The water pipes of the plan after a calculation: the runs the solver really laid (one per outlet) replace the sketch
   * of computeWaterPipes(), so the plan, the 3D model and the quantities show the same pipes. Drains are drawn the same
   * way in both and stay; a run whose route the user chose stays the user's.
   */
  function routedWaterPipes(plan, mepSpec, scene) {
    const origin = scene?.provenance?.origin_mm;
    if (!Array.isArray(origin)) return mepSpec.waterPipes || [];
    const terms = new Map((mepSpec.terminals || []).map(t => [t.id, t]));
    const sources = new Map((mepSpec.terminals || []).filter(t => t.role === 'source').map(t => [t.system, t.p.slice(0, 2)]));
    const custom = (mepSpec.waterPipes || []).filter(p => p?.custom);
    const own = new Map(custom.filter(p => p.targetId).map(p => [p.targetId, p]));
    const kept = new Set(), rows = [];
    for (const q of scene.pipes || []) {
      const out = terms.get(q.target_terminal);
      if ((q.system !== 'cold' && q.system !== 'hot') || !out) continue;
      const points = planLine(q.corners || q.points, origin);
      if (!points.length) continue;
      if (points.length < 2) {                                          // straight up from a run under the outlet: a short stub into the wall stands for it
        const [nx, ny] = out.facing || [0, 1];
        points.push([Math.round(points[0][0] + nx * 20), Math.round(points[0][1] + ny * 20)]);
      }
      const mids = points.slice(1).map((b, i) => [(points[i][0] + b[0]) / 2, (points[i][1] + b[1]) / 2]);
      const rooms = [...new Set([out.room, ...mids.map(m => LayoutEngine.findZoneForPoint(plan, m)?.name)].filter(Boolean))];
      const dn = `DN${q.outer_mm}`, { mount, z } = runLevel(q.corners || q.points);
      const row = {
        id: q.id, system: q.system, kind: rooms.length > 1 ? 'trunk' : 'branch', room: out.room, rooms, targetId: out.id, dn, mount, z,
        auto: true, custom: false, routed: true, fixed: q.route_zone !== 'ceiling', sourceAt: sources.get(q.system) || null,
        label: `${out.use || out.id} ${dn}`, points,
      };
      const mine = own.get(out.id);
      if (mine) Object.assign(mine, { points, rooms, mount, z, fixed: row.fixed, routed: true, sourceAt: row.sourceAt });
      else rows.push(row);
      kept.add(out.id);
    }
    const drains = (mepSpec.waterPipes || []).filter(p => p?.system === 'drain' && !p.custom);
    return [...rows, ...drains, ...custom];
  }

  /** Conduits and wires of a calculation for the plan: [{ system, points, floor, title }]. */
  function conduitLines(scene) {
    const origin = scene?.provenance?.origin_mm;
    if (!Array.isArray(origin)) return [];
    return (scene.pipes || []).filter(q => ['power', 'data', 'lighting'].includes(q.system)).map(q => ({
      system: q.system, points: planLine(q.corners || q.points, origin), floor: runLevel(q.corners || q.points).mount === 'floor', outer: q.outer_mm,
    })).filter(q => q.points.length >= 2);
  }

  function derivePlan(plan, items, doors, opts = {}) {
    if (!plan || !plan.zones || !plan.zones.length) {
      return {
        slabHeightM: HomeRules.SLAB_M,
        bathDropM: 0.25,
        beamDropM: 0.28,
        waterRouteMode: 'ceiling',
        services: ['cold', 'hot', 'power', 'data', 'lighting'],
        ceilings: [],
        terminals: [],
        equipment: [],
        drainRisers: [],
        waterPipes: [],
      };
    }
    const slabHeightM = slabOf(opts);
    const bathDropM = numOr(opts.bathDropM, 0.25);
    const beamDropM = Number(opts.beamDropM) || 0.28;
    const waterRouteMode = opts.waterRouteMode || 'ceiling';
    const hvac = opts.hvac || 'unknown';
    const itemList = Array.isArray(items) ? items : [];

    // 1. Default ceilings per room
    const ceilings = usualCeilings(plan, hvac);
    const ceilMap = new Map(ceilings.map(c => [c.name, c]));

    const terminals = [];
    const equipment = [];
    const seq = { CW: 0, HW: 0, EL: 0, DT: 0, LT: 0, SW: 0 };
    const nextId = (prefix) => {
      seq[prefix] = (seq[prefix] || 0) + 1;
      return `${prefix}-${String(seq[prefix]).padStart(2, '0')}`;
    };

    const hasNearby = (sys, pt, minDistMm = 320, sameZOnly = false, zVal = 0) => terminals.some(ex =>
      ex.system === sys
      && ex.role === 'outlet'
      && dist(ex.p, pt) < minDistMm
      && (!sameZOnly || Math.abs((ex.p[2] || 0) - zVal) < 250)
    );

    const addWallTerm = (spec, pt, zone, projOpts = {}) => {
      const proj = projectToZoneWall(pt, zone, projOpts);
      if (!proj) return null;
      const e = proj.edge;
      let along = proj.along;
      const margin = Math.min(110, e.len * 0.18);
      // Avoid stacking two points of the same system on the exact same XY+Z coordinate
      for (let attempt = 0; attempt < 4; attempt++) {
        const cand = [
          Math.round(e.a[0] + e.dx * along + e.nx * (projOpts.insetMm ?? 25)),
          Math.round(e.a[1] + e.dy * along + e.ny * (projOpts.insetMm ?? 25)),
        ];
        const clash = terminals.some(ex =>
          ex.system === spec.system
          && dist(ex.p, cand) < 85
          && Math.abs((ex.p[2] || 0) - spec.z) < 260
        );
        if (!clash) {
          const term = {
            ...spec,
            room: zone.name,
            p: [cand[0], cand[1], Math.round(spec.z)],
            wall_line: proj.wall_line,
            facing: proj.facing,
          };
          delete term.z;
          terminals.push(term);
          return term;
        }
        const dir = attempt % 2 === 0 ? 1 : -1;
        const step = (Math.floor(attempt / 2) + 1) * 120;
        along = Math.max(margin, Math.min(e.len - margin, proj.along + dir * step));
      }
      const fallbackPt = [
        Math.round(e.a[0] + e.dx * along + e.nx * (projOpts.insetMm ?? 25)),
        Math.round(e.a[1] + e.dy * along + e.ny * (projOpts.insetMm ?? 25)),
      ];
      const term = {
        ...spec,
        room: zone.name,
        p: [fallbackPt[0], fallbackPt[1], Math.round(spec.z)],
        wall_line: proj.wall_line,
        facing: proj.facing,
      };
      delete term.z;
      terminals.push(term);
      return term;
    };

    // 2. Entry anchor -> Water Main (`W-IN`), Power Distribution Box (`DB-01`), Data Box (`DB-02`)
    const entryZone = plan.zones.find(z => z.hasEntry || z.category === 'entry')
      || plan.zones.find(z => z.category === 'living-dining' || z.category === 'living')
      || plan.zones[0];
    const entryAnchor = plan.entryAnchor || entryZone.entryAnchor || (entryZone.openings[0]?.mid) || entryZone.center;

    const waterInProj = projectToZoneWall(entryAnchor, entryZone, { avoidOpening: false, insetMm: 45 });
    const waterInPt = waterInProj ? waterInProj.pt : [Math.round(entryAnchor[0]), Math.round(entryAnchor[1])];
    terminals.push({
      id: 'W-IN',
      asset: 'CW',
      system: 'cold',
      role: 'source',
      room: entryZone.name,
      p: [waterInPt[0], waterInPt[1], Math.round((slabHeightM - 0.25) * 1000)],
      facing: waterInProj ? waterInProj.facing : [0, 1],
      use: '入户总进水',
      shortTag: '总水',
      basis: '按入户门上方/旁侧推导，可点击「指定总水口」或直接拖拽重新定位',
    });

    const BOX_GAP = 440;                                       // strong and weak box side by side: neither feeds past the other
    let dbProj = projectToZoneWall(entryAnchor, entryZone, { avoidWindow: true, avoidOpening: true, insetMm: 35 });
    if (dbProj?.edge && dbProj.edge.len < BOX_GAP + 420) {     // too short for both: the nearest wall that has the room
      const roomy = (entryZone.edges || []).filter(e => !e.isOpen && !e.hasWindow && e.len >= BOX_GAP + 420)
        .map(e => {
          const base = segProject(entryAnchor, e.a, e.b).t * e.len;
          const free = along => along >= 260 && along <= e.len - 260 - BOX_GAP && [0, 220, BOX_GAP].every(k => {
            const p = [e.a[0] + e.dx * (along + k), e.a[1] + e.dy * (along + k)];
            return !(e.openings || []).some(op => dist(p, op.mid) < (op.width || 900) * 0.5 + 320);
          });
          const spots = [];
          for (let along = 260; along <= e.len - 260 - BOX_GAP; along += 100) if (free(along)) spots.push(along);
          const along = spots.sort((a, b) => Math.abs(a - base) - Math.abs(b - base))[0];
          return along === undefined ? null : { e, pt: [e.a[0] + e.dx * along, e.a[1] + e.dy * along] };
        }).filter(Boolean).sort((a, b) => dist(a.pt, entryAnchor) - dist(b.pt, entryAnchor))[0];
      if (roomy && dist(roomy.pt, entryAnchor) < 5000) {
        dbProj = { edge: roomy.e, pt: [Math.round(roomy.pt[0]), Math.round(roomy.pt[1])], facing: [roomy.e.nx, roomy.e.ny] };
      }
    }
    const dbEdge = dbProj?.edge || null;
    const dbAnchorAlong = (() => {
      if (!dbEdge) return 0;
      const baseT = segProject(dbProj.pt, dbEdge.a, dbEdge.b).t * dbEdge.len;
      const isClear = (along) => {
        if (along < 260 || along > dbEdge.len - 260) return false;
        const p = [dbEdge.a[0] + dbEdge.dx * along, dbEdge.a[1] + dbEdge.dy * along];
        return !(dbEdge.openings || []).some(op => dist(p, op.mid) < (op.width || 900) * 0.5 + 320);
      };
      if (isClear(baseT)) return baseT;
      for (let off = 200; off <= dbEdge.len; off += 180) {
        if (isClear(baseT + off)) return baseT + off;
        if (isClear(baseT - off)) return baseT - off;
      }
      return Math.max(260, Math.min(dbEdge.len - 260, baseT));
    })();
    const dbAlongPt = (deltaMm) => {
      if (!dbEdge) return [Math.round((dbProj?.pt[0] || entryZone.center[0]) + deltaMm), Math.round(dbProj?.pt[1] || entryZone.center[1])];
      const along = Math.max(100, Math.min(dbEdge.len - 100, dbAnchorAlong + deltaMm));
      return [
        Math.round(dbEdge.a[0] + dbEdge.dx * along + dbEdge.nx * 35),
        Math.round(dbEdge.a[1] + dbEdge.dy * along + dbEdge.ny * 35),
      ];
    };
    const dbPt = dbAlongPt(0);
    const db2Plus = dbAlongPt(BOX_GAP);
    const db2Minus = dbAlongPt(-BOX_GAP);
    const db2Pt = dist(dbPt, db2Plus) >= dist(dbPt, db2Minus) ? db2Plus : db2Minus;
    const dbFacing = dbProj ? dbProj.facing : [0, 1];
    const wallBoxSize = (alongW, depthN, heightZ, edge) => {
      const horiz = !edge || Math.abs(edge.dx) >= Math.abs(edge.dy);
      return horiz ? [alongW, depthN, heightZ] : [depthN, alongW, heightZ];
    };

    equipment.push(
      {
        id: 'DB-01',
        name: '强电箱',
        system: 'power',
        room: entryZone.name,
        p: [dbPt[0], dbPt[1], 1750],
        size: wallBoxSize(380, 140, 280, dbEdge),
        facing: dbFacing,
        basis: '按入户玄关实墙推导，位置与回路保护待现场核定',
      },
      {
        id: 'DB-02',
        name: '弱电箱',
        system: 'data',
        room: entryZone.name,
        p: [db2Pt[0], db2Pt[1], 500],
        size: wallBoxSize(300, 120, 360, dbEdge),
        facing: dbFacing,
        basis: '按入户玄关实墙推导，光纤入户点待现场核定',
      }
    );

    // 3. Kitchen Gas Water Heater (`WH-01`) -> `HW` source + `CW` inlet + heater power socket
    const kitZone = cookingZone(plan, itemList);
    let hasHotSource = false;
    if (kitZone) {
      const kitItems = itemList.filter(it => LayoutEngine.pointOK(it.at) && LayoutEngine.findZoneForPoint(plan, it.at)?.name === kitZone.name);
      const stoveItem = kitItems.find(it => it.type === 'stove');
      const sinkItem = kitItems.find(it => it.type === 'sink');
      let whSeed = kitZone.center;
      const winEdge = kitZone.category === 'kitchen' ? kitZone.edges.find(e => e.hasWindow && e.len >= 600) : null;
      if (winEdge) {
        whSeed = [Math.round(winEdge.mid[0]), Math.round(winEdge.mid[1])];
      } else if (sinkItem) {
        whSeed = itemBackPoint(sinkItem, -350);
      }
      const beside = heaterPlace(plan, kitZone, kitItems, whSeed);
      const whProj = beside || projectToZoneWall(whSeed, kitZone, { avoidOpening: true, insetMm: 35 });
      if (whProj) {
        const e = whProj.edge;
        let basePt = whProj.pt;
        if (!beside && stoveItem && dist(basePt, stoveItem.at) < 550) {
          basePt = [Math.round(whProj.pt[0] + e.dx * 500), Math.round(whProj.pt[1] + e.dy * 500)];
        }
        const whHotPt = [Math.round(basePt[0] - e.dx * 75), Math.round(basePt[1] - e.dy * 75)];
        const whColdPt = [Math.round(basePt[0] + e.dx * 75), Math.round(basePt[1] + e.dy * 75)];
        const whSockPt = [Math.round(basePt[0] - e.dx * 280), Math.round(basePt[1] - e.dy * 280)];

        equipment.push({
          id: 'WH-01',
          name: '燃气热水器',
          system: 'hot',
          room: kitZone.name,
          p: [basePt[0], basePt[1], 1850],
          size: wallBoxSize(350, 180, 600, e),
          facing: whProj.facing,
          basis: '厨房外墙/靠窗侧参考位，可点击「指定热水器」重新定位',
        });
        terminals.push({
          id: 'WH-H',
          asset: 'HW',
          system: 'hot',
          role: 'source',
          fixture: 'WH-01',
          room: kitZone.name,
          p: [whHotPt[0], whHotPt[1], 1400],
          wall_line: whProj.wall_line,
          facing: whProj.facing,
          use: '热水器出水',
          shortTag: '热源',
          basis: '参考《钛金7.0》S08 热水器接口 1.4m，左热右冷间距 150mm',
        });
        terminals.push({
          id: nextId('CW'),
          asset: 'CW',
          system: 'cold',
          role: 'outlet',
          fixture: 'WH-01',
          room: kitZone.name,
          p: [whColdPt[0], whColdPt[1], 1400],
          wall_line: whProj.wall_line,
          facing: whProj.facing,
          use: '热水器进水',
          shortTag: '热进冷',
          basis: '参考《钛金7.0》S08 热水器冷水进水 1.4m',
        });
        addWallTerm({
          id: nextId('EL'),
          asset: 'EL-01',
          system: 'power',
          role: 'outlet',
          fixture: 'WH-01',
          device_type: 'socket',
          z: 1360,
          use: '热水器插座',
          shortTag: '热插',
          basis: '参考《钛金7.0》S09 热水器插座 1.36m（避开机器正下方）',
        }, whSockPt, kitZone, { preferBack: e.back });
        hasHotSource = true;
      }
    }

    // Pre-collect kitchen stoves so countertop sockets never land directly behind open flame
    const heaterAt = equipment.find(q => q.id === 'WH-01')?.p || null;
    const stovePts = itemList.filter(it => it && it.type === 'stove' && LayoutEngine.pointOK(it.at)).map(it => it.at);

    // 4. Derive water, power sockets & network ports behind EVERY Stage 3 furniture & fixture item
    // Process primary furniture first, then secondary/companion items (`nightstand`, `dining set`, `counter`)
    const orderedItems = [
      ...itemList.filter(it => it && !['nightstand', 'dining set', 'counter'].includes(it.type)),
      ...itemList.filter(it => it && ['nightstand', 'dining set', 'counter'].includes(it.type)),
    ];

    const drainRisers = deriveDrainRisers(plan, itemList);
    for (const item of orderedItems) {
      if (!item || !LayoutEngine.pointOK(item.at)) continue;
      const zone = LayoutEngine.findZoneForPoint(plan, item.at);
      if (!zone) continue;
      // taps and sockets go on the side away from the waste pipe, so that nothing has to cross it
      const riser = drainRisers.find(x => x.room === zone.name);
      const away = riser ? -sideOf(item, riser.p) : 1;
      const pAsset = powerAssetForZone(zone);
      const t = item.type;
      const w = Number(item.w) || 800;
      // sockets keep 600 from the shower or tub: of two places beside a fixture, the one farther from the water
      const splash = itemList.filter(o => o && (o.type === 'shower' || o.type === 'bathtub') && LayoutEngine.findZoneForPoint(plan, o.at)?.name === zone.name);
      const toWater = pt => Math.min(...splash.map(o => {
        const c = LayoutEngine.itemCorners(o), xs = c.map(p => p[0]), ys = c.map(p => p[1]);
        return Math.hypot(Math.max(Math.min(...xs) - pt[0], 0, pt[0] - Math.max(...xs)), Math.max(Math.min(...ys) - pt[1], 0, pt[1] - Math.max(...ys)));
      }), 1e9);
      const drySide = (first, mm) => toWater(itemBackPoint(item, first * mm)) >= 600 || toWater(itemBackPoint(item, first * mm)) >= toWater(itemBackPoint(item, -first * mm)) ? first : -first;

      if (t === 'sink') {
        if (hasHotSource) {
          addWallTerm({
            id: nextId('HW'), asset: 'HW', system: 'hot', role: 'outlet', z: 400,
            use: `${zone.name}·水槽热水`, shortTag: '水槽热',
            basis: '洗菜盆左热右冷（间距 150mm，离地 400mm）',
          }, itemBackPoint(item, -75), zone, { preferBack: item.back });
        }
        addWallTerm({
          id: nextId('CW'), asset: 'CW', system: 'cold', role: 'outlet', z: 400,
          use: `${zone.name}·水槽冷水`, shortTag: '水槽冷',
          basis: '洗菜盆左热右冷（间距 150mm，离地 400mm）',
        }, itemBackPoint(item, 75), zone, { preferBack: item.back });
        addWallTerm({
          id: nextId('EL'), asset: 'EL-01', system: 'power', role: 'outlet', device_type: 'socket', z: 500,
          use: `${zone.name}·水槽下净水/厨余插座`, shortTag: '净水插',
          basis: '洗菜盆下方防溅插座（净水器/垃圾处理器，避开冷热水口，离地 500mm）',
        }, itemBackPoint(item, 260), zone, { preferBack: item.back });
      } else if (t === 'stove') {
        addWallTerm({
          id: nextId('EL'), asset: 'EL-01', system: 'power', role: 'outlet', device_type: 'socket', z: 2150,
          use: `${zone.name}·抽油烟机插座`, shortTag: '烟机插',
          basis: '抽油烟机专用插座（灶具上方避开烟管中心，离地 2150mm）',
        }, itemBackPoint(item, -140), zone, { preferBack: item.back });
        addWallTerm({
          id: nextId('EL'), asset: 'EL-01', system: 'power', role: 'outlet', device_type: 'socket', z: 500,
          use: `${zone.name}·灶下/洗碗机插座`, shortTag: '灶下插',
          basis: '灶台下方预留防溅插座（燃气灶电源/洗碗机，离地 500mm）',
        }, itemBackPoint(item, 240), zone, { preferBack: item.back });
      } else if (t === 'basin') {
        const laundry = /洗衣池/.test(`${item.piece || ''}${item.label || ''}`), basin = laundry ? '洗衣池' : '台盆';
        const pair = laundry ? '洗衣池冷水，离地 500mm' : '浴室柜左热右冷（间距 150mm，离地 500mm）';
        if (hasHotSource && !laundry) {                         // the laundry sink on a balcony takes cold water only
          addWallTerm({
            id: nextId('HW'), asset: 'HW', system: 'hot', role: 'outlet', z: 500,
            use: `${zone.name}·台盆热水`, shortTag: '台盆热',
            basis: pair,
          }, itemBackPoint(item, -75), zone, { preferBack: item.back });
        }
        addWallTerm({
          id: nextId('CW'), asset: 'CW', system: 'cold', role: 'outlet', z: 500,
          use: `${zone.name}·${basin}冷水`, shortTag: `${basin}冷`,
          basis: pair,
        }, itemBackPoint(item, laundry ? 0 : 75), zone, { preferBack: item.back });
        if (!laundry && !windowBehind(plan, itemBackPoint(item, 0))) {      // no mirror over a laundry sink or on a window
          addWallTerm({
            id: nextId('EL'), asset: 'EL-01', system: 'power', role: 'outlet', device_type: 'socket', z: 1250,
            use: `${zone.name}·镜旁防溅插座`, shortTag: '镜旁插',
            basis: '浴室柜镜旁 1.25m 防溅盒插座（吹风机/电动牙刷）',
          }, itemBackPoint(item, drySide(away, Math.min(350, w * 0.45)) * Math.min(350, w * 0.45)), zone, { preferBack: item.back });
        }
      } else if (t === 'shower' || t === 'bathtub') {
        const hz = t === 'bathtub' ? 650 : 950;
        const lbl = t === 'bathtub' ? '浴缸' : '花洒';
        if (hasHotSource) {
          addWallTerm({
            id: nextId('HW'), asset: 'HW', system: 'hot', role: 'outlet', z: hz,
            use: `${zone.name}·${lbl}热水`, shortTag: `${lbl}热`,
            basis: `${lbl}混水阀左热右冷（间距 150mm，离地 ${hz}mm）`,
          }, itemBackPoint(item, -75), zone, { preferBack: item.back });
        }
        addWallTerm({
          id: nextId('CW'), asset: 'CW', system: 'cold', role: 'outlet', z: hz,
          use: `${zone.name}·${lbl}冷水`, shortTag: `${lbl}冷`,
          basis: `${lbl}混水阀左热右冷（间距 150mm，离地 ${hz}mm）`,
        }, itemBackPoint(item, 75), zone, { preferBack: item.back });
      } else if (t === 'toilet') {
        const squat = LayoutEngine.isSquat(item);                       // cold water for the cistern, nothing electric
        const dry = drySide(-1, 220);
        addWallTerm({
          id: nextId('CW'), asset: 'CW', system: 'cold', role: 'outlet', z: 250,
          use: `${zone.name}·${squat ? '蹲便器' : '马桶'}冷水角阀`, shortTag: squat ? '蹲便冷' : '马桶冷',
          basis: squat ? '蹲便器低位水箱进水角阀离地 250mm' : '马桶进水角阀离地 250mm',
        }, itemBackPoint(item, squat ? 140 : -dry * 140), zone, { preferBack: item.back });
        if (!squat) addWallTerm({
          id: nextId('EL'), asset: 'EL-01', system: 'power', role: 'outlet', device_type: 'socket', z: 400,
          use: `${zone.name}·智能马桶插座`, shortTag: '马桶插',
          basis: '马桶后侧防溅插座离地 400mm',
        }, itemBackPoint(item, dry * 220), zone, { preferBack: item.back });
      } else if (t === 'washing machine') {
        const back = itemBackPoint(item, 0), win = windowBehind(plan, back), low = Boolean(win);
        const z = low ? Math.max(300, Math.min(750, (win.sill ?? 900) - 150)) : 1100;      // clear of the sill
        // below a window the supply comes down beside its nearer end: the tap faces that end, the socket sits inside
        const supply = low ? sideOf(item, dist(back, win[0]) < dist(back, win[1]) ? win[0] : win[1]) : away;
        // beside a laundry sink the tap turns to it and the socket stands on the other side: no wire between two taps
        const mate = itemList.find(o => o && o.type === 'basin' && o.back === item.back && dist(o.at, item.at) < (Number(o.w) + w) / 2 + 120
          && LayoutEngine.findZoneForPoint(plan, o.at)?.name === zone.name);
        const toMate = mate ? sideOf(item, mate.at) : 0;
        const tap = mate ? toMate * (low ? 90 : 150) : low ? supply * (supply === away ? 230 : 90) : away * 90;
        const where = low ? `窗下矮墙内，离地 ${z}mm` : `离地 ${z}mm`;
        addWallTerm({
          id: nextId('CW'), asset: 'CW', system: 'cold', role: 'outlet', z,
          use: `${zone.name}·洗衣机冷水口`, shortTag: '洗衣冷',
          basis: `洗衣机进水口${where}`,
        }, itemBackPoint(item, tap), zone, { preferBack: item.back });
        addWallTerm({
          id: nextId('EL'), asset: 'EL-01', system: 'power', role: 'outlet', device_type: 'socket', z,
          use: `${zone.name}·洗衣机插座`, shortTag: '洗衣插',
          basis: `洗衣机防溅插座${where}`,
        }, itemBackPoint(item, mate ? -toMate * 200 : away * (low ? 90 : 230)), zone, { preferBack: item.back });
      } else if (t === 'fridge') {
        addWallTerm({
          id: nextId('EL'), asset: 'EL-01', system: 'power', role: 'outlet', device_type: 'socket', z: 500,
          use: `${zone.name}·冰箱专用插座`, shortTag: '冰箱插',
          basis: '冰箱背后专用插座离地 500mm',
        }, itemBackPoint(item, 0), zone, { preferBack: item.back });
      } else if (t === 'counter') {
        const span = Math.max(360, w * 0.28);
        const cands = w >= 1500 ? [-span, span] : [0];
        for (const off of cands) {
          // not behind the flame, nor where the heater hangs, nor in a window: the nearest place on the same half that is clear
          const clear = q => !stovePts.some(sp => dist(sp, q) < 420) && !(heaterAt && dist(heaterAt, q) < 520) && !windowBehind(plan, q);
          const reach = Math.max(0, w / 2 - 120);
          const pt = [0, 140, -140, 280, -280, 420, -420, 560, -560, 700, -700].map(k => off + k)
            .filter(k => Math.abs(k) <= reach && (off === 0 || k * off > 0)).map(k => itemBackPoint(item, k)).find(clear);
          if (!pt) continue;
          addWallTerm({
            id: nextId('EL'), asset: 'EL-01', system: 'power', role: 'outlet', device_type: 'socket', z: 1200,
            use: `${zone.name}·台面小家电插座`, shortTag: '台面插',
            basis: '橱柜台面上方防溅插座（避开灶具明火，离地 1200mm）',
          }, pt, zone, { preferBack: item.back });
        }
      } else if (t === 'tv cabinet') {
        // Behind TV cabinet: power main + dedicated Gigabit network port (网线口) + secondary power socket
        addWallTerm({
          id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 450,
          use: `${zone.name}·电视柜强电主插`, shortTag: '电视插',
          basis: '电视柜背后强电五孔插座（电视/音响/机顶盒，离地 450mm）',
        }, itemBackPoint(item, -240), zone, { preferBack: item.back });
        addWallTerm({
          id: nextId('DT'), asset: 'DT-01', system: 'data', role: 'outlet', device_type: 'network', z: 450,
          use: `${zone.name}·电视柜网线口`, shortTag: '网线',
          basis: '电视柜背后千兆网线口（光纤/路由器/IPTV，离地 450mm）',
        }, itemBackPoint(item, 0), zone, { preferBack: item.back });
        if (w >= 1400) {
          addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 450,
            use: `${zone.name}·电视柜强电副插`, shortTag: '电视副插',
            basis: '电视柜背后备用强电插座（路由器/游戏机，离地 450mm）',
          }, itemBackPoint(item, 240), zone, { preferBack: item.back });
        }
      } else if (t === 'bed' || t === 'bed set') {
        if (w >= 1400) {
          const halfB = w * 0.5 + 220;
          const inWardrobe = lateral => itemList.some(it => it !== item && it.tall && it.type !== 'fridge' && insideItem(it, itemBackPoint(item, lateral)));
          if (!inWardrobe(-halfB) || inWardrobe(halfB)) addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 650,
            use: `${zone.name}·左床头插座`, shortTag: '床头插',
            basis: '左床头柜上方强电插座（手机充电/台灯，离地 650mm）',
          }, itemBackPoint(item, -halfB), zone, { preferBack: item.back });
          if (!inWardrobe(halfB)) addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 650,
            use: `${zone.name}·右床头插座`, shortTag: '床头插',
            basis: '右床头柜上方强电插座（手机充电/台灯，离地 650mm）',
          }, itemBackPoint(item, halfB), zone, { preferBack: item.back });
        } else {
          addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 650,
            use: `${zone.name}·床头插座`, shortTag: '床头插',
            basis: '单人床床头插座（离地 650mm）',
          }, itemBackPoint(item, w * 0.5 + 180), zone, { preferBack: item.back });
        }
      } else if (t === 'nightstand') {
        const pt = itemBackPoint(item, 0);
        if (!hasNearby('power', pt, 420, true, 650)) {
          addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 650,
            use: `${zone.name}·床头柜插座`, shortTag: '床头插',
            basis: '床头柜背后台面上方插座（离地 650mm）',
          }, pt, zone, { preferBack: item.back });
        }
      } else if (t === 'desk' || t === 'desk set') {
        const vanity = /梳妆台/.test(item.label || ''), desk = vanity ? '梳妆台' : '书桌';
        if (!vanity) {
          addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 350,
            use: `${zone.name}·书桌桌下插座`, shortTag: '书桌插',
            basis: '书桌背后桌下强电插座（电脑主机/插排，离地 350mm）',
          }, itemBackPoint(item, -180), zone, { preferBack: item.back });
          addWallTerm({
            id: nextId('DT'), asset: 'DT-01', system: 'data', role: 'outlet', device_type: 'network', z: 350,
            use: `${zone.name}·书桌网线口`, shortTag: '网线',
            basis: '书桌背后千兆网线口（台式机/办公网络，离地 350mm）',
          }, itemBackPoint(item, 0), zone, { preferBack: item.back });
        }
        // above the top where there is wall behind it; under a window the socket stays below the sill
        const wallAt = [180, 300, 420, 540, -300, -420, -540].filter(k => Math.abs(k) <= w / 2 - 80).map(k => itemBackPoint(item, k)).find(q => !windowBehind(plan, q));
        addWallTerm(wallAt ? {
          id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 950,
          use: `${zone.name}·${desk}台面插座`, shortTag: '桌面插',
          basis: vanity ? '梳妆台台面上方插座（吹风机/化妆灯，离地 950mm）' : '书桌台面上方插座（显示器/护眼台灯，离地 950mm）',
        } : {
          id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 350,
          use: `${zone.name}·${desk}${vanity ? '插座' : '桌下备用插座'}`, shortTag: '桌下插',
          basis: '桌子靠窗，插座留在窗台以下（离地 350mm）',
        }, wallAt || itemBackPoint(item, 180), zone, { preferBack: item.back });
      } else if (t === 'sofa' || t === 'sofa (L / with table)') {
        const halfS = Math.max(400, w * 0.48);
        addWallTerm({
          id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 350,
          use: `${zone.name}·左沙发旁插座`, shortTag: '沙发插',
          basis: '沙发背后左侧预留插座（手机充电/落地灯，离地 350mm）',
        }, itemBackPoint(item, -halfS), zone, { preferBack: item.back });
        if (w >= 1700) {
          addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 350,
            use: `${zone.name}·右沙发旁插座`, shortTag: '沙发插',
            basis: '沙发背后右侧预留插座（落地灯/扫地机，离地 350mm）',
          }, itemBackPoint(item, halfS), zone, { preferBack: item.back });
        }
      } else if (t === 'armchair' || t === 'lounge set') {
        addWallTerm({
          id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 350,
          use: `${zone.name}·休闲椅旁插座`, shortTag: '休闲插',
          basis: '单人沙发/休闲区背后插座（离地 350mm）',
        }, itemBackPoint(item, 0), zone, { preferBack: item.back });
      } else if (t === 'cabinet') {
        const isSideboard = /餐边|水吧|酒柜|茶水/.test(item.label || '')
          || HomeRules.inGroup(zone.category, 'living') || zone.category === 'kitchen';
        if (isSideboard) {
          addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 1100,
            use: `${zone.name}·餐边柜台面插座`, shortTag: '餐边插',
            basis: '餐边柜背后中空台面插座（咖啡机/直饮水机，离地 1100mm）',
          }, itemBackPoint(item, w >= 1500 ? -240 : 0), zone, { preferBack: item.back });
          if (w >= 1500) {
            addWallTerm({
              id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 1100,
              use: `${zone.name}·餐边柜备用插座`, shortTag: '餐边插',
              basis: '餐边柜台面右侧备用插座（离地 1100mm）',
            }, itemBackPoint(item, 240), zone, { preferBack: item.back });
          }
        } else {
          addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 400,
            use: `${zone.name}·定制柜插座`, shortTag: '柜插',
            basis: '定制柜背后预留强电插座（离地 400mm）',
          }, itemBackPoint(item, 0), zone, { preferBack: item.back });
        }
      } else if (t === 'shoe cabinet') {
        addWallTerm({
          id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 1050,
          use: `${zone.name}·玄关鞋柜插座`, shortTag: '鞋柜插',
          basis: '玄关鞋柜背后台面/感应灯电源插座（烘鞋器/扫地机，离地 1050mm）',
        }, itemBackPoint(item, 0), zone, { preferBack: item.back });
      } else if (t === 'bookcase') {
        addWallTerm({
          id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 400,
          use: `${zone.name}·书柜预留插座`, shortTag: '书柜插',
          basis: '书柜背后预留插座（灯带/加湿器，离地 400mm）',
        }, itemBackPoint(item, 0), zone, { preferBack: item.back });
      } else if (t === 'wardrobe') {
        addWallTerm({
          id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 2150,
          use: `${zone.name}·衣柜灯带电源`, shortTag: '灯带插',
          basis: '衣柜背后顶部感应灯带预留插座（离地 2150mm）',
        }, itemBackPoint(item, 0), zone, { preferBack: item.back });
      } else if (t === 'dining set') {
        const proj = projectToZoneWall(item.at, zone, { avoidOpening: true, avoidWindow: false });
        if (proj && proj.dist <= 1600 && !hasNearby('power', proj.pt, 950)) {
          addWallTerm({
            id: nextId('EL'), asset: pAsset, system: 'power', role: 'outlet', device_type: 'socket', z: 350,
            use: `${zone.name}·餐桌旁插座`, shortTag: '餐桌插',
            basis: '餐桌就近墙面预留插座（火锅/电磁炉，离地 350mm）',
          }, item.at, zone, { avoidOpening: true });
        }
      }
    }

    // 4b. Split AC 16A dedicated sockets when user chose分体挂机
    if (hvac === 'split') {
      for (const zone of plan.zones) {
        if (!HomeRules.inGroup(zone.category, 'sleeping') && !['living-dining', 'living', 'study'].includes(zone.category)) continue;
        const winEdge = (zone.edges || []).find(e => e.hasWindow);
        const acSeed = winEdge ? [Math.round(winEdge.a[0] + winEdge.dx * 320), Math.round(winEdge.a[1] + winEdge.dy * 320)] : zone.center;
        const isLiving = zone.category === 'living-dining' || zone.category === 'living';
        addWallTerm({
          id: nextId('EL'),
          asset: powerAssetForZone(zone),
          system: 'power',
          role: 'outlet',
          device_type: 'socket',
          z: isLiving ? 400 : 2100,
          use: `${zone.name}·空调${isLiving ? '柜机' : '挂机'}插座`,
          shortTag: '空调插',
          basis: `分体空调 16A 专用插座（离地 ${isLiving ? 400 : 2100}mm）`,
        }, acSeed, zone, { avoidWindow: true, avoidOpening: true });
      }
    }

    // 5. Emit distribution box sources ONLY for circuits that actually have outlets!
    const activePowerAssets = [...new Set(terminals.filter(t => t.system === 'power').map(t => t.asset))];
    const dbOffsetPt = (slotIdx) => dbAlongPt(slotIdx * 110);
    activePowerAssets.forEach((asset, i) => {
      const [sx, sy] = dbOffsetPt(i - 1);
      terminals.unshift({
        id: `${asset}-箱`,
        asset,
        system: 'power',
        role: 'source',
        fixture: 'DB-01',
        room: entryZone.name,
        p: [sx, sy, 1900],
        facing: dbProj ? dbProj.facing : [0, 1],
        conductors: 3,
        use: `${asset} 强电箱出线`,
        shortTag: asset,
        basis: '强电箱顶部出线（3 根导线估算），回路保护与线径待核',
      });
    });

    if (terminals.some(t => t.system === 'data')) {
      terminals.unshift({
        id: 'DT-01-箱',
        asset: 'DT-01',
        system: 'data',
        role: 'source',
        fixture: 'DB-02',
        room: entryZone.name,
        p: [db2Pt[0], db2Pt[1], 700],
        facing: dbProj ? dbProj.facing : [0, 1],
        conductors: 1,
        use: '弱电箱出线',
        shortTag: '弱电箱',
        basis: '弱电箱出线（千兆网线/光纤），线材规格待核',
      });
    }

    // 6. Derive Lighting (`LT-01`) lights + door-side switches per room
    const lightTerms = [], cookZone = cookingZone(plan, itemList);
    for (const zone of plan.zones) {
      if (zone.area < 1.2) continue;
      const cInfo = ceilMap.get(zone.name);
      const surfMm = cInfo && cInfo.kind !== 'open' && cInfo.levelM ? Math.round(cInfo.levelM * 1000) : Math.round(slabHeightM * 1000);
      const lightPts = [];
      if (zone.category === 'living-dining' && zone.area >= 16.0) {
        const sofa = itemList.find(it => (it.type === 'sofa' || it.type === 'sofa (L / with table)') &&
          LayoutEngine.findZoneForPoint(plan, it.at)?.name === zone.name);
        const dining = itemList.find(it => it.type === 'dining set' &&
          LayoutEngine.findZoneForPoint(plan, it.at)?.name === zone.name);
        if (sofa && dining && dist(sofa.at, dining.at) >= 1800) {
          const ct = itemList.find(it => it.type === 'coffee table' &&
            LayoutEngine.findZoneForPoint(plan, it.at)?.name === zone.name);
          lightPts.push({ pt: ct ? ct.at : sofa.at, use: `${zone.name}·客厅主灯`, shortTag: '客厅灯' });
          lightPts.push({ pt: dining.at, use: `${zone.name}·餐厅吊灯`, shortTag: '餐吊灯' });
        } else {
          lightPts.push({ pt: zone.center, use: `${zone.name}·主灯`, shortTag: '主灯' });
        }
      } else {
        lightPts.push({ pt: zone.center, use: `${zone.name}·主灯`, shortTag: '主灯' });
      }
      if (zone === cookZone && zone.category !== 'kitchen') {                         // an open kitchen has its own lamp, over the floor people work on
        const spots = itemList.filter(it => ['sink', 'stove'].includes(it.type) && LayoutEngine.findZoneForPoint(plan, it.at) === zone).map(it => {
          const b = itemBackPoint(it, 0), len = dist(b, it.at) || 1;
          return [0, 1].map(k => it.at[k] + (it.at[k] - b[k]) / len * 750);
        });
        const pt = [0, 1].map(k => spots.reduce((sum, p) => sum + p[k], 0) / spots.length);
        if (LayoutEngine.pointInZone(pt, zone)) lightPts.push({ pt, use: `${zone.name}·厨房灯`, shortTag: '厨房灯' });
      }
      for (const lp of lightPts) {
        const isChandelier = /主灯|吊灯/.test(lp.use) && HomeRules.inGroup(zone.category, 'living');
        lightTerms.push({
          id: nextId('LT'),
          asset: 'LT-01',
          system: 'lighting',
          role: 'outlet',
          device_type: isChandelier ? 'chandelier' : 'ceiling_light',
          room: zone.name,
          p: [Math.round(lp.pt[0]), Math.round(lp.pt[1]), surfMm],
          use: lp.use,
          shortTag: lp.shortTag,
          basis: '按空间/家具中心推导灯位，灯具选型与控制回路待核',
        });
      }
      if (zone.category !== 'balcony' && zone.openings && zone.openings.length) {
        const op = zone.openings[0];
        const allOps = zone.openings || [];
        const clearOfOpenings = (pt) => !allOps.some(o => dist(pt, o.mid) < (o.width || 850) * 0.5 + 220);
        let bestSw = null;
        // 1. Prefer solid pier beside the door on the doorway's own edge, clear of door frame & lintel
        const swProj = projectToZoneWall(op.mid, zone, { avoidOpening: false, insetMm: 0 });
        if (swProj) {
          const e = swProj.edge;
          const opT = segProject(op.mid, e.a, e.b).t * e.len;
          const halfW = (op.width || 850) * 0.5 + 280;
          for (const candAlong of [opT + halfW, opT - halfW]) {
            if (candAlong < 120 || candAlong > e.len - 120) continue;
            const pt = [Math.round(e.a[0] + e.dx * candAlong), Math.round(e.a[1] + e.dy * candAlong)];
            if (!clearOfOpenings(pt)) continue;
            bestSw = {
              pt,
              wall_line: [[Math.round(e.a[0]), Math.round(e.a[1])], [Math.round(e.b[0]), Math.round(e.b[1])]],
              facing: [Number(e.nx.toFixed(4)), Number(e.ny.toFixed(4))],
            };
            break;
          }
        }
        // 2. Fallback: nearest solid wall pier adjacent to doorway (classic residential corner switch placement)
        if (!bestSw && zone.edges && zone.edges.length) {
          let bestDist = Infinity;
          for (const e of zone.edges) {
            if (e.isOpen || e.len < 360 || e.hasWindow) continue;
            const pA = segProject(op.mid, e.a, e.b);
            if (pA.d > 2200) continue;
            const baseT = pA.t * e.len;
            for (const off of [0, 260, -260, 480, -480, 720, -720]) {
              const along = Math.max(180, Math.min(e.len - 180, baseT + off));
              const pt = [Math.round(e.a[0] + e.dx * along), Math.round(e.a[1] + e.dy * along)];
              if (!clearOfOpenings(pt)) continue;
              const dOp = dist(pt, op.mid);
              if (dOp < bestDist) {
                bestDist = dOp;
                bestSw = {
                  pt,
                  wall_line: [[Math.round(e.a[0]), Math.round(e.a[1])], [Math.round(e.b[0]), Math.round(e.b[1])]],
                  facing: [Number(e.nx.toFixed(4)), Number(e.ny.toFixed(4))],
                };
              }
            }
          }
        }
        // 3. Final fallback for compact rooms (e.g. small bath/corridor): longest solid wall midpoint clear of openings
        if (!bestSw && zone.edges && zone.edges.length) {
          const solidEdges = zone.edges.filter(e => !e.isOpen && !e.hasWindow && e.len >= 220).sort((a, b) => b.len - a.len);
          for (const e of solidEdges) {
            const pt = [Math.round(e.mid[0]), Math.round(e.mid[1])];
            if (allOps.some(o => dist(pt, o.mid) < (o.width || 850) * 0.5 + 120)) continue;
            bestSw = {
              pt,
              wall_line: [[Math.round(e.a[0]), Math.round(e.a[1])], [Math.round(e.b[0]), Math.round(e.b[1])]],
              facing: [Number(e.nx.toFixed(4)), Number(e.ny.toFixed(4))],
            };
            break;
          }
        }
        if (bestSw) {
          lightTerms.push({
            id: nextId('SW'),
            asset: 'LT-01',
            system: 'lighting',
            role: 'outlet',
            device_type: 'switch',
            room: zone.name,
            p: [bestSw.pt[0], bestSw.pt[1], 1300],
            wall_line: bestSw.wall_line,
            facing: bestSw.facing,
            use: `${zone.name}·照明开关`,
            shortTag: '开关',
            basis: '门旁实墙开关位（离地 1300mm，避开门头梁），联数与双控待核',
          });
        }
      }
    }

    if (lightTerms.length) {
      const [lxPt, lyPt] = dbOffsetPt(activePowerAssets.length);
      terminals.push({
        id: 'LT-01-箱',
        asset: 'LT-01',
        system: 'lighting',
        role: 'source',
        fixture: 'DB-01',
        room: entryZone.name,
        p: [lxPt, lyPt, 1900],
        facing: dbProj ? dbProj.facing : [0, 1],
        conductors: 2,
        use: '照明箱出线',
        shortTag: '照明箱',
        basis: '强电箱照明出线，开关控制线与负荷待核',
      });
      terminals.push(...lightTerms);
    }

    // 7. Derive kitchen & bathroom drainage risers + auto-marked cold/hot/drain pipe routes!
    const mep = {
      slabHeightM,
      bathDropM,
      beamDropM,
      waterRouteMode,
      services: ['cold', 'hot', 'power', 'data', 'lighting'],
      ceilings,
      terminals,
      equipment,
      drainRisers,
      waterPipes: [],
    };
    mep.waterPipes = computeWaterPipes(plan, itemList, mep);
    return mep;
  }

  // Recompute auto water & drain pipes while preserving all user-specified (`custom: true`) pipes
  function recomputeWaterPipes(plan, items, mepSpec) {
    if (!mepSpec) return [];
    mepSpec.waterPipes = computeWaterPipes(plan, items || [], mepSpec);
    return mepSpec.waterPipes;
  }

  // Relocate W-IN (总进水), WH-01 (燃气热水器 + linked hot/cold/socket), or room drainage riser
  function relocateWaterSource(mepSpec, plan, items, kind, rawPt, zoneHint = null) {
    if (!mepSpec || !plan || !rawPt) return null;
    const zone = zoneHint || LayoutEngine.findZoneForPoint(plan, rawPt) || plan.zones[0];
    if (!zone) return null;

    if (kind === 'inlet') {
      const proj = projectToZoneWall(rawPt, zone, { avoidOpening: false, insetMm: 45 });
      const pt = proj ? proj.pt : [Math.round(rawPt[0]), Math.round(rawPt[1])];
      let win = (mepSpec.terminals || []).find(t => t.id === 'W-IN');
      if (win) {
        win.room = zone.name;
        win.p = [pt[0], pt[1], win.p[2]];
        if (proj) { win.facing = proj.facing; win.wall_line = proj.wall_line; }
        win.basis = '用户手动指定入户总进水位置';
      } else {
        win = {
          id: 'W-IN', asset: 'CW', system: 'cold', role: 'source', room: zone.name,
          p: [pt[0], pt[1], Math.round((slabOf(mepSpec) - 0.25) * 1000)],
          facing: proj ? proj.facing : [0, 1],
          use: '入户总进水', shortTag: '总水', basis: '用户手动指定入户总进水位置',
        };
        mepSpec.terminals.unshift(win);
      }
      recomputeWaterPipes(plan, items, mepSpec);
      return `已将「入户总进水 (W-IN)」指定到 ${zone.name}，冷水管路已重新标记。`;
    }

    if (kind === 'heater') {
      const proj = projectToZoneWall(rawPt, zone, { avoidOpening: true, insetMm: 35 });
      const basePt = proj ? proj.pt : [Math.round(rawPt[0]), Math.round(rawPt[1])];
      const e = proj?.edge;
      const dx = e ? e.dx : 1, dy = e ? e.dy : 0;
      const whHotPt = [Math.round(basePt[0] - dx * 75), Math.round(basePt[1] - dy * 75)];
      const whColdPt = [Math.round(basePt[0] + dx * 75), Math.round(basePt[1] + dy * 75)];
      const whSockPt = [Math.round(basePt[0] - dx * 280), Math.round(basePt[1] - dy * 280)];

      const whHoriz = !e || Math.abs(e.dx) >= Math.abs(e.dy);
      const whSize = whHoriz ? [350, 180, 600] : [180, 350, 600];
      const whFacing = proj ? proj.facing : [0, -1];
      let eq = (mepSpec.equipment || []).find(q => q.id === 'WH-01');
      if (eq) {
        eq.room = zone.name;
        eq.p = [basePt[0], basePt[1], eq.p[2] || 1850];
        eq.size = whSize;
        eq.facing = whFacing;
        eq.basis = '用户手动指定燃气热水器位置';
      } else {
        mepSpec.equipment.push({
          id: 'WH-01', name: '燃气热水器', system: 'hot', room: zone.name,
          p: [basePt[0], basePt[1], 1850], size: whSize, facing: whFacing,
          basis: '用户手动指定燃气热水器位置',
        });
      }

      let whH = (mepSpec.terminals || []).find(t => t.id === 'WH-H');
      if (whH) {
        whH.room = zone.name;
        whH.p = [whHotPt[0], whHotPt[1], whH.p[2] || 1400];
        if (proj) { whH.wall_line = proj.wall_line; whH.facing = proj.facing; }
      } else {
        mepSpec.terminals.push({
          id: 'WH-H', asset: 'HW', system: 'hot', role: 'source', fixture: 'WH-01',
          room: zone.name, p: [whHotPt[0], whHotPt[1], 1400],
          ...(proj ? { wall_line: proj.wall_line, facing: proj.facing } : {}),
          use: '热水器出水', shortTag: '热源', basis: '用户指定热水器出水口（左热右冷 150mm）',
        });
      }

      const whC = (mepSpec.terminals || []).find(t => t.fixture === 'WH-01' && t.system === 'cold');
      if (whC) {
        whC.room = zone.name;
        whC.p = [whColdPt[0], whColdPt[1], whC.p[2] || 1400];
        if (proj) { whC.wall_line = proj.wall_line; whC.facing = proj.facing; }
      } else {
        mepSpec.terminals.push({
          id: `CW-WH`, asset: 'CW', system: 'cold', role: 'outlet', fixture: 'WH-01',
          room: zone.name, p: [whColdPt[0], whColdPt[1], 1400],
          ...(proj ? { wall_line: proj.wall_line, facing: proj.facing } : {}),
          use: '热水器进水', shortTag: '热进冷', basis: '用户指定热水器冷水进水',
        });
      }

      const whEl = (mepSpec.terminals || []).find(t => t.fixture === 'WH-01' && t.system === 'power');
      if (whEl) {
        const sProj = projectToZoneWall(whSockPt, zone, { preferBack: e?.back, insetMm: 25 });
        whEl.room = zone.name;
        whEl.p = [sProj ? sProj.pt[0] : whSockPt[0], sProj ? sProj.pt[1] : whSockPt[1], whEl.p[2] || 1360];
        if (sProj) { whEl.wall_line = sProj.wall_line; whEl.facing = sProj.facing; }
      }

      recomputeWaterPipes(plan, items, mepSpec);
      return `已将「燃气热水器 (WH-01)」及冷热接口指定到 ${zone.name}，热水管路已重新标记。`;
    }

    if (kind === 'riser') {
      const proj = projectToZoneWall(rawPt, zone, { avoidOpening: false, insetMm: 95 });
      const pt = proj && proj.dist < 420 ? proj.pt : [Math.round(rawPt[0]), Math.round(rawPt[1])];
      mepSpec.drainRisers = mepSpec.drainRisers || [];
      let riser = mepSpec.drainRisers.find(r => r.room === zone.name);
      if (riser) {
        riser.p = [pt[0], pt[1]];
        riser.fromDrawing = true;
        riser.use = `${zone.name}·排水立管（已指定）`;
      } else {
        riser = {
          id: `ST-${String(mepSpec.drainRisers.length + 1).padStart(2, '0')}`,
          room: zone.name,
          p: [pt[0], pt[1]],
          dn: zone.category === 'bathroom' ? 'DN110' : 'DN75',
          fromDrawing: true,
          use: `${zone.name}·排水立管（已指定）`,
        };
        mepSpec.drainRisers.push(riser);
      }
      recomputeWaterPipes(plan, items, mepSpec);
      return `已将「${zone.name} 排水立管 (${riser.id})」指定到新位置，排水管路已自动重连。`;
    }
    return null;
  }

  // Snap a point while drawing or dragging a custom water pipe vertex (terminals -> risers -> ortho H/V)
  function snapPipePoint(rawPt, plan, mepSpec, prevPt = null, opts = {}) {
    if (!rawPt) return { pt: [0, 0], snapLabel: '' };
    const pt = [Math.round(rawPt[0]), Math.round(rawPt[1])];
    if (opts.bypass) return { pt, snapLabel: '' };

    // 1. Snap to water terminals or drainage risers within 220mm
    const targetSys = opts.system;
    let bestHit = null, bestD = 220;
    for (const t of mepSpec?.terminals || []) {
      if (targetSys && targetSys !== 'drain' && t.system !== targetSys) continue;
      if (targetSys === 'drain' && !['cold', 'hot'].includes(t.system)) continue;
      const d = dist(pt, t.p);
      if (d < bestD) { bestD = d; bestHit = { pt: [Math.round(t.p[0]), Math.round(t.p[1])], snapLabel: t.use || t.id }; }
    }
    for (const r of mepSpec?.drainRisers || []) {
      if (targetSys && targetSys !== 'drain') continue;
      const d = dist(pt, r.p);
      if (d < bestD) { bestD = d; bestHit = { pt: [Math.round(r.p[0]), Math.round(r.p[1])], snapLabel: r.use || r.id }; }
    }
    if (bestHit) return bestHit;

    // 2. Orthogonal H/V lock from previous vertex (CAD ortho mode)
    if (prevPt && !opts.freeAngle) {
      const dx = Math.abs(pt[0] - prevPt[0]);
      const dy = Math.abs(pt[1] - prevPt[1]);
      if (dx >= dy) {
        return { pt: [Math.round(pt[0] / 50) * 50, Math.round(prevPt[1])], snapLabel: '水平正交' };
      }
      return { pt: [Math.round(prevPt[0]), Math.round(pt[1] / 50) * 50], snapLabel: '竖直正交' };
    }
    return { pt: [Math.round(pt[0] / 50) * 50, Math.round(pt[1] / 50) * 50], snapLabel: '' };
  }

  // Find longest straight segment of a pipe polyline for crisp non-overlapping label placement
  function pipeLabelAnchor(pts) {
    if (!pts || pts.length < 2) return null;
    let best = null, bestLen = -1;
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i], b = pts[i + 1];
      const L = dist(a, b);
      if (L > bestLen) {
        bestLen = L;
        let ang = (Math.atan2(-(b[1] - a[1]), b[0] - a[0]) * 180) / Math.PI;
        if (ang > 90) ang -= 180;
        if (ang < -90) ang += 180;
        best = {
          pt: [Math.round((a[0] + b[0]) * 0.5), Math.round((a[1] + b[1]) * 0.5)],
          angleDeg: Math.round(ang),
          len: Math.round(L),
        };
      }
    }
    return best;
  }

  function pipeLengthM(pts) {
    let total = 0;
    for (let i = 0; i < (pts || []).length - 1; i++) total += dist(pts[i], pts[i + 1]);
    return Number((total / 1000).toFixed(2));
  }

  function snapTerminal(term, plan, opts = {}) {
    if (!term || !plan || !Array.isArray(term.p)) return term;
    const rawPt = [Math.round(term.p[0]), Math.round(term.p[1])];
    const zone = opts.zone || LayoutEngine.findZoneForPoint(plan, rawPt);
    if (!zone) return { ...term, p: [rawPt[0], rawPt[1], term.p[2]] };

    if (!isWallMounted(term)) {
      let x = Math.round(rawPt[0] / 50) * 50;
      let y = Math.round(rawPt[1] / 50) * 50;
      if (Math.abs(x - zone.center[0]) < 120) x = Math.round(zone.center[0]);
      if (Math.abs(y - zone.center[1]) < 120) y = Math.round(zone.center[1]);
      return { ...term, room: zone.name, p: [x, y, term.p[2]] };
    }

    const insetMm = term.device_type === 'switch' ? 0 : 25;
    const proj = projectToZoneWall(rawPt, zone, { avoidOpening: false, insetMm });
    if (proj && proj.dist <= 650) {
      return {
        ...term,
        room: zone.name,
        p: [proj.pt[0], proj.pt[1], term.p[2]],
        wall_line: proj.wall_line,
        facing: proj.facing,
      };
    }
    return { ...term, room: zone.name, p: [rawPt[0], rawPt[1], term.p[2]] };
  }

  function summarize(mep) {
    if (!mep) return { total: 0, bySystem: {}, pipes: { cold: 0, hot: 0, drain: 0, custom: 0 } };
    const bySystem = { cold: 0, hot: 0, power: 0, data: 0, lighting: 0 };
    for (const t of mep.terminals || []) {
      if (t.role === 'outlet' && t.system in bySystem) bySystem[t.system]++;
    }
    const pipes = { cold: 0, hot: 0, drain: 0, custom: 0 };
    for (const p of mep.waterPipes || []) {
      if (p.system in pipes) pipes[p.system]++;
      if (p.custom) pipes.custom++;
    }
    return { total: (mep.terminals || []).length, bySystem, pipes };
  }

  return {
    SYSTEM_META,
    CEILING_KINDS,
    WATER_ROUTE_MODES,
    QUICK_POINTS,
    numOr,
    slabOf,
    usualCeilings,
    usualLevel,
    isWallMounted,
    projectToZoneWall,
    derivePlan,
    recomputeWaterPipes,
    routedWaterPipes,
    conduitLines,
    relocateWaterSource,
    snapPipePoint,
    pipeLabelAnchor,
    pipeLengthM,
    snapTerminal,
    summarize,
  };
})();
