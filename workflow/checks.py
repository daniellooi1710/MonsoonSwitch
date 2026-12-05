"""Validate candidate assignments and recompute the fixture ledger independently."""

from .models import ApprovalPlan, CheckResult, PlanningSnapshot, PlanResult, PlanTotals


def check_plan(snapshot: PlanningSnapshot, plan: ApprovalPlan) -> CheckResult:
    if plan.snapshot_version != snapshot.version or (
        plan.scenario_id is not None and plan.scenario_id != snapshot.scenario_id
    ):
        return CheckResult(valid=False, errors=("Plan belongs to a different snapshot.",))

    eligible = {(trip.order_id, trip.trip_id): trip for trip in snapshot.trips}
    fixed = {assignment.order_id: assignment for assignment in snapshot.fixed_approvals}
    available = snapshot.available_resources()
    chosen = set()
    errors = []
    for assignment in plan.assignments:
        order_id, trip_id = assignment.order_id, assignment.trip_id
        if order_id in chosen:
            errors.append(f"A plan must assign each order at most once ({order_id}).")
            continue
        chosen.add(order_id)
        if order_id in fixed:
            existing = fixed[order_id]
            if (trip_id, assignment.arrival_minute) != (existing.trip_id, existing.arrival_minute):
                errors.append(f"Order {order_id} already has a valid approval.")
            continue
        trip = eligible.get((order_id, trip_id))
        if trip is None or assignment.arrival_minute != trip.arrival_minute:
            errors.append(f"Trip {trip_id} is no longer eligible for order {order_id} at that arrival time.")
            continue
        required = snapshot.required_resources(trip)
        if any(quantity > available[resource_id] for resource_id, quantity in required.items()):
            errors.append(f"The plan exceeds resources for trip {trip_id}.")
            continue
        for resource_id, quantity in required.items():
            available[resource_id] -= quantity

    if isinstance(plan, PlanResult) and not errors:
        assigned = {**fixed, **{item.order_id: item for item in plan.assignments}}
        costs = {(trip.order_id, trip.trip_id): trip.cost_rm for trip in snapshot.candidate_trips}
        total_cost = new_cost = on_time = late = mandatory_misses = 0
        skipped = set()
        for order in snapshot.orders:
            assignment = assigned.get(order.order_id)
            if assignment is None:
                skipped.add(order.order_id)
                total_cost += order.unassigned_cost_rm
                mandatory_misses += int(order.mandatory)
                continue
            cost = costs[order.order_id, assignment.trip_id]
            total_cost += cost
            if order.order_id not in fixed:
                new_cost += cost
            if assignment.arrival_minute <= order.sla_minute:
                on_time += 1
            else:
                late += 1
                mandatory_misses += int(order.mandatory)
        if skipped != set(plan.skipped_order_ids) or len(skipped) != len(plan.skipped_order_ids):
            errors.append("Skipped order IDs disagree with the assignments.")
        if plan.totals != PlanTotals(
            total_cost_rm=total_cost, new_assignment_cost_rm=new_cost, on_time=on_time,
            late=late, unassigned=len(skipped), mandatory_misses=mandatory_misses,
        ):
            errors.append("Plan totals disagree with the verified assignments and fixture costs.")

    return CheckResult(valid=not errors, errors=tuple(errors))
