"""Run the merged production solver on verification fixtures.

Fixtures and exported plans use whole RM. Only the solver boundary uses sen.
"""

from collections import Counter, defaultdict

from solver import solve
from solver.contracts import (
    Hub, Order, OrderEconomics, PlanningPolicy, PlanningSnapshot, Replenishment,
    Route, RouteStatus, TimeWindow, Trip,
)
from solver.ledger import scheduled_decision

from . import eligible_candidates, protect_mandatory, snapshot_version, trip_issue
from .finance import order_ledger
from checker import verified_solver_plan


def _order(snapshot, key, row):
    finance = row.get("finance")
    economics = None
    action = "hold"
    loss = order_ledger(row, None)
    if finance:
        revenue = finance["gross_revenue"]
        margin = revenue - finance["avoidable_cogs"]
        cancelled = finance["unscheduled_outcome"] == "cancelled"
        action = "cancellation" if cancelled else "hold"
        retained_percent = 0 if cancelled else 100 - finance["deferred_loss_percent"]
        economics = OrderEconomics(
            gross_revenue_sen=100 * revenue, avoidable_cost_sen=100 * finance["avoidable_cogs"],
            retained_revenue_if_unscheduled_sen=100 * (revenue * retained_percent // 100),
            retained_margin_if_unscheduled_sen=100 * (margin - loss["lost_margin"]),
            missed_penalty_sen=100 * loss["penalty"], admin_sen=100 * loss["admin"],
        )
    products = snapshot.get("products")

    def quantity(field):
        if products is None:
            return None
        return sum(products[sku][field] * count for sku, count in row["sku"].items())

    return Order(
        id=key, destination_id=row.get("customer", key), sku_quantities=row["sku"],
        load_units=sum(row["sku"].values()), receiving_window=TimeWindow(*row["window"]),
        due_minute=row["sla"], mandatory_on_time=row["mandatory"], permits_late=row.get("late_allowed", False),
        late_charge_sen=100 * row.get("late_cost", 0), unscheduled_cost_sen=100 * loss["loss"],
        weight_g=quantity("grams"), volume_ml=quantity("millilitres"), economics=economics,
        unscheduled_action=action,
        previous_trip_id=snapshot.get("original_assignments", {}).get(key),
    )


def _trip(snapshot, key, row, order):
    vehicle = snapshot.get("fleet", {}).get(row["truck"], {})
    cost = sum(row["incremental_costs"].values()) if "incremental_costs" in row else row["cost"]
    return Trip(
        id=key, order_id=order.id, hub_id=row["hub"], route_id=key,
        truck_id=row["truck"], driver_id=row["driver"], loading_slot_id=row["slot"],
        load_start=row["start"], depart=row["depart"], arrival=row["arrive"], return_minute=row["end"],
        capacity_units=vehicle.get("max_cartons", order.load_units),
        capacity_weight_g=vehicle.get("max_grams"), capacity_volume_ml=vehicle.get("max_millilitres"),
        trip_cost_sen=100 * cost,
    )


def _remaining_shifts(snapshot, booked, kind):
    windows = {}
    for key, availability in snapshot["availability"][kind].items():
        start, end = availability["window"] if kind == "slot" else availability
        occupied = sorted(
            (trip["start"], trip["depart" if kind == "slot" else "end"])
            for trip in booked if trip[kind] == key
        )
        free = []
        for busy_start, busy_end in occupied:
            if start < busy_start:
                free.append(TimeWindow(start, min(busy_start, end)))
            start = max(start, busy_end)
            if start >= end:
                break
        if start < end:
            free.append(TimeWindow(start, end))
        windows[key] = tuple(free)
    return windows


def _remaining_hub(snapshot, hub_id, booked):
    # Reserve each fixed load against inventory available at its loading minute.
    # Earlier open orders must also leave enough for all later locked draws.
    changes = defaultdict(Counter)
    for receipt in snapshot.get("replenishments", []):
        if receipt["hub"] == hub_id and receipt["confirmed"]:
            changes[receipt["sku"]][receipt["minute"]] += receipt["quantity"]
    for trip in booked:
        if trip["hub"] == hub_id:
            for sku, count in trip["sku"].items():
                changes[sku][trip["start"]] -= count
    stock = dict(snapshot["hubs"][hub_id]["stock"])
    replenishments = []
    for sku, deltas in changes.items():
        balance = stock.get(sku, 0)
        levels = [(0, balance)]
        for minute, change in sorted(deltas.items()):
            balance += change
            levels.append((minute, balance))
        next_minute, capacity = levels[-1]
        for minute, level in reversed(levels[:-1]):
            if level < capacity:
                replenishments.append(Replenishment(sku, capacity - level, next_minute, True))
            capacity = min(capacity, level)
            next_minute = minute
        if capacity < 0:
            raise ValueError(f"Fixed loads exceed stock for {sku} at Hub {hub_id}")
        stock[sku] = capacity
    return Hub(usable=True, stock=stock, replenishments=tuple(replenishments))


def solver_snapshot(snapshot: dict) -> PlanningSnapshot:
    """Translate gross fixture resources to the solver's net-resource contract."""
    orders = {key: _order(snapshot, key, row) for key, row in snapshot["orders"].items()}
    candidates = eligible_candidates(snapshot)
    fixed = snapshot.get("fixed_assignments", {})
    booked = list(snapshot["reservations"].values())
    approvals = []
    for key, trip_id in fixed.items():
        row = snapshot["trips"][trip_id]
        if row["order"] != key or trip_issue(snapshot, row, fixed=True):
            raise ValueError(f"Approval requires review: {key} / {trip_id}")
        booked.append({**row, "sku": orders[key].sku_quantities})
        approvals.append(scheduled_decision(orders[key], _trip(snapshot, trip_id, row, orders[key])))
    trips = tuple(
        _trip(snapshot, key, row, orders[row["order"]]) for key, row in candidates.items()
        if row["order"] not in fixed
    )
    return PlanningSnapshot(
        version=snapshot_version(snapshot), now_minute=snapshot["minute"], orders=tuple(orders.values()),
        trips=trips, fixed_approvals=tuple(approvals),
        hubs={key: _remaining_hub(snapshot, key, booked) for key in snapshot["hubs"]},
        routes={trip.id: Route(trip.hub_id, orders[trip.order_id].destination_id, RouteStatus.CLEAR)
                for trip in trips},
        accessible_destinations=frozenset(order.destination_id for order in orders.values()),
        trucks=_remaining_shifts(snapshot, booked, "truck"), drivers=_remaining_shifts(snapshot, booked, "driver"),
        loading_slots=_remaining_shifts(snapshot, booked, "slot"),
        committed_cost_sen=100 * sum(row["cost"] for row in snapshot["reservations"].values()),
    )


def optimise(snapshot: dict, policy: PlanningPolicy | str | dict | None = None):
    """Return the verified fixture-format plan and the original solver result."""
    if not isinstance(policy, PlanningPolicy):
        policy = PlanningPolicy(protect_mandatory_on_time=protect_mandatory(policy))
    result = solve(solver_snapshot(snapshot), policy)
    return verified_solver_plan(snapshot, result), result
