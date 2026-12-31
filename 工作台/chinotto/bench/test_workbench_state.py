"""Front-end state regression: manual Stage 4 edits, ids, undo, save state and room names.

Runs the real `static/*.js` files in macOS JavaScriptCore (no Node, no browser) through test_workbench_state.js, then
checks the matching server side: room naming, outlet ids and export versions.

Usage: .venv/bin/python -B 工作台/chinotto/bench/test_workbench_state.py
"""
from __future__ import annotations

from pathlib import Path
import subprocess
import sys

BENCH = Path(__file__).resolve().parent
WORKBENCH = BENCH.parents[1]
STATIC = WORKBENCH / 'static'
JSC = '/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc'
SCRIPTS = ('home-rules.js', 'feature-geometry.js', 'corrections.js', 'wall-plan.js', 'building-model.js', 'layout-engine.js',
           'mep-engine.js', 'mep-edits.js', 'mep-stage.js')

for folder in (WORKBENCH.parent / 'tools', WORKBENCH):
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))

from home_rules import display_names  # noqa: E402
import mep_bridge  # noqa: E402


def test_frontend() -> None:
    # jsc garbles non-ASCII arguments: run inside static/ with relative ASCII paths
    files = [*SCRIPTS, '../chinotto/bench/test_workbench_state.js']
    run = subprocess.run([JSC, *files], cwd=STATIC, capture_output=True, encoding='utf-8', timeout=60)
    print(run.stdout.strip())
    assert run.returncode == 0 and 'ALL WORKBENCH STATE TESTS PASSED' in run.stdout, run.stderr or 'front-end state regression failed'


def test_server_names_match_frontend() -> None:
    shown = lambda names: display_names((n, 'room') for n in names)
    names = shown(['次卧', '次卧', '次卧2', '新空间 1', '新空间 1'])
    assert names == ['次卧', '次卧3', '次卧2', '新空间 1', '新空间 1-2'], names
    assert shown(names) == names
    print('[PASS] server room names follow the same rule')


def test_duplicate_outlet_ids_are_kept() -> None:
    room = {'kind': 'room', 'name': '客厅', 'points': [[0, 0], [6000, 0], [6000, 4000], [0, 4000]]}
    outlet = {'id': 'EL-U7', 'asset': 'EL-03', 'system': 'power', 'role': 'outlet', 'device_type': 'socket', 'facing': [0, 1]}
    case = mep_bridge.build_construction_case({'features': [room], 'mepSpec': {'terminals': [
        {**outlet, 'p': [1000, 25, 350]}, {**outlet, 'p': [3000, 25, 350]},
    ]}})
    ids = [t['id'] for t in case['terminals']]
    assert ids == ['EL-U7', 'EL-U7-2'], ids
    print('[PASS] outlets sharing an id both reach the 3D case')


def test_export_version() -> None:
    store = mep_bridge.MepStore()
    v = store.save(project_name='x', case_data={}, viewer_data={}, csv_text='', summary={})
    assert store.is_version('') and store.is_version(str(v)) and not store.is_version(str(v + 1))
    from unittest.mock import patch

    def render(data, name):
        store.save(project_name='B', case_data={'id': 'B'}, viewer_data={}, csv_text='B', summary={})
        return name

    with patch.object(mep_bridge, 'render_standalone_html', side_effect=render):
        assert store.get_or_render_standalone_html(store.snapshot(str(v))) == 'x'
    assert store.snapshot(str(v)) is None
    current = store.snapshot(str(v + 1))
    with patch.object(mep_bridge, 'render_standalone_html', return_value='B'):
        assert store.get_or_render_standalone_html(current) == current.csv_text == current.case_data['id'] == 'B'
    print('[PASS] export refuses a result that is not the requested version')


if __name__ == '__main__':
    test_frontend()
    test_server_names_match_frontend()
    test_duplicate_outlet_ids_are_kept()
    test_export_version()
    print('\nALL WORKBENCH STATE CHECKS PASSED.')
