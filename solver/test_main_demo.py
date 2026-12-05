from dataclasses import replace

import pytest
from ortools.sat.python import cp_model

from . import eligible_trips, solve
from .contracts import DepartureSlot, PlanStatus, Reason
from .demo import demo_snapshot
from .example import three_order_snapshot
from .generation import generate_direct_trips


@pytest.mark.parametrize("scenario", ["normal", "disrupted"])
def test_two_depot_scenarios(scenario):
    snapshot = demo_snapshot(scenario)
    plan = solve(snapshot, time_limit_seconds=15)
    assert plan.status == PlanStatus.OPTIMAL
    assert len(plan.decisions) == len({d.order_id for d in plan.decisions}) == 32
    assert plan.cohort_total_sen == sum(d.costs.total_sen for d in plan.decisions)
    assert sum(plan.cohort_ledger_sen.values()) == plan.cohort_total_sen
    assert plan.stages[1].lower_bound == plan.incremental_cost_sen
    for d in plan.assignments:
        trip = d.chosen_trip
        route = snapshot.routes[trip.route_id]
        assert d.order_inputs.id == trip.order_id
        assert trip.depart + route.outbound_minutes == trip.site_arrival <= trip.arrival
        assert trip.arrival + d.order_inputs.service_minutes == trip.service_end
        assert trip.service_end + route.return_minutes == trip.return_minute
        assert trip.capacity_weight_g >= d.order_inputs.weight_g
        assert trip.capacity_volume_ml >= d.order_inputs.volume_ml
    if scenario == "normal":
        assert plan.on_time_count == 32
        assert plan.mandatory_on_time_misses == 0
    else:
        assert 0 < plan.unscheduled_count < 32
        assert all(d.hub_id == "B" for d in plan.assignments)
        assert any(Reason.RESOURCE_CONTENTION in d.reasons for d in plan.skipped_orders)


def test_direct_generation_and_no_duplicate_trip_charge():
    snapshot = demo_snapshot("normal")
    order = snapshot.orders[0]
    route_id = f"A/{order.destination_id}"
    route = snapshot.routes[route_id]
    slot = DepartureSlot("A", 570, ("A-T0", "A-T1"), ("A-D0", "A-D1"), ("A-bay0", "A-bay1"))
    snapshot = replace(snapshot, orders=(order,), routes={route_id: route},
                       direct_trips=replace(snapshot.direct_trips, slots=(slot,)))
    trips = tuple(generate_direct_trips(snapshot))
    assert len(trips) == len({t.id for t in trips}) == 8
    assert eligible_trips(snapshot).eligible == trips
    plan = solve(snapshot)
    [decision] = plan.assignments
    trip = decision.chosen_trip
    vehicle = snapshot.direct_trips.vehicles[trip.truck_id]
    driver_rate = snapshot.direct_trips.driver_sen_per_minute[trip.driver_id]
    assert trip.load_start == 570 - 5 - (order.load_units + 3) // 4
    expected = (vehicle.activation_sen + route.round_trip_km * vehicle.distance_sen_per_km
                + route.toll_sen + (trip.return_minute - trip.load_start) * driver_rate
                + order.load_units * snapshot.hubs["A"].loading_sen_per_carton)
    assert trip.trip_cost_sen == expected
    assert decision.costs.trip_items.activation_sen == vehicle.activation_sen
    assert decision.costs.total_sen == plan.cohort_total_sen == expected
    assert plan.committed_cost_sen == 900


@pytest.mark.parametrize("index", [0, 1])
def test_cancellation_and_deferral_use_only_lost_contribution(index):
    snapshot = demo_snapshot("normal")
    order = snapshot.orders[index]
    plan = solve(replace(snapshot, orders=(order,), direct_trips=None))
    [decision] = plan.skipped_orders
    ledger = order.economics
    expected_loss = (ledger.gross_revenue_sen - ledger.avoidable_cost_sen
                     - ledger.retained_margin_if_unscheduled_sen)
    assert decision.reasons == (Reason.NO_CANDIDATE,)
    assert decision.costs.lost_contribution_sen == expected_loss
    assert plan.expected_revenue_sen == ledger.retained_revenue_if_unscheduled_sen
    assert plan.expected_margin_sen == ledger.retained_margin_if_unscheduled_sen
    assert plan.incremental_cost_sen == (expected_loss + ledger.missed_penalty_sen +
                                         ledger.reschedule_sen + ledger.admin_sen + ledger.spoilage_sen)


def test_candidate_limit_does_not_report_global_proof_or_infeasibility():
    snapshot = replace(three_order_snapshot("closure"), max_candidates_per_order=1)
    eligibility = eligible_trips(snapshot)
    assert eligibility.limited_order_ids == ("U",)
    plan = solve(snapshot)
    assert plan.status == PlanStatus.FEASIBLE
    assert plan.limited_order_ids == ("U",)
    assert plan.stages[1].lower_bound == plan.incremental_cost_sen == 7500
    assert plan.decisions[1].reasons == (Reason.RESOURCE_CONTENTION,)


def test_missing_travel_data_only_rejects_affected_options():
    snapshot = demo_snapshot("normal")
    order = snapshot.orders[4]  # Its normal depot B has the required stock.
    a, b = f"A/{order.destination_id}", f"B/{order.destination_id}"
    snapshot = replace(snapshot, orders=(order,), routes={
        a: replace(snapshot.routes[a], return_minutes=None), b: snapshot.routes[b],
    })
    screened = eligible_trips(snapshot)
    assert screened.eligible and all(t.hub_id == "B" for t in screened.eligible)
    assert any(r.reasons == (Reason.TRAVEL_TIME_UNKNOWN,) for r in screened.rejected)


def test_secondary_search_after_unproven_primary_reports_conditional_result(monkeypatch):
    solve_stage = cp_model.CpSolver.solve
    first = True

    def return_incumbent(self, model):
        nonlocal first
        code = solve_stage(self, model)
        if first:
            first = False
            return cp_model.FEASIBLE
        return code

    monkeypatch.setattr(cp_model.CpSolver, "solve", return_incumbent)
    plan = solve(three_order_snapshot("closure"))
    assert plan.status == PlanStatus.FEASIBLE
    assert plan.stages[0].status == "FEASIBLE"
    assert plan.stages[0].incumbent_value == plan.mandatory_on_time_misses
    assert plan.stages[1].objective == "incremental_loss_sen"
    assert plan.incremental_cost_sen == 5300
