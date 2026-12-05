"""State transitions for one dispatch day. Only approved trips can execute."""

from collections import Counter
from copy import deepcopy

import checker
from data import refresh_dispatch_day, trip_issue, unavailable_period
from data.dispatch_day import price_order
from data.finance import order_ledger, realised_amounts
from .day_events import (
    BayStatus, CustomerConsent, DepotStatus, NewOrder, OrderQuantity, ProcessingRate, Receipt, ResourceDelay, TravelTime,
)
from .store import WorkflowError


FINAL = {"delivered", "cancelled"}
STARTED = {"loading", "dispatched", "servicing", "delivered"}


def record(run, kind, cause, order_id=None, **details):
    terms = run["source"]["orders"].get(order_id, {})
    run["history"].append({
        "minute": run["minute"], "version": run["version"], "event_id": cause, "kind": kind,
        "order_id": order_id, "customer": terms.get("customer"), **details,
    })


def release(run, key, cause):
    run["orders"][key] = {
        "status": "released", "trip_id": None, "trip": None, "approval_version": None,
        "projected_rm": None, "realised_rm": {}, "review_reason": None, "review": None, "proposed_trip_id": None,
        "blockers": {}, "projection_version": None,
    }
    record(run, "released", cause, key, terms=deepcopy(run["source"]["orders"][key]))


def change_inputs(run, event):
    """Apply a reported change once, keeping the original SLA and any started bookings."""
    source = run["source"]
    change = event.change
    key = getattr(change, "order_id", None)
    if key is not None and not isinstance(change, NewOrder):
        if key not in run["orders"]:
            raise WorkflowError(f"Unknown released order {key}.")
        if run["orders"][key]["status"] in STARTED | FINAL:
            raise WorkflowError(f"Order {key} has already started or closed.")
    before = deepcopy(source["orders"].get(key)) if key else None
    if not event.confirmed and not isinstance(change, Receipt):
        return
    regenerate = False
    if isinstance(change, Receipt):
        if change.hub not in source["hubs"] or change.sku not in source["hubs"][change.hub]["stock"]:
            raise WorkflowError("Select a known depot and SKU for the receipt.")
        receipts = source.setdefault("replenishments", [])
        old = next((r for r in receipts if r.get("id", r.get("receipt_id")) == change.receipt_id), None)
        if change.receipt_id in run["received"]:
            raise WorkflowError("Stock already received cannot be withdrawn.")
        if old and (old["hub"], old["sku"]) != (change.hub, change.sku):
            raise WorkflowError("A receipt ID must keep its depot and SKU.")
        new = dict(id=change.receipt_id, hub=change.hub, sku=change.sku, quantity=change.quantity,
                   minute=change.arrival_minute, confirmed=event.confirmed)
        if old:
            receipts[receipts.index(old)] = new
        else:
            receipts.append(new)
    elif isinstance(change, DepotStatus):
        if change.hub not in source["hubs"]:
            raise WorkflowError(f"Unknown depot {change.hub}.")
        run["depots"][change.hub] = change.open
    elif isinstance(change, (BayStatus, ProcessingRate)):
        slot = source["availability"]["slot"].get(change.slot)
        if slot is None:
            raise WorkflowError(f"Unknown loading bay {change.slot}.")
        if isinstance(change, BayStatus):
            run["bays"][change.slot] = change.open
        else:
            slot["cartons_per_minute"] = change.cartons_per_minute
            regenerate = True
    elif isinstance(change, ResourceDelay):
        if change.resource_id not in source["availability"][change.resource]:
            raise WorkflowError(f"Unknown {change.resource} {change.resource_id}.")
        run["delays"][change.resource][change.resource_id] = change.available_minute
    elif isinstance(change, TravelTime):
        lane = source.get("lanes", {}).get(change.hub, {}).get(change.customer)
        if lane is None:
            raise WorkflowError("Select an existing direct lane.")
        lane["minutes"] = change.minutes
        regenerate = True
    elif isinstance(change, CustomerConsent):
        source["orders"][key].update(window=[change.receiving_start_minute, change.receiving_end_minute],
                                     late_allowed=change.late_allowed)
        regenerate = True
    elif isinstance(change, OrderQuantity):
        if change.sku.keys() - source["products"].keys():
            raise WorkflowError("Quantity edit contains an unknown SKU.")
        source["orders"][key]["sku"] = dict(change.sku)
        regenerate = True
    elif isinstance(change, NewOrder):
        if key in source["orders"]:
            raise WorkflowError(f"Order {key} has already been released.")
        row = deepcopy(change.order)
        row = {**source["customers"].get(row.get("customer"), {}), **row}
        if row.get("release_minute", event.effective_minute) != event.effective_minute:
            raise WorkflowError("New order release minute differs from its event.")
        try:
            if not isinstance(row["customer"], str) or not row["customer"] or type(row["mandatory"]) is not bool:
                raise ValueError("Expected a customer ID and mandatory flag.")
            if not row["sku"] or any(type(q) is not int or q <= 0 for q in row["sku"].values()):
                raise ValueError("Expected positive carton quantities.")
            if row["sku"].keys() - source["products"].keys():
                raise ValueError("Unknown SKU.")
            if (len(row["window"]) != 2 or any(type(t) is not int for t in (*row["window"], row["sla"]))
                    or not 0 <= row["window"][0] <= row["window"][1] < 1440 or not 0 <= row["sla"] < 1440):
                raise ValueError("Invalid receiving window or original promise.")
            row["finance"] = price_order(source, row)
            if order_ledger(row, None)["outcome"] not in ("cancelled", "deferred"):
                raise ValueError("Supply the missed-order finance terms.")
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise WorkflowError(f"Invalid new order {key}: {exc}") from exc
        row["release_minute"] = event.effective_minute
        source["orders"][key] = row
        release(run, key, event.event_id)
        regenerate = True

    if regenerate:
        # Verification owns the candidate and price builder for this dataset.
        # Give both planners exactly the same refreshed quantities, tariffs and times.
        source["minute"] = run["minute"]
        refreshed = refresh_dispatch_day(source)
        source["trips"] = refreshed["trips"]
        for order_id, state in run["orders"].items():
            if state["status"] not in STARTED | FINAL:
                source["orders"][order_id]["finance"] = refreshed["orders"][order_id]["finance"]
    if key and before is not None:
        record(run, "terms_changed", event.event_id, key, before=before, after=deepcopy(source["orders"][key]))


def resource_periods(run):
    """Translate known reports to the shared half-open physical resource calendar."""
    periods = deepcopy(run["source"].get("unavailability", []))
    active = {}
    for row in sorted(run["events"], key=lambda e: (e["effective_minute"], e["reported_version"], e["event_id"])):
        if not row["confirmed"]:
            continue
        edit, at = row["change"], row["effective_minute"]
        if edit["kind"] == "resource_delay":
            resources = [(edit["resource"], edit["resource_id"])]
            until = edit["available_minute"]
        elif edit["kind"] == "bay_status":
            resources = [("slot", edit["slot"])]
            until = at if edit["open"] else 1440
        elif edit["kind"] == "depot_status":
            resources = [("slot", slot) for slot, spec in run["source"]["availability"]["slot"].items()
                         if spec["hub"] == edit["hub"]]
            until = at if edit["open"] else 1440
        else:
            continue
        for kind, resource in resources:
            # A depot and an individual bay may independently be closed.
            key = edit["kind"], kind, resource
            previous = active.pop(key, None)
            if previous is not None:
                previous["end"] = min(previous["end"], at)
            if at < until:
                period = dict(kind=kind, resource=resource, start=at, end=until)
                periods.append(period)
                active[key] = period
    return [p for p in periods if p["start"] < p["end"]]


def planning_source(run):
    source = {**run["source"], "minute": run["minute"], "fixed_assignments": {},
              "trips": run["source"]["trips"].copy(), "unavailability": resource_periods(run)}
    # Rebuild receipt evidence from the same applied events used for stock.
    # This also supplies the evidence when replaying older saved versions.
    receipts = [
        dict(id=e["event_id"], kind="receipt", reported_minute=e["reported_minute"],
             effective_minute=e["change"]["arrival_minute"], confirmed=e["confirmed"],
             **{k: e["change"][k] for k in ("receipt_id", "quantity", "hub", "sku")})
        for e in run["events"] if e["applied"] and e["change"]["kind"] == "receipt"
    ]
    receipt_events = {e["id"] for e in receipts}
    source["operations"] = [e for e in source["operations"] if e["id"] not in receipt_events] + receipts
    source["approval_records"] = {}
    for key, state in run["orders"].items():
        if state["trip_id"] is not None:
            source["fixed_assignments"][key] = state["trip_id"]
            source["trips"][state["trip_id"]] = state["trip"]
            source["approval_records"][key] = {"trip_id": state["trip_id"], "trip": deepcopy(state["trip"]),
                                               "sku": dict(source["orders"][key]["sku"])}
    source["history"] = {key: {"status": state["status"], "trip_id": state["trip_id"]}
                         for key, state in run["orders"].items()}
    return refresh_dispatch_day(source)


def review_bookings(run, event, make_plan):
    source = planning_source(run)
    # Check future approvals against already-executed stock and resource bookings.
    # An exception on a frozen trip is reported separately from future approvals.
    started = {k for k, state in run["orders"].items() if state["status"] in STARTED}
    pending = {**source, "reservations": source["reservations"].copy(), "fixed_assignments": {},
               "orders": {k: row for k, row in source["orders"].items() if k not in started}}
    for k in started:
        state = run["orders"][k]
        pending["reservations"][f"executed:{state['trip_id']}"] = {
            **state["trip"], "sku": source["orders"][k]["sku"], "cost": 0,
        }
    for key, state in sorted(run["orders"].items(), key=lambda i: (i[1]["approval_version"] or 0, i[0])):
        if not state["trip"]:
            continue
        trip_id, trip = state["trip_id"], state["trip"]
        new_trip = run["source"]["trips"].get(trip_id)
        period = unavailable_period(source, trip)
        reason = (f"{period['kind']} {period['resource']} unavailable until {period['end']}." if period else None)
        if new_trip != trip:
            reason = "The approved trip times or costs changed."
        change = event.change
        if event.confirmed and isinstance(change, OrderQuantity) and change.order_id == key:
            reason = "The approved loading quantity changed."
        if state["status"] in STARTED:
            if reason and state["status"] != "delivered" and event.confirmed and state.get("transit_exception") != reason:
                record(run, "in_transit_review", event.event_id, key, trip_id=trip_id, reason=reason)
                state["transit_exception"] = reason
            continue
        if reason is None:
            reason = trip_issue(pending, trip)
        if reason is None:
            selected = {**pending["fixed_assignments"], key: trip_id}
            errors = checker.check_plan(pending, make_plan(pending, selected))
            reason = " ".join(errors) if errors else None
        if reason:
            record(run, "approval_invalidated", event.event_id, key, previous_trip_id=trip_id,
                   new_trip_id=None, reason=reason)
            state.update(status="released", review_reason=reason,
                         review=dict(order_id=key, trip_id=trip_id, invalidated_version=run["version"],
                                     reason_code="DISPATCH_INPUT_CHANGED"), trip_id=None, trip=None,
                         projected_rm=None, approval_version=None)
        else:
            pending["fixed_assignments"][key] = trip_id


def realised(order, state):
    amounts = realised_amounts(order, state["trip"], state["status"])
    amounts["actual_fee"] = amounts.pop("actual_penalty")
    return amounts


def trip_stages(trip):
    return (("loading", trip["start"]), ("dispatched", trip["depart"]), ("servicing", trip["arrive"]),
            ("delivered", trip["service_end"]), ("returned", trip["end"]))


def tick(run):
    minute = run["minute"]
    for receipt in run["source"]["replenishments"]:
        key = receipt["id"]
        if receipt["confirmed"] and receipt["minute"] <= minute and key not in run["received"]:
            run["received"].append(key)
            record(run, "stock_received", key, hub=receipt["hub"], sku=receipt["sku"],
                   quantity=receipt["quantity"], effective_minute=receipt["minute"])
    for key, state in sorted(run["orders"].items()):
        order = run["source"]["orders"][key]
        trip = state["trip"]
        if trip:
            for stage, at in trip_stages(trip):
                if at != minute or stage in state.setdefault("executed", []):
                    continue
                state["executed"].append(stage)
                if stage != "returned":
                    state["status"] = stage
                if stage in ("dispatched", "delivered"):
                    state["realised_rm"] = realised(order, state)
                if stage == "delivered":
                    state["projected_rm"] = None
                record(run, stage, f"{stage}:{state['trip_id']}", key, trip_id=state["trip_id"],
                       approval_version=state["approval_version"],
                       **({"realised_rm": state["realised_rm"]} if stage in ("dispatched", "delivered") else {}))
        elif state["status"] not in FINAL and minute > order["window"][1]:
            ledger = order_ledger(order, None)
            outcome = ledger["outcome"]
            if state["status"] == outcome:
                continue
            state["status"] = outcome
            if outcome == "cancelled":
                state["realised_rm"] = realised(order, state)
                state["projected_rm"] = None
            else:
                state["projected_rm"] = ledger
            record(run, outcome, f"expiry:{key}:{minute}", key, reason="Receiving window expired.",
                   realised_rm=state["realised_rm"])
    for key, booking in sorted(run["source"]["reservations"].items()):
        if booking["end"] == minute and key not in run["returned"]:
            run["returned"].append(key)
            record(run, "commitment_returned", f"return:{key}", trip_id=key)


def balances(run):
    source = run["source"]
    stock = {hub: Counter(row["stock"]) for hub, row in source["hubs"].items()}
    reserved = {hub: Counter() for hub in stock}
    for row in source.get("replenishments", ()):
        if row["confirmed"] and row["minute"] <= run["minute"]:
            stock[row["hub"]][row["sku"]] += row["quantity"]
    for row in source["reservations"].values():
        if row["start"] <= run["minute"]:
            stock[row["hub"]].subtract(row["sku"])
        else:
            reserved[row["hub"]].update(row["sku"])
    for key, state in run["orders"].items():
        if state["trip"]:
            hub = state["trip"]["hub"]
            quantities = source["orders"][key]["sku"]
            if state["status"] in STARTED:
                stock[hub].subtract(quantities)
            else:
                reserved[hub].update(quantities)
    return {hub: {sku: {"on_hand": qty, "reserved": reserved[hub][sku], "available": max(0, qty - reserved[hub][sku])}
                  for sku, qty in items.items()} for hub, items in stock.items()}
