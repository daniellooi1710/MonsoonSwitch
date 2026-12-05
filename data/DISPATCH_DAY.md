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
