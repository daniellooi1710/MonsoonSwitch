"""Reproducible handoff checks with synthetic dispatch data and a mocked API."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx2
import pytest
from openai import OpenAI

from agent import ExtractionError, ReportContext, interpret_message, manual_draft
from workflow import ApprovalPlan, Assignment, IncidentWorkflow, StaleSnapshotError, WorkflowError, demo_scenario
from workflow.demo import SAMPLE_CLOSURE_REPORT as REPORT, sample_closure_draft


def _context(hour: int = 1, minute: int = 0, **kwargs) -> ReportContext:
    return ReportContext(
        hub_ids=demo_scenario().hub_ids,
        reported_at=datetime(2026, 12, 5, hour, minute, tzinfo=timezone.utc),
        **kwargs,
    )


def _parsed(text, context, extraction, *, status=200):
    def respond(request):
        request_body = json.loads(request.content)
        payload = json.loads(request_body["input"])
        assert payload["hub_ids"] == list(context.hub_ids)
        assert payload["reported_at"].endswith("+08:00")
        assert payload["report"] == text
        assert request_body["store"] is False
        assert request_body["text"]["format"]["strict"] is True
        if status != 200:
            return httpx2.Response(status, json={"error": {"message": "synthetic API failure"}})
        return httpx2.Response(200, json={
            "status": "completed",
            "output": [{
                "type": "message", "id": "msg_test", "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": json.dumps(extraction), "annotations": []}],
            }],
        })

    with OpenAI(api_key="mock", max_retries=0,
                http_client=httpx2.Client(transport=httpx2.MockTransport(respond))) as client:
        return interpret_message(text, context, client=client)


def _closure_extraction(**overrides):
    return {
        "hub_id": "Hub A", "event_type": "restriction", "access_direction": "inbound",
        "effective_time": {"kind": "now", "minutes": None, "day_offset": None},
        "reopening_estimate": {"kind": "noon", "minutes": None, "day_offset": None},
        "reopening_certainty": "tentative", "cause": None, "evidence": REPORT, "questions": [],
        **overrides,
    }


def _manual_event(text=REPORT, *, event_type="restriction", minute=540, hub="Hub A"):
    draft = manual_draft(text)
    draft.hub_id = hub
    draft.event_type = event_type
    draft.access_direction = "inbound"
    draft.effective_minute = minute
    return draft


def _plan(snapshot, *pairs):
    trips = {(trip.order_id, trip.trip_id): trip for trip in snapshot.trips}
    return ApprovalPlan(snapshot_version=snapshot.version, assignments=tuple(
        Assignment(order_id=order_id, trip_id=trip_id, arrival_minute=trips[order_id, trip_id].arrival_minute)
        for order_id, trip_id in pairs
    ))


@pytest.fixture
def workflow():
    store = IncidentWorkflow(demo_scenario())
    try:
        yield store
    finally:
        store.close()


def test_demo_sequence(workflow):
    normal = workflow.current_snapshot()
    assert len(normal.trips) == 8
    draft = _parsed(REPORT, _context(), _closure_extraction())
    assert (draft.hub_id, draft.event_type, draft.access_direction) == ("Hub A", "restriction", "inbound")
    assert (draft.effective_minute, draft.reopening_estimate_minute) == (540, 720)
    assert draft.reopening_certainty == "tentative" and draft.cause is None and draft.evidence == REPORT
    assert draft == sample_closure_draft()
    assert workflow.current_snapshot() == normal

    closure = workflow.confirm_event(draft, expected_version=normal.version)
    assert closure.version == normal.version + 1
    assert (closure.access_state["Hub A"].inbound, closure.access_state["Hub A"].outbound) == (False, True)
    assert closure.affected_order_ids == ("U", "F", "L")
    assert len(closure.trips) == 4 and all(trip.hub_id != "Hub A" for trip in closure.trips)
    assert closure.confirmed_events[-1].draft.reopening_estimate_minute == 720
    assert closure.residual_resources == normal.residual_resources
    assert closure.residual_resources["stock:Hub B:produce"] == 7
    assert all(closure.residual_resources[key] == 0 for key in ("truck:fixed", "driver:fixed", "loading:Hub B:fixed"))
    with pytest.raises(StaleSnapshotError):
        workflow.approve_plan(_plan(normal, ("U", "A-U")), normal.version)

    approved = workflow.approve_plan(_plan(closure, ("U", "D-U"), ("F", "B-SHARED")), closure.version)
    assert [order.order_id for order in approved.open_orders] == ["L"]
    assert [(trip.order_id, trip.trip_id) for trip in approved.trips] == [("L", "D-L")]
    assert approved.residual_resources["stock:Hub B:produce"] == 5
    for key in ("trip:B-SHARED", "truck:B-SHARED", "driver:B-SHARED", "loading:Hub B:560"):
        assert approved.residual_resources[key] == 0

    report = "Akses yang terjejas di Hub A sudah pulih."
    reopen = _parsed(report, _context(4, 15, restricted_directions={"Hub A": "inbound"}), _closure_extraction(
        event_type="reopening", access_direction="affected", reopening_estimate=None,
        reopening_certainty=None, evidence=report,
    ))
    assert reopen.effective_minute == 735 and reopen.access_direction == "inbound"
    assert workflow.current_snapshot() == approved
    restored = workflow.confirm_event(reopen)
    assert restored.access_state["Hub A"].inbound
    assert restored.current_minute == 735 and restored.affected_order_ids == ("U", "F", "L")
    assert [(trip.order_id, trip.trip_id) for trip in restored.trips] == [("L", "A-L-LATE")]
    assert restored.fixed_approvals == approved.fixed_approvals
    assert restored.residual_resources == approved.residual_resources
    assert restored.open_orders[0].sla_minute == 670
    with pytest.raises(StaleSnapshotError):
        workflow.approve_plan(_plan(approved, ("L", "D-L")), approved.version)

    replan = _plan(restored, ("L", "A-L-LATE"))
    replan = ApprovalPlan(snapshot_version=restored.version, assignments=(*restored.fixed_approvals, *replan.assignments))
    final = workflow.approve_plan(replan, restored.version)
    assert not final.open_orders and final.fixed_approvals[:2] == approved.fixed_approvals
    assert final.fixed_approvals[-1].arrival_minute == 795
    assert final.residual_resources["stock:Hub B:produce"] == 5


def test_manual_confirmation_and_effective_time(workflow):
    normal = workflow.current_snapshot()
    with pytest.raises(WorkflowError, match="known hub"):
        workflow.confirm_event(manual_draft(REPORT))
    assert workflow.current_snapshot() == normal
    draft = _manual_event("Entry to Hub A closes at 09:20.", minute=560)
    scheduled = workflow.confirm_event(draft)
    assert scheduled.access_state["Hub A"].inbound
    assert {(trip.order_id, trip.trip_id) for trip in scheduled.trips if trip.hub_id == "Hub A"} == {("U", "A-U")}
    forecast = _manual_event("Hub A may reopen at noon.", event_type="reopening", minute=720)
    forecast.reopening_certainty = "tentative"
    with pytest.raises(WorkflowError, match="Confirm restored access"):
        workflow.confirm_event(forecast)
    assert workflow.current_snapshot() == scheduled
    reset = workflow.reset_scenario()
    assert reset.version > scheduled.version and reset.trips == normal.trips and not reset.confirmed_events
    with pytest.raises(StaleSnapshotError):
        workflow.approve_plan(_plan(normal, ("U", "A-U")), normal.version)


def test_restriction_flags_invalid_approval_until_replacement_is_approved(workflow):
    normal = workflow.current_snapshot()
    approved = workflow.approve_plan(_plan(normal, ("U", "A-U"), ("F", "B-SHARED")), normal.version)
    closed = workflow.confirm_event(_manual_event())
    assert [assignment.order_id for assignment in closed.fixed_approvals] == ["F"]
    assert closed.residual_resources["trip:A-U"] == 1
    assert closed.residual_resources["stock:Hub A:produce"] == 12
    assert [(flag.order_id, flag.trip_id, flag.reason_code) for flag in closed.review_required] == [
        ("U", "A-U", "ACCESS_RESTRICTED")
    ]
    assert closed.residual_resources["trip:B-SHARED"] == approved.residual_resources["trip:B-SHARED"] == 0
    reopened = workflow.confirm_event(_manual_event("Inbound access is restored.", event_type="reopening", minute=545))
    assert reopened.review_required == closed.review_required
    assert len(reopened.fixed_approvals) == 1
    replaced = workflow.approve_plan(_plan(reopened, ("U", "D-U")), reopened.version)
    assert not replaced.review_required
    assert {assignment.trip_id for assignment in replaced.fixed_approvals} == {"B-SHARED", "D-U"}


def test_conflicting_approval_leaves_snapshot_unchanged(workflow):
    closed = workflow.confirm_event(_manual_event())
    conflicting = _plan(closed, ("U", "B-SHARED"), ("F", "B-SHARED"))
    with pytest.raises(WorkflowError, match="exceeds resources"):
        workflow.approve_plan(conflicting, closed.version)
    assert workflow.current_snapshot() == closed


def test_sqlite_persistence_and_concurrent_version_check(tmp_path):
    path = tmp_path / "dispatch.sqlite3"
    first = IncidentWorkflow(demo_scenario(), path)
    second = IncidentWorkflow(demo_scenario(), path)
    try:
        closed = first.confirm_event(_manual_event())
        plan = _plan(closed, ("U", "D-U"))

        def approve(store):
            try:
                return store.approve_plan(plan, closed.version).version
            except StaleSnapshotError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            assert set(pool.map(approve, (first, second))) == {closed.version + 1, None}
        saved = second.current_snapshot()
    finally:
        first.close()
        second.close()
    restarted = IncidentWorkflow(demo_scenario(), path)
    try:
        assert restarted.current_snapshot() == saved
        assert saved.confirmed_events[-1].draft.evidence == REPORT
        assert saved.fixed_approvals[0].reservations["trip:D-U"] == 1
    finally:
        restarted.close()


def test_ambiguous_fields_and_relative_time():
    text = "Inbound access restored in 15 minutes."
    extraction = _closure_extraction(
        hub_id=None, event_type="reopening", evidence=text, reopening_estimate=None, reopening_certainty=None,
        effective_time={"kind": "offset", "minutes": 15, "day_offset": None},
    )
    draft = _parsed(text, _context(), extraction)
    assert draft.hub_id is None and draft.effective_minute == 555
    assert "Which known hub is affected?" in draft.questions
    next_day = _parsed(text, _context(15, 55), extraction)
    assert next_day.effective_minute is None
    assert "What is the effective time on the planning day?" in next_day.questions


def test_extraction_failures_surface_for_manual_entry():
    with pytest.raises(ExtractionError, match="unavailable"):
        _parsed(REPORT, _context(), None, status=503)
    with pytest.raises(ExtractionError, match="failed validation"):
        _parsed(REPORT, _context(), _closure_extraction(access_direction="left"))
    with pytest.raises(ExtractionError, match="preserve the report evidence"):
        _parsed(REPORT, _context(), _closure_extraction(evidence="Traffic is blocked."))
    assert manual_draft(REPORT, _context()).evidence == REPORT


def test_named_gate_in_a_report_keeps_its_scope():
    report = "Lori tak boleh masuk pintu timur Hub A."
    context = _context(gates_by_hub={"Hub A": ("A-east",)})
    extracted = _closure_extraction(evidence=report, gate_id="A-east")
    draft = _parsed(report, context, extracted)
    assert draft.gate_id == "A-east" and not draft.questions
    unknown = _parsed(report, context, {**extracted, "gate_id": "pintu utara"})
    assert unknown.gate_id == "pintu utara" and any("known gate" in question for question in unknown.questions)


def test_explicit_english_reopening_and_forecast_are_distinct(workflow):
    closed = workflow.confirm_event(sample_closure_draft())
    report = "Inbound access to Hub A has been restored."
    reopening = _closure_extraction(event_type="reopening", reopening_estimate=None, reopening_certainty=None, evidence=report)
    draft = _parsed(report, _context(4, 15), reopening)
    assert draft.event_type == "reopening" and draft.effective_minute == 735 and draft.questions == []

    forecast = "Inbound access to Hub A may reopen at noon."
    estimate = _parsed(forecast, _context(), _closure_extraction(event_type="reopening", evidence=forecast))
    assert estimate.event_type is None and estimate.reopening_estimate_minute == 720 and estimate.questions
    with pytest.raises(WorkflowError, match="Confirm the event type"):
        workflow.confirm_event(estimate)
    assert workflow.current_snapshot() == closed


def test_existing_sqlite_fixture_loads_with_new_optional_cost_data(tmp_path):
    path = tmp_path / "existing.sqlite3"
    store = IncidentWorkflow(demo_scenario(), path)
    saved = store.confirm_event(sample_closure_draft())
    store.close()
    connection = sqlite3.connect(path)
    try:
        payload = json.loads(connection.execute("SELECT payload FROM scenario").fetchone()[0])
        for order in payload["orders"]:
            del order["mandatory"], order["unassigned_cost_rm"]
        for trip in payload["trip_options"]:
            del trip["cost_rm"]
        connection.execute("UPDATE scenario SET payload = ?", (json.dumps(payload),))
        connection.commit()
    finally:
        connection.close()
    reopened = IncidentWorkflow(demo_scenario(), path)
    try:
        assert reopened.current_snapshot() == saved
    finally:
        reopened.close()
