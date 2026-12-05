"""Temporary two-depot solver integration fixture for Person 2's data handoff."""

from collections import Counter
from dataclasses import replace
from random import Random

from .contracts import (
    DepartureSlot, DirectTripInputs, Hub, Order, OrderEconomics, PlanningSnapshot,
    Replenishment, Route, RouteStatus, TimeWindow, Vehicle,
)
from .generation import direct_trip_id


def demo_snapshot(scenario: str, seed: int = 7) -> PlanningSnapshot:
    """Build identical simulated demand and resources for normal and disrupted runs."""
    if scenario not in {"normal", "disrupted"}:
        raise ValueError(f"Unknown demo scenario {scenario}")
    rng = Random(seed)
    hubs = ("A", "B")
    shift = (TimeWindow(510, 1110),)
    waves = (570, 685, 800, 915)
    stock = {hub: Counter() for hub in hubs}
    vehicles, drivers, bays, routes = {}, {}, {}, {}
    slots, orders = [], []
    skus = [f"SKU-{n:02}" for n in range(16)]
    unit_weight = {sku: rng.randint(1200, 3200) for sku in skus}
    unit_volume = {sku: rng.randint(3000, 6500) for sku in skus}
    sale = {sku: rng.randint(1500, 3200) for sku in skus}
    unit_margin = {sku: rng.randint(300, 650) for sku in skus}

    for hub in hubs:
        for lane in range(4):
            truck, driver, bay = f"{hub}-T{lane}", f"{hub}-D{lane}", f"{hub}-bay{lane % 2}"
            vehicles[truck] = Vehicle(18 + lane, 55000 + 3000 * lane, 115000, 220, 20 + lane)
            drivers[driver] = 5 + lane
            bays[bay] = shift
            for wave in waves:
                slots.append(DepartureSlot(hub, wave + 20 * (lane // 2), (truck,), (driver,), (bay,)))

    for index in range(32):
        home = hubs[(index % 8) // 4]
        customer = f"C{index % 24:02}"
        for hub in hubs:
            route_id = f"{hub}/{customer}"
            if route_id not in routes:
                minutes = rng.randint(18, 24) if hub == home else rng.randint(32, 38)
                routes[route_id] = Route(
                    hub, customer, RouteStatus.CLEAR, outbound_minutes=minutes,
                    return_minutes=minutes + 2, round_trip_km=minutes, toll_sen=80,
                )
        wave, lane = waves[index // 8], index % 4
        depart = wave + 20 * (lane // 2)
        quantities = {sku: rng.randint(4, 8) for sku in rng.sample(skus, 2)}
        stock[home].update(quantities)
        revenue = sum(sale[sku] * q for sku, q in quantities.items())
        margin = sum(unit_margin[sku] * q for sku, q in quantities.items())
        cancel = index % 5 == 0
        economics = OrderEconomics(
            gross_revenue_sen=revenue, avoidable_cost_sen=revenue - margin,
            retained_revenue_if_unscheduled_sen=0 if cancel else 3 * revenue // 4,
            retained_margin_if_unscheduled_sen=0 if cancel else 3 * margin // 4,
            missed_penalty_sen=3500 if index % 7 == 0 else 1250,
            admin_sen=100, reschedule_sen=0 if cancel else 150, spoilage_sen=50,
        )
        orders.append(Order(
            id=f"O{index:02}", destination_id=customer, sku_quantities=quantities,
            load_units=sum(quantities.values()), receiving_window=TimeWindow(wave + 15, wave + 85),
            due_minute=wave + 52, mandatory_on_time=index % 7 == 0, permits_late=index % 3 != 0,
            late_charge_sen=175, unscheduled_cost_sen=None, economics=economics, service_minutes=8,
            unscheduled_action="cancellation" if cancel else "proposed_reschedule",
            weight_g=sum(unit_weight[sku] * q for sku, q in quantities.items()),
            volume_ml=sum(unit_volume[sku] * q for sku, q in quantities.items()),
            previous_trip_id=direct_trip_id(f"{home}/{customer}", f"{home}-T{lane}", f"{home}-D{lane}",
                                            f"{home}-bay{lane % 2}", depart),
        ))

    depots = {
        h: Hub(True, dict(stock[h]), base_loading_minutes=5, cartons_per_minute=4,
               loading_sen_per_carton=6) for h in hubs
    }
    # Part of the last B order's stock arrives before its wave, after the early slots.
    sku, quantity = next(iter(orders[-1].sku_quantities.items()))
    stock["B"][sku] -= quantity
    depots["B"] = replace(depots["B"], stock=dict(stock["B"]),
                          replenishments=(Replenishment(sku, quantity, 890, True),))
    if scenario == "disrupted":
        depots["A"] = replace(depots["A"], usable=False, reopening_estimate_minute=720)
    truck_windows = dict.fromkeys(vehicles, shift)
    driver_windows = dict.fromkeys(drivers, shift)
    # An unaffected B morning commitment is already deducted from these calendars.
    truck_windows["B-T0"] = driver_windows["B-D0"] = (TimeWindow(540, 1110),)
    bays["B-bay0"] = (TimeWindow(520, 1110),)
    return PlanningSnapshot(
        orders=tuple(orders), trips=(), hubs=depots, routes=routes,
        accessible_destinations=frozenset(o.destination_id for o in orders),
        trucks=truck_windows, drivers=driver_windows, loading_slots=bays,
        direct_trips=DirectTripInputs(tuple(slots), vehicles, drivers),
        now_minute=510, version=f"solver-demo-{seed}-{scenario}", committed_cost_sen=900,
    )
