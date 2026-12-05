"""Versioned, private 36-order Story session for dashboard timers and headless playback."""

import sqlite3
from contextlib import closing
from copy import deepcopy
from dataclasses import asdict
from threading import RLock

from data.flood_story import closing_minute, story_snapshot

from .day_execution import balances
from .planning_tools import PlanningTools
from .shared import FixtureDispatch
from .store import StaleSnapshotError, WorkflowError
from .story_agent import investigate
from .story_execution import (
    advance_day, apply_approvals, chapter_finance, decision_rows, execution_source, plan_view, projected_amounts, start_day,
)
from .story_feed import FLOOD_FEED, ordered_feed


class _StoryStore(FixtureDispatch):
    def clock(self, minute):
        with self._write():
            version, state = self._load()
            if minute < state.current_minute:
                raise WorkflowError("Story time must move forward.")
            if minute == state.current_minute:
                return self._snapshot(version, state)
            return self._save(version + 1, state.model_copy(update={"current_minute": minute}))


def _checked_comparison(store):
    tools = PlanningTools(store)
    pair = tools.compare_plans(tools.snapshot.version, tools.policy)
    if pair.recommendation is not None:
        return pair, pair.recommendation
    raise WorkflowError(f"No checked recommendation for this chapter: {pair.errors}")


def _drafts(store, day, selected, previous):
    result = PlanningTools(store).draft_updates(selected.plan_id)
    notices = result["notices"]
    covered = {n["order_id"] for n in notices}
    before = {a.order_id: a.trip_id for a in previous.assignments}
    after = {a.order_id: a.trip_id for a in selected.assignments}
    for key in sorted(before.keys() | after.keys()):
        trip_id = after.get(key)
        if key in covered or trip_id == before.get(key):
            continue
        trip = day["source"]["trips"].get(trip_id)
        if trip:
            arrival = f"{trip['arrive'] // 60:02}:{trip['arrive'] % 60:02}"
            customer = f"Dispatch has reserved order {key} for arrival at {arrival}."
            driver = f"Collect order {key} at Depot {trip['hub']} on trip {trip_id}."
            bm_customer = f"Pesanan {key} dijadualkan tiba pada {arrival}."
            bm_driver = f"Ambil pesanan {key} di Depot {trip['hub']} untuk perjalanan {trip_id}."
        else:
            customer = f"Order {key} is awaiting a replacement trip. Dispatch will confirm a new arrival."
            driver = f"Order {key} has no approved trip. Hold loading until dispatch confirms."
            bm_customer = f"Pesanan {key} menunggu perjalanan gantian. Kami akan mengesahkan waktu tiba."
            bm_driver = f"Perjalanan untuk pesanan {key} belum diluluskan. Tunggu pengesahan sebelum memuat."
        for audience, en, bm in (("customer", customer, bm_customer), ("driver", driver, bm_driver)):
            notices.append({"order_id": key, "trip_id": trip_id, "audience": audience, "english": en, "malay": bm})
    return result


class StoryRun:
    """Keep one instance per presenting session. Never pass in a Manual store."""

    def __init__(self, *, live=True, client=None, feed=FLOOD_FEED):
        report, closure, estimate, reopening = ordered_feed(feed)
        self._lock = RLock()
        self._store = _StoryStore("main")
        self._live, self._client = live, client
        snap = self._store.current_snapshot()
        self.run_id = snap.scenario_id
        self._day = start_day(story_snapshot(snap.current_minute), snap)
        self._steps = [
            ("driver_report", report.reported_minute, report),
            ("closure_confirmed", closure.reported_minute, closure),
            ("closure_approved", closure.reported_minute, None),
            ("reopening_estimated", estimate.reported_minute, estimate),
        ]
        if estimate.reported_minute < estimate.effective_minute < reopening.reported_minute:
            self._steps.append(("awaiting_verification", estimate.effective_minute, None))
        self._steps.extend([
            ("reopening_verified", reopening.reported_minute, reopening),
            ("recovery_approved", reopening.reported_minute, None),
        ])
        for minute in sorted({row["minute"] for row in self._day["source"]["replenishments"]
                              if row["confirmed"] and row["minute"] > snap.current_minute}):
            self._steps.append(("stock_receipt", minute, None))
        afternoon = self._day["source"]["trips"]["B-O31"]["start"]
        if afternoon > reopening.reported_minute:
            self._steps.append(("afternoon_dispatch", afternoon, None))
        self._steps.sort(key=lambda step: step[1])
        self._steps.append(("day_closed", closing_minute(self._day["source"]), None))
        self._comparison, self._selected = _checked_comparison(self._store)
        self._previous = self._selected
        self._opening = plan_view(self._selected, projected_amounts(self._selected.ledger_rm))
        self._chapters = []
        self._chapters.append(self._view("opening", "Pin the opening forecast before dispatch authorizes any trips.",
                                         [], None, [], 0))

    def chapter(self, index=None):
        """Read a detached chapter result. Replaying past chapters cannot advance the run."""
        with self._lock:
            if index is None:
                index = len(self._chapters) - 1
            if type(index) is not int or not 0 <= index < len(self._chapters):
                raise ValueError("Select a published chapter index.")
            return deepcopy(self._chapters[index])

    def next_step(self, *, run_id, expected_step):
        """A duplicate timer gets its original successor. The cursor is independent of playback speed."""
        with self._lock:
            if run_id != self.run_id or type(expected_step) is not int or not 0 <= expected_step < len(self._chapters):
                raise StaleSnapshotError("Use the run ID and step from the displayed Story chapter.")
            if expected_step + 1 < len(self._chapters):
                return self.chapter(expected_step + 1)
            if expected_step == len(self._steps):
                return self.chapter()
            # Confirmation/approval and publication form one tick even if a later projection fails.
            saved = self._day, self._comparison, self._selected, self._previous
            with closing(sqlite3.connect(":memory:")) as checkpoint:
                self._store._db.backup(checkpoint)
                self._day = deepcopy(self._day)
                try:
                    view = self._advance(*self._steps[expected_step])
                except BaseException:
                    checkpoint.backup(self._store._db)
                    self._day, self._comparison, self._selected, self._previous = saved
                    raise
            self._chapters.append(view)
            return self.chapter()

    def _advance(self, chapter, minute, message):
        prior = self._chapters[-1]
        snap = self._store.clock(minute)
        start = len(self._day["history"])
        advance_day(self._day, minute, snap.version)
        feed = [*prior["feed"], asdict(message)] if message else prior["feed"]
        investigation, drafts = prior["investigation"], prior["draft_batches"]
        if chapter == "driver_report":
            investigation = investigate(self._store, message, live=self._live, client=self._client)
            reason = "The driver saw flooding at A-east. Compare both possibilities and ask the depot about A-west."
        elif chapter in ("closure_confirmed", "reopening_verified"):
            snap = self._store.confirm_event(message.access_draft(), expected_version=snap.version)
            self._previous = self._selected
            self._comparison, self._selected = _checked_comparison(self._store)
            reason = ("The depot confirmed both gates closed. Compare both checked plans at this version."
                      if chapter == "closure_confirmed" else
                      "The depot verified access. Protect existing approvals and replan eligible open orders.")
        elif chapter in ("closure_approved", "recovery_approved"):
            snap = self._store.approve_plan(self._selected, self._selected.snapshot_version)
            self._day["version"] = snap.version
            apply_approvals(self._day, snap, self._selected.plan_id)
            advance_day(self._day, minute, snap.version)
            drafts = [*drafts, _drafts(self._store, self._day, self._selected, self._previous)]
            chosen = self._selected
            other = self._comparison.optimized if chosen.strategy == "greedy" else self._comparison.greedy
            if chosen.totals.mandatory_misses != other.totals.mandatory_misses:
                basis = "it has fewer mandatory misses"
            elif chosen.totals.total_cost_rm != other.totals.total_cost_rm:
                saving = other.totals.total_cost_rm - chosen.totals.total_cost_rm
                basis = f"it projects RM{saving} less loss with the same number of mandatory misses"
            else:
                basis = "both plans tie on mandatory misses and modelled loss, and the policy selects greedy"
            reason = f"Story dispatch approved {chosen.strategy} because {basis}."
        else:
            reason = {
                "reopening_estimated": "The depot gave an estimate. Keep both gates closed.",
                "awaiting_verification": "The estimated time has passed. Dispatch still needs verified access.",
                "stock_receipt": "Post the confirmed stock receipt and execute approved work due by this minute.",
                "afternoon_dispatch": "Follow the approved B0 loading slot and its customer's delivery promise.",
                "day_closed": "All approved trucks have returned and outstanding receiving windows have expired.",
            }[chapter]
        return self._view(chapter, reason, feed, investigation, drafts, start)

    def _view(self, chapter, reason, feed, investigation, drafts, start):
        snap = self._store.current_snapshot()
        baseline = self._chapters[0]["finance"] if self._chapters else None
        ledger, finance = chapter_finance(self._day, snap, feed, self._selected, baseline)
        fixed = {a.order_id: a.trip_id for a in snap.fixed_approvals}
        if chapter in ("opening", "closure_confirmed", "reopening_verified"):
            decision_source = execution_source(self._day, snap, feed)
            strategies = {}
            for plan in (self._comparison.greedy, self._comparison.optimized):
                view = plan_view(plan, self._opening)
                view["orders"] = decision_rows(decision_source, view, self._opening)
                strategies[plan.strategy] = view
            previously_approved = fixed.copy()
        else:
            strategies = self._chapters[-1]["comparison"]
            previously_approved = self._chapters[-1]["previously_approved"]
        affected = set(snap.affected_order_ids)
        if chapter == "driver_report":
            affected = {key for c in investigation["calls"] if c["tool"] == "simulate_scenario" and c["status"] == "ok"
                        for key, _ in c["result"]["removed"]}
        source = self._day["source"]
        return {
            "run_id": self.run_id, "step": len(self._chapters), "chapter": chapter, "done": chapter == "day_closed",
            "minute": snap.current_minute, "snapshot_version": snap.version, "reason": reason,
            "agent_source": investigation["source"] if investigation else None, "feed": feed,
            "investigation": investigation, "affected_order_ids": sorted(affected),
            "gate_access": {hub: {gate: state.model_dump() for gate, state in gates.items()}
                            for hub, gates in snap.gate_access.items()},
            "opening": self._opening, "comparison": strategies, "recommended_plan_id": self._selected.plan_id,
            "fixed_assignments": fixed, "approved_plan_ids": [b["approved_plan_id"] for b in drafts],
            "orders": source["orders"], "trips": source["trips"], "inventory": balances(self._day),
            "reservations": source["reservations"], "fleet": source["fleet"], "availability": source["availability"],
            "previously_approved": previously_approved, "chapter_count": len(self._steps) + 1,
            "draft_batches": drafts, "actuals": ledger, "finance": finance,
            "history": list(self._day["history"]), "events_this_step": self._day["history"][start:],
        }

    def close(self):
        with self._lock:
            self._store.close()
