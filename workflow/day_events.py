"""Dispatcher-confirmed inputs for the playable day. Times are local minutes."""

from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator

from agent import Minute
from .models import CustomerConsent, PlanningSnapshot, Quantity, WorkflowModel


class Receipt(WorkflowModel):
    kind: Literal["receipt"] = "receipt"
    receipt_id: str
    hub: str
    sku: str
    quantity: Quantity
    arrival_minute: Minute


class BayStatus(WorkflowModel):
    kind: Literal["bay_status"] = "bay_status"
    slot: str
    open: StrictBool
    estimate_minute: Minute | None = None


class DepotStatus(WorkflowModel):
    kind: Literal["depot_status"] = "depot_status"
    hub: str
    open: StrictBool
    estimate_minute: Minute | None = None


class ResourceDelay(WorkflowModel):
    kind: Literal["resource_delay"] = "resource_delay"
    resource: Literal["truck", "driver"]
    resource_id: str
    available_minute: Minute


class ProcessingRate(WorkflowModel):
    kind: Literal["processing_rate"] = "processing_rate"
    slot: str
    cartons_per_minute: Quantity


class TravelTime(WorkflowModel):
    kind: Literal["travel_time"] = "travel_time"
    hub: str
    customer: str
    minutes: Quantity


class OrderQuantity(WorkflowModel):
    kind: Literal["order_quantity"] = "order_quantity"
    order_id: str
    sku: dict[str, Quantity] = Field(min_length=1)


class NewOrder(WorkflowModel):
    kind: Literal["new_order"] = "new_order"
    order_id: str
    order: dict


DayChange = Annotated[
    Receipt | BayStatus | DepotStatus | ResourceDelay | ProcessingRate | TravelTime | CustomerConsent | OrderQuantity | NewOrder,
    Field(discriminator="kind"),
]


class DayEvent(WorkflowModel):
    event_id: str = Field(min_length=1, max_length=128)
    reported_minute: Minute
    effective_minute: Minute
    confirmed: StrictBool = True
    change: DayChange

    @model_validator(mode="after")
    def validate_times(self):
        if isinstance(self.change, CustomerConsent):
            if self.change.receiving_start_minute > self.change.receiving_end_minute:
                raise ValueError("Receiving window ends before it starts.")
        if isinstance(self.change, ResourceDelay) and self.change.available_minute < self.effective_minute:
            raise ValueError("Availability precedes the start of the delay.")
        return self


class DaySnapshot(PlanningSnapshot):
    dataset: Literal["dispatch_day"] = "dispatch_day"
    view: Literal["live", "historical", "what_if"]
    planning_source: dict
    order_states: dict[str, dict]
    history: tuple[dict, ...]
    event_log: tuple[dict, ...]
    inventory: dict[str, dict[str, dict[str, int]]]
    realised_rm: dict[str, int]
    commitments: dict[str, dict]
    bay_open: dict[str, bool]
    resource_delays: dict[str, dict[str, int]]
    last_comparison: dict | None
