"""Temporary deterministic planners for the synthetic workflow handoff fixture."""

from collections import defaultdict

from ortools.sat.python import cp_model

from .models import Assignment, PlanningSnapshot, PlanResult, PlanTotals, Policy, TripOption
from .store import WorkflowError


def _result(snapshot: PlanningSnapshot, selected: list[TripOption], strategy, status) -> PlanResult:
    fixed = {item.order_id: item.trip_id for item in snapshot.fixed_approvals}
    fixed_trips = [trip for trip in snapshot.candidate_trips if fixed.get(trip.order_id) == trip.trip_id]
    used = {trip.order_id: trip for trip in (*fixed_trips, *selected)}
    on_time = {
        order.order_id for order in snapshot.orders
        if order.order_id in used and used[order.order_id].arrival_minute <= order.sla_minute
    }
    skipped = tuple(order.order_id for order in snapshot.orders if order.order_id not in used)
    return PlanResult(
        snapshot_version=snapshot.version, scenario_id=snapshot.scenario_id, strategy=strategy, status=status,
        assignments=tuple(Assignment(order_id=trip.order_id, trip_id=trip.trip_id, arrival_minute=trip.arrival_minute)
                          for trip in used.values()),
        skipped_order_ids=skipped,
        totals=PlanTotals(
            total_cost_rm=sum(trip.cost_rm for trip in used.values()) + sum(
                order.unassigned_cost_rm for order in snapshot.orders if order.order_id not in used
            ),
            new_assignment_cost_rm=sum(trip.cost_rm for trip in selected), on_time=len(on_time),
            late=len(used) - len(on_time), unassigned=len(skipped),
            mandatory_misses=sum(order.mandatory and order.order_id not in on_time for order in snapshot.orders),
        ),
    )


def greedy_plan(snapshot: PlanningSnapshot, policy: Policy) -> PlanResult:
    available = snapshot.available_resources()
    selected = []
    for order in sorted(snapshot.open_orders, key=lambda order: not order.mandatory):
        options = sorted(
            (trip for trip in snapshot.trips if trip.order_id == order.order_id),
            key=lambda trip: (policy == "mandatory_first" and order.mandatory and trip.arrival_minute > order.sla_minute,
                              trip.cost_rm, trip.trip_id),
        )
        for trip in options:
            mandatory_on_time = policy == "mandatory_first" and order.mandatory and trip.arrival_minute <= order.sla_minute
            if trip.cost_rm >= order.unassigned_cost_rm and not mandatory_on_time:
                continue
            required = snapshot.required_resources(trip)
            if all(quantity <= available[key] for key, quantity in required.items()):
                for key, quantity in required.items():
                    available[key] -= quantity
                selected.append(trip)
                break
    return _result(snapshot, selected, "greedy", "FEASIBLE")


def solve(snapshot: PlanningSnapshot, policy: Policy) -> PlanResult:
    model = cp_model.CpModel()
    choices = [model.new_bool_var(f"use_{index}") for index, _ in enumerate(snapshot.trips)]
    by_order = defaultdict(list)
    by_resource = defaultdict(list)
    for trip, choice in zip(snapshot.trips, choices):
        by_order[trip.order_id].append((trip, choice))
        for key, quantity in snapshot.required_resources(trip).items():
            by_resource[key].append(quantity * choice)
    for key, capacity in snapshot.available_resources().items():
        if key in by_resource:
            model.add(sum(by_resource[key]) <= capacity)

    misses = []
    costs = [trip.cost_rm * choice for trip, choice in zip(snapshot.trips, choices)]
    for index, order in enumerate(snapshot.open_orders):
        skip = model.new_bool_var(f"skip_{index}")
        options = by_order[order.order_id]
        model.add_exactly_one([skip, *(choice for _, choice in options)])
        costs.append(order.unassigned_cost_rm * skip)
        if order.mandatory:
            misses.extend([skip, *(choice for trip, choice in options if trip.arrival_minute > order.sla_minute)])

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = 1.0
    selected = None
    if policy == "mandatory_first" and misses:
        model.minimize(sum(misses))
        status = solver.solve(model)
        if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            selected = [trip for trip, choice in zip(snapshot.trips, choices) if solver.boolean_value(choice)]
        if status != cp_model.OPTIMAL:
            if selected is None:
                raise WorkflowError(f"The optimizer returned {solver.status_name(status)} before finding a feasible plan.")
            return _result(snapshot, selected, "cp_sat", "FEASIBLE")
        model.add(sum(misses) == solver.value(sum(misses)))

    model.minimize(sum(costs))
    status = solver.solve(model)
    if status in (cp_model.FEASIBLE, cp_model.OPTIMAL):
        selected = [trip for trip, choice in zip(snapshot.trips, choices) if solver.boolean_value(choice)]
    if selected is None:
        raise WorkflowError(f"The optimizer returned {solver.status_name(status)} before finding a feasible plan.")
    return _result(snapshot, selected, "cp_sat", "OPTIMAL" if status == cp_model.OPTIMAL else "FEASIBLE")
