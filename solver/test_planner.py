from dataclasses import replace

import pytest
from ortools.sat.python import cp_model

from . import eligible_trips, solve
from .contracts import Hub, Outcome, PlanStatus, Reason, Replenishment, TimeWindow
from .example import three_order_snapshot


@pytest.mark.parametrize(
    ("scenario", "cohort", "incremental", "last_hub"),
    [("closure", 5300, 5300, None), ("reopened", 4400, 600, "A"), ("tentative", 5300, 1500, None)],
)
def test_three_order_example(scenario, cohort, incremental, last_hub):
    snapshot = three_order_snapshot(scenario)
    plan = solve(snapshot)

    assert plan.status == PlanStatus.OPTIMAL
    assert plan.mandatory_on_time_misses == 0
    assert plan.cohort_total_sen == cohort
    assert plan.incremental_cost_sen == incremental
    assert plan.fixed_approvals == snapshot.fixed_approvals
    assert [(d.order_id, d.trip_id) for d in plan.decisions] == [
        ("U", "D-early"), ("F", "B-shared"), ("L", "A-late" if last_hub else None),
    ]
    assert plan.snapshot_version == snapshot.version
    assert plan.on_time_count == 2
    assert plan.late_count == int(last_hub == "A")
    assert plan.decisions[-1].hub_id == last_hub
    assert plan.decisions[-1].costs.bundled_trip_and_late_sen == (600 if last_hub else 0)
    if not last_hub:
        assert plan.decisions[-1].reasons == (Reason.ECONOMICALLY_DOMINATED,)


def test_noon_estimate_never_clears_a_tentative_route():
    snapshot = three_order_snapshot("tentative")
    result = eligible_trips(snapshot)

    assert [trip.id for trip in result.eligible] == ["D-late"]
    assert [(item.trip_id, item.reasons) for item in result.rejected] == [
        ("A-late", (Reason.ORIGIN_UNUSABLE,)),
    ]


def test_accumulates_individual_reasons_from_the_snapshot():
    snapshot = three_order_snapshot("closure")
    order = replace(snapshot.orders[2], permits_late=False)
    trip = replace(snapshot.trips[4], capacity_units=0, arrival=851, return_minute=900)
    snapshot = replace(
        snapshot, orders=(order,), trips=(trip,), hubs={"D": Hub(False, {"water": 0})},
        accessible_destinations=frozenset(), trucks={"truck-D": (TimeWindow(600, 890),)},
        drivers={}, loading_slots={},
    )

    [rejection] = eligible_trips(snapshot).rejected
    assert set(rejection.reasons) == {
        Reason.ORIGIN_UNUSABLE, Reason.DESTINATION_INACCESSIBLE, Reason.INSUFFICIENT_STOCK,
        Reason.OUTSIDE_RECEIVING_WINDOW, Reason.LATE_NOT_PERMITTED, Reason.INSUFFICIENT_CAPACITY,
        Reason.TRUCK_UNAVAILABLE, Reason.DRIVER_UNAVAILABLE, Reason.LOADING_SLOT_UNAVAILABLE,
    }
    [decision] = solve(snapshot).decisions
    assert decision.outcome == Outcome.UNSCHEDULED
    assert decision.reasons == rejection.reasons


def test_shared_stock_and_mandatory_priority_over_cost():
    snapshot = three_order_snapshot("closure")
    mandatory = replace(snapshot.orders[0], unscheduled_cost_sen=0)
    optional = snapshot.orders[1]
    # Distinct trips and resources isolate the cumulative stock constraint.
    first, second = independent_b_trips(snapshot)
    snapshot = replace(
        snapshot, orders=(mandatory, optional), trips=(first, second),
        hubs={"B": Hub(True, {"water": 1})},
    )

    plan = solve(snapshot)
    first, second = plan.decisions
    assert plan.mandatory_on_time_misses == 0
    assert first.outcome == Outcome.SCHEDULED
    assert second.outcome == Outcome.UNSCHEDULED
    assert second.reasons == (Reason.RESOURCE_CONTENTION,)
    assert plan.incremental_cost_sen == 1000 + optional.unscheduled_cost_sen


def independent_b_trips(snapshot):
    first = snapshot.trips[0]
    second = replace(snapshot.trips[2], id="B-second", truck_id="truck-D",
                     driver_id="driver-D", loading_slot_id="bay-D")
    return first, second


@pytest.mark.parametrize("shared", ["truck_id", "driver_id", "loading_slot_id"])
def test_shared_resource_conflict_covers_loading_and_return(shared):
    snapshot = three_order_snapshot("closure")
    first, second = independent_b_trips(snapshot)
    load_start = 665 if shared == "loading_slot_id" else 710
    second = replace(
        second, load_start=load_start, depart=load_start + 5, arrival=720, return_minute=750,
    )
    second = replace(second, **{shared: getattr(first, shared)})
    order = replace(snapshot.orders[1], receiving_window=TimeWindow(690, 800), due_minute=750)
    snapshot = replace(
        snapshot, orders=(snapshot.orders[0], order), trips=(first, second),
    )

    assert eligible_trips(snapshot).eligible == (first, second)
    plan = solve(snapshot)
    assert plan.decisions[0].outcome == Outcome.SCHEDULED
    assert plan.decisions[1].reasons == (Reason.RESOURCE_CONTENTION,)


def test_no_incumbent_keeps_fixed_approvals():
    snapshot = three_order_snapshot("reopened")
    plan = solve(snapshot, time_limit_seconds=0)

    assert plan.status == PlanStatus.NO_RESULT
    assert plan.decisions == plan.fixed_approvals == snapshot.fixed_approvals
    assert plan.cohort_total_sen is None


def test_cost_stage_without_an_incumbent_keeps_the_priority_solution(monkeypatch):
    real_solve = cp_model.CpSolver.solve
    calls = 0

    def interrupt_cost_stage(self, model):
        nonlocal calls
        calls += 1
        if calls == 2:
            return cp_model.UNKNOWN
        return real_solve(self, model)

    monkeypatch.setattr(cp_model.CpSolver, "solve", interrupt_cost_stage)
    plan = solve(three_order_snapshot("closure"))

    assert plan.status == PlanStatus.FEASIBLE
    assert len(plan.decisions) == 3
    assert plan.mandatory_on_time_misses == 0


def test_shared_trip_id_serves_only_one_order_even_with_distinct_resources():
    snapshot = three_order_snapshot("closure")
    first, second = independent_b_trips(snapshot)
    snapshot = replace(snapshot, orders=snapshot.orders[:2],
                       trips=(first, replace(second, id=first.id)))
    plan = solve(snapshot)
    assert [d.order_id for d in plan.assignments] == ["U"]


def test_closure_approvals_are_carried_forward_exactly():
    closure = solve(three_order_snapshot("closure"))
    reopened = three_order_snapshot("reopened")
    assert reopened.fixed_approvals == closure.assignments
    assert reopened.trucks["truck-B"][-1].start == 735
    assert reopened.hubs["B"].stock["water"] == 2  # 4 opening, 1 locked, 1 approved


def test_answer_key_greedy_allocation_uses_same_inputs():
    snapshot = three_order_snapshot("closure")
    options = {(t.order_id, t.id): t for t in eligible_trips(snapshot).eligible}
    u_trip = options["U", "B-shared"]
    skipped_cost = sum(o.unscheduled_cost_sen for o in snapshot.orders if o.id in {"F", "L"})
    assert u_trip.trip_cost_sen + skipped_cost == 7500
    assert ("F", "B-shared") in options
    assert ("F", "D-early") not in options


@pytest.mark.parametrize(("receipt_minute", "confirmed", "count"),
                         [(661, True, 1), (660, True, 2), (660, False, 1)])
def test_stock_prefix_at_loading(receipt_minute, confirmed, count):
    snapshot = three_order_snapshot("closure")
    hub = Hub(True, {"water": 1}, (Replenishment("water", 1, receipt_minute, confirmed),))
    snapshot = replace(snapshot, orders=snapshot.orders[:2], trips=independent_b_trips(snapshot),
                       hubs={"B": hub})
    assert len(eligible_trips(snapshot).eligible) == 2
    assert len(solve(snapshot).assignments) == count


def test_loading_weight_volume_and_confirmed_window_checks():
    snapshot = three_order_snapshot("closure")
    order = replace(snapshot.orders[0], receiving_window=None, load_units=3,
                    weight_g=2000, volume_ml=1000)
    trip = replace(snapshot.trips[0], capacity_units=4, capacity_weight_g=1999, capacity_volume_ml=999)
    hub = replace(snapshot.hubs["B"], base_loading_minutes=9, cartons_per_minute=2)
    snapshot = replace(snapshot, orders=(order,), trips=(trip,), hubs={"B": hub})
    [rejection] = eligible_trips(snapshot).rejected
    assert set(rejection.reasons) == {
        Reason.INSUFFICIENT_CAPACITY, Reason.LOADING_TIME_INSUFFICIENT, Reason.RECEIVING_WINDOW_UNCONFIRMED,
    }


def test_confirmed_access_effective_after_loading_still_blocks_trip():
    snapshot = three_order_snapshot("reopened")
    hub = replace(snapshot.hubs["A"], access_from_minute=736)
    result = eligible_trips(replace(snapshot, hubs={**snapshot.hubs, "A": hub}))
    assert [t.id for t in result.eligible] == ["D-late"]


def test_only_unbundled_late_charge_is_added():
    snapshot = three_order_snapshot("reopened")
    order = replace(snapshot.orders[0], late_charge_sen=125)
    bundled = solve(replace(snapshot, orders=(order,)))
    assert bundled.incremental_cost_sen == 600
    separate = replace(snapshot.trips[1], trip_cost_sen=475, includes_late_charge=False)
    plan = solve(replace(snapshot, orders=(order,), trips=(separate,)))
    assert plan.incremental_cost_sen == 600
    assert plan.decisions[-1].costs.late_sen == 125


def test_equal_cost_retains_previous_trip():
    snapshot = three_order_snapshot("closure")
    order = replace(snapshot.orders[0], previous_trip_id="D-early")
    first, second = snapshot.trips[:2]
    snapshot = replace(snapshot, orders=(order,), trips=(first, replace(second, trip_cost_sen=1000)))
    assert solve(snapshot).assignments[0].trip_id == "D-early"
