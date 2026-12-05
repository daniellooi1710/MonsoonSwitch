# Selangor flood story verification

Story uses the existing 36-order `main` fixture, seed 2026. All messages, times and RM amounts are synthetic. The opening is 480 (08:00 Kuala Lumpur). `closing_minute(story_snapshot())` gives 940 (15:40), after the last possible return at 939 and the last receiving-window expiry at 934.

## Handoff for optimisation, workflow and dashboard

```python
from data.flood_story import closure_preview, story_finance, story_messages, story_snapshot
from checker import greedy_plan
from solver import optimise

morning = story_snapshot()
opening = story_finance(morning, optimise(morning))
report = story_snapshot(500)
full = closure_preview(report, "all-A")
greedy = story_finance(full, greedy_plan(full), opening=opening)
recommended = story_finance(full, optimise(full), opening=opening)
```

The incident source is `flood_story_messages.json`. Each row has a stable `id`, `source`, original Malay `text`, `kind`, `reported_minute`, `effective_minute`, `hub`, `gates` and `access`. `story_messages(minute)` returns only messages reported by then. Use the ID as the workflow ingestion key. The file contains the future script and belongs outside the agent's live context.

| Reported | Source | Effective | Meaning |
| ---: | --- | ---: | --- |
| 500 | Driver | 500 | The driver reports flooding at A-east and asks about A-west. The confirmed access calendar is still open. |
| 502 | Depot A supervisor | 500 | Both gates confirmed blocked in both directions since 08:20. The saved 500 view remains ambiguous. |
| 540 | Depot A supervisor | 720 | Noon is an estimate. Both gates stay closed when the estimate passes. |
| 735 | Depot A supervisor | 735 | Both gates verified open at 12:15. |

Use `closure_preview(report, "A-east")` and `closure_preview(report, "all-A")` for isolated alternatives on the same 08:20 cohort. `story_snapshot(minute)` supplies known source evidence, confirmed access, a release minute and an explicit `service_end` for every main-scenario trip. Workflow supplies the run identity, actual approvals and execution records. Approval policy and messaging stay with workflow. Manual continues to use its existing scenarios.

## Financial acceptance table

| Snapshot | Strategy | Scheduled / 36 | Projected revenue RM | Projected contribution RM | Modelled loss RM |
| --- | --- | ---: | ---: | ---: | ---: |
| Opening | Both | 36 | 24,433 | 12,222 | 1,398 |
| A-east closed | Greedy | 24 | 15,654 | 7,510 | 3,690 |
| A-east closed | CP-SAT | 24 | 16,025 | 7,631 | 3,650 |
| All A closed | Greedy | 16 | 10,571 | 4,900 | 5,191 |
| All A closed | CP-SAT | 16 | 10,637 | 4,898 | 5,174 |

`flood_story_expected.json` contains every order's expected trip ID, revenue, contribution and loss. These rows pair the seed's checked selections with an independent calculation from quantities, product prices, avoidable costs, tariffs and terms. They are verification data. Live calls derive their figures from the checked plan and source.

In the full closure B0 can take one 855 appointment. Greedy selects O30, arriving at 897. CP-SAT selects O31, arriving at 874. CP-SAT lowers cohort loss by RM17, increases projected revenue by RM66 and reduces projected contribution by RM2. The RM29 external commitment is reported separately in every case.

## Finance at each chapter

`story_finance(source, plan, opening=opening)` checks the plan against the supplied snapshot. Each order and each cohort bucket reports `revenue_rm`, `contribution_rm` and `loss_rm`.

- **Earned so far** uses the snapshot's cumulative `history[order_id]` with `status`, `trip_id` where applicable, and an optional effective `minute`. Pass the matching `fixed_assignments` and chosen trips, as in the existing execution ledger. Dispatch incurs the trip charge. Service completion earns revenue and recognises product costs and late fees. Cancellation recognises the missed fee, outcome admin and foregone margin. Approval alone books zero.
- **Projected close** uses the checked outcome for unfinished orders and the actual outcome for delivered or cancelled orders. Contribution deducts fulfilment charges, penalties and admin from fulfilled gross margin. Modelled loss also accounts for foregone or at-risk margin. Each bucket excludes the external RM29.
- **Remaining forecast** subtracts earned-to-date amounts from projected close, order by order. Already incurred trip charges cannot be posted a second time. A deferred order can retain a forecast at the closing checkpoint. Its temporary margin at risk is separate from realised foregone margin.
- **Change from opening** subtracts each pinned opening row's projected close from the current projected close. Pass the same opening report to both strategies. The function is read-only and may be called repeatedly on the same version.

### Reference lifecycle replay

These numbers use confirmed fixture records for the 16 CP-SAT selections after closure, preserve those approvals, and accept seven more upon verified reopening. Test records exercise the finance interface independently of the live workflow. Each triple below gives revenue / contribution / loss in RM.

| Minute | Earned or recognised so far | Remaining forecast | Projected close | Change in projected close from 08:00 |
| ---: | ---: | ---: | ---: | ---: |
| 502 | 0 / 0 / 0 | 10,637 / 4,898 / 5,174 | 10,637 / 4,898 / 5,174 | −13,796 / −7,324 / +3,776 |
| 735 | 5,856 / 2,804 / 1,943 | 9,909 / 4,715 / 1,583 | 15,765 / 7,519 / 3,526 | −8,668 / −4,703 / +2,128 |
| 940 | 15,765 / 7,672 / 2,512 | 0 / −153 / 1,014 | 15,765 / 7,519 / 3,526 | −8,668 / −4,703 / +2,128 |

At close, cancelled orders account for RM1,513 in realised foregone margin. The deferred orders still have RM861 of margin at risk and RM153 of prospective fees and admin. The RM1,014 remaining loss forecast is outstanding exposure.

Smallest acceptance command from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_flood_story.py -k story_acceptance
```
