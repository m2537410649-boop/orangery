"""Train Clementine v02 Opening Cut/Merge GNN (`ClementinePartitionNet`).

Predicts P(CUT) for every candidate opening edge between adjacent vector atomic cells:
  - 0 (MERGE): cells belong to the same room (e.g., bay window alcove, split bathroom, long balcony)
  - 1 (CUT):   real doorway or open-space partition between different rooms
"""

from __future__ import annotations

import argparse
import json
import os
import random
import time
from typing import List, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from clementine.cells import CELL_NODE_DIM, CUT_EDGE_DIM
from clementine.model import RoomGATBlock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "数据/clementine")
MODEL_DIR = os.path.join(ROOT, "模型")
SOURCE_NAMES = {0: "msd", 1: "resplan", 2: "cubicasa5k", 3: "rplan_cn"}


class ClementinePartitionNet(nn.Module):
    """Symmetric Edge-Conditioned GNN for opening cut vs. merge classification."""

    def __init__(
        self,
        node_dim: int = CELL_NODE_DIM,
        edge_dim: int = CUT_EDGE_DIM,
        d_model: int = 96,
        n_layers: int = 4,
        n_heads: int = 4,
        dropout: float = 0.15,
    ):
        super().__init__()
        self.node_dim = node_dim
        self.edge_dim = edge_dim
        self.d_model = d_model
        self.n_layers = n_layers
        self.n_heads = n_heads

        self.node_enc = nn.Sequential(
            nn.Linear(node_dim, d_model),
            nn.LayerNorm(d_model),
            nn.GELU(),
            nn.Linear(d_model, d_model),
        )
        self.edge_enc = nn.Sequential(
            nn.Linear(edge_dim, d_model),
            nn.LayerNorm(d_model),
            nn.GELU(),
            nn.Linear(d_model, d_model),
        )
        self.blocks = nn.ModuleList(
            [RoomGATBlock(d_model=d_model, n_heads=n_heads, dropout=dropout) for _ in range(n_layers)]
        )
        self.norm = nn.LayerNorm(d_model)
        # Permutation-invariant pair head: [h_u + h_v, |h_u - h_v|, 0.5*(e_uv + e_vu)]
        self.cut_head = nn.Sequential(
            nn.Linear(d_model * 3, d_model),
            nn.LayerNorm(d_model),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(d_model, 1),
        )

    def forward(
        self,
        x: torch.Tensor,
        edge_index: torch.Tensor,
        edge_attr: torch.Tensor,
        batch: torch.Tensor,
        num_graphs: int,
        cand_uv: torch.Tensor,
        cand_eidx: torch.Tensor,
    ) -> torch.Tensor:
        h = self.node_enc(x)
        e = self.edge_enc(edge_attr) if edge_attr.numel() > 0 else edge_attr.new_zeros((0, self.d_model))
        for blk in self.blocks:
            h = blk(h, edge_index, e, batch, num_graphs)
        h = self.norm(h)
        if cand_uv.numel() == 0:
            return h.new_zeros((0,))
        hu = h[cand_uv[:, 0]]
        hv = h[cand_uv[:, 1]]
        e_sym = 0.5 * (e[cand_eidx[:, 0]] + e[cand_eidx[:, 1]])
        pair = torch.cat([hu + hv, torch.abs(hu - hv), e_sym], dim=-1)
        return self.cut_head(pair).squeeze(-1)

    def config(self) -> dict:
        return {
            "node_dim": self.node_dim,
            "edge_dim": self.edge_dim,
            "d_model": self.d_model,
            "n_layers": self.n_layers,
            "n_heads": self.n_heads,
        }


def _collate(graphs: List[dict]):
    xs, eis, eas, batches, uvs, eidxs, ys, srcs = [], [], [], [], [], [], [], []
    n_off = 0
    e_off = 0
    for gi, g in enumerate(graphs):
        x = g["x"]
        n = x.shape[0]
        xs.append(x)
        batches.append(torch.full((n,), gi, dtype=torch.long))
        ei = g["edge_index"]
        ne = ei.shape[1]
        if ne > 0:
            eis.append(ei + n_off)
            eas.append(g["edge_attr"])
        uvs.append(g["cand_uv"] + n_off)
        eidxs.append(g["cand_eidx"] + e_off)
        ys.append(g["y_cut"])
        srcs.append(torch.full((g["y_cut"].numel(),), int(g["source"]), dtype=torch.long))
        n_off += n
        e_off += ne

    return (
        torch.cat(xs, dim=0),
        torch.cat(eis, dim=1) if eis else torch.zeros((2, 0), dtype=torch.long),
        torch.cat(eas, dim=0) if eas else torch.zeros((0, CUT_EDGE_DIM), dtype=torch.float32),
        torch.cat(batches, dim=0),
        torch.cat(uvs, dim=0),
        torch.cat(eidxs, dim=0),
        torch.cat(ys, dim=0),
        torch.cat(srcs, dim=0),
        len(graphs),
    )


def _augment(x: torch.Tensor, ea: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor]:
    x = x.clone()
    xn = torch.randn_like(x) * 0.035
    xn[:, [10, 13]] = 0.0
    x = x + xn
    if ea.numel() > 0:
        ea = ea.clone()
        en = torch.randn_like(ea) * 0.03
        en[:, [0, 1, 4, 5, 6, 7, 8, 9]] = 0.0
        ea = ea + en
        # Randomly drop door symbol cues (30%) so model stays sharp on door-less bare surveys
        if random.random() < 0.30:
            ea[:, 9] = 0.0
    return x, ea


def _pick_device() -> torch.device:
    if torch.backends.mps.is_available():
        try:
            a = torch.zeros((4, 2), device="mps")
            idx = torch.tensor([0, 1, 0, 2], device="mps").unsqueeze(-1).expand(-1, 2)
            a.scatter_reduce_(0, idx, torch.ones((4, 2), device="mps"), reduce="amax", include_self=True)
            return torch.device("mps")
        except Exception:
            pass
    return torch.device("cpu")


@torch.no_grad()
def evaluate(model: nn.Module, graphs: List[dict], device: torch.device, batch_size: int = 96) -> dict:
    model.eval()
    probs_all, y_all, src_all = [], [], []
    for i in range(0, len(graphs), batch_size):
        x, ei, ea, batch, uv, eidx, y, src, ng = _collate(graphs[i : i + batch_size])
        logits = model(x.to(device), ei.to(device), ea.to(device), batch.to(device), ng, uv.to(device), eidx.to(device))
        probs_all.append(torch.sigmoid(logits).cpu().numpy())
        y_all.append(y.numpy())
        src_all.append(src.numpy())

    probs = np.concatenate(probs_all)
    ys = np.concatenate(y_all)
    srcs = np.concatenate(src_all)

    def _m(p: np.ndarray, t: np.ndarray, thr: float = 0.5) -> dict:
        pred = (p >= thr).astype(np.float32)
        acc = float((pred == t).mean())
        tp = int(((pred == 1) & (t == 1)).sum())
        fp = int(((pred == 1) & (t == 0)).sum())
        fn = int(((pred == 0) & (t == 1)).sum())
        tn = int(((pred == 0) & (t == 0)).sum())
        cut_p = tp / max(1, tp + fp)
        cut_r = tp / max(1, tp + fn)
        cut_f1 = 2 * cut_p * cut_r / max(1e-9, cut_p + cut_r)
        mrg_p = tn / max(1, tn + fn)
        mrg_r = tn / max(1, tn + fp)
        mrg_f1 = 2 * mrg_p * mrg_r / max(1e-9, mrg_p + mrg_r)
        return {
            "acc": round(acc * 100, 2),
            "cut_f1": round(cut_f1 * 100, 2),
            "merge_f1": round(mrg_f1 * 100, 2),
            "macro_f1": round(0.5 * (cut_f1 + mrg_f1) * 100, 2),
            "n": int(len(t)),
        }

    overall = _m(probs, ys)
    by_src = {}
    for sid, sname in SOURCE_NAMES.items():
        m = srcs == sid
        if m.any():
            by_src[sname] = _m(probs[m], ys[m])
    return {"overall": overall, "by_source": by_src}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="v02")
    ap.add_argument("--train-file", default=os.path.join(DATA_DIR, "partition_train.pt"))
    ap.add_argument("--val-file", default=os.path.join(DATA_DIR, "partition_val.pt"))
    ap.add_argument("--epochs", type=int, default=32)
    ap.add_argument("--batch-size", type=int, default=64)
    ap.add_argument("--lr", type=float, default=1.5e-3)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)

    train_g: List[dict] = torch.load(args.train_file, weights_only=False)
    val_g: List[dict] = torch.load(args.val_file, weights_only=False)
    print(f"Loaded partition train={len(train_g)} plans, val={len(val_g)} plans")

    pos = sum(float((g["y_cut"] > 0.5).sum().item()) for g in train_g)
    neg = sum(float((g["y_cut"] <= 0.5).sum().item()) for g in train_g)
    pos_weight = float(np.clip(neg / max(1.0, pos), 0.5, 2.5))
    print(f"Train edges: CUT={int(pos)}, MERGE={int(neg)}, pos_weight={pos_weight:.3f}")

    device = _pick_device()
    model = ClementinePartitionNet().to(device)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"Device: {device} | ClementinePartitionNet params: {n_params:,} ({n_params*4/1e6:.2f} MB)")

    criterion = nn.BCEWithLogitsLoss(pos_weight=torch.tensor([pos_weight], device=device))
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=2e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=args.epochs, eta_min=args.lr * 0.02)

    ckpt_name = f"clementine_partition_{args.version}"
    ckpt_path = os.path.join(MODEL_DIR, f"{ckpt_name}.pt")
    best_f1 = -1.0
    t0 = time.time()

    for ep in range(1, args.epochs + 1):
        model.train()
        random.shuffle(train_g)
        loss_sum = 0.0
        steps = 0
        for i in range(0, len(train_g), args.batch_size):
            x, ei, ea, batch, uv, eidx, y, _, ng = _collate(train_g[i : i + args.batch_size])
            x, ea = _augment(x, ea)
            optimizer.zero_grad(set_to_none=True)
            logits = model(x.to(device), ei.to(device), ea.to(device), batch.to(device), ng, uv.to(device), eidx.to(device))
            loss = criterion(logits, y.to(device))
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 2.0)
            optimizer.step()
            loss_sum += float(loss.item())
            steps += 1
        scheduler.step()

        ev = evaluate(model, val_g, device)
        ov = ev["overall"]
        bs = ev["by_source"]
        src_str = " | ".join(f"{k}:{v['macro_f1']:.1f}" for k, v in bs.items())
        star = ""
        if ov["macro_f1"] > best_f1:
            best_f1 = ov["macro_f1"]
            star = " ★"
            torch.save(
                {
                    "name": ckpt_name,
                    "family": "Citrus",
                    "model": "ClementinePartition",
                    "version": args.version,
                    "config": model.config(),
                    "state_dict": {k: v.detach().cpu() for k, v in model.state_dict().items()},
                    "val_metrics": ev,
                },
                ckpt_path,
            )
        if ep == 1 or ep % 4 == 0 or star:
            print(
                f"Ep {ep:02d}/{args.epochs} | loss={loss_sum/max(1,steps):.4f} | "
                f"val acc={ov['acc']:.2f}% CUT_F1={ov['cut_f1']:.2f}% MERGE_F1={ov['merge_f1']:.2f}% macro={ov['macro_f1']:.2f}% | {src_str}{star}"
            )

    print(f"Done in {time.time()-t0:.1f}s. Best macro F1={best_f1:.2f}%. Saved -> {ckpt_path}")


if __name__ == "__main__":
    main()
