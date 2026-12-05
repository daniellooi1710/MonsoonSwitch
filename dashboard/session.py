"""Session-scoped review of checked workflow snapshots."""

from dataclasses import dataclass, field

from data import dispatch_day_script, load_scenario
from workflow import DayEvent, SharedDispatch, WorkflowError
from workflow.day_events import DaySnapshot
from workflow.models import PlanningSnapshot, ScenarioChange
from workflow.planning_tools import PlanComparison, PlanningTools
from workflow.shared import FixtureDispatch, _scenario
from workflow.store import IncidentWorkflow


GUARANTEED_ORDER = {"micro": "F", "smoke": "O05"}
MISSED_SLOT_FEE_RM = 300


class GuaranteedSlotDispatch(FixtureDispatch):
    """Initialise the shared planners and independent checker with this rehearsal's terms."""

    def __init__(self, source):
        self._source = source
        IncidentWorkflow.__init__(self, _scenario(source), checker=self._independent_check)


@dataclass
class Review:
    snapshot: PlanningSnapshot
    plans: PlanComparison
    label: str
    blockers: dict[tuple[str, str], list]
    notices: tuple = ()

    @property
    def recommendation(self):
        greedy, optimized = self.plans.greedy, self.plans.optimized
        if self.plans.errors or not greedy or not optimized:
            return None
        # Keep the Manual walkthrough's CP-SAT preference for a policy tie.
        def score(plan):
            return plan.totals.mandatory_misses, plan.totals.total_cost_rm
        return min((optimized, greedy), key=score)


@dataclass
class Preview:
    base_version: int
    change: ScenarioChange | DayEvent
    label: str
    plans: PlanComparison
    snapshot: PlanningSnapshot


@dataclass
class DispatchSession:
    dataset: str
    guaranteed_slot: bool = False
    history: list[Review] = field(default_factory=list, init=False)
    preview: Preview | None = field(default=None, init=False)

    def __post_init__(self):
        self.source = load_scenario(self.dataset)
        self.script = dispatch_day_script() if self.dataset == "dispatch_day" else load_scenario(self.dataset, minute=1439)["events"]
        if self.guaranteed_slot:
            order = self.source["orders"][GUARANTEED_ORDER[self.dataset]]
            if "finance" in order:
                order["finance"]["missed_penalty"] += MISSED_SLOT_FEE_RM
            else:
                order["unscheduled_cost"] += MISSED_SLOT_FEE_RM
            self.store = GuaranteedSlotDispatch(self.source)
        else:
            self.store = SharedDispatch(self.dataset)
        self.record("Opening")
        if self.dataset == "dispatch_day":
            flood_report = next(e for e in self.script if e["id"] == "close-a2")
            self.record("Flood report received", snapshot=self.store.advance_to(flood_report["reported_minute"]))

    def source_for(self, snapshot):
        return snapshot.planning_source if isinstance(snapshot, DaySnapshot) else self.source

    def review(self, snapshot, label, notices=()):
        tools = PlanningTools(self.store, snapshot=snapshot)
        pair = tools.compare_snapshot(snapshot, tools.policy)
        blockers = {}
        for plan in (pair.greedy, pair.optimized):
            if plan:
                for order_id in plan.skipped_order_ids:
                    blockers[plan.plan_id, order_id] = tools.list_blockers(order_id, plan.plan_id)["trips"]
        return Review(snapshot, pair, label, blockers, notices)

    def record(self, label, notices=(), snapshot=None):
        self.history.append(self.review(snapshot or self.store.current_snapshot(), label, notices))
        self.preview = None

    def preview_change(self, change, label, version):
        before = self.store.current_snapshot()
        if before.version != version:
            raise WorkflowError("Refresh the live comparison before previewing a change.")
        after = self.store.simulate_scenario(before, change)
        plans = PlanningTools(self.store, snapshot=after).compare_snapshot(after, "mandatory_first")
        self.preview = Preview(version, change, label, plans, after)

    def confirm_preview(self):
        preview = self.preview
        if preview is None:
            raise WorkflowError("Preview the change before confirming it.")
        self.store.confirm_change(preview.change, expected_version=preview.base_version)
        self.record(preview.label)

    def approve(self, review, plan):
        if self.preview or review is not self.history[-1] or plan is None or plan != review.recommendation:
            raise WorkflowError("Approval requires a current, checked comparison.")
        approved = self.store.approve_plan(plan, review.snapshot.version)
        notices = () if isinstance(approved, DaySnapshot) else self.store.draft_updates(plan.plan_id)
        strategy = "CP-SAT" if plan.strategy == "cp_sat" else "Greedy"
        self.record(f"Approved {strategy} plan", notices, approved)
