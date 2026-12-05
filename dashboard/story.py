"""Play and inspect the private workflow's published flood-story chapters."""

from time import monotonic

import streamlit as st

from data.finance import forecast_amounts
from workflow.models import PlanResult
from workflow.story import StoryRun
from workflow.story_execution import plan_view

from .operations import fleet_chart, operations_style, shift_header
from .views import clock, money, trip_times


CHAPTER_SECONDS = 17
TITLES = {
    "opening": "Opening dispatch", "driver_report": "Flood reported at the east gate",
    "closure_confirmed": "Both entrances closed", "closure_approved": "Recovery trips approved",
    "reopening_estimated": "Reopening estimate", "stock_receipt": "Confirmed stock received",
    "awaiting_verification": "Waiting for confirmed access", "reopening_verified": "Access restored",
    "recovery_approved": "Afternoon trips approved", "afternoon_dispatch": "Afternoon deliveries",
    "day_closed": "Day close",
}
STRATEGIES = {"greedy": "Greedy", "cp_sat": "CP-SAT"}
METRICS = {"Revenue": "revenue_rm", "Contribution": "contribution_rm", "Modelled loss": "modelled_loss_rm"}


def forecast_row(label, plan):
    row = {"Plan": label, "Scheduled": plan["scheduled"]}
    for name, key in METRICS.items():
        row[name] = money(plan[key])
        row[f"Δ {name.lower()}"] = money(plan["delta_from_opening"][key])
    return {**row, "Solve": plan["solve_status"], "Check": plan["check_status"],
            "Version": plan["snapshot_version"], "Plan ID": plan["plan_id"]}


def investigation(case):
    draft = case["interpretation"]
    st.write(f"Agent interpretation ({case['extraction_source']}) · {draft.get('event_type') or 'Unconfirmed'} at "
             f"{draft.get('gate_id') or draft.get('hub_id') or 'unresolved location'}.")
    st.write(case["clarification"])
    st.caption(f"Investigation source · {case['source']} · Model status · {case['agent_status']}")
    with st.expander("Read-only tool activity"):
        for call in case["calls"]:
            st.write(f"{call['step']}. {call['tool']} · {call['source']} · {call['status']}")
            st.json({"arguments": call["arguments"], "result": call["result"]}, expanded=False)


def forecasts(view):
    opening, plans = view["opening"], view["comparison"]
    rows = [forecast_row("08:00 opening", opening)]
    if view["chapter"] == "driver_report":
        for call in view["investigation"]["calls"]:
            if call["tool"] != "simulate_scenario" or call["status"] != "ok":
                continue
            result = call["result"]
            scenario = {"east_only": "A-east only", "whole_depot": "Whole depot A"}[result["proposed_change"]]
            pair = result["comparison"]
            for field, label in (("greedy", "Greedy"), ("optimized", "CP-SAT")):
                if pair[field]:
                    plan = plan_view(PlanResult.model_validate(pair[field]), opening)
                    rows.append(forecast_row(f"{scenario} · {label}", plan))
            for name, error in pair["errors"].items():
                st.warning(f"{name} unavailable · {error}")
    else:
        rows.extend(forecast_row(label, plans[s]) for s, label in STRATEGIES.items())
    st.subheader("Checked forecasts")
    st.caption("Changes are measured from the 08:00 opening. Each plan retains the version at which it was checked.")
    st.dataframe(rows, hide_index=True)
    if view["chapter"] in ("closure_confirmed", "closure_approved"):
        for strategy, key in (("greedy", "O30"), ("cp_sat", "O31")):
            trip = view["trips"].get(plans[strategy]["trips"].get(key))
            if trip:
                st.write(f"{STRATEGIES[strategy]} assigns {key} to {trip['truck']} at {clock(trip['start'])}, "
                         f"arriving at {clock(trip['arrive'])}.")
        st.write("CP-SAT minus greedy · " + " · ".join(
            f"{label} RM{plans['cp_sat'][field] - plans['greedy'][field]:+,}"
            for label, field in METRICS.items()))
    elif view["chapter"] != "driver_report" and all(
        plans["greedy"][key] == plans["cp_sat"][key] for key in METRICS.values()
    ):
        same = plans["greedy"]["trips"] == plans["cp_sat"]["trips"]
        st.write("Both strategies tie on money. " + ("They assign the same trips." if same else "Trip assignments differ."))


def reason_text(reason):
    if reason["code"] == "resource_contention":
        return (f"{reason['kind']} {reason['resource']} is reserved by {reason['occupied_by']} "
                f"at {clock(reason['minute'])} until {clock(reason['free_at'])}")
    if reason["code"] == "ineligible":
        return reason["detail"]
    if reason["code"] == "insufficient_stock":
        return f"Depot {reason['hub']} is short {reason['shortfall']} of {reason['sku']} at {clock(reason['minute'])}"
    if reason["code"] == "economically_dominated":
        return f"Trip loss {money(reason['trip_loss_rm'])} exceeds unassigned loss {money(reason['unassigned_loss_rm'])}"
    return reason["code"].replace("_", " ")


def order_board(view):
    plans, trips = view["comparison"], view["trips"]
    recommended = next(p for p in plans.values() if p["plan_id"] == view["recommended_plan_id"])
    returned = {e["order_id"] for e in view["history"] if e["kind"] == "returned"}
    rows, bars = [], []
    for key, actual in view["actuals"]["orders"].items():
        fixed = view["fixed_assignments"].get(key)
        trip_id = fixed or recommended["trips"].get(key)
        trip = trips.get(trip_id, {})
        status = "Proposed" if trip and not fixed else actual["status"].replace("_", " ").title()
        if key in returned:
            status = "Returned"
        row = {"Order": key, "Status": status, "Trip": trip_id or "Unassigned", "Truck": trip.get("truck", "—"),
               "Depot": trip.get("hub", "—"), "Load": clock(trip.get("start")), "Return": clock(trip.get("end"))}
        rows.append(row)
        if trip:
            bars.append({**row, "Start": trip["start"], "End": trip["end"]})
    for key, trip in view["reservations"].items():
        bars.append({"Order": key, "Truck": trip["truck"], "Depot": trip["hub"], "Status": "External booking",
                     "Start": trip["start"], "End": trip["end"], "Load": clock(trip["start"]), "Return": clock(trip["end"])})
    keys = list(view["orders"])
    selected = st.selectbox("Inspect delivery", keys, index=keys.index("O31"), key="story_order")
    st.subheader("Fleet schedule")
    fleet_chart(view, view["minute"], bars, selected=selected)
    st.subheader("Customer orders")
    event = st.dataframe(rows, hide_index=True, key=f"story_table_{view['run_id']}_{view['step']}",
                         on_select="rerun", selection_mode="single-row")
    if event.selection.rows:
        picked = rows[event.selection.rows[0]]["Order"]
        if st.session_state.get("story_table_pick") != (view["step"], picked):
            st.session_state.story_table_pick = (view["step"], picked)
            st.session_state.story_next_order = picked
            st.rerun()
    order = view["orders"][selected]
    st.write(f"**{selected} · {order['customer']}** · Original promise {clock(order['sla'])} MYT")
    arrangements = []
    choices = [("08:00 opening", view["opening"]["trips"].get(selected), None),
               ("Approved before decision", view["previously_approved"].get(selected), None)]
    choices.extend((label, plans[s]["trips"].get(selected), plans[s]["orders"][selected])
                   for s, label in STRATEGIES.items())
    for label, trip_id, decision in choices:
        trip = trips.get(trip_id)
        if label == "Approved before decision" and not trip:
            arrangements.append({"Arrangement": label, "Trip": "None"})
            continue
        values = decision if decision is not None else forecast_amounts(order, trip)
        arrangements.append({"Arrangement": label, "Trip": trip_id or "Unassigned", "Depot": (trip or {}).get("hub"),
                             "Truck / driver": f"{trip['truck']} / {trip['driver']}" if trip else "—",
                             "Bay": (trip or {}).get("slot"), **trip_times(trip or {}),
                             "Revenue": money(values["revenue_rm"]), "Contribution": money(values["contribution_rm"]),
                             "Loss": money(values["loss_rm"])})
    st.table(arrangements)
    for strategy, label in STRATEGIES.items():
        row = plans[strategy]["orders"][selected]
        reasons = dict.fromkeys(reason_text(r) for r in row["reasons"])
        st.caption(f"{label} · {row['outcome']} · " + " · ".join(reasons))
    with st.expander(f"Execution history for {selected}"):
        st.table([{"Time (MYT)": clock(e["minute"]), "Event": e["kind"], "Trip": e.get("trip_id", "—"),
                   "Version": e["version"]} for e in view["history"] if e["order_id"] == selected])


def show_chapter(view):
    chapter, finance = view["chapter"], view["finance"]
    shift_header(len(view["orders"]), view["minute"], view["snapshot_version"], "Story demo")
    st.subheader(TITLES[chapter])
    st.caption(f"Chapter {view['step'] + 1} of {view['chapter_count']} · Run {view['run_id']}")
    if view["feed"]:
        msg = view["feed"][-1]
        st.info(f"Latest report · {msg['source']} · {clock(msg['reported_minute'])} MYT · {msg['kind']}\n\n{msg['text']}")
    if chapter == "driver_report":
        investigation(view["investigation"])
    if chapter in ("closure_approved", "recovery_approved"):
        st.success(view["reason"])
        st.caption(f"Approved plan · {view['approved_plan_ids'][-1]}")
    else:
        st.write(view["reason"])
    if view["affected_order_ids"]:
        with st.expander(f"Affected orders ({len(view['affected_order_ids'])})"):
            st.write(", ".join(view["affected_order_ids"]))
    st.caption(" · ".join(f"{gate} {'open' if all(state.values()) else 'restricted'}"
                         for gates in view["gate_access"].values() for gate, state in gates.items()))
    forecasts(view)
    for col, label, value in zip(st.columns(4),
            ("Earned to date", "Remaining revenue forecast", "Projected close revenue", "External commitment"),
            (finance["earned_so_far"]["revenue_rm"], finance["remaining_forecast"]["revenue_rm"],
             finance["projected_close"]["revenue_rm"], finance["committed_rm"])):
        col.metric(label, money(value))
    if view["done"]:
        st.subheader("Actual order ledger")
        st.write(f"Realised order contribution {money(finance['earned_so_far']['contribution_rm'])} · "
                 f"Remaining loss exposure {money(finance['remaining_forecast']['loss_rm'])}")
        st.write(" · ".join(f"{count} {s.replace('_', ' ')}" for s, count in view["actuals"]["counts"].items()))
        st.dataframe([{"Order": key, "Outcome": row["status"], "Revenue": row["earned_so_far"]["revenue_rm"],
                       "Contribution": row["earned_so_far"]["contribution_rm"], "Recognised loss": row["earned_so_far"]["loss_rm"],
                       "Remaining loss": row["remaining_forecast"]["loss_rm"]} for key, row in finance["orders"].items()],
                     hide_index=True)
        with st.expander("Customer and driver drafts"):
            st.dataframe([{"Plan": batch["approved_plan_id"], **notice} for batch in view["draft_batches"]
                          for notice in batch["notices"]], hide_index=True)
    order_board(view)


def story():
    state = st.session_state
    if "story_run" not in state:
        state.story_run = StoryRun()
        state.story_index = 0
        state.story_playing = True
        state.story_due = monotonic() + CHAPTER_SECONDS
    run = state.story_run
    view = run.chapter(state.story_index)
    now = monotonic()
    if state.story_playing and now >= state.story_due:
        view = run.next_step(run_id=view["run_id"], expected_step=view["step"])
        state.story_index = view["step"]
        state.story_playing = not view["done"]
        state.story_due = monotonic() + CHAPTER_SECONDS
    with st.sidebar:
        if not view["done"]:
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
            run.close()
            del state.story_run
            state.pop("story_table_pick", None)
            st.rerun()
    if "story_next_order" in state:
        state.story_order = state.pop("story_next_order")
    operations_style()
    show_chapter(view)
    if state.story_playing:
        @st.fragment(run_every=1)
        def tick():
            if monotonic() >= state.story_due:
                st.rerun()
        tick()
