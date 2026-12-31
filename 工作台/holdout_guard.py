"""Shared by the workbench and both training set builders. No model imports in the server."""
from hashlib import sha256
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / '端到端识别/bench/holdout.json'


def manifest():
    entries = json.loads(MANIFEST.read_text(encoding='utf-8'))
    if not entries or len(set(entries.values())) != len(entries):
        raise ValueError('独立检查图清单为空或含重复图纸。')
    return entries


def reserved(content):
    return sha256(content).hexdigest() in manifest().values()


def checked_drawings():
    for name, digest in manifest().items():
        path = ROOT / name
        if not path.is_file() or sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f'独立检查图缺失或与原件不符，请从备份恢复 {name}')
        yield path
