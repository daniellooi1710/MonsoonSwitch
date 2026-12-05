"""Presentation adapter for the seed-2026 workflow and its execution/finance contracts."""

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime

from agent import ExtractionError, IncidentDraft, ReportContext, interpret_message
from agent.orchestration import run_agent
from data import load_scenario
from data.finance import execution_ledger
from workflow import day_execution
from workflow.planning_tools import PlanComparison, PlanningTools
from workflow.shared import FixtureDispatch
from workflow.store import WorkflowError


@dataclass(frozen=True)
class Report:
    id: str
    minute: int
    source: str
    kind: str
    text: str


REPORTS = (
    Report("A-east-report", 500, "Driver", "Question",
           "Air banjir dah naik di pintu timur Depot A. Pintu barat masih boleh lalu?"),
    Report("A-both-closed", 500, "Depot A", "Confirmation",
           "Kedua-dua pintu Depot A ditutup. Lori tak boleh masuk atau keluar."),
    Report("A-estimate", 560, "Depot A", "Estimate",
           "Kami jangka pintu boleh dibuka semula sekitar 10:30. Belum disahkan."),
    Report("A-reopened", 635, "Depot A", "Confirmation",
           "Kedua-dua pintu Depot A sudah dibuka semula. Lori boleh masuk dan keluar."),
)
TITLES = ("Opening dispatch", "Flood reported at the east gate", "Both entrances closed",
          "Reopening estimate", "Access restored", "Afternoon deliveries", "Day close")


class StoryDispatch(FixtureDispatch):
    """Advance the private workflow clock without inventing an operational change."""

    def advance_clock(self, minute):
        with self._write():
            version, state = self._load()
            if minute < state.current_minute:
                raise WorkflowError("Story time must move forward.")
            if minute > state.current_minute:
                return self._save(version + 1, state.model_copy(update={"current_minute": minute}))
            return self._snapshot(version, state)


def access_change(report, *, gate=None, reopen=False):
    return IncidentDraft(hub_id="A", gate_id=gate, access_direction="both", evidence=report.text,
                         reported_minute=report.minute, effective_minute=report.minute,
                         event_type="reopening" if reopen else "restriction")


def investigate(store):
    report = REPORTS[0]
    changes = {"A-east only": access_change(report, gate="A-east"), "Whole depot A": access_change(report)}
    draft = changes["A-east only"].model_copy(update={"questions": ["Can trucks enter and leave through A-west?"]})
    context = ReportContext(hub_ids=("A", "B"), gates_by_hub={"A": ("A-east", "A-west")},
                            reported_at=datetime.fromisoformat("2026-12-05T08:20:00+08:00"))
    extraction = "Deterministic fallback"
    try:
        draft = interpret_message(report.text, context)
        extraction = "Live API"
    except ExtractionError:
        pass
    tools = PlanningTools(store, draft=draft, scenarios=changes)
    agent = run_agent("Inspect the report, clarify west-gate access and simulate both authorized closures.",
                      tools, report=report.text)
    version = tools.snapshot.version
    alternatives = {}
    for label in changes:
        # The tools cache simulations requested by the live agent.
        result = tools.simulate_scenario(version, label)
        alternatives[label] = PlanComparison.model_validate(result["comparison"])
    return dict(draft=draft, extraction=extraction, agent=agent, alternatives=alternatives,
                impact=tools.inspect_impact("current_draft"))


class StoryRun:
    """Each generated chapter is retained for read-only replay."""

    def __init__(self):
        self.store = StoryDispatch("main")
        self.source = source = load_scenario("main")
        for order in source["orders"].values():
            order.setdefault("release_minute", source["minute"])
        for trip in source["trips"].values():
            # The seeded round trip returns over the same lane after service.
            trip["service_end"] = trip["end"] - source["travel"][trip["hub"]][
                source["orders"][trip["order"]]["customer"]]["minutes"]
        for index, receipt in enumerate(source["replenishments"]):
            receipt.setdefault("id", f"main-receipt-{index}")
        self.day = dict(source=source, minute=source["minute"], version=1, orders={}, received=[], returned=[], history=[])
        for order_id in source["orders"]:
            day_execution.release(self.day, order_id, f"release:{order_id}")
        close = max(max(trip["end"] for trip in source["trips"].values()),
                    max(order["window"][1] + 1 for order in source["orders"].values()))
        self.minutes = (source["minute"], *(r.minute for r in REPORTS), 800, close)
        self.chapters = []
        self.notices = []
        self.investigation = None
        self.advance(0)

    def advance(self, index):
        if index < len(self.chapters):
            return self.chapters[index]
        if index != len(self.chapters) or index >= len(TITLES):
            raise WorkflowError("Generate Story chapters in order.")
        minute = self.minutes[index]
        snap = self.store.advance_clock(minute)
        self.day["version"] = snap.version
        for at in range(self.day["minute"] + 1, minute + 1):
            self.day["minute"] = at
            day_execution.tick(self.day)
        if index == 1:
            self.investigation = investigate(self.store)
        if index in (2, 4):
            event = access_change(REPORTS[index - 1], reopen=index == 4)
            snap = self.store.confirm_event(event, expected_version=snap.version)
        before = {a.order_id: a.trip_id for a in snap.fixed_approvals}
        if index in (0, 2, 4):
            tools = PlanningTools(self.store, snapshot=snap)
            pair = tools.compare_plans(snap.version, tools.policy)
            blockers = {key: tools.list_blockers(key, pair.optimized.plan_id)["trips"]
                        for key in pair.optimized.skipped_order_ids} if pair.optimized else {}
        else:
            pair = self.chapters[-1]["pair"]
            blockers = self.chapters[-1]["blockers"]
        chosen = next((p for p in (pair.optimized, pair.greedy) if p and p.plan_id == pair.recommended_plan_id), None)
        if index in (2, 4) and chosen:
            snap = self.store.approve_plan(chosen, snap.version)
            self.day["version"] = snap.version
            for a in snap.fixed_approvals:
                if a.order_id in before:
                    continue
                self.day["orders"][a.order_id].update(status="approved", trip_id=a.trip_id,
                    trip=self.source["trips"][a.trip_id], approval_version=a.approved_version)
                day_execution.record(self.day, "approved", chosen.plan_id, a.order_id, trip_id=a.trip_id)
            self.notices.extend(self.store.draft_updates(chosen.plan_id))
            day_execution.tick(self.day)
        fixed = {a.order_id: a.trip_id for a in snap.fixed_approvals}
        actual = execution_ledger({**self.source, "fixed_assignments": fixed, "minute": minute,
                                   "history": self.day["orders"]})
        chapter = dict(snapshot=snap, pair=pair, recommended=chosen, before=before, blockers=blockers,
                       orders=deepcopy(self.day["orders"]), actual=actual, notices=tuple(self.notices),
                       history=tuple(self.day["history"]), investigation=self.investigation)
        self.chapters.append(chapter)
        return chapter
