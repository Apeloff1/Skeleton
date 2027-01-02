"""The planner, JSON replay and local browser must agree on each objective."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import shutil
from zipfile import ZipFile

import pytest

from skeleton.app.jeeves_studio_tools import (
    CONTRACTS, _archive, _build, _replay, add_expedition_parser, run_expedition,
)
from skeleton.jeeves.studio.daily_challenge import DailyChallenge


def settings(**overrides):
    return dict(dict(seed=0, kit="runner", difficulty="normal", size="compact", rooms=1,
                     signal=80, era="crystal"), **overrides)


def test_classic_has_no_objectives_or_extra_rewards():
    classic = _build(settings(contract="classic"))
    original = _build(settings())
    assert classic["rooms"] == original["rooms"]
    assert classic["replay"] == original["replay"]
    assert "contract" not in original["rooms"][0]
    with pytest.raises(ValueError):
        _build(settings(contract="unknown"))


@pytest.mark.parametrize("contract", CONTRACTS[1:])
@pytest.mark.parametrize(("seed", "signal", "difficulty", "kit", "size", "era"), [
    (0, 80, "ash", "guard", "compact", "ash"),
    (2147483647, 100, "easy", "seer", "wide", "void"),
])
def test_all_contracts_round_trip_and_pay_per_room(contract, seed, signal, difficulty, kit, size, era):
    options = settings(contract=contract, rooms=10, seed=seed, signal=signal,
                       difficulty=difficulty, kit=kit, size=size, era=era)
    game = _build(options)
    payload = _archive(game)
    assert _archive(_build(options)) == payload
    with ZipFile(io.BytesIO(payload)) as archive:
        source = json.loads(archive.read("expedition.json"))
        script = archive.read("index.html").split(b"<script>")[1].split(b"</script>")[0]
        pin = base64.b64encode(hashlib.sha256(script).digest())
        assert b"script-src 'sha256-" + pin + b"'" in archive.read("index.html")
        assert f"--contract {contract}" in archive.read("README.txt").decode()
    assert _replay(source) == game["replay"]
    total = 0
    width = game["width"]
    for i, (room, checkpoint) in enumerate(zip(game["rooms"], game["replay"]["checkpoints"], strict=True)):
        spec = room["contract"]
        kind = contract
        if contract == "seeded":
            kind = DailyChallenge(seed + 7919 * i).generate()["kind"]
        assert spec["kind"] == kind
        assert spec["goal"] and spec["bonus"] > 0
        assert len(room["route"]) <= room["turns"]
        cursor = room["start"]
        visited = set()
        for step in room["route"]:
            cursor += {"U": -width, "D": width, "L": -1, "R": 1}[step]
            visited.add(cursor)
        markers = spec.get("cells", [])
        assert set(markers) <= visited and len(markers) == len(set(markers))
        assert not set(markers).intersection([room["start"], room["exit"], room["rune"]])
        haul = sum(room["loot"].get(j, 0) for j in visited)
        total += haul + room["chest"] + spec["bonus"]
        proof = checkpoint["progress"]["contract"]
        assert proof["kind"] == kind and proof["bonus"] == spec["bonus"]
        if kind == "speedrun":
            assert proof["achieved"] <= spec["target"] == room["turns"]
        elif kind == "salvage_rush":
            assert proof["achieved"] == haul >= 60
        elif kind == "high_optical":
            assert 96 <= proof["achieved"] <= 100
        elif kind == "boss_only":
            assert proof["achieved"] == len(markers) == len(spec["phases"])
        else:
            assert kind == "no_damage" and proof["achieved"] == 0
        assert checkpoint["salvage"] == total
    assert game["replay"]["salvage"] == total


def test_invalid_or_missing_objective_never_pays():
    game = _build(settings(contract="boss_only"))
    room = game["rooms"][0]
    room["contract"]["cells"].reverse()
    with pytest.raises(ValueError):
        _replay(game)
    room.pop("contract")
    with pytest.raises(ValueError):
        _replay(game)
    game = _build(settings(contract="salvage_rush"))
    game["rooms"][0]["loot"].clear()
    with pytest.raises(ValueError, match="failed"):
        _replay(game)
    game = _build(settings(contract="speedrun"))
    game["rooms"][0]["turns"] += 1
    with pytest.raises(ValueError, match="failed"):
        _replay(game)


def test_cli_catalog_preview_and_archive_agree(tmp_path, capsys):
    parser = argparse.ArgumentParser()
    add_expedition_parser(parser.add_subparsers())

    def run(*args):
        assert run_expedition(parser.parse_args(["expedition", "--json", *args])) == 0
        return json.loads(capsys.readouterr().out)

    assert run("--list")["contracts"] == list(CONTRACTS)
    opts = ["--contract", "seeded", "--rooms", "10"]
    preview = run(*opts)
    assert len({r["contract"]["kind"] for r in preview["rooms"]}) > 1
    target = tmp_path / "seeded.zip"
    saved = run(*opts, "--out", str(target))
    assert preview["rooms"] == saved["rooms"] and saved["created"]
    with ZipFile(target) as z:
        game = json.loads(z.read("expedition.json"))
        assert [r["contract"] for r in game["rooms"]] == [r["contract"] for r in preview["rooms"]]
        assert _replay(game) == preview["replay"]


def test_browser_restrictions_recovery_and_scores():
    playwright = pytest.importorskip("playwright.sync_api")
    executable = shutil.which("chromium") or shutil.which("google-chrome")
    if not executable:
        pytest.skip("local Chromium required")

    # Deliberate detours on these seeded maps. Each fails a different rule.
    detours = {
        "no_damage": (0, "UURUUU", "Contract failed"),
        "high_optical": (0, "RRRDRRUUUUUURDDDRDRRRDDD", "Complete the contract"),
        "salvage_rush": (1, "RRRDDRDRDDRURRRUUUURUUU", "Complete the contract"),
        "speedrun": (0, "RL" * 22, "Out of moves"),
        "boss_only": (0, "RRURRRUU", "Find the rune"),
    }
    with playwright.sync_playwright() as engine:
        browser = engine.chromium.launch(executable_path=executable, headless=True)
        try:
            for contract in CONTRACTS:
                seed, detour, goal = detours.get(contract, (0, "", ""))
                game = _build(settings(contract=contract, seed=seed, rooms=5 if contract == "seeded" else 1))
                with ZipFile(io.BytesIO(_archive(game))) as z:
                    html = z.read("index.html").decode()
                page = browser.new_page(offline=True, viewport={"width": 390, "height": 844})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_default_timeout(5000)
                page.set_content(html)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert page.locator("#contract").is_visible() == (contract != "classic")

                def walk(route):
                    page.evaluate("""s => {for (const step of s){
                        const key = {U:"ArrowUp", D:"s", L:"a", R:"ArrowRight"}[step];
                        document.dispatchEvent(new KeyboardEvent('keydown', {key}));
                    }}""", route)

                initial = page.inner_text("#stats")
                if detour:
                    walk(detour)
                    assert page.inner_text("#goal") == goal, contract
                    if contract == "boss_only":
                        damage = game["rooms"][0]["contract"]["backlash"]
                        assert page.inner_text("#stats").startswith(f"{100 - damage} HP")
                        assert "Next seal 1" in page.inner_text("#progress")
                    page.locator("#undo").click()
                    assert "Move undone" in page.text_content("#log")
                    page.locator("#retry").click()
                    assert page.inner_text("#stats") == initial
                for room in game["rooms"]:
                    if contract != "classic":
                        assert page.inner_text("#task") == room["contract"]["goal"]
                    walk(room["route"])
                assert page.inner_text("#goal") == "Extracted"
                assert page.inner_text("#stats").endswith(f"{game['replay']['salvage']} pts")
                page.locator("#restart").click()
                assert page.inner_text("#stats") == initial
                assert not errors, errors
                page.close()
        finally:
            browser.close()
