"""Explain the before/after arrangement using the same rows as the checked plan."""

from collections import Counter, defaultdict

from data import trip_issue
from data.finance import order_ledger


def _bookings(source, plan):
    for key, booking in source["reservations"].items():
        yield key, booking, booking["sku"]
    for order_id, result in plan["orders"].items():
        if result["trip_id"] is not None:
            yield order_id, source["trips"][result["trip_id"]], source["orders"][order_id]["sku"]


def _blocking_stock(source, trip, demand, others):
    hub = trip["hub"]
    for sku, needed in demand.items():
        balance = source["hubs"][hub]["stock"].get(sku, 0)
        changes = Counter()
        unconfirmed = []
        for receipt in source.get("replenishments", ()):
            if (receipt["hub"], receipt["sku"]) == (hub, sku):
                if receipt["confirmed"]:
                    changes[receipt["minute"]] += receipt["quantity"]
                else:
                    unconfirmed.append(receipt["minute"])
        for _, other, quantities in others:
            if other["hub"] == hub:
                changes[other["start"]] -= quantities.get(sku, 0)
        changes[trip["start"]] -= needed
        for minute, delta in sorted(changes.items()):
            balance += delta
            if balance < 0:
                yield {"code": "insufficient_stock", "hub": hub, "sku": sku, "minute": minute,
                       "shortfall": -balance, "unconfirmed_receipt_minutes": sorted(unconfirmed)}
                break


def _reasons(source, trip, others, decision, mandatory_first):
    issue = trip_issue(source, trip)
    if issue:
        yield {"code": "ineligible", "detail": issue}
        return
    for kind, until in (("slot", "depart"), ("truck", "end"), ("driver", "end")):
        for key, other, _ in others:
            if (other[kind] == trip[kind] and trip["start"] < other[until]
                    and other["start"] < trip[until]):
                yield {"code": "resource_contention", "kind": kind, "resource": trip[kind],
                       "minute": max(trip["start"], other["start"]), "occupied_by": key,
                       "free_at": other[until]}
    order = source["orders"][trip["order"]]
    yield from _blocking_stock(source, trip, order["sku"], others)
    cost = order_ledger(order, trip)["loss"]
    protects_service = mandatory_first and decision["mandatory_on_time_miss"] and trip["arrive"] <= order["sla"]
    if cost > decision["cost"] and not protects_service:
        if decision["trip_id"] is None:
            yield {"code": "economically_dominated", "trip_loss_rm": cost, "unassigned_loss_rm": decision["cost"]}
        else:
            yield {"code": "lower_loss", "previous_loss_rm": cost, "chosen_loss_rm": decision["cost"]}


def explain_arrangements(source, plan, result):
    """Attach source IDs and binding evidence without copying ledger or itinerary values."""
    by_order = defaultdict(dict)
    for key, trip in source["trips"].items():
        by_order[trip["order"]][key] = trip
    bookings = list(_bookings(source, plan))
    mandatory_first = any(stage.objective == "mandatory_misses" for stage in result.stages)
    for decision in result.decisions:
        key = decision.order_id
        row = plan["orders"][key]
        previous = source.get("original_assignments", {}).get(key)
        row["previous_trip_id"] = previous
        row["mandatory_on_time_miss"] = decision.mandatory_on_time_miss
        row["reasons"] = []
        if row["trip_id"] is None:
            options = by_order[key]
        elif previous == row["trip_id"]:
            continue
        elif previous is None:
            row["reasons"].append({"code": "new_assignment"})
            continue
        elif previous not in by_order[key]:
            row["reasons"].append({"code": "previous_trip_unavailable", "trip_id": previous})
            continue
        else:
            options = {previous: by_order[key][previous]}
        # Trip IDs are unique to their order. Skip only its own selected row.
        chosen = source["trips"].get(row["trip_id"])
        others = [booking for booking in bookings if booking[1] is not chosen]
        for trip_id, trip in options.items():
            evidence = list(_reasons(source, trip, others, row, mandatory_first))
            if not evidence:
                evidence = [{"code": "objective_choice" if result.status == "optimal" else "incumbent_choice"}]
            row["reasons"].extend({"trip_id": trip_id, **item} for item in evidence)
        if not options:
            row["reasons"].append({"code": "no_candidate"})
