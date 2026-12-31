"""Fast (<0.2s) Pillow offline visualizer for Chinotto MEP plans (floor + DB zoom + ceiling plenum)."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from PIL import Image, ImageDraw

BENCH_DIR = Path(__file__).resolve().parent
WORKBENCH_DIR = BENCH_DIR.parent.parent
CASES_DIR = BENCH_DIR / 'cases'
OUT_DIR = BENCH_DIR / 'out'

if str(WORKBENCH_DIR) not in sys.path:
    sys.path.insert(0, str(WORKBENCH_DIR))

from chinotto import solve_case  # noqa: E402

COLORS = {
    'power': (255, 173, 77),
    'power_peel': (255, 115, 70),
    'data': (183, 139, 250),
    'cold': (56, 189, 248),
    'hot': (251, 113, 133),
    'drain': (52, 211, 153),
    'lighting': (253, 224, 71),
}


def draw_view(
    scene: dict,
    out_path: Path,
    bbox: tuple[float, float, float, float],
    *,
    width: int = 1200,
    systems: set[str] | None = None,
    floor_only: bool = True,
    ceiling_only: bool = False,
    title: str = '',
) -> None:
    x0, y0, x1, y1 = bbox
    pad = 0.25
    x0 -= pad; y0 -= pad; x1 += pad; y1 += pad
    span_x = max(0.5, x1 - x0)
    span_y = max(0.5, y1 - y0)
    scale = width / span_x
    height = max(400, min(1400, int(span_y * scale)))
    scale = min(width / span_x, height / span_y)

    def to_px(x: float, y: float) -> tuple[int, int]:
        return (int((x - x0) * scale), int(height - (y - y0) * scale))

    img = Image.new('RGB', (width, height), (16, 28, 45))
    dr = ImageDraw.Draw(img)

    for rm in scene.get('rooms') or []:
        poly = rm.get('poly') or []
        if len(poly) >= 3:
            pts = [to_px(p[0], p[1]) for p in poly]
            dr.polygon(pts, fill=(28, 44, 66), outline=(72, 102, 136))

    for w in scene.get('walls') or []:
        poly = w.get('poly') if isinstance(w, dict) else (w if isinstance(w, list) else [])
        if len(poly) >= 3 and isinstance(poly[0], (list, tuple)):
            pts = [to_px(p[0], p[1]) for p in poly]
            dr.polygon(pts, fill=(96, 126, 158), outline=(140, 174, 210))

    for eq in scene.get('equipment') or []:
        p = eq.get('p')
        sz = eq.get('size') or [0.3, 0.14, 0.3]
        if not p:
            continue
        a = to_px(p[0] - sz[0] * 0.5, p[1] - sz[1] * 0.5)
        b = to_px(p[0] + sz[0] * 0.5, p[1] + sz[1] * 0.5)
        col = (245, 158, 11) if eq['id'] == 'DB-01' else ((168, 85, 247) if eq['id'] == 'DB-02' else (56, 189, 248))
        dr.rectangle([min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])], fill=col, outline=(255, 255, 255), width=2)
        dr.text((min(a[0], b[0]) + 3, min(a[1], b[1]) - 14), eq['id'], fill=(255, 255, 255))

    pipes = list(scene.get('pipes') or [])
    pipes.sort(key=lambda p: min((q[2] for q in (p.get('points') or [])), default=0.0))
    for pp in pipes:
        sys_k = pp.get('system') or 'power'
        if systems and sys_k not in systems:
            continue
        pts = pp.get('points') or []
        if len(pts) < 2:
            continue
        min_z = min(q[2] for q in pts)
        if floor_only and min_z > 0.5:
            continue
        if ceiling_only and max(q[2] for q in pts) < 2.3:
            continue
        col = COLORS.get(sys_k, (200, 200, 200))
        if sys_k == 'power' and min_z < -0.04:
            col = COLORS['power_peel']
        w_px = max(2, int((pp.get('outer_mm') or 20) / 1000.0 * scale))
        for a, b in zip(pts, pts[1:]):
            if floor_only and max(a[2], b[2]) > 0.45:
                continue
            if ceiling_only and min(a[2], b[2]) < 2.3:
                continue
            pa, pb = to_px(a[0], a[1]), to_px(b[0], b[1])
            dr.line([pa, pb], fill=col, width=w_px)

    for cl in scene.get('_clashes') or []:
        p = cl.get('p')
        if not p:
            continue
        if floor_only and p[2] > 0.5:
            continue
        if ceiling_only and p[2] < 2.3:
            continue
        cx, cy = to_px(p[0], p[1])
        dr.ellipse([cx - 8, cy - 8, cx + 8, cy + 8], outline=(255, 60, 90), width=3)

    if title:
        dr.text((12, 10), title, fill=(230, 240, 255))
    img.save(out_path)


def main() -> None:
    tags = sys.argv[1:] or ['test', 'apt112']
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for tag in tags:
        case_path = CASES_DIR / f'case_{tag}.json'
        case_data = json.loads(case_path.read_text(encoding='utf-8'))
        t0 = time.perf_counter()
        res = solve_case(case_data)
        dt = (time.perf_counter() - t0) * 1000
        scene = res['scene']
        rep = res['report']
        scene['_clashes'] = rep.get('clashes') or []

        xs, ys = [], []
        for rm in scene.get('rooms') or []:
            for p in rm.get('poly') or []:
                xs.append(p[0]); ys.append(p[1])
        full_bbox = (min(xs), min(ys), max(xs), max(ys))

        eqs = {e['id']: e for e in scene.get('equipment') or []}
        db1 = eqs.get('DB-01', {}).get('p') or [1.5, 3.0]
        db2 = eqs.get('DB-02', {}).get('p') or db1
        zx0 = min(db1[0], db2[0]) - 1.2
        zx1 = max(db1[0], db2[0]) + 1.8
        zy0 = min(db1[1], db2[1]) - 0.8
        zy1 = max(db1[1], db2[1]) + 2.2

        total_m = sum(float(q.get('centerline_m') or 0) for q in (rep.get('quantities') or []))
        summary = f"{res['engine']} | {dt:.0f}ms | clashes={len(rep['clashes'])} space={len(rep['space_issues'])} unrouted={len(rep['unrouted'])} total={total_m:.1f}m"
        print(f'[{tag}] {summary}')
        draw_view(scene, OUT_DIR / f'{tag}_full.png', full_bbox, width=1100, floor_only=True, title=f'FULL FLOOR | {summary}')
        draw_view(scene, OUT_DIR / f'{tag}_db_zoom.png', (zx0, zy0, zx1, zy1), width=1100, floor_only=True, title=f'DB-01/DB-02 ZOOM | {summary}')
        draw_view(scene, OUT_DIR / f'{tag}_ceiling.png', full_bbox, width=1400, floor_only=False, ceiling_only=True, title=f'CEILING PLENUM (z>=2.3m) | {summary}')


if __name__ == '__main__':
    main()
