"""Connect versioned dispatch to the merged data, greedy planner, CP-SAT and checker."""

from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
from typing import Literal

import checker
import solver
from data import PlanResult as DataPlan
from data import load_scenario, snapshot_version, trip_issue
from data.finance import order_ledger
from data.seeded import DEFAULT_SEED
from solver.contracts import PlanningPolicy

from .models import (
    ApprovalPlan, Assignment, CheckResult, Order, PlanningSnapshot, PlanResult, PlanTotals,
    Policy, Replenishment, Scenario, TripOption,
)
from .store import IncidentWorkflow, WorkflowError


def _bookings(trip):
    for kind, end in (("truck", "end"), ("driver", "end"), ("slot", "depart")):
        yield f"{kind}:{trip[kind]}", trip["start"], trip[end]


def _scenario(source: dict) -> Scenario:
    # Split each physical calendar only at booking boundaries. Overlapping trips
    # consume a common unit-capacity segment; adjacent trips can reuse the resource.
    boundaries = defaultdict(set)
    for trip in (*source["trips"].values(), *source["reservations"].values()):
        for key, start, end in _bookings(trip):
            boundaries[key].update((start, end))
    capacities = {
        f"stock:{hub}:{sku}": quantity
        for hub, details in source["hubs"].items() for sku, quantity in details["stock"].items()
    }

    def resources(trip, sku_quantities):
        demand = {f"stock:{trip['hub']}:{sku}": qty for sku, qty in sku_quantities.items()}
        for key, start, end in _bookings(trip):
            for minute in boundaries[key]:
                if start <= minute < end:
                    segment = f"{key}@{minute}"
                    capacities[segment] = 1
                    demand[segment] = 1
        return demand

    prior = Counter()
    for reservation in source["reservations"].values():
        prior.update(resources(reservation, reservation["sku"]))

    orders = tuple(Order(
        order_id=key, original_trip_id=source.get("original_assignments", {}).get(key),
        receiving_start_minute=order["window"][0], receiving_end_minute=order["window"][1],
        sla_minute=order["sla"], late_allowed=order.get("late_allowed", False), mandatory=order["mandatory"],
        unassigned_cost_rm=order_ledger(order, None)["loss"],
    ) for key, order in source["orders"].items())
    # Isolate immutable constraints (payload, shifts, bay processing time).
    # Dispatch applies the live clock, access and reviewed receiving windows.
    physical = {**source, "minute": 0, "events": [], "orders": {
        key: {**order, "window": [0, 1439], "late_allowed": True} for key, order in source["orders"].items()
    }}
    trips = []
    for trip_id, trip in source["trips"].items():
        order = source["orders"][trip["order"]]
        physical_trip = {**trip, "available_from": 0, "requires_confirmed_reopening": False}
        trips.append(TripOption(
            order_id=trip["order"], trip_id=trip_id, hub_id=trip["hub"], truck_id=trip["truck"], gate_id=trip.get("gate"),
            start_minute=trip["start"], departure_minute=trip["depart"], arrival_minute=trip["arrive"],
            inbound_minute=trip["start"], return_access_minute=trip["end"],
            available_from=trip.get("available_from", 0), static_issue=trip_issue(physical, physical_trip),
            requires_confirmed_reopening=trip.get("requires_confirmed_reopening", False),
            reservations=resources(trip, order["sku"]), cost_rm=order_ledger(order, trip)["loss"],
        ))
    return Scenario(
        start_minute=source["minute"], hub_ids=tuple(source["hubs"]), orders=orders,
        trip_options=tuple(trips), capacities=capacities, prior_reservations=dict(prior),
        committed_costs_rm={key: booking["cost"] for key, booking in source["reservations"].items()},
        confirmed_replenishments=tuple(Replenishment(
            resource_id=f"stock:{row['hub']}:{row['sku']}", effective_minute=row["minute"], quantity=row["quantity"],
        ) for row in source.get("replenishments", ()) if row["confirmed"]),
        source_digest=snapshot_version(source),
    )


def _data_plan(source: dict, selections: dict[str, str]) -> DataPlan:
    rows = {}
    totals = Counter()
    for key, order in source["orders"].items():
        trip_id = selections.get(key)
        ledger = order_ledger(order, source["trips"][trip_id] if trip_id is not None else None)
        row = {"trip_id": trip_id, "cost": ledger["loss"]}
        if "finance" in order:
            row["ledger"] = ledger
            totals.update({name: value for name, value in ledger.items() if name != "outcome"})
        rows[key] = row
    result = DataPlan(orders=rows, reservation_ids=sorted(source["reservations"]),
                      total_cost=sum(row["cost"] for row in rows.values()))
    if "products" in source:
        result["ledger"] = {**totals, "committed": sum(r["cost"] for r in source["reservations"].values())}
    return result


def _workflow_plan(source, snapshot, native, strategy) -> PlanResult:
    errors = checker.check_plan(source, native)
    if errors:
        raise WorkflowError(" ".join(errors))
    assignments = []
    skipped = []
    new_cost = on_time = misses = 0
    for key, row in native["orders"].items():
        trip_id = row["trip_id"]
        order = source["orders"][key]
        if trip_id is None:
            skipped.append(key)
            misses += int(order["mandatory"])
            continue
        arrival = source["trips"][trip_id]["arrive"]
        assignments.append(Assignment(order_id=key, trip_id=trip_id, arrival_minute=arrival))
        on_time += int(arrival <= order["sla"])
        misses += int(order["mandatory"] and arrival > order["sla"])
        if key not in source["fixed_assignments"]:
            new_cost += row["cost"]
    return PlanResult(
        snapshot_version=snapshot.version, scenario_id=snapshot.scenario_id, strategy=strategy, status="FEASIBLE",
        assignments=tuple(assignments), skipped_order_ids=tuple(skipped), ledger_rm=native.get("ledger"),
        totals=PlanTotals(total_cost_rm=native["total_cost"], new_assignment_cost_rm=new_cost,
                          on_time=on_time, late=len(assignments) - on_time, unassigned=len(skipped),
                          mandatory_misses=misses),
    )


def _pending_solver_input(source: dict) -> dict:
    # The public solver screens fixed trips as new candidates. Preserve any
    # already-started fixed trip as a booking in its open-order subproblem.
    started = {key: trip_id for key, trip_id in source["fixed_assignments"].items()
               if source["trips"][trip_id]["start"] < source["minute"]}
    if not started:
        return source
    bookings = source["reservations"].copy()
    for key, trip_id in started.items():
        booking_id = f"workflow:{trip_id}"
        while booking_id in bookings:
            booking_id = f"workflow:{booking_id}"
        bookings[booking_id] = {**source["trips"][trip_id], "sku": source["orders"][key]["sku"], "cost": 0}
    return {
        **source, "reservations": bookings,
        "orders": {k: order for k, order in source["orders"].items() if k not in started},
        "trips": {k: trip for k, trip in source["trips"].items() if trip["order"] not in started},
        "fixed_assignments": {k: trip for k, trip in source["fixed_assignments"].items() if k not in started},
    }


class SharedDispatch(IncidentWorkflow):
    """Use one shared fixture per SQLite store. Start before the first incident."""

    def __init__(
        self, dataset: Literal["micro", "smoke", "main"] = "main", db_path: str | Path = ":memory:",
        *, seed: int = DEFAULT_SEED,
    ):
        if dataset not in ("micro", "smoke", "main"):
            raise WorkflowError(f"Unknown dispatch dataset {dataset}.")
        self._source = load_scenario(dataset, seed)
        super().__init__(_scenario(self._source), db_path, checker=self._independent_check)

    def _planning_data(self, snapshot: PlanningSnapshot) -> dict:
        source = deepcopy(self._source)
        source["minute"] = snapshot.current_minute
        fixed = {item.order_id: item.trip_id for item in snapshot.fixed_approvals}
        source["fixed_assignments"] = fixed
        allowed = {trip.trip_id for trip in snapshot.trips} | set(fixed.values())
        source["trips"] = {key: trip for key, trip in source["trips"].items() if key in allowed}
        for order in snapshot.orders:
            row = source["orders"][order.order_id]
            row["window"] = [order.receiving_start_minute, order.receiving_end_minute]
            row["late_allowed"] = order.late_allowed
        for event in sorted(snapshot.confirmed_events, key=lambda e: (e.effective_minute, e.version)):
            source["events"].append({"hub": event.hub_id, "gate": event.draft.gate_id, "minute": event.effective_minute,
                                     "access_direction": event.access_direction,
                                     "access": "open" if event.event_type == "reopening" else "closed"})
        for entry in snapshot.confirmed_changes:
            if isinstance(entry.change, Replenishment):
                change = entry.change
                _, hub, sku = change.resource_id.split(":", 2)
                source.setdefault("replenishments", []).append({
                    "hub": hub, "sku": sku, "minute": change.effective_minute,
                    "quantity": change.quantity, "confirmed": True,
                })
        return source

    def _independent_check(self, snapshot: PlanningSnapshot, plan: ApprovalPlan) -> CheckResult:
        if plan.scenario_id != snapshot.scenario_id:
            return CheckResult(valid=False, errors=("Supply the plan's original scenario ID.",))
        source = self._planning_data(snapshot)
        selected = {**source["fixed_assignments"], **{a.order_id: a.trip_id for a in plan.assignments}}
        native = _data_plan(source, selected)
        if isinstance(plan, PlanResult):
            if not source["fixed_assignments"].keys() <= {item.order_id for item in plan.assignments}:
                return CheckResult(valid=False, errors=("Include all fixed assignments in the cohort plan.",))
            native["total_cost"] = plan.totals.total_cost_rm
            if "ledger" in native:
                if plan.ledger_rm is None:
                    return CheckResult(valid=False, errors=("Include the checked financial ledger.",))
                native["ledger"] = plan.ledger_rm
            elif plan.ledger_rm is not None:
                return CheckResult(valid=False, errors=("This fixture has no itemized financial ledger.",))
        errors = checker.check_plan(source, native)
        return CheckResult(valid=not errors, errors=tuple(errors))

    def greedy_plan(self, snapshot: PlanningSnapshot, policy: Policy) -> PlanResult:
        source = self._planning_data(snapshot)
        native = checker.greedy_plan(source, policy)
        return _workflow_plan(source, snapshot, native, "greedy")

    def optimize_plan(self, snapshot: PlanningSnapshot, policy: Policy) -> PlanResult:
        source = self._planning_data(snapshot)
        pending = _pending_solver_input(source)
        try:
            native = solver.optimise(pending, PlanningPolicy(protect_mandatory_on_time=policy == "mandatory_first"))
        except (RuntimeError, ValueError) as error:
            raise WorkflowError(str(error)) from error
        if pending is not source:
            errors = checker.check_plan(pending, native)
            if errors:
                raise WorkflowError(" ".join(errors))
            selected = {**source["fixed_assignments"],
                        **{key: row["trip_id"] for key, row in native["orders"].items() if row["trip_id"] is not None}}
            # Price the full cohort once against the actual snapshot, including
            # the original fixed rows and only the genuine external commitments.
            native = _data_plan(source, selected)
        # The public RM result exposes assignments and costs. Proof status
        # stays internal to the solver, so report only checked feasibility.
        return _workflow_plan(source, snapshot, native, "cp_sat")
