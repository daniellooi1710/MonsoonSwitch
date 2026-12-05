"""Run with python -m streamlit run app.py."""

import streamlit as st

from agent import IncidentDraft
from demo_data import sample_reopening_draft
from workflow.demo import demo_scenario, sample_closure_draft
from workflow.models import PlanningSnapshot, PlanResult
from workflow.planning_tools import PlanningTools
from workflow.store import IncidentWorkflow, WorkflowError


def clock(minute: int) -> str:
    hours, minutes = divmod(minute, 60)
    return f"{hours:02d}:{minutes:02d}"


def assignment_rows(plan: PlanResult, snapshot: PlanningSnapshot) -> list[dict[str, str]]:
    assignments = {item.order_id: item for item in plan.assignments}
    trips = {(trip.order_id, trip.trip_id): trip for trip in snapshot.candidate_trips}
    approved = {(item.order_id, item.trip_id) for item in snapshot.fixed_approvals}
    rows = []
    for order in snapshot.orders:
        item = assignments.get(order.order_id)
        if item is None:
            rows.append(dict(Order=order.order_id, Hub="—", Arrival="—",
                             Service="Unscheduled", Decision="Unassigned"))
            continue
        key = (item.order_id, item.trip_id)
        rows.append(dict(
            Order=order.order_id, Hub=trips[key].hub_id, Arrival=clock(item.arrival_minute),
            Service="Scheduled on time" if item.arrival_minute <= order.sla_minute else "Scheduled late",
            Decision="Approved" if key in approved else "Proposed",
        ))
    return rows


def load_draft(draft: IncidentDraft) -> None:
    state = st.session_state
    state.report = draft.evidence or ""
    state.kind = "Reopening" if draft.event_type == "reopening" else "Closure"
    state.minute = draft.effective_minute
    state.direction = draft.access_direction.capitalize()
    state.estimate_noon = draft.reopening_estimate_minute is not None
    state.access_verified = draft.reopening_certainty == "confirmed"


def reset_demo() -> None:
    state = st.session_state
    state.workflow.reset_scenario()
    for key in ("planning", "approved_plan_id"):
        state.pop(key, None)
    load_draft(sample_closure_draft())


def main() -> None:
    st.set_page_config(page_title="Monsoon Switch", layout="wide")
    state = st.session_state
    if "workflow" not in state:
        state.workflow = IncidentWorkflow(demo_scenario())
        load_draft(sample_closure_draft())
    workflow = state.workflow
    snapshot = workflow.current_snapshot()
    event = snapshot.confirmed_events[-1] if snapshot.confirmed_events else None
    closed = not snapshot.access_state["Hub A"].inbound
    approved_plan_id = state.get("approved_plan_id")

    st.title("Monsoon Switch")
    st.caption(f"Simulated three-order rehearsal · Selangor · Snapshot {snapshot.version}")
    st.sidebar.button("Reset demo", on_click=reset_demo)

    if event is None:
        st.info("Normal operations · Hub A, Hub B and Hub D are open.")
    else:
        st.info(f"Hub A inbound access is {'closed' if closed else 'open'} · effective at {clock(event.effective_minute)}")
        if closed and event.draft.reopening_estimate_minute is not None:
            st.caption(f"Tentative reopening at {clock(event.draft.reopening_estimate_minute)} · zero added capacity")

    st.subheader("1. Review and confirm a Hub A event")
    closure_sample, reopening_sample = st.columns(2)
    closure_sample.button("Load flood report", on_click=load_draft, args=(sample_closure_draft(),))
    reopening_sample.button("Load confirmed reopening report", on_click=load_draft, args=(sample_reopening_draft(),))
    report = st.text_area("Pasted report", key="report")
    event_column, time_column = st.columns(2)
    kind = event_column.selectbox("Event type", ("Closure", "Reopening"), key="kind")
    minute = time_column.number_input("Event time (minutes after midnight)", 0, 1439, key="minute")
    direction = st.selectbox("Access direction", ("Inbound", "Outbound", "Both"), key="direction")
    reopening = kind == "Reopening"
    estimate_noon = not reopening and st.checkbox("Tentative reopening at noon", key="estimate_noon")
    access_verified = reopening and st.checkbox(
        "I verified that Hub A access has been restored", key="access_verified"
    )
    draft = IncidentDraft(
        evidence=report.strip(), hub_id="Hub A", event_type="reopening" if reopening else "restriction",
        access_direction=direction.lower(), effective_minute=minute, reported_minute=minute,
        reopening_estimate_minute=720 if estimate_noon else None,
        reopening_certainty="tentative" if estimate_noon else "confirmed" if access_verified else None,
    )
    pending = event is None or draft != event.draft
    reopen_ready = closed and approved_plan_id is not None
    if reopening and pending and not reopen_ready:
        st.caption("Confirm the closure and approve the optimised plan before reopening in this demo.")
    valid_transition = reopen_ready and access_verified if reopening else (
        event is None or (closed and approved_plan_id is None)
    )
    sample = sample_reopening_draft() if reopening else sample_closure_draft()
    if draft.access_direction != sample.access_direction or minute != sample.effective_minute:
        st.caption("This rehearsal supports inbound closure at 09:00 and reopening at 12:15.")
        valid_transition = False
    if st.button("Confirm event", disabled=not (draft.evidence and pending and valid_transition)):
        try:
            workflow.confirm_event(draft, expected_version=snapshot.version)
        except WorkflowError as error:
            st.error(str(error))
        else:
            state.pop("planning", None)
            state.pop("approved_plan_id", None)
            st.rerun()

    if event is None:
        st.info("Confirm the flood report to see affected orders and recovery plans.")
        return
    if pending:
        st.warning("Approval is paused while the incident draft has unconfirmed edits.")
        st.button("Restore confirmed draft", on_click=load_draft, args=(event.draft,))

    st.subheader("2. Affected orders")
    st.table([
        {
            "Order": order.order_id,
            "Delivery window": f"{clock(order.receiving_start_minute)}–{clock(order.receiving_end_minute)}",
            "Original SLA": clock(order.sla_minute),
        }
        for order in snapshot.orders if order.order_id in snapshot.affected_order_ids
    ])

    st.subheader("3. Compare plans" if closed else "3. Review replan")
    if "planning" not in state:
        planning = PlanningTools(workflow)
        state.planning = planning.compare_plans(snapshot.version, planning.policy)
    comparison = state.planning
    for name, error in comparison.errors.items():
        st.error(f"{name}: {error}")

    plans = (("Greedy", comparison.greedy), ("Optimised", comparison.optimized)) if closed else (
        ("Replan", comparison.optimized),
    )
    for column, (label, plan) in zip(st.columns(len(plans)), plans):
        if plan is None:
            continue
        with column:
            st.metric(f"{label} · simulated cohort total", f"RM{plan.totals.total_cost_rm}")
            if not closed:
                st.caption(f"Simulated cost of new assignments · RM{plan.totals.new_assignment_cost_rm}")
            st.dataframe(assignment_rows(plan, snapshot), hide_index=True)
            if label == "Greedy":
                continue
            if st.button(
                "Approved" if approved_plan_id == plan.plan_id else f"Approve {label.lower()}",
                key=f"approve_{plan.plan_id}",
                disabled=pending or approved_plan_id is not None,
            ):
                try:
                    workflow.approve_plan(plan, snapshot.version)
                except WorkflowError as error:
                    st.error(str(error))
                else:
                    state.approved_plan_id = plan.plan_id
                    st.rerun()

    if approved_plan_id:
        notices = workflow.draft_updates(approved_plan_id)
        if notices:
            with st.expander("Driver and customer notice drafts"):
                st.table([
                    {"Order": notice.order_id, "Audience": notice.audience,
                     "English": notice.english, "Malay": notice.malay}
                    for notice in notices
                ])


if __name__ == "__main__":
    main()