"""Workflow inputs for the demo and the adapter to the team's shared contracts."""

from typing import Annotated, Literal, Self
from uuid import uuid4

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
    mandatory: bool = False
    unassigned_cost_rm: Capacity = 0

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
    cost_rm: Capacity = 0
    truck_id: str | None = None
    gate_id: str | None = None
    available_from: Minute = 0
    requires_confirmed_reopening: bool = False
    return_access_minute: Minute | None = None
    static_issue: str | None = None

    @property
    def required_resources(self) -> dict[str, int]:
        return {**self.reservations, f"trip:{self.trip_id}": 1}

    def uses_resource(self, resource_id: str) -> bool:
        return resource_id in self.reservations or (self.truck_id is not None and resource_id == f"truck:{self.truck_id}")

    @model_validator(mode="after")
    def validate_times(self) -> Self:
        if not self.start_minute <= self.departure_minute <= self.arrival_minute:
            raise ValueError("Trip times must be in chronological order.")
        if self.inbound_minute is not None and not (
            self.start_minute <= self.inbound_minute <= self.departure_minute
        ):
            raise ValueError("Inbound access must be required between trip start and departure.")
        return self


class Replenishment(WorkflowModel):
    kind: Literal["replenishment"] = "replenishment"
    resource_id: str
    effective_minute: Minute
    quantity: Quantity


class Scenario(WorkflowModel):
    hub_ids: tuple[str, ...]
    start_minute: Minute
    orders: tuple[Order, ...]
    trip_options: tuple[TripOption, ...]
    capacities: dict[str, Capacity]
    prior_reservations: dict[str, Quantity]
    confirmed_replenishments: tuple[Replenishment, ...] = ()
    committed_costs_rm: dict[str, Capacity] = Field(default_factory=dict)
    source_digest: str | None = None

    @model_validator(mode="after")
    def validate_references(self) -> Self:
        orders = {order.order_id: order for order in self.orders}
        options = {(trip.order_id, trip.trip_id) for trip in self.trip_options}
        if len(orders) != len(self.orders) or len(options) != len(self.trip_options):
            raise ValueError("Order IDs and order-trip pairs must be unique.")
        if not self.hub_ids or len(set(self.hub_ids)) != len(self.hub_ids):
            raise ValueError("Scenario must supply unique hub IDs.")
        if any(key.startswith(("trip:", "stock_at:")) for key in self.capacities):
            raise ValueError("Trip and time-bucket capacities are reserved for the workflow.")
        known_resources = self.capacities.keys() | {f"trip:{trip_id}" for _, trip_id in options}
        if self.prior_reservations.keys() - known_resources:
            raise ValueError("Prior reservations reference an unknown resource.")
        if any(item.resource_id not in self.capacities for item in self.confirmed_replenishments):
            raise ValueError("Replenishment references an unknown resource.")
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


class CustomerConsent(WorkflowModel):
    kind: Literal["customer_consent"] = "customer_consent"
    order_id: str
    receiving_start_minute: Minute
    receiving_end_minute: Minute
    late_allowed: bool


class TruckDelay(WorkflowModel):
    kind: Literal["truck_delay"] = "truck_delay"
    resource_id: str
    available_minute: Minute


OperationalChange = Annotated[CustomerConsent | TruckDelay | Replenishment, Field(discriminator="kind")]
ScenarioChange = IncidentDraft | OperationalChange


class ConfirmedChange(WorkflowModel):
    version: int
    confirmed_minute: Minute
    change: OperationalChange


class StockLimit(WorkflowModel):
    resource_id: str
    minute: Minute
    available: Capacity

    @property
    def key(self) -> str:
        return f"stock_at:{self.resource_id}@{self.minute}"


class Assignment(BaseModel):
    model_config = ConfigDict(frozen=True, revalidate_instances="always")

    order_id: str
    trip_id: str
    arrival_minute: Minute


class ApprovalPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, revalidate_instances="always")

    snapshot_version: Capacity
    plan_id: str = Field(default_factory=lambda: uuid4().hex, min_length=1, max_length=128)
    scenario_id: str | None = None
    assignments: tuple[Assignment, ...]


class ApprovedAssignment(Assignment):
    approved_version: int
    reservations: dict[str, Quantity]


class AssignmentReview(WorkflowModel):
    order_id: str
    trip_id: str
    invalidated_version: int
    reason_code: Literal["ACCESS_RESTRICTED", "TRUCK_DELAY", "RECEIVING_WINDOW", "DISPATCH_INPUT_CHANGED"]


class PlanningSnapshot(WorkflowModel):
    version: int
    scenario_id: str
    hypothetical: bool = False
    current_minute: Minute
    access_state: dict[str, HubAccess]
    gate_access: dict[str, dict[str, HubAccess]] = Field(default_factory=dict)
    confirmed_events: tuple[ConfirmedEvent, ...]
    confirmed_changes: tuple[ConfirmedChange, ...] = ()
    replan_reason: str | None = None
    affected_order_ids: tuple[str, ...]
    orders: tuple[Order, ...]
    open_orders: tuple[Order, ...]
    trips: tuple[TripOption, ...]
    candidate_trips: tuple[TripOption, ...]
    residual_resources: dict[str, Capacity]
    committed_costs_rm: dict[str, Capacity] = Field(default_factory=dict)
    stock_limits: tuple[StockLimit, ...] = ()
    fixed_approvals: tuple[ApprovedAssignment, ...]
    review_required: tuple[AssignmentReview, ...]

    def available_resources(self) -> dict[str, int]:
        return {**self.residual_resources, **{limit.key: limit.available for limit in self.stock_limits}}

    def required_resources(self, trip: TripOption) -> dict[str, int]:
        return {
            **trip.required_resources,
            **{
                limit.key: trip.reservations[limit.resource_id]
                for limit in self.stock_limits
                if limit.minute >= trip.start_minute and limit.resource_id in trip.reservations
            },
        }


Policy = Literal["mandatory_first", "minimize_loss"]


class PlanTotals(WorkflowModel):
    total_cost_rm: Capacity
    new_assignment_cost_rm: Capacity
    on_time: Capacity
    late: Capacity
    unassigned: Capacity
    mandatory_misses: Capacity


class PlanResult(ApprovalPlan):
    scenario_id: str
    strategy: Literal["greedy", "cp_sat"]
    status: Literal["FEASIBLE", "OPTIMAL"]
    decision_evidence: dict[str, list[dict]] = Field(default_factory=dict)
    skipped_order_ids: tuple[str, ...]
    totals: PlanTotals
    ledger_rm: dict[str, Capacity] | None = None


class CheckResult(WorkflowModel):
    valid: bool
    errors: tuple[str, ...] = ()


class ApprovalRecord(WorkflowModel):
    plan: PlanResult | ApprovalPlan
    approved_version: int
    changed_order_ids: tuple[str, ...]


class Notice(WorkflowModel):
    order_id: str
    trip_id: str
    audience: Literal["customer", "driver"]
    english: str
    malay: str
