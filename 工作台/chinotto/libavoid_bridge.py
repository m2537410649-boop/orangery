"""Chinotto v02 — Native Python ctypes bridge to Adaptagrams `libavoid` C++ Orthogonal Router.

Uses `libchinotto_avoid.dylib` (compiled natively from `mjwybrow/adaptagrams` libavoid) for:
- Orthogonal Visibility Graph routing around architectural obstacles (columns, stacks, keep-outs)
- VPSC (Variable Placement with Separation Constraints) parallel channel unification & nudging
- Crisp, non-overlapping parallel bus ribbons (`idealNudgingDistance` set by the caller, 46 mm in the router) in ~2-10ms!
"""
from __future__ import annotations

import ctypes
from pathlib import Path
from typing import Any

import shapely
from shapely.geometry import Point
from shapely.ops import nearest_points, unary_union

from .ortho import clean_ortho_2d

DIR_NONE = 0
DIR_UP = 1     # -Y in libavoid coordinates
DIR_DOWN = 2   # +Y in libavoid coordinates
DIR_LEFT = 4   # -X
DIR_RIGHT = 8  # +X
DIR_ALL = 15

_DYLIB_PATH = Path(__file__).resolve().parent / 'libchinotto_avoid.dylib'
_LIB: ctypes.CDLL | None = None


def _load_lib() -> ctypes.CDLL | None:
    global _LIB
    if _LIB is not None:
        return _LIB
    if not _DYLIB_PATH.exists():
        return None
    lib = ctypes.CDLL(str(_DYLIB_PATH))
    lib.ca_create_router.argtypes = [ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double]
    lib.ca_create_router.restype = ctypes.c_void_p
    lib.ca_destroy_router.argtypes = [ctypes.c_void_p]
    lib.ca_destroy_router.restype = None
    lib.ca_add_rect_obstacle.argtypes = [
        ctypes.c_void_p, ctypes.c_uint,
        ctypes.c_double, ctypes.c_double, ctypes.c_double, ctypes.c_double,
    ]
    lib.ca_add_rect_obstacle.restype = None
    lib.ca_add_poly_obstacle.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_double), ctypes.c_int,
    ]
    lib.ca_add_poly_obstacle.restype = None
    lib.ca_add_connector.argtypes = [
        ctypes.c_void_p, ctypes.c_uint,
        ctypes.c_double, ctypes.c_double, ctypes.c_uint,
        ctypes.c_double, ctypes.c_double, ctypes.c_uint,
    ]
    lib.ca_add_connector.restype = ctypes.c_void_p
    lib.ca_set_checkpoints.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_double), ctypes.c_int]
    lib.ca_set_checkpoints.restype = None
    lib.ca_process.argtypes = [ctypes.c_void_p]
    lib.ca_process.restype = None
    lib.ca_get_route_len.argtypes = [ctypes.c_void_p]
    lib.ca_get_route_len.restype = ctypes.c_int
    lib.ca_get_route_pts.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_double), ctypes.c_int]
    lib.ca_get_route_pts.restype = ctypes.c_int
    _LIB = lib
    return _LIB


def is_available() -> bool:
    return _load_lib() is not None


def dir_from_facing(facing: list[float] | tuple[float, float] | None) -> int:
    """Convert an ATLAS 2D facing vector `[fx, fy]` into libavoid's ConnDirFlag."""
    if not facing or len(facing) < 2:
        return DIR_ALL
    fx, fy = float(facing[0]), float(facing[1])
    if abs(fx) < 1e-4 and abs(fy) < 1e-4:
        return DIR_ALL
    if abs(fx) >= abs(fy):
        return DIR_RIGHT if fx > 0 else DIR_LEFT
    # In libavoid, Y increases downward, so +Y is DIR_DOWN and -Y is DIR_UP
    return DIR_DOWN if fy > 0 else DIR_UP


class AvoidRouter:
    """Context-managed Adaptagrams `libavoid` orthogonal router operating in meters (scaled to mm internally)."""

    def __init__(
        self,
        *,
        ideal_nudge_m: float = 0.036,
        shape_buf_m: float = 0.020,
        seg_penalty_m: float = 0.45,
        crossing_penalty_m: float = 0.0,
    ) -> None:
        lib = _load_lib()
        if lib is None:
            raise RuntimeError('libchinotto_avoid.dylib 未编译或不可用。')
        self._lib = lib
        self._scale = 1000.0
        self._ptr = lib.ca_create_router(
            ideal_nudge_m * self._scale,
            shape_buf_m * self._scale,
            seg_penalty_m * self._scale,
            crossing_penalty_m * self._scale,
        )
        self._next_id = 1
        self._conns: dict[str, ctypes.c_void_p] = {}

    def __enter__(self) -> 'AvoidRouter':
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        if self._ptr:
            self._lib.ca_destroy_router(self._ptr)
            self._ptr = None
            self._conns.clear()

    def add_rect(self, x0: float, y0: float, x1: float, y1: float) -> None:
        if x1 <= x0 + 1e-3 or y1 <= y0 + 1e-3:
            return
        s = self._scale
        oid = self._next_id
        self._next_id += 1
        self._lib.ca_add_rect_obstacle(self._ptr, oid, x0 * s, y0 * s, x1 * s, y1 * s)

    def add_poly(self, pts: list[tuple[float, float]]) -> None:
        if len(pts) < 3:
            return
        s = self._scale
        flat = (ctypes.c_double * (2 * len(pts)))()
        for i, (x, y) in enumerate(pts):
            flat[2 * i] = float(x) * s
            flat[2 * i + 1] = float(y) * s
        oid = self._next_id
        self._next_id += 1
        self._lib.ca_add_poly_obstacle(self._ptr, oid, flat, len(pts))

    def add_connector(
        self,
        key: str,
        p0: tuple[float, float],
        p1: tuple[float, float],
        *,
        dir0: int = DIR_ALL,
        dir1: int = DIR_ALL,
        checkpoints: list[tuple[float, float]] | None = None,
    ) -> None:
        s = self._scale
        cid = self._next_id
        self._next_id += 1
        handle = self._lib.ca_add_connector(
            self._ptr, cid,
            float(p0[0]) * s, float(p0[1]) * s, int(dir0),
            float(p1[0]) * s, float(p1[1]) * s, int(dir1),
        )
        if checkpoints:
            flat = (ctypes.c_double * (2 * len(checkpoints)))()
            for i, (cx, cy) in enumerate(checkpoints):
                flat[2 * i] = float(cx) * s
                flat[2 * i + 1] = float(cy) * s
            self._lib.ca_set_checkpoints(handle, flat, len(checkpoints))
        self._conns[key] = handle

    def solve(self) -> dict[str, list[tuple[float, float]]]:
        self._lib.ca_process(self._ptr)
        inv = 1.0 / self._scale
        routes: dict[str, list[tuple[float, float]]] = {}
        for key, handle in self._conns.items():
            n = self._lib.ca_get_route_len(handle)
            if n <= 0:
                routes[key] = []
                continue
            buf = (ctypes.c_double * (2 * n))()
            got = self._lib.ca_get_route_pts(handle, buf, n)
            pts = [(round(buf[2 * i] * inv, 4), round(buf[2 * i + 1] * inv, 4)) for i in range(got)]
            routes[key] = clean_ortho_2d(pts)
        return routes


def build_avoid_rects(
    walkable: Any,
    bbox: tuple[float, float, float, float],
    *,
    extra_obstacles: list[Any] | None = None,
    tol: float = 0.08,
    pad: float = 5.0,
) -> tuple[list[tuple[float, float, float, float]], Any]:
    """Exact axis-aligned maximal-rectangle decomposition of `outer_box - walkable` for libavoid OrthogonalRouting.

    Returns `(rects, effective_walkable)` where every `(x0, y0, x1, y1)` is strictly axis-aligned so libavoid
    sees the exact rooms, doorways, hallways, columns, and wet-room exclusions with zero convex-hull distortion.
    """
    walk = walkable
    if extra_obstacles:
        obs_u = unary_union([ob for ob in extra_obstacles if ob is not None and not ob.is_empty])
        if not obs_u.is_empty:
            cand = walk.difference(obs_u)
            if not cand.is_empty:
                walk = cand

    bx0, by0, bx1, by1 = bbox
    xs_set = {round(bx0 - pad, 3), round(bx1 + pad, 3)}
    ys_set = {round(by0 - pad, 3), round(by1 + pad, 3)}
    geoms = list(walk.geoms) if hasattr(walk, 'geoms') else [walk]
    for g in geoms:
        if g.is_empty:
            continue
        if hasattr(g, 'exterior'):
            for x, y in g.exterior.coords:
                xs_set.add(round(float(x), 3))
                ys_set.add(round(float(y), 3))
            for ring in g.interiors:
                for x, y in ring.coords:
                    xs_set.add(round(float(x), 3))
                    ys_set.add(round(float(y), 3))

    def _dedup(vals: set[float]) -> list[float]:
        s = sorted(vals)
        out = [s[0]]
        for v in s[1:]:
            if v - out[-1] >= tol:
                out.append(v)
        if out[-1] != s[-1]:
            out.append(s[-1])
        return out

    xs = _dedup(xs_set)
    ys = _dedup(ys_set)
    shapely.prepare(walk)
    nx, ny = len(xs) - 1, len(ys) - 1
    import numpy as _np
    cxs = 0.5 * (_np.asarray(xs[:-1]) + _np.asarray(xs[1:]))
    cys = 0.5 * (_np.asarray(ys[:-1]) + _np.asarray(ys[1:]))
    gx, gy = _np.meshgrid(cxs, cys, indexing='ij')
    blocked = (~shapely.intersects_xy(walk, gx.ravel(), gy.ravel())).reshape(nx, ny).tolist()

    used = [[False] * ny for _ in range(nx)]
    rects: list[tuple[float, float, float, float]] = []
    for i in range(nx):
        for j in range(ny):
            if not blocked[i][j] or used[i][j]:
                continue
            j2 = j
            while j2 + 1 < ny and blocked[i][j2 + 1] and not used[i][j2 + 1]:
                j2 += 1
            i2 = i
            while i2 + 1 < nx and all(blocked[i2 + 1][k] and not used[i2 + 1][k] for k in range(j, j2 + 1)):
                i2 += 1
            for ii in range(i, i2 + 1):
                for jj in range(j, j2 + 1):
                    used[ii][jj] = True
            rects.append((xs[i], ys[j], xs[i2 + 1], ys[j2 + 1]))
    return rects, walk


def safe_avoid_point(
    xy: tuple[float, float],
    rects: list[tuple[float, float, float, float]],
    walk: Any,
    margin: float = 0.02,
) -> tuple[float, float]:
    """Ensure a connector endpoint lies cleanly outside every libavoid obstacle rectangle."""
    px, py = float(xy[0]), float(xy[1])
    inside_rect = any(x0 - margin <= px <= x1 + margin and y0 - margin <= py <= y1 + margin for x0, y0, x1, y1 in rects)
    if not inside_rect:
        return (round(px, 4), round(py, 4))
    inner = walk.buffer(-0.08)
    if inner.is_empty:
        inner = walk.buffer(-0.02)
    if inner.is_empty:
        inner = walk
    _, q = nearest_points(Point(px, py), inner)
    return (round(float(q.x), 4), round(float(q.y), 4))
