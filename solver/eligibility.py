"""Candidate checks shared by recovery allocators."""

from collections import defaultdict
from itertools import chain

from .generation import direct_candidates
from .ledger import scheduled_cost
from .contracts import (
    CandidateRejection,
    EligibilityResult,
    Reason,
    RouteStatus,
    Snapshot,
    TimeWindow,
    Trip,
)


def resource_windows(trip: Trip) -> tuple[tuple[Reason, str, TimeWindow], ...]:
    """Return resource IDs and the intervals reserved by this trip."""
    round_trip = TimeWindow(trip.load_start, trip.return_minute)
    loading = TimeWindow(trip.load_start, trip.depart)
    return (
        (Reason.TRUCK_UNAVAILABLE, trip.truck_id, round_trip),
        (Reason.DRIVER_UNAVAILABLE, trip.driver_id, round_trip),
        (Reason.LOADING_SLOT_UNAVAILABLE, trip.loading_slot_id, loading),
    )


def residual_windows(shift: TimeWindow, occupied: list[TimeWindow]) -> tuple[TimeWindow, ...]:
    """Subtract half-open bookings from a resource's shift."""
    start = shift.start
    free = []
    for interval in sorted(occupied, key=lambda window: window.start):
        if interval.start >= shift.end:
            break
        if start < interval.start:
            free.append(TimeWindow(start, interval.start))
        start = max(start, interval.end)
    if start < shift.end:
        free.append(TimeWindow(start, shift.end))
    return tuple(free)


def _covers(windows: tuple[TimeWindow, ...], needed: TimeWindow) -> bool:
    covered_until = needed.start
    for window in sorted(windows, key=lambda window: window.start):
        if window.start > covered_until:
            return False
        covered_until = max(covered_until, window.end)
        if covered_until >= needed.end:
            return True
    return False


def eligible_trips(snapshot: Snapshot) -> EligibilityResult:
    """Evaluate individual open-order candidates against net availability.

    Candidates for fixed approvals are ignored. An unknown order ID indicates
    a malformed snapshot. Aggregate contention is resolved by the allocator.
    """
    orders = {order.id: order for order in snapshot.orders}
    fixed_ids = {decision.order_id for decision in snapshot.fixed_approvals}
    fixed_trip_ids = {decision.trip_id for decision in snapshot.fixed_approvals}
    availability = {
        Reason.TRUCK_UNAVAILABLE: snapshot.trucks,
        Reason.DRIVER_UNAVAILABLE: snapshot.drivers,
        Reason.LOADING_SLOT_UNAVAILABLE: snapshot.loading_slots,
    }
    limit = snapshot.max_candidates_per_order
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("max_candidates_per_order must be a positive integer")
    eligible = []
    rejected = []
    seen = set()
    for trip in chain(snapshot.trips, direct_candidates(snapshot)):
        if isinstance(trip, CandidateRejection):
            rejected.append(trip)
            continue
        if trip.order_id in fixed_ids:
            continue
        key = (trip.order_id, trip.id)
        if key in seen:
            raise ValueError(f"Duplicate candidate pair {key}")
        seen.add(key)
        order = orders[trip.order_id]
        reasons = []
        if trip.id in fixed_trip_ids:
            reasons.append(Reason.TRIP_ALREADY_APPROVED)
        hub = snapshot.hubs.get(trip.hub_id)
        if (hub is None or not hub.usable or trip.load_start < hub.access_from_minute
            or (hub.outbound_windows is not None and not _covers(
                hub.outbound_windows, TimeWindow(trip.load_start, trip.depart + 1)
            ))
            or (hub.inbound_windows is not None and not _covers(
                hub.inbound_windows, TimeWindow(trip.return_minute, trip.return_minute + 1)
            ))):
            reasons.append(Reason.ORIGIN_UNUSABLE)
        if hub is not None and any(
            hub.stock_at(sku, trip.load_start) < quantity
            for sku, quantity in order.sku_quantities.items()
        ):
            reasons.append(Reason.INSUFFICIENT_STOCK)
        route = snapshot.routes.get(trip.route_id)
        if (
            route is None
            or route.hub_id != trip.hub_id
            or route.destination_id != order.destination_id
            or route.status != RouteStatus.CLEAR
            or trip.depart < route.clear_from_minute
        ):
            reasons.append(Reason.ROUTE_UNAVAILABLE)
        if order.destination_id not in snapshot.accessible_destinations:
            reasons.append(Reason.DESTINATION_INACCESSIBLE)
        if not (
            max(0, snapshot.now_minute) <= trip.load_start < trip.depart
            <= trip.arrival <= trip.return_minute <= 1440
            and (trip.site_arrival is None or trip.depart <= trip.site_arrival <= trip.arrival)
            and (trip.service_end is None or trip.arrival <= trip.service_end <= trip.return_minute)
        ):
            reasons.append(Reason.INVALID_TRIP_TIMES)
        else:
            if hub is not None:
                required = hub.loading_minutes(order.load_units)
                if trip.depart - trip.load_start < required:
                    reasons.append(Reason.LOADING_TIME_INSUFFICIENT)
            for reason, resource_id, window in resource_windows(trip):
                if not _covers(availability[reason].get(resource_id, ()), window):
                    reasons.append(reason)
        if order.receiving_window is None:
            reasons.append(Reason.RECEIVING_WINDOW_UNCONFIRMED)
        elif not order.receiving_window.start <= trip.arrival <= order.receiving_window.end:
            reasons.append(Reason.OUTSIDE_RECEIVING_WINDOW)
        if trip.arrival > order.due_minute and not order.permits_late:
            reasons.append(Reason.LATE_NOT_PERMITTED)
        if (trip.trip_cost_rm is None and trip.charges is None) or (
            trip.arrival > order.due_minute and not trip.includes_late_charge and order.late_charge_rm is None
        ):
            reasons.append(Reason.COST_UNKNOWN)
        capacities = ((trip.capacity_weight_g, order.weight_g), (trip.capacity_volume_ml, order.volume_ml))
        if any(capacity is not None and needed is None for capacity, needed in capacities):
            reasons.append(Reason.CAPACITY_UNKNOWN)
        if trip.capacity_units < order.load_units or any(
            capacity < needed for capacity, needed in capacities if capacity is not None and needed is not None
        ):
            reasons.append(Reason.INSUFFICIENT_CAPACITY)
        if reasons:
            rejected.append(CandidateRejection(trip.order_id, trip.id, tuple(reasons)))
        else:
            eligible.append(trip)
    if limit is None:
        return EligibilityResult(tuple(eligible), tuple(rejected))

    by_order = defaultdict(list)
    for trip in eligible:
        by_order[trip.order_id].append(trip)
    retained = []
    limited_orders = []
    for order_id, candidates in by_order.items():
        if len(candidates) > limit:
            order = orders[order_id]
            candidates.sort(key=lambda t: (
                order.mandatory_on_time and t.arrival > order.due_minute,
                scheduled_cost(order, t).total_rm, t.id != order.previous_trip_id, t.arrival, t.id,
            ))
            limited_orders.append(order_id)
        retained.extend(candidates[:limit])
    return EligibilityResult(tuple(retained), tuple(rejected), tuple(limited_orders))
