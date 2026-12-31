"""Tidying of right-angled routes."""
from __future__ import annotations

import math


def clean_ortho_2d(pts: list[tuple[float, float]], eps: float = 1e-3) -> list[tuple[float, float]]:
    """Fixed-point 2D cleanup removing duplicates, collinear midpoints, and 180° backtracking spikes."""
    cur = [(round(float(p[0]), 4), round(float(p[1]), 4)) for p in pts]
    for _ in range(6):
        dedup: list[tuple[float, float]] = []
        for p in cur:
            if not dedup or math.hypot(p[0] - dedup[-1][0], p[1] - dedup[-1][1]) > eps:
                dedup.append(p)
        if len(dedup) <= 2:
            return dedup
        nxt = [dedup[0]]
        changed = len(dedup) != len(cur)
        for i in range(1, len(dedup) - 1):
            ax, ay = nxt[-1]
            bx, by = dedup[i]
            cx, cy = dedup[i + 1]
            v1x, v1y = bx - ax, by - ay
            v2x, v2y = cx - bx, cy - by
            l1 = math.hypot(v1x, v1y)
            l2 = math.hypot(v2x, v2y)
            if l1 <= eps or l2 <= eps:
                changed = True
                continue
            dot = (v1x * v2x + v1y * v2y) / (l1 * l2)
            if dot > 0.999 or dot < -0.95:
                changed = True
                continue
            nxt.append((bx, by))
        nxt.append(dedup[-1])
        cur = nxt
        if not changed:
            break
    return cur
