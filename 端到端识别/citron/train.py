"""Train Citron (3rd Citrus AI Model — Native-Vector Autoregressive Layout Transformer) on MPS fp32."""

from __future__ import annotations

import argparse
import collections
import json
import math
import os
import random
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from citron.model import CitronNet
from citron.taxonomy import (
    BOS_TOKEN,
    BOUNDARY_DIM,
    END_TOKEN,
    FURN_CONT_DIM,
    FURN_TYPES,
    MAX_BOUNDARY_SEGS,
    MAX_FURN_ITEMS,
    ORI_BINS,
    OUT_CLS_SIZE,
    POS_BINS,
    ROOM_CATEGORIES,
    SIZE_BINS,
    augment_dihedral,
    quantize_angle,
    quantize_pos,
    quantize_size,
    sort_furniture_canonical,
)

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "数据/citron"
MODEL_DIR = ROOT / "模型"
SOURCE_NAMES = {0: "3dfront", 1: "spatiallm", 2: "antplan", 3: "il3d"}


def _gaussian_soft_ce(logits: torch.Tensor, target: torch.Tensor, n_bins: int, sigma: float = 1.0, circular: bool = False) -> torch.Tensor:
    """Smooth categorical cross-entropy with Gaussian kernel over adjacent bins (handles continuous quantization cleanly)."""
    if logits.numel() == 0:
        return logits.sum() * 0.0
    bins = torch.arange(n_bins, device=logits.device, dtype=torch.float32).unsqueeze(0)
    t = target.float().unsqueeze(1)
    diff = (bins - t).abs()
    if circular:
        diff = torch.minimum(diff, n_bins - diff)
    soft = torch.exp(-0.5 * (diff / sigma) ** 2)
    soft = soft / soft.sum(dim=-1, keepdim=True)
    log_p = F.log_softmax(logits, dim=-1)
    return -(soft * log_p).sum(dim=-1).mean()


def _collate(samples: List[dict], augment: bool = False) -> Dict[str, torch.Tensor]:
    B = len(samples)
    max_b = max(s["b_feats"].shape[0] for s in samples)
    max_b = min(max_b, MAX_BOUNDARY_SEGS)
    # Sequence length T = num_items + 1 (predicts item_0 .. item_{n-1}, then END)
    max_t = max(min(s["cls"].shape[0], MAX_FURN_ITEMS) for s in samples) + 1

    room_cat = torch.zeros(B, dtype=torch.long)
    room_global = torch.zeros((B, 8), dtype=torch.float32)
    b_feats = torch.zeros((B, max_b, BOUNDARY_DIM), dtype=torch.float32)
    b_pad = torch.ones((B, max_b), dtype=torch.bool)

    in_cls = torch.full((B, max_t), BOS_TOKEN, dtype=torch.long)
    in_cont = torch.zeros((B, max_t, FURN_CONT_DIM), dtype=torch.float32)
    tgt_cls = torch.full((B, max_t), -100, dtype=torch.long)
    tgt_px = torch.zeros((B, max_t), dtype=torch.long)
    tgt_py = torch.zeros((B, max_t), dtype=torch.long)
    tgt_sw = torch.zeros((B, max_t), dtype=torch.long)
    tgt_sd = torch.zeros((B, max_t), dtype=torch.long)
    tgt_ori = torch.zeros((B, max_t), dtype=torch.long)
    tgt_pad = torch.ones((B, max_t), dtype=torch.bool)
    furn_mask = torch.zeros((B, max_t), dtype=torch.bool)
    sources = torch.zeros(B, dtype=torch.long)

    for i, s in enumerate(samples):
        bf = s["b_feats"].numpy()[:max_b]
        rg = s["room_global"].numpy()
        cls_arr = s["cls"].numpy()[:MAX_FURN_ITEMS]
        cont_arr = s["cont"].numpy()[:MAX_FURN_ITEMS]

        if augment:
            rot_k = random.randint(0, 3)
            flip_x = random.random() < 0.5
            bf, rg, cont_arr = augment_dihedral(bf, rg, cont_arr, rot_k, flip_x)
            # Small jitter (+/- 1.5 cm normalized) on positions & sizes for robustness
            if len(cont_arr):
                cont_arr[:, 0:2] += np.random.normal(0.0, 0.008, size=(len(cont_arr), 2)).astype(np.float32)
                cont_arr[:, 2:4] *= np.random.uniform(0.97, 1.03, size=(len(cont_arr), 2)).astype(np.float32)
                # Re-sort canonically after rotation so autoregressive order stays deterministic!
                tmp_items = [
                    {
                        "cls": int(cls_arr[j]),
                        "x_norm": float(cont_arr[j, 0]),
                        "y_norm": float(cont_arr[j, 1]),
                        "w_m": float(cont_arr[j, 2]),
                        "d_m": float(cont_arr[j, 3]),
                        "sin_a": float(cont_arr[j, 4]),
                        "cos_a": float(cont_arr[j, 5]),
                    }
                    for j in range(len(cls_arr))
                ]
                tmp_items = sort_furniture_canonical(tmp_items)
                cls_arr = np.array([it["cls"] for it in tmp_items], dtype=np.int64)
                cont_arr = np.array(
                    [[it["x_norm"], it["y_norm"], it["w_m"], it["d_m"], it["sin_a"], it["cos_a"]] for it in tmp_items],
                    dtype=np.float32,
                )

        nb = bf.shape[0]
        nf = len(cls_arr)
        room_cat[i] = int(s["room_cat"])
        room_global[i] = torch.from_numpy(rg)
        b_feats[i, :nb] = torch.from_numpy(bf)
        b_pad[i, :nb] = False
        sources[i] = int(s["source"])

        # Step 0 input is BOS, predicts item 0; step k input is item k-1, predicts item k; step nf predicts END
        tgt_pad[i, : nf + 1] = False
        for k in range(nf):
            c_id = int(cls_arr[k])
            xn, yn, wm, dm, sa, ca = [float(v) for v in cont_arr[k]]
            rad = math.atan2(sa, ca)
            tgt_cls[i, k] = c_id
            tgt_px[i, k] = quantize_pos(xn)
            tgt_py[i, k] = quantize_pos(yn)
            tgt_sw[i, k] = quantize_size(wm)
            tgt_sd[i, k] = quantize_size(dm)
            tgt_ori[i, k] = quantize_angle(rad)
            furn_mask[i, k] = True

            # Feed as input to next step k+1
            in_cls[i, k + 1] = c_id
            in_cont[i, k + 1] = torch.tensor([xn, yn, wm, dm, sa, ca], dtype=torch.float32)

        tgt_cls[i, nf] = END_TOKEN

    return {
        "room_cat": room_cat,
        "room_global": room_global,
        "b_feats": b_feats,
        "b_pad": b_pad,
        "in_cls": in_cls,
        "in_cont": in_cont,
        "tgt_cls": tgt_cls,
        "tgt_px": tgt_px,
        "tgt_py": tgt_py,
        "tgt_sw": tgt_sw,
        "tgt_sd": tgt_sd,
        "tgt_ori": tgt_ori,
        "tgt_pad": tgt_pad,
        "furn_mask": furn_mask,
        "sources": sources,
    }


def _compute_losses(
    out: Dict[str, torch.Tensor],
    batch: Dict[str, torch.Tensor],
    return_stats: bool = True,
) -> Tuple[torch.Tensor, Optional[Dict[str, float]]]:
    # Compute losses in fp32 for rock-solid numerical precision even under bf16 autocast
    cls_loss = F.cross_entropy(out["cls"].float().reshape(-1, OUT_CLS_SIZE), batch["tgt_cls"].reshape(-1), ignore_index=-100)
    fm = batch["furn_mask"]
    px_loss = _gaussian_soft_ce(out["px"][fm].float(), batch["tgt_px"][fm], POS_BINS, sigma=1.1)
    py_loss = _gaussian_soft_ce(out["py"][fm].float(), batch["tgt_py"][fm], POS_BINS, sigma=1.1)
    sw_loss = _gaussian_soft_ce(out["sw"][fm].float(), batch["tgt_sw"][fm], SIZE_BINS, sigma=0.8)
    sd_loss = _gaussian_soft_ce(out["sd"][fm].float(), batch["tgt_sd"][fm], SIZE_BINS, sigma=0.8)
    ori_loss = _gaussian_soft_ce(out["ori"][fm].float(), batch["tgt_ori"][fm], ORI_BINS, sigma=0.5, circular=True)

    total = cls_loss + 0.70 * (px_loss + py_loss) + 0.50 * (sw_loss + sd_loss) + 0.65 * ori_loss
    if not return_stats:
        return total, None
    stats = {
        "total": float(total.item()),
        "cls": float(cls_loss.item()),
        "pos": float((px_loss + py_loss).item() * 0.5),
        "size": float((sw_loss + sd_loss).item() * 0.5),
        "ori": float(ori_loss.item()),
    }
    return total, stats


@torch.no_grad()
def evaluate(
    model: nn.Module,
    val_samples: List[dict],
    device: torch.device,
    batch_size: int = 128,
    amp_dtype: Optional[torch.dtype] = None,
) -> dict:
    model.eval()
    sums = collections.defaultdict(float)
    n_batches = 0
    cls_ok = cls_tot = 0
    ori_ok = ori_tot = 0
    pos_err_sum = 0.0
    pos_cnt = 0

    for i in range(0, len(val_samples), batch_size):
        chunk = val_samples[i : i + batch_size]
        batch = {k: v.to(device, non_blocking=True) for k, v in _collate(chunk, augment=False).items()}
        if amp_dtype is not None and device.type in ("mps", "cuda"):
            with torch.autocast(device.type, dtype=amp_dtype):
                out = model(
                    batch["room_cat"], batch["room_global"], batch["b_feats"], batch["b_pad"],
                    batch["in_cls"], batch["in_cont"],
                    batch["tgt_cls"], batch["tgt_px"], batch["tgt_py"], batch["tgt_sw"], batch["tgt_sd"],
                    batch["tgt_pad"],
                )
        else:
            out = model(
                batch["room_cat"], batch["room_global"], batch["b_feats"], batch["b_pad"],
                batch["in_cls"], batch["in_cont"],
                batch["tgt_cls"], batch["tgt_px"], batch["tgt_py"], batch["tgt_sw"], batch["tgt_sd"],
                batch["tgt_pad"],
            )
        _, st = _compute_losses(out, batch, return_stats=True)
        for k, v in (st or {}).items():
            sums[k] += v
        n_batches += 1

        # Accuracy metrics
        valid = batch["tgt_cls"] != -100
        cls_pred = out["cls"].argmax(dim=-1)
        cls_ok += int((cls_pred[valid] == batch["tgt_cls"][valid]).sum().item())
        cls_tot += int(valid.sum().item())

        fm = batch["furn_mask"]
        if fm.any():
            ori_pred = out["ori"][fm].argmax(dim=-1)
            ori_tgt = batch["tgt_ori"][fm]
            diff_o = (ori_pred - ori_tgt).abs()
            diff_o = torch.minimum(diff_o, ORI_BINS - diff_o)
            ori_ok += int((diff_o <= 1).sum().item())
            ori_tot += int(fm.sum().item())

            px_p = out["px"][fm].argmax(dim=-1).float()
            py_p = out["py"][fm].argmax(dim=-1).float()
            dx = (px_p - batch["tgt_px"][fm].float()) / (POS_BINS - 1) * 2.10
            dy = (py_p - batch["tgt_py"][fm].float()) / (POS_BINS - 1) * 2.10
            pos_err_sum += float(torch.hypot(dx, dy).sum().item())
            pos_cnt += int(fm.sum().item())

    return {
        "loss": round(sums["total"] / max(1, n_batches), 4),
        "cls_loss": round(sums["cls"] / max(1, n_batches), 4),
        "pos_loss": round(sums["pos"] / max(1, n_batches), 4),
        "size_loss": round(sums["size"] / max(1, n_batches), 4),
        "ori_loss": round(sums["ori"] / max(1, n_batches), 4),
        "cls_acc": round(100.0 * cls_ok / max(1, cls_tot), 2),
        "ori_acc": round(100.0 * ori_ok / max(1, ori_tot), 2),
        "pos_l2_norm": round(pos_err_sum / max(1, pos_cnt), 4),
    }


def _build_balanced_epoch_pool(train_samples: List[dict], rng: random.Random, max_samples: int = 0) -> List[dict]:
    """Balance wet rooms (kitchen/bathroom/balcony/entry) and complete shower/sink/stove examples."""
    shower_id = FURN_TYPES.index("shower")
    sink_id = FURN_TYPES.index("sink")
    stove_id = FURN_TYPES.index("stove")
    pool: List[dict] = []
    for s in train_samples:
        pool.append(s)
        rc = ROOM_CATEGORIES[int(s["room_cat"])]
        cls_set = set(s["cls"].tolist())
        if int(s["source"]) == 2:  # AntPlan architect rooms (rich kitchens/baths)
            pool.extend([s, s])
            if rc in ("kitchen", "bathroom", "balcony", "entry"):
                pool.extend([s, s])
        elif rc == "kitchen":
            reps = 4 if (sink_id in cls_set or stove_id in cls_set) else 2
            pool.extend([s] * reps)
        elif rc == "bathroom" and shower_id in cls_set:
            pool.extend([s] * 4)
        elif rc in ("balcony", "entry"):
            pool.extend([s] * 4)
        elif rc in ("study", "other"):
            pool.append(s)
    rng.shuffle(pool)
    if max_samples and len(pool) > max_samples:
        return pool[:max_samples]
    return pool


def _build_bucketed_batches(pool: List[dict], batch_size: int, rng: random.Random) -> List[List[dict]]:
    """Group rooms of similar boundary & furniture length to cut zero-padding waste (38% -> ~88% efficiency)."""
    keyed = [(s["b_feats"].shape[0] + rng.uniform(-1.5, 1.5), s["cls"].shape[0], s) for s in pool]
    keyed.sort(key=lambda x: (x[0], x[1]))
    batches = [[x[2] for x in keyed[i : i + batch_size]] for i in range(0, len(keyed), batch_size) if len(keyed[i : i + batch_size]) >= 4]
    rng.shuffle(batches)
    return batches


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="v01")
    ap.add_argument("--train-file", default=str(DATA_DIR / "citron_v01_train.pt"))
    ap.add_argument("--val-file", default=str(DATA_DIR / "citron_v01_val.pt"))
    ap.add_argument("--init-from", default="", help="Optional checkpoint to warm-start / fine-tune from")
    ap.add_argument("--epochs", type=int, default=16)
    ap.add_argument("--batch-size", type=int, default=256)
    ap.add_argument("--lr", type=float, default=3e-4)
    ap.add_argument("--d-model", type=int, default=224)
    ap.add_argument("--enc-layers", type=int, default=4)
    ap.add_argument("--dec-layers", type=int, default=6)
    ap.add_argument("--max-epoch-samples", type=int, default=30000, help="Cap on rooms sampled per epoch (0 = all)")
    ap.add_argument("--amp", default="bf16", choices=["bf16", "fp32"], help="Mixed precision mode (bf16 gives ~2.5x speedup on MPS/CUDA)")
    ap.add_argument("--quick", action="store_true", help="Fast 1-minute smoke preset (6000 rooms/ep x 4 epochs, no activate)")
    ap.add_argument("--no-activate", action="store_true", help="Do not overwrite citron_active.json")
    args = ap.parse_args()

    if args.quick:
        args.epochs = min(args.epochs, 4)
        args.max_epoch_samples = 6000
        args.no_activate = True

    device = torch.device("cuda" if torch.cuda.is_available() else ("mps" if torch.backends.mps.is_available() else "cpu"))
    amp_dtype = torch.bfloat16 if (args.amp == "bf16" and device.type in ("mps", "cuda")) else None
    train_samples = torch.load(args.train_file, weights_only=False)
    val_samples = torch.load(args.val_file, weights_only=False)

    if args.init_from:
        init_ck = torch.load(args.init_from, map_location="cpu", weights_only=False)
        model = CitronNet(**init_ck["config"]).to(device)
        model.load_state_dict(init_ck["state_dict"])
        print(f"Warm-started from {args.init_from} (config={init_ck['config']})", flush=True)
    else:
        model = CitronNet(
            d_model=args.d_model,
            n_heads=8,
            enc_layers=args.enc_layers,
            dec_layers=args.dec_layers,
            d_ff=args.d_model * 4,
            dropout=0.10,
        ).to(device)
    n_params = sum(p.numel() for p in model.parameters())
    amp_tag = "bf16" if amp_dtype is not None else "fp32"
    print(f"=== Citron {args.version} on {device} [{amp_tag}, bs={args.batch_size}, bucketed] | params={n_params:,} ({n_params*4/1e6:.1f} MB) ===", flush=True)
    print(f"Loaded train={len(train_samples)} rooms, val={len(val_samples)} rooms", flush=True)

    if args.init_from:
        ev0 = evaluate(model, val_samples, device, batch_size=args.batch_size, amp_dtype=amp_dtype)
        print(
            f"Ep 00 (init) | val={ev0['loss']:.4f} (cls={ev0['cls_acc']:.1f}% ori={ev0['ori_acc']:.1f}% posL2={ev0['pos_l2_norm']:.3f})",
            flush=True,
        )

    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-2, betas=(0.9, 0.95))
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs, eta_min=args.lr * 0.05)

    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    ckpt_name = f"citron_{args.version}"
    ckpt_path = MODEL_DIR / f"{ckpt_name}.pt"
    metrics_path = MODEL_DIR / f"{ckpt_name}.metrics.json"

    best_loss = float("inf")
    best_ev = None
    history = []
    t0 = time.time()

    for ep in range(1, args.epochs + 1):
        t_ep = time.time()
        model.train()
        rng = random.Random(2026 + ep)
        pool = _build_balanced_epoch_pool(train_samples, rng, max_samples=args.max_epoch_samples)
        batches = _build_bucketed_batches(pool, args.batch_size, rng)

        loss_acc = torch.zeros((), device=device)
        steps = 0
        for chunk in batches:
            batch = {k: v.to(device, non_blocking=True) for k, v in _collate(chunk, augment=True).items()}
            opt.zero_grad(set_to_none=True)
            if amp_dtype is not None:
                with torch.autocast(device.type, dtype=amp_dtype):
                    out = model(
                        batch["room_cat"], batch["room_global"], batch["b_feats"], batch["b_pad"],
                        batch["in_cls"], batch["in_cont"],
                        batch["tgt_cls"], batch["tgt_px"], batch["tgt_py"], batch["tgt_sw"], batch["tgt_sd"],
                        batch["tgt_pad"],
                    )
                    loss, _ = _compute_losses(out, batch, return_stats=False)
            else:
                out = model(
                    batch["room_cat"], batch["room_global"], batch["b_feats"], batch["b_pad"],
                    batch["in_cls"], batch["in_cont"],
                    batch["tgt_cls"], batch["tgt_px"], batch["tgt_py"], batch["tgt_sw"], batch["tgt_sd"],
                    batch["tgt_pad"],
                )
                loss, _ = _compute_losses(out, batch, return_stats=False)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.5)
            opt.step()
            loss_acc = loss_acc + loss.detach()
            steps += 1

        sched.step()
        if device.type == "mps":
            torch.mps.synchronize()
            torch.mps.empty_cache()

        tr_loss = float(loss_acc.item()) / max(1, steps)
        ev = evaluate(model, val_samples, device, batch_size=args.batch_size, amp_dtype=amp_dtype)
        star = ""
        if ev["loss"] < best_loss:
            best_loss = ev["loss"]
            best_ev = ev
            star = " ★"
            if not args.quick:
                torch.save(
                    {
                        "name": ckpt_name,
                        "family": "Citrus",
                        "model": "Citron",
                        "version": args.version,
                        "config": model.config(),
                        "room_categories": list(ROOM_CATEGORIES),
                        "furn_types": list(FURN_TYPES),
                        "state_dict": {k: v.detach().cpu() for k, v in model.state_dict().items()},
                        "val_metrics": ev,
                        "epoch": ep,
                    },
                    ckpt_path,
                )

        rec = {"epoch": ep, "train_loss": round(tr_loss, 4), "val": ev, "sec": round(time.time() - t_ep, 1)}
        history.append(rec)
        print(
            f"Ep {ep:02d}/{args.epochs} | tr={rec['train_loss']:.4f} | "
            f"val={ev['loss']:.4f} (cls={ev['cls_acc']:.1f}% ori={ev['ori_acc']:.1f}% posL2={ev['pos_l2_norm']:.3f}) | "
            f"{rec['sec']:.1f}s{star}",
            flush=True,
        )

    elapsed = time.time() - t0
    if not args.quick:
        metrics_path.write_text(
            json.dumps(
                {"name": ckpt_name, "params": n_params, "elapsed_s": round(elapsed, 1), "best_val": best_ev, "history": history},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        if not args.no_activate:
            active_p = MODEL_DIR / "citron_active.json"
            active_p.write_text(
                json.dumps({"active": ckpt_name, "display_name": f"Citron {args.version}", "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
    print(f"Done in {elapsed:.1f}s! Best val_loss={best_loss:.4f} -> {ckpt_path}", flush=True)


if __name__ == "__main__":
    main()
