// @ts-check
'use strict';

/**
 * Floors, walls and ceilings by hand: pick a material like a colour and touch what it goes on.
 *
 * Nothing here is typed into a table. A wall is a line on the plan; touching it opens its elevation with the real tile
 * joints, and the tiled height is pulled with the mouse. A ceiling is a section that is pulled up and down. Quantities
 * are calculated by /api/quote (see quote.js); this file only shows them where they belong.
 */
const FinishStage = (() => {
  const FLOORS = [
    { mat: 'tile', size: '800×800', w: 800, h: 800, name: '地砖 800' }, { mat: 'tile', size: '600×600', w: 600, h: 600, name: '地砖 600' },
    { mat: 'tile', size: '400×400', w: 400, h: 400, name: '地砖 400' }, { mat: 'tile', size: '300×300', w: 300, h: 300, name: '地砖 300' },
    { mat: 'wood', size: null, w: 1200, h: 160, name: '木地板' }, { mat: 'none', size: null, w: 0, h: 0, name: '不铺' },
  ].map(m => ({ ...m, on: 'floor', id: `floor-${m.mat}-${m.w}` }));
  const WALLS_OF = [
    { mat: 'tile', size: '300×600', w: 600, h: 300, name: '墙砖 300×600' }, { mat: 'tile', size: '400×800', w: 800, h: 400, name: '墙砖 400×800' },
    { mat: 'tile', size: '600×1200', w: 1200, h: 600, name: '墙砖 600×1200' }, { mat: 'paint', size: null, w: 0, h: 0, name: '乳胶漆' },
    { mat: 'panel', size: null, w: 1200, h: 2400, name: '木饰面' }, { mat: 'none', size: null, w: 0, h: 0, name: '不做' },
  ].map(m => ({ ...m, on: 'wall', id: `wall-${m.mat}-${m.w}` }));
  const CEILINGS = [{ kind: 'full', name: '平顶' }, { kind: 'band', name: '边吊' }, { kind: 'open', name: '原顶' }];
  const LAMPS = [{ key: 'light', name: '主灯', types: ['chandelier', 'ceiling_light'] }, { key: 'downlight', name: '筒灯', types: ['downlight'] }, { key: 'row', name: '一排筒灯' }, { key: 'switch', name: '开关', types: ['switch'] }];
  const USUAL_FLOOR = { living: '800×800', bed: '800×800', kitchen: '800×800', balcony: '800×800', main: '300×300', guest: '400×400' };
  const USUAL_WALL = { kitchen: '300×600', main: '300×600', guest: '400×800', balcony: '400×800' };
  const USES = [['living', '客餐厅'], ['bed', '卧室'], ['kitchen', '厨房'], ['main', '主卫'], ['guest', '客卫'], ['balcony', '阳台'], ['bay', '飘窗'], ['skip', '不算']];
  const HEIGHTS = [[1.2, '半高'], [2.4, '到吊顶'], [2.8, '到楼板']];
  const ROW_GAP_MM = 1100, SNAP_M = .05;

  const metres = v => `${Math.round(v * 100) / 100}`;
  const inside = FeatureGeometry.inRing;

  function create(ctx) {
    const { doc, ui, mep, sync, textAt, drawingPoint, activeZone } = ctx;
    /** brush: the material in hand; chosen: what the card shows ({face} | {room} | {gap} | {ceiling}); lamp: light tool */
    const tool = { brush: null, chosen: null, lamp: '', together: true, stroke: null, undo: [], hover: '' };

    const on = () => ui.stage === 'finish';
    const onCeiling = () => ui.stage === 'mep' && ui.phase === 'ceiling';
    const figures = () => Quote.figures();
    const faceBy = id => figures()?.faces.find(f => f.id === id);
    const roomBy = id => figures()?.rooms.find(r => r.id === id);
    const shapeOf = id => BuildingModel.getDerivedRooms('change').find(r => (r.pinId || r.id) === id);
    const floorOf = room => FLOORS.find(m => m.mat === (room.floor || 'none') && (m.mat !== 'tile' || m.size === (room.floorSize || USUAL_FLOOR[room.counts] || '800×800'))) || FLOORS[0];
    const wallOf = face => WALLS_OF.find(m => m.mat === face.mat && (m.mat !== 'tile' || m.size === (face.size || USUAL_WALL[roomBy(face.room)?.counts] || '400×800'))) || WALLS_OF[1];

    // --- Changing a finish -----------------------------------------------------------------------------------------------

    function remember() {
      tool.undo.push(JSON.stringify(Quote.finishes()));
      if (tool.undo.length > 60) tool.undo.shift();
    }
    function undo() {
      if (!tool.undo.length) return;
      Quote.setFinishes(JSON.parse(tool.undo.pop()));
      status('已撤销墙地面的上一步。');
    }

    function paintFloor(room, m) {
      const all = Quote.finishes(), size = m.mat === 'tile' && m.size !== (USUAL_FLOOR[room.counts] || '800×800') ? m.size : null;
      all.floors[room.id] = { mat: m.mat, size };
      Object.assign(room, { floor: m.mat, floorSize: size });
    }
    function paintFace(face, m) {
      const all = Quote.finishes(), size = m.mat === 'tile' && m.size !== (USUAL_WALL[roomBy(face.room)?.counts] || '400×800') ? m.size : null;
      const sameKind = face.mat === m.mat, height = sameKind ? all.faces[face.id]?.height : undefined;
      all.faces[face.id] = { mat: m.mat, size, ...(height ? { height } : {}) };
      Object.assign(face, { mat: m.mat, size, picked: true });
    }
    /** What the brush does on one spot: a wall, a floor, or - wall material on the middle of a room - all its walls. */
    function apply(target) {
      const m = tool.brush, all = figures();
      if (!m || !all) return false;
      const face = target.face && faceBy(target.face), room = target.room && roomBy(target.room);
      if (m.on === 'wall' && face) { if (wallOf(face) === m && face.picked) return false; paintFace(face, m); return true; }
      if (m.on === 'wall' && room) { for (const f of all.faces.filter(f => f.room === room.id)) paintFace(f, m); return true; }
      if (m.on === 'floor' && (room || face)) {
        const r = room || roomBy(face.room);
        if (!r || floorOf(r) === m) return false;
        paintFloor(r, m);
        return true;
      }
      return false;
    }
    function setHeight(face, height) {
      const all = Quote.finishes(), same = tool.together ? figures().faces.filter(f => f.room === face.room && f.mat === face.mat) : [face];
      for (const f of same) { all.faces[f.id] = { mat: f.mat, size: f.size, ...all.faces[f.id], height }; f.height = height; }
    }

    // --- Pictures of materials ----------------------------------------------------------------------------------------------

    function pattern(m) {
      const p = sf('pattern', { id: 'fin-' + m.id, patternUnits: 'userSpaceOnUse', width: m.w || 400, height: m.mat === 'wood' ? m.h * 2 : m.h || 400 });
      const rect = (x, y, w, h, css) => p.append(sf('rect', { x, y, width: w, height: h, class: css }));
      rect(0, 0, m.w || 400, m.mat === 'wood' ? m.h * 2 : m.h || 400, `fin-${m.mat}`);
      if (m.mat === 'tile') p.append(sf('path', { d: `M0 0H${m.w}M0 0V${m.h}`, class: 'fin-joint' }));
      if (m.mat === 'wood') p.append(sf('path', { d: `M0 0H${m.w}M0 ${m.h}H${m.w}M0 0V${m.h}M${m.w / 2} ${m.h}V${2 * m.h}`, class: 'fin-joint' }));
      if (m.mat === 'none') p.append(sf('path', { d: 'M0 400L400 0', class: 'fin-joint' }));
      return p;
    }
    function ensurePatterns() {
      const canvas = $('layout-canvas');
      if (canvas.querySelector('#finish-defs')) return;
      const defs = sf('defs', { id: 'finish-defs' });
      defs.append(...FLOORS.map(pattern), ...WALLS_OF.map(pattern));
      canvas.prepend(defs);
    }
    function swatch(m) {
      const picture = sf('svg', { viewBox: '0 0 48 34', class: 'mat-picture', 'aria-hidden': 'true' });
      picture.append(sf('rect', { width: 48, height: 34, class: `fin-${m.mat}` }));
      const scale = 34 / (m.on === 'floor' ? 1200 : 1200), w = m.w * scale, h = m.h * scale;
      let d = '';
      if (m.mat === 'tile') { for (let x = w; x < 48; x += w) d += `M${x} 0V34`; for (let y = h; y < 34; y += h) d += `M0 ${y}H48`; }
      if (m.mat === 'wood') for (let y = 0, i = 0; y < 34; y += 7, i++) d += `M0 ${y}H48M${i % 2 ? 16 : 32} ${y}v7`;
      if (m.mat === 'panel') d = 'M12 0V34M24 0V34M36 0V34';
      if (m.mat === 'none') d = 'M4 30L44 4';
      picture.append(sf('path', { d, class: 'mat-joint' }));
      return picture;
    }
    function ceilingPicture(kind) {
      const picture = sf('svg', { viewBox: '0 0 48 34', class: 'mat-picture is-section', 'aria-hidden': 'true' });
      const soffit = { full: 'M5 13H43', band: 'M5 14H14V8M43 14H34V8', open: '' }[kind];
      picture.append(sf('path', { d: 'M5 29V6H43V29', class: 'section-wall' }), sf('path', { d: soffit, class: 'section-soffit' }));
      return picture;
    }
    function lampPicture(key) {
      const picture = sf('svg', { viewBox: '0 0 48 34', class: 'mat-picture is-section', 'aria-hidden': 'true' });
      const spot = (x, r) => sf('circle', { cx: x, cy: 17, r, class: 'lamp-spot' });
      picture.append(...{ light: [spot(24, 9)], downlight: [spot(24, 4)], row: [spot(9, 3), spot(19, 3), spot(29, 3), spot(39, 3)], switch: [sf('rect', { x: 17, y: 9, width: 14, height: 16, rx: 2, class: 'lamp-spot' })] }[key]);
      return picture;
    }

    // --- The palette: what can be used here, how much of it is used, what it costs -----------------------------------------------

    function dockButton(picture, name, amount, pressed, press, extra) {
      const box = node('div', null, 'mat-swatch' + (pressed ? ' is-held' : ''));
      const b = node('button', null, 'mat-pick');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(pressed));
      b.append(picture, node('span', name), node('small', amount));
      b.addEventListener('click', press);
      box.append(b);
      if (extra) box.append(extra);
      return box;
    }
    function hold(m) {
      tool.brush = tool.brush === m ? null : m;
      if (tool.brush) tool.chosen = null;
      sync();
      if (!tool.brush) status('已放下材料，可以点房间和墙面查看详情。');
      if (tool.brush) status(m.on === 'wall' ? `拿着「${m.name}」：点一面墙刷一面，点房间中间刷整间，按住拖过去可以连着刷。` : `拿着「${m.name}」：点哪间铺哪间。`);
    }
    function group(title, ...parts) {
      const g = node('div', null, 'dock-group');
      const row = node('div', null, 'dock-row');
      row.append(...parts);
      g.append(node('span', title, 'dock-title'), row);
      return g;
    }
    function drawDock() {
      const dock = $('finish-dock');
      dock.hidden = !(on() || onCeiling() && mep.view === '2d') || !doc.plan;
      if (dock.hidden) { dock.replaceChildren(); return; }
      if (on()) {
        const used = usedMaterials();
        const pick = m => {
          const area = used.get(m) || 0;
          const box = dockButton(swatch(m), m.name, area > .05 && m.mat !== 'none' ? `${metres(area)} ㎡` : '', tool.brush === m, () => hold(m), m.mat === 'none' ? null : Quote.priceTag(m));
          if (area > .05) { box.addEventListener('mouseenter', () => light([], m)); box.addEventListener('mouseleave', () => light()); }
          return box;
        };
        dock.replaceChildren(group('地面', ...FLOORS.map(pick)), group('墙面', ...WALLS_OF.map(pick)));
        return;
      }
      const spec = mep.spec, kindOf = z => (spec?.ceilings || []).find(c => c.name === z.name)?.kind || 'open';
      const covered = kind => (doc.plan.zones || []).filter(z => kindOf(z) === kind).reduce((sum, z) => sum + z.area, 0);
      const lit = types => (spec?.terminals || []).filter(t => t.system === 'lighting' && types.includes(t.device_type)).length;
      const kinds = CEILINGS.map(c => dockButton(ceilingPicture(c.kind), c.name, covered(c.kind) ? `${metres(covered(c.kind))} ㎡` : '', tool.brush === c, () => {
        tool.brush = tool.brush === c ? null : c; tool.lamp = mep.quickKey = ''; tool.chosen = null; sync();
        if (tool.brush) status(`拿着「${c.name}」：点哪间，哪间就这样吊。`);
      }));
      const lamps = LAMPS.map(l => dockButton(lampPicture(l.key), l.name, l.types && lit(l.types) ? `${lit(l.types)} 个` : '', tool.lamp === l.key, () => {
        tool.lamp = tool.lamp === l.key ? '' : l.key; tool.brush = null; tool.chosen = null;
        mep.quickKey = tool.lamp && tool.lamp !== 'row' ? tool.lamp : ''; mep.selected = -1; sync();
        if (tool.lamp) status(tool.lamp === 'row' ? '在图上按住拖一条线，筒灯沿线排开。' : `点图上的位置放「${l.name}」，放好后可以直接拖。`);
      }));
      dock.replaceChildren(group('吊顶', ...kinds), group('灯', ...lamps));
    }

    // --- On the plan ---------------------------------------------------------------------------------------------------------------

    /** Pieces of a face that are really wall: without doorways. */
    function wallPieces(face) {
      const cuts = face.doors.map(d => [d.from, d.from + d.width]).sort((a, b) => a[0] - b[0]), out = [];
      let at = 0;
      for (const [from, to] of [...cuts, [face.length, face.length]]) { if (from - at > .05) out.push([at, from]); at = Math.max(at, to); }
      return out;
    }
    function faceShape(face, room) {
      const [ax, ay] = face.a, [bx, by] = face.b, l = Math.hypot(bx - ax, by - ay), ux = (bx - ax) / l, uy = (by - ay) / l;
      const mid = [(ax + bx) / 2, (ay + by) / 2], side = inside([mid[0] - uy * 45, mid[1] + ux * 45], room.points) ? 1 : -1;
      const nx = -uy * side * 62, ny = ux * side * 62;
      const at = m => [ax + ux * m * 1000 + nx, -(ay + uy * m * 1000 + ny)];
      return wallPieces(face).map(([s, e]) => `M${at(s).map(Math.round).join(' ')}L${at(e).map(Math.round).join(' ')}`).join('');
    }
    function draw() {
      const layer = $('layout-finish');
      const rows = on() ? figures() : null;
      if (!rows || !doc.plan) { layer.replaceChildren(); $('finish-bubble').hidden = !tool.hover || !rows; return; }
      ensurePatterns();
      const frag = document.createDocumentFragment(), rooms = new Map(BuildingModel.getDerivedRooms('change').map(r => [r.pinId || r.id, r]));
      for (const r of rows.rooms) {
        const shape = rooms.get(r.id);
        if (!shape) continue;
        const d = pathData(shape.points, true) + (shape.holes || []).map(h => pathData(h, true)).join('');
        const dead = r.group === 'skip' || r.group === 'bay';
        frag.append(sf('path', { d, 'fill-rule': 'evenodd', class: `finish-floor${tool.chosen?.room === r.id ? ' is-chosen' : ''}`, 'data-floor': r.id, 'data-room': r.name, fill: `url(#fin-${dead ? FLOORS[5].id : floorOf(r).id})` }));
      }
      for (const f of rows.faces) {
        const shape = rooms.get(f.room);
        if (!shape) continue;
        const d = faceShape(f, shape), m = wallOf(f);
        frag.append(sf('path', { d, class: `finish-face is-${f.mat}${tool.chosen?.face === f.id ? ' is-chosen' : ''}`, ...(m.mat === 'tile' ? { 'stroke-dasharray': `${m.w - 14} 14` } : {}) }),
          sf('path', { d, class: 'finish-touch', 'data-face': f.id }));
      }
      for (const [i, g] of Quote.openGaps().entries()) {
        frag.append(sf('path', { d: pathData(g.points, true), class: 'finish-gap', 'data-gap': String(i) }));
        frag.append(textAt('这里没算进去', [g.at[0], g.at[1] + 150], .8, 'finish-gap-text'), textAt(`${metres(g.noted || g.area)} ㎡ · 点一下补上`, [g.at[0], g.at[1] - 220], .7, 'finish-gap-text'));
      }
      layer.replaceChildren(frag);
    }

    /** Light up rooms or everything of one material, e.g. while the mouse rests on a line of the quotation. */
    function light(rooms = [], material = null) {
      const wanted = new Set(rooms);
      for (const el of $('layout-finish').querySelectorAll('[data-floor]')) {
        const r = roomBy(el.dataset.floor);
        el.classList.toggle('is-lit', wanted.has(el.dataset.floor) || Boolean(material && material.on === 'floor' && r && floorOf(r) === material));
      }
      for (const el of $('layout-finish').querySelectorAll('[data-face]')) {
        const f = material?.on === 'wall' && faceBy(el.dataset.face);
        el.previousElementSibling?.classList.toggle('is-lit', Boolean(f && wallOf(f) === material));
      }
    }

    // --- What the mouse is over -------------------------------------------------------------------------------------------------------

    /** Tiles really needed for a wall: whole cells of the joint pattern, less those lying completely in a window or doorway. */
    function tiles(face, m) {
      const cols = Math.ceil(face.length * 1000 / m.w - .02), rows = Math.ceil(face.height * 1000 / m.h - .02);
      const holes = [...face.doors.map(d => [d.from, d.from + d.width, 0, doorHeight()]), ...face.windows.map(w => [w.from, w.from + w.width, w.sill, w.sill + w.height])];
      let n = 0;
      for (let i = 0; i < cols; i++) for (let k = 0; k < rows; k++) {
        const x0 = i * m.w / 1000, x1 = Math.min(face.length, x0 + m.w / 1000), y0 = k * m.h / 1000, y1 = Math.min(face.height, y0 + m.h / 1000);
        if (!holes.some(([a, b, c, d]) => a <= x0 && b >= x1 && c <= y0 && d >= y1)) n++;
      }
      return n;
    }
    const doorHeight = () => figures()?.settings.doorHeight ?? 2.1;
    const pieces = (area, m) => Math.ceil(area * 1e6 / (m.w * m.h));

    function describe(target) {
      const face = target.face && faceBy(target.face), room = target.room && roomBy(target.room);
      if (face) {
        const m = wallOf(face), r = roomBy(face.room);
        return [`${r?.name || ''}　墙长 ${metres(face.length)} 米`, m.mat === 'none' ? '不做' : `${m.name}　${metres(face.net)} ㎡${m.mat === 'tile' ? `　约 ${tiles(face, m)} 片` : ''}`];
      }
      if (room) {
        const m = floorOf(room);
        return [`${room.name}　${metres(room.area || room.measured)} ㎡`, m.mat === 'none' ? '不铺' : `${m.name}${m.mat === 'tile' ? `　约 ${pieces(room.area || room.measured, m)} 片` : ''}`];
      }
      return null;
    }
    function bubble(event, target) {
      const el = $('finish-bubble'), text = target && !tool.stroke?.panning && describe(target);
      el.hidden = !text;
      if (!text) return;
      el.replaceChildren(node('strong', text[0]), node('span', text[1]));
      const box = $('production-preview').getBoundingClientRect(), x = event.clientX - box.left, y = event.clientY - box.top;
      el.style.left = `${Math.min(x + 16, box.width - el.offsetWidth - 8)}px`;
      el.style.top = `${Math.max(8, y - el.offsetHeight - 14)}px`;
    }
    const targetOf = event => {
      const el = event.target.closest?.('[data-face],[data-floor],[data-gap]');
      return !el ? null : el.dataset.face ? { face: el.dataset.face } : el.dataset.gap !== undefined ? { gap: Number(el.dataset.gap) } : { room: el.dataset.floor };
    };

    // --- Cards --------------------------------------------------------------------------------------------------------------------------

    function chips(rows, current, press) {
      const box = node('div', null, 'card-chips');
      box.append(...rows.map(([value, text]) => {
        const b = node('button', text, 'card-chip');
        b.type = 'button';
        b.setAttribute('aria-pressed', String(value === current));
        b.addEventListener('click', () => press(value));
        return b;
      }));
      return box;
    }
    function materialChips(rows, current, press) {
      const box = node('div', null, 'card-swatches');
      box.append(...rows.map(m => dockButton(swatch(m), m.name, m === current, () => press(m))));
      return box;
    }
    /** Pull something up and down in a drawing whose vertical scale is `unit` px per metre. */
    function pull(handle, unit, start, limits, begin, move, done) {
      handle.addEventListener('pointerdown', event => {
        event.preventDefault();
        event.stopPropagation();
        begin();
        const from = event.clientY, was = start();
        const step = e => move(Math.max(limits[0], Math.min(limits[1], Math.round((was - (e.clientY - from) / unit()) / SNAP_M) * SNAP_M)));
        const end = e => { step(e); removeEventListener('pointermove', step); removeEventListener('pointerup', end); done(); };
        addEventListener('pointermove', step);
        addEventListener('pointerup', end);
      });
      handle.addEventListener('keydown', event => {
        const by = { ArrowUp: SNAP_M, ArrowDown: -SNAP_M }[event.key];
        if (!by) return;
        event.preventDefault();
        begin();
        move(Math.max(limits[0], Math.min(limits[1], Math.round((start() + by) / SNAP_M) * SNAP_M)));
        done();
      });
    }

    function elevation(face) {
      const m = wallOf(face), top = 2.9, W = Math.max(1.2, face.length), px = 1000;
      const view = sf('svg', { viewBox: `-60 -60 ${W * px + 120} ${top * px + 230}`, class: 'elevation', role: 'img', 'aria-label': '这面墙的立面' });
      const y = v => (top - v) * px;
      const paint = () => {
        const cut = [...face.doors.map(d => [d.from, 0, d.width, doorHeight(), '门']), ...face.windows.map(w => [w.from, w.sill, w.width, w.height, '窗'])];
        view.replaceChildren(
          sf('rect', { x: 0, y: 0, width: face.length * px, height: top * px, class: 'ele-wall' }),
          ...(m.mat === 'none' ? [] : [sf('rect', { x: 0, y: y(face.height), width: face.length * px, height: face.height * px, class: 'ele-finish', fill: `url(#ele-${m.id})` })]),
          ...cut.flatMap(([x, z, w, h, name]) => {
            const label = sf('text', { x: (x + w / 2) * px, y: y(z + h / 2) + 45, class: 'ele-label' });
            label.textContent = name;
            return [sf('rect', { x: x * px, y: y(z + h), width: w * px, height: h * px, class: `ele-hole is-${name === '门' ? 'door' : 'window'}` }), label];
          }));
        const p = pattern(m);
        p.id = 'ele-' + m.id;
        p.setAttribute('patternTransform', `translate(0 ${top * px})`);
        const defs = sf('defs'); defs.append(p); view.prepend(defs);
        const length = sf('text', { x: face.length * px / 2, y: top * px + 130, class: 'ele-size' });
        length.textContent = `${metres(face.length)} 米`;
        view.append(length);
        if (m.mat !== 'none') {
          const bar = sf('g', { class: 'ele-handle', tabindex: '0', role: 'slider', 'aria-label': '贴到多高', 'aria-valuemin': '0.3', 'aria-valuemax': '2.9', 'aria-valuenow': String(face.height) });
          const size = sf('text', { x: face.length * px / 2, y: y(face.height) - 40, class: 'ele-size is-height' });
          size.textContent = `${metres(face.height)} 米高`;
          bar.append(sf('rect', { x: -40, y: y(face.height) - 90, width: face.length * px + 80, height: 180, class: 'ele-grab' }),
            sf('line', { x1: 0, x2: face.length * px, y1: y(face.height), y2: y(face.height), class: 'ele-edge' }), size);
          pull(bar, () => view.getBoundingClientRect().height / (top + .23), () => face.height, [.3, top], remember, h => { setHeight(face, h); numbers(); paint(); }, Quote.later);
          view.append(bar);
        }
      };
      const line = node('p', null, 'card-figure');
      const numbers = () => {
        const net = m.mat === 'none' ? 0 : Math.max(0, face.length * face.height - face.doors.reduce((s, d) => s + d.width * Math.min(doorHeight(), face.height), 0)
          - face.windows.reduce((s, w) => s + w.width * Math.max(0, Math.min(w.sill + w.height, face.height) - Math.min(w.sill, face.height)), 0));
        line.replaceChildren(node('strong', `${metres(net)} ㎡`), node('span', m.mat === 'tile' ? `约 ${tiles(face, m)} 片，已扣门窗` : m.mat === 'none' ? '这面墙不做' : '已扣门窗'));
      };
      paint();
      numbers();
      return [view, line];
    }
    function wallCard(face) {
      const room = roomBy(face.room), out = [node('h3', `${room?.name || ''}的这面墙`), ...elevation(face)];
      if (face.mat !== 'none') out.push(chips(HEIGHTS.map(([h, name]) => [h, name]), HEIGHTS.find(([h]) => Math.abs(h - face.height) < .01)?.[0], h => { remember(); setHeight(face, h); Quote.later(); drawCard(); }));
      out.push(materialChips(WALLS_OF, wallOf(face), m => {
        remember();
        const same = tool.together ? figures().faces.filter(f => f.room === face.room) : [face];
        for (const f of same) paintFace(f, m);
        Quote.later(); sync();
      }));
      const both = node('label', null, 'card-check'), box = node('input');
      Object.assign(box, { type: 'checkbox', checked: tool.together });
      box.addEventListener('change', () => { tool.together = box.checked; });
      both.append(box, node('span', '整间的墙一起改'));
      out.push(both);
      return out;
    }
    function roomCard(room) {
      const out = [node('h3', room.name)], line = node('p', null, 'card-figure');
      line.append(node('strong', `${metres(room.area || room.measured)} ㎡`), node('span', room.edited ? '你填的面积' : room.within ? '已含在图上标的面积里' : room.noted !== null && Math.abs(room.noted - room.area) < .05 ? '图上标注的面积' : '按图量的面积'));
      out.push(line, materialChips(FLOORS, floorOf(room), m => { remember(); paintFloor(room, m); Quote.later(); sync(); }));
      out.push(node('p', '这间算作', 'card-label'), chips(USES, room.counts, group => { Quote.editRoom(room.id, { group }); }));
      const own = node('label', '面积不对？直接改', 'card-area'), input = node('input');
      Object.assign(input, { type: 'number', min: '0', step: 'any', inputMode: 'decimal', value: metres(room.area || room.measured) });
      input.setAttribute('aria-label', `${room.name} 面积`);
      input.addEventListener('keydown', e => { if (e.key === 'Enter') input.blur(); });
      input.addEventListener('change', () => { const n = Number(input.value); if (n > 0) Quote.editRoom(room.id, { area: n }); });
      own.append(input, node('span', '㎡'));
      out.push(own);
      return out;
    }
    function gapCard(gap) {
      const names = ['次卧', '主卧', '客厅', '餐厅', '过道', '玄关', '厨房', '卫生间', '阳台', '衣帽间', '储藏间'];
      const likely = gap.name || (gap.area > 7 ? '次卧' : gap.area > 2.5 ? '卫生间' : '过道');
      return [node('h3', '这里没有算进去'), node('p', `约 ${metres(gap.noted || gap.area)} 平方米，周围的墙差一小段没合拢。它是什么房间？`, 'card-label'),
        chips([...new Set([likely, ...names])].map(n => [n, n]), null, name => { tool.chosen = null; void Quote.addRoom(gap, name); }),
        chips([['no', '不是房间，不用算']], null, () => { tool.chosen = null; Quote.ignoreGap(gap); })];
    }

    /** A cut through the room: how high the slab is, where the ceiling hangs, and a person to compare with. */
    function sectionCard(zone) {
      const c = (mep.spec?.ceilings || []).find(r => r.name === zone.name);
      if (!c) return [];
      const slab = MepEngine.slabOf(mep.spec), px = 100, W = 420, base = slab * px + 26;
      const view = sf('svg', { viewBox: `0 0 ${W} ${base + 14}`, class: 'elevation section', role: 'img', 'aria-label': `${zone.name}的吊顶剖面` });
      const y = v => base - v * px;
      const paint = () => {
        const z = c.levelM ?? slab, soffit = c.kind === 'full' ? `M20 ${y(z)}H${W - 20}` : c.kind === 'band' ? `M20 ${y(z)}H95V${y(slab)}M${W - 20} ${y(z)}H${W - 95}V${y(slab)}` : '';
        view.replaceChildren(sf('path', { d: `M20 ${base}V${y(slab)}H${W - 20}V${base}`, class: 'section-wall' }), sf('path', { d: `M4 ${base}H${W - 4}`, class: 'section-floor' }),
          sf('path', { d: `M${W * .68} ${base}v-62m0 0l-13 62m13 -62l13 62m-13 -62v-52m-16 12l16 -8 16 8`, class: 'section-person' }), sf('circle', { cx: W * .68, cy: y(1.62), r: 11, class: 'section-person' }));
        if (c.kind === 'open') return;
        const bar = sf('g', { class: 'ele-handle', tabindex: '0', role: 'slider', 'aria-label': '吊顶高度', 'aria-valuemin': '2', 'aria-valuemax': String(slab), 'aria-valuenow': String(z) });
        const text = sf('text', { x: W * .3, y: y(z) + 22, class: 'section-size' });
        text.textContent = `离地 ${metres(z)} 米`;
        bar.append(sf('rect', { x: 10, y: y(z) - 14, width: W - 20, height: 28, class: 'ele-grab' }), sf('path', { d: soffit, class: 'section-soffit' }), text);
        pull(bar, () => view.getBoundingClientRect().height / ((base + 14) / px), () => c.levelM ?? slab, [2, slab], () => {}, h => { c.levelM = Math.round(h * 100) / 100; paint(); }, () => ctx.ceilingChanged());
        view.append(bar);
      };
      paint();
      return [node('h3', `${zone.name}的吊顶`), view, chips(CEILINGS.map(k => [k.kind, k.name]), c.kind, kind => { setCeiling(zone.name, kind); drawCard(); })];
    }
    function setCeiling(name, kind) {
      const c = (mep.spec?.ceilings || []).find(r => r.name === name);
      if (!c || c.kind === kind) return;
      c.kind = kind;
      if (kind === 'open') c.levelM = null;
      else if (c.levelM == null) c.levelM = MepEngine.usualLevel(ctx.doc.plan, name, mep.spec);
      ctx.ceilingChanged();
    }

    function drawCard() {
      const card = $('finish-card'), c = tool.chosen, face = c?.face && faceBy(c.face), room = c?.room && roomBy(c.room), gap = c?.gap !== undefined ? Quote.openGaps()[c.gap] : null;
      const zone = c?.ceiling && doc.plan?.zones.find(z => z.name === c.ceiling);
      const parts = on() ? (face ? wallCard(face) : room ? roomCard(room) : gap ? gapCard(gap) : []) : onCeiling() && zone && mep.view === '2d' ? sectionCard(zone) : [];
      card.hidden = !parts.length;
      if (card.hidden) { card.replaceChildren(); return; }
      const close = node('button', '×', 'card-close');
      close.type = 'button';
      close.setAttribute('aria-label', '关闭');
      close.addEventListener('click', () => { tool.chosen = null; sync(); });
      card.replaceChildren(close, ...parts);
      // never on top of the place it is about
      const spot = face ? [(face.a[0] + face.b[0]) / 2, (face.a[1] + face.b[1]) / 2] : gap ? gap.at : zone ? zone.center : shapeOf(c.room)?.center;
      const matrix = $('layout-canvas').getScreenCTM(), box = $('production-preview').getBoundingClientRect();
      if (spot && matrix && c.side === undefined) c.side = new DOMPoint(spot[0], -spot[1]).matrixTransform(matrix).x > box.left + box.width / 2;
      card.classList.toggle('is-left', Boolean(c.side));
    }

    /** material -> square metres it covers now */
    function usedMaterials() {
      const rows = figures(), used = new Map(), add = (m, area) => used.set(m, (used.get(m) || 0) + area);
      for (const r of rows?.rooms || []) if (r.group !== 'skip' && r.group !== 'bay') add(floorOf(r), r.area);
      for (const f of rows?.faces || []) add(wallOf(f), f.net);
      return used;
    }

    function drawSummary() {
      const box = $('finish-controls');
      box.hidden = !on() && !onCeiling();
      if (box.hidden) return;
      const busy = tool.brush || tool.lamp;
      $('finish-title').textContent = on() ? '材料' : '吊顶和灯';
      $('finish-level').hidden = on();
      if (on()) {
        const gaps = Quote.openGaps().length;
        $('finish-hint').textContent = !figures() ? '正在按图计算…' : gaps ? `有 ${gaps} 块地方没有算进去，图上橙色的就是，点一下补上。` : busy ? '在图上点或拖着刷，再点一次材料放下。' : '拿一种材料在图上刷；点墙看立面，点地面看这间。';
        return;
      }
      if (!mep.spec) return;
      $('finish-hint').textContent = busy ? '在图上点一下就放，再点一次放下。' : '点一间房看剖面，拖着吊顶线就能改高度。';
      const slab = MepEngine.slabOf(mep.spec);
      $('finish-level').replaceChildren(Quote.stepper('层高', slab, '米', .05, v => { mep.spec.slabHeightM = Math.max(2.5, Math.min(4.2, v)); ctx.ceilingChanged(); }));
    }

    // --- Mouse ---------------------------------------------------------------------------------------------------------------------------

    function paintStroke(event) {
      const target = targetOf(event);
      if (!target || target.gap !== undefined) return;
      const key = target.face || target.room;
      if (tool.stroke.done.has(key)) return;
      tool.stroke.done.add(key);
      if (apply(target)) { tool.stroke.changed = true; draw(); }
    }
    function lampRow(a, b) {
      const l = Math.hypot(b[0] - a[0], b[1] - a[1]), n = Math.max(2, Math.round(l / ROW_GAP_MM) + 1);
      return Array.from({ length: n }, (_, i) => [a[0] + (b[0] - a[0]) * i / (n - 1), a[1] + (b[1] - a[1]) * i / (n - 1)]);
    }
    function bind() {
      const stage = $('production-preview'), canvas = $('layout-canvas'), over = event => canvas.contains(event.target);
      stage.addEventListener('pointerdown', event => {
        if (!over(event) || state.busy || event.button !== 0) return;
        if (on() && tool.brush && targetOf(event)) {
          event.stopPropagation();
          remember();
          tool.stroke = { done: new Set(), changed: false };
          // one press inside a room with a wall material does the whole room; dragging on from a wall goes wall by wall
          paintStroke(event);
        } else if (onCeiling() && tool.lamp === 'row') {
          event.stopPropagation();
          tool.stroke = { from: drawingPoint(event) };
        }
      }, true);
      stage.addEventListener('pointermove', event => {
        if (onCeiling() && tool.stroke?.from) {
          const to = drawingPoint(event);
          $('layout-cursor').replaceChildren(...lampRow(tool.stroke.from, to).map(([x, y]) => sf('circle', { cx: x, cy: -y, r: 75, class: 'lamp-ghost' })));
          return;
        }
        if (!on()) { if (!$('finish-bubble').hidden) $('finish-bubble').hidden = true; return; }
        if (tool.stroke) { event.stopPropagation(); const el = document.elementFromPoint(event.clientX, event.clientY); if (el && canvas.contains(el)) paintStroke({ target: el }); }
        bubble(event, over(event) ? targetOf(event) : null);
      }, true);
      const lift = event => {
        const stroke = tool.stroke;
        if (!stroke) return;
        tool.stroke = null;
        if (stroke.from) {
          const to = drawingPoint(event);
          $('layout-cursor').replaceChildren();
          if (to && Math.hypot(to[0] - stroke.from[0], to[1] - stroke.from[1]) > 400) ctx.addLamps(lampRow(stroke.from, to));
          return;
        }
        if (stroke.changed) { Quote.later(); sync(); } else tool.undo.pop();
      };
      stage.addEventListener('pointerup', lift, true);
      stage.addEventListener('pointercancel', lift, true);
      stage.addEventListener('pointerleave', () => { $('finish-bubble').hidden = true; });
      let down = null;
      canvas.addEventListener('pointerdown', event => { down = [event.clientX, event.clientY]; });
      canvas.addEventListener('click', event => {
        if (onCeiling() && (tool.brush || tool.lamp === 'row')) event.stopImmediatePropagation();
        if (!down || Math.hypot(event.clientX - down[0], event.clientY - down[1]) > 5 || state.busy) return;
        if (on() && !tool.brush) { tool.chosen = targetOf(event); draw(); drawCard(); }
        if (onCeiling() && !tool.lamp && !event.target.closest('[data-mep]')) {
          const at = drawingPoint(event), zone = at && LayoutEngine.findZoneForPoint(doc.plan, at);
          if (!zone) return;
          if (tool.brush) setCeiling(zone.name, tool.brush.kind); else { tool.chosen = { ceiling: zone.name }; drawCard(); }
        }
      });
      addEventListener('keydown', event => {
        if (event.key !== 'Escape' || !(on() || onCeiling()) || event.target.closest?.('input,select')) return;
        if (tool.brush || tool.lamp || tool.chosen) { tool.brush = tool.chosen = null; tool.lamp = mep.quickKey = ''; sync(); status('已退出当前工具。'); }
      });
    }

    /** What the 3D view needs to show the chosen materials. */
    function forModel() {
      const rows = figures();
      if (!rows) return null;
      const floors = {}, faces = [];
      for (const r of rows.rooms) { const m = floorOf(r); floors[r.name] = { mat: m.mat, size: m.size }; }
      for (const f of rows.faces) {
        const room = shapeOf(f.room);
        if (!room || !['tile', 'panel'].includes(f.mat)) continue;
        const l = Math.hypot(f.b[0] - f.a[0], f.b[1] - f.a[1]), n = [-(f.b[1] - f.a[1]) / l, (f.b[0] - f.a[0]) / l];
        const side = inside([(f.a[0] + f.b[0]) / 2 + n[0] * 45, (f.a[1] + f.b[1]) / 2 + n[1] * 45], room.points) ? 1 : -1;
        faces.push({ ...f, size: wallOf(f).size, inward: [n[0] * side, n[1] * side], doorHeight: doorHeight() });
      }
      return { floors, faces };
    }

    /** Leaving the stage puts everything down. */
    function rest() { tool.brush = tool.chosen = tool.stroke = null; tool.lamp = ''; $('finish-bubble').hidden = true; }
    function refresh() { if (on()) ctx.rooms(); draw(); drawDock(); drawCard(); drawSummary(); $('layout-canvas').toggleAttribute('data-brush', Boolean((on() || onCeiling()) && (tool.brush || tool.lamp))); }

    /** A room chosen in the list opens like a room touched on the plan. */
    function choose(name) {
      const room = figures()?.rooms.find(r => r.name === name);
      tool.brush = null;
      tool.chosen = room ? { room: room.id } : null;
      sync();
    }
    const floorName = name => { const room = figures()?.rooms.find(r => r.name === name); return room ? floorOf(room).name : ''; };

    return { bind, refresh, draw, light, rest, undo, forModel, choose, floorName, canUndo: () => tool.undo.length > 0, reset: () => { rest(); tool.undo = []; }, FLOORS, WALLS: WALLS_OF };
  }
  return { create };
})();
