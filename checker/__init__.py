"""Independent plan verification and the greedy baseline."""

from collections import Counter, defaultdict

from data import PlanResult, eligible_candidates, trip_issue
from data.finance import order_ledger


def _order_result(order: dict, trip_id: str | None, trip: dict | None) -> dict:
    ledger = order_ledger(order, trip)
    result = {"trip_id": trip_id, "cost": ledger["loss"]}
    if "finance" in order:
        result["ledger"] = ledger
    return result


def _plan_ledger(snapshot: dict, rows: list[dict]) -> dict[str, int]:
    ledger = Counter()
    for row in rows:
        ledger.update({key: value for key, value in row.items() if key != "outcome"})
    return {"committed": sum(r["cost"] for r in snapshot["reservations"].values()), **ledger}


class _ResourceUse:
    def __init__(self, snapshot: dict):
        self.stock = {
            hub_id: Counter(hub["stock"]) for hub_id, hub in snapshot["hubs"].items()
        }
        self.bookings = defaultdict(list)
        self.stock_use = defaultdict(Counter)
        self.refills = defaultdict(Counter)
        for refill in snapshot.get("replenishments", []):
            if refill["confirmed"]:
                self.refills[refill["hub"], refill["sku"]][refill["minute"]] += refill["quantity"]
        for reservation_id, reservation in snapshot["reservations"].items():
            self.add(reservation_id, reservation, reservation["sku"])

    @staticmethod
    def intervals(trip: dict):
        yield ("truck", trip["truck"]), trip["start"], trip["end"]
        yield ("driver", trip["driver"]), trip["start"], trip["end"]
        yield ("slot", trip["slot"]), trip["start"], trip["depart"]

    def issues(self, trip: dict, sku: dict):
        hub = trip["hub"]
        for item, quantity in sku.items():
            key = hub, item
            changes = self.stock_use[key].copy()
            changes[trip["start"]] += quantity
            changes.subtract(self.refills[key])
            available = self.stock[hub][item]
            for minute in sorted(changes):
                available -= changes[minute]
                if available < 0:
                    yield f"SKU {item} over-allocated at Hub {hub}"
                    break
        for (resource, resource_id), start, end in self.intervals(trip):
            for other_start, other_end, other_id in self.bookings[resource, resource_id]:
                if start < other_end and other_start < end:
                    yield f"{resource} {resource_id} overlaps {other_id}"

    def add(self, trip_id: str, trip: dict, sku: dict) -> None:
        for item, quantity in sku.items():
            self.stock_use[trip["hub"], item][trip["start"]] += quantity
        for resource, start, end in self.intervals(trip):
            self.bookings[resource].append((start, end, trip_id))


def greedy_plan(snapshot: dict, policy: dict | None = None) -> PlanResult:
    """Schedule mandatory orders first, using distance to rank feasible trips."""
    resources = _ResourceUse(snapshot)
    candidates = eligible_candidates(snapshot)
    ranked_trips = sorted(candidates.items(), key=lambda item: (item[1]["distance_km"], item[0]))
    orders = snapshot["orders"]
    prioritize_mandatory = (policy or {}).get("prioritize_mandatory", True)
    priority = sorted(orders, key=lambda order_id: (
        prioritize_mandatory and not orders[order_id]["mandatory"],
        orders[order_id]["sla"], order_id
    ))
    results = {}
    for order_id, trip_id in snapshot.get("fixed_assignments", {}).items():
        order = orders[order_id]
        trip = snapshot["trips"][trip_id]
        resources.add(trip_id, trip, order["sku"])
        results[order_id] = _order_result(order, trip_id, trip)
    for order_id in priority:
        if order_id in results:
            continue
        order = orders[order_id]
        unscheduled = _order_result(order, None, None)
        results[order_id] = unscheduled
        for trip_id, trip in ranked_trips:
            if trip["order"] != order_id:
                continue
            result = _order_result(order, trip_id, trip)
            if not order["mandatory"] and result["cost"] > unscheduled["cost"]:
                continue
            if any(resources.issues(trip, order["sku"])):
                continue
            resources.add(trip_id, trip, order["sku"])
            results[order_id] = result
            break
    plan = {
        "orders": results,
        "reservation_ids": sorted(snapshot["reservations"]),
        "total_cost": sum(result["cost"] for result in results.values()),
    }
    if "products" in snapshot:
        plan["ledger"] = _plan_ledger(snapshot, [row["ledger"] for row in results.values()])
    return plan


def check_plan(snapshot: dict, plan: PlanResult) -> list[str]:
    """Rebuild resource use and costs. An empty list means the plan is valid."""
    issues = []
    resources = _ResourceUse(snapshot)
    approved = set(snapshot["reservations"])
    reservations = plan["reservation_ids"]
    for reservation_id in sorted(approved - set(reservations)):
        issues.append(f"Missing approved reservation {reservation_id}")
    for reservation_id in sorted(set(reservations) - approved):
        issues.append(f"Unknown reservation {reservation_id}")
    if len(set(reservations)) != len(reservations):
        issues.append("Duplicate reservation IDs")

    results = plan["orders"]
    orders = snapshot["orders"]
    for order_id, trip_id in snapshot.get("fixed_assignments", {}).items():
        if results.get(order_id, {}).get("trip_id") != trip_id:
            issues.append(f"Approved assignment {order_id} must retain trip {trip_id}")
    for order_id in sorted(results.keys() - orders.keys()):
        issues.append(f"Unknown order {order_id}")

    total = 0
    ledgers = []
    complete_cost = True
    for order_id, order in orders.items():
        if order_id not in results:
            issues.append(f"Missing result for order {order_id}")
            complete_cost = False
            continue
        result = results[order_id]
        trip_id = result["trip_id"]
        trip = None
        if trip_id is not None:
            trip = snapshot["trips"].get(trip_id)
            if trip is None or trip["order"] != order_id:
                issues.append(f"Trip {trip_id} is not a candidate for order {order_id}")
                complete_cost = False
                continue
            issue = trip_issue(snapshot, trip)
            if issue:
                issues.append(f"Trip {trip_id}: {issue}")
            issues.extend(f"Trip {trip_id}: {issue}" for issue in resources.issues(trip, order["sku"]))
            resources.add(trip_id, trip, order["sku"])
        expected = _order_result(order, trip_id, trip)
        cost = expected["cost"]
        if "ledger" in expected:
            ledger = expected["ledger"]
            ledgers.append(ledger)
            issues.extend(_ledger_issues(f"Order {order_id}", result.get("ledger"), ledger))
        if type(result["cost"]) is not int or result["cost"] != cost:
            issues.append(f"Order {order_id} cost is {result['cost']}, expected RM{cost}")
        total += cost
    if complete_cost and (type(plan["total_cost"]) is not int or plan["total_cost"] != total):
        issues.append(f"Plan total is {plan['total_cost']}, expected RM{total}")
    if complete_cost and "products" in snapshot:
        issues.extend(_ledger_issues("Plan", plan.get("ledger"), _plan_ledger(snapshot, ledgers)))
    return issues


def _ledger_issues(label: str, reported: dict | None, expected: dict) -> list[str]:
    if not isinstance(reported, dict):
        return [f"{label} ledger is missing"]
    issues = []
    for key, value in expected.items():
        actual = reported.get(key)
        if type(actual) is not type(value) or actual != value:
            issues.append(f"{label} ledger {key} is {actual}, expected {value}")
    for key in sorted(reported.keys() - expected.keys()):
        issues.append(f"{label} ledger has unknown component {key}")
    return issues
