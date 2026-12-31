"""Clementine Room-Naming CLI & API for pre-built room polygons (Citrange -> Clementine).

Takes accurate millimeter room polygons + windows + doors + openings + flues produced by
Citrange (the deterministic CAD geometry engine) and predicts semantic Chinese room names
using ClementineNet (Room-GNN) in < 5 ms on CPU.
"""

from __future__ import annotations

import json
import math
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from clementine.infer import active_clementine_checkpoint, load_clementine, refine_names
from clementine.taxonomy import (
    ROOM_CLASSES,
    ROOM_CLASS_COLORS,
    ROOM_CLASS_ZH,
    compute_room_graph_features,
)


def _pts_to_poly_m(pts: Sequence[Sequence[float]], holes: Sequence[Sequence[Sequence[float]]] = ()) -> Optional[Polygon]:
    if not pts or len(pts) < 3:
        return None
    ext = [(float(p[0]) / 1000.0, float(p[1]) / 1000.0) for p in pts]
    int_rings = []
    for h in holes or ():
        if len(h) >= 3:
            int_rings.append([(float(p[0]) / 1000.0, float(p[1]) / 1000.0) for p in h])
    try:
        poly = Polygon(ext, int_rings) if int_rings else Polygon(ext)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.geom_type == "MultiPolygon":
            poly = max(poly.geoms, key=lambda g: g.area)
        if poly.geom_type == "Polygon" and poly.area >= 0.20:
            return poly
    except Exception:
        pass
    return None


def _pts_to_geom_m(pts: Sequence[Sequence[float]], closed: bool = False):
    if not pts or len(pts) < 2:
        return None
    coords = [(float(p[0]) / 1000.0, float(p[1]) / 1000.0) for p in pts]
    try:
        if closed and len(coords) >= 3:
            p = Polygon(coords)
            if not p.is_valid:
                p = p.buffer(0)
            return p if not p.is_empty else None
        ls = LineString(coords)
        return ls if ls.length >= 0.05 else None
    except Exception:
        return None


def _geom_span(geom) -> float:
    try:
        rc = list(geom.minimum_rotated_rectangle.exterior.coords)
        if len(rc) >= 4:
            e1 = math.hypot(rc[1][0] - rc[0][0], rc[1][1] - rc[0][1])
            e2 = math.hypot(rc[2][0] - rc[1][0], rc[2][1] - rc[1][1])
            return max(e1, e2)
    except Exception:
        pass
    if geom.geom_type == "LineString":
        return float(geom.length)
    minx, miny, maxx, maxy = geom.bounds
    return max(maxx - minx, maxy - miny)


def name_citrange_rooms(payload: Dict[str, Any], ckpt_path: Optional[str] = None) -> Dict[str, Any]:
    """
    Predict semantic room names for pre-built Citrange room polygons.
    Input payload keys (all coordinates in mm):
      rooms:    [{id, name, points, holes?}]
      windows:  [{points, solid?}]
      doors:    [{points, a?, b?}]
      openings: [{a, b, kind?}]
      flues:    [{points, solid?}]
    """
    t0 = time.time()
    raw_rooms = payload.get("rooms") or []
    valid_idxs: List[int] = []
    room_polys: List[Polygon] = []
    existing_names: List[str] = []

    for idx, r in enumerate(raw_rooms):
        poly = _pts_to_poly_m(r.get("points") or [], r.get("holes") or ())
        if poly is not None:
            valid_idxs.append(idx)
            room_polys.append(poly)
            existing_names.append(str(r.get("name") or "").strip())

    n = len(room_polys)
    if n == 0:
        return {"ok": True, "predictions": {}, "summary": {"model": "Clementine", "n_rooms": 0, "elapsed_ms": 0.0}}

    # Parse auxiliary architectural elements in meters
    win_geoms = []
    for w in payload.get("windows") or []:
        g = _pts_to_geom_m(w.get("points") or [], closed=bool(w.get("solid")))
        if g is not None:
            win_geoms.append(g)

    door_geoms = []
    for d in payload.get("doors") or []:
        pts = d.get("points") or []
        g = _pts_to_geom_m(pts, closed=False) if len(pts) >= 2 else None
        if g is None and d.get("a") and d.get("b"):
            g = _pts_to_geom_m([d["a"], d["b"]], closed=False)
        if g is not None:
            door_geoms.append((g, False))

    for op in payload.get("openings") or []:
        if op.get("a") and op.get("b"):
            g = _pts_to_geom_m([op["a"], op["b"]], closed=False)
            if g is not None:
                door_geoms.append((g, bool(op.get("outside"))))

    flue_geoms = []
    for fl in payload.get("flues") or []:
        g = _pts_to_geom_m(fl.get("points") or [], closed=True)
        if g is None:
            g = _pts_to_geom_m(fl.get("points") or [], closed=False)
        if g is not None:
            flue_geoms.append(g)

    # Precompute buffered polygons & bounding boxes
    room_buf_wall = [p.buffer(0.32) for p in room_polys]
    room_buf_open = [p.buffer(0.30) for p in room_polys]
    room_bounds = [b.bounds for b in room_buf_wall]

    # Whole-apartment exterior shell
    try:
        apt_hull = unary_union([p.buffer(0.28, join_style=2) for p in room_polys]).buffer(-0.28, join_style=2)
        apt_outer_band = apt_hull.boundary.buffer(0.38)
    except Exception:
        apt_outer_band = None

    ext_wall_lens = [0.0] * n
    for i, p in enumerate(room_polys):
        if apt_outer_band is not None:
            try:
                ext_wall_lens[i] = float(p.boundary.intersection(apt_outer_band).length)
            except Exception:
                ext_wall_lens[i] = 0.0

    # Shared walls between Citrange rooms
    wall_adj_edges: Dict[Tuple[int, int], float] = {}
    for i in range(n):
        b1 = room_bounds[i]
        for j in range(i + 1, n):
            b2 = room_bounds[j]
            if b1[2] < b2[0] or b2[2] < b1[0] or b1[3] < b2[1] or b2[3] < b1[1]:
                continue
            if room_buf_wall[i].intersects(room_polys[j]):
                try:
                    slen = float(room_polys[i].boundary.intersection(room_buf_wall[j]).length)
                except Exception:
                    slen = 0.5
                if slen > 0.15:
                    wall_adj_edges[(i, j)] = slen

    # Door / opening connectivity via normal-offset probes (strictly links ONLY the 2 rooms across the doorway!)
    door_edges: Dict[Tuple[int, int], float] = {}
    has_ext_door = [False] * n
    for dg, is_outside in door_geoms:
        dw = max(0.60, _geom_span(dg))
        hit: List[int] = []
        if dg.geom_type == "LineString" and len(dg.coords) >= 2:
            c0, c1 = dg.coords[0], dg.coords[-1]
            dx, dy = c1[0] - c0[0], c1[1] - c0[1]
            L = math.hypot(dx, dy)
            if L > 0.15:
                mx, my = (c0[0] + c1[0]) * 0.5, (c0[1] + c1[1]) * 0.5
                nx, ny = -dy / L, dx / L
                for sign in (-1.0, 1.0):
                    for off in (0.18, 0.32):
                        pt = Point(mx + sign * nx * off, my + sign * ny * off)
                        found = -1
                        for i in range(n):
                            if room_polys[i].contains(pt):
                                found = i
                                break
                        if found >= 0:
                            if found not in hit:
                                hit.append(found)
                            break
        if not hit:
            # Fallback: nearest 2 rooms within 0.18m of doorway centroid
            cen = dg.centroid
            dists = sorted((room_polys[i].distance(cen), i) for i in range(n))
            hit = [i for d_val, i in dists[:2] if d_val <= 0.22]

        if len(hit) == 2:
            key = (min(hit[0], hit[1]), max(hit[0], hit[1]))
            door_edges[key] = max(door_edges.get(key, 0.0), dw)
            wall_adj_edges.setdefault(key, dw)
        elif len(hit) == 1 and (is_outside or (apt_outer_band is not None and dg.intersects(apt_outer_band))):
            has_ext_door[hit[0]] = True

    # Also detect direct zero-gap shared edges between soft-partitioned open rooms (e.g. Citrange splits)
    for i in range(n):
        for j in range(i + 1, n):
            if (i, j) in door_edges:
                continue
            b1, b2 = room_bounds[i], room_bounds[j]
            if b1[2] < b2[0] or b2[2] < b1[0] or b1[3] < b2[1] or b2[3] < b1[1]:
                continue
            shared = room_polys[i].boundary.intersection(room_polys[j].boundary)
            sl = float(shared.length) if not shared.is_empty else 0.0
            if sl >= 0.65:
                door_edges[(i, j)] = sl
                wall_adj_edges.setdefault((i, j), sl)

    # Windows (exact per-room boundary projection)
    win_counts = [0] * n
    win_total_lens = [0.0] * n
    for wg in win_geoms:
        wb = wg.bounds
        wspan = max(0.30, _geom_span(wg))
        for i in range(n):
            b1 = room_bounds[i]
            if b1[2] < wb[0] or wb[2] < b1[0] or b1[3] < wb[1] or wb[3] < b1[1]:
                continue
            if room_buf_open[i].intersects(wg):
                try:
                    raw_len = float(room_polys[i].boundary.intersection(wg.buffer(0.24)).length)
                    seg_len = min(wspan, max(0.0, raw_len - 0.20))
                except Exception:
                    seg_len = wspan
                if seg_len >= 0.25:
                    win_counts[i] += 1
                    win_total_lens[i] += seg_len
    for i in range(n):
        if ext_wall_lens[i] > 0.2:
            win_total_lens[i] = min(win_total_lens[i], ext_wall_lens[i])

    # Flues / shafts
    shaft_counts = [0] * n
    for fg in flue_geoms:
        fb = fg.bounds
        for i in range(n):
            b1 = room_bounds[i]
            if b1[2] < fb[0] or fb[2] < b1[0] or b1[3] < fb[1] or fb[3] < b1[1]:
                continue
            if room_buf_wall[i].intersects(fg):
                shaft_counts[i] += 1

    # Build 28-dim node & 10-dim edge features and run ClementineNet on CPU (< 5 ms)
    x, edge_index, edge_attr = compute_room_graph_features(
        room_polys=room_polys,
        ext_wall_lens=ext_wall_lens,
        win_counts=win_counts,
        win_total_lens=win_total_lens,
        has_ext_door=has_ext_door,
        shaft_counts=shaft_counts,
        door_edges=door_edges,
        wall_adj_edges=wall_adj_edges,
        has_shaft_info=len(flue_geoms) > 0,
        has_ext_door_info=any(has_ext_door),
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

    display_names = refine_names(preds, room_polys, door_adj, known=existing_names)

    predictions: Dict[str, dict] = {}
    for i, orig_idx in enumerate(valid_idxs):
        rid = str(raw_rooms[orig_idx].get("id") or f"room-{orig_idx + 1}")
        cid = preds[i]
        cls_name = ROOM_CLASSES[cid]
        prob = float(probs_t[i, cid])
        top3_idx = np.argsort(-probs_t[i])[:3]
        top3 = [
            {"cls": ROOM_CLASSES[int(k)], "zh": ROOM_CLASS_ZH[ROOM_CLASSES[int(k)]], "prob": round(float(probs_t[i, k]), 3)}
            for k in top3_idx
        ]
        cues = [f"{room_polys[i].area:.1f}㎡"]
        if win_counts[i] > 0:
            cues.append(f"窗{win_total_lens[i]:.1f}m")
        if shaft_counts[i] > 0:
            cues.append("邻烟道")
        if has_ext_door[i]:
            cues.append("近入户门")
        cues.append(f"通{len(door_adj[i])}室")

        predictions[rid] = {
            "name": display_names[i],
            "cls_name": cls_name,
            "cls_zh": ROOM_CLASS_ZH[cls_name],
            "color": ROOM_CLASS_COLORS[cls_name],
            "prob": round(prob * 100.0, 1),
            "top3": top3,
            "evidence": f"Citrange 构面 · Clementine {meta['version']} 命名（{' · '.join(cues)} · {int(round(prob * 100))}%）",
        }

    return {
        "ok": True,
        "predictions": predictions,
        "summary": {
            "model": meta["name"],
            "version": meta["version"],
            "n_rooms": n,
            "elapsed_ms": round((time.time() - t0) * 1000.0, 1),
        },
    }


def main() -> None:
    if not active_clementine_checkpoint():
        sys.stdout.write(json.dumps({"ok": False, "error": "Clementine checkpoint missing", "predictions": {}}))
        return
    payload = json.loads(sys.stdin.read())
    out = name_citrange_rooms(payload)
    sys.stdout.write(json.dumps(out, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
