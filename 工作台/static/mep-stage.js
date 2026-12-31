// @ts-check
'use strict';

/**
 * Stage 4 · Ceiling, lighting & MEP (native Three.js + Chinotto v03 solver): 2D MEP blueprint layers, the MEP
 * controls panel, the 2D <-> 3D transition and the solver round-trip.
 *
 * Split out of production.js without behaviour change. It owns the `mep` state container and talks to the main
 * workflow only through the `ctx` handed to `MepStage.create()`; production.js keeps calling the same function
 * names (destructured from the returned API).
 */

/**
 * Stage 4 state (owned here, shared with production.js as `mepStage.state`).
 * @typedef {Object} MepState
 * @property {any} spec              MEP spec of the current layout (terminals, equipment, pipes, ceilings ...)
 * @property {any} base              untouched copy of the derivation `spec` started from (see mep-edits.js)
 * @property {Array<{spec: string, base: any}>} undo   states before each manual edit of this stage
 * @property {string} mark           last seen `spec` (JSON), to notice that an edit happened
 * @property {any} markBase          the `base` that `mark` belongs to
 * @property {string} notice         manual edits the last re-derivation could not keep (shown once)
 * @property {string} layoutSig      layout signature the spec was derived from
 * @property {'2d'|'3d'} view
 * @property {boolean} solving
 * @property {any} result            last solver result
 * @property {boolean} dirty         spec changed since the last solve
 * @property {number} selected       selected terminal index (-1 = none)
 * @property {number} selectedPipe   selected pipe index (-1 = none)
 * @property {string} quickKey
 * @property {string} waterPick
 * @property {string} drawSys        system of the pipe being drawn ('' = not drawing)
 * @property {Array<any>} drawPts
 * @property {any} drawCursor
 * @property {any} drag
 * @property {any} dragPipeVtx
 * @property {any} dragRiser
 * @property {any} dragEquip
 * @property {string} tab3d
 * @property {any} selected3d
 * @property {boolean} exploded3d
 * @property {boolean} isolated3d
 * @property {boolean} transitioning
 * @property {string} style3d
 * @property {boolean} night3d
 * @property {boolean} walk3d
 * @property {number} progTimer
 * @property {number} solveStart
 * @property {AbortController|null} solveAbort
 * @property {{ceilings: boolean, water: boolean, elec: boolean, light: boolean}} layers
 */

/**
 * What Stage 4 needs from the main workflow (state containers are shared by reference).
 * @typedef {Object} MepContext
 * @property {any} doc        drawing / layout data container of production.js
 * @property {any} ui         workflow / selection container of production.js
 * @property {any} camera     2D viewport container of production.js
 * @property {() => any} activeZone
 * @property {() => void} fitAll
 * @property {(name: string) => void} focusRoom
 * @property {(p: number[]) => void} focusPlace
 * @property {() => any} inputSpec
 * @property {() => void} sync
 * @property {(...args: any[]) => void} textAt
 * @property {() => any[]} wallFeatures
 * @property {(eye: { x: number, y: number, z: number, yaw: number, pitch: number, room: string }) => void} onEye
 */

const MepStage = (() => {
  /**
   * @param {MepContext} ctx
   */
  function create(ctx) {
    const { doc, ui, camera, activeZone, fitAll, focusRoom, focusPlace, inputSpec, sync, textAt, wallFeatures } = ctx;
    /** @type {MepState} */
    const mep = { spec: null, base: null, notice: '', undo: [], mark: '', markBase: null, layoutSig: '', view: '2d', solving: false, result: null, dirty: true, selected: -1, selectedPipe: -1, shownPlace: null, quickKey: '', waterPick: '', drawSys: '', drawPts: [], drawCursor: null, drag: null, dragPipeVtx: null, dragRiser: null, dragEquip: null, tab3d: 'inspect', selected3d: null, exploded3d: false, isolated3d: false, transitioning: false, style3d: 'interior', night3d: false, walk3d: false, progTimer: 0, followTimer: 0, followFails: 0, background: false, solveStart: 0, solveAbort: null, layers: { ceilings: true, water: true, elec: true, light: true } };

    function clearMepToolModes() {
      mep.quickKey = '';
      mep.waterPick = '';
      mep.drawSys = '';
      mep.drawPts = [];
      mep.drawCursor = null;
    }

    // Every edit tool changes `mep.spec` in place and then syncs, so comparing with the last seen state catches all of
    // them, one step per edit; a drag counts once, when it ends.
    function trackEdits() {
      if (!mep.spec || mep.drag || mep.dragPipeVtx || mep.dragRiser || mep.dragEquip) return;
      const now = JSON.stringify(mep.spec);
      if (mep.markBase === mep.base && mep.mark && now !== mep.mark) {
        mep.undo.push({ spec: mep.mark, base: mep.base });
        if (mep.undo.length > 80) mep.undo.shift();
      }
      mep.mark = now;
      mep.markBase = mep.base;
    }

    function undoEdit() {
      trackEdits();
      const last = mep.undo.pop();
      if (!last) return;
      mep.spec = JSON.parse(last.spec);
      mep.base = mep.markBase = last.base;
      mep.mark = last.spec;
      mep.selected = mep.selectedPipe = -1;
      clearMepToolModes();
      mep.dirty = true;
      sync();
      status(ui.phase === 'ceiling' ? '已撤销吊顶的上一步。' : '已撤销水电的上一步。');
    }

    function finishMepPipeDraw() {
      if (!mep.drawSys || !mep.spec) return;
      if (mep.drawPts.length < 2) {
        status(mep.drawPts.length ? '已保留起点，请再点一下终点。' : '请先在图上点击起点和终点，再完成管路。');
        return;
      }
      const sys = mep.drawSys;
      const midPt = mep.drawPts[Math.floor(mep.drawPts.length / 2)];
      const zMatch = activeZone() || LayoutEngine.findZoneForPoint(doc.plan, midPt);
      const roomName = zMatch ? zMatch.name : '全屋';
      const isDrain = sys === 'drain';
      const dn = isDrain ? 'DN50' : sys === 'cold' ? 'DN25' : 'DN20';
      const mount = isDrain ? (zMatch?.category === 'bathroom' ? 'floor' : 'wall') : 'ceiling';
      const slabH = MepEngine.slabOf(mep.spec);
      const bathDrop = MepEngine.numOr(mep.spec.bathDropM, 0.25);
      const zMm = isDrain
        ? (zMatch?.category === 'bathroom' ? -120 : 120)
        : Math.round((slabH - bathDrop - (sys === 'cold' ? 0.12 : 0.055)) * 1000);
      const sysName = MepEngine.SYSTEM_META[sys]?.label || '水管';
      const id = `${sys === 'cold' ? 'CW' : sys === 'hot' ? 'HW' : 'DR'}-U${MepEdits.nextUserIndex(mep.spec.waterPipes)}`;
      // drawn up to an outlet it is the way to that outlet, instead of the automatic one
      const outletAt = p => (mep.spec.terminals || []).find(t => t.system === sys && t.role === 'outlet' && LayoutEngine.dist(t.p, p) < 90);
      let serves = isDrain ? null : outletAt(mep.drawPts[mep.drawPts.length - 1]);
      if (!serves && !isDrain && (serves = outletAt(mep.drawPts[0]))) mep.drawPts.reverse();
      const pipe = {
        id,
        system: sys,
        kind: 'custom',
        room: roomName,
        dn,
        mount,
        z: zMm,
        auto: false,
        custom: true,
        label: serves ? `${serves.use} ${dn}` : `${roomName}·自定义${sysName} ${dn}`,
        points: mep.drawPts.map(p => [Math.round(p[0]), Math.round(p[1])]),
        ...(serves ? { targetId: serves.id, room: serves.room } : {}),
      };
      mep.spec.waterPipes = (mep.spec.waterPipes || []).filter(p => !(serves && p.custom && p.targetId === serves.id));
      mep.spec.waterPipes.push(pipe);
      MepEngine.recomputeWaterPipes(doc.plan, doc.spec?.data?.items || [], mep.spec);
      mep.selectedPipe = mep.spec.waterPipes.indexOf(pipe);
      mep.selected = -1;
      clearMepToolModes();
      mep.dirty = true;
      sync();
      status(`已指定「${pipe.label}」（${MepEngine.pipeLengthM(pipe.points)} m），可拖拽拐点或修改管径/标高。`);
    }

    function computeMepLayoutSig() {
      const zSig = (doc.plan?.zones || []).map(z => `${z.pinId || z.id}:${z.geomHash || ''}:${z.name}:${z.category}`).join('|');
      const iSig = (doc.spec?.data?.items || []).map(it =>
        `${it.type}:${Math.round(it.at?.[0] || 0)},${Math.round(it.at?.[1] || 0)}:${Math.round(it.w || 0)}x${Math.round(it.d || 0)}:${it.back || ''}:${it.tall ? 1 : 0}`
      ).join('|');
      const dSig = (doc.spec?.data?.doors || []).map(d =>
        `${d.type || 'swing'}:${Math.round(d.at?.[0] || 0)},${Math.round(d.at?.[1] || 0)}:${d.hinge || ''}:${d.open || ''}:${Math.round(d.width || 0)}`
      ).join('|');
      const hvac = $('layout-hvac')?.value || 'unknown';
      return `M:${BuildingModel.rev()}##H:${hvac}##Z:${zSig}##I:${iSig}##D:${dSig}`;
    }

    function ensureMepSpec(force = false) {
      if (!doc.plan) return false;
      const sig = computeMepLayoutSig();
      if (!force && mep.spec && mep.spec.ceilings?.length && mep.layoutSig === sig) return false;
      const cur = mep.spec;
      const items = doc.spec?.data?.items || [];
      const nextMep = MepEngine.derivePlan(doc.plan, items, doc.spec?.data?.doors || [], {
        slabHeightM: MepEngine.slabOf(cur),
        bathDropM: MepEngine.numOr(cur?.bathDropM, 0.25),
        waterRouteMode: cur?.waterRouteMode || 'ceiling',
        hvac: $('layout-hvac')?.value || 'unknown',
      });
      // Stage 1/2/3 changes re-derive the outlets; everything the user edited by hand is put back on top
      const base = MepEdits.capture(nextMep, doc.plan);
      const edits = force ? null : MepEdits.collect(mep.base, cur);
      const { lost } = MepEdits.apply(nextMep, edits, doc.plan, items);
      mep.notice = lost.length
        ? `${lost.length} 处手动修改因空间或家具已变而未保留：${lost.slice(0, 4).join('、')}${lost.length > 4 ? '…' : ''}`
        : '';
      // 「重新推导」 can be taken back; a re-derivation after an earlier stage changed starts a new undo history
      mep.undo = force && cur ? [...mep.undo, { spec: JSON.stringify(cur), base: mep.base }] : [];
      mep.mark = '';
      mep.base = base;
      mep.spec = nextMep;
      mep.layoutSig = sig;
      mep.result = null;
      mep.selected = -1;
      mep.selectedPipe = -1;
      clearMepToolModes();
      mep.dirty = true;
      return true;
    }

    let conduitCache = { of: null, rows: [] };
    function solvedConduits() {
      if (conduitCache.of !== mep.result) {
        const rows = mep.result ? MepEngine.conduitLines(mep.result.scene) : [];
        for (const c of rows) {
          const mids = c.points.slice(1).map((b, i) => [(c.points[i][0] + b[0]) / 2, (c.points[i][1] + b[1]) / 2]);
          c.rooms = new Set([...c.points, ...mids].map(p => LayoutEngine.findZoneForPoint(doc.plan, p)?.name).filter(Boolean));
        }
        conduitCache = { of: mep.result, rows };
      }
      return conduitCache.rows;
    }

    /** The plan takes over the pipes that were really laid, so plan, 3D model and quantities are one and the same. */
    function adoptRoutes(out) {
      trackEdits();                                     // an edit still on its way to the undo list goes there first
      const picked = mep.spec.waterPipes?.[mep.selectedPipe];
      mep.spec.waterPipes = MepEngine.routedWaterPipes(doc.plan, mep.spec, out.scene);
      if (picked) mep.selectedPipe = mep.spec.waterPipes.findIndex(p => p === picked || (p.targetId && p.targetId === picked.targetId));
      mep.mark = JSON.stringify(mep.spec);              // a result, not an edit: nothing to undo
      mep.markBase = mep.base;
    }

    /** On the plan every change is followed by a calculation in the background, a moment after the last one. */
    function followEdits() {
      clearTimeout(mep.followTimer);
      if (ui.stage !== 'mep' || mep.view !== '2d' || (!mep.dirty && mep.result) || mep.followFails > 3) return;
      mep.followTimer = setTimeout(() => {
        if (ui.stage !== 'mep' || mep.view !== '2d' || (!mep.dirty && mep.result)) return;
        const busy = state.busy || mep.solving || mep.drawSys || mep.drag || mep.dragPipeVtx || mep.dragRiser || mep.dragEquip || mep.transitioning;
        if (busy) followEdits(); else void solveMep3D(false, { skipPreview: true, background: true });
      }, 900);
    }

    function drawMepLayers() {
      const ceilLayer = $('layout-mep-ceilings');
      const pipeLayer = $('layout-mep-pipes');
      const ptLayer = $('layout-mep-points');
      if (!ceilLayer || !ptLayer) return;
      if (ui.stage !== 'mep' || mep.view !== '2d' || !doc.plan || !mep.spec) {
        ceilLayer.replaceChildren();
        if (pipeLayer) pipeLayer.replaceChildren();
        ptLayer.replaceChildren();
        return;
      }

      // 1. Ceiling zones + elevation tags
      const cFrag = document.createDocumentFragment();
      if (mep.layers.ceilings) {
        const ceilMap = new Map((mep.spec.ceilings || []).map(c => [c.name, c]));
        for (const z of doc.plan.zones) {
          const c = ceilMap.get(z.name);
          if (!c) continue;
          const dim = Boolean(ui.activeRoom) && ui.activeRoom !== z.name;
          const d = 'M ' + z.points.map(p => `${p[0]} ${-p[1]}`).join(' L ') + ' Z';
          cFrag.append(sf('path', {
            d,
            class: `mep-ceiling-poly kind-${c.kind || 'full'}${dim ? ' furn-dimmed' : ''}`,
          }));
          const lbl = c.kind === 'open' || !c.levelM
            ? '原顶'
            : `${MepEngine.CEILING_KINDS[c.kind] || '平顶'} ${Number(c.levelM).toFixed(2)}m`;
          cFrag.append(textAt(lbl, [ctx.nameSpot(z)[0], ctx.nameSpot(z)[1] - ui.fontSize * 1.05], 0.78, `mep-ceil-label${dim ? ' furn-dimmed' : ''}`));
        }
      }
      ceilLayer.replaceChildren(cFrag);

      // 2. Water & Drainage Pipes (Kitchen & Bathroom auto-marked + user-specified custom routes!)
      const rDot = Math.max(66, Math.min(120, ui.fontSize * 0.52));
      const handles = document.createDocumentFragment();       // of the selected pipe: drawn last, no lamp or outlet may cover them
      if (pipeLayer) {
        const wpFrag = document.createDocumentFragment();
        if (mep.layers.water) {
          const pipes = mep.spec.waterPipes || [];
          const usedLabelPts = [];
          pipes.forEach((pipe, idx) => {
            if (!pipe?.points || pipe.points.length < 2) return;
            const isSel = mep.selectedPipe === idx;
            const dim = Boolean(ui.activeRoom) && pipe.room
              && (pipe.rooms ? !pipe.rooms.includes(ui.activeRoom) : pipe.room !== ui.activeRoom && pipe.kind !== 'trunk');
            const cls = [
              'mep-pipe-group',
              `mep-pipe-${pipe.system || 'cold'}`,
              pipe.kind === 'trunk' ? 'mep-pipe-trunk' : '',
              pipe.dn === 'DN110' ? 'mep-pipe-dn110' : '',
              pipe.custom ? 'mep-pipe-custom' : '',
              pipe.auto && !pipe.routed && pipe.system !== 'drain' ? 'mep-pipe-sketch' : '',
              pipe.mount === 'floor' && pipe.system !== 'drain' ? 'mep-on-floor' : '',
              isSel ? 'mep-selected' : '',
              dim ? 'furn-dimmed' : '',
            ].filter(Boolean).join(' ');
            const g = sf('g', { class: cls, 'data-mep-pipe': String(idx) });
            const d = 'M ' + pipe.points.map(p => `${p[0]} ${-p[1]}`).join(' L ');
            g.append(
              sf('path', { d, class: 'mep-pipe-hit' }),
              sf('path', { d, class: 'mep-pipe-line' })
            );

            // Automatic label callout along longest straight segment
            const anchor = MepEngine.pipeLabelAnchor(pipe.points);
            const showLabel = isSel || (Boolean(ui.activeRoom) && pipe.room === ui.activeRoom && (pipe.custom || anchor?.len >= 420));
            if (anchor && showLabel) {
              // Avoid stacking labels directly on top of each other
              let [lx, ly] = anchor.pt;
              for (const prev of usedLabelPts) {
                if (Math.hypot(lx - prev[0], ly - prev[1]) < ui.fontSize * 1.4) {
                  ly -= Math.round(ui.fontSize * 1.05);
                }
              }
              usedLabelPts.push([lx, ly]);
              const mountTag = pipe.mount === 'floor' ? '地' : pipe.mount === 'wall' ? '墙' : '顶';
              const rawLbl = pipe.label || `${pipe.room || ''}·${pipe.dn || ''}`;
              const tagStr = isSel
                ? `${pipe.custom ? '★ ' : ''}${rawLbl} (${MepEngine.pipeLengthM(pipe.points)}m·${mountTag})`
                : (pipe.custom ? `★ ${rawLbl}` : rawLbl);
              const fSz = Math.round(ui.fontSize * (isSel ? 0.56 : 0.46));
              const pillW = Math.max(fSz * 4.2, tagStr.length * fSz * 0.72 + fSz * 0.9);
              const pillH = Math.round(fSz * 1.48);
              g.append(
                sf('rect', {
                  class: 'mep-pipe-pill',
                  x: lx - pillW / 2,
                  y: -ly - pillH / 2,
                  width: pillW,
                  height: pillH,
                  rx: Math.round(pillH * 0.35),
                }),
                sf('text', {
                  class: 'mep-pipe-tag',
                  x: lx,
                  y: -ly,
                  'font-size': fSz,
                }, tagStr)
              );
            }

            // When selected: show draggable corner handles + midpoint `+` bend handles (a run in the floor screed is laid out by the solver)
            if (isSel && !pipe.fixed) {
              const hR = Math.max(55, rDot * 0.72);
              pipe.points.forEach((pt, vi) => {
                handles.append(sf('circle', {
                  class: 'mep-pipe-handle',
                  cx: pt[0],
                  cy: -pt[1],
                  r: hR,
                  'data-mep-pipe-vtx': `${idx}:${vi}`,
                }));
              });
              for (let si = 0; si < pipe.points.length - 1; si++) {
                const a = pipe.points[si], b = pipe.points[si + 1];
                if (Math.hypot(b[0] - a[0], b[1] - a[1]) < 320) continue;
                const mx = Math.round((a[0] + b[0]) * 0.5), my = Math.round((a[1] + b[1]) * 0.5);
                handles.append(sf('circle', {
                  class: 'mep-pipe-mid-handle',
                  cx: mx,
                  cy: -my,
                  r: Math.round(hR * 0.75),
                  'data-mep-pipe-mid': `${idx}:${si}`,
                }));
              }
            }
            wpFrag.append(g);
          });

          // Live preview while drawing a custom water pipe
          if (mep.drawSys && (mep.drawPts.length || mep.drawCursor)) {
            const previewPts = mep.drawCursor ? [...mep.drawPts, mep.drawCursor.pt] : [...mep.drawPts];
            const color = MepEngine.SYSTEM_META[mep.drawSys]?.color || 'var(--cold)';
            if (previewPts.length >= 2) {
              const d = 'M ' + previewPts.map(p => `${p[0]} ${-p[1]}`).join(' L ');
              wpFrag.append(sf('path', { d, class: 'mep-pipe-draft', stroke: color }));
            }
            for (const pt of mep.drawPts) {
              wpFrag.append(sf('circle', { cx: pt[0], cy: -pt[1], r: Math.round(rDot * 0.65), fill: 'var(--sheet)', stroke: color, 'stroke-width': 2, 'vector-effect': 'non-scaling-stroke' }));
            }
            if (mep.drawCursor?.pt) {
              wpFrag.append(sf('circle', { cx: mep.drawCursor.pt[0], cy: -mep.drawCursor.pt[1], r: Math.round(rDot * 0.75), fill: color, 'fill-opacity': 0.55, stroke: 'var(--sheet)', 'stroke-width': 1.5, 'vector-effect': 'non-scaling-stroke' }));
              if (mep.drawCursor.snapLabel) {
                wpFrag.append(textAt(mep.drawCursor.snapLabel, [mep.drawCursor.pt[0], mep.drawCursor.pt[1] + rDot * 1.5], 0.50, 'mep-pt-tag'));
              }
            }
          }
        }
        // Conduits exactly as calculated; until then only which switch controls which light
        const conduits = mep.dirty ? [] : solvedConduits();
        for (const c of conduits) {
          if (c.system === 'lighting' ? !mep.layers.light : !mep.layers.elec) continue;
          const dim = Boolean(ui.activeRoom) && !c.rooms.has(ui.activeRoom);
          wpFrag.prepend(sf('path', {
            d: 'M ' + c.points.map(p => `${p[0]} ${-p[1]}`).join(' L '),
            class: `mep-conduit mep-conduit-${c.system}${c.floor ? ' mep-on-floor' : ''}${dim ? ' furn-dimmed' : ''}`,
          }));
        }
        if (mep.layers.light && !conduits.some(c => c.system === 'lighting')) {
          // Architectural 2D switch -> light control arcs (开关控制连线) per room
          const byRoom = new Map();
          (mep.spec.terminals || []).forEach((t, ti) => {
            if (!t || t.system !== 'lighting' || t.role !== 'outlet' || !pointOK(t.p)) return;
            const rm = t.room || '_';
            if (!byRoom.has(rm)) byRoom.set(rm, { switches: [], lights: [] });
            if (t.device_type === 'switch') byRoom.get(rm).switches.push({ t, ti });
            else byRoom.get(rm).lights.push({ t, ti });
          });
          for (const [rm, group] of byRoom.entries()) {
            if (!group.switches.length || !group.lights.length) continue;
            const dim = Boolean(ui.activeRoom) && ui.activeRoom !== rm;
            group.lights.forEach((lt, li) => {
              // Pair each light with the nearest switch in the same room
              let bestSw = group.switches[0], bestD = Infinity;
              for (const sw of group.switches) {
                const d = Math.hypot(lt.t.p[0] - sw.t.p[0], lt.t.p[1] - sw.t.p[1]);
                if (d < bestD) { bestD = d; bestSw = sw; }
              }
              const x1 = bestSw.t.p[0], y1 = -bestSw.t.p[1];
              const x2 = lt.t.p[0], y2 = -lt.t.p[1];
              const dx = x2 - x1, dy = y2 - y1;
              const len = Math.hypot(dx, dy);
              if (len < 60) return;
              const bend = Math.max(160, Math.min(520, len * 0.16)) * (li % 2 === 0 ? 1 : -1);
              const cx = Math.round((x1 + x2) * 0.5 - (dy / len) * bend);
              const cy = Math.round((y1 + y2) * 0.5 + (dx / len) * bend);
              const isActive = mep.selected === bestSw.ti || mep.selected === lt.ti;
              wpFrag.append(sf('path', {
                d: `M ${x1} ${y1} Q ${cx} ${cy} ${x2} ${y2}`,
                class: `mep-light-wire${isActive ? ' active' : ''}${dim ? ' furn-dimmed' : ''}`,
              }));
            });
          }
        }
        pipeLayer.replaceChildren(wpFrag);
      }

      // 3. Equipment, Drainage Risers & MEP Terminals
      const pFrag = document.createDocumentFragment();

      for (const eq of mep.spec.equipment || []) {
        const sys = eq.system || 'power';
        if ((sys === 'cold' || sys === 'hot') && !mep.layers.water) continue;
        if ((sys === 'power' || sys === 'data') && !mep.layers.elec) continue;
        const dim = Boolean(ui.activeRoom) && eq.room && eq.room !== ui.activeRoom;
        const attrs = { class: `mep-equip${dim ? ' furn-dimmed' : ''}` };
        if (eq.id === 'WH-01') attrs['data-mep-equip'] = eq.id;
        const g = sf('g', attrs);
        const w = Math.max(220, rDot * 2.5), h = Math.max(150, rDot * 1.65);
        g.append(
          sf('rect', { x: eq.p[0] - w / 2, y: -eq.p[1] - h / 2, width: w, height: h, rx: 22 }),
          textAt(eq.name, [eq.p[0], eq.p[1]], 0.52, 'mep-pt-tag')
        );
        pFrag.append(g);
      }

      if (mep.layers.water) {
        (mep.spec.drainRisers || []).forEach((r, idx) => {
          const dim = Boolean(ui.activeRoom) && r.room && r.room !== ui.activeRoom;
          const g = sf('g', { class: `mep-riser${dim ? ' furn-dimmed' : ''}`, 'data-mep-riser': String(idx) });
          const rr = Math.round(rDot * 1.15);
          g.append(
            sf('circle', { class: 'mep-riser-outer', cx: r.p[0], cy: -r.p[1], r: rr }),
            sf('circle', { class: 'mep-riser-inner', cx: r.p[0], cy: -r.p[1], r: Math.round(rr * 0.44) }),
            textAt(`立管 ${r.dn || ''}`, [r.p[0], r.p[1] + rr * 1.5], 0.48, 'mep-pt-tag')
          );
          pFrag.append(g);
        });
      }

      const SHORT_TAG = {
        cold: '冷',
        hot: '热',
        power: '插',
        data: '网线',
        lighting: '灯',
        switch: '开',
      };
      const showDetailedTags = Boolean(ui.activeRoom);
      (mep.spec.terminals || []).forEach((t, idx) => {
        const sys = t.system;
        if ((sys === 'cold' || sys === 'hot') && !mep.layers.water) return;
        if ((sys === 'power' || sys === 'data') && !mep.layers.elec) return;
        if (sys === 'lighting' && !mep.layers.light) return;
        const isSwitch = sys === 'lighting' && t.device_type === 'switch';
        const clsKey = isSwitch ? 'switch' : sys;
        const dim = Boolean(ui.activeRoom) && t.room && t.room !== ui.activeRoom;
        const isSel = mep.selected === idx;
        const g = sf('g', {
          class: `mep-sys-${clsKey}${isSel ? ' mep-selected' : ''}${dim ? ' furn-dimmed' : ''}`,
          'data-mep': String(idx),
        });
        const x = t.p[0], y = -t.p[1];
        if (t.role === 'source') {
          g.append(sf('rect', { class: 'mep-dot', x: x - rDot, y: y - rDot, width: rDot * 2, height: rDot * 2, rx: 18 }));
        } else if (isSwitch) {
          g.append(sf('rect', { class: 'mep-dot', x: x - rDot * 0.85, y: y - rDot * 0.85, width: rDot * 1.7, height: rDot * 1.7, rx: 12 }));
        } else {
          g.append(sf('circle', { class: 'mep-dot', cx: x, cy: y, r: rDot }));
        }
        const tagText = isSel
          ? `${t.use} (${t.p[2]}mm)`
          : t.role === 'source'
            ? (t.shortTag || (sys === 'cold' ? '总水' : sys === 'hot' ? '热源' : t.asset))
            : (showDetailedTags || sys === 'data')
              ? (t.shortTag || SHORT_TAG[clsKey] || t.id)
              : (SHORT_TAG[clsKey] || t.id);
        // whole-house view: colour says what it is; names appear inside a room, for the boxes, and on the selected point
        if (isSel || showDetailedTags && !dim || t.role === 'source') g.append(textAt(tagText, [t.p[0], t.p[1] + rDot * 1.48], isSel ? 0.56 : 0.46, 'mep-pt-tag'));
        g.append(sf('title', {}, `${t.use}（高 ${t.p[2]} mm）`));
        pFrag.append(g);
      });

      // Places that must be changed, numbered like the list on the right
      const originMm = mep.result?.scene?.provenance?.origin_mm;
      if (!mep.dirty && mep.result?.report && Array.isArray(originMm) && originMm.length >= 2) {
        issueRows().filter(iss => iss.level === 'fix').forEach((iss, i) => {
          if (!Array.isArray(iss.p) || iss.p.length < 2) return;
          const ix = Math.round(originMm[0] + iss.p[0] * 1000), iy = Math.round(originMm[1] + iss.p[1] * 1000);
          const g = sf('g', { class: 'mep-2d-issue-pin' });
          g.append(sf('circle', { cx: ix, cy: -iy, r: Math.round(rDot * 1.05) }), textAt(String(i + 1), [ix, iy], 0.62, 'mep-pt-tag'));
          g.append(sf('title', {}, `${iss.room}：${iss.text}`));
          pFrag.append(g);
        });
      }
      if (!mep.dirty && mep.shownPlace) {
        pFrag.append(sf('circle', { class: 'mep-shown-place', cx: mep.shownPlace[0], cy: -mep.shownPlace[1], r: Math.round(rDot * 2.6) }));
      }
      pFrag.append(handles);
      ptLayer.replaceChildren(pFrag);
    }

    let issueCache = { of: null, rows: [] };
    function issueRows() {
      if (issueCache.of !== mep.result) issueCache = { of: mep.result, rows: mep.result ? MepIssues.describe(mep.result.report, mep.result.scene) : [] };
      return issueCache.rows;
    }

    function renderMepControls() {
      if (!doc.plan || !mep.spec) return;
      const zone = activeZone();
      const sum = MepEngine.summarize(mep.spec);
      const canvas = $('layout-canvas');
      if (canvas && ui.stage === 'mep' && mep.view === '2d') {
        if (mep.drawSys) canvas.dataset.mepTool = 'draw';
        else if (mep.waterPick || mep.quickKey) canvas.dataset.mepTool = 'pick';
        else delete canvas.dataset.mepTool;
      } else if (canvas) {
        delete canvas.dataset.mepTool;
      }

      if (zone) {
        $('mep-active-title').textContent = zone.name;
        const rCount = (mep.spec.terminals || []).filter(t => t.room === zone.name && t.role === 'outlet').length;
        const pCount = (mep.spec.waterPipes || []).filter(p => p.room === zone.name).length;
        $('mep-active-meta').textContent = `${zone.area.toFixed(1)}㎡${ui.phase === 'mep' ? ` · ${rCount} 点位${pCount ? ` · ${pCount} 根水管` : ''}` : ''}`;
        $('mep-global-heights').hidden = true;
        $('mep-room-ceiling').hidden = true;                                  // done on the section itself, see finish-stage.js
        const c = (mep.spec.ceilings || []).find(row => row.name === zone.name);
        if (c) {
          $('mep-ceil-kind').value = c.kind || 'full';
          const lvlEl = $('mep-ceil-level');
          lvlEl.disabled = c.kind === 'open' || state.busy || mep.solving && !mep.background;
          if (lvlEl !== document.activeElement) {
            lvlEl.value = c.levelM != null ? Number(c.levelM).toFixed(2) : '';
          }
        }
      } else {
        $('mep-active-title').textContent = ui.phase === 'ceiling' ? '全屋吊顶' : '全屋水电';
        const pipeTotal = (sum.pipes?.cold || 0) + (sum.pipes?.hot || 0) + (sum.pipes?.drain || 0);
        $('mep-active-meta').textContent = ui.phase === 'ceiling' ? '' : `水 ${sum.bySystem.cold + sum.bySystem.hot} · 电/网 ${sum.bySystem.power + sum.bySystem.data} · 水管 ${pipeTotal}`;
        $('mep-global-heights').hidden = ui.phase === 'model';
        $('mep-room-ceiling').hidden = true;
        if ($('mep-slab-h') !== document.activeElement) $('mep-slab-h').value = MepEngine.slabOf(mep.spec).toFixed(2);
        if ($('mep-bath-drop') !== document.activeElement) $('mep-bath-drop').value = MepEngine.numOr(mep.spec.bathDropM, 0.25).toFixed(2);
      }

      $('mep-active-card').hidden = ui.phase !== 'mep';
      $('mep-bath-drop').closest('label').hidden = ui.phase === 'ceiling';
      $('mep-card-actions').hidden = ui.phase !== 'mep';

      // Water pipe specification controls
      const waterSec = $('mep-water-section');
      if (waterSec) {
        waterSec.hidden = mep.view !== '2d';
        if ($('mep-water-mode') && $('mep-water-mode') !== document.activeElement) {
          $('mep-water-mode').value = mep.spec.waterRouteMode || 'ceiling';
        }
        if ($('mep-pick-inlet')) $('mep-pick-inlet').setAttribute('aria-pressed', String(mep.waterPick === 'inlet'));
        if ($('mep-pick-heater')) $('mep-pick-heater').setAttribute('aria-pressed', String(mep.waterPick === 'heater'));
        if ($('mep-pick-riser')) $('mep-pick-riser').setAttribute('aria-pressed', String(mep.waterPick === 'riser'));
        if ($('mep-draw-cold')) $('mep-draw-cold').setAttribute('aria-pressed', String(mep.drawSys === 'cold'));
        if ($('mep-draw-hot')) $('mep-draw-hot').setAttribute('aria-pressed', String(mep.drawSys === 'hot'));
        if ($('mep-draw-drain')) $('mep-draw-drain').setAttribute('aria-pressed', String(mep.drawSys === 'drain'));
        if ($('mep-draw-bar')) $('mep-draw-bar').hidden = !mep.drawSys;
        const hasCustomPipes = (mep.spec.waterPipes || []).some(p => p.custom);
        if ($('mep-reset-water')) $('mep-reset-water').hidden = !hasCustomPipes;
      }

      // Quick-add MEP point chips
      const chipsBox = $('mep-quick-chips');
      if (chipsBox) {
        chipsBox.replaceChildren(...MepEngine.QUICK_POINTS.filter(p => p.system !== 'lighting').map(p => {
          const btn = node('button', p.label, 'quick-chip');
          btn.type = 'button';
          btn.setAttribute('aria-pressed', String(mep.quickKey === p.key));
          btn.addEventListener('click', () => {
            const nextKey = mep.quickKey === p.key ? '' : p.key;
            clearMepToolModes();
            mep.quickKey = nextKey;
            mep.selected = -1;
            mep.selectedPipe = -1;
            mep.view = '2d';
            sync();
            if (mep.quickKey) status(`已选择「${p.label}」，在图上点选即可放置（墙面点位自动贴墙）。`);
          });
          return btn;
        }));
      }
      const plumbing = ui.phase === 'mep' && mep.view === '2d';
      $('mep-quick-section').hidden = $('mep-water-box').hidden = !plumbing;

      // Selected MEP terminal floating toolbar
      const selT = mep.selected >= 0 ? mep.spec.terminals?.[mep.selected] : null;
      const tb = $('mep-toolbar');
      if (tb) {
        tb.hidden = !(ui.stage === 'mep' && mep.view === '2d' && selT);
        if (selT) {
          $('mep-toolbar-label').textContent = `${selT.id} · ${selT.use}`;
          if ($('mep-sel-z') !== document.activeElement) $('mep-sel-z').value = Math.round(selT.p[2]);
          if ($('mep-sel-use') && $('mep-sel-use') !== document.activeElement) $('mep-sel-use').value = selT.use || '';
          $('mep-remove').hidden = selT.role === 'source';
        }
      }

      // Selected water/drain pipe floating toolbar
      const selP = mep.selectedPipe >= 0 ? mep.spec.waterPipes?.[mep.selectedPipe] : null;
      const ptb = $('mep-pipe-toolbar');
      if (ptb) {
        ptb.hidden = !(ui.stage === 'mep' && mep.view === '2d' && selP);
        if (selP) {
          const sysLabel = MepEngine.SYSTEM_META[selP.system]?.label || '水管';
          $('mep-pipe-label').textContent = `${selP.custom ? '★ 指定' : '自动'}${sysLabel} · ${MepEngine.pipeLengthM(selP.points)}m`;
          if ($('mep-pipe-dn') && $('mep-pipe-dn') !== document.activeElement) $('mep-pipe-dn').value = selP.dn || 'DN20';
          if ($('mep-pipe-mount') && $('mep-pipe-mount') !== document.activeElement) $('mep-pipe-mount').value = selP.mount || 'ceiling';
          if ($('mep-pipe-z') && $('mep-pipe-z') !== document.activeElement) $('mep-pipe-z').value = Math.round(selP.z ?? 2500);
          if ($('mep-pipe-text') && $('mep-pipe-text') !== document.activeElement) $('mep-pipe-text').value = selP.label || '';
          // a run to one outlet gets its level from the calculation, which keeps it clear of the others
          for (const key of ['mep-pipe-mount', 'mep-pipe-z']) {
            if (!$(key)) continue;
            $(key).disabled = Boolean(selP.targetId);
            $(key).title = selP.targetId ? '高度由系统计算，自动避开其他管线' : '';
          }
          if ($('mep-pipe-remove')) {
            $('mep-pipe-remove').hidden = !selP.custom && selP.system !== 'drain';
            $('mep-pipe-remove').textContent = selP.custom ? (selP.targetId ? '恢复自动走向' : '删除') : '隐藏';
          }
        }
      }

      // 3D Solve primary CTA & unified native 3-tab Coordination Inspector
      const solveBtn = $('mep-solve-btn');
      if (solveBtn) {
        solveBtn.disabled = state.busy || mep.solving;
        solveBtn.textContent = mep.solving
          ? '正在计算管线走向…'
          : '重新计算管线';
        solveBtn.hidden = ui.phase === 'ceiling' || Boolean(mep.result) && !mep.dirty && !mep.solving;
      }

      const sumCard = $('mep-3d-summary');
      if (sumCard) {
        sumCard.hidden = !mep.result || ui.phase === 'ceiling' || ui.phase === 'model' && mep.style3d === 'interior';
        if (mep.result?.summary) {
          const s = mep.result.summary;
          const n = MepIssues.count(issueRows());
          $('mep-3d-status').textContent = mep.solving ? '正在更新管线…' : mep.dirty ? '有改动，待重新计算' : n.fix ? `${n.fix} 处要处理` : '管线已排通';
          const metrics = [
            ['全部管线', `${s.pipes} 条`],
            ['中心线总长', `${s.totalMeters} m`],
            ['支吊架/管卡', `${s.supports} 个`],
            ['要处理 / 要核对', `${n.fix} / ${n.check}`],
          ];
          $('mep-3d-metrics').replaceChildren(...metrics.map(([k, v]) => {
            const d = node('div', null, 'mep-metric');
            d.append(node('span', k), node('strong', v));
            return d;
          }));
          renderMep3DPanels();
        }
      }
      const legend = $('mep-plan-legend');
      if (legend) {
        legend.hidden = mep.view !== '2d' || ui.phase !== 'mep';
        legend.textContent = mep.solving || mep.dirty || !mep.result ? '正在按最新的点位计算管线，算完图上就是实际走向。'
          : '图上就是计算出来的实际走向，和三维一致：实线走吊顶或墙内，虚线走地面。';
      }
      followEdits();
    }

    function syncMep3DStyleButtons() {
      for (const id of ['mep3d-explode', 'mep3d-next-issue', 'mep3d-isolate']) $(id).hidden = mep.style3d === 'interior';
      if ($('mep3d-style-interior')) $('mep3d-style-interior').setAttribute('aria-pressed', String(mep.style3d === 'interior'));
      if ($('mep3d-style-mep')) $('mep3d-style-mep').setAttribute('aria-pressed', String(mep.style3d === 'mep'));
      if ($('mep3d-night')) $('mep3d-night').setAttribute('aria-pressed', String(mep.style3d === 'interior' && mep.night3d));
      if ($('mep3d-walk')) {
        $('mep3d-walk').setAttribute('aria-pressed', String(mep.walk3d));
        $('mep3d-walk').textContent = mep.walk3d ? '退出漫游' : '漫游';
      }
    }

    function ensureMep3DMounted() {
      if (!window.Mep3D || !$('mep-3d-canvas')) return false;
      window.Mep3D.mount($('mep-3d-canvas'), $('mep-3d-labels'), {
        onSelect: detail => {
          mep.selected3d = detail;
          if (detail) mep.tab3d = 'inspect';
          else mep.isolated3d = false;
          if ($('mep3d-isolate')) $('mep3d-isolate').setAttribute('aria-pressed', String(mep.isolated3d));
          renderMep3DPanels();
        },
        onIssueFocus: iss => {
          mep.tab3d = 'issues';
          renderMep3DPanels();
          if (iss) status(`已定位：${iss.room ? `${iss.room}，` : ''}${iss.text}。`);
        },
        onStyleChange: st => {
          mep.style3d = st;
          if (st === 'mep') mep.night3d = false;
          const wh = st === 'interior' ? 2.65 : 0.95;
          if ($('mep3d-wall-h')) $('mep3d-wall-h').value = String(wh);
          if ($('mep3d-wall-val')) $('mep3d-wall-val').textContent = `${wh.toFixed(2)}m`;
          window.Mep3D?.setDisplayOptions({ wallHeight: wh });
          syncMep3DStyleButtons();
        },
        onWalkChange: w => {
          mep.walk3d = Boolean(w);
          if (mep.walk3d) mep.style3d = 'interior';
          syncMep3DStyleButtons();
          if (mep.walk3d) status('拖动环视，点地面走过去，点门开关；也可以按 W A S D 走，Esc 回到全屋。');
          sync();
        },
        onEye: ctx.onEye,
        onMiss: () => status('这里站不了人，请点房间里的地面。'),
      });
      syncMep3DStyleButtons();
      return true;
    }

    function abortBackgroundSolve() {
      clearTimeout(mep.followTimer);
      if (mep.solveAbort) {
        try { mep.solveAbort.abort(); } catch {}
        mep.solveAbort = null;
        mep.dirty = true;
        mep.solving = false;
        if (mep.progTimer) { clearInterval(mep.progTimer); mep.progTimer = 0; }
        setMepProgress(false);
      }
    }

    async function enterMep3DWithRise(camSnap = null, { autoSolve = true } = {}) {
      if (!doc.plan || !mep.spec) return;
      const vp = $('mep-3d-viewport');
      mep.view = '3d';
      mep.transitioning = true;
      if (vp) vp.classList.remove('visible');
      sync();

      if (!ensureMep3DMounted()) {
        mep.transitioning = false;
        if (vp) vp.classList.add('visible');
        sync();
        return;
      }

      const wantWallH = mep.style3d === 'interior' ? 2.65 : 0.95;
      if ($('mep3d-wall-h')) $('mep3d-wall-h').value = String(wantWallH);
      if ($('mep3d-wall-val')) $('mep3d-wall-val').textContent = `${wantWallH.toFixed(2)}m`;
      window.Mep3D.setDisplayOptions({ style: mep.style3d, night: mep.night3d, wallHeight: wantWallH });
      window.Mep3D.setLayerMask(mep.layers);
      window.Mep3D.setActive(true);

      let sceneData = (!mep.dirty && mep.result?.scene) ? mep.result : null;
      if (!sceneData) {
        try {
          const resp = await fetch('/api/mep-preview', {
            method: 'POST',
            headers: requestHeaders({ 'Content-Type': 'application/json' }),
            body: JSON.stringify({
              name: basename(),
              features: wallFeatures(),
              layoutSpec: inputSpec(),
              mepSpec: mep.spec,
            }),
          });
          if (resp.ok) sceneData = await resp.json();
        } catch {}
      }

      // Abort if user navigated away during the ~4ms preview fetch
      if (ui.stage !== 'mep' || mep.view !== '3d') {
        mep.transitioning = false;
        sync();
        return;
      }

      if (sceneData?.scene) {
        window.Mep3D.setFinishes(ctx.finishes());
        reveal();
        window.Mep3D.loadData(sceneData, { resetCamera: true });
        window.Mep3D.setLayerMask(mep.layers);
        window.Mep3D.playRiseTransition(camSnap, () => {
          mep.transitioning = false;
          sync();
        });
        requestAnimationFrame(() => {
          if (ui.stage === 'mep' && mep.view === '3d') vp?.classList.add('visible');
        });
      } else {
        mep.transitioning = false;
        vp?.classList.add('visible');
        sync();
      }

      if (autoSolve && (!mep.result || mep.dirty) && !mep.solving) {
        solveMep3D(true, { skipPreview: true });
      }
    }

    /** The home is shown for the first time here: its name, then the walls rise. */
    function reveal() {
      const el = $('reveal');
      $('reveal-name').textContent = basename();
      el.hidden = false;
      el.classList.remove('is-on');
      void el.offsetWidth;
      el.classList.add('is-on');
      setTimeout(() => { el.hidden = true; }, 2600);
    }

    function leaveMep3DWithFlatten(onDone) {
      const vp = $('mep-3d-viewport');
      if (ui.stage === 'mep' && mep.view === '3d' && window.Mep3D && !mep.transitioning) {
        mep.transitioning = true;
        sync();
        window.Mep3D.playFlattenTransition(camera.cam ? { ...camera.cam } : null, () => {
          vp?.classList.remove('visible');
          setTimeout(() => {
            mep.transitioning = false;
            onDone?.();
          }, 280);
        });
        return;
      }
      vp?.classList.remove('visible');
      mep.transitioning = false;
      onDone?.();
    }

    function jumpTo2DTerminal(terminalId) {
      if (!terminalId || !mep.spec?.terminals) return;
      const idx = mep.spec.terminals.findIndex(t => t.id === terminalId);
      if (idx < 0) return;
      const term = mep.spec.terminals[idx];
      leaveMep3DWithFlatten(() => {
        mep.view = '2d';
        ui.phase = term.system === 'lighting' ? 'ceiling' : 'mep';
        Object.assign(mep.layers, ui.phase === 'ceiling' ? { ceilings: true, light: true, water: false, elec: false } : { ceilings: false, light: false, water: true, elec: true });
        mep.selected = idx;
        mep.selectedPipe = -1;
        mep.shownPlace = null;
        if (term.room) ui.activeRoom = term.room;
        sync();
        requestAnimationFrame(() => ui.activeRoom ? focusRoom(activeZone(), false) : fitAll(false));
        status(`已回到 2D 并选中「${term.use}」（标高 ${term.p[2]}mm），可直接拖拽微调。`);
      });
    }

    function quantityButton(key, name, detail, length, fraction) {
      const li = node('li');
      const btn = node('button', null, 'quantity-route');
      btn.type = 'button';
      btn.dataset.route = key;
      btn.style.setProperty('--share', Math.round(fraction * 100) + '%');
      btn.setAttribute('aria-pressed', String(mep.view === '3d' && window.Mep3D?.highlightedQuantity() === key));
      btn.title = '点击在三维图中标出走向，再点一次取消';
      btn.append(node('span', name), node('strong', length.toFixed(1) + ' m'), node('small', detail));
      btn.addEventListener('click', async () => {
        if (mep.dirty || mep.solving || mep.transitioning) {
          status('请等管线更新完成，再查看走向。'); return;
        }
        const result = mep.result;
        if (mep.view !== '3d') {
          await ProductionWorkflow.goToStage('model');
          if (ui.phase === 'model') $('mep3d-style-mep').click();
        }
        if (ui.stage !== 'mep' || mep.view !== '3d' || mep.dirty || result !== mep.result) return;
        const viewer = window.Mep3D;
        if (!viewer) { status('三维视图尚未就绪。', true); return; }
        const reset = viewer.highlightedQuantity() === key;
        const count = viewer.highlightQuantity(key);
        mep.selected3d = null;
        mep.isolated3d = false;
        $('mep3d-isolate').setAttribute('aria-pressed', 'false');
        for (const option of document.querySelectorAll('.quantity-route')) {
          option.setAttribute('aria-pressed', String(option.dataset.route === viewer.highlightedQuantity()));
        }
        status(reset ? '已取消高亮。' : count ? `已用金色标出「${name}」的 ${count} 条管线，再点一次取消。` : '没有可显示的管线。');
      });
      li.append(btn);
      return li;
    }

    function renderMep3DPanels() {
      if (!mep.result?.summary) return;
      const s = mep.result.summary;
      const issues = issueRows();

      // Tab buttons & panes
      for (const key of ['inspect', 'qty', 'issues']) {
        const btn = $(`mep3d-tab-${key}`);
        const pane = $(`mep3d-pane-${key}`);
        if (btn) btn.setAttribute('aria-pressed', String(mep.tab3d === key));
        if (pane) pane.hidden = mep.tab3d !== key;
      }
      const totals = MepIssues.count(issues);
      if ($('mep3d-issues-badge')) $('mep3d-issues-badge').textContent = String(totals.fix + totals.check);

      // 1. Inspector pane (selected 3D pipe / terminal / device / equipment / beam)
      const detailBox = $('mep3d-detail');
      const jumpBtn = $('mep3d-jump-2d');
      if (detailBox) {
        if (!mep.selected3d) {
          detailBox.replaceChildren(node('p', '在三维画布点击任意管线、插座、网口、灯具、设备或梁柱，即可查看外径、保温、标高与规范依据。', 'muted'));
          if (jumpBtn) jumpBtn.hidden = true;
        } else {
          const d = mep.selected3d;
          const head = node('div', null, 'mep3d-detail-head');
          const dot = node('span', null, 'mep3d-detail-dot');
          dot.style.background = d.color || 'var(--soft)';
          head.append(dot, node('span', d.title || d.id));
          const pill = node('span', d.status || '三维构件', 'mep3d-detail-pill');
          const rowsEl = node('div', null, 'mep3d-detail-rows');
          for (const [k, v] of d.rows || []) {
            const row = node('div', null, 'mep3d-detail-row');
            row.append(node('span', k), node('strong', v));
            rowsEl.append(row);
          }
          const kids = [head, pill, rowsEl];
          if (d.basis) kids.push(node('p', d.basis, 'mep3d-detail-basis'));
          detailBox.replaceChildren(...kids);
          if (jumpBtn) {
            const canJump = Boolean(d.terminalId && (mep.spec?.terminals || []).some(t => t.id === d.terminalId));
            jumpBtn.hidden = !canJump;
            jumpBtn.dataset.terminalId = d.terminalId || '';
          }
        }
      }

      // 2. Quantities pane (same-source pipe lengths + wire lengths)
      const qtyBox = $('mep-3d-quantities');
      if (qtyBox) {
        const toS = window.Mep3D ? window.Mep3D.toSimp : (x => x);
        const groups = s.quantities || [];
        const longest = Math.max(1, ...groups.map(q => q.centerline_m));
        const qtyRows = groups.map(q => quantityButton('system:' + q.system, toS(q.name),
          `${q.pipe_count} 条管 · ${q.support_count} 个管卡`, q.centerline_m, q.centerline_m / longest));
        if (s.unrouted?.length) {
          const li = node('li');
          const btn = node('button', `${s.unrouted.length} 个点位未排通，去核查 →`, 'button tool');
          btn.type = 'button';
          btn.onclick = () => $('mep3d-tab-issues').click();
          li.append(btn);
          qtyRows.push(li);
        }
        qtyBox.replaceChildren(...qtyRows);
      }
      const wireBox = $('mep-3d-wires');
      if (wireBox) {
        const wires = s.wireQuantities || [];
        const longest = Math.max(1, ...wires.map(w => w.wire_m));
        const wRows = wires.map(w => quantityButton('wire:' + w.asset, w.label || w.asset,
          `${w.asset} · ${w.conductors} 根导线 · 管长 ${w.conduit_m.toFixed(1)} m`, w.wire_m, w.wire_m / longest));
        wireBox.replaceChildren(...wRows);
      }

      // 3. What to change or check: click a row to see the place
      const issBox = $('mep-3d-issue-list');
      if (issBox) {
        const groups = [['fix', '要处理'], ['check', '要核对'], ['tip', '提示（正常做法，看一眼即可）']];
        const out = [];
        let no = 0;
        for (const [level, title] of groups) {
          const rows = issues.filter(iss => iss.level === level);
          if (!rows.length) continue;
          out.push(node('li', `${title} ${rows.length}`, `mep3d-issue-title ${level}`));
          for (const iss of rows) {
            const li = node('li', null, `mep3d-issue-item ${level}`);
            li.append(node('strong', `${level === 'fix' ? `${++no}. ` : ''}${iss.room ? `${iss.room}：` : ''}${iss.text}`), node('small', iss.advice));
            li.tabIndex = 0;
            const show = () => {
              if (iss.terminalId && mep.view === '2d') { jumpTo2DTerminal(iss.terminalId); return; }
              if (mep.view === '3d') window.Mep3D?.focusIssue({ ...iss, title: iss.text });
              else focusOnPlan(iss.p);
            };
            li.addEventListener('click', show);
            li.addEventListener('keydown', e => { if (e.key === 'Enter') show(); });
            out.push(li);
          }
        }
        issBox.replaceChildren(...(out.length ? out : [node('li', '✓ 没有碰撞，也没有需要核对的地方。', 'live-issue ok')]));
      }
    }

    /** Move the 2D plan to a place given in the 3D model's metres. */
    function focusOnPlan(p) {
      const origin = mep.result?.scene?.provenance?.origin_mm;
      if (!Array.isArray(origin) || !Array.isArray(p)) return;
      mep.shownPlace = [Math.round(origin[0] + p[0] * 1000), Math.round(origin[1] + p[1] * 1000)];     // may lie inside a wall
      mep.selected = mep.selectedPipe = -1;
      drawMepLayers();
      focusPlace(mep.shownPlace);
    }

    function setMepProgress(visible, pct = 0, label = '') {
      const box = $('mep-3d-progress');
      if (!box) return;
      box.hidden = !visible;
      if (visible) {
        if ($('mep-3d-prog-text') && label) $('mep-3d-prog-text').textContent = label;
        if ($('mep-3d-prog-fill')) $('mep-3d-prog-fill').style.width = `${Math.max(6, Math.min(100, pct))}%`;
      }
    }

    async function solveMep3D(open3d = true, opts = {}) {
      if (!doc.plan || !mep.spec || mep.solving) return;
      const skipPreview = Boolean(opts.skipPreview), background = Boolean(opts.background);
      mep.solving = true;
      mep.background = background;
      const again = Boolean(mep.result);
      mep.dirty = false;             // the payload below is the current plan; an edit made while solving sets it again
      let solved = false;
      if (!background) {                                // in the background the user keeps the tool and what is selected
        clearMepToolModes();
        mep.selected = -1;
        mep.selectedPipe = -1;
      }
      mep.selected3d = null;
      if (open3d) mep.view = '3d';
      sync();

      const ctrl = new AbortController();
      mep.solveAbort = ctrl;
      const spec = mep.spec, revision = doc.modelRev;
      const stale = () => ctrl.signal.aborted || mep.solveAbort !== ctrl || mep.dirty ||
        spec !== mep.spec || revision !== doc.modelRev || mep.dragPipeVtx || mep.drag || mep.dragRiser || mep.dragEquip;
      try {
        const payloadBody = JSON.stringify({
          name: basename(),
          features: wallFeatures(),
          layoutSpec: inputSpec(),
          mepSpec: mep.spec,
        });

        // Step 1: Immediately show live rotatable 3D architectural + terminal preview (< 30ms!)
        if (!skipPreview && ensureMep3DMounted()) {
          window.Mep3D.setActive(mep.view === '3d');
          window.Mep3D.setLayerMask(mep.layers);
          try {
            const prevResp = await fetch('/api/mep-preview', {
              method: 'POST',
              headers: requestHeaders({ 'Content-Type': 'application/json' }),
              body: payloadBody, signal: ctrl.signal,
            });
            if (prevResp.ok) {
              const prevData = await prevResp.json();
              if (stale()) return;
              window.Mep3D.loadData(prevData, { resetCamera: !mep.result });
              if (ui.activeRoom) window.Mep3D.focusRoom(ui.activeRoom);
            }
          } catch {}
        }

        // Step 2: Stream real-time solver progress from Chinotto v03 (NDJSON)
        if (stale()) return;
        mep.solveStart = performance.now();
        setMepProgress(true, 10, '正在计算水电管线…');
        if (mep.progTimer) clearInterval(mep.progTimer);
        mep.progTimer = setInterval(() => {
          if ($('mep-3d-prog-timer')) {
            $('mep-3d-prog-timer').textContent = `${((performance.now() - mep.solveStart) / 1000).toFixed(1)}s`;
          }
        }, 100);
        if (!skipPreview) {
          status('正在计算水电管线…');
        }
        const resp = await fetch('/api/mep-solve', {
          method: 'POST',
          headers: requestHeaders({
            'Content-Type': 'application/json',
            Accept: 'application/x-ndjson',
          }),
          body: payloadBody,
          signal: ctrl.signal,
        });
        if (!resp.ok) {
          const errObj = await resp.json().catch(() => ({}));
          throw new Error(errObj.error || '三维机电求解失败');
        }

        let out = null;
        const ctype = resp.headers.get('Content-Type') || '';
        if (ctype.includes('application/x-ndjson') && resp.body) {
          const reader = resp.body.getReader();
          const decoder = new TextDecoder();
          let buf = '';
          while (true) {
            const { value, done } = await reader.read();
            if (ctrl.signal.aborted) return;
            if (value) buf += decoder.decode(value, { stream: true });
            const lines = buf.split('\n');
            buf = lines.pop() || '';
            for (const rawLine of lines) {
              const line = rawLine.trim();
              if (!line) continue;
              const ev = JSON.parse(line);
              if (ev.type === 'progress') {
                const pct = ev.pct || 20;                       // the words of the solver are for its log
                setMepProgress(true, pct, pct < 50 ? '正在算水电怎么走…' : pct < 85 ? '正在排管线、避开碰撞…' : '正在核对一遍…');
              } else if (ev.type === 'error') {
                throw new Error(ev.error || '三维机电求解失败');
              } else if (ev.type === 'complete') {
                out = ev.data;
              }
            }
            if (done) break;
          }
        } else {
          out = await resp.json();
        }

        if (stale()) return;
        if (!out || !out.scene) throw new Error('三维求解返回数据不完整');
        mep.result = out;
        solved = true;
        mep.followFails = 0;
        adoptRoutes(out);
        mep.tab3d = MepIssues.count(issueRows()).fix ? 'issues' : 'qty';
        if (ensureMep3DMounted()) {
          window.Mep3D.loadData(out, { resetCamera: false });
          window.Mep3D.setLayerMask(mep.layers);
          window.Mep3D.setActive(ui.stage === 'mep' && mep.view === '3d');
        }
        const s = out.summary, n = MepIssues.count(issueRows());
        if (ui.phase === 'ceiling' && background) { if (again) status('灯和线路已按修改重新算好。'); }
        else status(`${background && again ? '管线已按修改重新算好' : '管网已就绪'}：${s.pipes} 条管线、共 ${s.totalMeters} 米。${n.fix ? `有 ${n.fix} 处要处理，见右侧「核查」。` : '没有碰撞。'}${mep.notice}`);
        mep.notice = '';
      } catch (err) {
        if (stale()) return;
        if (background) mep.followFails = (mep.followFails || 0) + 1;       // the calculator may still be busy with the one before
        if (err?.name !== 'AbortError' && (!background || mep.followFails > 3)) {
          status(err.message || '三维机电求解失败。', true);
        }
      } finally {
        if (mep.solveAbort === ctrl) {
          mep.solveAbort = null;
          if (!solved) mep.dirty = true;
          mep.solving = false;
          if (mep.progTimer) { clearInterval(mep.progTimer); mep.progTimer = 0; }
          setMepProgress(false);
          sync();
        }
      }
    }

    return { state: mep, trackEdits, undoEdit, canUndo: () => mep.undo.length > 0, clearMepToolModes, finishMepPipeDraw, computeMepLayoutSig, ensureMepSpec, drawMepLayers, renderMepControls, syncMep3DStyleButtons, ensureMep3DMounted, abortBackgroundSolve, enterMep3DWithRise, leaveMep3DWithFlatten, jumpTo2DTerminal, renderMep3DPanels, setMepProgress, solveMep3D };
  }

  return { create };
})();
