"""Temporary synthetic fixture for integrating the workflow before the shared fixture."""

from agent import IncidentDraft

from .models import Order, Scenario, TripOption


SAMPLE_CLOSURE_REPORT = "Lori tak boleh masuk Hub A sekarang. Mungkin tengah hari baru buka."


def sample_closure_draft() -> IncidentDraft:
    """Editable simulated example for a report received at 09:00 in Kuala Lumpur."""
    return IncidentDraft(
        hub_id="Hub A",
        event_type="restriction",
        access_direction="inbound",
        effective_minute=540,
        reported_minute=540,
        reopening_estimate_minute=720,
        reopening_certainty="tentative",
        evidence=SAMPLE_CLOSURE_REPORT,
    )


def _trip(order_id: str, trip_id: str, hub: str, start: int, departure: int, arrival: int, cost: int) -> TripOption:
    return TripOption(
        order_id=order_id,
        trip_id=trip_id,
        hub_id=hub,
        start_minute=start,
        inbound_minute=start,
        departure_minute=departure,
        arrival_minute=arrival,
        cost_rm=cost,
        reservations={
            f"stock:{hub}:produce": 2,
            f"truck:{trip_id}": 1,
            f"driver:{trip_id}": 1,
            f"loading:{hub}:{start}": 1,
        },
    )


def demo_scenario() -> Scenario:
    orders = (
        Order(order_id="U", original_trip_id="A-U", receiving_start_minute=570,
              receiving_end_minute=660, sla_minute=625, late_allowed=False, mandatory=True, unassigned_cost_rm=50),
        Order(order_id="F", original_trip_id="A-F", receiving_start_minute=610,
              receiving_end_minute=630, sla_minute=630, late_allowed=False, unassigned_cost_rm=50),
        Order(order_id="L", original_trip_id="A-L", receiving_start_minute=600,
              receiving_end_minute=840, sla_minute=670, late_allowed=True, unassigned_cost_rm=15),
    )
    trips = (
        _trip("U", "A-U", "Hub A", 550, 560, 590, 5),
        _trip("F", "A-F", "Hub A", 560, 575, 615, 5),
        _trip("L", "A-L", "Hub A", 570, 585, 630, 5),
        _trip("U", "B-SHARED", "Hub B", 560, 575, 600, 10),
        _trip("F", "B-SHARED", "Hub B", 560, 575, 620, 16),
        _trip("U", "D-U", "Hub D", 560, 570, 605, 22),
        _trip("F", "D-F", "Hub D", 585, 600, 640, 25),
        _trip("L", "D-L", "Hub D", 710, 730, 770, 40),
        _trip("L", "A-L-LATE", "Hub A", 750, 765, 795, 6),
    )
    prior = {"stock:Hub B:produce": 5, "truck:fixed": 1, "driver:fixed": 1, "loading:Hub B:fixed": 1}
    capacities = {key: 1 for trip in trips for key in trip.reservations}
    capacities.update(prior)
    capacities.update({f"stock:{hub}:produce": 12 for hub in ("Hub A", "Hub B", "Hub D")})
    return Scenario(
        hub_ids=("Hub A", "Hub B", "Hub D"),
        start_minute=540,
        orders=orders,
        trip_options=trips,
        capacities=capacities,
        prior_reservations=prior,
    )
