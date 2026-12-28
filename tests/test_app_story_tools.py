"""End-to-end tests of the local story operator and catalog compatibility."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from zipfile import ZipFile

import pytest

from skeleton.ai.game_builder.studio_ecosystem_catalog import read_blueprint
from skeleton.ai.game_builder.studio_ecosystem_npc_patrol import cast_patrols
from skeleton.ai.game_builder.studio_ecosystem_quest import StudioQuestError, compile_quest_program
from skeleton.ai.game_builder.studio_ecosystem_story_html import story_source
from skeleton.ai.game_builder.studio_quest_readiness import replay_quest_readiness
from skeleton.app.cli import run_app_cli
from skeleton.app.story_tools import _build

ORIGINAL = "studio_puzzle_expedition_copper_mesa"
CURRENT = "studio_investigative_journalism_copper_mesa"
TRUST = "--trusted-local-operator"


def test_catalog_filters_without_build_or_acknowledgement(capsys):
    assert run_app_cli(["story", "--list", "--genre", "investigative_journalism",
                        "--biome", "copper_mesa", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert rows["count"] == 1
    assert rows["projects"][0]["id"] == CURRENT


@pytest.mark.parametrize("options", [
    [CURRENT], [CURRENT, TRUST, "--genre", "investigative_journalism"],
    ["../private-filename", TRUST], ["--list", "--campaign"], [TRUST],
])
def test_invalid_export_leaves_no_artifacts_or_private_paths(options, tmp_path, capsys):
    args = ["story", *options, "--out", str(tmp_path / "private-filename.zip"), "--json"]
    assert run_app_cli(args) == 2
    printed = capsys.readouterr()
    assert not printed.out and "private-filename" not in printed.err
    assert json.loads(printed.err)["error"]
    assert not list(tmp_path.iterdir())


def test_operator_acknowledgement_must_be_exact():
    with pytest.raises(PermissionError):
        _build(CURRENT, campaign=True, maze=False, authorized=1)


def test_export_and_replay_complete_story_with_derived_challenge(tmp_path, capsys):
    target = tmp_path / "witness.zip"
    assert run_app_cli(["story", CURRENT, "--out", str(target), TRUST,
                        "--campaign", "--maze", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert sha256(target.read_bytes()).hexdigest() == report.pop("archive_sha256")
    assert target.stat().st_size == report.pop("bytes") <= 512 * 1024
    assert report["release_certified"] is False
    with ZipFile(target) as archive:
        assert json.loads(archive.read("manifest.json")) == report
        assert set(archive.namelist()) == set(report["files"]) | {"manifest.json"}
        for name, digest in report["files"].items():
            assert sha256(archive.read(name)).hexdigest() == digest
        assert archive.read("captions.vtt").startswith(b"WEBVTT")
        assert json.loads(archive.read("maze.json"))["html_sha256"] == report["files"]["maze.html"]
        for page in ("walk", "story", "maze", "campaign", "routes", "rehearsal"):
            assert f'href="{page}.html"'.encode() in archive.read("index.html")
        assert b"Content-Security-Policy" in archive.read("story.html")
        assert b"patrol_by_stage" in archive.read("walk.html")
        original = json.loads(archive.read("blueprint.json"))
        assert original == read_blueprint(CURRENT)
        assert compile_quest_program(original).source_digest == report["source_digest"]
        played = json.loads(archive.read("playthrough.json"))
        assert played["walk"]["movement_steps"] > 0
        assert played["health"]["remaining_health"] > 0
        assert played["transcript"]["detail"]["completed_scene_count"] == report["stages"]
        challenge = json.loads(archive.read("campaign.json"))
        routes = json.loads(archive.read("routes.json"))
        assert replay_quest_readiness(challenge, routes, authorized=True) == routes
        assert routes["source_digest"] != report["source_digest"]
        assert routes["source_digest"] == report["campaign"]["source_digest"]
        assert routes["terminal_softlocks_excluded"]
        assert len(routes["ending_coverage"]["witnesses"]) == 8
        with pytest.raises(StudioQuestError):
            replay_quest_readiness(original, routes, authorized=True)


def test_original_story_is_deterministic_and_never_replaces_files(tmp_path, capsys):
    payload, report = _build(ORIGINAL, campaign=False, maze=False, authorized=True)
    assert _build(ORIGINAL, campaign=False, maze=False, authorized=True) == (payload, report)
    assert not report["reading_edition"] and report["campaign"] is None
    assert not {"campaign.json", "maze.html", "captions.vtt"}.intersection(report["files"])
    target = tmp_path / "existing.zip"
    target.write_bytes(b"keep this")
    assert run_app_cli(["story", ORIGINAL, "--out", str(target), TRUST]) == 2
    assert "Destination exists" in capsys.readouterr().err
    assert target.read_bytes() == b"keep this"
    assert list(tmp_path.iterdir()) == [target]


@pytest.mark.parametrize("project", [
    ORIGINAL, "studio_social_diplomacy_copper_mesa", "studio_orchestral_rhythm_copper_mesa", CURRENT,
])
def test_catalog_actors_are_bound_to_actual_knowledge_and_scenes(project):
    documents = read_blueprint(project)
    original = deepcopy(documents)
    stages = story_source(documents)["stages"]
    actors = cast_patrols(documents)["actors"]
    speakers = [member for member in documents["cast"]["support"] if "knows" in member]
    assert [(a["id"], a["knows"]) for a in actors] == [(a["id"], a["knows"]) for a in speakers]
    assert all(len(a["patrol_by_stage"]) == len(stages) for a in actors)
    assert documents == original
    speakers[0]["knows"] = "  "
    with pytest.raises(StudioQuestError):
        cast_patrols(documents)


def test_legacy_alignment_and_non_speaker_validation():
    docs = read_blueprint(ORIGINAL)
    beat = docs["narrative"]["plot_beats"][0]
    stage = story_source(docs)["stages"][0]
    assert stage["authored_goal"] == docs["quest"]["objective"]
    assert stage["authored_decision"] == beat["effect"]
    beat["act"] = True
    with pytest.raises(StudioQuestError):
        story_source(docs)
    docs = read_blueprint(ORIGINAL)
    rival = next(a for a in docs["cast"]["support"] if "knows" not in a)
    rival["knows"] = "forged testimony"
    with pytest.raises(StudioQuestError):
        cast_patrols(docs)


def test_disagreement_between_walk_and_transcript_refuses_export(monkeypatch, tmp_path):
    from skeleton.jeeves import studio_walk_tool
    execute = studio_walk_tool.execute_walk_tool
    monkeypatch.setattr(studio_walk_tool, "execute_walk_tool",
                        lambda *a, **kw: {**execute(*a, **kw), "source_digest": "0" * 64})
    assert run_app_cli(["story", CURRENT, TRUST, "--out", str(tmp_path / "failed.zip")]) == 2
    assert not list(tmp_path.iterdir())

@pytest.mark.parametrize("project", [ORIGINAL, CURRENT, "studio_aerial_traversal_amber_highlands"])
def test_offline_rehearsal_matches_installed_schedule(project, capsys):
    from io import BytesIO
    from skeleton.app.scene_editor import render_rehearsal

    with pytest.raises(PermissionError):
        render_rehearsal(read_blueprint(project), authorized=1)
    payload, report = _build(project, campaign=False, maze=False, authorized=True)
    with ZipFile(BytesIO(payload)) as archive:
        receipt = json.loads(archive.read("rehearsal.json"))
        page = archive.read("rehearsal.html").decode()
        assert page.count("<section>") == receipt["scene_count"] == report["stages"]
        assert receipt["quest_source_digest"] == report["source_digest"]
        assert receipt["source_digest"] in page and receipt["session_digest"] in page
        assert "Content-Security-Policy" in page and "Save timing JSON" in page
        assert "rehearsal.html" in archive.read("index.html").decode()
    assert run_app_cli(["scene-schedule", TRUST, "--project", project, "--example"]) == 0
    assert json.loads(capsys.readouterr().out) == receipt


def test_rehearsal_reset_after_invalid_timing_and_export():
    """A real click must recompute after the form has restored its controls."""
    import shutil
    from skeleton.ai.game_builder.studio_ecosystem_scene_schedule import compile_scene_schedule
    from skeleton.app.scene_editor import render_rehearsal

    browser_api = pytest.importorskip("playwright.sync_api")
    executable = shutil.which("chromium") or shutil.which("google-chrome")
    if not executable:
        pytest.skip("local Chromium required")
    documents = read_blueprint(ORIGINAL)
    page_data, receipt = render_rehearsal(documents, authorized=True)
    assert b"script-src 'sha256-" in page_data
    with browser_api.sync_playwright() as api:
        browser = api.chromium.launch(executable_path=executable, headless=True)
        try:
            page = browser.new_page(viewport={"width": 390, "height": 840}, offline=True)
            page.set_default_timeout(5000)
            page.set_content(page_data.decode())
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            initial = str(receipt["critical_path_ticks"]) + " seconds"
            assert page.inner_text("#length") == initial
            page.locator("section input").nth(1).fill("1000000")
            assert page.locator("#save").is_disabled()
            page.locator("#reset-timing").click()
            assert page.inner_text("#length") == initial and page.locator("#save").is_enabled()
            page.locator("#gap").fill("200")
            page.locator("section input").nth(3).fill("70")
            with page.expect_download() as download:
                page.locator("#save").click()
            schedule = json.loads(download.value.path().read_bytes())
            replay = compile_scene_schedule(
                documents, [], schedule, authorized=True,
                expected_source_digest=receipt["source_digest"],
                expected_session_digest=receipt["session_digest"])
            assert replay["critical_path_ticks"] > 200
            assert page.inner_text("#length") == str(replay["critical_path_ticks"]) + " seconds"
            assert page.locator("output").all_inner_texts() == [
                f"{row['start_tick']} – {row['end_tick']} s" for row in replay["timeline"]
            ]
        finally:
            browser.close()
