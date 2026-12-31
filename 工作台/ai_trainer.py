"""Background Human-in-the-Loop AI trainer, sample store, and model version manager.

Guarantees safe operation on an 8 GB Apple Silicon Mac:
- At most ONE PyTorch MPS training process runs at a time.
- If the designer completes another drawing while training is running, the new sample
  is saved immediately and queued (`pending_retrain = True`), automatically launching
  the next incremental round as soon as the current round finishes.
- While training uses MPS, live foreground inference checks `is_training()` and switches
  to CPU (~150ms for 420k params) so switching to the next drawing NEVER causes MPS OOM.
- Every round writes a new versioned checkpoint (`cad_vector_v03.pt`, `v04.pt`...) and
  supports instant one-click rollback via `模型/active_model.json`.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
AI_DIR = ROOT / '端到端识别'
AI_PYTHON = AI_DIR / '.venv/bin/python'
MODELS_DIR = AI_DIR / '模型'
CORR_DIR = AI_DIR / '修正集'
ACTIVE_META = MODELS_DIR / 'active_model.json'
BUILD_HUMAN_SCRIPT = AI_DIR / 'build_human_dataset.py'
FINETUNE_SCRIPT = AI_DIR / 'finetune_survey.py'

VER_RE = re.compile(r'^cad_vector_v(\d+)$')
PROG_RE = re.compile(
    r'PROGRESS\s+epoch=(\d+)/(\d+)\s+loss=([\d.]+)\s+wall_f1=([\d.]+)\s+win_f1=([\d.]+)\s+fpc_wall=([\d.]+)\s+sec=([\d.]+)'
)


def _safe_stem(filename: str) -> str:
    stem = Path(filename or 'drawing.dxf').stem.strip()
    stem = re.sub(r'[\\/:*?"<>|\r\n]+', '_', stem)
    return stem[:80] or 'drawing'


def list_models() -> list[dict[str, Any]]:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    active = get_active_model_name()
    rows = []
    for p in sorted(MODELS_DIR.glob('cad_vector_v*.pt')):
        stem = p.stem
        m = VER_RE.match(stem)
        ver_num = int(m.group(1)) if m else 0
        metrics_p = p.with_suffix('.metrics.json')
        wall_f1 = None
        win_f1 = None
        if metrics_p.exists():
            try:
                hist = json.loads(metrics_p.read_text(encoding='utf-8'))
                if isinstance(hist, list) and hist:
                    last = hist[-1]
                    sv = last.get('survey_val') or last.get('val') or {}
                    if 'wall_f1' in sv:
                        wall_f1 = round(float(sv['wall_f1']) * 100, 1)
                    if 'window_f1' in sv:
                        win_f1 = round(float(sv['window_f1']) * 100, 1)
            except Exception:
                pass
        rows.append({
            'name': stem,
            'tag': stem.replace('cad_vector_', ''),
            'version': ver_num,
            'sizeMB': round(p.stat().st_size / (1024 * 1024), 2),
            'updatedAt': datetime.fromtimestamp(p.stat().st_mtime).strftime('%m-%d %H:%M'),
            'wallF1': wall_f1,
            'winF1': win_f1,
            'active': stem == active,
        })
    rows.sort(key=lambda r: (-r['version'], r['name']))
    return rows


def get_active_model_name() -> str | None:
    if ACTIVE_META.exists():
        try:
            data = json.loads(ACTIVE_META.read_text(encoding='utf-8'))
            name = data.get('active')
            if name and (MODELS_DIR / f'{name}.pt').exists():
                return name
        except Exception:
            pass
    # Default to highest versioned checkpoint
    cands = []
    for p in MODELS_DIR.glob('cad_vector_v*.pt'):
        m = VER_RE.match(p.stem)
        cands.append((int(m.group(1)) if m else 0, p.stem))
    if not cands:
        return None
    cands.sort(reverse=True)
    return cands[0][1]


def set_active_model(name: str) -> dict[str, Any]:
    target = MODELS_DIR / f'{name}.pt'
    if not target.exists():
        raise ValueError(f'找不到模型版本：{name}')
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    ACTIVE_META.write_text(
        json.dumps({'active': name, 'updatedAt': datetime.now().isoformat(timespec='seconds')}, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    return {'ok': True, 'active': name, 'models': list_models()}


def next_version_name() -> str:
    max_v = 0
    for p in MODELS_DIR.glob('cad_vector_v*.pt'):
        m = VER_RE.match(p.stem)
        if m:
            max_v = max(max_v, int(m.group(1)))
    return f'cad_vector_v{max_v + 1:02d}'


def list_samples() -> list[dict[str, Any]]:
    CORR_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    seen = set()
    for p in sorted(list(CORR_DIR.glob('*.truth.json')) + list(CORR_DIR.glob('*.修正.json')), key=lambda x: -x.stat().st_mtime):
        stem = p.name.replace('.truth.json', '').replace('.修正.json', '')
        if stem in seen:
            continue
        seen.add(stem)
        dxf_p = CORR_DIR / f'{stem}.dxf'
        if not dxf_p.exists():
            continue
        info: dict[str, Any] = {
            'stem': stem,
            'filename': f'{stem}.dxf',
            'updatedAt': datetime.fromtimestamp(p.stat().st_mtime).strftime('%m-%d %H:%M'),
            'walls': 0,
            'windows': 0,
            'doors': 0,
            'rooms': 0,
        }
        try:
            meta = json.loads(p.read_text(encoding='utf-8'))
            feats = meta.get('features') or []
            info['walls'] = sum(1 for f in feats if f.get('kind') in ('wall-load', 'wall-partition', 'wall') and f.get('solid', True))
            info['windows'] = sum(1 for f in feats if f.get('kind') == 'window')
            info['doors'] = sum(1 for f in feats if f.get('kind') == 'door')
            info['rooms'] = sum(1 for f in feats if f.get('kind') == 'room')
        except Exception:
            pass
        out.append(info)
    return out


def save_sample(filename: str, dxf_bytes: bytes, truth_payload: dict[str, Any]) -> dict[str, Any]:
    from holdout_guard import reserved
    if reserved(dxf_bytes):
        raise ValueError('这是独立检查用图，不能加入训练集。请用项目存档保存本次修改。')
    CORR_DIR.mkdir(parents=True, exist_ok=True)
    stem = _safe_stem(filename)
    dxf_path = CORR_DIR / f'{stem}.dxf'
    truth_path = CORR_DIR / f'{stem}.truth.json'
    dxf_path.write_bytes(dxf_bytes)
    truth_data = {
        'savedAt': datetime.now().isoformat(timespec='seconds'),
        'filename': filename,
        'unit': truth_payload.get('unit') or 'mm',
        'scope': truth_payload.get('scope') or '',
        'baseScope': truth_payload.get('baseScope') or '',
        'features': truth_payload.get('features') or [],
    }
    truth_path.write_text(json.dumps(truth_data, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    return {
        'ok': True,
        'stem': stem,
        'sampleCount': len(list_samples()),
    }


def delete_sample(stem: str) -> dict[str, Any]:
    safe = _safe_stem(stem)
    for suffix in ('.dxf', '.truth.json', '.修正.json'):
        p = CORR_DIR / f'{safe}{suffix}'
        if p.exists():
            p.unlink()
    return {'ok': True, 'samples': list_samples()}


class TrainerManager:
    """Thread-safe single-slot background training coordinator with auto-queueing."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._running = False
        self._stop_requested = False
        self._proc: subprocess.Popen | None = None
        self._pending_retrain = False
        self._pending_opts: dict[str, Any] = {'preset': 'balanced', 'epochs': 8}

        self._phase = 'idle'  # idle | building | training | done | stopped | error
        self._target_model = ''
        self._base_model = ''
        self._preset = 'balanced'
        self._epoch = 0
        self._total_epochs = 0
        self._loss = None
        self._wall_f1 = None
        self._win_f1 = None
        self._started_at = 0.0
        self._last_event = ''
        self._error = ''
        self._logs: list[str] = []

    def is_training(self) -> bool:
        with self._lock:
            return self._running

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            elapsed = round(time.time() - self._started_at, 1) if self._running and self._started_at else 0.0
            state = {
                'running': self._running,
                'pendingRetrain': self._pending_retrain,
                'phase': self._phase,
                'baseModel': self._base_model,
                'targetModel': self._target_model,
                'preset': self._preset,
                'epoch': self._epoch,
                'totalEpochs': self._total_epochs,
                'loss': self._loss,
                'wallF1': self._wall_f1,
                'winF1': self._win_f1,
                'elapsedSec': elapsed,
                'lastEvent': self._last_event,
                'error': self._error,
                'logs': self._logs[-12:],
            }
        return {
            'training': state,
            'activeModel': get_active_model_name(),
            'models': list_models(),
            'samples': list_samples(),
        }

    def request_train(self, preset: str = 'balanced', epochs: int = 8) -> dict[str, Any]:
        preset = preset if preset in ('balanced', 'wall_recall', 'human_focus') else 'balanced'
        epochs = max(2, min(25, int(epochs or 8)))
        with self._lock:
            if self._running:
                self._pending_retrain = True
                self._pending_opts = {'preset': preset, 'epochs': epochs}
                self._last_event = '已收到新样本，当前训练结束后将自动紧接着开启下一轮强化！'
                queued = True
            else:
                self._running = True
                self._stop_requested = False
                self._pending_retrain = False
                self._preset = preset
                self._total_epochs = epochs
                self._epoch = 0
                self._loss = None
                self._wall_f1 = None
                self._win_f1 = None
                self._error = ''
                self._phase = 'building'
                self._started_at = time.time()
                self._logs = ['准备构建人工修正样本分片...']
                th = threading.Thread(target=self._worker_loop, args=(preset, epochs), daemon=True)
                th.start()
                queued = False
        return {'ok': True, 'queued': queued, 'state': self.snapshot()}

    def stop(self) -> dict[str, Any]:
        with self._lock:
            self._stop_requested = True
            self._pending_retrain = False
            proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        return {'ok': True, 'state': self.snapshot()}

    def _append_log(self, line: str) -> None:
        with self._lock:
            self._logs.append(line.strip())
            if len(self._logs) > 40:
                self._logs = self._logs[-40:]

    def _run_one_round(self, preset: str, epochs: int) -> bool:
        base_name = get_active_model_name()
        if not base_name:
            raise RuntimeError('找不到基础模型权重，请确认端到端识别/模型/目录。')
        base_ckpt = MODELS_DIR / f'{base_name}.pt'
        target_name = next_version_name()
        target_ckpt = MODELS_DIR / f'{target_name}.pt'

        with self._lock:
            self._phase = 'building'
            self._base_model = base_name
            self._target_model = target_name
            self._preset = preset
            self._epoch = 0
            self._total_epochs = epochs
            self._started_at = time.time()
            self._error = ''

        # 1. Build human truth shard from 修正集/
        p1 = subprocess.run(
            [str(AI_PYTHON), str(BUILD_HUMAN_SCRIPT)],
            cwd=str(AI_DIR),
            capture_output=True,
            text=True,
            timeout=120,
        )
        for ln in (p1.stdout or '').splitlines():
            self._append_log(ln)
        if p1.returncode != 0:
            raise RuntimeError((p1.stderr or p1.stdout or '构建修正样本失败').strip().splitlines()[-1])

        with self._lock:
            if self._stop_requested:
                return False
            self._phase = 'training'

        # 2. Run incremental MPS fine-tuning
        cmd = [
            str(AI_PYTHON),
            str(FINETUNE_SCRIPT),
            '--base-ckpt', str(base_ckpt),
            '--out', str(target_ckpt),
            '--epochs', str(epochs),
            '--preset', preset,
            '--lr', '6e-4',
            '--survey-repeat', '4',
            '--human-repeat', '14',
            '--fpc-sample', '120',
        ]
        proc = subprocess.Popen(
            cmd,
            cwd=str(AI_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        with self._lock:
            self._proc = proc

        assert proc.stdout is not None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            self._append_log(line)
            m = PROG_RE.search(line)
            if m:
                with self._lock:
                    self._epoch = int(m.group(1))
                    self._total_epochs = int(m.group(2))
                    self._loss = float(m.group(3))
                    self._wall_f1 = float(m.group(4))
                    self._win_f1 = float(m.group(5))

        rc = proc.wait()
        with self._lock:
            self._proc = None
            if self._stop_requested:
                self._phase = 'stopped'
                self._last_event = '训练已手动停止。'
                if target_ckpt.exists():
                    target_ckpt.unlink(missing_ok=True)
                return False

        if rc != 0 or not target_ckpt.exists():
            raise RuntimeError(f'微调训练异常退出 (code={rc})')

        # Auto-activate newly trained checkpoint!
        set_active_model(target_name)
        tag = target_name.replace('cad_vector_', '')
        with self._lock:
            self._phase = 'done'
            wf = f'{self._wall_f1:.1f}%' if self._wall_f1 is not None else '-'
            gf = f'{self._win_f1:.1f}%' if self._win_f1 is not None else '-'
            self._last_event = f'新大脑 {tag} 已上线并自动生效（墙 F1 {wf} · 窗 F1 {gf}），下一张图将直接使用！'
        return True

    def _worker_loop(self, preset: str, epochs: int) -> None:
        cur_preset, cur_epochs = preset, epochs
        try:
            while True:
                ok = self._run_one_round(cur_preset, cur_epochs)
                with self._lock:
                    if not ok or self._stop_requested or not self._pending_retrain:
                        self._running = False
                        self._pending_retrain = False
                        break
                    # Immediately pick up newly saved samples for the next round!
                    self._pending_retrain = False
                    cur_preset = self._pending_opts.get('preset', 'balanced')
                    cur_epochs = self._pending_opts.get('epochs', 8)
                    self._logs.append('检测到新入库修正图，自动开启下一轮增量强化...')
        except Exception as exc:
            with self._lock:
                self._proc = None
                self._running = False
                self._pending_retrain = False
                self._phase = 'error'
                self._error = str(exc)
                self._last_event = f'训练中断：{exc}'


TRAINER = TrainerManager()
