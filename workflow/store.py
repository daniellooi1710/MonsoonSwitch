"""Versioned dispatch state and atomic approvals for one planning day."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Literal

from pydantic import Field, TypeAdapter

from agent import IncidentDraft, Minute

from .models import (
    ApprovalPlan,
    ApprovedAssignment,
    AssignmentReview,
    ConfirmedEvent,
    HubAccess,
    Order,
    PlanningSnapshot,
    Scenario,
    TripOption,
    WorkflowModel,
)


class WorkflowError(ValueError):
    """A dispatch action cannot be applied to the current scenario."""


class StaleSnapshotError(WorkflowError):
    """Reload and solve again before retrying the action."""


class _State(WorkflowModel):
    current_minute: Minute
    confirmed_events: tuple[ConfirmedEvent, ...] = ()
    affected_order_ids: frozenset[str] = frozenset()
    approvals: tuple[ApprovedAssignment, ...] = ()
    reviews: dict[str, AssignmentReview] = Field(default_factory=dict)


def _access_open(
    events: tuple[ConfirmedEvent, ...], hub_id: str, direction: Literal["inbound", "outbound"], minute: int
) -> bool:
    effective_event = max(
        (
            event for event in events
            if event.hub_id == hub_id
            and event.access_direction in (direction, "both")
            and event.effective_minute <= minute
        ),
        key=lambda event: (event.effective_minute, event.version),
        default=None,
    )
    return effective_event is None or effective_event.event_type == "reopening"


def _trip_has_access(trip: TripOption, events: tuple[ConfirmedEvent, ...]) -> bool:
    return (
        (trip.inbound_minute is None or _access_open(events, trip.hub_id, "inbound", trip.inbound_minute))
        and _access_open(events, trip.hub_id, "outbound", trip.departure_minute)
    )


def _can_receive(order: Order, trip: TripOption) -> bool:
    return (
        order.receiving_start_minute <= trip.arrival_minute <= order.receiving_end_minute
        and (order.late_allowed or trip.arrival_minute <= order.sla_minute)
    )


def _fits(available: dict[str, int], required: dict[str, int]) -> bool:
    return all(quantity <= available[key] for key, quantity in required.items())


def _reserve(available: dict[str, int], required: dict[str, int]) -> None:
    for key, quantity in required.items():
        available[key] -= quantity


class IncidentWorkflow:
    def __init__(self, scenario: Scenario, db_path: str | Path = ":memory:"):
        self._scenario = Scenario.model_validate_json(scenario.model_dump_json())
        self._orders = {order.order_id: order for order in self._scenario.orders}
        self._trips = {(trip.order_id, trip.trip_id): trip for trip in self._scenario.trip_options}
        self._capacity = {f"trip:{trip_id}": 1 for _, trip_id in self._trips}
        self._capacity.update(self._scenario.capacities)
        _reserve(self._capacity, self._scenario.prior_reservations)

        self._lock = RLock()
        self._db = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        try:
            with self._write():
                self._db.execute("CREATE TABLE IF NOT EXISTS scenario (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
                self._db.execute("CREATE TABLE IF NOT EXISTS snapshots (version INTEGER PRIMARY KEY, state TEXT NOT NULL)")
                payload = json.dumps(self._scenario.model_dump(mode="json"), sort_keys=True)
                stored = self._db.execute("SELECT payload FROM scenario WHERE id = 1").fetchone()
                if stored is None:
                    self._db.execute("INSERT INTO scenario VALUES (1, ?)", (payload,))
                    self._save(1, _State(current_minute=self._scenario.start_minute))
                elif stored[0] != payload:
                    raise WorkflowError("This SQLite database belongs to a different scenario.")
        except BaseException:
            self._db.close()
            raise

    @contextmanager
    def _write(self) -> Iterator[None]:
        # BEGIN IMMEDIATE serializes version checks and writes across database connections.
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            yield

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def _load(self) -> tuple[int, _State]:
        version, payload = self._db.execute(
            "SELECT version, state FROM snapshots ORDER BY version DESC LIMIT 1"
        ).fetchone()
        return version, _State.model_validate_json(payload)

    def _save(self, version: int, state: _State) -> PlanningSnapshot:
        snapshot = self._snapshot(version, state)
        self._db.execute("INSERT INTO snapshots VALUES (?, ?)", (version, state.model_dump_json()))
        return snapshot

    def _snapshot(self, version: int, state: _State) -> PlanningSnapshot:
        residual = self._capacity.copy()
        fixed_ids = {assignment.order_id for assignment in state.approvals}
        for assignment in state.approvals:
            _reserve(residual, assignment.reservations)
        open_orders = tuple(order for order in self._scenario.orders if order.order_id not in fixed_ids)
        return PlanningSnapshot(
            version=version,
            current_minute=state.current_minute,
            access_state={
                hub_id: HubAccess(
                    inbound=_access_open(state.confirmed_events, hub_id, "inbound", state.current_minute),
                    outbound=_access_open(state.confirmed_events, hub_id, "outbound", state.current_minute),
                )
                for hub_id in self._scenario.hub_ids
            },
            confirmed_events=state.confirmed_events,
            affected_order_ids=tuple(order_id for order_id in self._orders if order_id in state.affected_order_ids),
            orders=self._scenario.orders,
            open_orders=open_orders,
            trips=tuple(
                trip for trip in self._trips.values()
                if trip.order_id not in fixed_ids
                and trip.start_minute >= state.current_minute
                and _trip_has_access(trip, state.confirmed_events)
                and _can_receive(self._orders[trip.order_id], trip)
                and _fits(residual, trip.required_resources)
            ),
            residual_resources=residual,
            fixed_approvals=state.approvals,
            review_required=tuple(state.reviews.values()),
        ).model_copy(deep=True)

    def current_snapshot(self) -> PlanningSnapshot:
        with self._lock:
            return self._snapshot(*self._load())

    def confirm_event(
        self,
        edited_draft: IncidentDraft,
        *,
        now_minute: int | None = None,
        expected_version: int | None = None,
    ) -> PlanningSnapshot:
        draft = IncidentDraft.model_validate(edited_draft, from_attributes=True)
        if draft.hub_id not in self._scenario.hub_ids:
            raise WorkflowError("Select a known hub before confirming.")
        if draft.event_type is None or draft.access_direction is None or draft.effective_minute is None:
            raise WorkflowError("Confirm the event type, access direction, and effective time.")
        if draft.event_type == "reopening" and draft.reopening_certainty == "tentative":
            raise WorkflowError("Confirm restored access before recording a reopening.")
        with self._write():
            version, state = self._load()
            if expected_version is not None and expected_version != version:
                raise StaleSnapshotError("The scenario changed. Review the current state before confirming.")
            if now_minute is None:
                now_minute = max(state.current_minute, draft.reported_minute or 0)
            else:
                now_minute = TypeAdapter(Minute).validate_python(now_minute)
                if now_minute < state.current_minute:
                    raise WorkflowError("The planning clock cannot move backward.")
            next_version = version + 1
            event = ConfirmedEvent(
                version=next_version,
                hub_id=draft.hub_id,
                event_type=draft.event_type,
                access_direction=draft.access_direction,
                effective_minute=draft.effective_minute,
                draft=draft,
            )
            events = (*state.confirmed_events, event)
            affected = state.affected_order_ids | {
                order.order_id for order in self._scenario.orders
                if order.original_trip_id is not None
                and not _trip_has_access(self._trips[order.order_id, order.original_trip_id], events)
            }
            reviews = state.reviews.copy()
            approvals = []
            for assignment in state.approvals:
                if _trip_has_access(self._trips[assignment.order_id, assignment.trip_id], events):
                    approvals.append(assignment)
                else:
                    reviews[assignment.order_id] = AssignmentReview(
                        order_id=assignment.order_id, trip_id=assignment.trip_id, invalidated_version=next_version
                    )
            return self._save(next_version, _State(
                current_minute=now_minute,
                confirmed_events=events,
                affected_order_ids=affected,
                approvals=tuple(approvals),
                reviews=reviews,
            ))

    def approve_plan(self, plan: ApprovalPlan, snapshot_version: int) -> PlanningSnapshot:
        plan = ApprovalPlan.model_validate(plan, from_attributes=True)
        with self._write():
            version, state = self._load()
            if version != snapshot_version or version != plan.snapshot_version:
                raise StaleSnapshotError("The scenario changed. Solve again before approving.")
            snapshot = self._snapshot(version, state)
            fixed = {assignment.order_id: assignment for assignment in state.approvals}
            eligible = {(trip.order_id, trip.trip_id): trip for trip in snapshot.trips}
            available = snapshot.residual_resources
            approvals = list(state.approvals)
            reviews = state.reviews.copy()
            if len({assignment.order_id for assignment in plan.assignments}) != len(plan.assignments):
                raise WorkflowError("A plan must assign each order at most once.")
            for assignment in plan.assignments:
                order_id, trip_id = assignment.order_id, assignment.trip_id
                if order_id in fixed:
                    existing = fixed[order_id]
                    if (trip_id, assignment.arrival_minute) != (existing.trip_id, existing.arrival_minute):
                        raise WorkflowError(f"Order {order_id} already has a valid approval.")
                    continue
                trip = eligible.get((order_id, trip_id))
                if trip is None or assignment.arrival_minute != trip.arrival_minute:
                    raise WorkflowError(f"Trip {trip_id} is no longer eligible for order {order_id} at that arrival time.")
                required = trip.required_resources
                if not _fits(available, required):
                    raise WorkflowError(f"The plan exceeds resources for trip {trip_id}.")
                _reserve(available, required)
                approvals.append(ApprovedAssignment(
                    order_id=order_id,
                    trip_id=trip_id,
                    arrival_minute=assignment.arrival_minute,
                    approved_version=version + 1,
                    reservations=required,
                ))
                reviews.pop(order_id, None)
            return self._save(version + 1, state.model_copy(update={"approvals": tuple(approvals), "reviews": reviews}))

    def reset_scenario(self) -> PlanningSnapshot:
        with self._write():
            version, _ = self._load()
            return self._save(version + 1, _State(current_minute=self._scenario.start_minute))
