import json
from pathlib import Path

import pytest

from checker import check_plan, greedy_plan
from data import dispatch_day_script, dispatch_day_snapshot, load_scenario
from solver import optimise


KEY = json.loads((Path(__file__).resolve().parents[1] / "data/dispatch_day_expected.json").read_text())


@pytest.mark.parametrize("minute", [480, 500, 518, 606])
def test_shared_checkpoint(minute):
    source = load_scenario("dispatch_day", minute=minute)
    assert source == dispatch_day_snapshot(minute)
    expected = KEY["checkpoints"][str(minute)]
    for planner in (greedy_plan, optimise):
        plan = planner(source)
        assert check_plan(source, plan) == []
        assert plan["total_cost"] == expected["loss_rm"]
        for key, row in plan["orders"].items():
            status = row["ledger"]["outcome"]
            group = "unassigned" if row["trip_id"] is None else status
            assert key in expected[group]
        assert plan["ledger"]["committed"] == 18


def test_day_views_do_not_leak_future_actions_or_releases():
    opening = load_scenario("dispatch_day")
    assert set(opening["orders"]) == {"SUP", "MEAL", "G1"}
    assert opening["operations"] == dispatch_day_script()[:1]
    at_565 = dispatch_day_snapshot(565)
    later = dispatch_day_snapshot(606)
    assert at_565["replenishments"][0]["confirmed"] is False
    assert later["replenishments"][0]["confirmed"] is True
    assert later["orders"]["G1"]["customer"] == later["orders"]["G2"]["customer"]
    assert later["history"]["SUP"]["status"] == "delivered"
    assert later["history"]["MEAL"]["status"] == "cancelled"
