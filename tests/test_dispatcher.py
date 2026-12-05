from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from workflow import StaleSnapshotError, WorkflowError


def app():
    ui = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py", default_timeout=90)
    ui.session_state["mode"] = "Manual workspace"
    return ui.run()


def widget(items, label):
    return next(item for item in items if item.label == label)


def click(ui, label):
    widget(ui.button, label).click().run()
    assert not ui.exception and not ui.error


def test_manual_board_and_approval_follow_the_same_checked_recommendation(monkeypatch):
    from workflow.shared import _data_plan, _workflow_plan

    ui = app()
    run = ui.session_state.runs["dispatch_day"]
    assert run.history[-1].plans.recommended_plan_id == run.history[-1].plans.optimized.plan_id

    def feasible_incumbent(snapshot, policy):
        # A feasible CP-SAT incumbent can leave this optional grocer unassigned.
        source = snapshot.planning_source
        greedy = run.store.greedy_plan(snapshot, policy)
        trips = {a.order_id: a.trip_id for a in greedy.assignments
                 if a.order_id != "G1" or a.order_id in source["fixed_assignments"]}
        return _workflow_plan(source, snapshot, _data_plan(source, trips), "cp_sat")

    monkeypatch.setattr(run.store, "optimize_plan", feasible_incumbent)
    run.record("Checked incumbent")
    ui.run()
    review = run.history[-1]
    assert review.plans.recommended_plan_id == review.recommendation.plan_id == review.plans.greedy.plan_id
    assert widget(ui.metric, "Projected plan loss").value == f"RM{review.plans.greedy.totals.total_cost_rm}"
    assert any("BT1" in row for row in ui.table[0].value["Checked plan"])
    section(ui, "Dispatch board")
    click(ui, "Approve Greedy plan")
    assert any(a.order_id == "G1" for a in run.store.current_snapshot().fixed_approvals)


def section(ui, label):
    ui.radio(key="workspace").set_value(label).run()


@pytest.mark.parametrize(("dataset", "guaranteed", "example", "losses", "orders"), [
    ("micro", False, "Flood closes Depot A at 08:20", ("RM75", "RM53"), ("F", "U")),
    ("micro", True, "Flood closes Depot A at 08:20", ("RM375", "RM53"), ("F", "U")),
    ("smoke", False, "O05 requests delivery from 11:00", ("RM448", "RM415"), ("O04", "O05")),
    ("smoke", True, "O05 requests delivery from 11:00", ("RM748", "RM415"), ("O04", "O05")),
    ("main", False, "Flood closes Depot A at 08:20", ("RM5,191", "RM5,174"), ("O30", "O31")),
    ("main", False, "Flood closes the west gate at Depot B at 08:20", ("RM2,654", "RM2,319"),
     ("O00", "O01", "O02", "O28", "O30", "O31")),
])
def test_compare_planners_on_same_snapshot(dataset, guaranteed, example, losses, orders):
    ui = app()
    ui.selectbox(key="dataset").select(dataset).run()
    assert any("same assignments" in caption.value for caption in ui.caption)
    standard = ui.session_state.runs[dataset]
    standard_opening = standard.store.current_snapshot()
    if guaranteed:
        widget(ui.checkbox, "Guaranteed delivery slot").check().run()
    run = ui.session_state.runs[f"{dataset}-guaranteed"] if guaranteed else standard
    opening = run.store.current_snapshot()
    click(ui, f"Preview comparison · {example}")
    assert run.store.current_snapshot() == opening
    assert tuple(m.value for m in ui.metric) == losses
    compared = ui.table[0].value.set_index("Order")
    assert set(compared.index) == set(orders)
    click(ui, "Confirm change")
    assert ui.table[0].value.set_index("Order").equals(compared)
    click(ui, "Approve CP-SAT plan")
    assert widget(ui.button, "Approve CP-SAT plan").disabled
    assert tuple(m.value for m in ui.metric) == losses
    gap = int(losses[0][2:].replace(",", "")) - int(losses[1][2:].replace(",", ""))
    assert any(f"CP-SAT projects RM{gap:,} less loss" in item.value for item in ui.markdown)
    assert ui.table[0].value.set_index("Order").equals(compared)
    section(ui, "Dispatch board")
    for strategy in ("Greedy", "CP-SAT"):
        widget(ui.radio, "Inspect plan").set_value(strategy).run()
        board = ui.dataframe[0].value.set_index("Order / booking")
        for order in orders:
            trip = compared.loc[order, f"{strategy} trip"]
            if trip == "Unassigned":
                assert board.loc[order, "Status"] == "Unassigned"
            else:
                assert board.loc[order, "Truck"] == run.source["trips"][trip]["truck"]
                assert board.loc[order, "Depot"] == run.source["trips"][trip]["hub"]
                assert board.loc[order, "Status"] == ("Approved" if strategy == "CP-SAT" else "Proposed")
    section(ui, "Finance")
    for strategy, loss in zip(("Greedy", "CP-SAT"), losses):
        widget(ui.radio, "Inspect plan").set_value(strategy).run()
        amounts = ui.dataframe[0].value["loss"].str.replace(r"RM|,", "", regex=True).astype(int)
        assert f"RM{amounts.sum():,}" == loss
    if guaranteed:
        assert gap > 200
        widget(ui.checkbox, "Guaranteed delivery slot").uncheck().run()
        assert standard.store.current_snapshot() == standard_opening
        assert any(button.label.startswith("Preview comparison") for button in ui.button)


def test_checked_micro_rehearsal_and_playback():
    ui = app()
    ui.selectbox(key="dataset").select("micro").run()
    run = ui.session_state.runs["micro"]
    opening = run.store.current_snapshot()
    section(ui, "Change inputs")
    click(ui, "Preview change")
    assert run.store.current_snapshot() == opening
    assert [m.value for m in ui.metric] == ["RM75", "RM53"]
    assert not any("Approve" in b.label for b in ui.button)
    click(ui, "Discard preview")
    click(ui, "Preview change")
    click(ui, "Confirm change")
    assert run.history[-1].snapshot.current_minute == 500
    click(ui, "Approve CP-SAT plan")
    approved = run.store.current_snapshot()
    assert {a.order_id: a.trip_id for a in approved.fixed_approvals} == {"U": "D-U", "F": "B-F"}
    widget(ui.selectbox, "Rehearsal report").select_index(2).run()
    assert widget(ui.button, "Preview change").disabled
    widget(ui.checkbox, "I verified that access has been restored").check().run()
    click(ui, "Preview change")
    assert run.store.current_snapshot() == approved
    click(ui, "Confirm change")
    assert ui.metric[1].value == "RM44"
    assert any("RM6" in c.value for c in ui.caption)
    click(ui, "Approve CP-SAT plan")
    final = run.store.current_snapshot()
    assert final.current_minute == 635
    assert {n.order_id for n in run.history[-1].notices} == {"L"}

    widget(ui.selectbox, "Seek to checkpoint").select_index(2).run()
    assert [m.value for m in ui.metric] == ["RM75", "RM53"]
    widget(ui.selectbox, "Seek to checkpoint").select_index(1).run()
    assert widget(ui.button, "Approve CP-SAT plan").disabled
    assert ui.metric[1].value == "RM53"
    click(ui, "Next event")
    widget(ui.selectbox, "Playback speed").select(4).run()
    click(ui, "Play")
    click(ui, "Pause")
    click(ui, "Return to live")
    assert run.store.current_snapshot() == final
    click(ui, "Reset this scenario")
    assert ui.session_state.runs["micro"].store.current_snapshot().fixed_approvals == ()


def test_flood_walkthrough_from_first_report_to_realised_outcomes():
    ui = app()
    run = ui.session_state.runs["dispatch_day"]
    assert ui.radio(key="workspace").value == "Flood response"
    assert run.history[-1].snapshot.current_minute == 500
    assert any("Floodwater" in item.value for item in ui.info)
    assert {"Fleet schedule", "Customer deliveries", "Depot capacity", "Recent activity"} <= {
        item.value for item in ui.subheader
    }
    assert widget(ui.metric, "Orders delivered").value == "0 / 3"
    click(ui, "Preview flood impact")
    impact = ui.table[0].value.set_index("Delivery")
    assert impact.loc["Restaurant · MEAL", "If confirmed"] == "No trip assigned"
    assert impact.loc["Restaurant · MEAL", "Current plan"] != "No trip assigned"
    click(ui, "Discard preview")
    assert run.store.current_snapshot().bay_open["A2"]
    click(ui, "Explore dispatcher changes")
    assert widget(ui.selectbox, "Change type").value == "Customer window"
    section(ui, "Flood response")
    click(ui, "Preview flood impact")
    click(ui, "Confirm change")
    assert not run.store.current_snapshot().bay_open["A2"]

    for _ in range(35):
        actions = {b.label for b in ui.button}
        if "Preview reported change" in actions:
            click(ui, "Preview reported change")
            click(ui, "Confirm change")
        elif "Approve recovery plan" in actions:
            click(ui, "Approve recovery plan")
            if run.history[-1].snapshot.current_minute == 518:
                assert widget(ui.metric, "Earned so far").value == "RM0"
                assert ui.table[0].value.set_index("Delivery").loc["Supermarket · SUP", "Current status"] == "Approved"
        else:
            forward = next((a for a in actions if a.startswith("Continue to ")), None)
            if forward is None:
                break
            click(ui, forward)
    assert run.history[-1].snapshot.current_minute == 700
    assert widget(ui.metric, "Earned so far").value == "RM1,032"
    assert widget(ui.metric, "Contribution so far").value == "RM254"
    assert widget(ui.metric, "Orders delivered").value == "3 / 4"
    assert ui.table[0].value.set_index("Delivery").loc["Restaurant · MEAL", "Current status"] == "Cancelled"


@pytest.mark.parametrize(("name", "count", "loss"), [("smoke", 10, "RM381"), ("main", 36, "RM1,398")])
def test_shared_datasets_and_drill_down(name, count, loss):
    ui = app()
    ui.selectbox(key="dataset").select(name).run()
    assert not ui.exception and not ui.error
    assert ui.metric[1].value == loss
    assert len(ui.dataframe[0].value) == count
    section(ui, "Orders")
    widget(ui.text_input, "Find order or customer").set_value("C00").run()
    assert widget(ui.selectbox, "Inspect order").options[0] == "O00"
    section(ui, "Depots")
    widget(ui.selectbox, "Depot").select("B").run()
    assert any("Status" in t.value for t in ui.dataframe)
    section(ui, "Finance")
    assert "fulfilled_revenue" in ui.dataframe[0].value
    assert ui.dataframe[-1].value.iloc[0]["Committed cost"] == "RM29"
    assert not ui.exception


def test_edits_and_approval_guards(monkeypatch):
    ui = app()
    ui.selectbox(key="dataset").select("micro").run()
    run = ui.session_state.runs["micro"]
    section(ui, "Change inputs")
    for label in ("Customer window", "Vehicle delay", "Stock receipt"):
        widget(ui.selectbox, "Change type").select(label).run()
        if label == "Customer window":
            widget(ui.number_input, "Receiving window ends").set_value(680).run()
        elif label == "Vehicle delay":
            widget(ui.number_input, "Available again at minute").set_value(690).run()
        click(ui, "Preview change")
        click(ui, "Confirm change")
    assert len(run.history[-1].snapshot.confirmed_changes) == 3
    review = run.history[-1]
    run.store.request_replan(expected_version=review.snapshot.version)
    with pytest.raises(StaleSnapshotError):
        run.approve(review, review.plans.optimized)
    ui.run()
    assert widget(ui.button, "Approve CP-SAT plan").disabled

    def fail(*args):
        raise WorkflowError("Checker rejected candidate")

    monkeypatch.setattr(run.store, "greedy_plan", fail)
    widget(ui.button, "Refresh comparison").click().run()
    assert any("Checker rejected" in e.value for e in ui.error)
    assert widget(ui.button, "Approve CP-SAT plan").disabled


def test_loading_rate_preview_shows_retimed_trip_before_confirmation():
    ui = app()
    ui.selectbox(key="dataset").select("dispatch_day").run()
    store = ui.session_state.runs["dispatch_day"].store
    opening = store.current_snapshot()
    section(ui, "Change inputs")
    widget(ui.selectbox, "Change type").select("Loading rate").run()
    widget(ui.selectbox, "Loading bay").select("B1").run()
    widget(ui.number_input, "Cartons per minute").set_value(2).run()
    click(ui, "Preview change")

    assert ui.dataframe, "A same-price trip with new times must appear in the preview"
    row = ui.dataframe[0].value.set_index("Order").loc["G1"]
    assert row["Before"] == row["After"] == "G1-B1-BT1-540"
    assert row["Loss before"] == row["Loss after"] == "RM32"
    assert row["Departure"] == "09:06 → 09:08"
    assert row["Service"] == "09:16 → 09:18"
    assert row["Return"] == "09:30 → 09:32"
    assert store.current_snapshot() == opening
    click(ui, "Confirm change")
    section(ui, "Dispatch board")
    confirmed = ui.dataframe[0].value.set_index("Order / booking").loc["G1"]
    assert list(confirmed[["Departure", "Service", "Return"]]) == ["09:08", "09:18", "09:32"]


def test_board_flags_a_delivered_orders_truck_until_its_return():
    ui = app()
    section(ui, "Dispatch board")
    click(ui, "Approve CP-SAT plan")
    trip = ui.session_state.runs["dispatch_day"].store.current_snapshot().order_states["SUP"]["trip"]
    widget(ui.number_input, "Minute of day").set_value(trip["service_end"] + 1).run()
    click(ui, "Advance clock")
    section(ui, "Change inputs")
    widget(ui.selectbox, "Change type").select("Vehicle delay").run()
    widget(ui.selectbox, "Truck").select(trip["truck"]).run()
    widget(ui.number_input, "Available again at minute").set_value(600).run()
    widget(ui.button, "Preview change").click().run()
    assert not ui.exception
    assert any("Dispatcher review required for SUP" in e.value for e in ui.error)
    widget(ui.button, "Confirm change").click().run()
    assert not ui.exception
    section(ui, "Dispatch board")
    assert widget(ui.button, "Approve CP-SAT plan").disabled
    board = ui.dataframe[0].value.set_index("Order / booking")
    assert board.loc["SUP", "Status"] == "Delivered"
    assert board.loc["SUP", "Trip alert"] == f"truck {trip['truck']} unavailable until 600."
    widget(ui.number_input, "Minute of day").set_value(trip["end"]).run()
    click(ui, "Advance clock")
    assert "Trip alert" not in ui.dataframe[0].value


def test_dispatch_day_dashboard_rehearsal_through_close():
    ui = app()
    section(ui, "Dispatch board")

    def advance(minute):
        widget(ui.number_input, "Minute of day").set_value(minute).run()
        click(ui, "Advance clock")

    def report(event_id, *, discard_first=False):
        section(ui, "Change inputs")
        widget(ui.selectbox, "Change type").select("Reported change").run()
        widget(ui.selectbox, "Rehearsal report").select(event_id).run()
        click(ui, "Preview change")
        assert not any(b.label == "Approve CP-SAT plan" for b in ui.button)
        if discard_first:
            click(ui, "Discard preview")
            click(ui, "Preview change")
        click(ui, "Confirm change")
        section(ui, "Dispatch board")

    assert ui.metric[1].value == "RM100"
    board = ui.dataframe[0].value
    assert set(board["Order / booking"]) == {"SUP", "MEAL", "G1"}
    assert ui.dataframe[1].value.iloc[0]["Order / booking"] == "LOCK"
    report("close-a2")
    assert ui.metric[1].value == "RM176"
    advance(515)
    report("withdraw-milk")
    advance(518)
    assert ui.metric[1].value == "RM192"
    click(ui, "Approve CP-SAT plan")
    advance(527)
    section(ui, "Finance")
    assert widget(ui.metric, "Earned revenue").value == "RM0"
    assert widget(ui.metric, "Trip charges").value == "RM36"
    advance(551)
    assert widget(ui.metric, "Earned revenue").value == "RM600"
    assert ui.dataframe[0].value.set_index("Order").loc["MEAL", "foregone margin"] == "RM108"
    store = ui.session_state.runs["dispatch_day"].store
    live = store.current_snapshot()
    widget(ui.number_input, "Minute of day").set_value(518).run()
    click(ui, "View recorded minute")
    for minute in (520, 527, 535, 539, 543):
        click(ui, "Next event")
        assert ui.session_state.day_history_minute == minute
        assert widget(ui.button, "Approve CP-SAT plan").disabled
    assert widget(ui.metric, "Earned revenue").value == "RM600"
    click(ui, "Return to live")
    assert store.current_snapshot() == live
    advance(565)
    report("grocer-consent", discard_first=True)
    advance(600)
    report("receive-milk")
    advance(606)
    assert ui.metric[1].value == "RM214"
    click(ui, "Approve CP-SAT plan")
    advance(620)
    report("restore-a2")
    section(ui, "Dispatch board")
    board = ui.dataframe[0].value.set_index("Order / booking")
    assert list(board.loc["G1", ["Status", "Truck", "Service"]]) == ["Dispatched", "BT1", "10:26"]
    assert list(board.loc["G2", ["Status", "Truck", "Service"]]) == ["Approved", "BT1", "11:05"]
    widget(ui.number_input, "Minute of day").set_value(565).run()
    click(ui, "View recorded minute")
    assert widget(ui.button, "Approve CP-SAT plan").disabled
    assert "G2" not in set(ui.dataframe[0].value["Order / booking"])
    section(ui, "Depots")
    widget(ui.selectbox, "Depot").select("B").run()
    assert ui.dataframe[0].value.set_index("SKU").loc["MILK", "Available now"] == 0
    click(ui, "Return to live")
    advance(700)
    section(ui, "Orders")
    widget(ui.text_input, "Find order or customer").set_value("grocer").run()
    assert set(widget(ui.selectbox, "Inspect order").options) == {"G1", "G2"}
    section(ui, "Finance")
    assert widget(ui.metric, "Earned revenue").value == "RM1,032"
    assert widget(ui.metric, "Order contribution").value == "RM254"
    assert widget(ui.metric, "Trip charges").value == "RM100"
    rows = ui.dataframe[0].value.set_index("Order")
    assert list(rows.loc[["SUP", "MEAL", "G1", "G2"], "order contribution"]) == ["RM180", "RM0", "RM58", "RM16"]
    assert rows.loc["G1", "actual fee"] == "RM6"
    assert ui.dataframe[-1].value.iloc[0]["Committed cost"] == "RM18"
    assert widget(ui.button, "Approve CP-SAT plan").disabled
