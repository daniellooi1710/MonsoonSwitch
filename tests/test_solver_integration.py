from dataclasses import replace

import pytest

from checker import check_plan, greedy_plan, verified_solver_plan
from data import access_scenario, eligible_candidates, load_scenario
from data.solver_bridge import optimise, solver_snapshot


def test_all_three_original_deliveries_are_affected_by_hub_a_closure():
    snapshot = load_scenario()
    plan, _ = optimise(snapshot)
    assert {key: row["trip_id"] for key, row in plan["orders"].items()} == snapshot["original_assignments"]
    assert set(snapshot["original_assignments"].values()).isdisjoint(eligible_candidates(load_scenario(500)))


@pytest.mark.parametrize(("name", "loss"), [("smoke", 837), ("main", 5174)])
def test_merged_solver_on_shared_two_depot_closure(name, loss):
    snapshot = access_scenario(load_scenario(name), {"hub": "A", "minute": 500, "access": "closed"})
    plan, result = optimise(snapshot)
    assert check_plan(snapshot, plan) == []
    assert plan["total_cost"] == loss
    assert result.cohort_total_rm == loss
    assert result.committed_cost_rm == 29


def test_checker_rejects_wrong_snapshot_costs_arrival_and_service_counts():
    snapshot = load_scenario(500)
    _, result = optimise(snapshot)
    assert result.incremental_cost_rm == result.cohort_total_rm == 53
    financial_stage = next(stage for stage in result.stages if stage.objective == "incremental_loss_rm")
    assert financial_stage.incumbent_value == financial_stage.lower_bound == 53
    decision, *others = result.decisions
    tampered = [
        replace(result, snapshot_version="stale"),
        replace(result, incremental_cost_rm=result.incremental_cost_rm + 1),
        replace(result, cohort_total_rm=5300),
        replace(result, cohort_total_rm=53.0),
        replace(result, on_time_count=0),
        replace(result, decisions=(replace(decision, arrival_minute=0), *others)),
        replace(result, decisions=(replace(decision, costs=replace(decision.costs, late_rm=1)), *others)),
    ]
    for invalid in tampered:
        with pytest.raises(ValueError):
            verified_solver_plan(snapshot, invalid)


def test_tentative_reopening_and_elapsed_time_do_not_release_capacity():
    snapshot = load_scenario(600)
    snapshot["minute"] = 635
    snapshot["fixed_assignments"] = {"U": "D-U", "F": "B-F"}
    assert "A-L-recovery" not in eligible_candidates(snapshot)
    assert optimise(snapshot)[0]["total_cost"] == 53
    assert greedy_plan(snapshot)["total_cost"] == 53
    recovery = load_scenario(635)
    recovery["fixed_assignments"] = snapshot["fixed_assignments"]
    plan, result = optimise(recovery)
    assert plan["total_cost"] == 44
    assert result.cohort_total_rm == 44
    assert result.incremental_cost_rm == plan["orders"]["L"]["cost"] == 6
    financial_stage = next(stage for stage in result.stages if stage.objective == "incremental_loss_rm")
    assert financial_stage.incumbent_value == financial_stage.lower_bound == 6
    del recovery["fixed_assignments"]
    assert check_plan(recovery, plan).count("Trip D-U: loading has already started") == 1


def test_future_reservation_can_use_later_refill_without_blocking_early_stock():
    snapshot = load_scenario(500)
    snapshot["reservations"]["later"] = {
        **snapshot["trips"]["D-L"], "sku": {"water": 7}, "cost": 40,
    }
    snapshot["replenishments"] = [
        {"hub": "D", "sku": "water", "minute": 541, "quantity": 5, "confirmed": True},
    ]
    mapped = solver_snapshot(snapshot)
    # Six units remain after approved-D. Reserve two before the receipt so
    # that the later seven-unit booking can use all five units of the refill.
    assert mapped.hubs["D"].stock_at("water", 520) == 4
    assert mapped.hubs["D"].stock_at("water", 545) == 4
    assert optimise(snapshot)[0]["total_cost"] == 53


def test_workflow_policy_names_apply_consistently_to_both_planners():
    snapshot = load_scenario(500)
    snapshot["orders"]["U"]["unscheduled_cost"] = 1
    for planner in (greedy_plan, lambda data, policy: optimise(data, policy)[0]):
        assert planner(snapshot, "mandatory_first")["orders"]["U"]["trip_id"] is not None
        assert planner(snapshot, "minimize_loss")["orders"]["U"]["trip_id"] is None


def test_deferred_revenue_rounds_down_and_margin_loss_rounds_up_in_rm():
    snapshot = load_scenario("smoke")
    snapshot["trips"] = {}
    order = snapshot["orders"]["O01"]
    order["finance"].update(gross_revenue=103, avoidable_cogs=52, deferred_loss_percent=25)
    plan, result = optimise(snapshot)
    decision = next(row for row in result.decisions if row.order_id == "O01")
    assert decision.expected_revenue_rm == 77
    assert decision.expected_margin_rm == 38
    assert decision.costs.lost_contribution_rm == plan["orders"]["O01"]["ledger"]["lost_margin"] == 13


def test_fractional_trip_quote_is_rejected_before_solving():
    snapshot = load_scenario(500)
    snapshot["trips"]["D-U"]["cost"] = 22.5
    with pytest.raises(ValueError, match="integer RM"):
        optimise(snapshot)
