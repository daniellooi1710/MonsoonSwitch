"""Workflow inputs for the demo and the adapter to the team's shared contracts."""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent import AccessDirection, EventType, IncidentDraft, Minute


Quantity = Annotated[int, Field(strict=True, gt=0)]
Capacity = Annotated[int, Field(strict=True, ge=0)]


class WorkflowModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Order(WorkflowModel):
    order_id: str
    original_trip_id: str | None
    receiving_start_minute: Minute
    receiving_end_minute: Minute
    sla_minute: Minute
    late_allowed: bool

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.receiving_start_minute > self.receiving_end_minute:
            raise ValueError("Receiving window ends before it starts.")
        return self


class TripOption(WorkflowModel):
    order_id: str
    trip_id: str
    hub_id: str
    start_minute: Minute
    inbound_minute: Minute | None
    departure_minute: Minute
    arrival_minute: Minute
    reservations: dict[str, Quantity]

    @property
    def required_resources(self) -> dict[str, int]:
        return {**self.reservations, f"trip:{self.trip_id}": 1}

    @model_validator(mode="after")
    def validate_times(self) -> Self:
        if not self.start_minute <= self.departure_minute <= self.arrival_minute:
            raise ValueError("Trip times must be in chronological order.")
        if self.inbound_minute is not None and not (
            self.start_minute <= self.inbound_minute <= self.departure_minute
        ):
            raise ValueError("Inbound access must be required between trip start and departure.")
        return self


class Scenario(WorkflowModel):
    hub_ids: tuple[str, ...]
    start_minute: Minute
    orders: tuple[Order, ...]
    trip_options: tuple[TripOption, ...]
    capacities: dict[str, Capacity]
    prior_reservations: dict[str, Quantity]

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        orders = {order.order_id: order for order in self.orders}
        options = {(trip.order_id, trip.trip_id) for trip in self.trip_options}
        if len(orders) != len(self.orders) or len(options) != len(self.trip_options):
            raise ValueError("Order IDs and order-trip pairs must be unique.")
        if not self.hub_ids or len(set(self.hub_ids)) != len(self.hub_ids):
            raise ValueError("Scenario must supply unique hub IDs.")
        if any(key.startswith("trip:") for key in self.capacities):
            raise ValueError("The workflow supplies capacities for trip IDs.")
        known_resources = self.capacities.keys() | {f"trip:{trip_id}" for _, trip_id in options}
        if self.prior_reservations.keys() - known_resources:
            raise ValueError("Prior reservations reference an unknown resource.")
        for key, quantity in self.prior_reservations.items():
            if quantity > self.capacities.get(key, 1):
                raise ValueError(f"Prior reservations exceed capacity for {key}.")
        for order in self.orders:
            if order.original_trip_id is not None and (order.order_id, order.original_trip_id) not in options:
                raise ValueError(f"Unknown original trip for {order.order_id}.")
        for trip in self.trip_options:
            if trip.order_id not in orders or trip.hub_id not in self.hub_ids:
                raise ValueError(f"Unknown order or hub for {trip.trip_id}.")
            if trip.reservations.keys() - self.capacities.keys():
                raise ValueError(f"Unknown resource for {trip.trip_id}.")
        return self


class HubAccess(WorkflowModel):
    inbound: bool
    outbound: bool


class ConfirmedEvent(WorkflowModel):
    version: int
    hub_id: str
    event_type: EventType
    access_direction: AccessDirection
    effective_minute: Minute
    draft: IncidentDraft


class Assignment(BaseModel):
    model_config = ConfigDict(frozen=True, revalidate_instances="always")

    order_id: str
    trip_id: str
    arrival_minute: Minute


class ApprovalPlan(BaseModel):
    model_config = ConfigDict(frozen=True, revalidate_instances="always")

    snapshot_version: Capacity
    assignments: tuple[Assignment, ...]


class ApprovedAssignment(Assignment):
    approved_version: int
    reservations: dict[str, Quantity]


class AssignmentReview(WorkflowModel):
    order_id: str
    trip_id: str
    invalidated_version: int
    reason_code: Literal["ACCESS_RESTRICTED"] = "ACCESS_RESTRICTED"


class PlanningSnapshot(WorkflowModel):
    version: int
    current_minute: Minute
    access_state: dict[str, HubAccess]
    confirmed_events: tuple[ConfirmedEvent, ...]
    affected_order_ids: tuple[str, ...]
    orders: tuple[Order, ...]
    open_orders: tuple[Order, ...]
    trips: tuple[TripOption, ...]
    residual_resources: dict[str, Capacity]
    fixed_approvals: tuple[ApprovedAssignment, ...]
    review_required: tuple[AssignmentReview, ...]
