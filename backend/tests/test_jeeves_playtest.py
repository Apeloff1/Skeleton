"""Authenticated manual playtesting uses existing owner guidance and private project notes."""
import json

import pytest

from backend.tests.test_jeeves_project_notes import ROOT, notes  # noqa: F401
from backend.tests.test_private_memory_boundary import memory_boundary  # noqa: F401
from routes import game_studio_tools
from skeleton.jeeves import boss_battle_checklist, boss_retry, playtest_evidence

PATH = "/api/game-studio-tools/playtest"


def test_manual_guides_require_a_real_identity_and_do_not_access_notes(notes):  # noqa: F811
    n = notes
    n.client.app.include_router(game_studio_tools.router, prefix="/api")
    assert n.client.get(PATH).status_code == 401
    assert n.client.post(PATH, json={"observation": "private"}, headers=n.owner).status_code == 405
    response = n.client.get(PATH, headers=n.owner)
    assert response.status_code == 200
    assert n.client.get(PATH, headers=n.other).json() == response.json()
    assert b"example.test" not in response.content
    assert not n.store.rows
    n.vectors.query.assert_not_called()
    n.vectors.upsert.assert_not_called()
    n.users["alice@example.test"]["disabled"] = True
    assert n.client.get(PATH, headers=n.owner).status_code == 401


def test_guidance_is_complete_bounded_and_owned_by_the_checklist():
    data = playtest_evidence.playtest_catalog()
    assert set(data) == {"schema_version", "observer_notes", "evidence_to_capture", "tracks"}
    assert data["schema_version"] == "skeleton.jeeves.manual_playtest.v1"
    assert len(json.dumps(data).encode()) < 64 * 1024
    assert len(set(t["title"] for t in data["tracks"])) == len(data["tracks"])
    assert {t["key"] for t in data["tracks"]} == {
        "slice", "stage", "enemy", "boss", "menu", "ui", "sprite", "camera", "scene", "release",
    }
    for track in data["tracks"]:
        criteria = [x["criterion"] for x in track["checks"]]
        assert 0 < len(criteria) == len(set(criteria)) <= 10
        assert all(text.strip() == text and 0 < len(text) <= 72 for text in criteria)
        for check in track["checks"]:
            assert 0 < len(check["guidance"]) <= 10
            assert all(line.strip() == line and 0 < len(line) <= 180 for line in check["guidance"])
        if track["key"] == "boss":
            assert criteria == boss_battle_checklist.boss_battle_checklist()
            retry = next(c for c in track["checks"] if c["criterion"].startswith("Retry"))
            assert retry["guidance"] == boss_retry.retry()["rules"]


def test_reordered_checks_keep_guidance_and_unmatched_checks_fail_closed(monkeypatch):
    checks = boss_battle_checklist.boss_battle_checklist()[::-1]
    monkeypatch.setattr(boss_battle_checklist, "boss_battle_checklist", lambda: checks)
    boss = next(t for t in playtest_evidence.playtest_catalog()["tracks"] if t["key"] == "boss")
    retry = next(c for c in boss["checks"] if c["criterion"].startswith("Retry"))
    assert retry["guidance"] == boss_retry.retry()["rules"]
    checks.append("Future check")
    with pytest.raises(ValueError, match="Unmatched"):
        playtest_evidence.playtest_catalog()


def test_playtest_report_roundtrips_privately_and_stays_out_of_prompt_retrieval(notes):  # noqa: F811
    n = notes
    n.client.app.include_router(game_studio_tools.router, prefix="/api")
    track = n.client.get(PATH, headers=n.owner).json()["tracks"][0]
    lines = ["Manual playtest · " + track["title"], "Build · Moss 4"]
    for check in track["checks"]:
        lines.extend(["[Fix] " + check["criterion"], "  • Waited by the gate at 0:25"])
    report = "\n".join(lines)
    saved = n.client.post(ROOT, headers=n.owner, json={**n.data, "context": report})
    assert saved.status_code == 200 and saved.json()["indexed"]
    assert n.client.get(ROOT + "?pipeline=game-1", headers=n.owner).json()["items"][0]["context"] == report
    assert n.client.get(ROOT + "?pipeline=game-1", headers=n.other).json()["items"] == []
    assert n.client.get(ROOT + "?pipeline=game-2", headers=n.owner).json()["items"] == []
    assert n.service.get_relevant_context("alice@example.test", "gate", "game-1", tenant_id="tenant-a") == []
