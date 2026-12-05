"""Calculate canonical candidate and outcome coefficients from fixture inputs."""


def order_ledger(order: dict, trip: dict | None) -> dict[str, str | int]:
    if "finance" not in order:
        return {
            "outcome": "unscheduled" if trip is None else "scheduled",
            "loss": order["unscheduled_cost"] if trip is None else (
                trip["cost"] + (order.get("late_cost", 0) if trip["arrive"] > order["sla"] else 0)
            ),
        }
    finance = order["finance"]
    revenue = finance["gross_revenue"]
    margin = revenue - finance["avoidable_cogs"]
    late = trip is not None and trip["arrive"] > order["sla"]
    outcome = finance["unscheduled_outcome"] if trip is None else ("late" if late else "on_time")
    costs = {} if trip is None else trip["incremental_costs"]
    lost_margin = 0
    if outcome == "cancelled":
        lost_margin = margin
    elif outcome == "deferred":
        lost_margin = (margin * finance["deferred_loss_percent"] + 99) // 100
    ledger = {
        "transport": costs.get("transport", 0),
        "manpower": costs.get("manpower", 0),
        "loading": costs.get("loading", 0),
        "lost_margin": lost_margin,
        "penalty": finance["missed_penalty"] if trip is None else (
            order.get("late_cost", 0) if late else 0
        ),
        "admin": finance["outcome_admin"] if trip is None else 0,
    }
    return {
        **ledger, "loss": sum(ledger.values()), "outcome": outcome,
        "fulfilled_revenue": revenue if trip is not None else 0,
        "fulfilled_margin": margin if trip is not None else 0,
    }
