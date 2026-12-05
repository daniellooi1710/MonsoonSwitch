"""Build simulated snapshots from the shared U/F/L answer-key scenario."""

import json
from pathlib import Path

from pydantic import TypeAdapter

from .contracts import (
    Hub, Order, PlanningSnapshot,
    Route, RouteStatus, TimeWindow, Trip,
)
from .ledger import scheduled_decision


def _residual_windows(shift, occupied):
    start = shift.start
    free = []
    for interval in sorted(occupied, key=lambda window: window.start):
        if start < interval.start:
            free.append(TimeWindow(start, interval.start))
        start = max(start, interval.end)
    if start < shift.end:
        free.append(TimeWindow(start, shift.end))
    return tuple(free)


def three_order_snapshot(scenario: str) -> PlanningSnapshot:
    if scenario not in {"closure", "tentative", "reopened"}:
        raise ValueError(f"Unknown micro-fixture scenario {scenario}")
    data = json.loads(Path(__file__).with_name("micro_fixture.json").read_text(encoding="utf-8"))
    trips = TypeAdapter(tuple[Trip, ...]).validate_python(data["trips"])
    orders = TypeAdapter(tuple[Order, ...]).validate_python(data["orders"])
    order_by_id = {order.id: order for order in orders}
    shift = TimeWindow(**data["shift"])
    noon = data["confirmed_reopening_minute"]
    now = shift.start if scenario == "closure" else noon
    stock = data["opening_stock"]
    reservations = [data["unaffected_commitment"]]
    fixed = []
    if scenario != "closure":
        # These are the dispatcher's saved approvals, independent of the solve
        # about to run. Only the two approved deliveries reserve capacity.
        by_pair = {(trip.order_id, trip.id): trip for trip in trips}
        for approval in data["approved_after_closure"]:
            trip = by_pair[approval["order_id"], approval["trip_id"]]
            order = order_by_id[trip.order_id]
            fixed.append(scheduled_decision(order, trip))
            reservations.append(dict(vars(trip), sku_quantities=order.sku_quantities))

    occupied = {resource: [] for trip in trips for resource in
                (trip.truck_id, trip.driver_id, trip.loading_slot_id)}
    for reservation in reservations:
        for sku, quantity in reservation["sku_quantities"].items():
            stock[reservation["hub_id"]][sku] -= quantity
        for key in ("truck_id", "driver_id", "loading_slot_id"):
            end = reservation["depart" if key == "loading_slot_id" else "return_minute"]
            occupied[reservation[key]].append(TimeWindow(reservation["load_start"], end))

    def calendar(resource_ids):
        return {key: _residual_windows(shift, occupied[key]) for key in resource_ids}

    hubs = {key: Hub(True, quantities) for key, quantities in stock.items()}
    hubs["A"] = Hub(
        usable=scenario == "reopened", stock=stock["A"],
        access_from_minute=noon if scenario == "reopened" else 0,
        reopening_estimate_minute=noon if scenario == "tentative" else None,
    )
    fixed_ids = {d.order_id for d in fixed}
    return PlanningSnapshot(
        version=f"micro-{scenario}", now_minute=now, fixed_approvals=tuple(fixed),
        orders=tuple(order for order in orders if order.id not in fixed_ids),
        trips=tuple(trip for trip in trips if trip.order_id not in fixed_ids),
        hubs=hubs, routes={
            trip.route_id: Route(trip.hub_id, order_by_id[trip.order_id].destination_id, RouteStatus.CLEAR)
            for trip in trips
        },
        accessible_destinations=frozenset(order.destination_id for order in orders),
        trucks=calendar({trip.truck_id for trip in trips}),
        drivers=calendar({trip.driver_id for trip in trips}),
        loading_slots=calendar({trip.loading_slot_id for trip in trips}),
    )
