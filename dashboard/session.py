"""Session-scoped review of checked workflow snapshots."""

from dataclasses import dataclass, field

from data import load_scenario
from workflow import SharedDispatch, WorkflowError
from workflow.models import PlanningSnapshot, ScenarioChange
from workflow.planning_tools import PlanComparison, PlanningTools


@dataclass
class Review:
    snapshot: PlanningSnapshot
    plans: PlanComparison
    label: str
    blockers: dict[tuple[str, str], list]
    notices: tuple = ()


@dataclass
class Preview:
    base_version: int
    change: ScenarioChange
    label: str
    plans: PlanComparison
    impact: dict


@dataclass
class DispatchSession:
    dataset: str
    history: list[Review] = field(default_factory=list, init=False)
    preview: Preview | None = field(default=None, init=False)

    def __post_init__(self):
        self.source = load_scenario(self.dataset)
        self.script = load_scenario(self.dataset, minute=1439)["events"]
        self.store = SharedDispatch(self.dataset)
        self.record("Opening")

    def record(self, label, notices=()):
        tools = PlanningTools(self.store)
        snapshot = tools.snapshot
        pair = tools.compare_plans(snapshot.version, tools.policy)
        blockers = {}
        for plan in (pair.greedy, pair.optimized):
            if plan:
                for order_id in plan.skipped_order_ids:
                    blockers[plan.plan_id, order_id] = tools.list_blockers(order_id, plan.plan_id)["trips"]
        self.history.append(Review(snapshot, pair, label, blockers, notices))
        self.preview = None

    def preview_change(self, change, label, version):
        tools = PlanningTools(self.store, scenarios={"edit": change})
        impact = tools.simulate_scenario(version, "edit")
        self.preview = Preview(version, change, label, PlanComparison.model_validate(impact["comparison"]), impact)

    def confirm_preview(self):
        preview = self.preview
        if preview is None:
            raise WorkflowError("Preview the change before confirming it.")
        self.store.confirm_change(preview.change, expected_version=preview.base_version)
        self.record(preview.label)

    def approve(self, review, plan):
        pair = review.plans
        if (self.preview or review is not self.history[-1] or pair.errors or not pair.greedy
                or not pair.optimized or plan != pair.optimized):
            raise WorkflowError("Approval requires a current, checked comparison.")
        self.store.approve_plan(plan, review.snapshot.version)
        self.record("Approved CP-SAT plan", self.store.draft_updates(plan.plan_id))
