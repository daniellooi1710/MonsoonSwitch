"""Read-only views of fixture inputs and versioned workflow results."""

import streamlit as st

from data.finance import execution_ledger, forecast_from_ledger, order_ledger
from workflow.day_events import DaySnapshot
from workflow.models import Replenishment
from workflow.planning_tools import diff_plans


def clock(minute):
    return "—" if minute is None else f"{minute // 60:02d}:{minute % 60:02d}"


def money(amount):
    return f"RM{amount:,}"


def plan_choices(plan):
    return {a.order_id: a.trip_id for a in plan.assignments} if plan else {}


def forecast_review(history, checkpoint):
    """Show the pair considered at a reference-scenario approval, including in playback."""
    if checkpoint.label.startswith("Approved ") and not isinstance(checkpoint.snapshot, DaySnapshot):
        # Approval advances the workflow exactly one version. The prior review holds
        # both checked plans before dispatch reserved the chosen trips.
        for review in reversed(history):
            if (review.snapshot.scenario_id == checkpoint.snapshot.scenario_id
                    and review.snapshot.version == checkpoint.snapshot.version - 1):
                return review
    return checkpoint


def forecasts(pair, source=None, opening=None):
    for col, (label, plan) in zip(st.columns(2), [("Greedy", pair.greedy), ("CP-SAT", pair.optimized)]):
        if plan:
            col.metric(f"{label} projected loss", money(plan.totals.total_cost_rm))
            col.caption(f"{plan.totals.on_time} on time · {plan.totals.late} late · "
                        f"{plan.totals.unassigned} unassigned · {plan.totals.mandatory_misses} mandatory misses")
            if plan.ledger_rm:
                totals = forecast_from_ledger(plan.ledger_rm)
                col.write(f"Projected revenue {money(totals['revenue_rm'])} · "
                          f"Order contribution {money(totals['contribution_rm'])}")
                if opening and opening.ledger_rm:
                    baseline = forecast_from_ledger(opening.ledger_rm)
                    col.caption("Change from opening · " + " · ".join(
                        f"{label} RM{totals[key] - baseline[key]:+,}" for label, key in (
                            ("revenue", "revenue_rm"), ("contribution", "contribution_rm"), ("loss", "loss_rm"))))
        else:
            col.warning(f"{label} plan unavailable")
    for planner, error in pair.errors.items():
        st.error(f"{planner}: {error}")
    if source is None or pair.errors or not (pair.greedy and pair.optimized):
        return
    change = diff_plans(pair.greedy, pair.optimized).total_cost_change_rm
    if change:
        lower = "CP-SAT" if change < 0 else "Greedy"
        st.write(f"{lower} projects {money(abs(change))} less loss for these orders.")
    greedy, optimized = plan_choices(pair.greedy), plan_choices(pair.optimized)
    differences = []
    for key, order in source["orders"].items():
        first, second = greedy.get(key), optimized.get(key)
        if first == second:
            continue
        differences.append({
            "Order": key, "Greedy trip": first or "Unassigned", "CP-SAT trip": second or "Unassigned",
            "Greedy loss": money(order_ledger(order, source["trips"].get(first))["loss"]),
            "CP-SAT loss": money(order_ledger(order, source["trips"].get(second))["loss"]),
        })
    if differences:
        st.write("Orders assigned differently on this snapshot")
        st.table(differences)
    else:
        st.caption(f"Both planners selected the same assignments for all {len(source['orders'])} orders.")


def preview_panel(run):
    preview = run.preview
    st.subheader(f"What-if · {preview.label}")
    st.caption(f"Based on live version {preview.base_version}. Both forecasts use the edited inputs.")
    st.json(preview.change.model_dump(exclude_none=True), expanded=False)
    forecasts(preview.plans, run.source_for(preview.snapshot) if run.dataset != "dispatch_day" else None,
              run.history[0].recommendation)
    old = run.history[-1].recommendation
    new = preview.plans.recommendation
    if old and new:
        before, after = plan_choices(old), plan_choices(new)
        old_source = run.source_for(run.history[-1].snapshot)
        new_source = run.source_for(preview.snapshot)
        rows = []
        lines = []
        for order in run.history[-1].snapshot.orders:
            key = order.order_id
            old_id, new_id = before.get(key), after.get(key)
            old_trip, new_trip = old_source["trips"].get(old_id), new_source["trips"].get(new_id)
            old_lines = order_ledger(old_source["orders"][key], old_trip)
            new_lines = order_ledger(new_source["orders"][key], new_trip)
            old_times, new_times = trip_times(old_trip or {}), trip_times(new_trip or {})
            retimed = {stage: f"{old_times[stage]} → {after_time}" for stage, after_time in new_times.items()
                       if old_times[stage] != after_time}
            if old_id != new_id or old_lines != new_lines or retimed:
                rows.append({"Order": key, "Before": old_id or "Unassigned", "After": new_id or "Unassigned",
                             "Loss before": money(old_lines["loss"]), "Loss after": money(new_lines["loss"]),
                             **retimed})
                for name, amount in new_lines.items():
                    if name != "outcome" and old_lines[name] != amount:
                        lines.append({"Order": key, "Projected line": name.replace("_", " "),
                                      "Before": money(old_lines[name]), "After": money(amount)})
        if rows:
            st.write("Recommended changes from the current plan to this preview")
            st.dataframe(rows, hide_index=True)
            if lines:
                with st.expander("Changed forecast lines"):
                    st.dataframe(lines, hide_index=True)
        else:
            st.info("The preview matches the current CP-SAT assignments, trip times and projected order ledger.")
    before, after = run.history[-1].snapshot, preview.snapshot
    kept = {a.order_id for a in after.fixed_approvals}
    at_risk = [a.order_id for a in before.fixed_approvals if a.order_id not in kept]
    st.caption(f"Eligible trips {len(before.trips)} → {len(after.trips)} · Approvals at risk: {', '.join(at_risk) or 'none'}")


def trip_times(trip):
    return {"Load": clock(trip.get("start")), "Departure": clock(trip.get("depart")),
            "Arrival": clock(trip.get("site_arrival", trip.get("arrive"))), "Service": clock(trip.get("arrive")),
            "Service end": clock(trip.get("service_end")), "Return": clock(trip.get("end"))}


def trip_row(key, trip, status):
    return {"Order / booking": key, "Status": status, "Depot": trip["hub"], "Truck": trip["truck"],
            "Driver": trip["driver"], "Bay": trip["slot"], **trip_times(trip)}


def board(run, review, plan):
    source = run.source_for(review.snapshot)
    day = isinstance(review.snapshot, DaySnapshot)
    choices = plan_choices(plan)
    fixed = {a.order_id: a.trip_id for a in review.snapshot.fixed_approvals}
    rows = []
    for order in review.snapshot.orders:
        key = order.order_id
        trip_id = choices.get(key, fixed.get(key))
        if trip_id:
            status = "Proposed"
            if fixed.get(key) == trip_id:
                status = review.snapshot.order_states[key]["status"].capitalize() if day else "Approved"
            trip = source["trips"][trip_id]
            row = trip_row(key, trip, status)
            if day and review.snapshot.current_minute < trip["end"]:
                alert = review.snapshot.order_states[key].get("transit_exception")
                if alert:
                    row["Trip alert"] = alert
            rows.append(row)
        else:
            status = review.snapshot.order_states[key]["status"].capitalize() if day else "Unassigned" if plan else "Awaiting plan"
            rows.append({"Order / booking": key, "Status": status})
    rows.sort(key=lambda r: (r.get("Truck", "~"), r.get("Load", "")))
    table = st.dataframe(rows, hide_index=True, on_select="rerun", selection_mode="single-row",
                         key=f"board_{review.snapshot.version}_{plan.plan_id if plan else 'none'}")
    if table.selection.rows:
        selected = rows[table.selection.rows[0]]["Order / booking"]

        def inspect():
            st.session_state.workspace = "Orders"
            st.session_state.order_search = ""
            st.session_state.inspected_order = selected

        st.button(f"Inspect {selected}", on_click=inspect)
    if review.snapshot.review_required:
        st.warning("Assignments requiring dispatcher review")
        st.dataframe([r.model_dump() for r in review.snapshot.review_required], hide_index=True)
    if review.notices:
        with st.expander("Driver and customer notice drafts"):
            st.dataframe([n.model_dump() for n in review.notices], hide_index=True)
    if day:
        st.write("External commitments")
        st.dataframe([trip_row(k, t, t["status"].capitalize()) for k, t in review.snapshot.commitments.items()],
                     hide_index=True)


def orders_panel(run, review, plan, blockers):
    source = run.source_for(review.snapshot)
    orders = {o.order_id: o for o in review.snapshot.orders}
    query = st.text_input("Find order or customer", key="order_search").strip().casefold()
    matches = [k for k in orders if query in k.casefold() or
               query in str(source["orders"][k].get("customer", "")).casefold()]
    if not matches:
        st.info("No orders match this search.")
        return
    key = st.selectbox("Inspect order", matches, key="inspected_order")
    order = orders[key]
    inputs = source["orders"][key]
    customer = inputs.get("customer")
    if customer:
        related = [k for k in orders if source["orders"][k].get("customer") == customer]
        st.write(f"Customer {customer} · Orders {', '.join(related)}")
    st.write(f"Original SLA {clock(order.sla_minute)} · Receiving "
             f"{clock(order.receiving_start_minute)}–{clock(order.receiving_end_minute)} · "
             f"Late consent {'yes' if order.late_allowed else 'no'} · Mandatory {'yes' if order.mandatory else 'no'}")
    st.caption(" · ".join(f"{sku} × {quantity}" for sku, quantity in inputs["sku"].items()))
    if terms := inputs.get("finance"):
        st.caption(f"Unserved outcome: {terms['unscheduled_outcome']} · Missed fee {money(terms['missed_penalty'])} · "
                   f"Late fee {money(inputs.get('late_cost', 0))}")
    if plan and (plan.plan_id, key) in blockers:
        st.write("Candidate constraints for this plan")
        st.dataframe([{"Trip": t["trip_id"], "Candidate loss": money(t["cost_rm"]),
                       "Constraint": ", ".join(t["reasons"]) or "Eligible alternative"}
                      for t in blockers[plan.plan_id, key]], hide_index=True)
    if plan:
        st.write("Projected order ledger")
        ledger = order_ledger(inputs, source["trips"].get(plan_choices(plan).get(key)))
        st.table([{"Line": k.replace("_", " "), "Amount": money(v)} for k, v in ledger.items() if k != "outcome"])
    if isinstance(review.snapshot, DaySnapshot):
        state = review.snapshot.order_states[key]
        st.write(f"Order status · {state['status']}")
        if state["realised_rm"]:
            st.table([{"Realised line": k.replace("_", " "), "Amount": money(v)} for k, v in state["realised_rm"].items()])
        if plan and plan.decision_evidence.get(key):
            with st.expander("Decision evidence"):
                st.json(plan.decision_evidence[key])
        st.write("Order history")
        st.dataframe([{"Time": clock(e["minute"]), "Event": e["kind"], "Reason": e.get("reason", "")}
                      for e in review.snapshot.history if e["order_id"] == key], hide_index=True)
        return
    history = []
    for record in run.history:
        snap = record.snapshot
        if snap.version > review.snapshot.version:
            break
        item = next((o for o in snap.orders if o.order_id == key), None)
        if item:
            fixed = {a.order_id: a.trip_id for a in snap.fixed_approvals}
            history.append({"Time": clock(snap.current_minute), "Version": snap.version, "Action": record.label,
                            "Window end": clock(item.receiving_end_minute), "Approved trip": fixed.get(key, "—"),
                            "CP-SAT trip": plan_choices(record.plans.optimized).get(key, "—")})
    st.write("Order history")
    st.dataframe(history, hide_index=True)
    if st.session_state.position is None and review is run.history[-1]:
        def edit_window():
            st.session_state.workspace = "Change inputs"
            st.session_state.edit_kind = "Customer window"
            st.session_state.edit_order = key

        st.button(f"Review receiving window for {key}", on_click=edit_window)


def depot_panel(run, review):
    snap = review.snapshot
    source = run.source_for(snap)
    hub = st.selectbox("Depot", list(snap.access_state))
    access = snap.access_state[hub]
    st.write(f"Inbound {'open' if access.inbound else 'closed'} · Outbound {'open' if access.outbound else 'closed'}")
    arrivals = list(source.get("replenishments", []))
    for entry in snap.confirmed_changes:
        if isinstance(entry.change, Replenishment):
            _, depot, sku = entry.change.resource_id.split(":", 2)
            arrivals.append(dict(hub=depot, sku=sku, quantity=entry.change.quantity,
                                 minute=entry.change.effective_minute, confirmed=True))
    bookings = list(source["reservations"].items())
    for a in snap.fixed_approvals:
        trip = source["trips"][a.trip_id]
        bookings.append((a.order_id, {**trip, "sku": source["orders"][a.order_id]["sku"]}))
    bookings = [(k, t) for k, t in bookings if t["hub"] == hub]
    stock = []
    for sku, opening in source["hubs"][hub]["stock"].items():
        received = sum(r["quantity"] for r in arrivals if r["hub"] == hub and r["sku"] == sku
                       and r["confirmed"] and r["minute"] <= snap.current_minute)
        loaded = sum(t["sku"].get(sku, 0) for _, t in bookings if t["start"] <= snap.current_minute)
        reserved = sum(t["sku"].get(sku, 0) for _, t in bookings if t["start"] > snap.current_minute)
        on_hand = opening + received - loaded
        stock.append({"SKU": sku, "On hand": on_hand, "Reserved for later loads": reserved,
                      "Available now": max(0, on_hand - reserved)})
    if isinstance(snap, DaySnapshot):
        stock = [{"SKU": sku, "On hand": r["on_hand"], "Reserved for later loads": r["reserved"],
                  "Available now": r["available"]} for sku, r in snap.inventory[hub].items()]
    st.dataframe(stock, hide_index=True)
    incoming = [{"SKU": r["sku"], "Cartons": r["quantity"], "Due": clock(r["minute"]),
                 "Status": "Confirmed" if r["confirmed"] else "Estimate"} for r in arrivals
                if r["hub"] == hub and r["minute"] > snap.current_minute]
    if incoming:
        st.write("Upcoming receipts")
        st.dataframe(incoming, hide_index=True)
    bays = [{"Bay": bay, "Cartons/min": slot.get("cartons_per_minute"), "Occupied by": ", ".join(
        k for k, t in bookings if t["slot"] == bay and t["start"] <= snap.current_minute < t["depart"]
    ) or "—"} for bay, slot in source["availability"]["slot"].items() if slot["hub"] == hub]
    st.write("Bay calendar")
    if isinstance(snap, DaySnapshot):
        for bay in bays:
            bay["Status"] = "Open" if snap.bay_open[bay["Bay"]] else "Closed"
    st.dataframe(bays, hide_index=True)


def finance_panel(run, review, plan):
    snap = review.snapshot
    source = run.source_for(snap)
    if isinstance(snap, DaySnapshot):
        st.subheader("Realised finance")
        outcomes = execution_ledger(snap.planning_source)
        revenue, contribution, charges = st.columns(3)
        revenue.metric("Earned revenue", money(snap.realised_rm["earned_revenue"]))
        contribution.metric("Order contribution", money(snap.realised_rm["order_contribution"]))
        charges.metric("Trip charges", money(snap.realised_rm["trip_charges"]))
        counts = outcomes["counts"]
        st.caption(f"{counts.get('on_time', 0)} delivered on time · {counts.get('late', 0)} delivered late · "
                   f"{counts.get('cancelled', 0)} cancelled")
        rows = []
        for key, state in snap.order_states.items():
            outcome = outcomes["orders"][key]
            rows.append({"Order": key, "Status": outcome["status"], "Service": clock(outcome["service_minute"]),
                         **{line.replace("_", " "): money(state["realised_rm"].get(line, 0)) for line in snap.realised_rm}})
        st.dataframe(rows, hide_index=True)
    if plan:
        assignments = plan_choices(plan)
        rows = []
        for order in review.snapshot.orders:
            key = order.order_id
            ledger = order_ledger(source["orders"][key], source["trips"].get(assignments.get(key)))
            rows.append({"Order": key, **{k: money(v) if k != "outcome" else v for k, v in ledger.items()}})
        st.write("Projected amounts by order")
        st.dataframe(rows, hide_index=True)
        if plan.ledger_rm:
            st.table([{k: money(v) for k, v in plan.ledger_rm.items() if k != "committed"}])
    st.write("External commitments")
    st.dataframe([{**trip_row(k, source["reservations"][k], "Committed"), "Committed cost": money(v)}
                  for k, v in review.snapshot.committed_costs_rm.items()], hide_index=True)
