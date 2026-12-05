"""Independent plan verification and the greedy baseline."""

from collections import Counter, defaultdict

from data import PlanResult, eligible_candidates, protect_mandatory, snapshot_version, trip_issue
from data.finance import committed_cost_rm, integer_rm, order_ledger
from data.dispatch_day import opening_dispatch_day, price_order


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
    return {"committed": committed_cost_rm(snapshot), **ledger}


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


def greedy_plan(snapshot: dict, policy: str | dict | None = None) -> PlanResult:
    """Schedule mandatory orders first, using distance to rank feasible trips."""
    resources = _ResourceUse(snapshot)
    candidates = eligible_candidates(snapshot)
    by_order = defaultdict(list)
    for trip_id, trip in candidates.items():
        by_order[trip["order"]].append((trip_id, trip))
    orders = snapshot["orders"]
    prioritize_mandatory = protect_mandatory(policy)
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
        protected = prioritize_mandatory and order["mandatory"]
        ranked_trips = sorted(by_order[order_id], key=lambda item: (
            protected and item[1]["arrive"] > order["sla"], item[1]["distance_km"], item[0]
        ))
        for trip_id, trip in ranked_trips:
            result = _order_result(order, trip_id, trip)
            on_time_priority = protected and trip["arrive"] <= order["sla"]
            if not on_time_priority and result["cost"] > unscheduled["cost"]:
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
    if snapshot.get("name") == "dispatch_day" or "story_id" in snapshot:
        plan["snapshot_version"] = snapshot_version(snapshot)
    return plan


def check_plan(snapshot: dict, plan: PlanResult) -> list[str]:
    """Rebuild resource use and costs. An empty list means the plan is valid."""
    dispatch_day = snapshot.get("name") == "dispatch_day"
    issues = _dispatch_source_issues(snapshot) if dispatch_day else []
    if "snapshot_version" in plan and plan["snapshot_version"] != snapshot_version(snapshot):
        issues.append("Plan belongs to a different snapshot")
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
        if order.get("release_minute", 0) > snapshot["minute"]:
            issues.append(f"Order {order_id} has not been released")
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
            fixed = snapshot.get("fixed_assignments", {}).get(order_id) == trip_id
            issue = trip_issue(snapshot, trip, fixed=fixed)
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


def _dispatch_source_issues(snapshot: dict) -> list[str]:
    issues = []
    opening = opening_dispatch_day()
    if snapshot["reservations"].get("LOCK") != opening["reservations"]["LOCK"]:
        issues.append("External commitment LOCK was changed or removed")
    if snapshot["hubs"]["B"]["stock"]["MILK"] != opening["hubs"]["B"]["stock"]["MILK"]:
        issues.append("Opening MILK stock differs from the manifest; record receipts by ID")
    receipts = {}
    for event in snapshot["operations"]:
        if event["kind"] == "receipt" and event["reported_minute"] <= snapshot["minute"]:
            receipts[event["receipt_id"]] = (
                event["effective_minute"], event["quantity"], event["confirmed"],
                event.get("hub", "B"), event.get("sku", "MILK")
            )
    reported = snapshot["replenishments"]
    by_id = {r["id"]: (r["minute"], r["quantity"], r["confirmed"], r["hub"], r["sku"]) for r in reported}
    if len(by_id) != len(reported) or by_id != receipts:
        issues.append("Milk receipt identity, effective time, quantity or confirmation disagrees with events")
    for key, order in snapshot["orders"].items():
        if order["finance"] != price_order(snapshot, order):
            issues.append(f"Order {key}: financial inputs disagree with order terms or SKU prices")
        if order["contract_type"] == "spot" and order["missed_penalty"]:
            issues.append(f"Order {key}: spot sale has a contract fee")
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


def verified_solver_plan(snapshot: dict, result) -> PlanResult:
    """Verify the production solver result against the original RM fixture.

    Fails closed before exposing a result for display or approval.
    """
    if result.status not in ("optimal", "feasible"):
        raise ValueError(f"No usable solver result ({result.solver_status})")
    if result.snapshot_version != snapshot_version(snapshot):
        raise ValueError("Solver result belongs to another snapshot")
    fixed = snapshot.get("fixed_assignments", {})
    reported_fixed = {d.order_id: d.trip_id for d in result.fixed_approvals}
    if reported_fixed != fixed or len(result.fixed_approvals) != len(fixed):
        raise ValueError("Solver fixed approvals differ from the snapshot")
    decisions_by_id = {d.order_id: d for d in result.decisions}
    if any(d != decisions_by_id.get(d.order_id) for d in result.fixed_approvals):
        raise ValueError("Solver fixed approval differs from its cohort decision")

    rows = {}
    incremental = on_time = late = misses = 0
    revenue = margin = 0
    components = Counter()
    for decision in result.decisions:
        key = decision.order_id
        if key in rows or key not in snapshot["orders"]:
            raise ValueError(f"Unknown or duplicate solver decision for {key}")
        order = snapshot["orders"][key]
        trip = snapshot["trips"].get(decision.trip_id)
        if decision.trip_id is not None and (trip is None or trip["order"] != key):
            raise ValueError(f"Invalid solver trip for {key}")
        scheduled = trip is not None
        is_late = scheduled and trip["arrive"] > order["sla"]
        miss = order["mandatory"] and (not scheduled or is_late)
        if (
            decision.outcome != ("scheduled" if scheduled else "unscheduled")
            or decision.hub_id != (trip["hub"] if scheduled else None)
            or decision.arrival_minute != (trip["arrive"] if scheduled else None)
            or decision.late != (is_late if scheduled else None)
            or decision.mandatory_on_time_miss != miss
        ):
            raise ValueError(f"Solver service details disagree for {key}")
        row = _order_result(order, decision.trip_id, trip)
        if "finance" in order:
            finance = order["finance"]
            retained_revenue = finance["gross_revenue"]
            retained_margin = retained_revenue - finance["avoidable_cogs"]
            if not scheduled:
                percent = 0 if finance["unscheduled_outcome"] == "cancelled" else 100 - finance["deferred_loss_percent"]
                retained_revenue = retained_revenue * percent // 100
                retained_margin -= row["ledger"]["lost_margin"]
            revenue += retained_revenue
            margin += retained_margin
            if (integer_rm(decision.expected_revenue_rm), integer_rm(decision.expected_margin_rm)) != (
                retained_revenue, retained_margin
            ):
                raise ValueError(f"Solver expected revenue or margin disagrees for {key}")
        cost = row["cost"]
        fee = order.get("late_cost", 0) if is_late else 0
        expected_items = Counter()
        if scheduled:
            expected_items.update(trip_rm=cost - fee, late_rm=fee)
        elif "finance" in order:
            ledger = row["ledger"]
            expected_items.update(lost_contribution_rm=ledger["lost_margin"],
                                  missed_penalty_rm=ledger["penalty"], admin_rm=ledger["admin"])
        else:
            expected_items["unscheduled_rm"] = cost
        actual_items = {k: integer_rm(v) for k, v in vars(decision.costs).items() if k != "trip_items"}
        if (decision.costs.trip_items is not None or Counter(actual_items) != expected_items
                or decision.costs.total_rm != cost):
            raise ValueError(f"Solver costs disagree for {key}, expected RM{cost}")
        components.update(expected_items)
        rows[key] = row
        if key not in fixed:
            incremental += cost
        on_time += scheduled and not is_late
        late += is_late
        misses += miss

    total = sum(row["cost"] for row in rows.values())
    committed = committed_cost_rm(snapshot)
    if (
        integer_rm(result.incremental_cost_rm) != incremental or integer_rm(result.cohort_total_rm) != total
        or integer_rm(result.committed_cost_rm) != committed or result.cohort_ledger_rm is None
        or any(type(v) is not int for v in result.cohort_ledger_rm.values())
        or Counter(result.cohort_ledger_rm) != components
    ):
        raise ValueError("Solver cohort, incremental, committed, or itemized costs disagree")
    if (result.on_time_count, result.late_count, result.unscheduled_count, result.mandatory_on_time_misses) != (
        on_time, late, len(rows) - on_time - late, misses
    ):
        raise ValueError("Solver cohort service counts disagree")

    plan = {"orders": rows, "reservation_ids": sorted(snapshot["reservations"]), "total_cost": total}
    if snapshot.get("name") == "dispatch_day" or "story_id" in snapshot:
        plan["snapshot_version"] = result.snapshot_version
    if "products" in snapshot:
        if (integer_rm(result.expected_revenue_rm), integer_rm(result.expected_margin_rm)) != (revenue, margin):
            raise ValueError("Solver cohort expected revenue or margin disagrees")
        plan["ledger"] = _plan_ledger(snapshot, [row["ledger"] for row in rows.values()])
    errors = check_plan(snapshot, plan)
    if errors:
        raise ValueError("; ".join(errors))
    return plan
