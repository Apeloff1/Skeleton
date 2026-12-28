"""Exercise the CLI boundary, generated project and route validation."""
import argparse
import base64
import hashlib
import json
import re
from zipfile import ZipFile

import pytest

from skeleton.app.jeeves_studio_tools import (
    _archive, _build, _replay, add_expedition_parser, run_expedition,
)
from skeleton.jeeves.studio.pathfinder import Pathfinder


def command(*args):
    parser = argparse.ArgumentParser()
    add_expedition_parser(parser.add_subparsers())
    return run_expedition(parser.parse_args(["expedition", "--json", *args]))


def test_directed_pathfinder():
    graph = {0: [1, 2], 1: [0, 3], 2: [4], 3: [4]}
    assert Pathfinder().path(0, 4, graph) == [0, 2, 4]
    assert Pathfinder().path(0, 0, graph) == [0]
    assert Pathfinder().path(1, 2, graph) == [1, 0, 2]
    assert Pathfinder().path(4, 1, graph) == []


def test_preview_and_archive(tmp_path, capsys):
    assert command("--list") == 0
    assert "seer" in json.loads(capsys.readouterr().out)["kits"]
    assert command() == 0
    preview = json.loads(capsys.readouterr().out)
    assert not preview["created"] and preview["replay"]["extract"]
    target = tmp_path / "game.zip"
    assert command("--out", str(target)) == 0
    receipt = json.loads(capsys.readouterr().out)
    raw = target.read_bytes()
    assert receipt["sha256"] == hashlib.sha256(raw).hexdigest()
    assert receipt["bytes"] == len(raw)
    with ZipFile(target) as z:
        assert set(z.namelist()) == {"index.html", "expedition.json", "README.txt"}
        html = z.read("index.html")
        script = re.search(b"<script>(.*?)</script>", html, re.S).group(1)
        assert base64.b64encode(hashlib.sha256(script).digest()) in html
        source = z.read("expedition.json")
        assert source in script
        game = json.loads(source)
        assert _replay(game) == preview["replay"] == receipt["replay"]
        assert _archive(_build(game["settings"])) == raw
        assert b"--seed 84" in z.read("README.txt")
    assert command("--seed", "173", "--out", str(target)) == 2
    assert str(target) not in capsys.readouterr().out
    assert raw == target.read_bytes()
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize(("field", "value"), [
    ("--rooms", "0"), ("--rooms", "11"), ("--signal", "79"), ("--signal", "101"),
    ("--seed", "-1"), ("--seed", "2147483648"),
])
def test_out_of_range(tmp_path, field, value):
    target = tmp_path / "fail.zip"
    assert command(field, value, "--out", str(target)) == 2
    assert not target.exists()


@pytest.mark.parametrize("kit,era,size,signal,seed", [
    ("guard", "ash", "compact", 80, 0), ("runner", "void", "standard", 91, 73),
    ("seer", "crystal", "wide", 100, 2147483647),
])
@pytest.mark.parametrize("difficulty", ["easy", "normal", "hard", "ash"])
def test_playable_layouts(kit, era, size, signal, seed, difficulty):
    game = _build(dict(kit=kit, era=era, size=size, signal=signal, difficulty=difficulty,
                       seed=seed, rooms=10))
    assert game["replay"]["salvage"] > 0
    w, h = game["width"], game["height"]
    for room in game["rooms"]:
        assert len(room["tiles"]) == w*h
        assert set(room["enemies"]) <= set(room["loot"])
        assert not ({room["rune"], room["exit"], room["start"]} & room["loot"].keys())
        assert all(room["tiles"][pos] == 0 for pos in room["loot"])
        assert len(room["route"]) <= room["turns"]
    game["rooms"][0]["route"] = "L"
    with pytest.raises(ValueError):
        _replay(game)
