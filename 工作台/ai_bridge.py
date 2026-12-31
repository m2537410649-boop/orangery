"""Bridge between the main CAD workbench and the isolated PyTorch Pure-AI engine.

Outputs 100% raw CADVectorNet primitive predictions directly to the workbench canvas
with ZERO geometric post-processing, ZERO HATCH splitting, ZERO beam/door/room synthesis.
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import Any

from home_rules import named

ROOT_DIR = Path(__file__).resolve().parents[1]
AI_DIR = ROOT_DIR / '端到端识别'
AI_PYTHON = AI_DIR / '.venv' / 'bin' / 'python'
AI_SCRIPT = AI_DIR / 'ai_infer.py'
ACTIVE_MODEL_FILE = AI_DIR / '模型' / 'active_model.json'
DEFAULT_DISPLAY_NAME = '纯 AI'
AI_CKPTS = [
    AI_DIR / '模型' / 'cad_vector_v02.pt',
    AI_DIR / '模型' / 'cad_vector_v01.pt',
]

# Direct 1-to-1 mapping from CADVectorNet class index -> workbench feature kind
_CLS_TO_KIND = {
    0: 'wall',     # wall
    1: 'wall',     # curtain_wall
    2: 'ignore',   # railing
    3: 'door',     # door_single
    4: 'door',     # door_double
    5: 'door',     # door_sliding
    6: 'door',     # door_other
    7: 'window',   # window
    8: 'opening',  # opening
    9: 'ignore',   # stairs
    10: 'ignore',  # elevator
    12: 'flue',    # flue
}


def active_checkpoint() -> Path | None:
    if ACTIVE_MODEL_FILE.exists():
        try:
            meta = json.loads(ACTIVE_MODEL_FILE.read_text(encoding='utf-8'))
            name = str(meta.get('active') or '').strip()
            if name:
                p = AI_DIR / '模型' / (name if name.endswith('.pt') else f'{name}.pt')
                if p.is_file():
                    return p
        except Exception:
            pass
    for p in AI_CKPTS:
        if p.exists():
            return p
    return None


def active_display_name() -> str:
    if ACTIVE_MODEL_FILE.exists():
        try:
            meta = json.loads(ACTIVE_MODEL_FILE.read_text(encoding='utf-8'))
            dn = str(meta.get('displayName') or '').strip()
            if dn:
                return dn
        except Exception:
            pass
    return DEFAULT_DISPLAY_NAME


def ai_status() -> dict[str, Any]:
    ckpt = active_checkpoint()
    ready = AI_PYTHON.exists() and AI_SCRIPT.exists() and ckpt is not None
    return {
        'available': ready,
        'model': ckpt.stem if ckpt else None,
        'displayName': active_display_name(),
        'python': str(AI_PYTHON) if AI_PYTHON.exists() else None,
    }


def run_ai_inference(
    dxf_path: Path,
    unit: str = 'auto',
    scope: str = '',
    region: str | None = None,
    timeout_sec: int = 90,
    device: str | None = None,
) -> dict[str, Any]:
    """Run Pure-AI CADVectorNet inference in `端到端识别/.venv` and return raw primitive JSON."""
    ckpt = active_checkpoint()
    if not AI_PYTHON.exists() or ckpt is None:
        raise RuntimeError('纯 AI 推理环境或模型权重未就绪（请确认 端到端识别/.venv 和 模型/ 存在）')

    infer_device = device or 'auto'
    if infer_device == 'auto':
        try:
            import ai_trainer  # type: ignore
            if ai_trainer.is_training_active():
                infer_device = 'cpu'
        except Exception:
            pass

    cmd = [
        str(AI_PYTHON),
        str(AI_SCRIPT),
        str(Path(dxf_path).resolve()),
        '--unit', unit or 'auto',
        '--scope', scope or '',
        '--ckpt', str(ckpt),
        '--device', infer_device,
    ]
    if region:
        cmd.extend(['--region', region])

    proc = subprocess.run(
        cmd,
        cwd=str(AI_DIR),
        capture_output=True,
        text=True,
        timeout=timeout_sec,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or '').strip().splitlines()
        tail = err[-1] if err else '未知推理错误'
        raise RuntimeError(f'纯 AI 引擎推理失败：{tail}')

    return json.loads(proc.stdout)


def build_pure_ai_features(
    ai_data: dict[str, Any],
    labels: list[dict[str, Any]] | None = None,
    fills: list[Any] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Map raw CADVectorNet primitive predictions 1-to-1 to workbench features (zero post-processing)."""
    model_tag = (ai_data.get('model') or 'v02').replace('cad_vector_', '')
    display_name = active_display_name()
    features: list[dict[str, Any]] = []
    kind_counters: dict[str, int] = {}

    for item in ai_data.get('raw_primitives') or []:
        pts = item.get('points') or []
        if len(pts) < 2:
            continue
        cls = int(item.get('cls', -1))
        kind = _CLS_TO_KIND.get(cls)
        if not kind:
            continue
        kind_counters[kind] = kind_counters.get(kind, 0) + 1
        idx = kind_counters[kind]
        cls_zh = str(item.get('cls_zh') or kind)
        prob_pct = round(float(item.get('prob', 0.0)) * 100.0, 1)
        features.append({
            'id': f'ai-{kind}-{idx}',
            'kind': kind,
            'name': cls_zh if kind == 'ignore' else '',
            'points': pts,
            'anchor': item.get('anchor') or pts[0],
            'solid': False,
            'rawAi': True,
            'aiClass': item.get('cls_name') or '',
            'aiProb': prob_pct,
            'evidence': f'{display_name} ({model_tag}) 原始预测（零修饰）：{cls_zh}（置信度 {prob_pct:.1f}%）',
            'aiDetected': True,
        })

    # Append Clementine (2nd Citrus Model) room polygons & semantic names when available
    rooms: list[dict[str, Any]] = []
    clem = ai_data.get('clementine') or {}
    clem_summary = clem.get('summary') or {}
    clem_rooms = clem.get('rooms') or []
    for idx, rm in enumerate(clem_rooms, start=1):
        rpts = rm.get('points') or []
        if len(rpts) < 3:
            continue
        rid = str(rm.get('id') or f'clementine-room-{idx}')
        rname = str(rm.get('name') or rm.get('cls_zh') or '房间')
        rprob = round(float(rm.get('prob', 0.0)) * 100.0, 1)
        rarea = float(rm.get('area', 0.0))
        ranchor = rm.get('anchor') or rpts[0]
        feat = {
            'id': rid,
            'kind': 'room',
            'name': rname,
            'points': rpts,
            'anchor': ranchor,
            'area': rarea,
            'solid': True,
            'rawAi': False,
            'clementine': True,
            'aiClass': rm.get('cls_name') or '',
            'aiProb': rprob,
            'aiTop3': rm.get('top3') or [],
            'evidence': str(rm.get('evidence') or f'Clementine 房间识别：{rname}（{rprob:.1f}%）'),
            'aiDetected': True,
        }
        features.append(feat)
        rooms.append({
            'id': rid,
            'kind': 'room',
            'name': rname,
            'area': rarea,
            'points': rpts,
            'anchor': ranchor,
            'aiClass': rm.get('cls_name') or '',
            'aiProb': rprob,
            'clementine': True,
        })

    stats = dict(ai_data.get('stats') or {})
    summary = {
        'mode': 'pure-ai-raw',
        'raw': True,
        'model': ai_data.get('model') or 'cad_vector_v02',
        'modelTag': model_tag,
        'displayName': display_name,
        'inferMs': stats.get('infer_ms', 0),
        'primitives': stats.get('primitives', 0),
        'walls': stats.get('wall_lines', 0),
        'windows': stats.get('window_lines', 0),
        'doors': stats.get('door_lines', 0),
        'flues': stats.get('flue_lines', 0),
        'openings': stats.get('opening_lines', 0),
        'misc': stats.get('misc_lines', 0),
        'rooms': len(rooms),
        'clementineModel': clem_summary.get('model') if rooms else None,
        'clementineVersion': clem_summary.get('version') if rooms else None,
        'clementineMs': clem_summary.get('elapsed_ms', 0) if rooms else 0,
        'clementineSoftCuts': clem_summary.get('n_soft_cuts', 0) if rooms else 0,
    }
    return features, rooms, summary


_LARGEST_M2 = {'corridor': 14.0, 'foyer': 14.0, 'storage': 14.0, 'bathroom': 16.0}      # classes of clementine/taxonomy.py


def _believable(pred: dict[str, Any], area: float, has_living: bool = False) -> dict[str, Any]:
    """No corridor of 23 m²: a class the size rules out gives way to the model's next choice (not a second living room)."""
    if area <= _LARGEST_M2.get(str(pred.get('cls_name') or ''), math.inf):
        return pred
    fits = [t for t in pred.get('top3') or [] if area <= _LARGEST_M2.get(str(t.get('cls') or ''), math.inf)]
    other = next((t for t in fits if not (has_living and t.get('cls') == 'living')), fits[0] if fits else None)
    if other is None:
        return pred
    return {**pred, 'cls_name': other['cls'], 'name': other['zh'], 'prob': round(100 * float(other.get('prob') or 0), 1),
            'evidence': f'{area:.1f} m²，按面积排除「{pred.get("name")}」后取次选'}


def enrich_citrange_rooms(
    features: list[dict[str, Any]],
    items: list[dict[str, Any]],
    openings: list[dict[str, Any]] | None = None,
    timeout_sec: int = 15,
) -> dict[str, Any] | None:
    """Use Clementine Room-GNN to fill semantic Chinese names for unnamed Citrange rooms.

    Never overwrites rooms that already have a CAD text label; gracefully no-ops if unavailable.
    """
    if not AI_PYTHON.exists():
        return None

    room_feats = [f for f in features if f.get('kind') in ('room', 'balcony') and len(f.get('points') or []) >= 3]
    unnamed_feats = [f for f in room_feats if not str(f.get('name') or '').strip()]
    if not unnamed_feats:
        return None

    areas = {str(f.get('id') or ''): float(f.get('area') or 0.0) for f in room_feats}
    payload = {
        'rooms': [
            {
                'id': f.get('id') or f'room-{i + 1}',
                'name': str(f.get('name') or '').strip(),
                'points': f.get('points') or [],
                'holes': f.get('holes') or [],
            }
            for i, f in enumerate(room_feats)
        ],
        'windows': [
            {'points': f.get('points') or [], 'solid': bool(f.get('solid'))}
            for f in features if f.get('kind') == 'window' and len(f.get('points') or []) >= 2
        ],
        'doors': [
            {'points': f.get('points') or []}
            for f in features if f.get('kind') == 'door' and len(f.get('points') or []) >= 2
        ],
        'openings': [
            {'a': op.get('a'), 'b': op.get('b'), 'kind': op.get('kind'), 'outside': bool(op.get('outside'))}
            for op in (openings or []) if op.get('a') and op.get('b')
        ],
        'flues': [
            {'points': f.get('points') or [], 'solid': bool(f.get('solid'))}
            for f in features if f.get('kind') == 'flue' and len(f.get('points') or []) >= 2
        ],
    }

    try:
        proc = subprocess.run(
            [str(AI_PYTHON), '-m', 'clementine.name_rooms'],
            cwd=str(AI_DIR),
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
        )
        if proc.returncode != 0:
            return None
        res = json.loads(proc.stdout)
        if not res.get('ok'):
            return None
    except Exception:
        return None

    raw = res.get('predictions') or {}
    has_living = any(named(row.get('name'), 'living', 'living-dining') for row in [*raw.values(), *room_feats])
    preds = {rid: _believable(pred, areas.get(rid, 0.0), has_living) for rid, pred in raw.items()}
    filled = 0
    anchor_to_name: dict[tuple[int, int], str] = {}
    for f in unnamed_feats:
        rid = str(f.get('id') or '')
        pred = preds.get(rid)
        if not pred or not pred.get('name'):
            continue
        f['name'] = pred['name']
        f['clementineNamed'] = True
        f['aiClass'] = pred.get('cls_name') or ''
        f['aiProb'] = pred.get('prob')
        f['aiTop3'] = pred.get('top3') or []
        f['evidence'] = pred.get('evidence') or f'Citrange 构面 · Clementine 命名：{pred["name"]}'
        filled += 1
        anc = f.get('anchor')
        if anc and len(anc) >= 2:
            anchor_to_name[(int(round(anc[0])), int(round(anc[1])))] = pred['name']

    # Sync newly filled names back to Citrange `items` list so downstream area/layout tools see them
    for it in items:
        if it.get('kind') not in ('flue', 'pipe', 'ac-outdoor') and not str(it.get('name') or '').strip():
            anc = it.get('anchor')
            if anc and len(anc) >= 2:
                nm = anchor_to_name.get((int(round(anc[0])), int(round(anc[1]))))
                if nm:
                    it['name'] = nm

    summ = dict(res.get('summary') or {})
    summ['filled'] = filled
    summ['totalRooms'] = len(room_feats)
    return summ
