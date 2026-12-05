# Incident intake and workflow handoff

Use `SharedDispatch("main")` for the shared 36-order, two-depot dataset. `"smoke"` has ten orders and `"micro"` has the U/F/L rehearsal. Each uses `data.load_scenario`, `checker.greedy_plan`, `solver.optimise` and `checker.check_plan`. All outcomes are simulated. Workflow money fields hold whole RM and time fields hold minutes after midnight in Kuala Lumpur.

## Start with manual entry

```python
from agent import IncidentDraft
from workflow import SharedDispatch
from workflow.planning_tools import PlanningTools, diff_plans

store = SharedDispatch("micro")  # Keep the store in the dispatcher's session.
review = store.current_snapshot()
draft = IncidentDraft(evidence="Lori tak boleh masuk Hub A sekarang.", hub_id="A",
                      event_type="restriction", effective_minute=500, access_direction="inbound",
                      reopening_estimate_minute=720, reopening_certainty="tentative")
closed = store.confirm_event(draft, expected_version=review.version, now_minute=500)
comparison = PlanningTools(store).compare_plans(closed.version, "mandatory_first")

# On Approve, submit the complete plan displayed to the dispatcher.
if comparison.errors:
    raise RuntimeError(comparison.errors)
chosen = comparison.optimized
approved = store.approve_plan(chosen, closed.version)

report = "Akses masuk Hub A sudah dibuka semula."
reopening = IncidentDraft(evidence=report, hub_id="A", event_type="reopening", effective_minute=635,
                          reported_minute=635, access_direction="inbound", reopening_certainty="confirmed")
restored = store.confirm_event(reopening, expected_version=approved.version)
comparison = PlanningTools(store).compare_plans(restored.version, "mandatory_first")
if comparison.errors:
    raise RuntimeError(comparison.errors)
changes = diff_plans(chosen, comparison.optimized)
store.close()  # At session teardown, after all reviews and approvals.
```

Keep the version from when the dispatcher opened the review. An extracted draft advances the planning clock to its report time when that is later than the current clock. Manual confirmation accepts the current simulation time via `now_minute`. The shared micro fixture closes A at 500 and confirms reopening at 635. The noon estimate adds zero capacity. The seeded fixtures also support a single gate via `agent.IncidentDraft(gate_id="A-east", ...)`. Read `snapshot.gate_access` for effective gate states and `snapshot.access_state` for whole-hub restrictions.

## Enable extraction

Set `OPENAI_API_KEY` in the environment. `OPENAI_MODEL` optionally overrides the `gpt-5.4-mini` default. Pass a timezone-aware report timestamp and the fixture's known hub IDs. Supply `restricted_directions` for reopening reports that refer to existing restrictions without repeating the direction. The values are `inbound`, `outbound`, or `both`.

```python
from datetime import datetime
from agent import ExtractionError, ReportContext, interpret_message, manual_draft

context = ReportContext(
    hub_ids=tuple(approved.access_state),
    gates_by_hub={hub: tuple(gates) for hub, gates in approved.gate_access.items()},
    reported_at=datetime.fromisoformat("2026-12-05T10:35:00+08:00"),
    restricted_directions={"A": "inbound"},
)
try:
    draft = interpret_message(report, context)
except ExtractionError as error:
    extraction_message = str(error)  # Display this in the UI.
    draft = manual_draft(report, context)
```

Render the draft's nullable fields and `questions` as editable form inputs and prompts. `evidence` preserves the original Malay wording. Catch `WorkflowError` and Pydantic `ValidationError` on confirmation or approval to keep the form available for correction.

## Connect planning and approval

- Keep one `SharedDispatch(dataset, db_path=...)` per persistent or per-session scenario. Reopening its SQLite file restores approvals and versions. Use a separate file for each fixture and seed. `current_snapshot()` returns the version, scenario ID, clock, directional access, confirmed events, affected/open orders, eligible trips, residual resources, fixed approvals, and assignments awaiting review. `reset_scenario()` starts a fresh run at the next version. The older module-level convenience functions and `IncidentWorkflow(demo_scenario())` still run the original standalone example.
- Give the planner `open_orders`, eligible `trips`, `snapshot.available_resources()` and `snapshot.required_resources(trip)`. These include shared trip capacity and cumulative stock limits at loading time after a confirmed replenishment. Configure the same resource key for competing uses of stock, trucks, drivers and loading slots. `Scenario.prior_reservations` records preexisting commitments already deducted from capacity. Use `orders` to report original SLAs for the full cohort.
- Show `PlanningTools(store).compare_plans(snapshot.version, "mandatory_first")` for an API-free comparison. Keep the complete checked `PlanResult` in the UI session. On the dispatcher's **Approve** action pass it to `store.approve_plan(plan, snapshot.version)` with the original plan ID, scenario ID and version. The independent checker runs again within the same transaction as saving the approval and reservations. Existing integrations accepting assignment-only data can construct `ApprovalPlan` with the original `plan_id`, `scenario_id`, `snapshot_version`, and assignments carrying `order_id`, `trip_id`, and `arrival_minute`. Unchanged fixed assignments reserve resources once. Unassigned orders stay open.
- `confirm_event`, `confirm_change` and `request_replan` return the next snapshot with `replan_reason`. Call `confirm_change(CustomerConsent(...))`, `confirm_change(TruckDelay(...))`, or `confirm_change(Replenishment(...))` after review, passing `expected_version` and the planning clock when appropriate. A delay makes affected predefined trips unavailable until the stated truck availability. Consent updates the receiving window and late-delivery permission while retaining the original SLA. Use `request_replan(expected_version=...)` for an actual manual replan and `simulate_scenario(snapshot, change)` for an isolated hypothetical.
- Feed the returned snapshot to the planner. If an approval becomes infeasible, the workflow releases its reservation and retains the review flag until a replacement is approved. On `StaleSnapshotError`, discard displayed plan candidates and reload. Use `diff_plans(previous, new)` for changes by order and the full-cohort cost delta when the cohorts match. Use `store.draft_updates(approved_plan_id)` for English/Malay customer and driver drafts for currently valid, changed approved assignments.

## Connect the investigation agent

```python
from agent.orchestration import run_agent, tool_schemas
from workflow.planning_tools import PlanningTools

# Supply only changes the dispatcher authorized for this investigation.
tools = PlanningTools(store, draft=draft, scenarios={"reopen_at_1035": hypothetical_reopening})
run = run_agent("Compare current plans and test reopen_at_1035 if useful.", tools, report=report)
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

## Branch handoffs

- **dashboard** — The Streamlit app already uses `PlanningTools` and transactional approval. Switch its session store from `IncidentWorkflow(demo_scenario())` to `SharedDispatch("micro")` for U/F/L and `SharedDispatch("main")` for two depots. Use hub ID `A`, show the fixture's times and allow the shared micro sequence at 500 and 635. Disable approval when either comparator fails. The seeded `ledger_rm` includes fulfilled revenue and margin. `snapshot.committed_costs_rm` identifies unaffected commitments outside the comparison. Update the UI test and rehearsal docs with the selected fixture.
- **optimisation** — In `solver/scenario.py`, resolve fixed trips directly from the source and validate them with `data.trip_issue(..., fixed=True)`. At main `18dd709`, the new-candidate time filter rejects already-approved `D-U` during reopening. Run `solver/test_scenario.py::test_shared_micro_replanning_preserves_existing_approvals`. The workflow currently passes started approvals to the solver as booked resources, then restores their exact assignments and independently checks the full cohort. The public solver result omits proof status, so the workflow reports checked feasibility. Expose native status if the UI needs a proven optimum.
- **verification** — In `data/solver_bridge.py` and `checker.verified_solver_plan`, update native cost and ledger fields, coefficients and assertions to whole RM. Both modules still expect sen, and the bridge fails on `late_charge_sen` with the merged solver. Update the verification tests and benchmark while preserving the independent checks of source version, financials and service counts. Run `tests/test_solver_integration.py` and `tests/test_verification.py`. The workflow uses the current direction-aware checker on every hub and gate event.

## Verify

Run from the repository root.

```powershell
.\.venv\Scripts\python.exe -m pytest -q -s
.\.venv\Scripts\python.exe -m workflow.agent_demo
.\.venv\Scripts\python.exe -m workflow.agent_demo --live
```

The micro run moves from seven eligible options to four at 08:20. The simulated closure costs are RM75 greedy and RM53 CP-SAT. The 10:35 what-if adds `A-L-recovery` while SQLite stays at the approved version. Confirming restored access retains U on `D-U` and F on `B-F`, adding L for RM6 and bringing cohort loss to RM44. The main seed-2026 full closure yields RM5,191 greedy and RM5,174 CP-SAT. `workflow/test_shared.py` also exercises partial gate closure, stale approval and rejection of a changed financial ledger. The `--live` command uses the configured API environment for extraction and a model-selected tool trace.

## Playable dispatch day

`SharedDispatch("dispatch_day", db_path)` opens the day at minute 480 or resumes its SQLite run. Verification supplies the opening fixture through `data.load_scenario("dispatch_day", 2026)` and the reports through `data.dispatch_day_script()`. Run `.\.venv\Scripts\python.exe -m pytest -q workflow/test_dispatch_day.py` to exercise the production fixture, workflow, both planners and independent checker.

### Dispatcher's rehearsal

```python
from contextlib import closing
from workflow import SharedDispatch

def approve_displayed(day, minute):
    view = day.advance_to(minute)
    pair = day.compare_plans(view, "mandatory_first")
    if pair.errors:
        raise RuntimeError(pair.errors)
    return day.approve_plan(pair.optimized, view.version)

def confirm_report(day, minute, event_id):
    view = day.advance_to(minute)
    report = day.pending_reports(view)[event_id]
    return day.confirm_change(report, expected_version=view.version, snapshot=view)

with closing(SharedDispatch("dispatch_day", "dispatch.sqlite")) as day:
    confirm_report(day, 500, "close-a2")
    confirm_report(day, 515, "withdraw-milk")
    approve_displayed(day, 518)
    view = day.advance_to(565)
    consent = day.pending_reports(view)["grocer-consent"]
    preview = day.preview_change(consent, snapshot=view)
    projected = day.compare_plans(preview)
    day.confirm_change(consent, expected_version=view.version, snapshot=view)
    confirm_report(day, 600, "receive-milk")
    approve_displayed(day, 606)
    confirm_report(day, 620, "restore-a2")
    final = day.advance_to(700)
    grocer = day.history(customer="grocer", minute=700)
```

The opening receipt and G2's release enter the day automatically. `pending_reports(view)` exposes reports as they become known. Dispatcher confirmation applies operational changes. The withdrawn and confirmed shipments both refer to receipt `B-MILK-01`. Select a fresh database path to rehearse a new day.

| Checkpoint | Observed public result |
| --- | --- |
| 518 | Comparison version 41 selected `SUP-A1-AT2-520`, with service at 539. Approval version 42 showed RM0 earned. G1 had RM48 of margin at risk. |
| 565 | After consent, `order_states["G1"]["terms"]` had window [550, 640] and SLA 580. B had zero MILK on hand. |
| 606 | Comparison version 132 retained SUP and assigned `G1-B1-BT1-610` and `G2-B1-BT1-650`. Service starts were 626 and 665. |
| 620 | G1 was dispatched and G2 was approved. Both retained their original trip IDs. |
| 700 | `realised_rm` contained RM1,032 earned revenue, RM360 gross margin, RM100 trip charges, RM6 actual fee, RM108 foregone margin and RM254 order contribution. `committed_costs_rm["LOCK"]` was RM18. |

Equivalent A trucks may be selected. Use the version returned by the store. Versions advance with elapsed minutes and confirmed commands.

### Playback, history and alternatives

- `current_snapshot()` returns the live minute and version. `next_event_minute()` and `next_event()` let the UI pause at the next known live event. During replay, `next_recorded_minute(minute)` reads the next saved checkpoint from SQLite, including lifecycle events recorded during a clock jump. It returns `None` at the end of the recorded day.
- `seek(minute, version=None)` reads what was known at that recorded point. `preview_change(event, snapshot=view)` accepts live and historical checkpoints. `view` is one of `live`, `historical` or `what_if`. Return to `current_snapshot()` to continue live playback.
- `with closing(day.fork(500)) as alternative` starts an independent in-memory day with the recorded history through 500. Confirm an additional A1 closure there to rehearse a contractual miss. Fork at 605 and submit a BT1 delay through 640 to keep G1 deferred while G2 loads at 650.
- `order_states[id]` holds terms, status, proposed and approved trip IDs, approval version, the frozen trip, blockers by trip, projected ledger and realised RM. A trip has `hub`, `truck`, `driver`, `slot`, `start`, `depart`, `arrive` (service start), `service_end` and `end` (return). Stock is consumed at loading. Delivery posts at service completion. A returned vehicle leaves its order marked delivered.
- `history(order_id=..., minute=...)` or `history(customer=..., minute=...)` returns ordered facts, including cause, version, assignment deltas and before/after terms where applicable. `approvals(minute=...)` returns the stored chosen plans. `event_log` exposes the report and effective times, confirmation state, reported version and application version.
- `inventory[hub][sku]` gives on-hand, reserved and currently available cartons. `bay_open`, `resource_delays`, `planning_source["replenishments"]` and `commitments` expose operational details. `last_comparison` contains the most recent event-triggered comparison's version, totals and errors. Call `compare_plans(view)` for the current minute. An explicit live comparison registers the exact plans eligible for approval.
- Repeated command IDs with identical contents return the live state. Changed content under the same ID raises `WorkflowError`. A stale command raises `StaleSnapshotError`. A confirmation from a historical or preview view reports “Return to the live day before confirming a change.” A failed planner/checker appears in `pair.errors`; approval requires a successful live comparison and rechecks its plan.

### Fixture and edit contract

The opening source follows the existing shared RM schema. Supply only released orders, with their original SLA and explicit finance terms, and include `service_end` on every trip. Opening receipt rows carry a stable `id`, referenced by `receipt_id` in commands. External reservations contain their original gross stock usage, resource intervals and committed cost. Keep future releases and scripted actions in a separate feed.

`data.refresh_dispatch_day(source)` rebuilds candidate rows and quotes from the edited fixture. Both planners and the checker consume that released cohort, including its valid fixed assignments. CP-SAT returns its checked proof status and per-order decision evidence. `PlanningTools.explain_plan(plan_id)["order_details"]` exposes the trip, forecast and realised ledger for drill-down.

Each report supplies a unique `event_id`, local `reported_minute` and `effective_minute`, `confirmed`, and a typed `change`. Multiple scripted reports at one minute are ordered by ID. Effective confirmations and releases precede new loads at that minute. An edit submitted after a recorded load preserves the started trip.

| Change kind | Payload fields |
| --- | --- |
| customer_consent | order_id, receiving_start_minute, receiving_end_minute, late_allowed |
| order_quantity | order_id, sku (SKU to positive carton count) |
| new_order | order_id, order (complete fixture order with commercial terms) |
| resource_delay | resource (truck or driver), resource_id, available_minute |
| travel_time | hub, customer, minutes |
| bay_status / depot_status | slot / hub, open, optional estimate_minute |
| processing_rate | slot, cartons_per_minute |
| receipt | receipt_id, hub, sku, quantity, arrival_minute |

An unconfirmed receipt revision supersedes that receipt's former supply. Confirmed future receipts count from their arrival minute. A tentative reopening and a passed repair estimate leave the bay closed. Quantity, consent, processing-rate, new-order and travel-time edits use the shared candidate builder. Active work retains its approved physical and financial record when later changes require review.

### 36-order flood Story for dashboard

Keep one `workflow.story.StoryRun` in the Story session. It owns a private seed-2026 main store from 08:00 through the last return. Keep the Manual workspace in its own store. To pause, stop scheduling calls. To replay, read a published index. To restart, close the old run and construct another one. A timer captures the displayed run ID and step when scheduled. Repeated callbacks return the original successor. A previous run's ID cannot advance a new run.

```python
from workflow.story import StoryRun

story = StoryRun(live=False)  # Offline example. The default attempts OpenAI.
view = story.chapter()
while not view["done"]:
    view = story.next_step(run_id=view["run_id"], expected_step=view["step"])
    print(view["minute"], view["chapter"], view["finance"]["earned_so_far"])
opening = story.chapter(0)
story.close()
```

| Chapter fields | Dashboard use |
| --- | --- |
| `run_id`, `step`, `chapter`, `minute`, `snapshot_version`, `done` | Session identity, playback and clock. All minutes are integers after midnight in Malaysia. |
| `feed`, `investigation`, `agent_source` | Only evidence reported so far. Inspect the extraction and clarification sources, actual tool arguments and results, and model status. Label deterministic and mixed investigations on screen. |
| `reason`, `gate_access`, `affected_order_ids` | Explain the simulated dispatcher's current decision. The depot's 12:15 verified reply confirms access. Both gates stay closed when the noon estimate passes. |
| `opening`, `comparison`, `recommended_plan_id` | Checked greedy and CP-SAT results with IDs, source versions, assignments, integer RM and deltas from the opening forecast. Between decisions the comparison retains its original version. |
| `approved_plan_ids`, `fixed_assignments`, `orders`, `trips`, `inventory` | Join order and trip IDs to customers, cartons, trucks, bays, planned service and return times. Compare fixed assignments before and after the reopening. |
| `history`, `events_this_step`, `actuals`, `finance`, `draft_batches` | Show cumulative and incremental lifecycle events, per-order actuals, remaining forecast, projected close and unsent bilingual customer/driver drafts. |

The simulated dispatcher first protects locked work, then selects the fewest mandatory misses and lowest modelled loss among the two checked plans. An exact policy tie selects greedy. Approval rechecks the named plan against its source version. The driver report authorizes read-only investigation. The runner alone confirms trusted depot messages and approves plans. A partial model investigation is completed with labelled deterministic calls to the same tools.

At 08:20, the full-closure what-if gives both plans 16 trips. At 08:22 the supervisor confirms the closure, effective at 08:20. Choosing O31 for B0's slot brings RM66 more projected revenue, RM2 less projected contribution and RM17 less modelled loss than choosing O30. At 12:15 the verified reopening keeps the 16 approvals and adds seven. At the 15:40 close, 23 deliveries have earned RM15,765. The shared Story finance report includes RM7,672 realised order contribution, four cancellation admin charges and RM1,014 remaining loss exposure on nine deferrals. Its per-order recognition and forecast buckets are authoritative for Story. The execution ledger and the Story finance report both deduct the RM20 of incurred cancellation admin when recognising contribution. The external RM29 commitment is separate.

Run `.\.venv\Scripts\python.exe -m workflow.story_demo --live` for the configured OpenAI Responses backend. Omit `--live` for deterministic playback. Add `--trace <path>` to capture a compact JSON execution. [Captured run](story_trace.json) records real Python planning and checker results with the model unavailable. The dashboard can inspect the full tool payload in `view["investigation"]["calls"]`. Story consumes verification's [published feed and finance contract](../data/FLOOD_STORY.md).
