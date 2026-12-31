"""Self-contained local offline 3D MEP HTML exporter (zero external/sister-repo dependencies).

Packages ATLAS Workbench's own localized Three.js + OrbitControls + furn-3d.js + mep-3d.js
and the solved Chinotto v03 scene/report into a single standalone `.html` file that opens
directly via `file://` in any modern browser without a server or internet connection.
"""
from __future__ import annotations

import base64
import html
import json
import re
from pathlib import Path
from typing import Any

STATIC_DIR = Path(__file__).resolve().parent / 'static'
VENDOR_DIR = STATIC_DIR / 'vendor'


def _b64_js(text: str) -> str:
    return 'data:text/javascript;base64,' + base64.b64encode(text.encode('utf-8')).decode('ascii')


def _build_import_map() -> str:
    three_core = (VENDOR_DIR / 'three.core.min.js').read_text(encoding='utf-8')
    three_mod = (VENDOR_DIR / 'three.module.min.js').read_text(encoding='utf-8').replace(
        'from"./three.core.min.js"', 'from"atlas-three-core"'
    )
    orbit = (VENDOR_DIR / 'OrbitControls.js').read_text(encoding='utf-8').replace(
        "from './three.module.min.js'", "from 'atlas-three'"
    )
    furn3d = (STATIC_DIR / 'furn-3d.js').read_text(encoding='utf-8').replace(
        "from '/vendor/three.module.min.js'", "from 'atlas-three'"
    )
    mep3d = (
        (STATIC_DIR / 'mep-3d.js')
        .read_text(encoding='utf-8')
        .replace("from '/vendor/three.module.min.js'", "from 'atlas-three'")
        .replace("from '/vendor/OrbitControls.js'", "from 'atlas-orbit'")
        .replace("from '/furn-3d.js'", "from 'atlas-furn-3d'")
    )
    imap = {
        'imports': {
            'atlas-three-core': _b64_js(three_core),
            'atlas-three': _b64_js(three_mod),
            'atlas-orbit': _b64_js(orbit),
            'atlas-furn-3d': _b64_js(furn3d),
            'atlas-mep-3d': _b64_js(mep3d),
        }
    }
    return json.dumps(imap, ensure_ascii=True)


def render_standalone_html(viewer_data: dict[str, Any], project_name: str = '三维机电模型') -> str:
    """Render a standalone, offline-openable 3D MEP coordination & QTO HTML report."""
    entries = viewer_data.get('entries') or []
    entry = entries[0] if entries else {}
    scene = entry.get('scene') or viewer_data.get('scene') or {}
    report = entry.get('report') or viewer_data.get('report') or {}
    systems = viewer_data.get('systems') or {}
    catalog = viewer_data.get('catalog') or {}
    engine = str(report.get('engine') or viewer_data.get('name') or 'Chinotto v03')

    payload = {
        'scene': scene,
        'report': report,
        'systems': systems,
        'catalog': catalog,
        'projectName': project_name,
        'engine': engine,
    }
    # Escape </script> defensively so embedded JSON can never prematurely close the script tag
    payload_json = json.dumps(payload, ensure_ascii=False).replace('</', '<\\/')
    import_map_json = _build_import_map()
    room_rules = (STATIC_DIR / 'home-rules.js').read_text(encoding='utf-8')      # furn-3d.js asks it what a room is
    tokens = re.search(r':root \{.*?\n\}', (STATIC_DIR / 'style.css').read_text(encoding='utf-8'), re.S)[0]      # the colours are defined once
    safe_title = html.escape(f'{project_name} · {engine} 离线三维机电检查模型')

    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{safe_title}</title>
<style>
  {tokens}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; height: 100%; background: var(--desk); color: var(--ink); font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Microsoft YaHei", sans-serif; overflow: hidden; }}
  .shell {{ display: grid; grid-template-rows: 48px 1fr; grid-template-columns: 1fr 310px; height: 100%; }}
  header {{ grid-column: 1 / -1; display: flex; align-items: center; gap: 8px; padding: 0 14px; background: var(--desk); border-bottom: 1px solid var(--line); overflow-x: auto; }}
  header h1 {{ font-size: 14px; margin: 0 10px 0 0; white-space: nowrap; font-weight: 600; }}
  .pill {{ font-size: 11px; padding: 2px 8px; border-radius: 999px; background: var(--tint); color: var(--soft); white-space: nowrap; }}
  .sep {{ width: 1px; height: 18px; background: var(--line); margin: 0 4px; flex: 0 0 auto; }}
  button {{ background: var(--sheet); color: var(--ink); border: 1px solid var(--line); border-radius: 6px; padding: 5px 10px; font-size: 12px; cursor: pointer; white-space: nowrap; }}
  button:hover {{ background: var(--tint); }}
  button[aria-pressed="true"] {{ border-color: var(--ink); font-weight: 600; }}
  .stage {{ position: relative; overflow: hidden; background: var(--sheet); }}
  #viewport {{ width: 100%; height: 100%; }}
  #labels {{ position: absolute; inset: 0; pointer-events: none; overflow: hidden; font-size: 11px; }}
  aside {{ background: var(--desk); border-left: 1px solid var(--line); padding: 12px; overflow-y: auto; display: flex; flex-direction: column; gap: 12px; }}
  .card {{ background: var(--sheet); border: 1px solid var(--line); border-radius: 8px; padding: 10px; }}
  .card h2 {{ margin: 0 0 8px; font-size: 12px; color: var(--soft); font-weight: 600; letter-spacing: 0.3px; }}
  .sys-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }}
  .sys-btn {{ display: flex; align-items: center; gap: 6px; font-size: 12px; padding: 5px 8px; text-align: left; }}
  .dot {{ width: 9px; height: 9px; border-radius: 50%; flex: 0 0 auto; }}
  table {{ width: 100%; border-collapse: collapse; font-size: 11px; }}
  th, td {{ padding: 4px 3px; border-bottom: 1px solid var(--line); text-align: left; }}
  th {{ color: var(--soft); font-weight: 500; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .issue {{ padding: 6px 8px; border-radius: 6px; background: var(--red-wash); margin-bottom: 6px; font-size: 11px; cursor: pointer; }}
  .issue:hover {{ background: var(--tint); }}
  .ok {{ color: var(--pine); font-size: 12px; }}
  .note {{ font-size: 11px; color: var(--soft); line-height: 1.5; }}
</style>
<script type="importmap">{import_map_json}</script>
<script>{room_rules}</script>
</head>
<body>
<div class="shell">
  <header>
    <h1 id="title">{html.escape(project_name)}</h1>
    <span class="pill" id="engine-pill">{html.escape(engine)}</span>
    <span class="sep"></span>
    <button id="btn-interior" aria-pressed="true">实景</button>
    <button id="btn-mep" aria-pressed="false">机电</button>
    <button id="btn-night" aria-pressed="false">夜景</button>
    <button id="btn-explode" aria-pressed="false">顶面展开</button>
    <button id="btn-top">顶视</button>
    <button id="btn-fit">重置视角</button>
    <button id="btn-png">保存截图</button>
  </header>
  <main class="stage">
    <div id="viewport"></div>
    <div id="labels"></div>
  </main>
  <aside>
    <div class="card">
      <h2>专业系统显隐</h2>
      <div class="sys-grid" id="sys-list"></div>
    </div>
    <div class="card">
      <h2>工程量统计（同源核算）</h2>
      <table>
        <thead><tr><th>系统</th><th class="num">管段</th><th class="num">净长 m</th><th class="num">支吊架</th></tr></thead>
        <tbody id="qto-body"></tbody>
      </table>
    </div>
    <div class="card">
      <h2 id="issue-title">规范审计</h2>
      <div id="issue-list"></div>
    </div>
    <div class="card">
      <h2>说明</h2>
      <div class="note" id="notes"></div>
    </div>
  </aside>
</div>
<script id="atlas-payload" type="application/json">{payload_json}</script>
<script type="module">
import Mep3D from 'atlas-mep-3d';

const payload = JSON.parse(document.getElementById('atlas-payload').textContent);
const $ = id => document.getElementById(id);

Mep3D.mount($('viewport'), $('labels'), {{}});
Mep3D.loadData(payload, {{ resetCamera: true }});
Mep3D.setActive(true);

const state = {{ style: 'interior', night: false, explode: false }};
function syncStyle() {{
  $('btn-interior').setAttribute('aria-pressed', String(state.style === 'interior'));
  $('btn-mep').setAttribute('aria-pressed', String(state.style === 'mep'));
  Mep3D.setDisplayOptions({{ style: state.style, night: state.night, explode: state.explode }});
}}
$('btn-interior').onclick = () => {{ state.style = 'interior'; syncStyle(); }};
$('btn-mep').onclick = () => {{ state.style = 'mep'; syncStyle(); }};
$('btn-night').onclick = () => {{
  state.night = !state.night;
  $('btn-night').setAttribute('aria-pressed', String(state.night));
  syncStyle();
}};
$('btn-explode').onclick = () => {{
  state.explode = !state.explode;
  $('btn-explode').setAttribute('aria-pressed', String(state.explode));
  syncStyle();
}};
$('btn-top').onclick = () => Mep3D.setView('top');
$('btn-fit').onclick = () => Mep3D.setView('fit');
$('btn-png').onclick = () => {{
  const url = Mep3D.capturePng(payload.projectName || '三维机电');
  if (!url) return;
  const a = document.createElement('a');
  a.href = url;
  a.download = (payload.projectName || 'mep-3d') + '.png';
  a.click();
}};

// System toggles
const mask = {{}};
const sysDefs = Object.assign({{}}, Mep3D.DEFAULT_SYSTEMS, payload.systems || {{}});
const sysList = $('sys-list');
for (const key of ['cold', 'hot', 'drain', 'power', 'data', 'lighting']) {{
  const label = (sysDefs[key] || [key])[0], color = Mep3D.systemPaint(key);
  mask[key] = true;
  const btn = document.createElement('button');
  btn.className = 'sys-btn';
  btn.setAttribute('aria-pressed', 'true');
  btn.innerHTML = `<span class="dot" style="background:${{color}}"></span><span>${{label}}</span>`;
  btn.onclick = () => {{
    mask[key] = !mask[key];
    btn.setAttribute('aria-pressed', String(mask[key]));
    Mep3D.setLayerMask(mask);
  }};
  sysList.appendChild(btn);
}}

// Quantities table
const qtoBody = $('qto-body');
const qs = payload.report?.quantities || [];
let totalM = 0;
for (const q of qs) {{
  totalM += Number(q.centerline_m || 0);
  const tr = document.createElement('tr');
  tr.innerHTML = `<td>${{q.name || q.system}}</td><td class="num">${{q.pipe_count || 0}}</td><td class="num">${{Number(q.centerline_m || 0).toFixed(1)}}</td><td class="num">${{q.support_count || 0}}</td>`;
  qtoBody.appendChild(tr);
}}
const trTot = document.createElement('tr');
trTot.innerHTML = `<td><b>合计</b></td><td></td><td class="num"><b>${{totalM.toFixed(1)}}</b></td><td></td>`;
qtoBody.appendChild(trTot);

// Issues
const issues = Mep3D.getIssues() || [];
$('issue-title').textContent = `规范审计（${{issues.length}} 项）`;
const iBox = $('issue-list');
if (!issues.length) {{
  iBox.innerHTML = '<div class="ok">全部核查通过（0 项问题）</div>';
}} else {{
  issues.forEach((it, idx) => {{
    const div = document.createElement('div');
    div.className = 'issue';
    div.textContent = `${{idx + 1}}. [${{it.kind || it.category || '核查'}}] ${{it.title || it.label || it.pipe || ''}}`;
    div.onclick = () => Mep3D.focusIssue(idx);
    iBox.appendChild(div);
  }});
}}

$('notes').textContent = (payload.scene?.pending || []).join('；') || '本文件为纯本地离线三维检查模型，无需联网或后台服务即可直接打开。';
</script>
</body>
</html>
"""
