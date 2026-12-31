"""Mixed-domain fine-tuning (Cleaned Residential FloorPlanCAD + Real Chinese Survey DXFs).

Key upgrades over naive fine-tuning:
1. Automatically filters out non-residential / public-building FloorPlanCAD tiles
   (parking spots, cinema row chairs, urinals, escalators, squat toilets) + user blacklist (`剔除清单.json`).
2. Survey-style domain-alignment augmentation on FloorPlanCAD anchor tiles:
   - Randomly strips 75%-100% of furniture/clutter (`other`) primitives to mimic bare survey drawings.
   - Randomly strips door arcs/leaves so the model recognizes interior walls without door symbols.
   - Applies 0.60x-1.18x scale perturbation so 200mm walls map cleanly onto 100-120mm partition walls.
3. Oversamples real survey DXF tiles (strictly holding out `一整套设计图纸.dxf` & `新測試_量房.dxf`).
"""
import argparse
import json
import random
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from train import augment_node_features, evaluate, load_shards
from vector_net import CADVectorNet, TARGET_CLASSES, load_weights_compat

# Non-residential / public-building raw IDs in FloorPlanCAD
PUBLIC_RAW_IDS = {26, 27, 31, 33, 34}  # squat toilet, urinal, escalator, row chairs, parking spot
WALL_Y = 0
CURTAIN_Y = 1
DOOR_YS = (3, 4, 5, 6)
OTHER_Y = 11


def load_clean_fpc_shards(shard_dir: Path, source_prefix: str, exclusion_map: dict, max_tile_edges: int = 24000):
    """Load FloorPlanCAD shards while filtering out public/parking/cinema tiles & user-excluded tiles."""
    tiles = []
    skipped_public = 0
    skipped_few_wall = 0
    skipped_excl = 0

    for path in sorted(shard_dir.glob('*.npz')):
        src_id = f'{source_prefix}_{path.stem.replace("-", "_")}' if source_prefix == 'fp' else source_prefix
        z = np.load(path, allow_pickle=False)
        nptr = z['node_ptr']
        eptr = z['edge_ptr']
        x_all = z['x']
        y_all = z['y']
        raw_all = z['raw']
        ei_all = z['edge_index']
        ea_all = z['edge_attr']
        ey_all = z['edge_y']
        em_all = z['edge_mask']
        for i in range(len(nptr) - 1):
            if f'{src_id}:{i}' in exclusion_map:
                skipped_excl += 1
                continue
            ns, ne = int(nptr[i]), int(nptr[i + 1])
            es, ee = int(eptr[i]), int(eptr[i + 1])
            if ne - ns < 8:
                continue
            y_slice = y_all[ns:ne]
            raw_slice = raw_all[ns:ne]
            # Filter out parking lots / cinemas / public restrooms / escalators
            if np.isin(raw_slice, list(PUBLIC_RAW_IDS)).any():
                skipped_public += 1
                continue
            if int((y_slice == WALL_Y).sum() + (y_slice == CURTAIN_Y).sum()) < 6:
                skipped_few_wall += 1
                continue
            if max_tile_edges and (ee - es) > max_tile_edges:
                ee = es + max_tile_edges
            tiles.append({
                'x': x_all[ns:ne].astype(np.float32, copy=True),
                'y': y_slice.astype(np.int64, copy=True),
                'ei': ei_all[:, es:ee].astype(np.int32, copy=True),
                'ea': ea_all[es:ee].astype(np.float32, copy=True),
                'ey': ey_all[es:ee].astype(np.float32, copy=True),
                'em': em_all[es:ee].astype(bool, copy=True),
            })
        z.close()
    return tiles, {'public': skipped_public, 'few_wall': skipped_few_wall, 'excluded': skipped_excl}


def _apply_scale(x: np.ndarray, ea: np.ndarray, s: float):
    """Scale length/radius/distance features consistently by factor s."""
    x_out = x.copy()
    ea_out = ea.copy()
    length_m = np.expm1(np.maximum(0.0, x_out[:, 5]))
    x_out[:, 5] = np.log1p(length_m * s)
    rad_m = np.expm1(np.maximum(0.0, x_out[:, 12]))
    x_out[:, 12] = np.log1p(rad_m * s)
    if len(ea_out):
        ea_out[:, 0] = ea_out[:, 0] * s
        ea_out[:, 1] = ea_out[:, 1] * s
        ea_out[:, 7] = ea_out[:, 7] * s
    return x_out, ea_out


def _subgraph_by_mask(tile: dict, keep_mask: np.ndarray):
    """Induce a clean node/edge subgraph keeping only nodes where keep_mask is True."""
    n = len(tile['y'])
    if keep_mask.all():
        return tile['x'], tile['y'], tile['ei'], tile['ea'], tile['ey'], tile['em']
    new_id = np.full(n, -1, dtype=np.int32)
    kept_idx = np.where(keep_mask)[0]
    if len(kept_idx) < 6:
        return tile['x'], tile['y'], tile['ei'], tile['ea'], tile['ey'], tile['em']
    new_id[kept_idx] = np.arange(len(kept_idx), dtype=np.int32)

    ei = tile['ei']
    if ei.shape[1] > 0:
        u = new_id[ei[0]]
        v = new_id[ei[1]]
        em_keep = (u >= 0) & (v >= 0)
        sub_ei = np.stack([u[em_keep], v[em_keep]], axis=0)
        sub_ea = tile['ea'][em_keep]
        sub_ey = tile['ey'][em_keep]
        sub_em = tile['em'][em_keep]
    else:
        sub_ei = ei
        sub_ea = tile['ea']
        sub_ey = tile['ey']
        sub_em = tile['em']
    return tile['x'][kept_idx], tile['y'][kept_idx], sub_ei, sub_ea, sub_ey, sub_em


def prepare_tile_sample(tile: dict, is_survey: bool, rng: random.Random):
    """Apply domain-aligned augmentation for survey vs cleaned FloorPlanCAD tiles."""
    if is_survey:
        x = augment_node_features(tile['x'], rng)
        ea = tile['ea']
        if rng.random() < 0.75:
            x, ea = _apply_scale(x, ea, rng.uniform(0.85, 1.18))
        return x, tile['y'], tile['ei'], ea, tile['ey'], tile['em']

    # FloorPlanCAD anchor tile: 65% probability of "survey-style bare-shell conversion"
    y = tile['y']
    keep = np.ones(len(y), dtype=bool)
    did_survey_strip = False
    if rng.random() < 0.65:
        did_survey_strip = True
        other_idx = np.where(y == OTHER_Y)[0]
        if len(other_idx) > 0:
            drop_rate = rng.uniform(0.75, 1.0)
            drop_mask = np.array([rng.random() < drop_rate for _ in range(len(other_idx))], dtype=bool)
            keep[other_idx[drop_mask]] = False
        # 50% chance to also drop door arcs/leaves so interior walls are recognized without door symbols
        if rng.random() < 0.50:
            door_mask = np.isin(y, DOOR_YS)
            keep[door_mask] = False

    x_sub, y_sub, ei_sub, ea_sub, ey_sub, em_sub = _subgraph_by_mask(tile, keep)
    x_aug = augment_node_features(x_sub, rng)
    ea_aug = ea_sub
    # Scale down 200-240mm FloorPlanCAD walls toward 100-140mm thin Chinese partition walls
    if did_survey_strip and rng.random() < 0.70:
        x_aug, ea_aug = _apply_scale(x_aug, ea_aug, rng.uniform(0.58, 1.15))
    return x_aug, y_sub, ei_sub, ea_aug, ey_sub, em_sub


def collate_mixed(tiles, indices, is_survey_flags, rng):
    xs, ys, eis, eas, eys, ems = [], [], [], [], [], []
    offset = 0
    for idx, is_surv in zip(indices, is_survey_flags):
        x, y, ei, ea, ey, em = prepare_tile_sample(tiles[idx], is_surv, rng)
        xs.append(x)
        ys.append(y)
        if ei.shape[1]:
            eis.append(ei.astype(np.int64) + offset)
            eas.append(ea)
            eys.append(ey)
            ems.append(em)
        offset += len(y)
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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base-ckpt', default=str(Path(__file__).parent / '模型/cad_vector_v02.pt'))
    ap.add_argument('--from-scratch', action='store_true', help='Train a fresh higher-capacity model from scratch')
    ap.add_argument('--hidden', type=int, default=112, help='Hidden dim when --from-scratch is set')
    ap.add_argument('--layers', type=int, default=8, help='Num GNN layers when --from-scratch is set')
    ap.add_argument('--fpc-data', default=str(Path(__file__).parent / '数据/floorplancad/graphs'))
    ap.add_argument('--survey-data', default=str(Path(__file__).parent / '数据/survey/train'))
    ap.add_argument('--human-data', default=str(Path(__file__).parent / '数据/survey/human'))
    ap.add_argument('--kujiale-data', default=str(Path(__file__).parent / '数据/kujiale_cad/train'))
    ap.add_argument('--msd-data', default=str(Path(__file__).parent / '数据/msd_cad/train'))
    ap.add_argument('--resplan-data', default=str(Path(__file__).parent / '数据/resplan_cad/train'))
    ap.add_argument('--curved-data', default=str(Path(__file__).parent / '数据/curved_cad/train'))
    ap.add_argument('--tdf-data', default=str(Path(__file__).parent / '数据/3dfront_cad/train'))
    ap.add_argument('--exclusion', default=str(Path(__file__).parent / '数据/剔除清单.json'))
    ap.add_argument('--out', default=str(Path(__file__).parent / '模型/cad_vector_v03.pt'))
    ap.add_argument('--epochs', type=int, default=8)
    ap.add_argument('--lr', type=float, default=6e-4)
    ap.add_argument('--survey-repeat', type=int, default=4, help='Oversample base survey tiles per epoch')
    ap.add_argument('--human-repeat', type=int, default=14, help='High-priority replay for designer-corrected tiles')
    ap.add_argument('--fpc-sample', type=int, default=120, help='Cleaned residential FloorPlanCAD anchor tiles per epoch')
    ap.add_argument('--kujiale-sample', type=int, default=100, help='Synthesized Kujiale Structured3D CAD tiles per epoch')
    ap.add_argument('--msd-sample', type=int, default=160, help='Synthesized MSD Swiss Dwellings CAD tiles per epoch')
    ap.add_argument('--resplan-sample', type=int, default=180, help='Synthesized ResPlan+CubiCasa+AntPlan CAD tiles per epoch')
    ap.add_argument('--curved-sample', type=int, default=120, help='Synthesized curved balcony & bay window CAD tiles per epoch')
    ap.add_argument('--tdf-sample', type=int, default=180, help='Synthesized Alibaba 3D-FRONT Chinese CAD tiles per epoch')
    ap.add_argument('--preset', default='raw_balanced', choices=['raw_balanced', 'balanced', 'wall_recall', 'human_focus'])
    ap.add_argument('--amp', default='bf16', choices=['bf16', 'fp32'], help='Mixed precision mode (bf16 for faster MPS/CUDA training)')
    args = ap.parse_args()

    if args.preset == 'human_focus':
        args.human_repeat = max(args.human_repeat, 24)
        args.fpc_sample = min(args.fpc_sample, 90)
        args.kujiale_sample = min(args.kujiale_sample, 70)
        args.msd_sample = min(args.msd_sample, 100)
        args.resplan_sample = min(args.resplan_sample, 100)
        args.survey_repeat = min(args.survey_repeat, 3)

    device = torch.device('cuda' if torch.cuda.is_available() else ('mps' if torch.backends.mps.is_available() else 'cpu'))
    amp_dtype = torch.bfloat16 if (args.amp == 'bf16' and device.type in ('mps', 'cuda')) else None
    if args.from_scratch:
        cfg = {
            'hidden': args.hidden,
            'layers': args.layers,
            'dropout': 0.12,
            'classes': list(TARGET_CLASSES),
            'num_classes': len(TARGET_CLASSES),
        }
        net = CADVectorNet(hidden=cfg['hidden'], layers=cfg['layers'], num_classes=len(TARGET_CLASSES), dropout=cfg['dropout']).to(device)
    else:
        ckpt = torch.load(args.base_ckpt, map_location=device, weights_only=False)
        cfg = dict(ckpt['config'])
        cfg['num_classes'] = len(TARGET_CLASSES)
        cfg['classes'] = list(TARGET_CLASSES)
        net = CADVectorNet(hidden=cfg['hidden'], layers=cfg['layers'], num_classes=len(TARGET_CLASSES), dropout=cfg.get('dropout', 0.1)).to(device)
        load_weights_compat(net, ckpt['model'])

    excl_map = {}
    excl_path = Path(args.exclusion)
    if excl_path.exists():
        try:
            excl_map = json.loads(excl_path.read_text(encoding='utf-8'))
        except Exception:
            excl_map = {}

    fpc_train, skip_tr = load_clean_fpc_shards(Path(args.fpc_data) / 'train', 'fp', excl_map, max_tile_edges=24000)
    fpc_val, skip_va = load_clean_fpc_shards(Path(args.fpc_data) / 'val', 'fp_val', excl_map, max_tile_edges=24000)
    surv_all = load_shards(Path(args.survey_data), max_tile_edges=24000)
    human_dir = Path(args.human_data)
    human_tiles = load_shards(human_dir, max_tile_edges=24000) if human_dir.exists() else []
    kj_dir = Path(args.kujiale_data) if args.kujiale_data else None
    kj_tiles = load_shards(kj_dir, max_tile_edges=24000) if (kj_dir and kj_dir.exists() and args.kujiale_sample > 0) else []
    msd_dir = Path(args.msd_data) if args.msd_data else None
    msd_tiles = load_shards(msd_dir, max_tile_edges=24000) if (msd_dir and msd_dir.exists() and args.msd_sample > 0) else []
    rp_dir = Path(args.resplan_data) if args.resplan_data else None
    rp_tiles = load_shards(rp_dir, max_tile_edges=24000) if (rp_dir and rp_dir.exists() and args.resplan_sample > 0) else []
    cv_dir = Path(args.curved_data) if args.curved_data else None
    cv_tiles = load_shards(cv_dir, max_tile_edges=24000) if (cv_dir and cv_dir.exists() and args.curved_sample > 0) else []
    tdf_dir = Path(args.tdf_data) if args.tdf_data else None
    tdf_tiles = load_shards(tdf_dir, max_tile_edges=24000) if (tdf_dir and tdf_dir.exists() and args.tdf_sample > 0) else []
    assert len(surv_all) + len(human_tiles) + len(kj_tiles) + len(msd_tiles) + len(rp_tiles) + len(cv_tiles) + len(tdf_tiles) >= 1, 'No training tiles available!'

    # Split base survey tiles: 85% train, 15% internal val (held-out DXFs are separate!)
    rng_split = random.Random(42)
    idxs = list(range(len(surv_all)))
    rng_split.shuffle(idxs)
    n_val = max(2, int(round(len(surv_all) * 0.15))) if len(surv_all) >= 4 else 0
    surv_val = [surv_all[i] for i in idxs[:n_val]]
    surv_train = [surv_all[i] for i in idxs[n_val:]]

    n_params = sum(p.numel() for p in net.parameters())
    mode_tag = f'From-Scratch ({cfg["hidden"]}d×{cfg["layers"]}L, {n_params/1e6:.2f}M)' if args.from_scratch else f'Incremental ({cfg["hidden"]}d×{cfg["layers"]}L, {n_params/1e6:.2f}M)'
    print(f'=== {mode_tag} [{args.preset}] on {device} ===', flush=True)
    print(f'Out ckpt: {args.out}', flush=True)
    print(
        f'Human={len(human_tiles)} (x{args.human_repeat}) | '
        f'Survey={len(surv_train)} (x{args.survey_repeat}) | '
        f'ResPlan+CC={len(rp_tiles)} (sample {args.resplan_sample}) | '
        f'Curved={len(cv_tiles)} (sample {args.curved_sample}) | '
        f'3D-FRONT={len(tdf_tiles)} (sample {args.tdf_sample}) | '
        f'MSD={len(msd_tiles)} (sample {args.msd_sample}) | '
        f'Kujiale={len(kj_tiles)} (sample {args.kujiale_sample}) | '
        f'FPC={len(fpc_train)} (sample {args.fpc_sample})',
        flush=True,
    )

    # Class weights by preset (13 classes: last index = flue/pipe shaft)
    if args.preset == 'wall_recall':
        w = np.array([1.75, 1.00, 0.95, 1.00, 1.00, 1.15, 1.40, 1.15, 1.25, 0.85, 1.00, 0.34, 2.60], dtype=np.float32)
    else:
        # Calibrated for zero-post-processing raw AI output: raise `other` (0.42 -> 0.80) so floating icons/mascot/furniture are rejected cleanly
        w = np.array([1.12, 0.90, 0.95, 0.95, 0.95, 1.05, 1.15, 1.10, 1.15, 0.85, 1.00, 0.80, 1.65], dtype=np.float32)
    class_w = torch.tensor(w, device=device)

    opt = torch.optim.AdamW(net.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs, eta_min=args.lr * 0.05)

    out_path = Path(args.out)
    best_score = -1.0
    history = []
    max_batch_edges = 16000 if cfg['hidden'] > 96 else 22000
    max_batch_nodes = 3600 if cfg['hidden'] > 96 else 5000

    for epoch in range(1, args.epochs + 1):
        net.train()
        rng = random.Random(4000 + epoch)
        t_ep = time.time()

        fpc_picks = rng.sample(range(len(fpc_train)), min(args.fpc_sample, len(fpc_train)))
        kj_picks = rng.sample(range(len(kj_tiles)), min(args.kujiale_sample, len(kj_tiles))) if kj_tiles else []
        msd_picks = rng.sample(range(len(msd_tiles)), min(args.msd_sample, len(msd_tiles))) if msd_tiles else []
        rp_picks = rng.sample(range(len(rp_tiles)), min(args.resplan_sample, len(rp_tiles))) if rp_tiles else []
        cv_picks = rng.sample(range(len(cv_tiles)), min(args.curved_sample, len(cv_tiles))) if cv_tiles else []
        tdf_picks = rng.sample(range(len(tdf_tiles)), min(args.tdf_sample, len(tdf_tiles))) if tdf_tiles else []
        pool = []
        flags = []
        for _ in range(args.human_repeat):
            for t in human_tiles:
                pool.append(t)
                flags.append(True)
        for _ in range(args.survey_repeat):
            for t in surv_train:
                pool.append(t)
                flags.append(True)
        for ti in tdf_picks:
            pool.append(tdf_tiles[ti])
            flags.append(True)
        for ci in cv_picks:
            pool.append(cv_tiles[ci])
            flags.append(True)
        for ri in rp_picks:
            pool.append(rp_tiles[ri])
            flags.append(True)
        for mi in msd_picks:
            pool.append(msd_tiles[mi])
            flags.append(True)
        for ki in kj_picks:
            pool.append(kj_tiles[ki])
            flags.append(True)
        for fi in fpc_picks:
            pool.append(fpc_train[fi])
            flags.append(False)

        order = list(range(len(pool)))
        rng.shuffle(order)

        batches, cur, e_sum, n_sum = [], [], 0, 0
        for idx in order:
            t = pool[idx]
            te, tn = t['ei'].shape[1], len(t['y'])
            if cur and (e_sum + te > max_batch_edges or n_sum + tn > max_batch_nodes):
                batches.append(cur)
                cur, e_sum, n_sum = [], 0, 0
            cur.append(idx)
            e_sum += te
            n_sum += tn
        if cur:
            batches.append(cur)

        pos_w = torch.tensor(1.8, device=device)
        ep_loss_acc = torch.zeros((), device=device)
        for step, b in enumerate(batches, 1):
            b_flags = [flags[i] for i in b]
            x, y, ei, ea, ey, em = collate_mixed(pool, b, b_flags, rng)
            x, y, ei, ea = x.to(device, non_blocking=True), y.to(device, non_blocking=True), ei.to(device, non_blocking=True), ea.to(device, non_blocking=True)
            ey, em = ey.to(device, non_blocking=True), em.to(device, non_blocking=True)

            opt.zero_grad(set_to_none=True)
            if amp_dtype is not None:
                with torch.autocast(device.type, dtype=amp_dtype):
                    nl, el = net(x, ei, ea)
                loss_node = F.cross_entropy(nl.float(), y, weight=class_w)
                if em.any():
                    loss = loss_node + 0.30 * F.binary_cross_entropy_with_logits(
                        el[em].float(), ey[em], pos_weight=pos_w
                    )
                else:
                    loss = loss_node
            else:
                nl, el = net(x, ei, ea)
                loss_node = F.cross_entropy(nl, y, weight=class_w)
                if em.any():
                    loss = loss_node + 0.30 * F.binary_cross_entropy_with_logits(
                        el[em], ey[em], pos_weight=pos_w
                    )
                else:
                    loss = loss_node
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 2.0)
            opt.step()
            ep_loss_acc = ep_loss_acc + loss.detach()
            del x, y, ei, ea, ey, em, nl, el, loss, loss_node

        ep_loss = float(ep_loss_acc.item())
        sched.step()
        if device.type == 'mps':
            torch.mps.synchronize()
            torch.mps.empty_cache()

        ms = evaluate(net, surv_val, device, max_edges=24000)
        mf = evaluate(net, fpc_val[:80], device, max_edges=24000)
        flue_bonus = 0.12 * ms.get('flue_f1', 0.0)
        score = 0.65 * (0.58 * ms['wall_f1'] + 0.30 * ms['window_f1'] + flue_bonus) + 0.35 * (
            0.5 * mf['wall_f1'] + 0.25 * mf['window_f1'] + 0.25 * mf['door_f1']
        )
        flag = ''
        if score > best_score:
            best_score = score
            flag = ' *BEST*'
            torch.save({
                'model': net.state_dict(),
                'config': cfg,
                'metrics': {'survey_val': ms, 'fpc_val_sub': mf},
                'epoch': epoch,
                'filter_stats': {'train': skip_tr, 'val': skip_va},
            }, out_path)
        rec = {
            'epoch': epoch,
            'train_loss': ep_loss / max(1, len(batches)),
            'survey_val': ms,
            'fpc_val': mf,
            'sec': round(time.time() - t_ep, 1),
        }
        history.append(rec)
        print(
            f'PROGRESS epoch={epoch}/{args.epochs} loss={rec["train_loss"]:.4f} '
            f'wall_f1={ms["wall_f1"]*100:.1f} win_f1={ms["window_f1"]*100:.1f} '
            f'fpc_wall={mf["wall_f1"]*100:.1f} sec={rec["sec"]:.1f}{flag}',
            flush=True,
        )

    out_path.with_suffix('.metrics.json').write_text(json.dumps(history, indent=2, ensure_ascii=False))
    print(f'Fine-tuning complete! Saved -> {out_path}', flush=True)


if __name__ == '__main__':
    main()
