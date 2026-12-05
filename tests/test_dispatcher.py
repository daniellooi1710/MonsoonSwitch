from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from workflow import StaleSnapshotError, WorkflowError


def app():
    return AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py", default_timeout=90).run()


def widget(items, label):
    return next(item for item in items if item.label == label)


def click(ui, label):
    widget(ui.button, label).click().run()
    assert not ui.exception and not ui.error


def section(ui, label):
    ui.radio(key="workspace").set_value(label).run()


def test_checked_micro_rehearsal_and_playback():
    ui = app()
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
