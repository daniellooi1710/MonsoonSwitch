"""Single source of pricing for candidate ranking and CP-SAT objective terms."""

from collections import Counter
from dataclasses import fields

from .contracts import CostBreakdown, Order, OrderDecision, Outcome, Trip


def cohort_ledger(decisions):
    """Flat additive items for the UI; bundled micro quotes stay intact."""
    totals = Counter()
    for decision in decisions:
        costs = decision.costs
        for item in fields(costs):
            if item.name != "trip_items":
                totals[item.name] += getattr(costs, item.name)
        if costs.trip_items is not None:
            for item in fields(costs.trip_items):
                totals[item.name] += getattr(costs.trip_items, item.name)
    return dict(totals)


def scheduled_cost(order: Order, trip: Trip) -> CostBreakdown:
    late = trip.arrival > order.due_minute
    if trip.includes_late_charge:
        if trip.charges is not None:
            raise ValueError("A bundled quote must be supplied as one amount")
        return CostBreakdown(bundled_trip_and_late_rm=trip.trip_cost_rm)
    late_rm = order.late_charge_rm if late else 0
    if trip.charges is not None:
        if trip.trip_cost_rm is not None and trip.trip_cost_rm != trip.charges.total_rm:
            raise ValueError(f"Trip quote differs from its items for {trip.id}")
        return CostBreakdown(trip_items=trip.charges, late_rm=late_rm)
    return CostBreakdown(trip_rm=trip.trip_cost_rm, late_rm=late_rm)


def scheduled_decision(order: Order, trip: Trip) -> OrderDecision:
    economics = order.economics
    late = trip.arrival > order.due_minute
    return OrderDecision(
        order_id=order.id, outcome=Outcome.SCHEDULED, trip_id=trip.id, hub_id=trip.hub_id,
        arrival_minute=trip.arrival, late=late, mandatory_on_time_miss=late and order.mandatory_on_time,
        costs=scheduled_cost(order, trip), chosen_trip=trip, order_inputs=order,
        expected_revenue_rm=economics.gross_revenue_rm if economics else order.delivery_revenue_rm,
        expected_margin_rm=economics.margin_rm if economics else order.delivery_margin_rm,
    )


def unscheduled_decision(order: Order, reasons) -> OrderDecision:
    economics = order.economics
    if economics is None:
        if order.unscheduled_cost_rm is None:
            raise ValueError(f"Missing unscheduled loss for {order.id}")
        costs = CostBreakdown(unscheduled_rm=order.unscheduled_cost_rm)
        revenue, margin = order.deferred_revenue_rm, order.deferred_margin_rm
    else:
        revenue = economics.retained_revenue_if_unscheduled_rm
        margin = economics.retained_margin_if_unscheduled_rm
        if order.unscheduled_action == "cancellation" and (revenue or margin):
            raise ValueError(f"Cancelled order {order.id} must have zero retained revenue and margin")
        costs = CostBreakdown(
            lost_contribution_rm=economics.margin_rm - margin,
            missed_penalty_rm=economics.missed_penalty_rm,
            reschedule_rm=economics.reschedule_rm, admin_rm=economics.admin_rm,
            spoilage_rm=economics.spoilage_rm,
        )
        if order.unscheduled_cost_rm is not None and order.unscheduled_cost_rm != costs.total_rm:
            raise ValueError(f"Unscheduled loss differs from its items for {order.id}")
    return OrderDecision(
        order_id=order.id, outcome=Outcome.UNSCHEDULED, order_inputs=order,
        mandatory_on_time_miss=order.mandatory_on_time, costs=costs, reasons=reasons,
        unscheduled_action=order.unscheduled_action,
        expected_revenue_rm=revenue, expected_margin_rm=margin,
    )
