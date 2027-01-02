"""Check installed operator routing without granting a model any release authority."""
import json
from unittest.mock import patch
from zipfile import ZipFile

import pytest

from skeleton.app import offline_cli
from skeleton.app.cli import run_app_cli


@pytest.mark.parametrize("entry", [run_app_cli, offline_cli.main])
def test_creator_commands_are_separate_from_model_options(entry, capsys, tmp_path):
    with patch("skeleton.app.creator_desktop.main", return_value=0) as open_gui:
        assert entry(["creator"]) == 0
        open_gui.assert_called_once_with()
    with pytest.raises(SystemExit):
        entry(["creator", "--prompt", "private"])
    with pytest.raises(SystemExit):
        entry(["expedition", "--deployment", "test"])
    target = tmp_path / "Jeeves Expedition.zip"
    assert entry(["expedition", "--rooms", "3", "--out", str(target), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["created"]
    with ZipFile(target) as games:
        assert "index.html" in games.namelist()
    assert entry(["dragon-game", "--original", "--trusted-local-operator", "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["plan_digest"] and not plan["exported"] and not plan["training_authorized"]
    assert entry(["story", "--list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["count"] >= 512


def test_check_game_without_engine_or_export(tmp_path, capsys):
    with patch("skeleton.godot_export.certify.GodotRunner", side_effect=AssertionError("engine started")):
        assert run_app_cli(["godot-check", "--cases", "--json"]) == 0
        assert any(case["case"] == "GFD-00" for case in json.loads(capsys.readouterr().out))
        assert run_app_cli(["godot-check", str(tmp_path)]) == 2
        assert run_app_cli(["godot-check", "--trusted-local-operator", "--json", str(tmp_path)]) == 1
        report = json.loads(capsys.readouterr().out)
        assert not report["engine_run"] and not report["export_run"] and not report["release_certified"]
        assert report["projects"][0]["checks"][0]["case_id"] == "GFD-00"
        assert not report["projects"][0]["passed"]
        assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("options", [
    ["genesis", "--bootstrap", "--approve-candidate-only"],
    ["supervised", "--train", "--approve-candidate-only"],
    ["candidate", "--train-native"],
    ["qualification", "--run-native"],
    ["--trusted-local-operator", "qualification", "--run-native"],
    ["--trusted-local-operator", "candidate", "--preflight", "--approve"],
    ["guards", "--bootstrap"],
    ["--trusted-local", "genesis", "--bootstrap"],
])
def test_no_implicit_operator_approval_or_abbreviations(options):
    with pytest.raises(SystemExit) as error:
        run_app_cli(["model-lab", *options])
    assert error.value.code == 2


def test_approved_local_operation_does_not_approve_training(capsys):
    result = run_app_cli(["model-lab", "--trusted-local-operator", "candidate", "--train-native"])
    assert result == 2
    assert "explicit-operator-approval-required" in capsys.readouterr().err


@pytest.mark.parametrize(("owner", "count", "expected", "denial"), [
    ("qualification", "count", 480, "qualification_issued"),
    ("candidate", "count", 576, "model_trained"),
    ("genesis", "cases", 288, "native_training_executed"),
    ("guards", "total", 384, "real_model_tested"),
])
def test_model_lab_defaults_never_measure_or_start_inference(owner, count, expected, denial, capsys):
    assert run_app_cli(["model-lab", owner]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result[count] == expected and result[denial] is False
    assert result.get("failed", 0) == 0
