"""Exercise the same timer transition as the browser without sleeping or clicking to advance."""

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from dashboard import story
from workflow.story import StoryRun


def start(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(story, "monotonic", lambda: now[0])
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    ui = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py", default_timeout=90).run()
    assert not ui.exception
    return now, ui


def press(ui, label):
    next(button for button in ui.button if button.label == label).click().run()
    assert not ui.exception and not ui.error


def test_hands_free_story_through_close(monkeypatch):
    now, ui = start(monkeypatch)
    run = ui.session_state.story_run
    assert ui.radio(key="mode").value == "Story demo"
    assert isinstance(run, StoryRun)
    for index in range(run.chapter()["chapter_count"]):
        if index:
            now[0] += 30
            ui.run()
        assert not ui.exception and not ui.error
        assert ui.session_state.story_index == index
        chapter = run.chapter(index)
        assert [m["reported_minute"] for m in chapter["feed"]] == sorted(
            m["reported_minute"] for m in chapter["feed"] if m["reported_minute"] <= chapter["minute"])
        rows = ui.dataframe[0].value
        assert tuple(rows.iloc[0][["Scheduled", "Revenue", "Contribution", "Modelled loss"]]) == (
            36, "RM24,433", "RM12,222", "RM1,398")
        if index == 1:
            assert chapter["investigation"]["extraction_source"] == "deterministic"
            assert chapter["investigation"]["agent_status"] == "unavailable"
            assert rows.iloc[2]["Revenue"] == "RM16,025"
            assert rows.iloc[2]["Scheduled"] == 24
        if index == 2:
            assert chapter["minute"] == 502 and not chapter["fixed_assignments"]
            assert list(rows["Scheduled"]) == [36, 16, 16]
            assert list(rows["Contribution"])[1:] == ["RM4,900", "RM4,898"]
            assert list(rows["Modelled loss"])[1:] == ["RM5,191", "RM5,174"]
            assert list(rows["Revenue"])[1:] == ["RM10,571", "RM10,637"]
            table = ui.dataframe[-1].value.set_index("Order")
            chart = json.loads(ui.get("vega_lite_chart")[0].proto.spec)
            bars = chart["layer"][0]["data"]["values"]
            assert {b["Order"] for b in bars} == set(table.index[table.Trip != "Unassigned"]) | {"locked-B"}
            for bar in bars:
                if bar["Order"] != "locked-B":
                    row = table.loc[bar["Order"]]
                    assert (bar["Load"], bar["Return"], bar["Truck"]) == (row.Load, row.Return, row.Truck)
            assert table.loc["O31", "Load"] == "14:15"
            assert table.loc["O30", "Trip"] == "Unassigned"
            assert any("B0 is reserved by O30" in c.value for c in ui.caption)
        if chapter["chapter"] == "reopening_verified":
            assert chapter["minute"] == 735 and len(chapter["previously_approved"]) == 16
    last = run.chapter()
    assert last["minute"] == 940 and len(last["actuals"]["orders"]) == 36
    assert last["actuals"]["counts"] == {"on_time": 23, "deferred": 9, "cancelled": 4}
    assert last["finance"]["earned_so_far"] == {"revenue_rm": 15765, "contribution_rm": 7672, "loss_rm": 2512}
    assert last["finance"]["committed_rm"] == 29
    assert ui.dataframe[1].value.Contribution.sum() == 7672
    assert {n["audience"] for b in last["draft_batches"] for n in b["notices"]} == {"driver", "customer"}
    assert not ui.session_state.story_playing
    press(ui, "Replay Story")
    for _ in range(last["step"]):
        now[0] += 30
        ui.run()
    assert run.chapter() == last


def test_story_controls_keep_manual_preview(monkeypatch):
    now, ui = start(monkeypatch)
    run = ui.session_state.story_run
    press(ui, "Pause Story")
    now[0] += 100
    ui.run()
    assert run.chapter()["step"] == 0
    press(ui, "Resume Story")
    now[0] += 30
    ui.run()
    assert run.chapter()["step"] == 1
    ui.radio(key="mode").set_value("Manual workspace").run()
    manual = ui.session_state.runs["dispatch_day"]
    press(ui, "Preview flood impact")
    preview = manual.preview
    ui.radio(key="mode").set_value("Story demo").run()
    assert not ui.session_state.story_playing
    now[0] += 100
    ui.run()
    assert ui.session_state.story_index == 1
    press(ui, "Restart Story")
    assert ui.session_state.story_run is not run
    ui.radio(key="mode").set_value("Manual workspace").run()
    assert manual.preview is preview
    assert manual.history[-1].snapshot.current_minute == 500
    press(ui, "Discard preview")
    press(ui, "Explore dispatcher changes")
    end = next(field for field in ui.number_input if field.label == "Receiving window ends")
    changed = end.value + 3
    end.set_value(changed).run()
    ui.radio(key="mode").set_value("Story demo").run()
    ui.radio(key="mode").set_value("Manual workspace").run()
    assert next(field.value for field in ui.number_input if field.label == "Receiving window ends") == changed
