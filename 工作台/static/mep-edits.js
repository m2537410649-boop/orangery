'use strict';

/**
 * Stage 4 manual edits, kept apart from the automatic derivation.
 *
 * `MepEngine.derivePlan()` rebuilds every outlet, ceiling and pipe from the current rooms and furniture, so its
 * output cannot carry what the user changed by hand. The stage keeps an untouched copy of the last derivation
 * (`capture`); before re-deriving, `collect` compares it with the edited spec to get the user's changes, and
 * `apply` puts them on the new derivation. Rooms are matched by pinId (never by name, a rename must not lose
 * anything), automatic outlets by room + system + device + use, nearest first.
 *
 * Carried over: moved / re-levelled / renamed / deleted outlets, added outlets, ceilings, water inlet, water heater,
 * drain risers and custom pipes. A change whose room or furniture no longer exists is returned in `lost`.
 */
const MepEdits = (() => {
  const USER_ID = /-U(\d+)$/;
  const clone = v => JSON.parse(JSON.stringify(v));
  const pinOf = z => z.pinId || z.id;
  const samePt = (a, b) => a?.[0] === b?.[0] && a?.[1] === b?.[1];
  const bareUse = (use, room) => {
    const text = String(use || '');
    return room && text.startsWith(`${room}·`) ? text.slice(room.length + 1) : text;
  };
  const relabel = (text, from, to) => (from && to && from !== to && String(text || '').startsWith(`${from}·`)
    ? `${to}·${text.slice(from.length + 1)}` : text);

  /** Next free number for a user-added row: one above the highest `-U<n>` in use, never the row count. */
  function nextUserIndex(rows) {
    let top = 0;
    for (const row of rows || []) {
      const hit = USER_ID.exec(String(row?.id || ''));
      if (hit) top = Math.max(top, Number(hit[1]));
    }
    return top + 1;
  }

  /** Untouched copy of a fresh derivation plus the room identities it was derived from. */
  function capture(spec, plan) {
    const pins = {}, geom = {};
    for (const z of plan?.zones || []) {
      pins[z.name] = pinOf(z);
      geom[pinOf(z)] = z.geomHash || '';
    }
    return { spec: clone(spec), pins, geom };
  }

  function termKey(t, pin) {
    if (t.role === 'source') return `id:${t.id}`;
    if (t.fixture === 'WH-01') return `heater:${t.system}`;
    return [pin, t.system, t.device_type || '', bareUse(t.use, t.room)].join('|');
  }

  const spot = row => ({ p: row.p, room: row.room, facing: row.facing, wall_line: row.wall_line });

  function termPatch(before, after) {
    const patch = {};
    if (!samePt(before.p, after.p)) patch.at = spot(after);
    if (before.p[2] !== after.p[2]) patch.z = after.p[2];
    if (before.use !== after.use) { patch.use = after.use; patch.shortTag = after.shortTag; patch.from = after.room; }
    if (before.basis !== after.basis) patch.basis = after.basis;
    return Object.keys(patch).length ? patch : null;
  }

  /** The user's changes: what differs between the untouched derivation and the edited spec. */
  function collect(base, spec) {
    if (!base || !spec) return null;
    const pin = room => base.pins[room] || '';
    const now = new Map((spec.terminals || []).map(t => [t.id, t]));
    const baseIds = new Set(base.spec.terminals.map(t => t.id));
    const terms = base.spec.terminals.map(b => {
      const t = now.get(b.id);
      const patch = t ? termPatch(b, t) : null;
      return { id: b.id, key: termKey(b, pin(b.room)), p: b.p, name: b.use, removed: !t, patch };
    });
    const added = (spec.terminals || []).filter(t => !baseIds.has(t.id)).map(clone);

    const ceilings = [];
    for (const c of spec.ceilings || []) {
      const b = base.spec.ceilings.find(x => x.name === c.name);
      if (b && (b.kind !== c.kind || b.levelM !== c.levelM)) ceilings.push({ pin: pin(c.name), name: c.name, kind: c.kind, levelM: c.levelM });
    }
    const moved = (rows, baseRows, same) => (rows || []).filter(r => {
      const b = (baseRows || []).find(x => same(x, r));
      return !b || !samePt(b.p, r.p);
    }).map(clone);
    const equipment = moved(spec.equipment, base.spec.equipment, (a, b) => a.id === b.id);
    const risers = moved(spec.drainRisers, base.spec.drainRisers, (a, b) => a.room === b.room)
      .map(r => ({ ...r, pin: pin(r.room) }));
    const pipes = (spec.waterPipes || []).filter(p => p?.custom && p.points?.length >= 2)
      .map(p => ({ pin: pin(p.room), row: clone(p) }));
    const count = terms.filter(t => t.removed || t.patch).length + added.length + ceilings.length
      + equipment.length + risers.length + pipes.length;
    return { terms, added, ceilings, equipment, risers, pipes, pins: base.pins, geom: base.geom, count };
  }

  /** Pair every automatic outlet of the previous derivation with one of the new derivation (same key, nearest first). */
  function pairTerminals(terms, next, pinByName) {
    const pairs = [];
    next.terminals.forEach((t, j) => {
      const key = termKey(t, pinByName.get(t.room) || '');
      terms.forEach((e, i) => { if (e.key === key) pairs.push([LayoutEngine.dist(e.p, t.p), i, j]); });
    });
    pairs.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2]);
    const of = new Map(), taken = new Set();
    for (const [, i, j] of pairs) {
      if (of.has(i) || taken.has(j)) continue;
      of.set(i, next.terminals[j]);
      taken.add(j);
    }
    return of;
  }

  /** Put collected changes on a new derivation (mutates `next`). Returns how many were kept and which were lost. */
  function apply(next, edits, plan, items) {
    if (!edits?.count) return { kept: 0, lost: [] };
    const zoneByPin = new Map(plan.zones.map(z => [pinOf(z), z]));
    const pinByName = new Map(plan.zones.map(z => [z.name, pinOf(z)]));
    const lost = [];

    // The room a point belongs to now: its own room while that still reaches it (a wall may have moved past the
    // outlet), a room newly split off around it, or the room its own one was merged into.
    const wallDist = (pt, z) => MepEngine.projectToZoneWall(pt, z, { avoidOpening: false, insetMm: 0 })?.dist ?? Infinity;
    const homeZone = (pt, room) => {
      const pin = edits.pins[room], own = zoneByPin.get(pin);
      const host = plan.zones.find(z => LayoutEngine.pointInZone(pt, z)) || plan.zones.find(z => wallDist(pt, z) <= 60);
      if (host && (!own || host === own || !(pinOf(host) in edits.geom))) return host;
      if (own && wallDist(pt, own) <= 650) return own;
      return host || (pin ? null : LayoutEngine.findZoneForPoint(plan, pt));
    };

    // Keep the exact position while the room is unchanged; pull wall outlets back onto the wall when it moved.
    const settle = row => {
      const zone = homeZone(row.p, row.room);
      if (!zone) return null;
      const changed = edits.geom[pinOf(zone)] !== (zone.geomHash || '');
      const placed = changed && MepEngine.isWallMounted(row) ? MepEngine.snapTerminal(row, plan, { zone }) : row;
      return { ...placed, room: zone.name, use: relabel(placed.use, row.room, zone.name) };
    };

    const target = pairTerminals(edits.terms, next, pinByName);
    const drop = new Set();
    const patchTerm = (t, patch, name) => {
      if (patch.at) {
        const placed = settle({ ...t, ...patch.at, p: [patch.at.p[0], patch.at.p[1], t.p[2]] });
        if (!placed) { lost.push(name); return; }
        Object.assign(t, { p: placed.p, room: placed.room, facing: placed.facing, wall_line: placed.wall_line });
      }
      if (patch.z != null) t.p = [t.p[0], t.p[1], patch.z];
      if (patch.use != null) { t.use = relabel(patch.use, patch.from, t.room); t.shortTag = patch.shortTag; }
      if (patch.basis != null) t.basis = patch.basis;
    };
    edits.terms.forEach((e, i) => {
      const t = target.get(i);
      if (e.removed) { if (t) drop.add(t); return; }
      if (!e.patch) return;
      if (t) patchTerm(t, e.patch, e.name);
      else lost.push(e.name);
    });
    next.terminals = next.terminals.filter(t => !drop.has(t));

    for (const row of edits.added) {
      const key = termKey(row, '');
      const twin = /^(id|heater):/.test(key) && next.terminals.find(t => termKey(t, '') === key);
      if (twin) { patchTerm(twin, { at: spot(row), z: row.p[2] }, row.use); continue; }
      const placed = settle(row);
      if (placed) next.terminals.push(placed);
      else lost.push(row.use || row.id);
    }

    for (const c of edits.ceilings) {
      const zone = zoneByPin.get(c.pin);
      const row = zone && next.ceilings.find(x => x.name === zone.name);
      if (row) Object.assign(row, { kind: c.kind, levelM: c.levelM });
      else lost.push(`${c.name}·吊顶`);
    }
    for (const eq of edits.equipment) {
      const zone = homeZone(eq.p, eq.room);
      const row = next.equipment.find(x => x.id === eq.id);
      if (!zone) lost.push(eq.name);
      else if (row) Object.assign(row, { p: eq.p, size: eq.size, facing: eq.facing, basis: eq.basis, room: zone.name });
      else next.equipment.push({ ...eq, room: zone.name });
    }
    for (const { pin, ...riser } of edits.risers) {
      const zone = zoneByPin.get(pin);
      const row = zone && next.drainRisers.find(x => x.room === zone.name);
      if (!zone || LayoutEngine.findZoneForPoint(plan, riser.p) !== zone) lost.push(`${riser.room}·排水立管`);
      else if (row) Object.assign(row, { p: riser.p, fromDrawing: true, use: relabel(riser.use, riser.room, zone.name) });
      else {
        const used = new Set(next.drainRisers.map(r => r.id));
        let n = next.drainRisers.length + 1;
        while (used.has(`ST-${String(n).padStart(2, '0')}`)) n++;
        next.drainRisers.push({ ...riser, id: `ST-${String(n).padStart(2, '0')}`, room: zone.name, use: relabel(riser.use, riser.room, zone.name) });
      }
    }
    const newId = new Map(edits.terms.map((e, i) => [e.id, target.get(i)?.id]));
    for (const { pin, row } of edits.pipes) {
      if (row.targetId) {                                   // a route for one outlet follows that outlet, or goes with it
        const id = next.terminals.some(t => t.id === row.targetId && edits.added.some(a => a.id === t.id)) ? row.targetId : newId.get(row.targetId);
        if (!id || !next.terminals.some(t => t.id === id)) { lost.push(row.label || '自定义水管'); continue; }
        row.targetId = id;
      }
      const zone = zoneByPin.get(pin) || LayoutEngine.findZoneForPoint(plan, row.points[Math.floor(row.points.length / 2)]);
      const room = zone && row.room !== '全屋' ? zone.name : row.room;
      next.waterPipes.push({ ...row, room, label: relabel(row.label, row.room, room) });
    }
    MepEngine.recomputeWaterPipes(plan, items, next);
    return { kept: edits.count - lost.length, lost };
  }

  return { nextUserIndex, capture, collect, apply };
})();
