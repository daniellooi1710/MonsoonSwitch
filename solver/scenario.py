"""Bridge the shared data and checker contracts to the CP-SAT planner."""

from collections import Counter, defaultdict
from typing import cast

from data import OrderResult, PlanResult, eligible_candidates
from data.finance import order_ledger

from .contracts import (
    Hub, Order, PlanningPolicy, PlanningSnapshot, PlanStatus, Replenishment,
    Route, RouteStatus, StockReservation, TimeWindow, Trip,
)
from .eligibility import residual_windows
from .ledger import scheduled_decision
from .planner import solve


def _planning_snapshot(snapshot: dict) -> PlanningSnapshot:
    originals = snapshot.get("original_assignments", {})
    orders = {}
    for order_id, row in snapshot["orders"].items():
        orders[order_id] = Order(
            id=order_id, destination_id=row.get("customer", order_id),
            sku_quantities=row["sku"], load_units=sum(row["sku"].values()),
            receiving_window=TimeWindow(*row["window"]), due_minute=row["sla"],
            mandatory_on_time=row["mandatory"], permits_late=row.get("late_allowed", False),
            late_charge_rm=0, unscheduled_cost_rm=cast(int, order_ledger(row, None)["loss"]),
            previous_trip_id=originals.get(order_id),
        )

    routes = {}
    trips = {}
    for trip_id, row in eligible_candidates(snapshot).items():
        order = orders[row["order"]]
        routes[trip_id] = Route(row["hub"], order.destination_id, RouteStatus.CLEAR)
        trips[trip_id] = Trip(
            id=trip_id, order_id=order.id, hub_id=row["hub"], route_id=trip_id,
            truck_id=row["truck"], driver_id=row["driver"], loading_slot_id=row["slot"],
            load_start=row["start"], depart=row["depart"], arrival=row["arrive"],
            return_minute=row["end"], capacity_units=order.load_units,
            trip_cost_rm=cast(int, order_ledger(snapshot["orders"][order.id], row)["loss"]),
            includes_late_charge=True,
        )

    fixed = []
    bookings = [(row, row["sku"]) for row in snapshot["reservations"].values()]
    for order_id, trip_id in snapshot.get("fixed_assignments", {}).items():
        trip = trips.get(trip_id)
        if trip is None or trip.order_id != order_id:
            raise ValueError(f"Fixed trip {trip_id} is ineligible for order {order_id}")
        fixed.append(scheduled_decision(orders[order_id], trip))
        bookings.append((snapshot["trips"][trip_id], orders[order_id].sku_quantities))

    occupied = defaultdict(list)
    stock_reservations = defaultdict(list)
    for row, quantities in bookings:
        for kind, end in (("truck", "end"), ("driver", "end"), ("slot", "depart")):
            occupied[kind, row[kind]].append(TimeWindow(row["start"], row[end]))
        for sku, quantity in quantities.items():
            stock_reservations[row["hub"]].append(StockReservation(sku, quantity, row["start"]))

    availability = snapshot["availability"]

    def calendar(kind):
        return {
            resource_id: residual_windows(
                TimeWindow(*(window["window"] if kind == "slot" else window)),
                occupied[kind, resource_id],
            )
            for resource_id, window in availability[kind].items()
        }

    replenishments = defaultdict(list)
    for row in snapshot.get("replenishments", ()):
        replenishments[row["hub"]].append(
            Replenishment(row["sku"], row["quantity"], row["minute"], row["confirmed"])
        )
    hubs = {
        hub_id: Hub(True, row["stock"], tuple(replenishments[hub_id]),
                    stock_reservations=tuple(stock_reservations[hub_id]))
        for hub_id, row in snapshot["hubs"].items()
    }
    # Shared fixtures replay a full day. The shared eligibility screen uses
    # the snapshot minute to determine which access events are known.
    return PlanningSnapshot(
        orders=tuple(orders.values()), trips=tuple(trips.values()), hubs=hubs, routes=routes,
        accessible_destinations=frozenset(order.destination_id for order in orders.values()),
        trucks=calendar("truck"), drivers=calendar("driver"), loading_slots=calendar("slot"),
        fixed_approvals=tuple(fixed),
    )


def optimise(snapshot: dict, policy: PlanningPolicy = PlanningPolicy()) -> PlanResult:
    """Optimise a shared data snapshot and return a checker-compatible RM ledger.

    The input supplies valid, mutually compatible reservations and fixed
    approvals. A solve without an incumbent raises RuntimeError.
    """
    result = solve(_planning_snapshot(snapshot), policy)
    if result.status == PlanStatus.NO_RESULT:
        raise RuntimeError(f"Optimisation finished without a plan ({result.solver_status})")

    rows = {}
    totals = Counter()
    for decision in result.decisions:
        order = snapshot["orders"][decision.order_id]
        trip = snapshot["trips"].get(decision.trip_id)
        ledger = order_ledger(order, trip)
        row: OrderResult = {"trip_id": decision.trip_id, "cost": cast(int, ledger["loss"])}
        if "finance" in order:
            row["ledger"] = ledger
            totals.update({key: value for key, value in ledger.items() if isinstance(value, int)})
        rows[decision.order_id] = row

    plan: PlanResult = {
        "orders": rows,
        "reservation_ids": sorted(snapshot["reservations"]),
        "total_cost": sum(row["cost"] for row in rows.values()),
    }
    if "products" in snapshot:
        plan["ledger"] = {
            "committed": sum(row["cost"] for row in snapshot["reservations"].values()),
            **totals,
        }
    return plan
