"""Restore private CAD assets into a fresh clone. Does not extract or replace source code."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
AI = ROOT / '端到端识别'


def selected(name, projects):
    if name.startswith('端到端识别/模型/'):
        return True
    if name.startswith(('端到端识别/修正集/', '参考图纸/')):
        return name.lower().endswith(('.dxf', '.dwg'))
    if name.startswith('素材库/'):
        return name.lower().endswith(('.dxf', '.dwg', '.json'))
    return projects and name.startswith(('项目/', '工作台/projects/'))


def destination(name):
    parts = Path(name).parts
    if Path(name).is_absolute() or '..' in parts or any(part.startswith('.') for part in parts if part != '.gitattributes'):
        raise ValueError(f'不安全的路径 {name}')
    path = ROOT
    for part in parts:
        path = path / part
        if path.is_symlink():
            raise ValueError(f'拒绝写入软链接 {path}')
    return path


def restore(archive, select):
    added = same = 0
    with ZipFile(archive) as z:
        hashes = json.loads(z.read('backup-sha256.json'))
        for name, digest in hashes.items():
            if not select(name):
                continue
            path = destination(name)
            if path.exists():
                with path.open('rb') as f:
                    if hashlib.file_digest(f, 'sha256').hexdigest() != digest:
                        raise ValueError(f'已有文件内容不同，已停止且保留原件 {path}')
                same += 1
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open(name) as src, NamedTemporaryFile(dir=path.parent) as tmp:
                h = hashlib.sha256()
                while chunk := src.read(1024 * 1024):
                    h.update(chunk)
                    tmp.write(chunk)
                if h.hexdigest() != digest:
                    raise ValueError(f'备份校验未通过 {name}')
                tmp.flush()
                os.link(tmp.name, path)  # atomic, fails if another process just created the destination
            added += 1
    if added + same == 0:
        raise ValueError(f'未找到指定备份内容 {archive}')
    print(f'{archive.name} 新恢复 {added} 个文件，已有且校验相同 {same} 个。')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('assets', type=Path, help='修改前备份 ZIP')
    parser.add_argument('--data', type=Path, help='训练数据 ZIP')
    parser.add_argument('--projects', action='store_true', help='一并恢复本地项目和工作台存档，含已删除目录')
    args = parser.parse_args()
    holdout = json.loads((AI/'bench/holdout.json').read_text(encoding='utf-8'))
    restore(args.assets, lambda name: name in holdout or selected(name, args.projects))
    if args.data:
        restore(args.data, lambda name: name.startswith('端到端识别/数据/'))
    active = json.loads((AI/'模型/active_model.json').read_text(encoding='utf-8'))['active']
    if not (AI/'模型'/f'{active}.pt').is_file():
        raise ValueError(f'缺少模型 {active}')
    for name, digest in holdout.items():
        if hashlib.sha256(destination(name).read_bytes()).hexdigest() != digest:
            raise ValueError(f'独立检查图与清单不符 {name}')
    print(f'当前模型 {active}，独立检查图 {len(holdout)} 张。')


if __name__ == '__main__':
    main()
