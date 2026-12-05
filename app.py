"""Run with python -m streamlit run app.py."""

import streamlit as st

from contracts import Assignment, IncidentDraft, PlanningSnapshot
from demo_data import CLOSURE_REPORT, ORDERS, REOPENING_REPORT, demo_plans


def clock(minute: int | None) -> str:
    if minute is None:
        return "—"
    hours, minutes = divmod(minute, 60)
    return f"{hours:02d}:{minutes:02d}"


def assignment_rows(
    assignments: tuple[Assignment, ...], approved: tuple[Assignment, ...]
) -> list[dict[str, str]]:
    return [
        {
            "Order": assignment.order_id,
            "Hub": assignment.hub or "—",
            "Arrival": clock(assignment.arrival_minute),
            "Service": assignment.status,
            "Decision": (
                "Unassigned" if assignment.hub is None
                else "Approved" if assignment in approved
                else "Proposed"
            ),
            "Reason": assignment.reason,
        }
        for assignment in assignments
    ]


def load_report(kind: str) -> None:
    reopening = kind == "Reopening"
    st.session_state.report = REOPENING_REPORT if reopening else CLOSURE_REPORT
    st.session_state.kind = kind
    st.session_state.minute = 720 if reopening else 480
    st.session_state.direction = "Inbound"
    st.session_state.estimate_noon = not reopening
    st.session_state.access_verified = False


def reset_demo() -> None:
    for key in (
        "snapshot", "approval", "report", "kind", "minute",
        "direction", "estimate_noon", "access_verified",
    ):
        st.session_state.pop(key, None)


def main() -> None:
    st.set_page_config(page_title="Monsoon Switch", layout="wide")
    state = st.session_state
    if "report" not in state:
        load_report("Closure")

    st.title("Monsoon Switch")
    st.caption("Scripted three-order rehearsal · Selangor · All orders, times and costs are simulated.")
    st.sidebar.button("Reset demo", on_click=reset_demo)

    snapshot: PlanningSnapshot | None = state.get("snapshot")
    approval = state.get("approval")
    approved = tuple(assignment for assignment in approval.assignments if assignment.trip_id) if approval else ()
    closed = snapshot is not None and snapshot.event.kind == "Closure"
    reopen_ready = closed and approval is not None and approval.name == "Optimised"

    if snapshot is None:
        st.info("Normal operations · Hub A, Hub B and Hub D are open.")
    st.subheader("1. Review and confirm a Hub A event")
    closure_sample, reopening_sample = st.columns(2)
    closure_sample.button("Load flood report", on_click=load_report, args=("Closure",))
    reopening_sample.button("Load confirmed reopening report", on_click=load_report, args=("Reopening",))
    report = st.text_area("Pasted report", key="report")
    event_column, time_column = st.columns(2)
    kind = event_column.selectbox("Event type", ("Closure", "Reopening"), key="kind")
    minute = time_column.number_input("Event time (minutes after midnight)", 0, 1439, key="minute")
    direction = st.selectbox("Access direction", ("Inbound", "Outbound", "Both"), key="direction")
    estimate_noon = kind == "Closure" and st.checkbox("Tentative reopening at noon", key="estimate_noon")
    if estimate_noon:
        st.caption("The noon estimate adds zero capacity.")
    access_verified = kind == "Reopening" and st.checkbox(
        "I verified that Hub A access has been restored", key="access_verified"
    )
    draft = IncidentDraft(
        report.strip(), "Hub A", kind, minute,
        access_direction=direction,
        reopening_estimate_minute=720 if estimate_noon else None,
        reopening_certainty="Tentative" if estimate_noon else "Confirmed" if access_verified else None,
    )
    pending = snapshot is None or draft != snapshot.event
    if kind == "Reopening" and not reopen_ready and pending:
        st.caption("Confirm the closure and approve the optimised plan before reopening in this demo.")
    if kind == "Reopening" and closed and minute < snapshot.event.minute:
        st.warning("Reopening time must be at or after the confirmed closure.")
    valid_transition = (
        kind == "Closure" and (snapshot is None or (closed and approval is None))
        or reopen_ready and kind == "Reopening" and access_verified
        and direction == snapshot.event.access_direction and minute >= snapshot.event.minute
    )
    if direction != "Inbound" or minute != (720 if kind == "Reopening" else 480):
        st.caption("This scripted rehearsal supports inbound closure at 08:00 and reopening at 12:00.")
        valid_transition = False
    if st.button("Confirm event", disabled=not (draft.report and pending and valid_transition)):
        state.snapshot = PlanningSnapshot(
            snapshot.revision + 1 if snapshot else 1, draft, ORDERS, approved
        )
        st.rerun()

    if snapshot is None:
        st.info("Confirm the flood report to see affected orders and recovery plans.")
        return
    st.info(f"Hub A inbound access is {'closed' if closed else 'open'} · confirmed at {clock(snapshot.event.minute)}")
    if closed and snapshot.event.reopening_estimate_minute is not None:
        st.caption(f"Tentative reopening at {clock(snapshot.event.reopening_estimate_minute)} · zero added capacity")
    if pending:
        st.warning("The draft has unconfirmed edits. Approval is paused until the draft matches a confirmed event.")
        st.button("Restore confirmed draft", on_click=restore_confirmed_draft, args=(snapshot.event,))

    st.subheader("2. Affected orders")
    st.table([
        {
            "Order": order.id,
            "Delivery window": f"{clock(order.window_start)}–{clock(order.window_end)}",
            "Original SLA": clock(order.sla_minute),
        }
        for order in snapshot.affected_orders
    ])

    st.subheader("3. Compare plans" if closed else "3. Review replan")
    plans = demo_plans(snapshot)
    for column, plan in zip(st.columns(len(plans)), plans):
        with column:
            st.metric(f"{plan.name} · simulated cohort total", f"RM{plan.total_rm}")
            if plan.added_trip_rm is not None:
                st.caption(f"Simulated cost attributable to the added trip: RM{plan.added_trip_rm}")
            st.dataframe(assignment_rows(plan.assignments, approved), hide_index=True)
            if plan.name == "Greedy":
                continue
            revision_approved = approval is not None and approval.revision == plan.revision
            approved_here = revision_approved and approval.name == plan.name
            if st.button(
                "Approved" if approved_here else f"Approve {plan.name.lower()}",
                key=f"approve_{plan.revision}_{plan.name}",
                disabled=pending or revision_approved,
            ):
                state.approval = plan
                st.rerun()


def restore_confirmed_draft(event: IncidentDraft) -> None:
    st.session_state.report = event.report
    st.session_state.kind = event.kind
    st.session_state.minute = event.minute
    st.session_state.direction = event.access_direction
    st.session_state.estimate_noon = event.reopening_estimate_minute is not None
    st.session_state.access_verified = event.reopening_certainty == "Confirmed"


if __name__ == "__main__":
    main()
