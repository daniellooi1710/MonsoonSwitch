"""Run with the project Python and -m streamlit run app.py."""

from time import monotonic

import streamlit as st
from pydantic import ValidationError

from agent import IncidentDraft
from dashboard.day import day_clock, day_editor
from dashboard.flood import flood_response, preview_deliveries
from dashboard.operations import masthead, operations_style
from dashboard.session import DispatchSession, GUARANTEED_ORDER, MISSED_SLOT_FEE_RM
from dashboard.story import story
from dashboard.views import board, clock, depot_panel, finance_panel, forecast_review, forecasts, money, orders_panel, preview_panel
from workflow import CustomerConsent, Replenishment, TruckDelay, WorkflowError


def access_editor(run, snap):
    draft_key = f"manual_{snap.scenario_id}_{snap.version}"
    actions = [e for e in run.script if e["access"] in ("open", "closed")]
    event = None
    if actions:
        event = st.selectbox("Rehearsal report", [None, *actions], index=1,
                             format_func=lambda e: "Manual report" if e is None else
                             f"{clock(e['minute'])} · Depot {e['hub']} · {e['access']}", key=f"{draft_key}_rehearsal_report")
    report_minute = event["minute"] if event else None
    hubs = list(snap.access_state)
    hub = st.selectbox("Affected depot", hubs, index=hubs.index(event["hub"]) if event else 0, key=f"{draft_key}_affected_depot_{report_minute}")
    reopening = st.radio("Access change", ("Restriction", "Reopening"),
                         index=int(bool(event and event["access"] == "open")), horizontal=True, key=f"{draft_key}_access_change_{report_minute}") == "Reopening"
    gates = list(snap.gate_access.get(hub, {}))
    gate = st.selectbox("Affected gate", [None, *gates], format_func=lambda x: x or "Whole depot", key=f"{draft_key}_affected_gate_{hub}") if gates else None
    direction = st.selectbox("Direction", ("both", "inbound", "outbound"), key=f"{draft_key}_direction")
    minute = st.number_input("Report and effective minute", min_value=snap.current_minute, max_value=1439,
                             value=max(event["minute"], snap.current_minute) if event else snap.current_minute, key=f"{draft_key}_effective_{report_minute}")
    sample = ""
    if event:
        sample = (f"Akses ke Depot {hub} disahkan dibuka semula." if reopening
                  else f"Akses ke Depot {hub} terjejas akibat banjir.")
    evidence = st.text_area("Report evidence", value=sample, key=f"{draft_key}_report_evidence_{hub}_{reopening}_{report_minute}")
    verified = not reopening or st.checkbox("I verified that access has been restored", value=False, key=f"{draft_key}_verified")
    estimate = None
    if not reopening and st.checkbox("Include tentative reopening estimate", key=f"{draft_key}_estimate"):
        estimate = st.number_input("Estimated reopening minute", minute, 1439, minute, key=f"{draft_key}_estimated_reopening_minute_{minute}")
    change = IncidentDraft(hub_id=hub, gate_id=gate, evidence=evidence.strip(), effective_minute=minute,
                           reported_minute=minute, access_direction=direction,
                           event_type="reopening" if reopening else "restriction",
                           reopening_estimate_minute=estimate,
                           reopening_certainty="confirmed" if reopening and verified else "tentative" if estimate else None)
    label = f"Depot {hub} {'reopening' if reopening else 'restriction'}"
    return change, label, bool(verified and change.evidence)


def change_editor(run, review):
    snap = review.snapshot
    kind = st.selectbox("Change type", ("Depot access", "Customer window", "Vehicle delay", "Stock receipt"), key="edit_kind")
    draft_key = f"manual_{snap.scenario_id}_{snap.version}"
    valid = True
    if kind == "Depot access":
        change, label, valid = access_editor(run, snap)
    elif kind == "Customer window":
        orders = {o.order_id: o for o in snap.orders}
        key = st.selectbox("Customer order", list(orders), key="edit_order")
        order = orders[key]
        start = st.number_input("Receiving window starts", 0, 1439, order.receiving_start_minute, key=f"{draft_key}_receiving_window_starts_{key}")
        end = st.number_input("Receiving window ends", 0, 1439, order.receiving_end_minute, key=f"{draft_key}_receiving_window_ends_{key}_{start}")
        late = st.checkbox("Customer consents to late delivery", value=order.late_allowed, key=f"{draft_key}_late_{key}")
        change = CustomerConsent(order_id=key, receiving_start_minute=start, receiving_end_minute=end, late_allowed=late)
        valid = start <= end
        label = f"Receiving terms for {key}"
    elif kind == "Vehicle delay":
        truck = st.selectbox("Truck", list(run.source["availability"]["truck"]), key=f"{draft_key}_truck")
        minute = st.number_input("Available again at minute", snap.current_minute, 1439, snap.current_minute, key=f"{draft_key}_available_{truck}")
        change = TruckDelay(resource_id=f"truck:{truck}", available_minute=minute)
        label = f"Truck {truck} delayed until {clock(minute)}"
    else:
        depot = st.selectbox("Receiving depot", list(snap.access_state), key=f"{draft_key}_receiving_depot")
        sku = st.selectbox("Receipt SKU", list(run.source["hubs"][depot]["stock"]), key=f"{draft_key}_receipt_sku_{depot}")
        minute = st.number_input("Stock available from minute", snap.current_minute, 1439, snap.current_minute, key=f"{draft_key}_stock_minute")
        quantity = st.number_input("Cartons received", min_value=1, value=1, key=f"{draft_key}_cartons_received")
        change = Replenishment(resource_id=f"stock:{depot}:{sku}", effective_minute=minute, quantity=quantity)
        label = f"Receipt of {quantity} {sku} at {depot}"
    if st.button("Preview change", disabled=not valid, key=f"preview_{snap.scenario_id}_{snap.version}"):
        run.preview_change(change, label, snap.version)
        st.rerun()


def comparison_examples(run, review):
    if run.dataset == "smoke":
        order = next(o for o in review.snapshot.orders if o.order_id == "O05")
        label = "O05 requests delivery from 11:00"
        change = CustomerConsent(order_id=order.order_id, receiving_start_minute=660,
                                 receiving_end_minute=order.receiving_end_minute, late_allowed=order.late_allowed)
    else:
        label = "Flood closes Depot A at 08:20"
        change = IncidentDraft(hub_id="A", event_type="restriction", access_direction="both",
                               effective_minute=500, reported_minute=500, evidence=label)
    examples = [(label, change)]
    if run.dataset == "main":
        west_gate = "Flood closes the west gate at Depot B at 08:20"
        examples.append((west_gate, IncidentDraft(
            hub_id="B", gate_id="B-west", event_type="restriction", access_direction="both",
            effective_minute=500, reported_minute=500, evidence=west_gate,
        )))
    for label, change in examples:
        if st.button(f"Preview comparison · {label}"):
            run.preview_change(change, label, review.snapshot.version)
            st.rerun()


def set_position(index):
    st.session_state.position = index
    st.session_state.playing = False


def playback(history):
    state = st.session_state
    newest = len(history) - 1
    index = state.position if state.position is not None else newest
    with st.sidebar:
        st.subheader("Recorded decisions")
        st.selectbox("Seek to checkpoint", list(range(len(history))), index=index,
                     format_func=lambda i: f"{clock(history[i].snapshot.current_minute)} · v{history[i].snapshot.version} {history[i].label}",
                     key=f"seek_{state.dataset}_{len(history)}_{index}",
                     on_change=lambda: set_position(state[f"seek_{state.dataset}_{len(history)}_{index}"]))
        speed = st.selectbox("Playback speed", (1, 2, 4), format_func=lambda n: f"{n}×")
        first, second = st.columns(2)
        if first.button("Pause" if state.playing else "Play", disabled=newest == 0):
            state.playing = not state.playing
            if state.playing:
                state.position = 0 if index == newest else index
                state.last_tick = monotonic()
            st.rerun()
        second.button("Next event", on_click=set_position, args=(min(index + 1, newest),), disabled=index == newest)
        st.button("Return to live", on_click=set_position, args=(None,), disabled=state.position is None)
    if state.playing:
        @st.fragment(run_every=0.5)
        def tick():
            if monotonic() - state.last_tick >= 3 / speed:
                state.position = min(state.position + 1, newest)
                state.playing = state.position < newest
                state.last_tick = monotonic()
                st.rerun()
        tick()
    return history[index]


def switch_dataset():
    set_position(None)
    st.session_state.day_history_minute = None
    st.session_state.pop("workspace", None)
    st.session_state.pop("preview_return", None)


def manual_workspace():
    state = st.session_state
    state.setdefault("runs", {})
    state.setdefault("position", None)
    state.setdefault("playing", False)
    workspace_nav = st.sidebar.container()
    with st.sidebar.expander("Scenario settings"):
        dataset = st.selectbox("Dataset", ("dispatch_day", "micro", "smoke", "main"), key="dataset", on_change=switch_dataset)
        guaranteed = dataset in GUARANTEED_ORDER and st.checkbox(
            "Guaranteed delivery slot", key=f"guarantee_{dataset}", on_change=switch_dataset,
            help=f"Separate demo run with an additional simulated RM{MISSED_SLOT_FEE_RM} fee if the specified order is unassigned.",
        )
    run_key = f"{dataset}-guaranteed" if guaranteed else dataset
    if run_key not in state.runs:
        state.runs[run_key] = DispatchSession(dataset, guaranteed_slot=guaranteed)
    run = state.runs[run_key]
    if st.sidebar.button("Reset this scenario"):
        run.store.close()
        del state.runs[run_key]
        switch_dataset()
        st.rerun()

    day = dataset == "dispatch_day"
    if day:
        operations_style()
    else:
        st.title("Monsoon Switch")
    if guaranteed:
        st.info(f"Simulated contract · An unassigned {GUARANTEED_ORDER[dataset]} incurs an extra RM{MISSED_SLOT_FEE_RM} missed-slot fee.")
    if run.preview:
        destination = state.setdefault("preview_return", state.get("workspace", "Flood response" if day else "Change inputs"))
        if day:
            masthead(run.preview.snapshot, "What-if")
        if day and destination == "Flood response":
            preview_deliveries(run)
        else:
            if not day:
                st.caption(f"{dataset} · What-if · Malaysia time")
            preview_panel(run)
        discard, confirm = st.columns(2)
        if discard.button("Discard preview"):
            run.preview = None
            state.workspace = state.pop("preview_return")
            st.rerun()
        current = run.store.current_snapshot()
        stale = current.version != run.preview.base_version
        if stale:
            st.warning("The live version changed. Discard this preview and review the latest checkpoint.")
        if confirm.button("Confirm change", disabled=stale):
            run.confirm_preview()
            state.workspace = "Flood response" if day else destination
            state.pop("preview_return", None)
            st.rerun()
        return

    current = run.store.current_snapshot()
    stale = current.version != run.history[-1].snapshot.version
    if stale:
        st.warning("The live version changed. Refresh the checked comparison before taking action.")
        if st.button("Refresh comparison"):
            run.record("Refreshed live state")
            set_position(None)
            st.rerun()

    review = day_clock(run) if day else playback(run.history)
    snap = review.snapshot
    live = snap.view == "live" if day else state.position is None
    if day:
        masthead(snap, "Live" if live else "Historical")
    else:
        st.caption(f"{dataset} · {'Live' if live else 'Historical'} · {clock(snap.current_minute)} MYT · "
                   f"minute {snap.current_minute} · version {snap.version} · {len(snap.orders)} orders")
    sections = ("Dispatch board", "Orders", "Depots", "Finance", "Change inputs")
    if day:
        section = workspace_nav.radio("Workspace", ("Flood response", *sections), key="workspace")
        if section == "Flood response":
            flood_response(run, review, live=live, stale=stale)
            return
    comparison = forecast_review(run.history, review)
    if comparison is not review:
        st.subheader("Forecasts at approval")
        st.caption(f"{review.label}. Both forecasts come from the plans compared at version {comparison.snapshot.version}.")
    else:
        st.subheader("Recovery plans")
    forecasts(comparison.plans, run.source_for(comparison.snapshot) if not day else None, run.history[0].recommendation)
    if not day and comparison is review and snap.fixed_approvals:
        st.caption(f"Both planners carry forward {len(snap.fixed_approvals)} approved assignments.")
    if not day and live and not stale and review is run.history[0]:
        comparison_examples(run, review)
    plan = comparison.plans.optimized
    if plan:
        st.caption(f"CP-SAT new assignments · {money(plan.totals.new_assignment_cost_rm)}")
    candidate = review.recommendation
    checked = not review.plans.errors and candidate is not None and review.plans.greedy is not None
    closed = day and all(s["status"] in ("delivered", "cancelled") for s in snap.order_states.values())
    name = "Greedy" if candidate and candidate.strategy == "greedy" else "CP-SAT"
    if candidate:
        st.caption(f"Approval reserves the checked {name} recommendation. Inspecting another plan only changes the view.")
    if st.button(f"Approve {name} plan", key=f"approve_{candidate.plan_id if candidate else 'none'}",
                 disabled=closed or not (live and checked and not stale and not review.label.startswith("Approved "))):
        run.approve(review, candidate)
        st.rerun()

    if not day:
        section = st.radio("Workspace", sections, horizontal=True, key="workspace")
    if section in ("Dispatch board", "Finance", "Orders"):
        strategy = st.radio("Inspect plan", ("CP-SAT", "Greedy"), horizontal=True)
        selected = plan if strategy == "CP-SAT" else comparison.plans.greedy
        if section == "Dispatch board":
            approved_view = comparison is not review and selected == comparison.recommendation
            board(run, review if approved_view else comparison, selected)
        elif section == "Finance":
            finance_panel(run, comparison, selected)
        else:
            orders_panel(run, review, selected, comparison.blockers)
    elif section == "Depots":
        depot_panel(run, review)
    elif live and not stale:
        if day:
            day_editor(run, review)
        else:
            change_editor(run, review)
    else:
        st.info("Return to the current live checkpoint to preview a change.")


def switch_mode():
    state = st.session_state
    state.playing = False
    if state.get("story_playing"):
        state.story_remaining = max(0, state.story_due - monotonic())
        state.story_playing = False


def main():
    st.set_page_config(page_title="Monsoon Switch", layout="wide")
    mode = st.sidebar.radio("Mode", ("Story demo", "Manual workspace"), key="mode", on_change=switch_mode)
    if mode == "Story demo":
        # Retain Manual's widget-backed values during Streamlit's widget cleanup.
        for key in list(st.session_state):
            if key in ("dataset", "workspace", "day_edit_kind", "edit_kind", "edit_order") or key.startswith(("guarantee_", "manual_")):
                st.session_state[key] = st.session_state[key]
        story()
    else:
        manual_workspace()


if __name__ == "__main__":
    try:
        main()
    except (WorkflowError, ValidationError) as error:
        st.error(str(error))
