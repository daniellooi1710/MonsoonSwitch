# Dispatch day verification handoff

Load the seed-2026 Selangor fixture with `data.load_scenario("dispatch_day", minute=518)`. Both `checker.greedy_plan(source)` and `solver.optimise(source)` accept this dictionary. Pass the same source and either result to `checker.check_plan`. An empty list means the plan passed. All amounts are simulated integer RM and all times are local minutes after midnight.

| Minute | Released cohort and checked arrangement | Projected cohort loss |
| --- | --- | ---: |
| 480 | SUP and MEAL use distinct A trucks and bays. G1 uses B1 at 540. | RM100 |
| 500 | A2 closes. SUP keeps the early A1 slot. MEAL misses its cutoff. G1 can use B1. | RM176 |
| 518 | Only SUP can be assigned. G1 has RM48 of margin at risk pending the milk receipt. | RM192 |
| 606 | SUP is delivered and MEAL cancelled. G1 and G2 load on BT1 at 610 and 650 and start service at 626 and 665. | RM214 |

`data.dispatch_day_script()` returns future scripted inputs separately. For example, event `withdraw-milk` is reported at 515 and replaces receipt `B-MILK-01` with an unconfirmed estimate for minute 600. Only `receive-milk` confirms it. An estimate never adds stock or restores a bay.

`data.dispatch_day_snapshot(minute, actions=events, after_approval=False)` replays known fixture inputs without a database. At 518 and 606 the default view precedes approval. Set `after_approval=True` for the accepted scripted choice at that minute. Different valid truck choices from a live plan belong in the workflow's actual approval history.

The shared input files are `dispatch_day.json`, `dispatch_day_script.json` and `dispatch_day_expected.json`. The latter contains independent acceptance values. Read `orders` for released demand, `fixed_assignments` for approved trip IDs, `history` for executed outcomes, and `operations` for known changes. LOCK is an external RM18 reservation. Gross inventory includes its carton before deductions. Use `data.refresh_dispatch_day(source)` after editing lane times, tariff, quantity or loading rate. It returns a new snapshot.

## Projected and realised money

`data.finance.order_ledger(order, trip_or_none)` values a proposed outcome. G1's deferred projection at 518 carries RM48 at risk. `data.finance.execution_ledger(snapshot)` returns separate `orders`, `counts`, `totals` and `external_commitments`. It reads one confirmed lifecycle record per released order from `history`. Workflow supplies the order ID, status, effective minute and approved trip ID. Recomputing the same view has no side effects.

The worked tariff accrues on dispatch. Service completion recognises revenue, avoidable product cost and any late fee. Cancellation recognises the applicable missed fee and shows foregone margin separately. A cancellation record may include `incurred_trip_rm` for already-incurred costs. A deferred order has zero actual loss of margin while pending. The kiosk's WATER carton has no comparison-cohort sale or COGS valuation.

At 700, the simulated cohort has RM1,032 earned revenue, RM360 fulfilled gross margin, RM100 trip charges and RM6 actual fees. Contribution is RM254. MEAL accounts for RM108 foregone margin. LOCK's external RM18 is shown separately. Load `dispatch_day_alternative(551, "contract_breach")` to inspect SUP's zero revenue, RM120 fee, RM216 foregone margin and negative RM120 contribution. At `dispatch_day_alternative(606, "truck_delay")`, G1 stays deferred and G2 still loads at 650.

## Mixed demand benchmark

Run `.\.venv\Scripts\python.exe -m tests.benchmark_dispatch_day` from the repository root. `load_scenario("mixed_200", seed)` produces 200 released orders for 80 customers. Each depot has ten customers per profile. Supermarkets order twice, restaurants four times, grocers three times and ad hoc buyers once. Each repeat has a seeded quantity draw and a release interval with up to ten minutes of variation. All orders in these benchmark snapshots have been released at 480. The workload has 19 mandatory orders and 3–22 cartons per order. Each comparison uses the same snapshot with mandatory-first policy and a five-second solver limit.

| Seed | Cartons | Planner | Fulfilled / 200 | On time / 200 | Mandatory misses / 19 | Loss RM | Wall time ms |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 2026 | 2,170 | Greedy | 124 | 85 | 3 | 29,454 | 9 |
| 2026 | 2,170 | CP-SAT | 127 | 85 | 3 | 27,832 | 294 |
| 2027 | 2,139 | Greedy | 120 | 82 | 4 | 27,518 | 6 |
| 2027 | 2,139 | CP-SAT | 120 | 82 | 4 | 27,518 | 167 |
| 2028 | 2,175 | Greedy | 120 | 84 | 2 | 26,637 | 8 |
| 2028 | 2,175 | CP-SAT | 123 | 84 | 2 | 26,119 | 294 |

The local run reached OPTIMAL on all three seeds. Timings include the planner call, including the solver bridge's native result check. The benchmark checks the exported RM plans independently. The 200-order cases use predefined direct candidates, with no claim about larger or multi-stop instances.

## Team integration

Daniel can consume the four checkpoints directly through `solver.optimise(source)`. Wenxinn can use the event script and approval examples to implement persistent transitions, versioned edits and lifecycle playback. The checkpoint builder is a deterministic data fixture. The live workflow owns confirmation and actual event timestamps. The dashboard can render the checked plan and the execution ledger from the same released-order snapshot once the workflow exposes the new dataset.
