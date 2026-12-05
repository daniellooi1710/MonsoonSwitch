from copy import deepcopy

import pytest

from checker import check_plan, greedy_plan
from data import access_scenario, load_scenario

from . import optimise
from .contracts import PlanningPolicy


def test_shared_micro_replanning_preserves_existing_approvals():
    closure = load_scenario(500)
    greedy = greedy_plan(closure)
    optimal = optimise(closure)
    assert check_plan(closure, greedy) == check_plan(closure, optimal) == []
    assert (greedy["total_cost"], optimal["total_cost"]) == (75, 53)
    approvals = {key: row["trip_id"] for key, row in optimal["orders"].items() if row["trip_id"]}
    assert approvals == {"U": "D-U", "F": "B-F"}
    for minute, expected_total, recovery_trip in ((600, 53, None), (635, 44, "A-L-recovery")):
        snapshot = load_scenario(minute)
        snapshot["fixed_assignments"] = approvals
        plan = optimise(snapshot)
        assert check_plan(snapshot, plan) == []
        assert plan["total_cost"] == expected_total
        assert {key: plan["orders"][key]["trip_id"] for key in approvals} == approvals
        assert plan["orders"]["L"]["trip_id"] == recovery_trip
        assert plan["orders"]["L"]["cost"] == (6 if recovery_trip else 15)


@pytest.mark.parametrize("minute", [525, 635], ids=["during-loading", "after-reopening"])
def test_elapsed_trips_require_an_exact_valid_approval(minute):
    snapshot = load_scenario(minute)
    snapshot["fixed_assignments"] = {"U": "D-U"}
    plan = optimise(snapshot)
    assert check_plan(snapshot, plan) == []
    assert plan["orders"]["U"]["trip_id"] == "D-U"
    assert plan["orders"]["F"]["trip_id"] is None

    snapshot["fixed_assignments"] = {"U": "A-U"}  # Hub A was closed at loading.
    with pytest.raises(ValueError, match="Fixed trip A-U is ineligible"):
        optimise(snapshot)


@pytest.mark.parametrize("name", ["smoke", "main"])
@pytest.mark.parametrize("closure", ["normal", "A-east", "A"])
def test_shared_seeded_plans_pass_independent_checker(name, closure):
    snapshot = load_scenario(name)
    if closure != "normal":
        incident = {"minute": 500, "hub": "A", "access": "closed"}
        if closure == "A-east":
            incident["gate"] = closure
        snapshot = access_scenario(snapshot, incident)
    original = deepcopy(snapshot)
    plan = optimise(snapshot)
    baseline = greedy_plan(snapshot)
    assert check_plan(snapshot, baseline) == check_plan(snapshot, plan) == []
    assert plan["ledger"]["loss"] == plan["total_cost"]
    assert plan["ledger"]["committed"] == 29
    assert snapshot == original


def test_protects_stock_for_a_later_reservation():
    snapshot = load_scenario(500)
    snapshot["availability"]["slot"]["B1"]["window"][1] = 605
    snapshot["reservations"]["later-B"] = dict(
        snapshot["trips"]["B-F"], start=595, depart=605, arrive=610, end=620,
        sku={"water": 4},
    )
    plan = optimise(snapshot)
    assert check_plan(snapshot, plan) == []
    assert plan["orders"]["U"]["trip_id"] == "D-U"
    assert plan["orders"]["F"]["trip_id"] is None


def test_shared_plan_reports_missing_incumbent():
    with pytest.raises(RuntimeError, match="without a plan"):
        optimise(load_scenario(500), PlanningPolicy(time_limit_seconds=0))
