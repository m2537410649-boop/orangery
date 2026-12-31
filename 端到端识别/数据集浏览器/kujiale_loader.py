"""Loader & parser for Kujiale / Manycore open-source datasets in the Dataset Viewer.

Supports:
- `manycore-research/SpatialLM-Dataset` (val, test, and fast-indexed sample of 199k train)
- `Structured3D` (full-apartment train 2,572 + test 241)
- `RPLAN` (`rplan_dataset.zip` 15,000 floorplan image pairs, streamed directly from ZIP)
"""
from __future__ import annotations

import base64
import io
import json
import math
import re
import threading
import zipfile
from pathlib import Path
from typing import Any

WALL_RE = re.compile(r'^(wall_\d+)=Wall\(([^)]+)\)$')
DOOR_RE = re.compile(r'^(door_\d+)=Door\(([^)]+)\)$')
WIN_RE = re.compile(r'^(window_\d+)=Window\(([^)]+)\)$')
BBOX_RE = re.compile(r'^(bbox_\d+)=Bbox\(([^)]+)\)$')

# Chinese labels for common Kujiale / SpatialLM furniture classes
FURN_ZH = {
    'bed': '床',
    'sofa': '沙发',
    'wardrobe': '衣柜',
    'nightstand': '床头柜',
    'desk': '书桌',
    'dining_table': '餐桌',
    'coffee_table': '茶几',
    'table': '桌子',
    'chair': '椅子',
    'dining_chair': '餐椅',
    'armchair': '单人沙发',
    'stool': '凳子',
    'tv': '电视',
    'tv_stand': '电视柜',
    'cabinet': '储物柜',
    'shelf': '置物架',
    'bookcase': '书柜',
    'dresser': '梳妆台',
    'sideboard': '餐边柜',
    'shoe_cabinet': '鞋柜',
    'toilet': '马桶',
    'sink': '洗手台/水槽',
    'bathtub': '浴缸',
    'shower': '淋浴房',
    'washing_machine': '洗衣机',
    'refrigerator': '冰箱',
    'stove': '燃气灶',
    'kitchen_cabinet': '橱柜',
    'air_conditioner': '空调',
    'curtain': '窗帘',
    'carpet': '地毯',
    'painting': '挂画',
    'ornaments': '小摆件',
    'chandelier': '吊灯',
    'ceiling_light': '吸顶灯',
    'lamp': '台灯/落地灯',
    'potted_bonsai': '绿植/盆栽',
    'cushion': '抱枕/坐垫',
    'computer': '电脑',
    'mirror': '镜子',
}

# Small decor / ceiling items hidden when user toggles "仅看大件主家具"
DECOR_CLASSES = {
    'ornaments', 'painting', 'curtain', 'chandelier', 'ceiling_light',
    'lamp', 'potted_bonsai', 'cushion', 'computer', 'mirror', 'pillow',
    'clock', 'vase', 'books', 'toy', 'towel', 'bottle', 'plant', 'flower',
}


def parse_layout_text(text: str) -> dict[str, Any]:
    """Parse SpatialLM/Structured3D `<|layout_s|>...` text into millimeter 2D geometry."""
    walls_by_id: dict[str, dict[str, Any]] = {}
    walls: list[dict[str, Any]] = []
    doors: list[dict[str, Any]] = []
    windows: list[dict[str, Any]] = []
    furniture: list[dict[str, Any]] = []

    raw_text = text.replace('<|layout_s|>', '\n').replace('<|layout_e|>', '\n')
    for raw_ln in raw_text.splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        m = WALL_RE.match(ln)
        if m:
            wid = m.group(1)
            parts = [float(x.strip()) for x in m.group(2).split(',')]
            if len(parts) >= 8:
                ax, ay, az, bx, by, bz, h, thick = parts[:8]
                w_obj = {
                    'id': wid,
                    'a': [round(ax * 1000, 1), round(ay * 1000, 1)],
                    'b': [round(bx * 1000, 1), round(by * 1000, 1)],
                    'height_mm': round(h * 1000, 0),
                    'thickness_mm': round(thick * 1000, 0),
                    'length_mm': round(math.hypot(bx - ax, by - ay) * 1000, 0),
                }
                walls_by_id[wid] = w_obj
                walls.append(w_obj)
            continue

        m = DOOR_RE.match(ln)
        if m:
            did = m.group(1)
            parts = [x.strip() for x in m.group(2).split(',')]
            if len(parts) >= 6:
                wid = parts[0]
                px, py, pz, width, height = [float(x) for x in parts[1:6]]
                doors.append(_opening_on_wall(did, 'door', wid, px * 1000, py * 1000, width * 1000, height * 1000, walls_by_id))
            continue

        m = WIN_RE.match(ln)
        if m:
            win_id = m.group(1)
            parts = [x.strip() for x in m.group(2).split(',')]
            if len(parts) >= 6:
                wid = parts[0]
                px, py, pz, width, height = [float(x) for x in parts[1:6]]
                windows.append(_opening_on_wall(win_id, 'window', wid, px * 1000, py * 1000, width * 1000, height * 1000, walls_by_id))
            continue

        m = BBOX_RE.match(ln)
        if m:
            bid = m.group(1)
            parts = [x.strip() for x in m.group(2).split(',')]
            if len(parts) >= 8:
                cls = parts[0]
                px, py, pz, angle_z, sx, sy, sz = [float(x) for x in parts[1:8]]
                cx, cy = px * 1000, py * 1000
                w_mm, d_mm, h_mm = abs(sx) * 1000, abs(sy) * 1000, abs(sz) * 1000
                ca, sa = math.cos(angle_z), math.sin(angle_z)
                hw, hd = w_mm * 0.5, d_mm * 0.5
                corners = []
                for lx, ly in [(-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)]:
                    rx = cx + lx * ca - ly * sa
                    ry = cy + lx * sa + ly * ca
                    corners.append([round(rx, 1), round(ry, 1)])
                # Front-facing direction indicator (center -> +Y or +X local front)
                front = [round(cx - hd * sa * 0.75, 1), round(cy + hd * ca * 0.75, 1)]
                furniture.append({
                    'id': bid,
                    'cls': cls,
                    'zh': FURN_ZH.get(cls, cls),
                    'is_decor': cls in DECOR_CLASSES,
                    'center': [round(cx, 1), round(cy, 1)],
                    'front': front,
                    'points': corners,
                    'w_mm': round(w_mm, 0),
                    'd_mm': round(d_mm, 0),
                    'h_mm': round(h_mm, 0),
                    'z_mm': round(pz * 1000, 0),
                    'angle_deg': round(math.degrees(angle_z), 1),
                })

    xs, ys = [], []
    for w in walls:
        xs.extend([w['a'][0], w['b'][0]])
        ys.extend([w['a'][1], w['b'][1]])
    for f in furniture:
        for px, py in f['points']:
            xs.append(px)
            ys.append(py)
    bbox = [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)] if xs else [0, 0, 5000, 5000]

    return {
        'bbox': bbox,
        'walls': walls,
        'doors': doors,
        'windows': windows,
        'furniture': furniture,
    }


def _opening_on_wall(oid, kind, wid, px, py, width_mm, height_mm, walls_by_id):
    ux, uy = 1.0, 0.0
    w = walls_by_id.get(wid)
    if w is not None:
        dx = w['b'][0] - w['a'][0]
        dy = w['b'][1] - w['a'][1]
        L = math.hypot(dx, dy)
        if L > 1e-3:
            ux, uy = dx / L, dy / L
    hw = width_mm * 0.5
    p0 = [round(px - ux * hw, 1), round(py - uy * hw, 1)]
    p1 = [round(px + ux * hw, 1), round(py + uy * hw, 1)]
    return {
        'id': oid,
        'kind': kind,
        'wall_id': wid,
        'a': p0,
        'b': p1,
        'width_mm': round(width_mm, 0),
        'height_mm': round(height_mm, 0),
    }


def load_spatiallm_records(path: Path, max_records: int | None = None) -> list[dict[str, Any]]:
    """Fast loader for SpatialLM/Structured3D JSON (streams first max_records for huge 590MB train file)."""
    if max_records is None or path.stat().st_size < 40 * 1024 * 1024:
        data = json.loads(path.read_text(encoding='utf-8'))
        rows = data[:max_records] if max_records else data
    else:
        # Incremental JSON array parser so 590MB train file opens 2000 samples in < 0.4s without eating RAM!
        dec = json.JSONDecoder()
        rows = []
        buf = ''
        pos = 0
        with path.open('r', encoding='utf-8') as f:
            chunk = f.read(2 * 1024 * 1024)
            buf += chunk
            # Skip leading whitespace and '['
            while pos < len(buf) and buf[pos] in ' \t\r\n[':
                pos += 1
            while len(rows) < max_records:
                while pos < len(buf) and buf[pos] in ' \t\r\n,':
                    pos += 1
                if pos >= len(buf) or (len(buf) - pos < 131072):
                    more = f.read(2 * 1024 * 1024)
                    if more:
                        buf = buf[pos:] + more
                        pos = 0
                if pos >= len(buf) or buf[pos] == ']':
                    break
                try:
                    obj, end = dec.raw_decode(buf, pos)
                    rows.append(obj)
                    pos = end
                except json.JSONDecodeError:
                    more = f.read(2 * 1024 * 1024)
                    if not more:
                        break
                    buf = buf[pos:] + more
                    pos = 0

    out = []
    for idx, row in enumerate(rows):
        ans = ''
        for msg in row.get('conversations') or []:
            if msg.get('from') == 'gpt':
                ans = msg.get('value') or ''
                break
        scene_id = ''
        pcds = row.get('point_clouds') or []
        if pcds:
            scene_id = Path(str(pcds[0])).stem
        w_n = ans.count('=Wall(')
        d_n = ans.count('=Door(')
        win_n = ans.count('=Window(')
        f_n = ans.count('=Bbox(')
        out.append({
            'idx': idx,
            'scene_id': scene_id or f'scene_{idx:04d}',
            'text': ans,
            'wall': w_n,
            'door': d_n,
            'window': win_n,
            'furn': f_n,
            'nodes': w_n + d_n + win_n + f_n,
            'status': 'good' if w_n >= 4 else 'warn',
        })
    return out


class RplanZipLoader:
    """Zero-unpack streaming loader for RPLAN image-pair ZIP."""

    def __init__(self, zip_path: Path) -> None:
        self.zip_path = zip_path
        self.entries: list[dict[str, Any]] = []
        with zipfile.ZipFile(zip_path) as zf:
            lines = zf.read('metadata.jsonl').decode('utf-8').splitlines()
            for idx, ln in enumerate(lines):
                if not ln.strip():
                    continue
                obj = json.loads(ln)
                self.entries.append({
                    'idx': idx,
                    'id': Path(obj.get('image', f'{idx}')).stem,
                    'image': obj.get('image', ''),
                    'cond': obj.get('conditioning_image', ''),
                    'text': obj.get('text', ''),
                    'status': 'good',
                })

    def get_pair_b64(self, idx: int) -> dict[str, Any]:
        e = self.entries[idx]
        with zipfile.ZipFile(self.zip_path) as zf:
            img_b64 = base64.b64encode(zf.read(e['image'])).decode('ascii')
            cond_b64 = base64.b64encode(zf.read(e['cond'])).decode('ascii')
        return {
            'idx': idx,
            'id': e['id'],
            'text': e['text'],
            'imageDataUrl': f'data:image/png;base64,{img_b64}',
            'condDataUrl': f'data:image/png;base64,{cond_b64}',
        }


MSD_SUBTYPE_ZH = {
    'WALL': '墙体',
    'COLUMN': '结构柱',
    'WINDOW': '窗户',
    'DOOR': '室内门',
    'ENTRANCE_DOOR': '入户门',
    'SHAFT': '管井/烟道',
    'STAIRCASE': '楼梯',
    'ELEVATOR': '电梯',
    'BEDROOM': '卧室',
    'ROOM': '房间',
    'LIVING_ROOM': '客厅',
    'LIVING_DINING': '客餐厅',
    'DINING': '餐厅',
    'KITCHEN': '厨房',
    'KITCHEN_DINING': '餐厨',
    'BATHROOM': '卫生间',
    'CORRIDOR': '走廊',
    'CORRIDORS_AND_HALLS': '走道/大厅',
    'BALCONY': '阳台',
    'TERRACE': '露台',
    'STOREROOM': '储藏室',
    'VOID': '中空/天井',
}


class MsdParquetLoader:
    """Lazy plan-indexed loader for Modified Swiss Dwellings (MSD, CC BY 4.0) WKT Parquet."""

    def __init__(self, parquet_path: Path) -> None:
        import pyarrow.parquet as pq
        self.parquet_path = parquet_path
        tbl = pq.read_table(
            parquet_path,
            columns=['plan_id', 'apartment_id', 'entity_type', 'entity_subtype', 'roomtype', 'geom'],
        )
        self._plan_ids = tbl['plan_id'].to_pylist()
        self._apt_ids = tbl['apartment_id'].to_pylist()
        self._etypes = tbl['entity_type'].to_pylist()
        self._subtypes = tbl['entity_subtype'].to_pylist()
        self._roomtypes = tbl['roomtype'].to_pylist()
        self._geoms = tbl['geom'].to_pylist()

        # Group row indices by plan_id
        by_plan: dict[int, list[int]] = {}
        for i, pid in enumerate(self._plan_ids):
            by_plan.setdefault(int(pid), []).append(i)

        self.plans: list[dict[str, Any]] = []
        for idx, (pid, rows) in enumerate(sorted(by_plan.items())):
            w_n = win_n = d_n = sh_n = rm_n = 0
            apts = set()
            for r in rows:
                st = self._subtypes[r] or ''
                ap = self._apt_ids[r]
                if ap:
                    apts.add(ap)
                if st in ('WALL', 'COLUMN'):
                    w_n += 1
                elif st == 'WINDOW':
                    win_n += 1
                elif st in ('DOOR', 'ENTRANCE_DOOR'):
                    d_n += 1
                elif st == 'SHAFT':
                    sh_n += 1
                elif self._etypes[r] == 'area':
                    rm_n += 1
            self.plans.append({
                'idx': idx,
                'plan_id': pid,
                'scene_id': f'msd_plan_{pid}',
                'rows': rows,
                'apartments': len(apts),
                'wall': w_n,
                'window': win_n,
                'door': d_n,
                'shaft': sh_n,
                'rooms': rm_n,
                'nodes': len(rows),
                'status': 'good' if w_n >= 8 else 'warn',
            })

    def get_plan_detail(self, idx: int) -> dict[str, Any]:
        from shapely import wkt as shapely_wkt
        plan = self.plans[idx]
        lines = []
        blocks = []
        xs: list[float] = []
        ys: list[float] = []
        bid = 0

        def _add_ring_lines(ring_coords, cls_id: int, label_zh: str, is_sv: bool) -> list[list[float]]:
            pts = [[round(float(x) * 1000.0, 1), round(float(y) * 1000.0, 1)] for x, y in ring_coords]
            for px, py in pts:
                xs.append(px)
                ys.append(py)
            if len(pts) >= 2:
                lines.append({'c': pts, 'y': cls_id, 'r': -1, 'rz': label_zh, 'sv': is_sv})
            return pts[:-1] if len(pts) >= 4 and pts[0] == pts[-1] else pts

        for r in plan['rows']:
            st = self._subtypes[r] or ''
            et = self._etypes[r] or ''
            wkt_s = self._geoms[r]
            if not wkt_s:
                continue
            try:
                geom = shapely_wkt.loads(wkt_s)
            except Exception:
                continue
            if geom is None or geom.is_empty:
                continue
            polys = [geom] if geom.geom_type == 'Polygon' else (
                [g for g in getattr(geom, 'geoms', []) if g.geom_type == 'Polygon']
            )
            if not polys:
                continue

            zh = MSD_SUBTYPE_ZH.get(st, st or et)
            if st in ('WALL', 'COLUMN'):
                cls_id, sv, bkind = 0, True, 'wall_solid'
            elif st == 'WINDOW':
                cls_id, sv, bkind = 7, True, 'window_solid'
            elif st in ('DOOR', 'ENTRANCE_DOOR'):
                cls_id, sv, bkind = 3, False, ''
            elif st == 'SHAFT':
                cls_id, sv, bkind = 12, True, 'curtain_solid'
            elif st in ('STAIRCASE', 'ELEVATOR'):
                cls_id, sv, bkind = (9 if st == 'STAIRCASE' else 10), False, 'core_solid'
            elif et == 'area':
                cls_id, sv, bkind = 11, False, 'room_space'
            else:
                cls_id, sv, bkind = 11, False, ''

            for poly in polys:
                if poly.is_empty or poly.area <= 1e-6:
                    continue
                ext = _add_ring_lines(poly.exterior.coords, cls_id, zh, sv)
                holes = [_add_ring_lines(ring.coords, cls_id, zh, sv) for ring in poly.interiors]
                if len(ext) < 3 or not bkind:
                    continue
                bid += 1
                blocks.append({
                    'id': f'blk_{bid}',
                    'kind': bkind,
                    'label': zh,
                    'points': ext,
                    'holes': [h for h in holes if len(h) >= 3],
                    'thickness_mm': 200.0,
                    'length_mm': round(float(poly.length) * 500.0, 0),
                    'area_m2': round(float(poly.area), 2),
                    'wall_support': 1.0 if bkind == 'wall_solid' else 0.0,
                    'win_support': 1.0 if bkind == 'window_solid' else 0.0,
                })

        bbox = [min(xs), min(ys), max(xs), max(ys)] if xs else [0.0, 0.0, 10000.0, 10000.0]
        counts = {
            'wall_blocks': sum(1 for b in blocks if b['kind'] == 'wall_solid'),
            'curtain_blocks': sum(1 for b in blocks if b['kind'] == 'curtain_solid'),
            'window_blocks': sum(1 for b in blocks if b['kind'] == 'window_solid'),
            'core_blocks': sum(1 for b in blocks if b['kind'] == 'core_solid'),
            'room_blocks': sum(1 for b in blocks if b['kind'] == 'room_space'),
            'other_blocks': 0,
            'wall_closure_ratio': 1.0,
            'unclosed_wall_count': 0,
        }
        return {
            'scene_id': plan['scene_id'],
            'bbox': [round(v, 1) for v in bbox],
            'lines': lines,
            'entities': {
                'blocks': blocks,
                'unclosed_wall_lines': [],
                'stats': counts,
            },
        }



ROOM_LABEL_ZH = {
    'LIVING': '客厅', 'LIVINGROOM': '客厅', 'LIVING_ROOM': '客厅',
    'DINING': '餐厅', 'DINING_ROOM': '餐厅',
    'KITCHEN': '厨房',
    'BEDROOM': '卧室', 'MASTER_BEDROOM': '主卧', 'ROOM': '房间',
    'BATH': '卫生间', 'BATHROOM': '卫生间', 'TOILET': '卫生间',
    'BALCONY': '阳台', 'TERRACE': '露台',
    'CORRIDOR': '走廊', 'HALLWAY': '走廊',
    'FOYER': '玄关', 'ENTRY': '玄关', 'ENTRANCE': '玄关',
    'WIC': '衣帽间', 'CLOSET': '衣帽间',
    'STORAGE': '储藏室', 'STORE': '储藏室', 'UTILITY': '家政间',
    'LAUNDRY': '洗衣房', 'GARAGE': '车库', 'OTHER': '其他空间',
    'UNDEFINED': '未命名空间',
}


def _rect_poly_from_segment(a: tuple[float, float], b: tuple[float, float], thick: float) -> list[list[float]] | None:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    if L < 1.0:
        return None
    ht = max(thick * 0.5, 20.0)
    nx, ny = -dy / L * ht, dx / L * ht
    return [
        [round(a[0] + nx, 1), round(a[1] + ny, 1)],
        [round(b[0] + nx, 1), round(b[1] + ny, 1)],
        [round(b[0] - nx, 1), round(b[1] - ny, 1)],
        [round(a[0] - nx, 1), round(a[1] - ny, 1)],
    ]


class WallFirstJsonlLoader:
    """Lazy byte-offset indexed loader for ResPlan & CubiCasa5K (skv4) wall-first JSONL datasets."""

    def __init__(self, jsonl_path: Path, source_prefix: str = 'plan') -> None:
        self.jsonl_path = jsonl_path
        self.source_prefix = source_prefix
        self.plans: list[dict[str, Any]] = []
        self._offsets: list[int] = []

        with jsonl_path.open('rb') as f:
            idx = 0
            while True:
                off = f.tell()
                raw = f.readline()
                if not raw:
                    break
                if not raw.strip():
                    continue
                obj = json.loads(raw)
                gt = obj.get('gt') or {}
                walls = gt.get('walls') or []
                rooms = gt.get('rooms') or []
                win_n = 0
                door_n = 0
                for w in walls:
                    for op in w.get('openings') or []:
                        ot = (op.get('type') or '').lower()
                        if ot == 'window':
                            win_n += 1
                        elif ot == 'door':
                            door_n += 1
                wt = bool(obj.get('watertight', True))
                self._offsets.append(off)
                self.plans.append({
                    'idx': idx,
                    'scene_id': str(obj.get('id') or f'{source_prefix}_{idx}'),
                    'wall': len(walls),
                    'window': win_n,
                    'door': door_n,
                    'rooms': len(rooms),
                    'nodes': len(walls) + win_n + door_n + len(rooms),
                    'watertight': wt,
                    'status': 'good' if (wt and len(walls) >= 4) else 'warn',
                })
                idx += 1

    def get_plan_detail(self, idx: int) -> dict[str, Any]:
        with self.jsonl_path.open('rb') as f:
            f.seek(self._offsets[idx])
            obj = json.loads(f.readline())

        gt = obj.get('gt') or {}
        walls = gt.get('walls') or []
        rooms = gt.get('rooms') or []
        frame = float(obj.get('frame') or 1024.0)

        # Auto-scale so median wall thickness maps cleanly to ~180 mm real-world scale
        thicks = sorted(float(w.get('thickness') or 0) for w in walls if float(w.get('thickness') or 0) > 0.5)
        med_t = thicks[len(thicks) // 2] if thicks else 12.0
        scale = max(8.0, min(36.0, 180.0 / max(med_t, 2.0)))

        def _pt(p) -> tuple[float, float]:
            return (float(p[0]) * scale, (frame - float(p[1])) * scale)

        lines: list[dict[str, Any]] = []
        blocks: list[dict[str, Any]] = []
        xs: list[float] = []
        ys: list[float] = []
        bid = 0

        def _push_ring(pts: list[list[float]], cls_id: int, label_zh: str, is_sv: bool) -> None:
            for px, py in pts:
                xs.append(px)
                ys.append(py)
            if len(pts) >= 2:
                ring = pts + [pts[0]] if len(pts) >= 3 and pts[0] != pts[-1] else pts
                lines.append({'c': ring, 'y': cls_id, 'r': -1, 'rz': label_zh, 'sv': is_sv})

        # 1. Rooms first (background spaces)
        for rm in rooms:
            raw_poly = rm.get('polygon') or []
            if len(raw_poly) < 3:
                continue
            pts = [[round(_pt(p)[0], 1), round(_pt(p)[1], 1)] for p in raw_poly]
            raw_lbl = str(rm.get('label') or 'ROOM').upper()
            zh = ROOM_LABEL_ZH.get(raw_lbl, raw_lbl)
            _push_ring(pts, 11, zh, False)
            # Compute polygon area via shoelace
            area_mm2 = 0.0
            for k in range(len(pts)):
                x0, y0 = pts[k]
                x1, y1 = pts[(k + 1) % len(pts)]
                area_mm2 += x0 * y1 - x1 * y0
            area_m2 = abs(area_mm2) * 0.5 / 1e6
            bid += 1
            blocks.append({
                'id': f'blk_{bid}',
                'kind': 'room_space',
                'label': zh,
                'points': pts,
                'holes': [],
                'thickness_mm': 0.0,
                'length_mm': 0.0,
                'area_m2': round(area_m2, 2),
                'wall_support': 0.0,
                'win_support': 0.0,
            })

        # 2. Walls + Openings (split wall along centerline around windows & doors)
        for w in walls:
            a = _pt(w['start'])
            b = _pt(w['end'])
            dx, dy = b[0] - a[0], b[1] - a[1]
            L = math.hypot(dx, dy)
            if L < 5.0:
                continue
            ux, uy = dx / L, dy / L
            thick = max(60.0, min(500.0, float(w.get('thickness') or med_t) * scale))
            w_zh = '外墙' if w.get('type') == 'exterior' else '内墙'

            intervals: list[tuple[float, float, str]] = []
            for op in w.get('openings') or []:
                c = _pt(op['center'])
                ow = float(op.get('width') or 0) * scale
                if ow < 20.0:
                    continue
                t_c = (c[0] - a[0]) * ux + (c[1] - a[1]) * uy
                t0 = max(0.0, t_c - ow * 0.5)
                t1 = min(L, t_c + ow * 0.5)
                if t1 - t0 >= 20.0:
                    intervals.append((t0, t1, (op.get('type') or 'door').lower()))
            intervals.sort(key=lambda x: x[0])

            # Emit wall solid pieces between openings
            cur = 0.0
            for t0, t1, ot in intervals:
                if t0 - cur >= 20.0:
                    pa = (a[0] + ux * cur, a[1] + uy * cur)
                    pb = (a[0] + ux * t0, a[1] + uy * t0)
                    rect = _rect_poly_from_segment(pa, pb, thick)
                    if rect:
                        _push_ring(rect, 0, w_zh, True)
                        bid += 1
                        blocks.append({
                            'id': f'blk_{bid}',
                            'kind': 'wall_solid',
                            'label': w_zh,
                            'points': rect,
                            'holes': [],
                            'thickness_mm': round(thick, 0),
                            'length_mm': round(t0 - cur, 0),
                            'area_m2': round((t0 - cur) * thick / 1e6, 2),
                            'wall_support': 1.0,
                            'win_support': 0.0,
                        })
                # Emit opening
                oa = (a[0] + ux * t0, a[1] + uy * t0)
                ob = (a[0] + ux * t1, a[1] + uy * t1)
                if ot == 'window':
                    wrect = _rect_poly_from_segment(oa, ob, min(thick, 160.0))
                    if wrect:
                        _push_ring(wrect, 7, '窗', True)
                        bid += 1
                        blocks.append({
                            'id': f'blk_{bid}',
                            'kind': 'window_solid',
                            'label': '窗',
                            'points': wrect,
                            'holes': [],
                            'thickness_mm': round(min(thick, 160.0), 0),
                            'length_mm': round(t1 - t0, 0),
                            'area_m2': round((t1 - t0) * min(thick, 160.0) / 1e6, 2),
                            'wall_support': 0.0,
                            'win_support': 1.0,
                        })
                else:
                    dpts = [[round(oa[0], 1), round(oa[1], 1)], [round(ob[0], 1), round(ob[1], 1)]]
                    xs.extend([dpts[0][0], dpts[1][0]])
                    ys.extend([dpts[0][1], dpts[1][1]])
                    lines.append({'c': dpts, 'y': 3, 'r': -1, 'rz': '门', 'sv': False})
                cur = max(cur, t1)

            if L - cur >= 20.0:
                pa = (a[0] + ux * cur, a[1] + uy * cur)
                pb = (a[0] + ux * L, a[1] + uy * L)
                rect = _rect_poly_from_segment(pa, pb, thick)
                if rect:
                    _push_ring(rect, 0, w_zh, True)
                    bid += 1
                    blocks.append({
                        'id': f'blk_{bid}',
                        'kind': 'wall_solid',
                        'label': w_zh,
                        'points': rect,
                        'holes': [],
                        'thickness_mm': round(thick, 0),
                        'length_mm': round(L - cur, 0),
                        'area_m2': round((L - cur) * thick / 1e6, 2),
                        'wall_support': 1.0,
                        'win_support': 0.0,
                    })

        bbox = [min(xs), min(ys), max(xs), max(ys)] if xs else [0.0, 0.0, 10000.0, 10000.0]
        wt_ok = bool(obj.get('watertight', True))
        counts = {
            'wall_blocks': sum(1 for b in blocks if b['kind'] == 'wall_solid'),
            'curtain_blocks': 0,
            'window_blocks': sum(1 for b in blocks if b['kind'] == 'window_solid'),
            'core_blocks': 0,
            'room_blocks': sum(1 for b in blocks if b['kind'] == 'room_space'),
            'other_blocks': 0,
            'wall_closure_ratio': 1.0 if wt_ok else 0.85,
            'unclosed_wall_count': 0 if wt_ok else 1,
        }
        return {
            'scene_id': self.plans[idx]['scene_id'],
            'bbox': [round(v, 1) for v in bbox],
            'lines': lines,
            'entities': {
                'blocks': blocks,
                'unclosed_wall_lines': [],
                'stats': counts,
            },
        }


class AntPlanLoader:
    """Loader for AntPlan (505 architect-furnished SVG floor plans with 92 furniture classes)."""

    _STRUCT_FILL_MAP = {
        'rgb(40, 40, 40)': ('wall', 0, '墙体', True, 'wall_solid'),
        'rgb(35, 110, 220)': ('window', 7, '窗', True, 'window_solid'),
        'rgb(0, 180, 70)': ('door', 3, '门', False, ''),
        'rgb(140, 140, 140)': ('railing', 2, '护栏', False, 'curtain_solid'),
    }

    def __init__(self, antplan_dir: Path) -> None:
        self.antplan_dir = antplan_dir
        svg_dir = antplan_dir / 'svg'
        lbl_struct = antplan_dir / 'labels/structure'
        lbl_furn = antplan_dir / 'labels/furniture'
        lbl_rooms = antplan_dir / 'labels/rooms'

        def _sort_key(p: Path) -> tuple[int, str]:
            m = re.search(r'(\d+)', p.stem)
            return (int(m.group(1)) if m else 0, p.stem)

        svgs = sorted(svg_dir.glob('*.svg'), key=_sort_key)
        self.plans: list[dict[str, Any]] = []
        for idx, svg_p in enumerate(svgs):
            stem = svg_p.stem
            w_n = win_n = d_n = f_n = r_n = 0
            sp = lbl_struct / f'{stem}.txt'
            if sp.exists():
                for ln in sp.read_text(errors='ignore').splitlines():
                    parts = ln.split()
                    if not parts:
                        continue
                    c = int(parts[0])
                    if c == 0:
                        w_n += 1
                    elif c == 1:
                        d_n += 1
                    elif c == 2:
                        win_n += 1
            fp = lbl_furn / f'{stem}.txt'
            if fp.exists():
                f_n = sum(1 for ln in fp.read_text(errors='ignore').splitlines() if ln.strip())
            rp = lbl_rooms / f'{stem}.txt'
            if rp.exists():
                r_n = sum(1 for ln in rp.read_text(errors='ignore').splitlines() if ln.strip())
            self.plans.append({
                'idx': idx,
                'scene_id': f'antplan_{stem}',
                'svg_path': svg_p,
                'wall': w_n,
                'window': win_n,
                'door': d_n,
                'furn': f_n,
                'rooms': r_n,
                'nodes': w_n + win_n + d_n + f_n + r_n,
                'status': 'good' if w_n >= 4 else 'warn',
            })

    def get_plan_detail(self, idx: int) -> dict[str, Any]:
        import xml.etree.ElementTree as ET
        plan = self.plans[idx]
        root = ET.parse(plan['svg_path']).getroot()
        H = float(root.attrib.get('height') or 1500.0)

        # Estimate realistic mm scale (~5px per 25mm -> ~5.0 mm/px, calibrate from median wall width)
        wall_thicks: list[float] = []
        for g in root:
            if g.attrib.get('id') == 'structure':
                for el in g:
                    if el.tag.endswith('rect') and el.attrib.get('fill') == 'rgb(40, 40, 40)':
                        t = min(float(el.attrib.get('width', 0)), float(el.attrib.get('height', 0)))
                        if t > 2.0:
                            wall_thicks.append(t)
        wall_thicks.sort()
        med_t = wall_thicks[len(wall_thicks) // 2] if wall_thicks else 35.0
        scale = max(2.0, min(18.0, 200.0 / max(med_t, 5.0)))

        def _rect_pts(el) -> tuple[list[list[float]], float, float]:
            x = float(el.attrib.get('x', 0)) * scale
            y = float(el.attrib.get('y', 0)) * scale
            w = float(el.attrib.get('width', 0)) * scale
            h = float(el.attrib.get('height', 0)) * scale
            y0 = H * scale - (y + h)
            y1 = H * scale - y
            pts = [
                [round(x, 1), round(y0, 1)],
                [round(x + w, 1), round(y0, 1)],
                [round(x + w, 1), round(y1, 1)],
                [round(x, 1), round(y1, 1)],
            ]
            return pts, w, h

        lines: list[dict[str, Any]] = []
        blocks: list[dict[str, Any]] = []
        xs: list[float] = []
        ys: list[float] = []
        bid = 0

        def _push_ring(pts: list[list[float]], cls_id: int, label_zh: str, is_sv: bool) -> None:
            for px, py in pts:
                xs.append(px)
                ys.append(py)
            lines.append({'c': pts + [pts[0]], 'y': cls_id, 'r': -1, 'rz': label_zh, 'sv': is_sv})

        # Collect room label texts for matching onto room rects
        room_texts: list[tuple[float, float, str]] = []
        for g in root:
            if g.attrib.get('id') == 'room-labels':
                for el in g:
                    if el.tag.endswith('text') and (el.text or '').strip():
                        tx = float(el.attrib.get('x', 0)) * scale
                        ty = H * scale - float(el.attrib.get('y', 0)) * scale
                        room_texts.append((tx, ty, el.text.strip()))

        for g in root:
            gid = g.attrib.get('id', '')
            if gid == 'rooms':
                for el in g:
                    if not el.tag.endswith('rect'):
                        continue
                    pts, w, h = _rect_pts(el)
                    cx, cy = (pts[0][0] + pts[2][0]) * 0.5, (pts[0][1] + pts[2][1]) * 0.5
                    rname = '房间'
                    for tx, ty, txt in room_texts:
                        if pts[0][0] <= tx <= pts[2][0] and pts[0][1] <= ty <= pts[2][1]:
                            rname = ROOM_LABEL_ZH.get(txt.upper(), txt)
                            break
                    _push_ring(pts, 11, rname, False)
                    bid += 1
                    blocks.append({
                        'id': f'blk_{bid}',
                        'kind': 'room_space',
                        'label': rname,
                        'points': pts,
                        'holes': [],
                        'thickness_mm': 0.0,
                        'length_mm': round(max(w, h), 0),
                        'area_m2': round(w * h / 1e6, 2),
                        'wall_support': 0.0,
                        'win_support': 0.0,
                    })
            elif gid == 'furniture':
                # Pair each rect with optional text label inside <g id="furniture">
                f_texts: list[tuple[float, float, str]] = []
                f_rects: list[tuple[list[list[float]], float, float]] = []
                for el in g:
                    if el.tag.endswith('rect'):
                        f_rects.append(_rect_pts(el))
                    elif el.tag.endswith('text') and (el.text or '').strip():
                        tx = float(el.attrib.get('x', 0)) * scale
                        ty = H * scale - float(el.attrib.get('y', 0)) * scale
                        f_texts.append((tx, ty, el.text.strip()))
                for pts, w, h in f_rects:
                    fname = '家具'
                    for tx, ty, txt in f_texts:
                        if pts[0][0] <= tx <= pts[2][0] and pts[0][1] <= ty <= pts[2][1]:
                            fname = txt
                            break
                    _push_ring(pts, 11, f'家具:{fname}', False)
                    bid += 1
                    blocks.append({
                        'id': f'blk_{bid}',
                        'kind': 'other_solid',
                        'label': fname,
                        'points': pts,
                        'holes': [],
                        'thickness_mm': round(min(w, h), 0),
                        'length_mm': round(max(w, h), 0),
                        'area_m2': round(w * h / 1e6, 2),
                        'wall_support': 0.0,
                        'win_support': 0.0,
                    })
            elif gid == 'structure':
                for el in g:
                    if not el.tag.endswith('rect'):
                        continue
                    fill = el.attrib.get('fill', '')
                    info = self._STRUCT_FILL_MAP.get(fill)
                    if info is None:
                        continue  # skip linkage_point markers
                    _, cls_id, zh, is_sv, bkind = info
                    pts, w, h = _rect_pts(el)
                    _push_ring(pts, cls_id, zh, is_sv)
                    if bkind:
                        bid += 1
                        blocks.append({
                            'id': f'blk_{bid}',
                            'kind': bkind,
                            'label': zh,
                            'points': pts,
                            'holes': [],
                            'thickness_mm': round(min(w, h), 0),
                            'length_mm': round(max(w, h), 0),
                            'area_m2': round(w * h / 1e6, 2),
                            'wall_support': 1.0 if bkind == 'wall_solid' else 0.0,
                            'win_support': 1.0 if bkind == 'window_solid' else 0.0,
                        })

        bbox = [min(xs), min(ys), max(xs), max(ys)] if xs else [0.0, 0.0, 10000.0, 10000.0]
        counts = {
            'wall_blocks': sum(1 for b in blocks if b['kind'] == 'wall_solid'),
            'curtain_blocks': sum(1 for b in blocks if b['kind'] == 'curtain_solid'),
            'window_blocks': sum(1 for b in blocks if b['kind'] == 'window_solid'),
            'core_blocks': 0,
            'room_blocks': sum(1 for b in blocks if b['kind'] == 'room_space'),
            'other_blocks': sum(1 for b in blocks if b['kind'] == 'other_solid'),
            'wall_closure_ratio': 1.0,
            'unclosed_wall_count': 0,
        }
        return {
            'scene_id': plan['scene_id'],
            'bbox': [round(v, 1) for v in bbox],
            'lines': lines,
            'entities': {
                'blocks': blocks,
                'unclosed_wall_lines': [],
                'stats': counts,
            },
        }


# ---------------------------------------------------------------------------
# Alibaba 3D-FRONT (6,813 Chinese residential JSON scenes, streamed from ZIP)
# ---------------------------------------------------------------------------
THREEDFRONT_ROOM_ZH = {
    'LivingDiningRoom': ('客餐厅', '#f59e0b'),
    'LivingRoom': ('客厅', '#f59e0b'),
    'DiningRoom': ('餐厅', '#fb923c'),
    'MasterBedroom': ('主卧', '#3b82f6'),
    'SecondBedroom': ('次卧', '#60a5fa'),
    'Bedroom': ('卧室', '#60a5fa'),
    'KidsRoom': ('儿童房', '#a78bfa'),
    'ElderlyRoom': ('老人房', '#818cf8'),
    'GuestRoom': ('客房', '#60a5fa'),
    'Library': ('书房', '#10b981'),
    'Study': ('书房', '#10b981'),
    'Kitchen': ('厨房', '#ef4444'),
    'Bathroom': ('卫生间', '#06b6d4'),
    'MasterBathroom': ('主卫', '#0891b2'),
    'SecondBathroom': ('客卫', '#22d3ee'),
    'Balcony': ('阳台', '#22c55e'),
    'Aisle': ('过道', '#94a3b8'),
    'Corridor': ('走廊', '#94a3b8'),
    'Hallway': ('玄关', '#d97706'),
    'CloakRoom': ('衣帽间', '#ec4899'),
    'StorageRoom': ('储藏间', '#a855f7'),
    'LaundryRoom': ('洗衣房', '#14b8a6'),
    'EquipmentRoom': ('设备间', '#64748b'),
    'NannyRoom': ('保姆房', '#8b5cf6'),
    'Terrace': ('露台', '#4ade80'),
    'Courtyard': ('庭院', '#4ade80'),
    'OtherRoom': ('其他空间', '#64748b'),
}

_TDF_FURN_RULES = [
    ('king-size bed', '双人床', False),
    ('queen-size bed', '双人床', False),
    ('bunk bed', '上下床', False),
    ('kids bed', '儿童床', False),
    ('single bed', '单人床', False),
    ('bed', '床', False),
    ('loveseat', '双人沙发', False),
    ('l-shaped sofa', 'L型沙发', False),
    ('lazy sofa', '懒人沙发', False),
    ('chaise', '贵妃椅', False),
    ('sofa', '沙发', False),
    ('armchair', '单人沙发', False),
    ('lounge chair', '休闲椅', False),
    ('dining chair', '餐椅', False),
    ('office chair', '办公椅', False),
    ('barstool', '吧椅', False),
    ('stool', '凳子', False),
    ('chair', '椅子', False),
    ('nightstand', '床头柜', False),
    ('night table', '床头柜', False),
    ('coffee table', '茶几', False),
    ('tea table', '茶几', False),
    ('dining table', '餐桌', False),
    ('corner/side table', '边几', False),
    ('side table', '边几', False),
    ('dressing table', '梳妆台', False),
    ('desk', '书桌', False),
    ('table', '桌子', False),
    ('wardrobe', '衣柜', False),
    ('tv stand', '电视柜', False),
    ('shoe cabinet', '鞋柜', False),
    ('wine cabinet', '酒柜', False),
    ('kitchen cabinet', '橱柜', False),
    ('bathroom cabinet', '浴室柜', False),
    ('sideboard', '餐边柜', False),
    ('bookcase', '书柜', False),
    ('shelf', '置物架', False),
    ('cabinet', '柜体', False),
    ('toilet', '马桶', False),
    ('bathtub', '浴缸', False),
    ('shower', '淋浴房', False),
    ('basin', '洗手台', False),
    ('sink', '水槽', False),
    ('refrigerator', '冰箱', False),
    ('fridge', '冰箱', False),
    ('washing machine', '洗衣机', False),
    ('washer', '洗衣机', False),
    ('stove', '燃气灶', False),
    ('range hood', '油烟机', False),
    ('tv', '电视', False),
    ('air conditioner', '空调', False),
    ('curtain', '窗帘', True),
    ('pendant', '吊灯', True),
    ('chandelier', '吊灯', True),
    ('ceiling light', '吸顶灯', True),
    ('floor lamp', '落地灯', True),
    ('wall lamp', '壁灯', True),
    ('lighting', '灯具', True),
    ('lamp', '灯具', True),
    ('plant', '绿植', True),
    ('rug', '地毯', True),
    ('carpet', '地毯', True),
    ('art', '挂画', True),
    ('picture', '挂画', True),
    ('mirror', '镜子', True),
    ('pillow', '抱枕', True),
    ('accessory', '摆件', True),
    ('decor', '装饰', True),
]


def _translate_3dfront_furn(title: str, category: str) -> tuple[str, str, bool]:
    raw = (title or category or 'unknown').strip()
    low = raw.lower()
    for kw, zh, is_decor in _TDF_FURN_RULES:
        if kw in low:
            cls_key = kw.replace(' ', '_')
            return cls_key, zh, is_decor
    short = raw.split('/')[-1].strip() if '/' in raw else raw
    if short.lower() in ('unknown', 'others', ''):
        return 'other_furn', '家具/定制件', True
    return short.lower().replace(' ', '_'), short, False


def _quat_rot_xz(x: float, z: float, q: list[float]) -> tuple[float, float]:
    qx, qy, qz, qw = q[0], q[1], q[2], q[3]
    tx = 2.0 * (qy * z)
    ty = 2.0 * (qz * x - qx * z)
    tz = 2.0 * (-qy * x)
    rx = x + qw * tx + (qy * tz - qz * ty)
    rz = z + qw * tz + (qx * ty - qy * tx)
    return rx, rz


def _mesh_horiz_segs_mm(m: dict[str, Any], min_len_m: float = 0.08) -> list[tuple[list[float], list[float], float]]:
    """Project horizontal edges of a vertical architectural mesh onto 2D mm (x*1000, -z*1000)."""
    xyz = m.get('xyz') or []
    faces = m.get('faces') or []
    if not xyz or not faces:
        return []
    n_pts = len(xyz) // 3
    ys = xyz[1::3]
    h_mm = round((max(ys) - min(ys)) * 1000.0, 0) if ys else 2800.0
    min_l2 = min_len_m * min_len_m
    seen: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    out: list[tuple[list[float], list[float], float]] = []
    for i in range(0, len(faces) - 2, 3):
        ia, ib, ic = faces[i], faces[i + 1], faces[i + 2]
        if ia >= n_pts or ib >= n_pts or ic >= n_pts:
            continue
        p = [
            (xyz[ia * 3], xyz[ia * 3 + 1], xyz[ia * 3 + 2]),
            (xyz[ib * 3], xyz[ib * 3 + 1], xyz[ib * 3 + 2]),
            (xyz[ic * 3], xyz[ic * 3 + 1], xyz[ic * 3 + 2]),
        ]
        for u, v in ((0, 1), (1, 2), (2, 0)):
            if abs(p[u][1] - p[v][1]) > 0.06:
                continue
            dx = p[u][0] - p[v][0]
            dz = p[u][2] - p[v][2]
            if dx * dx + dz * dz < min_l2:
                continue
            a = (int(round(p[u][0] * 1000.0)), int(round(-p[u][2] * 1000.0)))
            b = (int(round(p[v][0] * 1000.0)), int(round(-p[v][2] * 1000.0)))
            if a == b:
                continue
            key = (a, b) if a < b else (b, a)
            if key not in seen:
                seen.add(key)
                out.append(([float(a[0]), float(a[1])], [float(b[0]), float(b[1])], h_mm))
    return out


class ThreeDFrontZipLoader:
    """Zero-unpack streaming loader for Alibaba 3D-FRONT.zip (6,813 Chinese apartments)."""

    def __init__(self, zip_path: Path) -> None:
        self.zip_path = zip_path
        self._lock = threading.Lock()
        self._zf = zipfile.ZipFile(zip_path, 'r')
        names = sorted(n for n in self._zf.namelist() if n.endswith('.json') and not Path(n).name.startswith('.'))
        self.entries: list[dict[str, Any]] = []
        for idx, name in enumerate(names):
            stem = Path(name).stem
            self.entries.append({
                'idx': idx,
                'name': name,
                'scene_id': stem[:12],
                'full_id': stem,
            })

    def get_layout(self, idx: int) -> dict[str, Any]:
        from shapely.geometry import Polygon
        from shapely.ops import unary_union

        entry = self.entries[idx]
        with self._lock:
            raw = self._zf.read(entry['name'])
        d = json.loads(raw)

        meshes = {m['uid']: m for m in (d.get('mesh') or []) if 'uid' in m}
        furns = {f['uid']: f for f in (d.get('furniture') or []) if 'uid' in f}
        scene_rooms = (d.get('scene') or {}).get('room') or []

        rooms_out: list[dict[str, Any]] = []
        walls_out: list[dict[str, Any]] = []
        doors_out: list[dict[str, Any]] = []
        windows_out: list[dict[str, Any]] = []
        furn_out: list[dict[str, Any]] = []

        xs: list[float] = []
        ys: list[float] = []

        # 1. Rooms (union exact Floor mesh triangles in mm)
        for ri, r in enumerate(scene_rooms):
            rtype = r.get('type') or 'OtherRoom'
            zh, col = THREEDFRONT_ROOM_ZH.get(rtype, (rtype, '#64748b'))
            polys = []
            for ch in r.get('children') or []:
                ref = ch.get('ref')
                m = meshes.get(ref)
                if m is None or m.get('type') != 'Floor':
                    continue
                xyz = m.get('xyz') or []
                faces = m.get('faces') or []
                n_pts = len(xyz) // 3
                for i in range(0, len(faces) - 2, 3):
                    ia, ib, ic = faces[i], faces[i + 1], faces[i + 2]
                    if ia >= n_pts or ib >= n_pts or ic >= n_pts:
                        continue
                    tri = [
                        (xyz[ia * 3] * 1000.0, -xyz[ia * 3 + 2] * 1000.0),
                        (xyz[ib * 3] * 1000.0, -xyz[ib * 3 + 2] * 1000.0),
                        (xyz[ic * 3] * 1000.0, -xyz[ic * 3 + 2] * 1000.0),
                    ]
                    try:
                        p = Polygon(tri)
                        if not p.is_valid:
                            p = p.buffer(0)
                        if p.area > 100.0:
                            polys.append(p)
                    except Exception:
                        pass
            if not polys:
                continue
            merged = unary_union(polys).buffer(0)
            geoms = list(merged.geoms) if hasattr(merged, 'geoms') else [merged]
            for gi, g in enumerate(geoms):
                if g.geom_type != 'Polygon' or g.area < 2e5:  # < 0.2 m^2
                    continue
                g_simp = g.simplify(10.0, preserve_topology=True)
                if g_simp.geom_type != 'Polygon' or g_simp.is_empty:
                    g_simp = g
                ext = [[round(px, 1), round(py, 1)] for px, py in list(g_simp.exterior.coords)[:-1]]
                if len(ext) < 3:
                    continue
                holes = [
                    [[round(px, 1), round(py, 1)] for px, py in list(ring.coords)[:-1]]
                    for ring in g_simp.interiors
                    if len(ring.coords) >= 4
                ]
                for px, py in ext:
                    xs.append(px)
                    ys.append(py)
                rp = g_simp.representative_point()
                rooms_out.append({
                    'id': f'room_{ri}_{gi}',
                    'type': rtype,
                    'zh': zh,
                    'color': col,
                    'area_m2': round(g.area / 1e6, 2),
                    'label_pos': [round(rp.x, 1), round(rp.y, 1)],
                    'points': ext,
                    'holes': holes,
                })

        # Compute structural bounding box to filter stray far-outside furniture artifacts
        struct_bbox = (min(xs) - 1500.0, min(ys) - 1500.0, max(xs) + 1500.0, max(ys) + 1500.0) if xs else None

        # 2. Architectural meshes: WallOuter, WallInner, Window, BayWindow, Door, Hole
        wid = did = win_id = 0
        for m in d.get('mesh') or []:
            mt = m.get('type') or ''
            if mt in ('WallOuter', 'WallInner'):
                for a, b, h_mm in _mesh_horiz_segs_mm(m, min_len_m=0.06):
                    wid += 1
                    xs.extend([a[0], b[0]])
                    ys.extend([a[1], b[1]])
                    walls_out.append({
                        'id': f'wall_{wid}',
                        'a': a,
                        'b': b,
                        'height_mm': h_mm,
                        'thickness_mm': 0.0,
                        'length_mm': round(math.hypot(b[0] - a[0], b[1] - a[1]), 0),
                        'is_outer': mt == 'WallOuter',
                    })
            elif mt in ('Window', 'BayWindow'):
                for a, b, h_mm in _mesh_horiz_segs_mm(m, min_len_m=0.12):
                    win_id += 1
                    xs.extend([a[0], b[0]])
                    ys.extend([a[1], b[1]])
                    windows_out.append({
                        'id': f'win_{win_id}',
                        'kind': 'bay_window' if mt == 'BayWindow' else 'window',
                        'wall_id': '飘窗' if mt == 'BayWindow' else '外窗',
                        'a': a,
                        'b': b,
                        'width_mm': round(math.hypot(b[0] - a[0], b[1] - a[1]), 0),
                        'height_mm': h_mm,
                    })
            elif mt in ('Door', 'Hole'):
                for a, b, h_mm in _mesh_horiz_segs_mm(m, min_len_m=0.25):
                    did += 1
                    xs.extend([a[0], b[0]])
                    ys.extend([a[1], b[1]])
                    doors_out.append({
                        'id': f'door_{did}',
                        'kind': 'door',
                        'wall_id': '门洞' if mt == 'Hole' else '门',
                        'a': a,
                        'b': b,
                        'width_mm': round(math.hypot(b[0] - a[0], b[1] - a[1]), 0),
                        'height_mm': h_mm,
                    })

        # 3. Furniture (and furniture-stored doors/windows)
        fid = 0
        for r in scene_rooms:
            for ch in r.get('children') or []:
                ref = ch.get('ref')
                f = furns.get(ref)
                if f is None:
                    continue
                sz = f.get('size')
                if not sz and f.get('bbox'):
                    bb = f['bbox']
                    sz = bb[0] if isinstance(bb, list) and bb and isinstance(bb[0], list) else bb
                if not isinstance(sz, list) or len(sz) < 3:
                    continue
                pos = ch.get('pos') or [0.0, 0.0, 0.0]
                rot = ch.get('rot') or [0.0, 0.0, 0.0, 1.0]
                scale = ch.get('scale') or [1.0, 1.0, 1.0]
                if len(pos) < 3 or len(rot) < 4 or len(scale) < 3:
                    continue
                w_m = abs(float(sz[0]) * float(scale[0]))
                h_m = abs(float(sz[1]) * float(scale[1]))
                d_m = abs(float(sz[2]) * float(scale[2]))
                if w_m < 0.08 or d_m < 0.08 or w_m > 6.5 or d_m > 6.5:
                    continue

                cx_mm = float(pos[0]) * 1000.0
                cy_mm = -float(pos[2]) * 1000.0
                if struct_bbox is not None:
                    if not (struct_bbox[0] <= cx_mm <= struct_bbox[2] and struct_bbox[1] <= cy_mm <= struct_bbox[3]):
                        continue

                title = (f.get('title') or '').strip()
                cat = (f.get('category') or '').strip()
                low = f'{title} {cat}'.lower()

                # Furniture doors / windows -> add as opening segments along major axis
                if 'door' in low and 'cabinet' not in low and 'cbnt' not in low:
                    hw, hd = w_m * 0.5, d_m * 0.5
                    if hw >= hd:
                        p0 = _quat_rot_xz(-hw, 0.0, rot)
                        p1 = _quat_rot_xz(hw, 0.0, rot)
                        span = w_m
                    else:
                        p0 = _quat_rot_xz(0.0, -hd, rot)
                        p1 = _quat_rot_xz(0.0, hd, rot)
                        span = d_m
                    did += 1
                    doors_out.append({
                        'id': f'door_{did}',
                        'kind': 'door',
                        'wall_id': title or '门',
                        'a': [round((pos[0] + p0[0]) * 1000.0, 1), round(-(pos[2] + p0[1]) * 1000.0, 1)],
                        'b': [round((pos[0] + p1[0]) * 1000.0, 1), round(-(pos[2] + p1[1]) * 1000.0, 1)],
                        'width_mm': round(span * 1000.0, 0),
                        'height_mm': round(h_m * 1000.0, 0),
                    })
                    continue

                if 'window' in low:
                    hw, hd = w_m * 0.5, d_m * 0.5
                    if hw >= hd:
                        p0 = _quat_rot_xz(-hw, 0.0, rot)
                        p1 = _quat_rot_xz(hw, 0.0, rot)
                        span = w_m
                    else:
                        p0 = _quat_rot_xz(0.0, -hd, rot)
                        p1 = _quat_rot_xz(0.0, hd, rot)
                        span = d_m
                    win_id += 1
                    windows_out.append({
                        'id': f'win_{win_id}',
                        'kind': 'window',
                        'wall_id': title or '窗',
                        'a': [round((pos[0] + p0[0]) * 1000.0, 1), round(-(pos[2] + p0[1]) * 1000.0, 1)],
                        'b': [round((pos[0] + p1[0]) * 1000.0, 1), round(-(pos[2] + p1[1]) * 1000.0, 1)],
                        'width_mm': round(span * 1000.0, 0),
                        'height_mm': round(h_m * 1000.0, 0),
                    })
                    continue

                cls_key, zh, is_decor = _translate_3dfront_furn(title, cat)
                if pos[1] > 1.75:
                    is_decor = True  # ceiling / high wall mounted

                hw, hd = w_m * 0.5, d_m * 0.5
                corners = []
                for lx, lz in ((-hw, -hd), (hw, -hd), (hw, hd), (-hw, hd)):
                    rx, rz = _quat_rot_xz(lx, lz, rot)
                    corners.append([round((pos[0] + rx) * 1000.0, 1), round(-(pos[2] + rz) * 1000.0, 1)])
                fx, fz = _quat_rot_xz(0.0, hd * 0.75, rot)
                front = [round((pos[0] + fx) * 1000.0, 1), round(-(pos[2] + fz) * 1000.0, 1)]
                ang = math.degrees(math.atan2(-fz, fx))

                fid += 1
                furn_out.append({
                    'id': f'furn_{fid}',
                    'cls': cls_key,
                    'zh': zh,
                    'is_decor': is_decor,
                    'center': [round(cx_mm, 1), round(cy_mm, 1)],
                    'front': front,
                    'points': corners,
                    'w_mm': round(w_m * 1000.0, 0),
                    'd_mm': round(d_m * 1000.0, 0),
                    'h_mm': round(h_m * 1000.0, 0),
                    'z_mm': round(float(pos[1]) * 1000.0, 0),
                    'angle_deg': round(ang, 1),
                })

        bbox = [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)] if xs else [0, 0, 10000, 10000]
        return {
            'scene_id': entry['scene_id'],
            'bbox': bbox,
            'rooms': rooms_out,
            'walls': walls_out,
            'doors': doors_out,
            'windows': windows_out,
            'furniture': furn_out,
        }


# ---------------------------------------------------------------------------
# RPLAN-CN (54,648 lossless Chinese apartment semantic maps, Clementine v03)
# ---------------------------------------------------------------------------
_RPLAN_CN_PALETTE = [
    ((250, 224, 176), '客厅/餐厅'),
    ((105, 183, 206), '卧室'),
    ((198, 88, 64), '厨房'),
    ((191, 255, 191), '卫生间'),
    ((244, 206, 75), '阳台/储藏'),
]


class RplanCnZipLoader:
    """Zero-unpack streaming loader for RPLAN-CN processed_dataset.zip (54,648 plans)."""

    def __init__(self, zip_path: Path) -> None:
        self.zip_path = zip_path
        self._lock = threading.Lock()
        self._zf = zipfile.ZipFile(zip_path, 'r')

        def _num_key(n: str) -> tuple[int, str]:
            stem = Path(n).stem
            return (int(stem), n) if stem.isdigit() else (10**9, n)

        names = sorted((n for n in self._zf.namelist() if n.endswith('.png')), key=_num_key)
        self.entries: list[dict[str, Any]] = [
            {'idx': i, 'id': Path(n).stem, 'name': n}
            for i, n in enumerate(names)
        ]

    def get_pair_b64(self, idx: int) -> dict[str, Any]:
        import numpy as np
        from PIL import Image, ImageDraw

        e = self.entries[idx]
        with self._lock:
            raw_bytes = self._zf.read(e['name'])
        img = Image.open(io.BytesIO(raw_bytes)).convert('RGB')
        arr = np.array(img)

        # Build crisp 512x512 upscaled view with room breakdown stats
        from PIL import ImageFont
        up = img.resize((512, 512), Image.Resampling.NEAREST)
        draw = ImageDraw.Draw(up)
        font = None
        for fp in (
            '/System/Library/Fonts/PingFang.ttc',
            '/System/Library/Fonts/Hiragino Sans GB.ttc',
            '/System/Library/Fonts/STHeiti Medium.ttc',
        ):
            if Path(fp).exists():
                try:
                    font = ImageFont.truetype(fp, 13)
                    break
                except Exception:
                    pass
        summary_parts = []
        for rgb, zh in _RPLAN_CN_PALETTE:
            mask = (arr[:, :, 0] == rgb[0]) & (arr[:, :, 1] == rgb[1]) & (arr[:, :, 2] == rgb[2])
            px_cnt = int(mask.sum())
            if px_cnt < 30:
                continue
            ys_m, xs_m = np.where(mask)
            cx = int(xs_m.mean() * 2)
            cy = int(ys_m.mean() * 2)
            summary_parts.append(f'{zh}({px_cnt}px)')
            tag = zh.split('/')[0]
            draw.rectangle([cx - 24, cy - 10, cx + 24, cy + 10], fill=(18, 24, 34))
            draw.text((cx - 18, cy - 8), tag, fill=(245, 250, 255), font=font)

        buf = io.BytesIO()
        up.save(buf, format='PNG')
        raw_b64 = base64.b64encode(raw_bytes).decode('ascii')
        ann_b64 = base64.b64encode(buf.getvalue()).decode('ascii')
        return {
            'idx': idx,
            'id': f'rplan_cn_{e["id"]}',
            'text': '中国住宅无损语义图（已用于 Clementine v03 训练）：' + (' · '.join(summary_parts) or '纯墙体'),
            'condDataUrl': f'data:image/png;base64,{raw_b64}',
            'imageDataUrl': f'data:image/png;base64,{ann_b64}',
        }
