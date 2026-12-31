"""Run the CAD workbench on a loopback address."""
from argparse import ArgumentParser
import base64
from hashlib import sha256
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit
import webbrowser

from room_image import render_image
from recognition import DrawingError, analyze
from project_store import MAX_REQUEST, delete_project, list_projects, load_project, save_project
from quote import quantities
from quote_book import load_prices, save_prices, workbook
from ai_bridge import ai_status
from ai_trainer import TRAINER, delete_sample, save_sample, set_active_model
from citron_bridge import citron_status, run_citron_layout, warm_citron
from mep_bridge import MEP_STORE, build_preview_scene, mep_status, solve_mep
from export import export_dxf
from merge import merge_spaces
from room_derivation import derive_rooms
from room_edit import edit_rooms
from layout_settle import settle_layout
from wall_cut import preview_cuts
from wall_segments import segment_walls
from production import (
    construction_set, furniture_catalog, furniture_piece_geometry,
    layout_base, layout_check, layout_draft, rebuild_record,
)
from sheets import DRAFT_SHEET_TITLES

STATIC = Path(__file__).with_name('static')
ASSETS = {'/room-shots.js': ('room-shots.js', 'text/javascript; charset=utf-8'),
          '/': ('index.html', 'text/html; charset=utf-8'),
          '/style.css': ('style.css', 'text/css; charset=utf-8'),
          '/favicon.svg': ('favicon.svg', 'image/svg+xml'),
          '/samples/furniture.webp': ('samples/furniture.webp', 'image/webp'),
          '/samples/switches.webp': ('samples/switches.webp', 'image/webp'),
          '/samples/floor.webp': ('samples/floor.webp', 'image/webp'),
          '/home-rules.js': ('home-rules.js', 'text/javascript; charset=utf-8'),
          '/corrections.js': ('corrections.js', 'text/javascript; charset=utf-8'),
          '/wall-plan.js': ('wall-plan.js', 'text/javascript; charset=utf-8'),
          '/building-model.js': ('building-model.js', 'text/javascript; charset=utf-8'),
          '/wall-workflow.js': ('wall-workflow.js', 'text/javascript; charset=utf-8'),
          '/layout-engine.js': ('layout-engine.js', 'text/javascript; charset=utf-8'),
          '/mep-engine.js': ('mep-engine.js', 'text/javascript; charset=utf-8'),
          '/furn-3d.js': ('furn-3d.js', 'text/javascript; charset=utf-8'),
          '/mep-3d.js': ('mep-3d.js', 'text/javascript; charset=utf-8'),
          '/project-store.js': ('project-store.js', 'text/javascript; charset=utf-8'),
          '/mep-issues.js': ('mep-issues.js', 'text/javascript; charset=utf-8'),
          '/mep-edits.js': ('mep-edits.js', 'text/javascript; charset=utf-8'),
          '/mep-stage.js': ('mep-stage.js', 'text/javascript; charset=utf-8'),
          '/desk.js': ('desk.js', 'text/javascript; charset=utf-8'),
          '/sheet-table.js': ('sheet-table.js', 'text/javascript; charset=utf-8'),
          '/construction-export.js': ('construction-export.js', 'text/javascript; charset=utf-8'),
          '/production.js': ('production.js', 'text/javascript; charset=utf-8'),
          '/feature-geometry.js': ('feature-geometry.js', 'text/javascript; charset=utf-8'),
          '/room-tools.js': ('room-tools.js', 'text/javascript; charset=utf-8'),
          '/quote.js': ('quote.js', 'text/javascript; charset=utf-8'),
          '/finish-stage.js': ('finish-stage.js', 'text/javascript; charset=utf-8'),
          '/ai-trainer.js': ('ai-trainer.js', 'text/javascript; charset=utf-8'),
          '/app.js': ('app.js', 'text/javascript; charset=utf-8')}
MAX_UPLOAD = 64 * 1024**2
ENGINE = threading.Lock()  # the existing DXF reader stores its last diagnostics globally
PRODUCTION = {
    '/api/workflow-base': (layout_base, 'application/dxf'),
    '/api/workflow-layout': (layout_draft, 'application/json; charset=utf-8'),
    '/api/workflow-check': (layout_check, 'application/json; charset=utf-8'),
    '/api/workflow-rebuild-record': (rebuild_record, 'application/json; charset=utf-8'),
    '/api/workflow-set': (construction_set, 'application/json; charset=utf-8'),
}
PRODUCTION_ENGINE = threading.Lock()
QUOTE = {
    '/api/quote': (quantities, 'application/json; charset=utf-8'),
    '/api/quote-prices': (save_prices, 'application/json; charset=utf-8'),
    '/api/quote-xlsx': (workbook, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
}
MEP_LOCK = threading.Lock()
VENDOR_MIME = {
    '.html': 'text/html; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.txt': 'text/plain; charset=utf-8',
}


def user_name():
    """Name of the person at this computer, offered as the default signer of a drawing set (always editable)."""
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_gecos.split(',')[0].strip()
    except (ImportError, KeyError):
        return ''


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(150)
        super().setup()

    def log_message(self, *args):
        pass

    def response_headers(self, status, content_type, length=None, *, csp=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        if length is not None:
            self.send_header('Content-Length',str(length))
        else:
            self.send_header('Connection','close')
            self.close_connection=True
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', csp or (
                         "default-src 'self'; img-src 'self' data: blob:; frame-src 'self'; object-src 'none'; "
                         "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"))
        self.end_headers()

    def send(self, status, body, content_type='application/json; charset=utf-8', *, csp=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=True, allow_nan=False).encode('ascii')
        self.response_headers(status, content_type, len(body), csp=csp)
        self.wfile.write(body)

    def send_event(self, kind, **payload):
        line = json.dumps({'type':kind,**payload},ensure_ascii=True,allow_nan=False)
        self.wfile.write(line.encode('ascii') + b'\n')
        self.wfile.flush()

    def allowed(self):
        hosts = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
        host = self.headers.get('Host')
        origin = self.headers.get('Origin')
        return host in hosts and (not origin or origin == f'http://{host}')

    def do_GET(self):
        if not self.allowed():
            return self.send(HTTPStatus.FORBIDDEN, {'error': '仅允许从本机工作台访问。'})
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == '/api/room-image':
            return self.send(HTTPStatus.OK, {'enabled': bool(os.getenv('OPENAI_API_KEY'))})
        if path == '/api/engine-status':
            st = ai_status()
            st['citron'] = citron_status()
            st['mep'] = mep_status()
            st['userName'] = user_name()
            return self.send(HTTPStatus.OK, st)
        if path == '/api/quote-prices':
            return self.send(HTTPStatus.OK, load_prices())
        if path == '/api/projects':
            return self.send(HTTPStatus.OK, {'projects': list_projects()})
        if path == '/api/project':
            try:
                return self.send(HTTPStatus.OK, load_project((parse_qs(parsed.query).get('id') or [''])[0]))
            except DrawingError as exc:
                return self.send(HTTPStatus.NOT_FOUND, {'error': str(exc)})
            except (OSError, ValueError):
                return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': '项目文件已损坏，打不开。'})
        if path == '/api/citron-status':
            return self.send(HTTPStatus.OK, citron_status())
        if path == '/api/mep-status':
            return self.send(HTTPStatus.OK, mep_status())
        if path.startswith('/api/mep-export-'):
            result = MEP_STORE.snapshot((parse_qs(parsed.query).get('version') or [''])[0])
            if result is None:
                return self.send(HTTPStatus.CONFLICT, {'error': '服务端的三维机电结果已被另一次求解更新，请重新求解后再导出。'})
            if path == '/api/mep-export-csv':
                if not result.csv_text:
                    return self.send(HTTPStatus.NOT_FOUND, {'error': '尚未生成三维机电工程量。'})
                return self.send(HTTPStatus.OK, result.csv_text.encode('utf-8'), 'text/csv; charset=utf-8')
            if path == '/api/mep-export-html':
                try:
                    html_out = MEP_STORE.get_or_render_standalone_html(result)
                except RuntimeError as exc:
                    return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': str(exc)})
                if not html_out:
                    return self.send(HTTPStatus.NOT_FOUND, {'error': '尚未生成离线三维检查模型。'})
                return self.send(HTTPStatus.OK, html_out.encode('utf-8'), 'text/html; charset=utf-8')
            if path == '/api/mep-export-case':
                if not result.case_data:
                    return self.send(HTTPStatus.NOT_FOUND, {'error': '尚未生成 construction-case/1 数据。'})
                body = json.dumps(result.case_data, ensure_ascii=False, indent=2).encode('utf-8')
                return self.send(HTTPStatus.OK, body, 'application/json; charset=utf-8')
        if path.startswith('/vendor/'):
            return self.serve_vendor(path)
        if path == '/api/ai-state':
            return self.send(HTTPStatus.OK, TRAINER.snapshot())
        if path == '/api/catalog':
            return self.send(HTTPStatus.OK, furniture_catalog())
        if path == '/api/catalog-piece':
            name = (parse_qs(parsed.query).get('name') or [''])[0]
            try:
                return self.send(HTTPStatus.OK, furniture_piece_geometry(name))
            except DrawingError as exc:
                return self.send(HTTPStatus.NOT_FOUND, {'error': str(exc)})
        if path in ASSETS:
            asset, content_type = ASSETS[path]
            return self.send(HTTPStatus.OK, (STATIC / asset).read_bytes(), content_type)
        return self.send(HTTPStatus.NOT_FOUND, {'error': '找不到页面。'})

    def serve_vendor(self, path):
        vendor_root = (STATIC / 'vendor').resolve()
        rel = path[len('/vendor/'):].lstrip('/')
        target = (vendor_root / rel).resolve()
        try:
            target.relative_to(vendor_root)
        except ValueError:
            return self.send(HTTPStatus.FORBIDDEN, {'error': '非法路径。'})
        if not target.is_file():
            return self.send(HTTPStatus.NOT_FOUND, {'error': '找不到前端依赖资源。'})
        ctype = VENDOR_MIME.get(target.suffix.lower(), 'application/octet-stream')
        return self.send(HTTPStatus.OK, target.read_bytes(), ctype)

    def do_POST(self):
        if not self.allowed() or self.headers.get('X-CAD-Workbench') != '1':
            return self.send(HTTPStatus.FORBIDDEN, {'error': '仅允许从本机工作台提交图面。'})
        ai_routes = ('/api/ai-save-sample', '/api/ai-train', '/api/ai-stop', '/api/ai-select-model', '/api/ai-delete-sample')
        if self.path not in PRODUCTION and self.path not in QUOTE and self.path not in ('/api/room-image', '/api/project-save', '/api/project-delete', '/api/analyze', '/api/export-dxf', '/api/merge-spaces', '/api/wall-cut', '/api/wall-segments', '/api/derive-rooms', '/api/edit-rooms', '/api/settle-layout', '/api/citron-layout', '/api/mep-preview', '/api/mep-solve') and self.path not in ai_routes:
            return self.send(HTTPStatus.NOT_FOUND, {'error': '找不到页面。'})
        try:
            size = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            size = 0
        if self.path in ai_routes:
            return self.run_ai_control(size)
        if self.path in PRODUCTION:
            return self.run_production(size)
        if self.path in ('/api/project-save', '/api/project-delete'):
            return self.run_project(size)
        if self.path in QUOTE:
            return self.run_quote(size)
        if not 0 < size <= MAX_UPLOAD:
            return self.send(HTTPStatus.BAD_REQUEST, {'error': '请选择 64 MB 以内的 DXF。'})
        if self.path != '/api/analyze':
            if size > 8 * 1024**2 or self.headers.get_content_type() != 'application/json':
                return self.send(HTTPStatus.BAD_REQUEST, {'error': '导出数据格式错误或超出上限。'})
            try:
                data = json.loads(self.rfile.read(size))
                if self.path == '/api/room-image':
                    return self.send(HTTPStatus.OK, render_image(data))
                if self.path == '/api/merge-spaces':
                    return self.send(HTTPStatus.OK, merge_spaces(data))
                if self.path == '/api/wall-cut':
                    return self.send(HTTPStatus.OK, preview_cuts(data))
                if self.path == '/api/wall-segments':
                    return self.send(HTTPStatus.OK, segment_walls(data))
                if self.path == '/api/derive-rooms':
                    warm_citron()                                 # furniture comes next: load its model meanwhile
                    return self.send(HTTPStatus.OK, derive_rooms(data))
                if self.path == '/api/edit-rooms':
                    return self.send(HTTPStatus.OK, edit_rooms(data))
                if self.path == '/api/settle-layout':
                    return self.send(HTTPStatus.OK, settle_layout(data))
                if self.path == '/api/citron-layout':
                    return self.send(HTTPStatus.OK, run_citron_layout(data))
                if self.path == '/api/mep-preview':
                    return self.send(HTTPStatus.OK, build_preview_scene(data))
                if self.path == '/api/mep-solve':
                    if not MEP_LOCK.acquire(blocking=False):
                        return self.send(HTTPStatus.SERVICE_UNAVAILABLE, {'error': '三维机电综合正在求解中，请稍候。'})
                    stream = self.headers.get('Accept') == 'application/x-ndjson'
                    started = False
                    try:
                        if stream:
                            self.response_headers(HTTPStatus.OK, 'application/x-ndjson; charset=utf-8')
                            started = True
                            def _on_prog(pct, label):
                                self.send_event('progress', pct=pct, label=label)
                            res = solve_mep(data, on_progress=_on_prog)
                            self.send_event('complete', data=res)
                            return
                        return self.send(HTTPStatus.OK, solve_mep(data))
                    except (DrawingError, RuntimeError, ValueError) as exc:
                        if started:
                            self.send_event('error', error=str(exc))
                            return
                        raise
                    finally:
                        MEP_LOCK.release()
                payload = export_dxf(data, self.headers.get('X-Drawing-Unit', 'mm'))
                return self.send(HTTPStatus.OK, payload, 'application/dxf')
            except (DrawingError, RuntimeError, ValueError, OverflowError, RecursionError) as exc:
                message = str(exc) if isinstance(exc, (DrawingError, RuntimeError)) else '导出数据无效。'
                return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': message})
            except (TimeoutError, BrokenPipeError, ConnectionResetError):
                return
        if self.headers.get_content_type() != 'application/octet-stream':
            return self.send(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {'error': '请提供 DXF 文件。'})
        self.run_analysis(size)

    def run_project(self, size):
        if not 0 < size <= MAX_REQUEST or self.headers.get_content_type() != 'application/json':
            return self.send(HTTPStatus.BAD_REQUEST, {'error': '项目数据超出上限。'})
        try:
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise DrawingError('项目数据无效。')
            return self.send(HTTPStatus.OK, save_project(data) if self.path == '/api/project-save' else delete_project(data))
        except DrawingError as exc:
            return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': str(exc)})
        except (ValueError, RecursionError):
            return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': '项目数据无效。'})
        except OSError as exc:
            return self.send(HTTPStatus.INSUFFICIENT_STORAGE, {'error': f'无法写入磁盘：{exc.strerror or exc}'})

    def run_quote(self, size):
        if not 0 < size <= 8 * 1024**2 or self.headers.get_content_type() != 'application/json':
            return self.send(HTTPStatus.BAD_REQUEST, {'error': '报价数据格式错误或超出上限。'})
        run, content_type = QUOTE[self.path]
        try:
            return self.send(HTTPStatus.OK, run(json.loads(self.rfile.read(size))), content_type)
        except DrawingError as exc:
            return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': str(exc)})
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': '报价数据无效。'})
        except OSError as exc:
            return self.send(HTTPStatus.INSUFFICIENT_STORAGE, {'error': f'无法写入磁盘：{exc.strerror or exc}'})

    def run_production(self, size):
        if not 0 < size <= 96 * 1024**2 or self.headers.get_content_type() != 'application/json':
            return self.send(HTTPStatus.BAD_REQUEST, {'error': '工作流输入格式错误或超出上限。'})
        # queue instead of refusing: the page prepares the next sheet in the background while the user keeps working
        if not PRODUCTION_ENGINE.acquire(timeout=120):
            return self.send(HTTPStatus.SERVICE_UNAVAILABLE, {'error': '另一份图面正在生成，请稍后重试。'})
        try:
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise DrawingError('工作流数据格式无效。')
            run, content_type = PRODUCTION[self.path]
            if self.path == '/api/workflow-set' and self.headers.get('Accept') == 'application/x-ndjson':
                return self.stream_set(data)
            result = run(data)
            return self.send(HTTPStatus.OK, result, content_type)
        except DrawingError as exc:
            return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': str(exc)})
        except (ValueError, OverflowError, RecursionError):
            return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': '工作流输入含无效数据。'})
        except (TimeoutError, BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            import traceback
            traceback.print_exc()
            return self.send(HTTPStatus.INTERNAL_SERVER_ERROR, {'error': '出图中断。请查看本机服务日志。'})
        finally:
            PRODUCTION_ENGINE.release()

    def stream_set(self, data):
        """The drawing set takes most of a minute: report every finished sheet while it is being drawn."""
        self.response_headers(HTTPStatus.OK, 'application/x-ndjson; charset=utf-8')
        self.send_event('start', titles=list(DRAFT_SHEET_TITLES))
        try:
            result = construction_set(data, on_progress=lambda jobs, total: self.send_event('progress', done=len(jobs), total=total, jobs=jobs),
                                      on_sheet=lambda picture: self.send_event('sheet', **picture))
        except DrawingError as exc:
            return self.send_event('error', error=str(exc))
        except (BrokenPipeError, ConnectionResetError):
            raise
        except Exception:
            import traceback
            traceback.print_exc()
            return self.send_event('error', error='出图中断。请查看本机服务日志。')
        self.send_event('complete', data=result)

    def run_ai_control(self, size):
        if size > 96 * 1024**2 or (size > 0 and self.headers.get_content_type() != 'application/json'):
            return self.send(HTTPStatus.BAD_REQUEST, {'error': 'AI 调教请求格式错误或超出上限。'})
        try:
            data = json.loads(self.rfile.read(size)) if size > 0 else {}
            if self.path == '/api/ai-save-sample':
                b64 = data.get('dxfBase64') or ''
                if not b64:
                    raise DrawingError('缺少原 DXF 图纸数据。')
                dxf_bytes = base64.b64decode(b64)
                saved = save_sample(data.get('filename') or 'drawing.dxf', dxf_bytes, data)
                train_res = None
                if data.get('autoTrain', True):
                    train_res = TRAINER.request_train(
                        preset=data.get('preset', 'balanced'),
                        epochs=int(data.get('epochs') or 8),
                    )
                return self.send(HTTPStatus.OK, {
                    'ok': True,
                    'saved': saved,
                    'train': train_res,
                    'state': TRAINER.snapshot(),
                })
            if self.path == '/api/ai-train':
                return self.send(HTTPStatus.OK, TRAINER.request_train(
                    preset=data.get('preset', 'balanced'),
                    epochs=int(data.get('epochs') or 8),
                ))
            if self.path == '/api/ai-stop':
                return self.send(HTTPStatus.OK, TRAINER.stop())
            if self.path == '/api/ai-select-model':
                res = set_active_model(str(data.get('model') or ''))
                return self.send(HTTPStatus.OK, {**res, 'state': TRAINER.snapshot(), 'engineStatus': ai_status()})
            if self.path == '/api/ai-delete-sample':
                res = delete_sample(str(data.get('stem') or ''))
                return self.send(HTTPStatus.OK, {**res, 'state': TRAINER.snapshot()})
            return self.send(HTTPStatus.NOT_FOUND, {'error': '未知接口。'})
        except (DrawingError, ValueError) as exc:
            return self.send(HTTPStatus.UNPROCESSABLE_ENTITY, {'error': str(exc)})
        except Exception as exc:
            return self.send(HTTPStatus.INTERNAL_SERVER_ERROR, {'error': f'AI 调教操作失败：{exc}'})

    def run_analysis(self, size):
        if not ENGINE.acquire(blocking=False):
            return self.send(HTTPStatus.SERVICE_UNAVAILABLE, {'error': '正在识别另一份图面，请稍后重试。'})
        stream = self.headers.get('Accept') == 'application/x-ndjson'
        started = False

        def fail(status, message):
            if started:
                self.send_event('error',error=message)
            else:
                self.send(status,{'error':message})

        try:
            with tempfile.TemporaryDirectory(prefix='cad-workbench-') as folder:
                path = Path(folder) / 'drawing.dxf'
                data = self.rfile.read(size)
                if len(data) != size:
                    raise DrawingError('图面未完整传入，请重试。')
                path.write_bytes(data)
                fingerprint = sha256(data).hexdigest()
                if stream:
                    self.response_headers(HTTPStatus.OK,'application/x-ndjson; charset=utf-8')
                    started = True
                result = analyze(path, self.headers.get('X-Drawing-Unit', 'auto'),
                                 self.headers.get('X-Drawing-Scope', ''),
                                 self.headers.get('X-Drawing-Region'),
                                 on_preview=(lambda data:self.send_event('preview',data=data)) if stream else None,
                                 engine='ai' if self.headers.get('X-Drawing-Engine') == 'ai' else 'hybrid',
                                 prefer=self.headers.get('X-Drawing-Prefer', ''))
            result['source'] = fingerprint
            if stream:
                self.send_event('complete',data=result)
            else:
                self.send(HTTPStatus.OK, result)
        except DrawingError as exc:
            fail(HTTPStatus.UNPROCESSABLE_ENTITY,str(exc))
        except (TimeoutError, BrokenPipeError, ConnectionResetError):
            return
        except Exception:
            import traceback
            traceback.print_exc()
            fail(HTTPStatus.INTERNAL_SERVER_ERROR,'识别中断。请试用单张平面 DXF，或查看终端日志。')
        finally:
            ENGINE.release()


class WorkbenchServer(ThreadingHTTPServer):
    # the page asks for a dozen files at once; the default backlog of 5 refused some of them and left a page with a
    # missing script, i.e. a workbench that opens but does not react
    request_queue_size = 128
    daemon_threads = True


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8780)
    parser.add_argument('--open', action='store_true', help='打开默认浏览器')
    args = parser.parse_args()
    with WorkbenchServer(('127.0.0.1', args.port), Handler) as server:
        url = f'http://127.0.0.1:{server.server_port}'
        print(f'CAD 自动化工作台：{url}（Ctrl+C 停止）', flush=True)
        if args.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
