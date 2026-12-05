# Monsoon Switch

Help a Selangor wholesale dispatcher recover deliveries when a depot loses access. The one-day MVP uses synthetic data, Asia/Kuala_Lumpur local time and single-order direct trips. A dispatcher confirms operational events and approves a plan.

## Integration sequence

1. Confirm a manual closure, build a versioned snapshot and compare real greedy and CP-SAT plans after independent validation.
2. Approve against the exact snapshot version. Confirm restored access, replan pending orders and show which approved assignments carried forward.
3. Add structured Malay and English incident extraction, bounded Responses API tool calling, isolated what-if scenarios and draft communications after approval. Preserve manual operation.

## Planning and financial rules

- Respect confirmed access, receiving windows, late-delivery permission, stock at loading time, payload limits, shifts, truck and driver occupancy, and loading bay capacity. Reserve fixed assignments exactly once. Tentative reopening adds zero capacity. Keep the original SLA for service reporting.
- Allow explicitly unassigned orders and surface mandatory misses. Prioritise mandatory on-time service, then economic loss, then assignment changes and extra trips.
- Compare both planners on the same snapshot and cohort. Account for incremental trip costs, penalties, lost contribution and other outcome costs without double counting. Report protected revenue and margin separately. Keep committed costs separate.
- The micro-fixture expects RM75 greedy and RM53 optimised at closure. Confirmed reopening gives RM44 for the original cohort, with RM6 attributable to the added trip. The primary demo uses a seeded two-depot dataset and reports actual checked results.

## Release checks

Verify a clean install and launch, the micro-fixture results, checked baseline and solver results on two depots, actual agent tool calls, unchanged state after ambiguous reports and hypotheticals, stale approval rejection, preserved locked routes, reopening differences and draft communications. Label financial and delivery outcomes as simulated.

## Draft integration handoffs

| Owner | Proposed handoff |
| --- | --- |
| Report extraction | `extract(report: str) -> IncidentDraft` |
| Snapshot assembly | `build_snapshot(event: IncidentDraft, approved: tuple[Assignment, ...]) -> PlanningSnapshot` |
| Planning | `greedy(snapshot: PlanningSnapshot) -> PlanResult` and `optimise(snapshot: PlanningSnapshot) -> PlanResult` |
| Independent checker | `validate(snapshot: PlanningSnapshot, plan: PlanResult) -> tuple[str, ...]` returns validation errors |

Agree on feasibility inputs, assignment locks and cohort cost accounting before integrating. Use integer RM and integer minutes after midnight. The model extracts fields. Planning code computes routes and costs. The checker uses shared contracts and performs independent validation.

See [demo setup and rehearsal](docs/demo.md).
