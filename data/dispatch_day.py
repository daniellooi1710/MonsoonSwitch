"""Deterministic worked snapshots for the shared dispatch day in Selangor."""

import json
from copy import deepcopy
from pathlib import Path


def _read(name):
    return json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))


def dispatch_day_script():
    """Return fresh copies of scripted inputs, separate from live planning data."""
    return _read("dispatch_day_script.json")


def price_order(snapshot, order):
    products = snapshot["products"]
    lines = order["sku"].items()
    return {
        "gross_revenue": sum(products[k]["price"] * n for k, n in lines),
        "avoidable_cogs": sum(products[k]["avoidable_cost"] * n for k, n in lines),
        "unscheduled_outcome": order["unscheduled_outcome"],
        "deferred_loss_percent": order.get("deferred_loss_percent", 0),
        "missed_penalty": order["missed_penalty"], "outcome_admin": 0,
    }


def direct_trip(snapshot, key, truck, bay, start):
    order = snapshot["orders"][key]
    vehicle = snapshot["fleet"][truck]
    hub = vehicle["hub"]
    slot = snapshot["availability"]["slot"][bay]
    lane = snapshot["lanes"].get(hub, {}).get(order["customer"])
    if not lane or slot["hub"] != hub or start not in slot["appointments"]:
        return None
    rate = slot["cartons_per_minute"]
    if rate <= 0:
        return None
    depart = start + slot["base_minutes"] + (sum(order["sku"].values()) + rate - 1) // rate
    arrive = depart + lane["minutes"]
    service_end = arrive + snapshot["service_minutes"]
    tariff = snapshot["tariff_rm"]
    return {
        "order": key, "truck": truck, "driver": vehicle["driver"], "slot": bay, "hub": hub,
        "start": start, "depart": depart, "arrive": arrive, "service_end": service_end,
        "end": service_end + lane["minutes"], "distance_km": lane["km"],
        "incremental_costs": {"transport": 2 * lane["km"] * tariff["per_km"],
                              "manpower": tariff["manpower"], "loading": tariff["loading"]},
    }


def refresh_dispatch_day(source):
    """Reprice and regenerate open candidates after a hypothetical input edit."""
    snap = deepcopy(source)
    trips = {}
    for key, order in snap["orders"].items():
        fixed = snap["fixed_assignments"].get(key)
        if fixed:
            trips[fixed] = snap["trips"][fixed]
            continue
        order["finance"] = price_order(snap, order)
        for truck in snap["fleet"]:
            for bay, slot in snap["availability"]["slot"].items():
                for start in slot["appointments"]:
                    trip = direct_trip(snap, key, truck, bay, start)
                    if trip is not None:
                        trips[f"{key}-{bay}-{truck}-{start}"] = trip
    snap["trips"] = trips
    return snap


def dispatch_day_snapshot(minute=480, *, actions=None, after_approval=False):
    """Materialise a scripted checkpoint. At an approval minute default to its preview."""
    snap = _read("dispatch_day.json")
    snap.update(minute=minute, events=[], fixed_assignments={}, history={}, trips={},
                operations=[], replenishments=[], original_assignments={})
    snap["orders"] = {
        key: {**snap["customers"][row["customer"]], **row, "late_allowed": False}
        for key, row in snap["orders"].items() if row["release_minute"] <= minute
    }
    snap = refresh_dispatch_day(snap)
    receipts = {}
    script = dispatch_day_script() if actions is None else actions
    for event in sorted(script, key=lambda e: e["reported_minute"]):
        if event["reported_minute"] > minute:
            continue
        kind = event["kind"]
        effective = event["effective_minute"]
        if kind == "receipt":
            receipts[event["receipt_id"]] = {
                "id": event["receipt_id"], "hub": "B", "sku": "MILK", "minute": effective,
                "quantity": event["quantity"], "confirmed": event["confirmed"],
            }
        elif kind == "approval" and effective <= minute:
            if effective != minute or after_approval:
                snap["fixed_assignments"].update(event["assignments"])
            else:
                continue
        elif kind == "consent" and effective <= minute:
            order = snap["orders"][event["order"]]
            order["window"][1] = event["window_end"]
            order["late_allowed"] = True
            order["consent_minute"] = effective
        elif kind == "expiry" and effective <= minute and event["order"] not in snap["fixed_assignments"]:
            snap["history"][event["order"]] = {"status": "cancelled", "minute": effective}
        snap["operations"].append(deepcopy(event))
    snap["replenishments"] = list(receipts.values())
    for key, trip_id in snap["fixed_assignments"].items():
        trip = snap["trips"][trip_id]
        phases = [("approved", None), ("loading", trip["start"]), ("in_transit", trip["depart"]),
                  ("servicing", trip["arrive"]), ("delivered", trip["service_end"])]
        for status, since in phases:
            if since is None or since <= minute:
                snap["history"][key] = {"status": status, "trip_id": trip_id, "minute": since}
    return snap


def operation_issue(snapshot, trip):
    """Evaluate dated bay outages and restrictions on new truck loads."""
    start, depart = trip["start"], trip["depart"]
    bay_events = sorted(
        (e for e in snapshot["operations"] if e["kind"] in ("bay_closed", "bay_open")
         and e["bay"] == trip["slot"] and e["effective_minute"] < depart),
        key=lambda e: e["effective_minute"],
    )
    closed = False
    for event in bay_events:
        if event["effective_minute"] > start and closed:
            return "bay closed during loading"
        closed = event["kind"] == "bay_closed"
    if closed:
        return "bay closed during loading"
    if any(e["kind"] == "truck_delay" and e["truck"] == trip["truck"]
           and e["effective_minute"] <= start < e["available_minute"] for e in snapshot["operations"]):
        return "truck unavailable for new loads"
    return None
