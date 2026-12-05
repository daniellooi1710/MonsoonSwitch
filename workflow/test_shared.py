"""Exercise the merged planners, checker and transactional workflow through their public handoff."""

from contextlib import closing

import pytest

from agent import IncidentDraft
import solver
from workflow import SharedDispatch, StaleSnapshotError, TruckDelay, WorkflowError
from workflow.planning_tools import PlanningTools


def _compare(store, snapshot):
    result = PlanningTools(store).compare_plans(snapshot.version, "mandatory_first")
    assert not result.errors and result.recommended_plan_id
    return result


def test_checked_micro_approval_and_reopening(tmp_path):
    path = tmp_path / "dispatch.sqlite"
    flood = IncidentDraft(evidence="Hub A access blocked.", hub_id="A", event_type="restriction",
                          effective_minute=500, access_direction="both", reopening_estimate_minute=720,
                          reopening_certainty="tentative")
    with closing(SharedDispatch("micro", path)) as store:
        normal = store.current_snapshot()
        assert normal.committed_costs_rm == {"approved-D": 9}
        closed = store.confirm_event(flood, expected_version=normal.version, now_minute=500)
        comparison = _compare(store, closed)
        assert comparison.greedy.totals.total_cost_rm == 75
        chosen = comparison.optimized
        assert chosen.totals.total_cost_rm == 53
        approved = store.approve_plan(chosen, closed.version)

    with closing(SharedDispatch("micro", path)) as store:
        assert store.current_snapshot() == approved
        reopening = IncidentDraft(evidence="Access restored.", hub_id="A", event_type="reopening",
                                  effective_minute=635, reported_minute=635, access_direction="both",
                                  reopening_certainty="confirmed")
        with pytest.raises(WorkflowError, match="Confirm restored access"):
            store.confirm_event(reopening.model_copy(update={"reopening_certainty": "tentative"}))
        tools = PlanningTools(store, scenarios={"reopen": reopening})
        simulated = tools.simulate_scenario(approved.version, "reopen")
        assert simulated["added"] == [("L", "A-L-recovery")]
        assert simulated["comparison"]["optimized"]["totals"]["total_cost_rm"] == 44
        assert store.current_snapshot() == approved
        restored = store.confirm_event(reopening, expected_version=approved.version)
        assert restored.fixed_approvals == approved.fixed_approvals
        replan = _compare(store, restored).optimized
        assert (replan.totals.total_cost_rm, replan.totals.new_assignment_cost_rm) == (44, 6)
        assert {a.order_id: a.trip_id for a in replan.assignments} == {"U": "D-U", "F": "B-F", "L": "A-L-recovery"}
        with pytest.raises(StaleSnapshotError):
            store.approve_plan(chosen, closed.version)
        final = store.approve_plan(replan, restored.version)
        assert {n.order_id for n in store.draft_updates(replan.plan_id)} == {"L"}
        repeated = _compare(store, final).optimized
        assert (repeated.totals.total_cost_rm, repeated.totals.new_assignment_cost_rm) == (44, 0)


@pytest.mark.parametrize(("dataset", "normal_loss", "partial_losses", "closure_losses"), [
    ("smoke", 381, (742, 742), (837, 837)),
    ("main", 1398, (3690, 3650), (5191, 5174)),
])
def test_seeded_financials_gates_and_approval_recheck(dataset, normal_loss, partial_losses, closure_losses):
    with closing(SharedDispatch(dataset)) as store:
        initial = store.current_snapshot()
        assert _compare(store, initial).optimized.totals.total_cost_rm == normal_loss
        restriction = IncidentDraft(hub_id="A", gate_id="A-east", event_type="restriction", access_direction="both",
                                    effective_minute=500, reported_minute=500)
        partial = store.confirm_event(restriction, expected_version=initial.version)
        assert partial.access_state["A"].inbound and partial.gate_access["A"]["A-west"].outbound
        assert not partial.gate_access["A"]["A-east"].outbound
        pair = _compare(store, partial)
        assert (pair.greedy.totals.total_cost_rm, pair.optimized.totals.total_cost_rm) == partial_losses
        closed = store.confirm_event(restriction.model_copy(update={"gate_id": None}), expected_version=partial.version)
        pair = _compare(store, closed)
        assert (pair.greedy.totals.total_cost_rm, pair.optimized.totals.total_cost_rm) == closure_losses
        plan = pair.optimized
        assert plan.ledger_rm["loss"] == plan.totals.total_cost_rm and plan.ledger_rm["committed"] == 29
        tampered = plan.model_copy(update={"ledger_rm": {**plan.ledger_rm, "fulfilled_margin": 0}})
        with pytest.raises(WorkflowError, match="fulfilled_margin"):
            store.approve_plan(tampered, closed.version)
        assert store.current_snapshot() == closed
        store.approve_plan(plan, closed.version)
        reopened = store.confirm_event(IncidentDraft(hub_id="A", event_type="reopening", access_direction="both",
                                                     effective_minute=635, reported_minute=635))
        after = _compare(store, reopened).optimized
        assert set(plan.assignments) <= set(after.assignments)
        assert after.ledger_rm["committed"] == 29 and after.ledger_rm["loss"] == after.totals.total_cost_rm


def test_directional_gate_and_physical_truck_delay():
    with closing(SharedDispatch("smoke")) as store:
        gate = IncidentDraft(hub_id="A", gate_id="A-east", event_type="restriction", access_direction="inbound",
                             effective_minute=560, reported_minute=500)
        restricted = store.confirm_event(gate)
        assert not any(trip.trip_id == "A-O00" for trip in restricted.trips)  # Return crosses the closure.
        assert any(trip.trip_id == "A-O02" for trip in restricted.trips)
        with pytest.raises(WorkflowError, match="known gate"):
            store.confirm_event(gate.model_copy(update={"gate_id": "A-unknown"}))
        assert store.current_snapshot() == restricted
        chosen = _compare(store, restricted).optimized
        approved = store.approve_plan(chosen, restricted.version)
        delayed = store.confirm_change(TruckDelay(resource_id="truck:B0", available_minute=600),
                                       expected_version=approved.version)
        assert delayed.review_required and all(item.reason_code == "TRUCK_DELAY" for item in delayed.review_required)
        assert _compare(store, delayed).optimized


def test_missing_solver_incumbent_blocks_recommendation(monkeypatch):
    def unavailable(snapshot, policy):
        raise RuntimeError("Optimisation finished without a plan (UNKNOWN)")

    monkeypatch.setattr(solver, "optimise", unavailable)
    with closing(SharedDispatch("micro")) as store:
        comparison = PlanningTools(store).compare_plans(store.current_snapshot().version, "mandatory_first")
        assert comparison.greedy and comparison.errors["optimized"] and comparison.recommended_plan_id is None


def test_solver_cost_drift_blocks_recommendation(monkeypatch):
    optimise = solver.optimise

    def wrong_cost(source, policy):
        plan = optimise(source, policy)
        plan["orders"]["U"]["cost"] += 1
        return plan

    monkeypatch.setattr(solver, "optimise", wrong_cost)
    with closing(SharedDispatch("micro")) as store:
        snapshot = store.current_snapshot()
        pair = PlanningTools(store).compare_plans(snapshot.version, "mandatory_first")
        assert "Order U cost" in pair.errors["optimized"]
        assert pair.greedy and pair.optimized is None and pair.recommended_plan_id is None
        assert store.current_snapshot() == snapshot
