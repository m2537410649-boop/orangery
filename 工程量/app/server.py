"""工程量計算（水管）網頁版：本機伺服器，只聽 127.0.0.1，不連外網、不用 token。

    .venv/bin/python 工程量/app/server.py            # 然後打開 http://127.0.0.1:8770
（或雙擊專案資料夾裡的「打开工程量网页.command」）
"""
import glob, json, os, subprocess, sys, threading, time, traceback, uuid, math
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import unquote, urlparse
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE); sys.path.insert(0, HERE); sys.path.insert(0, ROOT)
import detect
PORT = int(os.environ.get('QTO_PORT', 8770))
UP = os.path.join(HERE, 'uploads'); OUT = os.path.join(ROOT, 'out'); STATIC = os.path.join(HERE, 'static')
os.makedirs(UP, exist_ok=True)
CACHE, JOBS = {}, {}
TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.png': 'image/png',
         '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', '.dxf': 'application/dxf'}


def analyze(path):
    st = os.stat(path); key = (path, st.st_mtime)
    if key not in CACHE: CACHE[key] = detect.analyze(path)
    return CACHE[key]


def recent():
    files = {}
    for f in glob.glob(os.path.join(UP, '*.dxf')): files[f] = os.path.getmtime(f)
    for c in glob.glob(os.path.join(ROOT, 'projects', '*.json')):
        try: p = json.load(open(c, encoding='utf-8')).get('dxf', '')
        except Exception: continue
        if p and not os.path.isabs(p): p = os.path.join(detect.paths.CAD, p)
        if p and os.path.exists(p): files[os.path.abspath(p)] = os.path.getmtime(p)
    return [{'path': p, 'name': os.path.basename(p), 'mtime': time.strftime('%m-%d %H:%M', time.localtime(t))} for p, t in sorted(files.items(), key=lambda kv: -kv[1])]


def run_job(jid, cfg_path):
    J = JOBS[jid]
    try:
        p = subprocess.Popen([sys.executable, '-u', os.path.join(ROOT, '算水管.py'), cfg_path], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in p.stdout: J['lines'].append(line.rstrip())
        p.wait(); J['code'] = p.returncode
        name = J['name']; sp = os.path.join(OUT, f'{name}_summary.json')
        if p.returncode == 0 and os.path.exists(sp): J['summary'] = json.load(open(sp, encoding='utf-8')); J['status'] = 'done'
        else: J['status'] = 'error'
    except Exception:
        J['lines'].append(traceback.format_exc()); J['status'] = 'error'


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, code, body, ctype='application/json; charset=utf-8', extra=None):
        b = body if isinstance(body, bytes) else (json.dumps(body, ensure_ascii=False, default=str) if not isinstance(body, str) else body).encode('utf-8')
        self.send_response(code); self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)

    def file(self, path, download=False):
        if not os.path.isfile(path): return self.send(404, {'error': '找不到文件'})
        ext = os.path.splitext(path)[1].lower()
        extra = {'Content-Disposition': "attachment; filename*=UTF-8''" + __import__('urllib.parse').parse.quote(os.path.basename(path))} if download else None
        self.send(200, open(path, 'rb').read(), TYPES.get(ext, 'application/octet-stream'), extra)

    def body(self):
        n = int(self.headers.get('Content-Length') or 0); return self.rfile.read(n) if n else b''

    def do_GET(self):
        u = urlparse(self.path); p = unquote(u.path)
        if p in ('/', '/index.html'): return self.file(os.path.join(STATIC, 'index.html'))
        if p.startswith('/static/'): return self.file(os.path.join(STATIC, os.path.basename(p)))
        if p.startswith('/out/'):
            f = os.path.join(OUT, os.path.basename(p)); return self.file(f, download=f.endswith(('.xlsx', '.dxf')))
        if p == '/api/files': return self.send(200, recent())
        if p.startswith('/api/job/'):
            J = JOBS.get(p.rsplit('/', 1)[1])
            if not J: return self.send(404, {'error': '没有这个任务'})
            return self.send(200, {k: J[k] for k in ('status', 'summary', 'name')} | {'lines': J['lines'][-40:], 'elapsed': round(time.time() - J['t0'])})
        self.send(404, {'error': 'not found'})

    def do_POST(self):
        p = urlparse(self.path).path
        try:
            if p == '/api/upload':
                name = os.path.basename(unquote(self.headers.get('X-Filename', 'drawing.dxf')))
                if not name.lower().endswith('.dxf'): return self.send(400, {'error': '要 DXF：在 AutoCAD 里另存为 DXF（2018 版）再拖进来'})
                dst = os.path.join(UP, name); open(dst, 'wb').write(self.body())
                return self.send(200, {'path': dst})
            q = json.loads(self.body() or b'{}')
            if p == '/api/analyze':
                path = q['path']
                if not os.path.isfile(path): return self.send(400, {'error': '找不到这个文件：' + path})
                a = analyze(path); return self.send(200, {k: v for k, v in a.items() if k != 'cfg'})
            if p == '/api/pick':                         # 加潔具：點的地方附近的線（不是牆）聚成一個框
                a = analyze(q['path']); D = detect.load(q['path']); x, y = q['x'], q['y']; r = q.get('r', 450)
                walls = set(detect.plan.wall_layers(D.ents)[0])
                E = [e for e in D.ents if e.layer not in walls and not e.text and e.pts and any(math.dist(pt, (x, y)) <= r for pt in e.pts)]
                if not E: return self.send(200, {'error': '这附近没有线（不算墙），点在洁具上面'})
                from collections import Counter
                ly = Counter(e.layer for e in E).most_common(1)[0][0]
                P = [pt for e in E if e.layer == ly for pt in e.pts if math.dist(pt, (x, y)) <= r]
                return self.send(200, {'layer': ly, 'near': [x, y], 'r': r, 'box': [min(t[0] for t in P), min(t[1] for t in P), max(t[0] for t in P), max(t[1] for t in P)]})
            if p == '/api/run':
                a = analyze(q['path'])
                if a['mode'] == 'drawn':
                    cfg_path = os.path.join(ROOT, 'projects', a['config'])
                else:
                    e = q['edits']
                    if not (e['sources'].get('source_cold') and e['sources'].get('source_hot')): return self.send(400, {'error': '先在图上点出进水点和热水器'})
                    cfg = detect.make_config(a, e)
                    cfg_path = os.path.join(ROOT, 'projects', f"_网页_{a['name']}.json")
                    json.dump(cfg, open(cfg_path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
                jid = uuid.uuid4().hex[:8]
                JOBS[jid] = {'status': 'running', 'lines': [], 'summary': None, 'name': a['name'], 't0': time.time()}
                threading.Thread(target=run_job, args=(jid, cfg_path), daemon=True).start()
                return self.send(200, {'job': jid})
        except Exception as ex:
            return self.send(500, {'error': f'{type(ex).__name__}: {ex}', 'trace': traceback.format_exc()[-1500:]})
        self.send(404, {'error': 'not found'})


if __name__ == '__main__':
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    print(f'工程量计算网页：http://127.0.0.1:{PORT}  （关掉这个窗口就停止）', flush=True)
    if '--open' in sys.argv: subprocess.Popen(['open', f'http://127.0.0.1:{PORT}'])
    srv.serve_forever()
