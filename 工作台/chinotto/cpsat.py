"""Shared CP-SAT entry point for Chinotto: one hard dependency and one reproducible solve budget.

Every CP-SAT model in the router (drop channels, ceiling elevation tiers) is bounded by
*deterministic* time, not wall-clock time. A wall-clock limit makes a cut-off solve return whatever incumbent
the search had reached by then, so the same drawing could route differently on a slower machine or while the
browser is busy. Deterministic time counts solver work, so the same input gives the same answer everywhere
(single worker, fixed default seed).

The wall-clock limit stays only as a guard against a pathological instance hanging the workbench; with the
budgets used here it sits far above any solve seen in the 140-case stress set.
"""
from __future__ import annotations

from ortools.sat.python import cp_model

WALL_GUARD_S = 1.0


def make_solver(det_budget: float) -> cp_model.CpSolver:
    """Single-worker CP-SAT solver bounded by `det_budget` deterministic-time units."""
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = det_budget
    solver.parameters.max_time_in_seconds = WALL_GUARD_S
    solver.parameters.num_workers = 1
    return solver


__all__ = ['cp_model', 'make_solver', 'WALL_GUARD_S']
