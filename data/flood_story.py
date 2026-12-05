"""Verification inputs for the synthetic 36-order Selangor story."""

import json
from copy import deepcopy
from pathlib import Path

from . import load_scenario, snapshot_version
from .finance import execution_ledger, story_order_finance
from checker import check_plan


def story_messages(minute: int) -> list[dict]:
    """Return fresh evidence rows in reporting order, as known at the given minute."""
    feed = Path(__file__).with_name("flood_story_messages.json")
    return [m for m in json.loads(feed.read_text(encoding="utf-8")) if m["reported_minute"] <= minute]


def story_snapshot(minute: int = 480) -> dict:
    """Build planning inputs only. Workflow supplies approved trips and execution history."""
    if type(minute) is not int or not 480 <= minute < 1440:
        raise ValueError("Story minute must be an integer from 480 through 1439")
    source = load_scenario("main", 2026, minute=minute)
    source["story_id"] = "selangor-flood-2026"
    source["messages"] = story_messages(minute)
    source["history"] = {}
    source["fixed_assignments"] = {}
    for order in source["orders"].values():
        order["release_minute"] = source["initial_minute"]
    for trip in source["trips"].values():
        # The main fixture uses symmetric lanes. Return = service end + inbound travel.
        customer = source["orders"][trip["order"]]["customer"]
        trip["service_end"] = trip["end"] - source["travel"][trip["hub"]][customer]["minutes"]
    for message in source["messages"]:
        if message["kind"] == "confirmation":
            for gate in message["gates"]:
                source["events"].append({"hub": message["hub"], "gate": gate, "access": message["access"],
                                         "minute": message["effective_minute"], "message_id": message["id"]})
    return source


def closure_preview(source: dict, gates: str) -> dict:
    """Fork the current story snapshot for either interpretation of the driver's report."""
    if gates not in ("A-east", "all-A"):
        raise ValueError("Choose A-east or all-A")
    preview = deepcopy(source)
    preview["hypothetical"] = True
    event = {"hub": "A", "minute": source["minute"], "access": "closed"}
    if gates == "A-east":
        event["gate"] = gates
    preview["events"].append(event)
    return preview


def closing_minute(source: dict) -> int:
    """First minute after all candidate returns, external returns and order expiries."""
    return 1 + max(
        max(t["end"] for t in source["trips"].values()),
        max(r["end"] for r in source["reservations"].values()),
        max(o["window"][1] + 1 for o in source["orders"].values()),
    )


def story_finance(source: dict, plan: dict, *, opening: dict | None = None) -> dict:
    """Reconcile a checked plan and the workflow's recorded states on the same cohort.

    Pass the report from 480 as opening on subsequent chapters. This function
    reads cumulative states and performs no booking, approval or clock advance.
    """
    version = snapshot_version(source)
    errors = check_plan(source, plan)
    if plan.get("snapshot_version") != version or plan.get("planning", {}).get("snapshot_version", version) != version:
        errors.append("Story finance requires a plan checked for this snapshot")
    if errors:
        raise ValueError("; ".join(errors))
    if opening is None:
        if source["minute"] != source["initial_minute"]:
            raise ValueError("Supply the opening report for changes from 08:00")
    elif (opening["minute"] != source["initial_minute"] or opening["story_id"] != source["story_id"]
          or opening["orders"].keys() != source["orders"].keys()):
        raise ValueError("Opening comparison must use the same story and released cohort")

    execution = execution_ledger(source)
    rows = {}
    for key, order in source["orders"].items():
        trip_id = plan["orders"][key]["trip_id"]
        actual = execution["orders"][key]
        row = story_order_finance(order, source["trips"].get(trip_id), actual)
        projected = row["projected_close"]
        baseline = opening["orders"][key]["projected_close"] if opening is not None else projected
        row.update(trip_id=trip_id, status=actual["status"],
                   change_from_opening={k: amount - baseline[k] for k, amount in projected.items()})
        rows[key] = row
    totals = {
        bucket: {metric: sum(row[bucket][metric] for row in rows.values())
                 for metric in ("revenue_rm", "contribution_rm", "loss_rm")}
        for bucket in ("earned_so_far", "remaining_forecast", "projected_close", "change_from_opening")
    }
    return {
        "story_id": source["story_id"], "minute": source["minute"], "snapshot_version": version,
        "scheduled": sum(row["trip_id"] is not None for row in rows.values()), "orders": rows, **totals,
        "external_commitments_rm": execution["external_commitments"],
        "committed_rm": execution["totals"]["committed_cost"],
        "realised_foregone_margin_rm": execution["totals"]["foregone_margin"],
        "deferred_margin_at_risk_rm": sum(row["deferred_margin_at_risk_rm"] for row in rows.values()),
    }
