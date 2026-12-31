"""Calamansi inference for the benchmark (run with 端到端识别/.venv/bin/python, called by run_bench.py).

Writes the exact workbench payload (same `ai_infer.build_payload` as production) plus a per-primitive npz:
length, predicted class, window / wall probability, and — when a truth file is given — the training-style
truth label of every primitive (`build_human_dataset.label_primitives_from_truth`).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

AI_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(AI_DIR))

from ai_infer import build_payload  # noqa: E402
from dxf_predict import predict_dxf  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('dxf')
    ap.add_argument('--unit', default='auto')
    ap.add_argument('--scope', default='')
    ap.add_argument('--region', default='')
    ap.add_argument('--ckpt', required=True)
    ap.add_argument('--truth', default='')
    ap.add_argument('--out-json', required=True)
    ap.add_argument('--out-npz', required=True)
    args = ap.parse_args()

    ckpt = Path(args.ckpt)
    P, preds, probs, n_tiles, dt = predict_dxf(
        Path(args.dxf), ckpt, unit=args.unit, scope=args.scope, region=args.region or None,
        ignore_dashed=True, force_device='auto', return_dashed=False,
    )
    payload = build_payload(P, preds, probs, n_tiles, dt, ckpt.stem)
    Path(args.out_json).write_text(json.dumps(payload, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')

    labels = np.full(len(preds), -1, dtype=np.int16)
    if args.truth:
        from build_human_dataset import label_primitives_from_truth
        truth = json.loads(Path(args.truth).read_text(encoding='utf-8'))
        labels = label_primitives_from_truth(P, truth.get('features') or [])
    n_cls = probs.shape[1] if probs.ndim == 2 else 0
    np.savez_compressed(
        args.out_npz,
        length=P['length'].astype(np.float32),
        pred=np.asarray(preds, dtype=np.int16),
        p_window=probs[:, 7].astype(np.float32) if n_cls > 7 else np.zeros(len(preds), np.float32),
        p_wall=(probs[:, 0] + probs[:, 1]).astype(np.float32) if n_cls > 1 else np.zeros(len(preds), np.float32),
        truth=labels,
    )


if __name__ == '__main__':
    main()
