# Dispatcher rehearsal and pitch

From the project root, launch the dashboard in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open the local Streamlit URL. Each browser session keeps a separate run per dataset. Switch datasets to revisit a run, or use **Reset this scenario** for a fresh start. All scenarios are synthetic. The manual controls work offline after installing the dependencies.

## Two-minute pitch

**Opening.** “A depot closure leaves two customer orders competing for the same truck and loading slot. Let’s see which promise we can still keep and what that decision costs.”

1. Select **micro → Change inputs → Depot access**. Use the 08:20 closure report. Click **Preview change**. Both planners see U, F and L at the same checkpoint. The greedy plan projects RM75 loss and CP-SAT projects RM53. **Discard preview** to show that the depot is still open. Preview again and **Confirm change**.
2. In **Dispatch board**, switch between **Greedy** and **CP-SAT**. Greedy gives the shared B resources to U. CP-SAT uses D for U and B for F. In **Orders**, inspect L’s candidate constraints, receiving window and loss. Click **Approve CP-SAT plan**.
3. In **Change inputs**, select the **10:35** reopening report. Check **I verified that access has been restored**, preview, and confirm. U and F retain their approvals. L can now arrive at 11:10, within its receiving window and after its 10:30 SLA. The cohort projects RM44 loss, including RM6 for the new assignment. Approve and open the driver and customer notice drafts on the board.
4. Seek to the 08:20 restriction in **Recorded decisions**, advance to the next event, then **Return to live**. Playback shows what dispatch knew at each recorded version. The approval controls are available only on the live comparison.

**Close.** “The dispatcher can trace a quoted loss to the order, inspect the truck, driver and bay, preview a change, then approve the exact plan that passed the independent checker.”

## Two-depot rehearsal

Select **main** for 36 orders or **smoke** for ten. In **Orders**, search by customer ID, such as C00, to see its orders and select the one to inspect. In **Depots**, select B to inspect stock, bay occupancy and confirmed or tentative receipts. **Finance** shows projected order ledger lines. Opening main projects RM1,398 CP-SAT loss and shows the external `locked-B` booking separately.

Select **Change inputs** and try a customer window, vehicle delay or confirmed stock receipt. Preview shows both checked forecasts and the affected order/trip rows. **Confirm change** records the reviewed change. To record a seeded depot closure at 08:20, select **Depot access**, A, minute 500, both directions, and supply the report evidence.

## Play the dispatch day

Select **dispatch_day**. Use **Minute of day → Advance clock** to move forward. At each reported change, open **Change inputs → Reported change**, choose the report, then **Preview change → Confirm change**. The clock advances deliveries already approved. A report needs dispatcher confirmation to change the plan.

| Minute (MYT) | Action | What to check |
| --- | --- | --- |
| 480 (08:00) | Open Dispatch board. | Three released orders and the separate LOCK booking. Both plans project RM100 loss. |
| 500 / 515 | Confirm `close-a2`, then `withdraw-milk`. | SUP keeps the early bay. MEAL loses its slot. G1 lacks confirmed milk. |
| 518 (08:38) | Approve CP-SAT plan. | Only SUP is assigned. Projected loss is RM192. |
| 527 / 551 | Open Finance at each minute. | SUP accrues RM36 at dispatch and earns RM600 at service completion. MEAL closes with RM108 foregone margin. |
| 565 / 600 | Preview, discard, then confirm `grocer-consent` at 565. Confirm `receive-milk` at 600. | G1 keeps its original SLA. The receipt makes 12 cartons of MILK available. |
| 606 (10:06) | Approve CP-SAT plan. | G1 and G2 use BT1 at 610 and 650. Service starts at 626 and 665. |
| 620 (10:20) | Confirm `restore-a2`. View recorded minute 565, then return to live. | G1 is dispatched and G2 is approved at 620. The earlier view has no G2 and zero available MILK. |
| 700 (11:40) | Open Finance and inspect the four orders. | Two on time, one late and one cancelled. Earned revenue RM1,032, trip charges RM100, late fee RM6, contribution RM254. LOCK's RM18 is separate. |

Run the same rehearsal through the Streamlit widgets with `.\.venv\Scripts\python.exe -m pytest -q tests/test_dispatcher.py::test_dispatch_day_dashboard_rehearsal_through_close`.
