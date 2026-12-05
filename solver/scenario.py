"""Run the production solver on verification fixtures using integer RM throughout."""

from collections import Counter, defaultdict
from dataclasses import asdict

from checker import verified_solver_plan
from data import eligible_candidates, protect_mandatory, snapshot_version, trip_issue, unavailable_period
from data.finance import committed_cost_rm, integer_rm, order_ledger

from .arrangements import explain_arrangements
from .contracts import (
    Hub, Order, OrderEconomics, PlanningPolicy, PlanningSnapshot, Replenishment,
    Route, RouteStatus, TimeWindow, Trip,
)
from .ledger import scheduled_decision
from .planner import solve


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
            gross_revenue_rm=revenue, avoidable_cost_rm=finance["avoidable_cogs"],
            retained_revenue_if_unscheduled_rm=revenue * retained_percent // 100,
            retained_margin_if_unscheduled_rm=margin - loss["lost_margin"],
            missed_penalty_rm=loss["penalty"], admin_rm=loss["admin"],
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
        late_charge_rm=row.get("late_cost", 0), unscheduled_cost_rm=loss["loss"],
        weight_g=quantity("grams"), volume_ml=quantity("millilitres"), economics=economics,
        unscheduled_action=action,
        previous_trip_id=snapshot.get("original_assignments", {}).get(key),
        service_minutes=row.get("service_minutes", 0),
    )


def _trip(snapshot, key, row, order):
    vehicle = snapshot.get("fleet", {}).get(row["truck"], {})
    cost = (sum(integer_rm(value) for value in row["incremental_costs"].values())
            if "incremental_costs" in row else integer_rm(row["cost"]))
    return Trip(
        id=key, order_id=order.id, hub_id=row["hub"], route_id=key,
        truck_id=row["truck"], driver_id=row["driver"], loading_slot_id=row["slot"],
        load_start=row["start"], depart=row["depart"], arrival=row["arrive"], return_minute=row["end"],
        site_arrival=row.get("site_arrival"), service_end=row.get("service_end"),
        capacity_units=vehicle.get("max_cartons", order.load_units),
        capacity_weight_g=vehicle.get("max_grams"), capacity_volume_ml=vehicle.get("max_millilitres"),
        trip_cost_rm=cost,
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


def check_bookings(snapshot):
    """Require review if a confirmed outage or changed trip affects a commitment."""
    for booking_id, booking in snapshot["reservations"].items():
        period = unavailable_period(snapshot, booking)
        if period:
            raise ValueError(_outage_review(snapshot, booking_id, booking, period))
    for key, trip_id in snapshot.get("fixed_assignments", {}).items():
        row = snapshot["trips"].get(trip_id)
        if row is None:
            raise ValueError(f"Fixed trip {trip_id} is missing for {key}; approval requires review")
        record = snapshot.get("approval_records", {}).get(key)
        if record and (record["trip_id"] != trip_id or record["trip"] != row
                       or record["sku"] != snapshot["orders"][key]["sku"]):
            raise ValueError(f"Approved trip {trip_id} for {key} is missing or changed")
        period = unavailable_period(snapshot, row)
        status = snapshot.get("history", {}).get(key, {}).get("status")
        if period and not (status == "delivered" and row["end"] <= snapshot["minute"]):
            raise ValueError(_outage_review(snapshot, key, row, period))
        issue = trip_issue(snapshot, row, fixed=True)
        if row["order"] != key or issue:
            raise ValueError(f"Fixed trip {trip_id} is ineligible for {key}. "
                             f"Approval requires review ({issue or 'wrong order'})")


def solver_snapshot(snapshot: dict) -> PlanningSnapshot:
    """Translate gross fixture resources to the solver's net-resource contract."""
    orders = {key: _order(snapshot, key, row) for key, row in snapshot["orders"].items()}
    candidates = eligible_candidates(snapshot)
    fixed = snapshot.get("fixed_assignments", {})
    check_bookings(snapshot)
    booked = list(snapshot["reservations"].values())
    approvals = []
    for key, trip_id in fixed.items():
        row = snapshot["trips"][trip_id]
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
        committed_cost_rm=committed_cost_rm(snapshot),
    )


def _outage_review(snapshot, booking_id, booking, period):
    kind, resource = period["kind"], period["resource"]
    following = sorted({
        row["order"] for row in snapshot["trips"].values()
        if row[kind] == resource and booking["start"] < row["start"] < period["end"]
        and row["order"] != booking.get("order")
    })
    return (f"Dispatcher review required for {booking_id}: {kind} {resource} unavailable "
            f"[{period['start']}, {period['end']}); later orders with affected appointments: {following}")


def checked_result(snapshot: dict, policy: PlanningPolicy | str | dict | None = None):
    """Return the verified fixture-format plan and the original solver result."""
    if not isinstance(policy, PlanningPolicy):
        policy = PlanningPolicy(protect_mandatory_on_time=protect_mandatory(policy))
    result = solve(solver_snapshot(snapshot), policy)
    if result.status == "no_result":
        raise RuntimeError(f"Optimisation finished without a plan ({result.solver_status})")
    return verified_solver_plan(snapshot, result), result


def checked_cp_plan(snapshot, policy):
    plan, result = checked_result(snapshot, policy)
    plan["planning"] = {
        "status": result.status.value, "snapshot_version": result.snapshot_version,
        "stages": [asdict(stage) for stage in result.stages],
        "mandatory_on_time_misses": result.mandatory_on_time_misses,
        "incremental_loss_rm": result.incremental_cost_rm,
        "changed_assignments": result.changed_assignments, "extra_trips": result.extra_trips,
        "limited_order_ids": list(result.limited_order_ids),
    }
    return plan


def optimise(snapshot: dict, policy: PlanningPolicy | str | dict | None = None):
    """Return a checked plan, its objective status and per-order decision evidence."""
    plan = checked_cp_plan(snapshot, policy)
    planning = plan["planning"]
    explain_arrangements(snapshot, plan,
                         mandatory_first=any(s["objective"] == "mandatory_misses" for s in planning["stages"]),
                         fallback_reason="objective_choice" if planning["status"] == "optimal" else "incumbent_choice",
                         previous_assignments=snapshot.get("original_assignments", {}))
    return plan
