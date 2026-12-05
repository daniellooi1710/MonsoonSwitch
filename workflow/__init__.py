"""Python entry points for the simulated dispatch scenario."""

from agent import IncidentDraft

from .demo import demo_scenario
from .models import ApprovalPlan, Assignment, PlanningSnapshot, Scenario
from .store import IncidentWorkflow, StaleSnapshotError, WorkflowError


__all__ = [
    "ApprovalPlan", "Assignment", "IncidentWorkflow", "PlanningSnapshot", "Scenario",
    "StaleSnapshotError", "WorkflowError", "approve_plan", "confirm_event",
    "current_snapshot", "demo_scenario", "reset_scenario",
]

_demo = IncidentWorkflow(demo_scenario())


def confirm_event(
    edited_draft: IncidentDraft, *, now_minute: int | None = None, expected_version: int | None = None
) -> PlanningSnapshot:
    return _demo.confirm_event(edited_draft, now_minute=now_minute, expected_version=expected_version)


def current_snapshot() -> PlanningSnapshot:
    return _demo.current_snapshot()


def approve_plan(plan: ApprovalPlan, snapshot_version: int) -> PlanningSnapshot:
    return _demo.approve_plan(plan, snapshot_version)


def reset_scenario() -> PlanningSnapshot:
    return _demo.reset_scenario()
