"""Hands-free presentation of a private, checked dispatch day."""

from time import monotonic

import streamlit as st

from data.finance import order_ledger
from .operations import fleet_chart, masthead, operations_style
from .story_finance import forecast
from .story_run import REPORTS, TITLES, StoryRun
from .views import clock, money, plan_choices, trip_times


CHAPTER_SECONDS = 28


def compare(label, plan, opening):
    if plan is None:
        return {"Plan": label, "Status": "Unavailable"}
    values = forecast(plan)
    row = {"Plan": label, "Scheduled": values["Scheduled"]}
    for field in ("Revenue", "Contribution", "Modelled loss"):
        row[field] = money(values[field])
        row[f"Δ {field.lower()}"] = money(values[field] - opening[field]) if opening else "—"
    return {**row, "Status": plan.status, "Version": plan.snapshot_version, "Plan ID": plan.plan_id}


def order_board(run, chapter, index):
    source, snap = run.source, chapter["snapshot"]
    proposal = plan_choices(chapter["recommended"])
    rows, bars = [], []
    for key, state in chapter["orders"].items():
        trip_id = state["trip_id"] or proposal.get(key)
        trip = source["trips"].get(trip_id, {})
        status = state["status"].title()
        if trip and not state["trip_id"]:
            status = "Proposed"
        if "returned" in state.get("executed", ()):
            status = "Returned"
        row = {"Order": key, "Status": status, "Trip": trip_id or "Unassigned", "Truck": trip.get("truck", "—"),
               "Depot": trip.get("hub", "—"), "Load": clock(trip.get("start")), "Return": clock(trip.get("end"))}
        rows.append(row)
        if trip:
            bars.append({**row, "Start": trip["start"], "End": trip["end"]})
    for key, trip in source["reservations"].items():
        bars.append({"Order": key, "Truck": trip["truck"], "Depot": trip["hub"], "Status": "External booking",
                     "Start": trip["start"], "End": trip["end"], "Load": clock(trip["start"]), "Return": clock(trip["end"])})
    selected = st.selectbox("Inspect delivery", list(source["orders"]), index=list(source["orders"]).index("O31"),
                            key="story_order")
    st.subheader("Fleet schedule")
    fleet_chart(source, snap.current_minute, bars, selected=selected)
    st.subheader("Customer orders")
    event = st.dataframe(rows, hide_index=True, key=f"story_table_{index}", on_select="rerun", selection_mode="single-row")
    picked = event.selection.rows
    if picked:
        key = rows[picked[0]]["Order"]
        if st.session_state.get("story_table_pick") != (index, key):
            st.session_state.story_table_pick = (index, key)
            st.session_state.story_next_order = key
            st.rerun()
    order = source["orders"][selected]
    st.write(f"**{selected} · {order['customer']}** · Original promise {clock(order['sla'])} MYT")
    arrangements = []
    for label, choice in [
        ("08:00 CP-SAT", plan_choices(run.chapters[0]["pair"].optimized).get(selected)),
        ("Previously approved", chapter["before"].get(selected)),
        ("Greedy", plan_choices(chapter["pair"].greedy).get(selected)),
        ("CP-SAT", plan_choices(chapter["pair"].optimized).get(selected)),
    ]:
        trip = source["trips"].get(choice)
        lines = order_ledger(order, trip)
        if label == "Previously approved" and not trip:
            arrangements.append({"Arrangement": label, "Trip": "None"})
            continue
        arrangements.append({"Arrangement": label, "Trip": choice or "—", "Depot": (trip or {}).get("hub"),
                             "Truck / driver": f"{trip['truck']} / {trip['driver']}" if trip else "—",
                             "Bay": (trip or {}).get("slot"), **trip_times(trip or {}),
                             "Outcome": lines["outcome"], "Loss": money(lines["loss"])})
    st.table(arrangements)
    for candidate in chapter["blockers"].get(selected, ()):
        st.caption(f"{candidate['trip_id']} · {', '.join(candidate['reasons']) or 'Eligible candidate'}")
    with st.expander(f"Execution history for {selected}"):
        st.table([{"Time (MYT)": clock(entry["minute"]), "Event": entry["kind"],
                   "Trip": entry.get("trip_id", "—"), "Version": entry["version"]}
                  for entry in chapter["history"] if entry["order_id"] == selected])


def show_chapter(run, index):
    chapter = run.chapters[index]
    snap, pair = chapter["snapshot"], chapter["pair"]
    masthead(snap, "Story demo")
    st.subheader(TITLES[index])
    st.caption(f"Chapter {index + 1} of {len(TITLES)} · Run {snap.scenario_id}")
    if index == 1:
        evidence, interpretation = st.columns(2)
    if 1 <= index <= 4:
        report = REPORTS[index - 1]
        card = evidence if index == 1 else st
        card.info(f"Synthetic report · {report.source} · {clock(report.minute)} MYT · {report.kind}\n\n{report.text}")
    if index == 1:
        case = chapter["investigation"]
        draft = case["draft"]
        interpretation.write(f"**Interpretation · {case['extraction']}** · {draft.event_type or 'Unconfirmed'} at "
                             f"{draft.gate_id or draft.hub_id or 'unresolved location'}.")
        for question in draft.questions:
            interpretation.write(question)
        st.write("Dispatch needs confirmation of west-gate access before changing the live plan.")
        agent = case["agent"]
        st.caption(f"Agent investigation · {agent.status} · "
                   + ("Live API trace" if agent.trace else "Deterministic fallback"))
        with st.expander("Read-only tool activity"):
            st.json({"agent_calls": [t.model_dump() for t in agent.trace],
                     "agent_results": [r.model_dump() for r in agent.results],
                     "dispatcher_inspect_impact": case["impact"],
                     "dispatcher_simulate_scenario": {k: p.model_dump() for k, p in case["alternatives"].items()}},
                    expanded=False)
    if index == 3:
        st.write("The 10:30 estimate leaves both gates closed. Existing deliveries continue.")
    if index == 4:
        st.write("Depot A confirmed access. The replan keeps every existing reservation.")
    baseline = run.chapters[0]["pair"].optimized
    opening = forecast(baseline) if baseline else None
    rows = [compare("08:00 CP-SAT", baseline, None)]
    cases = chapter["investigation"]["alternatives"].items() if index == 1 else [("Current forecast", pair)]
    for name, result in cases:
        for strategy, plan in (("Greedy", result.greedy), ("CP-SAT", result.optimized)):
            rows.append(compare(f"{name} · {strategy}", plan, opening))
        for name, error in result.errors.items():
            st.warning(f"{name} unavailable · {error}")
    st.subheader("Checked forecasts")
    st.caption("Changes are measured from the 08:00 CP-SAT projection. All amounts are integer RM.")
    st.dataframe(rows, hide_index=True)
    if pair.greedy and pair.optimized and index != 1:
        g, p = forecast(pair.greedy), forecast(pair.optimized)
        if g == p:
            same = plan_choices(pair.greedy) == plan_choices(pair.optimized)
            st.write("Both strategies tie on money. " + ("They assign the same trips." if same else "Trip assignments differ."))
        elif index == 2:
            for label, plan, key in (("Greedy", pair.greedy, "O30"), ("CP-SAT", pair.optimized, "O31")):
                trip = run.source["trips"].get(plan_choices(plan).get(key))
                if trip:
                    st.write(f"{label} assigns {key} to {trip['truck']} at {clock(trip['start'])}, "
                             f"arriving at {clock(trip['arrive'])}.")
            st.write(f"CP-SAT projects {money(g['Modelled loss'] - p['Modelled loss'])} less loss, "
                     f"{money(p['Revenue'] - g['Revenue'])} more revenue and "
                     f"{money(g['Contribution'] - p['Contribution'])} less contribution.")
    chosen = chapter["recommended"]
    if index in (2, 4) and chosen:
        st.success(f"Simulated dispatcher approved {chosen.strategy} · {chosen.plan_id}. "
                   "Policy protects mandatory service first, then minimises modelled loss.")
        st.caption("Orders affected by confirmed access changes · " + ", ".join(snap.affected_order_ids))
    actual = chapter["actual"]
    earned = actual["totals"]["earned_revenue"]
    metrics = st.columns(4)
    projection = forecast(chosen)["Revenue"] if chosen else None
    for col, label, value in zip(metrics, ("Earned to date", "Remaining revenue forecast", "Projected close revenue",
                                           "External commitment"), (earned, projection - earned if chosen else None,
                                                                   projection, actual["totals"]["committed_cost"])):
        col.metric(label, money(value) if value is not None else "Unavailable")
    st.caption(" · ".join(f"{gate} {'open' if access.inbound and access.outbound else 'restricted'}"
                         for gates in snap.gate_access.values() for gate, access in sorted(gates.items())))
    if index == len(TITLES) - 1:
        st.subheader("Actual order ledger")
        st.write(f"Earned revenue {money(earned)} · Realised order contribution "
                 f"{money(actual['totals']['order_contribution'])}. Deferred margin remains at risk.")
        st.dataframe([{"Order": key, **row} for key, row in actual["orders"].items()], hide_index=True)
        with st.expander("Customer and driver drafts"):
            if chapter["notices"]:
                st.dataframe([n.model_dump() for n in chapter["notices"]], hide_index=True)
            else:
                st.caption("The workflow returned no changed-trip drafts.")
    order_board(run, chapter, index)


def story():
    state = st.session_state
    if "story_run" not in state:
        state.story_run = StoryRun()
        state.story_index = 0
        state.story_playing = True
        state.story_due = monotonic() + CHAPTER_SECONDS
    run = state.story_run
    now = monotonic()
    if state.story_playing and now >= state.story_due:
        index = state.story_index + 1
        run.advance(index)
        state.story_index = index
        state.story_playing = index < len(TITLES) - 1
        state.story_due = monotonic() + CHAPTER_SECONDS
    with st.sidebar:
        if state.story_index < len(TITLES) - 1:
            if st.button("Pause Story" if state.story_playing else "Resume Story"):
                if state.story_playing:
                    state.story_remaining = max(0, state.story_due - now)
                else:
                    state.story_due = now + state.story_remaining
                state.story_playing = not state.story_playing
                st.rerun()
        elif st.button("Replay Story"):
            state.story_index = 0
            state.story_playing = True
            state.story_due = now + CHAPTER_SECONDS
            st.rerun()
        if st.button("Restart Story"):
            run.store.close()
            del state.story_run
            state.pop("story_table_pick", None)
            st.rerun()
    if "story_next_order" in state:
        state.story_order = state.pop("story_next_order")
    operations_style()
    show_chapter(run, state.story_index)
    if state.story_playing:
        @st.fragment(run_every=1)
        def tick():
            if monotonic() >= state.story_due:
                st.rerun()
        tick()
