"""The same rule, receipt, game and progression identity must travel together."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
import zipfile

import pytest

from skeleton.context.pipeline import GameForgeRun
from skeleton.forge import mechanic_game as games
from skeleton.forge.playable_runtime import RUNTIME_PATH, SMOKE_PATH, save_profile_id
from skeleton.jeeves.ecosystem.mechanics import InvalidMechanic, mechanic_preview

SELECTION = {"family": "combat", "variant": 20, "controls": {"attack": 35, "defense": 20, "power": 90}}


def _read(reply):
    payload = base64.b64decode(reply["archive_base64"], validate=True)
    assert 0 < len(payload) == reply["bytes"] <= 512 * 1024
    assert hashlib.sha256(payload).hexdigest() == reply["archive_sha256"]
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == sorted(set(archive.namelist()))
        for member in archive.infolist():
            assert member.compress_type == zipfile.ZIP_STORED
            assert member.external_attr >> 16 == 0o100644
        return {key: archive.read(key).decode("utf-8") for key in archive.namelist()}


@pytest.fixture(scope="module")
def game():
    reply = games.build_mechanic_game(**SELECTION, genre="platformer")
    return reply, _read(reply)


def _save(files):
    return save_profile_id(hashlib.sha256(files["data/design_spec.json"].encode()).hexdigest())


def test_field_game_binds_the_selected_preview_and_score_to_the_published_source(game):
    reply, files = game
    card = json.loads(files[games.CHALLENGE_PATH])
    assert reply["filename"] == "jeeves-combat-20-platformer.zip"
    assert card["preview"] == reply["preview"] == mechanic_preview(**SELECTION)
    assert card["input"] == reply["input"] == SELECTION
    assert card["options"][card["correct"]] == "24"
    assert "Hits to remove 100 HP" in card["explanation"]
    assert reply["effect"] in files["PLAY.md"]
    digest = hashlib.sha256(files[games.CHALLENGE_PATH].encode()).hexdigest()
    assert digest in json.loads(files["data/design_spec.json"])["brief"]
    manifest = json.loads(files["data/interactive_runtime.json"])
    assert manifest["field_challenge"] == {"path": games.CHALLENGE_PATH, "sha256": digest, "points": 250}
    assert manifest["controls"]["field_challenge"] == reply["effect"]
    assert games.verify_mechanic_game(files)


def test_two_simultaneous_builds_use_independent_state_and_no_cwd_ledger(game, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    # Even a preview with equal damage must not let different settings share
    # the player's saved progression. Reordered inputs must be byte-identical.
    same = dict(reversed(list(SELECTION["controls"].items())))
    different = {**same, "attack": 36}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.map(lambda c: games.build_mechanic_game("combat", 20, c, "platformer"), (same, different))
    assert first == game[0]
    assert _save(_read(second)) != _save(game[1])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("patch", [
    {"family": "../combat"}, {"variant": 0}, {"variant": True}, {"variant": 21}, {"genre": ["platformer"]},
    {"genre": "unlisted"}, {"controls": None}, {"controls": {"attack": 35}}, {"family": "a11y", "controls": {}},
    {"controls": {**SELECTION["controls"], "power": True}}, {"controls": {**SELECTION["controls"], "attack": 251}},
    {"controls": {**SELECTION["controls"], "brief": "private"}},
])
def test_untrusted_inputs_fail_before_building(monkeypatch, patch):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid design reached Forge")

    monkeypatch.setattr(GameForgeRun, "execute", forbidden)
    with pytest.raises(InvalidMechanic):
        games.build_mechanic_game(**{**SELECTION, "genre": "puzzle", **patch})


@pytest.mark.parametrize("key", [
    games.CHALLENGE_PATH, RUNTIME_PATH, SMOKE_PATH, "data/design_spec.json", "data/interactive_runtime.json",
])
def test_replay_rejects_missing_or_changed_files(game, key):
    _, original = game
    files = dict(original)
    body = files.pop(key)
    assert not games.verify_mechanic_game(files)
    files[key] = body + "\n"
    assert not games.verify_mechanic_game(files)


def test_replay_checks_exact_data_types_and_answer(game):
    _, original = game
    for key, field, forged in (
        (games.CHALLENGE_PATH, "correct", False), (games.CHALLENGE_PATH, "correct", 2),
        ("data/design_spec.json", "version", True),
    ):
        doc = json.loads(original[key])
        doc[field] = forged
        changed = json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        assert not games.verify_mechanic_game({**original, key: changed})
    for malformed in ("", "[]", "x" * 16385, "{" * 1000, None):
        assert not games.verify_mechanic_game({**original, games.CHALLENGE_PATH: malformed})


def test_ephemeral_run_refuses_live_mode_and_publication(tmp_path):
    with pytest.raises(ValueError):
        GameForgeRun(ephemeral_root=Path("."))
    with pytest.raises(ValueError):
        GameForgeRun(ephemeral_root=tmp_path / "missing")
    with pytest.raises(ValueError):
        GameForgeRun(ephemeral_root=tmp_path, live=True)
    with pytest.raises(ValueError, match="cannot publish"):
        GameForgeRun(ephemeral_root=tmp_path).execute("A platformer", project_root=str(tmp_path / "target"))
    assert not (tmp_path / "target").exists()


def test_invalid_project_names_oversize_and_incomplete_source_fail_closed(game):
    _, files = game
    with pytest.raises(ValueError):
        games._archive({**files, "../outside": "x"})
    with pytest.raises(ValueError, match="budget"):
        games._archive({"project.godot": "x" * (512 * 1024 + 1)})
    with pytest.raises(ValueError, match="budget"):
        games._archive({f"files/{i}.txt": "" for i in range(257)})
    with pytest.raises(ValueError, match="Incomplete"):
        games._archive({**files, "scripts/unclosed.gd": "extends Node\nfunc _ready():\n    print(\n"})
