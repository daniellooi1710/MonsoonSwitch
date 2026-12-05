"""Run with the project interpreter and -m tests.benchmark_dispatch_day."""

import json
from collections import Counter
from time import perf_counter

from checker import check_plan, greedy_plan
from data import load_scenario
from data.solver_bridge import optimise
from solver.contracts import PlanningPolicy


def main():
    for seed in (2026, 2027, 2028):
        snapshot = load_scenario("mixed_200", seed)
        orders = snapshot["orders"]
        sizes = [sum(row["sku"].values()) for row in orders.values()]
        print(json.dumps({
            "seed": seed, "released": len(orders), "customers": len(snapshot["customers"]),
            "orders_by_profile": dict(Counter(snapshot["customers"][row["customer"]]["profile"]
                                              for row in orders.values())),
            "mandatory_orders": sum(row["mandatory"] for row in orders.values()),
            "cartons": sum(sizes), "range_cartons": [min(sizes), max(sizes)],
        }))
        for name in ("greedy", "cp_sat"):
            then = perf_counter()
            if name == "greedy":
                plan, status = greedy_plan(snapshot), "baseline"
            else:
                try:
                    plan, native = optimise(snapshot, PlanningPolicy(time_limit_seconds=5))
                except ValueError as error:
                    if "No usable solver result" not in str(error):
                        raise
                    print(json.dumps({"seed": seed, "planner": name, "status": str(error),
                                      "ms": round((perf_counter() - then) * 1000)}))
                    continue
                status = native.status.value
            elapsed = perf_counter() - then
            errors = check_plan(snapshot, plan)
            if errors:
                raise ValueError(errors)
            rows = plan["orders"]
            print(json.dumps({
                "seed": seed, "planner": name, "status": status, "ms": round(elapsed * 1000),
                "fulfilled": sum(row["trip_id"] is not None for row in rows.values()),
                "on_time": sum(row["ledger"]["outcome"] == "on_time" for row in rows.values()),
                "mandatory_misses": sum(orders[k]["mandatory"] and row["ledger"]["outcome"] != "on_time"
                                        for k, row in rows.items()),
                "loss_rm": plan["total_cost"],
            }))


if __name__ == "__main__":
    main()
