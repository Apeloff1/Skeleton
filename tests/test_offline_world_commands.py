"""Exercise the Windows console entrypoint before building the frozen executable."""
from __future__ import annotations

import json
from pathlib import Path
import runpy
import sys

import pytest

from skeleton.app import offline_cli

PROJECT = "studio_arena_fighting_glacial_fjord"
ENTRY = Path(__file__).resolve().parents[1] / "packaging/windows/offline_cli_entry.py"
PREVIEWS = [
    ("world-tools", "--example", PROJECT),
    ("scene-schedule", "--project", PROJECT, "--example"),
]


@pytest.mark.parametrize("preview", PREVIEWS)
def test_console_preview_from_outside_checkout(preview, capsys, tmp_path, monkeypatch):
    command, *args = preview
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["SkeletonOffline", command, "--trusted-local-operator", *args])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(ENTRY), run_name="__main__")
    assert result.value.code == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["file_write_performed"] is False
    assert list(tmp_path.iterdir()) == []
    if command == "world-tools":
        assert len(receipt["proof_digest"]) == 64
        assert receipt["graph"]["steps"][0]["request"]["arguments"]["project_id"] == PROJECT
    else:
        assert receipt["project_id"] == PROJECT
        assert len(receipt["schedule_digest"]) == 64
        assert receipt["replay_verified"] is True
        assert receipt["scene_count"] == len(receipt["timeline"]) > 0


@pytest.mark.parametrize("preview", PREVIEWS)
@pytest.mark.parametrize("flags", [
    [], ["--trusted-local"], ["--trusted-local-operator", "--model", "unrelated.json"],
])
def test_console_does_not_infer_approval_or_mix_model_flags(preview, flags, capsys):
    command, *args = preview
    with pytest.raises(SystemExit) as refused:
        offline_cli.main([command, *flags, *args])
    assert refused.value.code == 2
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(("command", "args"), [
    ("world-tools", ["--restore"]),
    ("world-tools", ["--graph", "{}", "--publish"]),
    ("world-tools", ["--graph", "{}", "--editor-directory"]),
    ("world-tools", ["--import-graph"]),
    ("scene-schedule", ["--project", PROJECT, "--verify-directory"]),
    ("scene-schedule", ["--project", PROJECT, "--publish-directory"]),
])
def test_console_explains_unsupported_private_files(command, args, monkeypatch, capsys, tmp_path):
    from skeleton.app import scene_schedule, world_tools

    owner = world_tools if command == "world-tools" else scene_schedule
    monkeypatch.setattr(owner, "os", object())  # No descriptor-relative open flags.
    with pytest.raises(SystemExit) as refused:
        offline_cli.main([command, "--trusted-local-operator", *args, str(tmp_path)])
    assert refused.value.code == 2
    assert "Use --example" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []
