"""Local interactive browser for auditing CAD & Kujiale open-source datasets.

Supports:
1. Survey & FloorPlanCAD `.npz` vector graph shards (raw / survey-cleaned / native solid blocks)
2. Kujiale / Manycore `SpatialLM` & `Structured3D` structured vector layouts (walls + doors + windows + furniture)
3. `RPLAN` 15,000 floorplan image pairs (streamed directly from ZIP)
4. Persistent exclusion blacklist (`端到端识别/数据/剔除清单.json`) & one-click DXF export
"""
from __future__ import annotations

import argparse
import io
import json
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import ezdxf
import numpy as np

from entity_blocks import (
    RAW_CLASS_ZH,
    TARGET_CLASSES,
    _pts_to_coords,
    audit_tile,
    build_native_entity_blocks,
    filter_survey_mask,
)
from kujiale_loader import (
    AntPlanLoader,
    MsdParquetLoader,
    RplanCnZipLoader,
    RplanZipLoader,
    ThreeDFrontZipLoader,
    WallFirstJsonlLoader,
    load_spatiallm_records,
    parse_layout_text,
)

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR.parent / '数据'
STATIC_DIR = BASE_DIR / 'static'
EXCLUSION_PATH = DATA_DIR / '剔除清单.json'


def discover_sources() -> list[dict[str, Any]]:
    """Find all available .npz, 3D-FRONT, RPLAN-CN, Kujiale JSON, and RPLAN ZIP datasets."""
    sources: list[dict[str, Any]] = []

    # 0. Alibaba 3D-FRONT (6,813 Chinese designer apartments, pure vector JSON)
    tdf_zip = DATA_DIR / '3dfront/3D-FRONT.zip'
    if tdf_zip.exists():
        sources.append({
            'id': 'tdf_all',
            'name': '阿里 3D-FRONT 中国精装矢量 (6813套 · 墙/窗/门/房间/家具)',
            'group': '阿里3D-FRONT',
            'kind': 'threedfront_zip',
            'path': tdf_zip,
        })

    # 0b. RPLAN-CN (54,648 lossless Chinese apartment semantic maps, Clementine v03)
    rcn_zip = DATA_DIR / 'rplan_cn/processed_dataset.zip'
    if rcn_zip.exists():
        sources.append({
            'id': 'rplan_cn_all',
            'name': 'RPLAN-CN 中国住宅无损语义 (54648套 · Clementine v03)',
            'group': 'RPLAN中国住宅',
            'kind': 'rplan_cn_zip',
            'path': rcn_zip,
        })

    # 1. Kujiale / Manycore datasets
    kj_dir = DATA_DIR / 'kujiale'
    if (kj_dir / 'spatiallm/spatiallm_val.json').exists():
        sources.append({
            'id': 'kj_spatiallm_val',
            'name': '酷家乐 SpatialLM 家具布局 (验证集 500套)',
            'group': '酷家乐',
            'kind': 'kujiale_layout',
            'path': kj_dir / 'spatiallm/spatiallm_val.json',
            'max_records': None,
        })
    if (kj_dir / 'spatiallm/spatiallm_test.json').exists():
        sources.append({
            'id': 'kj_spatiallm_test',
            'name': '酷家乐 SpatialLM 家具布局 (测试集 500套)',
            'group': '酷家乐',
            'kind': 'kujiale_layout',
            'path': kj_dir / 'spatiallm/spatiallm_test.json',
            'max_records': None,
        })
    if (kj_dir / 'spatiallm/spatiallm_train.json').exists():
        sources.append({
            'id': 'kj_spatiallm_train',
            'name': '酷家乐 SpatialLM 训练集抽样 (前2000 / 共19.9万套)',
            'group': '酷家乐',
            'kind': 'kujiale_layout',
            'path': kj_dir / 'spatiallm/spatiallm_train.json',
            'max_records': 2000,
        })
    if (kj_dir / 'structured3d/structured3d_train.json').exists():
        sources.append({
            'id': 'kj_s3d_train',
            'name': '酷家乐 Structured3D 整套大户型 (训练集 2572套)',
            'group': '酷家乐',
            'kind': 'kujiale_layout',
            'path': kj_dir / 'structured3d/structured3d_train.json',
            'max_records': None,
        })
    if (kj_dir / 'structured3d/structured3d_test.json').exists():
        sources.append({
            'id': 'kj_s3d_test',
            'name': '酷家乐 Structured3D 整套大户型 (测试集 241套)',
            'group': '酷家乐',
            'kind': 'kujiale_layout',
            'path': kj_dir / 'structured3d/structured3d_test.json',
            'max_records': None,
        })
    if (kj_dir / 'rplan/rplan_dataset.zip').exists():
        sources.append({
            'id': 'kj_rplan',
            'name': 'RPLAN 户型格局配对图 (15000套)',
            'group': '酷家乐',
            'kind': 'rplan_zip',
            'path': kj_dir / 'rplan/rplan_dataset.zip',
        })

    # 1b. Modified Swiss Dwellings (MSD, CC BY 4.0) WKT Parquet datasets
    msd_dir = DATA_DIR / 'msd/geometries'
    if (msd_dir / 'test-00000-of-00001.parquet').exists():
        sources.append({
            'id': 'msd_test',
            'name': 'MSD 瑞士住宅矢量图 (测试集 800栋 · CC BY 4.0)',
            'group': 'MSD瑞士住宅',
            'kind': 'msd_parquet',
            'path': msd_dir / 'test-00000-of-00001.parquet',
        })
    if (msd_dir / 'train-00000-of-00001.parquet').exists():
        sources.append({
            'id': 'msd_train',
            'name': 'MSD 瑞士住宅矢量图 (训练集 4572栋 · CC BY 4.0)',
            'group': 'MSD瑞士住宅',
            'kind': 'msd_parquet',
            'path': msd_dir / 'train-00000-of-00001.parquet',
        })

    # 1c. ResPlan (CC BY 4.0, 16,998 residential vector plans)
    rp_dir = DATA_DIR / 'resplan'
    for sp, lbl in [('val', '验证集 1000套'), ('test', '测试集 1000套'), ('train', '训练集 14998套')]:
        p = rp_dir / f'{sp}.jsonl'
        if p.exists():
            sources.append({
                'id': f'resplan_{sp}',
                'name': f'ResPlan 真实住宅矢量 ({lbl} · CC BY 4.0)',
                'group': 'ResPlan住宅',
                'kind': 'wallfirst_jsonl',
                'path': p,
                'prefix': f'resplan_{sp}',
            })

    # 1d. CubiCasa5K (skv4 corrected vector annotations, 3,942 plans)
    cc_dir = DATA_DIR / 'cubicasa5k'
    for sp, lbl in [('val', '验证集 318套'), ('test', '测试集 296套'), ('train', '训练集 3328套')]:
        p = cc_dir / f'{sp}.jsonl'
        if p.exists():
            sources.append({
                'id': f'cubicasa_{sp}',
                'name': f'CubiCasa5K 芬兰户型矢量 ({lbl})',
                'group': 'CubiCasa5K',
                'kind': 'wallfirst_jsonl',
                'path': p,
                'prefix': f'cc5k_{sp}',
            })

    # 1e. AntPlan (505 architect-furnished SVG plans with 92 furniture classes)
    ap_dir = DATA_DIR / 'antplan'
    if (ap_dir / 'svg').exists():
        sources.append({
            'id': 'antplan_all',
            'name': 'AntPlan 专业建筑师精装布置 (505套 · 92类家具)',
            'group': 'AntPlan布置',
            'kind': 'antplan_svg',
            'path': ap_dir,
        })

    # 2. Synthesized Kujiale CAD survey .npz datasets (ready for CADVectorNet training)
    kj_cad_val = DATA_DIR / 'kujiale_cad/val/kujiale-00000.npz'
    if kj_cad_val.exists():
        sources.append({
            'id': 'kj_cad_val',
            'name': '酷家乐合成 CAD 量房验证集 (235套)',
            'group': '酷家乐合成',
            'kind': 'npz',
            'path': kj_cad_val,
        })
    kj_cad_tr = DATA_DIR / 'kujiale_cad/train'
    if kj_cad_tr.exists():
        for p in sorted(kj_cad_tr.glob('kujiale-*.npz')):
            stem = p.stem
            sources.append({
                'id': f'kj_cad_{stem.replace("-", "_")}',
                'name': f'酷家乐合成 CAD 量房训练集 ({stem})',
                'group': '酷家乐合成',
                'kind': 'npz',
                'path': p,
            })

    # 2b. Additional synthesized CAD survey .npz shards (3D-FRONT / MSD / ResPlan / Curved)
    for folder, grp, prefix, label in [
        ('3dfront_cad', '3D-FRONT合成CAD', 'tdf_cad', '3D-FRONT 合成 CAD'),
        ('msd_cad', 'MSD合成CAD', 'msd_cad', 'MSD 合成 CAD'),
        ('resplan_cad', 'ResPlan合成CAD', 'rp_cad', 'ResPlan 合成 CAD'),
        ('curved_cad', '弧墙合成CAD', 'curv_cad', '弧墙合成 CAD'),
    ]:
        for sub, sub_zh in [('val', '验证集'), ('train', '训练集')]:
            d = DATA_DIR / folder / sub
            if d.exists():
                for p in sorted(d.glob('*.npz')):
                    stem = p.stem
                    sources.append({
                        'id': f'{prefix}_{sub}_{stem.replace("-", "_")}',
                        'name': f'{label}{sub_zh} ({stem})',
                        'group': grp,
                        'kind': 'npz',
                        'path': p,
                    })

    # 3. Local survey & FloorPlanCAD .npz datasets
    human_p = DATA_DIR / 'survey/human/human-00000.npz'
    if human_p.exists():
        sources.append({
            'id': 'survey_human',
            'name': '你的高优修正集 (工作台真图)',
            'group': '实测集',
            'kind': 'npz',
            'path': human_p,
        })
    survey_p = DATA_DIR / 'survey/train/survey-00000.npz'
    if survey_p.exists():
        sources.append({
            'id': 'survey_train',
            'name': '你的实测量房训练集 (20张真图)',
            'group': '实测集',
            'kind': 'npz',
            'path': survey_p,
        })
    val_p = DATA_DIR / 'floorplancad/graphs/val/val-00000.npz'
    if val_p.exists():
        sources.append({
            'id': 'fp_val',
            'name': 'FloorPlanCAD 验证集 (val-00000)',
            'group': '公开集',
            'kind': 'npz',
            'path': val_p,
        })
    train_dir = DATA_DIR / 'floorplancad/graphs/train'
    if train_dir.exists():
        for p in sorted(train_dir.glob('train-*.npz')):
            stem = p.stem
            sources.append({
                'id': f'fp_{stem.replace("-", "_")}',
                'name': f'FloorPlanCAD 训练集 ({stem})',
                'group': '公开集',
                'kind': 'npz',
                'path': p,
            })
    return sources


class DatasetStore:
    """Thread-safe lazy loader + audit cache + exclusion list manager."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sources = {s['id']: s for s in discover_sources()}
        self._loaded: dict[str, dict[str, Any]] = {}
        self._excluded: dict[str, str] = self._load_exclusions()

    def _load_exclusions(self) -> dict[str, str]:
        if EXCLUSION_PATH.exists():
            try:
                data = json.loads(EXCLUSION_PATH.read_text(encoding='utf-8'))
                if isinstance(data, dict):
                    return {str(k): str(v) for k, v in data.items()}
            except Exception:
                pass
        return {}

    def _save_exclusions(self) -> None:
        EXCLUSION_PATH.parent.mkdir(parents=True, exist_ok=True)
        EXCLUSION_PATH.write_text(
            json.dumps(self._excluded, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

    @staticmethod
    def tile_key(source_id: str, idx: int) -> str:
        return f'{source_id}:{idx}'

    def list_sources(self) -> list[dict[str, Any]]:
        out = []
        for sid, meta in self._sources.items():
            kind = meta['kind']
            n_tiles = None
            if sid in self._loaded:
                n_tiles = self._loaded[sid]['n_tiles']
            elif kind == 'npz':
                try:
                    with np.load(meta['path']) as z:
                        n_tiles = int(len(z['node_ptr']) - 1)
                except Exception:
                    n_tiles = 0
            elif sid == 'tdf_all':
                n_tiles = 6813
            elif sid == 'rplan_cn_all':
                n_tiles = 54648
            elif sid == 'kj_spatiallm_val':
                n_tiles = 500
            elif sid == 'kj_spatiallm_test':
                n_tiles = 500
            elif sid == 'kj_spatiallm_train':
                n_tiles = 2000
            elif sid == 'kj_s3d_train':
                n_tiles = 2572
            elif sid == 'kj_s3d_test':
                n_tiles = 241
            elif sid == 'kj_rplan':
                n_tiles = 15000
            elif sid == 'msd_test':
                n_tiles = 800
            elif sid == 'msd_train':
                n_tiles = 4572
            elif sid == 'resplan_val':
                n_tiles = 1000
            elif sid == 'resplan_test':
                n_tiles = 1000
            elif sid == 'resplan_train':
                n_tiles = 14998
            elif sid == 'cubicasa_val':
                n_tiles = 318
            elif sid == 'cubicasa_test':
                n_tiles = 296
            elif sid == 'cubicasa_train':
                n_tiles = 3328
            elif sid == 'antplan_all':
                n_tiles = 505

            prefix = f'{sid}:'
            excl_n = sum(1 for k in self._excluded if k.startswith(prefix))
            out.append({
                'id': sid,
                'name': meta['name'],
                'group': meta['group'],
                'kind': kind,
                'n_tiles': n_tiles or 0,
                'excluded_count': excl_n,
            })
        return out

    def get_shard(self, source_id: str) -> dict[str, Any]:
        if source_id not in self._sources:
            raise KeyError(f'Unknown source: {source_id}')
        with self._lock:
            if source_id in self._loaded:
                return self._loaded[source_id]

        meta = self._sources[source_id]
        kind = meta['kind']

        if kind == 'threedfront_zip':
            loader = ThreeDFrontZipLoader(meta['path'])
            audits = [
                {
                    'idx': e['idx'],
                    'scene_id': e['scene_id'],
                    'nodes': 0,
                    'wall': 0,
                    'window': 0,
                    'door': 0,
                    'furn': 0,
                    'other_ratio': 0.0,
                    'public_hits': [],
                    'is_residential': True,
                    'flags': ['residential'],
                    'status': 'good',
                }
                for e in loader.entries
            ]
            entry = {
                'id': source_id,
                'name': meta['name'],
                'kind': kind,
                'tdf': loader,
                'n_tiles': len(loader.entries),
                'audits': audits,
            }
        elif kind == 'rplan_cn_zip':
            loader = RplanCnZipLoader(meta['path'])
            audits = [
                {
                    'idx': e['idx'],
                    'scene_id': f'rplan_cn_{e["id"]}',
                    'nodes': 0,
                    'wall': 0,
                    'window': 0,
                    'door': 0,
                    'furn': 0,
                    'other_ratio': 0.0,
                    'public_hits': [],
                    'is_residential': True,
                    'flags': ['residential'],
                    'status': 'good',
                }
                for e in loader.entries
            ]
            entry = {
                'id': source_id,
                'name': meta['name'],
                'kind': kind,
                'rplan': loader,
                'n_tiles': len(loader.entries),
                'audits': audits,
            }
        elif kind == 'kujiale_layout':
            recs = load_spatiallm_records(meta['path'], max_records=meta.get('max_records'))
            audits = []
            for r in recs:
                audits.append({
                    'idx': r['idx'],
                    'scene_id': r['scene_id'],
                    'nodes': r['nodes'],
                    'wall': r['wall'],
                    'window': r['window'],
                    'door': r['door'],
                    'furn': r['furn'],
                    'other_ratio': 0.0,
                    'public_hits': [],
                    'is_residential': True,
                    'flags': ['residential'],
                    'status': r['status'],
                })
            entry = {
                'id': source_id,
                'name': meta['name'],
                'kind': kind,
                'records': recs,
                'n_tiles': len(recs),
                'audits': audits,
            }
        elif kind in ('msd_parquet', 'wallfirst_jsonl', 'antplan_svg'):
            if kind == 'msd_parquet':
                loader = MsdParquetLoader(meta['path'])
            elif kind == 'wallfirst_jsonl':
                loader = WallFirstJsonlLoader(meta['path'], source_prefix=meta.get('prefix', source_id))
            else:
                loader = AntPlanLoader(meta['path'])
            audits = [
                {
                    'idx': p['idx'],
                    'scene_id': p['scene_id'],
                    'nodes': p['nodes'],
                    'wall': p['wall'],
                    'window': p['window'],
                    'door': p['door'],
                    'furn': p.get('furn', p.get('rooms', 0)),
                    'other_ratio': 0.0,
                    'public_hits': [],
                    'is_residential': True,
                    'flags': ['residential'],
                    'status': p['status'],
                }
                for p in loader.plans
            ]
            entry = {
                'id': source_id,
                'name': meta['name'],
                'kind': kind,
                'plan_loader': loader,
                'n_tiles': len(loader.plans),
                'audits': audits,
            }
        elif kind == 'rplan_zip':
            loader = RplanZipLoader(meta['path'])
            audits = [
                {
                    'idx': e['idx'],
                    'scene_id': f'rplan_{e["id"]}',
                    'nodes': 0,
                    'wall': 0,
                    'window': 0,
                    'door': 0,
                    'furn': 0,
                    'other_ratio': 0.0,
                    'public_hits': [],
                    'is_residential': True,
                    'flags': ['residential'],
                    'status': 'good',
                }
                for e in loader.entries
            ]
            entry = {
                'id': source_id,
                'name': meta['name'],
                'kind': kind,
                'rplan': loader,
                'n_tiles': len(loader.entries),
                'audits': audits,
            }
        else:
            z = np.load(meta['path'])
            node_ptr = z['node_ptr']
            pts = z['pts']
            ptype = z['ptype']
            y = z['y']
            raw = z['raw']
            n_tiles = int(len(node_ptr) - 1)
            audits = []
            for i in range(n_tiles):
                s, e = int(node_ptr[i]), int(node_ptr[i + 1])
                a = audit_tile(y[s:e], raw[s:e], pts[s:e])
                a['idx'] = i
                audits.append(a)
            entry = {
                'id': source_id,
                'name': meta['name'],
                'kind': 'npz',
                'node_ptr': node_ptr,
                'pts': pts,
                'ptype': ptype,
                'y': y,
                'raw': raw,
                'n_tiles': n_tiles,
                'audits': audits,
            }

        with self._lock:
            self._loaded[source_id] = entry
        return entry

    def query_list(
        self,
        source_id: str,
        filt: str = 'all',
        offset: int = 0,
        limit: int = 80,
    ) -> dict[str, Any]:
        sh = self.get_shard(source_id)
        audits = sh['audits']

        counts = {
            'all': len(audits),
            'good': 0,
            'warn': 0,
            'bad': 0,
            'public': 0,
            'residential': 0,
            'excluded': 0,
        }
        filtered = []
        for a in audits:
            key = self.tile_key(source_id, a['idx'])
            is_ex = key in self._excluded
            counts[a['status']] += 1
            if a['public_hits']:
                counts['public'] += 1
            if a['is_residential']:
                counts['residential'] += 1
            if is_ex:
                counts['excluded'] += 1

            match = (
                filt == 'all'
                or (filt in ('good', 'warn', 'bad') and a['status'] == filt)
                or (filt == 'public' and bool(a['public_hits']))
                or (filt == 'residential' and a['is_residential'])
                or (filt == 'excluded' and is_ex)
                or (filt == 'active' and not is_ex)
            )
            if match:
                row = dict(a)
                row['excluded'] = is_ex
                row['exclude_reason'] = self._excluded.get(key, '')
                filtered.append(row)

        page = filtered[offset: offset + limit]
        ui_kind = sh['kind']
        if ui_kind == 'threedfront_zip':
            ui_kind = 'kujiale_layout'
        elif ui_kind == 'rplan_cn_zip':
            ui_kind = 'rplan_zip'
        elif ui_kind in ('msd_parquet', 'wallfirst_jsonl', 'antplan_svg'):
            ui_kind = 'npz'
        return {
            'source': source_id,
            'name': sh['name'],
            'kind': ui_kind,
            'counts': counts,
            'total_filtered': len(filtered),
            'offset': offset,
            'limit': limit,
            'items': page,
        }

    def get_tile_detail(
        self,
        source_id: str,
        idx: int,
        keep_doors: bool = False,
        snap_tol: float = 15.0,
    ) -> dict[str, Any]:
        sh = self.get_shard(source_id)
        if idx < 0 or idx >= sh['n_tiles']:
            raise IndexError(f'Tile index out of range: {idx}')

        key = self.tile_key(source_id, idx)
        audit = dict(sh['audits'][idx])
        audit['excluded'] = key in self._excluded
        audit['exclude_reason'] = self._excluded.get(key, '')

        if sh['kind'] == 'threedfront_zip':
            layout = sh['tdf'].get_layout(idx)
            audit['wall'] = len(layout['walls'])
            audit['door'] = len(layout['doors'])
            audit['window'] = len(layout['windows'])
            audit['furn'] = len(layout['furniture'])
            return {
                'source': source_id,
                'source_name': sh['name'],
                'kind': 'kujiale_layout',
                'idx': idx,
                'scene_id': layout['scene_id'],
                'n_tiles': sh['n_tiles'],
                'bbox': layout['bbox'],
                'audit': audit,
                'layout': layout,
            }

        if sh['kind'] == 'kujiale_layout':
            rec = sh['records'][idx]
            layout = parse_layout_text(rec['text'])
            return {
                'source': source_id,
                'source_name': sh['name'],
                'kind': 'kujiale_layout',
                'idx': idx,
                'scene_id': rec['scene_id'],
                'n_tiles': sh['n_tiles'],
                'bbox': layout['bbox'],
                'audit': audit,
                'layout': layout,
            }

        if sh['kind'] in ('msd_parquet', 'wallfirst_jsonl', 'antplan_svg'):
            detail = sh['plan_loader'].get_plan_detail(idx)
            return {
                'source': source_id,
                'source_name': sh['name'],
                'kind': 'npz',
                'idx': idx,
                'scene_id': detail['scene_id'],
                'n_tiles': sh['n_tiles'],
                'bbox': detail['bbox'],
                'audit': audit,
                'lines': detail['lines'],
                'entities': detail['entities'],
            }

        if sh['kind'] in ('rplan_zip', 'rplan_cn_zip'):
            pair = sh['rplan'].get_pair_b64(idx)
            return {
                'source': source_id,
                'source_name': sh['name'],
                'kind': 'rplan_zip',
                'idx': idx,
                'scene_id': pair['id'] if sh['kind'] == 'rplan_cn_zip' else f'rplan_{pair["id"]}',
                'n_tiles': sh['n_tiles'],
                'bbox': [0, 0, 256, 256],
                'audit': audit,
                'rplan': pair,
            }

        # Standard .npz vector graph tile
        s, e = int(sh['node_ptr'][idx]), int(sh['node_ptr'][idx + 1])
        pts = sh['pts'][s:e]
        ptype = sh['ptype'][s:e]
        y = sh['y'][s:e]
        raw = sh['raw'][s:e]

        valid = np.isfinite(pts).all(axis=(1, 2))
        survey_mask = filter_survey_mask(y, raw, keep_doors=keep_doors, keep_other_ratio=0.0)

        lines = []
        xs, ys = [], []
        for i in range(len(y)):
            if not valid[i]:
                continue
            coords = _pts_to_coords(pts[i], int(ptype[i]))
            if len(coords) < 2:
                continue
            for cx, cy in coords:
                xs.append(cx)
                ys.append(cy)
            cls_i = int(y[i])
            raw_i = int(raw[i])
            raw_zh = RAW_CLASS_ZH[raw_i] if 0 <= raw_i < len(RAW_CLASS_ZH) else f'未知({raw_i})'
            lines.append({
                'c': coords,
                'y': cls_i,
                'r': raw_i,
                'rz': raw_zh,
                'sv': bool(survey_mask[i]),
            })

        bbox = [min(xs), min(ys), max(xs), max(ys)] if xs else [0.0, 0.0, 1000.0, 1000.0]
        entities = build_native_entity_blocks(
            pts, y, raw, ptype,
            include_doors=keep_doors,
            snap_tol_mm=snap_tol,
        )
        return {
            'source': source_id,
            'source_name': sh['name'],
            'kind': 'npz',
            'idx': idx,
            'n_tiles': sh['n_tiles'],
            'bbox': [round(v, 1) for v in bbox],
            'audit': audit,
            'lines': lines,
            'entities': entities,
        }

    def set_exclude(self, source_id: str, idxs: list[int], excluded: bool, reason: str = '人工剔除') -> dict[str, Any]:
        with self._lock:
            for idx in idxs:
                key = self.tile_key(source_id, int(idx))
                if excluded:
                    self._excluded[key] = reason
                else:
                    self._excluded.pop(key, None)
            self._save_exclusions()
            prefix = f'{source_id}:'
            excl_n = sum(1 for k in self._excluded if k.startswith(prefix))
        return {'ok': True, 'excluded_count': excl_n, 'total_excluded': len(self._excluded)}

    def exclude_by_filter(self, source_id: str, kind: str) -> dict[str, Any]:
        sh = self.get_shard(source_id)
        targets = []
        reason = ''
        if kind == 'public':
            targets = [a['idx'] for a in sh['audits'] if a['public_hits']]
            reason = '自动剔除:公建/车库/影院'
        elif kind == 'bad':
            targets = [a['idx'] for a in sh['audits'] if a['status'] == 'bad']
            reason = '自动剔除:体检异常'
        elif kind == 'clear_source':
            with self._lock:
                prefix = f'{source_id}:'
                for k in [k for k in self._excluded if k.startswith(prefix)]:
                    self._excluded.pop(k, None)
                self._save_exclusions()
            return {'ok': True, 'affected': 0, 'excluded_count': 0}
        res = self.set_exclude(source_id, targets, True, reason)
        res['affected'] = len(targets)
        return res

    def export_dxf_bytes(self, source_id: str, idx: int, mode: str = 'raw', keep_doors: bool = False) -> bytes:
        detail = self.get_tile_detail(source_id, idx, keep_doors=keep_doors)
        if detail['kind'] == 'rplan_zip':
            raise ValueError('RPLAN 是像素配对图数据集，不支持导出矢量 DXF。')

        doc = ezdxf.new('R2010')
        doc.units = ezdxf.units.MM
        msp = doc.modelspace()

        if detail['kind'] == 'kujiale_layout':
            ly = detail['layout']
            for lname, col in [('房间区域', 30), ('墙体', 1), ('门', 40), ('窗', 4), ('主家具', 3), ('装饰摆件', 8)]:
                if lname not in doc.layers:
                    doc.layers.add(lname, color=col)
            for rm in ly.get('rooms') or []:
                if len(rm.get('points') or []) >= 3:
                    msp.add_lwpolyline(rm['points'], close=True, dxfattribs={'layer': '房间区域'})
                    lp = rm.get('label_pos')
                    if lp:
                        msp.add_mtext(f"{rm['zh']} {rm['area_m2']}m2", dxfattribs={'layer': '房间区域', 'char_height': 180}).set_location(lp)
            for w in ly['walls']:
                msp.add_line(w['a'], w['b'], dxfattribs={'layer': '墙体'})
            for d in ly['doors']:
                msp.add_line(d['a'], d['b'], dxfattribs={'layer': '门'})
            for win in ly['windows']:
                msp.add_line(win['a'], win['b'], dxfattribs={'layer': '窗'})
            for f in ly['furniture']:
                lname = '装饰摆件' if f['is_decor'] else '主家具'
                msp.add_lwpolyline(f['points'], close=True, dxfattribs={'layer': lname})
                msp.add_line(f['center'], f['front'], dxfattribs={'layer': lname})
            stream = io.StringIO()
            doc.write(stream)
            return stream.getvalue().encode('utf-8')

        # Standard .npz DXF export
        cls_aci = {0: 1, 1: 6, 2: 3, 3: 40, 4: 40, 5: 40, 6: 40, 7: 4, 8: 5, 9: 2, 10: 210, 11: 8}
        for i, (_, zh, _) in enumerate(TARGET_CLASSES):
            lname = f'标注_{zh.replace("/", "_")}'
            if lname not in doc.layers:
                doc.layers.add(lname, color=cls_aci.get(i, 7))

        solid_layers = {
            'wall_solid': ('实体_墙体块', 1),
            'curtain_solid': ('实体_幕墙块', 6),
            'window_solid': ('实体_窗块', 4),
            'core_solid': ('实体_楼梯电梯块', 2),
            'room_space': ('实体_房间区域', 3),
            'other_block': ('实体_其他封闭块', 8),
        }
        for lname, col in solid_layers.values():
            if lname not in doc.layers:
                doc.layers.add(lname, color=col)

        for ln in detail['lines']:
            if mode in ('survey', 'solid') and not ln['sv']:
                continue
            coords = ln['c']
            lname = f'标注_{TARGET_CLASSES[ln["y"]][1].replace("/", "_")}'
            if len(coords) == 2:
                msp.add_line(coords[0], coords[1], dxfattribs={'layer': lname})
            else:
                msp.add_lwpolyline(coords, dxfattribs={'layer': lname})

        if mode == 'solid':
            for blk in detail['entities']['blocks']:
                lname, col = solid_layers.get(blk['kind'], ('实体_其他封闭块', 8))
                pts = blk['points']
                if len(pts) < 3:
                    continue
                msp.add_lwpolyline(pts, close=True, dxfattribs={'layer': lname})
                if blk['kind'] in ('wall_solid', 'curtain_solid', 'window_solid'):
                    try:
                        hatch = msp.add_hatch(color=col, dxfattribs={'layer': lname})
                        hatch.paths.add_polyline_path(pts, is_closed=True)
                        for hole in blk.get('holes') or []:
                            if len(hole) >= 3:
                                hatch.paths.add_polyline_path(hole, is_closed=True)
                    except Exception:
                        pass

        stream = io.StringIO()
        doc.write(stream)
        return stream.getvalue().encode('utf-8')


STORE = DatasetStore()


class ViewerHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _send_json(self, obj: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path: Path, content_type: str) -> None:
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        try:
            if parsed.path in ('/', '/index.html'):
                self._send_file(STATIC_DIR / 'index.html', 'text/html; charset=utf-8')
                return
            if parsed.path == '/api/meta':
                self._send_json({
                    'classes': [
                        {'id': i, 'key': k, 'zh': zh, 'color': col}
                        for i, (k, zh, col) in enumerate(TARGET_CLASSES)
                    ],
                    'sources': STORE.list_sources(),
                    'exclusion_path': str(EXCLUSION_PATH),
                })
                return
            if parsed.path == '/api/list':
                src = qs.get('source', ['kj_spatiallm_val'])[0]
                filt = qs.get('filter', ['all'])[0]
                offset = int(qs.get('offset', ['0'])[0])
                limit = int(qs.get('limit', ['100'])[0])
                self._send_json(STORE.query_list(src, filt=filt, offset=offset, limit=limit))
                return
            if parsed.path == '/api/tile':
                src = qs.get('source', ['kj_spatiallm_val'])[0]
                idx = int(qs.get('idx', ['0'])[0])
                keep_doors = qs.get('keep_doors', ['0'])[0] == '1'
                snap_tol = float(qs.get('snap_tol', ['15'])[0])
                self._send_json(STORE.get_tile_detail(src, idx, keep_doors=keep_doors, snap_tol=snap_tol))
                return
            if parsed.path == '/api/export-dxf':
                src = qs.get('source', ['kj_spatiallm_val'])[0]
                idx = int(qs.get('idx', ['0'])[0])
                mode = qs.get('mode', ['solid'])[0]
                keep_doors = qs.get('keep_doors', ['0'])[0] == '1'
                data = STORE.export_dxf_bytes(src, idx, mode=mode, keep_doors=keep_doors)
                fname = f'{src}_item{idx:04d}_{mode}.dxf'
                self.send_response(HTTPStatus.OK)
                self.send_header('Content-Type', 'application/dxf')
                self.send_header('Content-Disposition', f'attachment; filename="{fname}"')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self._send_json({'error': 'Not found'}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({'error': str(exc)}, status=HTTPStatus.BAD_REQUEST)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            body = json.loads(self.rfile.read(length).decode('utf-8')) if length > 0 else {}
            if parsed.path == '/api/exclude':
                res = STORE.set_exclude(
                    body['source'],
                    body.get('idxs') or [body['idx']],
                    bool(body.get('excluded', True)),
                    str(body.get('reason') or '人工剔除'),
                )
                self._send_json(res)
                return
            if parsed.path == '/api/exclude-batch':
                res = STORE.exclude_by_filter(body['source'], body['kind'])
                self._send_json(res)
                return
            self._send_json({'error': 'Not found'}, status=HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self._send_json({'error': str(exc)}, status=HTTPStatus.BAD_REQUEST)


def main() -> None:
    ap = argparse.ArgumentParser(description='CAD & 酷家乐数据集透明浏览器')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8766)
    args = ap.parse_args()

    srv = ThreadingHTTPServer((args.host, args.port), ViewerHandler)
    print(f'数据集透明浏览器已启动: http://{args.host}:{args.port}', flush=True)
    print(f'剔除清单持久化路径: {EXCLUSION_PATH}', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()
