"""Give one Jeeves preview a playable, optional challenge in a Forge project.

A rule is recomputed from exact integer inputs. The only design text fed to
the game builder is a fixed brief and the digest of the complete field log.
Each build uses the ordinary checked emitter and an isolated quality ledger.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import tempfile
import zipfile
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from skeleton.jeeves.ecosystem.mechanics import InvalidMechanic, mechanic_catalog, mechanic_preview

from .game_design_spec import compile_brief
from .gdscript_check import check_files
from .mechanic_challenge import challenge_runtime, challenge_smoke
from .playable_runtime import PLAYABLE_GD, RUNTIME_PATH, SMOKE_GD, SMOKE_PATH, runtime_manifest
from .source_manifest import source_manifest

_STORIES = {
    "platformer": "A small platformer. Fantasy: Copperbell Ridge. Theme: moss. "
                  "Core loop: collect crystals and ring the summit bell.",
    "puzzle": "A small puzzle. Fantasy: Tidal Observatory. Theme: frost. "
              "Core loop: reconstruct the lost signal by stepping on the star pads in order.",
    "top_down_shooter": "A small top-down shooter. Fantasy: Neon Customs District. Theme: neon. "
                        "Core loop: clear the sentinels, collect salvage and cross the district.",
    "roguelike": "A small roguelike. Fantasy: Ember Vault. Theme: ember. "
                 "Core loop: recover the relic from the vault and find a way out.",
}
GENRES = tuple(_STORIES)
CHALLENGE_PATH = "data/field_challenge.json"
_RUNTIME = "data/interactive_runtime.json"
_LIMIT = 512 * 1024
_ACTION = "Press H for the field guide, then J. Pick 1, 2 or 3 to earn 250 points once per run. R restarts."


@lru_cache(maxsize=1)
def _families() -> dict[str, dict]:
    return {row["key"]: row for row in mechanic_catalog()["families"]}


def _encode(item: Any) -> str:
    return json.dumps(item, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _readings(preview: dict) -> dict[str, str]:
    """Use complete, displayable values, never truncated answers."""
    readings = {}
    for line in preview["lines"]:
        label, sep, value = line.partition(" · ")
        if not sep:
            continue
        if label == "Tokens":
            label, value = "Token count", str(len(value.split(", ")))
        elif label == "Route" and " → " in value:
            label, value = "Rooms on route", str(len(value.split(" → ")))
        if 0 < len(label) <= 52 and 0 < len(value) <= 64:
            readings[label] = value
    return readings


def _choices(family: dict, selection: dict, preview: dict) -> tuple[str, list[str]]:
    """Prefer distractors obtained by actually changing this rule's settings.

    For binary rules a third possible transmission is a missing reading.
    A constant output never has to serve as a trick question with two
    identical answers. Prefer a later field if it varies with the controls.
    """
    readings = _readings(preview)
    if not readings:
        raise RuntimeError("No bounded reading for this rule")
    candidates = {key: [value] for key, value in readings.items()}
    controls = family["controls"]
    choices = [{c["key"]: c[level] for c in controls} for level in ("min", "max", "initial")]
    choices.append({c["key"]: (c["min"] + c["max"]) // 2 for c in controls})
    if len(controls) > 1:
        choices.extend({**selection["controls"], c["key"]: c[level]}
                       for level in ("min", "max") for c in controls)
    seen = [selection["controls"]]
    for settings in choices:
        if settings in seen:
            continue
        seen.append(settings)
        other = mechanic_preview(selection["family"], selection["variant"], settings)
        for key, value in _readings(other).items():
            if key in candidates and value not in candidates[key]:
                candidates[key].append(value)
        if len(next(iter(candidates.values()))) >= 3:
            break
    key = max(candidates, key=lambda k: min(3, len(candidates[k])))
    answers = candidates[key][:3]
    first = answers[0]
    if len(answers) < 3:
        if first in ("yes", "no"):
            if len(answers) == 1:
                answers.append("yes" if first == "no" else "no")
        elif first.isdecimal():
            for offset in (1, 2):
                value = str(int(first) + offset)
                if value not in answers:
                    answers.append(value)
                if len(answers) == 3:
                    break
        else:
            # Some fixed categories have a distinct value in a neighbouring
            # variant even when none of this variant's controls change it.
            for offset in (1, 2):
                variant = (selection["variant"] + offset - 1) % family["count"] + 1
                alternative = mechanic_preview(selection["family"], variant, selection["controls"])
                value = _readings(alternative).get(key)
                if value and value not in answers:
                    answers.append(value)
                    if len(answers) == 3:
                        break
    # Supply plausible decoys for categorical rules with a single possible
    # result or two possible branches. Only the true reading is credited.
    alternatives = {
        ("cooking", "Buff"): ("haste", "shield"),
        ("dialogue_trees", "Next"): ("branch b",),
        ("biomes", "Unprotected hazards"): ("heat", "fog", "none"),
        ("ladders", "Direction"): ("0",),
        ("endings", "Beats"): ("intro, resolve",),
    }
    for fallback in (*alternatives.get((selection["family"], key), ()), "No reading", "Signal pending"):
        if len(answers) < 3 and fallback not in answers:
            answers.append(fallback)
    return key, answers


def _clue(answers: list[str]) -> str:
    """Give players enough information to solve it without the original UI."""
    value = answers[0]
    if all(x.isdecimal() for x in answers):
        total = sum(map(int, value))
        if all(sum(map(int, x)) != total for x in answers[1:]):
            return f"The operator added up the digits in the reading and got {total}."
    same = [x for x in answers[1:] if len(x) == len(value)]
    noun = "character" if len(value) == 1 else "characters"
    clue = f"The log records {len(value)} {noun}, including any spaces or punctuation."
    if not same:
        return clue
    # One differing position per remaining alternative is always sufficient.
    marks = sorted({next(i for i, (a, b) in enumerate(zip(value, x)) if a != b) for x in same})
    mask = "".join(char if i in marks else "·" for i, char in enumerate(value))
    return "The receiver recovered these positions. Each dot stands for one missing character. " + mask


def field_challenge(family: str, variant: int, controls: dict[str, int], genre: str) -> dict[str, Any]:
    if type(genre) is not str or genre not in _STORIES:
        raise InvalidMechanic("Choose a supported game genre")
    if type(controls) is not dict or not 1 <= len(controls) <= 3 or any(type(k) is not str for k in controls):
        raise InvalidMechanic("Supply the selected family's explicit controls")
    selected = dict(family=family, variant=variant, controls=controls.copy())
    preview = mechanic_preview(**selected)
    descriptor = _families()[family]
    field, answers = _choices(descriptor, selected, preview)
    clue = _clue(answers)
    result = answers[0]
    # Canonical input order avoids leaking request order into the answer key.
    position = int(_digest(_encode(selected))[:8], 16) % 3
    answers.insert(position, answers.pop(0))
    settings = " / ".join(f"{c['label']} {selected['controls'][c['key']]}" for c in descriptor["controls"])
    prompt = f"{settings}. Recover the reading for “{field}”."
    if len(prompt) > 140:
        settings = " / ".join(f"{c['key']} {selected['controls'][c['key']]}" for c in descriptor["controls"])
        prompt = f"{settings}. Recover the reading for “{field}”."
    challenge = dict(
        schema_version="skeleton.forge.field_challenge.v1",
        input=selected, preview=preview, genre=genre,
        title=f"{descriptor['title']} · Variant {variant}",
        prompt=prompt,
        options=answers, correct=position, hint=clue,
        explanation=f"{preview['name']} recorded “{field}” as {result}.",
    )
    # Show useful consequences after a player makes a choice. Add only
    # complete readings, preserving the same display budget as the client.
    for label, value in _readings(preview).items():
        if label == field:
            continue
        extended = challenge["explanation"] + f"  ·  {label} {value}"
        if len(extended) <= 180:
            challenge["explanation"] = extended
    for key, limit in (("title", 64), ("prompt", 140), ("hint", 150), ("explanation", 180)):
        if not challenge[key].isprintable() or len(challenge[key]) > limit:
            raise RuntimeError("Field log display budget exceeded")
    if len(_encode(challenge).encode()) > 16384:
        raise RuntimeError("Field log size exceeded")
    return challenge


def _brief(genre: str, log: str) -> str:
    # Forge derives the records path from the complete design, including this
    # digest. Two selections never share records merely because a title matches.
    return f"{_STORIES[genre]} Field challenge SHA256 {_digest(log)}."


def _runtime(spec: dict, log: str) -> str:
    manifest = runtime_manifest(spec)
    manifest["field_challenge"] = {"path": CHALLENGE_PATH, "sha256": _digest(log), "points": 250}
    manifest["controls"]["field_challenge"] = _ACTION
    return _encode(manifest)


def verify_mechanic_game(files: Mapping[str, str]) -> bool:
    """Replay the selected rule as data and compare the maintained templates.

    This check never imports scripts from an archive or plays the project.
    It supplements the normal game checks and grants no release authority.
    """
    try:
        log = files[CHALLENGE_PATH]
        if type(log) is not str or len(log.encode()) > 16384:
            return False
        item = json.loads(log)
        selection = item["input"]
        genre = item["genre"]
        expected = field_challenge(selection["family"], selection["variant"], selection["controls"], genre)
        if log != _encode(expected):
            return False
        spec = json.loads(files["data/design_spec.json"])
        brief = _brief(genre, log)
        return (
            files["data/design_spec.json"] == _encode(compile_brief(brief, era=spec["era"]))
            and files[_RUNTIME] == _runtime(spec, log)
            and files[RUNTIME_PATH] == challenge_runtime(PLAYABLE_GD)
            and files[SMOKE_PATH] == challenge_smoke(SMOKE_GD)
        )
    except (AttributeError, ImportError, LookupError, TypeError, ValueError, RuntimeError):
        return False


def _archive(files: dict[str, str]) -> bytes:
    if len(files) > 256 or sum(len(text.encode()) for text in files.values()) > _LIMIT:
        raise ValueError("Field game exceeds the source budget")
    source_manifest(files)  # canonical projector path and alias validation
    if check_files(files):
        raise ValueError("Incomplete field game")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", allowZip64=False) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, files[name].encode("utf-8"))
    if out.tell() > _LIMIT:
        raise ValueError("Field game exceeds the archive budget")
    return out.getvalue()


def build_mechanic_game(family: str, variant: int, controls: dict[str, int], genre: str) -> dict[str, Any]:
    """Build a fresh unsaved project. No arbitrary text or external code enters the build."""
    challenge = field_challenge(family, variant, controls, genre)
    log = _encode(challenge)
    from skeleton.context.pipeline import GameForgeRun
    from .game_builder import build_playable_game

    with tempfile.TemporaryDirectory(prefix="forge-field-") as root:
        built = build_playable_game(
            _brief(genre, log), playtest_mode="off", deadline_s=20,
            runner=GameForgeRun(ephemeral_root=Path(root)),
        )
    if built.get("ok") is not True or not built.get("files"):
        raise RuntimeError("Forge could not generate this field game")
    files = dict(built["files"])
    if built["spec"]["genre"] != ("rpg_roguelike" if genre == "roguelike" else genre):
        raise RuntimeError("Forge emitted the wrong genre")
    files[CHALLENGE_PATH] = log
    files[RUNTIME_PATH] = challenge_runtime(files[RUNTIME_PATH])
    files[SMOKE_PATH] = challenge_smoke(files[SMOKE_PATH])
    files[_RUNTIME] = _runtime(built["spec"], log)
    # Transient worker identifiers are internal evidence, never part of
    # gameplay. Omit them from the reproducible download, without inventing
    # replacement run IDs or changing the original builder's receipts.
    content = json.loads(files["data/content_bundle.json"])
    content["animation"].pop("run_id", None)
    content["combat_design"].pop("pipeline_run_id", None)
    files["data/content_bundle.json"] = _encode(content)
    files["PLAY.md"] += (
        f"\n## Field challenge\n\n{challenge['title']}\n\n{_ACTION}\n\n"
        "The field challenge is optional. You can also click the challenge tab "
        "and an answer while paused. Your first pick is final for this run. "
        "The guide lets you review the result. This generated ZIP includes "
        "the replay script for independent testing. Building it did not run Godot.\n"
    )
    if not verify_mechanic_game(files):
        raise RuntimeError("Could not verify field game against its selected rule")
    payload = _archive(files)
    return dict(
        schema_version="skeleton.jeeves.mechanic_game.v1", genre=genre, input=challenge["input"],
        preview=challenge["preview"], effect=_ACTION, filename=f"jeeves-{family}-{variant}-{genre}.zip",
        bytes=len(payload), archive_sha256=hashlib.sha256(payload).hexdigest(),
        archive_base64=base64.b64encode(payload).decode("ascii"),
    )
