"""Clementine v02 Inference Engine:
  Stage 1 — Vector Atomic Cells + ClementinePartitionNet (AI Opening Cut/Merge GNN)
  Stage 2 — ClementineNet (AI Room-GNN Semantic Naming)

Consumes raw primitive predictions directly from Calamansi (1st Citrus Model) in millimeters,
merges over-segmented alcoves/balconies while sealing real doorways & wide open passages via AI,
and predicts semantic room types without reading any CAD text or layer names.
"""

from __future__ import annotations

import json
import math
import os
import time
from typing import Any, Collection, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from home_rules import room_kind

from clementine.cells import decompose_atomic_cells
from clementine.model import ClementineNet
from clementine.taxonomy import (
    ROOM_CLASSES,
    ROOM_CLASS_COLORS,
    ROOM_CLASS_ZH,
    compute_room_graph_features,
)
from clementine.train_partition import ClementinePartitionNet

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODEL_DIR = os.path.join(ROOT, "模型")

_MODEL_CACHE: Dict[str, Tuple[Any, dict, float]] = {}


def active_clementine_checkpoint() -> Optional[str]:
    active_file = os.path.join(MODEL_DIR, "clementine_active.json")
    if os.path.exists(active_file):
        try:
            meta = json.load(open(active_file, "r", encoding="utf-8"))
            name = meta.get("active")
            if name:
                p = os.path.join(MODEL_DIR, f"{name}.pt")
                if os.path.exists(p):
                    return p
        except Exception:
            pass
    cands = sorted(
        f for f in os.listdir(MODEL_DIR)
        if f.startswith("clementine_v") and f.endswith(".pt")
    )
    return os.path.join(MODEL_DIR, cands[-1]) if cands else None


def active_partition_checkpoint() -> Optional[str]:
    active_file = os.path.join(MODEL_DIR, "clementine_active.json")
    if os.path.exists(active_file):
        try:
            meta = json.load(open(active_file, "r", encoding="utf-8"))
            pname = meta.get("partition")
            if pname:
                p = os.path.join(MODEL_DIR, f"{pname}.pt")
                if os.path.exists(p):
                    return p
        except Exception:
            pass
    cands = sorted(
        f for f in os.listdir(MODEL_DIR)
        if f.startswith("clementine_partition_v") and f.endswith(".pt")
    )
    return os.path.join(MODEL_DIR, cands[-1]) if cands else None


def load_clementine(ckpt_path: Optional[str] = None) -> Tuple[ClementineNet, dict]:
    path = ckpt_path or active_clementine_checkpoint()
    if not path or not os.path.exists(path):
        raise FileNotFoundError(f"Clementine checkpoint not found: {path}")
    mtime = os.path.getmtime(path)
    cached = _MODEL_CACHE.get(path)
    if cached and cached[2] == mtime:
        return cached[0], cached[1]

    ckpt = torch.load(path, map_location="cpu", weights_only=False)
    model = ClementineNet(**ckpt["config"])
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    meta = {
        "name": ckpt.get("name", os.path.splitext(os.path.basename(path))[0]),
        "version": ckpt.get("version", "v01"),
        "classes": ckpt.get("classes", list(ROOM_CLASSES)),
    }
    _MODEL_CACHE[path] = (model, meta, mtime)
    return model, meta


def load_partition_net(ckpt_path: Optional[str] = None) -> Tuple[Optional[ClementinePartitionNet], dict]:
    path = ckpt_path or active_partition_checkpoint()
    if not path or not os.path.exists(path):
        return None, {}
    mtime = os.path.getmtime(path)
    cached = _MODEL_CACHE.get(path)
    if cached and cached[2] == mtime:
        return cached[0], cached[1]

    ckpt = torch.load(path, map_location="cpu", weights_only=False)
    model = ClementinePartitionNet(**ckpt["config"])
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    meta = {
        "name": ckpt.get("name", os.path.splitext(os.path.basename(path))[0]),
        "version": ckpt.get("version", "v02"),
    }
    _MODEL_CACHE[path] = (model, meta, mtime)
    return model, meta


def _primitives_to_lines(raw_primitives: Sequence[dict]) -> Dict[str, List[LineString]]:
    """Group raw Calamansi primitives into meter-scale LineStrings by semantic class."""
    groups: Dict[str, List[LineString]] = {
        "wall": [],
        "window": [],
        "door": [],
        "flue": [],
        "opening": [],
    }
    cls_map = {
        "wall": "wall",
        "curtain_wall": "wall",
        "window": "window",
        "door": "door",
        "door_single": "door",
        "door_double": "door",
        "door_sliding": "door",
        "door_other": "door",
        "flue": "flue",
        "opening": "opening",
    }
    for p in raw_primitives:
        raw_cls = p.get("cls_name") or ""
        cls = cls_map.get(raw_cls)
        if not cls:
            continue
        prob = float(p.get("prob", 1.0))
        min_p = 0.42 if cls == "wall" else (0.40 if cls in ("window", "door") else 0.45)
        if prob < min_p:
            continue
        pts = p.get("points") or p.get("pts") or []
        if len(pts) < 2:
            continue
        pts_m = [(float(pt[0]) / 1000.0, float(pt[1]) / 1000.0) for pt in pts]
        ls = LineString(pts_m)
        if ls.length >= 0.02:
            groups[cls].append(ls)
    return groups


def _opening_span(poly: Polygon) -> float:
    try:
        rc = list(poly.minimum_rotated_rectangle.exterior.coords)
        if len(rc) >= 4:
            e1 = math.hypot(rc[1][0] - rc[0][0], rc[1][1] - rc[0][1])
            e2 = math.hypot(rc[2][0] - rc[1][0], rc[2][1] - rc[1][1])
            return max(e1, e2)
    except Exception:
        pass
    minx, miny, maxx, maxy = poly.bounds
    return max(maxx - minx, maxy - miny)


def _merge_cells_by_ai(
    cell_data: Dict[str, Any],
    part_net: Optional[ClementinePartitionNet],
    cut_threshold: float = 0.50,
) -> Tuple[List[Polygon], Dict[Tuple[int, int], float], set, List[dict]]:
    """
    Use ClementinePartitionNet to classify every candidate opening edge as CUT vs MERGE,
    merge connected MERGE cells into clean watertight rooms, and convert kept CUT edges into
    inter-room passable doorway/opening edges.
    """
    cells: List[Polygon] = cell_data["cells"]
    cand_pairs: List[dict] = cell_data["cand_pairs"]
    cand_eidx: List[Tuple[int, int]] = cell_data["cand_edge_indices"]
    n_cells = len(cells)
    if n_cells == 0:
        return [], {}, set(), []

    # 1. Predict P(CUT) for every candidate opening edge
    if part_net is not None and cand_pairs:
        with torch.no_grad():
            x_t = torch.from_numpy(cell_data["x_cell"])
            ei_t = torch.from_numpy(cell_data["edge_index"])
            ea_t = torch.from_numpy(cell_data["edge_attr"])
            batch_t = torch.zeros((n_cells,), dtype=torch.long)
            uv_t = torch.tensor([(cp["u"], cp["v"]) for cp in cand_pairs], dtype=torch.long)
            eidx_t = torch.tensor(cand_eidx, dtype=torch.long)
            logits = part_net(x_t, ei_t, ea_t, batch_t, 1, uv_t, eidx_t)
            cut_probs = torch.sigmoid(logits).numpy().tolist()
    else:
        # Conservative geometric fallback if partition checkpoint missing
        cut_probs = [
            0.9 if (cp["has_door_cue"] > 0.5 or (cp["jamb_both"] > 0.5 and 0.6 <= cp["len"] <= 1.25)) else 0.1
            for cp in cand_pairs
        ]

    # 2. Union-Find: merge all edges with P(CUT) < cut_threshold
    parent = list(range(n_cells))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for cp, p_cut in zip(cand_pairs, cut_probs):
        if p_cut < cut_threshold:
            union(cp["u"], cp["v"])

    # Group cells by merged component
    comps: Dict[int, List[int]] = {}
    for ci in range(n_cells):
        comps.setdefault(find(ci), []).append(ci)

    room_polys: List[Polygon] = []
    comp_to_room: Dict[int, int] = {}
    for root_id, c_idxs in comps.items():
        merged = unary_union([cells[ci] for ci in c_idxs])
        if not merged.is_valid:
            merged = merged.buffer(0)
        if merged.geom_type == "MultiPolygon":
            merged = max(merged.geoms, key=lambda g: g.area)
        if merged.geom_type != "Polygon" or merged.area < 0.90:
            continue
        # Gently inflate +0.065m back toward inner wall faces and simplify micro-steps
        clean = merged.buffer(0.065, join_style=2).simplify(0.03, preserve_topology=True)
        if not clean.is_valid:
            clean = clean.buffer(0)
        if clean.geom_type == "MultiPolygon":
            clean = max(clean.geoms, key=lambda g: g.area)
        if clean.geom_type == "Polygon" and 1.0 <= clean.area <= 280.0:
            comp_to_room[root_id] = len(room_polys)
            room_polys.append(clean)

    # 3. Every kept CUT edge connecting two DIFFERENT merged rooms becomes a passable opening edge!
    cut_door_edges: Dict[Tuple[int, int], float] = {}
    virtual_edge_set = set()
    kept_cuts_meta: List[dict] = []

    for cp, p_cut in zip(cand_pairs, cut_probs):
        if p_cut < cut_threshold:
            continue
        ru = comp_to_room.get(find(cp["u"]))
        rv = comp_to_room.get(find(cp["v"]))
        if ru is None or rv is None or ru == rv:
            continue
        key = (min(ru, rv), max(ru, rv))
        cut_door_edges[key] = max(cut_door_edges.get(key, 0.0), float(cp["len"]))
        if cp["len"] > 1.35 and cp["has_door_cue"] < 0.5:
            virtual_edge_set.add(key)
        kept_cuts_meta.append({
            "u": key[0],
            "v": key[1],
            "width_m": round(float(cp["len"]), 2),
            "p_cut": round(float(p_cut), 3),
        })

    return room_polys, cut_door_edges, virtual_edge_set, kept_cuts_meta


COARSE = {"study": "bedroom", "dining": "living", "living-dining": "living", "master-bed": "bedroom"}


def refine_names(
    preds: Sequence[int],
    room_polys: Sequence[Polygon],
    door_adj: Sequence[Sequence[int]],
    known: Sequence[str] = (),
    open_pairs: Collection[tuple[int, int]] = (),
) -> List[str]:
    """Names a person would use (主卧/次卧, 主卫/客卫, 客厅/餐厅) from the eight classes and how the rooms connect. `known`: names
    already on the drawing, which decide what those rooms are; `open_pairs`: rooms with no wall between them."""
    kinds = [ROOM_CLASSES[c] for c in preds]
    names = [ROOM_CLASS_ZH[k] for k in kinds]
    for i, kind in enumerate(map(room_kind, known)):
        kinds[i] = next((k for k in (kind, COARSE.get(kind)) if k in ROOM_CLASSES), kinds[i])
    largest_first = lambda kind: sorted((i for i, k in enumerate(kinds) if k == kind), key=lambda i: -room_polys[i].area)

    beds, baths, living = map(largest_first, ("bedroom", "bathroom", "living"))
    for n, i in enumerate(beds):
        small = room_polys[i].area < 9.0 and len(beds) >= 3
        names[i] = "主卧" if n == 0 else "书房/次卧" if small else f"次卧{n}" if len(beds) > 2 else "次卧"
    if len(baths) >= 2:
        for i in baths:                                      # a bathroom entered only from a bedroom belongs to it
            names[i] = "主卫" if len(door_adj[i]) == 1 and kinds[door_adj[i][0]] == "bedroom" else "客卫"
    if len(living) >= 2:
        names[living[0]] = "客厅"
        for i in living[1:]:
            if any(kinds[n] == "kitchen" for n in door_adj[i]) or any((min(i, o), max(i, o)) in open_pairs for o in living):
                names[i] = "餐厅"
    return names


def infer_rooms_from_primitives(
    raw_primitives: Sequence[dict],
    ckpt_path: Optional[str] = None,
    partition_ckpt_path: Optional[str] = None,
    cut_threshold: float = 0.50,
) -> Dict[str, Any]:
    """End-to-end Clementine v02 pipeline from Calamansi raw_primitives (mm) -> semantic rooms (mm)."""
    t0 = time.time()
    groups = _primitives_to_lines(raw_primitives)
    if not groups["wall"]:
        return {
            "rooms": [],
            "summary": {"model": "Clementine", "n_rooms": 0, "elapsed_ms": round((time.time() - t0) * 1000, 1)},
        }

    # Stage 1: Atomic vector cells + AI Opening Cut/Merge GNN
    cell_data = decompose_atomic_cells(
        groups["wall"], groups["window"], groups["door"] + groups["opening"], groups["flue"]
    )
    part_net, part_meta = load_partition_net(partition_ckpt_path)
    room_polys, door_edges, virtual_edge_set, kept_cuts = _merge_cells_by_ai(
        cell_data, part_net, cut_threshold=cut_threshold
    )
    if not room_polys:
        return {
            "rooms": [],
            "summary": {"model": "Clementine", "n_rooms": 0, "elapsed_ms": round((time.time() - t0) * 1000, 1)},
        }

    win_clusters = cell_data["win_clusters"]
    door_clusters = cell_data["door_clusters"]
    flue_clusters = cell_data["flue_clusters"]

    n = len(room_polys)
    room_buf_wall = [p.buffer(0.28) for p in room_polys]
    room_buf_open = [p.buffer(0.26) for p in room_polys]
    room_bounds = [b.bounds for b in room_buf_wall]

    # Exterior apartment shell
    try:
        apt_hull = unary_union([p.buffer(0.26, join_style=2) for p in room_polys]).buffer(-0.26, join_style=2)
        apt_outer_band = apt_hull.boundary.buffer(0.35)
    except Exception:
        apt_outer_band = None

    ext_wall_lens = [0.0] * n
    for i, p in enumerate(room_polys):
        if apt_outer_band is not None:
            try:
                ext_wall_lens[i] = float(p.boundary.intersection(apt_outer_band).length)
            except Exception:
                ext_wall_lens[i] = 0.0

    # Shared walls
    wall_adj_edges: Dict[Tuple[int, int], float] = {}
    for i in range(n):
        bx1, by1, bx2, by2 = room_bounds[i]
        for j in range(i + 1, n):
            cx1, cy1, cx2, cy2 = room_bounds[j]
            if bx2 < cx1 or cx2 < bx1 or by2 < cy1 or cy2 < by1:
                continue
            if room_buf_wall[i].intersects(room_polys[j]):
                try:
                    slen = float(room_polys[i].boundary.intersection(room_buf_wall[j]).length)
                except Exception:
                    slen = 0.5
                if slen > 0.15:
                    wall_adj_edges[(i, j)] = slen

    for key, w in door_edges.items():
        wall_adj_edges.setdefault(key, w)

    # Explicit doors -> supplement door_edges + detect exterior entrance door
    has_ext_door = [False] * n
    for dc in door_clusters:
        db = dc.bounds
        dw = max(0.6, _opening_span(dc))
        hit = []
        for i in range(n):
            bx1, by1, bx2, by2 = room_bounds[i]
            if bx2 < db[0] or db[2] < bx1 or by2 < db[1] or db[3] < by1:
                continue
            if room_buf_open[i].intersects(dc):
                hit.append(i)
        if len(hit) >= 2:
            for a_i in range(len(hit)):
                for b_i in range(a_i + 1, len(hit)):
                    key = (hit[a_i], hit[b_i])
                    door_edges[key] = max(door_edges.get(key, 0.0), dw)
                    wall_adj_edges.setdefault(key, dw)
        elif len(hit) == 1 and apt_outer_band is not None and dc.intersects(apt_outer_band):
            has_ext_door[hit[0]] = True

    # Windows (exact per-room boundary projection, capped by cluster span & room exterior wall)
    win_counts = [0] * n
    win_total_lens = [0.0] * n
    for wc in win_clusters:
        wb = wc.bounds
        for i in range(n):
            bx1, by1, bx2, by2 = room_bounds[i]
            if bx2 < wb[0] or wb[2] < bx1 or by2 < wb[1] or wb[3] < by1:
                continue
            if room_buf_open[i].intersects(wc):
                try:
                    raw_len = float(room_polys[i].boundary.intersection(wc.buffer(0.18)).length)
                    seg_len = min(_opening_span(wc), max(0.0, raw_len - 0.28))
                except Exception:
                    seg_len = 0.0
                if seg_len >= 0.30:
                    win_counts[i] += 1
                    win_total_lens[i] += seg_len
    for i in range(n):
        if ext_wall_lens[i] > 0.2:
            win_total_lens[i] = min(win_total_lens[i], ext_wall_lens[i])

    # Flues / shafts
    shaft_counts = [0] * n
    for fc in flue_clusters:
        fb = fc.bounds
        for i in range(n):
            bx1, by1, bx2, by2 = room_bounds[i]
            if bx2 < fb[0] or fb[2] < bx1 or by2 < fb[1] or fb[3] < by1:
                continue
            if room_buf_wall[i].intersects(fc):
                shaft_counts[i] += 1

    # Stage 2: Room-GNN semantic naming
    x, edge_index, edge_attr = compute_room_graph_features(
        room_polys=room_polys,
        ext_wall_lens=ext_wall_lens,
        win_counts=win_counts,
        win_total_lens=win_total_lens,
        has_ext_door=has_ext_door,
        shaft_counts=shaft_counts,
        door_edges=door_edges,
        wall_adj_edges=wall_adj_edges,
        has_shaft_info=len(flue_clusters) > 0,
        has_ext_door_info=any(has_ext_door),
        is_virtual_edge=virtual_edge_set,
    )

    model, meta = load_clementine(ckpt_path)
    with torch.no_grad():
        logits = model(
            torch.from_numpy(x),
            torch.from_numpy(edge_index),
            torch.from_numpy(edge_attr),
            torch.zeros((n,), dtype=torch.long),
            1,
        )
        probs_t = torch.softmax(logits, dim=-1).numpy()

    preds = [int(np.argmax(p)) for p in probs_t]
    door_adj: List[List[int]] = [[] for _ in range(n)]
    for (u, v) in door_edges:
        door_adj[u].append(v)
        door_adj[v].append(u)

    display_names = refine_names(preds, room_polys, door_adj, open_pairs=virtual_edge_set)
    ver_tag = part_meta.get("version") or meta["version"]

    rooms_out: List[dict] = []
    for i, poly in enumerate(room_polys):
        cid = preds[i]
        cls_name = ROOM_CLASSES[cid]
        prob = float(probs_t[i, cid])
        top3_idx = np.argsort(-probs_t[i])[:3]
        top3 = [
            {
                "cls": ROOM_CLASSES[int(k)],
                "zh": ROOM_CLASS_ZH[ROOM_CLASSES[int(k)]],
                "prob": round(float(probs_t[i, k]), 3),
            }
            for k in top3_idx
        ]
        pts_mm = [[round(c[0] * 1000.0, 1), round(c[1] * 1000.0, 1)] for c in list(poly.exterior.coords)[:-1]]
        rp = poly.representative_point()
        anchor_mm = [round(rp.x * 1000.0, 1), round(rp.y * 1000.0, 1)]

        cues = [f"{poly.area:.1f}㎡"]
        if win_counts[i] > 0:
            cues.append(f"窗{win_total_lens[i]:.1f}m")
        if shaft_counts[i] > 0:
            cues.append("邻烟道")
        if has_ext_door[i]:
            cues.append("近入户门")
        cues.append(f"通{len(door_adj[i])}室")

        rooms_out.append(
            {
                "id": f"clementine-room-{i + 1}",
                "name": display_names[i],
                "cls_name": cls_name,
                "cls_zh": ROOM_CLASS_ZH[cls_name],
                "color": ROOM_CLASS_COLORS[cls_name],
                "prob": round(prob, 3),
                "top3": top3,
                "area": round(float(poly.area), 2),
                "points": pts_mm,
                "anchor": anchor_mm,
                "evidence": f"Clementine {ver_tag} · {' · '.join(cues)} · {int(round(prob * 100))}%",
            }
        )

    elapsed_ms = round((time.time() - t0) * 1000.0, 1)
    return {
        "rooms": rooms_out,
        "ai_cuts": kept_cuts,
        "summary": {
            "model": f"clementine_{ver_tag}",
            "version": ver_tag,
            "n_cells_raw": len(cell_data["cells"]),
            "n_rooms": len(rooms_out),
            "n_ai_cuts": len(kept_cuts),
            "total_area": round(sum(r["area"] for r in rooms_out), 1),
            "elapsed_ms": elapsed_ms,
        },
    }
