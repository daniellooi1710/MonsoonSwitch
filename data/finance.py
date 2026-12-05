"""Calculate canonical candidate and outcome coefficients from fixture inputs."""


def integer_rm(amount: int) -> int:
    if type(amount) is not int:
        raise ValueError(f"Expected integer RM, got {amount!r}")
    return amount


def committed_cost_rm(snapshot: dict) -> int:
    return sum(integer_rm(row["cost"]) for row in snapshot["reservations"].values())


def order_ledger(order: dict, trip: dict | None) -> dict[str, str | int]:
    late_fee = integer_rm(order.get("late_cost", 0))
    if "finance" not in order:
        return {
            "outcome": "unscheduled" if trip is None else "scheduled",
            "loss": integer_rm(order["unscheduled_cost"]) if trip is None else (
                integer_rm(trip["cost"]) + (late_fee if trip["arrive"] > order["sla"] else 0)
            ),
        }
    finance = order["finance"]
    revenue = integer_rm(finance["gross_revenue"])
    margin = revenue - integer_rm(finance["avoidable_cogs"])
    late = trip is not None and trip["arrive"] > order["sla"]
    outcome = finance["unscheduled_outcome"] if trip is None else ("late" if late else "on_time")
    costs = {} if trip is None else trip["incremental_costs"]
    lost_margin = 0
    if outcome == "cancelled":
        lost_margin = margin
    elif outcome == "deferred":
        percent = finance["deferred_loss_percent"]
        if type(percent) is not int:
            raise ValueError("Expected an integer deferred loss percentage")
        lost_margin = (margin * percent + 99) // 100
    ledger = {
        "transport": integer_rm(costs.get("transport", 0)),
        "manpower": integer_rm(costs.get("manpower", 0)),
        "loading": integer_rm(costs.get("loading", 0)),
        "lost_margin": lost_margin,
        "penalty": integer_rm(finance["missed_penalty"]) if trip is None else (late_fee if late else 0),
        "admin": integer_rm(finance["outcome_admin"]) if trip is None else 0,
    }
    return {
        **ledger, "loss": sum(ledger.values()), "outcome": outcome,
        "fulfilled_revenue": revenue if trip is not None else 0,
        "fulfilled_margin": margin if trip is not None else 0,
    }
