"""End-to-end standalone smoke & regression gate for ATLAS Workbench + Chinotto v03.

Verifies:
1. Workbench HTTP server boots and serves all core UI + localized Three.js vendor assets
   even when the optional sibling `智能建造系統` directory is completely absent.
2. Chinotto v03 meets strict regression gates on `case_test` and `case_apt112`.

Usage:
  .venv/bin/python -B 工作台/chinotto/bench/smoke_workbench.py
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

BENCH_DIR = Path(__file__).resolve().parent
WORKBENCH_DIR = BENCH_DIR.parent.parent
CASES_DIR = BENCH_DIR / 'cases'

if str(WORKBENCH_DIR) not in sys.path:
    sys.path.insert(0, str(WORKBENCH_DIR))

import mep_bridge  # noqa: E402
import server  # noqa: E402
from chinotto import solve_case  # noqa: E402


def test_standalone_http() -> None:
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    port = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    opener = build_opener(ProxyHandler({}))
    try:
        for path in (
            '/',
            '/app.js',
            '/building-model.js',
            '/wall-workflow.js',
            '/production.js',
            '/mep-edits.js',
            '/mep-issues.js', '/room-tools.js',
            '/project-store.js',
            '/mep-stage.js',
            '/construction-export.js',
            '/mep-3d.js',
            '/furn-3d.js',
            '/vendor/three.module.min.js',
            '/vendor/three.core.min.js',
            '/vendor/OrbitControls.js',
            '/home-rules.js',
            '/api/engine-status',
            '/api/mep-status',
            '/api/citron-status',
        ):
            with opener.open(f'http://127.0.0.1:{port}{path}', timeout=5) as resp:
                body = resp.read()
                assert resp.status == 200, f'{path} -> HTTP {resp.status}'
                assert len(body) > 0, f'{path} -> empty body'
                if path == '/api/mep-status':
                    st = json.loads(body)
                    assert st['available'] is True
                    assert st['engine'] == 'chinotto'
                if path == '/vendor/OrbitControls.js':
                    assert b"from './three.module.min.js';" in body
        cat = mep_bridge._load_catalog()
        assert len(cat.get('profiles') or {}) >= 5, 'local pipe catalog missing profiles'

        # Verify 100% local offline 3D HTML export works with sister repo absent
        case = json.loads((CASES_DIR / 'case_test.json').read_text(encoding='utf-8'))
        solved = solve_case(case)
        mep_bridge.MEP_STORE.save(
            project_name='standalone-smoke',
            case_data=case,
            viewer_data=solved['viewerData'],
            csv_text=solved['csv'],
            summary={'engine': solved['engine']},
        )
        with opener.open(f'http://127.0.0.1:{port}/api/mep-export-html', timeout=10) as resp:
            html_blob = resp.read().decode('utf-8')
            assert resp.status == 200
            assert '<script type="importmap">' in html_blob
            assert 'atlas-mep-3d' in html_blob
            assert 'atlas-three-core' in html_blob
            assert len(html_blob) > 500_000
        with opener.open(f'http://127.0.0.1:{port}/api/mep-export-csv', timeout=5) as resp:
            csv_blob = resp.read().decode('utf-8')
            assert resp.status == 200 and len(csv_blob) > 100
        with opener.open(f'http://127.0.0.1:{port}/api/mep-export-case', timeout=5) as resp:
            case_blob = json.loads(resp.read().decode('utf-8'))
            assert resp.status == 200 and case_blob.get('schema') == 'construction-case/1'
        assert server.MAX_UPLOAD >= 64 * 1024**2, 'MAX_UPLOAD should allow >=64MB real CAD drawings'
        print(f'[PASS] Standalone HTTP + Three.js + local catalog + CSV/JSON/offline 3D HTML ({len(html_blob)//1024} KB, one engine)')
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_chinotto_gates() -> None:
    gates = {
        'test': {'max_clash': 0, 'max_net': 0, 'max_sup': 0, 'max_slope': 0, 'max_unrouted': 0, 'max_ms': 1200},
        'apt112': {'max_clash': 1, 'max_net': 0, 'max_sup': 0, 'max_slope': 0, 'max_unrouted': 0, 'max_ms': 1200},
    }
    for tag, lim in gates.items():
        case = json.loads((CASES_DIR / f'case_{tag}.json').read_text(encoding='utf-8'))
        t0 = time.perf_counter()
        res = solve_case(case)
        dt = (time.perf_counter() - t0) * 1000
        rep = res['report']
        cl = len(rep.get('clashes') or [])
        net = len(rep.get('network_issues') or [])
        sup = len(rep.get('support_issues') or [])
        slp = len(rep.get('slope_issues') or [])
        bnd = sum(1 for b in (rep.get('bend_issues') or []) if b.get('status') == 'geometry')
        unr = len(rep.get('unrouted') or [])
        print(f'[{tag}] {dt:.0f}ms clash={cl} net={net} sup={sup} slope={slp} bend={bnd} unrouted={unr}')
        assert cl <= lim['max_clash'], f'{tag} clash {cl} > {lim["max_clash"]}'
        assert net <= lim['max_net'], f'{tag} net {net} > {lim["max_net"]}'
        assert sup <= lim['max_sup'], f'{tag} sup {sup} > {lim["max_sup"]}'
        assert slp <= lim['max_slope'], f'{tag} slope {slp} > {lim["max_slope"]}'
        assert bnd == 0, f'{tag} bend {bnd} > 0'
        assert unr <= lim['max_unrouted'], f'{tag} unrouted {unr} > {lim["max_unrouted"]}'
        assert dt <= lim['max_ms'], f'{tag} runtime {dt:.0f}ms > {lim["max_ms"]}ms'
    print('[PASS] Chinotto v03 strict regression gates')


def test_workbench_geometry_and_mep_edges() -> None:
    import export as wb_export
    import merge as wb_merge
    import production as wb_prod
    import wall_cut as wb_wall_cut

    assert wb_prod.MAX_DXF >= 64 * 1024**2, 'production.MAX_DXF should allow >=64MB'

    # 1. export_dxf must tolerate solid=True on room/column/flue + heal micro self-intersections
    feats = [
        {'id': 'r1', 'kind': 'room', 'name': '客厅', 'solid': True, 'points': [[0, 0], [4000, 0], [4000, 3000], [0, 3000]]},
        {'id': 'r2', 'kind': 'room', 'name': '卫生间', 'solid': True, 'points': [[4000, 0], [6000, 0], [6000, 3000], [4000, 3000]]},
        {'id': 'w1', 'kind': 'wall', 'solid': True, 'points': [[0, 0], [6000, 0], [6000, 200], [3000, 200], [3000, 199.9], [2999.9, 200.1], [0, 200]]},
        {'id': 'c1', 'kind': 'column', 'solid': True, 'points': [[0, 0], [300, 0], [300, 300], [0, 300]]},
        {'id': 'f1', 'kind': 'flue', 'solid': True, 'points': [[5500, 0], [5900, 0], [5900, 400], [5500, 400]]},
    ]
    dxf_bytes = wb_export.export_dxf(feats, 'mm')
    assert len(dxf_bytes) > 1000

    # 2. merge_spaces heals <=3mm CAD floating gap
    merged = wb_merge.merge_spaces([
        [[0, 0], [3000, 0], [3000, 3000], [0, 3000]],
        [[3002, 0], [6000, 0], [6000, 3000], [3002, 3000]],
    ])
    assert len(merged['points']) >= 4

    # 3. wall_cut heals micro self-intersection
    cuts = wb_wall_cut.preview_cuts([{
        'wall': {'points': feats[2]['points'], 'holes': []},
        'cuts': [[[1000, -100], [2000, -100], [2000, 300], [1000, 300]]],
    }])
    assert len(cuts) == 1 and cuts[0]['removed'] and cuts[0]['remaining']

    # 4. mep_bridge handles empty terminals cleanly and honors bathDropM=0
    case0 = mep_bridge.build_construction_case({'features': feats, 'mepSpec': {'bathDropM': 0}})
    bath_sl = [sl for sl in case0['roof']['slabs'] if '卫生间' in sl.get('name', '')]
    assert bath_sl and abs(bath_sl[0]['slab'] - 2.95) < 1e-4, f'bathDropM=0 ignored: {bath_sl}'
    sol0 = mep_bridge.solve_mep({'features': feats, 'mepSpec': {'bathDropM': 0}})
    assert sol0['ok'] is True and len(sol0['scene']['pipes']) == 0
    print('[PASS] Workbench export/merge/wall_cut/mep_bridge edge cases')


if __name__ == '__main__':
    test_standalone_http()
    test_workbench_geometry_and_mep_edges()
    test_chinotto_gates()
