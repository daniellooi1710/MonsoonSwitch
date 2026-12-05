"""Lexicographic CP-SAT recovery planner for predefined direct trips."""

from collections import defaultdict
from math import floor, isfinite
from time import monotonic

from ortools.sat.python import cp_model

from .contracts import (
    OrderDecision,
    Outcome,
    PlanningPolicy,
    PlanResult,
    PlanStatus,
    Reason,
    Snapshot,
    SolveStage,
)
from .eligibility import eligible_trips, resource_windows
from .explanations import explain_skips
from .ledger import cohort_ledger, scheduled_decision, unscheduled_decision


def solve(
    snapshot: Snapshot, policy: PlanningPolicy = PlanningPolicy(), *,
    time_limit_seconds: float | None = None,
) -> PlanResult:
    """Minimise mandatory misses, loss in RM, then changes and extra trips."""
    started = monotonic()
    limit = policy.time_limit_seconds if time_limit_seconds is None else time_limit_seconds
    if not isfinite(limit) or limit < 0:
        raise ValueError("time limit must be finite and nonnegative")
    model = cp_model.CpModel()
    fixed = snapshot.fixed_approvals
    fixed_ids = {decision.order_id for decision in fixed}
    orders = {order.id: order for order in snapshot.orders if order.id not in fixed_ids}
    previous_trips = {order.previous_trip_id for order in orders.values() if order.previous_trip_id is not None}
    eligibility = eligible_trips(snapshot)
    choices = defaultdict(list)
    uses_by_trip = defaultdict(list)
    sku_draws = defaultdict(list)
    resource_intervals = defaultdict(list)
    misses = []
    costs = []
    tie_break = []

    for candidate in eligibility.eligible:
        order = orders[candidate.order_id]
        selected = model.new_bool_var(f"trip[{order.id},{candidate.id}]")
        uses_by_trip[candidate.id].append(selected)
        decision = scheduled_decision(order, candidate)
        choices[order.id].append((selected, decision))
        for sku, quantity in order.sku_quantities.items():
            sku_draws[candidate.hub_id, sku].append((candidate.load_start, quantity * selected))
        for kind, resource_id, window in resource_windows(candidate):
            interval = model.new_optional_fixed_size_interval_var(
                window.start, window.end - window.start, selected,
                f"{kind}[{order.id},{candidate.id}]",
            )
            resource_intervals[kind, resource_id].append(interval)

    rejected_reasons = defaultdict(dict)
    for rejection in eligibility.rejected:
        rejected_reasons[rejection.order_id].update(dict.fromkeys(rejection.reasons))

    for order in orders.values():
        unscheduled = model.new_bool_var(f"unscheduled[{order.id}]")
        reasons = (Reason.NOT_ALLOCATED,) if choices[order.id] else (
            tuple(rejected_reasons[order.id]) or (Reason.NO_CANDIDATE,)
        )
        choices[order.id].append((unscheduled, unscheduled_decision(order, reasons)))
        model.add_exactly_one(selected for selected, _ in choices[order.id])
        for selected, decision in choices[order.id]:
            if decision.mandatory_on_time_miss:
                misses.append(selected)
            costs.append(decision.costs.total_rm * selected)
            changed = order.previous_trip_id is not None and order.previous_trip_id != decision.trip_id
            extra = decision.trip_id is not None and decision.trip_id not in previous_trips
            tie_break.append((int(changed) * (len(orders) + 1) + int(extra)) * selected)

    for uses in uses_by_trip.values():
        model.add_at_most_one(uses)
    for (hub_id, sku), draws in sku_draws.items():
        hub = snapshot.hubs[hub_id]
        # Stock can drop at candidate loads or reserved draws. Check the
        # worst consumption before each receipt and after the final load.
        checkpoints = {max(minute for minute, _ in draws)}
        checkpoints.update(r.minute - 1 for r in hub.replenishments if r.confirmed and r.sku == sku)
        checkpoints.update(r.minute for r in hub.stock_reservations if r.sku == sku)
        for checkpoint in sorted(checkpoints):
            used = sum(draw for minute, draw in draws if minute <= checkpoint)
            model.add(used <= hub.stock_at(sku, checkpoint))
    for intervals in resource_intervals.values():
        model.add_no_overlap(intervals)

    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1

    def selected_decisions() -> tuple[OrderDecision, ...]:
        return tuple(
            decision
            for order_id in orders
            for selected, decision in choices[order_id]
            if solver.boolean_value(selected)
        )

    objectives = []
    if policy.protect_mandatory_on_time:
        objectives.append(("mandatory_misses", sum(misses)))
    objectives.extend([("incremental_loss_rm", sum(costs)), ("changes_and_extra_trips", sum(tie_break))])
    stages = []
    decisions = ()
    status = PlanStatus.NO_RESULT
    all_stages_proven = True
    for index, (name, expression) in enumerate(objectives):
        model.minimize(expression)
        remaining = max(0.0, started + limit - monotonic())
        # Reserve time for financial optimisation even when the first stage
        # can only give an incumbent. Its status scopes every later bound.
        solver.parameters.max_time_in_seconds = remaining * 0.45 if name == "mandatory_misses" else remaining
        code = solver.solve(model)
        usable = code in (cp_model.OPTIMAL, cp_model.FEASIBLE)
        bound = floor(solver.best_objective_bound) if usable else None
        stages.append(SolveStage(name, solver.status_name(code), bound, solver.value(expression) if usable else None))
        if not usable:
            break
        # The previous incumbent remains feasible at the next stage. Supply it
        # as a complete assignment hint under the newly fixed objective.
        candidate_plan = selected_decisions()
        if status == PlanStatus.FEASIBLE and code == cp_model.FEASIBLE:
            if solver.value(expression) > previous_hint_value:
                break
        decisions = candidate_plan
        status = PlanStatus.FEASIBLE
        if code != cp_model.OPTIMAL:
            all_stages_proven = False
            if name != "mandatory_misses":
                break
        if index + 1 < len(objectives):
            model.add(expression == solver.value(expression))
            previous_hint_value = solver.value(objectives[index + 1][1])
            model.clear_hints()
            for options in choices.values():
                for selected, _ in options:
                    model.add_hint(selected, solver.value(selected))
    else:
        if all_stages_proven and not eligibility.limited_order_ids:
            status = PlanStatus.OPTIMAL

    usable = status != PlanStatus.NO_RESULT
    decisions = explain_skips(snapshot, decisions, choices, policy)
    incremental_cost = sum(d.costs.total_rm for d in decisions) if usable else None
    all_decisions = fixed + decisions
    scheduled = [d for d in all_decisions if d.outcome == Outcome.SCHEDULED]
    known_times = usable and all(d.late is not None for d in scheduled)

    def cohort_sum(values):
        amounts = tuple(values)
        return sum(amounts) if usable and None not in amounts else None

    return PlanResult(
        status=status,
        decisions=all_decisions,
        fixed_approvals=fixed,
        mandatory_on_time_misses=sum(d.mandatory_on_time_miss for d in all_decisions) if usable else None,
        incremental_cost_rm=incremental_cost,
        cohort_total_rm=incremental_cost + sum(d.costs.total_rm for d in fixed) if usable else None,
        solver_status=stages[-1].status,
        snapshot_version=snapshot.version,
        stages=tuple(stages),
        runtime_seconds=monotonic() - started,
        on_time_count=sum(d.late is False for d in scheduled) if known_times else None,
        late_count=sum(d.late is True for d in scheduled) if known_times else None,
        unscheduled_count=len(all_decisions) - len(scheduled) if usable else None,
        expected_revenue_rm=cohort_sum(d.expected_revenue_rm for d in all_decisions),
        expected_margin_rm=cohort_sum(d.expected_margin_rm for d in all_decisions),
        limited_order_ids=eligibility.limited_order_ids,
        committed_cost_rm=snapshot.committed_cost_rm,
        cohort_ledger_rm=cohort_ledger(all_decisions) if usable else None,
        changed_assignments=sum(orders[d.order_id].previous_trip_id is not None and
                                orders[d.order_id].previous_trip_id != d.trip_id for d in decisions) if usable else None,
        extra_trips=sum(d.trip_id is not None and d.trip_id not in previous_trips for d in decisions) if usable else None,
    )
