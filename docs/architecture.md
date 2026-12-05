# Integration architecture

The Streamlit dashboard uses the incident draft from `agent` and gives each browser session its own SQLite-backed `IncidentWorkflow`. The dispatcher confirms edits against the displayed snapshot version. The workflow owns access state, affected orders and approved assignments.

`PlanningTools` runs the workflow's greedy and CP-SAT planners against the same snapshot. It checks each result before the dashboard displays it. On approval, the workflow validates the plan and version again inside a transaction. The dashboard renders the returned assignments and integer-RM totals. Valid approvals carry forward to the reopening snapshot, and the workflow drafts updates for newly changed assignments.

The rehearsal uses the in-memory database and fixture from `workflow.demo`. Dashboard times are shown in Malaysia time using minute-of-day values from that fixture.
