from copy import deepcopy

import pytest

from checker import check_plan, greedy_plan
from data import dispatch_day_script, dispatch_day_snapshot, refresh_dispatch_day, snapshot_version
from solver import optimise
from solver.contracts import PlanningPolicy


def compare(source):
    plans = [planner(source, "mandatory_first") for planner in (greedy_plan, optimise)]
    for plan in plans:
        assert check_plan(source, plan) == []
        assert plan["reservation_ids"] == ["LOCK"]
        assert plan["ledger"]["committed"] == 18
    return plans


def selected(source, plan):
    return {key: source["trips"][row["trip_id"]] for key, row in plan["orders"].items() if row["trip_id"]}


@pytest.mark.parametrize(("minute", "expected"), [
    (480, {"SUP": 539, "MEAL": 536, "G1": 556}), (500, {"SUP": 539, "G1": 556}),
    (518, {"SUP": 539}), (606, {"SUP": 539, "G1": 626, "G2": 665}),
])
def test_checked_dispatch_checkpoints(minute, expected):
    source = dispatch_day_snapshot(minute)
    original = deepcopy(source)
    greedy, plan = compare(source)
    for checked in greedy, plan:
        trips = selected(source, checked)
        assert {key: trip["arrive"] for key, trip in trips.items()} == expected
        assert ("G2" in checked["orders"]) == (minute >= 605)
        if minute == 606:
            assert [(trips[key]["truck"], trips[key]["driver"], trips[key]["slot"], trips[key]["start"],
                     trips[key]["depart"], trips[key]["service_end"], trips[key]["end"])
                    for key in ("G1", "G2")] == [
                        ("BT1", "BD1", "B1", 610, 616, 630, 640), ("BT1", "BD1", "B1", 650, 655, 669, 679)]
            assert checked["orders"]["G1"]["ledger"]["penalty"] == 6
            assert source["orders"]["G1"]["sla"] == 580
    assert plan["planning"]["status"] == "optimal"
    assert plan["planning"]["snapshot_version"] == snapshot_version(source)
    assert plan["planning"]["mandatory_on_time_misses"] == 0
    if minute in (500, 518):
        reasons = plan["orders"]["MEAL"]["reasons"]
        assert any((r.get("resource"), r.get("minute"), r.get("occupied_by")) == ("A1", 520, "SUP")
                   for r in reasons)
        assert any("A2 unavailable" in r.get("detail", "") for r in reasons)
    if minute == 518:
        assert any(r.get("sku") == "MILK" and r["hub"] == "B" and r["unconfirmed_receipt_minutes"] == [600]
                   for r in plan["orders"]["G1"]["reasons"])
    assert source == original


@pytest.mark.parametrize(("minute", "consent", "receipt"), [(565, True, False), (606, False, True)])
def test_receipt_and_consent_are_independent(minute, consent, receipt):
    events = [e for e in dispatch_day_script() if (consent or e["kind"] != "consent")
              and (receipt or e["id"] != "receive-milk")]
    source = dispatch_day_snapshot(minute, actions=events)
    for plan in compare(source):
        row = plan["orders"]["G1"]
        assert row["trip_id"] is None
        assert (row["ledger"]["outcome"], row["ledger"]["lost_margin"]) == ("deferred", 48)


def test_isolated_bay_and_truck_outages():
    closure = dispatch_day_snapshot(500)
    closure["unavailability"] = [{"kind": "slot", "resource": "A1", "start": 500, "end": 551}]
    greedy, plan = compare(closure)
    assert all(not p["orders"]["SUP"]["trip_id"] for p in (greedy, plan))
    assert plan["orders"]["SUP"]["mandatory_on_time_miss"] and plan["planning"]["mandatory_on_time_misses"] == 1
    assert plan["orders"]["SUP"]["ledger"]["penalty"] == 120
    delay = dispatch_day_snapshot(605)
    delay["unavailability"] = [{"kind": "truck", "resource": "BT1", "start": 605, "end": 640}]
    greedy, plan = compare(delay)
    for p in greedy, plan:
        assert p["orders"]["G1"]["trip_id"] is None
        assert selected(delay, p)["G2"]["start"] == 650
    assert any("BT1 unavailable" in r.get("detail", "") for r in plan["orders"]["G1"]["reasons"])


@pytest.mark.parametrize(("field", "limit", "reason"), [
    ("max_cartons", 11, "carton"), ("max_grams", 11999, "weight"), ("max_millilitres", 11999, "volume"),
])
def test_payload_independent_of_bay_handling(field, limit, reason):
    source = dispatch_day_snapshot(500)
    for truck in ("AT1", "AT2"):
        source["fleet"][truck][field] = limit
    _, plan = compare(source)
    assert plan["orders"]["SUP"]["trip_id"] is None
    assert any(reason in r.get("detail", "") for r in plan["orders"]["SUP"]["reasons"])
    assert selected(source, plan)["MEAL"]["start"] == 520


def test_refresh_handling_service_and_tariff_against_the_same_source():
    source = dispatch_day_snapshot(500)
    source["orders"]["SUP"]["window"][1] = 545
    original = refresh_dispatch_day(source)
    assert all("SUP" in selected(original, p) for p in compare(original))
    edited = deepcopy(original)
    slot = edited["availability"]["slot"]["A1"]
    slot["cartons_per_minute"] = 1
    edited["orders"]["MEAL"]["service_minutes"] = 12
    edited["tariff_rm"]["manpower"] = 9
    for planner in (greedy_plan, optimise):
        with pytest.raises(ValueError, match="refresh_dispatch_day"):
            planner(edited)
    source = refresh_dispatch_day(edited)
    for plan in compare(source):
        assert plan["orders"]["SUP"]["trip_id"] is None
        meal = selected(source, plan)["MEAL"]
        assert (meal["start"], meal["depart"], meal["arrive"], meal["service_end"], meal["end"]) == (
            520, 530, 540, 552, 562)
        assert plan["orders"]["MEAL"]["ledger"]["manpower"] == 9
    old_plan = optimise(original)
    assert check_plan(source, old_plan)
    for field, value in [("site_arrival", 999), ("incremental_costs", {"transport": 0})]:
        stale = deepcopy(original)
        stale["trips"][old_plan["orders"]["SUP"]["trip_id"]][field] = value
        assert check_plan(stale, old_plan)


def test_changed_quantity_and_tightly_sequenced_trips():
    # Change the actual receipt event before materialising the checkpoint.
    events = dispatch_day_script()
    next(e for e in events if e["id"] == "receive-milk")["quantity"] = 13
    edited = dispatch_day_snapshot(606, actions=events)
    order = edited["orders"]["G1"]
    order["sku"]["MILK"] = 9
    edited["availability"]["slot"]["B1"]["appointments"] = [610, 641]
    source = refresh_dispatch_day(edited)
    for plan in compare(source):
        trips = selected(source, plan)
        assert (trips["G1"]["depart"], trips["G1"]["end"]) == (617, 641)
        assert trips["G2"]["start"] == trips["G1"]["end"]
        assert trips["G2"]["site_arrival"] < trips["G2"]["arrive"] == 660


def test_old_plan_cannot_approve_a_retimed_trip_at_the_same_price():
    original = dispatch_day_snapshot(518)
    edited = deepcopy(original)
    edited["lanes"]["A"]["supermarket"]["minutes"] += 1
    updated = refresh_dispatch_day(edited)
    for plan in compare(original):
        assert "Plan belongs to a different snapshot" in check_plan(updated, plan)


@pytest.mark.parametrize("minute", [612, 620, 680])
def test_approved_sequence_survives_loading_transit_and_return(minute):
    source = dispatch_day_snapshot(606)
    approved = optimise(source)
    booked = selected(source, approved)
    source["minute"] = minute
    source["fixed_assignments"] = {key: approved["orders"][key]["trip_id"] for key in booked}
    source = refresh_dispatch_day(source)
    for _ in range(2):
        plan = optimise(source)
        assert check_plan(source, plan) == []
        assert selected(source, plan) == booked
        assert plan["ledger"] == approved["ledger"]
        assert plan["planning"]["incremental_loss_rm"] == plan["orders"]["MEAL"]["cost"]
    if minute == 620:
        source["unavailability"] = [{"kind": "truck", "resource": "BT1", "start": 620, "end": 660}]
        with pytest.raises(ValueError, match=r"review required for G1: truck BT1.*G2"):
            optimise(source)
        assert selected(source, approved) == booked


def test_frozen_quote_and_route_cannot_be_rewritten_after_dispatch():
    source = dispatch_day_snapshot(606)
    plan = optimise(source)
    source["trips"][source["fixed_assignments"]["SUP"]]["end"] += 1
    assert any("started booking differs" in issue for issue in check_plan(source, plan))
    with pytest.raises(ValueError, match="missing or changed"):
        optimise(source)


def test_no_incumbent_has_no_approvable_plan():
    with pytest.raises(RuntimeError, match="without a plan"):
        optimise(dispatch_day_snapshot(518), PlanningPolicy(time_limit_seconds=0))
