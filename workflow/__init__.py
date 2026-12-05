"""Python entry points for the simulated dispatch scenario."""

from agent import IncidentDraft

from .demo import demo_scenario
from .models import (
    ApprovalPlan, Assignment, CustomerConsent, Notice, PlanningSnapshot, PlanResult, Replenishment, Scenario,
    ScenarioChange, TruckDelay,
)
from .store import IncidentWorkflow, StaleSnapshotError, WorkflowError
from .shared import SharedDispatch
from .day_events import DayEvent, DaySnapshot


__all__ = [
    "ApprovalPlan", "Assignment", "CustomerConsent", "DayEvent", "DaySnapshot", "IncidentWorkflow", "PlanningSnapshot", "PlanResult",
    "Replenishment", "Scenario", "SharedDispatch", "StaleSnapshotError", "TruckDelay", "WorkflowError", "approve_plan",
    "confirm_change", "confirm_event", "current_snapshot", "demo_scenario", "draft_updates", "request_replan",
    "reset_scenario", "simulate_scenario",
]

_demo = IncidentWorkflow(demo_scenario())


def confirm_event(
    edited_draft: IncidentDraft, *, now_minute: int | None = None, expected_version: int | None = None
) -> PlanningSnapshot:
    return _demo.confirm_event(edited_draft, now_minute=now_minute, expected_version=expected_version)


def current_snapshot() -> PlanningSnapshot:
    return _demo.current_snapshot()


def confirm_change(
    change: ScenarioChange, *, now_minute: int | None = None, expected_version: int | None = None,
) -> PlanningSnapshot:
    return _demo.confirm_change(change, now_minute=now_minute, expected_version=expected_version)


def simulate_scenario(snapshot: PlanningSnapshot, change: ScenarioChange) -> PlanningSnapshot:
    return _demo.simulate_scenario(snapshot, change)


def request_replan(*, expected_version: int | None = None) -> PlanningSnapshot:
    return _demo.request_replan(expected_version=expected_version)


def approve_plan(plan: ApprovalPlan, snapshot_version: int) -> PlanningSnapshot:
    return _demo.approve_plan(plan, snapshot_version)


def reset_scenario() -> PlanningSnapshot:
    return _demo.reset_scenario()


def draft_updates(approved_plan_id: str) -> tuple[Notice, ...]:
    return _demo.draft_updates(approved_plan_id)
