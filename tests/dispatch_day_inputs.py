"""Test-only source overlays until verification publishes its dispatch_day fixture."""

from data import prepare_appointments


def _order(customer, sku, cartons, window, release, *, mandatory=False, defer=False):
    price, cost = {"RICE": (50, 32), "MILK": (36, 24)}[sku]
    return {
        "customer": customer, "sku": {sku: cartons}, "release_minute": release,
        "service_minutes": 4, "window": list(window), "sla": window[1],
        "mandatory": mandatory, "urgent": customer == "restaurant", "late_allowed": False,
        "late_cost": 6 if defer else 0,
        "finance": {
            "gross_revenue": price * cartons, "avoidable_cogs": cost * cartons,
            "unscheduled_outcome": "deferred" if defer else "cancelled",
            "deferred_loss_percent": 50 if defer else 0,
            "missed_penalty": 120 if mandatory else 0, "outcome_admin": 0,
        },
    }


def dispatch_source(minute, *, consent=True, receipt=True):
    slots = {"A1": "A", "A2": "A", "B1": "B"}
    fleet = {truck: {"hub": truck[0], "driver": truck.replace("T", "D"), "max_cartons": 16,
                    "max_grams": 16000, "max_millilitres": 16000} for truck in ("AT1", "AT2", "BT1")}
    source = {
        "name": "dispatch_day", "seed": 2026, "minute": minute, "events": [],
        "hubs": {"A": {"stock": {"RICE": 32}}, "B": {"stock": {"WATER": 1, "MILK": 0}}},
        "products": {sku: {"grams": 1000, "millilitres": 1000} for sku in ("RICE", "MILK", "WATER")},
        "fleet": fleet,
        "orders": {
            "SUP": _order("supermarket", "RICE", 12, (530, 550), 480, mandatory=True),
            "MEAL": _order("restaurant", "RICE", 6, (530, 550), 480),
            "G1": _order("grocer", "MILK", 8, (550, 580), 480, defer=True),
            "G2": _order("grocer", "MILK", 4, (660, 690), 605),
        },
        "availability": {
            "truck": {key: [450, 720] for key in fleet},
            "driver": {v["driver"]: [450, 720] for v in fleet.values()},
            "slot": {bay: {"hub": hub, "window": [450, 720], "base_minutes": 4,
                           "cartons_per_minute": 4} for bay, hub in slots.items()},
        },
        "appointments": {"A1": [520, 570, 610, 650], "A2": [520, 570, 610, 650], "B1": [540, 610, 650]},
        "travel": {"A": {"supermarket": {"km": 12, "minutes": 12}, "restaurant": {"km": 10, "minutes": 10}},
                   "B": {"grocer": {"km": 10, "minutes": 10}}},
        "tariffs": {"rm_per_km": 1, "driver_rm_per_trip": 8, "loading_rm_per_trip": 4},
        "reservations": {"LOCK": {"hub": "B", "truck": "BT1", "driver": "BD1", "slot": "B1",
                                  "start": 455, "depart": 470, "end": 535, "sku": {"WATER": 1}, "cost": 18}},
        "replenishments": [{"id": "milk-refill", "hub": "B", "sku": "MILK", "quantity": 12,
                            "minute": 540 if minute < 515 else 600,
                            "confirmed": minute < 515 or (receipt and minute >= 600)}],
        "unavailability": [],
    }
    if minute >= 500:
        source["unavailability"].append({"kind": "slot", "resource": "A2", "start": 500,
                                         "end": 620 if minute >= 620 else 1440})
    if minute >= 565 and consent:
        source["orders"]["G1"].update(window=[550, 640], late_allowed=True)
    opening = prepare_appointments({**source, "minute": 480})
    original = {}
    for key, trip in opening["trips"].items():
        assignment = (trip["order"], trip["truck"], trip["slot"], trip["start"])
        if assignment in {("SUP", "AT1", "A1", 520), ("MEAL", "AT2", "A2", 520), ("G1", "BT1", "B1", 540)}:
            original[trip["order"]] = key
    source["original_assignments"] = original
    if minute >= 520:
        source["fixed_assignments"] = {"SUP": original["SUP"]}
        source["trips"] = opening["trips"]
    return prepare_appointments(source)
