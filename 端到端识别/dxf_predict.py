"""Run end-to-end CADVectorNet inference directly on any 2D DXF and render a comparison preview.

Converts raw DXF primitives (lines, arcs, circles) into the exact 13-dim node + 8-dim edge
vector graph matching FloorPlanCAD (fpgraph.py), predicts per-primitive semantic probabilities,
and outputs a crisp side-by-side comparison against the existing rule-based engine.
"""
import argparse
import math
import sys
import time
from pathlib import Path

import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import LineString
import torch
from PIL import Image, ImageDraw, ImageFont

from vector_net import CADVectorNet, TARGET_CLASSES

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
sys.path.insert(0, str(ROOT / '工作台'))

import recognition

# Exact graph config matching FloorPlanCAD (数据/floorplancad/config.json)
MAX_PRIM_LEN_MM = 2000.0
TILE_SIZE_MM = 10000.0
TILE_OVERLAP_MM = 1000.0
MAX_NODES = 4096
MIN_NODES = 8
RADIUS_MM = 300.0
MAX_NEIGHBORS = 30
COLLINEAR_ANGLE_DEG = 2.0
COLLINEAR_OFFSET_MM = 20.0
COLLINEAR_GAP_MM = 1000.0
TOUCH_TOL_MM = 5.0

CLASSES_VIS = [
    ('wall',         '墙体',     (255, 110, 100), 3),
    ('curtain_wall', '幕墙',     (186, 145, 255), 3),
    ('railing',      '护栏',     (150, 225, 115), 2),
    ('door_single',  '单开门',   (255, 175,  80), 3),
    ('door_double',  '双开门',   (255, 145,  50), 3),
    ('door_sliding', '推拉门',   (255, 210, 100), 3),
    ('door_other',   '其他门',   (255, 195, 140), 2),
    ('window',       '窗',       ( 95, 200, 255), 3),
    ('opening',      '开口',     (165, 160, 245), 2),
    ('stairs',       '楼梯',     (240, 220,  90), 2),
    ('elevator',     '电梯',     (240, 130, 200), 2),
    ('other',        '杂线/家具', ( 82, 102, 128), 1),
    ('flue',         '烟道/管井', (210, 125, 255), 3),
]


def load_font(size):
    for p in ['/System/Library/Fonts/PingFang.ttc', '/System/Library/Fonts/STHeiti Medium.ttc']:
        if Path(p).exists():
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                pass
    return ImageFont.load_default()


def extract_dxf_primitives(dxf_path: Path, unit='auto', scope='', region=None):
    """Extract clean 2D primitives in mm from DXF, matching FloorPlanCAD's exact representation."""
    drawing, info = recognition.read(dxf_path, unit)
    found = recognition.sheets.find_all(drawing)
    scopes = recognition.choices(drawing, found)
    selection, reg = recognition.select_scope(scopes, scope, region)
    frames = sorted({tuple(s['win']) for group in found.values() for s in group})
    win = reg or selection['bounds']

    norm_drawing, _ = recognition.on_layer_zero(drawing)
    ents = norm_drawing if win is None else [e for e in norm_drawing if recognition.visible_in(e, win)]
    fw = recognition.frame_linework(norm_drawing, frames, win)
    if fw:
        ents = [e for e in ents if id(e) not in fw]

    pts_list, ptype_list, len_list, rad_list, sweep_list, dash_list = [], [], [], [], [], []

    def in_win(p):
        if win is None:
            return True
        return win[0] <= p[0] <= win[2] and win[1] <= p[1] <= win[3]

    for e in ents:
        if e.typ in ('DIMENSION', 'LEADER', 'MLEADER', 'TEXT', 'MTEXT', 'ATTRIB', 'HATCH', 'INSERT'):
            continue
        is_dash = bool(e.dash_pattern)
        # Straight segments (split long lines > 2000mm exactly like fpgraph.split_long_lines)
        for a, b in e.segs:
            if not (in_win(a) or in_win(b)):
                continue
            L = math.dist(a, b)
            if L < 1.0:
                continue
            n_sub = max(1, int(math.ceil(L / MAX_PRIM_LEN_MM)))
            for k in range(n_sub):
                t0, t1 = k / n_sub, (k + 1) / n_sub
                p0 = (a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0)
                p3 = (a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1)
                p1 = (p0[0] + (p3[0] - p0[0]) / 3.0, p0[1] + (p3[1] - p0[1]) / 3.0)
                p2 = (p0[0] + 2.0 * (p3[0] - p0[0]) / 3.0, p0[1] + 2.0 * (p3[1] - p0[1]) / 3.0)
                pts_list.append([p0, p1, p2, p3])
                ptype_list.append(0)  # line
                len_list.append(L / n_sub)
                rad_list.append(0.0)
                sweep_list.append(0.0)
                dash_list.append(is_dash)

        # Arcs (only when not already flattened in segs)
        if e.arcs and not e.segs:
            for cx, cy, r, a0, a1 in e.arcs:
                if r <= 0 or not in_win((cx, cy)):
                    continue
                sw = (a1 - a0) % math.tau
                if sw <= 1e-4:
                    sw = math.tau
                q = [(cx + r * math.cos(a0 + sw * t), cy + r * math.sin(a0 + sw * t)) for t in (0.0, 1/3, 2/3, 1.0)]
                pts_list.append(q)
                ptype_list.append(1)  # arc
                len_list.append(r * sw)
                rad_list.append(r)
                sweep_list.append(sw)
                dash_list.append(is_dash)

        # Circles
        for cx, cy, r in e.circles:
            if r <= 0 or not in_win((cx, cy)):
                continue
            q = [(cx + r * math.cos(math.tau * t / 4), cy + r * math.sin(math.tau * t / 4)) for t in range(4)]
            pts_list.append(q)
            ptype_list.append(2)  # circle
            len_list.append(math.tau * r)
            rad_list.append(r)
            sweep_list.append(math.tau)
            dash_list.append(is_dash)

    P = {
        'pts': np.array(pts_list, dtype=np.float64) if pts_list else np.zeros((0, 4, 2), dtype=np.float64),
        'ptype': np.array(ptype_list, dtype=np.int8),
        'length': np.array(len_list, dtype=np.float64),
        'radius': np.array(rad_list, dtype=np.float64),
        'sweep': np.array(sweep_list, dtype=np.float64),
        'dash': np.array(dash_list, dtype=bool),
    }
    return P, win, info


def _cross2(u, v):
    return u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0]


def _cap_degree(i, j, n, k):
    deg = np.zeros(n, dtype=np.int32)
    keep = np.zeros(len(i), dtype=bool)
    for e in range(len(i)):
        a, b = i[e], j[e]
        if deg[a] < k and deg[b] < k:
            keep[e] = True
            deg[a] += 1
            deg[b] += 1
    return keep


def tile_windows(mid):
    n = len(mid)
    if n == 0:
        return []
    x0, y0 = mid.min(0)
    x1, y1 = mid.max(0)
    T, ov = TILE_SIZE_MM, TILE_OVERLAP_MM
    if n <= MAX_NODES and max(x1 - x0, y1 - y0) <= 1.5 * T:
        return [((float(x0), float(y0), float(x1), float(y1)), np.arange(n))]
    stride = T - ov
    xs = np.arange(x0, max(x1 - ov, x0) + 1e-6, stride)
    ys = np.arange(y0, max(y1 - ov, y0) + 1e-6, stride)
    out = []

    def rec(win, depth):
        a, b, c, d = win
        idx = np.where((mid[:, 0] >= a) & (mid[:, 0] <= c) & (mid[:, 1] >= b) & (mid[:, 1] <= d))[0]
        if len(idx) < MIN_NODES:
            return
        if len(idx) <= MAX_NODES or depth >= 6:
            out.append(((float(a), float(b), float(c), float(d)), idx[:MAX_NODES]))
            return
        mx, my, o = (a + c) / 2, (b + d) / 2, ov / (2 ** (depth + 1))
        for w in ((a, b, mx + o, my + o), (mx - o, b, c, my + o), (a, my - o, mx + o, d), (mx - o, my - o, c, d)):
            rec(w, depth + 1)

    for gx in xs:
        for gy in ys:
            rec((gx, gy, gx + T, gy + T), 0)
    return out


def _pairs_within(geoms, members, reach, also=None):
    """All pairs i < j among `members` that lie within `reach` of each other -> i, j, distance. Boxes first, then exact
    distances: many times faster than a distance query per line on a furnished plan with tens of thousands of lines."""
    chosen = geoms[members]
    b = shapely.bounds(chosen).reshape(-1, 4)
    i, j = STRtree(chosen).query(shapely.box(b[:, 0] - reach, b[:, 1] - reach, b[:, 2] + reach, b[:, 3] + reach)) if len(chosen) else (members, members)
    forward = i < j
    i, j = members[i[forward]].astype(np.int64), members[j[forward]].astype(np.int64)
    if also is not None:
        fits = also(i, j)
        i, j = i[fits], j[fits]
    dist = shapely.distance(geoms[i], geoms[j]) if len(i) else np.zeros(0)
    close = dist <= reach
    return i[close], j[close], dist[close]


def build_tile_graph(P, idx, window):
    """Exact 13-dim node + 8-dim edge feature construction identical to fpgraph.build_graph."""
    x0, y0, x1, y1 = window
    T = TILE_SIZE_MM
    # Note: SVG is Y-down while DXF is Y-up; mirror Y so orientation matches training convention (dihedral-invariant anyway)
    pts = P['pts'][idx].astype(np.float64) - np.array([x0, y0])
    ptype = P['ptype'][idx]
    length = P['length'][idx].astype(np.float64)
    n = len(idx)

    closed = (ptype == 2) | (ptype == 3)
    rings = np.concatenate([pts, pts[:, :1]], axis=1)
    geoms = np.array([LineString(rings[i] if closed[i] else pts[i]) for i in range(n)], dtype=object)
    d = pts[:, 3] - pts[:, 0]
    theta = np.arctan2(d[:, 1], d[:, 0])
    is_line = ptype == 0

    pi, pj, near_dist = _pairs_within(geoms, np.arange(n), RADIUS_MM)
    lines = np.flatnonzero(is_line)
    along = lambda i, j: np.abs(np.sin(theta[i] - theta[j])) < math.sin(math.radians(COLLINEAR_ANGLE_DEG))
    ci, cj, line_dist = _pairs_within(geoms, lines, COLLINEAR_GAP_MM, along)
    u = np.stack([np.cos(theta[ci]), np.sin(theta[ci])], 1)
    off = np.maximum(np.abs(_cross2(u, pts[cj, 0] - pts[ci, 0])), np.abs(_cross2(u, pts[cj, 3] - pts[ci, 0])))
    colin = off < COLLINEAR_OFFSET_MM
    ci, cj, line_dist = ci[colin], cj[colin], line_dist[colin]

    col_keys = ci * n + cj
    keys, first = np.unique(np.concatenate([pi * n + pj, col_keys]), return_index=True)      # sorted by (i, j)
    ei, ej = np.divmod(keys, n) if len(keys) else (np.zeros(0, dtype=np.int64), np.zeros(0, dtype=np.int64))
    dist_arr = np.concatenate([near_dist, line_dist])[first]
    is_col = np.isin(keys, col_keys)
    if len(ei):
        order = np.lexsort((dist_arr, ~is_col))
        ei, ej, dist_arr, is_col = ei[order], ej[order], dist_arr[order], is_col[order]
        keep = _cap_degree(ei, ej, n, MAX_NEIGHBORS)
        ei, ej, dist_arr, is_col = ei[keep], ej[keep], dist_arr[keep], is_col[keep]

    mid = pts.mean(1)
    radius = P['radius'][idx].astype(np.float64)
    sweep = P['sweep'][idx].astype(np.float64)
    x = np.zeros((n, 13), dtype=np.float32)
    x[np.arange(n), ptype.astype(int)] = 1.0
    x[:, 5] = np.log1p(length / 1000.0)
    x[:, 6] = np.cos(2 * theta)
    x[:, 7] = np.sin(2 * theta)
    x[:, 8] = np.abs(sweep) / math.tau
    x[:, 9] = closed.astype(np.float32)
    x[:, 10] = mid[:, 0] / T
    x[:, 11] = mid[:, 1] / T
    x[:, 12] = np.log1p(radius / 1000.0)

    ends = pts[:, [0, 3]]
    touch = np.zeros(len(ei), dtype=bool)
    perp = np.zeros(len(ei))
    if len(ei):
        dd = np.linalg.norm(ends[ei][:, :, None, :] - ends[ej][:, None, :, :], axis=-1).reshape(len(ei), -1).min(1)
        touch = dd <= TOUCH_TOL_MM
        both = is_line[ei] & is_line[ej]
        u = np.stack([np.cos(theta[ei]), np.sin(theta[ei])], 1)
        perp = np.where(both, np.abs(_cross2(u, mid[ej] - pts[ei, 0])), 0.0)
    dtheta = theta[ei] - theta[ej]
    ea = np.zeros((len(ei), 8), dtype=np.float32)
    if len(ei):
        ea[:, 0] = dist_arr / RADIUS_MM
        ea[:, 1] = np.linalg.norm(mid[ei] - mid[ej], axis=1) / 1000.0
        ea[:, 2] = np.cos(dtheta)
        ea[:, 3] = np.abs(np.sin(dtheta))
        ea[:, 4] = np.log((length[ei] + 1.0) / (length[ej] + 1.0))
        ea[:, 5] = touch
        ea[:, 6] = is_col
        ea[:, 7] = perp / 1000.0
    return x, np.stack([ei, ej]).astype(np.int64), ea


@torch.no_grad()
def predict_dxf(
    dxf_path: Path,
    ckpt_path: Path,
    unit='auto',
    scope='',
    region=None,
    ignore_dashed=True,
    force_device='auto',
    return_dashed=False,
):
    if force_device == 'cpu':
        device = torch.device('cpu')
    elif force_device == 'mps' and torch.backends.mps.is_available():
        device = torch.device('mps')
    else:
        device = torch.device('mps' if torch.backends.mps.is_available() else 'cpu')
    ckpt = torch.load(ckpt_path, map_location=device, weights_only=False)
    cfg = ckpt['config']
    n_cls = int(ckpt['model']['node_head.3.weight'].shape[0])
    net = CADVectorNet(hidden=cfg['hidden'], layers=cfg['layers'], num_classes=n_cls, dropout=0.0).to(device)
    net.load_state_dict(ckpt['model'])
    net.eval()

    t0 = time.time()
    P, win, info = extract_dxf_primitives(dxf_path, unit=unit, scope=scope, region=region)
    dashed_pts = P['pts'][P['dash']] if len(P['dash']) else np.zeros((0, 4, 2), dtype=np.float64)
    if ignore_dashed and len(P['dash']):
        keep = ~P['dash']
        P = {k: v[keep] for k, v in P.items()}

    n = len(P['ptype'])
    probs = np.zeros((n, n_cls), dtype=np.float32)
    votes = np.zeros(n, dtype=np.int32)
    mid = P['pts'].mean(1) if n else np.zeros((0, 2))
    windows = tile_windows(mid)

    for w, idx in windows:
        x, ei, ea = build_tile_graph(P, idx, w)
        nl, _ = net(
            torch.from_numpy(x).to(device),
            torch.from_numpy(ei).to(device),
            torch.from_numpy(ea).to(device),
        )
        p = torch.softmax(nl, dim=-1).cpu().numpy()
        probs[idx] += p
        votes[idx] += 1

    valid = votes > 0
    probs[valid] /= votes[valid, None]
    preds = np.where(valid, probs.argmax(axis=-1), TARGET_CLASSES.index('other'))
    dt = time.time() - t0
    if return_dashed:
        return P, preds, probs, len(windows), dt, dashed_pts
    return P, preds, probs, len(windows), dt


def render_comparison(dxf_path: Path, P, preds, rule_res, out_path: Path, title=''):
    size = 900
    legend_h = 68
    canvas = Image.new('RGB', (size * 2, size + legend_h), (12, 21, 34))
    draw = ImageDraw.Draw(canvas)
    draw.text((16, 10), f'端到端矢量模型 vs 现行规则引擎对比 · {title or dxf_path.name}', fill=(245, 248, 255), font=load_font(20))

    x = 16
    for _, cname, color, _ in CLASSES_VIS[:8]:
        draw.rectangle([x, 40, x + 15, 54], fill=color)
        draw.text((x + 20, 38), cname, fill=(210, 224, 240), font=load_font(15))
        x += 20 + len(cname) * 16 + 16
    draw.rectangle([x, 40, x + 15, 54], fill=(82, 102, 128))
    draw.text((x + 20, 38), '其他/杂线', fill=(210, 224, 240), font=load_font(15))

    # Shared bounding box (tight around structural features so both halves align 1:1!)
    pts_all = P['pts'].reshape(-1, 2)
    x0, y0 = pts_all.min(0)
    x1, y1 = pts_all.max(0)
    # Use rule_res bounds if tighter (ignores stray titleblock lines)
    if rule_res and rule_res.get('bounds'):
        bx0, by0, bx1, by1 = rule_res['bounds']
        x0, y0, x1, y1 = bx0, by0, bx1, by1
    span = max(1.0, x1 - x0, y1 - y0)
    pad = 36
    top_pad = 42
    scale = (size - pad * 2 - (top_pad - pad)) / span
    ox = (size - (x1 - x0) * scale) / 2 - x0 * scale
    oy = top_pad + (size - top_pad - pad - (y1 - y0) * scale) / 2

    def to_px(pt):
        return (float(pt[0] * scale + ox), float(oy + (y1 - pt[1]) * scale))

    # Left panel: Neural Network predictions
    left = Image.new('RGB', (size, size), (16, 28, 45))
    ld = ImageDraw.Draw(left)
    order = [11, 9, 10, 2, 8, 1, 7, 3, 4, 5, 6, 0]
    for cls in order:
        idxs = np.where(preds == cls)[0]
        _, _, color, width = CLASSES_VIS[cls]
        for idx in idxs:
            p = P['pts'][idx]
            coords = [to_px(p[k]) for k in range(4)]
            ld.line(coords, fill=color, width=width)
    w_cnt = int((preds == 0).sum())
    d_cnt = int(((preds >= 3) & (preds <= 6)).sum())
    win_cnt = int((preds == 7).sum())
    ld.rectangle([0, 0, size - 1, size - 1], outline=(54, 70, 92), width=2)
    ld.text((14, 10), f'端到端矢量模型识别结果（零硬编码规则） 墙线 {w_cnt} · 门 {d_cnt} · 窗 {win_cnt}', fill=(235, 245, 255), font=load_font(15))

    # Right panel: Existing rule-based engine
    right = Image.new('RGB', (size, size), (16, 28, 45))
    rd = ImageDraw.Draw(right)
    # Draw raw background lines softly
    for idx in range(len(P['pts'])):
        p = P['pts'][idx]
        rd.line([to_px(p[0]), to_px(p[3])], fill=(60, 78, 100), width=1)
    if rule_res:
        for f in rule_res['features']:
            if f.get('referenceFace') or len(f['points']) < 2:
                continue
            k = f['kind']
            pts_px = [to_px(p) for p in f['points']]
            if k == 'wall-load' and len(pts_px) >= 3:
                rd.polygon(pts_px, fill=(145, 55, 58), outline=(255, 135, 128))
            elif k == 'wall-partition' and len(pts_px) >= 3:
                rd.polygon(pts_px, fill=(45, 115, 105), outline=(156, 221, 196))
            elif k == 'window':
                if len(pts_px) >= 3:
                    rd.polygon(pts_px, fill=(38, 100, 145), outline=(105, 197, 255))
                else:
                    rd.line(pts_px, fill=(105, 197, 255), width=3)
            elif k == 'door':
                rd.line(pts_px, fill=(255, 166, 88), width=3)
            elif k == 'beam' and len(pts_px) >= 3:
                rd.polygon(pts_px, outline=(236, 145, 203))
    rd.rectangle([0, 0, size - 1, size - 1], outline=(54, 70, 92), width=2)
    rd.text((14, 10), '现行规则引擎识别结果（珊瑚=承重墙 · 青绿=非承重墙 · 蓝=窗 · 橙=门）', fill=(235, 245, 255), font=load_font(15))

    canvas.paste(left, (0, legend_h))
    canvas.paste(right, (size, legend_h))
    canvas.save(out_path)
    print(f'Saved side-by-side comparison -> {out_path}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('dxf', help='Input DXF path')
    ap.add_argument('--ckpt', default=str(Path(__file__).parent / '模型/cad_vector_v01.pt'))
    ap.add_argument('--unit', default='auto')
    ap.add_argument('--scope', default='')
    ap.add_argument('--region', default=None)
    ap.add_argument('--out', default='')
    args = ap.parse_args()

    dxf_path = Path(args.dxf)
    P, preds, probs, n_tiles, dt = predict_dxf(dxf_path, Path(args.ckpt), unit=args.unit, scope=args.scope, region=args.region)
    counts = {c: int((preds == i).sum()) for i, c in enumerate(TARGET_CLASSES) if (preds == i).any()}
    print(f'DXF {dxf_path.name}: {len(preds)} primitives ({n_tiles} tiles) in {dt:.2f}s -> {counts}')

    rule_res = recognition.analyze(dxf_path, args.unit, args.scope, args.region, engine='rule')
    out = Path(args.out) if args.out else Path(__file__).parent / f'对比_{dxf_path.stem}.png'
    render_comparison(dxf_path, P, preds, rule_res, out)


if __name__ == '__main__':
    main()
