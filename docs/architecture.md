# Integration architecture

The dashboard displays incident evidence, confirmed snapshot state, checked plans and approvals. The workflow owns confirmed events, SQLite state and transactional approval. It checks the plan ID and snapshot version again at approval time.

1. Connect manual event confirmation to the real snapshot and solver.
2. Run greedy and CP-SAT against the same snapshot. Require the independent checker for both results before displaying an actionable recommendation.
3. Wire live extraction and the bounded tool loop. Python supplies operational and financial facts. The dispatcher confirms events and approves plans.
4. Add isolated what-if comparisons, approval carry-forward, reopening differences and drafts for affected drivers and customers.

Keep stable order and trip IDs throughout. Use integer RM and minutes after midnight in Asia/Kuala_Lumpur. Preserve original Malay evidence and render ledger totals supplied by the planning modules and checked independently.
