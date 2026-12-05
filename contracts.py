"""Draft handoff types for the dispatcher demo."""

from dataclasses import dataclass
from typing import Literal

EventKind = Literal["Closure", "Reopening"]
ServiceStatus = Literal["Scheduled on time", "Scheduled late", "Unscheduled"]


@dataclass(frozen=True)
class IncidentDraft:
    report: str
    hub: str
    kind: EventKind
    minute: int
    access_direction: Literal["Inbound", "Outbound", "Both"] = "Both"
    reopening_estimate_minute: int | None = None
    reopening_certainty: Literal["Tentative", "Confirmed"] | None = None


@dataclass(frozen=True)
class Order:
    id: str
    window_start: int
    window_end: int
    sla_minute: int | None = None


@dataclass(frozen=True)
class Assignment:
    order_id: str
    hub: str | None
    arrival_minute: int | None
    status: ServiceStatus
    reason: str
    trip_id: str | None = None


@dataclass(frozen=True)
class PlanningSnapshot:
    revision: int
    event: IncidentDraft
    affected_orders: tuple[Order, ...]
    approved: tuple[Assignment, ...]


@dataclass(frozen=True)
class PlanResult:
    revision: int
    name: str
    assignments: tuple[Assignment, ...]
    total_rm: int
    added_trip_rm: int | None = None
