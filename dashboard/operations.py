"""Presentation components for dispatch-day operations."""

from html import escape
from pathlib import Path

import altair as alt
import streamlit as st

from .views import clock, money


def operations_style():
    st.html(Path(__file__).with_name("operations.css"))


def masthead(snapshot, view):
    shift_header(len(snapshot.orders), snapshot.current_minute, snapshot.version, view)


def shift_header(order_count, minute, version, view):
    st.html(f"""
        <header class="ms-mast">
          <div><p>Monsoon Switch &nbsp;/&nbsp; Selangor operations</p><h1>Flood dispatch</h1>
          <span>Simulated dispatch day · {order_count} released orders</span></div>
          <div class="ms-clock"><b>{clock(minute)} <small>MYT</small></b>
          <span>{escape(view)} · Version {version}</span></div>
        </header>""")


def scorecard(review):
    snap = review.snapshot
    released = len(snap.order_states)
    delivered = sum(row["status"] == "delivered" for row in snap.order_states.values())
    with st.container(key="operations_scorecard"):
        service, loss, earned, margin = st.columns(4)
        service.metric("Orders delivered", f"{delivered} / {released}", border=True)
        plan = review.recommendation
        loss.metric("Projected plan loss", money(plan.totals.total_cost_rm) if plan else "Unavailable", border=True)
        earned.metric("Earned so far", money(snap.realised_rm["earned_revenue"]), border=True)
        margin.metric("Contribution so far", money(snap.realised_rm["order_contribution"]), border=True)


def depot_capacity(snapshot):
    st.subheader("Depot capacity")
    slots = snapshot.planning_source["availability"]["slot"]
    for hub, inventory in snapshot.inventory.items():
        badges = []
        for slot, details in slots.items():
            if details["hub"] == hub:
                opened = snapshot.bay_open[slot]
                badges.append(f'<span class="ms-bay {"open" if opened else "closed"}">{escape(slot)} · '
                              f'{"Open" if opened else "Closed"}</span>')
        stock = " · ".join(f"{escape(sku)} {row['available']}" for sku, row in sorted(inventory.items()))
        st.html(f'<div class="ms-depot"><strong>Depot {escape(hub)}</strong>'
                f'<div>{"".join(badges)}</div><small>Available cartons · {stock}</small></div>')


def recent_activity(snapshot):
    st.subheader("Recent activity")
    labels = {"released": "Order released", "approved": "Trip approved", "loading": "Loading started",
              "dispatched": "Truck departed", "delivered": "Delivery completed", "returned": "Truck returned",
              "cancelled": "Order cancelled", "deferred": "Order deferred", "stock_received": "Stock received",
              "reported": "Report received", "inputs_updated": "Change confirmed", "terms_changed": "Receiving terms updated"}
    entries = []
    for entry in reversed(snapshot.history):
        if entry["kind"] not in labels:
            continue
        subject = entry.get("order_id") or entry.get("hub") or entry["event_id"]
        entries.append(f'<li><time>{clock(entry["minute"])}</time><div>{labels[entry["kind"]]}'
                       f'<small>{escape(str(subject))}</small></div></li>')
        if len(entries) == 5:
            break
    if entries:
        st.html('<ol class="ms-feed">' + "".join(entries) + "</ol>")


def fleet_schedule(review):
    snap = review.snapshot
    source = snap.planning_source
    rows = []

    def add_trip(order, trip, status):
        rows.append({"Order": order, "Truck": trip["truck"], "Depot": trip["hub"], "Status": status,
                     "Start": trip["start"], "End": trip["end"], "Load": clock(trip["start"]),
                     "Return": clock(trip["end"])})

    for booking, trip in snap.commitments.items():
        add_trip(booking, trip, "External booking")
    chosen = review.recommendation
    proposed = {a.order_id: a.trip_id for a in chosen.assignments} if chosen else {}
    for order, state in snap.order_states.items():
        if state["trip"]:
            add_trip(order, state["trip"], "Committed")
        elif order in proposed:
            add_trip(order, source["trips"][proposed[order]], "Proposed")

    st.subheader("Fleet schedule")
    fleet_chart(source, snap.current_minute, rows)


def fleet_chart(source, minute, rows, selected=None):
    if not rows:
        st.caption("No truck reservations or proposals at this checkpoint.")
        return
    hours = sorted({minute for shift in source["availability"]["truck"].values() for minute in shift})
    domain = [min(minute, hours[0], *(r["Start"] for r in rows)), max(minute, hours[-1], *(r["End"] for r in rows))]
    ticks = list(range(((domain[0] + 59) // 60) * 60, domain[1] + 1, 60))
    axis = alt.Axis(title="Malaysia time", values=ticks, grid=True,
                    labelExpr="format(floor(datum.value / 60), '02d') + ':' + format(datum.value % 60, '02d')")
    base = alt.Chart(alt.Data(values=rows)).encode(
        y=alt.Y("Truck:N", title=None, scale=alt.Scale(domain=sorted(source["fleet"]))),
        x=alt.X("Start:Q", scale=alt.Scale(domain=domain, nice=False, zero=False), axis=axis),
        x2="End:Q",
        color=alt.Color("Status:N", scale=alt.Scale(scheme="tableau10"), legend=alt.Legend(title=None, orient="bottom")),
        tooltip=["Order:N", "Truck:N", "Depot:N", "Load:N", "Return:N", "Status:N"],
    )
    if selected:
        base = base.encode(opacity=alt.condition(alt.datum.Order == selected, alt.value(1.0), alt.value(0.55)))
    chart = base.mark_bar(cornerRadius=3, size=17).properties(height=max(112, len(source["fleet"]) * 24))
    cursor = alt.Chart(alt.Data(values=[{"minute": minute}])).mark_rule(
        color="#bb6528", strokeDash=[4, 3]).encode(x="minute:Q")
    chart = chart + cursor
    st.altair_chart(chart, width="stretch")
