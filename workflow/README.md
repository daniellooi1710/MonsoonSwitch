# Incident intake and workflow handoff

The examples use simulated orders, resources and delivery outcomes. The workflow accepts assignments from the planner and validates their availability and reservations. Supply the shared fixture's costs and service totals through the planner when the shared contracts are ready.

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

## Connect the planner

- `current_snapshot()` provides `version`, `current_minute`, directional access, `affected_order_ids`, `open_orders`, `trips`, `residual_resources`, `fixed_approvals`, and `review_required`. Use `orders` to report the original SLAs for the full cohort. Join fixture costs by `(order_id, trip_id)`.
- Give `open_orders`, eligible `trips`, and `residual_resources` to the planner. `TripOption.required_resources` includes the shared trip capacity token. Populate the fixture's reservation keys with stock quantities and with truck, driver and loading-slot capacities. Use the same resource key for competing uses of a physical resource or service slot. `Scenario.prior_reservations` holds existing commitments already deducted from the snapshot.
- Call `approve_plan(plan, snapshot.version)` with `ApprovalPlan(snapshot_version=..., assignments=...)`, or map the shared `PlanResult` to those fields. Each assignment carries `order_id`, `trip_id`, and `arrival_minute`. A plan can repeat an unchanged fixed assignment safely. Unscheduled orders stay open.
- Replan from the snapshot returned by confirmation. If an approved trip loses access, its reservation is released and `review_required` remains visible until the dispatcher approves a replacement. On `StaleSnapshotError`, reload the snapshot and solve again.
- The module functions use a process-local simulated SQLite database. For a persistent or per-session scenario, instantiate `IncidentWorkflow(scenario, db_path=...)` and call the same methods on that instance. `reset_scenario()` starts a fresh run at a new version, invalidating earlier plans.

## Verify

Run from the repository root.

```powershell
.\.venv\Scripts\python.exe -m pytest workflow/test_handoff.py -q
```

The sequence starts with eight eligible order-trip options. Confirming 09:00 inbound closure leaves four options for U, F, and L. Hub A's 12:30 loading opportunity stays blocked with the tentative noon estimate. After approving U via D and F via B, confirming access at 12:15 makes A's late trip eligible for L and retains both approvals and their reservations. The checks also exercise stale approval, concurrent writes, persistence, invalidated approvals, and API failures using a mocked OpenAI transport.

`IncidentDraft`, `Scenario`, `PlanningSnapshot`, and `ApprovalPlan` in these modules are integration types for the temporary fixture. Map them to Person 4's types in `contracts.py` when it lands. The shared `contracts.py`, fixture, planner, and Streamlit entry point are supplied by the other roles.
