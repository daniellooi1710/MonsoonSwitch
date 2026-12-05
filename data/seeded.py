"""Deterministic synthetic two-depot scenarios."""

from collections import Counter
from random import Random


SCALES = {"smoke": (10, 8, 8, 2), "main": (36, 24, 18, 5)}
DEFAULT_SEED = 2026


def generate_scenario(name: str, seed: int = DEFAULT_SEED) -> dict:
    order_count, customer_count, sku_count, fleet_size = SCALES[name]
    rng = Random(seed)
    products = {
        f"SKU{i:02}": {
            "grams": rng.randint(2500, 12000),
            "millilitres": rng.randint(6000, 22000),
            "avoidable_cost": rng.randint(12, 32),
            "price": rng.randint(40, 62),
        }
        for i in range(sku_count)
    }
    customers = [f"C{i:02}" for i in range(customer_count)]
    home_distances = {customer: rng.randint(8, 18) for customer in customers}
    fleet = {}
    availability = {"truck": {}, "driver": {}, "slot": {}}
    for hub in ("A", "B"):
        for index in range(fleet_size):
            resource = f"{hub}{index}"
            fleet[resource] = {
                "max_grams": 192000 + 73000 * (index % 2),
                "max_millilitres": 352000 + 128000 * (index % 2),
                "max_cartons": 20 + 5 * (index % 2),
            }
            availability["truck"][resource] = [470, 1200]
            availability["driver"][resource] = [470, 1200]
        for bay in range(2 if name == "smoke" else 3):
            availability["slot"][f"{hub}-bay{bay}"] = {
                "hub": hub, "window": [470, 1200], "base_minutes": 4, "cartons_per_minute": 4
            }
    orders, trips, original, travel = {}, {}, {}, {}
    demand = {"A": Counter(), "B": Counter()}
    for index in range(order_count):
        order_id = f"O{index:02}"
        customer = customers[index % customer_count]
        home = "AB"[index % 2]
        route_index = index // 2
        wave, vehicle = divmod(route_index, fleet_size)
        start = 525 + 110 * wave
        cartons = rng.randint(8, 13) if name == "smoke" else rng.randint(9, 16)
        lines = Counter(rng.choices(list(products), k=cartons))
        while len(lines) > 5:
            smallest = min(lines, key=lines.get)
            quantity = lines.pop(smallest)
            lines[max(lines, key=lines.get)] += quantity
        demand[home].update(lines)
        revenue = sum(products[sku]["price"] * quantity for sku, quantity in lines.items())
        cogs = sum(products[sku]["avoidable_cost"] * quantity for sku, quantity in lines.items())
        late_allowed = index % 3 != 0
        orders[order_id] = {
            "customer": customer, "sku": dict(lines), "mandatory": index % 11 == 0,
            "sla": start + 48, "window": [start + 12, start + (78 if late_allowed else 48)],
            "late_allowed": late_allowed, "late_cost": 8 + index % 9,
            "finance": {
                "gross_revenue": revenue, "avoidable_cogs": cogs,
                "unscheduled_outcome": "cancelled" if index % 4 == 0 else "deferred",
                "deferred_loss_percent": 25,
                "missed_penalty": 90 if index % 11 == 0 else 12,
                "outcome_admin": 5,
            },
        }
        for hub in ("A", "B"):
            # Customer IDs repeat only after an even number of orders, preserving their home depot.
            distance = home_distances[customer] + (0 if hub == home else 17)
            travel.setdefault(hub, {})[customer] = {"km": distance, "minutes": distance}
            resource = f"{hub}{vehicle}"
            bay_count = 2 if name == "smoke" else 3
            bay = vehicle % bay_count if hub == home else 0
            load_start = start + (12 * (vehicle // bay_count) if hub == home else 0)
            depart = load_start + 4 + (cartons + 3) // 4
            trip_id = f"{hub}-{order_id}"
            trips[trip_id] = {
                "order": order_id, "hub": hub, "gate": f"{hub}-{'east' if vehicle % 2 == 0 else 'west'}",
                "truck": resource, "driver": resource, "slot": f"{hub}-bay{bay}",
                "start": load_start, "depart": depart, "arrive": depart + distance,
                "end": depart + 2 * distance + 6, "distance_km": distance,
                "incremental_costs": {"transport": 8 + distance, "manpower": 12, "loading": 5},
            }
            if hub == home:
                original[order_id] = trip_id
    refill_sku = next(iter(products))
    locked_sku = {refill_sku: 2}
    hubs = {
        hub: {"stock": {sku: demand[hub][sku] + (2 if sku == refill_sku else 5) for sku in products}}
        for hub in demand
    }
    return {
        "name": name, "seed": seed, "initial_minute": 480,
        "hubs": hubs, "products": products, "fleet": fleet, "customers": customers,
        "travel": travel, "orders": orders, "availability": availability, "trips": trips,
        "original_assignments": original,
        "reservations": {
            "locked-B": {"hub": "B", "sku": locked_sku, "truck": "B0", "driver": "B0",
                         "slot": "B-bay0", "start": 475, "depart": 484, "arrive": 496,
                         "end": 515, "cost": 29},
        },
        "replenishments": [
            {"hub": "B", "sku": refill_sku, "quantity": 12, "minute": 660, "confirmed": True},
            {"hub": "B", "sku": refill_sku, "quantity": 12, "minute": 540, "confirmed": False},
        ],
        "events": [],
    }
