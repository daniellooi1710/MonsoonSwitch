"""Versioned dispatch state and atomic approvals for one planning day."""

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Literal
from uuid import uuid4

from pydantic import Field, TypeAdapter

from agent import IncidentDraft, Minute

from .checks import check_plan
from .models import (
    ApprovalPlan,
    ApprovalRecord,
    ApprovedAssignment,
    AssignmentReview,
    CheckResult,
    ConfirmedChange,
    ConfirmedEvent,
    CustomerConsent,
    HubAccess,
    Notice,
    OperationalChange,
    Order,
    PlanningSnapshot,
    PlanResult,
    Policy,
    Replenishment,
    Scenario,
    ScenarioChange,
    StockLimit,
    TruckDelay,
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
    confirmed_changes: tuple[ConfirmedChange, ...] = ()
    replan_reason: str | None = None
    affected_order_ids: frozenset[str] = frozenset()
    approvals: tuple[ApprovedAssignment, ...] = ()
    reviews: dict[str, AssignmentReview] = Field(default_factory=dict)


def _access_open(
    events: tuple[ConfirmedEvent, ...], hub_id: str, direction: Literal["inbound", "outbound"], minute: int,
    gate_id: str | None = None,
) -> bool:
    if gate_id is not None and not _access_open(events, hub_id, direction, minute):
        return False
    effective_event = max(
        (
            event for event in events
            if event.hub_id == hub_id
            and event.draft.gate_id == gate_id
            and event.access_direction in (direction, "both")
            and event.effective_minute <= minute
        ),
        key=lambda event: (event.effective_minute, event.version),
        default=None,
    )
    return effective_event is None or effective_event.event_type == "reopening"


def _trip_has_access(trip: TripOption, events: tuple[ConfirmedEvent, ...]) -> bool:
    checkpoints = (("inbound", trip.inbound_minute), ("outbound", trip.departure_minute),
                   ("inbound", trip.return_access_minute))
    return all(
        _access_open(events, trip.hub_id, direction, minute, trip.gate_id)
        for direction, minute in checkpoints if minute is not None
    )


def _can_receive(order: Order, trip: TripOption) -> bool:
    return (
        order.receiving_start_minute <= trip.arrival_minute <= order.receiving_end_minute
        and (order.late_allowed or trip.arrival_minute <= order.sla_minute)
    )


def _restriction_reason(
    trip: TripOption, order: Order, events: tuple[ConfirmedEvent, ...], changes: tuple[ConfirmedChange, ...],
) -> Literal["ACCESS_RESTRICTED", "RECEIVING_WINDOW", "TRUCK_DELAY"] | None:
    if not _trip_has_access(trip, events):
        return "ACCESS_RESTRICTED"
    if not _can_receive(order, trip):
        return "RECEIVING_WINDOW"
    delays = {
        entry.change.resource_id: entry
        for entry in changes if isinstance(entry.change, TruckDelay)
    }
    if any(
        trip.uses_resource(resource_id)
        and entry.confirmed_minute <= trip.start_minute < entry.change.available_minute
        for resource_id, entry in delays.items()
    ):
        return "TRUCK_DELAY"
    return None


def trip_blockers(snapshot: PlanningSnapshot, trip: TripOption, available: dict[str, int]) -> tuple[str, ...]:
    if trip.static_issue:
        return (trip.static_issue,)
    if snapshot.current_minute < trip.available_from:
        return ("TRIP_NOT_YET_AVAILABLE",)
    if trip.requires_confirmed_reopening and not any(
        event.event_type == "reopening" and event.hub_id == trip.hub_id
        and event.draft.gate_id in (None, trip.gate_id) and event.access_direction in ("both", "inbound")
        and event.effective_minute <= min(snapshot.current_minute, trip.start_minute)
        for event in snapshot.confirmed_events
    ):
        return ("REOPENING_UNCONFIRMED",)
    order = next(order for order in snapshot.orders if order.order_id == trip.order_id)
    reason = _restriction_reason(trip, order, snapshot.confirmed_events, snapshot.confirmed_changes)
    if reason is not None:
        return (reason,)
    if trip.start_minute < snapshot.current_minute:
        return ("TRIP_ALREADY_STARTED",)
    return tuple(
        f"RESOURCE_UNAVAILABLE:{key}" for key, quantity in snapshot.required_resources(trip).items()
        if quantity > available[key]
    )


def _reserve(available: dict[str, int], required: dict[str, int]) -> None:
    for key, quantity in required.items():
        available[key] -= quantity


class SnapshotBuilder:
    def __init__(self, scenario: Scenario, scenario_id: str):
        self._scenario_id = scenario_id
        self._scenario = Scenario.model_validate_json(scenario.model_dump_json())
        self._orders = {order.order_id: order for order in self._scenario.orders}
        self._trips = {(trip.order_id, trip.trip_id): trip for trip in self._scenario.trip_options}
        self._truck_resources = {f"truck:{trip.truck_id}" for trip in self._trips.values() if trip.truck_id is not None}
        self._gates = {hub: sorted({trip.gate_id for trip in self._trips.values()
                                    if trip.hub_id == hub and trip.gate_id is not None})
                       for hub in self._scenario.hub_ids}
        self._capacity = {f"trip:{trip_id}": 1 for _, trip_id in self._trips}
        self._capacity.update(self._scenario.capacities)
        _reserve(self._capacity, self._scenario.prior_reservations)

    def _updated_orders(self, changes: tuple[ConfirmedChange, ...]) -> dict[str, Order]:
        orders = self._orders.copy()
        for entry in changes:
            change = entry.change
            if isinstance(change, CustomerConsent):
                orders[change.order_id] = orders[change.order_id].model_copy(update={
                    "receiving_start_minute": change.receiving_start_minute,
                    "receiving_end_minute": change.receiving_end_minute,
                    "late_allowed": change.late_allowed,
                })
        return orders

    def _snapshot(self, version: int, state: _State, *, hypothetical: bool = False) -> PlanningSnapshot:
        residual = self._capacity.copy()
        arrivals = [*self._scenario.confirmed_replenishments,
                    *(entry.change for entry in state.confirmed_changes if isinstance(entry.change, Replenishment))]
        for arrival in arrivals:
            residual[arrival.resource_id] += arrival.quantity
        fixed_ids = {assignment.order_id for assignment in state.approvals}
        for assignment in state.approvals:
            _reserve(residual, assignment.reservations)
        stock_limits = []
        for resource_id in sorted({arrival.resource_id for arrival in arrivals}):
            for minute in sorted({trip.start_minute for trip in self._trips.values() if resource_id in trip.reservations}):
                fixed_stock = sum(
                    item.reservations.get(resource_id, 0) for item in state.approvals
                    if self._trips[item.order_id, item.trip_id].start_minute <= minute
                )
                available = self._capacity[resource_id] - fixed_stock + sum(
                    arrival.quantity for arrival in arrivals
                    if arrival.resource_id == resource_id and arrival.effective_minute <= minute
                )
                stock_limits.append(StockLimit(resource_id=resource_id, minute=minute, available=available))
        orders = self._updated_orders(state.confirmed_changes)

        def access(hub_id, gate_id=None):
            return HubAccess(
                inbound=_access_open(state.confirmed_events, hub_id, "inbound", state.current_minute, gate_id),
                outbound=_access_open(state.confirmed_events, hub_id, "outbound", state.current_minute, gate_id),
            )

        snapshot = PlanningSnapshot(
            version=version,
            scenario_id=f"what-if:{uuid4().hex}" if hypothetical else self._scenario_id,
            hypothetical=hypothetical,
            current_minute=state.current_minute,
            access_state={hub: access(hub) for hub in self._scenario.hub_ids},
            gate_access={hub: {gate: access(hub, gate) for gate in gates} for hub, gates in self._gates.items() if gates},
            confirmed_events=state.confirmed_events,
            confirmed_changes=state.confirmed_changes,
            replan_reason=state.replan_reason,
            affected_order_ids=tuple(order_id for order_id in self._orders if order_id in state.affected_order_ids),
            orders=tuple(orders.values()),
            open_orders=tuple(order for order in orders.values() if order.order_id not in fixed_ids),
            trips=(),
            candidate_trips=tuple(self._trips.values()),
            residual_resources=residual,
            committed_costs_rm=self._scenario.committed_costs_rm,
            stock_limits=tuple(stock_limits),
            fixed_approvals=state.approvals,
            review_required=tuple(state.reviews.values()),
        )
        available = snapshot.available_resources()
        return snapshot.model_copy(update={"trips": tuple(
            trip for trip in snapshot.candidate_trips
            if trip.order_id not in fixed_ids and not trip_blockers(snapshot, trip, available)
        )}, deep=True)


class SQLiteWorkflow:
    @contextmanager
    def _write(self) -> Iterator[None]:
        # BEGIN IMMEDIATE serializes version checks and writes across database connections.
        with self._lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            yield

    def close(self) -> None:
        with self._lock:
            self._db.close()


class IncidentWorkflow(SnapshotBuilder, SQLiteWorkflow):
    def __init__(
        self, scenario: Scenario, db_path: str | Path = ":memory:", *,
        checker: Callable[[PlanningSnapshot, ApprovalPlan], CheckResult] | None = None,
    ):
        super().__init__(scenario, "")
        self._checker = checker

        self._lock = RLock()
        self._db = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        try:
            with self._write():
                if self._db.execute("SELECT 1 FROM sqlite_master WHERE name='day_identity'").fetchone():
                    raise WorkflowError("This SQLite database belongs to a different scenario.")
                self._db.execute("CREATE TABLE IF NOT EXISTS scenario (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
                self._db.execute("CREATE TABLE IF NOT EXISTS snapshots (version INTEGER PRIMARY KEY, state TEXT NOT NULL)")
                self._db.execute("CREATE TABLE IF NOT EXISTS workflow_identity (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
                self._db.execute("INSERT OR IGNORE INTO workflow_identity VALUES (1, ?)", (uuid4().hex,))
                self._scenario_id = self._db.execute("SELECT value FROM workflow_identity WHERE id = 1").fetchone()[0]
                self._db.execute("CREATE TABLE IF NOT EXISTS approved_plans (plan_id TEXT PRIMARY KEY, record TEXT NOT NULL)")
                payload = json.dumps(self._scenario.model_dump(mode="json"), sort_keys=True)
                stored = self._db.execute("SELECT payload FROM scenario WHERE id = 1").fetchone()
                if stored is None:
                    self._db.execute("INSERT INTO scenario VALUES (1, ?)", (payload,))
                    self._save(1, _State(current_minute=self._scenario.start_minute))
                elif stored[0] != payload:
                    self._upgrade_fixture(stored[0], payload)
        except BaseException:
            self._db.close()
            raise

    def _upgrade_fixture(self, previous_payload: str, current_payload: str) -> None:
        previous = json.loads(previous_payload)
        for entry in previous["orders"]:
            order = self._orders.get(entry["order_id"])
            if order is not None:
                entry.setdefault("mandatory", order.mandatory)
                entry.setdefault("unassigned_cost_rm", order.unassigned_cost_rm)
        for entry in previous["trip_options"]:
            trip = self._trips.get((entry["order_id"], entry["trip_id"]))
            if trip is not None:
                entry.setdefault("cost_rm", trip.cost_rm)
        if Scenario.model_validate(previous) != self._scenario:
            raise WorkflowError("This SQLite database belongs to a different scenario.")
        self._db.execute("UPDATE scenario SET payload = ? WHERE id = 1", (current_payload,))

    def _load(self) -> tuple[int, _State]:
        version, payload = self._db.execute(
            "SELECT version, state FROM snapshots ORDER BY version DESC LIMIT 1"
        ).fetchone()
        return version, _State.model_validate_json(payload)

    def _save(self, version: int, state: _State) -> PlanningSnapshot:
        snapshot = self._snapshot(version, state)
        self._db.execute("INSERT INTO snapshots VALUES (?, ?)", (version, state.model_dump_json()))
        return snapshot

    def current_snapshot(self) -> PlanningSnapshot:
        with self._lock:
            return self._snapshot(*self._load())

    def greedy_plan(self, snapshot: PlanningSnapshot, policy: Policy) -> PlanResult:
        from .demo_planner import greedy_plan

        return greedy_plan(snapshot, policy)

    def optimize_plan(self, snapshot: PlanningSnapshot, policy: Policy) -> PlanResult:
        from .demo_planner import solve

        return solve(snapshot, policy)

    def check_plan(self, snapshot: PlanningSnapshot, plan: ApprovalPlan) -> CheckResult:
        checked = check_plan(snapshot, plan)
        if checked.valid and self._checker is not None:
            return CheckResult.model_validate(
                self._checker(snapshot.model_copy(deep=True), plan.model_copy(deep=True))
            )
        return checked

    def _apply_change(
        self, version: int, state: _State, change: ScenarioChange, now_minute: int | None = None,
    ) -> _State:
        events, changes = state.confirmed_events, state.confirmed_changes
        affected = set(state.affected_order_ids)
        if now_minute is not None:
            now_minute = TypeAdapter(Minute).validate_python(now_minute)
            if now_minute < state.current_minute:
                raise WorkflowError("The planning clock cannot move backward.")
        if isinstance(change, IncidentDraft):
            draft = IncidentDraft.model_validate(change)
            if draft.hub_id not in self._scenario.hub_ids:
                raise WorkflowError("Select a known hub before confirming.")
            if draft.gate_id is not None and draft.gate_id not in self._gates[draft.hub_id]:
                raise WorkflowError("Select a known gate at the affected hub before confirming.")
            if draft.event_type is None or draft.access_direction is None or draft.effective_minute is None:
                raise WorkflowError("Confirm the event type, access direction, and effective time.")
            if draft.event_type == "reopening" and draft.reopening_certainty == "tentative":
                raise WorkflowError("Confirm restored access before recording a reopening.")
            if now_minute is None:
                now_minute = max(state.current_minute, draft.reported_minute or 0)
            event = ConfirmedEvent(
                version=version, hub_id=draft.hub_id, event_type=draft.event_type,
                access_direction=draft.access_direction, effective_minute=draft.effective_minute, draft=draft,
            )
            events = (*events, event)
            replan_reason = draft.event_type
            affected.update(
                trip.order_id for trip in self._trips.values()
                if _trip_has_access(trip, state.confirmed_events) != _trip_has_access(trip, events)
            )
        else:
            source = change.model_dump() if isinstance(change, WorkflowModel) else change
            change = TypeAdapter(OperationalChange).validate_python(source)
            if now_minute is None:
                now_minute = state.current_minute
            if isinstance(change, CustomerConsent):
                if change.order_id not in self._orders:
                    raise WorkflowError("Select a known order before confirming consent.")
                if change.receiving_start_minute > change.receiving_end_minute:
                    raise WorkflowError("Receiving window ends before it starts.")
                affected.add(change.order_id)
            else:
                prefix = "truck:" if isinstance(change, TruckDelay) else "stock:"
                physical_truck = isinstance(change, TruckDelay) and change.resource_id in self._truck_resources
                if not physical_truck and (change.resource_id not in self._capacity or not change.resource_id.startswith(prefix)):
                    raise WorkflowError("Select a known resource of the correct type.")
                if isinstance(change, TruckDelay) and change.available_minute < now_minute:
                    raise WorkflowError("Truck availability precedes the confirmation time.")
                affected.update(trip.order_id for trip in self._trips.values() if trip.uses_resource(change.resource_id))
            changes = (*changes, ConfirmedChange(version=version, confirmed_minute=now_minute, change=change))
            replan_reason = change.kind

        orders = self._updated_orders(changes)
        reviews = state.reviews.copy()
        approvals = []
        for assignment in state.approvals:
            trip = self._trips[assignment.order_id, assignment.trip_id]
            reason = _restriction_reason(trip, orders[assignment.order_id], events, changes)
            if reason is None:
                approvals.append(assignment)
            else:
                reviews[assignment.order_id] = AssignmentReview(
                    order_id=assignment.order_id, trip_id=assignment.trip_id, invalidated_version=version,
                    reason_code=reason,
                )
        return _State(
            current_minute=now_minute, confirmed_events=events, confirmed_changes=changes,
            replan_reason=replan_reason, affected_order_ids=frozenset(affected), approvals=tuple(approvals), reviews=reviews,
        )

    def confirm_event(
        self,
        edited_draft: IncidentDraft,
        *,
        now_minute: int | None = None,
        expected_version: int | None = None,
    ) -> PlanningSnapshot:
        return self.confirm_change(
            IncidentDraft.model_validate(edited_draft, from_attributes=True),
            now_minute=now_minute, expected_version=expected_version,
        )

    def confirm_change(
        self, change: ScenarioChange, *, now_minute: int | None = None, expected_version: int | None = None,
    ) -> PlanningSnapshot:
        with self._write():
            version, state = self._load()
            if expected_version is not None and expected_version != version:
                raise StaleSnapshotError("The scenario changed. Review the current state before confirming.")
            return self._save(version + 1, self._apply_change(version + 1, state, change, now_minute))

    def simulate_scenario(self, snapshot: PlanningSnapshot, change: ScenarioChange) -> PlanningSnapshot:
        if snapshot.hypothetical or snapshot.scenario_id != self._scenario_id:
            raise WorkflowError("Select a snapshot from the actual scenario.")
        with self._lock:
            row = self._db.execute("SELECT state FROM snapshots WHERE version = ?", (snapshot.version,)).fetchone()
        if row is None:
            raise WorkflowError("Snapshot version does not exist.")
        simulated = self._apply_change(snapshot.version + 1, _State.model_validate_json(row[0]), change)
        return self._snapshot(snapshot.version, simulated, hypothetical=True)

    def request_replan(self, *, expected_version: int | None = None) -> PlanningSnapshot:
        with self._write():
            version, state = self._load()
            if expected_version is not None and version != expected_version:
                raise StaleSnapshotError("The scenario changed. Reload before requesting a replan.")
            return self._save(version + 1, state.model_copy(update={"replan_reason": "manual"}))

    def approve_plan(self, plan: ApprovalPlan, snapshot_version: int) -> PlanningSnapshot:
        if isinstance(plan, PlanResult):
            plan = PlanResult.model_validate(plan)
        else:
            plan = ApprovalPlan.model_validate(plan, from_attributes=True)
        with self._write():
            version, state = self._load()
            if version != snapshot_version or version != plan.snapshot_version:
                raise StaleSnapshotError("The scenario changed. Solve again before approving.")
            if plan.scenario_id not in (None, self._scenario_id):
                raise WorkflowError("Only plans from this actual scenario can be approved.")
            if self._db.execute("SELECT 1 FROM approved_plans WHERE plan_id = ?", (plan.plan_id,)).fetchone():
                raise WorkflowError("This plan ID has already been approved.")
            snapshot = self._snapshot(version, state)
            checked = self.check_plan(snapshot, plan)
            if not checked.valid:
                raise WorkflowError(" ".join(checked.errors) or "The checker rejected the plan.")

            fixed = {assignment.order_id for assignment in state.approvals}
            approvals = list(state.approvals)
            reviews = state.reviews.copy()
            changed_order_ids = []
            for assignment in plan.assignments:
                order_id, trip_id = assignment.order_id, assignment.trip_id
                if order_id in fixed:
                    continue
                trip = self._trips[order_id, trip_id]
                approvals.append(ApprovedAssignment(
                    order_id=order_id,
                    trip_id=trip_id,
                    arrival_minute=assignment.arrival_minute,
                    approved_version=version + 1,
                    reservations=trip.required_resources,
                ))
                previous_trip = reviews[order_id].trip_id if order_id in reviews else self._orders[order_id].original_trip_id
                if trip_id != previous_trip:
                    changed_order_ids.append(order_id)
                reviews.pop(order_id, None)
            record = ApprovalRecord(plan=plan, approved_version=version + 1, changed_order_ids=tuple(changed_order_ids))
            self._db.execute("INSERT INTO approved_plans VALUES (?, ?)", (plan.plan_id, record.model_dump_json()))
            return self._save(version + 1, state.model_copy(update={
                "approvals": tuple(approvals), "reviews": reviews, "replan_reason": None,
            }))

    def draft_updates(self, approved_plan_id: str) -> tuple[Notice, ...]:
        with self._lock:
            row = self._db.execute("SELECT record FROM approved_plans WHERE plan_id = ?", (approved_plan_id,)).fetchone()
            if row is None:
                raise WorkflowError("No approval exists for this plan ID.")
            record = ApprovalRecord.model_validate_json(row[0])
            _, state = self._load()
        changed = set(record.changed_order_ids)
        notices = []
        for assignment in state.approvals:
            if assignment.approved_version != record.approved_version or assignment.order_id not in changed:
                continue
            trip = self._trips[assignment.order_id, assignment.trip_id]
            order_id = assignment.order_id
            arrival = f"{trip.arrival_minute // 60:02d}:{trip.arrival_minute % 60:02d}"
            departure = f"{trip.departure_minute // 60:02d}:{trip.departure_minute % 60:02d}"
            notices.extend((
                Notice(order_id=order_id, trip_id=trip.trip_id, audience="customer",
                       english=f"Order {order_id} has an updated planned arrival of {arrival} Malaysia time.",
                       malay=f"Pesanan {order_id} dijadualkan tiba pada {arrival} waktu Malaysia."),
                Notice(order_id=order_id, trip_id=trip.trip_id, audience="driver",
                       english=f"For order {order_id}, use trip {trip.trip_id} from {trip.hub_id} with planned departure at {departure} Malaysia time.",
                       malay=f"Untuk pesanan {order_id}, gunakan perjalanan {trip.trip_id} dari {trip.hub_id} dengan jadual berlepas pada {departure} waktu Malaysia."),
            ))
        return tuple(notices)

    def reset_scenario(self) -> PlanningSnapshot:
        with self._write():
            version, _ = self._load()
            return self._save(version + 1, _State(current_minute=self._scenario.start_minute))
