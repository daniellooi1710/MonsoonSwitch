"""Materialise direct trips once for the greedy planner, CP-SAT and checker."""

from copy import deepcopy
from hashlib import sha256
import json

from .finance import integer_rm


def _trip_id(row):
    # A changed itinerary, load or quote cannot silently reuse an old approval.
    encoded = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
    return f"{row['order']}-{row['truck']}-{row['slot']}-{row['start']}-{sha256(encoded).hexdigest()[:16]}"


def _direct_trip(source, order_id, truck, bay, start):
    order = source["orders"][order_id]
    slot = source["availability"]["slot"][bay]
    hub = slot["hub"]
    vehicle = source["fleet"][truck]
    lane = source["travel"].get(hub, {}).get(order["customer"])
    if vehicle["hub"] != hub or lane is None or start not in source["appointments"][bay]:
        return None
    rates = source["tariffs"]
    tariff = {"per_km": rates["rm_per_km"], "manpower": rates["driver_rm_per_trip"],
              "loading": rates["loading_rm_per_trip"]}
    row = build_direct_trip(order_id, order, truck, vehicle["driver"], bay, slot, start, lane,
                            order["service_minutes"], tariff)
    return {**row, "sku": dict(order["sku"])}


def build_direct_trip(order_id, order, truck, driver, bay, slot, start, lane, service_minutes, tariff):
    """Time and price one direct appointment, including any wait for receiving."""
    rate = slot["cartons_per_minute"]
    if type(rate) is not int or rate <= 0:
        raise ValueError(f"Expected a positive integer loading rate at {bay}")
    for value in (start, slot["base_minutes"], lane["minutes"], lane["km"], service_minutes,
                  *order["window"], *order["sku"].values()):
        if type(value) is not int or value < 0:
            raise ValueError(f"Invalid quantity, distance or time for {order_id} at {bay}: {value!r}")
    cartons = sum(order["sku"].values())
    depart = start + slot["base_minutes"] + (cartons + rate - 1) // rate
    site = depart + lane["minutes"]
    service = max(site, order["window"][0])
    service_end = service + service_minutes
    return {
        "order": order_id, "hub": slot["hub"], "truck": truck, "driver": driver,
        "slot": bay, "start": start, "depart": depart, "site_arrival": site,
        "arrive": service, "service_end": service_end, "end": service_end + lane["minutes"],
        "distance_km": lane["km"],
        "incremental_costs": {
            "transport": 2 * lane["km"] * integer_rm(tariff["per_km"]),
            "manpower": integer_rm(tariff["manpower"]),
            "loading": integer_rm(tariff["loading"]),
        },
    }


def appointment_issue(source, trip, fixed):
    """Check a materialised row against the active appointment inputs."""
    order = source["orders"][trip["order"]]
    if trip["start"] < order.get("release_minute", 0):
        return "order has not been released at loading"
    if fixed and trip["start"] <= source["minute"]:
        if source["fixed_assignments"][trip["order"]] != _trip_id(trip):
            return "approved trip itinerary or quote changed"
        if trip["sku"] != order["sku"]:
            return "approved load quantities changed"
        return None  # Its itinerary and quote were frozen when loading started.
    bay, truck = trip["slot"], trip["truck"]
    if bay not in source["appointments"] or truck not in source["fleet"]:
        return "appointment or truck withdrawn"
    expected = _direct_trip(source, trip["order"], truck, bay, trip["start"])
    if expected is None:
        return "direct lane, truck pairing or loading appointment unavailable"
    if expected["incremental_costs"] != trip["incremental_costs"]:
        return "trip price differs from current tariff"
    if any(trip.get(key) != value for key, value in expected.items()):
        return "trip differs from current route, load or service times"
    return None


def unavailable_period(source, trip):
    """Return the first physical outage overlapping a half-open booking."""
    for period in source.get("unavailability", ()):
        kind = period["kind"]
        if kind not in ("slot", "driver", "truck") or period["start"] >= period["end"]:
            raise ValueError(f"Invalid resource outage: {period}")
        end = trip["depart"] if kind == "slot" else trip["end"]
        if (period["resource"] == trip[kind] and trip["start"] < period["end"]
                and period["start"] < end):
            return period
    return None


def appointment_trips(snapshot):
    fixed = snapshot.get("fixed_assignments", {})
    trips = {}
    for order_id, key in fixed.items():
        row = snapshot.get("trips", {}).get(key)
        if row is None or row["order"] != order_id or key != _trip_id(row):
            raise ValueError(f"Approved trip {key} for {order_id} is missing or changed")
        trips[key] = row
    for order_id in snapshot["orders"]:
        if order_id in fixed:
            continue
        for bay, starts in snapshot["appointments"].items():
            for start in starts:
                for truck in snapshot["fleet"]:
                    row = _direct_trip(snapshot, order_id, truck, bay, start)
                    if row is not None:
                        trips[_trip_id(row)] = row
    return trips


def require_current_appointments(snapshot):
    fixed = snapshot.get("fixed_assignments", {})
    # Approving a trip freezes its row. Other alternatives for that same
    # order may still be present until the next materialisation.
    table = {key: row for key, row in snapshot.get("trips", {}).items()
             if row["order"] not in fixed or fixed[row["order"]] == key}
    if (any(row.get("release_minute", 0) > snapshot["minute"] for row in snapshot["orders"].values())
            or table != appointment_trips(snapshot)):
        raise ValueError("Refresh the released orders and trip table with data.prepare_appointments")


def prepare_appointments(source: dict) -> dict:
    """Return an isolated released cohort and its complete, current candidate table.

    Call after applying edits and before passing the same snapshot to both
    planners and the checker. Preserve previously approved candidate rows.
    """
    snapshot = deepcopy(source)
    snapshot["orders"] = {key: row for key, row in snapshot["orders"].items()
                          if row.get("release_minute", 0) <= snapshot["minute"]}
    snapshot["trips"] = appointment_trips(snapshot)
    return snapshot
