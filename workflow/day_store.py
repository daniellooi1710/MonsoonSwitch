"""SQLite playback and checked approval boundary for the shared dispatch-day fixture."""

import json
import sqlite3
from collections import Counter
from copy import deepcopy
from threading import RLock
from uuid import uuid4

import checker
import solver
from pydantic import TypeAdapter

from agent import Minute
from data import dispatch_day_script, dispatch_day_snapshot, load_scenario, snapshot_version
from data.finance import order_ledger
from data.seeded import DEFAULT_SEED

from . import day_execution as execution
from .day_events import DayEvent, DaySnapshot
from .models import ApprovedAssignment, CheckResult, PlanResult
from .planning_tools import PlanningTools
from .shared import SharedDispatch, _data_plan, _scenario, _workflow_plan
from .store import SQLiteWorkflow, SnapshotBuilder, StaleSnapshotError, WorkflowError, _State


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _fixture_events(opening, script):
    """Expose reports when known. Only opening commitments and order releases execute automatically."""
    receipts = {row["id"]: row for row in opening["replenishments"]}
    reports, releases = [], []
    for row in script:
        kind = row["kind"]
        if kind in ("approval", "expiry"):
            continue  # Live approvals and the order's actual expiry drive execution.
        minute = row["effective_minute"]
        if kind == "receipt":
            original = receipts[row["receipt_id"]]
            edit = dict(kind="receipt", receipt_id=row["receipt_id"], quantity=row["quantity"],
                        hub=original["hub"], sku=original["sku"], arrival_minute=minute)
        elif kind in ("bay_closed", "bay_open"):
            edit = dict(kind="bay_status", slot=row["bay"], open=kind == "bay_open",
                        estimate_minute=row.get("estimated_restore"))
        elif kind == "consent":
            order = opening["orders"][row["order"]]
            edit = dict(kind="customer_consent", order_id=row["order"], receiving_start_minute=order["window"][0],
                        receiving_end_minute=row["window_end"], late_allowed=True)
        elif kind == "release":
            released = dispatch_day_snapshot(minute, actions=[])["orders"][row["order"]]
            edit = dict(kind="new_order", order_id=row["order"], order=released)
        else:
            raise WorkflowError(f"Unknown dispatch script operation {kind}.")
        event = DayEvent(event_id=row["id"], reported_minute=row["reported_minute"], effective_minute=minute,
                         confirmed=row.get("confirmed", True), change=edit)
        if kind == "release" or (kind == "receipt" and row["reported_minute"] == opening["minute"]):
            releases.append(event)
        else:
            reports.append(event)
    return reports, releases


class DispatchDay(SQLiteWorkflow, SharedDispatch):
    """Selected by SharedDispatch('dispatch_day'). One independent run per database."""

    def __init__(self, dataset="dispatch_day", db_path=":memory:", *, seed=DEFAULT_SEED):
        opening = load_scenario(dataset, seed)
        script = dispatch_day_script()
        self._reports, self._schedule = _fixture_events(opening, script)
        self._checkpoints = {row["reported_minute"] for row in script}
        self._definition = snapshot_version({"source": opening, "schedule": script})
        self._checked = {}
        self._lock = RLock()
        self._db = sqlite3.connect(db_path, isolation_level=None, check_same_thread=False)
        try:
            with self._write():
                if self._db.execute("SELECT 1 FROM sqlite_master WHERE name='scenario'").fetchone():
                    raise WorkflowError("This SQLite database belongs to a different scenario.")
                self._db.execute("CREATE TABLE IF NOT EXISTS day_identity (id INTEGER PRIMARY KEY, run_id TEXT, fixture TEXT)")
                self._db.execute("CREATE TABLE IF NOT EXISTS day_states (version INTEGER PRIMARY KEY, minute INTEGER, payload TEXT)")
                self._db.execute("CREATE INDEX IF NOT EXISTS day_by_time ON day_states(minute, version)")
                row = self._db.execute("SELECT run_id, fixture FROM day_identity WHERE id=1").fetchone()
                if row:
                    if row[1] != self._definition:
                        raise WorkflowError("This SQLite database belongs to a different dispatch day or schedule.")
                    self._scenario_id = row[0]
                else:
                    self._scenario_id = uuid4().hex
                    self._db.execute("INSERT INTO day_identity VALUES (1, ?, ?)", (self._scenario_id, self._definition))
                    run = dict(minute=opening["minute"], version=1, source=opening, orders={}, events=[],
                               history=[], bays={}, depots={}, delays={"truck": {}, "driver": {}},
                               approvals=[], returned=[], received=[], comparison=None)
                    for key, order in sorted(opening["orders"].items()):
                        if order.get("release_minute", run["minute"]) > run["minute"]:
                            raise WorkflowError("Supply future releases as scheduled new_order events.")
                        execution.release(run, key, f"release:{key}")
                    self._process(run)
                    if run["comparison"] is None:
                        self._forecast(run, "opening")
                    self._save_day(run)
        except BaseException:
            self._db.close()
            raise

    def _live(self):
        return json.loads(self._db.execute("SELECT payload FROM day_states ORDER BY version DESC LIMIT 1").fetchone()[0])

    def _save_day(self, run):
        self._db.execute("INSERT INTO day_states VALUES (?, ?, ?)", (run["version"], run["minute"], _json(run)))

    def _view(self, run, mode="live"):
        source = execution.planning_source(run)
        source["orders"] = dict(sorted(source["orders"].items()))
        source["trips"] = dict(sorted(source["trips"].items()))
        # The normal fixture may identify a candidate removed by an edit.
        originals = {k: t for k, t in source.get("original_assignments", {}).items() if t in source["trips"]}
        identity = self._scenario_id if mode == "live" else f"{mode}:{self._scenario_id}:{snapshot_version(run)}"
        builder = SnapshotBuilder(_scenario({**source, "original_assignments": originals}), identity)
        approvals = []
        for key, state in sorted(run["orders"].items()):
            if state["trip_id"]:
                trip = builder._trips[key, state["trip_id"]]
                approvals.append(ApprovedAssignment(order_id=key, trip_id=trip.trip_id, arrival_minute=trip.arrival_minute,
                                                    approved_version=state["approval_version"], reservations=trip.required_resources))
        base = builder._snapshot(run["version"], _State(current_minute=run["minute"], approvals=tuple(approvals)))
        totals = Counter(dict.fromkeys(("earned_revenue", "avoidable_cost", "gross_margin", "trip_charges",
                                        "actual_fee", "foregone_margin", "order_contribution"), 0))
        orders = deepcopy(run["orders"])
        for key, state in orders.items():
            state["terms"] = deepcopy(source["orders"][key])
            if state["status"] in ("dispatched", "servicing") and not state["realised_rm"]:
                # Older recorded days only stored the charge at delivery.
                state["realised_rm"] = execution.realised(state["terms"], state)
            totals.update(state["realised_rm"])
        commitments = {key: {**row, "status": "returned" if row["end"] <= run["minute"] else
                             "dispatched" if row["depart"] <= run["minute"] else
                             "loading" if row["start"] <= run["minute"] else "approved"}
                       for key, row in source["reservations"].items()}
        return DaySnapshot(**{**base.model_dump(), "hypothetical": mode != "live",
                              "review_required": [s["review"] for s in orders.values() if s["review"]],
                              "open_orders": tuple(o for o in base.open_orders if orders[o.order_id]["status"] not in execution.FINAL)},
                           view=mode, planning_source=source, order_states=orders, event_log=tuple(deepcopy(run["events"])),
                           history=tuple(deepcopy(run["history"])), inventory=execution.balances(run),
                           realised_rm=dict(totals), commitments=commitments,
                           bay_open={key: run["bays"].get(key, True) and run["depots"].get(row["hub"], True)
                                     for key, row in source["availability"]["slot"].items()},
                           resource_delays=deepcopy(run["delays"]), last_comparison=deepcopy(run["comparison"]))

    def current_snapshot(self):
        with self._lock:
            return self._view(self._live())

    def _at(self, minute, version=None):
        minute = TypeAdapter(Minute).validate_python(minute)
        if minute > self._live()["minute"]:
            raise WorkflowError("Seek within the recorded day.")
        row = self._db.execute(
            "SELECT payload FROM day_states WHERE minute<=? AND (? IS NULL OR version<=?) ORDER BY version DESC LIMIT 1",
            (minute, version, version),
        ).fetchone()
        if row is None:
            raise WorkflowError("Seek within the recorded day.")
        run = json.loads(row[0])
        run["version"] += minute - run["minute"]
        run["minute"] = minute
        if version is not None and run["version"] != version:
            raise WorkflowError("The version does not belong to that minute.")
        return run

    def seek(self, minute, *, version=None):
        with self._lock:
            return self._view(self._at(minute, version), "historical")

    def next_recorded_minute(self, minute):
        """Return the first saved clock or event checkpoint strictly after this minute."""
        minute = TypeAdapter(Minute).validate_python(minute)
        with self._lock:
            return self._db.execute("SELECT MIN(minute) FROM day_states WHERE minute > ?", (minute,)).fetchone()[0]

    def history(self, *, order_id=None, customer=None, minute=None):
        with self._lock:
            run = self._live() if minute is None else self._at(minute)
            return [row for row in run["history"] if (order_id is None or row["order_id"] == order_id)
                    and (customer is None or row["customer"] == customer)]

    def _next(self, run):
        minute = run["minute"]
        times = set(self._checkpoints)
        times.update(e["effective_minute"] for e in run["events"] if not e["applied"])
        for row in run["events"]:
            for field in ("estimate_minute", "available_minute"):
                if row["change"].get(field) is not None:
                    times.add(row["change"][field])
        times.update(row["minute"] for row in run["source"].get("replenishments", ()))
        times.update(row["end"] for row in run["source"]["reservations"].values())
        for key, state in run["orders"].items():
            if state["trip"]:
                times.update(at for _, at in execution.trip_stages(state["trip"]))
            elif state["status"] not in execution.FINAL:
                times.add(run["source"]["orders"][key]["window"][1] + 1)
        return min((at for at in times if minute < at < 1440), default=None)

    def _process(self, run, extra=None):
        reports = [e for e in self._schedule if e.reported_minute == run["minute"]]
        if extra is not None:
            reports.append(extra)
        seen = {e["event_id"] for e in run["events"]}
        causes = []
        for event in sorted(reports, key=lambda e: e.event_id):
            if event.event_id not in seen:
                run["events"].append({**event.model_dump(), "dataset": "dispatch_day",
                                      "reported_version": run["version"], "applied": False})
                execution.record(run, "reported", event.event_id, confirmed=event.confirmed)
                seen.add(event.event_id)
                causes.append(event.event_id)
                if event.effective_minute > run["minute"] and event.change.kind != "receipt":
                    execution.change_inputs(deepcopy(run), event)
                if event.effective_minute > run["minute"] and event.change.kind in ("resource_delay", "bay_status", "depot_status"):
                    execution.review_bookings(run, event, _data_plan)
        for row in sorted(run["events"], key=lambda e: (e["effective_minute"], e["reported_version"], e["event_id"])):
            if row["applied"] or (row["effective_minute"] > run["minute"] and row["change"]["kind"] != "receipt"):
                continue
            event = DayEvent.model_validate({k: row[k] for k in DayEvent.model_fields})
            key = getattr(event.change, "order_id", None)
            if (row["reported_version"] < run["version"] and key in run["orders"]
                    and run["orders"][key]["status"] in execution.STARTED | execution.FINAL):
                reason = f"Order {key} has already started or closed."
                row.update(applied=True, applied_version=run["version"], review_reason=reason)
                execution.record(run, "change_requires_review", event.event_id, key, reason=reason)
                continue
            execution.change_inputs(run, event)
            row.update(applied=True, applied_version=run["version"])
            execution.review_bookings(run, event, _data_plan)
            execution.record(run, "inputs_updated", event.event_id, confirmed=event.confirmed,
                             effective_minute=event.effective_minute)
            causes.append(event.event_id)
        execution.tick(run)
        if causes:
            self._forecast(run, causes[-1])

    def _forecast(self, run, cause):
        snapshot = self._view(run, "what_if")
        tools = PlanningTools(self, snapshot=snapshot, prefer_on_tie="cp_sat")
        pair = tools.compare_snapshot(snapshot, "mandatory_first")
        run["comparison"] = {"version": run["version"], "minute": run["minute"], "errors": pair.errors,
                             "plans": {p.strategy: p.totals.model_dump() for p in (pair.greedy, pair.optimized) if p}}
        plan = pair.recommendation
        for key, state in sorted(run["orders"].items()):
            if state["trip"] or state["status"] in execution.FINAL:
                continue
            if plan is None:
                state.update(projected_rm=None, proposed_trip_id=None, blockers={})
                continue
            selected = next((a.trip_id for a in plan.assignments if a.order_id == key), None)
            row = snapshot.planning_source["orders"][key]
            ledger = order_ledger(row, snapshot.planning_source["trips"].get(selected))
            previous = state["proposed_trip_id"]
            blockers = {}
            if not selected:
                evidence = tools.list_blockers(key, plan.plan_id)
                blockers = {row["trip_id"]: list(row["reasons"]) for row in evidence["trips"] if row["reasons"]}
            if previous != selected or state["projected_rm"] != ledger:
                execution.record(run, "proposal_changed", cause, key, previous_trip_id=previous,
                                 new_trip_id=selected, projected_rm=ledger,
                                 reason=f"Checked {plan.strategy} assignment." if selected else "Unassigned in the checked plan.",
                                 blockers=blockers, evidence=plan.decision_evidence.get(key, []))
            state.update(proposed_trip_id=selected, projected_rm=ledger, blockers=blockers, evidence=plan.decision_evidence.get(key, []),
                         projection_version=run["version"])
            state["status"] = "deferred" if ledger["outcome"] == "deferred" else "released"

    def _advance(self, run, target, extra=None):
        target = TypeAdapter(Minute).validate_python(target)
        if target < run["minute"]:
            raise WorkflowError("The live clock cannot move backward. Use seek.")
        while run["minute"] < target:
            at = min(self._next(run) or target, target)
            run["version"] += at - run["minute"]
            run["minute"] = at
            if extra is not None and at == target:
                break
            self._process(run)
            self._save_day(run)
        if extra is not None:
            run["version"] += 1
            self._process(run, extra)
            self._save_day(run)
        return self._view(run)

    def advance_to(self, minute):
        with self._write():
            return self._advance(self._live(), minute)

    def next_event(self):
        with self._write():
            run = self._live()
            return self._advance(run, self._next(run) or run["minute"])

    def next_event_minute(self):
        with self._lock:
            return self._next(self._live())

    def pending_reports(self, snapshot=None):
        view = snapshot or self.current_snapshot()
        seen = {row["event_id"] for row in view.event_log}
        return {e.event_id: e.model_copy(deep=True) for e in self._reports
                if e.reported_minute <= view.current_minute and e.event_id not in seen}

    def compare_plans(self, snapshot=None, policy="mandatory_first"):
        return PlanningTools(self, policy=policy, prefer_on_tie="cp_sat").compare_snapshot(snapshot or self.current_snapshot(), policy)

    def _remember_comparison(self, snapshot, comparison):
        if snapshot.view == "live" and snapshot.scenario_id == self._scenario_id:
            with self._lock:
                self._checked = {k: p for k, p in self._checked.items() if p.snapshot_version == snapshot.version}
                if comparison.errors:
                    self._checked.clear()
                else:
                    for plan in (comparison.greedy, comparison.optimized):
                        self._checked[plan.plan_id] = plan.model_copy(deep=True)

    def confirm_change(self, change, *, expected_version, snapshot=None):
        event = DayEvent.model_validate(change)
        with self._write():
            run = self._live()
            if snapshot is not None and (snapshot.view != "live" or snapshot.scenario_id != self._scenario_id):
                raise WorkflowError("Return to the live day before confirming a change.")
            if snapshot is not None and snapshot.version != expected_version:
                raise StaleSnapshotError("Use the displayed live version.")
            existing = next((row for row in run["events"] if row["event_id"] == event.event_id), None)
            if existing is not None:
                if event.model_dump() != {k: existing[k] for k in DayEvent.model_fields}:
                    raise WorkflowError("Event ID already belongs to a different command.")
                return self._view(run)
            if expected_version != run["version"]:
                raise StaleSnapshotError("The scenario changed. Review the current state before confirming.")
            if any(e.event_id == event.event_id and e != event for e in (*self._schedule, *self._reports)):
                raise WorkflowError("Event ID belongs to a different scheduled report.")
            return self._advance(run, max(run["minute"], event.reported_minute), event)

    def simulate_scenario(self, snapshot, change):
        return self.preview_change(change, snapshot=snapshot)

    def preview_change(self, change, *, snapshot=None):
        event = DayEvent.model_validate(change)
        with self._lock:
            base = snapshot or self.current_snapshot()
            run = self._at(base.current_minute, base.version)
            if base.view == "what_if" or self._view(run, base.view).scenario_id != base.scenario_id:
                raise WorkflowError("Preview from a live or recorded snapshot of this run.")
            if event.reported_minute > run["minute"]:
                raise WorkflowError("Preview after the report is known.")
            if any(row["event_id"] == event.event_id for row in run["events"]):
                raise WorkflowError("This event has already been recorded.")
            run["version"] += 1
            self._process(run, event)
            return self._view(run, "what_if")

    def _plan(self, snapshot, policy, strategy):
        source = snapshot.planning_source
        try:
            native = checker.greedy_plan(source, policy) if strategy == "greedy" else solver.optimise(source, policy)
            plan = _workflow_plan(source, snapshot, native, strategy)
        except (RuntimeError, ValueError) as exc:
            raise WorkflowError(str(exc)) from exc
        identity = dict(version=snapshot.version, source=snapshot_version(source), policy=policy, strategy=strategy,
                        selections={k: r["trip_id"] for k, r in native["orders"].items()})
        return plan.model_copy(update={"plan_id": snapshot_version(identity)})

    def greedy_plan(self, snapshot, policy):
        return self._plan(snapshot, policy, "greedy")

    def optimize_plan(self, snapshot, policy):
        return self._plan(snapshot, policy, "cp_sat")

    def check_plan(self, snapshot, plan):
        from .checks import check_plan
        checked = check_plan(snapshot, plan)
        if not checked.valid:
            return checked
        source = snapshot.planning_source
        native = _data_plan(source, {a.order_id: a.trip_id for a in plan.assignments})
        if plan.ledger_rm != native.get("ledger"):
            return CheckResult(valid=False, errors=("The projected ledger differs from the checked plan.",))
        errors = checker.check_plan(source, native)
        return CheckResult(valid=not errors, errors=tuple(errors))

    def approve_plan(self, plan, snapshot_version):
        with self._write():
            run = self._live()
            if plan.scenario_id != self._scenario_id:
                raise WorkflowError("Only a checked live plan can be approved.")
            if snapshot_version != run["version"] or plan.snapshot_version != run["version"]:
                raise StaleSnapshotError("The scenario changed. Solve again before approving.")
            if not isinstance(plan, PlanResult) or self._checked.get(plan.plan_id) != plan:
                raise WorkflowError("Select the exact plan from a successful live comparison.")
            snapshot = self._view(run)
            checked = self.check_plan(snapshot, plan)
            if not checked.valid:
                raise WorkflowError(" ".join(checked.errors))
            run["version"] += 1
            selected = {a.order_id: a.trip_id for a in plan.assignments}
            run["approvals"].append({"version": run["version"], "minute": run["minute"], "plan": plan.model_dump()})
            for key, state in sorted(run["orders"].items()):
                if state["trip"] or state["status"] in execution.FINAL:
                    continue
                order = run["source"]["orders"][key]
                trip_id = selected.get(key)
                trip = snapshot.planning_source["trips"].get(trip_id)
                ledger = order_ledger(order, trip)
                state["projected_rm"] = ledger
                state["projection_version"] = run["version"]
                if trip:
                    state.update(status="approved", trip_id=trip_id, trip=deepcopy(trip),
                                 approval_version=run["version"], review_reason=None, review=None)
                elif ledger["outcome"] == "deferred":
                    state["status"] = "deferred"
                execution.record(run, "approved" if trip else state["status"], plan.plan_id, key,
                                 previous_trip_id=None, new_trip_id=trip_id, projected_rm=ledger,
                                 reason="Checked assignment." if trip else "Unassigned in the checked plan.")
            execution.tick(run)
            self._save_day(run)
            return self._view(run)

    def approvals(self, *, minute=None):
        with self._lock:
            run = self._live() if minute is None else self._at(minute)
            return run["approvals"]

    def fork(self, minute, *, version=None):
        """Copy a recorded checkpoint and its past to a private in-memory alternative."""
        with self._lock:
            run = self._at(minute, version)
            connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
            self._db.backup(connection)
        fork = object.__new__(type(self))
        fork._reports, fork._schedule = self._reports, self._schedule
        fork._checkpoints, fork._definition = self._checkpoints, self._definition
        fork._db, fork._lock, fork._checked, fork._scenario_id = connection, RLock(), {}, uuid4().hex
        with fork._write():
            connection.execute("DELETE FROM day_states WHERE version > ?", (run["version"],))
            if not connection.execute("SELECT 1 FROM day_states WHERE version=?", (run["version"],)).fetchone():
                fork._save_day(run)
            connection.execute("UPDATE day_identity SET run_id=? WHERE id=1", (fork._scenario_id,))
        return fork
