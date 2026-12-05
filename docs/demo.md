# Dispatcher rehearsal and pitch

From the project root, launch the dashboard in PowerShell.

```powershell
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open the local Streamlit URL. The default **Flood response** workspace starts at 08:20 in Selangor with a simulated report of floodwater at loading bay A2. **Reset this scenario** starts a fresh rehearsal.

## Demo one flood-affected day

The top card shows the shift time and whether you are viewing live operations, a recorded minute or a preview. The four figures below it track completed deliveries, checked projected loss, earned revenue and realised contribution. The incident card holds the next dispatcher decision. **Fleet schedule** shows each truck from loading to return, with different colours for proposals, committed trips and external bookings. The dashed line marks the current time. Depot capacity and recent activity update as you confirm reports and advance the clock.

1. Click **Preview flood impact**. Compare the current and proposed service for the restaurant, supermarket and grocer. **Confirm change** records the bay closure.
2. Follow **Continue to…**. Preview the supplier's milk delay and confirm it. At 08:38, **Approve recovery plan** reserves the proposed assignments. Follow the clock to see the supermarket delivery earn revenue and the unserved restaurant order expire.
3. Preview the grocer's consent to a later window and the confirmed milk receipt as they arrive. **Explore dispatcher changes** also lets you try a different receiving window, truck delay, bay condition or receipt. Discard a preview to preserve the live day.
4. Approve the next checked plan and continue through the reopening and remaining deliveries. The customer rows show each order's status and earned revenue. **Finance** has the itemised results.

## Demo a projected loss gap above RM200

In **Scenario settings**, select a dataset. For **micro** and **smoke**, enable **Guaranteed delivery slot**. This opens a separate rehearsal with an additional RM300 missed-slot fee if the specified order goes unassigned. Both planners receive the same contract. For **main**, use the standard terms.

| Dataset | Click **Preview comparison** for | Greedy | CP-SAT | Projected loss avoided |
| --- | --- | ---: | ---: | ---: |
| micro | Flood closes Depot A at 08:20 | RM375 | RM53 | RM322 |
| smoke | O05 requests delivery from 11:00 | RM748 | RM415 | RM333 |
| main | Flood closes the west gate at Depot B at 08:20 | RM2,654 | RM2,319 | RM335 |

Point to F in micro or O05 in smoke. Greedy leaves the guaranteed order unassigned and incurs the fee. CP-SAT finds a feasible assignment for it. On main, point to O28. Click **Confirm change**, then **Approve CP-SAT plan**. The two forecasts stay visible at their approval values. To replay a completed example, click **Reset this scenario**.

## Reference rehearsal with three orders

For a quick planner comparison, open **Scenario settings**, select a reference dataset and click **Preview comparison** at its opening checkpoint. Micro and main preview an 08:20 closure at Depot A. In smoke, customer order O05 requests a receiving window starting at 11:00. The preview shows the two checked forecasts and the trip and loss for each order assigned differently. **Discard preview** returns to the recorded run. After approval, **Forecasts at approval** keeps Greedy’s original projection beside the approved CP-SAT projection. Use **Inspect plan** to see the trips and losses for either forecast. Later changes start a new comparison with the approved trips reserved.

**Opening.** “A depot closure leaves two customer orders competing for the same truck and loading slot. Let’s see which promise we can still keep and what that decision costs.”

1. Select **micro** with **Guaranteed delivery slot** off, then **Change inputs → Depot access**. Use the 08:20 closure report. Click **Preview change**. Both planners see U, F and L at the same checkpoint. The greedy plan projects RM75 loss and CP-SAT projects RM53. **Discard preview** to show that the depot is still open. Preview again and **Confirm change**.
2. In **Dispatch board**, switch between **Greedy** and **CP-SAT**. Greedy gives the shared B resources to U. CP-SAT uses D for U and B for F. In **Orders**, inspect L’s candidate constraints, receiving window and loss. Click **Approve CP-SAT plan**.
3. In **Change inputs**, select the **10:35** reopening report. Check **I verified that access has been restored**, preview, and confirm. U and F retain their approvals. L can now arrive at 11:10, within its receiving window and after its 10:30 SLA. The cohort projects RM44 loss, including RM6 for the new assignment. Approve and open the driver and customer notice drafts on the board.
4. Seek to the 08:20 restriction in **Recorded decisions**, advance to the next event, then **Return to live**. Playback shows what dispatch knew at each recorded version. The approval controls are available only on the live comparison.

**Close.** “The dispatcher can trace a quoted loss to the order, inspect the truck, driver and bay, preview a change, then approve the exact plan that passed the independent checker.”

## Two-depot rehearsal

For a larger comparison, select **main** at its opening checkpoint and click **Preview comparison · Flood closes the west gate at Depot B at 08:20**. Greedy projects RM2,654 loss and CP-SAT projects RM2,319, a gap of RM335. Both plans serve 27 orders on time and meet every mandatory promise. Point to O28 in the order comparison: Greedy leaves it unassigned at RM464 projected loss, while CP-SAT serves it from A at RM41. Other trip changes bring the overall gap to RM335. Click **Confirm change**, then **Approve CP-SAT plan** to retain both forecasts for review.

Select **main** for 36 orders or **smoke** for ten. In **Orders**, search by customer ID, such as C00, to see its orders and select the one to inspect. In **Depots**, select B to inspect stock, bay occupancy and confirmed or tentative receipts. **Finance** shows projected order ledger lines. Opening main projects RM1,398 CP-SAT loss and shows the external `locked-B` booking separately.

Select **Change inputs** and try a customer window, vehicle delay or confirmed stock receipt. Preview shows both checked forecasts and the affected order/trip rows. **Confirm change** records the reviewed change. To record a seeded depot closure at 08:20, select **Depot access**, A, minute 500, both directions, and supply the report evidence.

## Play the dispatch day

For manual clock control, open **Dispatch clock** and use **Minute of day → Advance clock**. **View recorded minute** can also replay the 08:00 opening. At each reported change, open **Change inputs → Reported change**, choose the report, then **Preview change → Confirm change**. The clock advances deliveries already approved. A report needs dispatcher confirmation to change the plan.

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
