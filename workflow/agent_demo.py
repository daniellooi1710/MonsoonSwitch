"""Run the synthetic workflow demo, optionally with a live OpenAI tool trace."""

import argparse
from datetime import datetime

from agent import ExtractionError, IncidentDraft, ReportContext, interpret_message
from agent.orchestration import run_agent

from .demo import SAMPLE_CLOSURE_REPORT
from .planning_tools import PlanningTools, diff_plans
from .shared import SharedDispatch
from .store import StaleSnapshotError


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use the configured OpenAI API for extraction and tools.")
    args = parser.parse_args()
    failed = False
    workflow = SharedDispatch("micro")
    try:
        normal = workflow.current_snapshot()
        draft = IncidentDraft(hub_id="A", event_type="restriction", access_direction="inbound",
                              effective_minute=500, reported_minute=500, reopening_estimate_minute=720,
                              reopening_certainty="tentative", evidence=SAMPLE_CLOSURE_REPORT)
        if args.live:
            context = ReportContext(hub_ids=tuple(normal.access_state),
                                    reported_at=datetime.fromisoformat("2026-12-05T08:20:00+08:00"))
            try:
                extracted = interpret_message(SAMPLE_CLOSURE_REPORT, context)
                print("Live extraction", extracted.model_dump_json())
                display_fields = {"evidence", "questions"}
                if extracted.model_dump(exclude=display_fields) == draft.model_dump(exclude=display_fields) and not extracted.questions:
                    draft = extracted
                else:
                    failed = True
                    print("Live extraction differed from the reviewed sample. Continuing with the manual demo draft.")
            except ExtractionError as error:
                failed = True
                print(error)

        closed = workflow.confirm_event(draft, expected_version=normal.version)
        print(f"Simulated eligible trip options before and after closure: {len(normal.trips)} -> {len(closed.trips)}.")
        print(f"Tentative reopening at minute {draft.reopening_estimate_minute} adds zero capacity.")
        planning = PlanningTools(workflow)
        comparison = planning.compare_plans(closed.version, planning.policy)
        print(f"Simulated closure costs: greedy RM{comparison.greedy.totals.total_cost_rm}, "
              f"optimized RM{comparison.optimized.totals.total_cost_rm}.")
        chosen = comparison.optimized
        approved = workflow.approve_plan(chosen, closed.version)

        reopening = IncidentDraft(hub_id="A", event_type="reopening", access_direction="inbound",
                                  effective_minute=635, reported_minute=635, evidence="Akses masuk Hub A sudah pulih.")
        planning = PlanningTools(workflow, scenarios={"reopen_at_1035": reopening})
        if args.live:
            run = run_agent(
                "Check the actual snapshot, test the authorized reopen_at_1035 scenario, and draft notices for the approved plan.",
                planning, approved_plan_ids=(chosen.plan_id,),
            )
            print("Live Responses trace", [item.model_dump() for item in run.trace])
            completed_tools = {item.tool for item in run.results}
            if run.status != "completed" or not {"simulate_scenario", "draft_updates"} <= completed_tools:
                failed = True
                print(run.message or "Live run did not return both the what-if and notice drafts.")
        hypothetical = planning.simulate_scenario(approved.version, "reopen_at_1035")
        assert workflow.current_snapshot() == approved
        print(f"What-if gained {hypothetical['added']} while the actual snapshot stayed at version {approved.version}.")

        restored = workflow.confirm_event(reopening, expected_version=approved.version)
        assert restored.fixed_approvals == approved.fixed_approvals
        replan = PlanningTools(workflow).compare_plans(restored.version, planning.policy).optimized
        print(f"Simulated reopened cohort cost: RM{replan.totals.total_cost_rm}, "
              f"with RM{replan.totals.new_assignment_cost_rm} for the new assignment.")
        try:
            workflow.approve_plan(chosen, closed.version)
        except StaleSnapshotError:
            print("Stale approval rejected.")
        else:
            raise AssertionError("Accepted an approval from the old snapshot.")
        workflow.approve_plan(replan, restored.version)
        print("Reopening diff", diff_plans(chosen, replan).model_dump_json())
        print("Notice drafts", [notice.model_dump() for notice in workflow.draft_updates(replan.plan_id)])
    finally:
        workflow.close()
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
