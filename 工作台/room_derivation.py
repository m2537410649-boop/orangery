"""Pure, stateless room derivation engine for the ATLAS workbench.

Given the single-source-of-truth BuildingModel snapshot (baseSpaces, walls with
existing/demolished/new status, openings, fixed structures, and roomPins), this
module deterministically derives closed clear-floor room polygons, net areas,
Room Pin inheritance, boundary edges, and canonical `geomHash` fingerprints.

Invariants:
- Never mutates or replaces Stage 1 recognition logic; read-only reuse of
  `citrange_kernel` / `bearing` / `features` geometric primitives.
- Zero drift when no wall demolition/cut/addition is present.
- Pure function: no global mutable state.
"""
from __future__ import annotations

from hashlib import sha256
import json
import math
import time
from typing import Any

from shapely import make_valid
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from bearing import WALL_GRID
from citrange_kernel import _clean_polys, _clean_room_outline, _obb_dims, _poly_holes, _poly_pts
from home_rules import display_names, room_kind

WALL_KINDS = {'wall', 'wall-load', 'wall-partition'}
FIXED_DEDUCT_KINDS = {'column', 'window', 'bay-window', 'ac-outdoor'}
MIN_ROOM_AREA_MM2 = 0.35e6
HEAL_GAP_MM = 3.0
WALL_TOUCH_MM = 45.0
SEAM_TOUCH_MM = 24.0
SEAM_BARRIER_HALF_MM = 1.5
DOOR_CUT_MAX_WIDTH_MM = 2200.0
NEW_WALL_SEAL_MM = 35.0
HASH_GRID_MM = 5.0
EDIT_TOLERANCE_MM2 = 0.01e6           # an outline that moved less than this is still the room the user edited

_CATEGORY_PRIORITY = {
    'living-dining': 100,
    'living': 95,
    'master-bed': 90,
    'bedroom': 80,
    'dining': 75,
    'kitchen': 70,
    'study': 65,
    'bathroom': 60,
    'laundry': 50,
    'entry': 45,
    'hallway': 40,
    'storage': 35,
    'balcony': 30,
    'other': 20,
}


def _valid_ring(ring: Any) -> bool:
    if not isinstance(ring, list) or len(ring) < 3:
        return False
    for pt in ring:
        if (not isinstance(pt, (list, tuple)) or len(pt) < 2
                or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in pt[:2])):
            return False
    return True


def _to_poly(points: Any, holes: Any = None) -> Polygon | None:
    if not _valid_ring(points):
        return None
    clean_holes = [h for h in (holes or []) if _valid_ring(h)]
    try:
        poly = Polygon(points, clean_holes)
    except Exception:
        return None
    if not poly.is_valid:
        poly = make_valid(poly)
    parts = _clean_polys(poly, min_area=10.0)
    return max(parts, key=lambda g: g.area) if parts else None


def _wall_axis_endpoints(poly: Polygon) -> tuple[tuple[float, float], tuple[float, float]] | None:
    pts = list(poly.exterior.coords)[:-1]
    if len(pts) != 4:
        mrr = poly.minimum_rotated_rectangle
        if mrr.geom_type != 'Polygon':
            return None
        pts = list(mrr.exterior.coords)[:-1]
        if len(pts) != 4:
            return None
    d01 = math.dist(pts[0], pts[1])
    d12 = math.dist(pts[1], pts[2])
    if d01 >= d12:
        a = ((pts[0][0] + pts[3][0]) * 0.5, (pts[0][1] + pts[3][1]) * 0.5)
        b = ((pts[1][0] + pts[2][0]) * 0.5, (pts[1][1] + pts[2][1]) * 0.5)
    else:
        a = ((pts[0][0] + pts[1][0]) * 0.5, (pts[0][1] + pts[1][1]) * 0.5)
        b = ((pts[3][0] + pts[2][0]) * 0.5, (pts[3][1] + pts[2][1]) * 0.5)
    return (a, b) if math.dist(a, b) >= 20.0 else None


def _whole_wall_cuts(wall: dict[str, Any], kinds: tuple[str, ...] = ('wall', 'joint')) -> list[Polygon] | None:
    """The cuts that take a whole wall segment away (tags from the workbench); None for untagged cuts."""
    tags, cuts = wall.get('cutTags'), wall.get('cuts')
    if not isinstance(tags, list) or not isinstance(cuts, list) or len(tags) != len(cuts):
        return None
    return [p for ring, tag in zip(cuts, tags) if tag in kinds and (p := _to_poly(ring))]


def _opened_pieces(removed: Polygon, whole: list[Polygon] | None) -> list[Polygon]:
    """What of one removed shape opens the rooms on both sides (nothing for a door cut): each segment on its own, so a
    room is judged against the wall it stands along and not against an L-shaped remainder."""
    if whole is None:
        _, l_side = _obb_dims(removed)
        return [removed] if l_side > DOOR_CUT_MAX_WIDTH_MM else []
    pieces = [part for w in whole for part in _clean_polys(removed.intersection(w), min_area=200.0)]
    return pieces if sum(p.area for p in pieces) > 0.5 * removed.area else []


def _rooms_along(removed: Polygon, base_polys: list[Polygon]) -> list[int]:
    """Rooms a removed wall separated: those along its two long faces. A room that only meets the end of the wall stays
    apart (its own walls are still standing)."""
    probe = removed.buffer(WALL_TOUCH_MM)
    axis, (thick, length) = _wall_axis_endpoints(removed), sorted(_obb_dims(removed))
    if axis and length > 1.5 * thick and removed.area > 0.9 * thick * length:
        (ax, ay), (bx, by) = axis
        inset = min(0.2 * length, 150.0) / max(math.dist(*axis), 1.0)
        middle = LineString([(ax + (bx - ax) * inset, ay + (by - ay) * inset), (bx - (bx - ax) * inset, by - (by - ay) * inset)])
        probe = middle.buffer(thick / 2 + WALL_TOUCH_MM, cap_style=2)
    return [i for i, bp in enumerate(base_polys) if probe.intersects(bp)]


def _extract_wall_geoms(walls: list[dict[str, Any]]) -> dict[str, Any]:
    """Partition walls into active solids, demolished zones, door-cut barriers, and new-wall seals."""
    active_polys: list[Polygon] = []
    demolished_whole: list[Polygon] = []
    opened_removed: list[Polygon] = []
    opened_segments: list[Polygon] = []
    joints: list[Polygon] = []
    cut_barriers: list[LineString] = []
    cut_openings: list[dict[str, Any]] = []
    new_walls: list[Polygon] = []
    has_edits = False

    for w in walls:
        if not isinstance(w, dict) or w.get('kind') not in WALL_KINDS:
            continue
        status = str(w.get('status') or 'existing')
        base_poly = _to_poly(w.get('points'), w.get('holes'))
        if status == 'demolished':
            has_edits = True
            rem_list = w.get('removed') or ([{'points': w.get('points'), 'holes': w.get('holes') or []}] if base_poly else [])
            for shape in rem_list:
                p = _to_poly(shape.get('points'), shape.get('holes'))
                if p:
                    demolished_whole.append(p)
                    opened_removed.append(p)
            continue
        if status == 'new':
            has_edits = True
            if base_poly:
                active_polys.append(base_poly)
                new_walls.append(base_poly)
            continue
        cuts = w.get('cuts')
        if isinstance(cuts, list) and cuts:
            has_edits = True
            rem_shapes = w.get('remaining') or []
            rmv_shapes = w.get('removed') or []
            rem_polys = [p for s in rem_shapes if (p := _to_poly(s.get('points'), s.get('holes')))]
            rmv_polys = [p for s in rmv_shapes if (p := _to_poly(s.get('points'), s.get('holes')))]
            active_polys.extend(rem_polys)
            rem_area = sum(p.area for p in rem_polys)
            orig_area = base_poly.area if base_poly else max(rem_area + sum(p.area for p in rmv_polys), 1.0)
            whole = _whole_wall_cuts(w)
            for ci, rp in enumerate(rmv_polys):
                opened = _opened_pieces(rp, whole) or ([rp] if rem_area < 0.15 * orig_area else [])
                if opened:
                    (opened_removed if whole is None else opened_segments).extend(opened)
                    joints.extend(p for p in opened if any(p.intersection(j).area > 0.9 * p.area for j in _whole_wall_cuts(w, ('joint',)) or []))
                else:
                    axis = _wall_axis_endpoints(rp)
                    if axis:
                        a, b = axis
                        cut_barriers.append(LineString([a, b]))
                        if 500.0 <= math.dist(a, b) <= 2600.0:
                            cut_openings.append({
                                'id': f"cut-opening-{w.get('id', 'wall')}-{ci}",
                                'kind': 'opening',
                                'name': '拆改门洞',
                                'points': [[round(a[0], 1), round(a[1], 1)], [round(b[0], 1), round(b[1], 1)]],
                                'solid': False,
                                'source': 'wall-cut',
                                'wallId': w.get('id'),
                            })
        elif base_poly:
            active_polys.append(base_poly)

    return {
        'has_edits': has_edits,
        'active_polys': active_polys,
        'demolished_whole': demolished_whole,
        'opened_removed': opened_removed + opened_segments,
        'opened_segments': opened_segments,
        'joints': joints,
        'cut_barriers': cut_barriers,
        'cut_openings': cut_openings,
        'new_walls': new_walls,
    }


def _build_new_wall_seals(new_walls: list[Polygon], boundary_union: Any) -> list[Polygon]:
    """Close small <= 35mm hand-drawn gaps at new wall ends so room splits succeed cleanly."""
    if not new_walls or boundary_union is None or boundary_union.is_empty:
        return []
    seals: list[Polygon] = []
    for nw in new_walls:
        axis = _wall_axis_endpoints(nw)
        if not axis:
            continue
        a, b = axis
        length = math.dist(a, b)
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        for end_pt, sign in ((a, -1.0), (b, 1.0)):
            tip = (end_pt[0] + sign * ux * NEW_WALL_SEAL_MM, end_pt[1] + sign * uy * NEW_WALL_SEAL_MM)
            ray = LineString([end_pt, tip])
            if ray.intersects(boundary_union):
                seals.append(ray.buffer(SEAM_BARRIER_HALF_MM, cap_style=2))
    return seals


def _find_seam_barriers(
    base_polys: list[Polygon],
    opened_removed: list[Polygon],
    active_union: Any,
    segments: list[Polygon] = (),
    joints: list[Polygon] = (),
) -> tuple[set[tuple[int, int]], list[Polygon], list[Polygon]]:
    """Detect which adjacent base space pairs remain separated vs merged by wall demolition."""
    merged_pairs: set[tuple[int, int]] = set()
    admitted_removed: list[Polygon] = []
    seams: list[Polygon] = []
    corner = {id(p) for p in joints}
    along = {id(p): _rooms_along(p, base_polys) for p in segments if id(p) not in corner}
    for rp in opened_removed:
        buf = rp.buffer(WALL_TOUCH_MM)
        near = [i for i, bp in enumerate(base_polys) if buf.intersects(bp)]
        if id(rp) in corner:                              # a joint opens nothing by itself, it goes with its walls
            touching = sorted({i for p in segments if id(p) in along and p.distance(rp) < 10 for i in along[id(p)]})
        else:
            touching = along.get(id(rp), near)
        for i in set(near) - set(touching):               # the floor freed by the wall must not open the room at its end
            edge = base_polys[i].boundary.intersection(rp.buffer(SEAM_TOUCH_MM))
            if not edge.is_empty:
                seams.append(edge.buffer(SEAM_BARRIER_HALF_MM, cap_style=2))
        if len(touching) >= 2:
            admitted_removed.append(rp)
            for ia in range(len(touching)):
                for ib in range(ia + 1, len(touching)):
                    pair = (min(touching[ia], touching[ib]), max(touching[ia], touching[ib]))
                    merged_pairs.add(pair)
        elif len(touching) == 1:
            bp = base_polys[touching[0]]
            shared = rp.boundary.intersection(bp.buffer(WALL_TOUCH_MM)).length
            if shared >= 0.65 * max(rp.length, 1.0):
                admitted_removed.append(rp)

    for i in range(len(base_polys)):
        bi = base_polys[i].buffer(SEAM_TOUCH_MM, join_style=2)
        for j in range(i + 1, len(base_polys)):
            if (i, j) in merged_pairs:
                continue
            inter = bi.intersection(base_polys[j].buffer(SEAM_TOUCH_MM, join_style=2))
            if inter.is_empty or inter.area < 50.0:
                continue
            # Keep only the seam bridge NOT already blocked by active walls
            seam_zone = inter.difference(active_union) if active_union and not active_union.is_empty else inter
            if seam_zone.is_empty:
                continue
            # Collapse seam zone into thin barrier along shared edge between base_polys[i] and [j]
            bdy_i = base_polys[i].boundary.intersection(base_polys[j].buffer(SEAM_TOUCH_MM))
            if not bdy_i.is_empty:
                seams.append(bdy_i.buffer(SEAM_BARRIER_HALF_MM, cap_style=2))
    return merged_pairs, admitted_removed, seams


def _affected_space_indices(
    base_polys: list[Polygon],
    wall_info: dict[str, Any],
    merged_pairs: set[tuple[int, int]],
) -> set[int]:
    """Identify baseSpace indices actually touched by any demolition, door-cut, or new wall."""
    affected: set[int] = set()
    for i, j in merged_pairs:
        affected.add(i)
        affected.add(j)
    probes = (
        [p.buffer(WALL_TOUCH_MM) for p in wall_info['opened_removed']]
        + [p.buffer(NEW_WALL_SEAL_MM) for p in wall_info['new_walls']]
        + [ls.buffer(WALL_TOUCH_MM) for ls in wall_info['cut_barriers']]
    )
    for i, bp in enumerate(base_polys):
        if i in affected:
            continue
        if any(pr.intersects(bp) for pr in probes):
            affected.add(i)
    return affected


def _derive_affected_subset(
    affected_polys: list[Polygon],
    untouched_union: Any,
    admitted_removed: list[Polygon],
    seam_barriers: list[Polygon],
    wall_info: dict[str, Any],
    fixed_solids: list[Polygon],
) -> list[Polygon]:
    """Run exact boolean union/difference ONLY on spaces affected by wall edits."""
    domain_parts = list(affected_polys) + list(admitted_removed)
    if admitted_removed:
        raw_u = unary_union([p.buffer(HEAL_GAP_MM, join_style=2) for p in domain_parts])
        domain = make_valid(raw_u.buffer(-HEAL_GAP_MM, join_style=2))
    else:
        domain = make_valid(unary_union(domain_parts))

    deduct_list = list(wall_info['active_polys']) + list(fixed_solids)
    if untouched_union and not untouched_union.is_empty:
        deduct_list.append(untouched_union)
    deduct_union = unary_union(deduct_list) if deduct_list else Polygon()

    cut_polys = list(seam_barriers)
    for cl in wall_info['cut_barriers']:
        a, b = list(cl.coords)[0], list(cl.coords)[-1]
        length = max(math.dist(a, b), 1.0)
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        ext = LineString([(a[0] - ux * 120.0, a[1] - uy * 120.0), (b[0] + ux * 120.0, b[1] + uy * 120.0)])
        cut_polys.append(ext.buffer(SEAM_BARRIER_HALF_MM, cap_style=2))
    seal_targets = unary_union([p for p in [deduct_union, domain.boundary] if not p.is_empty])
    cut_polys.extend(_build_new_wall_seals(wall_info['new_walls'], seal_targets))

    all_cutters = unary_union([g for g in [deduct_union, *cut_polys] if g and not g.is_empty])
    cut_result = domain.difference(all_cutters, grid_size=WALL_GRID) if not all_cutters.is_empty else domain
    raw_rooms = _clean_polys(cut_result, min_area=MIN_ROOM_AREA_MM2)

    clean_domain = domain.difference(deduct_union, grid_size=WALL_GRID) if not deduct_union.is_empty else domain
    seam_u = unary_union(seam_barriers).buffer(2.0) if seam_barriers else Polygon()
    out: list[Polygon] = []
    for idx, rp in enumerate(raw_rooms):
        best = rp
        if not seam_u.is_empty:
            other_u = unary_union([raw_rooms[k] for k in range(len(raw_rooms)) if k != idx]) if len(raw_rooms) > 1 else Polygon()
            grown = rp.buffer(SEAM_BARRIER_HALF_MM + 0.6, join_style=2).intersection(seam_u).intersection(clean_domain)
            if not other_u.is_empty:
                grown = grown.difference(other_u)
            if not grown.is_empty:
                parts = _clean_polys(make_valid(rp.union(grown)), min_area=MIN_ROOM_AREA_MM2)
                if parts:
                    best = max(parts, key=lambda g: g.area)
        cleaned = _clean_room_outline(best, deduct_union)
        if cleaned.geom_type == 'Polygon' and cleaned.area >= MIN_ROOM_AREA_MM2:
            out.append(cleaned)
    return out


def _derive_room_polygons(
    base_spaces: list[dict[str, Any]],
    wall_info: dict[str, Any],
    fixed_solids: list[Polygon],
) -> tuple[list[Polygon], list[Polygon], list[str]]:
    """Derive net room polygons. Untouched spaces pass through bit-identically with zero drift."""
    base_polys, base_kinds = [], []
    for sp in base_spaces:
        p = _to_poly(sp.get('points'), sp.get('holes'))
        if p and p.area >= MIN_ROOM_AREA_MM2:
            base_polys.append(p)
            base_kinds.append(str(sp.get('kind') or 'room'))

    if not base_polys:
        return [], [], []
    if not wall_info['has_edits']:
        return list(base_polys), base_polys, base_kinds

    active_union = unary_union(wall_info['active_polys']) if wall_info['active_polys'] else Polygon()
    merged_pairs, admitted_removed, seam_barriers = _find_seam_barriers(
        base_polys, wall_info['opened_removed'], active_union, wall_info['opened_segments'], wall_info['joints'],
    )
    affected = _affected_space_indices(base_polys, wall_info, merged_pairs)
    if not affected:
        return list(base_polys), base_polys, base_kinds

    untouched = [bp for i, bp in enumerate(base_polys) if i not in affected]
    affected_polys = [bp for i, bp in enumerate(base_polys) if i in affected]
    untouched_u = unary_union(untouched) if untouched else Polygon()
    derived = _derive_affected_subset(
        affected_polys, untouched_u, admitted_removed, seam_barriers, wall_info, fixed_solids,
    )
    final_rooms = sorted(untouched + derived, key=lambda g: g.area, reverse=True)
    return final_rooms, base_polys, base_kinds


def _placeholder_pin(pin: dict[str, Any]) -> bool:
    """An auto pin the user never renamed: a placeholder that may be absorbed or dropped."""
    return bool(pin.get('autoGenerated')) and not pin.get('locked')


def _pin_score(pin: dict[str, Any]) -> tuple[int, int, int, float, str]:
    locked = 1 if pin.get('locked') else 0
    named = 0 if _placeholder_pin(pin) else 1
    cat = room_kind(str(pin.get('name') or ''), str(pin.get('kind') or 'room'))
    prio = _CATEGORY_PRIORITY.get(cat, 20)
    src_area = float(pin.get('sourceArea') or 0.0)
    return (locked, named, prio, src_area, str(pin.get('pinId') or ''))


def _rescue_displaced_pin(
    pt: Point,
    room_polys: list[Polygon],
    base_polys: list[Polygon],
) -> int:
    host_base = next((bp for bp in base_polys if bp.covers(pt)), None)
    best_ri, best_key = -1, (-1.0, -1.0)
    for ri, rp in enumerate(room_polys):
        if host_base is not None:
            ov = rp.intersection(host_base).area
            if ov > 1e4:
                cand = (ov, -rp.distance(pt))
                if cand > best_key:
                    best_key, best_ri = cand, ri
        else:
            d = rp.distance(pt)
            if d <= 350.0:
                cand = (0.0, -d)
                if cand > best_key:
                    best_key, best_ri = cand, ri
    return best_ri


def zone_names(zones: list[tuple[Any, str, Polygon]], chosen: Any = None) -> list[str]:
    """Names for room outlines [(name, kind, outline in mm)]: the drawing's own, unless `chosen` (the rooms of a layout)
    renames one on purpose (`override`) or the outline has no name at all."""
    def picked(own: str, poly: Polygon) -> str:
        return next((str(r['name']).strip() for r in chosen or () if r.get('name') and r.get('label')
                     and (r.get('override') is True or not own) and poly.covers(Point(r['label']))), own)
    return display_names((picked(str(name or '').strip(), poly), kind) for name, kind, poly in zones)


def _make_auto_pin(
    rp: Polygon,
    center: list[float],
    base_polys: list[Polygon],
    base_kinds: list[str],
    auto_seq: int,
) -> tuple[dict[str, Any], int]:
    best_kind, best_ov = 'room', 0.0
    for bp, bk in zip(base_polys, base_kinds):
        ov = rp.intersection(bp).area
        if ov > best_ov:
            best_ov, best_kind = ov, bk
    auto_hash = sha256(f'{round(center[0] / 25.0)},{round(center[1] / 25.0)}'.encode('ascii')).hexdigest()[:8]
    default_name = '阳台' if best_kind == 'balcony' else f'新空间 {auto_seq}'
    next_seq = auto_seq if best_kind == 'balcony' else auto_seq + 1
    return {
        'pinId': f'pin-auto-{auto_hash}',
        'xy': center,
        'name': default_name,
        'kind': best_kind,
        'locked': False,
        'autoGenerated': True,
        'sourceArea': round(rp.area / 1e6, 2),
        'mergedInto': None,
    }, next_seq


def _inherit_pins(
    room_polys: list[Polygon],
    base_polys: list[Polygon],
    base_kinds: list[str],
    raw_pins: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Attach RoomPins to derived polygons with deterministic merge & split inheritance."""
    pins = [dict(p) for p in raw_pins if isinstance(p, dict) and isinstance(p.get('xy'), (list, tuple)) and len(p['xy']) >= 2]
    for p in pins:
        p['mergedInto'] = None

    room_hits: list[list[dict[str, Any]]] = [[] for _ in room_polys]
    assigned_pin_ids: set[str] = set()
    for p in pins:
        pt = Point(float(p['xy'][0]), float(p['xy'][1]))
        for ri, rp in enumerate(room_polys):
            if rp.covers(pt):
                room_hits[ri].append(p)
                assigned_pin_ids.add(str(p.get('pinId') or ''))
                break

    for p in pins:
        pid = str(p.get('pinId') or '')
        if pid in assigned_pin_ids:
            continue
        ri = _rescue_displaced_pin(Point(float(p['xy'][0]), float(p['xy'][1])), room_polys, base_polys)
        if ri >= 0:
            room_hits[ri].append(p)
            assigned_pin_ids.add(pid)

    # Placeholder pins left without a room of their own (their split wall was removed) are
    # absorbed: they neither count as a merge nor persist, so a reverted split leaves no trace.
    dropped = {id(p) for p in pins if _placeholder_pin(p) and str(p.get('pinId') or '') not in assigned_pin_ids}
    room_records, auto_seq = [], 1
    taken = {str(max(hits, key=_pin_score).get('name') or '').strip() for hits in room_hits if hits}
    for ri, rp in enumerate(room_polys):
        hits = room_hits[ri]
        cpt = rp.representative_point()
        center = [round(cpt.x, 1), round(cpt.y, 1)]
        if hits:
            hits.sort(key=_pin_score, reverse=True)
            winner = hits[0]
            winner_id = str(winner.get('pinId') or f'pin-{ri + 1}')
            for loser in hits[1:]:
                loser['mergedInto'] = winner_id
                if _placeholder_pin(loser):
                    dropped.add(id(loser))
            if not rp.covers(Point(float(winner['xy'][0]), float(winner['xy'][1]))):
                winner['xy'] = center
            room_records.append({
                'poly': rp, 'pinId': winner_id, 'name': str(winner.get('name') or '').strip(),
                'kind': str(winner.get('kind') or 'room'), 'center': center,
                'derivedFrom': [str(h.get('pinId') or '') for h in hits if id(h) not in dropped],
            })
        else:
            while f'新空间 {auto_seq}' in taken:
                auto_seq += 1
            new_pin, auto_seq = _make_auto_pin(rp, center, base_polys, base_kinds, auto_seq)
            pins.append(new_pin)
            room_records.append({
                'poly': rp, 'pinId': new_pin['pinId'], 'name': new_pin['name'],
                'kind': new_pin['kind'], 'center': center, 'derivedFrom': [new_pin['pinId']],
            })
    return room_records, [p for p in pins if id(p) not in dropped]


def _same_outline(row: Any, poly: Polygon) -> bool:
    was = _to_poly(row.get('points'), row.get('holes')) if isinstance(row, dict) else None
    return was is not None and was.symmetric_difference(poly).area < EDIT_TOLERANCE_MM2


def _apply_room_edits(records: list[dict[str, Any]], edits: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """Outlines the user drew in step 1 for the rooms as they are after the demolition (see room_edit.py).

    An edit replaces a group of rooms and holds only while the walls still produce exactly the rooms it was made on;
    otherwise it is skipped (not forgotten: undoing the wall change brings it back). Returns the ids that applied."""
    applied: list[str] = []
    for edit in edits if isinstance(edits, list) else []:
        if not isinstance(edit, dict) or not edit.get('from') or not edit.get('to'):
            continue
        by_pin = {rec['pinId']: rec for rec in records if 'editId' not in rec}
        olds = [by_pin.get(row.get('pinId')) for row in edit['from'] if isinstance(row, dict)]
        shapes = [(row, _to_poly(row.get('points'), row.get('holes'))) for row in edit['to'] if isinstance(row, dict)]
        if (not all(old and _same_outline(row, old['poly']) for row, old in zip(edit['from'], olds))
                or not all(p is not None and p.area >= MIN_ROOM_AREA_MM2 for _, p in shapes)):
            continue
        came_from = sorted({pin for old in olds for pin in old['derivedFrom']})
        fresh = []
        for row, poly in shapes:
            old = next((o for o in olds if o['pinId'] == row.get('pinId')), None)
            inner = poly.representative_point()
            own = old['derivedFrom'] if old else [str(row.get('pinId'))]
            fresh.append({
                'poly': poly, 'pinId': str(row.get('pinId')), 'editId': str(edit.get('id') or ''),
                'name': old['name'] if old else str(row.get('name') or '').strip(),
                'kind': old['kind'] if old else str(row.get('kind') or 'room'),
                'center': [round(inner.x, 1), round(inner.y, 1)],
                'derivedFrom': own if len(shapes) > 1 else came_from,
            })
        gone = {id(old) for old in olds}
        first = next(i for i, rec in enumerate(records) if id(rec) in gone)
        records = [rec for rec in records if id(rec) not in gone]
        records[first:first] = fresh
        applied.append(str(edit.get('id') or ''))
    return records, applied


def _filter_active_openings(
    openings: list[dict[str, Any]],
    demolished_whole: list[Polygon],
    cut_openings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Drop doors/openings sitting on whole-demolished walls and append new wall-cut openings."""
    dem_bufs = [p.buffer(140.0) for p in demolished_whole]
    active: list[dict[str, Any]] = []
    for op in openings:
        if not isinstance(op, dict):
            continue
        kind = str(op.get('kind') or '')
        pts = op.get('points') or []
        if kind in ('door', 'opening') and dem_bufs and len(pts) >= 2:
            mid = Point((float(pts[0][0]) + float(pts[-1][0])) * 0.5, (float(pts[0][1]) + float(pts[-1][1])) * 0.5)
            if any(b.contains(mid) for b in dem_bufs):
                continue
        active.append(op)
    active.extend(cut_openings)
    return active


def _build_edges_and_openings(
    poly: Polygon,
    active_openings: list[dict[str, Any]],
    window_polys: list[Polygon],
) -> tuple[list[dict[str, Any]], list[str], list[tuple[int, int, int]]]:
    """Build inward-oriented room edges and match nearby openings/windows."""
    pts = _poly_pts(poly)
    door_items: list[tuple[str, tuple[float, float], float]] = []
    for op in active_openings:
        if op.get('kind') not in ('door', 'opening'):
            continue
        opts = op.get('points') or []
        if len(opts) < 2:
            continue
        a, b = opts[0], opts[-1]
        mid = ((float(a[0]) + float(b[0])) * 0.5, (float(a[1]) + float(b[1])) * 0.5)
        door_items.append((str(op.get('id') or ''), mid, math.dist(a, b)))

    win_u = unary_union([w.buffer(320.0) for w in window_polys]) if window_polys else Polygon()
    edges: list[dict[str, Any]] = []
    matched_ids: set[str] = set()
    opening_sigs: list[tuple[int, int, int]] = []
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        length = math.dist(a, b)
        if length < 120.0:
            continue
        dx, dy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        nx, ny = -dy, dx
        mid = ((a[0] + b[0]) * 0.5, (a[1] + b[1]) * 0.5)
        if not poly.contains(Point(mid[0] + nx * 50.0, mid[1] + ny * 50.0)) and poly.contains(Point(mid[0] - nx * 50.0, mid[1] - ny * 50.0)):
            nx, ny = -nx, -ny
        seg = LineString([a, b])
        has_win = False
        if not win_u.is_empty:
            cover = seg.intersection(win_u).length
            has_win = cover > min(350.0, length * 0.25)
        edge_has_op = False
        for oid, omid, ow in door_items:
            if seg.distance(Point(omid)) < 340.0:
                edge_has_op = True
                if oid:
                    matched_ids.add(oid)
                opening_sigs.append((round(omid[0] / 25.0), round(omid[1] / 25.0), round(ow / 25.0)))
        edges.append({
            'a': a,
            'b': b,
            'len': round(length),
            'inward': [round(nx, 4), round(ny, 4)],
            'hasWindow': has_win,
            'hasOpening': edge_has_op,
        })
    return edges, sorted(matched_ids), sorted(set(opening_sigs))


def _canonical_ring(coords: list[tuple[float, float]], ccw: bool) -> list[list[int]]:
    pts = [(round(x / HASH_GRID_MM), round(y / HASH_GRID_MM)) for x, y in coords[:-1]]
    dedup: list[tuple[int, int]] = []
    for p in pts:
        if not dedup or p != dedup[-1]:
            dedup.append(p)
    if len(dedup) > 1 and dedup[0] == dedup[-1]:
        dedup.pop()
    if len(dedup) < 3:
        return [[x, y] for x, y in dedup]
    signed = sum(dedup[i][0] * dedup[(i + 1) % len(dedup)][1] - dedup[(i + 1) % len(dedup)][0] * dedup[i][1]
                 for i in range(len(dedup)))
    if (signed < 0 and ccw) or (signed > 0 and not ccw):
        dedup.reverse()
    min_i = min(range(len(dedup)), key=lambda idx: dedup[idx])
    rotated = dedup[min_i:] + dedup[:min_i]
    return [[x, y] for x, y in rotated]


def _compute_geom_hash(
    poly: Polygon,
    area_m2: float,
    edges: list[dict[str, Any]],
    opening_sigs: list[tuple[int, int, int]],
) -> str:
    ext = _canonical_ring(list(poly.exterior.coords), ccw=True)
    holes = sorted(_canonical_ring(list(r.coords), ccw=False) for r in poly.interiors)
    win_edges = sorted(
        [round((e['a'][0] + e['b'][0]) / (2.0 * HASH_GRID_MM)),
         round((e['a'][1] + e['b'][1]) / (2.0 * HASH_GRID_MM)),
         round(e['len'] / 25.0)]
        for e in edges if e.get('hasWindow')
    )
    payload = {
        'ext': ext,
        'holes': holes,
        'area': round(area_m2, 2),
        'openings': [list(o) for o in opening_sigs],
        'windows': win_edges,
    }
    raw = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('ascii')
    return sha256(raw).hexdigest()[:16]


def derive_rooms(payload: dict[str, Any]) -> dict[str, Any]:
    """Pure stateless derivation of closed rooms, Room Pins, and deterministic geomHash."""
    t0 = time.perf_counter()
    if not isinstance(payload, dict):
        raise ValueError('建筑底图模型格式无效。')
    rev = int(payload.get('rev') or 0)
    base_spaces = payload.get('baseSpaces') or []
    walls = payload.get('walls') or []
    openings = payload.get('openings') or []
    structures = payload.get('structures') or []
    room_pins = payload.get('roomPins') or []

    wall_info = _extract_wall_geoms(walls)
    fixed_solids: list[Polygon] = []
    window_polys: list[Polygon] = []
    for item in [*structures, *openings]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get('kind') or '')
        if kind == 'window':
            p = _to_poly(item.get('points'), item.get('holes'))
            if p:
                window_polys.append(p)
                fixed_solids.append(p)
        elif kind in FIXED_DEDUCT_KINDS:
            p = _to_poly(item.get('points'), item.get('holes'))
            if p:
                fixed_solids.append(p)

    room_polys, base_polys, base_kinds = _derive_room_polygons(base_spaces, wall_info, fixed_solids)
    active_openings = _filter_active_openings(openings, wall_info['demolished_whole'], wall_info['cut_openings'])
    records, out_pins = _inherit_pins(room_polys, base_polys, base_kinds, room_pins)
    records, applied_edits = _apply_room_edits(records, payload.get('roomEdits'))

    names = display_names((rec['name'], rec['kind']) for rec in records)
    rooms_out: list[dict[str, Any]] = []
    for rec, display_name in zip(records, names):
        poly: Polygon = rec['poly']
        area_m2 = round(poly.area / 1e6, 2)
        perim_m = round(poly.length / 1000.0, 2)
        edges, opening_ids, opening_sigs = _build_edges_and_openings(poly, active_openings, window_polys)
        g_hash = _compute_geom_hash(poly, area_m2, edges, opening_sigs)
        holes = _poly_holes(poly)
        rooms_out.append({
            'id': rec['pinId'],
            'pinId': rec['pinId'],
            'name': display_name,
            'rawName': rec['name'],
            'kind': rec['kind'],
            'category': room_kind(display_name, rec['kind']),
            'points': _poly_pts(poly),
            'holes': holes,
            'area': area_m2,
            'perimeter': perim_m,
            'center': rec['center'],
            'edges': edges,
            'openingIds': opening_ids,
            'geomHash': g_hash,
            'derivedFrom': rec['derivedFrom'],
            **({'editId': rec['editId']} if 'editId' in rec else {}),
        })

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    return {
        'rev': rev,
        'rooms': rooms_out,
        'roomPins': out_pins,
        'activeOpenings': active_openings,
        'appliedEdits': applied_edits,
        'stats': {
            'count': len(rooms_out),
            'totalArea': round(sum(r['area'] for r in rooms_out), 2),
            'elapsedMs': elapsed_ms,
        },
    }
