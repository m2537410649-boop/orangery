'use strict';

/* Human-in-the-Loop AI Training Drawer & Batch Queue Controller */
window.AITrainerUI = (() => {
  const $ = id => document.getElementById(id);

  const qState = {
    open: false,
    queue: [],        // [{id, file, name, status: 'pending'|'active'|'done'|'skipped'}]
    activeQIdx: -1,
    serverState: null,
    lastNotifiedModel: null,
    pollTimer: null,
    busySave: false,
  };

  function headersJson() {
    return {'Content-Type': 'application/json', 'X-CAD-Workbench': '1'};
  }

  async function apiGet(url) {
    const r = await fetch(url, {headers: {'X-CAD-Workbench': '1'}});
    const d = await r.json().catch(() => null);
    if (!r.ok) throw new Error(d?.error || `请求失败（HTTP ${r.status}）`);
    if (!d) throw new Error('服务器返回了无效数据');
    return d;
  }

  async function apiPost(url, body) {
    const r = await fetch(url, {
      method: 'POST',
      headers: headersJson(),
      body: JSON.stringify(body || {}),
    });
    const d = await r.json().catch(() => null);
    if (!r.ok) throw new Error(d?.error || `操作失败（HTTP ${r.status}）`);
    if (!d) throw new Error('服务器返回了无效数据');
    return d;
  }

  function fileToBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => {
        const res = String(reader.result || '');
        const idx = res.indexOf(',');
        resolve(idx >= 0 ? res.slice(idx + 1) : res);
      };
      reader.onerror = () => reject(new Error('读取 DXF 文件失败'));
      reader.readAsDataURL(file);
    });
  }

  function setDrawerOpen(open) {
    qState.open = open;
    const drawer = $('ai-trainer-drawer');
    const toggle = $('ai-train-toggle');
    if (drawer) drawer.hidden = !open;
    if (toggle) toggle.setAttribute('aria-pressed', String(open));
    if (open) refreshState();
  }

  function updateCompleteButton() {
    const btnTop = $('ai-finish-next-top');
    const btnDrawer = $('ai-finish-next');
    const wb = window.WorkbenchAI?.getState?.();
    const hasDrawing = Boolean(wb?.source && wb?.drawing && !wb?.drawing?.needsUnit && !wb?.drawing?.needsRegion);
    const nextIdx = findNextPendingIndex();
    const hasNext = nextIdx >= 0;

    const train = $('ai-auto-train')?.checked !== false;
    const skip = $('ai-queue-skip'), clear = $('ai-queue-clear');
    skip.disabled = qState.busySave || (!hasNext && qState.queue[qState.activeQIdx]?.status !== 'active');
    clear.disabled = qState.busySave || !qState.queue.length;
    const label = qState.busySave
      ? '正在入库…'
      : train ? (hasNext ? '✓ 完成此图 · 训练并下一张 →' : '✓ 存为教材并后台训练')
        : (hasNext ? '存为教材并打开下一张 →' : '仅存为教材');

    if (btnTop) {
      btnTop.hidden = !hasDrawing;
      btnTop.disabled = qState.busySave || !hasDrawing;
      btnTop.textContent = label;
      btnTop.title = train ? '存为教材并启动后台训练' : '保存当前修改为教材，不启动训练';
    }
    if (btnDrawer) {
      btnDrawer.disabled = qState.busySave || !hasDrawing;
      btnDrawer.textContent = label;
    }
  }

  function findNextPendingIndex() {
    for (let i = qState.activeQIdx + 1; i < qState.queue.length; i++) {
      if (qState.queue[i].status === 'pending') return i;
    }
    for (let i = 0; i < qState.queue.length; i++) {
      if (qState.queue[i].status === 'pending') return i;
    }
    return -1;
  }

  function renderQueue() {
    const box = $('ai-queue-list');
    const countEl = $('ai-queue-count');
    if (!box) return;
    const doneN = qState.queue.filter(x => x.status === 'done').length;
    if (countEl) countEl.textContent = qState.queue.length ? `${doneN}/${qState.queue.length}` : '空';
    box.replaceChildren();
    if (!qState.queue.length) {
      const empty = document.createElement('p');
      empty.className = 'ai-empty';
      empty.textContent = '可一次选入多张 DXF 排成队列：改完一张点「完成此图 · 训练并下一张」，后台训练的同时立刻切到下一张。';
      box.appendChild(empty);
      updateCompleteButton();
      return;
    }
    qState.queue.forEach((item, idx) => {
      const row = document.createElement('div');
      row.className = 'ai-list-row' + (idx === qState.activeQIdx ? ' active' : '') + (item.status === 'done' ? ' done' : '');
      const statusTxt = item.status === 'active' ? '正在改' : item.status === 'done' ? '已入库' : item.status === 'skipped' ? '已跳过' : '待改';
      row.innerHTML = `<span class="ai-row-idx">#${idx + 1}</span><span class="ai-row-name" title="${item.name}">${item.name}</span><span class="ai-row-tag ${item.status}">${statusTxt}</span>`;
      row.onclick = () => loadQueueItem(idx);
      box.appendChild(row);
    });
    updateCompleteButton();
  }

  async function loadQueueItem(idx) {
    const item = qState.queue[idx];
    if (!item) return;
    if (qState.activeQIdx >= 0 && qState.queue[qState.activeQIdx]?.status === 'active') {
      qState.queue[qState.activeQIdx].status = 'pending';
    }
    qState.activeQIdx = idx;
    item.status = 'active';
    renderQueue();
    // Always switch to pure AI mode when running the training queue so user directly evaluates latest AI!
    await window.WorkbenchAI?.loadFileForTraining?.(item.file);
    updateCompleteButton();
  }

  function addFilesToQueue(fileList) {
    const files = Array.from(fileList || []).filter(f => f.name.toLowerCase().endsWith('.dxf'));
    if (!files.length) return;
    const wasEmpty = qState.queue.length === 0;
    for (const f of files) {
      qState.queue.push({id: `${Date.now()}-${Math.random()}`, file: f, name: f.name, status: 'pending'});
    }
    renderQueue();
    window.WorkbenchAI?.setStatus?.(`已加入 ${files.length} 张 DXF 到待调教队列。`);
    // Auto-open the first queued drawing if workbench has nothing loaded yet
    const wb = window.WorkbenchAI?.getState?.();
    if ((wasEmpty && !wb?.source) || qState.activeQIdx < 0) {
      loadQueueItem(0);
    }
  }

  async function completeCurrentAndNext() {
    if (qState.busySave) return;
    const wb = window.WorkbenchAI?.getState?.();
    if (!wb?.source || !wb?.drawing) {
      window.WorkbenchAI?.setStatus?.('请先打开一张 DXF 图纸再存入教材。', true);
      return;
    }
    qState.busySave = true;
    updateCompleteButton();
    try {
      const b64 = await fileToBase64(wb.source);
      const autoTrain = $('ai-auto-train')?.checked !== false;
      const preset = $('ai-preset')?.value || 'balanced';
      const epochs = Number($('ai-epochs')?.value || 8);
      const res = await apiPost('/api/ai-save-sample', {
        filename: wb.source.name,
        dxfBase64: b64,
        unit: wb.drawing.unit || 'mm',
        scope: wb.drawing.scope || '',
        baseScope: wb.drawing.baseScope || '',
        features: wb.features || [],
        autoTrain,
        preset,
        epochs,
      });
      window.WorkbenchAI?.markSaved?.();
      applyServerState(res.state);

      // Mark queue item done
      if (qState.activeQIdx >= 0 && qState.queue[qState.activeQIdx]) {
        qState.queue[qState.activeQIdx].status = 'done';
      }
      const nextIdx = findNextPendingIndex();
      const trainHint = autoTrain
        ? (res.train?.queued ? '已入库并排入下一轮自动训练' : '已入库，后台已开始增量训练')
        : '已存入教材库';

      if (nextIdx >= 0) {
        window.WorkbenchAI?.setStatus?.(`${wb.source.name} ${trainHint}，正在切到下一张图…`);
        renderQueue();
        await loadQueueItem(nextIdx);
      } else {
        renderQueue();
        window.WorkbenchAI?.setStatus?.(`${wb.source.name} ${trainHint}！（队列已全部完成，可继续拖入新 DXF）`);
      }
    } catch (err) {
      window.WorkbenchAI?.setStatus?.(err.message || '保存教材失败', true);
    } finally {
      qState.busySave = false;
      updateCompleteButton();
    }
  }

  function applyServerState(data) {
    if (!data) return;
    const prevModel = qState.lastNotifiedModel;
    qState.serverState = data;
    const tr = data.training || {};
    const active = data.activeModel;

    // Notify when a brand new trained model becomes active!
    if (prevModel && active && active !== prevModel) {
      window.WorkbenchAI?.refreshEngineStatus?.();
      window.WorkbenchAI?.setStatus?.(tr.lastEvent || `新模型 ${active.replace('cad_vector_', '')} 已上线，下一张图将自动使用！`);
    }
    qState.lastNotifiedModel = active;

    // Topbar toggle indicator
    const toggle = $('ai-train-toggle');
    if (toggle) {
      if (tr.running) {
        const pctText = tr.phase === 'building'
          ? '构建样本…'
          : (tr.totalEpochs ? `${tr.epoch}/${tr.totalEpochs}` : '训练中');
        const f1Text = tr.wallF1 != null ? ` · 墙${tr.wallF1}%` : '';
        toggle.textContent = `● 训练中 ${pctText}${f1Text}`;
        toggle.classList.add('is-training');
      } else {
        const sCnt = (data.samples || []).length;
        toggle.textContent = sCnt ? `调教 AI (${sCnt})` : '调教 AI';
        toggle.classList.remove('is-training');
      }
    }

    // Drawer training progress card
    const statusText = $('ai-train-status');
    const barFill = $('ai-train-bar-fill');
    const metricsEl = $('ai-train-metrics');
    const startBtn = $('ai-train-start');
    const stopBtn = $('ai-train-stop');

    if (statusText && barFill && metricsEl) {
      if (tr.running) {
        const pct = tr.phase === 'building'
          ? 8
          : Math.min(98, Math.max(10, Math.round((tr.epoch / Math.max(1, tr.totalEpochs)) * 100)));
        barFill.style.width = `${pct}%`;
        const targetTag = (tr.targetModel || '').replace('cad_vector_', '');
        statusText.textContent = tr.phase === 'building'
          ? `正在整理修正样本 → 准备训练 ${targetTag}…`
          : `后台训练 ${targetTag} 中：第 ${tr.epoch} / ${tr.totalEpochs} 轮（已耗时 ${Math.round(tr.elapsedSec)}s）` +
            (tr.pendingRetrain ? ' · 已排队下轮续训' : '');
        metricsEl.textContent = tr.wallF1 != null
          ? `最新验证：墙 F1 ${tr.wallF1}% · 窗 F1 ${tr.winF1}% · Loss ${tr.loss}`
          : '前台切图自动走 CPU，可放心继续修改下一张图纸';
      } else {
        barFill.style.width = tr.phase === 'done' ? '100%' : '0%';
        statusText.textContent = tr.lastEvent || '后台空闲 · 改完任意图存为教材即可自动训练';
        metricsEl.textContent = tr.error ? `错误：${tr.error}` : `当前生效模型：${(active || '无').replace('cad_vector_', '')}`;
      }
    }
    if (startBtn) startBtn.disabled = Boolean(tr.running);
    if (stopBtn) stopBtn.hidden = !tr.running;

    // Render models list (version management + one-click rollback)
    const mBox = $('ai-models-list');
    if (mBox) {
      mBox.replaceChildren();
      for (const m of (data.models || [])) {
        const row = document.createElement('div');
        row.className = 'ai-list-row' + (m.active ? ' active' : '');
        const score = m.wallF1 != null ? `墙${m.wallF1}%` : `${m.sizeMB}MB`;
        row.innerHTML = `
          <span class="ai-row-name"><strong>${m.tag}</strong> <small>${score} · ${m.updatedAt}</small></span>
          ${m.active
            ? '<span class="ai-row-tag active">生效中</span>'
            : `<button class="button ai-mini-btn" type="button" data-model="${m.name}">切换</button>`}
        `;
        const btn = row.querySelector('button[data-model]');
        if (btn) {
          btn.onclick = async () => {
            try {
              const r = await apiPost('/api/ai-select-model', {model: m.name});
              applyServerState(r.state);
              window.WorkbenchAI?.refreshEngineStatus?.();
              window.WorkbenchAI?.setStatus?.(`已切换生效模型为 ${m.tag}（切下一张图或点纯 AI 即刻生效）。`);
            } catch (e) {
              window.WorkbenchAI?.setStatus?.(e.message, true);
            }
          };
        }
        mBox.appendChild(row);
      }
    }

    // Render saved human samples list
    const sBox = $('ai-samples-list');
    const sCntEl = $('ai-samples-count');
    if (sCntEl) sCntEl.textContent = String((data.samples || []).length);
    if (sBox) {
      sBox.replaceChildren();
      if (!(data.samples || []).length) {
        const p = document.createElement('p');
        p.className = 'ai-empty';
        p.textContent = '暂无人工修正教材。改完当前图点「存为教材」即可入库。';
        sBox.appendChild(p);
      } else {
        for (const s of data.samples) {
          const row = document.createElement('div');
          row.className = 'ai-list-row';
          row.innerHTML = `
            <span class="ai-row-name" title="${s.filename}">${s.filename} <small>${s.walls}墙 ${s.windows}窗 · ${s.updatedAt}</small></span>
            <button class="button danger ai-mini-btn" type="button" title="从教材库移除">删</button>
          `;
          row.querySelector('button').onclick = async () => {
            try {
              const r = await apiPost('/api/ai-delete-sample', {stem: s.stem});
              applyServerState(r.state);
            } catch (e) {
              window.WorkbenchAI?.setStatus?.(e.message, true);
            }
          };
          sBox.appendChild(row);
        }
      }
    }

    schedulePoll(Boolean(tr.running));
  }

  async function refreshState() {
    try {
      const data = await apiGet('/api/ai-state');
      applyServerState(data);
    } catch {}
  }

  function schedulePoll(isRunning) {
    clearTimeout(qState.pollTimer);
    const delay = isRunning ? 2200 : (qState.open ? 6000 : 12000);
    qState.pollTimer = setTimeout(refreshState, delay);
  }

  function init() {
    $('ai-auto-train').addEventListener('change', updateCompleteButton);
    window.addEventListener('keydown', e => {
      if (!qState.open || e.key !== 'Escape' || e.isComposing) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      setDrawerOpen(false);
      $('ai-train-toggle').focus();
    }, true);
    $('ai-train-toggle')?.addEventListener('click', () => setDrawerOpen(!qState.open));
    $('ai-drawer-close')?.addEventListener('click', () => setDrawerOpen(false));
    $('ai-finish-next-top')?.addEventListener('click', completeCurrentAndNext);
    $('ai-finish-next')?.addEventListener('click', completeCurrentAndNext);

    const batchInput = $('ai-batch-files');
    $('ai-batch-add')?.addEventListener('click', () => batchInput?.click());
    batchInput?.addEventListener('change', e => {
      addFilesToQueue(e.target.files);
      e.target.value = '';
    });

    $('ai-queue-skip')?.addEventListener('click', () => {
      if (qState.activeQIdx >= 0 && qState.queue[qState.activeQIdx]) {
        qState.queue[qState.activeQIdx].status = 'skipped';
      }
      const next = findNextPendingIndex();
      if (next >= 0) loadQueueItem(next);
      else renderQueue();
    });
    $('ai-queue-clear')?.addEventListener('click', () => {
      qState.queue = [];
      qState.activeQIdx = -1;
      renderQueue();
    });

    // Drag & drop multiple DXFs directly onto queue dropzone
    const dz = $('ai-queue-drop');
    if (dz) {
      dz.addEventListener('dragover', e => { e.preventDefault(); dz.classList.add('dragover'); });
      dz.addEventListener('dragleave', () => dz.classList.remove('dragover'));
      dz.addEventListener('drop', e => {
        e.preventDefault();
        dz.classList.remove('dragover');
        addFilesToQueue(e.dataTransfer?.files);
      });
    }

    $('ai-train-start')?.addEventListener('click', async () => {
      try {
        const res = await apiPost('/api/ai-train', {
          preset: $('ai-preset')?.value || 'balanced',
          epochs: Number($('ai-epochs')?.value || 8),
        });
        applyServerState(res.state);
        window.WorkbenchAI?.setStatus?.('后台增量训练已启动，你可以继续在画布上修改图纸。');
      } catch (e) {
        window.WorkbenchAI?.setStatus?.(e.message, true);
      }
    });

    $('ai-train-stop')?.addEventListener('click', async () => {
      try {
        const res = await apiPost('/api/ai-stop', {});
        applyServerState(res.state);
      } catch (e) {
        window.WorkbenchAI?.setStatus?.(e.message, true);
      }
    });

    renderQueue();
    refreshState();
  }

  return {
    init,
    onDrawingLoaded: () => updateCompleteButton(),
    openDrawer: () => setDrawerOpen(true),
  };
})();
