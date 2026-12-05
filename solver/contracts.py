"""Provisional solver boundary until the project publishes shared contracts.

Amounts are integer sen. Times are integer minutes after midnight.
Receiving windows include their endpoints. Resource windows are half-open.
"""

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal, Mapping
from uuid import uuid4


class RouteStatus(StrEnum):
    CLEAR = "clear"
    CLOSED = "closed"
    TENTATIVE = "tentative"


class PlanStatus(StrEnum):
    OPTIMAL = "optimal"
    FEASIBLE = "feasible"
    NO_RESULT = "no_result"


class Outcome(StrEnum):
    SCHEDULED = "scheduled"
    UNSCHEDULED = "unscheduled"


class Reason(StrEnum):
    ORIGIN_UNUSABLE = "origin_unusable"
    ROUTE_UNAVAILABLE = "route_unavailable"
    DESTINATION_INACCESSIBLE = "destination_inaccessible"
    INVALID_TRIP_TIMES = "invalid_trip_times"
    OUTSIDE_RECEIVING_WINDOW = "outside_receiving_window"
    LATE_NOT_PERMITTED = "late_not_permitted"
    INSUFFICIENT_CAPACITY = "insufficient_capacity"
    INSUFFICIENT_STOCK = "insufficient_stock"
    TRUCK_UNAVAILABLE = "truck_unavailable"
    DRIVER_UNAVAILABLE = "driver_unavailable"
    LOADING_SLOT_UNAVAILABLE = "loading_slot_unavailable"
    NO_CANDIDATE = "no_candidate"
    NOT_ALLOCATED = "not_allocated"
    RECEIVING_WINDOW_UNCONFIRMED = "receiving_window_unconfirmed"
    LOADING_TIME_INSUFFICIENT = "loading_time_insufficient"
    COST_UNKNOWN = "cost_unknown"
    TRIP_ALREADY_APPROVED = "trip_already_approved"
    RESOURCE_CONTENTION = "resource_contention"
    ECONOMICALLY_DOMINATED = "economically_dominated"
    CAPACITY_UNKNOWN = "capacity_unknown"
    TRAVEL_TIME_UNKNOWN = "travel_time_unknown"


@dataclass(frozen=True)
class TimeWindow:
    start: int
    end: int


@dataclass(frozen=True)
class OrderEconomics:
    gross_revenue_sen: int
    avoidable_cost_sen: int
    retained_revenue_if_unscheduled_sen: int
    retained_margin_if_unscheduled_sen: int
    missed_penalty_sen: int = 0
    reschedule_sen: int = 0
    admin_sen: int = 0
    spoilage_sen: int = 0

    @property
    def margin_sen(self) -> int:
        return self.gross_revenue_sen - self.avoidable_cost_sen


@dataclass(frozen=True)
class Order:
    id: str
    destination_id: str
    sku_quantities: Mapping[str, int]
    load_units: int
    receiving_window: TimeWindow | None
    due_minute: int
    mandatory_on_time: bool
    permits_late: bool
    late_charge_sen: int | None
    unscheduled_cost_sen: int | None
    weight_g: int | None = None
    volume_ml: int | None = None
    unscheduled_action: Literal["hold", "proposed_reschedule", "cancellation"] = "hold"
    previous_trip_id: str | None = None
    delivery_revenue_sen: int | None = None
    delivery_margin_sen: int | None = None
    deferred_revenue_sen: int | None = None
    deferred_margin_sen: int | None = None
    economics: OrderEconomics | None = None
    service_minutes: int = 0


@dataclass(frozen=True)
class Replenishment:
    sku: str
    quantity: int
    minute: int
    confirmed: bool


@dataclass(frozen=True)
class Hub:
    usable: bool
    stock: Mapping[str, int]
    replenishments: tuple[Replenishment, ...] = ()
    access_from_minute: int = 0
    reopening_estimate_minute: int | None = None
    outbound_windows: tuple[TimeWindow, ...] | None = None
    inbound_windows: tuple[TimeWindow, ...] | None = None
    base_loading_minutes: int = 0
    cartons_per_minute: int | None = None
    loading_sen_per_carton: int = 0

    def loading_minutes(self, cartons: int) -> int:
        rate = self.cartons_per_minute
        if rate is None:
            return self.base_loading_minutes
        if rate <= 0:
            raise ValueError("cartons_per_minute must be positive")
        return self.base_loading_minutes + (cartons + rate - 1) // rate

    def stock_at(self, sku: str, minute: int) -> int:
        return self.stock.get(sku, 0) + sum(
            item.quantity for item in self.replenishments
            if item.confirmed and item.sku == sku and item.minute <= minute
        )


@dataclass(frozen=True)
class Route:
    hub_id: str
    destination_id: str
    status: RouteStatus
    reopening_estimate_minute: int | None = None
    clear_from_minute: int = 0
    outbound_minutes: int | None = None
    return_minutes: int | None = None
    round_trip_km: int | None = None
    toll_sen: int = 0


@dataclass(frozen=True)
class Vehicle:
    capacity_cartons: int
    capacity_weight_g: int
    capacity_volume_ml: int
    activation_sen: int
    distance_sen_per_km: int


@dataclass(frozen=True)
class DepartureSlot:
    hub_id: str
    depart: int
    truck_ids: tuple[str, ...]
    driver_ids: tuple[str, ...]
    loading_slot_ids: tuple[str, ...]


@dataclass(frozen=True)
class DirectTripInputs:
    slots: tuple[DepartureSlot, ...]
    vehicles: Mapping[str, Vehicle]
    driver_sen_per_minute: Mapping[str, int]


@dataclass(frozen=True)
class TripCharges:
    activation_sen: int
    distance_sen: int
    toll_sen: int
    driver_sen: int
    loading_sen: int
    overtime_premium_sen: int = 0

    @property
    def total_sen(self) -> int:
        return (self.activation_sen + self.distance_sen + self.toll_sen +
                self.driver_sen + self.loading_sen + self.overtime_premium_sen)


@dataclass(frozen=True)
class Trip:
    id: str
    order_id: str
    hub_id: str
    route_id: str
    truck_id: str
    driver_id: str
    loading_slot_id: str
    load_start: int
    depart: int
    arrival: int
    return_minute: int
    capacity_units: int
    trip_cost_sen: int | None
    includes_late_charge: bool = False
    capacity_weight_g: int | None = None
    capacity_volume_ml: int | None = None
    site_arrival: int | None = None
    service_end: int | None = None
    charges: TripCharges | None = None


@dataclass(frozen=True)
class CostBreakdown:
    trip_sen: int = 0
    late_sen: int = 0
    unscheduled_sen: int = 0
    bundled_trip_and_late_sen: int = 0
    trip_items: TripCharges | None = None
    missed_penalty_sen: int = 0
    lost_contribution_sen: int = 0
    reschedule_sen: int = 0
    admin_sen: int = 0
    spoilage_sen: int = 0

    @property
    def total_sen(self) -> int:
        return (self.trip_sen + self.late_sen + self.unscheduled_sen + self.bundled_trip_and_late_sen +
                self.missed_penalty_sen + self.lost_contribution_sen + self.reschedule_sen +
                self.admin_sen + self.spoilage_sen +
                (self.trip_items.total_sen if self.trip_items is not None else 0))


@dataclass(frozen=True)
class OrderDecision:
    order_id: str
    outcome: Outcome
    trip_id: str | None = None
    hub_id: str | None = None
    arrival_minute: int | None = None
    mandatory_on_time_miss: bool = False
    costs: CostBreakdown = field(default_factory=CostBreakdown)
    reasons: tuple[Reason, ...] = ()
    late: bool | None = None
    unscheduled_action: str | None = None
    expected_revenue_sen: int | None = None
    expected_margin_sen: int | None = None
    chosen_trip: Trip | None = None
    order_inputs: Order | None = None


@dataclass(frozen=True)
class PlanningSnapshot:
    """Open orders and availability after deductions for fixed approvals."""

    orders: tuple[Order, ...]
    trips: tuple[Trip, ...]
    hubs: Mapping[str, Hub]
    routes: Mapping[str, Route]
    accessible_destinations: frozenset[str]
    trucks: Mapping[str, tuple[TimeWindow, ...]]
    drivers: Mapping[str, tuple[TimeWindow, ...]]
    loading_slots: Mapping[str, tuple[TimeWindow, ...]]
    fixed_approvals: tuple[OrderDecision, ...] = ()
    now_minute: int = 0
    version: str = "unversioned"
    direct_trips: DirectTripInputs | None = None
    max_candidates_per_order: int | None = None
    committed_cost_sen: int | None = None


Snapshot = PlanningSnapshot


@dataclass(frozen=True)
class PlanningPolicy:
    time_limit_seconds: float = 5.0
    protect_mandatory_on_time: bool = True


@dataclass(frozen=True)
class SolveStage:
    objective: str
    status: str
    lower_bound: int | None
    incumbent_value: int | None


@dataclass(frozen=True)
class CandidateRejection:
    order_id: str
    trip_id: str
    reasons: tuple[Reason, ...]


@dataclass(frozen=True)
class EligibilityResult:
    eligible: tuple[Trip, ...]
    rejected: tuple[CandidateRejection, ...]
    limited_order_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanResult:
    status: PlanStatus
    decisions: tuple[OrderDecision, ...]
    fixed_approvals: tuple[OrderDecision, ...]
    mandatory_on_time_misses: int | None
    incremental_cost_sen: int | None
    cohort_total_sen: int | None
    solver_status: str
    snapshot_version: str
    stages: tuple[SolveStage, ...]
    runtime_seconds: float
    on_time_count: int | None
    late_count: int | None
    unscheduled_count: int | None
    expected_revenue_sen: int | None
    expected_margin_sen: int | None
    limited_order_ids: tuple[str, ...] = ()
    committed_cost_sen: int | None = None
    cohort_ledger_sen: Mapping[str, int] | None = None
    changed_assignments: int | None = None
    extra_trips: int | None = None
    plan_id: str = field(default_factory=lambda: str(uuid4()))
    schema_version: str = "solver-preview/1"
    simulated: bool = True

    @property
    def assignments(self) -> tuple[OrderDecision, ...]:
        return tuple(d for d in self.decisions if d.outcome == Outcome.SCHEDULED)

    @property
    def skipped_orders(self) -> tuple[OrderDecision, ...]:
        return tuple(d for d in self.decisions if d.outcome == Outcome.UNSCHEDULED)
