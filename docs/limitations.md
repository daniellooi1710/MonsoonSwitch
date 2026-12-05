# Current limitations

The dashboard rehearses a three-order scenario using the workflow fixture, planners and checker. Each browser session has its own in-memory database. The dispatcher reviews the report manually.

The standalone solver and the seeded data and checker use different snapshot, trip, money and plan formats. A shared contract or explicit adapters are needed before the dashboard can run the seeded two-depot dataset through both allocators and the standalone checker. Live extraction and what-if analysis are available through workflow tooling and are outside this dashboard rehearsal.
