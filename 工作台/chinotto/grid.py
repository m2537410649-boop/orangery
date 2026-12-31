"""Chinotto v03 grid fallback: turn-penalised orthogonal A* on a raster of a walkable area, with connected
components known up front (an unreachable goal is rejected at once).

Split out of router.py without any change of behaviour.
"""
from __future__ import annotations

from typing import Any

from .ortho import clean_ortho_2d
from .routekit import _ortho_bridge

def _build_grid_cache(walk: Any, res: float = 0.08, shrink: float = 0.03) -> dict[str, Any]:
    """Pre-rasterise the walkable plenum ONCE per solve so repeated fallback A* calls avoid O(N) contains_xy."""
    import numpy as np
    import shapely

    inner = walk.buffer(-shrink) if shrink > 0 else walk
    if inner.is_empty:
        inner = walk
    x0, y0, x1, y1 = inner.bounds
    nx, ny = int((x1 - x0) / res) + 1, int((y1 - y0) / res) + 1
    xs = x0 + (np.arange(nx) + 0.5) * res
    ys = y0 + (np.arange(ny) + 0.5) * res
    gx, gy = np.meshgrid(xs, ys, indexing='ij')
    ok2d = shapely.contains_xy(inner, gx.ravel(), gy.ravel()).reshape(nx, ny)
    # connected components of the walkable raster (4-neighbour), so an unreachable goal is rejected at once
    # instead of exhausting the whole plan
    okf = ok2d.ravel().tolist()
    label = [-1] * (nx * ny)
    comp = 0
    for start in range(nx * ny):
        if not okf[start] or label[start] >= 0:
            continue
        label[start] = comp
        stack = [start]
        while stack:
            c = stack.pop()
            ci, cj = divmod(c, ny)
            for n_, ok_ in ((c + ny, ci + 1 < nx), (c - ny, ci > 0), (c + 1, cj + 1 < ny), (c - 1, cj > 0)):
                if ok_ and okf[n_] and label[n_] < 0:
                    label[n_] = comp
                    stack.append(n_)
        comp += 1
    return {'inner': inner, 'x0': x0, 'y0': y0, 'nx': nx, 'ny': ny, 'res': res, 'xs': xs, 'ys': ys, 'ok2d': ok2d, 'busy': {},
            'label': np.asarray(label).reshape(nx, ny)}


def _grid_label(cache: dict[str, Any], pt: tuple[float, float]) -> int:
    """Component of the walkable cell nearest to pt (-1 when the raster is empty)."""
    import numpy as np
    ok = np.argwhere(cache['ok2d'])
    if not len(ok):
        return -1
    d = (cache['xs'][ok[:, 0]] - pt[0]) ** 2 + (cache['ys'][ok[:, 1]] - pt[1]) ** 2
    i, j = ok[int(np.argmin(d))]
    return int(cache['label'][i, j])


def _grid_route(
    walk: Any,
    start: tuple[float, float],
    goal: tuple[float, float],
    res: float = 0.08,
    busy: Any = None,
    shrink: float = 0.03,
    cache: dict[str, Any] | None = None,
    busy_key: str = '',
    whole_plan: bool = True,
) -> list[tuple[float, float]] | None:
    """Orthogonal A* (turn-penalised) on a raster of the walkable plenum: the guaranteed fallback when libavoid
    returns a route that cuts through an obstacle. `whole_plan=False` searches only the window around start / goal."""
    if cache is not None:
        inner = cache['inner']
        if 'label' in cache and _grid_label(cache, start) != _grid_label(cache, goal):
            return None                                  # different walkable components: no route exists
    else:
        inner = walk.buffer(-shrink) if shrink > 0 else walk
        if inner.is_empty:
            inner = walk
    # search a window around start/goal first; the whole plan only if that fails
    span = max(abs(start[0] - goal[0]), abs(start[1] - goal[1]))
    for pad in (max(1.5, span * 0.5), None):
        if pad is None and not whole_plan:
            return None
        if pad is None:
            return _grid_core(inner, inner.bounds, start, goal, res, busy, cache=cache, busy_key=busy_key)
        wb = (min(start[0], goal[0]) - pad, min(start[1], goal[1]) - pad, max(start[0], goal[0]) + pad, max(start[1], goal[1]) + pad)
        got = _grid_core(inner, wb, start, goal, res, busy, cache=cache, busy_key=busy_key)
        if got:
            return got
    return None


def _grid_core(inner: Any, bounds, start, goal, res, busy, cache: dict[str, Any] | None = None, busy_key: str = ''):
    """Turn-penalised orthogonal A* on a raster (flat Python lists: no per-cell numpy indexing)."""
    import heapq

    import numpy as np
    import shapely

    if cache is not None:
        cx0, cy0, cnx, cny = cache['x0'], cache['y0'], cache['nx'], cache['ny']
        bx0, by0, bx1, by1 = bounds
        i0 = max(0, int((bx0 - cx0) / res))
        i1 = min(cnx, int((bx1 - cx0) / res) + 2)
        j0 = max(0, int((by0 - cy0) / res))
        j1 = min(cny, int((by1 - cy0) / res) + 2)
        if i1 <= i0 or j1 <= j0:
            return None
        xs = cache['xs'][i0:i1]
        ys = cache['ys'][j0:j1]
        nx, ny = len(xs), len(ys)
        okm = cache['ok2d'][i0:i1, j0:j1].ravel()
        if not okm.any():
            return None
        if busy is not None and not busy.is_empty:
            bmap = cache['busy'].get(busy_key)
            if bmap is None:
                gx_f, gy_f = np.meshgrid(cache['xs'], cache['ys'], indexing='ij')
                bmap = shapely.contains_xy(busy, gx_f.ravel(), gy_f.ravel()).reshape(cnx, cny)
                if busy_key:
                    cache['busy'][busy_key] = bmap
            extra_m = bmap[i0:i1, j0:j1].ravel() * 12.0
        else:
            extra_m = np.zeros(nx * ny)
    else:
        x0, y0, x1, y1 = bounds
        nx, ny = int((x1 - x0) / res) + 1, int((y1 - y0) / res) + 1
        xs = x0 + (np.arange(nx) + 0.5) * res
        ys = y0 + (np.arange(ny) + 0.5) * res
        gx, gy = np.meshgrid(xs, ys, indexing='ij')
        okm = shapely.contains_xy(inner, gx.ravel(), gy.ravel())
        if not okm.any():
            return None
        extra_m = np.zeros(nx * ny)
        if busy is not None and not busy.is_empty:
            extra_m = shapely.contains_xy(busy, gx.ravel(), gy.ravel()) * 12.0
    ok = okm.tolist()
    step = (1.0 + extra_m).tolist()
    cells = np.nonzero(okm)[0]

    def snap(pt):
        cx, cy = cells // ny, cells % ny
        d = (xs[cx] - pt[0]) ** 2 + (ys[cy] - pt[1]) ** 2
        return int(cells[int(np.argmin(d))])

    s0, g0 = snap(start), snap(goal)
    gi, gj = divmod(g0, ny)
    turn = 4.0
    moves = ((ny, 1, 0), (-ny, -1, 0), (1, 0, 1), (-1, 0, -1))   # flat offset, di, dj
    INF = float('inf')
    best = [INF] * (nx * ny * 5)
    prev: dict[int, int] = {}
    si, sj = divmod(s0, ny)
    start_state = s0 * 5 + 4                                     # direction 4 = none yet
    best[start_state] = 0.0
    h_wt = 1.6 if res >= 0.06 else 1.0
    heap = [(h_wt * (abs(si - gi) + abs(sj - gj)), 0.0, s0, 4, si, sj)]
    end = None
    while heap:
        _, g, c, d, ci, cj = heapq.heappop(heap)
        if c == g0:
            end = c * 5 + d
            break
        if g > best[c * 5 + d]:
            continue
        for k, (off, di, dj) in enumerate(moves):
            ni, nj = ci + di, cj + dj
            if ni < 0 or ni >= nx or nj < 0 or nj >= ny:
                continue
            n = c + off
            if not ok[n]:
                continue
            ng = g + step[n] + (turn if (d != 4 and k != d) else 0.0)
            st = n * 5 + k
            if ng < best[st]:
                best[st] = ng
                prev[st] = c * 5 + d
                heapq.heappush(heap, (ng + h_wt * (abs(ni - gi) + abs(nj - gj)), ng, n, k, ni, nj))
    if end is None:
        return None
    chain = [end // 5]
    node = end
    while node in prev:
        node = prev[node]
        chain.append(node // 5)
    chain.reverse()
    pts = [(float(xs[c // ny]), float(ys[c % ny])) for c in chain]
    out = [start, *(_ortho_bridge(start, pts[0])[1:]), *pts, *(_ortho_bridge(pts[-1], goal)[1:])]
    return clean_ortho_2d([(round(x, 4), round(y, 4)) for x, y in out])
