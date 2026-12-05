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


def realised_amounts(order, trip, status, *, incurred_trip_rm=0):
    """Return cumulative actuals for one order at its recorded lifecycle stage."""
    finance = order["finance"]
    revenue = cogs = fee = charges = foregone = 0
    if status in ("dispatched", "in_transit", "servicing", "delivered"):
        charges = sum(integer_rm(cost) for cost in trip["incremental_costs"].values())
        if status == "delivered":
            revenue = integer_rm(finance["gross_revenue"])
            cogs = integer_rm(finance["avoidable_cogs"])
            fee = integer_rm(order["late_cost"]) if trip["arrive"] > order["sla"] else 0
    elif status == "cancelled":
        foregone = integer_rm(finance["gross_revenue"]) - integer_rm(finance["avoidable_cogs"])
        fee = integer_rm(finance["missed_penalty"])
        charges = integer_rm(incurred_trip_rm)
    elif status not in ("pending", "released", "approved", "loading", "deferred"):
        raise ValueError(f"Unknown execution status: {status}")
    return {
        "earned_revenue": revenue, "avoidable_cost": cogs, "gross_margin": revenue - cogs,
        "trip_charges": charges, "actual_penalty": fee, "foregone_margin": foregone,
        "order_contribution": revenue - cogs - charges - fee,
    }


def execution_ledger(snapshot: dict) -> dict:
    """Value confirmed order states once per released order, as of this snapshot.

    Actual trip charges accrue at dispatch. Revenue, goods cost and late fees
    accrue on service completion. Cancellation recognises the missed fee.
    """
    rows, totals, counts = {}, {}, {}
    for key, order in snapshot["orders"].items():
        if order["release_minute"] > snapshot["minute"]:
            raise ValueError(f"Unreleased order {key}")
        record = snapshot["history"].get(key, {})
        status = record.get("status", "pending")
        if record.get("minute") is not None and record["minute"] > snapshot["minute"]:
            raise ValueError(f"Future execution record for {key}")
        trip = None
        service = None
        if status in ("dispatched", "in_transit", "servicing", "delivered"):
            trip_id = record["trip_id"]
            trip = snapshot["trips"][trip_id]
            if trip["order"] != key or trip_id != snapshot["fixed_assignments"].get(key):
                raise ValueError(f"Execution does not match the approved trip for {key}")
            if snapshot["minute"] < trip["depart"]:
                raise ValueError(f"Premature dispatch for {key}")
            if status == "delivered":
                if record.get("minute", snapshot["minute"]) < trip["service_end"]:
                    raise ValueError(f"Premature delivery for {key}")
                service = trip["arrive"]
        amounts = realised_amounts(order, trip, status, incurred_trip_rm=record.get("incurred_trip_rm", 0))
        if status == "delivered":
            status = "late" if service > order["sla"] else "on_time"
        rows[key] = {"status": status, "service_minute": service, **amounts}
        counts[status] = counts.get(status, 0) + 1
        for field, amount in amounts.items():
            totals[field] = totals.get(field, 0) + amount
    totals["committed_cost"] = committed_cost_rm(snapshot)
    return {"orders": rows, "totals": totals, "counts": counts,
            "external_commitments": {k: r["cost"] for k, r in snapshot["reservations"].items()}}
