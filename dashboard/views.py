"""Read-only views of fixture inputs and versioned workflow results."""

import streamlit as st

from data.finance import order_ledger
from workflow.models import Replenishment


def clock(minute):
    return "—" if minute is None else f"{minute // 60:02d}:{minute % 60:02d}"


def money(amount):
    return f"RM{amount:,}"


def plan_choices(plan):
    return {a.order_id: a.trip_id for a in plan.assignments} if plan else {}


def forecasts(pair):
    for col, (label, plan) in zip(st.columns(2), [("Greedy", pair.greedy), ("CP-SAT", pair.optimized)]):
        if plan:
            col.metric(f"{label} projected loss", money(plan.totals.total_cost_rm))
            col.caption(f"{plan.totals.on_time} on time · {plan.totals.late} late · "
                        f"{plan.totals.unassigned} unassigned · {plan.totals.mandatory_misses} mandatory misses")
        else:
            col.warning(f"{label} plan unavailable")
    for planner, error in pair.errors.items():
        st.error(f"{planner}: {error}")


def preview_panel(run):
    preview = run.preview
    st.subheader(f"What-if · {preview.label}")
    st.caption(f"Based on live version {preview.base_version}. Both forecasts use the edited inputs.")
    st.json(preview.change.model_dump(exclude_none=True), expanded=False)
    forecasts(preview.plans)
    old = run.history[-1].plans.optimized
    new = preview.plans.optimized
    if old and new:
        before, after = plan_choices(old), plan_choices(new)
        rows = []
        lines = []
        for order in run.history[-1].snapshot.orders:
            key = order.order_id
            old_id, new_id = before.get(key), after.get(key)
            inputs = run.source["orders"][key]
            old_lines = order_ledger(inputs, run.source["trips"].get(old_id))
            new_lines = order_ledger(inputs, run.source["trips"].get(new_id))
            if old_id != new_id or old_lines != new_lines:
                rows.append({"Order": key, "Before": old_id or "Unassigned", "After": new_id or "Unassigned",
                             "Loss before": money(old_lines["loss"]), "Loss after": money(new_lines["loss"])})
                for name, amount in new_lines.items():
                    if name != "outcome" and old_lines[name] != amount:
                        lines.append({"Order": key, "Projected line": name.replace("_", " "),
                                      "Before": money(old_lines[name]), "After": money(amount)})
        if rows:
            st.dataframe(rows, hide_index=True)
            if lines:
                with st.expander("Changed forecast lines"):
                    st.dataframe(lines, hide_index=True)
        else:
            st.info("The CP-SAT assignments and projected loss per order are unchanged.")
    impact = preview.impact
    st.caption(f"Eligible trips {impact['eligible_before']} → {impact['eligible_after']} · "
               f"Approvals at risk: {', '.join(impact['approvals_at_risk']) or 'none'}")


def trip_row(key, trip, status):
    return {"Order / booking": key, "Status": status, "Depot": trip["hub"], "Truck": trip["truck"],
            "Driver": trip["driver"], "Bay": trip["slot"], "Load": clock(trip["start"]),
            "Departure": clock(trip["depart"]), "Arrival": clock(trip["arrive"]), "Return": clock(trip["end"])}


def board(run, review, plan):
    choices = plan_choices(plan)
    fixed = {a.order_id: a.trip_id for a in review.snapshot.fixed_approvals}
    rows = []
    for order in review.snapshot.orders:
        key = order.order_id
        trip_id = choices.get(key, fixed.get(key))
        if trip_id:
            rows.append(trip_row(key, run.source["trips"][trip_id], "Approved" if fixed.get(key) == trip_id else "Proposed"))
        else:
            rows.append({"Order / booking": key, "Status": "Unassigned" if plan else "Awaiting plan"})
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


def orders_panel(run, review, plan):
    orders = {o.order_id: o for o in review.snapshot.orders}
    query = st.text_input("Find order or customer", key="order_search").strip().casefold()
    matches = [k for k in orders if query in k.casefold() or
               query in str(run.source["orders"][k].get("customer", "")).casefold()]
    if not matches:
        st.info("No orders match this search.")
        return
    key = st.selectbox("Inspect order", matches, key="inspected_order")
    order = orders[key]
    inputs = run.source["orders"][key]
    customer = inputs.get("customer")
    if customer:
        related = [k for k in orders if run.source["orders"][k].get("customer") == customer]
        st.write(f"Customer {customer} · Orders {', '.join(related)}")
    st.write(f"Original SLA {clock(order.sla_minute)} · Receiving "
             f"{clock(order.receiving_start_minute)}–{clock(order.receiving_end_minute)} · "
             f"Late consent {'yes' if order.late_allowed else 'no'} · Mandatory {'yes' if order.mandatory else 'no'}")
    st.caption(" · ".join(f"{sku} × {quantity}" for sku, quantity in inputs["sku"].items()))
    if terms := inputs.get("finance"):
        st.caption(f"Unserved outcome: {terms['unscheduled_outcome']} · Missed fee {money(terms['missed_penalty'])} · "
                   f"Late fee {money(inputs.get('late_cost', 0))}")
    if plan and (plan.plan_id, key) in review.blockers:
        st.write("Candidate constraints for this plan")
        st.dataframe([{"Trip": t["trip_id"], "Candidate loss": money(t["cost_rm"]),
                       "Constraint": ", ".join(t["reasons"]) or "Eligible alternative"}
                      for t in review.blockers[plan.plan_id, key]], hide_index=True)
    if plan:
        st.write("Projected order ledger")
        ledger = order_ledger(inputs, run.source["trips"].get(plan_choices(plan).get(key)))
        st.table([{"Line": k.replace("_", " "), "Amount": money(v)} for k, v in ledger.items() if k != "outcome"])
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
    source, snap = run.source, review.snapshot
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
    st.dataframe(bays, hide_index=True)


def finance_panel(run, review, plan):
    if plan:
        assignments = plan_choices(plan)
        rows = []
        for order in review.snapshot.orders:
            key = order.order_id
            ledger = order_ledger(run.source["orders"][key], run.source["trips"].get(assignments.get(key)))
            rows.append({"Order": key, **{k: money(v) if k != "outcome" else v for k, v in ledger.items()}})
        st.write("Projected amounts by order")
        st.dataframe(rows, hide_index=True)
        if plan.ledger_rm:
            st.table([{k: money(v) for k, v in plan.ledger_rm.items() if k != "committed"}])
    st.write("External commitments")
    st.dataframe([{**trip_row(k, run.source["reservations"][k], "Committed"), "Committed cost": money(v)}
                  for k, v in review.snapshot.committed_costs_rm.items()], hide_index=True)
