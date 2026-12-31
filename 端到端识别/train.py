"""Train CADVectorNet v0.1 on FloorPlanCAD vector primitive graphs (Apple MPS / CPU / CUDA)."""
import argparse
import json
import math
import random
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from vector_net import CADVectorNet, TARGET_CLASSES


def load_shards(shard_dir: Path, max_tile_edges: int = 24000):
    """Load all .npz graph shards in shard_dir into compact RAM list of tile dicts.
    Edges are already sorted by (collinear first, then shortest distance), so slicing to
    max_tile_edges keeps all structural/touching edges while preventing 8 GB MPS OOM on dense tiles.
    """
    tiles = []
    for path in sorted(shard_dir.glob('*.npz')):
        z = np.load(path, allow_pickle=False)
        nptr = z['node_ptr']
        eptr = z['edge_ptr']
        x_all = z['x']
        y_all = z['y']
        ei_all = z['edge_index']
        ea_all = z['edge_attr']
        ey_all = z['edge_y']
        em_all = z['edge_mask']
        for i in range(len(nptr) - 1):
            ns, ne = int(nptr[i]), int(nptr[i + 1])
            es, ee = int(eptr[i]), int(eptr[i + 1])
            if ne - ns < 4:
                continue
            if max_tile_edges and (ee - es) > max_tile_edges:
                ee = es + max_tile_edges
            tiles.append({
                'x': x_all[ns:ne].astype(np.float32, copy=True),
                'y': y_all[ns:ne].astype(np.int64, copy=True),
                'ei': ei_all[:, es:ee].astype(np.int32, copy=True),
                'ea': ea_all[es:ee].astype(np.float32, copy=True),
                'ey': ey_all[es:ee].astype(np.float32, copy=True),
                'em': em_all[es:ee].astype(bool, copy=True),
            })
        z.close()
    return tiles


def augment_node_features(x: np.ndarray, rng: random.Random) -> np.ndarray:
    """Exact 8-fold dihedral (rot90 + flip) + coordinate jitter invariance.
    All 8 edge features (distances, cos_dtheta, abs_sin_dtheta, touch, collinear, perp, log_len_ratio)
    are strictly invariant under 90-degree rotations, reflections, and translations!
    """
    out = x.copy()
    k = rng.randrange(4)
    flip = rng.randrange(2)
    # cx_tile=10, cy_tile=11, cos2theta=6, sin2theta=7
    cx, cy = out[:, 10].copy(), out[:, 11].copy()
    c2, s2 = out[:, 6].copy(), out[:, 7].copy()
    if k == 1:  # 90 deg CCW
        cx, cy = 1.0 - cy, cx
        c2, s2 = -c2, -s2
    elif k == 2:  # 180 deg
        cx, cy = 1.0 - cx, 1.0 - cy
    elif k == 3:  # 270 deg CCW
        cx, cy = cy, 1.0 - cx
        c2, s2 = -c2, -s2
    if flip:  # horizontal mirror
        cx = 1.0 - cx
        s2 = -s2
    # Random translation jitter so model relies on local/global topology rather than tile edge bias
    cx += rng.uniform(-0.15, 0.15)
    cy += rng.uniform(-0.15, 0.15)
    out[:, 10] = cx
    out[:, 11] = cy
    out[:, 6] = c2
    out[:, 7] = s2
    return out


def make_batches(tiles, max_edges=32000, max_nodes=6000, shuffle=True, seed=0):
    order = list(range(len(tiles)))
    if shuffle:
        rng = random.Random(seed)
        rng.shuffle(order)
    batches, cur = [], []
    n_sum = e_sum = 0
    for idx in order:
        t = tiles[idx]
        tn = len(t['y'])
        te = t['ei'].shape[1]
        if cur and (e_sum + te > max_edges or n_sum + tn > max_nodes):
            batches.append(cur)
            cur, n_sum, e_sum = [], 0, 0
        cur.append(idx)
        n_sum += tn
        e_sum += te
    if cur:
        batches.append(cur)
    return batches


def collate(tiles, indices, augment=False, rng=None):
    xs, ys, eis, eas, eys, ems = [], [], [], [], [], []
    offset = 0
    for idx in indices:
        t = tiles[idx]
        x = augment_node_features(t['x'], rng) if augment else t['x']
        xs.append(x)
        ys.append(t['y'])
        if t['ei'].shape[1]:
            eis.append(t['ei'].astype(np.int64) + offset)
            eas.append(t['ea'])
            eys.append(t['ey'])
            ems.append(t['em'])
        offset += len(t['y'])
    x = torch.from_numpy(np.concatenate(xs, axis=0))
    y = torch.from_numpy(np.concatenate(ys, axis=0))
    if eis:
        ei = torch.from_numpy(np.concatenate(eis, axis=1))
        ea = torch.from_numpy(np.concatenate(eas, axis=0))
        ey = torch.from_numpy(np.concatenate(eys, axis=0))
        em = torch.from_numpy(np.concatenate(ems, axis=0))
    else:
        ei = torch.zeros((2, 0), dtype=torch.long)
        ea = torch.zeros((0, 8), dtype=torch.float32)
        ey = torch.zeros((0,), dtype=torch.float32)
        em = torch.zeros((0,), dtype=torch.bool)
    return x, y, ei, ea, ey, em


@torch.no_grad()
def evaluate(net, tiles, device, max_edges=24000):
    net.eval()
    nc = len(TARGET_CLASSES)
    tp = np.zeros(nc, dtype=np.int64)
    fp = np.zeros(nc, dtype=np.int64)
    fn = np.zeros(nc, dtype=np.int64)
    total_loss = 0.0
    total_nodes = 0
    edge_tp = edge_fp = edge_fn = 0

    batches = make_batches(tiles, max_edges=max_edges, shuffle=False)
    for b in batches:
        x, y, ei, ea, ey, em = collate(tiles, b, augment=False)
        x, y, ei, ea = x.to(device), y.to(device), ei.to(device), ea.to(device)
        ey, em = ey.to(device), em.to(device)
        nl, el = net(x, ei, ea)
        total_loss += float(F.cross_entropy(nl, y, reduction='sum').item())
        total_nodes += len(y)
        pred = nl.argmax(dim=-1).cpu().numpy()
        yt = y.cpu().numpy()
        for c in range(nc):
            p_c = pred == c
            t_c = yt == c
            tp[c] += int((p_c & t_c).sum())
            fp[c] += int((p_c & ~t_c).sum())
            fn[c] += int((~p_c & t_c).sum())
        if em.any():
            ep = (el[em] > 0).cpu().numpy()
            et = (ey[em] > 0.5).cpu().numpy()
            edge_tp += int((ep & et).sum())
            edge_fp += int((ep & ~et).sum())
            edge_fn += int((~ep & et).sum())

    f1s = {}
    for c, name in enumerate(TARGET_CLASSES):
        denom = 2 * tp[c] + fp[c] + fn[c]
        f1s[name] = float(2 * tp[c] / denom) if denom > 0 else 0.0
    # Aggregate door F1 (classes 3..6)
    d_tp = tp[3:7].sum()
    d_fp = fp[3:7].sum()
    d_fn = fn[3:7].sum()
    door_f1 = float(2 * d_tp / max(1, 2 * d_tp + d_fp + d_fn))
    wall_iou = float(tp[0] / max(1, tp[0] + fp[0] + fn[0]))
    edge_f1 = float(2 * edge_tp / max(1, 2 * edge_tp + edge_fp + edge_fn))
    macro_f1 = float(np.mean(list(f1s.values())))
    acc = float(tp.sum() / max(1, total_nodes))
    return {
        'val_loss': total_loss / max(1, total_nodes),
        'acc': acc,
        'macro_f1': macro_f1,
        'wall_f1': f1s['wall'],
        'wall_iou': wall_iou,
        'window_f1': f1s['window'],
        'door_f1': door_f1,
        'flue_f1': f1s.get('flue', 0.0),
        'edge_f1': edge_f1,
        'per_class_f1': f1s,
    }


def compute_class_weights(tiles, power=0.35):
    counts = np.zeros(len(TARGET_CLASSES), dtype=np.float64)
    for t in tiles:
        counts += np.bincount(t['y'], minlength=len(TARGET_CLASSES))
    freq = counts / max(1.0, counts.sum())
    w = 1.0 / np.power(np.maximum(freq, 1e-6), power)
    w = w / w.mean()
    # Cap extreme weights on ultra-rare classes to keep training stable
    w = np.clip(w, 0.35, 3.5)
    return torch.tensor(w, dtype=torch.float32)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--data', default=str(Path(__file__).parent / '数据/floorplancad/graphs'))
    ap.add_argument('--out', default=str(Path(__file__).parent / '模型/cad_vector_v01.pt'))
    ap.add_argument('--epochs', type=int, default=12)
    ap.add_argument('--hidden', type=int, default=96)
    ap.add_argument('--layers', type=int, default=6)
    ap.add_argument('--lr', type=float, default=2e-3)
    ap.add_argument('--max-edges', type=int, default=28000)
    ap.add_argument('--dropout', type=float, default=0.1)
    ap.add_argument('--wall-boost', type=float, default=1.0, help='Multiplier for wall class loss weight')
    ap.add_argument('--resume', default='')
    args = ap.parse_args()

    device = torch.device('mps' if torch.backends.mps.is_available() else 'cuda' if torch.cuda.is_available() else 'cpu')
    print(f'=== CADVectorNet Training on {device} (hidden={args.hidden}, layers={args.layers}, epochs={args.epochs}) ===', flush=True)

    t0 = time.time()
    train_tiles = load_shards(Path(args.data) / 'train')
    val_tiles = load_shards(Path(args.data) / 'val')
    print(f'Loaded train={len(train_tiles)} tiles, val={len(val_tiles)} tiles in {time.time() - t0:.1f}s', flush=True)

    class_w = compute_class_weights(train_tiles)
    if args.wall_boost != 1.0:
        class_w[0] = class_w[0] * args.wall_boost
    class_w = class_w.to(device)
    print('Class weights:', {c: round(float(w), 2) for c, w in zip(TARGET_CLASSES, class_w)}, flush=True)

    net = CADVectorNet(hidden=args.hidden, layers=args.layers, dropout=args.dropout).to(device)
    if args.resume and Path(args.resume).exists():
        ckpt = torch.load(args.resume, map_location=device, weights_only=False)
        net.load_state_dict(ckpt['model'])
        print(f'Resumed weights from {args.resume}', flush=True)
    n_params = sum(p.numel() for p in net.parameters())
    print(f'Model parameters: {n_params / 1e6:.2f}M', flush=True)

    opt = torch.optim.AdamW(net.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs, eta_min=args.lr * 0.05)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    best_score = -1.0
    history = []

    for epoch in range(1, args.epochs + 1):
        net.train()
        rng = random.Random(1000 + epoch)
        batches = make_batches(train_tiles, max_edges=args.max_edges, shuffle=True, seed=epoch)
        ep_loss = 0.0
        t_ep = time.time()

        for step, b in enumerate(batches, 1):
            x, y, ei, ea, ey, em = collate(train_tiles, b, augment=True, rng=rng)
            x, y, ei, ea = x.to(device), y.to(device), ei.to(device), ea.to(device)
            ey, em = ey.to(device), em.to(device)

            opt.zero_grad(set_to_none=True)
            nl, el = net(x, ei, ea)
            loss_node = F.cross_entropy(nl, y, weight=class_w)
            if em.any():
                pos_w = torch.tensor(1.95, device=device)
                loss_edge = F.binary_cross_entropy_with_logits(el[em], ey[em], pos_weight=pos_w)
                loss = loss_node + 0.35 * loss_edge
            else:
                loss = loss_node
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
            opt.step()
            ep_loss += float(loss.item())
            del x, y, ei, ea, ey, em, nl, el, loss, loss_node

            if device.type == 'mps' and step % 40 == 0:
                torch.mps.empty_cache()

            if step % 150 == 0 or step == len(batches):
                if device.type == 'mps':
                    torch.mps.synchronize()
                print(f'  ep {epoch:02d} [{step:4d}/{len(batches)}] loss={ep_loss/step:.4f} ({time.time()-t_ep:.0f}s)', flush=True)

        sched.step()
        if device.type == 'mps':
            torch.mps.synchronize()
        metrics = evaluate(net, val_tiles, device)
        metrics['epoch'] = epoch
        metrics['train_loss'] = ep_loss / max(1, len(batches))
        metrics['lr'] = opt.param_groups[0]['lr']
        metrics['sec'] = round(time.time() - t_ep, 1)
        history.append(metrics)

        # Primary selection score focuses on structural accuracy: wall + window + door + macro F1
        score = 0.45 * metrics['wall_f1'] + 0.2 * metrics['window_f1'] + 0.2 * metrics['door_f1'] + 0.15 * metrics['macro_f1']
        flag = ''
        if score > best_score:
            best_score = score
            flag = ' *BEST*'
            torch.save({
                'model': net.state_dict(),
                'config': {'hidden': args.hidden, 'layers': args.layers, 'dropout': args.dropout, 'classes': TARGET_CLASSES},
                'metrics': metrics,
                'epoch': epoch,
            }, out_path)
        print(
            f'Epoch {epoch:02d}/{args.epochs} ({metrics["sec"]}s) | '
            f'train={metrics["train_loss"]:.4f} val={metrics["val_loss"]:.4f} | '
            f'WallF1={metrics["wall_f1"]*100:.1f}% (IoU {metrics["wall_iou"]*100:.1f}%) '
            f'WinF1={metrics["window_f1"]*100:.1f}% DoorF1={metrics["door_f1"]*100:.1f}% '
            f'MacroF1={metrics["macro_f1"]*100:.1f}% EdgeF1={metrics["edge_f1"]*100:.1f}%{flag}',
            flush=True,
        )

    log_path = out_path.with_suffix('.metrics.json')
    log_path.write_text(json.dumps(history, indent=2, ensure_ascii=False))
    print(f'\nTraining complete! Best checkpoint: {out_path} (metrics: {log_path})', flush=True)


if __name__ == '__main__':
    main()
