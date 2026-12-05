"""Run main's approved trips through the dispatch-day lifecycle and shared finance ledger."""

from copy import deepcopy

from data import snapshot_version
from data.finance import execution_ledger, forecast_from_ledger
from data.flood_story import story_finance
from solver.arrangements import explain_arrangements

from .day_execution import record, release, tick, trip_stages
from .shared import _data_plan


def start_day(source, snapshot):
    source = deepcopy(source)
    for index, receipt in enumerate(source["replenishments"]):
        receipt.setdefault("id", f"receipt-{index}")
    day = {"source": source, "minute": snapshot.current_minute, "version": snapshot.version,
           "orders": {}, "history": [], "received": [], "returned": []}
    for key in source["orders"]:
        release(day, key, "opening")
    return day


def apply_approvals(day, snapshot, plan_id):
    for assignment in snapshot.fixed_approvals:
        key = assignment.order_id
        state = day["orders"][key]
        if state["trip_id"] == assignment.trip_id:
            continue
        if state["status"] != "released":
            raise ValueError(f"Cannot replace {key} in state {state['status']}.")
        state.update(status="approved", trip_id=assignment.trip_id, trip=day["source"]["trips"][assignment.trip_id],
                     approval_version=assignment.approved_version)
        record(day, "approved", plan_id, key, trip_id=assignment.trip_id)


def event_minutes(day):
    source = day["source"]
    minutes = {at for row in day["orders"].values() if row["trip"] for _, at in trip_stages(row["trip"])}
    minutes.update(order["window"][1] + 1 for key, order in source["orders"].items() if not day["orders"][key]["trip"])
    minutes.update(row["minute"] for row in source["replenishments"] if row["confirmed"])
    minutes.update(row["end"] for row in source["reservations"].values())
    return minutes


def advance_day(day, minute, version):
    day["version"] = version
    for at in sorted(t for t in event_minutes(day) | {minute} if day["minute"] <= t <= minute):
        day["minute"] = at
        tick(day)


def execution_source(day, snapshot, feed):
    fixed, history = {}, {}
    for key, state in day["orders"].items():
        if state["trip_id"]:
            fixed[key] = state["trip_id"]
        history[key] = {"status": state["status"], "trip_id": state["trip_id"]}
        if state["status"] == "delivered":
            history[key]["minute"] = state["trip"]["service_end"]
    events = [{"hub": e.hub_id, "gate": e.draft.gate_id, "minute": e.effective_minute,
               "access_direction": e.access_direction, "access": "open" if e.event_type == "reopening" else "closed"}
              for e in snapshot.confirmed_events]
    return {**day["source"], "minute": day["minute"], "history": history, "fixed_assignments": fixed,
            "messages": feed, "events": events}


def projected_amounts(ledger):
    values = forecast_from_ledger(ledger)
    return {"revenue_rm": values["revenue_rm"], "contribution_rm": values["contribution_rm"],
            "modelled_loss_rm": values["loss_rm"]}


def plan_view(plan, opening):
    amounts = projected_amounts(plan.ledger_rm)
    return {"plan_id": plan.plan_id, "snapshot_version": plan.snapshot_version, "strategy": plan.strategy,
            "solve_status": "heuristic" if plan.strategy == "greedy" else plan.status,
            "check_status": "valid", "scheduled": len(plan.assignments),
            "mandatory_misses": plan.totals.mandatory_misses, **amounts,
            "delta_from_opening": {k: amount - opening[k] for k, amount in amounts.items()},
            "trips": {a.order_id: a.trip_id for a in plan.assignments},
            "unassigned": list(plan.skipped_order_ids), "ledger_rm": plan.ledger_rm}


def decision_rows(source, view, opening):
    """Explain the selections with the exact IDs the workflow checked and can approve."""
    native = _data_plan(source, view["trips"])
    if native["ledger"] != view["ledger_rm"]:
        raise ValueError("Order details do not reconcile with the checked strategy ledger")
    previous = {**opening["trips"], **source["fixed_assignments"]}
    fallback = {"greedy": "greedy_priority_then_distance", "cp_sat": "objective_choice"}
    explain_arrangements(source, native, mandatory_first=True,
                         fallback_reason="incumbent_choice" if view["solve_status"] == "FEASIBLE"
                         else fallback[view["strategy"]], previous_assignments=previous)
    return {key: {"trip_id": row["trip_id"], "reasons": row["reasons"], "outcome": row["ledger"]["outcome"],
                  **forecast_from_ledger(row["ledger"])} for key, row in native["orders"].items()}


def chapter_finance(day, snapshot, feed, plan, opening):
    source = execution_source(day, snapshot, feed)
    trips = {a.order_id: a.trip_id for a in plan.assignments}
    selected = _data_plan(source, trips)
    selected["snapshot_version"] = snapshot_version(source)
    return execution_ledger(source), story_finance(source, selected, opening=opening)
