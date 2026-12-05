"""Scripted scenario data for the first dispatcher demo."""

from contracts import Assignment, Order, PlanningSnapshot, PlanResult

CLOSURE_REPORT = "Lori tak boleh masuk Hub A sekarang. Mungkin tengah hari baru buka."
REOPENING_REPORT = "Akses masuk ke Hub A disahkan dibuka semula pada pukul 12 tengah hari."

ORDERS = (Order("U", 540, 660, 660), Order("F", 540, 570, 570), Order("L", 600, 810, 660))

GREEDY = (
    Assignment("U", "Hub B", 550, "Scheduled on time", "Greedy allocates Hub B to U first.", "B-shared"),
    Assignment("F", None, None, "Unscheduled", "U takes Hub B's shared trip. Hub D misses F's window."),
    Assignment("L", None, None, "Unscheduled", "Leaving L unscheduled costs less than its available Hub D trip."),
)

OPTIMISED = (
    Assignment("U", "Hub D", 585, "Scheduled on time", "U's wider window allows Hub D to serve it.", "D-U"),
    Assignment("F", "Hub B", 550, "Scheduled on time", "Hub B can arrive within F's fixed window.", "B-shared"),
    GREEDY[2],
)

REOPENED_L = Assignment(
    "L", "Hub A", 765, "Scheduled late",
    "Hub A can deliver within L's receiving window, after the original SLA.", "A-L",
)


def demo_plans(snapshot: PlanningSnapshot) -> tuple[PlanResult, ...]:
    if snapshot.event.kind == "Reopening":
        retained = tuple(assignment for assignment in snapshot.approved if assignment.hub)
        return (PlanResult(snapshot.revision, "Replan", (*retained, REOPENED_L), 44, 6),)
    return (
        PlanResult(snapshot.revision, "Greedy", GREEDY, 75),
        PlanResult(snapshot.revision, "Optimised", OPTIMISED, 53),
    )
