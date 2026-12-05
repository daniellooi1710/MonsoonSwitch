"""Run from the repository root with python -m tests.benchmark_verification."""

import json
from collections import defaultdict
from time import perf_counter

from ortools.sat.python import cp_model

from checker import _order_result, _plan_ledger, check_plan, greedy_plan
from data import access_scenario, eligible_candidates, load_scenario
from data.finance import order_ledger


def build_plan(snapshot, assignments):
    rows = {
        key: _order_result(order, assignments.get(key), snapshot["trips"].get(assignments.get(key)))
        for key, order in snapshot["orders"].items()
    }
    plan = {
        "orders": rows, "reservation_ids": sorted(snapshot["reservations"]),
        "total_cost": sum(row["cost"] for row in rows.values()),
    }
    if "products" in snapshot:
        plan["ledger"] = _plan_ledger(snapshot, [row["ledger"] for row in rows.values()])
    return plan


def cp_sat_plan(snapshot):
    model = cp_model.CpModel()
    trips = eligible_candidates(snapshot)
    orders = snapshot["orders"]
    selected = {key: model.new_bool_var(key) for key in trips}
    skipped = {key: model.new_bool_var(f"skip-{key}") for key in orders}
    for key in orders:
        model.add(skipped[key] + sum(selected[t] for t in trips if trips[t]["order"] == key) == 1)
    for key in snapshot.get("fixed_assignments", {}).values():
        model.add(selected[key] == 1)
    reservations = snapshot["reservations"]
    for resource, end in (("truck", "end"), ("driver", "end"), ("slot", "depart")):
        intervals = defaultdict(list)
        for key, trip in trips.items():
            length = trip[end] - trip["start"]
            intervals[trip[resource]].append(
                model.new_optional_fixed_size_interval_var(trip["start"], length, selected[key], key)
            )
        for key, trip in reservations.items():
            intervals[trip[resource]].append(
                model.new_fixed_size_interval_var(trip["start"], trip[end] - trip["start"], key)
            )
        for bookings in intervals.values():
            model.add_no_overlap(bookings)
    for hub, inventory in snapshot["hubs"].items():
        origin_trips = {key: trip for key, trip in trips.items() if trip["hub"] == hub}
        origin_reservations = [r for r in reservations.values() if r["hub"] == hub]
        bookings = list(origin_trips.values()) + origin_reservations
        for minute in sorted({booking["start"] for booking in bookings}):
            for sku, stock in inventory["stock"].items():
                reserved = sum(r["sku"].get(sku, 0) for r in origin_reservations if r["start"] <= minute)
                refilled = sum(
                    r["quantity"] for r in snapshot.get("replenishments", [])
                    if r["hub"] == hub and r["sku"] == sku and r["confirmed"] and r["minute"] <= minute
                )
                model.add(sum(
                    orders[t["order"]]["sku"].get(sku, 0) * selected[key]
                    for key, t in origin_trips.items() if t["start"] <= minute
                ) <= stock + refilled - reserved)
    mandatory = sum(skipped[key] for key, order in orders.items() if order["mandatory"])
    mandatory += sum(
        selected[key] for key, trip in trips.items()
        if orders[trip["order"]]["mandatory"] and trip["arrive"] > orders[trip["order"]]["sla"]
    )
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = 2.5
    solver.parameters.num_search_workers = 1
    model.minimize(mandatory)
    status = solver.solve(model)
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"Mandatory objective status: {solver.status_name(status)}")
    model.add(mandatory == round(solver.objective_value))
    model.minimize(
        sum(order_ledger(orders[t["order"]], t)["loss"] * selected[key] for key, t in trips.items())
        + sum(order_ledger(order, None)["loss"] * skipped[key] for key, order in orders.items())
    )
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"Financial objective status: {solver.status_name(status)}")
    assignments = {trip["order"]: key for key, trip in trips.items() if solver.boolean_value(selected[key])}
    return build_plan(snapshot, assignments), solver.status_name(status)


def measure(snapshot, planner):
    start = perf_counter()
    plan, status = planner(snapshot)
    elapsed = (perf_counter() - start) * 1000
    errors = check_plan(snapshot, plan)
    if errors:
        raise ValueError(errors)
    rows = plan["orders"]
    on_time = sum(row["ledger"]["outcome"] == "on_time" for row in rows.values())
    return {
        "status": status, "ms": round(elapsed, 2), "orders": len(rows),
        "fulfilled": sum(row["trip_id"] is not None for row in rows.values()),
        "on_time": on_time, "loss_rm": plan["total_cost"],
        "revenue_rm": plan["ledger"]["fulfilled_revenue"],
        "margin_rm": plan["ledger"]["fulfilled_margin"],
        "mandatory_misses": sum(
            snapshot["orders"][key]["mandatory"] and row["ledger"]["outcome"] != "on_time"
            for key, row in rows.items()
        ),
    }


def main():
    closure = {"minute": 500, "hub": "A", "access": "closed"}
    partial = {**closure, "gate": "A-east"}
    for name in ("smoke", "main"):
        normal = load_scenario(name)
        scenarios = {
            "normal": normal, "partial": access_scenario(normal, partial),
            "closure": access_scenario(normal, closure),
        }
        for label, snapshot in scenarios.items():
            for approach, planner in (
                ("greedy", lambda source: (greedy_plan(source), "BASELINE")),
                ("CP-SAT benchmark", cp_sat_plan),
            ):
                print(json.dumps({"dataset": name, "scenario": label, "planner": approach,
                                  **measure(snapshot, planner)}))


if __name__ == "__main__":
    main()
