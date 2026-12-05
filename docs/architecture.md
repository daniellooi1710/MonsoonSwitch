# Dashboard integration

`app.py` keeps one `DispatchSession` per selected dataset in Streamlit session state. Each uses its own in-memory `workflow.SharedDispatch(dataset)` and seed-2026 fixture from `data.load_scenario(dataset)`. The fixture supplies depot, order, trip and booking IDs and event presets. Each session records immutable review checkpoints for playback.

- `PlanningTools(store).compare_plans(version, "mandatory_first")` runs the greedy allocator and CP-SAT on one cohort. The dashboard reads `greedy`, `optimized`, `errors`, each plan’s `assignments`, `totals`, and `ledger_rm`. It uses `list_blockers(order_id, plan_id)` for explanations and `data.finance.order_ledger(order, trip)` for the corresponding source rows.
- `PlanningTools(store, scenarios={"edit": change}).simulate_scenario(version, "edit")` produces an isolated comparison. The confirmation control submits the same typed change to `store.confirm_change(change, expected_version=version)`. A stale preview requires a fresh review.
- `store.approve_plan(plan, version)` checks and records the exact displayed CP-SAT plan. Both candidates must be present and pass checking. The dashboard reads `fixed_approvals` for the board and `store.draft_updates(plan.plan_id)` for changed customer and driver notices.
- Playback indexes the versions captured from the live workflow. Each record includes its original snapshot, checked comparison and constraint evidence. Seeking, playing and changing playback speed only move the viewing cursor. Times are local minutes after midnight and amounts are integer RM.
