// @ts-check
'use strict';

/**
 * Quotation: from a finished plan straight to the company's list of materials with quantities, prices and an Excel file.
 *
 * Quantities come from the rooms of the current plan and the materials chosen on it (/api/quote). It reads like a
 * receipt: a number becomes a field only when it is touched. What was changed belongs to the project; prices belong to
 * the material and are remembered for the next one. A second floor is another sheet of the same drawing.
 */
const Quote = (() => {
  const fresh = () => ({ open: false, qty: {}, on: {}, prices: {}, edits: {}, settings: {}, finishes: { floors: {}, faces: {} }, area: null, perSquare: null, ignored: [], checked: false, floors: [] });
  const SETTINGS = [['doorHeight', '门洞高', '米', .05], ['windowHeight', '窗高（图上没标时）', '米', .05], ['sill', '窗台高（图上没标时）', '米', .05]];
  let own = fresh(), known = { prices: {}, perSquare: null }, result = null;
  let pricesRead = false, wanted = false, seq = 0, timer = 0, priceTimer = 0, picking = null, expanded = '';

  const money = n => n.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const plain = n => String(Math.round(n * 100) / 100);
  const post = async (path, body) => {
    const res = await fetch(path, { method: 'POST', headers: requestHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify(body) });
    if (!res.ok) throw new Error((await res.json().catch(() => null))?.error || '报价没有算出来，请再试一次。');
    return res;
  };

  // --- What is counted -----------------------------------------------------------------------------------------------

  const longLines = drawing => (drawing.original || []).filter(([a, b]) => Math.hypot(a[0] - b[0], a[1] - b[1]) >= 600).map(([a, b]) => [...a, ...b]);

  /** Rooms as they are now. A room whose size was changed here no longer has the area once written on the drawing. */
  function mainFloor() {
    const derived = BuildingModel.getDerivedSnapshot();
    const rooms = BuildingModel.getDerivedRooms('change').map(r => {
      const from = r.derivedFrom || [], base = state.base.get(from[0]);
      const was = base ? geometry(base).area : r.area;
      return { id: r.pinId || r.id, name: r.name, kind: r.kind, points: r.points, holes: r.holes || [], changed: from.length > 1 || Math.abs(was - r.area) > .03 * r.area };
    });
    const items = ProductionWorkflow.serialize()?.spec?.data?.items || [], toilets = items.filter(i => i.type === 'toilet');
    const squat = toilets.filter(i => LayoutEngine.isSquat(i)).length, spec = ProductionWorkflow.serialize()?.mep?.spec;
    return { rooms, walls: BuildingModel.getPlotFeatures('after').filter(f => WALLS.has(f.kind)).map(({ points, holes }) => ({ points, holes })),
      openings: derived?.activeOpenings || [], structures: state.features.filter(f => ['column', 'flue', 'pipe', 'bay-window'].includes(f.kind)),
      labels: state.drawing.labels, notes: state.drawing.areaNotes, lines: longLines(state.drawing), fixtures: toilets.length ? { toilet: toilets.length - squat, squat } : null,
      ceilings: spec?.ceilings || null, lights: (spec?.terminals || []).filter(t => t.system === 'lighting').map(t => ({ room: t.room, type: t.device_type })) };
  }

  /** Another sheet of the drawing, exactly as recognised. */
  function sheetFloor(title, data) {
    const of = (...kinds) => data.features.filter(f => kinds.includes(f.kind)), id = `${title}:`;
    return { title, rooms: of('room', 'balcony').map(f => ({ id: id + f.id, name: f.name || '房间', kind: f.kind, points: f.points, holes: f.holes || [] })),
      walls: data.features.filter(f => WALLS.has(f.kind)).map(({ points, holes }) => ({ points, holes })), openings: of('door', 'opening', 'window'),
      structures: of('column', 'flue', 'pipe', 'bay-window'), labels: data.labels, notes: data.areaNotes, lines: longLines(data), entrance: false };
  }

  function merge(parts) {
    const [first, ...more] = parts.map((p, i) => ({ ...p, title: i ? own.floors[i - 1].title : '' }));
    for (const part of more) {
      part.rows.forEach((row, i) => {
        const into = first.rows[i];
        into.qty = Math.round((into.qty + row.qty) * 100) / 100;
        into.used = into.used || row.used;
        into.basis.push(...row.basis.map(b => ({ ...b, name: b.name ? `${part.title} ${b.name}` : part.title })));
        into.note = [...new Set([...into.note.split('；'), ...row.note.split('；')].filter(Boolean))].join('；');
      });
      first.rooms.push(...part.rooms.map(r => ({ ...r, name: `${part.title} ${r.name}` })));
      first.fromNotes += part.fromNotes;
    }
    return first;
  }

  /** The figures are kept up to date wherever they are shown: in the quotation and while walls and floors are chosen. */
  const watched = () => own.open || ProductionWorkflow.stage() === 'finish';
  let updating = false, exporting = false;
  function exportState() {
    const btn = $('quote-export');
    btn.disabled = !result || updating || exporting;
    btn.textContent = updating ? '正在更新用量…' : exporting ? '正在导出…' : '导出报价单（Excel）';
  }
  async function refresh() {
    clearTimeout(timer);
    if (!watched() || !state.drawing || !BuildingModel.get()) return;
    updating = true; exportState();
    const mine = ++seq, common = { edits: own.edits, settings: own.settings, finishes: own.finishes };
    try {
      const parts = [];
      for (const floor of [mainFloor(), ...own.floors]) parts.push(await (await post('/api/quote', { ...floor, ...common })).json());
      if (mine !== seq || !watched()) return;
      result = merge(parts);
      // his own figure stands where no room was found, and it matches what is enclosed there: that room is simply added
      const sure = own.checked ? [] : result.uncounted.filter(u => u.sure && !u.floor);
      own.checked = true;
      if (sure.length) { await addRooms(sure.map(u => [u, u.name || '次卧'])); return; }
      for (const [key, price] of Object.entries(known.prices)) if (own.prices[key] === undefined) own.prices[key] = price;
      draw();
      ProjectStore.touch();
    } catch (err) {
      if (mine === seq) { result = null; draw(err.message); }
    } finally {
      if (mine === seq) { updating = false; exportState(); }
    }
  }
  /** Figures for the 3D view when somebody jumped past the step of walls and floors. */
  async function measure() {
    const revision = seq;
    try { const measured = merge([await (await post('/api/quote', { ...mainFloor(), edits: own.edits, settings: own.settings, finishes: own.finishes })).json()]); if (revision === seq && !watched()) result = measured; } catch {}
  }
  const later = () => { if (watched()) { seq++; updating = true; exportState(); clearTimeout(timer); timer = setTimeout(() => void refresh(), 160); } };

  async function addRooms(rows) {
    for (const [spot, name] of rows) {
      const after = { id: 'manual-' + state.next++, kind: name === '阳台' ? 'balcony' : 'room', name, points: spot.points, solid: false, evidence: '周围的墙差一小段没有合拢，按墙边补上', edited: true, reviewed: false };
      state.features.push(after);
      state.undo.push({ before: null, after });
    }
    WallWorkflow.syncModelFromStage1();
    await BuildingModel.deriveRooms({ immediate: true });
    await ProductionWorkflow.follow();
    status(`已补上 ${rows.map(([, name]) => name).join('、')}。`);
    await refresh();
  }

  // --- Rows as shown and exported --------------------------------------------------------------------------------------

  const shown = row => own.on[row.key] ?? (row.used || own.qty[row.key] > 0);
  const qtyOf = row => own.qty[row.key] ?? row.qty;
  const priceOf = row => own.prices[row.key] ?? own.prices[materialOf(row)] ?? null;
  /** The material on the dock that a line of the list is made of: all lines of one tile share its price. */
  function materialOf(row) {
    const size = row.name.match(/(\d+)×(\d+)/);
    if (size) return row.name.startsWith('地砖') ? `floor-tile-${size[1]}` : `wall-tile-${size[2]}`;
    return row.name === '地板' ? 'floor-wood-1200' : row.key === 'paint' ? 'wall-paint-0' : row.key === 'panel' ? 'wall-panel-1200' : '';
  }
  const amount = row => (priceOf(row) === null ? null : Math.round(qtyOf(row) * priceOf(row) * 100) / 100);
  const perSquare = () => own.perSquare ?? null;
  const floorArea = () => Math.round((result?.rooms || []).filter(r => r.group !== 'skip' && r.group !== 'bay').reduce((sum, r) => sum + r.area, 0) * 100) / 100;
  const packageArea = () => own.area ?? floorArea();
  function total() {
    const materials = (result?.rows || []).filter(shown).reduce((sum, row) => sum + (amount(row) || 0), 0);
    return materials + (perSquare() ? perSquare() * packageArea() : 0);
  }

  /** A number that reads as text and turns into a field when touched. `unit` stays beside it. */
  function figure(value, { title, unit = '', prefix = '', empty = '填写', css = '', commit }) {
    const b = node('button', value === null ? empty : `${prefix}${plain(value)}${unit ? ' ' + unit : ''}`, `figure ${css}${value === null ? ' is-empty' : ''}`);
    b.type = 'button';
    b.title = title;
    b.setAttribute('aria-label', `${title}${value === null ? '' : `，现在是 ${plain(value)}`}`);
    b.addEventListener('click', event => {
      event.stopPropagation();
      const input = node('input', null, 'figure-input');
      Object.assign(input, { type: 'number', min: '0', step: 'any', inputMode: 'decimal', value: value === null ? '' : plain(value) });
      input.setAttribute('aria-label', title);
      let done = false;
      const finish = keep => {
        if (done) return;
        done = true;
        const n = input.value.trim() === '' ? null : Number(input.value);
        if (keep && n !== value && (n === null || Number.isFinite(n) && n >= 0)) { commit(n); ProjectStore.touch(); }
        else input.replaceWith(b);
      };
      input.addEventListener('keydown', e => { e.stopPropagation(); if (e.key === 'Enter') finish(true); if (e.key === 'Escape') finish(false); });
      input.addEventListener('blur', () => finish(true));
      input.addEventListener('pointerdown', e => e.stopPropagation());
      b.replaceWith(input);
      input.focus();
      input.select();
    });
    return b;
  }
  /** The price that hangs on a material; the same wherever the material is shown. */
  function priceTag(m) {
    const unit = { floor: '㎡', wall: '㎡' }[m.on];
    return figure(own.prices[m.id] ?? known.prices[m.id] ?? null, { title: `${m.name} 每平方米单价`, prefix: '¥', unit: '', empty: `¥ / ${unit}`, css: 'price-tag', commit: n => { rememberPrice(m.id, n); draw(); } });
  }
  /** − value ＋ for something that is nudged rather than typed. */
  function stepper(title, value, unit, step, commit) {
    const box = node('div', null, 'stepper'), go = by => () => commit(Math.max(0, Math.round((value + by) * 100) / 100));
    const press = (text, by, label) => { const b = button(text, go(by), 'tool'); b.setAttribute('aria-label', label); return b; };
    box.append(node('span', title), press('−', -step, `${title}减少`), node('strong', `${plain(value)} ${unit}`), press('＋', step, `${title}增加`));
    return box;
  }

  function rememberPrice(key, value) {
    if (value === null) { delete own.prices[key]; delete known.prices[key]; } else own.prices[key] = known.prices[key] = value;
    pendingPrices[key] = value;
    clearTimeout(priceTimer);
    priceTimer = setTimeout(savePrices, 400);
  }
  let pendingPrices = {}, pendingSquare;
  function savePrices() {
    const body = { prices: pendingPrices, ...(pendingSquare === undefined ? {} : { perSquare: pendingSquare }) };
    pendingPrices = {}; pendingSquare = undefined;
    post('/api/quote-prices', body).catch(() => status('单价没有记住，下次可能要重新填。', true));
  }

  function itemRow(row) {
    const el = node('div', null, 'quote-row' + (expanded === row.key ? ' is-open' : ''));
    el.dataset.key = row.key;
    const name = node('button', null, 'quote-name');
    name.type = 'button';
    name.append(node('strong', row.name), node('span', row.place, 'quote-place'));
    name.setAttribute('aria-expanded', String(expanded === row.key));
    name.title = '点击查看计算依据，并在图上标出对应房间';
    name.addEventListener('click', () => { expanded = expanded === row.key ? '' : row.key; draw(); });
    if (row.basis.some(b => b.room)) name.append(node('span', expanded === row.key ? '收起定位' : '图上查看 ↗', 'quote-locate'));
    const typed = own.qty[row.key] !== undefined, sum = amount(row), shared = materialOf(row);
    const qty = figure(qtyOf(row), { title: `${row.place}${row.name} 数量`, unit: row.unit.replace('平方米', '㎡'), css: typed ? 'quote-qty is-typed' : 'quote-qty',
      commit: n => { if (n === null || n === row.qty) delete own.qty[row.key]; else own.qty[row.key] = n; draw(); } });
    const price = figure(priceOf(row), { title: `${row.name} 单价`, prefix: '¥', empty: '填单价', css: 'price-tag', commit: n => { rememberPrice(shared || row.key, n); draw(); } });
    const drop = node('button', '×', 'quote-drop');
    drop.type = 'button';
    drop.title = '这一项不报';
    drop.setAttribute('aria-label', `不报 ${row.place}${row.name}`);
    drop.addEventListener('click', () => { own.on[row.key] = false; draw(); ProjectStore.touch(); });
    el.append(name, qty, price, node('span', sum === null ? '' : money(sum), 'quote-sum'), drop);
    el.addEventListener('mouseenter', () => mark(row.basis.map(b => b.room)));
    el.addEventListener('mouseleave', () => mark(expandedRooms()));
    if (expanded === row.key) {
      const why = node('div', null, 'quote-why');
      for (const b of row.basis) why.append(node('p', [b.name, `${plain(b.qty)} ${row.unit}`, b.how].filter(Boolean).join('　')));
      if (row.note) why.append(node('p', row.note, 'muted'));
      if (!row.basis.length) why.append(node('p', '图上没有这一项，数量由你填。', 'muted'));
      if (typed) why.append(button(`改回算出来的 ${plain(row.qty)}`, () => { delete own.qty[row.key]; draw(); ProjectStore.touch(); }, 'subtle'));
      el.append(why);
    }
    return el;
  }

  const expandedRooms = () => (result?.rows.find(r => r.key === expanded)?.basis || []).map(b => b.room);
  const openGaps = () => (result?.uncounted || []).filter(u => !u.floor && !own.ignored.includes(u.at.join()));

  function section(title, rows, open = false, note = '') {
    const box = node('details', null, 'quote-section');
    box.dataset.section = title.replace(/\d+/g, '');
    box.open = $('quote-body').querySelector(`[data-section="${box.dataset.section}"]`)?.open ?? open;
    box.append(node('summary', title));
    if (note) box.append(node('p', note, 'muted'));
    box.append(...rows);
    return box;
  }

  function editRoom(id, patch) {
    own.edits[id] = { ...own.edits[id], ...patch };
    ProjectStore.touch();
    void refresh();
  }

  function sourceOf(r) {
    return r.edited ? '手动填写' : r.within ? '已含在图上标的面积里' : r.noted !== null && Math.abs(r.area - r.noted) < .05 ? '图上标注' : '按图测量';
  }

  function detailRows() {
    const change = key => n => { own.settings[key] = n; void refresh(); }, loss = node('div', null, 'stepper is-chips');
    loss.append(node('span', '瓷砖、地板加损耗'), ...[0, 5, 8].map(n => {
      const b = button(n ? `${n}%` : '不加', () => change('loss')(n), 'tool');
      b.setAttribute('aria-pressed', String(result.settings.loss === n));
      return b;
    }));
    return [loss, ...SETTINGS.map(([key, title, unit, step]) => stepper(title, result.settings[key], unit, step, change(key)))];
  }

  function packageLine() {
    const box = node('p', null, 'quote-package');
    box.append('每平方米 ', figure(perSquare(), { title: '套餐每平方米单价', prefix: '¥', empty: known.perSquare ? `¥${plain(known.perSquare)}` : '填单价', css: 'price-tag', commit: n => {
      own.perSquare = n; known.perSquare = pendingSquare = n;
      clearTimeout(priceTimer); priceTimer = setTimeout(savePrices, 400); draw();
    } }), '，按 ', figure(packageArea(), { title: '套餐计价面积', unit: '㎡', commit: n => { own.area = n; draw(); } }), ' 算',
      perSquare() ? node('strong', `　${money(perSquare() * packageArea())} 元`) : '');
    return box;
  }

  /** Fill the panel again without losing the place and the open sections. */
  function draw(problem = '') {
    const body = $('quote-body'), top = body.scrollTop;
    exportState();
    $('quote-floor').hidden = sheets().length < 2;
    ProductionWorkflow.finish?.refresh();
    if (!result) { body.replaceChildren(node('p', problem || '正在按图计算…', 'quote-wait')); $('quote-total').textContent = ''; return; }
    if (!own.open) return;
    const rows = result.rows.filter(shown), rest = result.rows.filter(r => !shown(r)), parts = [];
    const gaps = openGaps().length, odd = result.rooms.filter(r => r.noted !== null && !r.edited && !r.within && Math.abs(r.area - r.noted) >= .05);
    if (gaps) parts.push(node('p', `图上橙色的 ${gaps} 块没有算进去，点一下就能补上。`, 'quote-warn'));
    for (const r of odd) {
      const line = node('p', `${r.name}：图上标 ${plain(r.noted)} ㎡，量出来 ${plain(r.measured)} ㎡。`, 'quote-warn');
      line.append(button('用图上标的', () => editRoom(r.id, { area: r.noted }), 'tool'), button('按量的', () => editRoom(r.id, { area: r.area }), 'subtle'));
      parts.push(line);
    }
    if (result.fromNotes) parts.push(node('p', `图上有 ${result.fromNotes} 间标了面积，按你标的数算。`, 'quote-good'));
    for (const f of own.floors) {
      const line = node('p', `已加上「${f.title}」。`, 'quote-good');
      line.append(button('去掉', () => { own.floors = own.floors.filter(x => x !== f); void refresh(); }, 'subtle'));
      parts.push(line);
    }
    for (const group of new Set(rows.map(r => r.group))) {
      const box = node('section', null, 'quote-group'), sum = rows.filter(r => r.group === group).reduce((total, r) => total + (amount(r) || 0), 0);
      const head = node('h3', group);
      if (sum) head.append(node('span', money(sum)));
      box.append(head, ...rows.filter(r => r.group === group).map(itemRow));
      parts.push(box);
    }
    const add = node('div', null, 'quote-adds');
    add.append(...rest.map(r => button(`＋ ${r.place} ${r.name}${r.qty ? ` ${plain(r.qty)} ${r.unit.replace('平方米', '㎡')}` : ''}`, () => { own.on[r.key] = true; expanded = r.key; draw(); ProjectStore.touch(); }, 'subtle')));
    if (rest.length) parts.push(section(`再加一项（${rest.length}）`, [add]));
    parts.push(section('按平方包价', [packageLine()], Boolean(perSquare())), section('计算口径', detailRows()));
    body.replaceChildren(...parts);
    body.scrollTop = top;
    const sum = total();
    $('quote-total').textContent = sum ? `合计 ${money(sum)} 元` : `${rows.length} 项 · 室内 ${plain(floorArea())} ㎡`;
    mark(expandedRooms());
  }

  // --- On the plan ----------------------------------------------------------------------------------------------------

  const mark = ids => ProductionWorkflow.finish?.light(ids);

  // --- Sheets: one drawing often holds several plans ----------------------------------------------------------------------

  const sheets = () => (state.drawing?.scopes || []).filter(s => s.bounds && s.thumbnail?.length);

  /** Pictures of all plans in the drawing; resolves to the chosen one. */
  function pickSheet(title, note, rows, closable) {
    $('sheet-picker-title').textContent = title;
    $('sheet-picker-note').textContent = note;
    $('sheet-picker-close').hidden = !closable;
    return new Promise(resolve => {
      picking = resolve;
      $('sheet-picker-cards').replaceChildren(...rows.map(sheet => {
        const card = button(sheet.title, () => closePicker(sheet), 'tool sheet-choice'), [x0, y0, x1, y1] = sheet.bounds;
        const image = sf('svg', { viewBox: [x0, -y1, Math.max(1, x1 - x0), Math.max(1, y1 - y0)].join(' '), 'aria-hidden': 'true' });
        image.append(sf('path', { d: sheet.thumbnail.map(line => pathData(line)).join(''), 'vector-effect': 'non-scaling-stroke' }));
        card.prepend(image);
        return card;
      }));
      $('sheet-picker').hidden = false;
      $('sheet-picker-cards').querySelector('button')?.focus({ preventScroll: true });
    });
  }
  function closePicker(sheet = null) {
    $('sheet-picker').hidden = true;
    picking?.(sheet);
    picking = null;
  }

  async function offerSheets() {
    const rows = sheets(), source = state.source;
    if (!state.drawing?.needsRegion || rows.length < 2) return;
    const sheet = await pickSheet(`这份图里有 ${rows.length} 张平面，要用哪一张？`, '点一张就开始。之后随时可以换。', rows, true);
    if (sheet && state.source === source) void load(source, sheet.id, choiceValue($('unit')));
  }

  async function addFloor() {
    const source = state.source, used = new Set([state.drawing.baseScope, ...own.floors.map(f => f.scope)]);
    const sheet = await pickSheet('把哪一张平面也加进来？', '复式、跃层时，另一层也算进同一份报价。', sheets().filter(s => !used.has(s.id)), true);
    if (!sheet || state.source !== source || state.busy) return;
    state.busy = true;
    status(`正在识别「${sheet.title}」…`);
    try {
      const data = await fetchDrawing(source, sheet.id, choiceValue($('unit')));
      if (!data.features?.some(f => f.kind === 'room')) throw new Error('这一张里没有认出房间，请换一张。');
      own.floors.push({ ...sheetFloor(sheet.title.split(' · ').pop().trim(), data), scope: sheet.id });
      status(`已加上「${sheet.title}」。`);
    } catch (err) {
      status(err.message || '这一张没有加进来。', true);
    } finally {
      state.busy = false;
      WallWorkflow.sync();
      await refresh();
    }
  }

  // --- Panel --------------------------------------------------------------------------------------------------------------

  async function start() {
    if (state.busy || state.sketch || state.merge || !state.drawing || state.drawing.needsRegion || !state.box) return;
    wanted = false;
    if (!BuildingModel.get()) WallWorkflow.syncModelFromStage1();
    if (ProductionWorkflow.stage() !== 'finish') await ProductionWorkflow.goToStage('finish');
    if (ProductionWorkflow.stage() !== 'finish') return;
    own.open = true;
    sync();
    draw();
    await refresh();
    ProductionWorkflow.fit();
  }

  function close() {
    if (!own.open) return;
    own.open = false;
    sync();
    ProductionWorkflow.fit();
    ProjectStore.touch();
  }

  function sync() {
    const ready = Boolean(state.drawing && !state.drawing.needsRegion && !state.drawing.needsUnit && state.box);
    const visible = own.open && ready && ProductionWorkflow.stage() === 'finish';
    if (own.open && ready && !visible) own.open = false;                       // went on to another step: the panel makes room
    $('quote').hidden = !visible;
    $('workspace').dataset.quote = String(visible);
    $('quote-open').hidden = !ready;
    $('quote-open').setAttribute('aria-pressed', String(visible));
  }

  /** The stage of floors and walls has been entered. */
  async function enter() {
    result = null;
    draw();
    if (!pricesRead) {
      try {
        const res = await fetch('/api/quote-prices', { headers: requestHeaders() });
        if (res.ok) { known = await res.json(); pricesRead = true; }
      } catch {}
    }
    await refresh();
  }

  async function exportBook() {
    if (!result || state.busy || updating || exporting) return;
    const rows = result.rows.filter(shown).map(r => ({ group: r.group, place: r.place, name: r.name, unit: r.unit, qty: qtyOf(r), price: priceOf(r),
      note: own.qty[r.key] !== undefined ? '' : r.note, basis: own.qty[r.key] !== undefined ? [] : r.basis }));
    exporting = true; exportState();
    try {
      const res = await post('/api/quote-xlsx', { name: basename(), rows, rooms: result.rooms.filter(r => r.group !== 'skip').map(r => ({ name: r.name, area: r.area, perimeter: r.perimeter, source: sourceOf(r) })),
        package: perSquare() ? { price: perSquare(), area: packageArea() } : null });
      download(await res.blob(), basename() + '-硬装报价单.xlsx');
      const blank = rows.filter(r => r.price === null).length;
      status(`报价单已导出${blank && blank < rows.length ? `，还有 ${blank} 项没有单价` : ''}。`);
    } catch (err) {
      status(err.message, true);
    } finally {
      exporting = false; exportState();
    }
  }

  function bind() {
    $('quote-open').addEventListener('click', () => (own.open ? close() : void start()));
    $('quote-close').addEventListener('click', close);
    $('quote-export').addEventListener('click', () => void exportBook());
    $('quote-floor').addEventListener('click', () => void addFloor());
    $('sheet-picker-close').addEventListener('click', () => closePicker());
    $('quote-empty').addEventListener('click', () => { wanted = true; $('file').click(); });
    BuildingModel.subscribe(later);
  }

  /** A drawing has just been read: choose among its plans, or go straight to the quotation when that was asked for. */
  function loaded() {
    sync();
    if (state.drawing?.needsRegion) { void offerSheets(); return; }
    if (wanted) setTimeout(() => void start());
  }

  return {
    bind, start, close, sync, loaded, enter, measure, later, priceTag, stepper, editRoom, openGaps, active: () => own.open,
    figures: () => result, finishes: () => own.finishes,
    setFinishes: value => { own.finishes = value; later(); ProjectStore.touch(); },
    addRoom: (gap, name) => addRooms([[gap, name]]),
    ignoreGap: gap => { own.ignored.push(gap.at.join()); draw(); ProjectStore.touch(); },
    wants: () => wanted, forget: () => { wanted = false; },
    reset: () => { own = fresh(); result = null; expanded = ''; seq++; clearTimeout(timer); updating = false; closePicker(); sync(); },
    serialize: () => own,
    hydrate: data => {
      own = { ...fresh(), ...(data && typeof data === 'object' ? data : {}) };
      own.finishes = { floors: own.finishes?.floors || {}, faces: own.finishes?.faces || {} };
    },
  };
})();
