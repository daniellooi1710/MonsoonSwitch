"""Expand the dispatcher’s departure slots into single-stop round trips."""

from collections import defaultdict
from itertools import product
from urllib.parse import quote

from .contracts import CandidateRejection, PlanningSnapshot, Reason, Trip, TripCharges


def direct_trip_id(route_id, truck, driver, bay, departure):
    key = (route_id, truck, driver, bay, str(departure))
    return "direct|" + "|".join(quote(part, safe="") for part in key)


def direct_candidates(snapshot: PlanningSnapshot):
    inputs = snapshot.direct_trips
    if inputs is None:
        return
    orders_at = defaultdict(list)
    approved = {decision.order_id for decision in snapshot.fixed_approvals}
    for order in snapshot.orders:
        if order.id not in approved:
            orders_at[order.destination_id].append(order)
    routes_from = defaultdict(list)
    for route_id, route in snapshot.routes.items():
        routes_from[route.hub_id].append((route_id, route))

    for slot in inputs.slots:
        hub = snapshot.hubs.get(slot.hub_id)
        for route_id, route in routes_from[slot.hub_id]:
            if route.destination_id not in orders_at:
                continue
            for order in orders_at[route.destination_id]:
                missing = []
                if hub is None:
                    missing.append(Reason.ORIGIN_UNUSABLE)
                if any(t is None or t < 0 for t in (route.outbound_minutes, route.return_minutes)):
                    missing.append(Reason.TRAVEL_TIME_UNKNOWN)
                if route.round_trip_km is None or route.round_trip_km < 0:
                    missing.append(Reason.COST_UNKNOWN)
                teams = product(slot.truck_ids, slot.driver_ids, slot.loading_slot_ids)
                if missing:
                    for truck, driver, bay in teams:
                        key = direct_trip_id(route_id, truck, driver, bay, slot.depart)
                        yield CandidateRejection(order.id, key, tuple(missing))
                    continue
                site_arrival = slot.depart + route.outbound_minutes
                load_start = slot.depart - hub.loading_minutes(order.load_units)
                arrival = site_arrival
                if order.receiving_window is not None:
                    arrival = max(site_arrival, order.receiving_window.start)
                service_end = arrival + order.service_minutes
                returned = service_end + route.return_minutes
                for truck, driver, bay in teams:
                    key = direct_trip_id(route_id, truck, driver, bay, slot.depart)
                    vehicle = inputs.vehicles.get(truck)
                    if vehicle is None or driver not in inputs.driver_sen_per_minute:
                        reason = Reason.CAPACITY_UNKNOWN if vehicle is None else Reason.COST_UNKNOWN
                        yield CandidateRejection(order.id, key, (reason,))
                        continue
                    charges = TripCharges(
                        activation_sen=vehicle.activation_sen,
                        distance_sen=route.round_trip_km * vehicle.distance_sen_per_km,
                        toll_sen=route.toll_sen,
                        driver_sen=(returned - load_start) * inputs.driver_sen_per_minute[driver],
                        loading_sen=order.load_units * hub.loading_sen_per_carton,
                    )
                    yield Trip(
                        id=key,
                        order_id=order.id, hub_id=slot.hub_id, route_id=route_id,
                        truck_id=truck, driver_id=driver, loading_slot_id=bay,
                        load_start=load_start, depart=slot.depart, arrival=arrival,
                        return_minute=returned, capacity_units=vehicle.capacity_cartons,
                        capacity_weight_g=vehicle.capacity_weight_g,
                        capacity_volume_ml=vehicle.capacity_volume_ml,
                        trip_cost_sen=charges.total_sen, charges=charges,
                        site_arrival=site_arrival, service_end=service_end,
                    )


def generate_direct_trips(snapshot: PlanningSnapshot):
    """Yield fully specified trip candidates before feasibility screening."""
    return (candidate for candidate in direct_candidates(snapshot) if isinstance(candidate, Trip))
