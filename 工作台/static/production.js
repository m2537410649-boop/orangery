'use strict';

// Unified real-time room-by-room layout workbench + on-demand CAD drafting & construction set export.
const ProductionWorkflow = (() => {
  let shots = [];
  const specKeys = ['rooms', 'items', 'doors'];
  const BOX_DEFAULTS = new Set(['wardrobe', 'shoe cabinet', 'bookcase']);
  const BOX_ONLY = new Set(['tv cabinet', 'cabinet', 'desk', 'shoe cabinet', 'bookcase', 'counter']);
  const catalog = new Map([
    ['bed', ['床', 1800, 2000]],
    ['bed set', ['床+床头柜', 2800, 2000]],
    ['sofa', ['沙发', 2400, 950]],
    ['sofa (L / with table)', ['L形沙发组', 3200, 2100]],
    ['coffee table', ['茶几', 1200, 650]],
    ['dining set', ['餐桌椅', 1600, 1350]],
    ['desk', ['书桌', 1200, 600]],
    ['wardrobe', ['衣柜', 1800, 600]],
    ['cabinet', ['定制柜', 1400, 400]],
    ['tv cabinet', ['电视柜', 2000, 400]],
    ['shoe cabinet', ['鞋柜', 1200, 380]],
    ['bookcase', ['书柜', 1400, 350]],
    ['nightstand', ['床头柜', 500, 450]],
    ['counter', ['厨房台面', 2000, 600]],
    ['stove', ['灶具', 750, 450]],
    ['fridge', ['冰箱', 750, 650]],
    ['sink', ['水槽', 750, 450]],
    ['toilet', ['马桶', 400, 700]],
    ['basin', ['洗手盆', 800, 500]],
    ['shower', ['淋浴区', 900, 900]],
    ['bathtub', ['浴缸', 1600, 780]],
    ['washing machine', ['洗衣机', 600, 600]],
    ['armchair', ['单人沙发', 850, 850]],
    ['lounge set', ['休闲桌椅', 1400, 800]],
  ]);
  const BACK_CYCLE = ['N', 'E', 'S', 'W'];

  // Explicit state containers (one place per responsibility instead of scattered `let`s):
  //   doc     - drawing / layout data of the session
  //   ui      - workflow stage, tool mode, selection and panel toggles
  //   camera  - 2D viewport
  //   pointer - in-flight pointer interactions
  //   mep     - Stage 4 (ceiling, lighting & MEP) state
  //   (activeRoom) null = whole house overview, otherwise zone.name
  const doc = { arranged: false, modelRev: 0, plan: null, spec: null, saved: null, draft: null, imported: null, result: null, checkView: null, catalogPieces: null, catalogDefaults: null };
  // Ceiling, water & power and the finished 3D view work on one MEP model; ui.phase says which of the three is open.
  const PHASES = ['ceiling', 'mep', 'model'];
  const PHASE_LAYERS = {
    ceiling: { ceilings: true, light: true, water: false, elec: false },
    mep: { ceilings: false, light: false, water: true, elec: true },
    model: { ceilings: true, light: true, water: true, elec: true },
  };
  const ui = { stage: '', phase: 'mep', viewTab: 'live', mode: '', selected: null, building: false, fontSize: 180, waterPick: '', waterAutoFilled: false, activeRoom: null, showClearances: true, showDoorZones: false, snapEnabled: true, liveValidation: null, activeQuickKey: '', autoLayoutRunning: false };
  const camera = { baseBox: null, cam: null, animFrame: 0 };
  const pointer = { dragItem: null, resizeItem: null, panState: null, suppressNextClick: false, lastPointerPt: null, lastPreviewBack: null, manualOrientLock: null };
  const pieceGeomCache = new Map();
  const pieceLoading = new Set();

  // Room-by-room & geomHash incremental subscription state
  const confirmedRooms = new Set();
  const roomLayoutSigs = new Map(); // pinId -> `${geomHash}:${category}`
  const dirtyRoomIds = new Set();   // pinIds needing layout refresh after upstream geometry change
  const roomLayoutSig = z => `${z.geomHash || ''}:${z.category || ''}`;
  const markRoomsApplied = zones => {
    for (const z of zones || []) {
      const pid = z.pinId || z.id;
      roomLayoutSigs.set(pid, roomLayoutSig(z));
      dirtyRoomIds.delete(pid);
    }
  };

  // Undo history of layout edits
  const history = [];

  const active = () => ui.stage !== '';
  const hasSpec = data => Boolean(data && (specKeys.some(key => data[key]?.length) || data.hvac));
  const unsaved = () => hasSpec(doc.spec?.data) && doc.spec.data !== doc.saved;
  const activeZone = () => (ui.activeRoom && doc.plan ? doc.plan.zones.find(z => z.name === ui.activeRoom) || null : null);
  // Stage 4 (ceiling, lighting & MEP) lives in mep-stage.js and owns the `mep` state container.
  const mepStage = MepStage.create({ finishes: () => finish.forModel(), doc, ui, camera, activeZone, fitAll, focusRoom, focusPlace, inputSpec, sync, textAt, wallFeatures, nameSpot,
    onEye: (eye, went) => void picturesPanel().then(panel => panel.standing(eye, went)) });
  const mep = mepStage.state;
  const {
    clearMepToolModes, finishMepPipeDraw, computeMepLayoutSig, ensureMepSpec, drawMepLayers,
    renderMepControls, syncMep3DStyleButtons, ensureMep3DMounted, abortBackgroundSolve, enterMep3DWithRise,
    leaveMep3DWithFlatten, jumpTo2DTerminal, renderMep3DPanels, solveMep3D,
  } = mepStage;

  const finish = FinishStage.create({ doc, ui, mep, sync, textAt, drawingPoint, activeZone, ceilingChanged, addLamps, rooms: () => renderRoomPanel() });

  // Panoramas belong to the 3D layer: where one stands is decided there, the right column shows and exports what is seen.
  let pictures = null, picturesFor = '';
  async function picturesPanel() {
    if (pictures) return pictures;
    const { createShots } = await import('/room-shots.js');
    const view3d = window.Mep3D;
    return pictures ||= createShots({
      host: $('shots-controls'), points: () => shots, touch: () => { renderRoomPanel(); ProjectStore.touch(); }, file: basename, headers: requestHeaders, status,
      view: { shoot: view3d.shoot, stand: view3d.stand, leave: () => view3d.setWalkMode(false), isWalking: view3d.isWalkMode, isNight: () => mep.night3d },
      describe: name => {
        const zone = doc.plan?.zones.find(z => z.name === name);
        const things = (doc.spec?.data?.items || []).filter(i => LayoutEngine.findZoneForPoint(doc.plan, i.at) === zone).map(i => i.label || LayoutEngine.TYPE_LABELS[i.type] || i.type);
        return { things: [...new Set(things)], area: zone?.area.toFixed(1), floor: finish.floorName(name) };
      },
    });
  }
  function syncPictures() {
    const on = ui.stage === 'mep' && ui.phase === 'model' && mep.view === '3d' && mep.style3d === 'interior';
    $('shots-controls').hidden = !on;
    if (on) $('mep-controls').hidden = true;
    const key = `${on && !mep.transitioning}|${mep.night3d}|${mep.walk3d}`;
    if (key !== picturesFor && on && !mep.transitioning) void picturesPanel().then(panel => panel.refresh());
    picturesFor = key;
  }

  function ceilingChanged() {
    MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
    mep.dirty = true;
    sync();
  }

  /** Several downlights at once, at the height of the ceiling of the room they fall into. */
  function addLamps(points) {
    const preset = MepEngine.QUICK_POINTS.find(p => p.key === 'downlight'), added = [];
    for (const at of points) {
      const zone = LayoutEngine.findZoneForPoint(doc.plan, at);
      if (!zone || !mep.spec) continue;
      const level = (mep.spec.ceilings || []).find(c => c.name === zone.name)?.levelM;
      mep.spec.terminals.push(MepEngine.snapTerminal({
        id: `LT-U${MepEdits.nextUserIndex(mep.spec.terminals)}`, asset: preset.asset, system: preset.system, role: 'outlet', device_type: preset.device_type,
        room: zone.name, p: [Math.round(at[0]), Math.round(at[1]), level ? Math.round(level * 1000) : preset.z], use: `${zone.name}·${preset.use}`,
        shortTag: preset.shortTag, basis: '用户手动增补点位',
      }, doc.plan, { zone }));
      added.push(zone.name);
    }
    if (!added.length) return;
    mep.selected = -1;
    mep.dirty = true;
    sync();
    status(`已在${added[0]}放了 ${added.length} 个筒灯，可以逐个拖动。`);
  }

  function inputSpec() {
    const rooms = doc.spec?.data?.rooms?.length
      ? doc.spec.data.rooms
      : (doc.plan ? doc.plan.zones.map(z => ({ name: z.name, label: z.center })) : []);
    const data = {
      ...(doc.spec?.data || {}),
      rooms,
      items: doc.spec?.data?.items || [],
      doors: doc.spec?.data?.doors || [],
    };
    const hvac = $('layout-hvac')?.value;
    if (hvac) data.hvac = hvac;
    return data;
  }

  /** The layout as it goes to the drawing: a room name without a place chosen by the user is placed clear of the furniture. */
  const drawingSpec = () => {
    const spec = inputSpec();
    return { ...spec, rooms: (spec.rooms || []).map(r => (r.override === true ? r : { name: r.name })), ceilings: shownCeilings() };
  };
  /** The ceilings as they are shown, whether somebody touched them or not: the drawing and the quotation follow the page. */
  const shownCeilings = () => (mep.spec?.ceilings || (doc.plan ? MepEngine.usualCeilings(doc.plan, $('layout-hvac')?.value) : []))
    .map(c => ({ name: c.name, kind: c.kind, levelM: c.kind === 'open' ? null : c.levelM, slabM: MepEngine.slabOf(mep.spec) }));

  const currentPair = () => {
    if (doc.imported) return doc.imported;
    return doc.draft?.dxf ? { dxf: doc.draft.dxf, record: doc.draft.record, name: '本次布置稿' } : null;
  };
  const hasApproval = record => {
    const c = record?.confirmation;
    return Boolean(c?.layout === true && c?.room_names === true && c.by?.trim() && c.basis?.trim());
  };
  // Pressing 「我已核对，生成…」 is the confirmation; the name is remembered, the basis says where it was checked
  const enteredApproval = () => ({
    checked: true,
    by: $('construction-by').value.trim(),
    basis: $('construction-basis').value.trim(),
  });
  const clearApproval = () => {
    let by = '';
    try { by = localStorage.getItem('atlas_confirm_by') || ''; } catch {}
    $('construction-by').value = by || window.WorkbenchUser || '';
    $('construction-basis').value = `工作台平面布置核对 ${new Date().toLocaleDateString('zh-CN')}`;
  };
  const invalidateDraft = () => {
    doc.draft = doc.result = doc.checkView = null;
    draftJob = null; ui.draftError = '';
    ui.viewTab = 'live';
    mep.dirty = true;
    clearApproval();
  };

  function resetSheetView() {
    const viewer = $('sheet-viewer'), image = $('production-preview-image');
    let zoom = 1, x = 0, y = 0, drag = null;
    function paint() {
      const limit = (v, size) => Math.sign(v) * Math.min(Math.abs(v), size * (zoom - 1) / 2);
      x = limit(x, viewer.clientWidth);
      y = limit(y, viewer.clientHeight);
      image.style.transform = `translate(${x}px,${y}px) scale(${zoom})`;
      viewer.classList.toggle('zoomed', zoom > 1);
      $('sheet-scale').textContent = Math.round(zoom * 100) + '%';
      $('sheet-minus').disabled = zoom <= 1;
      $('sheet-plus').disabled = zoom >= 8;
    }
    function scale(value, event) {
      const rect = viewer.getBoundingClientRect();
      const dx = event ? event.clientX - rect.left - rect.width / 2 : 0;
      const dy = event ? event.clientY - rect.top - rect.height / 2 : 0;
      const next = Math.max(1, Math.min(8, value));
      x = dx + (x - dx) * next / zoom;
      y = dy + (y - dy) * next / zoom;
      zoom = next;
      paint();
    }
    $('sheet-plus').onclick = () => scale(zoom * 1.4);
    $('sheet-minus').onclick = () => scale(zoom / 1.4);
    $('sheet-fit').onclick = () => scale(1);
    image.onwheel = e => { e.preventDefault(); scale(zoom * Math.exp(-e.deltaY * .002), e); };
    image.ondblclick = e => scale(zoom > 1 ? 1 : 2.5, e);
    image.title = '滚轮缩放，放大后拖动查看，双击放大或还原';
    image.onpointerdown = e => {
      if (e.button !== 0) return;
      image.setPointerCapture(e.pointerId);
      drag = {x: e.clientX - x, y: e.clientY - y};
    };
    image.onpointermove = e => {
      if (!drag) return;
      x = e.clientX - drag.x; y = e.clientY - drag.y;
      paint();
    };
    image.onlostpointercapture = () => { drag = null; };
    paint();
  }

  function reset() {
    abortBackgroundSolve();
    shots = []; picturesFor = ''; pictures?.forget();
    table.reset(); ui.auto = null; ui.fromSheet = false;
    finish.reset(); ui.phase = 'mep';
    ui.stage = ''; doc.arranged = false; doc.offers = null; doc.modelRev = 0; doc.plan = doc.spec = doc.saved = doc.draft = doc.imported = doc.result = doc.checkView = null;
    mep.layoutSig = ''; mep.base = null; mep.notice = ''; mep.undo = []; mep.mark = ''; mep.markBase = null;
    ui.verdict = null; ui.setProgress = null; ui.draftError = ''; draftJob = null;
    ui.mode = ''; ui.waterPick = ''; ui.waterAutoFilled = false; ui.selected = null; ui.building = false; ui.viewTab = 'live';
    ui.activeRoom = null; ui.activeQuickKey = ''; ui.autoLayoutRunning = false;
    mep.spec = null; mep.view = '2d'; mep.solving = false; mep.result = null; mep.dirty = true;
    mep.selected = -1; mep.selectedPipe = -1; mep.quickKey = ''; mep.waterPick = ''; mep.drawSys = '';
    mep.drawPts = []; mep.drawCursor = null;
    mep.drag = mep.dragPipeVtx = mep.dragRiser = mep.dragEquip = null;
    mep.tab3d = 'inspect'; mep.selected3d = null; mep.exploded3d = false; mep.isolated3d = false;
    mep.transitioning = false; mep.style3d = 'interior'; mep.night3d = false; mep.walk3d = false;
    if (mep.solveAbort) { try { mep.solveAbort.abort(); } catch {} mep.solveAbort = null; }
    if (mep.progTimer) { clearInterval(mep.progTimer); mep.progTimer = 0; }
    if ($('mep-3d-viewport')) $('mep-3d-viewport').classList.remove('visible');
    window.Mep3D?.reset();
    confirmedRooms.clear(); citronVariants.clear(); citronAllVariant = 0; roomLayoutSigs.clear(); dirtyRoomIds.clear();
    ui.liveValidation = null; camera.baseBox = camera.cam = null; pointer.dragItem = pointer.resizeItem = pointer.panState = null;
    pointer.lastPointerPt = null; pointer.lastPreviewBack = null; pointer.manualOrientLock = null;
    if (camera.animFrame) { cancelAnimationFrame(camera.animFrame); camera.animFrame = 0; }
    history.length = 0;
    clearApproval();
    if ($('layout-hvac')) $('layout-hvac').value = 'unknown';
    for (const [id, value] of [['mep-slab-h', String(HomeRules.SLAB_M)], ['mep-bath-drop', '0.25'], ['mep-water-mode', 'ceiling']]) {
      if ($(id)) $(id).value = value;
    }
    if ($('construction-water-enable')) $('construction-water-enable').checked = false;
    for (const id of ['water-inlet-x', 'water-inlet-y', 'water-heater-x', 'water-heater-y']) {
      if ($(id)) $(id).value = '';
    }
    sync();
  }

  // --- Project file ---
  function serialize() {
    return {
      spec: doc.spec, arranged: doc.arranged, offers: doc.offers || {}, modelRev: doc.modelRev, hvac: $('layout-hvac')?.value || 'unknown',
      shots,
      confirmed: [...confirmedRooms], layoutSigs: [...roomLayoutSigs], dirty: [...dirtyRoomIds],
      mep: mep.spec ? { spec: mep.spec, base: mep.base, layoutSig: mep.layoutSig } : null,
    };
  }

  function hydrate(saved) {
    if (!saved) return;
    shots = Array.isArray(saved.shots) ? saved.shots : [];
    doc.spec = doc.saved = saved.spec || null;
    if (doc.spec) doc.saved = doc.spec.data;
    doc.modelRev = saved.modelRev || 0;
    doc.arranged = Boolean(saved.arranged);
    doc.offers = saved.offers || {};
    if ($('layout-hvac')) $('layout-hvac').value = saved.hvac || 'unknown';
    for (const name of saved.confirmed || []) confirmedRooms.add(name);
    for (const [pin, sig] of saved.layoutSigs || []) roomLayoutSigs.set(pin, sig);
    for (const pin of saved.dirty || []) dirtyRoomIds.add(pin);
    if (saved.mep) { mep.spec = saved.mep.spec; mep.base = saved.mep.base; mep.layoutSig = saved.mep.layoutSig || ''; mep.dirty = true; }
  }

  function waterConfig() {
    if (!$('construction-water-enable').checked) return null;
    const ix = Number($('water-inlet-x').value), iy = Number($('water-inlet-y').value);
    const hx = Number($('water-heater-x').value), hy = Number($('water-heater-y').value);
    const hasInlet = $('water-inlet-x').value !== '' && $('water-inlet-y').value !== '' && Number.isFinite(ix) && Number.isFinite(iy);
    const hasHeater = $('water-heater-x').value !== '' && $('water-heater-y').value !== '' && Number.isFinite(hx) && Number.isFinite(hy);
    if (!doc.imported && mep.spec) {
      const source = mep.spec.terminals.find(t => t.id === 'W-IN');
      const heater = mep.spec.equipment?.find(t => t.id === 'WH-01') || mep.spec.terminals.find(t => t.id === 'WH-H');
      return source ? { inlet: source.p.slice(0, 2), heater: heater ? heater.p.slice(0, 2) : null, heater_side: 'S' } : { incomplete: true };
    }
    if (!hasInlet || !hasHeater) return { incomplete: true };
    return { inlet: [ix, iy], heater: [hx, hy], heater_side: $('water-heater-side').value || 'S' };
  }

  async function loadCatalog() {
    if (doc.catalogPieces) return;
    try {
      const res = await fetch('/api/catalog', { headers: requestHeaders() });
      if (res.ok) {
        const payload = await res.json();
        doc.catalogPieces = payload.pieces || {};
        doc.catalogDefaults = payload.defaults || {};
        for (const row of Object.values(doc.catalogDefaults)) {
          if (row?.name) pieceGeomCache.set(row.name, row);
        }
      }
    } catch {
      doc.catalogPieces = {};
      doc.catalogDefaults = {};
    }
    populatePieces();
    if (ui.stage === 'layout') drawMarks();
  }

  async function ensurePieceGeometry(name) {
    if (!name || pieceGeomCache.has(name) || pieceLoading.has(name)) return;
    pieceLoading.add(name);
    try {
      const res = await fetch('/api/catalog-piece?name=' + encodeURIComponent(name), { headers: requestHeaders() });
      if (res.ok) {
        const geom = await res.json();
        if (geom?.name) {
          pieceGeomCache.set(geom.name, geom);
          if (ui.stage === 'layout') drawMarks();
        }
      }
    } catch {}
    finally { pieceLoading.delete(name); }
  }

  function resolveVectorGeom(item) {
    if (!item) return null;
    if (item.piece) {
      const hit = pieceGeomCache.get(item.piece);
      if (hit) return hit;
      ensurePieceGeometry(item.piece);
    }
    if (BOX_ONLY.has(item.type)) return null;
    return doc.catalogDefaults?.[item.type] || null;
  }

  function populatePieces() {
    const type = $('layout-type')?.value;
    const select = $('layout-piece');
    if (!select) return;
    const rows = doc.catalogPieces?.[type] || [];
    select.replaceChildren(new Option(BOX_ONLY.has(type) ? '定制矩形框' : '自动按尺寸匹配', ''));
    for (const row of rows) {
      select.append(new Option(`${row.name}（${row.w}×${row.d}）`, row.name));
    }
    select.disabled = state.busy || (!rows.length && BOX_ONLY.has(type));
  }

  // --- Camera & Zoom ---
  function applyCamera() {
    const canvas = $('layout-canvas');
    if (!canvas || !camera.cam) return;
    canvas.setAttribute('viewBox', `${camera.cam.x.toFixed(1)} ${camera.cam.y.toFixed(1)} ${camera.cam.w.toFixed(1)} ${camera.cam.h.toFixed(1)}`);
    if (camera.baseBox && $('layout-zoomlevel')) {
      const pct = Math.round((camera.baseBox.w / camera.cam.w) * 100);
      $('layout-zoomlevel').textContent = pct + '%';
    }
    const scale = Math.abs(canvas.getScreenCTM()?.a || 0);
    if (scale) setScaleBar(scale, $('layout-scale-line'), $('layout-scale-distance'));
  }

  /** The sheet stays where it is when the layer changes: same place, same size, also between the two drawing surfaces. */
  function keepFrame(fromFirst) {
    const b = doc.plan?.bounds;
    if (!b) return;
    const before = camera.baseBox, seen = camera.cam;
    camera.baseBox = fitBoxForBounds(b.minX, b.maxX, b.minY, b.maxY, 0.07);
    if (fromFirst) {
      const [x, y, w, h] = state.box, moved = state.box.some((v, i) => Math.abs(v - state.fit[i]) > 1), aspect = camera.baseBox.w / camera.baseBox.h;
      const width = Math.max(w, h * aspect), height = width / aspect;
      camera.cam = moved ? { x: x + (w - width) / 2, y: y + (h - height) / 2, w: width, h: height } : { ...camera.baseBox };
    } else if (!seen || !before || Math.abs(before.w - seen.w) < 1 && Math.abs(before.x - seen.x) < 1 && Math.abs(before.y - seen.y) < 1) camera.cam = { ...camera.baseBox };
    applyCamera();
  }
  function giveFrameBack() {
    const { cam, baseBox } = camera;
    if (!cam || !baseBox || !state.fit) return;
    state.box = Math.abs(cam.w - baseBox.w) < 1 && Math.abs(cam.x - baseBox.x) < 1 && Math.abs(cam.y - baseBox.y) < 1 ? [...state.fit] : [cam.x, cam.y, cam.w, cam.h];
    syncView();
  }

  function animateCameraTo(target, duration = 220) {
    if (!target) return;
    if (camera.animFrame) { cancelAnimationFrame(camera.animFrame); camera.animFrame = 0; }
    if (!camera.cam || duration <= 0) {
      camera.cam = { ...target };
      applyCamera();
      return;
    }
    const start = { ...camera.cam };
    const t0 = performance.now();
    const step = now => {
      const p = Math.min(1, (now - t0) / duration);
      const ease = 1 - Math.pow(1 - p, 3);
      camera.cam = {
        x: start.x + (target.x - start.x) * ease,
        y: start.y + (target.y - start.y) * ease,
        w: start.w + (target.w - start.w) * ease,
        h: start.h + (target.h - start.h) * ease,
      };
      applyCamera();
      if (p < 1) camera.animFrame = requestAnimationFrame(step);
      else camera.animFrame = 0;
    };
    camera.animFrame = requestAnimationFrame(step);
  }

  function fitBoxForBounds(minX, maxX, minY, maxY, padFrac = 0.08) {
    const bw = Math.max(1000, maxX - minX);
    const bh = Math.max(1000, maxY - minY);
    const pad = Math.max(bw, bh) * padFrac;
    const rawW = bw + pad * 2;
    const rawH = bh + pad * 2;
    const canvas = $('layout-canvas');
    const rect = canvas?.getBoundingClientRect();
    if (rect && rect.width > 40 && rect.height > 40) {
      const aspect = rect.width / rect.height;
      let w = rawW, h = rawH;
      if (w / h < aspect) w = h * aspect;
      else h = w / aspect;
      const cx = (minX + maxX) / 2;
      const cy = -(minY + maxY) / 2;
      return { x: cx - w / 2, y: cy - h / 2, w, h };
    }
    return { x: minX - pad, y: -maxY - pad, w: rawW, h: rawH };
  }

  function fitAll(animate = true) {
    if (!doc.plan) return;
    const b = doc.plan.bounds;
    camera.baseBox = fitBoxForBounds(b.minX, b.maxX, b.minY, b.maxY, 0.07);
    animateCameraTo(camera.baseBox, animate ? 220 : 0);
  }

  function focusRoom(zone, animate = true) {
    if (!zone) { fitAll(animate); return; }
    const b = zone.bbox;
    const target = fitBoxForBounds(b.minX, b.maxX, b.minY, b.maxY, 0.24);
    animateCameraTo(target, animate ? 260 : 0);
  }

  /** Bring one place of the plan (mm) to the middle of the canvas, with enough around it to recognise the room. */
  function focusPlace([x, y]) {
    animateCameraTo(fitBoxForBounds(x - 1300, x + 1300, y - 1300, y + 1300, 0.1), 260);
  }

  function zoomBy(factor, clientX, clientY) {
    if (!camera.cam || !camera.baseBox) return;
    const canvas = $('layout-canvas');
    const newW = Math.max(camera.baseBox.w / 16, Math.min(camera.baseBox.w * 2.4, camera.cam.w * factor));
    const scale = newW / camera.cam.w;
    const newH = camera.cam.h * scale;
    let cx = camera.cam.x + camera.cam.w / 2, cy = camera.cam.y + camera.cam.h / 2;
    if (Number.isFinite(clientX) && Number.isFinite(clientY)) {
      const m = canvas.getScreenCTM();
      if (m) {
        const pt = new DOMPoint(clientX, clientY).matrixTransform(m.inverse());
        cx = pt.x; cy = pt.y;
      }
    }
    camera.cam = {
      x: cx - (cx - camera.cam.x) * scale,
      y: cy - (cy - camera.cam.y) * scale,
      w: newW,
      h: newH,
    };
    applyCamera();
  }

  function drawingPoint(event) {
    const canvas = $('layout-canvas'), matrix = canvas?.getScreenCTM();
    if (!matrix || !camera.cam) return null;
    const { x, y } = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
    return [Math.round(x), -Math.round(y)];
  }

  // --- Real-time Plan Analysis & Validation ---
  function rebuildPlan() {
    if (!BuildingModel.get()) { doc.plan = null; ui.liveValidation = null; return; }
    const prevActive = ui.activeRoom;
    doc.plan = LayoutEngine.analyzePlan(BuildingModel.toEffectiveFeatures(), doc.spec?.data?.rooms || []);
    if (prevActive && !doc.plan.zones.some(z => z.name === prevActive)) {
      ui.activeRoom = null;
    }
    const b = doc.plan.bounds;
    ui.fontSize = Math.max(115, Math.min(240, Math.max(b.w, b.h) * 0.014));
    runLiveValidation();
  }

  function runLiveValidation() {
    if (!doc.plan) { ui.liveValidation = null; return; }
    for (const item of doc.spec?.data?.items || []) {               // a shower floor or a vanity is redrawn at its new size and place
      const piece = item && LayoutEngine.tailoredPiece(item, doc.plan);
      if (piece && piece !== item.piece) item.piece = piece;
    }
    const known = ui.verdict && ui.verdict.spec === doc.spec ? ui.verdict : null;
    ui.liveValidation = LayoutEngine.validate(doc.plan, doc.spec?.data?.doors || [], doc.spec?.data?.items || [], known?.reasons, known?.notes);
    if (!known) requestVerdict();
  }

  // --- One set of hard rules: the drawing step's own, asked in the background after every change ---
  function doorPolys(doors) {
    return (doors || []).map(d => LayoutEngine.doorZoneGeom(d)).filter(z => z?.kind === 'swing').map(z => z.poly);
  }

  async function postSettle(items, doors, extra = {}) {
    const resp = await fetch('/api/settle-layout', {
      method: 'POST',
      headers: requestHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({
        features: wallFeatures(),
        spec: { rooms: doc.plan.zones.map(z => ({ name: z.name, label: z.center })), items, doors: doors || [] },
        doorPolys: doorPolys(doors),
        ...extra,
      }),
    });
    const out = await resp.json().catch(() => null);
    if (!resp.ok || !Array.isArray(out?.items)) throw new Error(out?.error || '布置检查未完成。');
    return out;
  }

  /** Before the drawings are made: the same remarks as in stage 3, plus whatever the drawing step left out. */
  function draftReport() {
    const rows = [];
    for (const [room, state] of ui.liveValidation?.roomStates || []) {
      for (const { msg } of [...state.errors, ...state.warnings]) rows.push(`· ${msg.includes(room) ? '' : `${room}：`}${msg}`);
    }
    return [...rows, ...(doc.draft?.report || '').split('\n').filter(Boolean)].join('\n') || '· 没有需要留意的地方。';
  }

  let verdictTimer = 0;
  function requestVerdict() {
    clearTimeout(verdictTimer);
    const spec = doc.spec;
    if (!doc.plan || !spec?.data?.items?.length) return;
    verdictTimer = setTimeout(async () => {
      const out = await postSettle(spec.data.items, spec.data.doors).catch(() => null);
      if (!out || doc.spec !== spec || !doc.plan) return;
      const reasons = spec.data.items.map(() => null), notes = spec.data.items.map(() => null);
      for (const row of out.issues) reasons[row.index] = row.reasons;
      for (const row of out.notes || []) notes[row.index] = row.texts;
      ui.verdict = { spec, reasons, notes };
      runLiveValidation();
      sync();
      if (!out.issues.length) prepareDraft();
    }, 220);
  }

  /** Make automatically placed furniture drawable; `only` = indices that may change (the rest is the user's). */
  async function settled(items, doors, only = null) {
    const out = await postSettle(items, doors, { fix: true, ...(only ? { fixOnly: only } : {}) }).catch(() => null);
    return out ? { items: out.items, changes: out.changes } : { items, changes: [] };
  }

  const changeNote = changes => (changes.length
    ? ` 已自动调整 ${changes.length} 件：${changes.slice(0, 3).map(c => c.text).join('、')}${changes.length > 3 ? '…' : ''}。` : '');

  async function fixAllConflicts() {
    const spec = doc.spec;
    if (!spec?.data?.items?.length || ui.autoLayoutRunning) return;
    ui.autoLayoutRunning = true; sync();
    try {
      const out = await postSettle(spec.data.items, spec.data.doors, { fix: true });
      if (doc.spec !== spec) return;
      history.push(doc.spec);
      doc.spec = { name: spec.name, data: { ...spec.data, items: out.items } };
      ui.selected = null;
      invalidateDraft();
      runLiveValidation();
      status(out.changes.length ? `冲突已处理。${changeNote(out.changes)}可点「撤销」恢复。` : '没有需要修正的冲突。');
    } catch (err) {
      status(err.message, true);
    } finally {
      ui.autoLayoutRunning = false; sync();
    }
  }

  // --- The CAD draft is prepared while the user is still looking at the layout, so the last stage opens at once ---
  let draftJob = null;             // { spec, rev, promise } of the draft being prepared
  let draftCeilings = '[]';        // the ceilings that draft was drawn with
  function prepareDraft() {
    if (doc.draft || doc.imported || !hasSpec(doc.spec?.data)) return null;
    const ceilings = JSON.stringify(shownCeilings());
    if (draftJob && draftJob.spec === doc.spec && draftJob.rev === doc.modelRev && draftJob.ceilings === ceilings) return draftJob.promise;
    const job = { spec: doc.spec, rev: doc.modelRev, ceilings, promise: null };
    draftJob = job;
    job.promise = (async () => {
      try {
        const res = await fetch('/api/workflow-layout', {
          method: 'POST', headers: requestHeaders({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ features: wallFeatures(), spec: drawingSpec() }),
        });
        const out = await res.json().catch(() => null);
        if (draftJob !== job || doc.spec !== job.spec || doc.modelRev !== job.rev) return;
        if (!res.ok || !out) { ui.draftError = out?.error || '布置稿未生成。'; return; }
        ui.draftError = '';
        doc.draft = out;
        draftCeilings = ceilings;
        doc.result = doc.checkView = null;
      } catch (err) {
        if (draftJob === job) ui.draftError = err.message || '布置稿未生成。';
      } finally {
        if (draftJob === job) { draftJob = null; sync(); }
      }
    })();
    return job.promise;
  }

  // --- SVG Rendering ---
  function drawBase() {
    const paths = document.createDocumentFragment();
    const visibleKinds = new Set([
      'wall', 'wall-load', 'wall-partition', 'column', 'beam', 'beam-edge',
      'flue', 'pipe', 'opening', 'door', 'window', 'bay-window',
    ]);
    for (const f of BuildingModel.toEffectiveFeatures()) {
      if (!visibleKinds.has(f.kind)) continue;
      const isSolid = f.solid || WALLS.has(f.kind) || ['column', 'flue', 'pipe'].includes(f.kind);
      const cls = `object kind-${f.kind}${isSolid ? ' solid' : ''}`;
      const attrs = { d: featurePath(f), class: cls, 'fill-rule': 'evenodd' };
      if (dashedBeam(f)) attrs['stroke-dasharray'] = '6 4';
      paths.append(sf('path', attrs));
    }
    $('layout-base').replaceChildren(paths);
    if (doc.plan) {
      const b = doc.plan.bounds;
      camera.baseBox = fitBoxForBounds(b.minX, b.maxX, b.minY, b.maxY, 0.07);
      if (!camera.cam) {
        camera.cam = { ...camera.baseBox };
        applyCamera();
      }
    }
  }

  function drawZonesOverlay() {
    const layer = $('layout-zones-overlay');
    if (!layer || !doc.plan) return;
    const frag = document.createDocumentFragment();
    for (const z of doc.plan.zones) {
      const d = 'M ' + z.points.map(p => `${p[0]} ${-p[1]}`).join(' L ') + ' Z';
      const isActive = ui.activeRoom === z.name;
      const isDimmed = Boolean(ui.activeRoom) && !isActive;
      const cls = `zone-poly kind-${z.kind}${isActive ? ' zone-active' : ''}${isDimmed ? ' zone-dimmed' : ''}`;
      const path = sf('path', { d, class: cls, 'data-zone': z.name });
      frag.append(path);
    }
    layer.replaceChildren(frag);
  }

  function drawOverlays() {
    const doorLayer = $('layout-door-zones');
    const clearLayer = $('layout-clearances');
    if (!doorLayer || !clearLayer) return;
    if (!ui.liveValidation || ui.stage !== 'layout') {
      doorLayer.replaceChildren();
      clearLayer.replaceChildren();
      return;
    }
    const dFrag = document.createDocumentFragment();
    if (ui.showDoorZones) {
      for (const dz of ui.liveValidation.doorZones) {
        const pts = dz.poly.map(p => `${p[0].toFixed(1)},${(-p[1]).toFixed(1)}`).join(' ');
        const ds = ui.liveValidation.doorStates[dz.index];
        const dim = Boolean(ui.activeRoom) && ds && !ds.rooms.includes(ui.activeRoom);
        dFrag.append(sf('polygon', { points: pts, class: dim ? 'furn-dimmed' : '' }));
      }
    }
    doorLayer.replaceChildren(dFrag);

    const SIDE_SHORT = { front: '前', back: '后', left: '左', right: '右' };
    const selItemIdx = (ui.selected && ui.selected.startsWith('items:')) ? Number(ui.selected.split(':')[1]) : -1;
    const focusIdx = pointer.dragItem ? pointer.dragItem.index : selItemIdx;

    const cFrag = document.createDocumentFragment();
    if (ui.showClearances) {
      for (const cl of ui.liveValidation.clearances) {
        // the whole home stays clean: free space shows for the piece in hand and inside the room one works in
        if (cl.index !== focusIdx && !ui.activeRoom) continue;
        const pts = cl.poly.map(p => `${p[0].toFixed(1)},${(-p[1]).toFixed(1)}`).join(' ');
        const dim = Boolean(ui.activeRoom) && cl.room !== ui.activeRoom;
        const kindCls = cl.kind === 'side' ? 'clearance-side' : 'clearance-primary';
        const cls = `${kindCls}${cl.blocked ? ' blocked' : ''}${dim ? ' furn-dimmed' : ''}`;
        cFrag.append(sf('polygon', { points: pts, class: cls }));
        // Show crisp mm & side tag on the selected/dragged item OR on any blocked clearance
        if (!dim && cl.center && (cl.index === focusIdx || cl.blocked)) {
          const prefix = SIDE_SHORT[cl.side] || '';
          const tagCls = `clearance-tag${cl.kind === 'side' ? ' side' : ''}${cl.blocked ? ' blocked' : ''}`;
          cFrag.append(textAt(`${prefix}${cl.depth}`, cl.center, 0.56, tagCls));
        }
      }
    }
    clearLayer.replaceChildren(cFrag);

    // Draw live 4-direction wall/item distance dimensions for the active selected item (when not placing)
    if (focusIdx >= 0 && !ui.mode && doc.spec?.data?.items?.[focusIdx]) {
      drawItemDistances(doc.spec.data.items[focusIdx], focusIdx);
    } else if (!ui.mode) {
      drawItemDistances(null, -1);
    }
  }

  function textAt(name, [x, y], sizeScale = 1, cls = '') {
    const attrs = { x, y: -y, 'font-size': Math.round(ui.fontSize * sizeScale) };
    if (cls) attrs.class = cls;
    const text = sf('text', attrs);
    text.textContent = name;
    return text;
  }

  function itemShape(item, itemState, dimmed, isSelected = false, itemIndex = -1) {
    const [x, y] = item.at, w = Number(item.w), d = Number(item.d);
    const rotation = item.back ? { N: 0, E: 90, S: 180, W: -90 }[item.back] : -Number(item.rot || 0);
    const cls = ['furn-item'];
    if (itemState?.status === 'error') cls.push('furn-error');
    else if (itemState?.status === 'warn') cls.push('furn-warn');
    if (dimmed) cls.push('furn-dimmed');

    const mark = sf('g', { class: cls.join(' ') });
    const frame = sf('g', { transform: `translate(${x} ${-y}) rotate(${rotation || 0})` });
    frame.append(sf('rect', { class: 'furn-hit', x: -w / 2, y: -d / 2, width: w, height: d }));

    const geom = resolveVectorGeom(item);
    if (geom && geom.w > 0 && geom.d > 0 && (geom.o || geom.i)) {
      const sx = (w / geom.w).toFixed(4);
      const sy = (d / geom.d).toFixed(4);
      const vg = sf('g', { transform: `scale(${sx} ${sy})` });
      if (geom.i) vg.append(sf('path', { class: 'furn-inner', d: geom.i }));
      if (geom.o) vg.append(sf('path', { class: 'furn-outer', d: geom.o }));
      frame.append(vg);
    } else {
      frame.append(
        sf('rect', { class: 'furn-outer', x: -w / 2, y: -d / 2, width: w, height: d }),
        sf('path', { class: 'furn-back-bar', d: `M ${(-w * 0.3).toFixed(1)} ${(-d / 2).toFixed(1)} H ${(w * 0.3).toFixed(1)}` })
      );
    }
    if (item.tall) {
      frame.append(sf('path', {
        class: 'layout-tall-x',
        d: `M ${-w / 2} ${-d / 2} L ${w / 2} ${d / 2} M ${w / 2} ${-d / 2} L ${-w / 2} ${d / 2}`,
      }));
    }
    // Render interactive CAD drag-to-resize handles on selected resizable cabinets/furniture
    if (isSelected && itemIndex >= 0 && LayoutEngine.RESIZE_BOUNDS?.[item.type]) {
      const hr = Math.max(48, Math.min(82, ui.fontSize * 0.38));
      const bar = Math.max(90, Math.min(180, ui.fontSize * 0.85));
      const thick = Math.max(36, Math.min(64, ui.fontSize * 0.30));
      const isEW = (item.back === 'E' || item.back === 'W');
      const handles = [
        { side: 'left', rx: -w / 2 - thick / 2, ry: -bar / 2, rw: thick, rh: bar, cur: isEW ? 'ns' : 'ew' },
        { side: 'right', rx: w / 2 - thick / 2, ry: -bar / 2, rw: thick, rh: bar, cur: isEW ? 'ns' : 'ew' },
        { side: 'front', rx: -bar / 2, ry: d / 2 - thick / 2, rw: bar, rh: thick, cur: isEW ? 'ew' : 'ns' },
        { side: 'back', rx: -bar / 2, ry: -d / 2 - thick / 2, rw: bar, rh: thick, cur: isEW ? 'ew' : 'ns' },
      ];
      for (const h of handles) {
        const el = sf('rect', {
          class: `furn-resize-handle resize-${h.cur}`,
          x: h.rx.toFixed(1),
          y: h.ry.toFixed(1),
          width: h.rw.toFixed(1),
          height: h.rh.toFixed(1),
          rx: (hr * 0.35).toFixed(1),
          'data-resize': h.side,
          'data-index': String(itemIndex),
        });
        frame.append(el);
      }
    }
    const label = item.label || catalog.get(item.type)?.[0] || LayoutEngine.TYPE_LABELS[item.type] || item.type;
    mark.append(frame, textAt(label, item.at, 0.72));
    return mark;
  }

  function nearestOpening(point) {
    const list = doc.plan?.openings || [];
    if (!list.length) return null;
    let best = null, bestDist = 700;
    for (const op of list) {
      const mid = op.mid || [(op.points[0][0] + op.points[op.points.length - 1][0]) / 2, (op.points[0][1] + op.points[op.points.length - 1][1]) / 2];
      const d = dist(point, mid);
      if (d < bestDist) {
        bestDist = d;
        best = {
          mid: [Math.round(mid[0]), Math.round(mid[1])],
          width: op.width || 850,
          horiz: op.horiz !== undefined ? op.horiz : true,
        };
      }
    }
    return best;
  }

  function doorShape(door, dimmed) {
    const [x, y] = door.at, type = door.type || 'swing';
    const r = Number(door.width) || 850;
    const mark = sf('g', { class: `layout-door-mark${dimmed ? ' furn-dimmed' : ''}` });
    mark.append(sf('circle', { class: 'door-hit', cx: x, cy: -y, r: Math.max(240, r * 0.45) }));
    if (type === 'slide') {
      const horiz = !door.hinge || door.hinge === 'W' || door.hinge === 'E';
      const d = horiz
        ? `M ${x - r / 2} ${-y - 35} H ${x + 40} M ${x - 40} ${-y + 35} H ${x + r / 2}`
        : `M ${x - 35} ${-y - r / 2} V ${-y + 40} M ${x + 35} ${-y - 40} V ${-y + r / 2}`;
      const hitD = horiz ? `M ${x - r / 2} ${-y} H ${x + r / 2}` : `M ${x} ${-y - r / 2} V ${-y + r / 2}`;
      mark.append(sf('path', { class: 'door-hit-stroke', d: hitD }), sf('path', { d }), textAt(door.label || '推拉门', [x, y], 0.68));
      return mark;
    }
    if (type === 'none') {
      const d = `M ${x - 240} ${-y} H ${x + 240} M ${x} ${-y - 240} V ${-y + 240}`;
      mark.append(
        sf('path', { class: 'door-hit-stroke', d }),
        sf('path', { d, 'stroke-dasharray': '5 4' }),
        textAt(door.label || '无门洞', [x, y], 0.68)
      );
      return mark;
    }
    const hinge = door.hinge || 'W', open = door.open || 'N';
    const horiz = hinge === 'W' || hinge === 'E';
    const hx = horiz ? (hinge === 'W' ? x - r / 2 : x + r / 2) : x;
    const hy = horiz ? y : (hinge === 'S' ? y - r / 2 : y + r / 2);
    const ox = horiz ? (hinge === 'W' ? hx + r : hx - r) : hx;
    const oy = horiz ? hy : (hinge === 'S' ? hy + r : hy - r);
    const vec = { N: [0, 1], S: [0, -1], E: [1, 0], W: [-1, 0] }[open] || [0, 1];
    const lx = hx + vec[0] * r, ly = hy + vec[1] * r;
    const cross = (ox - hx) * (ly - hy) - (oy - hy) * (lx - hx);
    const sweep = cross > 0 ? 0 : 1;
    const d = `M ${hx} ${-hy} L ${lx} ${-ly} A ${r} ${r} 0 0 ${sweep} ${ox} ${-oy}`;
    // Full swing sector + wide stroke hit area so clicking anywhere on the door leaf, arc, or threshold hits reliably
    mark.append(
      sf('path', { class: 'door-hit', d: d + ' Z' }),
      sf('path', { class: 'door-hit-stroke', d }),
      sf('path', { d })
    );
    if (door.label) mark.append(textAt(door.label, [(hx + lx + ox) / 3, (hy + ly + oy) / 3], 0.68));
    return mark;
  }

  function drawSnapGuides(guides) {
    const layer = $('layout-snap-guides');
    if (!layer) return;
    if (!guides?.length) { layer.replaceChildren(); return; }
    const nodes = [];
    for (const g of guides) {
      const cls = g.kind ? `guide-${g.kind}` : '';
      nodes.push(sf('line', { x1: g.x1, y1: -g.y1, x2: g.x2, y2: -g.y2, ...(cls ? { class: cls } : {}) }));
      if (g.label) {
        const mx = (g.x1 + g.x2) / 2, my = (g.y1 + g.y2) / 2;
        nodes.push(textAt(g.label, [mx, my], 0.58, `snap-tag${cls ? ' ' + cls : ''}`));
      }
    }
    layer.replaceChildren(...nodes);
  }

  function drawItemDistances(item, ignoreIndex) {
    const layer = $('layout-dims');
    if (!layer) return;
    if (!item || !doc.plan || ui.stage !== 'layout' || ui.viewTab !== 'live') {
      layer.replaceChildren();
      return;
    }
    const dims = LayoutEngine.measureDistances(item, doc.plan, doc.spec?.data?.items || [], ignoreIndex);
    if (!dims.length) { layer.replaceChildren(); return; }
    const tick = Math.max(45, ui.fontSize * 0.35);
    const nodes = [];
    for (const dm of dims) {
      const itemCls = dm.target === 'item' ? 'dim-item' : '';
      nodes.push(sf('line', {
        x1: dm.x1, y1: -dm.y1, x2: dm.x2, y2: -dm.y2,
        ...(itemCls ? { class: itemCls } : {}),
      }));
      const horiz = dm.dir === 'E' || dm.dir === 'W';
      if (horiz) {
        nodes.push(
          sf('line', { class: `dim-tick ${itemCls}`.trim(), x1: dm.x1, y1: -(dm.y1 - tick), x2: dm.x1, y2: -(dm.y1 + tick) }),
          sf('line', { class: `dim-tick ${itemCls}`.trim(), x1: dm.x2, y1: -(dm.y2 - tick), x2: dm.x2, y2: -(dm.y2 + tick) })
        );
      } else {
        nodes.push(
          sf('line', { class: `dim-tick ${itemCls}`.trim(), x1: dm.x1 - tick, y1: -dm.y1, x2: dm.x1 + tick, y2: -dm.y1 }),
          sf('line', { class: `dim-tick ${itemCls}`.trim(), x1: dm.x2 - tick, y1: -dm.y2, x2: dm.x2 + tick, y2: -dm.y2 })
        );
      }
      const mx = (dm.x1 + dm.x2) / 2, my = (dm.y1 + dm.y2) / 2;
      nodes.push(textAt(`${dm.distMm}`, [mx, my], 0.58, `dim-val ${itemCls}`.trim()));
    }
    layer.replaceChildren(...nodes);
  }

  function drawWaterMarks() {
    const layer = $('layout-water');
    if (!layer) return;
    const nodes = [];
    const ix = Number($('water-inlet-x').value), iy = Number($('water-inlet-y').value);
    if ($('water-inlet-x').value !== '' && $('water-inlet-y').value !== '' && Number.isFinite(ix) && Number.isFinite(iy)) {
      const g = sf('g', { class: 'water-inlet' });
      g.append(sf('circle', { cx: ix, cy: -iy, r: Math.max(140, ui.fontSize * 0.55) }), textAt('进户总阀', [ix, iy + ui.fontSize * 1.1], 0.85));
      nodes.push(g);
    }
    const hx = Number($('water-heater-x').value), hy = Number($('water-heater-y').value);
    if ($('water-heater-x').value !== '' && $('water-heater-y').value !== '' && Number.isFinite(hx) && Number.isFinite(hy)) {
      const g = sf('g', { class: 'water-heater' });
      const w = 420, h = 260;
      g.append(sf('rect', { x: hx - w / 2, y: -hy - h / 2, width: w, height: h }), textAt('热水器', [hx, hy + ui.fontSize * 1.1], 0.85));
      nodes.push(g);
    }
    layer.replaceChildren(...nodes);
  }

  /** Where a room's name has room: clear of furniture and of the lamp in the middle, the same place on every layer. */
  let spots = { items: null, plan: null, at: new Map() };
  function nameSpot(z) {
    const items = doc.spec?.data?.items || [];
    if (spots.plan !== doc.plan || spots.items !== items && !pointer.dragItem) spots = { items, plan: doc.plan, at: new Map() };
    if (spots.at.has(z.name)) return spots.at.get(z.name);
    const size = ui.fontSize, half = [...z.name].reduce((sum, ch) => sum + (ch > '⺀' ? size : size * .58), 0) / 2 + 50, up = size * .75, down = size * 1.7;
    const b = z.bbox, [cx, cy] = z.center, lamp = 210;
    const taken = items.filter(it => pointOK(it?.at) && Math.abs(it.at[0] - cx) < 9000 && Math.abs(it.at[1] - cy) < 9000).map(it => {
      const corners = LayoutEngine.itemCorners(it), xs = corners.map(p => p[0]), ys = corners.map(p => p[1]);
      return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
    });
    taken.push([cx - lamp, cy - lamp, cx + lamp, cy + lamp]);
    const step = Math.max(90, Math.min(b.maxX - b.minX, b.maxY - b.minY) / 22);
    let best = null, score = Infinity;
    for (let x = b.minX + half; x <= b.maxX - half; x += step) for (let y = b.minY + down; y <= b.maxY - up; y += step) {
      const d = Math.hypot(x - cx, (y - cy) * 1.4);
      if (d >= score || taken.some(t => x + half > t[0] && x - half < t[2] && y + up > t[1] && y - down < t[3])) continue;
      if ([[x - half, y + up], [x + half, y + up], [x - half, y - down], [x + half, y - down]].every(p => LayoutEngine.pointInZone(p, z))) { best = [x, y]; score = d; }
    }
    spots.at.set(z.name, best || [cx, cy + size * 1.2]);
    return spots.at.get(z.name);
  }

  function drawMarks() {
    const marks = $('layout-marks');
    if (!marks || !doc.plan) return;
    const nodes = [];
    const rooms = doc.spec?.data?.rooms || [], items = doc.spec?.data?.items || [], doors = doc.spec?.data?.doors || [];

    items.forEach((row, index) => {
      if (!pointOK(row.at) || !(row.w > 0 && row.d > 0)) return;
      const st = ui.liveValidation?.itemStates?.[index];
      const dim = Boolean(ui.activeRoom) && st?.room && st.room !== ui.activeRoom;
      const isSel = ui.selected === ('items:' + index);
      const mark = itemShape(row, st, dim, isSel, index);
      mark.dataset.mark = 'items:' + index;
      mark.classList.toggle('layout-selected', isSel);
      nodes.push(mark);
    });

    doors.forEach((row, index) => {
      if (!pointOK(row.at)) return;
      const ds = ui.liveValidation?.doorStates?.[index];
      const dim = Boolean(ui.activeRoom) && ds && !ds.rooms.includes(ui.activeRoom);
      const mark = doorShape(row, dim);
      mark.dataset.mark = 'doors:' + index;
      mark.classList.toggle('layout-selected', ui.selected === mark.dataset.mark);
      nodes.push(mark);
    });

    // Names lie on top: a zone's own name, or the one the user put on the plan
    for (const z of doc.plan.zones) {
      if (rooms.some(r => pointOK(r.label) && LayoutEngine.pointInZone(r.label, z))) continue;
      nodes.push(textAt(z.name, nameSpot(z), 1.0, `layout-source-label${ui.activeRoom && ui.activeRoom !== z.name ? ' furn-dimmed' : ''}`));
    }
    rooms.forEach((row, index) => {
      if (!pointOK(row.label)) return;
      const z = LayoutEngine.findZoneForPoint(doc.plan, row.label);
      const dim = Boolean(ui.activeRoom) && z && z.name !== ui.activeRoom;
      const mark = textAt(row.name, z && row.override !== true ? nameSpot(z) : row.label, 1.0, `layout-room-label${dim ? ' furn-dimmed' : ''}`);
      mark.dataset.mark = 'rooms:' + index;
      mark.classList.toggle('layout-selected', ui.selected === mark.dataset.mark);
      nodes.push(mark);
    });

    marks.replaceChildren(...nodes);
    drawZonesOverlay();
    drawOverlays();
    drawMepLayers();
    if (ui.stage === 'layout') $('layout-water').replaceChildren();
  }

  // --- Stage 4: Ceiling & MEP 2D Blueprint Layers + Controls + 3D Solver: see mep-stage.js ---

  // --- Left Room Panel & Right Room-Specific UI ---
  function roomInfo(z) {
    const info = node('span', null, 'layout-room-info');
    info.append(node('span', z.name, 'layout-room-name'), node('span', z.area.toFixed(1), 'layout-room-sub'));
    return info;
  }
  function renderRoomPanel() {
    const list = $('layout-room-list');
    if (!list || !doc.plan) return;
    const isMep = ui.stage === 'mep';
    const total = doc.plan.zones.length;
    $('layout-progress-badge').textContent = `${total} 间`;
    const lamp = t => t.system === 'lighting' && t.device_type !== 'switch';
    const counted = t => t.role === 'outlet' && (ui.phase === 'ceiling' ? lamp(t) : ui.phase === 'mep' ? t.system !== 'lighting' : false);
    // Contextual back-to-overview button: only appears when focused inside a room
    if ($('layout-overview-btn')) {
      $('layout-overview-btn').hidden = !ui.activeRoom;
    }

    const ceilMap = isMep && mep.spec ? new Map((mep.spec.ceilings || []).map(c => [c.name, c])) : null;
    const frag = document.createDocumentFragment();
    for (const z of [...doc.plan.zones].sort((p, q) => q.area - p.area)) {
      const btn = node('button', null, `layout-room-row${ui.activeRoom === z.name ? ' active' : ''}`);
      btn.type = 'button';
      if (ui.stage === 'finish') {
        btn.append(roomInfo(z), node('span', finish.floorName(z.name), 'layout-room-tag'));
      } else if (isMep && mep.spec) {
        const c = ceilMap?.get(z.name);
        const pts = (mep.spec.terminals || []).filter(t => t.room === z.name && counted(t)).length;
        const ceilLabel = !c || c.kind === 'open'
          ? '原顶'
          : Number(c.levelM ?? MepEngine.usualLevel(doc.plan, c.name, mep.spec)).toFixed(2);
        btn.dataset.state = pts > 0 || ui.phase === 'model' ? 'ok' : 'empty';
        btn.append(roomInfo(z), node('span', ui.phase === 'model' ? (shots.some(p => p.room === z.name) ? '全景' : '') : ui.phase === 'ceiling' ? ceilLabel : pts ? `${pts} 点` : '—', 'layout-room-tag'));
      } else {
        const rs = ui.liveValidation?.roomStates?.get(z.name);
        const count = rs?.itemIndices?.length || 0;
        const isConfirmed = confirmedRooms.has(z.name);
        const isDirty = dirtyRoomIds.has(z.pinId || z.id);
        const rowState = rs?.status === 'error' ? 'error'
          : isDirty ? 'warn'
          : rs?.status === 'warn' ? 'warn'
          : isConfirmed ? 'confirmed'
          : count > 0 ? 'ok' : 'empty';
        const tagText = rs?.status === 'error' ? `${rs.errors.length} 冲突`
          : isDirty ? '待重排'
          : rs?.status === 'warn' ? `${rs.warnings.length} 提醒`
          : isConfirmed ? '已确认'
          : count > 0 ? `${count} 件` : '—';
        btn.dataset.state = rowState;
        btn.append(roomInfo(z), node('span', tagText, 'layout-room-tag'));
      }
      btn.dataset.room = z.name;
      btn.addEventListener('click', () => selectRoom(z.name));
      frag.append(btn);
    }
    list.replaceChildren(frag);
  }

  function renderActiveRoomControls() {
    const zone = activeZone();
    const rs = zone ? ui.liveValidation?.roomStates?.get(zone.name) : null;
    if (zone) {
      const count = rs?.itemIndices?.length || 0;
      const entrySuffix = (zone.hasEntry && zone.category !== 'entry') ? ' · 含玄关' : '';
      $('layout-active-title').textContent = zone.name;
      $('layout-active-meta').textContent = `${zone.area.toFixed(1)}㎡ · ${count} 件${entrySuffix}`;
      $('layout-active-rename-row').hidden = false;
      if ($('layout-room-rename') !== document.activeElement) {
        $('layout-room-rename').value = zone.name;
      }
      if ($('layout-overview-actions')) $('layout-overview-actions').hidden = true;
      $('layout-room-actions').hidden = false;
      // Predictive room controls: show arrange when empty; show swap/complete/clear only when populated
      if ($('layout-citron-room')) $('layout-citron-room').hidden = count > 0;
      if ($('layout-citron-variant')) $('layout-citron-variant').hidden = count === 0;
      if ($('layout-citron-complete')) $('layout-citron-complete').hidden = count === 0;
      if ($('layout-clear-room')) $('layout-clear-room').hidden = count === 0;
      $('layout-quick-section').hidden = false;
      renderQuickChips(zone);
    } else {
      const totals = ui.liveValidation?.totals || { items: 0, doors: 0 };
      const entryHint = doc.plan?.entryAnchor ? ' · 已识别玄关' : '';
      $('layout-active-title').textContent = '全屋总览';
      $('layout-active-meta').textContent = `${doc.plan?.zones?.length || 0} 区 · ${totals.items} 件家具${entryHint}`;
      $('layout-active-rename-row').hidden = true;
      $('layout-room-actions').hidden = true;
      if ($('layout-overview-actions')) {
        $('layout-overview-actions').hidden = false;
        const btnAll = $('layout-citron-all');
        if (btnAll) {
          btnAll.textContent = ui.autoLayoutRunning
            ? '正在布置全屋…'
            : totals.items > 0 ? '换一套方案' : '自动生成全屋方案';
          btnAll.disabled = state.busy || ui.autoLayoutRunning;
        }
      }
      $('layout-quick-section').hidden = true;
    }

    // Live status badge in top bar
    const badge = $('layout-live-badge');
    if (badge && ui.liveValidation) {
      const errs = zone ? (rs?.errors?.length || 0) : ui.liveValidation.totals.errors;
      const warns = zone ? (rs?.warnings?.length || 0) : ui.liveValidation.totals.warnings;
      badge.hidden = false;
      badge.className = 'live-badge ' + (errs ? 'error' : warns ? 'warn' : 'ok');
      badge.textContent = errs ? `${errs} 处冲突` : warns ? `${warns} 处走道偏窄或门扇相碰` : '';
    }

    // Real-time issue list
    const ul = $('layout-live-issues');
    if (ul && ui.liveValidation) {
      const issues = [];
      if (zone && rs) {
        rs.errors.forEach(e => issues.push({ level: 'error', ...e }));
        rs.warnings.forEach(w => issues.push({ level: 'warn', ...w }));
      } else {
        for (const z of (doc.plan?.zones || [])) {
          const r = ui.liveValidation.roomStates.get(z.name);
          if (!r) continue;
          r.errors.forEach(e => issues.push({ level: 'error', room: z.name, ...e }));
          r.warnings.forEach(w => issues.push({ level: 'warn', room: z.name, ...w }));
        }
      }
      if (!issues.length) {
        ul.replaceChildren(node('li', zone ? '当前区域暂无冲突或净空提醒。' : '全屋当前暂无冲突或净空提醒。', 'live-issue ok'));
      } else {
        ul.replaceChildren(...issues.map(it => {
          const li = node('li', `${!zone && it.room && !it.msg.includes(it.room) ? `${it.room}：` : ''}${it.msg}`, `live-issue ${it.level}`);
          li.title = '点一下，看是哪一件';
          li.addEventListener('click', () => {
            if (it.room && ui.activeRoom !== it.room) selectRoom(it.room);
            if (it.mark) {
              ui.selected = it.mark;
              ui.mode = '';
              syncAuthor();
            }
          });
          li.tabIndex = 0;
          li.addEventListener('keydown', e => { if (e.key === 'Enter') li.click(); });
          return li;
        }));
      }
    }

    $('layout-fix-all').hidden = !ui.liveValidation?.itemStates?.some(s => s.errors.length);

    // Guided confirm / next room CTA
    const confirmBtn = $('layout-confirm-room');
    if (confirmBtn && doc.plan) {
      const nextUnconfirmed = doc.plan.zones.find(z => z.name !== ui.activeRoom && !confirmedRooms.has(z.name));
      if (!zone) {
        const firstUnconfirmed = doc.plan.zones.find(z => !confirmedRooms.has(z.name));
        confirmBtn.textContent = firstUnconfirmed
          ? `逐间核对（${firstUnconfirmed.name}）→`
          : '全屋已逐间核对';
        confirmBtn.hidden = !firstUnconfirmed;
      } else if (nextUnconfirmed) {
        confirmBtn.hidden = false;
        confirmBtn.textContent = `「${zone.name}」没问题 → 看下一间（${nextUnconfirmed.name}）`;
      } else {
        confirmBtn.hidden = false;
        confirmBtn.textContent = `「${zone.name}」没问题 → 返回全屋`;
      }
    }
  }

  function renderQuickChips(zone) {
    const box = $('layout-quick-chips');
    if (!box || !zone) return;
    const base = LayoutEngine.recommendedFor(zone.category);
    const presets = base.map(p => ({ ...p }));
    // Contextually surface & prioritize 玄关鞋柜 whenever this zone contains the entry door
    if (zone.hasEntry || zone.entryAnchor) {
      const rs = ui.liveValidation?.roomStates?.get(zone.name);
      const roomItems = (rs?.itemIndices || []).map(i => doc.spec?.data?.items?.[i]).filter(Boolean);
      const hasShoe = roomItems.some(it => it.type === 'shoe cabinet');
      const shoeIdx = presets.findIndex(p => p.type === 'shoe cabinet');
      const shoePreset = shoeIdx >= 0
        ? presets.splice(shoeIdx, 1)[0]
        : { type: 'shoe cabinet', label: '玄关鞋柜', w: 1200, d: 380, tall: true };
      shoePreset.suggested = !hasShoe;
      if (!hasShoe) presets.unshift(shoePreset);
      else presets.push(shoePreset);
    }
    box.replaceChildren(...presets.map(p => {
      const key = `${p.type}:${p.w}x${p.d}:${p.label}`;
      const btn = node('button', p.label, `quick-chip${p.suggested ? ' suggested' : ''}`);
      btn.type = 'button';
      btn.setAttribute('aria-pressed', String(ui.mode === 'furniture' && ui.activeQuickKey === key));
      btn.title = `${p.w}×${p.d} mm${p.tall ? ' · 到顶' : ''}`;
      btn.addEventListener('click', () => {
        if (ui.mode === 'furniture' && ui.activeQuickKey === key) {
          ui.mode = ''; ui.activeQuickKey = '';
          $('layout-cursor').replaceChildren();
          sync();
          return;
        }
        ui.activeQuickKey = key;
        pointer.manualOrientLock = null;
        if (catalog.has(p.type)) {
          $('layout-type').value = p.type;
          populatePieces();
        }
        $('layout-piece').value = p.piece || '';
        $('layout-width').value = p.w;
        $('layout-depth').value = p.d;
        $('layout-tall').checked = Boolean(p.tall);
        $('layout-label').value = p.label === (catalog.get(p.type)?.[0] || '') ? '' : p.label;
        ui.mode = 'furniture';
        ui.viewTab = 'live';
        ui.selected = null;
        sync();
        status(`已选择「${p.label}」(${p.w}×${p.d})，移到墙边自动贴墙转向，点一下即可放置。`);
      });
      return btn;
    }));
  }

  function selectRoom(roomName) {
    ui.activeRoom = roomName || null;
    ui.viewTab = 'live';
    ui.selected = null;
    mep.selected = -1;
    mep.selectedPipe = -1;
    const zone = activeZone();
    if (ui.stage === 'mep' && mep.view === '3d') {
      sync();
      window.Mep3D?.focusRoom(ui.activeRoom);
      status(zone
        ? mep.style3d === 'interior' ? `你在「${zone.name}」。拖动环视，点地面换位置，Esc 回到全屋。`
          : `三维视角已聚焦「${zone.name}」（${zone.area.toFixed(1)}㎡），拖动旋转视角，点「全屋」返回总览。`
        : '三维视角已切回全屋总览。');
      return;
    }
    focusRoom(zone, true);
    if (ui.stage === 'finish') { finish.choose(zone?.name); return; }
    sync();
    if (zone) {
      if (ui.stage === 'mep') {
        status(ui.phase === 'ceiling' ? `已聚焦「${zone.name}」，点房间调整吊顶，拖动灯具改变位置。` : `已聚焦「${zone.name}」，可拖动水口或插座。`);
        return;
      }
      status(`已聚焦「${zone.name}」（${zone.area.toFixed(1)}㎡），可直接拖拽微调、拖边伸缩柜体，或点右侧快捷添加。`);
    } else {
      status('已切换到全屋总览。点击左侧或图上任意区域即可聚焦微调。');
    }
  }

  async function renameActiveRoom(newName) {
    const zone = activeZone();
    const clean = (newName || '').trim();
    if (!zone || !clean || clean === zone.name) return;
    const oldCat = zone.category;
    const pid = zone.pinId || zone.id;
    const pinOf = z => z.pinId || z.id;
    const confirmedPins = new Set(doc.plan.zones.filter(z => confirmedRooms.has(z.name)).map(pinOf));
    history.push(doc.spec);
    BuildingModel.renamePin(pid, clean);
    // Reflect renamed room in Stage 1 state.features when linked to an original baseSpace
    const baseLink = BuildingModel.get()?.roomPins?.find(p => p.pinId === pid)?.baseSpaceId;
    if (baseLink) {
      const s1Idx = state.features.findIndex(f => f.id === baseLink);
      if (s1Idx >= 0) state.features[s1Idx] = { ...state.features[s1Idx], name: clean, edited: true, reviewed: false };
    }
    await BuildingModel.ensureDerived();
    doc.modelRev = BuildingModel.rev();
    if (doc.spec?.data?.rooms) {
      // An imported name for this room would win over the rename
      const others = doc.spec.data.rooms.filter(r => !pointOK(r.label) || !LayoutEngine.pointInZone(r.label, zone));
      doc.spec = { name: doc.spec?.name, data: { ...doc.spec.data, rooms: others } };
    }
    invalidateDraft();
    rebuildPlan();
    // Two rooms may now share a name and get numbered, so follow the room by its pin, never by the typed text
    const updatedZone = doc.plan?.zones?.find(z => pinOf(z) === pid);
    ui.activeRoom = updatedZone?.name || null;
    confirmedRooms.clear();
    for (const z of doc.plan?.zones || []) if (confirmedPins.has(pinOf(z))) confirmedRooms.add(z.name);
    if (doc.spec?.data?.rooms) {
      const overrides = doc.spec.data.rooms.filter(r => r?.override === true);
      const rooms = doc.plan.zones.map(z => overrides.find(r => pointOK(r.label) && LayoutEngine.pointInZone(r.label, z))
        || { name: z.name, label: z.center });
      doc.spec = { name: doc.spec?.name, data: { ...doc.spec.data, rooms } };
    }
    if (updatedZone && updatedZone.category !== oldCat) {
      dirtyRoomIds.add(pid);
      confirmedRooms.delete(updatedZone.name);
    } else if (updatedZone) {
      markRoomsApplied([updatedZone]);
    }
    sync();
    const shown = updatedZone?.name || clean;
    status(shown === clean
      ? `已将区域更名为「${clean}」（已同步到建筑底图模型），推荐家具已更新。`
      : `已将区域更名为「${clean}」；已有同名空间，此间显示为「${shown}」。`);
  }

  function clearCurrentRoom() {
    const zone = activeZone();
    if (!zone || !doc.plan) return;
    const existingItems = doc.spec?.data?.items || [];
    const keptItems = existingItems.filter(it => {
      if (!it || !pointOK(it.at)) return false;
      const z = LayoutEngine.findZoneForPoint(doc.plan, it.at);
      return !z || z.name !== zone.name;
    });
    if (keptItems.length === existingItems.length) {
      status(`「${zone.name}」当前没有已放置的家具。`);
      return;
    }
    history.push(doc.spec);
    doc.spec = { name: doc.spec?.name, data: { ...(doc.spec?.data || {}), items: keptItems } };
    confirmedRooms.delete(zone.name);
    ui.selected = null;
    invalidateDraft();
    runLiveValidation();
    sync();
    status(`已清空「${zone.name}」的家具。`);
  }

  // --- Citron (3rd Citrus AI Model) Native-Vector Autoregressive Layout ---
  const citronVariants = new Map();
  let citronAllVariant = 0;

  const serializeZoneForCitron = z => LayoutEngine.zoneRequest(z, doc.plan);

  function serializeSolidsForCitron() {
    return (doc.plan?.solids || []).map(s => ({ kind: s.kind, points: s.points })).filter(s => s.points?.length >= 3);
  }

  async function postCitron(payload) {
    const resp = await fetch('/api/citron-layout', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CAD-Workbench': '1' },
      body: JSON.stringify(payload),
    });
    const out = await resp.json().catch(() => null);
    if (!resp.ok) throw new Error(out?.error || '自动布置没有成功，请再点一次「换一套方案」。');
    if (!out || typeof out !== 'object') throw new Error('自动布置没有成功，请再点一次「换一套方案」。');
    return out;
  }

  // Current furniture outside the given rooms / current doors plus suggested ones at still-empty openings: used to
  // merge a finished model answer into whatever the layout looks like by then.
  function itemsOutside(roomPins) {
    return (doc.spec?.data?.items || []).filter(it => {
      const z = pointOK(it?.at) ? LayoutEngine.findZoneForPoint(doc.plan, it.at) : null;
      return !z || !roomPins.has(z.pinId || z.id);
    });
  }

  function withMissingDoors(suggested) {
    const doors = [...(doc.spec?.data?.doors || [])];
    for (const nd of suggested || []) {
      if (!doors.some(ed => pointOK(ed.at) && dist(ed.at, nd.at) < 480)) doors.push(nd);
    }
    return doors;
  }

  /** Every arrangement the program proposed stays in the project beside the one the user kept: that difference is the only
   *  evidence of what this user likes (端到端识别/bench/what_was_kept.py). */
  function noteOffer(zones, items) {
    const offers = doc.offers ||= {};
    for (const z of zones) {
      const mine = items.filter(i => LayoutEngine.findZoneForPoint(doc.plan, i.at) === z).map(({ type, at, w, d, back }) => ({ type, at: at.map(Math.round), w, d, back }));
      if (mine.length) offers[z.name] = [...(offers[z.name] || []), mine].slice(-8);
    }
  }

  async function citronArrangeRoom(action = 'fresh') {
    const zone = activeZone();
    if (!zone || !doc.plan || ui.autoLayoutRunning) return;
    const snapshotRev = doc.modelRev;
    ui.autoLayoutRunning = true;
    sync();
    const prevV = citronVariants.has(zone.name) ? citronVariants.get(zone.name) : -1;
    const v = (action === 'variant') ? prevV + 1 : Math.max(0, prevV);
    citronVariants.set(zone.name, v);

    const existingItems = doc.spec?.data?.items || [];
    const existingDoors = doc.spec?.data?.doors || [];
    // Ensure openings have suggested doors for collision avoidance
    const newDoors = LayoutEngine.suggestDoors(zone, existingDoors), mergedDoors = [...existingDoors, ...newDoors];
    const doorPolys = mergedDoors.map(d => LayoutEngine.doorZoneGeom(d)?.poly).filter(Boolean);

    const otherItems = [];
    const roomItems = [];
    for (const it of existingItems) {
      if (!it || !pointOK(it.at)) continue;
      const z = LayoutEngine.findZoneForPoint(doc.plan, it.at);
      if (z && z.name === zone.name) roomItems.push(it);
      else otherItems.push(it);
    }

    const lockedItems = (action === 'complete') ? roomItems : [];
    status(`正在为「${zone.name}」换一个方案…`);
    try {
      const out = await postCitron({
        mode: 'room',
        zone: serializeZoneForCitron(zone),
        zones: doc.plan.zones.map(serializeZoneForCitron),
        solids: serializeSolidsForCitron(),
        door_polys: doorPolys,
        other_items: otherItems,
        locked_items: lockedItems,
        variant: v,
      });
      if (doc.modelRev !== snapshotRev || ui.stage !== 'layout') return;
      // The user may have edited other rooms while the model was computing: replace this room only
      const doors = withMissingDoors(newDoors);
      const others = itemsOutside(new Set([zone.pinId || zone.id])), fresh = out.items || [];
      const { items, changes } = await settled([...others, ...fresh], doors, fresh.map((_, i) => others.length + i));
      if (doc.modelRev !== snapshotRev || ui.stage !== 'layout') return;
      history.push(doc.spec);
      doc.spec = {
        name: doc.spec?.name || '自动布置',
        data: {
          ...(doc.spec?.data || {}),
          rooms: inputSpec().rooms,
          items: [...itemsOutside(new Set([zone.pinId || zone.id])), ...items.slice(others.length)],
          doors,
        },
      };
      ui.selected = null; ui.mode = ''; ui.activeQuickKey = '';
      noteOffer([zone], doc.spec.data.items);
      markRoomsApplied([zone]);
      invalidateDraft();
      runLiveValidation();
      status(`「${zone.name}」已换成新方案（${items.length - others.length} 件家具）。${changeNote(changes)}`);
    } catch (err) {
      if (doc.modelRev !== snapshotRev || ui.stage !== 'layout') return;
      status(`「${zone.name}」这次没有排出来，原来的家具没有动。请再点一次。`, true);
    } finally {
      ui.autoLayoutRunning = false;
      sync();
    }
  }

  async function citronArrangeAll(opts = {}) {
    if (!doc.plan || ui.autoLayoutRunning) return;
    const silentAuto = Boolean(opts.silentAuto);
    doc.arranged = true;                             // from now on an empty plan is the user's choice
    const snapshotRev = doc.modelRev;
    ui.autoLayoutRunning = true;
    sync();
    const allDoors = doc.plan.zones.reduce((doors, z) => [...doors, ...LayoutEngine.suggestDoors(z, doors)], []);
    const doorPolys = allDoors.map(d => LayoutEngine.doorZoneGeom(d)?.poly).filter(Boolean);
    const v = silentAuto ? 0 : citronAllVariant++;
    if (silentAuto) citronAllVariant = 1;
    status(silentAuto
      ? `正在自动布置 ${doc.plan.zones.length} 间房…`
      : `正在为 ${doc.plan.zones.length} 间房换一套方案…`);
    try {
      const out = await postCitron({
        mode: 'apartment',
        zones: doc.plan.zones.map(serializeZoneForCitron),
        solids: serializeSolidsForCitron(),
        door_polys: doorPolys,
        variant: v,
      });
      // Abort silently if user switched drawings, left layout stage, or manually placed furniture during auto-start
      if (doc.modelRev !== snapshotRev || ui.stage !== 'layout' || (silentAuto && doc.spec?.data?.items?.length)) {
        return;
      }
      const { items, changes } = await settled(out.items || [], allDoors);
      if (doc.modelRev !== snapshotRev || ui.stage !== 'layout' || (silentAuto && doc.spec?.data?.items?.length)) return;
      for (const z of doc.plan.zones) citronVariants.set(z.name, v);
      if (!silentAuto) history.push(doc.spec);
      doc.spec = {
        name: `自动布置 方案 ${(v % 6) + 1}`,
        data: {
          ...(doc.spec?.data || {}),
          rooms: doc.plan.zones.map(z => ({ name: z.name, label: z.center })),
          items,
          doors: allDoors,
        },
      };
      ui.selected = null; ui.mode = ''; ui.activeQuickKey = '';
      noteOffer(doc.plan.zones, items);
      markRoomsApplied(doc.plan.zones);
      invalidateDraft();
      runLiveValidation();
      status(`${silentAuto ? '全屋家具已自动布置好' : '已换一套全屋方案'}（${items.length} 件）。${changeNote(changes)}点一件就能改，点房间可以单独重排。`);
    } catch (err) {
      if (doc.modelRev !== snapshotRev || ui.stage !== 'layout' || (silentAuto && doc.spec?.data?.items?.length)) {
        return;
      }
      // The doors are placed all the same, and what stood there stays: nobody is stopped here
      history.push(doc.spec);
      doc.spec = { name: doc.spec?.name || '全屋布置', data: { ...inputSpec(), doors: doc.spec?.data?.doors?.length ? doc.spec.data.doors : allDoors } };
      invalidateDraft();
      runLiveValidation();
      status('家具这次没有自动排出来。请点「换一套方案」再试一次，也可以从右侧自己放。', true);
    } finally {
      ui.autoLayoutRunning = false;
      sync();
    }
  }

  // --- The finished set ---
  function renderConstructionResult() {
    $('construction-result').hidden = !doc.result;
    if (!doc.result) return;
    table.renderNotes(doc.result.todo);
    $('construction-audit').textContent = doc.result.checkSummary || '';
    const main = doc.result.files.filter(name => !name.includes('/')), extra = doc.result.files.length - main.length;
    $('construction-files').replaceChildren(...main.map(name => node('li', name)), node('li', `过程文件（${extra} 个，留底用）`));
  }

  const expertTools = () => { try { return localStorage.getItem('atlas_expert') === '1'; } catch { return false; } };
  const STAGE_ORDER = ['review', 'wall', 'layout', 'finish', 'ceiling', 'mep', 'model', 'construction'];

  function currentGlobalStage() {
    if (ui.stage) return ui.stage === 'mep' ? ui.phase : ui.stage;
    if (WallWorkflow.active()) return 'wall';
    return 'review';
  }

  function syncTopbarStages() {
    const loaded = Boolean(state.drawing && !state.drawing.needsRegion && state.box);
    const cur = currentGlobalStage();
    const curIdx = STAGE_ORDER.indexOf(cur);
    const nav = $('stage-stepper');
    if (nav) {
      nav.hidden = !loaded;
      const locked = state.busy || Boolean(state.sketch || state.merge);
      for (const btn of nav.querySelectorAll('.stage-step')) {
        const st = btn.dataset.stage;
        const idx = STAGE_ORDER.indexOf(st);
        const isCurrent = st === cur;
        btn.setAttribute('aria-current', isCurrent ? 'step' : 'false');
        btn.classList.toggle('is-done', idx < curIdx);
        btn.disabled = locked || !loaded;
      }
    }
    // Context-aware topbar right: show Stage-1 recognition engine controls ONLY in Stage 1
    const engineBar = $('engine-bar');
    if (engineBar) engineBar.hidden = cur !== 'review' || !expertTools();
    Quote.sync();
  }

  function syncWaterFromMepToConstruction() {
    if (!mep.spec) return;
    const win = (mep.spec.terminals || []).find(t => t.id === 'W-IN');
    const wh = (mep.spec.equipment || []).find(e => e.id === 'WH-01') ||
      (mep.spec.terminals || []).find(t => t.id === 'WH-H');
    const ixEl = $('water-inlet-x'), iyEl = $('water-inlet-y');
    const hxEl = $('water-heater-x'), hyEl = $('water-heater-y');
    if (!ixEl || !iyEl || !hxEl || !hyEl) return;
    const emptyInlet = ixEl.value === '' && iyEl.value === '';
    const emptyHeater = hxEl.value === '' && hyEl.value === '';
    if (win?.p && (emptyInlet || ui.waterAutoFilled)) {
      ixEl.value = String(Math.round(win.p[0]));
      iyEl.value = String(Math.round(win.p[1]));
      ui.waterAutoFilled = true;
    }
    if (wh?.p && (emptyHeater || ui.waterAutoFilled)) {
      hxEl.value = String(Math.round(wh.p[0]));
      hyEl.value = String(Math.round(wh.p[1]));
      ui.waterAutoFilled = true;
    }
  }

  function reconcileDoorsForPlan(prevDoors, keptItems) {
    const nextDoors = (prevDoors || []).filter(d => {
      if (!d || !pointOK(d.at)) return false;
      return (doc.plan.openings || []).some(op => dist(op.mid, d.at) < 550) || Boolean(LayoutEngine.findZoneForPoint(doc.plan, d.at));
    });
    for (const z of doc.plan.zones) {
      nextDoors.push(...LayoutEngine.suggestDoors(z, nextDoors));
    }
    return nextDoors;
  }

  // Subscribe strictly to BuildingModel.rev & derived room geomHash (zero guessing glue).
  async function syncFromBuildingModel() {
    await BuildingModel.ensureDerived();
    const rev = BuildingModel.rev();
    if (doc.plan && doc.modelRev === rev) {
      return { changed: false, dirtyZones: [], prunedItems: 0 };
    }
    if (!doc.plan && doc.modelRev === rev) {                 // a reopened project: nothing changed since it was saved
      rebuildPlan();
      drawBase();
      return { changed: false, dirtyZones: [], prunedItems: 0 };
    }
    const hadPriorLayout = Boolean(doc.plan && roomLayoutSigs.size);
    const hadPriorItems = Boolean(doc.spec?.data?.items?.length || doc.spec?.data?.doors?.length);
    doc.modelRev = rev;

    invalidateDraft();
    mep.layoutSig = ''; mep.result = null;          // the spec stays: ensureMepSpec() re-derives around its manual edits
    citronVariants.clear(); citronAllVariant = 0;
    if (!hadPriorLayout) {
      ui.activeRoom = null;
      confirmedRooms.clear();
      camera.cam = null;
    }
    if (doc.spec?.data?.rooms) {
      doc.spec = {
        ...doc.spec,
        data: { ...doc.spec.data, rooms: doc.spec.data.rooms.filter(r => r && r.override === true) },
      };
    }
    rebuildPlan();
    drawBase();

    const dirtyZones = [];
    let prunedItems = 0;
    if (hadPriorLayout && doc.plan) {
      const dirtyIdSet = new Set();
      const sameWalls = z => String(roomLayoutSigs.get(z.pinId || z.id) || '').split(':')[0] === (z.geomHash || '');
      for (const z of doc.plan.zones) {
        const pid = z.pinId || z.id;
        if (sameWalls(z) && roomLayoutSigs.get(pid) !== roomLayoutSig(z)) {
          dirtyRoomIds.add(pid);                     // another use, same walls: suggest a new layout, keep the furniture
        } else if (!sameWalls(z)) {
          dirtyZones.push(z);
          dirtyIdSet.add(pid);
          dirtyRoomIds.add(pid);
          confirmedRooms.delete(z.name);
        } else {
          dirtyRoomIds.delete(pid);
        }
      }
      if (hadPriorItems) {
        const keptItems = [];
        for (const it of doc.spec?.data?.items || []) {
          const host = it && pointOK(it.at) ? LayoutEngine.findZoneForPoint(doc.plan, it.at) : null;
          if (!host || dirtyIdSet.has(host.pinId || host.id)) { prunedItems++; continue; }
          keptItems.push(it);
        }
        const nextDoors = reconcileDoorsForPlan(doc.spec?.data?.doors, keptItems);
        doc.spec = {
          name: doc.spec?.name,
          data: {
            ...(doc.spec?.data || {}),
            rooms: doc.plan.zones.map(z => ({ name: z.name, label: z.center })),
            items: keptItems,
            doors: nextDoors,
          },
        };
        runLiveValidation();
      }
    }
    return { changed: true, dirtyZones, prunedItems };
  }

  async function reconcileChangedZonesWithCitron(zones) {
    if (!doc.plan || !zones?.length || ui.autoLayoutRunning) return;
    const snapshotRev = doc.modelRev;
    ui.autoLayoutRunning = true;
    sync();
    const names = zones.map(z => z.name).join('、');
    status(`「${names}」的墙体变了，正在重新布置…`);
    try {
      const redone = new Set(zones.map(z => z.pinId || z.id));
      const failed = [];
      let newItems = [];
      for (const z of zones) {
        if (doc.modelRev !== snapshotRev) return;
        // Read the live layout every time: other rooms may be edited while the model is computing
        const curDoors = doc.spec?.data?.doors || [];
        const doorPolys = curDoors.map(d => LayoutEngine.doorZoneGeom(d)?.poly).filter(Boolean);
        const otherItems = [...itemsOutside(redone), ...newItems];
        try {
          const out = await postCitron({
            mode: 'room',
            zone: serializeZoneForCitron(z),
            zones: doc.plan.zones.map(serializeZoneForCitron),
            solids: serializeSolidsForCitron(),
            door_polys: doorPolys,
            other_items: otherItems,
            locked_items: [],
            variant: 0,
          });
          newItems = [...newItems, ...(out.items || [])];
        } catch { failed.push(z.name); }
      }
      if (doc.modelRev !== snapshotRev) return;
      const others = itemsOutside(redone);
      const fixed = await settled([...others, ...newItems], doc.spec?.data?.doors, newItems.map((_, i) => others.length + i));
      if (doc.modelRev !== snapshotRev) return;
      newItems = fixed.items.slice(others.length);
      history.push(doc.spec);
      doc.spec = {
        name: doc.spec?.name || '自动布置',
        data: {
          ...(doc.spec?.data || {}),
          rooms: doc.plan.zones.map(z => ({ name: z.name, label: z.center })),
          items: [...itemsOutside(redone), ...newItems],
          doors: doc.spec?.data?.doors || [],
        },
      };
      markRoomsApplied(zones);
      invalidateDraft();
      runLiveValidation();
      status(failed.length ? `「${failed.join('、')}」这次没有排出来，请点开房间再排一次；其他房间的家具没有动。`
        : `「${names}」的墙体变了，已重新布置；其他房间的家具没有动。${changeNote(fixed.changes)}`, failed.length > 0);
    } finally {
      ui.autoLayoutRunning = false;
      sync();
    }
  }

  // --- Main Sync ---
  function sync() {
    invalidateStale();
    if (afterTransition && !mep.transitioning) {
      const run = afterTransition;
      afterTransition = null;
      queueMicrotask(run);
    }
    const wall = WallWorkflow.active(), on = active();
    syncTopbarStages();
    if (on) $('workspace').setAttribute('data-production', ui.stage);
    else $('workspace').removeAttribute('data-production');
    $('workspace').dataset.phase = ui.stage === 'mep' ? ui.phase : '';
    $('workspace').toggleAttribute('data-auto', Boolean(ui.auto));
    $('auto-caption').hidden = !ui.auto;
    if (ui.auto) $('auto-text').textContent = AUTO_WORDS[currentGlobalStage()] || recognised();
    if (ui.stage === 'mep') $('workspace').setAttribute('data-mep-view', mep.view);
    else $('workspace').removeAttribute('data-mep-view');

    const layout = ui.stage === 'layout';
    const isMep = ui.stage === 'mep', isFinish = ui.stage === 'finish';
    const isMep2d = isMep && mep.view === '2d';
    const isMep3d = isMep && mep.view === '3d';

    $('layout-room-panel').hidden = !(layout || isMep || isFinish);
    finish.refresh();
    $('production-view').hidden = $('production-controls').hidden = !on;
    $('layout-controls').hidden = !layout;
    if ($('mep-controls')) $('mep-controls').hidden = !isMep;
    syncPictures();
    $('construction-controls').hidden = ui.stage !== 'construction';
    syncNextBar();
    if (isMep) mepStage.trackEdits();
    const undoable = layout ? history.length > 0 : isFinish ? finish.canUndo() : isMep && mepStage.canUndo();
    $('stage-undo').hidden = !(layout || isFinish || isMep && ui.phase !== 'model');
    ProjectStore.touch();
    $('stage-undo').disabled = !undoable || state.busy || ui.autoLayoutRunning || mep.transitioning;
    if (!on) {
      window.Mep3D?.setActive(false);
      return;
    }

    const pair = currentPair(), record = pair?.record, approved = hasApproval(record);
    $('production-title').textContent = [layerName(currentGlobalStage()), ui.stage !== 'construction' && ui.activeRoom].filter(Boolean).join(' · ');

    const pickingWater = ui.stage === 'construction' && Boolean(ui.waterPick) && Boolean(BuildingModel.get());
    const hasDraftImg = Boolean(doc.draft?.preview && (layout || !doc.imported));
    const hasCheckImg = Boolean(doc.checkView?.image);

    if (layout && ui.viewTab === 'draft' && !hasDraftImg) ui.viewTab = 'live';
    if (ui.viewTab === 'check' && !hasCheckImg) ui.viewTab = layout ? 'live' : (hasDraftImg ? 'draft' : 'live');

    const showTabs = !isMep && !isFinish && !pickingWater && !doc.result && !ui.setProgress && !ui.auto && (hasDraftImg || hasCheckImg);
    $('production-view-tabs').hidden = !showTabs;
    $('tab-live').hidden = !layout;
    $('tab-draft').hidden = !hasDraftImg;
    $('tab-check').hidden = !hasCheckImg;
    $('tab-live').setAttribute('aria-pressed', String(ui.viewTab === 'live'));
    $('tab-draft').setAttribute('aria-pressed', String(ui.viewTab === 'draft'));
    $('tab-check').setAttribute('aria-pressed', String(ui.viewTab === 'check'));

    if ($('mep-view-tabs')) {
      $('mep-view-tabs').hidden = true;                      // the plan and the 3D view are steps of their own
      $('tab-mep-2d').setAttribute('aria-pressed', String(isMep2d));
      $('tab-mep-3d').setAttribute('aria-pressed', String(isMep3d));
    }
    if ($('mep-overlays')) {
      $('mep-overlays').hidden = !isMep || ui.phase === 'ceiling' || ui.phase === 'model' && mep.style3d === 'interior';
      $('mep-toggle-ceilings').setAttribute('aria-pressed', String(mep.layers.ceilings));
      $('mep-toggle-water').setAttribute('aria-pressed', String(mep.layers.water));
      $('mep-toggle-elec').setAttribute('aria-pressed', String(mep.layers.elec));
      $('mep-toggle-light').setAttribute('aria-pressed', String(mep.layers.light));
    }

    const showResult = ui.stage === 'construction' && Boolean(doc.result || ui.setProgress || !doc.imported && table.count() && currentPair()?.dxf) && !pickingWater && ui.viewTab !== 'check';
    const sheet = doc.result && showResult ? table.current() : null;
    const showCanvas = (layout && ui.viewTab === 'live') || isFinish || isMep2d || pickingWater || (isMep3d && mep.transitioning);
    const showImage = Boolean(sheet) || !isMep && !showCanvas && !showResult && ((ui.viewTab === 'draft' && hasDraftImg) || (ui.viewTab === 'check' && hasCheckImg));

    $('layout-overlays').hidden = !(layout && showCanvas && (ui.activeRoom || ui.selected));
    $('layout-live-badge').hidden = !(layout && ui.liveValidation);
    $('layout-toggle-clearance').setAttribute('aria-pressed', String(ui.showClearances));
    $('layout-toggle-doors').setAttribute('aria-pressed', String(ui.showDoorZones));
    $('layout-toggle-snap').setAttribute('aria-pressed', String(ui.snapEnabled));
    $('layout-toggle-snap').textContent = ui.snapEnabled ? '吸附：开' : '吸附：关';

    $('production-preview').classList.toggle('padded', !showCanvas && !isMep3d);
    const image = $('production-preview-image');
    if (showImage) {
      const src = sheet ? table.image() : 'data:image/png;base64,' + (ui.viewTab === 'check' ? doc.checkView.image : doc.draft.preview);
      if (image.getAttribute('src') !== src) { image.src = src; resetSheetView(); }
      image.alt = sheet ? sheet.title : ui.viewTab === 'check' ? '通行净空检查图' : 'CAD 布置草稿预览';
    } else {
      image.removeAttribute('src');
    }
    $('sheet-viewer').hidden = image.hidden = !showImage;
    $('sheet-nav').hidden = !sheet;
    $('sheet-table').hidden = !showResult || Boolean(sheet);
    if (showResult && !sheet) table.render(doc.result?.todo || [], !doc.result);
    $('layout-canvas').toggleAttribute('hidden', !showCanvas);
    $('layout-hud').hidden = !showCanvas || isMep3d;
    $('layout-focus-room').hidden = !((layout || isMep2d) && ui.activeRoom);
    const vp3d = $('mep-3d-viewport');
    if (vp3d) {
      vp3d.hidden = !(isMep3d || mep.transitioning);
      if (!mep.transitioning) vp3d.classList.toggle('visible', isMep3d);
    }
    if (isMep3d || mep.transitioning) {
      if (ensureMep3DMounted()) {
        window.Mep3D.setLayerMask(mep.layers);
        window.Mep3D.setActive(true);
      }
    } else {
      window.Mep3D?.setActive(false);
    }
    renderConstructionResult();
    $('production-empty').hidden = showCanvas || showImage || showResult || isMep3d;
    $('production-empty').textContent = pair?.dxf && !record ? '已载入布置稿。请载入对应的核对数据，或点「从布置稿重建核对数据」。' : ui.draftError || '';

    const reportBox = $('production-checks');
    const reportText = ui.viewTab === 'check' ? doc.checkView?.report : (showImage ? draftReport() : '');
    reportBox.hidden = !reportText || showResult || isMep;
    if (!reportBox.hidden) {
      $('production-checks-title').textContent = ui.viewTab === 'check' ? '通行净空检查结果' : '布置检查';
      if ($('production-report').textContent !== reportText) {
        const report = $('production-report');
        report.replaceChildren();
        const zones = doc.imported ? [] : [...(doc.plan?.zones || [])].sort((a,b) => b.name.length - a.name.length);
        for (const [i, line] of reportText.split('\n').entries()) {
          if (i) report.append('\n');
          const room = zones.find(z => line.replace(/^[·\s]+/, '').startsWith(z.name + '：'));
          if (!room) { report.append(line); continue; }
          const locate = node('button', line, 'room-report');
          locate.type = 'button';
          locate.title = '在平面里看' + room.name;
          locate.onclick = async () => {
            if (ui.stage !== 'layout') await goToStage('layout');
            if (ui.stage === 'layout') { selectRoom(room.name); requestAnimationFrame(() => focusRoom(activeZone(), true)); }
          };
          report.append(locate);
        }
        reportBox.open = true;
      }
    }

    $('layout-spec-name').hidden = !doc.spec;
    $('layout-spec-name').textContent = doc.spec?.name || '';
    $('layout-download-draft').hidden = $('layout-download-record').hidden = !doc.draft?.dxf;
    $('layout-build').disabled = state.busy || !hasSpec(inputSpec());
    $('layout-build').textContent = ui.building ? '正在生成 CAD 草稿…' : '生成 CAD 布置草稿（DXF）';
    $('layout-download-spec').hidden = !hasSpec(doc.spec?.data);
    $('layout-run-check').hidden = !doc.draft?.dxf;
    $('layout-run-check').disabled = state.busy;

    if (layout) {
      renderRoomPanel();
      renderActiveRoomControls();
      syncAuthor();
      if ($('mep-toolbar')) $('mep-toolbar').hidden = true;
      if ($('mep-pipe-toolbar')) $('mep-pipe-toolbar').hidden = true;
    } else if (isMep) {
      $('layout-toolbar').hidden = true;
      renderRoomPanel();
      renderMepControls();
      if (isMep2d) {
        if (mep.quickKey) $('layout-canvas').dataset.mode = 'mep';
        else delete $('layout-canvas').dataset.mode;
        drawMarks();
      }
    } else {
      $('layout-toolbar').hidden = true;
      if ($('mep-toolbar')) $('mep-toolbar').hidden = true;
      if ($('mep-pipe-toolbar')) $('mep-pipe-toolbar').hidden = true;
      if (isFinish) { renderRoomPanel(); drawMarks(); }
    }

    if (pickingWater) {
      $('layout-canvas').dataset.mode = 'water';
      drawMarks();
      drawWaterMarks();
    } else if (!layout && !isMep2d) {
      delete $('layout-canvas').dataset.mode;
      delete $('layout-canvas').dataset.mepTool;
    }

    for (const id of [
      'layout-citron-all', 'layout-citron-room', 'layout-citron-variant', 'layout-citron-complete',
      'layout-clear-room', 'layout-confirm-room',
    ]) {
      if ($(id)) $(id).disabled = state.busy || ui.autoLayoutRunning;
    }
    for (const id of [
      'layout-pick-spec', 'layout-download-base', 'layout-download-spec', 'layout-download-draft', 'layout-download-record',
      'layout-hvac', 'construction-pick-dxf', 'construction-pick-record', 'construction-rebuild', 'construction-run-check',
      'construction-use-draft', 'construction-area-enable', 'construction-water-enable',
      'water-pick-inlet', 'water-pick-heater', 'water-inlet-x', 'water-inlet-y', 'water-heater-x', 'water-heater-y', 'water-heater-side',
      'construction-by', 'construction-basis',
    ]) {
      if ($(id)) $(id).disabled = state.busy;
    }
    $('drop').disabled = state.busy;

    const waterOn = $('construction-water-enable').checked;
    const linked = !doc.imported && Boolean(mep.spec);
    $('construction-water-fields').hidden = !waterOn || linked;
    $('construction-scope').textContent = linked
      ? '按「吊顶」和「水电」的灯具、开关和插座出图。' +
        (waterOn ? '冷热水走向和水源沿用该步结果，修改请返回上一步。' : '未选冷热水图，水管走向不进套图。') +
        '吊顶造型、排水与电管路径请另核对三维模型。'
      : '外部布置稿按布置重新生成各专业图，不带入工作台的水电修改。';
    $('water-pick-inlet').hidden = $('water-pick-heater').hidden = !BuildingModel.get();
    $('water-pick-inlet').setAttribute('aria-pressed', String(ui.waterPick === 'inlet'));
    $('water-pick-heater').setAttribute('aria-pressed', String(ui.waterPick === 'heater'));
    $('water-hint').textContent = ui.waterPick === 'inlet'
      ? '在蓝图上点击「进户总阀」位置（通常在入户门附近）。'
      : ui.waterPick === 'heater'
        ? '在蓝图上点击「燃气热水器」位置（靠外墙的厨房或生活阳台）。'
        : waterOn ? '给水坐标使用量房底图坐标；有洁具记录时才会生成冷热水图与工程量表。' : '';

    const source = pair?.name || '尚未生成或载入布置稿';
    const roomCount = record?.rooms?.length || 0;
    const fixCount = record?.fixtures?.length || 0;
    $('construction-source').textContent = record?.names_origin === 'guessed'
      ? source + ' · 房名待核'
      : record && !roomCount
        ? source + ' · 缺房名'
        : record
          ? `${source} · ${roomCount} 房间 / ${fixCount} 洁具`
          : source;
    $('construction-rebuild').hidden = !pair?.dxf;
    $('construction-run-check').hidden = !pair?.dxf;
    $('construction-approval').hidden = approved || Boolean(doc.result || ui.setProgress) || !doc.imported && Boolean(enteredApproval().by);
    $('construction-scope').hidden = !doc.imported;
    renderSetProgress();
    $('construction-use-draft').hidden = !doc.imported || !doc.draft?.dxf;

  }

  /** Why the drawing set cannot be generated yet, in words ('' = ready). */
  function setBlocker() {
    const pair = currentPair(), record = pair?.record, water = waterConfig(), who = enteredApproval();
    if (!pair?.dxf) return ui.draftError || '布置稿还没有准备好。';
    if (!record?.rooms?.length) return '布置稿缺少房名，请载入核对数据或从布置稿重建。';
    if (record.names_origin === 'guessed') return '房名是推测的，请先在布置里确认房名。';
    if (!hasApproval(record) && !who.by) return '请填写确认人。';
    if (!hasApproval(record) && !who.basis) return '请填写确认依据。';
    if (!doc.imported && doc.plan && !mep.spec) return '请先进入「水电」，核对点位。';
    if (water?.incomplete) return doc.imported ? '已勾选冷热水图，请补上总阀和热水器位置。' : '已勾选冷热水图，请先在「水电」里放入户总水。';
    if (water && !record.fixtures?.length) return '布置里没有洁具，无法生成冷热水图。';
    return '';
  }

  function renderSetProgress() {
    const p = ui.setProgress, ready = table.ready();
    $('construction-progress').hidden = !p;
    if (!p) return;
    $('construction-progress-text').textContent = ready ? '图画好了，正在核对…' : p.jobs.length ? `已画好：${p.jobs.at(-1)}` : '正在整理平面布置…';
    $('construction-progress-count').textContent = ready ? `${ready} / ${table.count()} 张` : `${p.done} / ${p.total}`;
    $('construction-progress-fill').style.width = `${Math.max(4, Math.round(ready ? 65 + 35 * ready / table.count() : 65 * p.done / p.total))}%`;
  }

  /** The one way forward of every stage: { label, run, disabled, hint }. */
  function nextStep() {
    const stage = currentGlobalStage(), go = target => () => goToStage(target);
    if (ui.auto) return { label: '正在设计…', disabled: true };
    const next = to => ({ label: `下一步：${layerName(to)} →`, run: go(to) });
    if (stage === 'review') {
      if (ui.fromSheet) return BACK_TO_SHEET;
      if (RoomTools.planning()) return { ...next('wall'), hint: '点一间房，拖边上的短杠就能改面积。' };
      return { ...next('wall'), hint: `${recognised()}。房名或位置不对的，点它就能改。` };
    }
    if (stage === 'wall') {
      if (ui.fromSheet) return BACK_TO_SHEET;
      const { removed, added } = BuildingModel.wallCounts();
      return { ...next('layout'), hint: removed || added ? `已改 ${removed + added} 处墙体。` : '要拆墙或开门洞，点图上的墙。' };
    }
    if (stage === 'layout') {
      if (ui.autoLayoutRunning) return { label: '正在布置家具…', disabled: true };
      const conflicts = layoutConflicts();
      if (conflicts) return { label: `自动修正 ${conflicts} 处冲突`, run: fixAllConflicts, hint: '有家具压墙或重叠，施工图画不出来。可以手动挪开，或让系统自动调整。' };
    }
    if (ui.fromSheet && stage !== 'construction') return BACK_TO_SHEET;
    if (stage !== 'construction') return next(STAGE_ORDER[STAGE_ORDER.indexOf(stage) + 1]);
    if (mep.solving && !doc.imported) return { label: '正在更新水电…', disabled: true };
    if (doc.result) return doc.result.checked ? { label: '下载施工图 ZIP', run: downloadSet }
      : { label: '我已核对，下载整套图', run: downloadSet, hint: '图是自动画的，下载前请翻看一遍。' };
    if (ui.setProgress) return { label: '正在画图…', disabled: true };
    if (draftJob || ui.building) return { label: '正在准备布置稿…', disabled: true, hint: '通常十几秒。' };
    const failed = doc.draft && !doc.draft.dxf && !doc.imported;
    if (failed) return { label: '返回布置，自动修正', run: async () => { await goToStage('layout'); await fixAllConflicts(); }, hint: '布置里还有画不出来的家具，见左侧清单。' };
    const blocker = setBlocker();
    if (doc.imported) return { label: '我已核对，按这份布置稿画图', run: buildSet, disabled: Boolean(blocker), hint: blocker };
    return { label: '重新画图', run: drawSheets, disabled: Boolean(blocker), hint: blocker };
  }

  const BACK_TO_SHEET = { label: '回到图纸 →', run: () => goToStage('construction') };

  /** The sheets are drawn whenever somebody looks at them; they are checked on the finished sheets, before the download. */
  async function drawSheets() {
    if (doc.imported || doc.result || setBlocker()) return;
    $('construction-basis').value = `自动出图，下载前核对成品图 ${new Date().toLocaleDateString('zh-CN')}`;
    await buildSet({ checked: false });
  }

  function syncNextBar() {
    const bar = $('next-bar');
    if (!bar) return;
    const ready = Boolean(state.drawing && !state.drawing.needsRegion && !state.drawing.needsUnit && state.box);
    bar.hidden = !ready || Boolean(state.sketch || state.merge || state.region);
    if (bar.hidden) return;
    const step = nextStep(), back = currentGlobalStage() !== 'review' && !ui.fromSheet;
    $('next-step').textContent = step.label;
    $('next-step').disabled = Boolean(step.disabled) || state.busy;
    $('prev-step').hidden = !back;
    $('prev-step').disabled = state.busy || Boolean(ui.setProgress);
    $('next-hint').hidden = !step.hint;
    $('next-hint').textContent = step.hint || '';
  }

  // --- A drawing that is opened designs itself ---
  const AUTO_WORDS = { layout: '正在布置家具', finish: '正在铺墙地面', mep: '正在接水电', construction: '正在准备画图' };
  const layoutConflicts = () => ui.liveValidation?.itemStates?.filter(s => s.errors.length).length || 0;
  const recognised = () => {
    const n = kind => RoomTools.features().filter(f => f.kind === kind).length;
    return `认出 ${n('room') + n('balcony')} 间房、${n('door')} 扇门、${n('window')} 扇窗`;
  };

  /** From the recognised drawing to the finished sheets, seen layer by layer. Touching the sheet stops it where it is. */
  async function present() {
    if (ui.auto || state.busy || currentGlobalStage() !== 'review' || !state.box || state.drawing.needsRegion || state.drawing.needsUnit || Quote.wants()) return;
    const run = ui.auto = {}, on = stage => ui.auto === run && currentGlobalStage() === stage;
    const pause = ms => new Promise(done => setTimeout(done, ms));
    const until = async (ready, most) => { for (const end = Date.now() + most; !ready() && Date.now() < end && ui.auto === run;) await pause(60); };
    const enter = async stage => { await goToStage(stage); return on(stage); };
    try {
      sync();
      await pause(1700);
      if (!on('review') || !await enter('layout')) return;
      await until(() => !ui.autoLayoutRunning, 90000);
      if (on('layout') && layoutConflicts()) await fixAllConflicts();
      await pause(1300);
      if (!on('layout') || !await enter('finish')) return;
      await pause(1100);
      if (!on('finish') || !await enter('mep')) return;
      await until(() => mep.result && !mep.solving, 6000);
      await pause(1100);
      if (on('mep')) await goToStage('construction');
    } finally {
      if (ui.auto === run) ui.auto = null;
      sync();
    }
  }
  function stopAuto() {
    if (!ui.auto) return;
    ui.auto = null;
    sync();
    status('停在这一层了，可以直接改。点上面的「图纸」随时看整套图。');
  }

  const table = SheetTable.create({ sync, edit: async stage => { await goToStage(stage); ui.fromSheet = true; sync(); } });
  const { buildSet, downloadSet, invalidateStale } = ConstructionExport.create({ table,
    floors: () => (doc.imported ? null : finish.forModel()?.floors || null), doc, mep, ui, currentPair, waterConfig, hasApproval, enteredApproval, setBlocker, sync,
    zipBlob: value => zipBlob(value), solve: () => solveMep3D(false, { skipPreview: true }),
  });

  function undoStage() {
    if (state.busy || ui.autoLayoutRunning) return;
    if (ui.stage === 'layout') undo();
    else if (ui.stage === 'finish') finish.undo();
    else if (ui.stage === 'mep' && !mep.transitioning) mepStage.undoEdit();
  }

  async function buildCadDraft(openPreview = true) {
    ui.building = true;
    await request('layout', { features: wallFeatures(), spec: drawingSpec() }, '正在根据实时布置生成 CAD 布置稿（DXF）…', async res => {
      doc.draft = await res.json();
      doc.result = doc.imported = doc.checkView = null;
      clearApproval();
      if (openPreview && doc.draft.preview) ui.viewTab = 'draft';
      status(doc.draft.dxf
        ? 'CAD 布置稿与核对数据已生成，可直接看图纸或下载 DXF。'
        : 'CAD 布置检查未通过，请查看下方清单调整对应家具。', !doc.draft.dxf);
    });
    ui.building = false;
    sync();
  }

  // A click during the 2D/3D animation is carried out when it ends instead of being ignored
  let afterTransition = null;

  async function goToStage(target) {
    if (state.busy || state.sketch || state.merge) return;
    if (mep.transitioning) { afterTransition = () => goToStage(target); return; }
    if (!state.drawing || state.drawing.needsRegion || !state.box) return;
    if (typeof commitRoomName === 'function') commitRoomName();
    const cur = currentGlobalStage();
    if (target === cur) return;

    const finishLeaveMep = () => {
      abortBackgroundSolve();
      if ($('mep-3d-viewport')) $('mep-3d-viewport').classList.remove('visible');
      window.Mep3D?.setActive(false);
    };

    // From the 3D view back to a plan: the model lies down again
    if (cur === 'model' && mep.view === '3d' && ['layout', 'finish', 'ceiling', 'mep'].includes(target)) {
      abortBackgroundSolve();
      ui.waterPick = '';
      clearMepToolModes();
      mep.selected = -1; mep.selectedPipe = -1;
      leaveMep3DWithFlatten(() => {
        mep.view = '2d';
        if (PHASES.includes(target)) { ui.phase = target; Object.assign(mep.layers, PHASE_LAYERS[target]); }
        else ui.stage = target;
        ui.viewTab = 'live';
        sync();
        if (target === 'finish') void Quote.enter();
        requestAnimationFrame(() => ui.activeRoom ? focusRoom(activeZone(), false) : fitAll(false));
        queueContextAction();
        $('next-step').focus({ preventScroll: true });
      });
      return;
    }

    if (ui.stage === 'mep' && !PHASES.includes(target)) finishLeaveMep();
    finish.rest();
    ui.waterPick = '';
    ui.selected = null; ui.mode = ''; ui.activeQuickKey = '';
    clearMepToolModes();
    mep.selected = -1; mep.selectedPipe = -1;

    const fromFirst = ['review', 'wall'].includes(cur);
    if (target === 'review') {
      if (!fromFirst) giveFrameBack();
      ui.stage = '';
      if (WallWorkflow.active()) WallWorkflow.leave();
      else { sync(); render(); }
      queueContextAction();
      return;
    }

    if (target === 'wall') {
      if (!fromFirst) giveFrameBack();
      ui.stage = '';
      if (!WallWorkflow.active()) WallWorkflow.enter();
      else { render(); void BuildingModel.deriveRooms({ immediate: true }); void BuildingModel.loadSegments().then(render); }
      queueContextAction();
      return;
    }

    // Ensure Stage 2 is active and BuildingModel has derived latest rooms before entering Stage 3 / 4 / 5
    if (!BuildingModel.get()) WallWorkflow.syncModelFromStage1();
    if (!WallWorkflow.active()) WallWorkflow.setActive(true);
    const upSync = await syncFromBuildingModel();
    loadCatalog();
    // Ceiling, lamps and water need furniture: arrange what is still empty (or lost its walls) before going on
    if (!['layout', 'finish'].includes(target) && !doc.arranged && !doc.spec?.data?.items?.length && doc.plan?.zones?.length) {
      ui.stage = 'layout'; ui.viewTab = 'live'; sync();
      await citronArrangeAll({ silentAuto: true });
      if (ui.stage !== 'layout') return;
    } else if (!['layout', 'finish'].includes(target) && upSync.dirtyZones.length) {
      await reconcileChangedZonesWithCitron(upSync.dirtyZones);
    }

    if (target === 'layout') {
      ui.stage = 'layout';
      ui.viewTab = 'live';
      sync();
      requestAnimationFrame(() => keepFrame(fromFirst));
      if (!doc.arranged && !doc.spec?.data?.items?.length && doc.plan?.zones?.length && !ui.autoLayoutRunning) {
        citronArrangeAll({ silentAuto: true });
      } else if (upSync.changed && upSync.dirtyZones.length) {
        reconcileChangedZonesWithCitron(upSync.dirtyZones);
      } else if (upSync.changed) {
        status(upSync.prunedItems > 0
          ? `已同步最新建筑底图并清理 ${upSync.prunedItems} 件失效家具。`
          : '已同步最新的唯一建筑底图模型（房间几何未变，家具完整保留）。');
      }
      queueContextAction();
      $('production-title').setAttribute('tabindex', '-1');
      $('production-title').focus({ preventScroll: true });
      return;
    }

    if (target === 'finish') {
      ui.stage = 'finish';
      ui.viewTab = 'live';
      sync();
      requestAnimationFrame(() => keepFrame(fromFirst));
      status('点墙看立面、改高度，点地面看这间；右边的材料可以拿起来连着刷。');
      queueContextAction();
      $('production-title').setAttribute('tabindex', '-1');
      $('production-title').focus({ preventScroll: true });
      await Quote.enter();
      return;
    }

    if (PHASES.includes(target)) {
      const camSnap = ui.stage !== 'construction' && camera.cam ? { ...camera.cam } : null;
      ui.stage = 'mep';
      ui.phase = target;
      Object.assign(mep.layers, PHASE_LAYERS[target]);
      ensureMepSpec(false);
      if (target === 'model') {
        ui.activeRoom = null;
        if (!Quote.figures()) await Quote.measure();
        if (ui.stage !== 'mep' || ui.phase !== 'model') return;
        mep.style3d = 'interior'; mep.night3d = false; mep.walk3d = false;
        status('平面图立起来了。拖动转着看；点哪间房的地面，就站到哪里看全景。');
        enterMep3DWithRise(camSnap, { autoSolve: !mep.result || mep.dirty });
      } else {
        mep.view = '2d';
        sync();
        requestAnimationFrame(() => keepFrame(fromFirst));
        status(target === 'ceiling' ? '点一间房看剖面，拖一下就能改高度；灯可以直接拖，也可以从右边再拿。' : mep.result && !mep.dirty ? '管网已就绪，拖动插座或水口即可调整。' : '插座、水口和管线都画好了，不合适的直接拖。');
        if (mep.notice) { status(mep.notice, true); mep.notice = ''; }
      }
      queueContextAction();
      $('production-title').setAttribute('tabindex', '-1');
      $('production-title').focus({ preventScroll: true });
      return;
    }

    if (target === 'construction') {
      // Make sure MEP water sources exist so Stage 5 can inherit W-IN / WH-01 automatically
      if (doc.plan && (!mep.spec || mep.layoutSig !== computeMepLayoutSig())) {
        ensureMepSpec(false);
      }
      if (doc.imported) syncWaterFromMepToConstruction();
      ui.stage = 'construction';
      ui.viewTab = 'draft';
      if (!$('construction-by').value) clearApproval();
      if (doc.draft && !doc.imported && draftCeilings !== JSON.stringify(shownCeilings())) { doc.draft = doc.result = null; draftJob = null; }
      if (!doc.imported && !Quote.figures()) await Quote.measure();
      queueContextAction();
      const job = currentPair()?.dxf ? null : prepareDraft();
      sync();
      if (job) { status('正在准备布置稿…'); await job; }
      if (ui.stage !== 'construction') return;
      ui.fromSheet = false;
      $('production-title').setAttribute('tabindex', '-1');
      $('production-title').focus({ preventScroll: true });
      if (!currentPair()?.dxf) status(doc.draft ? '布置里还有画不出来的家具，请看图下面的清单。' : ui.draftError || '请先在平面里放置家具。', true);
      else if (doc.imported) status('核对这份布置稿后，点「我已核对，按这份布置稿画图」。');
      else { ui.auto = null; await drawSheets(); }
    }
  }

  async function next() {
    const idx = STAGE_ORDER.indexOf(currentGlobalStage());
    if (idx >= 0 && idx < STAGE_ORDER.length - 1) {
      await goToStage(STAGE_ORDER[idx + 1]);
    }
  }

  function back() {
    const idx = STAGE_ORDER.indexOf(currentGlobalStage());
    if (idx > 0) {
      goToStage(STAGE_ORDER[idx - 1]);
    }
  }

  async function request(route, payload, message, read) {
    if (state.busy) return;
    state.busy = true;
    sync();
    status(message);
    try {
      const res = await fetch('/api/workflow-' + route, {
        method: 'POST', headers: requestHeaders({ 'Content-Type': 'application/json' }), body: JSON.stringify(payload),
      });
      if (!res.ok) {
        const error = (await res.json().catch(() => null))?.error;
        throw new Error(res.status === 404 ? '请重新启动工作台，以启用新版出图服务。' : error || '出图服务未完成。');
      }
      await read(res);
    } catch (err) { status(err.message || '出图服务未完成。', true); }
    finally { state.busy = false; sync(); }
  }

  function wallFeatures() { return BuildingModel.toEffectiveFeatures().map(compact); }

  function selectedEntry() {
    if (!ui.selected || !doc.spec?.data) return null;
    const [key, idx] = ui.selected.split(':');
    const index = Number(idx);
    const row = doc.spec.data[key]?.[index];
    return row ? { key, index, row } : null;
  }

  function syncDoorControls() {
    const isSwing = $('layout-door-type').value === 'swing';
    $('layout-door-swing-fields').hidden = !isSwing;
    const hinge = $('layout-door-hinge').value;
    const open = $('layout-door-open');
    const horiz = hinge === 'W' || hinge === 'E';
    const valid = horiz ? ['N', 'S'] : ['E', 'W'];
    if (!valid.includes(open.value)) open.value = valid[0];
    for (const opt of open.options) opt.disabled = !valid.includes(opt.value);
  }

  function syncAuthor() {
    const canvas = $('layout-canvas');
    const live = ui.viewTab === 'live';
    if (ui.mode && live) canvas.dataset.mode = ui.mode; else delete canvas.dataset.mode;
    if (state.busy || !live || !ui.mode) $('layout-cursor').replaceChildren();
    for (const tool of ['room', 'furniture', 'door']) {
      const button = $('layout-' + tool);
      button.setAttribute('aria-pressed', String(ui.mode === tool));
      button.disabled = state.busy;
      $('layout-' + tool + '-fields').hidden = ui.mode !== tool;
    }
    if (ui.mode === 'door') syncDoorControls();
    $('layout-author').hidden = !ui.mode || !live;
    $('layout-author').disabled = state.busy;
    $('layout-hint').textContent = ui.mode === 'room'
      ? '选功能区或输入房名，再点图上的房内位置。'
      : ui.mode === 'door'
        ? '点击门洞位置标注门向（靠近门洞自动吸附）。'
        : '移到墙边自动贴墙转向，按 R 可手动旋转，点一下放置。';

    const sel = selectedEntry();
    const toolbar = $('layout-toolbar');
    toolbar.hidden = !(live && sel);
    if (sel) {
      const label = sel.key === 'items'
        ? (sel.row.label || catalog.get(sel.row.type)?.[0] || sel.row.type) + ` (${sel.row.w}×${sel.row.d})`
        : sel.key === 'doors'
          ? (sel.row.label || { swing: '平开门', slide: '推拉门', none: '无门洞' }[sel.row.type || 'swing'])
          : `房名：${sel.row.name}`;
      $('layout-toolbar-label').textContent = label;
    }
    const isItemSel = Boolean(sel && sel.key === 'items');
    $('layout-rotate').hidden = !isItemSel;
    $('layout-snap-wall').hidden = !isItemSel;
    if ($('layout-center-wall')) $('layout-center-wall').hidden = !isItemSel;
    $('layout-toggle-tall').hidden = !isItemSel;
    if (isItemSel) {
      $('layout-toggle-tall').setAttribute('aria-pressed', String(Boolean(sel.row.tall)));
    }
    const precBar = $('layout-precision-bar');
    if (precBar) {
      precBar.hidden = !isItemSel;
      if (isItemSel) {
        if ($('layout-sel-w') !== document.activeElement) $('layout-sel-w').value = Math.round(Number(sel.row.w) || 0);
        if ($('layout-sel-d') !== document.activeElement) $('layout-sel-d').value = Math.round(Number(sel.row.d) || 0);
        if ($('layout-sel-x') !== document.activeElement) $('layout-sel-x').value = Math.round(Number(sel.row.at?.[0]) || 0);
        if ($('layout-sel-y') !== document.activeElement) $('layout-sel-y').value = Math.round(Number(sel.row.at?.[1]) || 0);
      }
    }
    $('layout-flip-hinge').hidden = !(sel && sel.key === 'doors' && (sel.row.type || 'swing') === 'swing');
    $('layout-flip-open').hidden = !(sel && sel.key === 'doors' && (sel.row.type || 'swing') === 'swing');
    $('layout-remove').hidden = !sel;
    for (const id of ['layout-rotate', 'layout-snap-wall', 'layout-center-wall', 'layout-toggle-tall', 'layout-flip-hinge', 'layout-flip-open', 'layout-remove']) {
      if ($(id)) $(id).disabled = state.busy;
    }
    if (live) drawMarks();
  }

  function changeSpec(key, rows, keepSelected = null) {
    history.push(doc.spec);
    doc.spec = { name: doc.spec?.name, data: { ...(doc.spec?.data || {}), [key]: rows } };
    ui.selected = keepSelected;
    invalidateDraft();
    if (key === 'rooms') rebuildPlan();
    else runLiveValidation();
    sync();
  }

  function mutateSelected(transform, message) {
    const sel = selectedEntry();
    if (!sel) return;
    const rows = doc.spec.data[sel.key].map((row, i) => i === sel.index ? transform(row) : row);
    changeSpec(sel.key, rows, ui.selected);
    status(message);
  }

  function newItem(at, withSnapInfo = false, bypassSnap = false) {
    const width = $('layout-width'), depth = $('layout-depth');
    if (!width.value || !depth.value || !width.validity.valid || !depth.validity.valid) return withSnapInfo ? null : null;
    const item = {
      type: $('layout-type').value,
      w: width.valueAsNumber,
      d: depth.valueAsNumber,
      back: $('layout-back').value,
      at,
    };
    const piece = $('layout-piece').value;
    if (piece) item.piece = piece;
    if ($('layout-tall').checked) item.tall = true;
    const label = $('layout-label').value.trim();
    if (label) item.label = label;
    if (ui.snapEnabled && !bypassSnap && doc.plan) {
      let useSmartOrient = true;
      if (pointer.manualOrientLock && pointOK(at) && LayoutEngine.dist(at, pointer.manualOrientLock.at) <= 550) {
        item.back = pointer.manualOrientLock.back;
        useSmartOrient = false;
      } else {
        pointer.manualOrientLock = null;
      }
      const snapped = LayoutEngine.snapItem(item, doc.plan, doc.spec?.data?.items || [], -1, {
        enabled: true,
        zone: activeZone(),
        smartOrient: useSmartOrient,
        hysteresis: false,
      });
      pointer.lastPreviewBack = snapped.item.back || item.back;
      return withSnapInfo ? snapped : snapped.item;
    }
    pointer.lastPreviewBack = item.back;
    return withSnapInfo ? { item, guides: [] } : item;
  }

  function newDoor(point) {
    const snap = nearestOpening(point);
    const at = snap ? snap.mid : point;
    const type = $('layout-door-type').value;
    const door = { at, type };
    if (type === 'swing') {
      let hinge = $('layout-door-hinge').value;
      let open = $('layout-door-open').value;
      if (snap) {
        if (snap.horiz && !['W', 'E'].includes(hinge)) hinge = 'W';
        if (!snap.horiz && !['N', 'S'].includes(hinge)) hinge = 'S';
        const validOpen = snap.horiz ? ['N', 'S'] : ['E', 'W'];
        if (!validOpen.includes(open)) open = validOpen[0];
        door.width = snap.width;
      }
      door.hinge = hinge;
      door.open = open;
    } else if (type === 'slide' && snap) {
      door.hinge = snap.horiz ? 'W' : 'S';
      door.width = snap.width;
    }
    const label = $('layout-door-label').value.trim();
    if (label) door.label = label;
    return door;
  }

  function place(event) {
    if (state.busy) return;
    if (pointer.suppressNextClick) { pointer.suppressNextClick = false; return; }
    if (ui.stage === 'construction' && ui.waterPick) {
      const point = drawingPoint(event);
      if (!point) return;
      ui.waterAutoFilled = false;
      if (ui.waterPick === 'inlet') {
        $('water-inlet-x').value = point[0];
        $('water-inlet-y').value = point[1];
        status(`已标记进户总阀（${point[0]}, ${point[1]}）。`);
      } else {
        $('water-heater-x').value = point[0];
        $('water-heater-y').value = point[1];
        status(`已标记燃气热水器（${point[0]}, ${point[1]}）。`);
      }
      ui.waterPick = '';
      doc.result = null;
      sync();
      return;
    }
    if (ui.stage === 'mep' && mep.view === '2d' && mep.spec) {
      const point = drawingPoint(event);
      // 1. User specifying water main / gas heater / drain riser by clicking on blueprint
      if (mep.waterPick && point) {
        const msg = MepEngine.relocateWaterSource(mep.spec, doc.plan, doc.spec?.data?.items || [], mep.waterPick, point, activeZone());
        mep.waterPick = '';
        mep.dirty = true;
        sync();
        if (msg) status(msg);
        return;
      }
      // 2. User drawing a custom water/drain pipe polyline
      if (mep.drawSys && point) {
        const prev = mep.drawPts.length ? mep.drawPts[mep.drawPts.length - 1] : null;
        const snapped = MepEngine.snapPipePoint(point, doc.plan, mep.spec, prev, {
          system: mep.drawSys,
          freeAngle: event.shiftKey,
          bypass: event.altKey,
        });
        if (!prev || Math.hypot(snapped.pt[0] - prev[0], snapped.pt[1] - prev[1]) >= 25) {
          mep.drawPts.push(snapped.pt);
          mep.drawCursor = snapped;
          drawMepLayers();
          status(`已定第 ${mep.drawPts.length} 点（继续点击延伸管路，双击或按 Enter 完成，Backspace 退回一点）。`);
        }
        return;
      }
      // 3. Quick-add MEP point (including one-click 冷热双口 pair!)
      if (mep.quickKey && point) {
        const preset = MepEngine.QUICK_POINTS.find(p => p.key === mep.quickKey);
        if (preset) {
          const zone = activeZone() || LayoutEngine.findZoneForPoint(doc.plan, point);
          if (preset.system === 'coldhot') {
            const proj = zone ? MepEngine.projectToZoneWall(point, zone, { avoidOpening: false, insetMm: 25 }) : null;
            const e = proj?.edge;
            const dx = e ? e.dx : 1, dy = e ? e.dy : 0;
            const base = proj ? proj.pt : point;
            const hotPt = [Math.round(base[0] - dx * 75), Math.round(base[1] - dy * 75)];
            const coldPt = [Math.round(base[0] + dx * 75), Math.round(base[1] + dy * 75)];
            const n = MepEdits.nextUserIndex(mep.spec.terminals);
            const hotT = MepEngine.snapTerminal({
              id: `HW-U${n}`, asset: 'HW', system: 'hot', role: 'outlet',
              room: zone ? zone.name : '', p: [hotPt[0], hotPt[1], preset.z],
              use: zone ? `${zone.name}·热水口` : '热水口', shortTag: '热水',
              basis: '用户手动增补冷热双口（左热右冷 150mm）',
            }, doc.plan, { zone });
            const coldT = MepEngine.snapTerminal({
              id: `CW-U${n + 1}`, asset: 'CW', system: 'cold', role: 'outlet',
              room: zone ? zone.name : '', p: [coldPt[0], coldPt[1], preset.z],
              use: zone ? `${zone.name}·冷水口` : '冷水口', shortTag: '冷水',
              basis: '用户手动增补冷热双口（左热右冷 150mm）',
            }, doc.plan, { zone });
            mep.spec.terminals.push(hotT, coldT);
            MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
            mep.selected = mep.spec.terminals.length - 1;
            mep.selectedPipe = -1;
            mep.dirty = true;
            sync();
            status(`已新增「冷热双口」（左热右冷 150mm，标高 ${preset.z}mm），水管路已自动连接标记。`);
            return;
          }
          const idNum = MepEdits.nextUserIndex(mep.spec.terminals);
          const prefix = preset.system === 'cold' ? 'CW' : preset.system === 'hot' ? 'HW' : preset.system === 'data' ? 'DT' : preset.system === 'lighting' ? (preset.device_type === 'switch' ? 'SW' : 'LT') : 'EL';
          const ceilRow = zone ? (mep.spec.ceilings || []).find(c => c.name === zone.name) : null;
          const defaultZ = (preset.system === 'lighting' && preset.device_type !== 'switch' && ceilRow?.levelM)
            ? Math.round(ceilRow.levelM * 1000)
            : preset.z;
          const rawTerm = {
            id: `${prefix}-U${idNum}`,
            asset: preset.asset,
            system: preset.system,
            role: 'outlet',
            ...(preset.device_type ? { device_type: preset.device_type } : {}),
            room: zone ? zone.name : '',
            p: [point[0], point[1], defaultZ],
            use: zone ? `${zone.name}·${preset.use}` : preset.use,
            shortTag: preset.shortTag || preset.label.slice(0, 3),
            basis: '用户手动增补点位',
          };
          const snapped = MepEngine.snapTerminal(rawTerm, doc.plan, { zone });
          mep.spec.terminals.push(snapped);
          if (preset.system === 'cold' || preset.system === 'hot') {
            MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
          }
          mep.selected = mep.spec.terminals.length - 1;
          mep.selectedPipe = -1;
          mep.dirty = true;
          sync();
          status(`已新增「${snapped.use}」（标高 ${snapped.p[2]}mm），可直接拖拽微调。`);
        }
        return;
      }
      // 4. Midpoint `+` handle click -> split straight pipe segment to bend/customize path
      const midEl = event.target.closest('[data-mep-pipe-mid]');
      if (midEl) {
        const [pi, si] = midEl.dataset.mepPipeMid.split(':').map(Number);
        const pipe = mep.spec.waterPipes?.[pi];
        if (pipe && pipe.points?.[si] && pipe.points?.[si + 1]) {
          const a = pipe.points[si], b = pipe.points[si + 1];
          const mx = Math.round((a[0] + b[0]) * 0.5), my = Math.round((a[1] + b[1]) * 0.5);
          pipe.points.splice(si + 1, 0, [mx, my]);
          pipe.custom = true;
          pipe.auto = false;
          mep.selectedPipe = pi;
          mep.selected = -1;
          mep.dirty = true;
          sync();
          status('已在该管段中点添加拐点，拖动白色手柄即可自由指定走向。');
        }
        return;
      }
      // 5. Select MEP terminal
      const mepEl = event.target.closest('[data-mep]');
      if (mepEl) {
        mep.selected = Number(mepEl.dataset.mep);
        mep.selectedPipe = -1;
        sync();
        return;
      }
      // 6. Select water/drain pipe
      const pipeEl = event.target.closest('[data-mep-pipe]');
      if (pipeEl) {
        mep.selectedPipe = Number(pipeEl.dataset.mepPipe);
        mep.selected = -1;
        sync();
        return;
      }
      const zoneName = event.target.closest('[data-zone]')?.dataset.zone;
      if (zoneName && zoneName !== ui.activeRoom) {
        selectRoom(zoneName);
      } else {
        mep.selected = -1;
        mep.selectedPipe = -1;
        sync();
      }
      return;
    }
    if (ui.stage !== 'layout' || ui.viewTab !== 'live') return;
    if (!ui.mode) {
      const mark = event.target.closest('[data-mark]')?.dataset.mark;
      if (mark) {
        ui.selected = mark;
        syncAuthor();
        return;
      }
      const zoneName = event.target.closest('[data-zone]')?.dataset.zone;
      if (zoneName && zoneName !== ui.activeRoom) {
        selectRoom(zoneName);
      } else {
        ui.selected = null;
        syncAuthor();
      }
      return;
    }
    const point = drawingPoint(event);
    if (!point) return;
    const key = ui.mode === 'room' ? 'rooms' : ui.mode === 'door' ? 'doors' : 'items';
    const rows = doc.spec?.data?.[key] || [];
    const name = $('layout-name').value.trim();
    const row = ui.mode === 'room' ? (name ? { name, label: point } : null)
      : ui.mode === 'door' ? newDoor(point) : newItem(point);
    if (!row) { status(ui.mode === 'room' ? '请先选功能区或输入房名。' : '请先填写有效的家具宽度和深度。', true); return; }
    const mark = event.target.closest('[data-mark]')?.dataset.mark;
    let replacement = -1;
    if (ui.mode === 'room' && mark?.startsWith('rooms:')) replacement = Number(mark.split(':')[1]);
    if (ui.mode === 'door') replacement = rows.findIndex(prev => pointOK(prev.at) && dist(prev.at, row.at) < 400);
    if (replacement < 0 && rows.length >= 1000) { status('此类布置项目已达上限。', true); return; }
    const nextRows = replacement < 0
      ? [...rows, row]
      : rows.map((prev, i) => i === replacement ? (ui.mode === 'room' ? { ...prev, name: row.name } : row) : prev);
    const keepSel = key === 'rooms' ? null : `${key}:${replacement < 0 ? nextRows.length - 1 : replacement}`;
    if (key === 'items') pointer.manualOrientLock = null;
    if (ui.mode === 'room' && doc.plan) {
      const enclosing = LayoutEngine.findZoneForPoint(doc.plan, point);
      if (enclosing) BuildingModel.renamePin(enclosing.pinId || enclosing.id, row.name);
    }
    changeSpec(key, nextRows, keepSel);
    if (ui.mode === 'room' && doc.plan) markRoomsApplied(doc.plan.zones);
    status(ui.mode === 'room' ? '已标注 ' + name + '（已同步到原图与水电）。'
      : ui.mode === 'door' ? '已设置门向。'
      : '已放置 ' + (row.label || catalog.get(row.type)?.[0] || row.type) + '（可直接拖动微调或按 R 旋转）。');
  }

  function undo() {
    if (!history.length || state.busy) return;
    doc.spec = history.pop() || null;
    ui.selected = null;
    if ($('layout-hvac')) $('layout-hvac').value = doc.spec?.data?.hvac || 'unknown';
    invalidateDraft();
    rebuildPlan();
    sync();
    status('已撤销上一次布置。');
  }

  function removeSelected() {
    if (!ui.selected || state.busy) return;
    const [key, index] = ui.selected.split(':');
    const rows = doc.spec?.data?.[key] || [];
    changeSpec(key, rows.filter((_, i) => i !== Number(index)));
    const label = key === 'doors' ? '门' : key === 'rooms' ? '房名' : '家具';
    status(`已删除所选${label}（Cmd+Z 可撤销）。`);
  }

  function rotateSelected() {
    if (ui.mode === 'furniture') {
      const sel = $('layout-back');
      const curBack = pointer.lastPreviewBack || sel.value || 'N';
      const nextBack = BACK_CYCLE[(BACK_CYCLE.indexOf(curBack) + 1) % 4];
      sel.value = nextBack;
      pointer.lastPreviewBack = nextBack;
      pointer.manualOrientLock = pointer.lastPointerPt ? { back: nextBack, at: [...pointer.lastPointerPt] } : null;
      if (pointer.lastPointerPt) {
        const res = newItem(pointer.lastPointerPt, true, false);
        $('layout-cursor').replaceChildren(...(res?.item ? [itemShape(res.item, null, false)] : []));
        drawSnapGuides(res?.guides || []);
        drawItemDistances(res?.item || null, -1);
      }
      status(`放置朝向已手动切换为 ${nextBack}。`);
      return;
    }
    const sel = selectedEntry();
    if (!sel || sel.key !== 'items') return;
    mutateSelected(row => {
      const nextBack = BACK_CYCLE[(BACK_CYCLE.indexOf(row.back || 'N') + 1) % 4];
      const next = { ...row, back: nextBack };
      delete next.rot;
      return next;
    }, '已旋转 90°。');
  }

  function snapSelectedToWall() {
    const sel = selectedEntry();
    if (!sel || sel.key !== 'items' || !doc.plan) return;
    const res = LayoutEngine.snapItem(sel.row, doc.plan, doc.spec.data.items, sel.index, {
      enabled: true, autoOrient: true, zone: activeZone(),
    });
    mutateSelected(() => res.item, '已自动面向并贴近最近墙面。');
  }

  function centerSelectedOnWall() {
    const sel = selectedEntry();
    if (!sel || sel.key !== 'items' || !doc.plan) return;
    const centered = LayoutEngine.centerOnNearestWall(sel.row, doc.plan);
    mutateSelected(() => centered, '已沿所靠墙面自动居中对齐。');
  }

  function applyPrecisionInputs() {
    const sel = selectedEntry();
    if (!sel || sel.key !== 'items') return;
    const w = Math.max(200, Math.min(5000, Math.round(Number($('layout-sel-w').value) || sel.row.w)));
    const d = Math.max(200, Math.min(4000, Math.round(Number($('layout-sel-d').value) || sel.row.d)));
    const x = Math.round(Number($('layout-sel-x').value));
    const y = Math.round(Number($('layout-sel-y').value));
    const at = [Number.isFinite(x) ? x : sel.row.at[0], Number.isFinite(y) ? y : sel.row.at[1]];
    mutateSelected(row => ({ ...row, w, d, at }), `已精准更新尺寸（${w}×${d}mm）与坐标（${at[0]}, ${at[1]}）。`);
  }

  function nudgeSelected(dx, dy) {
    const sel = selectedEntry();
    if (!sel || sel.key !== 'items') return;
    const at = [Math.round(sel.row.at[0] + dx), Math.round(sel.row.at[1] + dy)];
    mutateSelected(row => ({ ...row, at }), `已微调位置（${dx ? `${dx > 0 ? '+' : ''}${dx}mm` : `${dy > 0 ? '+' : ''}${dy}mm`}）。`);
  }

  // --- File helpers ---
  function draftLabel() { return basename() + '-布置草稿'; }
  function bytesFromBase64(value, type) {
    return new Blob([Uint8Array.from(atob(value), character => character.charCodeAt(0))], { type });
  }
  const dxfBlob = value => bytesFromBase64(value, 'application/dxf');
  const zipBlob = value => bytesFromBase64(value, 'application/zip');

  async function jsonFile(file) {
    if (!file?.size || file.size > 8 * 1024 ** 2) throw new Error('请选择 8 MB 以内的 JSON。');
    try { return JSON.parse(await file.text()); }
    catch { throw new Error('无法读取 JSON 文件。'); }
  }
  function base64File(file) {
    if (!file?.size || file.size > 64 * 1024 ** 2 || !/\.dxf$/i.test(file.name))
      throw new Error('请选择 64 MB 以内的 DXF。');
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(',')[1]);
      reader.onerror = () => reject(new Error('无法读取布置稿 DXF。'));
      reader.readAsDataURL(file);
    });
  }
  function fileButton(buttonId, inputId, read) {
    $(buttonId).addEventListener('click', () => $(inputId).click());
    $(inputId).addEventListener('change', async event => {
      const file = event.target.files[0];
      event.target.value = '';
      if (!file || state.busy) return;
      state.busy = true;
      sync();
      try { await read(file); }
      catch (err) { status(err.message || '无法读取文件。', true); }
      finally { state.busy = false; sync(); }
    });
  }

  async function runCheckView() {
    const pair = currentPair();
    if (!pair?.dxf) return;
    const payload = { dxf: pair.dxf };
    if (pair.record?.win) payload.win = pair.record.win;
    if (pair.record) payload.record = pair.record;
    if (BuildingModel.get() && !doc.imported) {
      payload.features = wallFeatures();
      if (doc.spec?.data) payload.spec = inputSpec();
    }
    await request('check', payload, '正在运行后端通行与净空检查…', async res => {
      doc.checkView = await res.json();
      ui.viewTab = 'check';
      ui.waterPick = '';
      status('后端通行净空检查完成，可切换「实时画布 / CAD 草稿 / 净空检查图」对比查看。');
    });
  }

  // --- Event Binding ---
  function bindCanvasInteractions() {
    finish.bind();
    const canvas = $('layout-canvas');
    canvas.addEventListener('click', place);
    canvas.addEventListener('dblclick', event => {
      if (ui.stage === 'mep' && mep.view === '2d' && mep.drawSys) {
        event.preventDefault();
        finishMepPipeDraw();
      }
    });

    // Wheel zoom around cursor
    canvas.addEventListener('wheel', event => {
      if (!camera.cam || state.busy) return;
      event.preventDefault();
      const factor = event.deltaY > 0 ? 1.14 : 1 / 1.14;
      zoomBy(factor, event.clientX, event.clientY);
    }, { passive: false });

    // Pointer down: resize handle OR drag furniture OR select door/room OR pan canvas
    canvas.addEventListener('pointerdown', event => {
      if (state.busy || !camera.cam) return;
      pointer.suppressNextClick = false;
      if (ui.stage === 'layout' && ui.viewTab === 'live' && !ui.mode && event.button === 0) {
        const handleEl = event.target.closest('[data-resize]');
        if (handleEl) {
          const index = Number(handleEl.dataset.index);
          const side = handleEl.dataset.resize;
          const item = doc.spec?.data?.items?.[index];
          if (item) {
            ui.selected = 'items:' + index;
            pointer.resizeItem = {
              index,
              side,
              origItem: { ...item, at: [...item.at] },
              snapshot: doc.spec,
              startZone: activeZone() || LayoutEngine.findZoneForPoint(doc.plan, item.at),
              moved: false,
            };
            canvas.setPointerCapture(event.pointerId);
            event.stopPropagation();
            return;
          }
        }
        const markEl = event.target.closest('[data-mark^="items:"]');
        if (markEl) {
          const index = Number(markEl.dataset.mark.split(':')[1]);
          const item = doc.spec?.data?.items?.[index];
          const pt = drawingPoint(event);
          if (item && pt) {
            ui.selected = markEl.dataset.mark;
            pointer.dragItem = {
              index,
              snapshot: doc.spec,
              startClient: [event.clientX, event.clientY],
              offset: [item.at[0] - pt[0], item.at[1] - pt[1]],
              startZone: activeZone() || LayoutEngine.findZoneForPoint(doc.plan, item.at),
              moved: false,
            };
            canvas.setPointerCapture(event.pointerId);
            markEl.classList.add('dragging');
            syncAuthor();
            return;
          }
        }
        const doorOrRoomEl = event.target.closest('[data-mark^="doors:"], [data-mark^="rooms:"]');
        if (doorOrRoomEl) {
          ui.selected = doorOrRoomEl.dataset.mark;
          pointer.suppressNextClick = true;
          syncAuthor();
          return;
        }
      }
      // Stage 4: Drag pipe vertices, drainage risers, WH-01 heater, or MEP terminals directly on 2D blueprint
      if (ui.stage === 'mep' && mep.view === '2d' && !mep.quickKey && !mep.waterPick && !mep.drawSys && event.button === 0 && mep.spec) {
        const vtxEl = event.target.closest('[data-mep-pipe-vtx]');
        if (vtxEl) {
          const [pipeIdx, vtxIdx] = vtxEl.dataset.mepPipeVtx.split(':').map(Number);
          if (mep.spec.waterPipes?.[pipeIdx]?.points?.[vtxIdx]) {
            mep.selectedPipe = pipeIdx;
            mep.selected = -1;
            mep.dragPipeVtx = {
              pipeIdx,
              vtxIdx,
              startClient: [event.clientX, event.clientY],
              moved: false,
            };
            canvas.setPointerCapture(event.pointerId);
            event.stopPropagation();
            return;
          }
        }
        const riserEl = event.target.closest('[data-mep-riser]');
        if (riserEl) {
          const riserIdx = Number(riserEl.dataset.mepRiser);
          const riser = mep.spec.drainRisers?.[riserIdx];
          const pt = drawingPoint(event);
          if (riser && pt) {
            mep.dragRiser = {
              riserIdx,
              startClient: [event.clientX, event.clientY],
              offset: [riser.p[0] - pt[0], riser.p[1] - pt[1]],
              moved: false,
            };
            canvas.setPointerCapture(event.pointerId);
            return;
          }
        }
        const eqEl = event.target.closest('[data-mep-equip]');
        if (eqEl && eqEl.dataset.mepEquip === 'WH-01') {
          const eq = (mep.spec.equipment || []).find(q => q.id === 'WH-01');
          const pt = drawingPoint(event);
          if (eq && pt) {
            mep.dragEquip = {
              eqId: 'WH-01',
              startClient: [event.clientX, event.clientY],
              offset: [eq.p[0] - pt[0], eq.p[1] - pt[1]],
              moved: false,
            };
            canvas.setPointerCapture(event.pointerId);
            return;
          }
        }
        const mepEl = event.target.closest('[data-mep]');
        if (mepEl) {
          const index = Number(mepEl.dataset.mep);
          const term = mep.spec.terminals?.[index];
          const pt = drawingPoint(event);
          if (term && pt) {
            mep.selected = index;
            mep.selectedPipe = -1;
            mep.drag = {
              index,
              startClient: [event.clientX, event.clientY],
              offset: [term.p[0] - pt[0], term.p[1] - pt[1]],
              moved: false,
            };
            canvas.setPointerCapture(event.pointerId);
            sync();
            return;
          }
        }
      }
      // Background pan (left button when no placement mode, or middle button anytime).
      // Defer setPointerCapture until dragged > 4px so clicks on doors/rooms/zones/MEP pipes keep their true event.target!
      if (event.button === 1 || (event.button === 0 && !ui.mode && !mep.quickKey && !mep.waterPick && !mep.drawSys && !(ui.stage === 'construction' && ui.waterPick))) {
        pointer.panState = {
          startClient: [event.clientX, event.clientY],
          startCam: { ...camera.cam },
          pointerId: event.pointerId,
          moved: false,
        };
      }
    });

    canvas.addEventListener('pointerleave', () => { $('layout-coordinates').hidden = true; });
    canvas.addEventListener('pointermove', event => {
      if (!camera.cam) return;
      const pt = drawingPoint(event);
      if (pt) pointer.lastPointerPt = pt;
      if (pt && $('layout-cursor-x') && $('layout-cursor-y')) {
        $('layout-cursor-x').textContent = pt[0];
        $('layout-cursor-y').textContent = pt[1];
        $('layout-coordinates').hidden = false;
      }

      // Stage 4: Active custom pipe vertex drag (promotes auto pipe to user-specified custom pipe!)
      if (mep.dragPipeVtx && pt && mep.spec?.waterPipes?.[mep.dragPipeVtx.pipeIdx]) {
        const movePx = Math.hypot(event.clientX - mep.dragPipeVtx.startClient[0], event.clientY - mep.dragPipeVtx.startClient[1]);
        if (movePx > 3) mep.dragPipeVtx.moved = true;
        if (!mep.dragPipeVtx.moved) return;
        const pipe = mep.spec.waterPipes[mep.dragPipeVtx.pipeIdx];
        const prev = mep.dragPipeVtx.vtxIdx > 0 ? pipe.points[mep.dragPipeVtx.vtxIdx - 1] : pipe.points[mep.dragPipeVtx.vtxIdx + 1];
        const snapped = MepEngine.snapPipePoint(pt, doc.plan, mep.spec, prev, {
          system: pipe.system,
          freeAngle: event.shiftKey,
          bypass: event.altKey,
        });
        pipe.points[mep.dragPipeVtx.vtxIdx] = snapped.pt;
        pipe.custom = true;
        pipe.auto = false;
        mep.dirty = true;
        drawMepLayers();
        renderMepControls();
        return;
      }

      // Stage 4: Active drainage riser drag -> live-recomputes kitchen & bathroom drain pipes
      if (mep.dragRiser && pt && mep.spec?.drainRisers?.[mep.dragRiser.riserIdx]) {
        const movePx = Math.hypot(event.clientX - mep.dragRiser.startClient[0], event.clientY - mep.dragRiser.startClient[1]);
        if (movePx > 3) mep.dragRiser.moved = true;
        if (!mep.dragRiser.moved) return;
        const riser = mep.spec.drainRisers[mep.dragRiser.riserIdx];
        const rawPt = [Math.round(pt[0] + mep.dragRiser.offset[0]), Math.round(pt[1] + mep.dragRiser.offset[1])];
        const z = (doc.plan.zones || []).find(r => r.name === riser.room) || LayoutEngine.findZoneForPoint(doc.plan, rawPt);
        const proj = (!event.altKey && z) ? MepEngine.projectToZoneWall(rawPt, z, { avoidOpening: false, insetMm: 95 }) : null;
        riser.p = (proj && proj.dist < 380) ? proj.pt : rawPt;
        riser.fromDrawing = true;
        MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
        mep.dirty = true;
        drawMepLayers();
        renderMepControls();
        return;
      }

      // Stage 4: Active WH-01 gas water heater drag -> moves heater + hot/cold/power interfaces together
      if (mep.dragEquip && pt && mep.spec) {
        const movePx = Math.hypot(event.clientX - mep.dragEquip.startClient[0], event.clientY - mep.dragEquip.startClient[1]);
        if (movePx > 4) mep.dragEquip.moved = true;
        if (!mep.dragEquip.moved) return;
        const rawPt = [Math.round(pt[0] + mep.dragEquip.offset[0]), Math.round(pt[1] + mep.dragEquip.offset[1])];
        MepEngine.relocateWaterSource(mep.spec, doc.plan, doc.spec?.data?.items || [], 'heater', rawPt, activeZone());
        mep.dirty = true;
        drawMepLayers();
        renderMepControls();
        return;
      }

      // Stage 4: Active MEP terminal drag (wall points magnetically slide along wall & update water pipes!)
      if (mep.drag && pt && mep.spec?.terminals?.[mep.drag.index]) {
        const movePx = Math.hypot(event.clientX - mep.drag.startClient[0], event.clientY - mep.drag.startClient[1]);
        if (movePx > 3) mep.drag.moved = true;
        if (!mep.drag.moved) return;
        const cur = mep.spec.terminals[mep.drag.index];
        const rawTerm = {
          ...cur,
          p: [Math.round(pt[0] + mep.drag.offset[0]), Math.round(pt[1] + mep.drag.offset[1]), cur.p[2]],
        };
        mep.spec.terminals[mep.drag.index] = event.altKey ? rawTerm : MepEngine.snapTerminal(rawTerm, doc.plan, { zone: activeZone() });
        if (cur.system === 'cold' || cur.system === 'hot') {
          MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
        }
        mep.dirty = true;
        drawMepLayers();
        renderMepControls();
        return;
      }

      // Stage 4: Live ortho rubber-band preview while drawing a custom water pipe
      if (ui.stage === 'mep' && mep.view === '2d' && mep.drawSys && pt && !pointer.panState) {
        const prev = mep.drawPts.length ? mep.drawPts[mep.drawPts.length - 1] : null;
        mep.drawCursor = MepEngine.snapPipePoint(pt, doc.plan, mep.spec, prev, {
          system: mep.drawSys,
          freeAngle: event.shiftKey,
          bypass: event.altKey,
        });
        drawMepLayers();
        return;
      }

      // Active cabinet/furniture edge drag-to-resize (60fps real-time wall snap + clearance validate!)
      if (pointer.resizeItem && pt) {
        pointer.resizeItem.moved = true;
        const items = doc.spec.data.items;
        const resized = LayoutEngine.resizeItemEdge(
          pointer.resizeItem.origItem,
          pointer.resizeItem.side,
          pt,
          doc.plan,
          items,
          pointer.resizeItem.index,
          { enabled: ui.snapEnabled && !event.altKey, zone: pointer.resizeItem.startZone, coarse: event.shiftKey }
        );
        const nextItems = items.slice();
        nextItems[pointer.resizeItem.index] = resized.item;
        doc.spec = { name: doc.spec.name, data: { ...doc.spec.data, items: nextItems } };
        runLiveValidation();
        drawMarks();
        drawSnapGuides(resized.guides);
        drawItemDistances(resized.item, pointer.resizeItem.index);
        if ($('layout-sel-w')) {
          $('layout-sel-w').value = Math.round(resized.item.w);
          $('layout-sel-d').value = Math.round(resized.item.d);
          $('layout-sel-x').value = Math.round(resized.item.at[0]);
          $('layout-sel-y').value = Math.round(resized.item.at[1]);
        }
        const lbl = resized.item.label || catalog.get(resized.item.type)?.[0] || resized.item.type;
        if ($('layout-toolbar-label')) $('layout-toolbar-label').textContent = `${lbl} (${resized.item.w}×${resized.item.d})`;
        renderActiveRoomControls();
        return;
      }

      // Active furniture drag (60fps real-time wall-magnet snap + validate)
      if (pointer.dragItem && pt) {
        const movePx = Math.hypot(event.clientX - pointer.dragItem.startClient[0], event.clientY - pointer.dragItem.startClient[1]);
        if (movePx > 4) pointer.dragItem.moved = true;
        if (!pointer.dragItem.moved) return;
        const items = doc.spec.data.items;
        const rawAt = [Math.round(pt[0] + pointer.dragItem.offset[0]), Math.round(pt[1] + pointer.dragItem.offset[1])];
        const raw = { ...items[pointer.dragItem.index], at: rawAt };
        // Keep locked to startZone near walls; only switch room if clearly dragged deep into another room
        let snapZone = activeZone() || pointer.dragItem.startZone;
        if (!activeZone()) {
          const curZ = LayoutEngine.findZoneForPoint(doc.plan, rawAt);
          if (curZ && curZ !== pointer.dragItem.startZone && LayoutEngine.pointInZone(rawAt, curZ)) {
            const minEdgeD = curZ.edges.reduce((m, e) => Math.min(m, LayoutEngine.dist(rawAt, e.mid)), Infinity);
            if (minEdgeD > 420) {
              pointer.dragItem.startZone = curZ;
              snapZone = curZ;
            }
          }
        }
        const snapped = LayoutEngine.snapItem(raw, doc.plan, items, pointer.dragItem.index, {
          enabled: ui.snapEnabled && !event.altKey,
          zone: snapZone,
          smartOrient: true,
          hysteresis: true,
        });
        const nextItems = items.slice();
        nextItems[pointer.dragItem.index] = snapped.item;
        doc.spec = { name: doc.spec.name, data: { ...doc.spec.data, items: nextItems } };
        runLiveValidation();
        drawMarks();
        drawSnapGuides(snapped.guides);
        drawItemDistances(snapped.item, pointer.dragItem.index);
        if ($('layout-sel-x') && $('layout-sel-x') !== document.activeElement) {
          $('layout-sel-x').value = Math.round(snapped.item.at[0]);
          $('layout-sel-y').value = Math.round(snapped.item.at[1]);
        }
        renderActiveRoomControls();
        return;
      }

      // Active background pan
      if (pointer.panState) {
        const dxPx = event.clientX - pointer.panState.startClient[0];
        const dyPx = event.clientY - pointer.panState.startClient[1];
        if (!pointer.panState.moved && Math.hypot(dxPx, dyPx) > 4) {
          pointer.panState.moved = true;
          canvas.classList.add('grabbing');
          try { canvas.setPointerCapture(pointer.panState.pointerId); } catch {}
        }
        if (!pointer.panState.moved) return;
        const rect = canvas.getBoundingClientRect();
        if (rect.width > 0 && rect.height > 0) {
          camera.cam = {
            ...pointer.panState.startCam,
            x: pointer.panState.startCam.x - (dxPx / rect.width) * pointer.panState.startCam.w,
            y: pointer.panState.startCam.y - (dyPx / rect.height) * pointer.panState.startCam.h,
          };
          applyCamera();
        }
        return;
      }

      // Placement ghost preview (with live snap guides + 4-direction distances!)
      if (state.busy || ui.stage !== 'layout' || ui.viewTab !== 'live') return;
      if (ui.mode === 'furniture' && pt) {
        const res = newItem(pt, true, event.altKey);
        $('layout-cursor').replaceChildren(...(res?.item ? [itemShape(res.item, null, false)] : []));
        drawSnapGuides(res?.guides || []);
        drawItemDistances(res?.item || null, -1);
      } else if (ui.mode === 'door' && pt) {
        const door = newDoor(pt);
        $('layout-cursor').replaceChildren(...(door ? [doorShape(door, false)] : []));
        drawSnapGuides([]);
        drawItemDistances(null, -1);
      }
    });

    const endPointer = event => {
      if (pointer.resizeItem) {
        const wasMoved = pointer.resizeItem.moved;
        const snap = pointer.resizeItem.snapshot;
        const finalItem = doc.spec?.data?.items?.[pointer.resizeItem.index];
        pointer.resizeItem = null;
        drawSnapGuides([]);
        if (wasMoved) {
          pointer.suppressNextClick = true;
          history.push(snap);
          invalidateDraft();
          sync();
          if (finalItem) status(`已伸缩调整尺寸为 ${finalItem.w}×${finalItem.d} mm。`);
        }
      }
      if (pointer.dragItem) {
        const wasMoved = pointer.dragItem.moved;
        const snap = pointer.dragItem.snapshot;
        pointer.dragItem = null;
        drawSnapGuides([]);
        if (wasMoved) {
          pointer.suppressNextClick = true;
          history.push(snap);
          invalidateDraft();
          sync();
        }
      }
      if (mep.dragPipeVtx) {
        if (mep.dragPipeVtx.moved) pointer.suppressNextClick = true;
        mep.dragPipeVtx = null;
        sync();
      }
      if (mep.dragRiser) {
        if (mep.dragRiser.moved) pointer.suppressNextClick = true;
        mep.dragRiser = null;
        sync();
      }
      if (mep.dragEquip) {
        if (mep.dragEquip.moved) pointer.suppressNextClick = true;
        mep.dragEquip = null;
        sync();
      }
      if (mep.drag) {
        if (mep.drag.moved) pointer.suppressNextClick = true;
        mep.drag = null;
        sync();
      }
      if (pointer.panState) {
        if (pointer.panState.moved) pointer.suppressNextClick = true;
        pointer.panState = null;
        canvas.classList.remove('grabbing');
      }
      try { canvas.releasePointerCapture(event.pointerId); } catch {}
    };
    canvas.addEventListener('pointerup', endPointer);
    canvas.addEventListener('pointercancel', endPointer);
    canvas.addEventListener('pointerleave', () => {
      if (!pointer.dragItem) {
        $('layout-cursor').replaceChildren();
        if (ui.mode) { drawSnapGuides([]); drawItemDistances(null, -1); }
      }
    });
  }

  function bind() {

    const uses = choiceGroup('layout-use', '功能区（可多选）', [...roomUses, '阳台'].map(name => [name, name]), [], () => {
      const chosen = Array.from(uses.elements).filter(control => control.checked).map(control => control.value);
      $('layout-name').value = roomUseLabel(chosen);
    }, true);
    $('layout-room-uses').append(uses);
    $('layout-name').addEventListener('input', () => setChoiceValue(uses, roomUsesFromName($('layout-name').value)));

    const type = $('layout-type');
    for (const [key, [name]] of catalog) type.append(new Option(name, key));
    const updateType = () => {
      const [, w, d] = catalog.get(type.value);
      $('layout-width').value = w;
      $('layout-depth').value = d;
      $('layout-tall').checked = BOX_DEFAULTS.has(type.value);
      populatePieces();
    };
    updateType();
    type.addEventListener('change', updateType);

    $('layout-piece').addEventListener('change', () => {
      const chosen = $('layout-piece').value;
      const hit = (doc.catalogPieces?.[type.value] || []).find(row => row.name === chosen);
      if (hit) {
        $('layout-width').value = hit.w;
        $('layout-depth').value = hit.d;
        ensurePieceGeometry(hit.name);
      }
    });

    $('layout-door-type').addEventListener('change', syncDoorControls);
    $('layout-door-hinge').addEventListener('change', syncDoorControls);
    $('layout-hvac').addEventListener('change', () => {
      const hvac = $('layout-hvac').value;
      doc.spec = { name: doc.spec?.name, data: { ...(doc.spec?.data || {}), hvac } };
      invalidateDraft();
      sync();
    });

    // Room-by-room panel & active-room controls
    $('layout-overview-btn').addEventListener('click', () => selectRoom(null));
    $('layout-citron-all').addEventListener('click', () => citronArrangeAll());
    $('layout-clear-room').addEventListener('click', clearCurrentRoom);
    $('layout-citron-room').addEventListener('click', () => citronArrangeRoom('fresh'));
    $('layout-citron-variant').addEventListener('click', () => citronArrangeRoom('variant'));
    $('layout-citron-complete').addEventListener('click', () => citronArrangeRoom('complete'));
    $('layout-room-rename').addEventListener('change', () => renameActiveRoom($('layout-room-rename').value));
    $('layout-room-rename').addEventListener('keydown', e => {
      if (e.key === 'Enter') { e.preventDefault(); renameActiveRoom($('layout-room-rename').value); $('layout-room-rename').blur(); }
    });
    $('layout-confirm-room').addEventListener('click', () => {
      if (!doc.plan) return;
      if (!ui.activeRoom) {
        const firstUnconfirmed = doc.plan.zones.find(z => !confirmedRooms.has(z.name));
        if (firstUnconfirmed) selectRoom(firstUnconfirmed.name);
        else next();
        return;
      }
      confirmedRooms.add(ui.activeRoom);
      const nextZone = doc.plan.zones.find(z => z.name !== ui.activeRoom && !confirmedRooms.has(z.name));
      if (nextZone) selectRoom(nextZone.name);
      else selectRoom(null);
    });

    // Stage 4: Ceiling & MEP controls + Native Unified Three.js 3D Viewport
    if ($('tab-mep-2d')) {
      const show2d = () => {
        if (mep.view === '2d') return;
        if (mep.transitioning) { afterTransition = show2d; return; }
        leaveMep3DWithFlatten(() => {
          mep.view = '2d';
          sync();
          requestAnimationFrame(() => ui.activeRoom ? focusRoom(activeZone(), false) : fitAll(false));
        });
      };
      const show3d = () => {
        if (mep.view === '3d') return;
        if (mep.transitioning) { afterTransition = show3d; return; }
        enterMep3DWithRise(camera.cam ? { ...camera.cam } : null, { autoSolve: !mep.result || mep.dirty });
      };
      $('tab-mep-2d').addEventListener('click', show2d);
      $('tab-mep-3d').addEventListener('click', show3d);
      const toggleMepLayer = key => {
        mep.layers[key] = !mep.layers[key];
        window.Mep3D?.setLayerMask(mep.layers);
        sync();
      };
      $('mep-toggle-ceilings').addEventListener('click', () => toggleMepLayer('ceilings'));
      $('mep-toggle-water').addEventListener('click', () => toggleMepLayer('water'));
      $('mep-toggle-elec').addEventListener('click', () => toggleMepLayer('elec'));
      $('mep-toggle-light').addEventListener('click', () => toggleMepLayer('light'));

      // Native 3D HUD & Display controls (实景 / 机电 / 夜景 / 漫游 + camera & inspection)
      if ($('mep3d-style-interior')) {
        $('mep3d-style-interior').addEventListener('click', () => {
          mep.style3d = 'interior';
          if ($('mep3d-wall-h')) $('mep3d-wall-h').value = '2.65';
          if ($('mep3d-wall-val')) $('mep3d-wall-val').textContent = '2.65m';
          window.Mep3D?.setDisplayOptions({ style: 'interior', wallHeight: 2.65 });
          syncMep3DStyleButtons();
          sync();
        });
      }
      if ($('mep3d-style-mep')) {
        $('mep3d-style-mep').addEventListener('click', () => {
          mep.style3d = 'mep';
          mep.night3d = false;
          if (window.Mep3D?.isWalkMode()) window.Mep3D.setWalkMode(false);
          if ($('mep3d-wall-h')) $('mep3d-wall-h').value = '0.95';
          if ($('mep3d-wall-val')) $('mep3d-wall-val').textContent = '0.95m';
          window.Mep3D?.setDisplayOptions({ style: 'mep', night: false, wallHeight: 0.95 });
          syncMep3DStyleButtons();
          sync();
        });
      }
      if ($('mep3d-night')) {
        $('mep3d-night').addEventListener('click', () => {
          mep.night3d = !mep.night3d;
          if (mep.night3d && mep.style3d !== 'interior') {
            mep.style3d = 'interior';
            if ($('mep3d-wall-h')) $('mep3d-wall-h').value = '2.65';
            if ($('mep3d-wall-val')) $('mep3d-wall-val').textContent = '2.65m';
            window.Mep3D?.setDisplayOptions({ style: 'interior', night: true, wallHeight: 2.65 });
          } else {
            window.Mep3D?.setDisplayOptions({ night: mep.night3d });
          }
          syncMep3DStyleButtons();
          sync();
        });
      }
      if ($('mep3d-walk')) {
        $('mep3d-walk').addEventListener('click', () => {
          const nextWalk = !window.Mep3D?.isWalkMode();
          window.Mep3D?.setWalkMode(nextWalk);
        });
      }
      if ($('mep3d-iso')) $('mep3d-iso').addEventListener('click', () => window.Mep3D?.setView('iso'));
      if ($('mep3d-top')) $('mep3d-top').addEventListener('click', () => window.Mep3D?.setView('top'));
      if ($('mep3d-fit')) $('mep3d-fit').addEventListener('click', () => { ui.activeRoom = null; sync(); window.Mep3D?.setView('fit'); });
      if ($('mep3d-explode')) {
        $('mep3d-explode').addEventListener('click', () => {
          mep.exploded3d = !mep.exploded3d;
          $('mep3d-explode').setAttribute('aria-pressed', String(mep.exploded3d));
          $('mep3d-explode').textContent = mep.exploded3d ? '顶面还原' : '顶面展开';
          window.Mep3D?.setDisplayOptions({ explode: mep.exploded3d });
        });
      }
      if ($('mep3d-next-issue')) {
        $('mep3d-next-issue').addEventListener('click', () => {
          const iss = window.Mep3D?.stepIssue(1);
          if (!iss) status('当前三维模型没有可定位的核查问题。');
        });
      }
      if ($('mep3d-isolate')) {
        $('mep3d-isolate').addEventListener('click', () => {
          if (!mep.selected3d || mep.selected3d.kind !== 'pipe') {
            status('请先在三维画布点选一条管线，再点击「只看所选」。');
            return;
          }
          mep.isolated3d = Boolean(window.Mep3D?.toggleIsolate());
          $('mep3d-isolate').setAttribute('aria-pressed', String(mep.isolated3d));
        });
      }
      if ($('mep3d-capture')) {
        $('mep3d-capture').addEventListener('click', () => {
          let dataUrl;
          try { dataUrl = window.Mep3D?.capturePng(basename()); }
          catch { status('截图失败，请重新打开三维视图后再试。', true); return; }
          if (!dataUrl) { status('三维画面还没准备好，请稍后再截图。', true); return; }
          const a = document.createElement('a');
          a.href = dataUrl;
          a.download = `${basename()}-三维机电截图.png`;
          a.click();
          status('已导出当前三维机电高清截图 PNG。');
        });
      }
      const displayMenu = $('mep3d-display-menu');
      document.addEventListener('pointerdown', event => {
        if (!displayMenu.contains(event.target)) displayMenu.open = false;
      });
      window.addEventListener('keydown', event => {
        if (event.key !== 'Escape' || event.isComposing) return;
        if (displayMenu.open) {
          displayMenu.open = false;
          displayMenu.querySelector('summary').focus();
        } else if (ui.stage === 'construction' && ui.waterPick) {
          ui.waterPick = '';
          sync();
          status('已取消水源定位。');
        } else return;
        event.preventDefault();
        event.stopImmediatePropagation();
      }, true);
      if ($('mep3d-wall-h')) {
        $('mep3d-wall-h').addEventListener('input', () => {
          const h = Number($('mep3d-wall-h').value) || 0;
          if ($('mep3d-wall-val')) $('mep3d-wall-val').textContent = `${h.toFixed(2)}m`;
          window.Mep3D?.setDisplayOptions({ wallHeight: h });
        });
      }
      const bindOpt = (id, key) => {
        if ($(id)) $(id).addEventListener('change', () => window.Mep3D?.setDisplayOptions({ [key]: $(id).checked }));
      };
      bindOpt('mep3d-opt-furn', 'furniture');
      bindOpt('mep3d-opt-dev', 'devices');
      bindOpt('mep3d-opt-sup', 'supports');
      bindOpt('mep3d-opt-ins', 'insulation');
      bindOpt('mep3d-opt-roof', 'roof');
      bindOpt('mep3d-opt-xray', 'xray');
      bindOpt('mep3d-opt-lbl', 'labels');

      // Right 3-tab Coordination Inspector tabs & 2D jump
      for (const tabKey of ['inspect', 'qty', 'issues']) {
        if ($(`mep3d-tab-${tabKey}`)) {
          $(`mep3d-tab-${tabKey}`).addEventListener('click', () => {
            mep.tab3d = tabKey;
            renderMep3DPanels();
          });
        }
      }
      if ($('mep3d-jump-2d')) {
        $('mep3d-jump-2d').addEventListener('click', () => {
          const tid = $('mep3d-jump-2d').dataset.terminalId;
          if (tid) jumpTo2DTerminal(tid);
        });
      }
      $('mep-rederive').addEventListener('click', () => {
        const manual = MepEdits.collect(mep.base, mep.spec)?.count || 0;
        ensureMepSpec(true);
        sync();
        status(`已按当前平面布置重新推导全屋点位${manual ? `，清除了 ${manual} 处手动修改；点「撤销」可以恢复` : ''}。`);
      });
      $('mep-slab-h').addEventListener('change', () => {
        if (!mep.spec) return;
        const before = Math.round((mep.spec.slabHeightM - 0.25) * 1000);
        mep.spec.slabHeightM = Math.max(2.5, Math.min(4.2, MepEngine.numOr($('mep-slab-h').value, HomeRules.SLAB_M)));
        const inlet = mep.spec.terminals.find(t => t.id === 'W-IN');       // the main inlet hangs from the slab
        if (inlet?.p[2] === before) inlet.p = [inlet.p[0], inlet.p[1], Math.round((mep.spec.slabHeightM - 0.25) * 1000)];
        MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
        mep.dirty = true;
        sync();
      });
      $('mep-bath-drop').addEventListener('change', () => {
        if (!mep.spec) return;
        mep.spec.bathDropM = Math.max(0, Math.min(0.45, MepEngine.numOr($('mep-bath-drop').value, 0.25)));
        MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
        mep.dirty = true;
        sync();
      });
      $('mep-ceil-kind').addEventListener('change', () => {
        const z = activeZone();
        const c = z && (mep.spec?.ceilings || []).find(r => r.name === z.name);
        if (!c) return;
        c.kind = $('mep-ceil-kind').value;
        if (c.kind === 'open') c.levelM = null;
        else if (c.levelM == null) c.levelM = MepEngine.usualLevel(doc.plan, c.name, mep.spec);
        MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
        mep.dirty = true;
        sync();
      });
      $('mep-ceil-level').addEventListener('change', () => {
        const z = activeZone();
        const c = z && (mep.spec?.ceilings || []).find(r => r.name === z.name);
        if (!c) return;
        c.levelM = Math.max(2.0, Math.min(3.8, Number($('mep-ceil-level').value) || MepEngine.usualLevel(doc.plan, c.name, mep.spec)));
        MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
        mep.dirty = true;
        sync();
      });
      $('mep-sel-z').addEventListener('change', () => {
        const t = mep.selected >= 0 ? mep.spec?.terminals?.[mep.selected] : null;
        if (!t) return;
        t.p[2] = Math.max(-500, Math.min(4000, Math.round(Number($('mep-sel-z').value) || t.p[2])));
        mep.dirty = true;
        sync();
        status(`已将「${t.use}」标高调整为 ${t.p[2]} mm。`);
      });
      if ($('mep-sel-use')) {
        $('mep-sel-use').addEventListener('change', () => {
          const t = mep.selected >= 0 ? mep.spec?.terminals?.[mep.selected] : null;
          const v = $('mep-sel-use').value.trim();
          if (!t || !v) return;
          t.use = v;
          t.shortTag = v.replace(/^.+?·/, '').slice(0, 5);
          mep.dirty = true;
          sync();
          status(`已更新点位用途为「${v}」。`);
        });
      }
      $('mep-remove').addEventListener('click', () => {
        if (mep.selected < 0 || !mep.spec?.terminals?.[mep.selected]) return;
        const removed = mep.spec.terminals[mep.selected];
        if (removed.role === 'source') return;
        mep.spec.terminals.splice(mep.selected, 1);
        if (removed.system === 'cold' || removed.system === 'hot') {
          MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
        }
        mep.selected = -1;
        mep.dirty = true;
        sync();
        status(`已删除点位「${removed.use}」。`);
      });

      // Stage 4: User-specified water pipes, sources & pipe toolbar
      if ($('mep-water-mode')) {
        $('mep-water-mode').addEventListener('change', () => {
          if (!mep.spec) return;
          mep.spec.waterRouteMode = $('mep-water-mode').value || 'ceiling';
          MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
          mep.dirty = true;
          sync();
          status(`已切换给水敷设方式为「${MepEngine.WATER_ROUTE_MODES[mep.spec.waterRouteMode] || mep.spec.waterRouteMode}」。`);
        });
      }
      const toggleWaterPick = (kind, tip) => {
        const next = mep.waterPick === kind ? '' : kind;
        clearMepToolModes();
        mep.waterPick = next;
        mep.selected = -1;
        mep.selectedPipe = -1;
        mep.view = '2d';
        sync();
        if (mep.waterPick) status(tip);
      };
      if ($('mep-pick-inlet')) $('mep-pick-inlet').addEventListener('click', () => toggleWaterPick('inlet', '请在平面图上点击指定「入户总进水口 (W-IN)」位置（自动贴墙）。'));
      if ($('mep-pick-heater')) $('mep-pick-heater').addEventListener('click', () => toggleWaterPick('heater', '请在厨房或阳台墙边点击指定「燃气热水器 (WH-01)」位置。'));
      if ($('mep-pick-riser')) $('mep-pick-riser').addEventListener('click', () => toggleWaterPick('riser', '请在厨房或卫生间内点击指定「排水立管」位置，排水管路将自动重连。'));

      const togglePipeDraw = (sys, label) => {
        const next = mep.drawSys === sys ? '' : sys;
        clearMepToolModes();
        mep.drawSys = next;
        mep.selected = -1;
        mep.selectedPipe = -1;
        mep.view = '2d';
        sync();
        if (mep.drawSys) status(`正在绘制「${label}」：在图上逐点点击确定走向（自动正交与接口吸附，按 Shift 斜线），双击或按 Enter 完成。`);
      };
      if ($('mep-draw-cold')) $('mep-draw-cold').addEventListener('click', () => togglePipeDraw('cold', '指定冷水管'));
      if ($('mep-draw-hot')) $('mep-draw-hot').addEventListener('click', () => togglePipeDraw('hot', '指定热水管'));
      if ($('mep-draw-drain')) $('mep-draw-drain').addEventListener('click', () => togglePipeDraw('drain', '指定排水管'));
      if ($('mep-draw-finish')) $('mep-draw-finish').addEventListener('click', finishMepPipeDraw);
      if ($('mep-draw-cancel')) $('mep-draw-cancel').addEventListener('click', () => { clearMepToolModes(); sync(); status('已取消绘制水管。'); });
      if ($('mep-reset-water')) {
        $('mep-reset-water').addEventListener('click', () => {
          if (!mep.spec) return;
          mep.spec.waterPipes = (mep.spec.waterPipes || []).filter(p => !p.custom);
          if (mep.spec.waterRouteMode === 'custom-only') mep.spec.waterRouteMode = 'ceiling';
          MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
          mep.selectedPipe = -1;
          mep.dirty = true;
          sync();
          status('已清除自定义水管，恢复厨卫自动冷热水与排水管路标记。');
        });
      }

      const mutateSelectedPipe = (fn, msg) => {
        const pipe = mep.selectedPipe >= 0 ? mep.spec?.waterPipes?.[mep.selectedPipe] : null;
        if (!pipe) return;
        fn(pipe);
        pipe.custom = true;
        pipe.auto = false;
        mep.dirty = true;
        sync();
        if (msg) status(msg);
      };
      if ($('mep-pipe-dn')) {
        $('mep-pipe-dn').addEventListener('change', () => mutateSelectedPipe(p => {
          const oldDn = p.dn;
          p.dn = $('mep-pipe-dn').value;
          if (oldDn && p.label && p.label.includes(oldDn)) p.label = p.label.replace(oldDn, p.dn);
        }, '已更新所选管路管径。'));
      }
      if ($('mep-pipe-mount')) {
        $('mep-pipe-mount').addEventListener('change', () => mutateSelectedPipe(p => {
          p.mount = $('mep-pipe-mount').value;
          if (p.mount === 'floor' && p.z > 0) p.z = p.system === 'drain' ? -120 : -30;
          else if (p.mount === 'ceiling' && p.z < 1000) p.z = Math.round((MepEngine.slabOf(mep.spec) - MepEngine.numOr(mep.spec.bathDropM, 0.25) - 0.10) * 1000);
        }, '已更新所选管路敷设方式。'));
      }
      if ($('mep-pipe-z')) {
        $('mep-pipe-z').addEventListener('change', () => mutateSelectedPipe(p => {
          p.z = Math.max(-500, Math.min(4000, Math.round(Number($('mep-pipe-z').value) || p.z)));
        }, '已更新所选管路标高。'));
      }
      if ($('mep-pipe-text')) {
        $('mep-pipe-text').addEventListener('change', () => mutateSelectedPipe(p => {
          const v = $('mep-pipe-text').value.trim();
          if (v) p.label = v;
        }, '已更新所选管路标注。'));
      }
      if ($('mep-pipe-remove')) {
        $('mep-pipe-remove').addEventListener('click', () => {
          if (mep.selectedPipe < 0 || !mep.spec?.waterPipes?.[mep.selectedPipe]) return;
          const removed = mep.spec.waterPipes[mep.selectedPipe];
          mep.spec.waterPipes.splice(mep.selectedPipe, 1);
          if (removed.custom) MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
          mep.selectedPipe = -1;
          mep.dirty = true;
          sync();
          status(`已移除管路「${removed.label || removed.id}」。`);
        });
      }
      $('mep-solve-btn').addEventListener('click', () => {
        if (mep.view === '2d') void solveMep3D(false, { skipPreview: true });
        else solveMep3D(true);
      });
      const dlEndpoint = async (url, filename, mime, pendingMsg) => {
        if (mep.solving) { status('三维机电正在求解，完成后再导出。', true); return; }
        // The server exports its last solve: after any edit solve again first, and ask for exactly that version
        if (mep.dirty || !mep.result) {
          await solveMep3D(mep.view === '3d', { skipPreview: true });
          if (mep.dirty || !mep.result) return;
        }
        url += `?version=${mep.result.version}`;
        try {
          if (pendingMsg) status(pendingMsg);
          const resp = await fetch(url, { headers: requestHeaders() });
          if (!resp.ok) {
            const payload = await resp.json().catch(() => null);
            throw new Error(payload?.error || '尚未生成对应导出文件');
          }
          const blob = await resp.blob();
          download(new Blob([blob], { type: mime }), filename);
          status(`已导出 ${filename}。`);
        } catch (err) {
          status(err.message || '导出失败。', true);
        }
      };
      $('mep-dl-csv').addEventListener('click', () => dlEndpoint('/api/mep-export-csv', basename() + '-三维机电工程量.csv', 'text/csv; charset=utf-8'));
      $('mep-dl-html').addEventListener('click', () => dlEndpoint('/api/mep-export-html', basename() + '-三维机电检查模型.html', 'text/html; charset=utf-8', '正在打包单文件离线 3D 检查模型…'));
      $('mep-dl-case').addEventListener('click', () => dlEndpoint('/api/mep-export-case', basename() + '.construction-case.json', 'application/json; charset=utf-8'));
    }

    // Overlay & zoom HUD buttons
    $('layout-toggle-clearance').addEventListener('click', () => { ui.showClearances = !ui.showClearances; sync(); });
    $('layout-toggle-doors').addEventListener('click', () => { ui.showDoorZones = !ui.showDoorZones; sync(); });
    $('layout-toggle-snap').addEventListener('click', () => { ui.snapEnabled = !ui.snapEnabled; sync(); });
    $('layout-focus-room').addEventListener('click', () => focusRoom(activeZone(), true));
    $('layout-fit').addEventListener('click', () => fitAll(true));
    $('layout-plus').addEventListener('click', () => zoomBy(1 / 1.28));
    $('layout-minus').addEventListener('click', () => zoomBy(1.28));

    // Tool switcher
    for (const tool of ['room', 'furniture', 'door']) {
      $('layout-' + tool).addEventListener('click', () => {
        ui.viewTab = 'live';
        ui.activeQuickKey = '';
        ui.mode = ui.mode === tool ? '' : tool;
        ui.selected = null;
        $('layout-cursor').replaceChildren();
        sync();
      });
    }

    bindCanvasInteractions();

    // Floating toolbar & undo
    $('layout-rotate').addEventListener('click', rotateSelected);
    $('layout-snap-wall').addEventListener('click', snapSelectedToWall);
    if ($('layout-center-wall')) $('layout-center-wall').addEventListener('click', centerSelectedOnWall);
    for (const id of ['layout-sel-w', 'layout-sel-d', 'layout-sel-x', 'layout-sel-y']) {
      if ($(id)) {
        $(id).addEventListener('change', applyPrecisionInputs);
        $(id).addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); applyPrecisionInputs(); $(id).blur(); } });
      }
    }
    $('layout-toggle-tall').addEventListener('click', () => mutateSelected(row => ({
      ...row, tall: !row.tall,
    }), '已切换是否到顶。'));
    $('layout-flip-hinge').addEventListener('click', () => mutateSelected(row => ({
      ...row, hinge: { W: 'E', E: 'W', N: 'S', S: 'N' }[row.hinge || 'W'],
    }), '已翻转门铰链端。'));
    $('layout-flip-open').addEventListener('click', () => mutateSelected(row => ({
      ...row, open: { N: 'S', S: 'N', E: 'W', W: 'E' }[row.open || 'N'],
    }), '已翻转开门方向。'));
    $('layout-remove').addEventListener('click', removeSelected);

    // Keyboard shortcuts in Stage 3 & Stage 4
    window.addEventListener('keydown', event => {
      if (event.isComposing || event.target?.isContentEditable) return;
      const tag = event.target?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      if (ui.stage === 'mep' && (event.metaKey || event.ctrlKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'z') {
        event.preventDefault();
        undoStage();
        return;
      }
      if (ui.stage === 'mep' && mep.view === '2d') {
        if (event.key === 'Escape') {
          clearMepToolModes(); mep.selected = -1; mep.selectedPipe = -1; sync();
        } else if (event.key === 'Enter' && mep.drawSys) {
          event.preventDefault();
          finishMepPipeDraw();
        } else if (event.key === 'Backspace' && mep.drawSys && mep.drawPts.length) {
          event.preventDefault();
          mep.drawPts.pop();
          drawMepLayers();
        } else if ((event.key === 'Delete' || event.key === 'Backspace') && mep.selected >= 0) {
          event.preventDefault();
          $('mep-remove')?.click();
        } else if ((event.key === 'Delete' || event.key === 'Backspace') && mep.selectedPipe >= 0) {
          event.preventDefault();
          $('mep-pipe-remove')?.click();
        }
        return;
      }
      if (ui.stage !== 'layout' || ui.viewTab !== 'live') return;
      const step = event.shiftKey ? 10 : 50;
      if ((event.metaKey || event.ctrlKey) && !event.altKey && event.key.toLowerCase() === 'z') {
        event.preventDefault();
        undoStage();
      } else if (!event.metaKey && !event.ctrlKey && !event.altKey && event.key.toLowerCase() === 'r') {
        event.preventDefault();
        rotateSelected();
      } else if (event.key === 'ArrowUp' && ui.selected?.startsWith('items:')) {
        event.preventDefault();
        nudgeSelected(0, step);
      } else if (event.key === 'ArrowDown' && ui.selected?.startsWith('items:')) {
        event.preventDefault();
        nudgeSelected(0, -step);
      } else if (event.key === 'ArrowLeft' && ui.selected?.startsWith('items:')) {
        event.preventDefault();
        nudgeSelected(-step, 0);
      } else if (event.key === 'ArrowRight' && ui.selected?.startsWith('items:')) {
        event.preventDefault();
        nudgeSelected(step, 0);
      } else if ((event.key === 'Delete' || event.key === 'Backspace') && ui.selected) {
        event.preventDefault();
        removeSelected();
      } else if (event.key === 'Escape') {
        ui.mode = ''; ui.activeQuickKey = ''; ui.selected = null;
        $('layout-cursor').replaceChildren();
        drawSnapGuides([]);
        drawItemDistances(null, -1);
        sync();
      }
    });

    // View tabs & CAD build / check
    $('tab-live').addEventListener('click', () => { ui.viewTab = 'live'; sync(); });
    $('tab-draft').addEventListener('click', () => { ui.viewTab = 'draft'; sync(); });
    $('tab-check').addEventListener('click', () => { ui.viewTab = 'check'; sync(); });
    $('layout-build').addEventListener('click', () => buildCadDraft(true));
    $('layout-run-check').addEventListener('click', runCheckView);
    $('construction-run-check').addEventListener('click', runCheckView);

    // Import / Export
    fileButton('layout-pick-spec', 'layout-spec-file', async file => {
      const data = await jsonFile(file);
      if (!data || typeof data !== 'object' || Array.isArray(data)) throw new Error('布置规格须为 JSON 对象。');
      for (const key of specKeys) {
        if (key in data && (!Array.isArray(data[key]) || data[key].length > 1000 ||
          !data[key].every(row => row && typeof row === 'object' && !Array.isArray(row))))
          throw new Error('布置规格的 ' + key + ' 格式无效。');
      }
      if (unsaved() && !confirm('载入将替换尚未保存的布置。确定继续吗？')) return;
      if (Array.isArray(data.rooms)) {
        data.rooms = data.rooms.map(r => ({ ...r, override: true }));
      }
      doc.spec = { name: file.name, data };
      doc.saved = data; ui.selected = null; history.length = 0;
      if ($('layout-hvac')) $('layout-hvac').value = data.hvac || 'unknown';
      invalidateDraft();
      rebuildPlan();
      markRoomsApplied(doc.plan?.zones);
      status('已载入布置规格。');
    });
    $('layout-download-spec').addEventListener('click', () => {
      const payload = inputSpec();
      download(JSON.stringify(payload, null, 2), basename() + '.布置.json', 'application/json');
      doc.saved = doc.spec.data;
      status('已保存可编辑布置 JSON。');
    });
    $('layout-download-base').addEventListener('click', () => request('base', { features: wallFeatures() }, '正在整理拆改底图…', async res => {
      download(await res.blob(), basename() + '-拆改底图.dxf');
      status('已导出拆改底图 DXF。');
    }));
    $('layout-download-draft').addEventListener('click', () => download(dxfBlob(doc.draft.dxf), draftLabel() + '.dxf'));
    $('layout-download-record').addEventListener('click', () => download(JSON.stringify(doc.draft.record, null, 2), 'layout.data.json', 'application/json'));

    // Stage 4: Construction set
    fileButton('construction-pick-dxf', 'construction-dxf-file', async file => {
      const dxf = await base64File(file);
      doc.imported = { ...doc.imported, dxf, name: file.name };
      doc.result = doc.checkView = null;
      clearApproval();
      status('已载入布置稿 DXF。如已在 CAD 改图，可点击「从布置稿重建核对数据」。');
    });
    fileButton('construction-pick-record', 'construction-record-file', async file => {
      const record = await jsonFile(file);
      if (record?.schema !== 'cad-layout/1') throw new Error('请载入 cad-layout/1 布置核对数据。');
      doc.imported = { ...doc.imported, record };
      doc.result = null;
      clearApproval();
      status('已载入布置核对数据。');
    });
    $('construction-rebuild').addEventListener('click', async () => {
      const pair = currentPair();
      if (!pair?.dxf) return;
      const hvac = $('layout-hvac')?.value || pair.record?.hvac || 'unknown';
      await request('rebuild-record', { dxf: pair.dxf, prevRecord: pair.record || null, hvac }, '正在从布置稿重建核对数据…', async res => {
        const rebuilt = await res.json();
        if (doc.imported) doc.imported = { ...doc.imported, record: rebuilt.record };
        else if (doc.draft) doc.draft = { ...doc.draft, record: rebuilt.record };
        doc.result = null;
        clearApproval();
        status(rebuilt.summary);
      });
    });
    $('construction-use-draft').addEventListener('click', () => {
      doc.imported = doc.result = doc.checkView = null; ui.viewTab = 'draft'; clearApproval(); sync();
    });

    $('construction-water-enable').addEventListener('change', () => {
      if (!$('construction-water-enable').checked) ui.waterPick = '';
      doc.result = null; sync();
    });
    $('water-pick-inlet').addEventListener('click', () => {
      ui.waterPick = ui.waterPick === 'inlet' ? '' : 'inlet';
      sync();
      if (ui.waterPick) requestAnimationFrame(() => fitAll(false));
    });
    $('water-pick-heater').addEventListener('click', () => {
      ui.waterPick = ui.waterPick === 'heater' ? '' : 'heater';
      sync();
      if (ui.waterPick) requestAnimationFrame(() => fitAll(false));
    });
    for (const id of ['water-inlet-x', 'water-inlet-y', 'water-heater-x', 'water-heater-y', 'water-heater-side', 'construction-area-enable']) {
      $(id).addEventListener('input', () => {
        if (id.startsWith('water-')) ui.waterAutoFilled = false;
        doc.result = null; sync();
      });
    }
    // Global 5-stage topbar stepper navigation
    const stepper = $('stage-stepper');
    if (stepper) {
      for (const btn of stepper.querySelectorAll('.stage-step')) {
        btn.addEventListener('click', () => {
          const target = btn.dataset.stage;
          ui.fromSheet = false;
          if (target) goToStage(target);
        });
      }
    }
    for (const id of ['construction-by', 'construction-basis']) {
      $(id).addEventListener('input', sync);
    }

    table.bind();
    $('auto-stop').addEventListener('click', stopAuto);
    $('workspace').addEventListener('pointerdown', event => { if (ui.auto && !event.target.closest('#auto-caption')) stopAuto(); }, true);
    $('next-step').addEventListener('click', () => { const step = nextStep(); if (!step.disabled) step.run?.(); });
    $('prev-step').addEventListener('click', back);
    $('stage-undo').addEventListener('click', undoStage);
    $('layout-fix-all').addEventListener('click', fixAllConflicts);
  }

  /** Rooms were added or changed from outside a stage: take them over where the user is. */
  async function follow() {
    await syncFromBuildingModel();
    sync();
  }

  return { finish, follow, fit: () => requestAnimationFrame(() => fitAll(false)), active, unsaved, reset, sync, syncNextBar, bind, goToStage, present, stage: currentGlobalStage, serialize, hydrate, expertTools };
})();
