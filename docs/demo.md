# Dispatcher demo

From the project root in PowerShell, install dependencies into the project environment if needed, then launch.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open the local URL printed by Streamlit. Use **Reset demo** in the sidebar before rehearsing.

1. Start with all three hubs open. Review the preloaded Malay report and confirm the 09:00 inbound restriction at Hub A. The tentative noon estimate adds zero capacity.
2. Compare simulated **RM75 greedy** and **RM53 optimised**. Greedy gives Hub B to U and leaves F and L unassigned. The optimised example uses Hub D for U and keeps Hub B for F's fixed window. L stays unassigned. Click **Approve optimised**.
3. Load the 12:15 reopening report. Hub A remains restricted until the dispatcher checks **I verified that Hub A access has been restored** and clicks **Confirm event**.
4. U and F carry forward as approved. The replan proposes L from Hub A at 13:15, within its receiving window and after its original SLA. The simulated cohort total is **RM44**, with **RM6** for the new assignment. Approve the replan and expand **Driver and customer notice drafts** to see the bilingual drafts for L.

The workflow computes and checks both plans from the synthetic workflow fixture. Reset clears the confirmed events and approvals for the current Streamlit session.
