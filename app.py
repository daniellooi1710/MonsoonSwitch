"""Run with the project Python and -m streamlit run app.py."""

from time import monotonic

import streamlit as st
from pydantic import ValidationError

from agent import IncidentDraft
from dashboard.day import day_clock, day_editor
from dashboard.session import DispatchSession
from dashboard.views import board, clock, depot_panel, finance_panel, forecasts, money, orders_panel, preview_panel
from workflow import CustomerConsent, Replenishment, TruckDelay, WorkflowError


def access_editor(run, snap):
    actions = [e for e in run.script if e["access"] in ("open", "closed")]
    event = None
    if actions:
        event = st.selectbox("Rehearsal report", [None, *actions], index=1,
                             format_func=lambda e: "Manual report" if e is None else
                             f"{clock(e['minute'])} · Depot {e['hub']} · {e['access']}")
    hubs = list(snap.access_state)
    hub = st.selectbox("Affected depot", hubs, index=hubs.index(event["hub"]) if event else 0)
    reopening = st.radio("Access change", ("Restriction", "Reopening"),
                         index=int(bool(event and event["access"] == "open")), horizontal=True) == "Reopening"
    gates = list(snap.gate_access.get(hub, {}))
    gate = st.selectbox("Affected gate", [None, *gates], format_func=lambda x: x or "Whole depot") if gates else None
    direction = st.selectbox("Direction", ("both", "inbound", "outbound"))
    minute = st.number_input("Report and effective minute", min_value=snap.current_minute, max_value=1439,
                             value=max(event["minute"], snap.current_minute) if event else snap.current_minute)
    sample = ""
    if event:
        sample = (f"Akses ke Depot {hub} disahkan dibuka semula." if reopening
                  else f"Akses ke Depot {hub} terjejas akibat banjir.")
    evidence = st.text_area("Report evidence", value=sample)
    verified = not reopening or st.checkbox("I verified that access has been restored", value=False)
    estimate = None
    if not reopening and st.checkbox("Include tentative reopening estimate"):
        estimate = st.number_input("Estimated reopening minute", minute, 1439, minute)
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
    valid = True
    if kind == "Depot access":
        change, label, valid = access_editor(run, snap)
    elif kind == "Customer window":
        orders = {o.order_id: o for o in snap.orders}
        key = st.selectbox("Customer order", list(orders), key="edit_order")
        order = orders[key]
        start = st.number_input("Receiving window starts", 0, 1439, order.receiving_start_minute)
        end = st.number_input("Receiving window ends", 0, 1439, order.receiving_end_minute)
        late = st.checkbox("Customer consents to late delivery", value=order.late_allowed)
        change = CustomerConsent(order_id=key, receiving_start_minute=start, receiving_end_minute=end, late_allowed=late)
        valid = start <= end
        label = f"Receiving terms for {key}"
    elif kind == "Vehicle delay":
        truck = st.selectbox("Truck", list(run.source["availability"]["truck"]))
        minute = st.number_input("Available again at minute", snap.current_minute, 1439, snap.current_minute)
        change = TruckDelay(resource_id=f"truck:{truck}", available_minute=minute)
        label = f"Truck {truck} delayed until {clock(minute)}"
    else:
        depot = st.selectbox("Receiving depot", list(snap.access_state))
        sku = st.selectbox("Receipt SKU", list(run.source["hubs"][depot]["stock"]))
        minute = st.number_input("Stock available from minute", snap.current_minute, 1439, snap.current_minute)
        quantity = st.number_input("Cartons received", min_value=1, value=1)
        change = Replenishment(resource_id=f"stock:{depot}:{sku}", effective_minute=minute, quantity=quantity)
        label = f"Receipt of {quantity} {sku} at {depot}"
    if st.button("Preview change", disabled=not valid, key=f"preview_{snap.scenario_id}_{snap.version}"):
        run.preview_change(change, label, snap.version)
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


def main():
    st.set_page_config(page_title="Monsoon Switch", layout="wide")
    state = st.session_state
    state.setdefault("runs", {})
    state.setdefault("position", None)
    state.setdefault("playing", False)
    dataset = st.sidebar.selectbox("Dataset", ("micro", "smoke", "main", "dispatch_day"), key="dataset", on_change=switch_dataset)
    if dataset not in state.runs:
        state.runs[dataset] = DispatchSession(dataset)
    run = state.runs[dataset]
    if st.sidebar.button("Reset this scenario"):
        run.store.close()
        del state.runs[dataset]
        switch_dataset()
        st.rerun()

    st.title("Monsoon Switch")
    if run.preview:
        st.caption(f"{dataset} · What-if · Malaysia time")
        preview_panel(run)
        discard, confirm = st.columns(2)
        if discard.button("Discard preview"):
            run.preview = None
            state.workspace = "Change inputs"
            st.rerun()
        current = run.store.current_snapshot()
        stale = current.version != run.preview.base_version
        if stale:
            st.warning("The live version changed. Discard this preview and review the latest checkpoint.")
        if confirm.button("Confirm change", disabled=stale):
            run.confirm_preview()
            state.workspace = "Change inputs"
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

    day = dataset == "dispatch_day"
    review = day_clock(run) if day else playback(run.history)
    snap = review.snapshot
    live = snap.view == "live" if day else state.position is None
    st.caption(f"{dataset} · {'Live' if live else 'Historical'} · {clock(snap.current_minute)} MYT · "
               f"minute {snap.current_minute} · version {snap.version} · {len(snap.orders)} orders")
    st.subheader("Recovery plans")
    forecasts(review.plans)
    plan = review.plans.optimized
    if plan:
        st.caption(f"CP-SAT new assignments · {money(plan.totals.new_assignment_cost_rm)}")
    checked = not review.plans.errors and plan is not None and review.plans.greedy is not None
    closed = day and all(s["status"] in ("delivered", "cancelled") for s in snap.order_states.values())
    if st.button("Approve CP-SAT plan", key=f"approve_{plan.plan_id if plan else 'none'}",
                 disabled=closed or not (live and checked and not stale and review.label != "Approved CP-SAT plan")):
        run.approve(review, plan)
        st.rerun()

    section = st.radio("Workspace", ("Dispatch board", "Orders", "Depots", "Finance", "Change inputs"),
                       horizontal=True, key="workspace")
    if section in ("Dispatch board", "Finance", "Orders"):
        strategy = st.radio("Inspect plan", ("CP-SAT", "Greedy"), horizontal=True)
        selected = plan if strategy == "CP-SAT" else review.plans.greedy
        if section == "Dispatch board":
            board(run, review, selected)
        elif section == "Finance":
            finance_panel(run, review, selected)
        else:
            orders_panel(run, review, selected)
    elif section == "Depots":
        depot_panel(run, review)
    elif live and not stale:
        if day:
            day_editor(run, review)
        else:
            change_editor(run, review)
    else:
        st.info("Return to the current live checkpoint to preview a change.")


if __name__ == "__main__":
    try:
        main()
    except (WorkflowError, ValidationError) as error:
        st.error(str(error))
