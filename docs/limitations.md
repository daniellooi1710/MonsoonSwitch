# Current milestone coverage

The dashboard connects the shared micro, smoke and main planning fixtures. Its clock follows confirmed reports, and playback covers recorded decisions in the current browser session. Depot stock figures follow the simulated loading schedule. The finance panel shows projected plan outcomes and external commitments.

The dispatch-day execution API is the dependency for live clock ticks, persistent event replay, actual delivery income and cancellation postings. The four-order SUP/MEAL/G1/G2 pitch should use results from that API once integrated. The dashboard currently supports window and consent edits, physical truck delays, whole-depot or gate access, and stock receipts. Quantity, processing-rate and individual bay changes require corresponding workflow inputs.

For final integration, verification supplies the released-order fixture, execution ledger and stable receipt IDs. Incident workflow supplies the versioned advance/seek and history queries, checked approval and preview/confirm calls for that fixture. The dashboard acceptance run must then exercise the 480–700 script and the isolated A1-closure and BT1-delay alternatives, including the RM18 external booking.
