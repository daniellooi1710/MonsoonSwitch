from pathlib import Path

from streamlit.testing.v1 import AppTest


def test_closure_and_reopening():
    app_path = Path(__file__).resolve().parents[1] / "app.py"
    app = AppTest.from_file(app_path, default_timeout=90).run()

    def button(label):
        return next(item for item in app.button if item.label == label)

    button("Confirm event").click().run()
    assert app.session_state.workflow.current_snapshot().confirmed_events[-1].effective_minute == 540
    assert [metric.value for metric in app.metric] == ["RM75", "RM53"]
    button("Approve optimised").click().run()
    workflow = app.session_state.workflow
    approved = workflow.current_snapshot()
    assert {item.order_id for item in approved.fixed_approvals} == {"U", "F"}

    assert app.dataframe[0].value.set_index("Order").loc["F", "Service"] == "Unscheduled"
    button("Load confirmed reopening report").click().run()
    assert "closed" in app.info[0].value
    assert button("Confirm event").disabled
    assert workflow.current_snapshot() == approved

    app.checkbox(key="access_verified").check().run()
    button("Confirm event").click().run()
    restored = workflow.current_snapshot()
    assert restored.confirmed_events[-1].effective_minute == 735
    assert restored.fixed_approvals == approved.fixed_approvals
    assert app.metric[0].value == "RM44"
    assert any("RM6" in caption.value for caption in app.caption)
    decisions = app.dataframe[0].value.set_index("Order")["Decision"]
    assert decisions.to_dict() == {"U": "Approved", "F": "Approved", "L": "Proposed"}
    assert app.dataframe[0].value.set_index("Order").loc["L", "Service"] == "Scheduled late"

    button("Approve replan").click().run()
    assert app.dataframe[0].value.set_index("Order").loc["L", "Decision"] == "Approved"
    plan_id = app.session_state.approved_plan_id
    assert {(notice.order_id, notice.audience) for notice in workflow.draft_updates(plan_id)} == {
        ("L", "customer"), ("L", "driver"),
    }
    button("Reset demo").click().run()
    assert not workflow.current_snapshot().confirmed_events
    assert not workflow.current_snapshot().fixed_approvals
    assert not app.metric and not app.exception
