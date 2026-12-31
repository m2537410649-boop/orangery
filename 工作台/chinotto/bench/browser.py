"""Minimal real-browser driver for the acceptance gate: Edge / Chrome headless over the DevTools protocol, standard
library only. Clicks are real mouse events at the element's visible centre, so a covered, hidden or disabled button
fails here exactly as it would for a person."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[3]
BROWSERS = (
    '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
)
_open = build_opener(ProxyHandler({})).open


class StepError(AssertionError):
    pass


class _Socket:
    """Client side of one WebSocket connection (text frames only)."""

    def __init__(self, port: int, path: str):
        self.sock = socket.create_connection(('127.0.0.1', port), timeout=25)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f'GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                           f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode())
        head = b''
        while b'\r\n\r\n' not in head:
            head += self.sock.recv(1)
        if b' 101 ' not in head.split(b'\r\n')[0]:
            raise RuntimeError(head.decode(errors='replace'))

    def _read(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            part = self.sock.recv(min(1 << 20, n - len(buf)))
            if not part:
                raise RuntimeError('browser closed the connection')
            buf += part
        return bytes(buf)

    def send(self, text: str) -> None:
        data, mask = text.encode(), os.urandom(4)
        n = len(data)
        head = b'\x81' + (bytes([0x80 | n]) if n < 126 else bytes([0xFE]) + struct.pack('>H', n) if n < 65536
                          else bytes([0xFF]) + struct.pack('>Q', n))
        pad = (mask * (n // 4 + 1))[:n]
        self.sock.sendall(head + mask + (int.from_bytes(data, 'big') ^ int.from_bytes(pad, 'big')).to_bytes(n, 'big') if n else head + mask)

    def recv(self) -> str:
        out = b''
        while True:
            b0, b1 = self._read(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack('>H', self._read(2))[0]
            elif n == 127:
                n = struct.unpack('>Q', self._read(8))[0]
            data = self._read(n)
            if b0 & 0x0F in (0, 1):
                out += data
                if b0 & 0x80:
                    return out.decode()


class Page:
    def __init__(self, port: int, url: str):
        info = json.loads(_open(Request(f'http://127.0.0.1:{port}/json/new?about:blank', method='PUT'), timeout=20).read())
        self.ws = _Socket(port, info['webSocketDebuggerUrl'].split(str(port), 1)[1])
        self.seq = 0
        self.errors: list[str] = []
        self.dialogs: list[str] = []
        for domain in ('Page', 'Runtime'):
            self.call(f'{domain}.enable')
        self.goto(url)

    def call(self, method: str, **params):
        self.seq += 1
        self.ws.send(json.dumps({'id': self.seq, 'method': method, 'params': params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get('id') == self.seq:
                if 'error' in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get('result') or {}
            self._event(msg)

    def _event(self, msg: dict) -> None:
        kind, p = msg.get('method'), msg.get('params') or {}
        if kind == 'Runtime.exceptionThrown':
            d = p['exceptionDetails']
            self.errors.append(str((d.get('exception') or {}).get('description') or d.get('text')))
        elif kind == 'Page.javascriptDialogOpening':
            self.dialogs.append(p.get('message') or p.get('type'))
            self.seq += 1
            self.ws.send(json.dumps({'id': self.seq, 'method': 'Page.handleJavaScriptDialog', 'params': {'accept': True}}))

    def goto(self, url: str) -> None:
        self.call('Page.navigate', url=url)                         # answers once the new document is committed
        self.wait(f'location.href.startsWith({json.dumps(url)})&&document.readyState==="complete"', 20, 'page load')

    def eval(self, js: str):
        res = self.call('Runtime.evaluate', expression=js, awaitPromise=True, returnByValue=True)
        if 'exceptionDetails' in res:
            d = res['exceptionDetails']
            raise StepError(str((d.get('exception') or {}).get('description') or d.get('text')))
        return res['result'].get('value')

    def wait(self, js: str, timeout: float = 15, what: str = ''):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            value = self.eval(f'(()=>{{try{{const v={js};return v instanceof Node?true:v}}catch{{return null}}}})()')
            if value:
                return value
            time.sleep(0.08)
        raise StepError(f'timed out after {timeout:.0f}s: {what or js} | status: {self.status()}')

    def status(self) -> str:
        return str(self.eval('document.getElementById("status")?.textContent||""'))

    def spot(self, selector: str, text: str = '') -> list[float]:
        """Visible centre of the first enabled element matching selector (and containing text)."""
        found = self.eval('''(()=>{const all=[...document.querySelectorAll(%s)].filter(e=>!%s||e.textContent.includes(%s));
          if(!all.length) return 'missing';
          for(const e of all){ if(e.disabled) continue; e.scrollIntoView({block:'nearest',inline:'nearest'});
            const r=e.getBoundingClientRect(); if(r.width<2||r.height<2) continue;
            const x=r.left+r.width/2,y=r.top+r.height/2,t=document.elementFromPoint(x,y);
            if(t&&(t===e||e.contains(t)||t.contains(e)&&t.closest(%s)===e)) return [x,y]; }
          return all.every(e=>e.disabled)?'disabled':'hidden or covered';})()'''
                          % (json.dumps(selector), json.dumps(text), json.dumps(text), json.dumps(selector)))
        if not isinstance(found, list):
            raise StepError(f'cannot click {selector} {text}: {found} | status: {self.status()}')
        return found

    def mouse(self, x: float, y: float, clicks: int = 1) -> None:
        self.call('Input.dispatchMouseEvent', type='mouseMoved', x=x, y=y)
        for kind in ('mousePressed', 'mouseReleased'):
            self.call('Input.dispatchMouseEvent', type=kind, x=x, y=y, button='left', clickCount=clicks)

    def drag(self, a: list[float], b: list[float], steps: int = 6) -> None:
        self.call('Input.dispatchMouseEvent', type='mouseMoved', x=a[0], y=a[1])
        self.call('Input.dispatchMouseEvent', type='mousePressed', x=a[0], y=a[1], button='left', clickCount=1)
        for k in range(1, steps + 1):
            self.call('Input.dispatchMouseEvent', type='mouseMoved', x=a[0] + (b[0] - a[0]) * k / steps,
                      y=a[1] + (b[1] - a[1]) * k / steps, button='left', buttons=1)
        self.call('Input.dispatchMouseEvent', type='mouseReleased', x=b[0], y=b[1], button='left', clickCount=1)

    def click(self, selector: str, text: str = '', timeout: float = 12) -> None:
        end = time.monotonic() + timeout
        while True:
            try:
                x, y = self.spot(selector, text)
                break
            except StepError:
                if time.monotonic() > end:
                    raise
                time.sleep(0.1)
        self.mouse(x, y)

    def key(self, key: str, *, meta: bool = False, shift: bool = False) -> None:
        codes = {'Delete': 46, 'Escape': 27, 'Enter': 13, 'Backspace': 8}
        extra = {'windowsVirtualKeyCode': codes.get(key, ord(key.upper()[0]))}
        for kind in ('rawKeyDown', 'keyUp'):
            self.call('Input.dispatchKeyEvent', type=kind, key=key, modifiers=(4 if meta else 0) | (8 if shift else 0), **extra)

    def fill(self, selector: str, value: str) -> None:
        self.click(selector)
        self.eval(f'document.querySelector({json.dumps(selector)}).select?.()')
        self.call('Input.insertText', text=value)
        self.eval(f'(()=>{{const e=document.querySelector({json.dumps(selector)});e.dispatchEvent(new Event("change",{{bubbles:true}}));}})()')

    def upload(self, selector: str, path: Path) -> None:
        # under load the browser can set the file without telling the page: watch for the change event, not the call
        self.eval(f'(()=>{{window.__picked=0;document.querySelector({json.dumps(selector)}).addEventListener("change",()=>window.__picked++,{{capture:true,once:true}});}})()')
        for _ in range(4):
            root = self.call('DOM.getDocument')['root']['nodeId']
            node = self.call('DOM.querySelector', nodeId=root, selector=selector)['nodeId']
            self.call('DOM.setFileInputFiles', files=[str(Path(path).resolve())], nodeId=node)
            end = time.monotonic() + 2
            while time.monotonic() < end:
                if self.eval('window.__picked'):
                    return
                time.sleep(0.05)
        raise StepError(f'the page never received the file for {selector}')

    def shot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(base64.b64decode(self.call('Page.captureScreenshot', format='png')['data']))


class Session:
    """One workbench server plus one headless browser with a throw-away profile."""

    def __init__(self, size: tuple[int, int] = (1440, 900)):
        self.size = size

    def __enter__(self) -> 'Session':
        exe = next((b for b in BROWSERS if Path(b).exists()), None)
        if exe is None:
            raise RuntimeError('需要 Microsoft Edge 或 Google Chrome 才能运行真浏览器验收。')
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            self.port = s.getsockname()[1]
        self.profile = Path(tempfile.mkdtemp(prefix='atlas-accept-'))
        self.server = subprocess.Popen([sys.executable, '-B', str(ROOT / '工作台' / 'server.py'), '--port', str(self.port)],
                                       cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       env={**os.environ, 'ATLAS_PROJECTS_DIR': str(self.profile / 'projects')})
        self.browser = subprocess.Popen(
            [exe, '--headless=new', '--remote-debugging-port=0', f'--user-data-dir={self.profile}', '--no-first-run',
             '--no-default-browser-check', '--disable-extensions', '--disable-sync', '--disable-background-networking',
             '--enable-unsafe-swiftshader', f'--window-size={self.size[0]},{self.size[1]}', '--remote-allow-origins=*', 'about:blank'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            self.debug = self._until(lambda: int((self.profile / 'DevToolsActivePort').read_text().split()[0]))
            self._until(lambda: _open(f'{self.url}/', timeout=2).status == 200)
        except Exception:
            self.__exit__(None, None, None)
            raise
        return self

    @property
    def url(self) -> str:
        return f'http://127.0.0.1:{self.port}'

    @staticmethod
    def _until(probe, timeout: float = 25):
        end = time.monotonic() + timeout
        while True:
            try:
                value = probe()
                if value:
                    return value
            except Exception:
                pass
            if time.monotonic() > end:
                raise RuntimeError('server or browser did not start')
            time.sleep(0.1)

    def page(self) -> Page:
        page = Page(self.debug, self.url)
        page.call('Page.bringToFront')
        page.call('Emulation.setDeviceMetricsOverride', width=self.size[0], height=self.size[1], deviceScaleFactor=1, mobile=False)
        return page

    def __exit__(self, *exc) -> None:
        for proc in (getattr(self, 'browser', None), getattr(self, 'server', None)):
            if proc and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        shutil.rmtree(getattr(self, 'profile', ''), ignore_errors=True)
