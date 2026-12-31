"""Chinotto v03 floor / ceiling split for the electric circuits (material costs on a compact topological skeleton).

1. Build a compact room-doorway-portal topological skeleton (~25-85 nodes, NEVER an 8 cm raster grid).
2. Cost every circuit both ways on it -- conduit length + conductor-count wire length + vertical wall-chase slotting:
   - every dry-zone power circuit and data link goes on the floor whenever its box reaches the dry screed (kitchen /
     bathroom circuits and any circuit with an outlet in a wet room stay in the ceiling: no conduit in a wet floor);
   - each lighting tree takes the floor only when that needs less material than the ceiling;
   - each choice and its reason are kept in `SkeletonPlan.decisions`.
3. Re-seat the box knockouts of floor circuits on the box bottom; FloorPlanner draws the concrete screed routes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
import time
from typing import Any

import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .geometry import ArchModel, RoomInfo
from .obstacles import ObstacleIndex
from .routekit import BUS_PITCH, CLR, MARGIN, _r4
from .topology import CEILING_LIGHTS, MepTopology, _knockouts


# Material objective weights (in conduit-meter equivalents):
#   conduit = 1.0/m, wire = 0.5/m per conductor (power 3-core => 2.5/m, data 1-core => 1.5/m),
#   wall-chase vertical slotting = +0.35/m above floor.
W_PIPE = 1.0
W_WIRE = 0.5
W_SLOT = 0.35


@dataclass
class SkeletonPlan:
    """Floor / ceiling split consumed by the router and FloorPlanner."""
    floor_power_circuits: set[str] = field(default_factory=set)
    floor_data_ids: set[str] = field(default_factory=set)          # outlet terminal ids routed via floor
    floor_lighting: set[str] = field(default_factory=set)          # lighting tree keys routed via floor
    decisions: list[dict[str, Any]] = field(default_factory=list)  # floor/ceiling choice + reason per unit
    circuit_order: dict[str, list[str]] = field(default_factory=dict)  # circuit asset -> ordered outlet ids
    floor_priority: list[str] = field(default_factory=list)        # planar routing order for floor circuits
    dry_floor_walkable: Any = None
    dry_floor_perimeter: Any = None
    skeleton_nodes: int = 0
    skeleton_edges: int = 0
    solve_ms: float = 0.0
    status: str = 'SKIPPED'


def _dry_room_bridges(arch: ArchModel, dry_rooms: list[RoomInfo], wet_block: Any) -> list[tuple[str, str, Any, tuple[float, float], float]]:
    """Find legal floor connections between adjacent dry rooms:
    1) explicit door openings;
    2) touching dry room polygons (open archways like living <-> corridor);
    3) wall-line gaps (real doorways when `openings` is omitted, e.g. apt112).
    Returns list of (room1, room2, bridge_poly, midpoint, opening_width)."""
    out: list[tuple[str, str, Any, tuple[float, float], float]] = []
    connected_pairs: set[tuple[str, str]] = set()
    dry_names = {r.name for r in dry_rooms}

    # 1. Explicit openings
    for op in arch.openings:
        oa, ob = op.get('a'), op.get('b')
        if not (oa and ob):
            continue
        mx, my = 0.5 * (float(oa[0]) + float(ob[0])), 0.5 * (float(oa[1]) + float(ob[1]))
        pt = Point(mx, my)
        adj = [r for r in dry_rooms if r.poly.distance(pt) < 0.45]
        if len(adj) < 2:
            continue
        adj.sort(key=lambda r: r.poly.distance(pt))
        r1, r2 = adj[0], adj[1]
        br = LineString([oa, ob]).buffer(0.28, cap_style=2)
        if not wet_block.is_empty:
            br = br.difference(wet_block)
        if br.is_empty:
            continue
        pair = (min(r1.name, r2.name), max(r1.name, r2.name))
        connected_pairs.add(pair)
        out.append((r1.name, r2.name, br, (_r4(mx), _r4(my)), max(0.3, math.dist(oa, ob))))

    # 2. Touching dry rooms & wall-free gaps (doorways where wall_lines break)
    wall_u = unary_union([LineString([a, b]).buffer(0.03) for a, b in arch.wall_lines]) if arch.wall_lines else Polygon()
    for i, r1 in enumerate(dry_rooms):
        for r2 in dry_rooms[i + 1:]:
            pair = (min(r1.name, r2.name), max(r1.name, r2.name))
            d = r1.poly.distance(r2.poly)
            if d > 0.36:
                continue
            if d <= 0.05:
                shared = r1.poly.buffer(0.06, join_style=2).intersection(r2.poly.buffer(0.06, join_style=2))
                if not wet_block.is_empty:
                    shared = shared.difference(wet_block)
                if not shared.is_empty and shared.area > 0.005:
                    rp = shared.representative_point()
                    bx0, by0, bx1, by1 = shared.bounds
                    w = max(0.4, max(bx1 - bx0, by1 - by0))
                    connected_pairs.add(pair)
                    out.append((r1.name, r2.name, shared.buffer(0.04, join_style=2), (_r4(rp.x), _r4(rp.y)), w))
                continue
            if pair in connected_pairs:
                continue
            gap = r1.poly.buffer(0.21, join_style=2).intersection(r2.poly.buffer(0.21, join_style=2)).difference(r1.poly).difference(r2.poly)
            if not wet_block.is_empty:
                gap = gap.difference(wet_block)
            if gap.is_empty or gap.area < 0.01:
                continue
            open_gap = gap.difference(wall_u) if not wall_u.is_empty else gap
            pieces = [g for g in (getattr(open_gap, 'geoms', [open_gap])) if g.geom_type == 'Polygon' and g.area >= 0.015]
            best_g = None
            for g in sorted(pieces, key=lambda p_: -p_.area):
                if g.distance(r1.poly) < 0.05 and g.distance(r2.poly) < 0.05:
                    best_g = g
                    break
            if best_g is None and gap.area >= 0.04:
                # Fallback: narrow perpendicular floor threshold across shared partition wall
                gx0, gy0, gx1, gy1 = gap.bounds
                if (gx1 - gx0) >= (gy1 - gy0):
                    mx = 0.5 * (gx0 + gx1)
                    best_g = gap.intersection(Polygon([(mx - 0.18, gy0 - 0.05), (mx + 0.18, gy0 - 0.05), (mx + 0.18, gy1 + 0.05), (mx - 0.18, gy1 + 0.05)]))
                else:
                    my = 0.5 * (gy0 + gy1)
                    best_g = gap.intersection(Polygon([(gx0 - 0.05, my - 0.18), (gx1 + 0.05, my - 0.18), (gx1 + 0.05, my + 0.18), (gx0 - 0.05, my + 0.18)]))
            if best_g is not None and not best_g.is_empty and best_g.area >= 0.01:
                rp = best_g.representative_point()
                bx0, by0, bx1, by1 = best_g.bounds
                w = max(0.30, max(bx1 - bx0, by1 - by0))
                connected_pairs.add(pair)
                out.append((r1.name, r2.name, best_g.buffer(0.05, join_style=2), (_r4(rp.x), _r4(rp.y)), w))
    return out


def build_dry_floor_walkable(arch: ArchModel, idx: ObstacleIndex) -> tuple[Any, Any, list[tuple[str, str, Any, tuple[float, float], float]]]:
    """Dry-room floor screed polygon: excludes bathrooms, kitchens, structural columns, and existing drains.
    Also returns a perimeter-hugging band and the dry doorway/threshold bridges."""
    dry_rooms = [r for r in arch.rooms if not r.is_bath and not r.is_kitchen]
    wet_rooms = [r for r in arch.rooms if r.is_bath or r.is_kitchen]
    if not dry_rooms:
        return Polygon(), Polygon(), []

    dry_union = unary_union([r.poly for r in dry_rooms])
    wet_block = unary_union([r.poly.buffer(0.03, join_style=2) for r in wet_rooms]) if wet_rooms else Polygon()
    bridges_info = _dry_room_bridges(arch, dry_rooms, wet_block)
    bridges = [b[2] for b in bridges_info]

    walk = unary_union([dry_union, *bridges])
    if not wet_block.is_empty:
        walk = walk.difference(wet_block)

    col_obs = [p.buffer(0.045, join_style=2) for _, p in arch.column_polys]
    drain_obs = [dl.buffer(dr + 0.010 + CLR + MARGIN, cap_style=3, join_style=2) for dl, dr in idx.drains_2d]
    obs = col_obs + drain_obs
    if obs:
        walk = walk.difference(unary_union(obs))
    if not walk.is_empty:
        shapely.prepare(walk)

    # Perimeter-hugging band: within 0.55m of dry-room walls + all doorway bridges (for neat wall-side runs)
    inners = []
    for r in dry_rooms:
        er = r.poly.buffer(-0.55, join_style=2)
        if not er.is_empty and er.area > 0.2:
            inners.append(er)
    if inners:
        perim = walk.difference(unary_union(inners))
        if bridges:
            perim = unary_union([perim, *[b.intersection(walk) for b in bridges]])
    else:
        perim = walk
    if not perim.is_empty:
        shapely.prepare(perim)
    return walk, perim, bridges_info


def _connected_component_of(geom: Any, pt: tuple[float, float], tol: float = 0.35) -> Any | None:
    if geom is None or geom.is_empty:
        return None
    p = Point(pt)
    parts = list(geom.geoms) if hasattr(geom, 'geoms') else [geom]
    best, best_d = None, tol
    for g in parts:
        if g.geom_type != 'Polygon' or g.area < 0.05:
            continue
        d = g.distance(p)
        if d < best_d:
            best_d = d
            best = g
    return best


def _snap_into(geom: Any, xy: tuple[float, float]) -> tuple[float, float]:
    p = Point(xy)
    if geom.covers(p):
        return (_r4(xy[0]), _r4(xy[1]))
    near = shapely.ops.nearest_points(geom, p)[0]
    return (_r4(near.x), _r4(near.y))


def _build_abstract_skeleton(
    arch: ArchModel,
    dry_walk: Any,
    bridges_info: list[tuple[str, str, Any, tuple[float, float], float]],
    sources: dict[str, tuple[float, float]],
    terminals: dict[str, tuple[float, float, float, str]],  # tid -> (x, y, z, room)
) -> tuple[list[tuple[float, float]], dict[str, int], list[tuple[int, int, float, bool, bool, int]]]:
    """Build a compact (~25-85 node) room-doorway-terminal skeleton.

    Returns:
      nodes: list of (x, y)
      node_of: key -> node idx ('src:<id>', 't:<tid>', 'hub:<room>', 'door:<i>')
      edges: list of (u, v, manhattan_len, floor_ok, ceil_ok, door_cap)
    """
    nodes: list[tuple[float, float]] = []
    node_of: dict[str, int] = {}
    node_room: dict[int, str] = {}
    door_nodes: dict[int, int] = {}  # node idx -> lane capacity

    def add_node(key: str, xy: tuple[float, float], room: str = '') -> int:
        if key in node_of:
            return node_of[key]
        idx_ = len(nodes)
        nodes.append((_r4(xy[0]), _r4(xy[1])))
        node_of[key] = idx_
        node_room[idx_] = room
        return idx_

    # 1. Room hubs (1 per room)
    room_hub: dict[str, int] = {}
    for rm in arch.rooms:
        hub_xy = _snap_into(dry_walk, rm.center) if (not rm.is_bath and not rm.is_kitchen and not dry_walk.is_empty and dry_walk.distance(Point(rm.center)) < 1.0) else rm.center
        room_hub[rm.name] = add_node(f'hub:{rm.name}', hub_xy, rm.name)

    # 2. Doorway gateway nodes (connect adjacent rooms on floor & ceiling)
    edges_map: dict[tuple[int, int], tuple[float, bool, bool, int]] = {}

    def add_edge(u: int, v: int, floor_ok: bool, ceil_ok: bool, cap: int = 8) -> None:
        if u == v:
            return
        a, b = (u, v) if u < v else (v, u)
        L = abs(nodes[a][0] - nodes[b][0]) + abs(nodes[a][1] - nodes[b][1])
        L = max(0.05, round(L, 4))
        prev = edges_map.get((a, b))
        if prev is None:
            edges_map[(a, b)] = (L, floor_ok, ceil_ok, cap)
        else:
            edges_map[(a, b)] = (min(prev[0], L), prev[1] or floor_ok, prev[2] or ceil_ok, min(prev[3], cap))

    for i, (rn1, rn2, _br, (mx, my), width) in enumerate(bridges_info):
        r1, r2 = arch.room_by_name[rn1], arch.room_by_name[rn2]
        cap = max(1, int((width - 0.12) / BUS_PITCH))
        dn = add_node(f'door:{i}', (mx, my), '')
        door_nodes[dn] = cap
        c_ok = bool(r1.has_ceiling and r2.has_ceiling)
        add_edge(dn, room_hub[rn1], True, c_ok, cap)
        add_edge(dn, room_hub[rn2], True, c_ok, cap)

    # Adjacent ceiling rooms without an explicit opening still connect on CEILING via wall portals;
    # open balconies also connect on CEILING via a wall feed from an adjacent ceiling room.
    for i, r1 in enumerate(arch.rooms):
        for r2 in arch.rooms[i + 1:]:
            if not (r1.has_ceiling or r2.has_ceiling):
                continue
            if r1.poly.distance(r2.poly) > 0.42:
                continue
            add_edge(room_hub[r1.name], room_hub[r2.name], False, True, 16)

    # 3. Sources & terminals attached to their room hub and nearest same-room neighbors
    room_members: dict[str, list[int]] = {r.name: [room_hub[r.name]] for r in arch.rooms}
    for sid, sxy in sources.items():
        rm = arch.room_at(sxy[0], sxy[1])
        rname = rm.name if rm else arch.rooms[0].name
        sn = add_node(f'src:{sid}', sxy, rname)
        room_members.setdefault(rname, []).append(sn)
    for tid, (tx, ty, _tz, rname) in terminals.items():
        if rname not in room_hub:
            rm = arch.room_at(tx, ty)
            rname = rm.name if rm else arch.rooms[0].name
        tn = add_node(f't:{tid}', (tx, ty), rname)
        room_members.setdefault(rname, []).append(tn)

    for rname, members in room_members.items():
        rm = arch.room_by_name.get(rname)
        f_rm = bool(rm and not rm.is_bath and not rm.is_kitchen)
        c_rm = bool(rm and (rm.has_ceiling or not rm.is_bath))
        hub = room_hub[rname]
        # Connect every member to room hub AND to its 2 nearest same-room neighbors (wall-daisy shortcuts)
        for u in members:
            if u != hub:
                add_edge(u, hub, f_rm, c_rm, 16)
            others = sorted((v for v in members if v != u), key=lambda v: abs(nodes[u][0] - nodes[v][0]) + abs(nodes[u][1] - nodes[v][1]))
            for v in others[:2]:
                add_edge(u, v, f_rm, c_rm, 16)

    edges = [(a, b, L, f_ok, c_ok, cap) for (a, b), (L, f_ok, c_ok, cap) in edges_map.items()]
    return nodes, node_of, edges


def _mst_order_on_skeleton(
    n_nodes: int,
    edges: list[tuple[int, int, float, bool, bool, int]],
    src_node: int,
    target_nodes: list[tuple[str, int]],
    *,
    domain: str,
) -> tuple[float, list[str], set[int]]:
    """Approximate minimum Steiner tree cost + Prim visit order + used skeleton edge indices."""
    import heapq
    adj: list[list[tuple[int, float, int]]] = [[] for _ in range(n_nodes)]
    for ei, (u, v, L, f_ok, c_ok, _) in enumerate(edges):
        if (domain == 'floor' and f_ok) or (domain == 'ceil' and c_ok):
            adj[u].append((v, L, ei))
            adj[v].append((u, L, ei))

    def dijkstra_from(roots: set[int]):
        dist = {r: 0.0 for r in roots}
        parent: dict[int, tuple[int, int]] = {}
        pq = [(0.0, r) for r in roots]
        while pq:
            d, u = heapq.heappop(pq)
            if d > dist.get(u, 1e18):
                continue
            for v, w, ei in adj[u]:
                nd = d + w
                if nd < dist.get(v, 1e18):
                    dist[v] = nd
                    parent[v] = (u, ei)
                    heapq.heappush(pq, (nd, v))
        return dist, parent

    tree_nodes = {src_node}
    used_edges: set[int] = set()
    rem = list(target_nodes)
    order: list[str] = []
    total_len = 0.0
    while rem:
        dist, parent = dijkstra_from(tree_nodes)
        best = min(rem, key=lambda x: dist.get(x[1], 1e18))
        if dist.get(best[1], 1e18) >= 1e17:
            return 1e9, [t[0] for t in target_nodes], set()
        rem.remove(best)
        order.append(best[0])
        cur = best[1]
        while cur not in tree_nodes and cur in parent:
            pv, ei = parent[cur]
            if ei not in used_edges:
                used_edges.add(ei)
                total_len += edges[ei][2]
            tree_nodes.add(cur)
            cur = pv
    return round(total_len, 4), order, used_edges


def _collect_floor_units(
    arch: ArchModel,
    topo: MepTopology,
    dry_walk: Any,
    z_db1_bot: float,
    z_db2_bot: float,
    decisions: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, tuple[float, float]], dict[str, tuple[float, float, float, str]], list[dict[str, Any]]]:
    """Power circuits, data star links and lighting trees that may go FLOOR or CEILING, with their sources /
    terminals. The wet-zone dedicated circuits (EL-B / EL-K) and circuits with an outlet in a wet room are kept off the
    floor (no conduit in a wet-room floor)."""
    log = decisions if decisions is not None else []
    wet_names = ('EL-B', 'EL-K')
    # Collect sources & dry-eligible power/data candidates
    sources: dict[str, tuple[float, float]] = {}
    terminals: dict[str, tuple[float, float, float, str]] = {}

    # Candidate units to decide FLOOR vs CEILING:
    #   - Each dry-only power circuit (EL-P1, EL-P2, EL-AC if dry & reachable)
    #   - Each individual data star link (DT-01-01..k)
    units: list[dict[str, Any]] = []

    for cid, (src, outs) in topo.power_circuits.items():
        if not outs:
            continue
        # Wet-zone circuits strictly stay on ceiling
        if cid in wet_names:
            log.append({'key': cid, 'kind': 'power', 'choice': 'ceiling', 'reason': '厨卫湿区专线走天，不走湿区地面'})
            continue
        rms = [arch.room_at(o['p'][0], o['p'][1]) for o in outs]
        if any(r is not None and (r.is_bath or r.is_kitchen) for r in rms):
            log.append({'key': cid, 'kind': 'power', 'choice': 'ceiling', 'reason': '回路有末端在厨卫湿区，湿区不走地面'})
            continue
        src_xy = (float(src['p'][0]), float(src['p'][1]))
        src_comp = _connected_component_of(dry_walk, src_xy, tol=0.35)
        sources[cid] = src_xy
        all_reach = src_comp is not None
        for o, rm in zip(outs, rms):
            ox, oy, oz = float(o['p'][0]), float(o['p'][1]), float(o['p'][2])
            terminals[o['id']] = (ox, oy, oz, rm.name if rm else '')
            if src_comp is None or src_comp.distance(Point(ox, oy)) > 0.35:
                all_reach = False
        meta = topo.circuit_meta.get(cid) or {}
        n_core = int(meta.get('conductors') or 3)
        has_open_balc = any(r is not None and not r.has_ceiling and not r.is_bath for r in rms)
        units.append({
            'kind': 'power', 'key': cid, 'asset': cid, 'n_core': n_core,
            'src_key': cid, 'src_z_top': float(src['p'][2]), 'src_z_bot': z_db1_bot,
            'outlets': outs, 'floor_feasible': all_reach, 'has_open_balc': has_open_balc,
        })

    for i, (src, out) in enumerate(topo.data_links, start=1):
        rm = arch.room_at(out['p'][0], out['p'][1])
        if rm is not None and (rm.is_bath or rm.is_kitchen):
            log.append({'key': out['id'], 'kind': 'data', 'choice': 'ceiling', 'reason': '网口在厨卫湿区，湿区不走地面'})
            continue
        skey = f'DT:{i:02d}'
        src_xy = (float(src['p'][0]), float(src['p'][1]))
        src_comp = _connected_component_of(dry_walk, src_xy, tol=0.35)
        ox, oy, oz = float(out['p'][0]), float(out['p'][1]), float(out['p'][2])
        sources[skey] = src_xy
        terminals[out['id']] = (ox, oy, oz, rm.name if rm else '')
        reach = src_comp is not None and src_comp.distance(Point(ox, oy)) <= 0.35
        units.append({
            'kind': 'data', 'key': out['id'], 'asset': 'DT-01', 'n_core': 1,
            'src_key': skey, 'src_z_top': float(src['p'][2]), 'src_z_bot': z_db2_bot,
            'outlets': [out], 'floor_feasible': reach,
        })
    units += _lighting_units(arch, topo, dry_walk, z_db1_bot, sources, terminals, log)
    return sources, terminals, units


def _lighting_units(
    arch: ArchModel,
    topo: MepTopology,
    dry_walk: Any,
    z_db1_bot: float,
    sources: dict[str, tuple[float, float]],
    terminals: dict[str, tuple[float, float, float, str]],
    log: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Lighting trees as floor/ceiling units (same keys as DropPlanner.build_trees): the switch feed from DB-01,
    one control tree per switch, the orphan-lamp tree. A tree touching a wet room never goes on the floor; a control
    tree ending at ceiling lamps is costed both ways but can only be routed in the ceiling (the lamp is up there)."""
    src = topo.lighting_source
    if src is None:
        return []
    trees: list[tuple[str, dict[str, Any], list[dict[str, Any]], float]] = []
    switches = [g.switch for g in topo.lighting_groups]
    if switches:
        trees.append(('L:feed', src, switches, z_db1_bot))
    for g in topo.lighting_groups:
        if g.lights:
            trees.append((f"L:{g.switch['id']}", g.switch, g.lights, float(g.switch['p'][2])))
    if topo.orphan_lights:
        trees.append(('L:orphan', src, topo.orphan_lights, z_db1_bot))
    units: list[dict[str, Any]] = []
    for key, root, outs, z_bot in trees:
        ends = [root, *outs] if key not in ('L:feed', 'L:orphan') else outs
        rms = [arch.room_at(o['p'][0], o['p'][1]) for o in ends]
        if any(r is not None and (r.is_bath or r.is_kitchen) for r in rms):
            log.append({'key': key, 'kind': 'lighting', 'choice': 'ceiling', 'reason': '灯线有一端在厨卫湿区，湿区不走地面'})
            continue
        src_xy = (float(root['p'][0]), float(root['p'][1]))
        comp = _connected_component_of(dry_walk, src_xy, tol=0.35)
        reach = comp is not None
        for o in outs:
            rm = arch.room_at(o['p'][0], o['p'][1])
            terminals[o['id']] = (float(o['p'][0]), float(o['p'][1]), float(o['p'][2]), rm.name if rm else '')
            if comp is None or comp.distance(Point(float(o['p'][0]), float(o['p'][1]))) > 0.35:
                reach = False
        sources[key] = src_xy
        units.append({
            'kind': 'lighting', 'key': key, 'asset': 'LT-01', 'n_core': 2,
            'src_key': key, 'src_z_top': float(root['p'][2]) if key not in ('L:feed', 'L:orphan') else float(src['p'][2]),
            'src_z_bot': z_bot, 'outlets': outs, 'floor_feasible': reach,
            'ceiling_ends': any(o.get('device_type') in CEILING_LIGHTS for o in outs),
        })
    return units


def _unit_material_costs(
    units: list[dict[str, Any]],
    arch: ArchModel,
    nodes: Any,
    edges: Any,
    node_of: dict[str, int],
    z_floor: float,
    z_ceil_est: float,
) -> list[dict[str, Any]]:
    """Floor and ceiling Steiner orders, used skeleton edges and true 3D material cost of every unit."""
    # Precompute floor & ceiling Steiner costs + used skeleton edges per unit
    unit_info: list[dict[str, Any]] = []
    for u in units:
        sn = node_of[f"src:{u['src_key']}"]
        tgts = [(o['id'], node_of[f"t:{o['id']}"]) for o in u['outlets']]
        c_len, c_order, c_edges = _mst_order_on_skeleton(len(nodes), edges, sn, tgts, domain='ceil')
        if u['floor_feasible']:
            f_len, f_order, f_edges = _mst_order_on_skeleton(len(nodes), edges, sn, tgts, domain='floor')
        else:
            f_len, f_order, f_edges = 1e9, c_order, set()

        # True 3D material cost (conduit + conductors*wire + wall slotting):
        # Open-balcony outlets already rise from z_floor via one shared wall feed per balcony room in legacy mode.
        w_m = W_PIPE + W_WIRE * u['n_core']
        open_balc_rooms: set[str] = set()
        vert_c = max(0.0, z_ceil_est - u['src_z_top'])
        for o in u['outlets']:
            rm_o = arch.room_at(o['p'][0], o['p'][1])
            oz = float(o['p'][2])
            if rm_o is not None and not rm_o.has_ceiling and not rm_o.is_bath:
                open_balc_rooms.add(rm_o.name)
                vert_c += max(0.0, oz - z_floor)
            else:
                vert_c += max(0.0, z_ceil_est - oz)
        vert_c += len(open_balc_rooms) * max(0.0, z_ceil_est - z_floor)
        vert_f = max(0.0, u['src_z_bot'] - z_floor) + sum(max(0.0, float(o['p'][2]) - z_floor) for o in u['outlets'])

        cost_c = w_m * (c_len + vert_c) + W_SLOT * vert_c
        cost_f = (w_m * (f_len + vert_f) + W_SLOT * vert_f) if f_len < 1e8 else 1e9
        # Sort floor power priority by vertical material saving (most reliable, highest impact first)
        vert_save = (vert_c - vert_f) * (w_m + W_SLOT)
        unit_info.append({
            **u, 'cost_c': cost_c, 'cost_f': cost_f,
            'c_order': c_order, 'f_order': f_order,
            'c_edges': c_edges, 'f_edges': f_edges,
            'f_len': f_len, 'c_len': c_len,
            'saving': cost_c - cost_f,
            'vert_saving': vert_save,
        })
    return unit_info


def plan_econ_topology(
    case_data: dict[str, Any],
    arch: ArchModel,
    topo: MepTopology,
    idx: ObstacleIndex,
) -> SkeletonPlan:
    """Floor/ceiling split on the compact abstract skeleton (~25-85 nodes): every dry power circuit and data link
    goes on the floor when it can reach it; each lighting tree takes the floor only when that needs less material
    than the ceiling (floor crossings are resolved later as orthogonal Φ16 crossovers, so they cost nothing here)."""
    t0 = time.perf_counter()
    dry_walk, dry_perim, bridges_info = build_dry_floor_walkable(arch, idx)
    plan = SkeletonPlan(dry_floor_walkable=dry_walk, dry_floor_perimeter=dry_perim)
    if dry_walk.is_empty:
        plan.solve_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return plan

    equipment = {e.get('id'): e for e in (case_data.get('equipment') or []) if isinstance(e, dict) and e.get('id')}
    db01 = equipment.get('DB-01')
    db02 = equipment.get('DB-02')
    z_floor = float(arch.layers.get('floor_conduit20') or -0.025)
    active_ceils = [float(r.ceiling_z) for r in arch.rooms if r.has_ceiling and r.ceiling_z is not None]
    z_ceil_est = (max(active_ceils) + 0.09) if active_ceils else 2.58

    def box_z_bot(eq: dict[str, Any] | None, fallback_z: float) -> float:
        if eq and eq.get('p'):
            cz = float(eq['p'][2])
            h = float((eq.get('size') or [0.3, 0.14, 0.3])[2])
            return round(cz - h / 2.0 - 0.01, 4)
        return fallback_z

    z_db1_bot = box_z_bot(db01, 1.60)
    z_db2_bot = box_z_bot(db02, 0.31)

    sources, terminals, units = _collect_floor_units(arch, topo, dry_walk, z_db1_bot, z_db2_bot, plan.decisions)

    if not units:
        plan.solve_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return plan

    nodes, node_of, edges = _build_abstract_skeleton(arch, dry_walk, bridges_info, sources, terminals)
    plan.skeleton_nodes = len(nodes)
    plan.skeleton_edges = len(edges)

    unit_info = _unit_material_costs(units, arch, nodes, edges, node_of, z_floor, z_ceil_est)
    use_floor = _floor_first_split(unit_info, plan)
    plan.status = 'RULE'
    plan.solve_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    _apply_split(plan, unit_info, use_floor)
    return plan


def _floor_first_split(unit_info: list[dict[str, Any]], plan: SkeletonPlan) -> list[bool]:
    """Power / data on the floor whenever reachable; lighting by material, on the floor only if routable."""
    use: list[bool] = []
    for ui in unit_info:
        cc, cf = round(ui['cost_c'], 2), round(ui['cost_f'], 2) if ui['cost_f'] < 1e8 else None
        rec = {'key': ui['key'], 'kind': ui['kind'], 'cost_ceiling': cc, 'cost_floor': cf}
        if not ui['floor_feasible'] or cf is None:
            on_floor, why = False, '地面不可达（与配电箱不在同一干区地面连通域）'
        elif ui['kind'] != 'lighting':
            on_floor, why = True, '强弱电默认走地'
        elif ui['cost_c'] <= ui['cost_f']:
            on_floor, why = False, f'走天花更省料（天花 {cc} / 地面 {cf}）'
        elif ui.get('ceiling_ends'):
            on_floor, why = False, f'灯具在天花，地面方案无法到达（天花 {cc} / 地面 {cf}）'
        else:
            on_floor, why = True, f'走地面更省料（地面 {cf} / 天花 {cc}）'
        plan.decisions.append({**rec, 'choice': 'floor' if on_floor else 'ceiling', 'reason': why})
        use.append(on_floor)
    return use


def _apply_split(plan: SkeletonPlan, unit_info: list[dict[str, Any]], use_floor: list[bool]) -> None:
    """Record the chosen domains and the floor routing priority."""
    chosen_floor_power: list[tuple[float, str]] = []
    for k, ui in enumerate(unit_info):
        use_f = use_floor[k]
        if ui['kind'] == 'lighting' and use_f:
            plan.floor_lighting.add(ui['key'])
        if ui['kind'] == 'power':
            plan.circuit_order[ui['key']] = ui['f_order'] if use_f else ui['c_order']
            if use_f:
                plan.floor_power_circuits.add(ui['key'])
                # Strictly indoor dry-room circuits take priority over open-balcony-spanning circuits
                chosen_floor_power.append((1 if ui.get('has_open_balc') else 0, -ui['saving'], ui['key']))
        elif ui['kind'] == 'data' and use_f:
            plan.floor_data_ids.add(ui['key'])

    # Highest net material-saving indoor floor circuits route first, then balcony-spanning, then DT-01 ribbon
    chosen_floor_power.sort()
    plan.floor_priority = [cid for _, _, cid in chosen_floor_power]
    if plan.floor_data_ids:
        plan.floor_priority.append('DT-01')
    if plan.floor_lighting:
        plan.floor_priority.append('LT-01')


def apply_bottom_knockouts(
    case_data: dict[str, Any],
    topo: MepTopology,
    plan: SkeletonPlan,
) -> None:
    """Re-seat DB-01 / DB-02 knockouts on bottom face (`top=False`) for circuits/links assigned to FLOOR,
    keeping ceiling circuits on top face (`top=True`) so top/bottom risers sit on disjoint Z intervals."""
    equipment = {e.get('id'): e for e in (case_data.get('equipment') or []) if isinstance(e, dict) and e.get('id')}
    db01 = equipment.get('DB-01')
    db02 = equipment.get('DB-02')

    lt_src = topo.lighting_source if (topo.lighting_source is not None and topo.lighting_source.get('fixture') == 'DB-01') else None
    lt_floor = lt_src is not None and bool(plan.floor_lighting & {'L:feed', 'L:orphan'})
    if db01 and (plan.floor_power_circuits or lt_floor):
        top_srcs = [src for cid, (src, _) in topo.power_circuits.items() if cid not in plan.floor_power_circuits]
        if lt_src is not None and not lt_floor:
            top_srcs.append(lt_src)
        ef = db01.get('facing') or [0.0, 1.0]
        flen = math.hypot(float(ef[0]), float(ef[1])) or 1.0
        tx, ty = float(ef[1]) / flen, -float(ef[0]) / flen
        # Sort bottom-knockout circuits along box wall tangent by mean outlet projection -> planar non-crossing fan-out!
        bot_items = [
            (
                sum(o['p'][0] * tx + o['p'][1] * ty for o in outs) / max(1, len(outs)),
                cid,
                src,
            )
            for cid, (src, outs) in topo.power_circuits.items()
            if cid in plan.floor_power_circuits
        ]
        if lt_floor:
            lt_ends = [g.switch for g in topo.lighting_groups] or list(topo.orphan_lights)
            bot_items.append((sum(o['p'][0] * tx + o['p'][1] * ty for o in lt_ends) / max(1, len(lt_ends)), 'LT-01', lt_src))
        bot_items.sort(key=lambda x: x[0])
        bot_srcs = [src for _, _, src in bot_items]
        base = list(db01['p'])
        if top_srcs:
            for src, kp in zip(top_srcs, _knockouts(db01, base, len(top_srcs), top=True)):
                src['p'] = kp
        if bot_srcs:
            for src, kp in zip(bot_srcs, _knockouts(db01, base, len(bot_srcs), top=False)):
                src['p'] = kp
                src['basis'] = 'Chinotto econ 配电箱底面敲落孔出线（干区走地省料通道）'

    if db02 and plan.floor_data_ids:
        top_d = [src for src, out in topo.data_links if out['id'] not in plan.floor_data_ids]
        ef = db02.get('facing') or [0.0, 1.0]
        flen = math.hypot(float(ef[0]), float(ef[1])) or 1.0
        tx, ty = float(ef[1]) / flen, -float(ef[0]) / flen
        bot_d_items = [
            (out['p'][0] * tx + out['p'][1] * ty, out['id'], src)
            for src, out in topo.data_links
            if out['id'] in plan.floor_data_ids
        ]
        bot_d_items.sort(key=lambda x: x[0])
        bot_d = [src for _, _, src in bot_d_items]
        base = list(db02['p'])
        if top_d:
            for src, kp in zip(top_d, _knockouts(db02, base, len(top_d), top=True)):
                src['p'] = kp
        if bot_d:
            for src, kp in zip(bot_d, _knockouts(db02, base, len(bot_d), top=False)):
                src['p'] = kp
                src['basis'] = 'Chinotto econ 弱电箱底面独立敲落孔（干区走地星型通道）'
