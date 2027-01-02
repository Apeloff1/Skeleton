"""Play canonical Sky Atlas sessions across CLI invocations and verify their receipts."""
import json
import os
import sqlite3
import sys

import pytest

from skeleton.app.cli import run_app_cli
from skeleton.app.expedition_voyage import inspect_world
from skeleton.app.offline_cli import main as offline


@pytest.fixture
def voyage(tmp_path, capsys):
    def execute(action, *args, code=0, trusted=True):
        flags = ["--trusted-local-operator"] if trusted else []
        argv = ["frontier-voyage", action, str(tmp_path / "save"), *map(str, args), *flags, "--json"]
        rc = offline(argv)
        captured = capsys.readouterr()
        assert rc == code, captured
        return json.loads(captured.out)
    return execute


@pytest.mark.parametrize("entry", [offline, run_app_cli])
def test_preview_has_no_writes_or_native_claims(entry, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert entry(["frontier-voyage", "preview", "--json"]) == 0
    receipt = json.loads(capsys.readouterr().out)["receipt"]
    assert receipt["operation"] == "expedition.preview"
    assert receipt["result"]["route"] == ["spire_footpath", "spire_gateway"]
    assert receipt["result"]["won"] and not receipt["result"]["native_run_claimed"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("oath,ending", [("chart", "cartographer"), ("rescue", "rescuer")])
def test_canonical_dialogue_and_quest_endings_survive_resume(voyage, oath, ending):
    begin = voyage("start", "--islands", 5)
    assert begin["mutation"]["operation"] == "expedition.production.start"
    assert begin["board"]["dialogue"][0]["scene"] == "departure"
    voyage("ending", code=2)
    vow = voyage("choose", "departure", oath, "--generation", 1)
    assert vow["board"]["dialogue"] == []
    voyage("travel", "launch_updraft", "--generation", 2)
    voyage("choose", "threshold", "remember", "--generation", 3)
    for i in range(1, 5):
        step = voyage("travel", f"main_{i:03d}", "--generation", 3 + i)
    assert step["board"]["state"]["won"]
    assert step["board"]["dialogue"][0]["scene"] == "arrival"
    final = voyage("choose", "arrival", "archive", "--generation", 8)
    assert final["board"] == voyage("resume")["board"]
    outcome = voyage("ending")["receipt"]["result"]
    assert outcome["ending_id"] == ending
    assert outcome["durable_receipt"] == final["board"]["checkpoint"]
    assert not outcome["production_release_approved"]


@pytest.mark.parametrize("mode", ["story", "scout"])
def test_action_requires_the_exact_current_generation_and_connection(voyage, mode):
    initial = voyage("start", "--mode", mode)
    voyage("start", code=2)
    voyage("travel", "spire_gateway", "--generation", 1, code=2)
    voyage("choose", "threshold", "remember", "--generation", 1, code=2)
    assert initial["board"] == voyage("resume")["board"]
    voyage("interact", "--generation", 1)
    voyage("look", "--generation", 2)
    voyage("rest", "--generation", 3)
    moved = voyage("travel", "spire_footpath", "--generation", 4)
    voyage("travel", "spire_gateway", "--generation", 4, code=2)
    assert moved["board"] == voyage("resume")["board"]
    won = voyage("travel", "spire_gateway", "--generation", 5)
    assert won["board"]["state"]["won"] and won["board"]["routes"] == []
    if mode == "story":
        assert voyage("ending")["receipt"]["result"]["ending_id"] == "wanderer"
    else:
        assert won["mutation"]["operation"] == "expedition.action"
        voyage("ending", code=2)


def test_studio_review_references_actual_qa_and_export(voyage, monkeypatch, capsys, tmp_path):
    monkeypatch.setitem(sys.modules, "scripts.build_original_expedition", None)
    voyage("start")
    qa = inspect_world("qa")["receipt"]["result"]
    assert qa["scenarios_executed"] == 7 and qa["routes_executed"] and not qa["native_runs"]
    assert run_app_cli(["frontier-voyage", "review", "--json"]) == 1
    review = json.loads(capsys.readouterr().out)["receipt"]["result"]
    assert review["qa_receipt"] == qa["receipt"]
    assert review["status"] == "blocked" and "native_validation" in review["blocked_axes"]
    export = voyage("export", "Map")["receipt"]["result"]
    assert export["receipt"] == review["candidate_receipt"]
    assert (tmp_path / "save/Map/project.godot").is_file()
    voyage("export", "Map", code=2)
    voyage("export", "../Outside", code=2)
    assert not (tmp_path / "Outside").exists()


def test_studio_design_import_and_source_replay(voyage, tmp_path):
    from skeleton.app.creator_design import document
    from skeleton.app.creator_workshops import SKY
    from skeleton.app.sky_workshop import options

    design = tmp_path / "design.json"
    fields = {k: default for k, _, _, default in options()}
    fields.update(seed="327", islands="9")
    design.write_text(json.dumps(document(SKY, fields)), encoding="utf-8")
    voyage("start", "--design", design, "--seed", 1, code=2)
    started = voyage("start", "--design", design)
    assert started["world_digest"] == inspect_world("preview", seed=327, islands=9)["world_digest"]
    metadata = tmp_path / "save/settings.json"
    changed = dict(started["settings"], seed=500)
    metadata.write_text(json.dumps(changed), encoding="utf-8")
    voyage("resume", code=2)
    voyage("export", "Wrong", code=2)
    assert not (tmp_path / "save/Wrong").exists()


def test_no_implicit_authority_unsafe_paths_or_corrupt_replays(voyage, tmp_path):
    voyage("start", trusted=False, code=2)
    voyage("start", "--seed", 100000, code=2)
    assert not list(tmp_path.iterdir())
    voyage("start")
    voyage("resume", trusted=False, code=2)
    root = tmp_path / "save"
    if os.name == "posix":
        link = root / "voyage.sqlite3-wal"
        link.symlink_to(tmp_path / "new")
        voyage("resume", code=2)
        assert not (tmp_path / "new").exists()
        link.unlink()
    with sqlite3.connect(root / "voyage.sqlite3") as db:
        db.execute("UPDATE production_head SET payload = ?", (b"{}",))
    db.close()
    voyage("resume", code=2)
    voyage("look", "--generation", 1, code=2)


def test_local_reports_cannot_mutate_or_grant_approval():
    with pytest.raises(ValueError):
        inspect_world("start")
    with pytest.raises(ValueError):
        inspect_world("qa", seed=True)


def test_numbered_menu_only_commits_offered_choices(voyage, capsys, monkeypatch, tmp_path):
    voyage("start")
    session = ["frontier-voyage", "play", str(tmp_path / "save")]
    assert offline(session) == 2
    replies = iter(("0", "1", "1", "1", "q"))
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    assert offline([*session, "--trusted-local-operator"]) == 0
    text = capsys.readouterr().out
    assert "Choose an available action." in text and "cloud_witness" in text
    saved = voyage("resume")
    assert saved["board"]["generation"] == 4
    assert saved["receipt"]["result"]["story_flags"] == ["map_promised", "memory_kept"]


def test_journal_grant_rejects_replacement_before_execution(voyage, monkeypatch, tmp_path):
    from skeleton.jeeves.agent.tools import ToolExecutor
    from skeleton.jeeves.agent.types import ToolCall

    execute = ToolExecutor.execute

    def replace_call(self, call, context, *, grants):
        altered = dict(call.arguments, payload={"run_id": "unapproved"})
        return execute(self, ToolCall(call.call_id, call.name, altered), context, grants=grants)

    monkeypatch.setattr(ToolExecutor, "execute", replace_call)
    voyage("start", code=2)
    assert not list(tmp_path.iterdir())
