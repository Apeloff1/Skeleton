"""Game audio and research cues feed independent, offline product operations."""
from __future__ import annotations

import base64
from hashlib import sha256
from io import BytesIO
import json
import wave

import pytest

from skeleton.app import capability_index
from skeleton.audio.eras.law import ERAS
from skeleton.audio.original_synthesis import AudioError, SoundPatch, forge_voice, synthesize
from skeleton.cue.gb46.conductor import reference_cue
from skeleton.forge.eras import ERA_IDS
from skeleton.forge.game_design_spec import compile_brief
from skeleton.forge.playable_runtime import _sound_bank
from skeleton.research.social.ingest import ingest


def test_forge_eras_select_one_profile_per_bank_and_reproduce_all_six_cues(monkeypatch):
    selectors = []
    load = capability_index.load_capability

    def observe(package, ordinal):
        selectors.append((package, ordinal))
        return load(package, ordinal)

    monkeypatch.setattr(capability_index, "load_capability", observe)
    families, impacts = set(), set()
    for era in ERA_IDS:
        spec = compile_brief("A small platformer. Theme: moss.", era=era)
        selectors.clear()
        text = _sound_bank("moss", spec)
        assert len(text.encode()) <= 32768
        assert len(selectors) == 1 and selectors[0][0] == "skeleton.audio.eras.caps"
        ordinal = selectors[0][1]
        cues = json.loads(text)["cues"]
        assert len(cues) == 6
        impacts.add(cues["hit"]["pcm"])
        for entry in cues.values():
            tuning = entry["tuning"]
            assert tuning["id"] == f"ERA5120-{ordinal:04d}"
            assert len(tuning["pulse_sha256"]) == 64
            families.add(tuning["family"])
            patch = SoundPatch.from_mapping(entry["patch"])
            assert 0 < patch.gain_permille <= 250 and patch.sample_rate == 8000
            rendered = synthesize(patch)
            assert entry["receipt"] == rendered.receipt()
            with wave.open(BytesIO(rendered.wav_bytes), "rb") as wav:
                assert wav.readframes(wav.getnframes()) == base64.b64decode(entry["pcm"], validate=True)
        assert text == _sound_bank("moss", spec)
    assert families == set(ERAS)
    assert len(impacts) == len(ERA_IDS)


def test_era_uses_only_fixed_catalog_names_and_trusted_profile_bounds(monkeypatch):
    assert forge_voice("arcade_golden_age", "0" * 64)[0].CAP_ID == "ERA5120-0001"
    assert forge_voice("city_builder", f"{319:016x}" + "0" * 48)[0].CAP_ID == "ERA5120-5120"
    assert forge_voice("os.system", "0" * 64)[0].ERA == "wave"
    with pytest.raises(AudioError, match="digest"):
        forge_voice("arcade_golden_age", "../untrusted")
    module = forge_voice("stealth", "0" * 64)[0]
    monkeypatch.setattr(capability_index, "load_capability", lambda *_: module)
    with pytest.raises(AudioError, match="identity"):
        forge_voice("arcade_golden_age", "0" * 64)


def test_reference_queue_deduplicates_sources_balances_houses_and_discards_text(monkeypatch):
    selectors = []
    load = capability_index.load_capability

    def observe(package, ordinal):
        selectors.append((package, ordinal))
        return load(package, ordinal)

    monkeypatch.setattr(capability_index, "load_capability", observe)
    stimulus = (
        "PRIVATE-CANARY https://github.com/Example/Repo?key=PRIVATE-CANARY "
        "https://github.com/example/repo/issues/9 https://github.com/other/second "
        "https://arxiv.org/abs/2401.01234 https://arxiv.org/pdf/2401.01234.pdf "
        "https://x.com/A/status/9988 https://twitter.com/B/status/9988 "
        "https://web.archive.org/web/2020/https://other.org https://xarchive.net/about"
    )
    result = ingest(stimulus)
    queue = result["review_queue"]
    assert [row["card_index"] for row in queue] == [0, 3, 5, 7, 8]
    assert [row["action"] for row in queue] == [
        "check-license", "check-version", "check-original", "check-capture", "check-capture",
    ]
    assert len(selectors) == 5
    assert all(package == "skeleton.cue.gb46.caps" and 1 <= n <= 2560 for package, n in selectors)
    assert all(row["cue"]["stored_prose"] == 0 for row in queue)
    assert all(s not in json.dumps(queue) for s in ("PRIVATE-CANARY", "example", "9988", "https"))
    assert queue == ingest(stimulus)["review_queue"] and result["cdx"] == []
    assert ingest("https://github.com/example/repo")["review_queue"][0]["cue"] == queue[0]["cue"]


@pytest.mark.parametrize("url", [
    "https://github.com.example.org/a/repo", "https://notgithub.com/a/repo",
    "https://other.org/github.com/a/repo", "https://user@github.com/a/repo",
    "https://github.com:1234/a/repo", "https://github.com/a",
    "https://x.com/fa ke/status/3", "https://arxiv.org/abs/wrong",
    "https://web.archive.org/web/2020/https://x.com/a/status/498",
])
def test_unmatched_or_ambiguous_handles_never_reach_review(url, monkeypatch):
    monkeypatch.setattr(capability_index, "load_capability", lambda *_: pytest.fail("unexpected lookup"))
    assert ingest(url)["review_queue"] == []


def test_review_queue_orders_a_second_source_after_other_houses_and_limits_work():
    first = "https://github.com/a/f https://github.com/b/f https://arxiv.org/abs/2401.0011"
    assert [r["card_index"] for r in ingest(first)["review_queue"]] == [0, 2, 1]
    assert ingest("https://other.org/ " * 32 + first)["review_queue"] == []
    assert reference_cue("github", "0" * 64)["id"] == "CUE2560-0001"
    assert reference_cue("github", f"{2559:016x}" + "0" * 48)["id"] == "CUE2560-2560"
    with pytest.raises(ValueError):
        reference_cue("github", "raw private link")
    with pytest.raises(ValueError):
        reference_cue("os.system", sha256(b"fixture").hexdigest())
