"""Exercise the same reviewed character session across text, voice and timeline tools."""

import json

import pytest

from skeleton.ai.game_builder.studio_ecosystem_quest import (
    StudioQuestError, compile_quest_program, start_quest,
)
from skeleton.ai.game_builder.studio_quest_character_locale import (
    FILENAME, compile_quest_character_locale_handoff, publish_quest_character_locale,
    render_quest_character_locale_html, restore_quest_character_locale,
)
from skeleton.ai.game_builder.studio_quest_dialogue_localization import (
    PROMPT, compile_dialogue_localization, propose_dialogue_localization,
)
from tests.test_studio_quest_character_experience import fixture as character_fixture


def fixture(*, locale="en-US", reviewed=True, translation="Welcome, traveler!"):
    docs, branch, npc, dialogue, localization, awards, pacing, advisories, topics = character_fixture()
    leases = {
        "authorized": True,
        "expected_source_digest": compile_quest_program(docs).source_digest,
        "expected_initial_session_digest": start_quest(docs, authorized=True).digest,
    }
    plan = propose_dialogue_localization(docs, npc, dialogue, PROMPT, locale, **leases)
    for row in plan["rows"]:
        row.update(translation=translation, reviewed=reviewed)
    translated = compile_dialogue_localization(docs, npc, dialogue, plan, **leases)
    return docs, branch, npc, dialogue, translated, localization, awards, pacing, advisories, topics


def test_localized_dialogue_preserves_the_player_choice_and_original_text():
    parts = fixture()
    result = compile_quest_character_locale_handoff(*parts, authorized=True)
    event, = result["events"]
    line, = event["dialogue"]
    assert (event["stage_id"], event["choice"], result["target_ending"]) == ("first", "help", "good")
    assert (line["speaker"], line["original"], line["display"]) == (
        "guide", "An original welcome", "Welcome, traveler!"
    )
    assert result["final_trust"] == [{"actor_id": "guide", "trust": 5}]
    assert result["canonical_quest_replay_verified"] is True
    assert result["translation_provenance_verified"] is False
    assert result["native_gameplay_verified"] is False
    assert result["release_certified"] is False


def test_reject_mixed_locales_unreviewed_dialogue_and_missing_consent():
    with pytest.raises(StudioQuestError, match="mixed"):
        compile_quest_character_locale_handoff(*fixture(locale="fr-FR"), authorized=True)
    with pytest.raises(StudioQuestError):
        compile_quest_character_locale_handoff(*fixture(reviewed=False), authorized=True)
    parts = fixture()
    with pytest.raises(PermissionError):
        compile_quest_character_locale_handoff(*parts, authorized=False)
    with pytest.raises((StudioQuestError, PermissionError)):
        compile_quest_character_locale_handoff(*parts[:-1], [], authorized=True)


def test_review_escapes_dialogue_and_private_restore_replays_the_exact_source(tmp_path):
    parts = fixture(translation="Hello <traveler> & friends")
    html = render_quest_character_locale_html(*parts, authorized=True)
    assert b"Hello &lt;traveler&gt; &amp; friends" in html and b"connect-src 'none'" in html
    published = publish_quest_character_locale(*parts, tmp_path, authorized=True)
    restored = restore_quest_character_locale(*parts, tmp_path, authorized=True)
    assert restored["handoff_digest"] == published["handoff_digest"]
    with pytest.raises(FileExistsError):
        publish_quest_character_locale(*parts, tmp_path, authorized=True)
    with pytest.raises(StudioQuestError):
        restore_quest_character_locale(*fixture(), tmp_path, authorized=True)
    (tmp_path / FILENAME).write_text("{}")
    with pytest.raises(StudioQuestError):
        restore_quest_character_locale(*parts, tmp_path, authorized=True)


def test_cli_reads_all_private_receipts_and_replays_saved_locale(tmp_path, monkeypatch, capsys):
    from scripts import studio_quest_character_locale_cli as cli

    parts = fixture()
    monkeypatch.setattr(cli, "read_blueprint", lambda _: parts[0])
    fields = ("branch", "npc", "dialogue", "dialogue-locale", "localization",
              "achievements", "pacing", "advisories")
    args = ["--project", "original_demo", "--accept-topic", "loud_audio"]
    for name, receipt in zip(fields, parts[1:-1], strict=True):
        path = tmp_path / (name + ".json")
        path.write_text(json.dumps(receipt))
        path.chmod(0o600)
        args.extend(["--" + name + "-file", str(path)])
    assert cli.main(args + ["--review-html"]) == 0
    assert "Welcome, traveler!" in capsys.readouterr().out
    assert cli.main(args + ["--publish", str(tmp_path)]) == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["file_write_performed"] is True
    assert cli.main(args + ["--restore", str(tmp_path)]) == 0
    restored = json.loads(capsys.readouterr().out)
    assert restored["file_write_performed"] is False
    assert restored["playable_handoff"] == saved["playable_handoff"]
    (tmp_path / "dialogue-locale.json").write_bytes(b" " * (384 * 1024 + 1))
    with pytest.raises(SystemExit) as rejected:
        cli.main(args)
    assert rejected.value.code == 2
    assert "private regular file" in capsys.readouterr().err
