"""Run from the repository root with python -m tests.benchmark_verification."""

import json
from time import perf_counter

from checker import _order_result, _plan_ledger, check_plan, greedy_plan
from data import access_scenario, load_scenario
from data.solver_bridge import optimise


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
    plan, result = optimise(snapshot)
    return plan, result.status.value.upper()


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
                ("solver.solve", cp_sat_plan),
            ):
                print(json.dumps({"dataset": name, "scenario": label, "planner": approach,
                                  **measure(snapshot, planner)}))


if __name__ == "__main__":
    main()
