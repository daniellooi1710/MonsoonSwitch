"""Explain skipped orders by comparing each candidate with the chosen allocation."""

from collections import defaultdict
from dataclasses import replace

from .contracts import Outcome, Reason
from .eligibility import resource_windows


def _conflicts(snapshot, option, assignments):
    trip = option.chosen_trip
    windows = resource_windows(trip)
    loads = [(trip.load_start, option.order_inputs.sku_quantities)]
    for assignment in assignments:
        other = assignment.chosen_trip
        if other.id == trip.id:
            return True
        for (_, resource, window), (_, used, busy) in zip(windows, resource_windows(other)):
            if resource == used and window.start < busy.end and busy.start < window.end:
                return True
        if other.hub_id == trip.hub_id:
            loads.append((other.load_start, assignment.order_inputs.sku_quantities))
    used_stock = {}
    hub = snapshot.hubs[trip.hub_id]
    reserved_skus = defaultdict(dict)
    for reservation in hub.stock_reservations:
        reserved_skus[reservation.minute][reservation.sku] = 0
    loads.extend(reserved_skus.items())
    for minute, quantities in sorted(loads, key=lambda load: load[0]):
        for sku, quantity in quantities.items():
            used_stock[sku] = used_stock.get(sku, 0) + quantity
            if used_stock[sku] > hub.stock_at(sku, minute):
                return True
    return False


def explain_skips(snapshot, decisions, choices, policy):
    # Only newly selected trips draw from this residual snapshot.
    assignments = [d for d in decisions if d.outcome == Outcome.SCHEDULED]
    explained = []
    for decision in decisions:
        if decision.reasons != (Reason.NOT_ALLOCATED,):
            explained.append(decision)
            continue
        reasons = []
        for _, option in choices[decision.order_id]:
            if option.chosen_trip is None:
                continue
            protects_service = (policy.protect_mandatory_on_time and decision.mandatory_on_time_miss
                                and not option.mandatory_on_time_miss)
            if not protects_service and option.costs.total_rm > decision.costs.total_rm:
                reasons.append(Reason.ECONOMICALLY_DOMINATED)
            elif _conflicts(snapshot, option, assignments):
                reasons.append(Reason.RESOURCE_CONTENTION)
            else:
                reasons.append(Reason.NOT_ALLOCATED)
        explained.append(replace(decision, reasons=tuple(dict.fromkeys(reasons))))
    return tuple(explained)
