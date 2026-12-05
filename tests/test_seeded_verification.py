from copy import deepcopy

import pytest

from checker import check_plan, greedy_plan
from data import access_scenario, eligible_candidates, load_scenario, trip_issue
from data.finance import order_ledger
from data.seeded import DEFAULT_SEED, generate_scenario
from tests.benchmark_verification import build_plan


@pytest.mark.parametrize(("name", "count"), [("smoke", 10), ("main", 36)])
def test_seeded_fixture_and_curated_normal_plan(name, count):
    snapshot = load_scenario(name)
    generated = generate_scenario(name, DEFAULT_SEED)
    assert snapshot == {**generated, "minute": generated["initial_minute"]}
    assert snapshot == load_scenario(name)
    assert snapshot["orders"] != load_scenario(name, DEFAULT_SEED + 1)["orders"]
    assert len(snapshot["original_assignments"]) == count
    plan = build_plan(snapshot, snapshot["original_assignments"])
    assert all(row["trip_id"] is not None for row in plan["orders"].values())
    assert check_plan(snapshot, plan) == []


def test_partial_gate_scenario_is_isolated():
    snapshot = load_scenario("smoke")
    original = deepcopy(snapshot)
    variant = access_scenario(snapshot, {"minute": 500, "hub": "A", "gate": "A-east", "access": "closed"})
    candidates = eligible_candidates(variant)
    assert "A-O00" not in candidates
    assert "A-O02" in candidates
    assert "B-O00" in candidates
    assert check_plan(variant, greedy_plan(variant)) == []
    assert snapshot == original


@pytest.mark.parametrize(("confirmed", "minute", "valid"), [
    (True, 524, True), (True, 525, True), (True, 526, False), (False, 524, False),
])
def test_stock_available_only_after_confirmed_refill(confirmed, minute, valid):
    snapshot = load_scenario("smoke")
    trip_id = "A-O00"
    sku, quantity = next(iter(snapshot["orders"]["O00"]["sku"].items()))
    snapshot["hubs"]["A"]["stock"][sku] = 0
    snapshot["replenishments"] = [
        {"hub": "A", "sku": sku, "quantity": quantity, "minute": minute, "confirmed": confirmed}
    ]
    plan = build_plan(snapshot, {"O00": trip_id})
    errors = check_plan(snapshot, plan)
    assert errors == ([] if valid else [f"Trip A-O00: SKU {sku} over-allocated at Hub A"])


@pytest.mark.parametrize(("limit", "label"), [
    ("max_grams", "weight"), ("max_millilitres", "volume"), ("max_cartons", "carton"),
])
def test_checker_rejects_excess_vehicle_load(limit, label):
    snapshot = load_scenario("smoke")
    snapshot["fleet"]["A0"][limit] = 1
    plan = build_plan(snapshot, {"O00": "A-O00"})
    assert check_plan(snapshot, plan) == [f"Trip A-O00: vehicle {label} capacity exceeded"]


def test_checker_rejects_changed_approval_and_duplicate_commitment():
    snapshot = load_scenario("smoke")
    snapshot["fixed_assignments"] = {"O00": "A-O00"}
    plan = greedy_plan(snapshot)
    assert plan["orders"]["O00"]["trip_id"] == "A-O00"
    assert check_plan(snapshot, plan) == []
    altered = build_plan(snapshot, {"O00": "B-O00"})
    altered["reservation_ids"].append("locked-B")
    errors = check_plan(snapshot, altered)
    assert "Duplicate reservation IDs" in errors
    assert "Approved assignment O00 must retain trip A-O00" in errors


def test_financial_ledger_rejects_double_counted_revenue_or_committed_cost():
    snapshot = load_scenario("smoke")
    plan = greedy_plan(snapshot)
    ledger = plan["ledger"]
    ledger["lost_revenue"] = ledger["fulfilled_revenue"]
    plan["total_cost"] += ledger["committed"]
    errors = check_plan(snapshot, plan)
    assert "Plan ledger has unknown component lost_revenue" in errors
    assert any(error.startswith("Plan total") for error in errors)
    cancelled = order_ledger(snapshot["orders"]["O00"], None)
    deferred = order_ledger(snapshot["orders"]["O01"], None)
    for key, ledger in (("O00", cancelled), ("O01", deferred)):
        finance = snapshot["orders"][key]["finance"]
        margin = finance["gross_revenue"] - finance["avoidable_cogs"]
        expected = margin if key == "O00" else (margin + 3) // 4
        assert ledger["lost_margin"] == expected
        assert ledger["loss"] == expected + finance["missed_penalty"] + finance["outcome_admin"]


def test_checker_rejects_shortened_bay_interval():
    snapshot = load_scenario("smoke")
    trip = snapshot["trips"]["A-O00"]
    trip["depart"] = trip["start"] + 1
    assert trip_issue(snapshot, trip) == "insufficient loading time"


def test_checker_rejects_bay_overlap_with_distinct_vehicles():
    snapshot = load_scenario("smoke")
    snapshot["trips"]["A-O02"]["slot"] = "A-bay0"
    plan = build_plan(snapshot, {"O00": "A-O00", "O02": "A-O02"})
    assert check_plan(snapshot, plan) == ["Trip A-O02: slot A-bay0 overlaps A-O00"]
