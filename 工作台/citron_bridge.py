"""Bridge between the main CAD workbench and the isolated PyTorch Citron (3rd Citrus AI Model) layout designer."""
from __future__ import annotations

import json
import os
import select
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[1]
AI_DIR = ROOT_DIR / '端到端识别'
AI_PYTHON = AI_DIR / '.venv' / 'bin' / 'python'
ACTIVE_FILE = AI_DIR / '模型' / 'citron_active.json'


def active_citron_ckpt() -> Path | None:
    if ACTIVE_FILE.exists():
        try:
            meta = json.loads(ACTIVE_FILE.read_text(encoding='utf-8'))
            name = str(meta.get('active') or '').strip()
            if name:
                p = AI_DIR / '模型' / (name if name.endswith('.pt') else f'{name}.pt')
                if p.is_file():
                    return p
        except Exception:
            pass
    p = AI_DIR / '模型' / 'citron_v01.pt'
    return p if p.is_file() else None


def citron_status() -> dict[str, Any]:
    ckpt = active_citron_ckpt()
    ver = ckpt.stem.replace('citron_', '') if ckpt else 'v01'
    return {
        'available': AI_PYTHON.exists() and ckpt is not None,
        'model': ckpt.stem if ckpt else None,
        'displayName': f'Citron {ver}',
    }


def run_citron_layout(payload: dict[str, Any], timeout_sec: int = 45) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError('Citron 请求参数格式无效。')
    mode = payload.get('mode', 'room')
    if mode == 'apartment':
        if not isinstance(payload.get('zones'), list) or not payload['zones']:
            raise ValueError('全屋 Citron 布局缺少空间列表（zones）。')
    else:
        if not isinstance(payload.get('zone'), dict):
            raise ValueError('单空间 Citron 布局缺少目标空间（zone）。')
    ckpt = active_citron_ckpt()
    if not AI_PYTHON.exists() or ckpt is None:
        raise RuntimeError('Citron 模型尚未就绪，请先完成训练。')
    answer = _WORKER.ask(payload, ckpt, timeout_sec)
    if answer is not None and 'error' not in answer:
        return answer
    return _ask_once(payload, timeout_sec)


def _command(*extra: str) -> dict[str, Any]:
    # 旧的逐件打磨按 hash(空间名, 类别) 派生采样种子；固定字符串哈希，使同图同方案号的布局可复现。
    env = {**os.environ, 'PYTHONPATH': str(AI_DIR), 'PYTHONHASHSEED': '0'}
    return {'args': [str(AI_PYTHON), '-m', 'citron.infer', *extra], 'cwd': str(AI_DIR), 'env': env}


def _ask_once(payload: dict[str, Any], timeout_sec: float) -> dict[str, Any]:
    """A process of its own for one request."""
    proc = subprocess.run(**_command(), input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True, timeout=timeout_sec)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or '').strip().splitlines()
        msg = err[-1] if err else f'Citron exit code {proc.returncode}'
        raise RuntimeError(f'Citron AI 布局失败：{msg}')
    return json.loads(proc.stdout)


class _Worker:
    """One inference process kept loaded: starting PyTorch takes longer than designing a home. It ends by itself when the
    workbench does (its pipe closes) or after two minutes without work, as it holds 350 MB; anything unusual falls back to _ask_once."""

    def __init__(self) -> None:
        self.lock, self.proc, self.model = threading.Lock(), None, None

    def _start(self, ckpt: Path) -> subprocess.Popen:
        model = (str(ckpt), ckpt.stat().st_mtime)
        if self.proc is None or self.proc.poll() is not None or self.model != model:
            self._stop()
            self.proc = subprocess.Popen(**_command('--serve'), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.model = model
        return self.proc

    def _stop(self) -> None:
        if self.proc is not None:
            self.proc.kill()
            self.proc.wait()
            for pipe in (self.proc.stdin, self.proc.stdout):
                pipe.close()
            self.proc = None

    def ask(self, payload: dict[str, Any], ckpt: Path, timeout_sec: float) -> dict[str, Any] | None:
        with self.lock:
            try:
                proc, end, got = self._start(ckpt), time.monotonic() + timeout_sec, b''
                proc.stdin.write(json.dumps(payload, ensure_ascii=False).encode('utf-8') + b'\n')
                proc.stdin.flush()
                while not got.endswith(b'\n'):
                    if not select.select([proc.stdout], [], [], max(0.0, end - time.monotonic()))[0]:
                        raise TimeoutError
                    part = os.read(proc.stdout.fileno(), 1 << 16)
                    if not part:
                        raise EOFError
                    got += part
                return json.loads(got)
            except (OSError, EOFError, TimeoutError, ValueError):
                self._stop()
                return None

    def warm(self) -> None:
        ckpt = active_citron_ckpt()
        if AI_PYTHON.exists() and ckpt is not None and self.lock.acquire(blocking=False):
            try:
                self._start(ckpt)
            except OSError:
                pass
            finally:
                self.lock.release()


_WORKER = _Worker()


def warm_citron() -> None:
    """Load the model while the person is still looking at the plan (called when the page opens)."""
    threading.Thread(target=_WORKER.warm, daemon=True).start()
