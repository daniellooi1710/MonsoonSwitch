from pathlib import Path

from streamlit.testing.v1 import AppTest


def test_closure_and_reopening():
    app_path = Path(__file__).resolve().parents[1] / "app.py"
    app = AppTest.from_file(app_path, default_timeout=90).run()

    def button(label):
        return next(item for item in app.button if item.label == label)

    button("Confirm event").click().run()
    assert [metric.value for metric in app.metric] == ["RM75", "RM53"]
    button("Approve optimised").click().run()

    assert app.dataframe[0].value.set_index("Order").loc["F", "Service"] == "Unscheduled"
    button("Load confirmed reopening report").click().run()
    assert "closed" in app.info[0].value
    assert button("Confirm event").disabled

    app.checkbox(key="access_verified").check().run()
    button("Confirm event").click().run()
    assert app.metric[0].value == "RM44"
    assert any("RM6" in caption.value for caption in app.caption)
    decisions = app.dataframe[0].value.set_index("Order")["Decision"]
    assert decisions.to_dict() == {"U": "Approved", "F": "Approved", "L": "Proposed"}
    assert app.dataframe[0].value.set_index("Order").loc["L", "Service"] == "Scheduled late"

    button("Approve replan").click().run()
    assert app.dataframe[0].value.set_index("Order").loc["L", "Decision"] == "Approved"
    button("Reset demo").click().run()
    assert not app.metric and not app.exception
