"""Read-only planning operations for the dispatcher and Responses tools."""

from collections.abc import Callable, Mapping
from typing import Literal

from pydantic import ValidationError

from agent import IncidentDraft
from data.finance import order_ledger

from .models import ApprovalPlan, CheckResult, PlanningSnapshot, PlanResult, Policy, ScenarioChange, WorkflowModel
from .store import IncidentWorkflow, StaleSnapshotError, WorkflowError, trip_blockers


class PlanComparison(WorkflowModel):
    greedy: PlanResult | None
    optimized: PlanResult | None
    recommended_plan_id: str | None
    errors: dict[str, str]

    @property
    def recommendation(self):
        if self.errors or self.greedy is None or self.optimized is None:
            return None
        return next((p for p in (self.greedy, self.optimized) if p.plan_id == self.recommended_plan_id), None)


class OrderChange(WorkflowModel):
    order_id: str
    previous_trip_id: str | None
    proposed_trip_id: str | None
    previous_arrival_minute: int | None
    proposed_arrival_minute: int | None


class PlanDiff(WorkflowModel):
    old_plan_id: str
    new_plan_id: str
    changes: tuple[OrderChange, ...]
    total_cost_change_rm: int | None


def diff_plans(old: ApprovalPlan, new: ApprovalPlan) -> PlanDiff:
    before = {item.order_id: (item.trip_id, item.arrival_minute) for item in old.assignments}
    after = {item.order_id: (item.trip_id, item.arrival_minute) for item in new.assignments}
    changes = []
    for order_id in sorted(before.keys() | after.keys()):
        previous_trip, previous_arrival = before.get(order_id, (None, None))
        proposed_trip, proposed_arrival = after.get(order_id, (None, None))
        if (previous_trip, previous_arrival) != (proposed_trip, proposed_arrival):
            changes.append(OrderChange(
                order_id=order_id, previous_trip_id=previous_trip, proposed_trip_id=proposed_trip,
                previous_arrival_minute=previous_arrival, proposed_arrival_minute=proposed_arrival,
            ))
    cost_change = None
    if isinstance(old, PlanResult) and isinstance(new, PlanResult) and (
        (before.keys() | set(old.skipped_order_ids)) == (after.keys() | set(new.skipped_order_ids))
    ):
        cost_change = new.totals.total_cost_rm - old.totals.total_cost_rm
    return PlanDiff(old_plan_id=old.plan_id, new_plan_id=new.plan_id, changes=tuple(changes), total_cost_change_rm=cost_change)


class PlanningTools:
    """Work against one snapshot version. Only trusted application code configures inputs."""

    def __init__(
        self,
        workflow: IncidentWorkflow,
        *,
        draft: IncidentDraft | None = None,
        scenarios: Mapping[str, ScenarioChange] | None = None,
        policy: Policy = "mandatory_first",
        prefer_on_tie: Literal["greedy", "cp_sat"] = "greedy",
        greedy: Callable[[PlanningSnapshot, Policy], PlanResult] | None = None,
        optimize: Callable[[PlanningSnapshot, Policy], PlanResult] | None = None,
        snapshot: PlanningSnapshot | None = None,
    ):
        self.workflow = workflow
        self.snapshot = snapshot if snapshot is not None else workflow.current_snapshot()
        self.policy = policy
        self.prefer_on_tie = prefer_on_tie
        self.draft = draft.model_copy(deep=True) if draft is not None else None
        self.scenarios = {key: change.model_copy(deep=True) for key, change in (scenarios or {}).items()}
        self._planners = {"greedy": greedy or workflow.greedy_plan, "optimized": optimize or workflow.optimize_plan}
        self._comparisons: dict[str, PlanComparison] = {}
        self._plans: dict[str, tuple[PlanningSnapshot, PlanResult]] = {}
        self._simulations: dict[str, PlanningSnapshot] = {}

    def _at_version(self, version: int | None) -> PlanningSnapshot:
        if version is not None and version != self.snapshot.version:
            raise StaleSnapshotError("Use the snapshot version shown for this run.")
        if not self.snapshot.hypothetical and self.workflow.current_snapshot().version != self.snapshot.version:
            raise StaleSnapshotError("The actual scenario changed. Start a new investigation.")
        return self.snapshot

    def get_snapshot(self, version: int | None) -> dict:
        snapshot = self._at_version(version)
        return {
            "version": snapshot.version, "current_minute": snapshot.current_minute,
            "hub_access": {key: value.model_dump() for key, value in snapshot.access_state.items()},
            "gate_access": {hub: {gate: access.model_dump() for gate, access in gates.items()}
                            for hub, gates in snapshot.gate_access.items()},
            "affected_order_ids": snapshot.affected_order_ids,
            "open_order_ids": [order.order_id for order in snapshot.open_orders],
            "fixed_approvals": [item.model_dump() for item in snapshot.fixed_approvals],
            "committed_costs_rm": snapshot.committed_costs_rm.copy(),
            "review_required": [item.model_dump() for item in snapshot.review_required],
            "eligible_count": len(snapshot.trips), "replan_reason": snapshot.replan_reason,
            "tentative_estimates": [
                {"hub_id": event.hub_id, "minute": event.draft.reopening_estimate_minute}
                for event in snapshot.confirmed_events if event.draft.reopening_certainty == "tentative"
            ],
        }

    @staticmethod
    def _impact(before: PlanningSnapshot, after: PlanningSnapshot) -> dict:
        was = {(trip.order_id, trip.trip_id) for trip in before.trips}
        now = {(trip.order_id, trip.trip_id) for trip in after.trips}
        fixed_after = {item.order_id for item in after.fixed_approvals}
        return {
            "hypothetical": True, "base_version": before.version, "scenario_id": after.scenario_id,
            "eligible_before": len(was), "eligible_after": len(now),
            "added": sorted(now - was), "removed": sorted(was - now),
            "approvals_at_risk": [item.order_id for item in before.fixed_approvals if item.order_id not in fixed_after],
        }

    def inspect_impact(self, event_draft: str) -> dict:
        snapshot = self._at_version(None)
        if event_draft != "current_draft" or self.draft is None:
            raise WorkflowError("No incident draft was supplied for this run.")
        unknown_gate = (self.draft.gate_id is not None
                        and self.draft.gate_id not in snapshot.gate_access.get(self.draft.hub_id, {}))
        if unknown_gate or any(field is None for field in (self.draft.hub_id, self.draft.event_type,
                                                           self.draft.access_direction, self.draft.effective_minute)):
            return {"status": "draft_needs_review", "questions": self.draft.questions}
        return {
            **self._impact(snapshot, self.workflow.simulate_scenario(snapshot, self.draft)),
            "questions": self.draft.questions.copy(),
        }

    def _compare(self, snapshot: PlanningSnapshot, policy: Policy) -> PlanComparison:
        if snapshot.scenario_id not in self._comparisons:
            candidates, errors = {}, {}
            for name, planner in self._planners.items():
                try:
                    plan = PlanResult.model_validate(planner(snapshot.model_copy(deep=True), policy))
                    result = self.workflow.check_plan(snapshot, plan)
                    if not result.valid:
                        raise WorkflowError(" ".join(result.errors))
                    if plan.scenario_id != snapshot.scenario_id or plan.plan_id in self._plans:
                        raise WorkflowError("Planner returned an invalid source or reused plan ID.")
                    candidates[name] = plan
                    self._plans[plan.plan_id] = (snapshot, plan)
                except WorkflowError as error:
                    errors[name] = str(error)
                except ValidationError:
                    errors[name] = "Planner or checker returned an invalid result."
            recommended = min(candidates.values(), key=lambda plan: (
                plan.totals.mandatory_misses if policy == "mandatory_first" else 0,
                plan.totals.total_cost_rm,
                plan.strategy != self.prefer_on_tie,
            ), default=None)
            self._comparisons[snapshot.scenario_id] = PlanComparison(
                greedy=candidates.get("greedy"), optimized=candidates.get("optimized"), errors=errors,
                recommended_plan_id=recommended.plan_id if recommended is not None and not errors else None,
            )
            remember = getattr(self.workflow, "_remember_comparison", None)
            if remember is not None:
                remember(snapshot, self._comparisons[snapshot.scenario_id])
        return self._comparisons[snapshot.scenario_id]

    def compare_plans(self, version: int, policy: Policy) -> PlanComparison:
        if policy != self.policy:
            raise WorkflowError("Use the planning policy selected by dispatch.")
        return self._compare(self._at_version(version), policy).model_copy(deep=True)

    def compare_snapshot(self, snapshot: PlanningSnapshot, policy: Policy) -> PlanComparison:
        """Compare a displayed view, including a recorded minute or an isolated edit."""
        if policy != self.policy:
            raise WorkflowError("Use the planning policy selected by dispatch.")
        if not snapshot.hypothetical and snapshot != self._at_version(snapshot.version):
            raise WorkflowError("Use the current snapshot of this run.")
        return self._compare(snapshot, policy).model_copy(deep=True)

    def simulate_scenario(self, version: int, proposed_change: str) -> dict:
        snapshot = self._at_version(version)
        if proposed_change not in self.scenarios:
            raise WorkflowError("Select a what-if change authorized for this run.")
        if proposed_change not in self._simulations:
            self._simulations[proposed_change] = self.workflow.simulate_scenario(snapshot, self.scenarios[proposed_change])
        simulated = self._simulations[proposed_change]
        before, after = self._compare(snapshot, self.policy), self._compare(simulated, self.policy)
        diff = None
        if before.recommended_plan_id and after.recommended_plan_id:
            diff = diff_plans(self._plans[before.recommended_plan_id][1], self._plans[after.recommended_plan_id][1])
        return {
            **self._impact(snapshot, simulated), "proposed_change": proposed_change,
            "comparison": after.model_dump(mode="json"),
            "diff": diff.model_dump(mode="json") if diff is not None else None,
        }

    def _lookup_plan(self, plan_id: str) -> tuple[PlanningSnapshot, PlanResult]:
        self._at_version(None)
        if plan_id not in self._plans:
            raise WorkflowError("No plan with that ID was produced in this run.")
        return self._plans[plan_id]

    def list_blockers(self, order_id: str, plan_id: str | None) -> dict:
        snapshot, plan = (self._at_version(None), None) if plan_id is None else self._lookup_plan(plan_id)
        if order_id not in {order.order_id for order in snapshot.orders}:
            raise WorkflowError("Unknown order ID.")
        if any(item.order_id == order_id for item in snapshot.fixed_approvals):
            return {"order_id": order_id, "status": "fixed_approval", "trips": []}
        available = snapshot.available_resources()
        if plan is not None:
            eligible = {(trip.order_id, trip.trip_id): trip for trip in snapshot.trips}
            for item in plan.assignments:
                trip = eligible.get((item.order_id, item.trip_id))
                if item.order_id != order_id and trip is not None:
                    for key, quantity in snapshot.required_resources(trip).items():
                        available[key] -= quantity
        return {
            "order_id": order_id,
            "disposition": ("unassigned" if order_id in plan.skipped_order_ids else "assigned") if plan else None,
            "trips": [{"trip_id": trip.trip_id, "reasons": trip_blockers(snapshot, trip, available), "cost_rm": trip.cost_rm}
                      for trip in snapshot.candidate_trips if trip.order_id == order_id],
        }

    def validate_plan(self, plan_id: str) -> CheckResult:
        return self.workflow.check_plan(*self._lookup_plan(plan_id))

    def explain_plan(self, plan_id: str) -> dict:
        snapshot, plan = self._lookup_plan(plan_id)
        explanation = {
            "plan_id": plan_id, "snapshot_version": snapshot.version, "hypothetical": snapshot.hypothetical,
            "status": plan.status, "strategy": plan.strategy, "totals": plan.totals.model_dump(),
            "ledger_rm": plan.ledger_rm,
            "assignments": [item.model_dump() for item in plan.assignments],
            "unassigned": [self.list_blockers(order_id, plan_id) for order_id in plan.skipped_order_ids],
        }
        from .day_events import DaySnapshot
        if isinstance(snapshot, DaySnapshot):
            source = snapshot.planning_source
            selected = {a.order_id: a.trip_id for a in plan.assignments}
            explanation["order_details"] = {
                key: {"trip_id": selected.get(key), "trip": source["trips"].get(selected.get(key)),
                      "projected_rm": order_ledger(row, source["trips"].get(selected.get(key))),
                      "realised_rm": snapshot.order_states[key]["realised_rm"]}
                for key, row in source["orders"].items()
            }
        return explanation

    def draft_updates(self, approved_plan_id: str) -> dict:
        self._at_version(None)
        notices = self.workflow.draft_updates(approved_plan_id)
        return {"approved_plan_id": approved_plan_id, "notices": [notice.model_dump() for notice in notices]}
