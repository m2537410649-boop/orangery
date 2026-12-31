'use strict';

// A native layout and a separately imported CAD file have different coordinate systems.
const ConstructionExport = (() => {
  function snapshot(mep, imported, record, water) {
    if (imported || !mep.spec) return null;
    const runs = water ? (mep.result?.scene?.pipes || []).filter(p => ['cold', 'hot'].includes(p.system))
      .map(({id, system, target_terminal, points, outer_mm}) => ({id, system, target_terminal, points, outer_mm})) : [];
    return { schema: 'atlas-mep/1', layout: record.source_sha256, spec: mep.spec, runs };
  }

  function create(ctx) {
    const { floors, doc, mep, ui, table, currentPair, waterConfig, hasApproval, enteredApproval, setBlocker, sync, zipBlob, solve } = ctx;
    let finished = '';
    function revision() {
      const pair = currentPair();
      return JSON.stringify([!!doc.imported, pair?.record, !doc.imported && mep.spec, waterConfig(),
        $('construction-area-enable').checked, enteredApproval(), doc.modelRev, floors()]);
    }
    function invalidateStale() {
      if (!doc.result || finished === revision()) return false;
      doc.result = null;
      finished = '';
      return true;
    }

    function downloadSet() {
      if (invalidateStale()) { sync(); status('图面已修改，请重新生成施工图。', true); return; }
      if (!doc.result?.zip) return;
      doc.result.checked = true;
      download(zipBlob(doc.result.zip), basename() + '-施工图.zip');
      sync();
    }

    /** `checked`: the user has looked at the plan before; otherwise the finished sheets are looked at before they are downloaded. */
    async function buildSet({ checked = true } = {}) {
      if (state.busy || setBlocker()) return;
      if (!doc.imported && waterConfig() && (mep.dirty || !mep.result)) {
        await solve();
        if (mep.solving || mep.dirty || !mep.result || ui.stage !== 'construction' || setBlocker()) {
          status('冷热水尚未算好，请回到「水电」重新计算。', true); return;
        }
      }
      if (state.busy || (!doc.imported && mep.solving)) return;
      const version = revision();
      const { dxf, record } = currentPair();
      const approval = hasApproval(record) ? null : enteredApproval();
      if (approval) { try { localStorage.setItem('atlas_confirm_by', approval.by); } catch {} }
      ui.waterPick = '';
      ui.setProgress = { done: 0, total: 9, jobs: [] };
      state.busy = true; sync();
      status('正在生成整套施工图…');
      try {
        const res = await fetch('/api/workflow-set', {
          method: 'POST', headers: requestHeaders({ 'Content-Type': 'application/json', Accept: 'application/x-ndjson' }),
          body: JSON.stringify({ dxf, record, approval, mep: snapshot(mep, doc.imported, record, waterConfig()),
            floors: floors(), water: waterConfig(), includeArea: $('construction-area-enable').checked }),
        });
        if (!res.ok) throw new Error((await res.json().catch(() => null))?.error || '施工图未生成。');
        const out = await readEvents(res, {
          start: ev => { table.begin([...ev.titles, ...(waterConfig() ? ['冷热水布置图'] : []), ...($('construction-area-enable').checked ? [SheetTable.AREA] : [])]); },
          progress: ev => { ui.setProgress = ev; ev.jobs.forEach(table.drawn); },
          sheet: table.add,
        });
        if (revision() !== version) throw new Error('生成期间图面有变化，已丢弃过期结果，请重新生成。');
        table.finish();
        doc.result = out;
        finished = version;
        ui.viewTab = 'draft';
        status(`整套施工图已生成（${table.count()} 张${out.hasExcel ? '，含工程量表' : ''}）。点开一张细看，哪里不对就在那张上改。`);
        if (checked) downloadSet();
      } catch (err) {
        status(err.message || '施工图未生成。', true);
      } finally {
        ui.setProgress = null; state.busy = false; sync();
      }
    }

    /** Read a progress stream (one JSON object per line) to its end. */
    async function readEvents(res, on) {
      const reader = res.body.getReader(), decoder = new TextDecoder();
      let buf = '';
      for (;;) {
        const { value, done } = await reader.read();
        if (value) buf += decoder.decode(value, { stream: true });
        const lines = buf.split('\n');
        buf = lines.pop() || '';
        for (const line of lines.filter(l => l.trim())) {
          const ev = JSON.parse(line);
          if (ev.type === 'error') throw new Error(ev.error);
          if (ev.type === 'complete') return ev.data;
          if (on[ev.type]) { on[ev.type](ev); sync(); }
        }
        if (done) throw new Error('施工图生成中断，请重试。');
      }
    }

    return { buildSet, downloadSet, invalidateStale };
  }
  return { create, snapshot };
})();
