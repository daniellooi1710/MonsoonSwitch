# Recovery planner handoff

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

For the seeded demo, use `load_scenario("smoke")` or `load_scenario("main")`. Apply a closure to an isolated copy with `data.access_scenario` and run both planners on that same snapshot. Use the returned `orders` for scheduled and unscheduled outcomes and the ledger for committed cost, fulfilled revenue and fulfilled margin. `optimise` raises `RuntimeError` if CP-SAT returns without an incumbent. The shared result contract carries checked costs and assignments. The solver-native result below also carries proof status and solve stages.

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
