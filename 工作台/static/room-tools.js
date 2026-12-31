// @ts-check
'use strict';

/**
 * Stage 1 on rooms: which rooms are on the table (as recognised, or as they are after the demolition) and changing how
 * large they are - pull a side, type an area, divide with a line, join two. Before any wall changes the edits correct the
 * recognition (`state.features`); afterwards they belong to the plan (`BuildingModel.editRooms`), the original stays.
 */
const RoomTools = (() => {
  let cache = { key: null, rows: [] };

  const planning = () => state.planView && !WallWorkflow.active() && BuildingModel.hasPlan();

  /** What Stage 1 shows, lists and edits right now. */
  function features() {
    if (!planning()) return state.features;
    const derived = BuildingModel.getDerivedSnapshot(), key = [derived, BuildingModel.rev(), state.features.length];
    if (cache.key && cache.key.every((v, i) => v === key[i])) return cache.rows;
    const own = new Map(state.features.map(f => [f.id, f]));
    const doors = new Set((derived?.activeOpenings || []).map(o => o.id));
    const rooms = BuildingModel.getDerivedRooms('change').map(r => ({
      id: r.pinId, pinId: r.pinId, kind: r.kind, name: r.rawName || r.name, points: r.points, holes: r.holes, anchor: r.center,
      planRoom: true, redrawn: Boolean(r.editId), joined: r.derivedFrom?.length > 1,
    }));
    const walls = BuildingModel.getPlotFeatures('after').filter(f => WALLS.has(f.kind))
      .map(f => (f.status === 'existing' && !f.cuts && own.get(f.id)) || { ...f, id: f.id, targetId: undefined, planWall: true });
    const rest = state.features.filter(f => !WALLS.has(f.kind) && f.kind !== 'room' && f.kind !== 'balcony'
      && (!['door', 'opening'].includes(f.kind) || doors.has(f.id)));
    const cut = (derived?.activeOpenings || []).filter(o => o.source === 'wall-cut').map(o => ({ ...o, planWall: true }));
    cache = { key, rows: [...rooms, ...walls, ...rest, ...cut] };
    return cache.rows;
  }

  function setView(plan) {
    if (state.busy || planning() === plan) return;
    commitRoomName?.();
    const was = features().find(f => f.id === state.selected);
    state.planView = plan;
    const pins = BuildingModel.get()?.roomPins || [];
    if (was?.kind === 'room' || was?.kind === 'balcony') {
      state.selected = plan ? pins.find(p => p.baseSpaceId === was.id)?.pinId || null : pins.find(p => p.pinId === was.pinId)?.baseSpaceId || null;
      if (!features().some(f => f.id === state.selected)) state.selected = null;
    } else if (was?.planWall) state.selected = null;
    stopEditing();
    status(plan ? '现在看到的是拆改后的房间，可以改名、改面积。' : '现在看到的是原图，在这里改的是原始房间。');
  }

  function syncViews() {
    const box = $('review-views');
    box.hidden = WallWorkflow.active() || !state.box || !BuildingModel.hasPlan();
    if (box.hidden) return;
    $('review-original').setAttribute('aria-pressed', String(!planning()));
    $('review-plan').setAttribute('aria-pressed', String(planning()));
  }

  const spaces = () => features().filter(f => f.kind === 'room' || f.kind === 'balcony');
  const resizable = f => Boolean(f) && (f.kind === 'room' || f.kind === 'balcony') && !WallWorkflow.active();
  const holesArea = f => (f.holes || []).reduce((sum, points) => sum + geometry({ kind: f.kind, points }).area, 0);

  /** Rename a room after the demolition, and the recognised room behind it. */
  function rename(f, name) {
    if (!name || name === f.name) return false;
    const before = BuildingModel.roomSnapshot();
    if (!BuildingModel.renamePin(f.pinId, name)) return false;
    const base = BuildingModel.get().roomPins.find(p => p.pinId === f.pinId)?.baseSpaceId;
    const index = state.features.findIndex(x => x.id === base), own = state.features[index];
    if (own) state.features[index] = { ...own, name, edited: true, reviewed: false };
    state.undo.push({ plan: before, before: own || null, after: own ? state.features[index] : null });
    return true;
  }

  /** Carry out one operation of room_edit.py on whatever is shown. Resolves to true when the plan changed. */
  async function run(op, message) {
    if (state.busy) return false;
    const drawing = state.drawing;
    state.busy = true;
    WallWorkflow.sync();
    try {
      let result = null;
      if (planning()) {
        const before = BuildingModel.roomSnapshot();
        result = await BuildingModel.editRooms(op, op.type === 'split' ? '新空间' : '');
        if (state.drawing !== drawing) return false;
        state.undo.push({ plan: before });
      } else {
        result = await editRecognised(op, drawing);
      }
      if (state.drawing !== drawing) return false;
      state.selected = result;                              // after a split: the new room, it still needs a name
      state.activeEdge = null;
      state.busy = false;
      stopEditing();
      const now = current();
      status(message + (now ? ` 「${label(now)}」现在 ${metric(now)}。` : ''));
      return true;
    } catch (err) {
      status(err.message || '房间没有改成，请再试一次。', true);
      return false;
    } finally {
      state.busy = false;
      render();
    }
  }

  async function editRecognised(op, drawing) {
    const res = await fetch('/api/edit-rooms', {
      method: 'POST', headers: requestHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ rooms: spaces().map(f => ({ id: f.id, name: label(f), points: f.points, holes: f.holes || [] })), op }),
    });
    const out = await res.json().catch(() => null);
    if (state.drawing !== drawing) return null;
    if (!res.ok || !out) throw new Error(out?.error || '房间没有改成，请再试一次。');
    const changes = [];
    let selected = op.id || op.ids[0];
    for (const row of out.rooms) {
      const index = state.features.findIndex(f => f.id === row.id), before = state.features[index];
      const after = before
        ? { ...before, points: row.points, anchor: row.anchor, drawnArea: null, edited: true, reviewed: false }
        : { id: 'manual-' + state.next++, kind: 'room', name: '新空间', points: row.points, anchor: row.anchor, solid: false, evidence: '手动分间', edited: true, reviewed: false };
      if (before) state.features[index] = after; else state.features.push(after);
      if (!before) selected = after.id;
      changes.push({ before: before || null, after });
    }
    state.undo.push({ changes });
    WallWorkflow.syncModelFromStage1();
    return selected;
  }

  const reshape = (f, points, message) => run({ type: 'reshape', id: f.id, points }, message);
  const pull = (f, next, message) => run({ type: 'reshape', id: f.id, ...(next.points ? { points: next.points } : { strip: next.strip, add: next.add }) }, message);
  const merge = (a, b) => run({ type: 'merge', ids: [a.id, b.id] }, '已合并。');
  const split = (f, line) => run({ type: 'split', id: f.id, line }, '已分成两间，给新的这间选个用途。');

  function startSplit(f) {
    stopEditing();
    state.selected = f.id;
    state.sketch = { kind: 'ignore', shape: 'line', points: [], name: '', wallOp: 'split', target: f, ortho: true };
    instructions('从房间一边点到另一边，画一条分界线（只分区域，不砌墙）；Esc 取消。');
    render();
    svg.focus({ preventScroll: true });
  }

  /** The side being pulled: its new outline, how far it moved, and the area that gives. */
  function pulled(f, index, offset) {
    const next = pullSide(f.kind, f.points, index, offset);
    return next && next.area > holesArea(f) ? { ...next, offset, area: next.area - holesArea(f) } : null;
  }
  function offsetAt(f, index, point) {
    const a = f.points[index], b = f.points[(index + 1) % f.points.length], len = dist(a, b);
    let n = [(b[1] - a[1]) / len, -(b[0] - a[0]) / len];
    if (inRing([(a[0] + b[0]) / 2 + n[0], (a[1] + b[1]) / 2 + n[1]], f.points)) n = [-n[0], -n[1]];
    return (point[0] - a[0]) * n[0] + (point[1] - a[1]) * n[1];
  }

  /** 「改面积」 in the inspector: pick a side on the plan, then type the area or the distance. */
  function areaEditor(f) {
    const box = node('section', null, 'room-size');
    const index = state.activeEdge, now = geometry(f).area;
    if (index == null || index >= f.points.length) {
      box.append(node('h3', '改面积'), node('p', '拖边上的白色短杠；点一下短杠可以输入数字。', 'muted'));
      return box;
    }
    box.append(node('h3', '改面积 · 已选中一条边'));
    const area = input(format(now, 2).replaceAll(',', ''), null, 'number'), move = input('0', null, 'number');
    area.min = '0.35'; area.step = '0.1'; move.step = '10';
    area.id = 'room-area'; move.id = 'room-move';
    const fields = node('div', null, 'fields');
    fields.append(field('面积（m²）', area), field('这条边外移（mm，收进来填负数）', move));
    const apply = async () => {
      const wanted = area.valueAsNumber, distance = move.valueAsNumber;
      const byArea = Number.isFinite(wanted) && Math.abs(wanted - now) >= 0.005;
      const offset = byArea ? sideForArea(f.kind, f.points, index, wanted + holesArea(f)) : distance;
      if (offset == null) { status('只移动这条边到不了这个面积，换一条边试试。', true); return; }
      if (!Number.isFinite(offset) || Math.abs(offset) < 0.5) return;
      const next = pulled(f, index, offset);
      if (!next) { status('这样房间就没有了，请填小一点的数。', true); return; }
      await pull(f, next, `这条边${offset > 0 ? '外移' : '收进'} ${format(Math.abs(offset), 0)} mm。`);
    };
    for (const el of [area, move]) el.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); void apply(); } });
    const actions = node('div', null, 'edit-actions');
    actions.append(button('改成这样', () => void apply(), 'primary'));
    box.append(fields, actions);
    return box;
  }

  function undo(entry) {
    if (entry.plan) BuildingModel.restoreRooms(entry.plan);
    for (const { before, after } of [...(entry.changes || [])].reverse()) {
      const index = state.features.findIndex(f => f.id === after.id);
      if (index < 0) continue;
      if (before) state.features[index] = before; else state.features.splice(index, 1);
    }
  }

  return { planning, features, setView, syncViews, resizable, rename, reshape, pull, merge, split, startSplit, pulled, offsetAt, areaEditor, undo };
})();
