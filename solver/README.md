# Recovery planner handoff

## Flood comparison for Story and Manual

Pin the checked opening plan once per run. Pass the same opening snapshot and plan to every comparison. This example reproduces the seed-2026 flood at 08:20.

```python
from checker import greedy_plan
from data import access_scenario, load_scenario
from solver import compare_strategies

opening = load_scenario("main", seed=2026)
opening_plan = greedy_plan(opening)
closed = access_scenario(opening, {"minute": 500, "hub": "A", "access": "closed"})
report = compare_strategies(closed, opening_snapshot=opening, opening_plan=opening_plan)
print(report["cp_sat_minus_greedy"]["delta_rm"])
print(report["strategies"]["cp_sat"]["orders"]["O30"]["reasons"])
```

An excerpt from the returned `cp_sat_minus_greedy` object gives both consumers the totals and the orders behind them.

```json
{
  "delta_rm": {"revenue": 66, "order_contribution": -2, "modelled_loss": -17},
  "service_changed_order_ids": ["O30", "O31"],
  "changed_orders": {
    "O30": {"customer_id": "C06", "greedy_trip_id": "B-O30", "cp_sat_trip_id": null,
            "delta_rm": {"revenue": -780, "order_contribution": -420, "modelled_loss": 74}},
    "O31": {"customer_id": "C07", "greedy_trip_id": null, "cp_sat_trip_id": "B-O31",
            "delta_rm": {"revenue": 846, "order_contribution": 418, "modelled_loss": -91}}
  }
}
```

Both strategies serve 16 orders and meet every mandatory promise. Truck and driver B0 can take one load at B-bay0 at minute 855. Greedy sends O30 and reaches service at minute 897. CP-SAT keeps O31 and reaches service at minute 874. Deferring O30 adds RM74 of loss compared with serving it. Serving O31 saves RM91 compared with deferring it. Together those decisions reduce modelled loss by RM17, while projected order contribution falls by RM2.

| Read from the report | Meaning |
| --- | --- |
| `opening`, `strategies.greedy`, `strategies.cp_sat` | Each has a plan ID, source digest, scheduled count and `forecast_rm`. A valid strategy retains the native checker-compatible `orders`, `reservation_ids`, `ledger` and `total_cost`. `delta_from_opening_rm` uses the pinned opening forecast. |
| `orders[order_id]` in a strategy | `opening`, `previously_approved` and `proposed` contain the trip ID, depot, truck, driver, bay and times. A missing arrangement is null. `start`, `depart`, `site_arrival`, `arrive`, `service_end` and `end` are loading, departure, site arrival, service start, service completion and return, in local minutes. Unknown service completion is null. |
| Order impact | Each row has its original promise, expected outcome, itemised ledger when priced, forecast and change from opening. A newly released order has a null opening delta. `reasons` name rejected trips, blocking resources and competing orders. `locked` identifies a current approval. Pass `previous_snapshot` to show a superseded approval from that checkpoint. |
| Financial scope | Revenue is the value of orders forecast to be fulfilled. Contribution deducts avoidable goods cost, trip charges, penalties and admin. Modelled loss sums the verification ledger's loss components, including foregone margin. External commitments are reported separately in `ledger.committed`. `actuals` comes from the shared execution ledger when history is recorded. A planning-only fixture returns `actuals_status="unavailable"` and null actuals. |
| Policy and status | Under `mandatory_first`, preferred plans minimise mandatory on-time misses first and then modelled loss. Equal scores return both plan IDs. `financial_tie` covers all three known money metrics. `service_changed_order_ids` names orders that gain or lose service. `check_status` must be `valid` for both strategies to compare them. A failed strategy has an error and null plan ID, and the pairwise comparison is null. CP-SAT reports `optimal` or `feasible` for a checked incumbent. Greedy reports `heuristic`. |

For integration, retain the report with the workflow checkpoint. Passing `workflow_version=checkpoint.version` reproduces the dispatch-day store's plan IDs for the same source, policy, strategy and selections. The fixture workflow allocates its own approval IDs. Bind those to the exact checked selections and use the workflow's existing approval guard. Reading this report never approves a plan or posts revenue.

## Shared planner and checker

Use `solver.optimise(snapshot)` with a dictionary from `data.load_scenario`. It uses the shared candidate screen and integer-RM financial coefficients, then runs the solver's CP-SAT allocator. It returns the `data.PlanResult` shape accepted by `checker.check_plan`. The checker remains independent of the solver.

```python
from checker import check_plan, greedy_plan
from data import load_scenario
from solver import optimise

snapshot = load_scenario(500)
greedy = greedy_plan(snapshot)
optimal = optimise(snapshot)
assert not check_plan(snapshot, greedy)
assert not check_plan(snapshot, optimal)
```

The shared closure scenario costs RM75 with greedy and RM53 with CP-SAT. At minute 600, tentative reopening leaves the optimised cohort at RM53. At minute 635, confirmed reopening costs RM44 including RM6 for L. To replay either reopening snapshot, set `fixed_assignments` to the previously approved order IDs and exact trip IDs. The solver preserves those approvals and reserves their stock and resource windows once. Unaffected bookings stay in `reservation_ids` and sit outside `total_cost`. The shared fixtures replay the full day.

For the seeded demo, use `load_scenario("smoke")` or `load_scenario("main")`. Apply a closure to an isolated copy with `data.access_scenario` and run both planners on that same snapshot. Use the returned `orders` for scheduled and unscheduled outcomes and the ledger for committed cost, fulfilled revenue and fulfilled margin.

### Dispatch-day appointments

Load the released cohort with `data.load_scenario("dispatch_day", minute=518)`. After editing quantities, lane times, tariffs or handling rates in a copy, call `data.refresh_dispatch_day(source)`. Give both planners the same returned snapshot and policy. The live dashboard uses `SharedDispatch("dispatch_day")` to apply events, advance the clock and retain approved bookings.

The worked fixture stores loading appointments and handling rates under `availability["slot"][bay]`, paired drivers under `fleet[truck]`, one-way distances and minutes under `lanes[hub][customer]`, and integer charges under `tariff_rm`. Each trip ID identifies an order, bay, truck and loading appointment. The plan's snapshot version binds that ID to the itinerary, quantities and price checked for that version. Early arrivals wait until the receiving window opens and continue to occupy the truck and driver until return.

```python
from checker import check_plan, greedy_plan
from solver import optimise
from data import load_scenario

snapshot = load_scenario("dispatch_day", minute=606)
policy = "mandatory_first"
greedy = greedy_plan(snapshot, policy)
plan = optimise(snapshot, policy)
assert check_plan(snapshot, greedy) == check_plan(snapshot, plan) == []
row = plan["orders"]["G1"]
trip = snapshot["trips"][row["trip_id"]]
print(trip["truck"], trip["arrive"], row["ledger"]["penalty"])  # BT1 626 6
```

For each order, use `previous_trip_id` and `trip_id` to compare arrangements. Join the chosen ID to the same snapshot for `order`, `hub`, `truck`, `driver`, `slot`, `start`, `depart`, `arrive` (start of service), optional `site_arrival` (when the truck waits), `service_end` and `end` (return). The projected itemised ledger is `plan["orders"][order_id]["ledger"]`. Unassigned rows carry a null trip ID, `mandatory_on_time_miss` and candidate-specific `reasons`. For example, `resource_contention` identifies the resource, minute, occupying order or booking, and release time. `insufficient_stock` identifies the hub, SKU, shortage minute and unconfirmed receipt estimates. An `ineligible` entry gives the trip ID and the source rule that rejected it.

These results came from the production dispatch-day checkpoints. Both planners passed the independent checker at each checkpoint.

| Snapshot | Chosen trip ID | Truck / driver / bay | Load / depart / service / return | Projected order loss |
| --- | --- | --- | --- | ---: |
| 518 | SUP-A1-AT1-520 | AT1 / AD1 / A1 | 520 / 527 / 539 / 555 | RM36 |
| 606 | SUP, same approved trip | AT1 / AD1 / A1 | 520 / 527 / 539 / 555 | RM36 |
| 606 | G1-B1-BT1-610 | BT1 / BD1 / B1 | 610 / 616 / 626 / 640 | RM38 |
| 606 | G2-B1-BT1-650 | BT1 / BD1 / B1 | 650 / 655 / 665 / 679 | RM32 |

At 518, SUP occupies A1 at 520 and A2 is closed. MEAL has RM108 of projected lost margin. B lacks confirmed MILK, so G1 is deferred with RM48 at risk. Cohort loss is RM192. At 606, G1 keeps its original SLA of 580 and incurs the agreed RM6 late fee. BT1 returns before G2 loads. Cohort loss is RM214 including SUP, with RM178 attributable to open decisions. Both plans report LOCK's committed RM18 separately. These are forecasts for approval. Workflow owns recognition at delivery or cancellation.

`plan["planning"]` includes the snapshot digest, mandatory misses, incremental loss, changed assignments, extra trips, limited order IDs and each solve stage's incumbent and lower bound. Status `optimal` means all objective stages were proven. Status `feasible` means an independently checked incumbent is available, with incomplete proof. A solve without an incumbent raises `RuntimeError` and produces no approvable plan. The shared appointment path evaluates every supplied direct appointment and paired truck with a five-second default solve budget.

Run the planner checks with `.\.venv\Scripts\python.exe -m pytest -q solver tests/test_solver_integration.py tests/test_dispatch_day_planner.py` and the integrated suite with `.\.venv\Scripts\python.exe -m pytest -q`.

### Workflow and dashboard handoff

- Workflow should build a shared snapshot from confirmed events and operational changes, carry valid approvals in `fixed_assignments`, and retain the workflow's version and scenario identity around the checked result. The `PlanningTools` injection point currently accepts workflow models, so its adapter must translate inputs and results before either shared planner can be injected. The workflow input must carry sufficient data for stock, truck, driver and loading intervals, payload and finance. Handle a missing incumbent before presenting a plan for approval.
- Dashboard should consume checked plans from the workflow in place of scripted `demo_data.demo_plans`, using the shared trip IDs and arrival minutes. Display the cohort loss, new assignment cost and unaffected commitments as separate values.
- Verification should exercise `solver.optimise` in the seeded benchmark caller and compare both planners with `checker.check_plan` on the exact snapshot. Keep the checker dependency directed toward the shared data contract.

## Solver-native examples

Run the local U/F/L generation and solver examples from the repository root. The CLI emits JSON using local OR-Tools CP-SAT. The [local micro-fixture](micro_fixture.json) uses its own synthetic times and resource IDs. X is an unaffected dispatched commitment at B. It consumes stock and resource time outside the three-order cohort.

```powershell
.\.venv\Scripts\python.exe -m solver closure
.\.venv\Scripts\python.exe -m solver reopened
.\.venv\Scripts\python.exe -m solver tentative
.\.venv\Scripts\python.exe -m pytest -q
```

| Scenario | U | F | L | New decisions | Simulated cohort loss |
| --- | --- | --- | --- | ---: | ---: |
| Closure | D | B | Hold | RM53 | RM53 |
| Confirmed reopening | D, approved | B, approved | A, late | RM6 | RM44 |
| Tentative noon estimate | D, approved | B, approved | Hold | RM15 | RM53 |

### Generated two-depot runs

These commands use the same temporary, seeded 32-order A/B fixture. The disrupted snapshot closes A. The normal and disrupted snapshots share demand, prices, travel times, inventory, and departure slots.

```powershell
.\.venv\Scripts\python.exe -m solver normal --summary
.\.venv\Scripts\python.exe -m solver disrupted --summary
.\.venv\Scripts\python.exe -m solver disrupted --seconds 5 --candidate-limit 12
```

Populate `snapshot.direct_trips` with vehicle capacities and rates, driver rates and departure slots. Each slot names the hub, departure minute, trucks, drivers and bays that can work together. The generator expands their combinations for each order and matching direct route in the supplied travel matrix. It computes loading start from base processing time and rounded-up carton processing time. The truck and driver remain occupied during travel, any wait for opening, customer service and the return leg. The planned delivery minute is the start of service.

`snapshot.max_candidates_per_order` limits the eligible alternatives passed to CP-SAT. Screening inspects the supplied slots first. The cap favours on-time mandatory options, lower loss and the previous trip on a tie. Both allocators can use the same retained candidates. If pruning occurs, `limited_order_ids` identifies the affected orders. Stage bounds then apply to the retained model, and the overall plan status is at most `feasible`. Omit the cap for a full-model proof.

### Using the solver-native models

Import `eligible_trips` from `solver` and pass a `PlanningSnapshot`. The result’s `eligible` tuple contains individually eligible `Trip` objects. Its `rejected` tuple contains `CandidateRejection` records with `order_id`, `trip_id`, and `reasons`. Routes require confirmed clearance and the hub must be usable at the required times. For a local example, call `solver.example.three_order_snapshot("closure")`.

Reserve each physical trip ID once, including `B-shared`, which has different quotes for U and F. `solver.eligibility.resource_windows(trip)` gives half-open intervals from loading to return for the driver and truck and from loading to departure for the named loading slot. Receiving windows include both endpoints. Use cumulative stock available by load start and residual resource windows. Reserve stock for fixed approvals and dispatched commitments at their load minutes.

When `includes_late_charge` is true, the trip quote covers the full delivery loss. Otherwise add the order’s late charge if the arrival exceeds its original SLA. Holding an order incurs its single stated unscheduled cost.

For generated trips, `solver.ledger.scheduled_cost(order, trip)` gives the same price used in the objective. Generated trip items cover activation, round-trip distance, toll, driver time and loading. `trip_cost_rm` is a quote total for those items. `OrderEconomics` supplies gross revenue, avoidable cost, expected contribution retained on deferral, a missed-service penalty and outcome expenses. The unscheduled loss includes only the lost part of the contribution, the penalty and those expenses. Committed cost is reported separately. The micro-fixture retains its original bundled quotes.

Each generated assignment carries `chosen_trip` with resource IDs, loading start, departure, site arrival, service start, service end, return, payload limits and charge items. `order_inputs` supplies SKU quantities, SLA, permission, physical demand and financial assumptions. Use the versioned input snapshot for the travel matrix, tariffs, stock and calendars.

### Reading solver-native output

The [confirmed reopening sample](example_plan.json) includes fixed approvals for U and F. The `fixed_approvals` field identifies approvals already included in `decisions`. The `cohort_total_rm` field covers the whole cohort and `incremental_cost_rm` covers its open orders, including any unscheduled loss. The new RM6 assignment for L supersedes its earlier RM15 hold. Schema `solver-preview/2` uses integer RM and arrivals use integer minutes after local midnight. Unknown revenue and margin remain null.

`solve(snapshot, policy)` uses a five-second budget by default. It first minimises mandatory on-time misses. It fixes that count and minimises incremental loss, then breaks ties by changes to prior assignments and newly activated trip IDs. The primary search gets up to 45% of the remaining budget. If it finds an unproven incumbent, later bounds are conditional on its recorded count and the overall result remains `feasible`. Each stage reports its own status, incumbent and lower bound when available. An attempt with `no_result` carries the fixed approvals and null plan totals.

The `status` field describes the whole plan. `solver_status` describes only the last attempted stage. `cohort_ledger_rm` contains additive loss items for the whole cohort. Expected revenue, expected margin and committed cost are separate reporting fields.

For skipped orders, individual rejection codes explain which checks failed. `no_candidate` means the input supplied no candidate for that order. `economically_dominated` means a candidate cost more than the unscheduled outcome at the same service priority. `resource_contention` identifies a trip, interval or cumulative stock conflict with the chosen allocation. Skipped orders can have both explanations across different candidates. An affordable candidate still fitting a feasible incumbent gets the neutral `not_allocated` code. These comparisons use the returned assignment and retained candidates without another solve.
