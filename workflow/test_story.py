import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace

import httpx2
import pytest
from openai import OpenAI

from .shared import SharedDispatch
from .store import StaleSnapshotError
from .story import StoryRun
from .story_feed import FLOOD_FEED, ordered_feed


def advance(run, view):
    return run.next_step(run_id=view["run_id"], expected_step=view["step"])


@pytest.fixture(scope="module")
def chapters():
    with closing(StoryRun(live=False, feed=[FLOOD_FEED[0], *FLOOD_FEED])) as run:
        view = run.chapter()
        rows = {view["chapter"]: view}
        while not view["done"]:
            before = view
            view = advance(run, before)
            assert advance(run, before) == view
            rows[view["chapter"]] = view
        assert advance(run, view) == view
        yield rows


def test_feed_and_read_only_investigation(chapters):
    opening, report = chapters["opening"], chapters["driver_report"]
    assert (opening["minute"], opening["feed"], opening["fixed_assignments"]) == (480, [], {})
    assert (opening["opening"]["scheduled"], opening["opening"]["revenue_rm"],
            opening["opening"]["contribution_rm"], opening["opening"]["modelled_loss_rm"]) == (36, 24433, 12222, 1398)
    assert (report["minute"], report["agent_source"]) == (500, "deterministic")
    assert [m["id"] for m in report["feed"]] == [FLOOD_FEED[0].id]
    investigation = report["investigation"]
    assert "west" in investigation["clarification"]
    assert investigation["interpretation"]["evidence"] == report["feed"][0]["text"]
    assert investigation["interpretation"]["gate_id"] == "A-east"
    cases = {c["result"]["proposed_change"]: c["result"] for c in investigation["calls"]
             if c["tool"] == "simulate_scenario"}
    assert list(cases) == ["east_only", "whole_depot"]
    for name, count, revenue in (("east_only", 24, 16025), ("whole_depot", 16, 10637)):
        case = cases[name]
        assert case["hypothetical"] and case["base_version"] == report["snapshot_version"]
        plan = case["comparison"]["optimized"]
        assert (len(plan["assignments"]), plan["ledger_rm"]["fulfilled_revenue"]) == (count, revenue)
    assert report["affected_order_ids"] and not report["fixed_assignments"]
    assert all(all(gate.values()) for gate in report["gate_access"]["A"].values())
    with pytest.raises(ValueError, match="Conflicting"):
        ordered_feed([*FLOOD_FEED, replace(FLOOD_FEED[0], text="changed")])


def test_checked_plan_and_reopening(chapters):
    closed, approved = chapters["closure_confirmed"], chapters["closure_approved"]
    greedy, cp = (closed["comparison"][s] for s in ("greedy", "cp_sat"))
    for plan, figures in ((greedy, (16, 10571, 4900, 5191)), (cp, (16, 10637, 4898, 5174))):
        assert tuple(plan[k] for k in ("scheduled", "revenue_rm", "contribution_rm", "modelled_loss_rm")) == figures
        assert plan["check_status"] == "valid" and plan["snapshot_version"] == closed["snapshot_version"]
    assert greedy["trips"]["O30"] == "B-O30" and cp["trips"]["O31"] == "B-O31"
    assert approved["approved_plan_ids"] == [cp["plan_id"]]
    assert approved["actuals"]["totals"]["earned_revenue"] == 0
    kept = approved["fixed_assignments"]
    assert len(kept) == 16 and kept == cp["trips"]
    for name in ("closure_confirmed", "closure_approved", "reopening_estimated", "awaiting_verification"):
        view = chapters[name]
        assert not any(any(gate.values()) for gate in view["gate_access"]["A"].values())
        assert all(trip.startswith("B-") for trip in view["fixed_assignments"].values())
    assert chapters["awaiting_verification"]["minute"] == FLOOD_FEED[2].effective_minute
    verified, restored = chapters["reopening_verified"], chapters["recovery_approved"]
    assert verified["fixed_assignments"] == kept and verified["minute"] == 735
    assert verified["finance"]["earned_so_far"] == {"revenue_rm": 5856, "contribution_rm": 2804, "loss_rm": 1943}
    assert all(all(gate.values()) for gate in verified["gate_access"]["A"].values())
    fixed = restored["fixed_assignments"]
    assert kept.items() <= fixed.items() and len(fixed) == 23
    assert verified["comparison"]["cp_sat"]["modelled_loss_rm"] == 3526
    new_ids = fixed.keys() - kept.keys()
    notices = restored["draft_batches"][-1]["notices"]
    for key in new_ids:
        assert {n["audience"] for n in notices if n["order_id"] == key} == {"customer", "driver"}


def test_final_actuals_reconcile_to_execution(chapters):
    final = chapters["day_closed"]
    assert final["minute"] == 940 and 700 < max(event["minute"] for event in final["history"]) < final["minute"]
    assert final["actuals"]["counts"] == {"on_time": 23, "deferred": 9, "cancelled": 4}
    fixed = final["fixed_assignments"]
    events = final["history"]
    for stage in ("approved", "loading", "dispatched", "servicing", "delivered", "returned"):
        assert Counter(e["order_id"] for e in events if e["kind"] == stage) == Counter(fixed.keys())
    assert [(e["minute"], e["quantity"]) for e in events if e["kind"] == "stock_received"] == [(660, 12)]
    assert [(e["minute"], e["trip_id"]) for e in events if e["kind"] == "commitment_returned"] == [(515, "locked-B")]
    for view in chapters.values():
        earned = sum(view["orders"][e["order_id"]]["finance"]["gross_revenue"] for e in view["history"]
                     if e["kind"] == "delivered")
        charges = sum(sum(view["trips"][e["trip_id"]]["incremental_costs"].values()) for e in view["history"]
                      if e["kind"] == "dispatched")
        totals = view["actuals"]["totals"]
        assert (earned, charges) == (totals["earned_revenue"], totals["trip_charges"])
        assert totals["order_contribution"] == view["finance"]["earned_so_far"]["contribution_rm"]
        for key in ("earned_revenue", "order_contribution", "actual_penalty", "foregone_margin"):
            assert totals[key] == sum(row[key] for row in view["actuals"]["orders"].values())
        assert totals["committed_cost"] == 29
    assert final["actuals"]["totals"]["actual_admin"] == 20
    assert final["finance"]["earned_so_far"] == {"revenue_rm": 15765, "contribution_rm": 7672, "loss_rm": 2512}
    assert final["finance"]["projected_close"] == {"revenue_rm": 15765, "contribution_rm": 7519, "loss_rm": 3526}
    assert final["finance"]["remaining_forecast"] == {"revenue_rm": 0, "contribution_rm": -153, "loss_rm": 1014}
    assert final["finance"]["realised_foregone_margin_rm"] == 1513
    assert final["finance"]["deferred_margin_at_risk_rm"] == 861


def test_concurrent_ticks_stale_approval_and_manual_isolation():
    with closing(SharedDispatch("main")) as manual, closing(StoryRun(live=False)) as story:
        manual_start, opening = manual.current_snapshot(), story.chapter()
        manual.confirm_event(FLOOD_FEED[1].access_draft(), expected_version=manual_start.version)
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(lambda _: advance(story, opening), range(2))
        assert a == b and a["run_id"] != manual_start.scenario_id
        a["feed"].clear()
        assert story.chapter()["feed"] and not story.chapter(0)["feed"]
        closed = advance(story, b)
        old_plan = story._selected
        advanced = advance(story, closed)
        with pytest.raises(StaleSnapshotError):
            story._store.approve_plan(old_plan, closed["snapshot_version"])
        with pytest.raises(StaleSnapshotError):
            story.next_step(run_id=manual_start.scenario_id, expected_step=advanced["step"])
        assert manual.current_snapshot().version == manual_start.version + 1
        assert not manual.current_snapshot().fixed_approvals


def test_retry_after_interrupted_approval(monkeypatch):
    with closing(StoryRun(live=False)) as run:
        view = advance(run, advance(run, run.chapter()))
        with monkeypatch.context() as patch:
            def fail(*args):
                raise RuntimeError("render failed")
            patch.setattr("workflow.story._drafts", fail)
            with pytest.raises(RuntimeError, match="render failed"):
                advance(run, view)
        assert run.chapter() == view
        assert run._store.current_snapshot().version == view["snapshot_version"]
        approved = advance(run, view)
        assert len(approved["approved_plan_ids"]) == 1 and len(approved["fixed_assignments"]) == 16


def test_missing_api_key_needs_no_presenter(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_ADMIN_KEY", raising=False)
    with closing(StoryRun(live=True)) as run:
        view = advance(run, run.chapter())
        assert view["agent_source"] == "deterministic"
        assert view["investigation"]["agent_status"] == "unavailable"
        assert all(call["source"] == "deterministic" for call in view["investigation"]["calls"])


@pytest.mark.parametrize("stop_after_east", [False, True])
def test_responses_path_against_real_planning_tools(stop_after_east):
    """Script only the hosted responses. Real extraction, tools, checker and solvers run."""
    question = "Can trucks use the west gate?"
    instructions = [("inspect_impact", {"event_draft": "current_draft"}),
                    ("simulate_scenario", {"version": 2, "proposed_change": "east_only"})]
    if not stop_after_east:
        instructions.append(("simulate_scenario", {"version": 2, "proposed_change": "whole_depot"}))

    def respond(request):
        body = json.loads(request.content)
        if "tools" not in body:
            result = {"hub_id": "A", "gate_id": "A-east", "event_type": "restriction", "access_direction": "both",
                      "effective_time": {"kind": "now", "minutes": None, "day_offset": None},
                      "reopening_estimate": None, "reopening_certainty": None, "cause": "banjir",
                      "evidence": FLOOD_FEED[0].text, "questions": [question]}
            output = {"type": "message", "id": "m", "role": "assistant", "status": "completed",
                      "content": [{"type": "output_text", "text": json.dumps(result), "annotations": []}]}
        elif instructions:
            name, args = instructions.pop(0)
            output = {"type": "function_call", "name": name, "call_id": f"call{len(instructions)}",
                      "arguments": json.dumps(args), "status": "completed"}
        else:
            return httpx2.Response(200, json={"status": "completed", "output": []})
        return httpx2.Response(200, json={"status": "completed", "output": [output]})

    with OpenAI(api_key="test", http_client=httpx2.Client(transport=httpx2.MockTransport(respond))) as client:
        with closing(StoryRun(live=True, client=client)) as run:
            result = advance(run, run.chapter())["investigation"]
            assert result["clarification"] == question and result["extraction_source"] == "live"
            assert result["agent_status"] == "completed"
            assert result["source"] == ("mixed" if stop_after_east else "live")
            assert result["calls"][-1]["source"] == ("deterministic" if stop_after_east else "live")
            assert result["calls"][-1]["result"]["comparison"]["optimized"]["ledger_rm"]["loss"] == 5174
            assert not run.chapter()["fixed_assignments"]
