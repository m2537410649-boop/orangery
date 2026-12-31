"""把一張圖的一塊畫成 PNG（檢查用，不是出圖）。layers: {圖層名或 '*': 顏色}；extra: [(segs, 顏色, 線寬)]"""
from PIL import Image, ImageDraw


def png(path, ents, win, px=1400, style=None, extra=(), labels=()):
    x0, y0, x1, y1 = win; s = px / max(x1 - x0, y1 - y0)
    W, H = int((x1 - x0) * s) + 1, int((y1 - y0) * s) + 1
    im = Image.new('RGB', (W, H), 'white'); d = ImageDraw.Draw(im)
    P = lambda p: ((p[0] - x0) * s, (y1 - p[1]) * s)
    for e in ents:
        c = style(e) if style else (150, 150, 150)
        if not c: continue
        for a, b in e.segs: d.line([P(a), P(b)], fill=c, width=1)
        for cx, cy, r in e.circles: d.ellipse([P((cx - r, cy + r)), P((cx + r, cy - r))], outline=c)
    for segs, c, w in extra:
        for a, b in segs: d.line([P(a), P(b)], fill=c, width=w)
    for t, p, c in labels: d.text(P(p), t, fill=c)
    im.save(path); return path
