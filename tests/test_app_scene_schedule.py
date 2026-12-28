"""Rehearse and verify authored schedules through the installed app."""
from __future__ import annotations

import io
import json
import os
import sys

import pytest

from skeleton.app.cli import run_app_cli

PROJECT = "studio_arena_fighting_glacial_fjord"
COMMAND = ["scene-schedule", "--project", PROJECT]
TRUST = "--trusted-local-operator"


def invoke(capsys, *args):
    assert run_app_cli([*COMMAND, TRUST, *args]) == 0
    return json.loads(capsys.readouterr().out)


def refuse(capsys, *args):
    with pytest.raises(SystemExit) as error:
        run_app_cli([*COMMAND, *args])
    assert error.value.code == 2
    captured = capsys.readouterr()
    assert not captured.out and captured.err
    return captured.err


@pytest.fixture
def preview(capsys):
    receipt = invoke(capsys, "--example")
    pins = ["--expected-source", receipt["source_digest"], "--expected-session", receipt["session_digest"]]
    return receipt, pins


def test_example_is_guarded_and_read_only(capsys, preview):
    receipt, pins = preview
    assert receipt["project_id"] == PROJECT and receipt["replay_verified"]
    assert not receipt["file_write_performed"] and not receipt["release_certified"]
    assert [row["scene_id"] for row in receipt["timeline"]] == ["origin", "contest", "settlement"]
    refuse(capsys, "--example")
    refuse(capsys, TRUST, "--example", *pins)
    refuse(capsys, TRUST, "--schedule", json.dumps(receipt["schedule_request"]))


def test_edit_stdin_and_require_matching_source_and_session(monkeypatch, capsys, preview):
    receipt, pins = preview
    request = receipt["schedule_request"]
    request["min_start_ticks"]["contest"] = 80
    request["scene_ticks"]["contest"] = 17
    raw = json.dumps(request)
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw.encode())))
    replay = invoke(capsys, *pins, "--schedule", "-")
    assert replay == invoke(capsys, *pins, "--schedule", raw)
    assert replay["schedule_digest"] != receipt["schedule_digest"]
    assert replay["timeline"][1]["start_tick"] == 80
    assert replay["timeline"][1]["end_tick"] == 97
    assert replay["timeline"][2]["start_tick"] >= 97
    for index in (1, 3):
        stale = pins.copy()
        stale[index] = "0" * 64
        assert "stale" in refuse(capsys, TRUST, *stale, "--schedule", raw)


def test_stdin_is_strict_utf8_and_bounded(monkeypatch, capsys, preview):
    receipt, pins = preview
    raw = json.dumps(receipt["schedule_request"]).encode()
    for payload in (raw + b"\xff", b'{"scene_ticks":{},' + raw[1:], raw.ljust(65536)):
        stream = io.BytesIO(payload)
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(stream))
        refuse(capsys, TRUST, *pins, "--schedule", "-")
        assert stream.tell() <= 16385


@pytest.mark.skipif(os.name != "posix", reason="private directory descriptors required")
def test_exclusive_publication_and_canonical_restore(tmp_path, capsys, preview):
    receipt, pins = preview
    publish = ["--publish-directory", str(tmp_path)]
    verify = ["--verify-directory", str(tmp_path)]
    schedule = ["--schedule", json.dumps(receipt["schedule_request"])]
    refuse(capsys, TRUST, "--example", *publish)
    refuse(capsys, *pins, *schedule, *publish)
    assert not list(tmp_path.iterdir())
    result = invoke(capsys, *pins, *schedule, *publish)
    assert result["publication"]["file_write_performed"] and result["schedule"] == receipt
    path = tmp_path / "scene_schedule.json"
    assert not path.stat().st_mode & 0o077 and path.stat().st_nlink == 1
    refuse(capsys, TRUST, *pins, *schedule, *publish)
    assert list(tmp_path.iterdir()) == [path]
    assert invoke(capsys, *pins, *verify) == receipt
    refuse(capsys, TRUST, *pins[:-1], "0" * 64, *verify)
    # Python treats 1 == True. A verified boolean must keep its JSON type.
    path.write_text(json.dumps({**receipt, "replay_verified": 1}), encoding="utf-8")
    assert "canonical replay" in refuse(capsys, TRUST, *pins, *verify)
    receipt["timeline"][0]["end_tick"] += 1
    path.write_text(json.dumps(receipt), encoding="utf-8")
    assert "canonical replay" in refuse(capsys, TRUST, *pins, *verify)


@pytest.mark.skipif(os.name != "posix", reason="private directory descriptors required")
def test_private_stable_read_handles_short_blocks(tmp_path, capsys, preview, monkeypatch):
    receipt, pins = preview
    verify = [*pins, "--verify-directory", str(tmp_path)]
    path = tmp_path / "scene_schedule.json"
    path.write_text(json.dumps(receipt), encoding="utf-8")
    path.chmod(0o644)
    assert "private" in refuse(capsys, TRUST, *verify)
    path.chmod(0o600)
    link = tmp_path / "extra"
    os.link(path, link)
    assert "private" in refuse(capsys, TRUST, *verify)
    link.unlink()
    inode = path.stat().st_ino
    read = os.read

    def short_read(handle, count):
        if os.fstat(handle).st_ino == inode:
            count = min(19, count)
        return read(handle, count)

    monkeypatch.setattr(os, "read", short_read)
    assert invoke(capsys, *verify) == receipt
