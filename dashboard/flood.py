"""The dispatcher-facing walkthrough for the simulated Selangor flood day."""

import streamlit as st

from .operations import depot_capacity, fleet_schedule, recent_activity, scorecard
from .views import clock, money, plan_choices


REPORTS = {
    "close-a2": ("Flood report · Depot A",
                 "Floodwater has reached loading bay A2. The depot team requests its closure. "
                 "A1 can still load trucks. The team estimates repairs by 09:20 and will report when A2 can reopen."),
    "withdraw-milk": ("Supplier update · Depot B",
                      "The supplier has withdrawn the confirmed milk arrival. 10:00 is now an estimate. "
                      "Preview which grocer delivery loses its supply."),
    "grocer-consent": ("Customer call · Independent grocer",
                       "The grocer can receive its regular milk order until 10:40. "
                       "Preview the wider window against the stock currently available."),
    "receive-milk": ("Stock receipt · Depot B",
                     "The depot reports that the 12 cartons of milk have arrived. "
                     "Check which orders can now use them."),
    "restore-a2": ("Recovery report · Depot A",
                   "The depot team reports that A2 can reopen. Check the effect on outstanding work."),
}


def service(plan, source, key):
    if plan is None:
        return "Plan unavailable"
    trip = source["trips"].get(plan_choices(plan).get(key))
    if trip is None:
        return "No trip assigned"
    return f"{clock(trip['arrive'])} · {trip['truck']} via {trip['slot']}"


def constraint(plan, key):
    if plan is None:
        return ""
    reasons = plan.decision_evidence.get(key, [])
    for item in reasons:
        if item["code"] == "insufficient_stock":
            return f"Insufficient {item['sku']} at depot {item['hub']}"
        if item["code"] == "resource_contention" and item["kind"] == "slot":
            return f"{item['resource']} needed by {item['occupied_by']} at {clock(item['minute'])}"
    return next((r["detail"] for r in reasons if r.get("detail")), "")


def preview_deliveries(run):
    preview = run.preview
    before = run.history[-1]
    st.subheader("Which deliveries would change?")
    st.write(preview.label)
    rows = []
    for key, order in preview.snapshot.planning_source["orders"].items():
        rows.append({"Delivery": f"{order['customer'].title()} · {key}",
                     "Current plan": service(before.recommendation, before.snapshot.planning_source, key),
                     "If confirmed": service(preview.plans.recommendation, preview.snapshot.planning_source, key),
                     "Constraint": constraint(preview.plans.recommendation, key)})
    st.table(rows)
    original, revised = st.columns(2)
    for column, label, plan in ((original, "Current projected loss", before.recommendation),
                                (revised, "Projected loss if confirmed", preview.plans.recommendation)):
        column.metric(label, money(plan.totals.total_cost_rm) if plan else "Unavailable")
    for error in preview.plans.errors.values():
        st.error(error)
    st.caption("Confirm to update dispatch conditions. Trips can be approved after the plan is checked.")


def delivery_status(review):
    snap = review.snapshot
    st.subheader("Customer deliveries")
    rows = []
    for key, state in snap.order_states.items():
        terms = state["terms"]
        actual = state["realised_rm"]
        rows.append({"Delivery": f"{terms['customer'].title()} · {key}", "Promised by": clock(terms["sla"]),
                     "Checked plan": service(review.recommendation, snap.planning_source, key),
                     "Current status": state["status"].capitalize(), "Earned": money(actual.get("earned_revenue", 0))})
    st.table(rows)
    lost = [f"{key}: {reason}" for key in (review.recommendation.skipped_order_ids if review.recommendation else ())
            if snap.order_states[key]["status"] != "cancelled" and (reason := constraint(review.recommendation, key))]
    if lost:
        st.caption(" · ".join(lost))


def flood_response(run, review, *, live, stale):
    snap = review.snapshot
    reports = run.store.pending_reports(snap)
    event = next(iter(reports.values()), None)
    scorecard(review)
    operations, resources = st.columns([2, 1], gap="medium")
    with operations:
        with st.container(border=True, key="operations_incident"):
            incident_report(snap, event)
            for error in review.plans.errors.values():
                st.error(error)
            if live and not stale:
                if event:
                    with st.container(horizontal=True):
                        label = "Preview flood impact" if event.event_id == "close-a2" else "Preview reported change"
                        if st.button(label, type="primary", key=f"report_{snap.version}"):
                            st.session_state.playing = False
                            run.preview_change(event, REPORTS[event.event_id][0], snap.version)
                            st.rerun()
                        editor_button(snap)
                else:
                    dispatch_actions(run, review)
                    editor_button(snap)
        with st.container(border=True, key="operations_schedule"):
            fleet_schedule(review)
        with st.container(border=True):
            delivery_status(review)
    with resources:
        with st.container(border=True):
            depot_capacity(snap)
        with st.container(border=True):
            recent_activity(snap)


def incident_report(snap, event):
    heading, message = REPORTS[event.event_id] if event else ("Depot A · Flood response", "")
    if event:
        st.subheader(heading)
        st.info(message)
        st.caption(f"Report received at {clock(event.reported_minute)} MYT · Awaiting dispatcher confirmation")
    else:
        st.subheader(heading)
        st.write(f"Loading bay A2 is {'open' if snap.bay_open['A2'] else 'closed'}.")


def dispatch_actions(run, review):
    snap = review.snapshot
    minute = snap.current_minute
    plans = review.plans
    # Stop for the script's reviews and for actual departures and deliveries.
    # Advancing time never confirms a report or approves a proposal.
    script_minutes = {e["reported_minute"] for e in run.script}
    stops = script_minutes | {700}
    for state in snap.order_states.values():
        if trip := state["trip"]:
            stops.update((trip["depart"], trip["service_end"]))
    target = min((t for t in stops if t > minute), default=None)
    approval_times = {e["reported_minute"] for e in run.script if e["kind"] == "approval"}
    candidate = review.recommendation
    has_proposals = candidate and any(not snap.order_states[a.order_id]["trip_id"] for a in candidate.assignments)
    if minute in approval_times and has_proposals:
        st.subheader("Approve the recovery plan")
        name = "CP-SAT" if candidate.strategy == "cp_sat" else "Greedy"
        st.write(f"Approval reserves the checked {name} plan's trucks and bays. Advance the clock to see departures, "
                 "completed deliveries and any orders that miss their window.")
        if st.button("Approve recovery plan", type="primary", disabled=bool(plans.errors) or plans.greedy is None,
                     key=f"flood_approve_{candidate.plan_id}"):
            run.approve(review, candidate)
            st.rerun()
    elif target is not None:
        if review.label.startswith("Approved "):
            st.success("Plan approved. Follow the assigned deliveries as the clock advances.")
        if st.button(f"Continue to {clock(target)}", type="primary"):
            run.record("Clock advanced", snapshot=run.store.advance_to(target))
            st.rerun()
    else:
        st.subheader("Day review")
        st.write(f"Trip charges {money(snap.realised_rm['trip_charges'])} · "
                 f"Fees {money(snap.realised_rm['actual_fee'])} · "
                 f"Foregone margin {money(snap.realised_rm['foregone_margin'])}")


def editor_button(snap):
    if any(s["status"] not in ("delivered", "cancelled") for s in snap.order_states.values()):
        st.button("Explore dispatcher changes", on_click=_open_editor,
                  help="Change a receiving window, delay a truck, update a bay or record a stock receipt.")


def _open_editor():
    st.session_state.workspace = "Change inputs"
    st.session_state.day_edit_kind = "Customer window"
