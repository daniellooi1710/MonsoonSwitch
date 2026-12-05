"""Finance display contract for the checked main-scenario ledger, in integer RM."""


def forecast(plan):
    lines = plan.ledger_rm
    expenses = sum(lines[key] for key in ("transport", "manpower", "loading", "penalty", "admin"))
    return {"Scheduled": len(plan.assignments), "Revenue": lines["fulfilled_revenue"],
            "Contribution": lines["fulfilled_margin"] - expenses, "Modelled loss": lines["loss"]}
