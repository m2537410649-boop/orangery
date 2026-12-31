'use strict';

/**
 * Saves the project by itself. The work of all five stages goes to the local server a moment after every change, the
 * start page lists the projects, and one file can carry a project to another computer. Nobody has to remember to save.
 */
const ProjectStore = (() => {
  const FILE_KIND = 'atlas-project/1';
  let project = null;          // { id, base: { file, drawing, unit } | null once stored }
  let timer = 0, saving = null, lastSaved = '', restoring = false, failed = false;

  const headers = () => requestHeaders({ 'Content-Type': 'application/json' });
  const newId = () => `p-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
  const when = ms => {
    const min = Math.round((Date.now() - ms) / 60000);
    if (min < 1) return '刚刚';
    if (min < 60) return `${min} 分钟前`;
    const d = new Date(ms), clock = d.toTimeString().slice(0, 5);
    return d.toDateString() === new Date().toDateString() ? `今天 ${clock}` : `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${clock}`;
  };
  const toBase64 = blob => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',', 2)[1] || '');
    reader.onerror = () => reject(new Error('无法读取原图。'));
    reader.readAsDataURL(blob);
  });

  function work() {
    return {
      stage: ProductionWorkflow.stage(),
      engine: state.engine,
      next: state.next,
      features: state.features,
      base: [...state.base.values()],
      model: BuildingModel.serialize(),
      production: ProductionWorkflow.serialize(),
      quote: Quote.serialize(),
    };
  }

  /** The walls of the home, small: a project is recognised by its plan sooner than by its file name. */
  function outline() {
    const walls = BuildingModel.toEffectiveFeatures().filter(f => WALLS.has(f.kind) && f.points?.length > 2), all = walls.flatMap(f => f.points);
    if (!all.length) return '';
    const xs = all.map(p => p[0]), ys = all.map(p => p[1]), x0 = Math.min(...xs), y1 = Math.max(...ys), size = Math.max(Math.max(...xs) - x0, y1 - Math.min(...ys), 1);
    const at = p => `${((p[0] - x0) / size * 100).toFixed(1)} ${((y1 - p[1]) / size * 100).toFixed(1)}`;
    const path = walls.map(f => [f.points, ...(f.holes || [])].map(ring => 'M' + ring.map(at).join('L') + 'Z').join('')).join('');
    return path.length <= 6000 ? path : '';
  }

  function show(text) {
    const el = $('save-state');
    if (el) { el.textContent = text; el.dataset.state = failed ? 'error' : 'ok'; el.hidden = !text; }
  }

  /** A freshly recognised drawing becomes a new project; an earlier one of the same drawing is never overwritten. */
  function begin(file, drawing, unit) {
    if (restoring) return Promise.resolve(false);
    project = drawing?.needsRegion || drawing?.needsUnit ? null : { id: newId(), base: { file, drawing, unit } };
    lastSaved = '';
    if (project) { touch(); return offerEarlier(drawing.source, project.id); }
    show('');
    return Promise.resolve(false);
  }

  function touch() {
    if (!project || restoring) return;
    clearTimeout(timer);
    timer = setTimeout(() => void flush(), 700);
  }

  async function flush() {
    clearTimeout(timer);
    while (saving) await saving;
    if (!project || restoring || !state.drawing || !state.box) return true;
    const target = project, now = JSON.stringify(work());
    if (now === lastSaved) { failed = false; show('已自动保存'); return true; }
    saving = (async () => {
      try {
        const base = target.base && { dxf: await toBase64(target.base.file), drawing: target.base.drawing, unit: target.base.unit };
        const meta = { name: basename(), stage: ProductionWorkflow.stage(), rooms: BuildingModel.getDerivedRooms().length, source: state.drawing.source, plan: outline() };
        const res = await fetch('/api/project-save', {
          method: 'POST', headers: headers(),
          body: `{"id":${JSON.stringify(target.id)},"meta":${JSON.stringify(meta)},"work":${now}${base ? `,"base":${JSON.stringify(base)}` : ''}}`,
        });
        if (!res.ok) throw new Error((await res.json().catch(() => null))?.error || '存档失败');
        target.base = null;
        if (project === target) { lastSaved = now; failed = false; show('已自动保存'); }
      } catch (err) {
        failed = true;
        show('未能保存，正在重试');
        if (project === target) timer = setTimeout(() => void flush(), 4000);
      }
    })();
    await saving;
    saving = null;
    return !failed;
  }

  async function open(id) {
    if (state.busy) return;
    state.busy = true;
    status('正在打开项目…');
    let stage = 'review', quoting = false;
    try {
      const res = await fetch('/api/project?id=' + encodeURIComponent(id), { headers: requestHeaders() });
      const saved = await res.json().catch(() => null);
      if (!res.ok || !saved) throw new Error(saved?.error || '项目打不开。');
      const bytes = Uint8Array.from(atob(saved.dxf), c => c.charCodeAt(0));
      const file = new File([bytes], `${saved.meta.name}.dxf`);
      restoring = true;
      state.engine = saved.work.engine === 'ai' ? 'ai' : 'hybrid';                // projects from before the old engine was retired
      showDrawing(file, saved.drawing, saved.unit || 'auto');
      state.features = saved.work.features;
      state.base = new Map(saved.work.base.map(f => [f.id, f]));
      state.next = saved.work.next || 1;
      rememberSavedFeatures();
      BuildingModel.hydrate(saved.work.model);
      ProductionWorkflow.hydrate(saved.work.production);
      Quote.hydrate(saved.work.quote);
      project = { id, base: null };
      stage = saved.work.stage || 'review';
      quoting = Boolean(saved.work.quote?.open);
    } catch (err) {
      status(err.message || '项目打不开。', true);
      stage = '';
    } finally {
      restoring = false;
      state.busy = false;
      render();
    }
    if (!stage) return;
    if (stage !== 'review') await ProductionWorkflow.goToStage(stage);
    if (quoting && stage === 'finish') await Quote.start();
    lastSaved = '';
    touch();
    status(`已打开「${basename()}」，接着上次的「${layerName(stage)}」继续。`);
  }

  async function projects() {
    try {
      const res = await fetch('/api/projects', { headers: requestHeaders() });
      return res.ok ? (await res.json()).projects : [];
    } catch { return []; }
  }

  function row(p) {
    const li = node('li', null, 'project-row');
    const go = node('button', null, 'project-open');
    go.type = 'button';
    const plan = sf('svg', { viewBox: '-2 -2 104 104', 'aria-hidden': 'true' });
    if (p.plan) plan.append(sf('path', { d: p.plan, 'fill-rule': 'evenodd' }));
    go.append(plan, node('strong', p.name), node('span', `${p.rooms} 间 · ${when(p.savedAt)}`));
    go.title = `接着做「${layerName(p.stage)}」`;
    go.addEventListener('click', () => void open(p.id));
    const del = node('button', '删除', 'project-delete');
    del.type = 'button';
    del.title = '移到「已删除」文件夹，不会立刻清除';
    del.addEventListener('click', async () => {
      if (!confirm(`将「${p.name}」移到「已删除」文件夹？`)) return;
      del.disabled = true;
      const res = await fetch('/api/project-delete', { method: 'POST', headers: headers(), body: JSON.stringify({ id: p.id }) }).catch(() => null);
      del.disabled = false;
      if (!res?.ok) { status('项目未能删除，请稍后重试。', true); return; }
      status(`已将「${p.name}」移到「已删除」文件夹。`);
      void renderStart();
    });
    li.append(go, del);
    return li;
  }

  async function renderStart() {
    const box = $('recent-projects');
    if (!box) return;
    const rows = await projects();
    box.hidden = !rows.length;
    $('recent-list').replaceChildren(...rows.map(row));
  }

  async function offerEarlier(source, current) {
    const earlier = (await projects()).find(p => p.source === source && p.id !== current && p.stage !== 'review');
    const bar = $('resume-bar');
    bar.hidden = !earlier || project?.id !== current;
    if (bar.hidden) return false;
    $('resume-text').textContent = `这张图上次做到「${layerName(earlier.stage)}」（${when(earlier.savedAt)}）。`;
    $('resume-open').onclick = () => { bar.hidden = true; void open(earlier.id); };
    $('resume-dismiss').onclick = () => { bar.hidden = true; void ProductionWorkflow.present(); };
    return true;
  }

  async function exportFile() {
    if (!project) { status('请先完成图纸识别再导出项目。', true); return; }
    if (!await flush()) { status('最新修改还没保存，暂时无法导出。请等自动保存成功后重试。', true); return; }
    status('正在打包项目文件…');
    try {
      const res = await fetch('/api/project?id=' + encodeURIComponent(project.id), { headers: requestHeaders() });
      if (!res.ok) { status('项目文件没有导出，请再试一次。', true); return; }
      const packed = new Response(new Blob([`{"kind":"${FILE_KIND}","project":${await res.text()}}`]).stream().pipeThrough(new CompressionStream('gzip')));
      download(await packed.blob(), basename() + '.juyuan');
      status('已导出项目文件，可以在另一台电脑上打开。');
    } catch {
      status('项目文件未能导出，请检查工作台连接后重试。', true);
    }
  }

  async function importFile(file) {
    try {
      const text = await new Response(file.stream().pipeThrough(new DecompressionStream('gzip'))).text();
      const data = JSON.parse(text);
      if (data.kind !== FILE_KIND) throw new Error();
      const { meta, drawing, unit, dxf, work: saved } = data.project, id = newId();
      const res = await fetch('/api/project-save', { method: 'POST', headers: headers(), body: JSON.stringify({ id, meta, work: saved, base: { dxf, drawing, unit } }) });
      if (!res.ok) throw new Error();
      await open(id);
    } catch {
      status('这不是有效的项目文件。', true);
    }
  }

  return { begin, touch, flush, open, exportFile, importFile, renderStart, pending: () => Boolean(project && (saving || timer) && failed) };
})();
