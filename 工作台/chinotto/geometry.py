"""Chinotto v03 — Architectural geometry extraction & wall-chase embedding."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any

import shapely
from shapely.geometry import LineString, MultiPolygon, Point, Polygon
from shapely.ops import unary_union

from home_rules import SLAB_M, room_kind


@dataclass
class RoomInfo:
    name: str
    poly: Polygon
    bounds: tuple[float, float, float, float]
    center: tuple[float, float]
    area: float
    is_bath: bool
    is_kitchen: bool
    is_balcony: bool
    has_ceiling: bool
    ceiling_z: float | None
    slab_z: float


@dataclass
class ArchModel:
    wall_h: float
    bath_drop: float
    rooms: list[RoomInfo]
    room_by_name: dict[str, RoomInfo]
    all_rooms_union: Any
    floor_walkable: Any
    ceiling_walkable: Any
    upper_ceiling_walkable: Any
    wall_solid_union: Any
    column_polys: list[tuple[str, Polygon]]
    beam_polys: list[tuple[str, Polygon, float, float]]
    header_polys: list[tuple[str, Polygon, float, float]]
    ceiling_polys: list[tuple[str, Polygon, float]]
    furniture_polys: list[tuple[str, Polygon, float]]
    drop_slab_polys: list[tuple[str, Polygon, float]]
    openings: list[dict[str, Any]]
    layers: dict[str, Any]
    bbox: tuple[float, float, float, float]
    wall_lines: list[tuple[tuple[float, float], tuple[float, float]]] = field(default_factory=list)
    floor_top: dict[str, float] = field(default_factory=dict)
    # Wall rails: room boundary inset lines + doorway connectors for Hanan grid construction
    hanan_xs: list[float] = field(default_factory=list)
    hanan_ys: list[float] = field(default_factory=list)

    def room_at(self, x: float, y: float) -> RoomInfo | None:
        pt = Point(x, y)
        for r in self.rooms:
            bx0, by0, bx1, by1 = r.bounds
            if bx0 - 0.05 <= x <= bx1 + 0.05 and by0 - 0.05 <= y <= by1 + 0.05:
                if r.poly.covers(pt):
                    return r
        # Nearest within 0.35m (for wall-embedded terminals)
        best = None
        best_d = 0.35
        for r in self.rooms:
            d = r.poly.distance(pt)
            if d < best_d:
                best_d = d
                best = r
        return best


def _safe_poly(pts: list[list[float]]) -> Polygon | None:
    if not pts or len(pts) < 3:
        return None
    try:
        p = Polygon([(float(q[0]), float(q[1])) for q in pts]).buffer(0)
    except Exception:
        return None
    if p.is_empty:
        return None
    if isinstance(p, MultiPolygon):
        p = max(p.geoms, key=lambda g: g.area)
    return p if isinstance(p, Polygon) and p.area >= 1e-4 else None


def _dedup_coords(vals: list[float], tol: float = 0.06) -> list[float]:
    """Cluster nearby 1D coordinates to keep the Hanan grid compact and clean."""
    if not vals:
        return []
    vals = sorted(vals)
    out = [vals[0]]
    for v in vals[1:]:
        if v - out[-1] >= tol:
            out.append(v)
    return [round(v, 4) for v in out]


def build_arch_model(case_data: dict[str, Any]) -> ArchModel:
    """Build prepared 2D/3D architectural model & Hanan grid coordinate lines from case_data."""
    slabs = (case_data.get('roof') or {}).get('slabs') or []
    slab_by_name = {str(s.get('name') or ''): float(s['slab']) for s in slabs if s.get('slab') is not None}
    wall_h = max(slab_by_name.values()) if slab_by_name else SLAB_M
    min_slab = min(slab_by_name.values()) if slab_by_name else wall_h
    bath_drop = max(0.0, round(wall_h - min_slab, 3))

    ceil_by_name = {
        str(c.get('name') or ''): c
        for c in (case_data.get('ceilings') or [])
        if isinstance(c, dict) and c.get('name')
    }

    rooms: list[RoomInfo] = []
    room_by_name: dict[str, RoomInfo] = {}
    ceiling_polys: list[tuple[str, Polygon, float]] = []
    drop_slab_polys: list[tuple[str, Polygon, float]] = []

    for r in case_data.get('rooms') or []:
        poly = _safe_poly(r.get('poly') or [])
        if poly is None:
            continue
        shapely.prepare(poly)
        name = str(r.get('name') or f'房间{len(rooms) + 1}')
        c_cfg = ceil_by_name.get(name) or {}
        has_ceil = bool(c_cfg and c_cfg.get('kind') != 'open' and c_cfg.get('level') is not None)
        ceil_z = float(c_cfg['level']) if has_ceil else None
        slab_z = slab_by_name.get(name, wall_h)
        use = room_kind(name)
        is_bath = use == 'bathroom' or slab_z < wall_h - 0.08
        is_balcony = use == 'balcony' or (not has_ceil and not is_bath)
        rp = poly.representative_point()
        info = RoomInfo(
            name=name,
            poly=poly,
            bounds=poly.bounds,
            center=(round(float(rp.x), 4), round(float(rp.y), 4)),
            area=round(float(poly.area), 3),
            is_bath=is_bath,
            is_kitchen=use == 'kitchen',
            is_balcony=is_balcony,
            has_ceiling=has_ceil,
            ceiling_z=ceil_z,
            slab_z=slab_z,
        )
        rooms.append(info)
        room_by_name[name] = info
        if has_ceil and ceil_z is not None:
            ceiling_polys.append((name, poly, ceil_z))
        if slab_z < wall_h - 0.05:
            drop_slab_polys.append((name, poly, slab_z))

    if not rooms:
        raise ValueError('缺少有效房间多边形，无法构建 Chinotto 三维机电模型。')

    wall_solid_polys: list[Polygon] = []
    for ws in case_data.get('wall_solids') or []:
        p = _safe_poly(ws.get('poly') or [])
        if p is not None:
            wall_solid_polys.append(p)
    wall_solid_union = unary_union(wall_solid_polys) if wall_solid_polys else Polygon()
    if not wall_solid_union.is_empty:
        shapely.prepare(wall_solid_union)

    column_polys: list[tuple[str, Polygon]] = []
    for col in case_data.get('columns') or []:
        p = _safe_poly(col.get('poly') or [])
        if p is not None:
            shapely.prepare(p)
            column_polys.append((str(col.get('id') or 'COL'), p))

    beam_polys: list[tuple[str, Polygon, float, float]] = []
    for b in case_data.get('beams') or []:
        p = _safe_poly(b.get('poly') or [])
        if p is not None and b.get('bottom') is not None:
            shapely.prepare(p)
            beam_polys.append((str(b.get('id') or 'B'), p, float(b['bottom']), float(b.get('top') or wall_h)))

    header_polys: list[tuple[str, Polygon, float, float]] = []
    for h in (case_data.get('roof') or {}).get('headers') or []:
        p = _safe_poly(h.get('poly') or [])
        if p is not None:
            shapely.prepare(p)
            header_polys.append((str(h.get('id') or 'L'), p, float(h.get('bottom') or 2.10), float(h.get('top') or 2.30)))

    furniture_polys: list[tuple[str, Polygon, float]] = []
    for f in case_data.get('furniture') or []:
        if f.get('check') is False:
            continue
        p = _safe_poly(f.get('poly') or [])
        if p is not None and f.get('height'):
            shapely.prepare(p)
            furniture_polys.append((str(f.get('id') or 'F'), p, float(f['height'])))

    openings = list(case_data.get('openings') or [])
    all_rooms_union = unary_union([r.poly for r in rooms])
    # Floor screed: rooms joined ONLY through real door openings (walls are never fused through).
    bridges = []
    for op in openings:
        a, b = op.get('a'), op.get('b')
        if a and b:
            bridges.append(LineString([a, b]).buffer(0.28, cap_style=2))
    base_floor = unary_union([all_rooms_union, *bridges])
    # Ceiling plenum: only rooms that really have a ceiling (no wall bodies, no open balconies);
    # the router adds short perpendicular wall-crossing portals between adjacent ceiling rooms.
    ceil_room_polys = [r.poly for r in rooms if r.has_ceiling]
    base_ceil = unary_union(ceil_room_polys) if ceil_room_polys else Polygon()

    col_block = unary_union([p.buffer(0.045) for _, p in column_polys]) if column_polys else None
    if col_block is not None and not col_block.is_empty:
        floor_walkable = base_floor.difference(col_block)
        ceiling_walkable = base_ceil.difference(col_block)
    else:
        floor_walkable = base_floor
        ceiling_walkable = base_ceil

    drop_block = unary_union([p.buffer(0.03) for _, p, _ in drop_slab_polys]) if drop_slab_polys else None
    upper_ceiling_walkable = ceiling_walkable.difference(drop_block) if (drop_block is not None and not drop_block.is_empty) else ceiling_walkable

    for geom in (all_rooms_union, floor_walkable, ceiling_walkable, upper_ceiling_walkable):
        if not geom.is_empty:
            shapely.prepare(geom)

    floor_top: dict[str, float] = {}
    for f in case_data.get('floors') or []:
        if f.get('name') and f.get('structure_top') is not None:
            floor_top[str(f['name'])] = float(f['structure_top'])
    wall_lines = [
        ((float(w[0]), float(w[1])), (float(w[2]), float(w[3])))
        for w in case_data.get('walls') or []
        if isinstance(w, (list, tuple)) and len(w) >= 4
    ]

    # Elevation layers are solved per asset by the router from these physical limits (no hard-coded depths):
    # screed: structure_top + r + 10 mm clearance + 5 mm margin; plenum: [ceiling + r + 15 mm, beam/drop-slab - r - 15 mm].
    dry_tops = [v for k, v in floor_top.items() if not (room_by_name.get(k) and room_by_name[k].is_bath)]
    active_ceils = [r.ceiling_z for r in rooms if r.has_ceiling and r.ceiling_z is not None]
    beam_bottom = min((b for _, _, b, _ in beam_polys), default=None)
    min_slab = min((r.slab_z for r in rooms), default=wall_h)
    layers = {
        'floor_screed_top': max(dry_tops) if dry_tops else -0.05,
        'floor_conduit20': round((max(dry_tops) if dry_tops else -0.05) + 0.010 + 0.010 + 0.005, 4),
        'plenum_floor': round(max(active_ceils), 3) if active_ceils else None,
        'plenum_ceiling': round(min(x for x in (beam_bottom, min_slab) if x is not None), 3),
        'rule': '吊顶内按冲突图分层：[最高吊顶+r+15mm, min(梁底, 降板顶板)-r-15mm]；地面只用一层（结构顶+r+15mm）',
    }

    # Build sparse Hanan Grid X/Y lines from room inset rails (0.22m from walls), doorways, centers, and obstacle margins
    raw_xs: list[float] = []
    raw_ys: list[float] = []
    for r in rooms:
        x0, y0, x1, y1 = r.bounds
        raw_xs.extend([x0 + 0.22, x1 - 0.22, r.center[0]])
        raw_ys.extend([y0 + 0.22, y1 - 0.22, r.center[1]])
        # Include interior concave room vertices inset slightly
        for vx, vy in list(r.poly.exterior.coords)[:-1]:
            raw_xs.extend([vx - 0.22, vx + 0.22])
            raw_ys.extend([vy - 0.22, vy + 0.22])
    for op in openings:
        a, b = op.get('a'), op.get('b')
        if a and b:
            raw_xs.append(0.5 * (float(a[0]) + float(b[0])))
            raw_ys.append(0.5 * (float(a[1]) + float(b[1])))
    for _, cp in column_polys:
        cx0, cy0, cx1, cy1 = cp.bounds
        raw_xs.extend([cx0 - 0.14, cx1 + 0.14])
        raw_ys.extend([cy0 - 0.14, cy1 + 0.14])

    bx0, by0, bx1, by1 = all_rooms_union.bounds
    hanan_xs = _dedup_coords([x for x in raw_xs if bx0 - 0.25 <= x <= bx1 + 0.25], tol=0.14)
    hanan_ys = _dedup_coords([y for y in raw_ys if by0 - 0.25 <= y <= by1 + 0.25], tol=0.14)

    return ArchModel(
        wall_h=wall_h,
        bath_drop=bath_drop,
        rooms=rooms,
        room_by_name=room_by_name,
        all_rooms_union=all_rooms_union,
        floor_walkable=floor_walkable,
        ceiling_walkable=ceiling_walkable,
        upper_ceiling_walkable=upper_ceiling_walkable,
        wall_solid_union=wall_solid_union,
        column_polys=column_polys,
        beam_polys=beam_polys,
        header_polys=header_polys,
        ceiling_polys=ceiling_polys,
        furniture_polys=furniture_polys,
        drop_slab_polys=drop_slab_polys,
        openings=openings,
        layers=layers,
        bbox=(bx0, by0, bx1, by1),
        hanan_xs=hanan_xs,
        hanan_ys=hanan_ys,
        wall_lines=wall_lines,
        floor_top=floor_top,
    )


def embed_wall_chase(
    arch: ArchModel,
    xy: tuple[float, float],
    facing: list[float] | None,
    *,
    is_ceiling_drop: bool = True,
    chase_depth: float = 0.042,
) -> tuple[tuple[float, float], tuple[float, float]]:
    """Return `(chase_xy, corridor_xy)` for a wall-mounted terminal:
    - `chase_xy`: embedded inside the solid wall (-facing * depth), strictly outside furniture & ceiling polygons!
    - `corridor_xy`: safe point in the walkable floor/ceiling corridor (+facing * 0.20m into the room) for Hanan routing.
    """
    sx, sy = float(xy[0]), float(xy[1])
    fx, fy = (float(facing[0]), float(facing[1])) if (facing and len(facing) >= 2) else (0.0, 0.0)
    flen = math.hypot(fx, fy)
    if flen < 1e-4:
        # Infer inward normal toward nearest room center
        rm = arch.room_at(sx, sy)
        if rm:
            dx, dy = rm.center[0] - sx, rm.center[1] - sy
            if abs(dx) >= abs(dy):
                fx, fy = (1.0 if dx >= 0 else -1.0), 0.0
            else:
                fx, fy = 0.0, (1.0 if dy >= 0 else -1.0)
            flen = 1.0
        else:
            return (sx, sy), (sx, sy)

    ux, uy = fx / flen, fy / flen

    def _clear_vertical(px: float, py: float) -> bool:
        pt = Point(px, py)
        # Must stay outside structural columns
        for _, cp in arch.column_polys:
            if cp.distance(pt) < 0.025:
                return False
        # Must stay outside furniture footprints (prevents vertical riser stabbing wardrobes/vanities/cabinets!)
        for _, fp, _ in arch.furniture_polys:
            if fp.distance(pt) < 0.015:
                return False
        if is_ceiling_drop:
            # Must stay outside room ceiling polygons so risers run inside the solid wall, not through drywall!
            for _, clp, _ in arch.ceiling_polys:
                if clp.covers(pt) or clp.distance(pt) < 0.012:
                    return False
        return True

    # Find shallowest depth into the solid wall (-facing) that completely clears furniture & ceilings
    chase_xy = (round(sx - ux * chase_depth, 4), round(sy - uy * chase_depth, 4))
    for d in (0.035, 0.048, 0.062, 0.078, 0.095, 0.025):
        cx, cy = sx - ux * d, sy - uy * d
        if _clear_vertical(cx, cy):
            chase_xy = (round(cx, 4), round(cy, 4))
            break

    # Corridor entry point 0.20m into the room (avoiding columns)
    corridor_xy = (round(sx + ux * 0.20, 4), round(sy + uy * 0.20, 4))
    for off in (0.20, 0.16, 0.26, 0.12, 0.32):
        rx, ry = sx + ux * off, sy + uy * off
        pt = Point(rx, ry)
        if arch.floor_walkable.covers(pt):
            corridor_xy = (round(rx, 4), round(ry, 4))
            break
    return chase_xy, corridor_xy


def build_electrical_devices(terminals: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build `electrical_devices` descriptors compatible with `mep-3d.js`."""
    devices: list[dict[str, Any]] = []
    for t in terminals:
        if t.get('role') != 'outlet' or t.get('system') not in ('power', 'data', 'lighting'):
            continue
        dt = t.get('device_type')
        if not dt:
            continue
        p = t.get('p')
        if not (isinstance(p, list) and len(p) >= 3):
            continue
        if dt in ('socket', 'network', 'tv', 'switch'):
            devices.append({
                'terminal': t['id'],
                'kind': dt,
                'mount': 'wall',
                'anchor': [round(float(p[0]), 4), round(float(p[1]), 4), round(float(p[2]) - 0.043, 4)],
                'size': [0.086, 0.050, 0.086],
            })
        elif dt in ('chandelier', 'ceiling_light', 'downlight'):
            diam = 0.42 if dt == 'chandelier' else (0.30 if dt == 'ceiling_light' else 0.11)
            devices.append({
                'terminal': t['id'],
                'kind': dt,
                'mount': 'ceiling',
                'anchor': [round(float(p[0]), 4), round(float(p[1]), 4), round(float(p[2]), 4)],
                'size': [diam, diam, 0.05],
            })
    return devices
