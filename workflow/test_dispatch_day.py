"""Play the production fixture through the public dispatch workflow, planners and checker."""

from contextlib import closing

import pytest

from data import eligible_candidates
from workflow import DayEvent, SharedDispatch, StaleSnapshotError, WorkflowError
from workflow import day_store


def event(event_id, minute, kind, *, confirmed=True, effective=None, **payload):
    return DayEvent(event_id=event_id, reported_minute=minute, effective_minute=minute if effective is None else effective,
                    confirmed=confirmed, change={"kind": kind, **payload})


def consent():
    return event("grocer-consent", 565, "customer_consent", order_id="G1", receiving_start_minute=550,
                 receiving_end_minute=640, late_allowed=True)


def receipt():
    return event("receive-milk", 600, "receipt", receipt_id="B-MILK-01", hub="B", sku="MILK", quantity=12, arrival_minute=600)


@pytest.fixture
def open_day():
    return lambda path=":memory:": SharedDispatch("dispatch_day", path)


def accept_report(day, event_id):
    view = day.current_snapshot()
    return day.confirm_change(day.pending_reports(view)[event_id], expected_version=view.version, snapshot=view)


def compare(day, expected, snapshot=None):
    pair = day.compare_plans(snapshot)
    assert not pair.errors, pair.errors
    for plan in (pair.greedy, pair.optimized):
        assert {item.order_id for item in plan.assignments} == set(expected)
    return pair.optimized


def confirm(day, e):
    return day.confirm_change(e, expected_version=day.current_snapshot().version)


def approve(day, ids):
    plan = compare(day, ids)
    return day.approve_plan(plan, plan.snapshot_version)


def drive(day, minute, by_event):
    if by_event:
        while day.current_snapshot().current_minute < minute:
            # Seekable clock can pause at an arbitrary minute between known events.
            nxt = day.next_event_minute()
            if nxt is None or nxt > minute:
                break
            day.next_event()
    return day.advance_to(minute)


def first_half(day, by_event=False):
    assert day.current_snapshot().commitments["LOCK"]["status"] == "dispatched"
    compare(day, {"SUP", "MEAL", "G1"})
    drive(day, 500, by_event)
    accept_report(day, "close-a2")
    compare(day, {"SUP", "G1"})
    drive(day, 515, by_event)
    accept_report(day, "withdraw-milk")
    drive(day, 518, by_event)
    approved = approve(day, {"SUP"})
    assert approved.realised_rm["earned_revenue"] == 0
    assert approved.order_states["G1"]["projected_rm"]["lost_margin"] == 48
    return approved


def test_day_replay_ledger_and_reopen(open_day, tmp_path):
    outputs = []
    for by_event in (False, True):
        path = tmp_path / f"day-{by_event}.sqlite"
        with closing(open_day(path)) as day:
            first_half(day, by_event)
            assert drive(day, 539, by_event).realised_rm["earned_revenue"] == 0
            assert drive(day, 543, by_event).realised_rm["earned_revenue"] == 600
            assert drive(day, 551, by_event).order_states["MEAL"]["realised_rm"]["actual_fee"] == 0
            before = drive(day, 565, by_event)
            assert day.preview_change(consent()).order_states["G1"]["terms"]["window"] == [550, 640]
            assert day.current_snapshot() == before
            revised = confirm(day, consent())
            assert revised.order_states["G1"]["terms"]["sla"] == 580
            assert revised.inventory["B"]["MILK"]["on_hand"] == 0
            assert day.confirm_change(consent(), expected_version=before.version) == revised
            compare(day, {"SUP"})
        with closing(open_day(path)) as day:
            assert day.current_snapshot() == revised
            drive(day, 600, by_event)
            confirm(day, receipt())
            drive(day, 606, by_event)
            approve(day, {"SUP", "G1", "G2"})
            drive(day, 620, by_event)
            during = accept_report(day, "restore-a2")
            assert [during.order_states[k]["status"] for k in ("G1", "G2")] == ["dispatched", "approved"]
            old = day.seek(565)
            assert "G2" not in old.order_states and old.inventory["B"]["MILK"]["available"] == 0
            assert not any(e["event_id"] == "receive-milk" for e in old.event_log)
            assert day.current_snapshot() == during
            final = drive(day, 700, by_event)
            assert day.advance_to(700) == final
            assert final.realised_rm == dict(earned_revenue=1032, avoidable_cost=672, gross_margin=360,
                                              trip_charges=100, actual_fee=6, foregone_margin=108, order_contribution=254)
            assert final.committed_costs_rm == {"LOCK": 18}
            assert final.inventory["B"]["MILK"] == {"on_hand": 0, "reserved": 0, "available": 0}
            assert [final.order_states[k]["realised_rm"]["order_contribution"] for k in ("SUP", "MEAL", "G1", "G2")] == [180, 0, 58, 16]
            assert [final.order_states[k]["trip"]["arrive"] for k in ("SUP", "G1", "G2")] == [539, 626, 665]
            assert {r["order_id"] for r in day.history(customer="grocer")} == {"G1", "G2"}
            outputs.append((final.history, final.order_states, final.inventory, final.realised_rm,
                            [(r["version"], r["plan"]["plan_id"]) for r in day.approvals()]))
        with closing(open_day(path)) as day:
            assert day.current_snapshot() == final
            assert day.next_recorded_minute(519) == 520
            assert day.next_recorded_minute(700) is None
    assert outputs[0] == outputs[1]


def test_isolated_breach_delay_and_readonly_views(open_day):
    with closing(open_day()) as day:
        first_half(day)
        with closing(day.fork(500)) as alternative:
            closed = confirm(alternative, event("also-A1", 500, "bay_status", slot="A1", open=False))
            plan = compare(alternative, {"G1"})
            assert plan.totals.mandatory_misses == 1
            alternative.approve_plan(plan, closed.version)
            final = alternative.advance_to(700)
            assert final.order_states["SUP"]["realised_rm"]["actual_fee"] == 120
            assert final.order_states["SUP"]["realised_rm"]["foregone_margin"] == 216
            assert final.order_states["MEAL"]["realised_rm"]["actual_fee"] == 0
            assert sum(r["kind"] == "cancelled" for r in alternative.history(order_id="SUP")) == 1
        day.advance_to(565)
        confirm(day, consent())
        day.advance_to(600)
        confirm(day, receipt())
        day.advance_to(605)
        with closing(day.fork(605)) as alternative:
            confirm(alternative, event("delay", 605, "resource_delay", resource="truck",
                                       resource_id="BT1", available_minute=640))
            approved = approve(alternative, {"SUP", "G2"})
            assert approved.order_states["G2"]["trip"]["start"] == 650
            last = alternative.advance_to(700)
            assert last.order_states["G1"]["status"] == "deferred"
            assert last.order_states["G1"]["realised_rm"] == {}
        historical = day.seek(605)
        historical_plan = compare(day, {"SUP", "G1", "G2"}, historical)
        with pytest.raises(WorkflowError, match="live plan"):
            day.approve_plan(historical_plan, historical.version)
        delayed = event("delay", 605, "resource_delay", resource="driver", resource_id="BD1", available_minute=640)
        preview = day.preview_change(delayed, snapshot=historical)
        hypothetical = compare(day, {"SUP", "G2"}, preview)
        with pytest.raises(WorkflowError, match="live plan"):
            day.approve_plan(hypothetical, hypothetical.snapshot_version)
        live = compare(day, {"SUP", "G1", "G2"})
        day.advance_to(606)
        with pytest.raises(StaleSnapshotError):
            day.approve_plan(live, live.snapshot_version)
        with pytest.raises(StaleSnapshotError):
            day.confirm_change(delayed, expected_version=live.snapshot_version)

def test_edits_revalidate_reservations_and_preserve_dispatched_work(open_day):
    with closing(open_day()) as day:
        first_half(day)
        loaded = day.advance_to(520)
        assert loaded.order_states["SUP"]["status"] == "loading"
        original = loaded.order_states["SUP"]["trip"]
        slower = confirm(day, event("slow-while-loading", 521, "processing_rate", slot=original["slot"],
                                    cartons_per_minute=1))
        assert slower.order_states["SUP"]["trip"] == original
        compare(day, {"SUP"})
        changed = confirm(day, event("slower-lane", 529, "travel_time", hub="A", customer="supermarket", minutes=20))
        assert changed.order_states["SUP"]["trip"] == original
        assert any(row["kind"] == "in_transit_review" for row in day.history(order_id="SUP"))
        assert changed.inventory["A"]["RICE"] == {"on_hand": 20, "reserved": 0, "available": 20}
        compare(day, {"SUP"})
        assert day.advance_to(543).realised_rm["earned_revenue"] == 600
        with pytest.raises(WorkflowError, match="started or closed"):
            confirm(day, event("too-late", 543, "order_quantity", order_id="SUP", sku={"RICE": 2}))
        day.advance_to(565)
        confirm(day, consent())
        day.advance_to(600)
        confirm(day, receipt())
        day.advance_to(606)
        approve(day, {"SUP", "G1", "G2"})
        # Apply this report before G1's load starts at the exact event minute.
        delayed = confirm(day, event("BT1-early-report", 610, "resource_delay", resource="truck",
                                     resource_id="BT1", available_minute=640))
        assert delayed.order_states["G1"]["status"] == "deferred"
        assert delayed.order_states["G1"]["trip"] is None and delayed.order_states["G2"]["status"] == "approved"
        assert [r.order_id for r in delayed.review_required] == ["G1"]
        assert delayed.inventory["B"]["MILK"] == {"on_hand": 12, "reserved": 4, "available": 8}
        assert day.advance_to(700).realised_rm["earned_revenue"] == 744


def test_delay_on_return_leg_flags_the_trip_and_invalidates_its_next_load(open_day):
    with closing(open_day()) as day:
        first_half(day)
        day.advance_to(565)
        confirm(day, consent())
        day.advance_to(600)
        confirm(day, receipt())
        day.advance_to(606)
        approve(day, {"SUP", "G1", "G2"})
        before = day.advance_to(632)
        g1 = before.order_states["G1"]
        assert g1["status"] == "delivered" and g1["trip"]["end"] == 640
        assert before.order_states["G2"]["status"] == "approved"

        delay = event("bt1-return-delay", 632, "resource_delay", resource="truck",
                      resource_id="BT1", available_minute=670)
        changed = confirm(day, delay)
        assert changed.order_states["G1"]["trip"] == g1["trip"]
        assert changed.realised_rm == before.realised_rm
        assert changed.order_states["G1"].get("transit_exception") == "truck BT1 unavailable until 670."
        assert [r.order_id for r in changed.review_required] == ["G2"]
        confirm(day, delay)
        day.advance_to(640)
        compare(day, {"SUP", "G1"})
        confirm(day, event("lane-change-at-return", 640, "travel_time", hub="B", customer="grocer", minutes=20))
        alerts = [r for r in day.history(order_id="G1") if r["kind"] == "in_transit_review"]
        assert [(r["minute"], r["event_id"], r["trip_id"]) for r in alerts] == [
            (632, delay.event_id, g1["trip_id"]),
        ]
        assert day.seek(631).order_states["G1"].get("transit_exception") is None
        assert day.advance_to(700).order_states["G1"]["realised_rm"] == g1["realised_rm"]


def test_future_reports_tentative_capacity_and_candidate_refresh(open_day):
    with closing(open_day()) as day:
        closed = confirm(day, event("A1-planned", 490, "bay_status", slot="A1", open=False, effective=519))
        assert closed.bay_open["A1"] and not closed.event_log[-1]["applied"]
        assert all(t["slot"] != "A1" or t["start"] < 519 for t in eligible_candidates(closed.planning_source).values())
        day.advance_to(519)
        assert not day.current_snapshot().bay_open["A1"]
        tentative = confirm(day, event("tentative-repair", 519, "bay_status", slot="A1", open=True, confirmed=False))
        assert not tentative.bay_open["A1"]
        assert not accept_report(day, "close-a2").bay_open["A2"]
        assert not day.advance_to(560).bay_open["A2"]
    with closing(open_day()) as day:
        before = day.current_snapshot()
        edited = confirm(day, event("SUP-qty", 480, "order_quantity", order_id="SUP", sku={"RICE": 4}))
        assert edited.order_states["SUP"]["terms"]["finance"]["gross_revenue"] == 200
        def early_load(view):
            return next(t for t in view.planning_source["trips"].values()
                        if (t["order"], t["start"], t["slot"], t["truck"]) == ("SUP", 520, "A1", "AT1"))
        assert early_load(edited)["depart"] < early_load(before)["depart"]
        slower = confirm(day, event("slow-A1", 480, "processing_rate", slot="A1", cartons_per_minute=1))
        assert early_load(slower)["depart"] == 528
        with pytest.raises(WorkflowError, match="different command"):
            confirm(day, event("slow-A1", 480, "processing_rate", slot="A1", cartons_per_minute=2))
        assert day.current_snapshot() == slower
        invalid = event("bad-release", 485, "new_order", order_id="bad", order={"customer": "unknown"})
        with pytest.raises(WorkflowError, match="Invalid new order"):
            confirm(day, invalid)
        assert day.current_snapshot() == slower
        old = day.seek(480)
        with pytest.raises(WorkflowError, match="Return to the live"):
            day.confirm_change(consent(), expected_version=old.version, snapshot=old)


def test_failed_comparison_blocks_approval_and_receipt_without_consent(open_day, monkeypatch):
    with closing(open_day()) as day:
        first_half(day)
        day.advance_to(600)
        received = confirm(day, receipt())
        assert len(received.planning_source["replenishments"]) == 1
        valid = compare(day, {"SUP"})
        assert not received.order_states["G1"]["terms"]["late_allowed"]
        def no_incumbent(source, policy):
            raise RuntimeError("No incumbent")
        monkeypatch.setattr(day_store.solver, "optimise", no_incumbent)
        pair = day.compare_plans()
        assert pair.greedy and pair.optimized is None and pair.errors["optimized"] == "No incumbent"
        with pytest.raises(WorkflowError, match="successful live comparison"):
            day.approve_plan(valid, valid.snapshot_version)
        assert day.current_snapshot() == received
