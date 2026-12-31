'use strict';

/**
 * The finished drawing set, laid out like paper on a table. It is where the user judges the work, so it is also where
 * a correction starts: every sheet knows the step that decides what is drawn on it.
 */
const SheetTable = (() => {
  // title of the sheet -> the step behind it and what can be changed there; the first match counts
  const STEPS = [
    [/量房|面积/, 'review', '改房名、门窗和房间'], [/平面布置/, 'layout', '改家具和门'], [/天花|灯具/, 'ceiling', '改吊顶、灯和开关'],
    [/插座|冷热水/, 'mep', '改插座和水管'], [/地面/, 'finish', '改地面材料'],
  ];
  // name of a finished job, also used by the to-do list -> the sheet it belongs to
  const PART = { 量房标注: '量房图', 平面布置: '平面布置图', 家具尺寸: '标注尺寸', 天花尺寸: '天花高度', 灯具: '灯具定位', 开关: '开关控制', 插座: '插座', 地面: '地面', 冷热水: '冷热水' };
  const AREA = '面积周长图';
  const png = data => 'data:image/png;base64,' + data;
  const stepOf = title => STEPS.find(([is]) => is.test(title));

  function create({ sync, edit }) {
    let papers = [], opened = '';            // papers: { title, image, thumb, state: 'waiting' | 'drawn' | 'ready' }

    const paperOf = job => papers.find(p => PART[job] && p.title.includes(PART[job]));
    const current = () => papers.find(p => p.title === opened && p.image) || null;

    /** A new set begins: the previous sheets stay on the table, dimmed, until the new ones replace them. */
    function begin(titles) {
      papers = titles.map(title => ({ ...papers.find(p => p.title === title), title, state: 'waiting', fresh: false }));
    }
    function drawn(job) {
      const paper = paperOf(job);
      if (paper?.state === 'waiting') paper.state = 'drawn';
    }
    function add({ title, image, thumb }) {
      const paper = papers.find(p => p.title === title), ready = { title, image, thumb, state: 'ready', fresh: true };
      if (paper) Object.assign(paper, ready); else papers.push(ready);
    }
    /** The set is complete: what has not arrived by now is not part of it. */
    const finish = () => { papers = papers.filter(p => p.state === 'ready'); if (!current()) opened = ''; };
    const reset = () => { papers = []; opened = ''; };

    function open(title) { opened = title; sync(); }
    function turn(by) {
      const ready = papers.filter(p => p.image), at = ready.findIndex(p => p.title === opened);
      if (at >= 0) open(ready[(at + by + ready.length) % ready.length].title);
    }
    async function change(title) {
      const step = stepOf(title);
      if (!step) return;
      await edit(step[1]);
      status(`在这里${step[2]}。改好后点「回到图纸」，相关的图一起重画。`);
    }

    const elements = new Map();
    function paperElement(title) {
      if (elements.has(title)) return elements.get(title);
      const root = node('article', null, 'paper'), face = node('button', null, 'paper-face'), image = node('img'), count = node('span', null, 'paper-count');
      const foot = node('div', null, 'paper-foot'), edit = node('button', '改', 'paper-edit'), name = node('span', title), step = stepOf(title);
      face.type = edit.type = 'button';
      image.alt = title;
      face.setAttribute('aria-label', `看大图：${title}`);
      face.append(image, count);
      face.onclick = () => open(title);
      edit.title = step?.[2] || '';
      edit.setAttribute('aria-label', `${title}：${step?.[2] || '修改'}`);
      edit.onclick = () => change(title);
      foot.append(name, edit);
      root.append(face, foot);
      elements.set(title, root);
      return root;
    }

    function render(todo, working) {
      const table = $('sheet-table'), rows = papers.map(p => paperElement(p.title));
      if (rows.length !== table.children.length || rows.some((r, i) => r !== table.children[i])) table.replaceChildren(...rows);
      for (const [i, paper] of papers.entries()) {
        const root = rows[i], image = root.querySelector('img'), notes = todo.filter(t => paperOf(t.sheet) === paper).length;
        root.dataset.state = working && paper.state === 'ready' && !paper.fresh ? 'drawn' : paper.state;
        if (paper.thumb && image.dataset.key !== paper.thumb.slice(-64)) { image.src = png(paper.thumb); image.dataset.key = paper.thumb.slice(-64); }
        image.hidden = !paper.thumb;
        root.querySelector('.paper-face').disabled = !paper.image;
        root.querySelector('.paper-edit').hidden = working;
        root.querySelector('.paper-count').textContent = notes || '';
        root.querySelector('.paper-count').title = notes ? `${notes} 处请看一眼` : '';
      }
    }

    /** The panel beside the table: what to look at, for the whole set or for the sheet that is open. */
    function renderNotes(todo) {
      const paper = current(), shown = paper ? todo.filter(t => paperOf(t.sheet) === paper) : todo, bySheet = new Map();
      for (const row of shown) bySheet.set(row.sheet, [...(bySheet.get(row.sheet) || []), row.text]);
      $('construction-todo-title').textContent = shown.length ? '交付前看一眼' : paper ? '这张图没有要留意的地方' : '没有要留意的地方';
      $('construction-todo').replaceChildren(...[...bySheet].map(([sheet, texts]) => {
        const box = node('div', null, 'todo-group'), list = node('ul'), home = paperOf(sheet);
        list.append(...texts.map(text => node('li', text)));
        if (!paper && home?.image) {
          const go = node('button', home.title, 'todo-sheet');
          go.type = 'button';
          go.onclick = () => open(home.title);
          box.append(go);
        } else if (!paper) box.append(node('strong', sheet));
        box.append(list);
        return box;
      }));
      const step = paper && stepOf(paper.title);
      $('sheet-side-title').textContent = paper ? paper.title : `整套施工图 · ${papers.length} 张`;
      $('sheet-change').hidden = !step;
      if (step) { $('sheet-change').textContent = step[2]; $('sheet-change').onclick = () => change(paper.title); }
    }

    function bind() {
      $('sheet-back').addEventListener('click', () => open(''));
      $('sheet-prev').addEventListener('click', () => turn(-1));
      $('sheet-next').addEventListener('click', () => turn(1));
      addEventListener('keydown', event => {
        if (!current() || $('sheet-nav').hidden || $('sheet-viewer').hidden || event.target.closest?.('input,select,textarea') || event.metaKey || event.ctrlKey) return;
        const act = { Escape: () => open(''), ArrowLeft: () => turn(-1), ArrowRight: () => turn(1) }[event.key];
        if (act) { event.preventDefault(); act(); }
      });
    }

    return {
      bind, begin, drawn, add, finish, reset, render, renderNotes, current, count: () => papers.length, ready: () => papers.filter(p => p.state === 'ready').length,
      image: () => png(current().image),
    };
  }
  return { create, AREA };
})();
