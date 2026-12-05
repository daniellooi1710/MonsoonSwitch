"""Play the same Story API as the dashboard and optionally save a compact, reproducible trace."""

import argparse
import json
from contextlib import closing
from pathlib import Path

from .story import StoryRun


def trace_row(view):
    row = {key: view[key] for key in ("run_id", "step", "chapter", "minute", "snapshot_version",
                                      "recommended_plan_id", "approved_plan_ids", "agent_source", "finance")}
    row["fixed_trips"] = len(view["fixed_assignments"])
    row["finance"] = {k: view["finance"][k] for k in
                      ("earned_so_far", "remaining_forecast", "projected_close", "change_from_opening")}
    if view["chapter"] == "driver_report":
        investigation = view["investigation"]
        row.update(agent_status=investigation["agent_status"], evidence=view["feed"][-1],
                   clarification=investigation["clarification"], calls=[])
        for call in investigation["calls"]:
            brief = {k: v for k, v in call.items() if k != "result"}
            result = call["result"]
            if result:
                brief["result"] = {k: result[k] for k in ("base_version", "eligible_before", "eligible_after",
                                                          "proposed_change", "questions") if k in result}
                if "comparison" in result:
                    optimized = result["comparison"]["optimized"]
                    brief["result"].update(cp_sat_orders=len(optimized["assignments"]),
                                           revenue_rm=optimized["ledger_rm"]["fulfilled_revenue"],
                                           modelled_loss_rm=optimized["ledger_rm"]["loss"])
            row["calls"].append(brief)
    if view["chapter"] in ("opening", "closure_confirmed", "reopening_verified"):
        fields = ("plan_id", "snapshot_version", "scheduled", "revenue_rm", "contribution_rm", "modelled_loss_rm")
        row["comparison"] = {name: {k: p[k] for k in fields} for name, p in view["comparison"].items()}
    if view["done"]:
        row["actuals"] = view["actuals"]["totals"]
        row["counts"] = view["actuals"]["counts"]
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use OpenAI extraction and tool calling when available.")
    parser.add_argument("--trace", type=Path, help="Write a compact JSON trace of this execution.")
    args = parser.parse_args()
    trace = []
    with closing(StoryRun(live=args.live)) as run:
        view = run.chapter()
        while True:
            row = trace_row(view)
            trace.append(row)
            print(f"{row['minute'] // 60:02}:{row['minute'] % 60:02} {row['chapter']} "
                  f"v{row['snapshot_version']} | {row['fixed_trips']} approved | "
                  f"RM{row['finance']['earned_so_far']['revenue_rm']:,} earned")
            if "calls" in row:
                print(f"  Investigation: {row['agent_source']} (model status: {row['agent_status']})")
            if view["done"]:
                break
            view = run.next_step(run_id=run.run_id, expected_step=view["step"])
    if args.trace:
        args.trace.write_text(json.dumps(trace, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
