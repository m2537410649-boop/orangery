'use strict';

/**
 * Habits of the hand, the same on every layer: what somebody who has drawn in CAD for twenty years reaches for without
 * looking. Number keys turn the layers, a double click on the wheel shows the whole home, F shows the sheet alone to a
 * client, and a room pointed at in the list answers on the sheet (and the other way round).
 */
const Desk = (() => {
  const layers = () => [...document.querySelectorAll('.stage-step')];
  const typing = event => event.target.closest?.('input, select, textarea, [contenteditable]');

  function show(on) {
    const body = document.body, was = body.classList.contains('is-show');
    if (was === on) return;
    body.classList.toggle('is-show', on);
    if (on) document.documentElement.requestFullscreen?.().catch(() => {});
    else if (document.fullscreenElement) void document.exitFullscreen();
    requestAnimationFrame(() => { ProductionWorkflow.fit(); fit(); });
    status(on ? '按 F 或 Esc 回到桌面。' : '');
  }

  function help(on = $('keys').hidden) { $('keys').hidden = !on; }

  function key(event) {
    if (typing(event) || event.isComposing || event.metaKey || event.ctrlKey || event.altKey || !state.box) return;
    const step = layers()[Number(event.key) - 1];
    if (/^[1-8]$/.test(event.key) && step && !document.querySelector('.workspace[data-phase="model"]')) { event.preventDefault(); step.click(); return; }
    if (event.key.toLowerCase() === 'f') { event.preventDefault(); show(!document.body.classList.contains('is-show')); return; }
    if (event.key === '?' || event.key === '？') { event.preventDefault(); help(); return; }
    if (event.key === 'Escape') { if (!$('keys').hidden) help(false); else show(false); }
  }

  // --- A room is one thing, in the list and on the sheet -------------------------------------------------------------------
  function roomOf(target) {
    const row = target.closest?.('.layout-room-row, .kind-room .object-row, .wall-derived-row');
    if (row) return row.dataset.room;
    const shape = target.closest?.('.zone-poly, .finish-floor, #drawing .object.kind-room');
    return shape?.dataset.zone || shape?.dataset.room || '';
  }
  let pointed = '';
  function point(event) {
    const name = roomOf(event.target);
    if (name === pointed) return;
    pointed = name;
    for (const el of document.querySelectorAll('.is-pointed')) el.classList.remove('is-pointed');
    if (!name) return;
    for (const el of document.querySelectorAll(`[data-room="${CSS.escape(name)}"], [data-zone="${CSS.escape(name)}"]`)) el.classList.add('is-pointed');
  }

  // --- Double click on the wheel: the whole home ------------------------------------------------------------------------------
  let wheelAt = 0;
  function wheelPress(event) {
    if (event.button !== 1) return;
    event.preventDefault();
    if (event.timeStamp - wheelAt < 380) { (ProductionWorkflow.active() ? $('layout-fit') : $('fit')).click(); wheelAt = 0; } else wheelAt = event.timeStamp;
  }

  function bind() {
    addEventListener('keydown', key);
    document.addEventListener('fullscreenchange', () => { if (!document.fullscreenElement) show(false); });
    $('workspace').addEventListener('mouseover', point);
    $('workspace').addEventListener('mouseleave', event => point({ target: document.body, event }));
    for (const id of ['drawing', 'layout-canvas']) $(id).addEventListener('mousedown', wheelPress);
    $('keys-open').addEventListener('click', () => help());
    $('show-open').addEventListener('click', () => show(true));
    $('keys').addEventListener('click', () => help(false));
  }
  return { bind, show };
})();
