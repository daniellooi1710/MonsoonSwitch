# Dispatcher demo

From the project root in PowerShell, install dependencies into the project environment if needed, then launch.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open the local URL printed by Streamlit. Use **Reset demo** in the sidebar before rehearsing.

1. Start with all three hubs open. Review the preloaded Malay report and confirm the 08:00 inbound restriction at Hub A. The tentative noon estimate adds zero capacity.
2. Compare simulated **RM75 greedy** and **RM53 optimised**. Greedy gives Hub B to U and leaves F and L unassigned. The optimised example uses Hub D for U and keeps Hub B for F's fixed window. L stays unassigned. Click **Approve optimised**.
3. Load the confirmed reopening report. Show that Hub A remains restricted until the dispatcher checks **I verified that Hub A access has been restored** and clicks **Confirm event**.
4. Show U and F carried forward as approved and L newly proposed from Hub A. L arrives within its receiving window after its original SLA. Show the simulated **RM44 updated cohort total** and **RM6 attributable to the added trip**. Approve the replan and confirm all three assignments are approved.

This rehearsal uses scripted scenario values and session-only approval. Reserve the main two-depot financial comparison for the integrated demo after both planning results pass the independent checker.
