"""Scenario loading and the shared planner data contract."""

import json
from hashlib import sha256
from copy import deepcopy
from pathlib import Path
from typing import NotRequired, TypedDict

from .seeded import DEFAULT_SEED, generate_scenario
from .appointments import appointment_issue, prepare_appointments, require_current_appointments, unavailable_period
from .dispatch_day import (
    direct_trip, dispatch_day_alternative, dispatch_day_snapshot, dispatch_day_script, dispatch_trips,
    refresh_dispatch_day, operation_issue,
)


class OrderResult(TypedDict):
    trip_id: str | None
    cost: int
    ledger: NotRequired[dict[str, str | int]]
    previous_trip_id: NotRequired[str | None]
    mandatory_on_time_miss: NotRequired[bool]
    reasons: NotRequired[list[dict]]


class PlanResult(TypedDict):
    orders: dict[str, OrderResult]
    reservation_ids: list[str]
    total_cost: int
    ledger: NotRequired[dict[str, int]]
    planning: NotRequired[dict]
    snapshot_version: NotRequired[str]


def load_scenario(
    name: str | int | None = "micro", seed: int = DEFAULT_SEED, *, minute: int | None = None
) -> dict:
    """Load a fresh snapshot with access events known by the given minute."""
    if isinstance(name, int):
        minute, name = name, "micro"
    if name == "dispatch_day":
        return dispatch_day_snapshot(480 if minute is None else minute)
    if name in ("micro", None):
        snapshot = json.loads(Path(__file__).with_name("scenario.json").read_text(encoding="utf-8"))
    else:
        path = Path(__file__).with_name(f"{name}.json")
        if name in ("smoke", "main") and seed == DEFAULT_SEED and path.is_file():
            snapshot = json.loads(path.read_text(encoding="utf-8"))
        else:
            snapshot = generate_scenario(name, seed)
    snapshot["minute"] = snapshot["initial_minute"] if minute is None else minute
    snapshot["events"] = [
        event for event in snapshot["events"] if event["minute"] <= snapshot["minute"]
    ]
    return snapshot


def access_scenario(snapshot: dict, event: dict) -> dict:
    """Create an isolated snapshot containing a proposed access event."""
    scenario = deepcopy(snapshot)
    scenario["minute"] = max(scenario["minute"], event["minute"])
    scenario["events"].append(deepcopy(event))
    scenario["events"].sort(key=lambda item: item["minute"])
    return scenario


def snapshot_version(snapshot: dict) -> str:
    """Identify the complete fixture state, including what-if events and approvals."""
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def protect_mandatory(policy: str | dict | None) -> bool:
    """Accept the workflow's named policies and the legacy fixture option."""
    if policy is None or policy == "mandatory_first":
        return True
    if policy == "minimize_loss":
        return False
    if isinstance(policy, dict):
        value = policy.get("prioritize_mandatory", True)
        if type(value) is bool:
            return value
    raise ValueError(f"Unknown planning policy: {policy!r}")


def trip_issue(snapshot: dict, trip: dict, *, fixed: bool = False) -> str | None:
    """Check candidate constraints that do not depend on other selections."""
    order = snapshot["orders"][trip["order"]]
    if order.get("release_minute", 0) > min(snapshot["minute"], trip["start"]):
        return "order not released at planning or loading time"
    if snapshot.get("history", {}).get(trip["order"], {}).get("status") == "cancelled":
        return "order already cancelled"
    booking = snapshot.get("approval_records", {}).get(trip["order"]) if fixed else None
    if booking and booking["trip"]["start"] <= snapshot["minute"]:
        if trip != booking["trip"] or order["sku"] != booking["sku"]:
            return "started booking differs from the approved load"
        return None
    if "operations" in snapshot:
        issue = operation_issue(snapshot, trip)
        if issue:
            return issue
    if not trip["start"] < trip["depart"] <= trip["arrive"] < trip["end"]:
        return "invalid trip times"
    if not fixed and trip["start"] < snapshot["minute"]:
        return "loading has already started"
    if "appointments" in snapshot:
        issue = appointment_issue(snapshot, trip, fixed)
        if issue:
            return issue
    period = unavailable_period(snapshot, trip)
    if period:
        return f"{period['kind']} {period['resource']} unavailable [{period['start']}, {period['end']})"
    if trip.get("available_from", 0) > snapshot["minute"]:
        return "trip is awaiting confirmed reopening"
    if trip.get("requires_confirmed_reopening") and not any(
        event["hub"] == trip["hub"] and event["access"] == "open"
        and event.get("gate") in (None, trip.get("gate"))
        and event.get("access_direction", "both") in ("both", "inbound")
        and event["minute"] <= min(snapshot["minute"], trip["start"])
        for event in snapshot["events"]
    ):
        return "trip is awaiting confirmed reopening"
    stages = (("departure", "outbound", trip["depart"]), ("loading", "inbound", trip["start"]),
              ("return", "inbound", trip["end"]))
    for stage, direction, minute in stages:
        access = {}
        for event in snapshot["events"]:
            gate = event.get("gate")
            if (
                event["hub"] == trip["hub"]
                and (gate is None or gate == trip.get("gate"))
                and event.get("access_direction", "both") in (direction, "both")
                and event["minute"] <= minute
                and event["access"] in ("open", "closed")
            ):
                access[gate] = event["access"]
        if "closed" in access.values():
            return f"blocked access at Hub {trip['hub']} at {stage}"
    if not order["window"][0] <= trip["arrive"] <= order["window"][1]:
        return "arrival outside customer window"
    if trip["arrive"] > order["sla"] and not order.get("late_allowed", False):
        return "late delivery is not permitted"
    if "fleet" in snapshot:
        vehicle = snapshot["fleet"].get(trip["truck"])
        if vehicle is None:
            return "unknown vehicle"
        products = snapshot["products"]
        for field, label in (("grams", "weight"), ("millilitres", "volume")):
            load = sum(products[sku][field] * quantity for sku, quantity in order["sku"].items())
            if load > vehicle[f"max_{field}"]:
                return f"vehicle {label} capacity exceeded"
        if sum(order["sku"].values()) > vehicle["max_cartons"]:
            return "vehicle carton capacity exceeded"
    for resource in ("truck", "driver"):
        window = snapshot["availability"][resource].get(trip[resource])
        if window is None or not window[0] <= trip["start"] < trip["end"] <= window[1]:
            return f"{resource} unavailable"
    slot = snapshot["availability"]["slot"].get(trip["slot"])
    if (
        slot is None
        or slot["hub"] != trip["hub"]
        or not slot["window"][0] <= trip["start"] < trip["depart"] <= slot["window"][1]
    ):
        return "loading slot unavailable"
    started_appointment = "appointments" in snapshot and fixed and trip["start"] <= snapshot["minute"]
    history = snapshot.get("history", {}).get(trip["order"], {})
    executed_load = (fixed and trip["start"] <= snapshot["minute"]
                     and history.get("status") in ("loading", "in_transit", "dispatched", "servicing", "delivered")
                     and history.get("trip_id") == snapshot.get("fixed_assignments", {}).get(trip["order"]))
    if "cartons_per_minute" in slot and not (started_appointment or executed_load):
        cartons = sum(order["sku"].values())
        rate = slot["cartons_per_minute"]
        if rate <= 0:
            return "loading bay has no processing capacity"
        if trip["depart"] - trip["start"] < slot["base_minutes"] + (cartons + rate - 1) // rate:
            return "insufficient loading time"
    if snapshot.get("name") == "dispatch_day":
        expected = booking["trip"] if booking else direct_trip(
            snapshot, trip["order"], trip["truck"], trip["slot"], trip["start"]
        )
        if (expected is None or any(trip.get(k) != v for k, v in expected.items())
                or trip.get("site_arrival", trip["arrive"]) != expected.get("site_arrival", expected["arrive"])):
            return "stale appointment, route, timing or tariff"
    return None


def eligible_candidates(snapshot: dict) -> dict:
    """Include valid fixed bookings alongside trips available for new assignments."""
    if "appointments" in snapshot:
        require_current_appointments(snapshot)
    elif snapshot.get("name") == "dispatch_day":
        fixed = snapshot.get("fixed_assignments", {})
        open_trips = {k: row for k, row in snapshot["trips"].items() if row["order"] not in fixed}
        expected = dispatch_trips(snapshot)
        if open_trips != {k: row for k, row in expected.items() if row["order"] not in fixed}:
            raise ValueError("Refresh the shared trip table with data.refresh_dispatch_day")
    fixed = snapshot.get("fixed_assignments", {})
    return {
        trip_id: trip
        for trip_id, trip in snapshot["trips"].items()
        if trip_issue(snapshot, trip, fixed=fixed.get(trip["order"]) == trip_id) is None
    }
