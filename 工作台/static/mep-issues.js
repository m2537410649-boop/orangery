'use strict';

/**
 * The audit of the 3D pipework in the words of the person who has to act on it: which room, which two things, what to
 * do. One place is one row (a bend is audited in many small pieces), and what is normal practice but worth a look - an
 * outlet behind a cupboard - is a tip, not a conflict. Nothing is dropped: every audit item belongs to exactly one row.
 */
const MepIssues = (() => {
  const PIPE = { cold: '冷水管', hot: '热水管', drain: '排水管', power: '插座线管', data: '网线管', lighting: '灯线管' };
  const LEVEL = { fix: 0, check: 1, tip: 2 };

  function reader(scene) {
    const pipes = new Map((scene?.pipes || []).map(p => [p.id, p]));
    const uses = new Map((scene?.terminals || []).map(t => [t.id, t.use || '']));
    const furniture = new Map((scene?.furniture || []).map(f => [f.id, LayoutEngine.TYPE_LABELS[f.name] || f.name]));
    const rooms = scene?.rooms || [];
    const roomAt = p => {
      if (!Array.isArray(p)) return '';
      const hit = rooms.find(r => FeatureGeometry.inRing(p, r.poly));
      if (hit) return hit.name;
      let best = '', gap = 0.6;
      for (const r of rooms) for (let i = 0; i < r.poly.length; i++) {
        const a = r.poly[i], b = r.poly[(i + 1) % r.poly.length], dx = b[0] - a[0], dy = b[1] - a[1];
        const t = Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / (dx * dx + dy * dy || 1)));
        const d = Math.hypot(p[0] - a[0] - t * dx, p[1] - a[1] - t * dy);
        if (d < gap) { gap = d; best = r.name; }
      }
      return best;
    };
    const serves = id => {
      const pipe = pipes.get(id);
      const use = (uses.get(pipe?.target_terminal) || '').replace(/^.+?·/, '');
      const drain = pipe?.system === 'drain' ? String(pipe.basis || '').replace(/^.+?·/, '').replace(/\s*DN.*$/, '').replace(/（.*$/, '') : '';
      return { kind: PIPE[pipe?.system] || '管线', use: drain || use };
    };
    const pipeName = id => {
      const { kind, use } = serves(id);
      if (!use) return kind;
      const what = use.replace(/口$/, '');
      if (/排水|排污|冷水|热水/.test(what)) return `${what}管`;
      return /插座|网|灯|开关/.test(what) ? `${what}的线管` : `${what}的${kind}`;
    };
    return { pipeName, roomAt, uses, furniture, serves };
  }

  function rowsOf(report, scene) {
    const { pipeName, roomAt, uses, furniture, serves } = reader(scene);
    const rows = [];
    const add = (level, key, room, text, advice, item) => rows.push({ level, key, room, text, advice, p: item.p, terminalId: item.terminal || null, raw: item });
    for (const c of report.clashes || []) {
      const [a, b] = (c.pipes || []).map(pipeName), room = roomAt(c.p), hit = c.clearance_mm < 0;
      add(hit ? 'fix' : 'check', `clash|${[...(c.pipes || [])].sort()}`, room, `${a}和${b}${hit ? '撞在一起' : '离得太近'}`, '挪开其中一个点位，或改一根管的走向', c);
    }
    for (const c of report.space_issues || []) {
      const kind = String(c.kind), room = roomAt(c.p), name = pipeName(c.pipe);
      if (/家具/.test(kind)) {
        const { use } = serves(c.pipe), what = furniture.get(c.element) || '家具';
        add('tip', `furniture|${room}`, room, `${use || '点位'}在${what}后面`, '确认装好家具后还用得到', c);
      } else if (/露明|橫走|横走/.test(kind)) {
        add('check', `bare|${room}|${c.pipe}`, room, `${name}有一段露在外面`, '包管，或把点位移到有吊顶、有墙的一侧', c);
      } else if (/陽台給水|阳台给水/.test(kind)) {
        add('check', `balcony|${room}|${c.pipe}`, room, `${name}没有走地面`, '阳台没有吊顶，水管要走地面或包管', c);
      } else if (/樓板|楼板/.test(kind)) {
        add('check', `slab|${room}|${c.pipe}`, room, `${name}要穿过楼板`, '找平层放不下，需抬高地面或走楼下（同层排水另议）', c);
      } else if (/承重柱|梁/.test(kind)) {
        add('fix', `structure|${room}|${c.pipe}|${c.element}`, room, `${name}穿到${/柱/.test(kind) ? '承重柱' : '梁'}`, '挪动点位，让管线绕开', c);
      } else if (/設備|设备/.test(kind)) {
        add('check', `equipment|${room}|${c.pipe}`, room, `${name}贴着电箱或热水器`, '把点位或设备错开一些', c);
      } else if (/吊頂|吊顶/.test(kind)) {
        add('check', `ceiling|${room}|${c.pipe}`, room, `${name}碰到吊顶板`, '降低吊顶，或把点位往墙里移', c);
      } else {
        add('check', `space|${kind}|${room}|${c.pipe}`, room, `${name}的位置不够`, '挪动点位', c);
      }
    }
    for (const c of report.slope_issues || []) add('fix', `slope|${c.pipe}`, roomAt(c.p), `${pipeName(c.pipe)}坡度不够，水排不走`, '把立管或洁具移近一些', c);
    for (const c of report.network_issues || []) {
      const what = uses.get(c.terminal) || (c.pipe && pipeName(c.pipe)) || '有一处管线';
      add('fix', `net|${c.terminal || c.pipe}`, roomAt(c.p), `${what.replace(/^.+?·/, '')}没有接通`, '挪动这个点位后重新计算', c);
    }
    for (const c of report.support_issues || []) add('tip', 'support', roomAt(c.p), '有管卡的吊杆离别的管太近', '安装时现场错开', c);
    for (const c of (report.bend_issues || []).filter(b => b.status === 'geometry')) add('tip', 'bend', roomAt(c.p), '有弯头之间的直段偏短', '安装时用小半径弯头', c);
    return rows;
  }

  /** [{ level: 'fix'|'check'|'tip', room, text, advice, count, p, terminalId }], worst first, one row per place. */
  function describe(report, scene) {
    if (!report) return [];
    const merged = new Map();
    for (const row of rowsOf(report, scene)) {
      const seen = merged.get(row.key);
      if (!seen) { merged.set(row.key, { ...row, count: 1, texts: new Set([row.text]) }); continue; }
      seen.count += 1;
      seen.texts.add(row.text);
      if (LEVEL[row.level] < LEVEL[seen.level]) seen.level = row.level;
    }
    return [...merged.values()].map(({ texts, key, raw, ...row }) => {
      const list = [...texts];
      const text = list.length > 1 ? `${list.slice(0, 3).join('；')}${list.length > 3 ? ` 等 ${list.length} 处` : ''}` : list[0];
      return { ...row, text };
    }).sort((a, b) => LEVEL[a.level] - LEVEL[b.level] || String(a.room).localeCompare(String(b.room), 'zh-CN'));
  }

  const count = rows => ({ fix: rows.filter(r => r.level === 'fix').length, check: rows.filter(r => r.level === 'check').length, tip: rows.filter(r => r.level === 'tip').length });

  return { describe, count };
})();
