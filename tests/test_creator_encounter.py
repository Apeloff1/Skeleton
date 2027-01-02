"""Live AI, salvage, physics contacts and replay evidence from both creator entry points."""
import json
import math

import pytest

from skeleton.app.cli import run_app_cli
from skeleton.app.creator_encounter import compare_routes, simulate
from skeleton.app.encounter_replay import page
from skeleton.app.offline_cli import main as offline


def test_same_map_and_pickups_replay_across_distinct_routes():
    north, direct, south = compare_routes(route="north")
    assert [report["settings"]["route"] for report in (north, direct, south)] == ["north", "direct", "south"]
    assert north["frames"][0] == south["frames"][0] == direct["frames"][0]
    assert direct == simulate(**direct["settings"])
    assert [report["status"] for report in (north, direct, south)] == ["escaped", "escaped", "caught"]
    assert north["tick"] > direct["tick"] > south["tick"]
    for report in (north, direct, south):
        frames = report["frames"]
        assert len(frames) == report["audit"]["verified_frames"] == report["tick"] + 1
        assert report["packed_tick"] == 18
        assert all(frame["positions"]["runner"] == [0, 0] for frame in frames[:19])
        assert all(frame["parts"] == 4 for frame in frames[18:])
        assert report["companion"] == {"seen": report["tick"], "advice": "extract now"}
        assert "runner" in report["audit"]["changed_actors"]
        assert {"STORE.INVARIANT_OK", "PARTITION.VALID", "JOURNAL.VALID"} <= set(report["audit"]["checks"])
        assert all(f["tick"] == i for i, f in enumerate(frames))
        for name, tick in report["alerts"].items():
            assert name not in frames[tick-1]["chasing"] and name in frames[tick]["chasing"]
            position = frames[tick-1]["positions"]
            assert math.dist(position[name], position["runner"]) <= report["settings"]["sight"]
        closest = min((math.dist(p["runner"], p[g]) - 1, f["tick"], g)
                      for f in frames for p in [f["positions"]] for g in p if g != "runner")
        assert report["closest"] == dict(zip(("clearance", "tick", "guard"), closest))
        if report["status"] == "escaped":
            assert math.dist(frames[-1]["positions"]["runner"], (24, 0)) < 1.25
            assert not report["caught_by"] and closest[0] > 0
        else:
            assert closest[2] in report["caught_by"] and closest[0] < 0 and closest[1] == report["tick"]


def test_idle_guards_empty_cargo_last_tick_and_expiry():
    result = simulate(seconds=1, cargo=0, distance=10, runner_speed=10, sight=2)
    assert result["status"] == "escaped" and result["tick"] == result["hz"]
    assert result["packed_tick"] == result["parts"] == 0 and result["alerts"] == {}
    assert result["audit"]["changed_actors"] == ["runner"]
    assert all(frame["cue"] == "extract now" for frame in result["frames"])
    timeout = simulate(seconds=1, cargo=12, sight=2)
    assert timeout["status"] == "timeout" and timeout["tick"] == timeout["hz"]
    assert timeout["packed_tick"] is None and timeout["parts"] < 12
    assert timeout["audit"]["changed_actors"] == []
    assert timeout["parts"] >= 4 and timeout["companion"]["advice"] == "keep scavenging"


def test_intercept_leads_moving_runner_and_guard_contacts_use_real_distance():
    pursue = simulate(seed=2)
    seek = simulate(seed=2, tactic="seek")
    first = min(pursue["alerts"].values())
    assert pursue["frames"][:first] == seek["frames"][:first]
    assert pursue["frames"] != seek["frames"]
    assert pursue["audit"]["timeline_digest"] != seek["audit"]["timeline_digest"]
    for report in (pursue, seek):
        for frame in report["frames"][:-1]:
            p = frame["positions"]
            assert all(math.dist(p["runner"], p[g]) >= 1 for g in p if g != "runner")


@pytest.mark.parametrize("settings", [
    {"seed": -1}, {"seed": 1000000}, {"guards": 0}, {"guards": 7}, {"distance": True},
    {"runner_speed": float("nan")}, {"guard_speed": 10}, {"sight": 1}, {"cargo": 13},
    {"seconds": 13}, {"route": ["direct"]}, {"tactic": "wander"},
])
def test_reject_malformed_or_unbounded_inputs(settings):
    with pytest.raises(ValueError):
        simulate(**settings)


@pytest.mark.parametrize("entry", [offline, run_app_cli])
def test_console_and_app_share_results_and_errors(entry, capsys):
    assert entry(["encounter-lab", "--seconds", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == simulate(seconds=1)
    assert entry(["encounter-lab", "--route", "south"]) == 0
    assert "caught" in capsys.readouterr().out
    assert entry(["encounter-lab", "--guards", "1.5", "--json"]) == 2
    failure = json.loads(capsys.readouterr().out)
    assert not failure["ok"] and "--guards" in failure["error"]


def test_html_includes_the_three_verified_runs_without_external_assets(capsys):
    assert offline(["encounter-lab", "--seconds", "1", "--route", "south", "--html"]) == 0
    html = capsys.readouterr().out
    assert "default-src 'none'" in html and "http:" not in html and "https:" not in html
    data = html.split('id="data">')[1].split("</script>")[0]
    assert json.loads(data) == compare_routes(seconds=1, route="south")
    assert "</script><input" not in page({"note": "</script><input>"})


def test_replay_failure_exports_no_partial_evidence(monkeypatch, capsys):
    from skeleton.simulation.ecs.timeline import StateTimeline

    def reject(_):
        raise RuntimeError("internal")

    monkeypatch.setattr(StateTimeline, "verify", reject)
    assert offline(["encounter-lab", "--seconds", "1", "--html"]) == 1
    captured = capsys.readouterr()
    assert not captured.out and "No replay was exported" in captured.err and "internal" not in captured.err
