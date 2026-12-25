import asyncio

import pytest

from core import game_frontier_authoring as gfa

SCOPE = {"tenant_id": "t1", "owner_id": "o1"}


@pytest.fixture(autouse=True)
def _plane(monkeypatch, tmp_path):
    calls = []

    async def fake_source(scope, project_id):
        calls.append((scope["tenant_id"], project_id))
        return {"version": 1}, {}

    monkeypatch.setattr(gfa, "_source", fake_source)
    monkeypatch.setenv(gfa.GAME_SAVE_DB_ENV, str(tmp_path / "gf.db"))
    gfa._reset_save_plane()
    yield calls
    gfa._reset_save_plane()


def run(coro):
    return asyncio.run(coro)


def test_save_restore_paged_receipts_survive_reopen(_plane):
    receipts = [{"chunk_id": f"c{i}", "body": {"i": i}} for i in range(5)]
    out = run(gfa.save_game_state(SCOPE, "p1", "main", 1,
                                  {"world_axis": {"up": [0, 1, 0]}}, receipts))
    assert out["receipt_root"]
    run(gfa.save_game_state(SCOPE, "p1", "main", 2, {"world_axis": {"up": [0, 0, 1]}}))
    gfa._reset_save_plane()  # reopen from disk
    latest = run(gfa.restore_game_state(SCOPE, "p1", "main"))
    assert latest["sections"]["world_axis"]["up"] == [0, 0, 1]
    assert latest["backups"] == [1, 2] and latest["receipts"] is None
    first = run(gfa.restore_game_state(SCOPE, "p1", "main", sequence=1,
                                       receipt_cursor=0, receipt_limit=2))
    page = first["receipts"]
    assert [r["body"]["i"] for r in page["items"]] == [0, 1]
    assert page["next_cursor"] == 2 and page["total"] == 5
    assert ("t1", "p1") in _plane


def test_scopes_isolated():
    run(gfa.save_game_state(SCOPE, "p1", "main", 1, {"a": {}}))
    with pytest.raises(gfa.SavePlaneError):
        run(gfa.restore_game_state({"tenant_id": "t2", "owner_id": "o1"}, "p1", "main"))


def test_replay_frames_record_and_window():
    rec = run(gfa.record_replay_frames(
        SCOPE, "p1", "run", [{"frame": f, "event": {"d": f}} for f in range(6)]))
    assert rec["frames"] == 6
    out = run(gfa.replay_frames(SCOPE, "p1", "run", after=1, upto=3, context_upto=4))
    assert [f["frame"] for f in out["frames"]] == [2, 3]
    assert out["head_digest"] == rec["head_digest"]
    assert out["ai_context"][-1] == {"d": 4}


def test_slot_identity_cannot_be_spliced_between_owners_or_projects():
    original = {"tenant_id": "a/b", "owner_id": "c"}
    other = {"tenant_id": "a", "owner_id": "b/c"}
    run(gfa.save_game_state(original, "project", "main", 1, {"level": {"n": 3}}))
    run(gfa.record_replay_frames(original, "project", "play", [{"frame": 0, "event": {"n": 3}}]))
    for scope, project in [(other, "project"), (original, "different")]:
        with pytest.raises(gfa.SavePlaneError):
            run(gfa.restore_game_state(scope, project, "main"))
        other_run = run(gfa.replay_frames(scope, project, "play"))
        assert other_run["frames"] == [] and other_run["ai_context"] == []


def test_retention_and_rollback_across_restart():
    for n in range(10):
        run(gfa.save_game_state(SCOPE, "p1", "main", n, {"level": {"n": n}}))
    gfa._reset_save_plane()
    earlier = run(gfa.restore_game_state(SCOPE, "p1", "main", sequence=2))
    assert earlier["sections"] == {"level": {"n": 2}}
    assert earlier["sequence"] == 2 and earlier["backups"] == list(range(2, 10))
    with pytest.raises(gfa.SavePlaneError):
        run(gfa.restore_game_state(SCOPE, "p1", "main", sequence=1))
    assert run(gfa.restore_game_state(SCOPE, "p1", "main"))["sequence"] == 9


def test_replay_collision_rejects_whole_batch_and_duplicate_is_idempotent():
    from skeleton.kernel.game_save_plane import ReplayConflictError

    frame = {"frame": 1, "event": {"items": 3}}
    initial = run(gfa.record_replay_frames(SCOPE, "p", "run", [frame]))
    with pytest.raises(ReplayConflictError):
        run(gfa.record_replay_frames(SCOPE, "p", "run", [
            {"frame": 2, "event": {"items": 4}}, {"frame": 1, "event": {"items": 5}},
        ]))
    gfa._reset_save_plane()
    assert run(gfa.record_replay_frames(SCOPE, "p", "run", [frame])) == initial
    assert run(gfa.replay_frames(SCOPE, "p", "run"))["frames"] == [frame]


def test_cross_slot_row_substitution_and_changed_replay_rejected(tmp_path):
    import sqlite3
    from skeleton.kernel.checkpoint import CheckpointCorruptError

    run(gfa.save_game_state(SCOPE, "p", "main", 1, {"n": {}}))
    run(gfa.record_replay_frames(SCOPE, "p", "play", [{"frame": 1, "event": {"fuel": 90}}]))
    gfa._reset_save_plane()
    with sqlite3.connect(tmp_path / "gf.db") as db:
        db.execute("UPDATE gf_save_checkpoints SET component='game-save:t1/o1/p/other'")
        db.execute("UPDATE gf_replay_frames SET event='{}'")
    db.close()
    with pytest.raises(CheckpointCorruptError):
        run(gfa.restore_game_state(SCOPE, "p", "other"))
    with pytest.raises(CheckpointCorruptError):
        run(gfa.replay_frames(SCOPE, "p", "play"))


def test_owner_rechecked_after_progress_read(monkeypatch):
    run(gfa.save_game_state(SCOPE, "p", "main", 1, {"quest": {}}))
    calls = []

    async def revoked(scope, project_id):
        calls.append((scope, project_id))
        if len(calls) > 1:
            raise gfa.GameLearningError("revoked", "No access.", 403)
        return {"version": 1}, {}

    monkeypatch.setattr(gfa, "_source", revoked)
    with pytest.raises(gfa.GameLearningError, match="No access"):
        run(gfa.restore_game_state(SCOPE, "p", "main"))
    assert calls == [(SCOPE, "p"), (SCOPE, "p")]


def test_configured_storage_failure_does_not_fall_back_to_memory(monkeypatch, tmp_path):
    monkeypatch.setenv(gfa.GAME_SAVE_DB_ENV, str(tmp_path / "missing" / "gf.db"))
    with pytest.raises(gfa.GameLearningError) as unavailable:
        run(gfa.save_game_state(SCOPE, "p", "main", 1, {"n": {}}))
    assert unavailable.value.status == 503
    monkeypatch.setenv(gfa.GAME_SAVE_DB_ENV, str(tmp_path / "gf.db"))
    assert run(gfa.save_game_state(SCOPE, "p", "main", 1, {"n": {}}))["sequence"] == 1
