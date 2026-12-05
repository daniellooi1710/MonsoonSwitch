# Recovery planner handoff

Run the shared brief’s simulated U/F/L scenario from the repository root. The CLI emits a JSON `PlanResult` using local OR-Tools CP-SAT. The [micro-fixture](micro_fixture.json) supplies the economic coefficients from the brief, with synthetic local times, stock, and resource IDs. X is an unaffected dispatched commitment at B. It consumes stock and resource time outside the three-order cohort.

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

## Two-depot runs

These commands use the same temporary, seeded 32-order A/B fixture. The disrupted snapshot closes A. The normal and disrupted snapshots share demand, prices, travel times, inventory, and departure slots.

```powershell
.\.venv\Scripts\python.exe -m solver normal --summary
.\.venv\Scripts\python.exe -m solver disrupted --summary
.\.venv\Scripts\python.exe -m solver disrupted --seconds 5 --candidate-limit 12
```

Populate `snapshot.direct_trips` with vehicle capacities and rates, driver rates and departure slots. Each slot names the hub, departure minute, trucks, drivers and bays that can work together. The generator expands their combinations for each order and matching direct route in the supplied travel matrix. It computes loading start from base processing time and rounded-up carton processing time. The truck and driver remain occupied during travel, any wait for opening, customer service and the return leg. The planned delivery minute is the start of service.

`snapshot.max_candidates_per_order` limits the eligible alternatives passed to CP-SAT. Screening inspects the supplied slots first. The cap favours on-time mandatory options, lower loss and the previous trip on a tie. Both allocators can use the same retained candidates. If pruning occurs, `limited_order_ids` identifies the affected orders. Stage bounds then apply to the retained model, and the overall plan status is at most `feasible`. Omit the cap for a full-model proof.

## Person 2 — greedy allocator

Import `eligible_trips` from `solver` and pass a `PlanningSnapshot`. The result’s `eligible` tuple contains individually eligible `Trip` objects. Its `rejected` tuple contains `CandidateRejection` records with `order_id`, `trip_id`, and `reasons`. Routes require confirmed clearance and the hub must be usable at the required times. For a local example, call `solver.example.three_order_snapshot("closure")`.

Reserve each physical trip ID once, including `B-shared`, which has different quotes for U and F. `solver.eligibility.resource_windows(trip)` gives half-open intervals from loading to return for the driver and truck and from loading to departure for the named loading slot. Receiving windows include both endpoints. Use cumulative stock available by load start and residual resource windows. The snapshot builder has already deducted valid fixed approvals and dispatched commitments.

When `includes_late_charge` is true, the trip quote covers the full delivery loss. Otherwise add the order’s late charge if the arrival exceeds its original SLA. Holding an order incurs its single stated unscheduled cost. The test suite checks that the brief’s greedy allocation (U via B, F and L held) costs RM75 using these inputs. Running Person 2’s greedy allocator is a separate integration check.

For the main demo, `solver.ledger.scheduled_cost(order, trip)` gives the same price used in the objective. Generated trip items cover activation, round-trip distance, toll, driver time and loading. `trip_cost_sen` is a quote total for those items. `OrderEconomics` supplies gross revenue, avoidable cost, expected contribution retained on deferral, a missed-service penalty and outcome expenses. The unscheduled loss includes only the lost part of the contribution, the penalty and those expenses. Committed cost is reported separately. The micro-fixture retains its original bundled quotes.

For independent verification, each generated assignment carries `chosen_trip` with resource IDs, loading start, departure, site arrival, service start, service end, return, payload limits and charge items. `order_inputs` supplies SKU quantities, SLA, permission, physical demand and financial assumptions. Use the versioned input snapshot for the travel matrix, tariffs, stock and calendars. The checker can consume the serialized snapshot and result without importing the solver.

## Person 4 — UI integration

The [confirmed reopening sample](example_plan.json) includes fixed approvals for U and F. Render `decisions` for the cohort. The `fixed_approvals` field identifies approvals already included in those decisions. Display `cohort_total_sen` for the whole cohort and `incremental_cost_sen` for its open orders. The new RM6 assignment for L supersedes its earlier RM15 hold. Cost fields use integer sen and arrivals use integer minutes after local midnight. Unknown revenue and margin remain null.

`solve(snapshot, policy)` uses a five-second budget by default. It first minimises mandatory on-time misses. It fixes that count and minimises incremental loss, then breaks ties by changes to prior assignments and newly activated trip IDs. The primary search gets up to 45% of the remaining budget. If it finds an unproven incumbent, later bounds are conditional on its recorded count and the overall result remains `feasible`. Each stage reports its own status, incumbent and lower bound when available. An attempt with `no_result` carries the fixed approvals and null plan totals.

Render `status` as the plan status. `solver_status` describes only the last attempted stage. `cohort_ledger_sen` contains additive loss items for the whole cohort. Expected revenue, expected margin and committed cost are separate reporting fields.

For skipped orders, individual rejection codes explain which checks failed. `no_candidate` means the input supplied no candidate for that order. `economically_dominated` means a candidate cost more than the unscheduled outcome at the same service priority. `resource_contention` identifies a trip, interval or cumulative stock conflict with the chosen allocation. Skipped orders can have both explanations across different candidates. An affordable candidate still fitting a feasible incumbent gets the neutral `not_allocated` code. These comparisons use the returned assignment and retained candidates without another solve.

The solver-local types in `solver/contracts.py` are temporary stand-ins for Person 4’s shared types. Shared-schema integration and independent checker validation are pending.
