"""Train Clementine (2nd Citrus Model — Room-GNN) on unified whole-apartment room graphs."""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import time
from typing import Dict, List, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from clementine.model import ClementineNet
from clementine.taxonomy import IGNORE_LABEL, NUM_CLASSES, ROOM_CLASSES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "数据/clementine")
MODEL_DIR = os.path.join(ROOT, "模型")
SOURCE_NAMES = {0: "msd", 1: "resplan", 2: "cubicasa5k", 3: "rplan_cn", 4: "3dfront"}


def _collate(graphs: List[dict]) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, int]:
    xs, eis, eas, ys, batches, srcs = [], [], [], [], [], []
    offset = 0
    for gi, g in enumerate(graphs):
        x = g["x"]
        n = x.shape[0]
        xs.append(x)
        ys.append(g["y"])
        ei = g["edge_index"]
        if ei.numel() > 0:
            eis.append(ei + offset)
            eas.append(g["edge_attr"])
        batches.append(torch.full((n,), gi, dtype=torch.long))
        srcs.append(torch.full((n,), int(g["source"]), dtype=torch.long))
        offset += n

    x_cat = torch.cat(xs, dim=0)
    y_cat = torch.cat(ys, dim=0)
    batch_cat = torch.cat(batches, dim=0)
    src_cat = torch.cat(srcs, dim=0)
    if eis:
        ei_cat = torch.cat(eis, dim=1)
        ea_cat = torch.cat(eas, dim=0)
    else:
        ei_cat = torch.zeros((2, 0), dtype=torch.long)
        ea_cat = torch.zeros((0, 10), dtype=torch.float32)
    return x_cat, ei_cat, ea_cat, y_cat, batch_cat, src_cat, len(graphs)


def _augment_batch(x: torch.Tensor, edge_attr: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
    """Domain-robustness augmentation for real CAD enclosure noise & partial cues."""
    x = x.clone()
    # Slight geometric jitter (+/- 5%) on continuous log-scale / ratio features
    noise = torch.randn_like(x) * 0.04
    # Do not add Gaussian noise to binary indicator columns (14, 18, 19, 20, 21, 24)
    bin_cols = [14, 18, 19, 20, 21, 24]
    noise[:, bin_cols] = 0.0
    x = x + noise

    # Randomly mask out entrance door signal (20%) so model handles unlabeled entry doors gracefully
    if random.random() < 0.20:
        x[:, 18] = 0.0
        x[:, 19] = 0.0
        x[:, 26] = 0.0

    # Randomly mask out shaft/flue signal (25%) so model generalizes across both shafted & unshafted plans
    if random.random() < 0.25:
        x[:, 20] = 0.0
        x[:, 21] = 0.0

    # Randomly jitter edge lengths/widths slightly
    if edge_attr.numel() > 0:
        edge_attr = edge_attr.clone()
        enoise = torch.randn_like(edge_attr) * 0.03
        enoise[:, [0, 1, 2, 8, 9]] = 0.0
        edge_attr = edge_attr + enoise

    return x, edge_attr


def _pick_device(req: str) -> torch.device:
    if req == "cpu":
        return torch.device("cpu")
    if req in ("auto", "mps") and torch.backends.mps.is_available():
        # Quick smoke test for scatter_reduce_ on MPS
        try:
            a = torch.zeros((4, 2), device="mps")
            idx = torch.tensor([0, 1, 0, 2], device="mps").unsqueeze(-1).expand(-1, 2)
            src = torch.ones((4, 2), device="mps")
            a.scatter_reduce_(0, idx, src, reduce="amax", include_self=True)
            return torch.device("mps")
        except Exception:
            print("[warn] MPS scatter_reduce_ unavailable, falling back to CPU")
    return torch.device("cpu")


@torch.no_grad()
def evaluate(
    model: nn.Module,
    graphs: List[dict],
    device: torch.device,
    batch_size: int = 128,
) -> dict:
    model.eval()
    all_preds, all_y, all_src = [], [], []
    for i in range(0, len(graphs), batch_size):
        chunk = graphs[i : i + batch_size]
        x, ei, ea, y, batch, src, ng = _collate(chunk)
        logits = model(x.to(device), ei.to(device), ea.to(device), batch.to(device), ng)
        preds = logits.argmax(dim=-1).cpu()
        mask = y != IGNORE_LABEL
        all_preds.append(preds[mask])
        all_y.append(y[mask])
        all_src.append(src[mask])

    preds = torch.cat(all_preds).numpy()
    ys = torch.cat(all_y).numpy()
    srcs = torch.cat(all_src).numpy()

    def _metrics(p: np.ndarray, t: np.ndarray) -> dict:
        acc = float((p == t).mean()) if len(t) else 0.0
        per_cls = {}
        f1s = []
        for cid, cname in enumerate(ROOM_CLASSES):
            tp = int(((p == cid) & (t == cid)).sum())
            fp = int(((p == cid) & (t != cid)).sum())
            fn = int(((p != cid) & (t == cid)).sum())
            sup = tp + fn
            prec = tp / max(1, tp + fp)
            rec = tp / max(1, tp + fn)
            f1 = 2 * prec * rec / max(1e-9, prec + rec)
            per_cls[cname] = {"f1": round(f1 * 100, 2), "p": round(prec * 100, 2), "r": round(rec * 100, 2), "n": sup}
            if sup > 0:
                f1s.append(f1)
        return {
            "acc": round(acc * 100, 2),
            "macro_f1": round(float(np.mean(f1s)) * 100, 2) if f1s else 0.0,
            "n": int(len(t)),
            "per_class": per_cls,
        }

    overall = _metrics(preds, ys)
    by_source = {}
    for sid, sname in SOURCE_NAMES.items():
        m = srcs == sid
        if m.any():
            by_source[sname] = _metrics(preds[m], ys[m])
    return {"overall": overall, "by_source": by_source}


def main() -> None:
    parser = argparse.ArgumentParser(description="Train Clementine Room-GNN")
    parser.add_argument("--version", default="v01")
    parser.add_argument("--commercial-only", action="store_true")
    parser.add_argument("--train-file", default="")
    parser.add_argument("--val-file", default="")
    parser.add_argument("--epochs", type=int, default=40)
    parser.add_argument("--batch-size", type=int, default=96)
    parser.add_argument("--lr", type=float, default=1.5e-3)
    parser.add_argument("--d-model", type=int, default=96)
    parser.add_argument("--n-layers", type=int, default=5)
    parser.add_argument("--dropout", type=float, default=0.15)
    parser.add_argument("--device", default="auto")
    parser.add_argument("--amp", default="bf16", choices=["bf16", "fp32"])
    parser.add_argument("--init-from", default="")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)

    suffix = "_commercial" if args.commercial_only else ""
    train_path = args.train_file or os.path.join(DATA_DIR, f"train{suffix}.pt")
    val_path = args.val_file or os.path.join(DATA_DIR, f"val{suffix}.pt")
    train_graphs: List[dict] = torch.load(train_path, weights_only=False)
    val_graphs: List[dict] = torch.load(val_path, weights_only=False)
    print(f"Loaded train={len(train_graphs)} plans, val={len(val_graphs)} plans")

    # Compute gentle inverse-sqrt class weights so rare spaces (kitchen/balcony/foyer/storage) get crisp recall
    cls_counts = np.zeros(NUM_CLASSES, dtype=np.float64)
    by_src: Dict[int, List[dict]] = collections.defaultdict(list)
    for g in train_graphs:
        by_src[int(g["source"])].append(g)
        for y in g["y"].tolist():
            if y != IGNORE_LABEL:
                cls_counts[y] += 1
    inv_sqrt = np.where(cls_counts > 0, 1.0 / np.sqrt(np.maximum(cls_counts, 1.0)), 0.0)
    inv_sqrt = inv_sqrt / max(1e-9, inv_sqrt[inv_sqrt > 0].mean())
    cls_weights = np.clip(inv_sqrt, 0.55, 2.2).astype(np.float32)
    print("Class counts:", {ROOM_CLASSES[i]: int(cls_counts[i]) for i in range(NUM_CLASSES)})
    print("Class weights:", {ROOM_CLASSES[i]: round(float(cls_weights[i]), 3) for i in range(NUM_CLASSES)})

    # Upsample CubiCasa5K mildly per epoch (x2.5) so foyer/corridor/storage/balcony cues aren't drowned by ResPlan
    epoch_pool: List[dict] = []
    for sid, items in by_src.items():
        if sid == 2:  # cubicasa5k
            epoch_pool.extend(items)
            epoch_pool.extend(items)
            epoch_pool.extend(items[: len(items) // 2])
        else:
            epoch_pool.extend(items)
    print(f"Epoch sampling pool size: {len(epoch_pool)} plans/epoch")

    device = _pick_device(args.device)
    amp_dtype = torch.bfloat16 if (args.amp == "bf16" and device.type in ("mps", "cuda")) else None
    print(f"Device: {device} | amp: {'bf16' if amp_dtype else 'fp32'}")

    model = ClementineNet(
        d_model=args.d_model,
        n_layers=args.n_layers,
        dropout=args.dropout,
    ).to(device)
    if args.init_from:
        ck0 = torch.load(args.init_from, map_location="cpu", weights_only=False)
        model.load_state_dict(ck0["state_dict"])
        print(f"Warm-started from {args.init_from}")
    n_params = sum(p.numel() for p in model.parameters())
    print(f"ClementineNet params: {n_params:,} ({n_params * 4 / 1e6:.2f} MB fp32)")

    weight_t = torch.from_numpy(cls_weights).to(device)
    criterion = nn.CrossEntropyLoss(weight=weight_t, ignore_index=IGNORE_LABEL, label_smoothing=0.03)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=2e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs, eta_min=args.lr * 0.02)

    os.makedirs(MODEL_DIR, exist_ok=True)
    ckpt_name = f"clementine_{args.version}{suffix}"
    ckpt_path = os.path.join(MODEL_DIR, f"{ckpt_name}.pt")
    metrics_path = os.path.join(MODEL_DIR, f"{ckpt_name}.metrics.json")

    best_score = -1.0
    best_metrics = None
    t0 = time.time()

    for ep in range(1, args.epochs + 1):
        model.train()
        random.shuffle(epoch_pool)
        loss_acc = torch.zeros((), device=device)
        steps = 0
        for i in range(0, len(epoch_pool), args.batch_size):
            chunk = epoch_pool[i : i + args.batch_size]
            x, ei, ea, y, batch, _, ng = _collate(chunk)
            x, ea = _augment_batch(x, ea)
            optimizer.zero_grad(set_to_none=True)
            if amp_dtype is not None:
                with torch.autocast(device.type, dtype=amp_dtype):
                    logits = model(x.to(device), ei.to(device), ea.to(device), batch.to(device), ng)
                loss = criterion(logits.float(), y.to(device))
            else:
                logits = model(x.to(device), ei.to(device), ea.to(device), batch.to(device), ng)
                loss = criterion(logits, y.to(device))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            optimizer.step()
            loss_acc = loss_acc + loss.detach()
            steps += 1
        scheduler.step()
        loss_sum = float(loss_acc.item())

        ev = evaluate(model, val_graphs, device)
        ov = ev["overall"]
        bs = ev["by_source"]
        # Balanced selection score: overall macro F1 + source-balanced macro F1
        src_f1s = [v["macro_f1"] for v in bs.values()]
        score = 0.5 * ov["macro_f1"] + 0.5 * (sum(src_f1s) / max(1, len(src_f1s)))

        src_str = " | ".join(f"{k}:{v['acc']:.1f}/{v['macro_f1']:.1f}" for k, v in bs.items())
        star = ""
        if score > best_score:
            best_score = score
            best_metrics = ev
            star = " ★"
            torch.save(
                {
                    "name": ckpt_name,
                    "family": "Citrus",
                    "model": "Clementine",
                    "version": args.version,
                    "config": model.config(),
                    "classes": list(ROOM_CLASSES),
                    "state_dict": {k: v.detach().cpu() for k, v in model.state_dict().items()},
                    "best_score": round(best_score, 3),
                    "val_metrics": ev,
                },
                ckpt_path,
            )

        if ep == 1 or ep % 5 == 0 or star:
            print(
                f"Ep {ep:02d}/{args.epochs} | loss={loss_sum/max(1,steps):.4f} | "
                f"val acc={ov['acc']:.2f}% macroF1={ov['macro_f1']:.2f}% | {src_str}{star}"
            )

    elapsed = time.time() - t0
    print(f"\nDone in {elapsed:.1f}s. Best score={best_score:.2f}. Saved -> {ckpt_path}")
    if best_metrics:
        print("Best per-class Val F1:")
        for cname, st in best_metrics["overall"]["per_class"].items():
            print(f"  {cname:10s} F1={st['f1']:5.2f}% (P={st['p']:5.2f}%, R={st['r']:5.2f}%, n={st['n']})")
        with open(metrics_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "name": ckpt_name,
                    "elapsed_s": round(elapsed, 1),
                    "params": n_params,
                    "best_score": round(best_score, 3),
                    "val_metrics": best_metrics,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )

        if not args.commercial_only:
            active_path = os.path.join(MODEL_DIR, "clementine_active.json")
            with open(active_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "active": ckpt_name,
                        "display_name": f"Clementine {args.version}",
                        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    },
                    f,
                    ensure_ascii=False,
                    indent=2,
                )
            print(f"Activated -> {active_path}")


if __name__ == "__main__":
    main()
