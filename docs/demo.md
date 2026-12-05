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

The four-order SUP/MEAL/G1/G2 execution rehearsal requires the dispatch-day fixture and versioned execution workflow. Its target RM1,032 earned revenue and RM254 contribution are acceptance figures for that scenario. Use the three supported runs for the demonstrations above.
