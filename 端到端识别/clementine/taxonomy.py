"""Unified room taxonomy and rotation/translation-invariant graph features for Clementine."""

from __future__ import annotations

import math
from collections import deque
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

# 8 core residential room classes (aligned across MSD, ResPlan, CubiCasa5K & Chinese residential CAD)
ROOM_CLASSES: Tuple[str, ...] = (
    "living",    # 0 客厅 / 客餐厅
    "bedroom",   # 1 卧室
    "bathroom",  # 2 卫生间
    "kitchen",   # 3 厨房
    "balcony",   # 4 阳台
    "corridor",  # 5 过道 / 走廊
    "foyer",     # 6 玄关 / 门厅
    "storage",   # 7 储藏间 / 衣帽间 / 设备间
)

ROOM_CLASS_ZH: Dict[str, str] = {
    "living": "客厅",
    "bedroom": "卧室",
    "bathroom": "卫生间",
    "kitchen": "厨房",
    "balcony": "阳台",
    "corridor": "过道",
    "foyer": "玄关",
    "storage": "储藏间",
}

ROOM_CLASS_COLORS: Dict[str, str] = {
    "living": "#f59e0b",    # warm amber
    "bedroom": "#60a5fa",   # calm blue
    "bathroom": "#2dd4bf",  # teal
    "kitchen": "#fb7185",   # coral rose
    "balcony": "#4ade80",   # fresh green
    "corridor": "#a78bfa",  # soft violet
    "foyer": "#f472b6",     # pink
    "storage": "#94a3b8",   # slate
}

CLASS_TO_ID: Dict[str, int] = {name: idx for idx, name in enumerate(ROOM_CLASSES)}
NUM_CLASSES = len(ROOM_CLASSES)
IGNORE_LABEL = -100

# Source label normalization -> class id (or IGNORE_LABEL to keep in topology without training loss)
SOURCE_LABEL_MAP: Dict[str, int] = {
    # MSD entity_subtype
    "LIVING_ROOM": CLASS_TO_ID["living"],
    "LIVING_DINING": CLASS_TO_ID["living"],
    "DINING": CLASS_TO_ID["living"],
    "BEDROOM": CLASS_TO_ID["bedroom"],
    "ROOM": CLASS_TO_ID["bedroom"],        # MSD uses ROOM for secondary bedrooms (~13-17 m^2)
    "BATHROOM": CLASS_TO_ID["bathroom"],
    "KITCHEN": CLASS_TO_ID["kitchen"],
    "KITCHEN_DINING": CLASS_TO_ID["kitchen"],
    "BALCONY": CLASS_TO_ID["balcony"],
    "TERRACE": CLASS_TO_ID["balcony"],
    "CORRIDOR": CLASS_TO_ID["corridor"],
    "CORRIDORS_AND_HALLS": CLASS_TO_ID["corridor"],
    "STOREROOM": CLASS_TO_ID["storage"],
    # ResPlan & CubiCasa5K
    "LIVING": CLASS_TO_ID["living"],
    "BATH": CLASS_TO_ID["bathroom"],
    "FOYER": CLASS_TO_ID["foyer"],
    "WIC": CLASS_TO_ID["storage"],
    "STORE": CLASS_TO_ID["storage"],
    "UTILITY": CLASS_TO_ID["storage"],
    "UNDEFINED": IGNORE_LABEL,
}

# Node feature count & Edge feature count (fixed contract between dataset builder, model, and inference)
NODE_FEAT_DIM = 28
EDGE_FEAT_DIM = 10


def map_source_label(raw_label: Optional[str], source: str) -> int:
    if not raw_label:
        return IGNORE_LABEL
    key = str(raw_label).strip().upper()
    # In ResPlan, 'ROOM' is tiny ambiguous closets (~3 m^2), unlike MSD where 'ROOM' is full bedrooms (~15 m^2)
    if source == "resplan" and key == "ROOM":
        return IGNORE_LABEL
    return SOURCE_LABEL_MAP.get(key, IGNORE_LABEL)


def _obb_dims(poly: Polygon) -> Tuple[float, float]:
    """Return (short_side, long_side) in meters of minimum rotated rectangle."""
    try:
        rect = poly.minimum_rotated_rectangle
        coords = list(rect.exterior.coords)
        if len(coords) >= 4:
            e1 = math.hypot(coords[1][0] - coords[0][0], coords[1][1] - coords[0][1])
            e2 = math.hypot(coords[2][0] - coords[1][0], coords[2][1] - coords[1][1])
            return (min(e1, e2), max(e1, e2))
    except Exception:
        pass
    minx, miny, maxx, maxy = poly.bounds
    w, h = max(1e-3, maxx - minx), max(1e-3, maxy - miny)
    return (min(w, h), max(w, h))


def _shortest_path_dists(n: int, adj: List[List[int]], sources: List[int]) -> List[int]:
    dist = [-1] * n
    q: deque[int] = deque()
    for s in sources:
        if 0 <= s < n and dist[s] == -1:
            dist[s] = 0
            q.append(s)
    while q:
        u = q.popleft()
        for v in adj[u]:
            if dist[v] == -1:
                dist[v] = dist[u] + 1
                q.append(v)
    return dist


def _closeness_centrality(n: int, adj: List[List[int]]) -> List[float]:
    if n <= 1:
        return [1.0] * n
    out = []
    for i in range(n):
        ds = _shortest_path_dists(n, adj, [i])
        reach = [d for d in ds if d > 0]
        if not reach:
            out.append(0.0)
        else:
            # Normalized closeness weighted by reachable fraction
            avg_d = sum(reach) / len(reach)
            out.append((len(reach) / (n - 1)) / max(avg_d, 1.0))
    return out


def compute_room_graph_features(
    room_polys: Sequence[Polygon],
    ext_wall_lens: Sequence[float],
    win_counts: Sequence[int],
    win_total_lens: Sequence[float],
    has_ext_door: Sequence[bool],
    shaft_counts: Sequence[int],
    door_edges: Dict[Tuple[int, int], float],
    wall_adj_edges: Dict[Tuple[int, int], float],
    has_shaft_info: bool = False,
    has_ext_door_info: bool = False,
    is_virtual_edge: Optional[set] = None,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Build rotation/translation/mirror-invariant (x_node, edge_index, edge_attr) for one apartment.
    All polygons & lengths MUST be in meters (m / m^2).

    Returns:
      x_node: (N, 28) float32
      edge_index: (2, E) int64  (directed, symmetric)
      edge_attr: (E, 10) float32
    """
    n = len(room_polys)
    if n == 0:
        return (
            np.zeros((0, NODE_FEAT_DIM), dtype=np.float32),
            np.zeros((2, 0), dtype=np.int64),
            np.zeros((0, EDGE_FEAT_DIM), dtype=np.float32),
        )

    areas = np.array([max(1e-3, float(p.area)) for p in room_polys], dtype=np.float64)
    perims = np.array([max(1e-3, float(p.length)) for p in room_polys], dtype=np.float64)
    total_area = float(areas.sum())
    max_area = float(areas.max())
    mean_area = total_area / max(n, 1)

    # Whole-apartment bounding scale & centroid
    union_poly = unary_union(list(room_polys))
    u_cx, u_cy = union_poly.centroid.x, union_poly.centroid.y
    uminx, uminy, umaxx, umaxy = union_poly.bounds
    apt_diag = max(1.0, math.hypot(umaxx - uminx, umaxy - uminy))

    # Area rank percentile (0 = smallest, 1 = largest)
    order = np.argsort(areas)
    ranks = np.empty(n, dtype=np.float64)
    if n > 1:
        for rank_idx, node_idx in enumerate(order):
            ranks[node_idx] = rank_idx / (n - 1)
    else:
        ranks[0] = 1.0

    # Build adjacency lists for graph topology features
    door_adj: List[List[int]] = [[] for _ in range(n)]
    wall_adj: List[List[int]] = [[] for _ in range(n)]
    all_pairs = set()
    for (u, v) in door_edges:
        if u != v and 0 <= u < n and 0 <= v < n:
            a, b = (u, v) if u < v else (v, u)
            all_pairs.add((a, b))
            door_adj[a].append(b)
            door_adj[b].append(a)
    for (u, v) in wall_adj_edges:
        if u != v and 0 <= u < n and 0 <= v < n:
            a, b = (u, v) if u < v else (v, u)
            all_pairs.add((a, b))
            wall_adj[a].append(b)
            wall_adj[b].append(a)

    # Deduplicate adjacency lists
    door_adj = [sorted(set(xs)) for xs in door_adj]
    wall_adj = [sorted(set(xs)) for xs in wall_adj]

    # Graph centrality on door connectivity (fallback to wall_adj if isolated)
    eff_adj = [door_adj[i] if door_adj[i] else wall_adj[i] for i in range(n)]
    closeness = _closeness_centrality(n, eff_adj)
    entry_sources = [i for i in range(n) if has_ext_door[i]]
    entry_dists = _shortest_path_dists(n, eff_adj, entry_sources) if entry_sources else [-1] * n

    # Precompute geometric descriptors per room
    centroids = []
    short_sides = np.zeros(n, dtype=np.float64)
    long_sides = np.zeros(n, dtype=np.float64)
    x_node = np.zeros((n, NODE_FEAT_DIM), dtype=np.float32)

    for i, poly in enumerate(room_polys):
        area = areas[i]
        perim = perims[i]
        s_side, l_side = _obb_dims(poly)
        short_sides[i] = max(0.1, s_side)
        long_sides[i] = max(0.1, l_side)
        aspect = min(10.0, long_sides[i] / short_sides[i])
        compactness = min(1.0, (4.0 * math.pi * area) / max(1e-4, perim * perim))
        hull_area = max(area, float(poly.convex_hull.area))
        solidity = min(1.0, area / hull_area)
        n_verts = len(poly.exterior.coords) - 1 if hasattr(poly, "exterior") else 4

        cx, cy = poly.centroid.x, poly.centroid.y
        centroids.append((cx, cy))
        dist_center = math.hypot(cx - u_cx, cy - u_cy) / (0.5 * apt_diag)

        ext_len = max(0.0, float(ext_wall_lens[i]))
        ext_ratio = min(1.0, ext_len / perim)
        n_win = max(0, int(win_counts[i]))
        w_len = max(0.0, float(win_total_lens[i]))
        w_perim_ratio = min(1.0, w_len / perim)
        w_ext_ratio = min(1.0, w_len / max(0.3, ext_len)) if ext_len > 0.1 else 0.0

        d_deg = len(door_adj[i])
        w_deg = len(wall_adj[i])
        is_leaf = 1.0 if d_deg == 1 else 0.0
        is_hub = 1.0 if d_deg >= 3 else 0.0

        ed = entry_dists[i]
        ed_feat = (1.0 / (1.0 + ed)) if ed >= 0 else 0.0

        s_cnt = max(0, int(shaft_counts[i]))

        x_node[i] = [
            # 0..5: Area & relative scale
            math.log(area + 0.5),                       # 0: log area (m^2)
            area / max(total_area, 1.0),                # 1: area share of apartment
            area / max(max_area, 1.0),                  # 2: area / largest room area
            math.log((area + 0.5) / (mean_area + 0.5)), # 3: log area relative to apt mean
            ranks[i],                                   # 4: area rank percentile [0, 1]
            math.log(perim + 0.5),                      # 5: log perimeter (m)
            # 6..11: Shape & proportions
            math.log(short_sides[i] + 0.2),             # 6: log short OBB side (m)
            math.log(long_sides[i] + 0.2),              # 7: log long OBB side (m)
            math.log(aspect),                           # 8: log aspect ratio
            compactness,                                # 9: isoperimetric compactness
            solidity,                                   # 10: convex hull solidity (L-shape detector!)
            min(1.0, math.log(max(3, n_verts)) / 3.5),  # 11: vertex complexity
            # 12..17: Exterior boundary & windows
            ext_ratio,                                  # 12: exterior wall fraction
            math.log(ext_len + 0.2),                    # 13: log exterior wall length (m)
            1.0 if n_win > 0 else 0.0,                  # 14: has window flag
            min(1.0, n_win / 4.0),                      # 15: normalized window count
            w_perim_ratio,                              # 16: window length / perimeter
            w_ext_ratio,                                # 17: window length / exterior wall length
            # 18..21: Entry door & shaft/flue (with availability flags so model handles missing sources gracefully)
            1.0 if has_ext_door[i] else 0.0,            # 18: has entrance / exterior door
            1.0 if has_ext_door_info else 0.0,          # 19: entrance door signal available
            1.0 if s_cnt > 0 else 0.0,                  # 20: adjacent to shaft/flue
            1.0 if has_shaft_info else 0.0,             # 21: shaft/flue signal available
            # 22..27: Graph topology & apartment context
            min(1.0, d_deg / 6.0),                      # 22: door degree
            min(1.0, w_deg / 6.0),                      # 23: shared-wall degree
            is_leaf,                                    # 24: leaf room (deg==1)
            closeness[i],                               # 25: door-graph closeness centrality
            ed_feat,                                    # 26: inverse hop distance from entry door
            min(2.0, dist_center),                      # 27: normalized distance to apt centroid
        ]
        # Note: is_hub & global context are implicitly learned via GNN message passing + global pool

    # Build symmetric directed edges
    src_list: List[int] = []
    dst_list: List[int] = []
    e_feats: List[List[float]] = []
    v_edges = is_virtual_edge or set()

    for (a, b) in sorted(all_pairs):
        d_w = float(door_edges.get((a, b), door_edges.get((b, a), 0.0)))
        w_l = float(wall_adj_edges.get((a, b), wall_adj_edges.get((b, a), 0.0)))
        is_door = 1.0 if ((a, b) in door_edges or (b, a) in door_edges) else 0.0
        is_wall = 1.0 if ((a, b) in wall_adj_edges or (b, a) in wall_adj_edges) else 0.0
        is_virt = 1.0 if ((a, b) in v_edges or (b, a) in v_edges) else 0.0
        cdist = math.hypot(centroids[a][0] - centroids[b][0], centroids[a][1] - centroids[b][1])
        norm_cdist = cdist / max(1.0, apt_diag)
        norm_dw = min(3.0, d_w) / 3.0
        norm_wl = math.log(w_l + 0.2)

        for u, v in ((a, b), (b, a)):
            area_ratio = math.log((areas[u] + 0.5) / (areas[v] + 0.5))
            perim_share = min(1.0, w_l / perims[u])
            u_leaf = 1.0 if len(door_adj[u]) == 1 else 0.0
            v_leaf = 1.0 if len(door_adj[v]) == 1 else 0.0
            src_list.append(u)
            dst_list.append(v)
            e_feats.append([
                is_door,         # 0: door / passable connection
                is_wall,         # 1: shared wall adjacency
                is_virt,         # 2: virtual soft-partition cut (open space)
                norm_dw,         # 3: door/opening width / 3m
                norm_wl,         # 4: log shared wall length
                perim_share,     # 5: shared wall / source perimeter
                norm_cdist,      # 6: centroid distance / apt diag
                area_ratio,      # 7: log(area_u / area_v)
                u_leaf,          # 8: source is leaf
                v_leaf,          # 9: target is leaf
            ])

    if src_list:
        edge_index = np.array([src_list, dst_list], dtype=np.int64)
        edge_attr = np.array(e_feats, dtype=np.float32)
    else:
        edge_index = np.zeros((2, 0), dtype=np.int64)
        edge_attr = np.zeros((0, EDGE_FEAT_DIM), dtype=np.float32)

    return x_node, edge_index, edge_attr
