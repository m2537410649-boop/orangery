// @ts-check
'use strict';

/**
 * Single Source of Truth for the ATLAS workbench (`BuildingModel`).
 *
 * Holds the unified architectural model across Stage 1 (原图识别), Stage 2 (墙体拆改),
 * Stage 3 (平面布置), Stage 4 (吊顶水电) and Stage 5 (施工出图):
 *   - walls: existing | demolished | new (+ partial cuts/remaining/removed)
 *   - openings: doors, windows, manual/cut openings
 *   - structures: columns, beams, flues, pipes, bay-windows, ac-outdoors
 *   - baseSpaces: Stage 1 clear floor boundary shells
 *   - roomPins: room metadata anchored to interior (x, y) coordinates
 *   - derived: pure stateless output of POST /api/derive-rooms (rooms + geomHash)
 */
const BuildingModel = (() => {
  const WALL_KINDS = new Set(['wall', 'wall-load', 'wall-partition']);
  const SPACE_KINDS = new Set(['room', 'balcony']);
  const OPENING_KINDS = new Set(['door', 'opening', 'window']);
  const STRUCT_KINDS = new Set(['column', 'beam', 'beam-edge', 'flue', 'pipe', 'bay-window', 'ac-outdoor']);
  const PROTECTED_KINDS = new Set(['wall-load', 'column', 'beam', 'flue', 'pipe']);
  const CONTEXT_KINDS = new Set(['column', 'beam', 'beam-edge', 'flue', 'pipe', 'door', 'window', 'opening']);
  const DRAG_DEBOUNCE_MS = 85;

  const listeners = new Set();
  let model = null;
  let deriveSeq = 0;
  let dragTimer = 0;
  let pendingPromise = null;
  let previewRooms = null;
  let skippedRooms = [];

  function emit(kind = 'change') {
    for (const fn of listeners) {
      try { fn(kind, model); } catch {}
    }
  }

  function subscribe(fn) {
    listeners.add(fn);
    return () => listeners.delete(fn);
  }

  function fallbackCenter(f) {
    if (Array.isArray(f.anchor) && f.anchor.length >= 2 && Number.isFinite(f.anchor[0])) {
      return [Math.round(f.anchor[0] * 10) / 10, Math.round(f.anchor[1] * 10) / 10];
    }
    const pts = f.points || [];
    if (!pts.length) return [0, 0];
    const cx = pts.reduce((a, p) => a + p[0], 0) / pts.length;
    const cy = pts.reduce((a, p) => a + p[1], 0) / pts.length;
    return [Math.round(cx * 10) / 10, Math.round(cy * 10) / 10];
  }

  function wallIdentity(f) {
    return typeof Corrections !== 'undefined' && typeof FeatureGeometry !== 'undefined'
      ? Corrections.identity(f, FeatureGeometry.closedFeature)
      : `${f.id}:${f.kind}:${(f.points || []).length}`;
  }

  const ringSignature = pts => (pts || []).map(p => `${Math.round(p[0])},${Math.round(p[1])}`).join('/');

  function wallPlanSignature(m) {
    if (!m) return '';
    const rem = m.walls
      .filter(w => w.status === 'demolished' || (Array.isArray(w.cuts) && w.cuts.length))
      .map(w => `${w.id}:${w.status}:${w.cuts ? w.cuts.map(ringSignature).join('|') : 'all'}`)
      .sort().join(',');
    const add = m.walls
      .filter(w => w.status === 'new')
      .map(w => `${w.id}:${w.name || ''}:${ringSignature(w.points)}`)
      .join(',');
    return `R[${rem}]##A[${add}]`;
  }

  function buildInitialDerived(baseSpaces, roomPins, openings, rev) {
    const pinByBase = new Map(roomPins.map(p => [p.baseSpaceId, p]));
    const pinOf = (sp, i) => pinByBase.get(sp.id) || roomPins[i];
    const names = HomeRules.displayNames(baseSpaces.map((sp, i) => ({ name: pinOf(sp, i)?.name, shape: sp.kind })));
    const rooms = baseSpaces.map((sp, i) => {
      const pin = pinOf(sp, i);
      const rawName = (pin?.name || '').trim();
      const name = names[i];
      const area = FeatureGeometry.netArea(sp.points, sp.holes);
      return {
        id: pin?.pinId || `pin-${sp.id}`,
        pinId: pin?.pinId || `pin-${sp.id}`,
        name,
        rawName,
        kind: sp.kind,
        category: HomeRules.roomKind(name, sp.kind),
        points: sp.points,
        holes: sp.holes || [],
        area,
        perimeter: 0,
        center: pin?.xy || fallbackCenter(sp),
        edges: [],
        openingIds: [],
        geomHash: `local-${sp.id}-${sp.points.length}-${area}`,
        derivedFrom: [pin?.pinId || `pin-${sp.id}`],
      };
    });
    return {
      rev,
      local: true,
      rooms,
      roomPins: structuredClone(roomPins),
      activeOpenings: structuredClone(openings),
      stats: { count: rooms.length, totalArea: Math.round(rooms.reduce((s, r) => s + r.area, 0) * 100) / 100, elapsedMs: 0 },
    };
  }

  function partitionFeatures(features, protectedIds) {
    const walls = [], openings = [], structures = [], baseSpaces = [], roomPins = [];
    for (const raw of features || []) {
      if (!raw || raw.kind === 'ignore') continue;
      if (raw.referenceFace && !raw.edited && !raw.reviewed) continue;
      const f = structuredClone(raw);
      if (WALL_KINDS.has(f.kind)) {
        walls.push({
          ...f,
          status: 'existing',
          protected: protectedIds.has(f.id) || PROTECTED_KINDS.has(f.kind),
          key: wallIdentity(f),
          cuts: null,
          remaining: null,
          removed: null,
        });
      } else if (OPENING_KINDS.has(f.kind)) {
        openings.push({ ...f, source: 'base' });
      } else if (STRUCT_KINDS.has(f.kind)) {
        structures.push(f);
      } else if (SPACE_KINDS.has(f.kind) && f.points?.length >= 3) {
        baseSpaces.push({ id: f.id, kind: f.kind, points: f.points, holes: f.holes || [] });
        roomPins.push({
          pinId: `pin-${f.id}`,
          baseSpaceId: f.id,
          xy: fallbackCenter(f),
          name: (f.name || '').trim(),
          kind: f.kind,
          locked: Boolean(f.reviewed || f.edited),
          autoGenerated: false,
          sourceArea: FeatureGeometry.netArea(f.points, f.holes),
          mergedInto: null,
        });
      }
    }
    return { walls, openings, structures, baseSpaces, roomPins };
  }

  function initFromStage1(drawing, features, protectedIds = new Set()) {
    clearDragPreview();
    const parts = partitionFeatures(features, protectedIds);
    model = {
      rev: 1,
      drawing: drawing ? {
        source: drawing.source, scope: drawing.scope, unit: drawing.unit,
        layerMode: drawing.layerMode, bounds: drawing.bounds,
      } : null,
      protectedIds: new Set(protectedIds),
      nextNewWall: 1,
      stage1Seq: 1,             // bumped by every Stage 1 edit; undo snapshots remember which geometry they saw
      ...parts,
      roomEdits: [],            // outlines the user drew for the rooms after the demolition (Stage 1, see room_edit.py)
      nextCut: 1,
      history: [],
      savedSig: '',
      derived: null,
    };
    model.savedSig = wallPlanSignature(model);
    model.derived = buildInitialDerived(model.baseSpaces, model.roomPins, model.openings, model.rev);
    emit('init');
    void deriveRooms({ immediate: true });
    return model;
  }

  function reconcileStage2Edits(prevModel, nextParts) {
    if (!prevModel) return nextParts.walls;
    const prevByKey = new Map(), prevById = new Map();
    for (const w of prevModel.walls) {
      if (w.status === 'new') continue;
      if (w.status === 'demolished' || (Array.isArray(w.cuts) && w.cuts.length)) {
        prevByKey.set(w.key, w);
        prevById.set(w.id, w);
      }
    }
    const merged = nextParts.walls.map(w => {
      if (w.protected) return w;
      const old = prevByKey.get(w.key) || prevById.get(w.id);
      if (!old) return w;
      if (old.status === 'demolished') {
        return {
          ...w,
          status: 'demolished',
          cuts: null,
          removed: [{ points: w.points, holes: w.holes || [] }],
          remaining: [],
        };
      }
      // The clipped pieces belong to the old outline: re-clip before the next derivation when the wall changed
      const cutStale = Boolean(old.cutStale) || old.key !== w.key;
      return { ...w, cuts: old.cuts, cutTags: old.cutTags || null, remaining: old.remaining, removed: old.removed, ...(cutStale ? { cutStale } : {}) };
    });
    for (const nw of prevModel.walls) {
      if (nw.status === 'new') merged.push(structuredClone(nw));
    }
    return merged;
  }

  function syncFromStage1(drawing, features, protectedIds = new Set()) {
    if (!model || (drawing && model.drawing?.source !== drawing.source)) {
      return initFromStage1(drawing, features, protectedIds);
    }
    clearDragPreview();
    const parts = partitionFeatures(features, protectedIds);
    const prevAutoPins = model.roomPins.filter(p => p.autoGenerated && p.locked);
    model.walls = reconcileStage2Edits(model, parts);
    model.openings = parts.openings;
    model.structures = parts.structures;
    model.baseSpaces = parts.baseSpaces;
    model.roomPins = [...parts.roomPins, ...prevAutoPins];
    model.protectedIds = new Set(protectedIds);
    model.stage1Seq += 1;
    model.rev += 1;
    emit('sync');
    void deriveRooms({ immediate: true });
    return model;
  }

  function pushWallHistory() {
    if (!model) return;
    model.history.push({
      walls: structuredClone(model.walls),
      roomPins: structuredClone(model.roomPins),
      nextNewWall: model.nextNewWall,
      stage1Seq: model.stage1Seq,
    });
  }

  function bumpAndDerive(kind = 'wall') {
    if (!model) return;
    clearDragPreview();
    model.rev += 1;
    emit(kind);
    void deriveRooms({ immediate: true });
  }

  function isWallDemolishedOrCut(w) {
    return w.status === 'demolished' || (Array.isArray(w.cuts) && w.cuts.length > 0);
  }

  function canMarkWall(w) {
    return Boolean(w && w.status !== 'new' && !w.protected && WallPlan.isRemovalTarget(w));
  }

  // --- Wall segments: what a person calls 「这道墙」 (see wall_segments.py). The recognised body stays one feature; a
  // segment that is taken down is a cut tagged 'wall', the junctions between removed segments follow as 'joint'.
  const segmentCache = new Map();          // wall key + rooms -> { segments, joints }
  const centerOf = ring => [ring.reduce((s, p) => s + p[0], 0) / ring.length, ring.reduce((s, p) => s + p[1], 0) / ring.length];
  const inside = (pt, ring) => FeatureGeometry.inRing(pt, ring);

  async function loadSegments() {
    if (!model) return;
    const owner = model, roomKey = JSON.stringify(owner.baseSpaces.map(s => [s.id, s.points.length, s.points[0]]));
    const keyOf = w => `${w.key}##${roomKey}`;
    const wanted = owner.walls.filter(w => w.status !== 'new' && !w.protected && WallPlan.isRemovalTarget(w) && !segmentCache.has(keyOf(w)));
    if (wanted.length) {
      const res = await fetch('/api/wall-segments', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CAD-Workbench': '1' },
        body: JSON.stringify({
          walls: wanted.map(w => ({ id: w.id, points: w.points, holes: w.holes || [] })),
          rooms: owner.baseSpaces.map(s => ({ id: s.id, points: s.points, holes: s.holes || [] })),
        }),
      }).catch(() => null);
      if (!res?.ok) return;
      const out = await res.json();
      for (const w of wanted) segmentCache.set(keyOf(w), out.walls[w.id] || { segments: [], joints: [] });
    }
    if (model !== owner) return;
    for (const w of owner.walls) if (segmentCache.has(keyOf(w))) w.parts = segmentCache.get(keyOf(w));
    emit('segments');
  }

  const cutRows = w => (w.cuts || []).map((ring, i) => ({ ring, tag: w.cutTags?.[i] || 'area' }));

  /** Selectable walls of Stage 2: one row per segment, or the body itself where it could not be split. */
  function getWallPieces() {
    if (!model) return [];
    const roomName = id => {
      const pin = model.roomPins.find(p => p.baseSpaceId === id);
      return (pin && (model.derived?.rooms.find(r => r.pinId === pin.pinId)?.name || pin.name)) || '';
    };
    const out = [];
    for (const w of model.walls) {
      if (w.status === 'new' || !w.parts?.segments.length || w.status === 'demolished') { out.push(w); continue; }
      const rows = cutRows(w);
      w.parts.segments.forEach((seg, k) => {
        const mid = centerOf(seg.points);
        const mine = rows.filter(r => r.tag !== 'joint' && (inside(centerOf(r.ring), seg.points) || inside(mid, r.ring)));
        const gone = mine.some(r => r.tag === 'wall');
        const names = seg.sides.map(id => id && roomName(id));
        out.push({
          id: `${w.id}#${k}`, wallId: w.id, kind: w.kind, solid: true, points: seg.points, holes: [],
          thickness: seg.thickness, length: seg.length, outer: seg.sides.some(id => !id),
          name: names[0] && names[1] ? (names[0] === names[1] ? `${names[0]}里的墙` : `${names[0]}｜${names[1]}`) : `${names[0] || names[1] || ''}外墙`,
          status: gone ? 'demolished' : 'existing', protected: w.protected, evidence: w.evidence, reviewed: w.reviewed, wallBasis: w.wallBasis,
          cuts: !gone && mine.length ? mine.map(r => r.ring) : null, removed: null, remaining: null,
        });
      });
    }
    return out;
  }

  /** The cuts of a wall body after changing one piece: `change` is { remove: ring, tag } or { restore: segment ring }. */
  function cutsAfter(wallId, change) {
    const w = model?.walls.find(x => x.id === wallId && x.status !== 'new');
    if (!w) return null;
    let rows = cutRows(w).filter(r => r.tag !== 'joint');
    const target = change.restore || (change.tag === 'wall' ? change.remove : null);
    if (target) rows = rows.filter(r => !inside(centerOf(r.ring), target) && !inside(centerOf(target), r.ring));
    if (change.remove) rows.push({ ring: change.remove, tag: change.tag });
    const gone = (w.parts?.segments || []).map(s => rows.some(r => r.tag === 'wall' && inside(centerOf(s.points), r.ring)));
    for (const j of w.parts?.joints || []) {
      if (j.segments.length && j.segments.every(k => gone[k])) rows.push({ ring: j.points, tag: 'joint' });
    }
    return { wall: w, cuts: rows.map(r => r.ring), cutTags: rows.map(r => r.tag) };
  }

  function setWallRemoval(wallId, cuts, preview, cutTags = null) {
    if (!model) return false;
    const idx = model.walls.findIndex(w => w.id === wallId && w.status !== 'new');
    if (idx < 0) return false;
    pushWallHistory();
    const w = model.walls[idx];
    if (!preview) {
      model.walls[idx] = { ...w, status: 'existing', cuts: null, cutTags: null, remaining: null, removed: null };
    } else if (cuts === null) {
      model.walls[idx] = { ...w, status: 'demolished', cuts: null, cutTags: null, remaining: [], removed: preview.removed };
    } else {
      model.walls[idx] = { ...w, status: 'existing', cuts, cutTags, remaining: preview.remaining, removed: preview.removed };
    }
    bumpAndDerive('wall');
    return true;
  }

  function addNewWall(wallObj) {
    if (!model) return null;
    pushWallHistory();
    const id = `new-wall-${model.nextNewWall++}`;
    const entry = {
      ...structuredClone(wallObj),
      id,
      kind: 'wall-partition',
      status: 'new',
      solid: true,
      protected: false,
      wallBasis: 'manual',
      cuts: null,
      remaining: null,
      removed: null,
    };
    model.walls.push(entry);
    bumpAndDerive('wall');
    return entry;
  }

  function updateNewWall(wallId, patch) {
    if (!model) return false;
    const idx = model.walls.findIndex(w => w.id === wallId && w.status === 'new');
    if (idx < 0) return false;
    pushWallHistory();
    model.walls[idx] = { ...model.walls[idx], ...structuredClone(patch) };
    bumpAndDerive('wall');
    return true;
  }

  function removeNewWall(wallId) {
    if (!model) return false;
    const before = model.walls.length;
    if (!model.walls.some(w => w.id === wallId && w.status === 'new')) return false;
    pushWallHistory();
    model.walls = model.walls.filter(w => w.id !== wallId);
    if (model.walls.length !== before) {
      bumpAndDerive('wall');
      return true;
    }
    return false;
  }

  // Room pins for an undo: the snapshot decides which rooms exist, the live model keeps names (renaming is not a wall
  // edit) and everything Stage 1 added, removed or corrected since.
  function restorePins(snap, rebased) {
    const live = new Map(model.roomPins.map(p => [p.pinId, p]));
    const spaces = new Set(model.baseSpaces.map(s => s.id));
    const pins = snap.roomPins
      .filter(p => !p.baseSpaceId || spaces.has(p.baseSpaceId))
      .map(p => {
        const now = live.get(p.pinId);
        if (!now) return p;
        return rebased && p.baseSpaceId ? { ...now, mergedInto: null } : { ...p, name: now.name, kind: now.kind, locked: now.locked };
      });
    const known = new Set(pins.map(p => p.pinId));
    for (const p of model.roomPins) if (p.baseSpaceId && spaces.has(p.baseSpaceId) && !known.has(p.pinId)) pins.push(p);
    return pins;
  }

  function undoWallEdit() {
    if (!model || !model.history.length) return false;
    const snap = model.history.pop();
    // Stage 1 was edited after this snapshot: undo only the demolition / new-wall plan, on today's Stage 1 walls
    const rebased = snap.stage1Seq !== model.stage1Seq;
    const pins = restorePins(snap, rebased);
    if (rebased) {
      const current = model.walls.filter(w => w.status !== 'new')
        .map(({ cutStale, ...w }) => ({ ...w, status: 'existing', cuts: null, remaining: null, removed: null }));
      model.walls = reconcileStage2Edits({ walls: snap.walls }, { walls: current });
    } else {
      model.walls = snap.walls;
    }
    model.roomPins = pins;
    model.nextNewWall = snap.nextNewWall;
    bumpAndDerive('undo');
    return true;
  }

  // --- Room edits: Stage 1 on the rooms as they are after the demolition ---
  const hasPlan = () => {
    const { removed, added } = wallCounts();
    return Boolean(removed || added || model?.roomEdits?.length);
  };
  const outline = r => ({ pinId: r.pinId, points: r.points, holes: r.holes || [] });

  /** Rows of one edit after `result` changed some rooms; edits it touches are folded in, so a room is in one edit only. */
  function foldEdit(rooms, result, fresh) {
    const changed = new Map(result.rooms.filter(r => r.id).map(r => [r.id, r])), removed = new Set(result.removed);
    const touched = new Set([...changed.keys(), ...removed]);
    const applied = new Set(model.derived?.appliedEdits || []);
    const old = model.roomEdits.filter(e => applied.has(e.id) && e.to.some(t => touched.has(t.pinId)));
    const inOld = new Set(old.flatMap(e => e.to.map(t => t.pinId)));
    const from = [...old.flatMap(e => e.from), ...rooms.filter(r => touched.has(r.pinId) && !inOld.has(r.pinId)).map(outline)];
    const to = [...old.flatMap(e => e.to), ...rooms.filter(r => touched.has(r.pinId) && !inOld.has(r.pinId)).map(outline)]
      .filter(t => !removed.has(t.pinId))
      .map(t => (changed.has(t.pinId) ? { ...t, points: changed.get(t.pinId).points, holes: changed.get(t.pinId).holes } : t));
    return { from, to: [...to, ...fresh], replaces: old };
  }

  /** Carry out one room operation (see room_edit.py) on today's rooms. Returns the pin to select; throws a message. */
  async function editRooms(op, name = '') {
    if (!model) return null;
    const owner = model;
    await ensureDerived();
    const rooms = owner.derived?.rooms || [];
    const res = await fetch('/api/edit-rooms', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CAD-Workbench': '1' },
      body: JSON.stringify({ rooms: rooms.map(r => ({ id: r.pinId, name: r.name, points: r.points, holes: r.holes || [] })), op }),
    });
    const result = await res.json().catch(() => null);
    if (!res.ok || !result) throw new Error(result?.error || '房间没有改成，请再试一次。');
    if (model !== owner) return null;
    const fresh = result.rooms.filter(r => !r.id).map(r => ({
      pinId: `pin-cut-${owner.nextCut++}`, name, kind: 'room', points: r.points, holes: r.holes,
    }));
    const { from, to, replaces } = foldEdit(rooms, result, fresh);
    const pins = new Set(from.map(r => r.pinId));
    owner.roomEdits = [
      ...owner.roomEdits.filter(e => !replaces.includes(e) && !e.from.some(r => pins.has(r.pinId))),
      { id: `edit-${owner.rev + 1}`, from, to },
    ];
    bumpAndDerive('rooms');
    await ensureDerived();
    return fresh[0]?.pinId || op.id || op.ids?.[0] || null;
  }

  const roomSnapshot = () => ({ roomEdits: structuredClone(model?.roomEdits || []), pins: (model?.roomPins || []).map(p => ({ pinId: p.pinId, name: p.name, locked: p.locked })) });
  function restoreRooms(snap) {
    if (!model) return;
    model.roomEdits = structuredClone(snap.roomEdits);
    for (const row of snap.pins) {
      const pin = model.roomPins.find(p => p.pinId === row.pinId);
      if (pin) { pin.name = row.name; pin.locked = row.locked; }
    }
    bumpAndDerive('rooms');
  }

  /** Edits a wall change has just put out of use: the person who drew them has to hear about it. */
  function noteSkippedEdits(before, now) {
    const lost = (before || []).filter(id => !now.includes(id) && model.roomEdits.some(e => e.id === id));
    if (!lost.length) return;
    const pins = new Set(model.roomEdits.filter(e => lost.includes(e.id)).flatMap(e => e.from.map(r => r.pinId)));
    skippedRooms = model.roomPins.filter(p => pins.has(p.pinId) && p.name).map(p => p.name);
    emit('edits-skipped');
  }

  function renamePin(pinIdOrRoomId, newName) {
    if (!model) return false;
    const clean = (newName || '').trim();
    if (!clean) return false;
    const cut = model.roomEdits.flatMap(e => e.to).find(t => t.pinId === pinIdOrRoomId && t.name !== undefined);
    if (cut) {
      if (cut.name === clean) return false;
      cut.name = clean;
      bumpAndDerive('rename');
      return true;
    }
    let pin = model.roomPins.find(p => p.pinId === pinIdOrRoomId || p.baseSpaceId === pinIdOrRoomId);
    if (!pin && model.derived?.rooms) {
      const dr = model.derived.rooms.find(r => r.id === pinIdOrRoomId || r.pinId === pinIdOrRoomId);
      if (dr) {
        pin = {
          pinId: dr.pinId,
          baseSpaceId: null,
          xy: dr.center,
          name: clean,
          kind: dr.kind || 'room',
          locked: true,
          autoGenerated: true,
          sourceArea: dr.area,
          mergedInto: null,
        };
        model.roomPins.push(pin);
      }
    }
    if (!pin) return false;
    if (pin.name === clean && pin.locked) return false;
    pin.name = clean;
    pin.locked = true;
    bumpAndDerive('rename');
    return true;
  }

  function buildPayload(previewOverride = null) {
    if (!model) return null;
    const walls = model.walls.map(w => {
      if (previewOverride && w.id === previewOverride.wallId) {
        return { ...w, points: previewOverride.points };
      }
      return {
        id: w.id, kind: w.kind, status: w.status, solid: w.solid !== false,
        points: w.points, holes: w.holes || [],
        cuts: w.cuts || null, cutTags: w.cutTags || null, remaining: w.remaining || null, removed: w.removed || null,
      };
    });
    return {
      rev: model.rev,
      baseSpaces: model.baseSpaces,
      walls,
      openings: model.openings,
      structures: model.structures,
      roomPins: model.roomPins,
      roomEdits: model.roomEdits,
    };
  }

  // Clip the cuts of walls whose Stage 1 outline changed again; a cut that no longer touches its wall is dropped.
  async function refreshStaleCuts() {
    const owner = model;
    const lost = [];
    for (const wall of owner.walls.filter(w => w.cutStale)) {
      const res = await fetch('/api/wall-cut', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CAD-Workbench': '1' },
        body: JSON.stringify([{ wall: { points: wall.points, holes: wall.holes || [] }, cuts: wall.cuts }]),
      });
      if (!res.ok && res.status !== 422) throw new Error('wall-cut');
      const shape = res.ok ? (await res.json())[0] : null;
      const idx = owner.walls.indexOf(wall);
      if (model !== owner || idx < 0) return;
      const { cutStale, ...rest } = wall;
      owner.walls[idx] = shape
        ? { ...rest, remaining: shape.remaining, removed: shape.removed }
        : { ...rest, cuts: null, cutTags: null, remaining: null, removed: null };
      if (!shape) lost.push(wall.id);
    }
    if (lost.length) emit('cuts-lost');
  }

  async function deriveRooms({ immediate = true, previewOverride = null } = {}) {
    if (!model) return null;
    const seq = ++deriveSeq;
    const run = async () => {
      try {
        if (!previewOverride && model.walls.some(w => w.cutStale)) {
          await refreshStaleCuts();
          if (!model || seq !== deriveSeq) return null;
        }
        const payload = buildPayload(previewOverride);
        const res = await fetch('/api/derive-rooms', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CAD-Workbench': '1' },
          body: JSON.stringify(payload),
        });
        if (!res.ok) return null;
        const data = await res.json();
        if (!model || seq !== deriveSeq) return null;
        if (previewOverride) {
          previewRooms = data.rooms || [];
          emit('preview');
          return data;
        }
        previewRooms = null;
        const appliedBefore = model.derived?.local === false ? model.derived.appliedEdits : null;
        model.derived = { ...data, local: false };
        if (Array.isArray(data.roomPins)) {
          // Persist backend-generated auto pins while keeping baseSpaceId linkage
          const baseLink = new Map(model.roomPins.map(p => [p.pinId, p.baseSpaceId]));
          model.roomPins = data.roomPins.map(p => ({ ...p, baseSpaceId: baseLink.get(p.pinId) ?? p.baseSpaceId ?? null }));
        }
        emit('derived');
        noteSkippedEdits(appliedBefore, data.appliedEdits || []);
        return data;
      } catch {
        return null;
      }
    };
    if (!immediate) return null;
    pendingPromise = run();
    return pendingPromise;
  }

  function previewNewWallDrag(wallId, previewPoints) {
    if (!model || !wallId || !previewPoints?.length) return;
    if (dragTimer) clearTimeout(dragTimer);
    dragTimer = setTimeout(() => {
      dragTimer = 0;
      void deriveRooms({ immediate: true, previewOverride: { wallId, points: previewPoints } });
    }, DRAG_DEBOUNCE_MS);
  }

  function clearDragPreview() {
    if (dragTimer) { clearTimeout(dragTimer); dragTimer = 0; }
    previewRooms = null;
  }

  async function ensureDerived() {
    if (!model) return null;
    if (model.derived && !model.derived.local && model.derived.rev === model.rev) {
      return model.derived;
    }
    if (pendingPromise) {
      await pendingPromise;
      if (model.derived && !model.derived.local && model.derived.rev === model.rev) {
        return model.derived;
      }
    }
    return deriveRooms({ immediate: true });
  }

  function getDerivedRooms(view = 'change') {
    if (!model) return [];
    if (view === 'before') {
      return buildInitialDerived(model.baseSpaces, model.roomPins.filter(p => !p.autoGenerated), model.openings, model.rev).rooms;
    }
    if (previewRooms) return previewRooms;
    return model.derived?.rooms || [];
  }

  function toEffectiveFeatures() {
    if (!model) return [];
    const out = [];
    for (const r of getDerivedRooms('change')) {
      out.push({
        id: r.pinId || r.id,
        pinId: r.pinId || r.id,
        kind: r.kind || 'room',
        name: r.name || '',
        points: r.points,
        holes: r.holes?.length ? r.holes : undefined,
        anchor: r.center,
        area: r.area,
        solid: true,
        geomHash: r.geomHash,
        derivedFrom: r.derivedFrom,
      });
    }
    for (const w of model.walls) {
      if (w.status === 'demolished') continue;
      if (Array.isArray(w.cuts) && w.cuts.length && Array.isArray(w.remaining)) {
        w.remaining.forEach((shape, i) => out.push({
          ...w, ...shape, thickness: null, id: `remain-${w.id}-${i}`, targetId: w.id,
          cuts: undefined, remaining: undefined, removed: undefined, status: undefined,
        }));
      } else {
        out.push({
          ...w, cuts: undefined, remaining: undefined, removed: undefined, status: undefined,
        });
      }
    }
    const openings = model.derived?.activeOpenings || model.openings;
    for (const op of openings) out.push({ ...op });
    for (const st of model.structures) out.push({ ...st });
    return out;
  }

  function getWallList(view = 'change') {
    if (!model) return [];
    const baseWalls = getWallPieces().filter(w => w.status !== 'new');
    const protectedStruct = model.structures.filter(s => model.protectedIds.has(s.id));
    const added = view === 'before' ? [] : model.walls.filter(w => w.status === 'new');
    return [...baseWalls, ...protectedStruct, ...added];
  }

  function getPlotFeatures(view = 'change') {
    if (!model) return [];
    const features = [], masks = [];
    for (const w of model.walls) {
      if (w.status === 'new') continue;
      if (view === 'after' && w.status === 'demolished') continue;
      if (view === 'after' && Array.isArray(w.cuts) && w.cuts.length && Array.isArray(w.remaining)) {
        w.remaining.forEach((shape, i) => features.push({
          ...w, ...shape, thickness: null, id: `remain-${w.id}-${i}`, targetId: w.id,
        }));
      } else {
        features.push(w);
      }
      if (view === 'change' && isWallDemolishedOrCut(w)) {
        const remShapes = w.removed || [{ points: w.points, holes: w.holes || [] }];
        remShapes.forEach((shape, i) => masks.push({
          ...w, ...shape, thickness: null, id: `cut-${w.id}-${i}`, targetId: w.id, wallChange: 'cut',
        }));
      }
    }
    for (const st of model.structures) {
      if (CONTEXT_KINDS.has(st.kind) || model.protectedIds.has(st.id)) features.push(st);
    }
    // 改后视图与下游 toEffectiveFeatures 同源：剔除被整墙拆除的门洞，补上新开门洞。
    const openings = view === 'after' ? (model.derived?.activeOpenings || model.openings) : model.openings;
    for (const op of openings) features.push(op);
    if (view === 'before') return features;
    const added = model.walls.filter(w => w.status === 'new').map(w => ({ ...w, wallChange: 'new' }));
    return [...features, ...masks, ...added];
  }

  function wallCounts() {
    if (!model) return { removed: 0, added: 0 };
    return {
      removed: model.walls.filter(w => w.status !== 'new').reduce((n, w) => n + (w.status === 'demolished' ? 1
        : cutRows(w).filter(r => r.tag !== 'joint').length), 0),
      added: model.walls.filter(w => w.status === 'new').length,
    };
  }

  function exportWallPlan() {
    if (!model) return WallPlan.empty();
    const removed = new Map();
    const added = [];
    for (const w of model.walls) {
      if (w.status === 'new') {
        added.push(w);
      } else if (isWallDemolishedOrCut(w)) {
        removed.set(w.id, {
          id: w.id,
          key: w.key,
          cuts: w.status === 'demolished' ? null : w.cuts,
          tags: w.status === 'demolished' ? null : w.cutTags || null,
          preview: { removed: w.removed || [], remaining: w.remaining || [] },
        });
      }
    }
    return { removed, added, next: model.nextNewWall };
  }

  function applyWallPlan(plan) {
    if (!model) return;
    model.walls = model.walls
      .filter(w => w.status !== 'new')
      .map(w => {
        const entry = plan.removed.get(w.id);
        if (!entry) return { ...w, status: 'existing', cuts: null, remaining: null, removed: null };
        if (entry.cuts === null) {
          return { ...w, status: 'demolished', cuts: null, remaining: [], removed: entry.preview.removed };
        }
        return { ...w, status: 'existing', cuts: entry.cuts, cutTags: entry.tags || null, remaining: entry.preview.remaining, removed: entry.preview.removed };
      });
    for (const nw of plan.added || []) {
      model.walls.push({
        ...structuredClone(nw),
        status: 'new',
        protected: false,
        cuts: null,
        remaining: null,
        removed: null,
      });
    }
    model.nextNewWall = Math.max(model.nextNewWall, plan.next || 1);
    model.history = [];
    model.savedSig = wallPlanSignature(model);
    bumpAndDerive('restore');
  }

  // --- Project file: the whole model is plain data; undo history is not kept ---
  function serialize() {
    if (!model) return null;
    const { history, protectedIds, ...rest } = model;
    return { ...rest, protectedIds: [...protectedIds] };
  }

  function hydrate(data) {
    if (!data) return;
    clearDragPreview();
    model = { roomEdits: [], nextCut: 1, ...structuredClone(data), protectedIds: new Set(data.protectedIds || []), history: [] };
    emit('init');
    void deriveRooms({ immediate: true });
  }

  return {
    get: () => model,
    serialize,
    hydrate,
    rev: () => model?.rev || 0,
    reset: () => { clearDragPreview(); model = null; emit('reset'); },
    subscribe,
    initFromStage1,
    syncFromStage1,
    deriveRooms,
    ensureDerived,
    previewNewWallDrag,
    clearDragPreview,
    getDerivedRooms,
    getDerivedSnapshot: () => model?.derived || null,
    toEffectiveFeatures,
    getWallList,
    getPlotFeatures,
    wallCounts,
    hasPlan,
    editRooms,
    roomSnapshot,
    restoreRooms,
    skippedRooms: () => skippedRooms,
    canMarkWall,
    isWallDemolishedOrCut,
    hasUnsavedWallPlan: () => Boolean(model && wallPlanSignature(model) !== model.savedSig),
    markWallPlanSaved: () => { if (model) model.savedSig = wallPlanSignature(model); },
    hasWallHistory: () => Boolean(model?.history?.length),
    loadSegments,
    getWallPieces,
    cutsAfter,
    setWallRemoval,
    addNewWall,
    updateNewWall,
    removeNewWall,
    undoWallEdit,
    renamePin,
    exportWallPlan,
    applyWallPlan,
  };
})();
