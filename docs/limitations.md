# Milestone 2 coverage and limits

The `dispatch_day` dashboard runs the synthetic Selangor day from the 08:00 opening through the 11:40 review. The dispatcher previews reports, compares two independently checked plans and approves trips. The scripted close produces two on-time deliveries, one late delivery and one cancellation. Earned revenue is RM1,032 and order contribution is RM254. The external LOCK booking is RM18. [Minute-by-minute rehearsal](demo.md#play-the-dispatch-day)

## What the dispatcher can inspect

- **Change previews.** Customer terms, quantities, truck availability, bay availability, loading rates and stock receipts can change a checked plan. The preview shows revised trip times even when the trip ID and price stay the same. For example, at the opening, reducing B1 to two cartons per minute moves G1 service from 09:16 to 09:18 and its return from 09:30 to 09:32.
- **Replay.** Enter a past minute and choose **View recorded minute**. **Next event** and **Play** visit saved checkpoints between clock advances. Replay groups actions at the same minute into that minute’s latest recorded version. Use **Return to live** to resume dispatching.
- **Return-leg delays.** A delivered order can still have a truck on the road. A confirmed disruption during its booked return appears on the dispatch board and in the order history. The approved trip keeps its recorded times and charges. The resource calendar determines whether a subsequent load needs a new approval.

## Simulation boundaries

Each dashboard browser session keeps its own in-memory run. The workflow API can reopen a day saved to a SQLite file and can fork any recorded checkpoint for an isolated rehearsal. The planning model schedules direct trips at depot appointments. The separate 200-order benchmark measures planner and checker performance on generated demand. [Workflow and replay](../workflow/README.md#playback-history-and-alternatives) · [Mixed demand benchmark](../data/DISPATCH_DAY.md#mixed-demand-benchmark)

In Manual, the `micro`, `smoke` and `main` datasets retain their planning rehearsals, recorded decisions and projected ledgers. Select `dispatch_day` for the four-order execution clock and realised income. Story demo executes the separate 36-order flood scenario through 15:40, including confirmed access changes and a reconciled closing ledger. Agent interpretation can use a configured live backend or a labelled deterministic fallback. [Story and Manual rehearsal](demo.md)
