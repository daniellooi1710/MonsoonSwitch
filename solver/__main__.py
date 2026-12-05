"""Run a simulated recovery scenario and print its PlanResult as JSON."""

import argparse
import json
from dataclasses import asdict, replace

from .contracts import PlanningPolicy, PlanStatus
from .demo import demo_snapshot
from .example import three_order_snapshot
from .planner import solve


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", nargs="?", default="closure",
                        choices=("closure", "reopened", "tentative", "normal", "disrupted"))
    parser.add_argument("--seconds", type=float, default=5.0, help="Time budget shared by the solve stages")
    parser.add_argument("--candidate-limit", type=int, help="Maximum eligible candidates retained per order")
    parser.add_argument("--summary", action="store_true", help="Omit per-order records from stdout")
    args = parser.parse_args()
    if args.scenario in {"normal", "disrupted"}:
        snapshot = demo_snapshot(args.scenario)
    else:
        snapshot = three_order_snapshot(args.scenario)
    if args.candidate_limit is not None:
        snapshot = replace(snapshot, max_candidates_per_order=args.candidate_limit)
    plan = solve(snapshot, PlanningPolicy(time_limit_seconds=args.seconds))
    payload = asdict(plan)
    if args.summary:
        del payload["decisions"], payload["fixed_approvals"]
    print(json.dumps(payload, indent=2))
    return int(plan.status == PlanStatus.NO_RESULT)


if __name__ == "__main__":
    raise SystemExit(main())
