"""Dashboard controls for the versioned dispatch day."""

from time import monotonic

import streamlit as st

from workflow import DayEvent
from .views import clock


def day_clock(run):
    state = st.session_state
    live = run.history[-1].snapshot
    store = run.store
    recorded = state.get("day_history_minute")
    minute = live.current_minute if recorded is None else recorded

    def go(target):
        if recorded is None:
            run.record("Clock advanced", snapshot=store.advance_to(target))
        else:
            state.day_history_minute = min(target, live.current_minute)

    with st.sidebar.expander("Dispatch clock"):
        target = st.number_input("Minute of day", run.source["initial_minute"], 1439, minute,
                                 key=f"day_target_{live.version}_{minute}")
        st.caption(f"{clock(target)} MYT")
        if st.button("Advance clock", disabled=recorded is not None or target <= live.current_minute):
            state.playing = False
            go(target)
            st.rerun()
        if st.button("View recorded minute", disabled=target > live.current_minute):
            state.playing = False
            state.day_history_minute = target
            st.rerun()
        if st.button("Return to live", disabled=recorded is None):
            state.playing = False
            state.day_history_minute = None
            st.rerun()
        following = store.next_event_minute() if recorded is None else store.next_recorded_minute(recorded)
        speed = st.selectbox("Playback speed", (1, 2, 4), format_func=lambda n: f"{n}×")
        play, step = st.columns(2)
        if play.button("Pause" if state.playing else "Play", disabled=following is None and not state.playing):
            state.playing = not state.playing
            state.last_tick = monotonic()
            st.rerun()
        if step.button("Next event", disabled=following is None):
            state.playing = False
            go(following)
            st.rerun()
    if state.playing:
        @st.fragment(run_every=0.5)
        def tick():
            if following is None:
                state.playing = False
                st.rerun()
            if monotonic() - state.last_tick >= 3 / speed:
                go(following)
                state.last_tick = monotonic()
                if recorded is None and store.pending_reports():
                    state.playing = False
                st.rerun()
        tick()
    return run.history[-1] if recorded is None else run.review(store.seek(recorded), "Recorded day")


def day_editor(run, review):
    snap = review.snapshot
    source = snap.planning_source
    minute = snap.current_minute
    reports = run.store.pending_reports(snap)
    kinds = ["Customer window", "Order quantity", "Vehicle delay", "Bay availability", "Loading rate", "Stock receipt"]
    if reports:
        kinds.insert(0, "Reported change")
    kind = st.selectbox("Change type", kinds, key="day_edit_kind")
    draft_key = f"manual_{snap.scenario_id}_{snap.version}"
    if kind == "Reported change":
        event_id = st.selectbox("Rehearsal report", list(reports),
                                format_func=lambda k: f"{clock(reports[k].reported_minute)} · {k}", key=f"{draft_key}_rehearsal_report")
        event = reports[event_id]
        label = event_id
    else:
        change = {}
        if kind in ("Customer window", "Order quantity"):
            open_orders = [key for key, row in snap.order_states.items()
                           if row["status"] in ("approved", "released", "deferred")]
            if not open_orders:
                st.info("All released orders have started or closed.")
                return
            key = st.selectbox("Customer order", open_orders, key=f"{draft_key}_customer_order")
            order = source["orders"][key]
            if kind == "Customer window":
                start = st.number_input("Receiving window starts", 0, 1439, order["window"][0], key=f"{draft_key}_receiving_window_starts_{key}")
                end = st.number_input("Receiving window ends", start, 1439, max(start, order["window"][1]), key=f"{draft_key}_receiving_window_ends_{key}_{start}")
                late = st.checkbox("Customer consents to late delivery", value=order.get("late_allowed", False), key=f"{draft_key}_late_{key}")
                change = dict(kind="customer_consent", order_id=key, receiving_start_minute=start,
                              receiving_end_minute=end, late_allowed=late)
            else:
                quantities = {sku: st.number_input(f"{sku} cartons", min_value=1, value=count, key=f"{draft_key}_cartons_{key}_{sku}")
                              for sku, count in order["sku"].items()}
                change = dict(kind="order_quantity", order_id=key, sku=quantities)
        elif kind == "Vehicle delay":
            truck = st.selectbox("Truck", list(source["fleet"]), key=f"{draft_key}_truck")
            available = st.number_input("Available again at minute", minute, 1439, minute, key=f"{draft_key}_available_{truck}")
            change = dict(kind="resource_delay", resource="truck", resource_id=truck, available_minute=available)
        elif kind in ("Bay availability", "Loading rate"):
            bay = st.selectbox("Loading bay", list(snap.bay_open), key=f"{draft_key}_loading_bay")
            if kind == "Bay availability":
                change = dict(kind="bay_status", slot=bay, open=st.checkbox("Bay open", value=snap.bay_open[bay], key=f"{draft_key}_bay_open_{bay}"))
            else:
                rate = source["availability"]["slot"][bay]["cartons_per_minute"]
                change = dict(kind="processing_rate", slot=bay,
                              cartons_per_minute=st.number_input("Cartons per minute", min_value=1, value=rate, key=f"{draft_key}_cartons_per_minute_{bay}"))
        else:
            hub = st.selectbox("Receiving depot", list(source["hubs"]), key=f"{draft_key}_receiving_depot")
            sku = st.selectbox("Receipt SKU", list(source["hubs"][hub]["stock"]), key=f"{draft_key}_receipt_sku_{hub}")
            receipt_id = st.text_input("Receipt ID", value=f"{hub}-{sku}-{snap.version}", key=f"{draft_key}_receipt_id_{hub}_{sku}").strip()
            if not receipt_id:
                return
            change = dict(kind="receipt", receipt_id=receipt_id, hub=hub, sku=sku,
                          quantity=st.number_input("Cartons received", min_value=1, value=1, key=f"{draft_key}_cartons_received"),
                          arrival_minute=st.number_input("Stock available from minute", minute, 1439, minute, key=f"{draft_key}_stock_minute"))
        label = kind
        event = DayEvent(event_id=f"edit-{snap.version}-{change['kind']}", reported_minute=minute,
                         effective_minute=minute, change=change)
    if st.button("Preview change"):
        run.preview_change(event, label, snap.version)
        st.rerun()
