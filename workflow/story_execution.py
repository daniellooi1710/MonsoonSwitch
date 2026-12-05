"""Run main's approved trips through the dispatch-day lifecycle and shared finance ledger."""

from copy import deepcopy

from data.finance import execution_ledger, order_ledger

from .day_execution import record, release, tick, trip_stages


def start_day(source, snapshot):
    source = deepcopy(source)
    for order in source["orders"].values():
        order.setdefault("release_minute", snapshot.current_minute)
    for trip in source["trips"].values():
        customer = source["orders"][trip["order"]]["customer"]
        trip["service_end"] = trip["end"] - source["travel"][trip["hub"]][customer]["minutes"]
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


def actuals(day):
    fixed, history = {}, {}
    for key, state in day["orders"].items():
        if state["trip_id"]:
            fixed[key] = state["trip_id"]
        history[key] = {"status": state["status"], "trip_id": state["trip_id"]}
        if state["status"] == "delivered":
            history[key]["minute"] = state["trip"]["service_end"]
    return execution_ledger({**day["source"], "minute": day["minute"], "history": history,
                             "fixed_assignments": fixed})


def projected_amounts(ledger):
    contribution = ledger["fulfilled_margin"] - sum(ledger[key] for key in
                                                     ("transport", "manpower", "loading", "penalty", "admin"))
    return {"revenue_rm": ledger["fulfilled_revenue"], "contribution_rm": contribution,
            "modelled_loss_rm": ledger["loss"]}


def plan_view(plan, opening):
    amounts = projected_amounts(plan.ledger_rm)
    return {"plan_id": plan.plan_id, "snapshot_version": plan.snapshot_version, "strategy": plan.strategy,
            "solve_status": plan.status, "check_status": "valid", "scheduled": len(plan.assignments),
            "mandatory_misses": plan.totals.mandatory_misses, **amounts,
            "delta_from_opening": {k: amount - opening[k] for k, amount in amounts.items()},
            "trips": {a.order_id: a.trip_id for a in plan.assignments},
            "unassigned": list(plan.skipped_order_ids), "ledger_rm": plan.ledger_rm}


def forecast(day, actual, plan):
    trips = {a.order_id: a.trip_id for a in plan.assignments}
    remaining = {"revenue_rm": 0, "contribution_rm": 0}
    for key, order in day["source"]["orders"].items():
        row = actual["orders"][key]
        if row["status"] in ("on_time", "late", "cancelled", "deferred"):
            continue
        projection = projected_amounts(order_ledger(order, day["source"]["trips"].get(trips.get(key))))
        remaining["revenue_rm"] += projection["revenue_rm"] - row["earned_revenue"]
        remaining["contribution_rm"] += projection["contribution_rm"] - row["order_contribution"]
    earned = {"revenue_rm": actual["totals"]["earned_revenue"],
              "contribution_rm": actual["totals"]["order_contribution"]}
    return {"earned": earned, "remaining_forecast": remaining,
            "projected_close": {k: value + remaining[k] for k, value in earned.items()}}
