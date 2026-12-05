# Incident intake and workflow handoff

The examples use simulated orders, resources and delivery outcomes. The temporary three-depot fixture uses whole RM for cost and integer minutes after midnight in `Asia/Kuala_Lumpur`. Pydantic models expose `model_dump(mode="json")` for the UI.

## Start with manual entry

```python
from agent import manual_draft
from workflow import confirm_event, current_snapshot, reset_scenario
from workflow.demo import sample_closure_draft

normal = reset_scenario()
draft = sample_closure_draft()  # Editable sample, independent of API access.
closed = confirm_event(draft, expected_version=normal.version)

# Once the dispatcher is ready to review a reopening report.
reopening_review = current_snapshot()
report = "Akses masuk Hub A sudah dibuka semula."
draft = manual_draft(report)
draft.hub_id = "Hub A"
draft.event_type = "reopening"
draft.access_direction = "inbound"
draft.effective_minute = 735  # 12:15 in Kuala Lumpur.

# Call after the dispatcher reviews the draft and clicks Confirm.
restored = confirm_event(draft, now_minute=735, expected_version=reopening_review.version)
```

Keep the snapshot version from when the dispatcher opened the review. Pass it as `expected_version` on confirmation to catch intervening updates. For an extracted draft, the planning clock advances to its report time when that is later than the current clock. Manual confirmation can supply the current simulation time with `now_minute`. Trip availability uses the inbound checkpoint and departure time. An inbound notice leaves outbound access as recorded. Tentative estimates appear under `snapshot.confirmed_events`.

## Enable extraction

Set `OPENAI_API_KEY` in the environment. `OPENAI_MODEL` optionally overrides the `gpt-5.4-mini` default. Pass a timezone-aware report timestamp and the fixture's known hub IDs. Supply `restricted_directions` for reopening reports that refer to existing restrictions without repeating the direction. The values are `inbound`, `outbound`, or `both`.

```python
from datetime import datetime
from agent import ExtractionError, ReportContext, interpret_message, manual_draft

context = ReportContext(
    hub_ids=tuple(reopening_review.access_state),
    reported_at=datetime.fromisoformat("2026-12-05T12:15:00+08:00"),
    restricted_directions={"Hub A": "inbound"},
)
try:
    draft = interpret_message(report, context)
except ExtractionError as error:
    extraction_message = str(error)  # Display this in the UI.
    draft = manual_draft(report, context)
```

Render the draft's nullable fields and `questions` as editable form inputs and prompts. `evidence` preserves the original Malay wording. Catch `WorkflowError` and Pydantic `ValidationError` on confirmation or approval to keep the form available for correction.

## Connect planning and approval

- Keep one `IncidentWorkflow(scenario, db_path=...)` per persistent or per-session scenario. The exported module functions use process-local SQLite. `current_snapshot()` returns the version, scenario ID, clock, directional access, confirmed events, affected/open orders, eligible trips, residual resources, fixed approvals, and assignments awaiting review. `reset_scenario()` starts a fresh run at the next version.
- Give the planner `open_orders`, eligible `trips`, `snapshot.available_resources()` and `snapshot.required_resources(trip)`. These include shared trip capacity and cumulative stock limits at loading time after a confirmed replenishment. Configure the same resource key for competing uses of stock, trucks, drivers and loading slots. `Scenario.prior_reservations` records preexisting commitments already deducted from capacity. Use `orders` to report original SLAs for the full cohort.
- Show `PlanningTools(store).compare_plans(snapshot.version, "mandatory_first")` for an API-free comparison. Keep the complete checked `PlanResult` in the UI session. On the dispatcher's **Approve** action pass it to `store.approve_plan(plan, snapshot.version)` with the original plan ID, scenario ID and version. The independent checker runs again within the same transaction as saving the approval and reservations. Existing integrations accepting assignment-only data can construct `ApprovalPlan` with the original `plan_id`, `scenario_id`, `snapshot_version`, and assignments carrying `order_id`, `trip_id`, and `arrival_minute`. Unchanged fixed assignments reserve resources once. Unassigned orders stay open.
- `confirm_event`, `confirm_change` and `request_replan` return the next snapshot with `replan_reason`. Call `confirm_change(CustomerConsent(...))`, `confirm_change(TruckDelay(...))`, or `confirm_change(Replenishment(...))` after review, passing `expected_version` and the planning clock when appropriate. A delay makes affected predefined trips unavailable until the stated truck availability. Consent updates the receiving window and late-delivery permission while retaining the original SLA. Use `request_replan(expected_version=...)` for an actual manual replan and `simulate_scenario(snapshot, change)` for an isolated hypothetical.
- Feed the returned snapshot to the planner. If an approval becomes infeasible, the workflow releases its reservation and retains the review flag until a replacement is approved. On `StaleSnapshotError`, discard displayed plan candidates and reload. Use `diff_plans(previous, new)` for changes by order and the full-cohort cost delta when the cohorts match. Use `store.draft_updates(approved_plan_id)` for English/Malay customer and driver drafts for currently valid, changed approved assignments.

## Connect the investigation agent

```python
from agent.orchestration import run_agent, tool_schemas
from workflow.planning_tools import PlanningTools

# Supply only changes the dispatcher authorized for this investigation.
tools = PlanningTools(store, draft=draft, scenarios={"reopen_at_1215": hypothetical_reopening})
run = run_agent("Compare current plans and test reopen_at_1215 if useful.", tools, report=report)
```

Create a new `PlanningTools` instance whenever the snapshot changes. `tool_schemas()` returns the strict Responses function definitions. Optional values are represented by required keys with `null` values.

| Tool | Arguments | Result |
| --- | --- | --- |
| `get_snapshot` | `version` or `null` | Pinned snapshot summary, open orders, review flags, and recorded tentative estimates |
| `inspect_impact` | `event_draft="current_draft"` | Clarification questions or a preview of affected trips and approvals |
| `compare_plans` | `version`, `policy` | Checked greedy and CP-SAT plans and the recommended plan ID |
| `list_blockers` | `order_id`, `plan_id` or `null` | Candidate availability, reasons and fixture costs |
| `simulate_scenario` | `version`, `proposed_change` | Isolated snapshot identity, trip impact, checked plans and assignment diff |
| `validate_plan` | `plan_id` | Checker result for a plan produced in the current run |
| `explain_plan` | `plan_id` | Verified assignments, cost and service totals, and unassigned-order blockers |
| `draft_updates` | `approved_plan_id` | Drafts from a saved, still-valid approval. Add the ID to `run_agent(..., approved_plan_ids=(plan_id,))`. |

Display `run.trace` for the tool names, outcomes and elapsed milliseconds. `run.results` contains the verified Python payloads. A result from `simulate_scenario` includes `hypothetical=True` and a distinct scenario ID, so the app can present it without an approval action. The API loop allows eight tool attempts, nine model turns and a 45-second deadline, with one retry on transient errors. The agent cannot access confirmation or approval functions. The UI can continue using the manual workflow and `PlanningTools` directly when `run.status` is `unavailable`, `incomplete`, or `limit`.

`PlanningTools(store, greedy=..., optimize=...)` and `IncidentWorkflow(..., checker=...)` are the integration points for Person 4. Adapt the shared snapshot and plan contracts there, preserving stable IDs and the version. Both the comparison and the approval transaction use the configured checker. The shared `contracts.py`, main two-depot fixture, planner, checker and Streamlit entry point were unavailable on this branch. The temporary planners exercise the provided micro-fixture with predefined direct trips and resource keys.

## Verify

Run from the repository root.

```powershell
.\.venv\Scripts\python.exe -m pytest -q -s
.\.venv\Scripts\python.exe -m workflow.agent_demo
.\.venv\Scripts\python.exe -m workflow.agent_demo --live
```

The verified sequence has eight eligible options before closure and four after the 09:00 inbound restriction. The tentative noon estimate adds no capacity. Closure yields a simulated RM75 greedy plan and RM53 CP-SAT plan. After approval, the 12:15 what-if surfaces Hub A's late trip for L while SQLite remains at the same version. Confirming restored access retains U via D and F via B and replans L for RM6, bringing the cohort cost to RM44. The tests exercise stale and replayed approval, concurrent writes, persistence, review flags, prompt injection, API errors, the tool cap, and the SDK request/response loop through a mocked OpenAI transport. The `--live` command uses the configured environment to run Structured Outputs and print the model-selected tool trace.
