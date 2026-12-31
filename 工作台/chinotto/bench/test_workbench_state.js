// Front-end state regression, run by test_workbench_state.py in JavaScriptCore (no browser, no DOM).
// Loaded after the real static/*.js files; server calls are replaced by the stubs below.
'use strict';

const clone = v => JSON.parse(JSON.stringify(v));
globalThis.structuredClone = clone;
const calls = [];
globalThis.fetch = async (url, opts) => {
  const body = JSON.parse(opts.body);
  calls.push({ url, body });
  const reply = (status, data) => ({ ok: status < 400, status, json: async () => clone(data) });
  if (url === '/api/wall-cut') {
    // axis-aligned stand-in: the cut survives only while it still overlaps the wall's x range
    return reply(200, body.map(j => ({ removed: [{ points: j.cuts[0], holes: [] }], remaining: [{ points: j.wall.points, holes: [] }] })));
  }
  return reply(503, {});
};

let failed = 0;
function check(name, ok, detail) {
  if (!ok) failed++;
  print(`[${ok ? 'PASS' : 'FAIL'}] ${name}${ok || detail === undefined ? '' : `: ${JSON.stringify(detail)}`}`);
}
const rect = (x0, y0, x1, y1) => [[x0, y0], [x1, y0], [x1, y1], [x0, y1]];
const tick = () => new Promise(r => setTimeout(r, 5));

// --- Stage 4 -----------------------------------------------------------------------------------------------------
const room = (id, name, x0, x1, hash = 'h0') => ({
  id, pinId: `pin-${id}`, kind: 'room', name, points: rect(x0, 0, x1, 4000), geomHash: `${hash}-${id}`,
});
const plans = {
  before: [room('a', '客厅', 0, 6000), room('b', '主卧', 6200, 10000), room('c', '厨房', 10200, 13000)],
  renamed: [room('a', '客厅', 0, 6000), room('b', '老人房', 6200, 10000), room('c', '厨房', 10200, 13000)],
  moved: [room('a', '客厅', 0, 6600, 'h1'), room('b', '主卧', 6800, 10000, 'h1'), room('c', '厨房', 10200, 13000)],
  gone: [room('a', '客厅', 0, 6000), room('c', '厨房', 10200, 13000)],
};
const items = [
  { type: 'sofa', at: [3000, 450], w: 2200, d: 900, back: 'S' },
  { type: 'bed', at: [8000, 1100], w: 1800, d: 2000, back: 'S' },
  { type: 'sink', at: [11500, 300], w: 750, d: 450, back: 'S' },
];
const derive = (features, its, spec) => {
  const plan = LayoutEngine.analyzePlan(features, []);
  return { plan, spec: MepEngine.derivePlan(plan, its, [], spec || {}) };
};
const find = (spec, id) => spec.terminals.find(t => t.id === id);
const byUse = (spec, use) => spec.terminals.filter(t => t.use === use);

function editedSpec() {
  const { plan, spec } = derive(plans.before, items);
  const base = MepEdits.capture(spec, plan);
  const sofa = byUse(spec, '客厅·左沙发旁插座')[0], bed = byUse(spec, '主卧·左床头插座')[0];
  sofa.p = [sofa.p[0] + 300, sofa.p[1], 420];                                                // moved + re-levelled
  spec.terminals = spec.terminals.filter(t => t !== bed);                                    // deleted
  spec.terminals.push(MepEngine.snapTerminal({
    id: `EL-U${MepEdits.nextUserIndex(spec.terminals)}`, asset: 'EL-02', system: 'power', role: 'outlet',
    device_type: 'socket', room: '主卧', p: [6300, 2000, 350], use: '主卧·强电插座',
  }, plan, {}));
  spec.ceilings.find(c => c.name === '客厅').levelM = 2.62;
  spec.waterPipes.push({ id: `CW-U${MepEdits.nextUserIndex(spec.waterPipes)}`, system: 'cold', kind: 'custom', room: '厨房',
    dn: 'DN25', custom: true, label: '厨房·自定义冷水 DN25', points: [[10400, 500], [12000, 500]] });
  MepEngine.relocateWaterSource(spec, plan, items, 'inlet', [200, 3000], null);
  return { plan, spec, base, sofaAt: clone(sofa.p) };
}

function reDerive(features, its = items) {
  const e = editedSpec();
  const edits = MepEdits.collect(e.base, e.spec);
  const next = derive(features, its);
  const result = MepEdits.apply(next.spec, edits, next.plan, its);
  return { ...e, edits, next: next.spec, nextPlan: next.plan, result };
}

function testStage4() {
  const plain = derive(plans.before, items);
  check('no manual edit -> nothing collected', MepEdits.collect(MepEdits.capture(plain.spec, plain.plan), plain.spec).count === 0);

  const same = reDerive(plans.before);
  const sofa = byUse(same.next, '客厅·左沙发旁插座')[0];
  check('moved outlet keeps position and level', JSON.stringify(sofa.p) === JSON.stringify(same.sofaAt), sofa.p);
  check('deleted outlet stays deleted', byUse(same.next, '主卧·左床头插座').length === 0 && byUse(same.next, '主卧·右床头插座').length === 1);
  check('added outlet survives', byUse(same.next, '主卧·强电插座').length === 1);
  check('ceiling level survives', same.next.ceilings.find(c => c.name === '客厅').levelM === 2.62);
  check('custom pipe survives once', same.next.waterPipes.filter(p => p.custom).length === 1);
  check('water inlet survives', JSON.stringify(find(same.next, 'W-IN').p) === JSON.stringify(find(same.spec, 'W-IN').p));
  check('nothing lost', same.result.lost.length === 0 && same.result.kept === same.edits.count, same.result);

  const twice = MepEdits.collect(MepEdits.capture(derive(plans.before, items).spec, same.nextPlan), same.next);
  check('a second re-derivation still sees every edit', twice.count === same.edits.count, [twice.count, same.edits.count]);

  const renamed = reDerive(plans.renamed);
  check('room rename keeps its outlets and relabels them', byUse(renamed.next, '老人房·强电插座').length === 1
    && byUse(renamed.next, '老人房·左床头插座').length === 0 && renamed.result.lost.length === 0, renamed.result);

  const moved = reDerive(plans.moved);
  const user = byUse(moved.next, '主卧·强电插座')[0];
  check('wall outlet follows a moved wall', user && user.p[0] >= 6800 && user.p[0] <= 6850, user && user.p);

  const gone = reDerive(plans.gone, items.filter(i => i.type !== 'bed'));
  check('edits of a removed room are reported, not silently dropped', gone.result.lost.length >= 1, gone.result);
}

// --- the plan shows the calculated pipes ---
function solvedScene(spec) {
  const src = spec.terminals.find(t => t.system === 'cold' && t.role === 'source');
  const outs = spec.terminals.filter(t => t.system === 'cold' && t.role === 'outlet');
  const m = p => [p[0] / 1000, p[1] / 1000];
  return { provenance: { origin_mm: [0, 0] }, pipes: outs.map((t, i) => ({
    id: `CW-${i}`, system: 'cold', target_terminal: t.id, outer_mm: 25, route_zone: 'ceiling',
    corners: [[...m(src.p), 2.6], [m(t.p)[0], m(src.p)[1], 2.6], [...m(t.p), 2.6], [...m(t.p), 0.5]],
  })) };
}

function testPlanFollowsSolver() {
  const { plan, spec } = derive(plans.before, items);
  const base = MepEdits.capture(spec, plan), scene = solvedScene(spec);
  spec.waterPipes = MepEngine.routedWaterPipes(plan, spec, scene);
  const cold = () => spec.waterPipes.filter(p => p.system === 'cold');
  check('one pipe per outlet, exactly the calculated run', cold().length === scene.pipes.length && cold().every(p => p.routed && p.dn === 'DN25'), cold().length);
  check('taking over a result is no manual edit', MepEdits.collect(base, spec).count === 0);

  const kept = JSON.stringify(cold()[0].points);
  MepEngine.recomputeWaterPipes(plan, items, spec);
  check('an edit elsewhere keeps the calculated pipes', JSON.stringify(cold()[0].points) === kept && cold().length === scene.pipes.length);

  const mine = cold()[0];
  Object.assign(mine, { custom: true, auto: false });
  mine.points.splice(1, 0, [mine.points[0][0], mine.points[0][1] + 400]);
  spec.waterPipes = MepEngine.routedWaterPipes(plan, spec, scene);
  check('a bent pipe is not doubled by the calculated one', cold().filter(p => p.targetId === mine.targetId).length === 1 && cold().some(p => p.custom));

  const riser = solvedScene(spec), tap = spec.terminals.find(t => t.id === riser.pipes[1].target_terminal);
  riser.pipes[1].corners = [[tap.p[0] / 1000, tap.p[1] / 1000, -0.02], [tap.p[0] / 1000, tap.p[1] / 1000, 1.1]];
  const upright = MepEngine.routedWaterPipes(plan, spec, riser).filter(p => p.targetId === tap.id);
  check('a pipe straight up to its outlet is on the plan too', upright.length === 1 && upright[0].points.length === 2, upright);

  const next = derive(plans.renamed, items), edits = MepEdits.collect(base, spec);
  const result = MepEdits.apply(next.spec, edits, next.plan, items);
  const own = next.spec.waterPipes.filter(p => p.custom);
  check('a chosen route follows its outlet through a re-derivation', own.length === 1 && next.spec.terminals.some(t => t.id === own[0].targetId) && !result.lost.length, result);

  const line = MepEngine.conduitLines({ provenance: { origin_mm: [0, 0] }, pipes: [{ system: 'power', outer_mm: 16, corners: [[0, 0, 0.3], [0, 0, -0.03], [2, 0, -0.03], [2, 1, -0.03]] }] })[0];
  check('a conduit in the floor is drawn as such', line.floor === true && line.points.length === 3, line);
  const back = MepEngine.conduitLines({ provenance: { origin_mm: [0, 0] }, pipes: [{ system: 'power', corners: [[0, 0, 2.6], [1.2, 0, 2.6], [1, 0, 0.3]] }] })[0];
  check('a run that turns back on itself keeps its corner', back.points.length === 3, back);
}

function testIds() {
  const { spec } = derive(plans.before, items);
  const add = () => { const id = `EL-U${MepEdits.nextUserIndex(spec.terminals)}`; spec.terminals.push({ id, role: 'outlet', system: 'power', p: [0, 0, 0] }); return id; };
  const first = add(), second = add();
  spec.terminals.splice(spec.terminals.findIndex(t => !/-U/.test(t.id) && t.role === 'outlet'), 1);
  const third = add();
  check('outlet ids stay unique after a deletion', new Set([first, second, third]).size === 3, [first, second, third]);

  const water = derive(plans.before, items);
  const bent = water.spec.waterPipes.find(p => p.system === 'cold' && p.kind === 'branch');
  bent.custom = true; bent.auto = false;
  MepEngine.recomputeWaterPipes(water.plan, items, water.spec);
  const ids = water.spec.waterPipes.map(p => p.id);
  check('a bent automatic pipe never shares its id', new Set(ids).size === ids.length, ids);
}

function testZeroDrop() {
  const { spec } = derive(plans.before, items, { slabHeightM: 2.8, bathDropM: 0 });
  check('bathroom drop 0 is kept', spec.bathDropM === 0 && MepEngine.numOr('0', 0.25) === 0 && MepEngine.numOr('', 0.25) === 0.25);
}

// --- BuildingModel -----------------------------------------------------------------------------------------------
const wall = (id, pts) => ({ id, kind: 'wall-partition', solid: true, points: pts });
const stage1 = () => [
  { id: 'r1', kind: 'room', name: '客厅', points: rect(0, 0, 5000, 4000) },
  { id: 'r2', kind: 'room', name: '主卧', points: rect(5100, 0, 9000, 4000) },
  wall('w1', rect(5000, 0, 5100, 4000)), wall('w2', rect(0, 4000, 9000, 4100)),
];
const drawing = { source: 's', scope: 'model', unit: 'mm' };
const wallOf = id => BuildingModel.get().walls.find(w => w.id === id);

async function testUndo() {
  const features = stage1();
  BuildingModel.reset();
  BuildingModel.initFromStage1(drawing, features);
  BuildingModel.setWallRemoval('w1', null, WallPlan.whole(features[2]));
  BuildingModel.addNewWall({ name: 'n', points: rect(2000, 0, 2100, 4000) });
  const corrected = rect(0, 4000, 9000, 4200);
  features[3] = { ...features[3], points: corrected, edited: true };                         // back in Stage 1
  features[0] = { ...features[0], name: '起居室' };
  BuildingModel.syncFromStage1(drawing, features);
  BuildingModel.undoWallEdit();
  const counts = BuildingModel.wallCounts();
  check('undo removes only the last Stage 2 edit', counts.added === 0 && counts.removed === 1, counts);
  check('undo keeps the Stage 1 wall correction', JSON.stringify(wallOf('w2').points) === JSON.stringify(corrected));
  check('undo keeps the Stage 1 room name', BuildingModel.get().roomPins.find(p => p.baseSpaceId === 'r1').name === '起居室');
  BuildingModel.undoWallEdit();
  check('second undo restores the demolished wall', wallOf('w1').status === 'existing' && JSON.stringify(wallOf('w2').points) === JSON.stringify(corrected));

  BuildingModel.addNewWall({ name: 'n', points: rect(2000, 0, 2100, 4000) });
  BuildingModel.renamePin('pin-r2', '书房');
  BuildingModel.undoWallEdit();
  check('undo of a wall never undoes a later rename', BuildingModel.get().roomPins.find(p => p.pinId === 'pin-r2').name === '书房');
}

async function testSavedState() {
  BuildingModel.reset();
  BuildingModel.initFromStage1(drawing, stage1());
  const cut = y => [rect(4990, y, 5110, y + 900)];
  BuildingModel.setWallRemoval('w1', cut(500), { removed: [], remaining: [] });
  check('a new door cut is unsaved', BuildingModel.hasUnsavedWallPlan());
  BuildingModel.markWallPlanSaved();
  BuildingModel.setWallRemoval('w1', cut(2500), { removed: [], remaining: [] });
  check('the same cut moved elsewhere is unsaved again', BuildingModel.hasUnsavedWallPlan());
}

async function testStaleCuts() {
  const features = stage1();
  BuildingModel.reset();
  BuildingModel.initFromStage1(drawing, features);
  BuildingModel.setWallRemoval('w1', [rect(4990, 500, 5110, 1400)], { removed: [{ points: rect(5000, 500, 5100, 1400) }], remaining: [{ points: rect(5000, 0, 5100, 500) }] });
  const thicker = rect(5000, 0, 5200, 4000);
  features[2] = { ...features[2], points: thicker, edited: true };
  calls.length = 0;
  BuildingModel.syncFromStage1(drawing, features);
  await tick();
  const w = wallOf('w1');
  check('a cut wall corrected in Stage 1 is clipped again', calls.some(c => c.url === '/api/wall-cut')
    && JSON.stringify(w.remaining[0].points) === JSON.stringify(thicker) && !w.cutStale, w.remaining);
}

function testNames() {
  const shown = list => HomeRules.displayNames(list.map(name => ({ name })));
  const names = shown(['次卧', '次卧', '次卧2', '新空间 1', '新空间 1']);
  check('room names are unique', JSON.stringify(names) === JSON.stringify(['次卧', '次卧3', '次卧2', '新空间 1', '新空间 1-2']), names);
  check('unique names pass unchanged', JSON.stringify(shown(names)) === JSON.stringify(names));
}

/** A kitchen corner marked off in a living room with two lines, next to a real wall: only the wall is a wall. */
function testOpenBorders() {
  const rect = (id, kind, x0, y0, x1, y1, more = {}) => ({ id, kind, points: [[x0, y0], [x1, y0], [x1, y1], [x0, y1]], solid: kind !== 'room', ...more });
  const features = [
    { id: 'r1', kind: 'room', name: '客厅', points: [[0, 0], [8000, 0], [8000, 3000], [3000, 3000], [3000, 6000], [0, 6000]] },
    { id: 'r2', kind: 'room', name: '厨房', points: [[3000, 3000], [6000, 3000], [6000, 6000], [3000, 6000]] },
    rect('w1', 'wall-partition', -200, -200, 8200, 0), rect('w2', 'wall-partition', -200, 0, 0, 6000), rect('w3', 'wall-partition', -200, 6000, 6200, 6200),
    rect('w4', 'wall-partition', 6000, 3000, 6200, 6000), rect('w5', 'wall-partition', 6200, 3000, 8200, 3200), rect('w6', 'wall-partition', 8000, 0, 8200, 3000),
  ];
  const plan = LayoutEngine.analyzePlan(features, []), living = plan.zones.find(z => z.name === '客厅'), kitchen = plan.zones.find(z => z.name === '厨房');
  const top = living.edges.filter(e => Math.abs(e.a[1] - 3000) < 1 && Math.abs(e.b[1] - 3000) < 1).map(e => [Math.round(e.len), e.isOpen]).sort();
  check('one side of a room is wall where there is a wall and open where there is none', JSON.stringify(top) === JSON.stringify([[2000, false], [3000, true]]), top);
  check('two rooms divided by a line are open to each other', living.openTo.includes(kitchen) && kitchen.openTo.includes(living));
  const table = { type: 'dining set', at: [4500, 2250], w: 1400, d: 1500, back: 'E', piece: '餐桌椅_1400x1500_4人' };
  const blocked = item => LayoutEngine.validate(plan, [], [item]).clearances.filter(c => c.blocked).map(c => c.side);
  check('free space goes on over the line', !blocked(table).length, blocked(table));
  check('a wall still stops it', blocked({ ...table, at: [7000, 2250] }).length > 0);
  check('furniture may stand across the line, not across a wall', !LayoutEngine.validate(plan, [], [{ ...table, at: [4500, 3000] }]).itemStates[0].errors.length
    && LayoutEngine.validate(plan, [], [{ ...table, at: [7000, 2900] }]).itemStates[0].errors.length > 0);
  const near = MepEngine.projectToZoneWall([4500, 2900], living, { avoidOpening: false });
  check('an outlet goes to a wall, never onto the line', near && living.edges.some(e => e === near.edge && !e.isOpen) && !(Math.abs(near.pt[1] - 3000) < 60 && near.pt[0] < 5990), near?.pt);
  const pulled = features.map(f => (f.id === 'r2' ? { ...f, points: [[3000, 3000], [5650, 3000], [5650, 6000], [3000, 6000]] } : f));
  const smaller = LayoutEngine.analyzePlan(pulled, []).zones.find(z => z.name === '厨房'), side = smaller.edges.find(e => Math.abs(e.a[0] - 5650) < 1 && Math.abs(e.b[0] - 5650) < 1);
  check('a side pulled into the room knows its wall behind', side.isOpen && Math.abs(side.setBack - 350) < 5, [side.isOpen, side.setBack]);
  const behind = MepEngine.projectToZoneWall([5500, 4500], smaller, { insetMm: 25 });
  check('and the outlet goes onto that wall', Math.abs(behind.pt[0] - 5975) < 5 && behind.pt[1] === 4500, behind.pt);
  check('no door is put on a line that ends in the room', LayoutEngine.suggestDoors(kitchen).length === 0, LayoutEngine.suggestDoors(kitchen));
}

(async () => {
  try {
    testOpenBorders();
    testStage4();
    testIds();
    testPlanFollowsSolver();
    testZeroDrop();
    await testUndo();
    await testSavedState();
    await testStaleCuts();
    testNames();
    Object.assign(globalThis, {
      $: () => null, basename: () => 'test', requestHeaders: h => h, performance: {now: () => 0},
      setInterval: () => 0, AbortController: class { constructor() { this.signal = {}; } },
      status: () => {},
    });
    const stage = MepStage.create({doc: {plan: {}}, ui: {}, sync() {}, wallFeatures: () => [], inputSpec: () => ({})});
    stage.state.spec = {};
    let replied = false;
    globalThis.fetch = async () => {
      stage.state.dirty = true;
      return {ok: true, headers: {get: () => ''}, json: async () => { replied = true; return {scene: {}}; }};
    };
    await stage.solveMep3D(false, {skipPreview: true, background: true});
    check('editing during solve discards stale scene', replied && !stage.state.result && stage.state.dirty && !stage.state.solving);
  } catch (err) {
    failed++;
    print(`[FAIL] exception: ${err}\n${err.stack || ''}`);
  }
  print(failed ? `${failed} FAILED` : 'ALL WORKBENCH STATE TESTS PASSED');
})();
