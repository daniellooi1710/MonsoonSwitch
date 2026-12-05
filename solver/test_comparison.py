from contextlib import closing
from copy import deepcopy

import pytest

from checker import check_plan, greedy_plan
from data import access_scenario, load_scenario, snapshot_version
from data.finance import execution_ledger
from solver import compare_strategies
from solver.contracts import PlanningPolicy
from workflow import SharedDispatch


def test_o30_o31_compete_for_the_same_departure():
    opening = load_scenario("main", seed=2026)
    baseline = greedy_plan(opening)
    assert {k: r["trip_id"] for k, r in baseline["orders"].items()} == opening["original_assignments"]
    closed = access_scenario(opening, {"minute": 500, "hub": "A", "access": "closed"})
    report = compare_strategies(closed, opening_snapshot=opening, opening_plan=baseline)

    assert report["snapshot_version"] == snapshot_version(closed)
    assert report["opening"]["scheduled"] == 36
    assert report["opening"]["forecast_rm"] == {
        "revenue": 24433, "order_contribution": 12222, "modelled_loss": 1398,
    }
    greedy, cp = (report["strategies"][s] for s in ("greedy", "cp_sat"))
    for plan in (greedy, cp):
        assert plan["check_status"] == "valid"
        assert check_plan(closed, plan) == []
        assert plan["scheduled"] == 16 and plan["mandatory_misses"] == 0
        assert plan["ledger"]["committed"] == 29
        assert all(plan["forecast_rm"][k] == sum(r["forecast_rm"][k] for r in plan["orders"].values())
                   for k in plan["forecast_rm"])
    assert greedy["solve_status"] == "heuristic" and cp["solve_status"] == "optimal"
    assert greedy["forecast_rm"] == {"revenue": 10571, "order_contribution": 4900, "modelled_loss": 5191}
    assert cp["forecast_rm"] == {"revenue": 10637, "order_contribution": 4898, "modelled_loss": 5174}
    assert cp["delta_from_opening_rm"] == {"revenue": -13796, "order_contribution": -7324, "modelled_loss": 3776}
    diff = report["cp_sat_minus_greedy"]
    assert diff["delta_rm"] == {"revenue": 66, "order_contribution": -2, "modelled_loss": -17}
    assert diff["preferred_plan_ids"] == [cp["plan_id"]]
    assert set(diff["changed_orders"]) == {"O30", "O31"}
    assert diff["changed_orders"]["O30"]["delta_rm"]["modelled_loss"] == 74
    assert diff["changed_orders"]["O31"]["delta_rm"]["modelled_loss"] == -91
    assert report["actuals"] is None
    for plan, winner, loser, service, held_cost in (
        (greedy, "O30", "O31", 897, 127), (cp, "O31", "O30", 874, 133),
    ):
        chosen, held = plan["orders"][winner], plan["orders"][loser]
        trip = chosen["proposed"]
        assert (trip["truck"], trip["driver"], trip["slot"], trip["start"], trip["arrive"]) == (
            "B0", "B0", "B-bay0", 855, service)
        assert chosen["opening"]["trip_id"] == opening["original_assignments"][winner]
        assert trip["service_end"] == service + 6
        assert chosen["previously_approved"] is None and chosen["original_promise_minute"] == 903
        assert held["proposed"] is None and held["expected_outcome"] == "deferred"
        assert held["forecast_rm"]["modelled_loss"] == held_cost
        assert any(r.get("occupied_by") == winner and r["resource"] == "B0" and r["minute"] == 855
                   for r in held["reasons"])
        assert any(r["code"] == "competing_order" and r["order_id"] == loser and r["resource"] == "B-bay0"
                   for r in chosen["reasons"])


def test_equal_financial_totals_can_change_which_customers_get_service():
    opening = load_scenario("main")
    # Equalise the two competing quotes and order terms, keeping their original depots and IDs.
    opening["orders"]["O30"]["finance"] = opening["orders"]["O31"]["finance"].copy()
    opening["trips"]["B-O30"]["incremental_costs"] = opening["trips"]["B-O31"]["incremental_costs"].copy()
    closed = access_scenario(opening, {"minute": 500, "hub": "A", "access": "closed"})
    baseline = greedy_plan(opening)
    diff = compare_strategies(closed, opening_snapshot=opening, opening_plan=baseline)["cp_sat_minus_greedy"]
    assert diff["financial_tie"] and diff["loss_tie"]
    assert diff["delta_rm"] == {"revenue": 0, "order_contribution": 0, "modelled_loss": 0}
    assert diff["service_changed_order_ids"] == ["O30", "O31"]
    assert {r["customer_id"] for r in diff["changed_orders"].values()} == {"C06", "C07"}
    assert len(set(diff["preferred_plan_ids"])) == 2
    same = compare_strategies(opening, opening_snapshot=opening, opening_plan=baseline)["cp_sat_minus_greedy"]
    assert same["financial_tie"] and not same["changed_orders"]


def test_confirmed_reopening_preserves_approved_loads_and_releases_new_capacity():
    opening = load_scenario("main")
    baseline = greedy_plan(opening)
    closed = access_scenario(opening, {"minute": 500, "hub": "A", "access": "closed"})
    prior = compare_strategies(closed, opening_snapshot=opening, opening_plan=baseline)["strategies"]["cp_sat"]
    closed["fixed_assignments"] = {k: prior["orders"][k]["trip_id"] for k in ("O22", "O31")}
    estimate = access_scenario(closed, {"minute": 620, "hub": "A", "access": "reopening_unconfirmed"})
    reopened = access_scenario(estimate, {"minute": 620, "hub": "A", "access": "open"})
    for source, expected_trip in ((estimate, None), (reopened, "A-O30")):
        original = deepcopy(source)
        report = compare_strategies(source, opening_snapshot=opening, opening_plan=baseline, previous_snapshot=closed)
        for plan in report["strategies"].values():
            assert check_plan(source, plan) == []
            assert plan["reservation_ids"] == ["locked-B"] and plan["ledger"]["committed"] == 29
            for key in closed["fixed_assignments"]:
                row = plan["orders"][key]
                assert row["locked"] and row["reasons"][0]["code"] == "locked_approval"
                assert row["proposed"] == row["previously_approved"] == prior["orders"][key]["proposed"]
            assert plan["orders"]["O22"]["opening"]["hub"] == "A"
            assert plan["orders"]["O22"]["proposed"]["hub"] == "B"
            assert plan["orders"]["O30"]["trip_id"] == expected_trip
        assert source == original
    # If workflow releases an old approval, its frozen itinerary still belongs in history.
    released = deepcopy(reopened)
    del released["fixed_assignments"]["O22"]
    report = compare_strategies(released, opening_snapshot=opening, opening_plan=baseline, previous_snapshot=closed)
    row = report["strategies"]["cp_sat"]["orders"]["O22"]
    assert not row["locked"] and row["previously_approved"]["trip_id"] == "B-O22"
    assert row["trip_id"] == "A-O22"

    overwritten = deepcopy(reopened)
    overwritten["trips"]["B-O22"]["end"] += 1
    invalid = compare_strategies(overwritten, opening_snapshot=opening, opening_plan=baseline, previous_snapshot=closed)
    assert invalid["cp_sat_minus_greedy"] is None
    assert all(p["check_status"] == "invalid" and "B-O22" in p["error"] for p in invalid["strategies"].values())


def test_recorded_dispatch_actuals_and_later_releases_are_separate_from_forecasts():
    opening = load_scenario("dispatch_day")
    source = load_scenario("dispatch_day", minute=606)
    args = dict(opening_snapshot=opening, opening_plan=greedy_plan(opening))
    report = compare_strategies(source, **args)
    assert report["actuals_status"] == "recorded" and report["actuals"] == execution_ledger(source)
    assert report["actuals"]["totals"]["earned_revenue"] == 600
    for plan in report["strategies"].values():
        assert plan["forecast_rm"]["revenue"] > 600
        assert plan["orders"]["G2"]["opening"] is None and plan["orders"]["G2"]["delta_from_opening_rm"] is None
        assert plan["orders"]["G1"]["original_promise_minute"] == 580
    replay = compare_strategies(source, **args)
    assert replay["actuals"] == report["actuals"]
    assert all(p["plan_id"] == replay["strategies"][s]["plan_id"] for s, p in report["strategies"].items())


def test_versioned_ids_match_the_workflow_checked_pair():
    with closing(SharedDispatch("dispatch_day")) as day:
        opening = day.current_snapshot().planning_source
        checkpoint = day.advance_to(500)
        pair = day.compare_plans(checkpoint)
        report = compare_strategies(checkpoint.planning_source, opening_snapshot=opening,
                                    opening_plan=greedy_plan(opening), workflow_version=checkpoint.version)
        for name, live in (("greedy", pair.greedy), ("cp_sat", pair.optimized)):
            plan = report["strategies"][name]
            assert plan["plan_id"] == live.plan_id
            assert report["workflow_version"] == live.snapshot_version
            assert {k: r["trip_id"] for k, r in plan["orders"].items() if r["trip_id"]} == {
                item.order_id: item.trip_id for item in live.assignments}


def test_unavailable_incumbent_invalid_booking_and_unknown_micro_finances():
    opening = load_scenario("micro")
    args = dict(opening_snapshot=opening, opening_plan=greedy_plan(opening))
    source = load_scenario(500)
    report = compare_strategies(source, policy=PlanningPolicy(time_limit_seconds=0), **args)
    greedy, cp = report["strategies"].values()
    assert greedy["check_status"] == "valid" and report["cp_sat_minus_greedy"] is None
    assert greedy["forecast_rm"] == {"revenue": None, "order_contribution": None, "modelled_loss": 75}
    assert cp["check_status"] == "no_result" and cp["plan_id"] is None and cp["error"]
    source["fixed_assignments"] = {"F": "missing-trip"}
    failed = compare_strategies(source, **args)
    assert failed["cp_sat_minus_greedy"] is None
    for plan in failed["strategies"].values():
        assert plan["check_status"] == "invalid" and plan["plan_id"] is None
        assert "missing-trip" in plan["error"] and "forecast_rm" not in plan
    with pytest.raises(ValueError, match="opening plan"):
        compare_strategies(source, opening_snapshot=opening, opening_plan={**args["opening_plan"], "total_cost": -1})


def test_both_strategies_receive_the_selected_service_policy():
    opening = load_scenario("micro")
    source = load_scenario(500)
    source["orders"]["U"]["unscheduled_cost"] = 1
    args = dict(opening_snapshot=opening, opening_plan=greedy_plan(opening))
    for policy, misses in (("mandatory_first", 0), ("minimize_loss", 1)):
        report = compare_strategies(source, policy=policy, **args)
        assert report["policy"] == policy
        for plan in report["strategies"].values():
            assert plan["mandatory_misses"] == misses and check_plan(source, plan) == []
