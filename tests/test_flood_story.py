import json
from copy import deepcopy
from pathlib import Path

import pytest

from checker import check_plan, greedy_plan
from data import load_scenario, trip_issue
from data.flood_story import closing_minute, closure_preview, story_finance, story_messages, story_snapshot
from solver import optimise


ANSWER_KEY = json.loads((Path(__file__).resolve().parents[1] / "data/flood_story_expected.json").read_text())
CASES = [
    ("opening", greedy_plan, 36, 24433, 12222, 1398),
    ("opening", optimise, 36, 24433, 12222, 1398),
    ("east", greedy_plan, 24, 15654, 7510, 3690),
    ("east", optimise, 24, 16025, 7631, 3650),
    ("full", greedy_plan, 16, 10571, 4900, 5191),
    ("full", optimise, 16, 10637, 4898, 5174),
]


@pytest.fixture
def baseline():
    source = story_snapshot()
    return story_finance(source, optimise(source))


@pytest.mark.parametrize(("scope", "planner", "scheduled", "revenue", "contribution", "loss"), CASES)
def test_story_acceptance(scope, planner, scheduled, revenue, contribution, loss, baseline):
    source = story_snapshot()
    if scope != "opening":
        source = closure_preview(story_snapshot(500), "A-east" if scope == "east" else "all-A")
    plan = planner(source)
    assert check_plan(source, plan) == []
    report = story_finance(source, plan, opening=baseline)
    assert report["scheduled"] == scheduled
    assert report["projected_close"] == {"revenue_rm": revenue, "contribution_rm": contribution, "loss_rm": loss}
    assert report["external_commitments_rm"] == {"locked-B": 29}
    assert report["committed_rm"] == 29
    case = scope + ("_greedy" if scope != "opening" and planner == greedy_plan else "_cp_sat")
    assert report["orders"].keys() == ANSWER_KEY["orders"].keys()
    for key, row in report["orders"].items():
        amounts = row["projected_close"]
        assert [row["trip_id"], amounts["revenue_rm"], amounts["contribution_rm"], amounts["loss_rm"]] == (
            ANSWER_KEY["orders"][key][case]
        )
    assert report["earned_so_far"] == dict.fromkeys(report["projected_close"], 0)
    assert report["remaining_forecast"] == report["projected_close"]
    for bucket in ("earned_so_far", "remaining_forecast", "projected_close", "change_from_opening"):
        for metric, total in report[bucket].items():
            assert total == sum(row[bucket][metric] for row in report["orders"].values())
    for metric, value in report["projected_close"].items():
        assert report["change_from_opening"][metric] == value - baseline["projected_close"][metric]


def test_messages_and_what_ifs_do_not_reveal_future_access():
    assert story_messages(499) == []
    messages = story_messages(940)
    assert len({row["id"] for row in messages}) == 4
    assert [row["kind"] for row in messages] == ["question", "confirmation", "estimate", "confirmation"]
    report = story_snapshot(500)
    assert report["events"] == [] and report["messages"] == messages[:1]
    assert story_snapshot(502)["messages"] == messages[:2]
    assert {e["gate"] for e in story_snapshot(502)["events"]} == {"A-east", "A-west"}
    for minute in (540, 720, 734):
        source = story_snapshot(minute)
        assert source["messages"] == messages[:3]
        assert all(e["access"] == "closed" for e in source["events"])
        assert "blocked access" in trip_issue(source, source["trips"]["A-O30"])
    reopened = story_snapshot(735)
    assert trip_issue(reopened, reopened["trips"]["A-O30"]) is None
    assert closure_preview(report, "all-A")["events"] != closure_preview(report, "A-east")["events"]
    assert report == story_snapshot(500)
    assert load_scenario("main", minute=500)["events"] == []


def test_last_trip_horizon_and_strategy_tradeoff(baseline):
    report = story_snapshot(500)
    full = closure_preview(report, "all-A")
    greedy = story_finance(full, greedy_plan(full), opening=baseline)
    cp = story_finance(full, optimise(full), opening=baseline)
    assert closing_minute(full) == 940 > max(t["end"] for t in full["trips"].values())
    for key, plan in (("O30", greedy), ("O31", cp)):
        trip = full["trips"][plan["orders"][key]["trip_id"]]
        assert (trip["truck"], trip["start"], trip["arrive"]) == ("B0", 855, 897 if key == "O30" else 874)
    assert {k: v - greedy["projected_close"][k] for k, v in cp["projected_close"].items()} == {
        "revenue_rm": 66, "contribution_rm": -2, "loss_rm": -17,
    }
    with pytest.raises(ValueError, match="snapshot"):
        story_finance(report, greedy_plan(full), opening=baseline)
