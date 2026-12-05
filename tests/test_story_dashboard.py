"""Exercise the same timer transition as the browser without sleeping or clicking to advance."""

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from dashboard import story
from dashboard.story_run import TITLES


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
    for index in range(len(TITLES)):
        if index:
            now[0] += 30
            ui.run()
        assert not ui.exception and not ui.error
        assert ui.session_state.story_index == index
        chapter = run.chapters[index]
        assert chapter["snapshot"].current_minute == run.minutes[index]
        rows = ui.dataframe[0].value
        assert tuple(rows.iloc[0][["Scheduled", "Revenue", "Contribution", "Modelled loss"]]) == (
            36, "RM24,433", "RM12,222", "RM1,398")
        if index == 1:
            assert chapter["investigation"]["extraction"] == "Deterministic fallback"
            assert chapter["investigation"]["agent"].status == "unavailable"
            assert rows.iloc[2]["Revenue"] == "RM16,025"
            assert rows.iloc[2]["Scheduled"] == 24
        if index == 2:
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
    last = run.chapters[-1]
    assert len(last["actual"]["orders"]) == 36
    assert last["actual"]["counts"] == {"on_time": 28, "deferred": 6, "cancelled": 2}
    assert last["actual"]["totals"]["earned_revenue"] == 18857
    assert last["actual"]["totals"]["order_contribution"] == 9329
    assert last["actual"]["totals"]["committed_cost"] == 29
    assert {n.audience for n in last["notices"]} == {"driver", "customer"}
    assert not ui.session_state.story_playing
    version = run.store.current_snapshot().version
    press(ui, "Replay Story")
    for _ in TITLES[1:]:
        now[0] += 30
        ui.run()
    assert run.store.current_snapshot().version == version
    assert run.chapters[-1] is last


def test_story_controls_keep_manual_preview(monkeypatch):
    now, ui = start(monkeypatch)
    run = ui.session_state.story_run
    press(ui, "Pause Story")
    now[0] += 100
    ui.run()
    assert len(run.chapters) == 1
    press(ui, "Resume Story")
    now[0] += 30
    ui.run()
    assert len(run.chapters) == 2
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
