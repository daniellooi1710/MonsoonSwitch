"""Deterministic worked snapshots for the shared dispatch day in Selangor."""

import json
from copy import deepcopy
from pathlib import Path

from .appointments import build_direct_trip


def _read(name):
    return json.loads(Path(__file__).with_name(name).read_text(encoding="utf-8"))


def opening_dispatch_day():
    """Return the worked scenario's immutable opening facts as a fresh dictionary."""
    return _read("dispatch_day.json")


def dispatch_day_script():
    """Return fresh copies of scripted inputs, separate from live planning data."""
    return _read("dispatch_day_script.json")


def dispatch_day_alternative(minute, alternative):
    """Worked forks use their own event lists and never mutate the scripted day."""
    actions = dispatch_day_script()
    if alternative == "contract_breach":
        actions = [e for e in actions if e["id"] != "approve-sup"]
        actions.append({"id": "fork-close-a1", "reported_minute": 500, "effective_minute": 500,
                        "kind": "bay_closed", "bay": "A1"})
    elif alternative == "truck_delay":
        actions.append({"id": "fork-delay-bt1", "reported_minute": 605, "effective_minute": 605,
                        "kind": "truck_delay", "truck": "BT1", "available_minute": 640})
        for event in actions:
            if event["id"] == "approve-grocer":
                del event["assignments"]["G1"]
    else:
        raise ValueError(f"Unknown dispatch day alternative {alternative}")
    return dispatch_day_snapshot(minute, actions=actions)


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
    row = build_direct_trip(key, order, truck, vehicle["driver"], bay, slot, start, lane,
                            order.get("service_minutes", snapshot["service_minutes"]), snapshot["tariff_rm"])
    if row["site_arrival"] == row["arrive"]:
        # Keep previously saved opening snapshot digests and approved trip rows compatible.
        del row["site_arrival"]
    return row


def dispatch_trips(snap):
    trips = {}
    for key in snap["orders"]:
        fixed = snap["fixed_assignments"].get(key)
        if fixed:
            approved = snap.get("approval_records", {}).get(key)
            if fixed not in snap["trips"] or (approved and (
                fixed != approved["trip_id"] or snap["trips"][fixed] != approved["trip"]
            )):
                raise ValueError(f"Approved trip {fixed} for {key} is missing or changed")
            trips[fixed] = snap["trips"][fixed]
            continue
        for truck in snap["fleet"]:
            for bay, slot in snap["availability"]["slot"].items():
                for start in slot["appointments"]:
                    trip = direct_trip(snap, key, truck, bay, start)
                    if trip is not None:
                        trips[f"{key}-{bay}-{truck}-{start}"] = trip
    return trips


def refresh_dispatch_day(source):
    """Reprice and regenerate open candidates after a hypothetical input edit."""
    snap = deepcopy(source)
    for key, order in snap["orders"].items():
        if key not in snap["fixed_assignments"]:
            order["finance"] = price_order(snap, order)
    snap["trips"] = dispatch_trips(snap)
    return snap


def dispatch_day_snapshot(minute=480, *, actions=None, after_approval=False):
    """Materialise a scripted checkpoint. At an approval minute default to its preview."""
    snap = opening_dispatch_day()
    snap.update(minute=minute, events=[], fixed_assignments={}, approval_records={}, history={}, trips={},
                operations=[], replenishments=[], original_assignments={})
    snap["orders"] = {
        key: {**snap["customers"][row["customer"]], **row, "late_allowed": False}
        for key, row in snap["orders"].items() if row["release_minute"] <= minute
    }
    snap = refresh_dispatch_day(snap)
    receipts = {}
    script = dispatch_day_script() if actions is None else actions
    by_id = {}
    for event in script:
        if event["id"] in by_id and by_id[event["id"]] != event:
            raise ValueError(f"Conflicting event {event['id']}")
        by_id[event["id"]] = event
    for event in sorted(by_id.values(), key=lambda e: e["reported_minute"]):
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
                for key, trip_id in event["assignments"].items():
                    snap["approval_records"][key] = {
                        "minute": effective, "trip_id": trip_id, "trip": deepcopy(snap["trips"][trip_id]),
                        "sku": dict(snap["orders"][key]["sku"]),
                    }
                for key, order in snap["orders"].items():
                    if (order["release_minute"] <= effective and key not in snap["fixed_assignments"]
                            and order["unscheduled_outcome"] == "deferred"):
                        snap["history"][key] = {"status": "deferred", "minute": effective}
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
        phases = [("approved", snap["approval_records"][key]["minute"]),
                  ("loading", trip["start"]), ("in_transit", trip["depart"]),
                  ("servicing", trip["arrive"]), ("delivered", trip["service_end"])]
        for status, since in phases:
            if since <= minute:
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
            return f"bay {trip['slot']} unavailable during loading"
        closed = event["kind"] == "bay_closed"
    if closed:
        return f"bay {trip['slot']} unavailable during loading"
    if any(e["kind"] == "truck_delay" and e["truck"] == trip["truck"]
           and e["effective_minute"] <= start < e["available_minute"] for e in snapshot["operations"]):
        return "truck unavailable for new loads"
    return None
