'use strict';

const WallWorkflow = (() => {
  const uiState = { active: false, view: 'change' };
  const active = () => uiState.active && Boolean(BuildingModel.get());
  const changes = () => active() && uiState.view === 'change';
  const view = () => uiState.view;
  const canEnter = () => !!state.box && !state.busy && !!state.drawing?.scope && !state.drawing.needsRegion;
  const unsaved = () => Boolean(BuildingModel.get()) && BuildingModel.hasUnsavedWallPlan();
  const name = f => f.id.startsWith('new-wall-') ? f.name || '新建墙 ' + f.id.split('-').at(-1) : f.wallId ? f.name : label(f);
  const key = f => Corrections.identity(f, closedFeature);
  const protectedKind = new Set(['wall-load', 'column', 'beam', 'flue', 'pipe']);
  const bodyOf = f => BuildingModel.get()?.walls.find(w => w.id === (f?.wallId || f?.id));
  const canMark = f => (f?.wallId ? BuildingModel.canMarkWall(bodyOf(f)) : BuildingModel.canMarkWall(f));
  const list = () => BuildingModel.getWallList(uiState.view);
  const current = () => list().find(f => f.id === state.selected);
  const showOriginal = () => !active() || uiState.view !== 'after';

  const WALL_THICKNESS_PRESETS = [100, 120, 150, 200, 240];
  const DOOR_WIDTH_PRESETS = [800, 850, 900, 1000, 1200, 1500];
  const ALIGN_CYCLE = ['center', 'left', 'right'];
  const ALIGN_LABELS = { center: '居中', left: '左侧齐', right: '右侧齐' };
  let lastWallOpts = { thickness: 120, align: 'center', ortho: true, shape: 'wall' };
  let lastDoorWidth = 900;
  let lastNudgeStep = 50;

  // --- Wall Geometry Helpers ---
  function wallStrip(a, b, thickness = 120, align = 'center') {
    const dx = b[0] - a[0], dy = b[1] - a[1];
    const len = Math.hypot(dx, dy);
    if (len < 1) return null;
    const ux = dx / len, uy = dy / len;
    const nx = -uy, ny = ux;
    const t = Math.max(20, Math.min(1000, Number(thickness) || 120));
    const offL = align === 'left' ? t : align === 'right' ? 0 : t / 2;
    const offR = align === 'left' ? 0 : align === 'right' ? -t : -t / 2;
    const r = v => Math.round(v * 10) / 10;
    return [
      [r(a[0] + nx * offL), r(a[1] + ny * offL)],
      [r(b[0] + nx * offL), r(b[1] + ny * offL)],
      [r(b[0] + nx * offR), r(b[1] + ny * offR)],
      [r(a[0] + nx * offR), r(a[1] + ny * offR)],
    ];
  }

  function extractAxis(f) {
    if (!f?.points || f.points.length !== 4) return null;
    const p = f.points;
    const d01 = dist(p[0], p[1]), d12 = dist(p[1], p[2]), d23 = dist(p[2], p[3]), d30 = dist(p[3], p[0]);
    if (Math.abs(d01 - d23) > Math.max(15, Math.max(d01, d23) * 0.08) ||
        Math.abs(d12 - d30) > Math.max(15, Math.max(d12, d30) * 0.08)) return null;
    let a, b, thickness;
    if (d01 >= d12) {
      a = [(p[0][0] + p[3][0]) / 2, (p[0][1] + p[3][1]) / 2];
      b = [(p[1][0] + p[2][0]) / 2, (p[1][1] + p[2][1]) / 2];
      thickness = (d12 + d30) / 2;
    } else {
      a = [(p[0][0] + p[1][0]) / 2, (p[0][1] + p[1][1]) / 2];
      b = [(p[3][0] + p[2][0]) / 2, (p[3][1] + p[2][1]) / 2];
      thickness = (d01 + d23) / 2;
    }
    const len = dist(a, b);
    if (len < 1) return null;
    const ux = (b[0] - a[0]) / len, uy = (b[1] - a[1]) / len;
    return {
      a: a.map(v => Math.round(v * 10) / 10),
      b: b.map(v => Math.round(v * 10) / 10),
      len: Math.round(len),
      thickness: Math.round(thickness),
      ux, uy, nx: -uy, ny: ux,
    };
  }

  function constrainOrtho(anchor, point, enabled) {
    if (!enabled || !anchor || !point) return point;
    const dx = point[0] - anchor[0], dy = point[1] - anchor[1];
    return Math.abs(dx) >= Math.abs(dy) ? [point[0], anchor[1]] : [anchor[0], point[1]];
  }

  function raycastEdges(origin, dx, dy, edges, excludeId, maxDist = 8000, minDist = 15) {
    let best = null;
    const ox = origin[0], oy = origin[1];
    for (const e of edges) {
      if (!e || e.id === excludeId) continue;
      if (!WALLS.has(e.kind) && !['column', 'flue', 'pipe', 'window', 'door'].includes(e.kind)) continue;
      const sx = e.b[0] - e.a[0], sy = e.b[1] - e.a[1];
      const denom = dx * sy - dy * sx;
      if (Math.abs(denom) < 1e-6) continue;
      const qpx = e.a[0] - ox, qpy = e.a[1] - oy;
      const t = (qpx * sy - qpy * sx) / denom;
      const u = (qpx * dy - qpy * dx) / denom;
      if (t >= minDist && t <= maxDist && u >= -1e-4 && u <= 1 + 1e-4) {
        if (!best || t < best.dist) {
          best = { dist: Math.round(t), point: [Math.round((ox + dx * t) * 10) / 10, Math.round((oy + dy * t) * 10) / 10], kind: e.kind };
        }
      }
    }
    return best;
  }

  function otrackPoint(rawPoint, edges, excludeId, scale) {
    const thresh = 9 / Math.max(1e-4, scale || 1);
    let bestX = null, bestXd = thresh, bestY = null, bestYd = thresh;
    const px = rawPoint[0], py = rawPoint[1];
    for (const e of edges) {
      if (!e || e.id === excludeId) continue;
      if (!WALLS.has(e.kind) && !['column', 'flue', 'pipe', 'window', 'door'].includes(e.kind)) continue;
      for (const v of [e.a, e.b]) {
        const dx = Math.abs(v[0] - px);
        if (dx < bestXd && Math.abs(v[1] - py) < 6000) {
          bestXd = dx; bestX = { val: v[0], ref: v, dist: Math.abs(v[1] - py) };
        } else if (bestX && Math.abs(dx - bestXd) < 0.5 && Math.abs(v[1] - py) < bestX.dist) {
          bestX = { val: v[0], ref: v, dist: Math.abs(v[1] - py) };
        }
        const dy = Math.abs(v[1] - py);
        if (dy < bestYd && Math.abs(v[0] - px) < 6000) {
          bestYd = dy; bestY = { val: v[1], ref: v, dist: Math.abs(v[0] - px) };
        } else if (bestY && Math.abs(dy - bestYd) < 0.5 && Math.abs(v[0] - px) < bestY.dist) {
          bestY = { val: v[1], ref: v, dist: Math.abs(v[0] - px) };
        }
      }
    }
    if (!bestX && !bestY) return null;
    const pt = [bestX ? Math.round(bestX.val * 10) / 10 : Math.round(px * 10) / 10,
                bestY ? Math.round(bestY.val * 10) / 10 : Math.round(py * 10) / 10];
    const guides = [];
    if (bestX) guides.push({ from: bestX.ref, to: pt, axis: 'X' });
    if (bestY) guides.push({ from: bestY.ref, to: pt, axis: 'Y' });
    const labelText = bestX && bestY ? '双轴对齐' : bestX ? '竖向对齐 X' : '横向对齐 Y';
    return { point: pt, type: 'otrack', guides, label: labelText };
  }

  function wallDistances(origin, edges, excludeId) {
    if (!origin || !edges?.length) return [];
    const dirs = [
      { name: 'W', dx: -1, dy: 0 }, { name: 'E', dx: 1, dy: 0 },
      { name: 'N', dx: 0, dy: 1 }, { name: 'S', dx: 0, dy: -1 },
    ];
    const hits = [];
    for (const d of dirs) {
      const hit = raycastEdges(origin, d.dx, d.dy, edges, excludeId, 7000, 30);
      if (hit) hits.push({ dir: d.name, from: origin, to: hit.point, dist: hit.dist });
    }
    return hits;
  }

  function doorCutPreview(wallFeature, cursorPoint, width = 900) {
    const axis = extractAxis(wallFeature);
    if (!axis || !cursorPoint) return null;
    const w = Math.max(300, Math.min(Math.max(300, axis.len - 20), Number(width) || 900));
    const vx = cursorPoint[0] - axis.a[0], vy = cursorPoint[1] - axis.a[1];
    const half = w / 2;
    const along = Math.max(half, Math.min(axis.len - half, vx * axis.ux + vy * axis.uy));
    const p1 = [axis.a[0] + axis.ux * (along - half), axis.a[1] + axis.uy * (along - half)];
    const p2 = [axis.a[0] + axis.ux * (along + half), axis.a[1] + axis.uy * (along + half)];
    return {
      poly: wallStrip(p1, p2, axis.thickness + 80, 'center'),
      p1, p2,
      center: [axis.a[0] + axis.ux * along, axis.a[1] + axis.uy * along],
      width: Math.round(w),
      distA: Math.round(along - half),
      distB: Math.round(axis.len - (along + half)),
      axis,
    };
  }

  function protectedIds() {
    const ids = new Set();
    for (const f of state.base.values()) if (protectedKind.has(f.kind)) ids.add(f.id);
    for (const f of state.features) if (protectedKind.has(f.kind)) ids.add(f.id);
    return ids;
  }

  function syncModelFromStage1() {
    if (typeof commitRoomName === 'function') commitRoomName();
    return BuildingModel.syncFromStage1(state.drawing, state.features.filter(visibleFeature), protectedIds());
  }

  /** A click on the corner between two walls means the nearer one. */
  function pieceNear(id, pos) {
    const mates = BuildingModel.getWallPieces().filter(f => f.wallId === id);
    if (!mates.length) return id;
    const gap = f => Math.min(...f.points.map((p, i) => distanceToSegment(pos, p, f.points[(i + 1) % 4]).distance));
    return mates.reduce((best, f) => (gap(f) < gap(best) ? f : best)).id;
  }

  // --- Workflow Lifecycle ---
  function reset() {
    uiState.active = false;
    uiState.view = 'change';
  }

  function enter() {
    if (!canEnter()) return;
    if (!BuildingModel.get()) syncModelFromStage1();
    uiState.active = true;
    state.selected = null;
    state.openKind = state.soloKind = state.evidenceId = null;
    state.wallGroupsOpen = false;
    $('objects').scrollTop = 0;
    stopEditing();
    void BuildingModel.deriveRooms({ immediate: true });
    void BuildingModel.loadSegments().then(() => { if (uiState.active && !ProductionWorkflow.active()) render(); });
    status('点一道墙就能拆或开门洞；不用改墙的话，直接点「下一步」。');
  }

  function leave() {
    if (state.busy) return;
    uiState.active = false;
    state.selected = null;
    state.openKind = state.soloKind = state.evidenceId = null;
    state.wallGroupsOpen = false;
    $('objects').scrollTop = 0;
    state.planView = true;
    stopEditing();
    status(BuildingModel.hasPlan() ? '已回到原图，看到的是拆改后的房间。点一间房就能改名、改面积。' : '已回到原图识别。');
  }

  function setView(nextView) {
    if (state.busy) return;
    uiState.view = nextView;
    if (nextView === 'before' && state.selected?.startsWith('new-wall-')) state.selected = null;
    stopEditing();
  }

  function sync() {
    const enabled = active(), locked = state.busy;
    const opening = enabled && $('wall-views').hidden;
    const counts = BuildingModel.wallCounts();
    $('canvas').setAttribute('aria-busy', String(locked));
    for (const id of ['wall-views', 'wall-metrics', 'wall-exports']) $(id).hidden = !enabled;
    $('region').hidden = enabled;
    $('review-metrics').hidden = enabled || !state.box;
    $('review-exports').hidden = enabled || !state.drawing;
    $('scope').disabled = enabled || !state.drawing?.scopes;
    $('unit').disabled = enabled;
    $('add').textContent = enabled ? '＋ 新建墙' : '＋ 补画';
    $('add').disabled = enabled ? locked || !changes() : (!state.box || !!state.drawing.needsRegion);
    setMotionText($('view-title'), layerName(enabled ? 'wall' : 'review'));
    $('wall-read').disabled = $('wall-save').disabled = $('wall-save-copy').disabled = locked;
    $('wall-save').hidden = !enabled || !unsaved();
    $('wall-save-copy').hidden = !enabled || unsaved() || !(counts.removed || counts.added);
    syncDocumentActions();
    RoomTools.syncViews();
    ProductionWorkflow.sync();
    if (!enabled) return;
    for (const v of ['before', 'change', 'after', 'compare']) {
      const el = $('wall-' + v);
      el.setAttribute('aria-pressed', String(v === uiState.view));
      el.disabled = locked;
    }
    $('wall-compare').disabled = locked || (uiState.view !== 'compare' && !counts.removed && !counts.added);
    if (opening) revealSequence($('wall-views').querySelectorAll('button'));
    $('wall-cut-total').textContent = String(counts.removed);
    $('wall-new-total').textContent = String(counts.added);
  }

  function plotFeatures(v = uiState.view) {
    return BuildingModel.getPlotFeatures(v);
  }

  function updateNewWall(f, points, message) {
    if (!points || points.length < 3) return false;
    const axis = extractAxis({ points });
    const ok = BuildingModel.updateNewWall(f.id, { points, thickness: axis ? axis.thickness : f.thickness });
    if (!ok) return false;
    state.selected = f.id;
    stopEditing();
    status(message);
    return true;
  }

  function extendNewWall(f, which, edges) {
    const axis = extractAxis(f);
    if (!axis) return;
    const origin = which === 'a' ? axis.a : axis.b;
    const dx = which === 'a' ? -axis.ux : axis.ux;
    const dy = which === 'a' ? -axis.uy : axis.uy;
    const hit = raycastEdges(origin, dx, dy, edges, f.id, 9000, 10);
    if (!hit) { status('该方向未找到可贴靠的墙体。', true); return; }
    const na = which === 'a' ? hit.point : axis.a;
    const nb = which === 'b' ? hit.point : axis.b;
    const pts = wallStrip(na, nb, axis.thickness, 'center');
    if (pts) updateNewWall(f, pts, `已将新建墙延伸 ${hit.dist} mm 并贴齐对墙。`);
  }

  function undo() {
    if (state.busy || !BuildingModel.undoWallEdit()) return;
    state.selected = null;
    stopEditing();
    status('已撤销上一次拆改，房间面积已恢复。');
  }

  function startSketch(wallOp = 'new', target = null) {
    if (!changes() || state.busy || state.sketch) return;
    if ((wallOp === 'cut' || wallOp === 'door') && !canMark(target)) return;
    if (wallOp === 'new' && BuildingModel.wallCounts().added >= WallPlan.MAX_WALLS) {
      status('新建墙体项目已达上限。', true); return;
    }
    stopEditing();
    if (wallOp === 'new') state.selected = null;
    const shape = wallOp === 'new' ? lastWallOpts.shape : wallOp === 'door' ? 'door' : 'rect';
    state.sketch = {
      kind: 'wall-partition', shape, points: [], name: '', wallOp, target,
      thickness: lastWallOpts.thickness, align: lastWallOpts.align, ortho: lastWallOpts.ortho,
      doorWidth: lastDoorWidth,
    };
    sketchMessage(); render(); svg.focus({ preventScroll: true });
  }

  function cycleAlign(s) {
    if (!s || s.shape !== 'wall') return;
    const next = ALIGN_CYCLE[(ALIGN_CYCLE.indexOf(s.align || 'center') + 1) % ALIGN_CYCLE.length];
    s.align = lastWallOpts.align = next;
    status('画墙对齐基准：' + ALIGN_LABELS[next] + '（按 Tab 可随时切换）。');
    inspect(); drawPreview();
  }

  function sketchInspector(root, s) {
    if (s.wallOp === 'door') {
      root.append(node('h2', '墙上开门洞'),
        node('p', '设定门洞宽度后，沿所选原墙移动鼠标查看两端净距，点击一次即可精准开口。', 'muted'));
      const controls = node('div', null, 'sketch-controls');
      const presetGrid = node('div', null, 'wall-preset-row');
      const wInput = input(String(s.doorWidth || 900), null, 'number');
      wInput.min = 300; wInput.max = 5000; wInput.step = 10;
      const setW = val => {
        const n = Math.max(300, Math.min(5000, Math.round(Number(val) || 900)));
        s.doorWidth = lastDoorWidth = n;
        wInput.value = String(n);
        for (const b of presetGrid.children) b.setAttribute('aria-pressed', String(Number(b.dataset.val) === n));
        drawPreview();
      };
      for (const w of DOOR_WIDTH_PRESETS) {
        const b = button(w + 'mm', () => setW(w), 'tool wall-preset-btn');
        b.dataset.val = String(w);
        b.setAttribute('aria-pressed', String(w === (s.doorWidth || 900)));
        presetGrid.append(b);
      }
      wInput.addEventListener('input', () => {
        const n = Number(wInput.value);
        if (n >= 300 && n <= 5000) {
          s.doorWidth = lastDoorWidth = Math.round(n);
          for (const b of presetGrid.children) b.setAttribute('aria-pressed', String(Number(b.dataset.val) === s.doorWidth));
          drawPreview();
        }
      });
      controls.append(node('div', '常用洞口宽度', 'wall-sub-label'), presetGrid, field('门洞宽度（mm）', wInput));
      root.append(controls);
      return;
    }
    if (s.wallOp === 'cut') {
      root.append(node('h2', '框选部分拟拆'),
        node('p', '仅标记框内与所选原墙重叠的部分。也可改用「开门洞」一键精准开口。', 'muted'));
      const controls = node('div', null, 'sketch-controls');
      controls.append(sketchDrawingChoices(s, [['rect', '拖拽矩形'], ['poly', '沿边点选']]));
      root.append(controls);
      return;
    }
    root.append(node('h2', '新建墙'),
      node('p', '默认按固定墙厚「点起点 → 点终点」定位，自动显示四向距墙尺寸与正交对齐线；移动方向后可直接键入长度 + Enter。', 'muted'));
    const controls = node('div', null, 'sketch-controls');
    controls.append(choiceGroup('shape', '画法', [['wall', '两点定厚画墙'], ['rect', '拖拽矩形'], ['poly', '沿边点选']], s.shape, shape => {
      s.shape = lastWallOpts.shape = shape; resetSketchDraft(s); inspect();
    }));
    if (s.shape === 'wall') {
      const presetGrid = node('div', null, 'wall-preset-row');
      const tInput = input(String(s.thickness || 120), null, 'number');
      tInput.min = 40; tInput.max = 600; tInput.step = 10;
      const setT = val => {
        const n = Math.max(40, Math.min(600, Math.round(Number(val) || 120)));
        s.thickness = lastWallOpts.thickness = n; tInput.value = String(n);
        for (const b of presetGrid.children) b.setAttribute('aria-pressed', String(Number(b.dataset.val) === n));
        drawPreview();
      };
      for (const t of WALL_THICKNESS_PRESETS) {
        const b = button(String(t), () => setT(t), 'tool wall-preset-btn');
        b.dataset.val = String(t); b.setAttribute('aria-pressed', String(t === (s.thickness || 120)));
        presetGrid.append(b);
      }
      tInput.addEventListener('input', () => {
        const n = Number(tInput.value);
        if (n >= 40 && n <= 600) {
          s.thickness = lastWallOpts.thickness = Math.round(n);
          for (const b of presetGrid.children) b.setAttribute('aria-pressed', String(Number(b.dataset.val) === s.thickness));
          drawPreview();
        }
      });
      controls.append(node('div', '墙体厚度（mm）', 'wall-sub-label'), presetGrid, field('自定义墙厚（mm）', tInput));
      controls.append(choiceGroup('wall-align', '贴齐基准（Tab 切换）',
        [['left', '左侧齐'], ['center', '居中'], ['right', '右侧齐']], s.align || 'center', val => {
          s.align = lastWallOpts.align = val; drawPreview();
        }));
      const orthoWrap = node('label', null, 'production-confirm');
      const orthoCb = input('1', null, 'checkbox');
      orthoCb.checked = s.ortho !== false;
      orthoCb.addEventListener('change', () => { s.ortho = lastWallOpts.ortho = orthoCb.checked; drawPreview(); });
      orthoWrap.append(orthoCb, document.createTextNode('正交锁定 0°/90°（按住 Shift 临时解锁斜墙）'));
      controls.append(orthoWrap);
    }
    const title = input(s.name, null); title.maxLength = 80; title.placeholder = '如：干湿分离隔墙';
    title.addEventListener('input', () => { s.name = title.value; });
    controls.append(field('备注（选填）', title));
    root.append(controls);
  }

  async function clip(jobs) {
    const body = JSON.stringify(jobs.map(({ wall, entry }) => ({ wall: { points: wall.points, holes: wall.holes || [] }, cuts: entry.cuts })));
    const res = await fetch('/api/wall-cut', { method: 'POST', headers: requestHeaders({ 'Content-Type': 'application/json' }), body });
    const shapes = await res.json().catch(() => null);
    if (!res.ok) throw new Error(shapes?.error || `无法计算拆改范围（HTTP ${res.status}）。`);
    if (!Array.isArray(shapes)) throw new Error('拆改计算返回格式无效。');
    shapes.forEach((shape, i) => { jobs[i].entry.preview = shape; });
  }

  function replaceRemoval(f, cuts, preview, message) {
    BuildingModel.setWallRemoval(f.id, cuts, preview);
    state.selected = f.id;
    stopEditing();
    status(message);
  }

  /** Change one piece of a wall body (take a segment down, cut a door, put it back) and clip the body again. */
  async function changePiece(f, change, message) {
    if (!changes() || state.busy) return false;
    const next = BuildingModel.cutsAfter(f.wallId || f.id, change);
    if (!next) return false;
    if (next.cuts.length > 100 || (change.remove && BuildingModel.wallCounts().removed >= WallPlan.MAX_WALLS)) {
      status('拟拆范围已达上限。', true); return false;
    }
    state.busy = true; sync();
    try {
      let preview = null;
      if (next.cuts.length) {
        const entry = { cuts: next.cuts, preview: null };
        await clip([{ wall: next.wall, entry }]);
        preview = entry.preview;
      }
      BuildingModel.setWallRemoval(next.wall.id, next.cuts, preview, next.cutTags);
      state.busy = false;
      state.selected = f.id;
      stopEditing();
      status(message);
      return true;
    } catch (err) {
      status(err.message || '无法计算拆改范围。', true);
      return false;
    } finally {
      state.busy = false; render();
    }
  }

  function wholeRemoval(f) {
    if (!changes() || state.busy || !canMark(f)) return;
    if (f.wallId) { void changePiece(f, { remove: f.points, tag: 'wall' }, `已拆掉「${name(f)}」这道墙，房间面积已更新。`); return; }
    if (!BuildingModel.isWallDemolishedOrCut(f) && BuildingModel.wallCounts().removed >= WallPlan.MAX_WALLS) {
      status('拟拆墙体项目已达上限。', true); return;
    }
    replaceRemoval(f, null, WallPlan.whole(f), '已标记整面墙体为拟拆，房间面积已更新。');
  }

  async function finishSketch(s) {
    if (!changes() || state.busy) return;
    if (s.wallOp === 'new') {
      sketchCompleted = true;
      const axis = extractAxis({ points: s.points });
      const added = BuildingModel.addNewWall({
        name: s.name.trim(), points: s.points,
        ...(axis ? { thickness: axis.thickness } : {}),
      });
      if (!added) return;
      visibility['wall-partition'] = true;
      state.selected = added.id;
      stopEditing();
      const dimMsg = axis ? `（长 ${axis.len} × 厚 ${axis.thickness} mm）` : '';
      status(`已新增新建墙${dimMsg}，拖动墙体可实时调整两侧房间面积。`);
      return;
    }
    const f = s.target, door = s.wallOp === 'door';
    const done = await changePiece(f, { remove: s.points, tag: door ? 'door' : 'area' },
      door ? `已在「${name(f)}」开出 ${s.doorWidth} mm 门洞。` : '已标记所选范围为拟拆。');
    if (done) sketchCompleted = true;
  }

  function renderNewWallEditor(root, f, axis) {
    const editor = node('div', null, 'component-editor');
    editor.append(node('h3', '精准定位与调面积'),
      node('p', '直接拖拽端点或墙身，画布与左侧房间净面积（㎡）会实时变化。', 'muted'));
    const lenIn = input(String(axis.len), null, 'number'); lenIn.min = 50; lenIn.max = 30000; lenIn.step = 10;
    const thkIn = input(String(axis.thickness), null, 'number'); thkIn.min = 40; thkIn.max = 600; thkIn.step = 10;
    const applyDims = () => {
      const newLen = Math.max(50, Math.min(30000, Number(lenIn.value) || axis.len));
      const newThk = Math.max(40, Math.min(600, Number(thkIn.value) || axis.thickness));
      const nb = [axis.a[0] + axis.ux * newLen, axis.a[1] + axis.uy * newLen];
      const pts = wallStrip(axis.a, nb, newThk, 'center');
      if (pts) updateNewWall(f, pts, `已调整为 长 ${Math.round(newLen)} × 厚 ${Math.round(newThk)} mm。`);
    };
    const dimRow = node('div', null, 'layout-actions');
    dimRow.append(field('墙长（mm）', lenIn), field('墙厚（mm）', thkIn));
    lenIn.addEventListener('keydown', e => { if (e.key === 'Enter') applyDims(); });
    thkIn.addEventListener('keydown', e => { if (e.key === 'Enter') applyDims(); });
    editor.append(dimRow, button('应用尺寸', applyDims, 'tool'));

    const extRow = node('div', null, 'layout-actions');
    extRow.append(
      button('起点延伸到墙', () => extendNewWall(f, 'a', layerSnapEdges), 'tool'),
      button('终点延伸到墙', () => extendNewWall(f, 'b', layerSnapEdges), 'tool')
    );
    editor.append(extRow);

    const stepRow = node('div', null, 'wall-preset-row');
    for (const st of [10, 50, 100, 200]) {
      const sb = button(st + 'mm', () => {
        lastNudgeStep = st;
        for (const b of stepRow.children) b.setAttribute('aria-pressed', String(Number(b.dataset.val) === st));
      }, 'tool wall-preset-btn');
      sb.dataset.val = String(st); sb.setAttribute('aria-pressed', String(st === lastNudgeStep));
      stepRow.append(sb);
    }
    const shiftWall = (dx, dy) => {
      const pts = f.points.map(([x, y]) => [Math.round((x + dx) * 10) / 10, Math.round((y + dy) * 10) / 10]);
      updateNewWall(f, pts, `已平移新建墙（${dx ? `X ${dx > 0 ? '+' : ''}${dx}` : ''}${dy ? `Y ${dy > 0 ? '+' : ''}${dy}` : ''} mm）。`);
    };
    const nudgeGrid = node('div', null, 'nudge-pad');
    nudgeGrid.append(
      button('← 左移', () => shiftWall(-lastNudgeStep, 0), 'tool'),
      button('↑ 上移', () => shiftWall(0, lastNudgeStep), 'tool'),
      button('↓ 下移', () => shiftWall(0, -lastNudgeStep), 'tool'),
      button('→ 右移', () => shiftWall(lastNudgeStep, 0), 'tool')
    );
    editor.append(node('div', '精准平移步长', 'wall-sub-label'), stepRow, nudgeGrid);

    const nameIn = input(f.name || '', null); nameIn.maxLength = 80; nameIn.placeholder = '如：干湿分离隔墙';
    nameIn.addEventListener('change', () => {
      BuildingModel.updateNewWall(f.id, { name: nameIn.value.trim() });
      state.selected = f.id; stopEditing(); status('已更新新建墙备注。');
    });
    editor.append(field('备注', nameIn));
    root.append(editor);
  }

  function inspectWall(root) {
    const f = current();
    if (!f) return;
    const added = f.status === 'new';
    const isCut = !added && BuildingModel.isWallDemolishedOrCut(f);
    const eligible = !added && canMark(f);
    const axis = extractAxis(f);
    root.append(node('h2', name(f) + (f.status === 'demolished' ? ' · 已拆' : isCut ? ' · 有开口' : '')));
    if (f.evidence && !f.wallId) root.append(node('p', f.evidence, 'muted'));
    const rows = [['类型', added ? '新建墙' : f.outer ? '外墙 / 邻户墙' : KINDS[f.kind] || '保留构件']];
    if (axis) rows.push(['墙长 × 墙厚', `${axis.len} × ${axis.thickness} mm`]);
    else {
      rows.push([f.solid ? '墙体投影面积' : '线长', f.solid ? meters(geometry(f).area) : metric(f)]);
      if (f.thickness != null) rows.push(['原墙厚度', mm(f.thickness)]);
    }
    if (isCut && f.removed?.length) {
      rows.push(['拟拆投影', meters(f.removed.reduce((sum, shape) => sum + geometry({ ...shape, solid: true }).area, 0))]);
    }
    root.append(detailsGrid(rows));

    const editable = changes() && !state.busy;
    if (added && axis && editable) {
      renderNewWallEditor(root, f, axis);
    } else if (eligible) {
      root.append(node('p', f.outer ? '外墙和邻户墙不能整道拆除。确实要局部开口，请用「拆一部分」并另行确认。'
        : '识别为非承重墙。动工前仍要由物业或结构工程师确认可以拆。', 'muted'));
    } else if (!added) {
      root.append(node('p', f.protected || f.kind === 'wall-load'
        ? '承重结构或设备，不能拆。' : '这里只有墙线，请先回「原图」补成墙体轮廓。', 'muted'));
    }

    const whole = button('拆这道墙', () => wholeRemoval(f), 'danger');
    const doorOpen = button('开门洞', () => startSketch('door', f));
    const partial = button('拆一部分', () => startSketch('cut', f));
    const cancel = button('恢复原墙', () => (f.wallId
      ? changePiece(f, { restore: f.points }, `已恢复「${name(f)}」。`)
      : replaceRemoval(f, null, null, '已恢复原墙，房间面积已更新。')));
    const extA = button('延伸封口', () => extendNewWall(f, 'b', layerSnapEdges));
    const remove = button('移除新墙', () => {
      BuildingModel.removeNewWall(f.id);
      state.selected = null; stopEditing(); status('已移除新墙，房间面积已更新。');
    }, 'danger');

    const gone = f.status === 'demolished';
    whole.disabled = !editable || !eligible || gone || Boolean(f.outer);
    if (f.outer) whole.title = '外墙和邻户墙不能整道拆除';
    doorOpen.disabled = !editable || !eligible || gone || !axis || Boolean(f.outer);
    partial.disabled = !editable || !eligible || gone;
    cancel.disabled = !editable || !isCut;
    extA.disabled = !editable || !added || !axis;
    remove.disabled = !editable || !added;
    setSelectionActions(added ? [extA, remove] : [whole, doorOpen, partial, cancel], true);
  }

  function save() {
    if (!active() || state.busy) return;
    const payload = JSON.stringify(WallPlan.draft(state.drawing, BuildingModel.exportWallPlan()));
    if (new Blob([payload]).size > 8 * 1024 ** 2) { status('拆改草案超出 8 MB。', true); return; }
    download(payload, basename() + '.墙体拆改.json', 'application/json');
    BuildingModel.markWallPlanSaved();
    sync();
    status('已下载墙体拆改草案。下次请先载入同一 DXF 和当时的原图修正。');
  }

  async function restore(file) {
    if (!file || !active() || state.busy) return;
    if (file.size > 8 * 1024 ** 2) { status('拆改草案超出 8 MB。', true); return; }
    state.busy = true; sync(); inspect();
    try {
      const data = JSON.parse(await file.text());
      const eligible = (BuildingModel.get()?.walls || []).filter(canMark);
      const { plan, jobs } = WallPlan.read(data, state.drawing, eligible, key, validFeature);
      if (jobs.length) await clip(jobs);
      if (unsaved() && !confirm('当前拆改草案尚未保存。要载入这份草案并替换吗？')) return;
      uiState.view = 'change';
      BuildingModel.applyWallPlan(plan);
      visibility['wall-partition'] = true; state.selected = null; stopEditing();
      status('已读取墙体拆改草案，房间净面积已重新派生。');
    } catch (err) {
      status(err.message || '无法读取拆改草案。', true);
    } finally {
      state.busy = false; render();
    }
  }

  return {
    active, changes, view, canEnter, reset, enter, leave, setView, setActive: v => { uiState.active = Boolean(v); }, sync,
    syncModelFromStage1,
    list, current, name, plotFeatures, pieceNear,
    showOriginal, unsaved, undo, startSketch, sketchInspector, finishSketch, inspectWall, save, restore,
    wallStrip, extractAxis, constrainOrtho, otrackPoint, wallDistances, doorCutPreview, updateNewWall, cycleAlign, ALIGN_LABELS,
  };
})();
