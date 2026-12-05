import json
from pathlib import Path

import pytest

from checker import check_plan, greedy_plan
from data import eligible_candidates, load_scenario
from tests.benchmark_verification import cp_sat_plan


@pytest.fixture
def expected_plans():
    path = Path(__file__).resolve().parents[1] / "data" / "expected_plans.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_access_events_gate_candidates_at_departure():
    assert "A-L" in eligible_candidates(load_scenario())
    for minute in (500, 600, 634):
        candidates = eligible_candidates(load_scenario(minute))
        assert "A-L" not in candidates
        assert "A-L-recovery" not in candidates
    candidates = eligible_candidates(load_scenario(635))
    assert "A-L" not in candidates
    assert "A-L-recovery" in candidates


def test_greedy_closure_plan(expected_plans):
    snapshot = load_scenario(500)
    plan = greedy_plan(snapshot)
    assert plan == expected_plans["closure_greedy"]
    assert check_plan(snapshot, plan) == []


@pytest.mark.parametrize(
    ("minute", "name"), [(500, "closure_optimal"), (635, "recovery_optimal")]
)
def test_checker_accepts_answer_key(minute, name, expected_plans):
    snapshot = load_scenario(minute)
    if name == "recovery_optimal":
        snapshot["fixed_assignments"] = {"U": "D-U", "F": "B-F"}
    assert check_plan(snapshot, expected_plans[name]) == []


def test_production_cp_sat_matches_micro_key_and_preserves_approvals(expected_plans):
    closure = load_scenario(500)
    closure_plan, status = cp_sat_plan(closure)
    assert status == "OPTIMAL"
    assert closure_plan == expected_plans["closure_optimal"]
    assert check_plan(closure, closure_plan) == []

    recovery = load_scenario(635)
    recovery["fixed_assignments"] = {
        key: closure_plan["orders"][key]["trip_id"] for key in ("U", "F")
    }
    recovery_plan, status = cp_sat_plan(recovery)
    assert status == "OPTIMAL"
    assert recovery_plan == expected_plans["recovery_optimal"]
    assert check_plan(recovery, recovery_plan) == []


def test_checker_rejects_double_booked_hub_b(expected_plans):
    plan = expected_plans["closure_optimal"]
    plan["orders"]["U"] = {"trip_id": "B-U", "cost": 10}
    plan["total_cost"] = 41
    errors = check_plan(load_scenario(500), plan)
    assert errors == [
        "Trip B-F: truck B1 overlaps B-U",
        "Trip B-F: driver B1 overlaps B-U",
        "Trip B-F: slot B1 overlaps B-U",
    ]


def test_checker_rejects_departure_during_closure(expected_plans):
    plan = expected_plans["closure_optimal"]
    plan["orders"]["L"] = {"trip_id": "A-L", "cost": 12}
    plan["total_cost"] = 50
    assert check_plan(load_scenario(500), plan) == [
        "Trip A-L: blocked access at Hub A at departure"
    ]


def test_checker_rebuilds_order_costs_and_total(expected_plans):
    plan = expected_plans["closure_optimal"]
    plan["orders"]["L"]["cost"] = 16
    plan["total_cost"] = 54
    assert check_plan(load_scenario(500), plan) == [
        "Order L cost is 16, expected RM15",
        "Plan total is 54, expected RM53",
    ]


def test_checker_preserves_reserved_stock_and_commitment(expected_plans):
    plan = expected_plans["closure_optimal"]
    plan["reservation_ids"] = []
    snapshot = load_scenario(500)
    snapshot["hubs"]["D"]["stock"]["water"] = 3
    assert check_plan(snapshot, plan) == [
        "Missing approved reservation approved-D",
        "Trip D-U: SKU water over-allocated at Hub D",
    ]


def test_checker_rejects_customer_window_violation(expected_plans):
    snapshot = load_scenario(500)
    snapshot["orders"]["F"]["window"][0] = 561
    assert check_plan(snapshot, expected_plans["closure_optimal"]) == [
        "Trip B-F: arrival outside customer window"
    ]


def test_impossible_mandatory_order_is_reported_as_unscheduled():
    snapshot = load_scenario(500)
    snapshot["orders"]["U"]["window"] = [500, 510]
    plan = greedy_plan(snapshot)
    assert plan["orders"]["U"] == {"trip_id": None, "cost": 50}
    assert check_plan(snapshot, plan) == []
