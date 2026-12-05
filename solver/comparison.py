"""Read-only, checked strategy evidence for a single dispatch checkpoint."""

from checker import check_plan, greedy_plan
from data import protect_mandatory, snapshot_version
from data.finance import execution_ledger, forecast_from_ledger

from .arrangements import explain_arrangements
from .contracts import PlanningPolicy
from .scenario import check_bookings, checked_cp_plan


def _forecast(ledger, loss):
    """Project today's order contribution after trip charges, fees and admin."""
    revenue = contribution = None
    if ledger and "fulfilled_revenue" in ledger:
        amounts = forecast_from_ledger(ledger)
        revenue, contribution = amounts["revenue_rm"], amounts["contribution_rm"]
    elif ledger is not None:  # Empty priced cohort
        revenue = contribution = 0
    return {"revenue": revenue, "order_contribution": contribution, "modelled_loss": loss}


def _delta(after, before):
    return {k: after[k] - before[k] if after[k] is not None and before[k] is not None else None
            for k in after}


def _arrangement(source, trip_id):
    if trip_id is None:
        return None
    trip = source["trips"][trip_id]
    order = source["orders"][trip["order"]]
    end = trip.get("service_end")
    # The seeded A/B fixtures quote a symmetric direct lane and a return minute.
    if end is None and order.get("customer") in source.get("travel", {}).get(trip["hub"], {}):
        end = trip["end"] - source["travel"][trip["hub"]][order["customer"]]["minutes"]
    fields = ("hub", "truck", "driver", "slot", "start", "depart", "arrive", "end")
    return {
        "trip_id": trip_id, **{k: trip[k] for k in fields}, "gate": trip.get("gate"),
        "site_arrival": trip.get("site_arrival", trip["arrive"]), "service_end": end,
    }


def _summary(plan, version, policy, strategy, workflow_version=None):
    selections = {k: row["trip_id"] for k, row in plan["orders"].items()}
    identity = {"source": version, "policy": policy, "strategy": strategy, "selections": selections}
    if workflow_version is not None:
        identity["version"] = workflow_version
    return {"plan_id": snapshot_version(identity), "snapshot_version": version,
            "scheduled": sum(t is not None for t in selections.values()),
            "forecast_rm": _forecast(plan.get("ledger"), plan["total_cost"])}


def _check_reference(source, reference):
    if (any(reference.get(k) != source.get(k) for k in ("name", "seed"))
            or reference["minute"] > source["minute"]):
        raise ValueError("Use a reference checkpoint from this scenario at or before the current minute")


def _approvals(source, previous):
    approved = {}
    prior = previous.get("fixed_assignments", {}) if previous is not None else {}
    for key, trip_id in prior.items():
        approved[key] = _arrangement(previous, trip_id)
    for key, trip_id in source.get("fixed_assignments", {}).items():
        if prior.get(key) == trip_id and (
            source["trips"].get(trip_id) != previous["trips"][trip_id]
            or source["orders"][key]["sku"] != previous["orders"][key]["sku"]
        ):
            raise ValueError(f"Locked trip {trip_id} for {key} differs from its previous approval")
        approved[key] = _arrangement(source, trip_id)
    return approved


def _strategy(source, name, policy, options, version, workflow_version, opening, previous_snapshot):
    solve_status = "heuristic" if name == "greedy" else "unavailable"
    try:
        if name == "greedy":
            check_bookings(source)
            plan = greedy_plan(source, policy)
            issues = check_plan(source, plan)
            if issues:
                raise ValueError("; ".join(issues))
            fallback_reason = "greedy_priority_then_distance"
        else:
            plan = checked_cp_plan(source, options)
            solve_status = plan["planning"]["status"]
            fallback_reason = "objective_choice" if solve_status == "optimal" else "incumbent_choice"
        approved = _approvals(source, previous_snapshot)
    except RuntimeError as error:
        return {"plan_id": None, "solve_status": "unavailable", "check_status": "no_result", "error": str(error)}
    except (ValueError, KeyError) as error:
        return {"plan_id": None, "solve_status": solve_status, "check_status": "invalid", "error": str(error)}

    fixed = source.get("fixed_assignments", {})
    previous = {k: row["trip_id"] for k, row in opening["orders"].items()}
    previous.update({k: trip["trip_id"] for k, trip in approved.items()})
    explain_arrangements(source, plan, mandatory_first=policy == "mandatory_first",
                         fallback_reason=fallback_reason, previous_assignments=previous)
    plan.update(_summary(plan, version, policy, name, workflow_version))
    plan.update(solve_status=solve_status, check_status="valid",
                delta_from_opening_rm=_delta(plan["forecast_rm"], opening["forecast_rm"]),
                mandatory_misses=sum(row["mandatory_on_time_miss"] for row in plan["orders"].values()))
    for key, row in plan["orders"].items():
        order = source["orders"][key]
        initial = opening["orders"].get(key)
        proposed = _arrangement(source, row["trip_id"])
        forecast = _forecast(row.get("ledger"), row["cost"])
        if proposed is None:
            outcome = "unscheduled"
        else:
            outcome = "late" if proposed["arrive"] > order["sla"] else "on_time"
        original = initial["arrangement"] if initial else None
        reference = approved.get(key) or original
        if key not in fixed and reference and proposed and reference["trip_id"] == proposed["trip_id"]:
            changed = [field for field in proposed if proposed[field] != reference[field]]
            if changed:
                row["reasons"] = [{"code": "itinerary_changed", "trip_id": row["trip_id"], "fields": changed}]
        row.update(customer_id=order.get("customer"), opening=original, locked=key in fixed,
                   original_promise_minute=initial["sla"] if initial else order["sla"],
                   previously_approved=approved.get(key), proposed=proposed,
                   expected_outcome=row.get("ledger", {}).get("outcome", outcome), forecast_rm=forecast,
                   delta_from_opening_rm=_delta(forecast, initial["forecast_rm"]) if initial else None)
    return plan


def _mark_competitors(plan, order_id, alternative_id):
    for reason in plan["orders"][order_id]["reasons"]:
        if reason["code"] != "resource_contention" or reason["trip_id"] != alternative_id:
            continue
        winner = plan["orders"].get(reason["occupied_by"])
        if winner is not None:
            winner["reasons"].append({
                "code": "competing_order", "order_id": order_id, "trip_id": alternative_id,
                "kind": reason["kind"], "resource": reason["resource"], "minute": reason["minute"],
            })


def _difference(greedy, cp, policy):
    if any(p["check_status"] != "valid" for p in (greedy, cp)):
        return None
    changes = {}
    for key, before in greedy["orders"].items():
        after = cp["orders"][key]
        if before["trip_id"] != after["trip_id"]:
            changes[key] = {
                "customer_id": after["customer_id"], "greedy_trip_id": before["trip_id"],
                "cp_sat_trip_id": after["trip_id"], "delta_rm": _delta(after["forecast_rm"], before["forecast_rm"]),
            }
            _mark_competitors(greedy, key, after["trip_id"])
            _mark_competitors(cp, key, before["trip_id"])
    delta = _delta(cp["forecast_rm"], greedy["forecast_rm"])
    scores = {p["plan_id"]: (p["mandatory_misses"] if policy == "mandatory_first" else 0, p["total_cost"])
              for p in (greedy, cp)}
    best = min(scores.values())
    return {"delta_rm": delta, "changed_orders": changes, "loss_tie": delta["modelled_loss"] == 0,
            "financial_tie": None if None in delta.values() else all(v == 0 for v in delta.values()),
            "service_changed_order_ids": sorted(k for k, r in changes.items()
                                                if r["greedy_trip_id"] is None or r["cp_sat_trip_id"] is None),
            "preferred_plan_ids": [key for key, score in scores.items() if score == best]}


def _actuals(source):
    if "history" not in source:
        return {"actuals": None, "actuals_status": "unavailable"}
    try:
        return {"actuals": execution_ledger(source), "actuals_status": "recorded"}
    except (KeyError, ValueError) as error:
        return {"actuals": None, "actuals_status": "invalid", "actuals_error": str(error)}


def compare_strategies(source, *, opening_snapshot, opening_plan, previous_snapshot=None,
                       policy="mandatory_first", workflow_version=None):
    """Compare two planners on one confirmed source against a pinned opening plan.

    Supply the previous confirmed checkpoint to retain a superseded approval. A
    decision is only locked when the current source still lists it as fixed.
    """
    _check_reference(source, opening_snapshot)
    if opening_snapshot["minute"] != opening_snapshot["initial_minute"]:
        raise ValueError("Use the opening checkpoint for the baseline")
    check_bookings(opening_snapshot)
    issues = check_plan(opening_snapshot, opening_plan)
    if issues:
        raise ValueError("Invalid opening plan: " + "; ".join(issues))
    opening = _summary(opening_plan, snapshot_version(opening_snapshot), None, "opening")
    opening.update(minute=opening_snapshot["minute"], orders={
        k: {"trip_id": row["trip_id"], "sla": opening_snapshot["orders"][k]["sla"],
            "arrangement": _arrangement(opening_snapshot, row["trip_id"]),
            "forecast_rm": _forecast(row.get("ledger"), row["cost"])} for k, row in opening_plan["orders"].items()
    })
    if previous_snapshot is not None:
        _check_reference(source, previous_snapshot)

    options = policy if isinstance(policy, PlanningPolicy) else PlanningPolicy(
        protect_mandatory_on_time=protect_mandatory(policy))
    policy = "mandatory_first" if options.protect_mandatory_on_time else "minimize_loss"
    version = snapshot_version(source)
    plans = {name: _strategy(source, name, policy, options, version, workflow_version, opening, previous_snapshot)
             for name in ("greedy", "cp_sat")}
    return {"snapshot_version": version, "workflow_version": workflow_version,
            "minute": source["minute"], "policy": policy, "opening": opening,
            **_actuals(source), "strategies": plans,
            "cp_sat_minus_greedy": _difference(plans["greedy"], plans["cp_sat"], policy)}
