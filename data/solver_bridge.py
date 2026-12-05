"""Compatibility entry points for verification and benchmark callers."""

from solver.scenario import checked_result as optimise, solver_snapshot

__all__ = ["optimise", "solver_snapshot"]
