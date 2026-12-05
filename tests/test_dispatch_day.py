import json
from copy import deepcopy
from pathlib import Path

import pytest

from checker import check_plan, greedy_plan
from data import dispatch_day_alternative, dispatch_day_script, dispatch_day_snapshot, load_scenario, refresh_dispatch_day
from data.finance import execution_ledger
from solver import optimise
from tests.benchmark_verification import build_plan
from data import dispatch_day_script, dispatch_day_snapshot, load_scenario
from solver import optimise


KEY = json.loads((Path(__file__).resolve().parents[1] / "data/dispatch_day_expected.json").read_text())


@pytest.mark.parametrize("minute", [480, 500, 518, 606])
def test_shared_checkpoint(minute):
    source = load_scenario("dispatch_day", minute=minute)
    assert source == dispatch_day_snapshot(minute)
    expected = KEY["checkpoints"][str(minute)]
    for planner in (greedy_plan, optimise):
        plan = planner(source)
        assert check_plan(source, plan) == []
        assert plan["total_cost"] == expected["loss_rm"]
        for key, row in plan["orders"].items():
            status = row["ledger"]["outcome"]
            group = "unassigned" if row["trip_id"] is None else status
            assert key in expected[group]
        assert plan["ledger"]["committed"] == 18


def test_day_views_do_not_leak_future_actions_or_releases():
    opening = load_scenario("dispatch_day")
    assert set(opening["orders"]) == {"SUP", "MEAL", "G1"}
    assert opening["operations"] == dispatch_day_script()[:1]
    at_565 = dispatch_day_snapshot(565)
    later = dispatch_day_snapshot(606)
    assert at_565["replenishments"][0]["confirmed"] is False
    assert later["replenishments"][0]["confirmed"] is True
    assert later["orders"]["G1"]["customer"] == later["orders"]["G2"]["customer"]
    assert later["history"]["SUP"]["status"] == "delivered"
    assert later["history"]["MEAL"]["status"] == "cancelled"


def test_financial_close_and_recognition_at_service_completion():
    planned = dispatch_day_snapshot(518, after_approval=True)
    assert greedy_plan(planned)["orders"]["G1"]["ledger"]["lost_margin"] == 48
    assert execution_ledger(planned)["totals"]["earned_revenue"] == 0
    assert execution_ledger(dispatch_day_snapshot(542))["orders"]["SUP"]["earned_revenue"] == 0
    assert execution_ledger(dispatch_day_snapshot(543))["orders"]["SUP"]["earned_revenue"] == 600
    assert execution_ledger(dispatch_day_snapshot(629))["orders"]["G1"]["actual_penalty"] == 0
    close = execution_ledger(dispatch_day_snapshot(700))
    assert close["orders"] == KEY["at_700"]
    assert close["totals"] == KEY["totals"]
    assert close["counts"] == {"on_time": 2, "cancelled": 1, "late": 1}
    assert close["external_commitments"] == {"LOCK": 18}
    assert execution_ledger(dispatch_day_snapshot(700, actions=dispatch_day_script() * 2)) == close


def test_both_bays_closed_and_truck_delay_forks_are_isolated():
    for planner in (greedy_plan, optimise):
        breach = dispatch_day_alternative(500, "contract_breach")
        plan = planner(breach)
        assert check_plan(breach, plan) == []
        assert plan["orders"]["SUP"]["trip_id"] is None
        delayed = dispatch_day_alternative(606, "truck_delay")
        plan = planner(delayed)
        assert check_plan(delayed, plan) == []
        assert plan["orders"]["G1"]["trip_id"] is None
        assert plan["orders"]["G2"]["trip_id"] == "G2-B1-BT1-650"
    rows = execution_ledger(dispatch_day_alternative(551, "contract_breach"))["orders"]
    assert rows["SUP"]["earned_revenue"] == 0
    assert rows["SUP"]["foregone_margin"] == 216
    assert rows["SUP"]["actual_penalty"] == 120
    assert rows["SUP"]["order_contribution"] == -120
    assert rows["MEAL"]["actual_penalty"] == 0
    delayed_close = execution_ledger(dispatch_day_alternative(700, "truck_delay"))
    assert delayed_close["orders"]["G1"]["status"] == "deferred"
    assert delayed_close["orders"]["G1"]["earned_revenue"] == 0
    assert delayed_close["orders"]["G2"]["earned_revenue"] == 144
    assert execution_ledger(dispatch_day_snapshot(700))["totals"] == KEY["totals"]


@pytest.mark.parametrize(("meal_trip", "error"), [
    ("MEAL-A1-AT2-520", "slot A1 overlaps"), ("MEAL-A2-AT1-520", "truck AT1 overlaps"),
])
def test_independent_resource_overlap(meal_trip, error):
    snap = dispatch_day_snapshot(480)
    plan = build_plan(snap, {"SUP":"SUP-A1-AT1-520", "MEAL":meal_trip})
    assert any(error in message for message in check_plan(snap, plan))


def test_withdrawn_early_duplicate_stock_and_changed_external_booking():
    snap = dispatch_day_snapshot(518)
    plan = build_plan(snap, {"G1": "G1-B1-BT1-540"})
    assert any("MILK over-allocated" in e for e in check_plan(snap, plan))
    snap = dispatch_day_snapshot(606)
    plan = optimise(snap)
    snap["replenishments"].append(deepcopy(snap["replenishments"][0]))
    snap["hubs"]["B"]["stock"]["MILK"] += 12
    snap["reservations"]["LOCK"]["end"] = 530
    errors = check_plan(snap, plan)
    assert any("Milk receipt identity" in e for e in errors)
    assert any("Opening MILK stock" in e for e in errors)
    assert any("LOCK was changed" in e for e in errors)


def test_same_truck_is_busy_even_after_customer_service_ends():
    snap = dispatch_day_snapshot(480)
    snap["availability"]["slot"]["A2"]["appointments"].append(545)
    snap["orders"]["MEAL"].update(window=[530, 600], late_allowed=True)
    snap = refresh_dispatch_day(snap)
    first = snap["trips"]["SUP-A1-AT1-520"]
    assert first["service_end"] < 545 < first["end"]
    plan = build_plan(snap, {"SUP": "SUP-A1-AT1-520", "MEAL": "MEAL-A2-AT1-545"})
    assert any("truck AT1 overlaps" in e for e in check_plan(snap, plan))


def test_in_transit_booking_keeps_its_tariff_when_future_prices_change():
    snap = dispatch_day_snapshot(620)
    before = snap["trips"]["G1-B1-BT1-610"]
    snap["tariff_rm"]["per_km"] = 3
    updated = refresh_dispatch_day(snap)
    assert updated["trips"]["G1-B1-BT1-610"] == before
    plan = optimise(updated)
    assert check_plan(updated, plan) == []
    assert plan["orders"]["G1"]["cost"] == 38


def test_spot_fee_release_tariff_and_reported_total():
    snap = dispatch_day_snapshot(606)
    plan = optimise(snap)
    snap["orders"]["MEAL"]["finance"]["missed_penalty"] = 120
    snap["orders"]["G2"]["release_minute"] = 651
    snap["trips"]["G1-B1-BT1-610"]["incremental_costs"]["transport"] += 1
    plan["total_cost"] = 0
    errors = check_plan(snap, plan)
    for failure in ("MEAL: financial inputs", "not released", "stale appointment", "Plan total"):
        assert any(failure in e for e in errors)


def test_consent_receipt_rate_payload_and_clock_are_independent():
    actions = [e for e in dispatch_day_script() if e["kind"] != "consent"]
    assert optimise(dispatch_day_snapshot(606, actions=actions))["orders"]["G1"]["trip_id"] is None
    assert optimise(dispatch_day_snapshot(565))["orders"]["G1"]["trip_id"] is None
    snap = dispatch_day_snapshot(620)
    assert snap["history"]["G1"]["status"] == "in_transit"
    assert snap["history"]["G2"]["status"] == "approved"
    assert check_plan(snap, optimise(snap)) == []
    snap = dispatch_day_snapshot(480)
    snap["availability"]["slot"]["A1"]["cartons_per_minute"] = 1
    edited = refresh_dispatch_day(snap)
    assert edited["trips"]["SUP-A1-AT1-520"]["depart"] == 536
    assert edited["trips"]["SUP-A2-AT1-520"]["depart"] == 527
    snap["fleet"]["AT1"]["max_cartons"] = 5
    plan = build_plan(snap, {"SUP":"SUP-A2-AT1-520"})
    assert any("carton capacity" in e for e in check_plan(snap, plan))


def test_mixed_profile_demand_is_seeded_recurrent_and_varied():
    first = load_scenario("mixed_200", 2026)
    assert first == load_scenario("mixed_200", 2026)
    assert first["orders"] != load_scenario("mixed_200", 2027)["orders"]
    assert len(first["orders"]) == 200
    visits = [o for o in first["orders"].values() if o["customer"] == "C02"]
    assert len(visits) == 4
    assert len({sum(o["sku"].values()) for o in visits}) > 1
    gaps = [b["release_minute"] - a["release_minute"] for a, b in zip(visits, visits[1:])]
    assert len(set(gaps)) > 1 and min(gaps) > 0
    assert all(o["release_minute"] <= first["minute"] for o in first["orders"].values())
