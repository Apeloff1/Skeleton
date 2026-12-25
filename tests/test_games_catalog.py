"""Offline command discovery, dispatch and packaged game integration."""

import json

import pytest

from skeleton import __main__ as app


def test_catalog_filters_without_loading_games(monkeypatch, capsys):
    monkeypatch.setattr(app, "import_module", lambda name: pytest.fail(name))
    assert app.main(["games", "list", "SALVAGE", "--json"]) == 0
    catalog = json.loads(capsys.readouterr().out)
    assert catalog["schema"] == "skeleton.games.v1"
    assert catalog["commands"]
    assert all("salvage" in str(row).lower() for row in catalog["commands"])
    assert app.main(["games", "os.system"]) == 2
    assert "Unknown game command" in capsys.readouterr().err


@pytest.mark.parametrize("name", app._GAME_TOOLS)
def test_playable_command_is_installed(name, capsys):
    with pytest.raises(SystemExit) as exit_status:
        app.main(["games", name, "--help"])
    assert exit_status.value.code == 0
    assert "usage" in capsys.readouterr().out.lower()
    if name.startswith(("arena-control", "combat-", "weather-", "scene-")):
        with pytest.raises(SystemExit) as exit_status:
            app.main([name, "--help"])
        assert exit_status.value.code == 0
        assert "usage" in capsys.readouterr().out.lower()


def test_local_world_and_ridge(capsys):
    assert app.main(["games", "world", "--missions", "--npc-report"]) == 0
    assert json.loads(capsys.readouterr().out)["product"]["missions"]
    assert app.main(["games", "ridge", "list"]) == 0
    assert "campaign" in {item["id"] for item in json.loads(capsys.readouterr().out)["commands"]}


def test_direct_and_grouped_gameplay_agree(capsys):
    assert app.main(["games", "arena-control-accept", "demo"]) == 0
    session = json.loads(capsys.readouterr().out)
    assert session["author_receipt"]["after_digest"]
    assert app.main(["arena-control-accept", "demo"]) == 0
    assert json.loads(capsys.readouterr().out) == session


def test_authored_player_campaign_can_pass_production_replay(capsys):
    assert app.main(["games", "combat-campaign-author", "player", "demo"]) == 0
    authored = json.loads(capsys.readouterr().out)
    assert app.main([
        "combat-campaign-production-accept", "accept", "--author-report-json", json.dumps(authored),
    ]) == 0
    assert json.loads(capsys.readouterr().out)["author_receipt"] == authored["receipt"]


def test_survival_weather_example_still_replays(capsys):
    assert app.main(["scene-weather", "survival-demo"]) == 0
    session = json.loads(capsys.readouterr().out)
    assert "survival_source" in session["source"]
    assert app.main(["scene-weather", "verify", "--session-json", json.dumps(session)]) == 0
    assert json.loads(capsys.readouterr().out) == session
