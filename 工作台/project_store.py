"""Projects on disk: every change in the workbench is kept without the user doing anything.

One folder per project (the drawing as imported, what was recognised in it, and the current work of all five stages).
Writes are atomic, the previous state of the work is kept beside the current one, and deleting only moves the folder to
the trash folder next to the projects. Tests point ATLAS_PROJECTS_DIR somewhere else.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import time
from typing import Any

from drawing_errors import DrawingError

TRASH = '已删除'
MAX_REQUEST = 200 * 1024**2
_ID = re.compile(r'[a-z0-9][a-z0-9-]{7,47}')
_LOCK = threading.Lock()


def root() -> Path:
    return Path(os.environ.get('ATLAS_PROJECTS_DIR') or Path(__file__).with_name('projects'))


def _folder(project_id: Any) -> Path:
    if not isinstance(project_id, str) or not _ID.fullmatch(project_id):
        raise DrawingError('项目编号无效。')
    return root() / project_id


def _write(path: Path, data: bytes) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix='.tmp-')
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


# Publish only project.json. The third slot lets us stage a write without
# touching either committed revision. Legacy projects start in work.json.
_SLOTS = ('work.json', 'work.1.json', 'work.2.json')


def _read(path):
    return json.loads(path.read_bytes())


def _revision(folder, manifest):
    candidates = [manifest, manifest.get('_previous')]
    if '_slot' not in manifest:
        candidates[1] = {**manifest, '_slot': 'work.previous.json'}
    for entry in candidates:
        if not entry:
            continue
        slot = entry.get('_slot', 'work.json')
        if slot not in (*_SLOTS, 'work.previous.json'):
            continue
        try:
            work = _read(folder / slot)
        except (OSError, ValueError):
            continue
        if isinstance(work, dict):
            return {k: v for k, v in entry.items() if not k.startswith('_')}, slot, work
    raise DrawingError('项目存档已损坏，打不开。')


def save_project(data: dict[str, Any]) -> dict[str, Any]:
    """{'id', 'meta': {name, stage, rooms}, 'work': {...}, 'base'?: {'dxf': base64, 'drawing': {...}, 'unit'}}"""
    folder = _folder(data.get('id'))
    meta, work, base = data.get('meta'), data.get('work'), data.get('base')
    if not isinstance(meta, dict) or not isinstance(work, dict) or not isinstance(meta.get('name'), str) or not meta['name'].strip():
        raise DrawingError('项目数据无效。')
    with _LOCK:
        index = folder / 'project.json'
        old = _read(index) if index.is_file() else None
        if old is not None and base is not None:
            # A retry of the first save is allowed, replacing the drawing is not.
            if (base.get('dxf') != base64.b64encode((folder / 'source.dxf').read_bytes()).decode('ascii')
                    or _read(folder / 'drawing.json') != {'drawing': base.get('drawing'), 'unit': base.get('unit')}):
                raise DrawingError('项目原图已变更，请另存为新项目。')
            base = None
        if base is None and old is None:
            raise DrawingError('项目缺少原图。')
        folder.mkdir(parents=True, exist_ok=True)
        if base is not None:
            try:
                dxf = base64.b64decode(base.get('dxf') or '', validate=True)
            except (ValueError, TypeError):
                raise DrawingError('项目原图无效。') from None
            if not dxf or not isinstance(base.get('drawing'), dict):
                raise DrawingError('项目原图无效。')
            _write(folder / 'source.dxf', dxf)
            _write(folder / 'drawing.json', _json({'drawing': base['drawing'], 'unit': base.get('unit')}))
        row = {'id': folder.name, 'name': meta['name'].strip()[:200], 'stage': str(meta.get('stage') or 'review')[:20],
               'rooms': int(meta.get('rooms') or 0), 'source': str(meta.get('source') or '')[:80], 'savedAt': round(time.time() * 1000),
               'plan': plan if re.fullmatch(r'[MLZ\d .-]{0,6000}', plan := str(meta.get('plan') or '')) else ''}
        previous = None
        occupied = set()
        if old is not None:
            meta_before, before, _ = _revision(folder, old)
            previous = {**meta_before, '_slot': before}
            occupied = {old.get('_slot', 'work.json'), (old.get('_previous') or {}).get('_slot'), before}
        slot = next(name for name in _SLOTS if name not in occupied)
        _write(folder / slot, _json(work))
        _write(index, _json({**row, '_slot': slot, '_previous': previous}))
    return row


def list_projects() -> list[dict[str, Any]]:
    rows = []
    with _LOCK:
        for path in root().glob('*/project.json') if root().is_dir() else []:
            if not _ID.fullmatch(path.parent.name):
                continue
            try:
                row = _read(path)
                if not (path.parent / row.get('_slot', 'work.json')).is_file():
                    row, _, _ = _revision(path.parent, row)
                rows.append({**{k: v for k, v in row.items() if not k.startswith('_')}, 'id': path.parent.name})
            except (OSError, ValueError):
                continue
    return sorted(rows, key=lambda r: -(r.get('savedAt') or 0))


def load_project(project_id: Any) -> dict[str, Any]:
    folder = _folder(project_id)
    with _LOCK:
        if not (folder / 'project.json').is_file():
            raise DrawingError('找不到这个项目。')
        meta, _, work = _revision(folder, _read(folder / 'project.json'))
        return {'meta': meta, **_read(folder / 'drawing.json'), 'work': work,
                'dxf': base64.b64encode((folder / 'source.dxf').read_bytes()).decode('ascii')}


def delete_project(data: dict[str, Any]) -> dict[str, Any]:
    folder = _folder(data.get('id'))
    with _LOCK:
        if folder.is_dir():
            trash = root() / TRASH
            trash.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(trash / f'{folder.name}-{time.strftime("%Y%m%d%H%M%S")}'))
    return {'projects': list_projects()}
