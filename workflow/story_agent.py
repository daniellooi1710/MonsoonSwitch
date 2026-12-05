"""Read-only investigation of the driver's evidence against the real planning backend."""

from datetime import datetime, timedelta

from agent import ExtractionError, LOCAL_ZONE, ReportContext, interpret_message
from agent.orchestration import run_agent

from .planning_tools import PlanningTools


WEST_QUESTION = "Can Depot A confirm whether trucks can enter or leave through the west gate?"


def investigate(workflow, report, *, live, client=None):
    snapshot = workflow.current_snapshot()
    east = report.access_draft(gate="A-east")
    draft = east.model_copy(update={"questions": [WEST_QUESTION]})
    extraction_source = "deterministic"
    agent_status = "offline"
    if live:
        context = ReportContext(
            reported_at=datetime(2026, 12, 5, tzinfo=LOCAL_ZONE) + timedelta(minutes=report.reported_minute),
            hub_ids=tuple(snapshot.access_state),
            gates_by_hub={hub: tuple(gates) for hub, gates in snapshot.gate_access.items()},
        )
        try:
            draft = interpret_message(report.text, context, client=client)
            extraction_source = "live"
        except ExtractionError:
            pass
    scenarios = {"east_only": east, "whole_depot": report.access_draft()}
    tools = PlanningTools(workflow, snapshot=snapshot, draft=draft, scenarios=scenarios)
    calls = []
    if live:
        run = run_agent("Inspect the active draft and the uncertainty about A-west. Call simulate_scenario "
                        "for each authorized closure before the dispatcher acts.", tools,
                        report=report.text, client=client)
        agent_status = run.status
        results = {item.step: item.data for item in run.results}
        for item in run.trace:
            calls.append({**item.model_dump(), "source": "live", "result": results.get(item.step)})

    def missing_call(name, args):
        result = getattr(tools, name)(**args)
        calls.append({"step": len(calls) + 1, "tool": name, "source": "deterministic",
                      "status": "ok", "arguments": args, "result": result})

    if not any(c["tool"] == "inspect_impact" and c["status"] == "ok" for c in calls):
        missing_call("inspect_impact", {"event_draft": "current_draft"})
    simulated = {c["result"]["proposed_change"] for c in calls
                 if c["tool"] == "simulate_scenario" and c["status"] == "ok"}
    for name in scenarios:
        if name not in simulated:
            missing_call("simulate_scenario", {"version": snapshot.version, "proposed_change": name})
    sources = {extraction_source, *(c["source"] for c in calls if c["status"] == "ok")}
    west_question = next((q for q in draft.questions if "west" in q.lower() or "barat" in q.lower()), None)
    return {"source": next(iter(sources)) if len(sources) == 1 else "mixed",
            "extraction_source": extraction_source, "agent_status": agent_status,
            "interpretation": draft.model_dump(), "clarification": west_question or WEST_QUESTION,
            "clarification_source": extraction_source if west_question else "story policy",
            "snapshot_version": snapshot.version, "calls": calls}
