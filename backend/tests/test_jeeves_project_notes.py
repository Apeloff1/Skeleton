"""Scoped project notes use the existing authenticated memory router and source authority."""
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.tests.test_guarded_rag_service import prepared_service
from backend.tests.test_private_memory_boundary import memory_boundary  # noqa: F401
from backend.tests.test_rag_state_authority import _Collection, _Database, _matches
from services import rag_service as rag
from services.rag_state_repository import RAGStateConflict, RAGStateRepository

ROOT = "/api/memory-engine/context"


class _Notes(_Collection):
    def find_one_and_update(self, query, change, *, upsert, return_document):
        assert upsert and return_document
        if self.find_one(query) is None:
            self.insert_one({**query, **change["$setOnInsert"]})
        return self.find_one(query)

    def update_one(self, query, update):
        for row in self.rows:
            if _matches(row, query):
                row.update(deepcopy(update["$set"]))
                for key in update["$unset"]:
                    row.pop(key, None)
                return SimpleNamespace(matched_count=1)
        return SimpleNamespace(matched_count=0)


@pytest.fixture
def notes(memory_boundary, monkeypatch):  # noqa: F811
    client, headers, users, *_ = memory_boundary
    database = _Database()
    database.collections[RAGStateRepository.COCODING] = _Notes()
    service, _, _, _ = prepared_service()
    service.state = RAGStateRepository(database)
    users["alice@example.test"]["role"] = "editor"
    monkeypatch.setattr(rag, "get_rag_service", lambda: service)
    monkeypatch.setattr(rag, "_full_guarded_required", True)
    return SimpleNamespace(
        client=client, users=users, owner=headers["alice"], other=headers["bob"],
        service=service, store=database[RAGStateRepository.COCODING],
        vectors=service._get_collection("cocoding_context"),
        data={"request_id": str(uuid4()), "pipeline": "game-1", "context": "Through the portal"},
    )


def test_auth_role_explicit_project_and_strict_input(notes):
    n = notes
    assert n.client.get(ROOT + "?pipeline=game-1").status_code == 401
    assert n.client.post(ROOT, headers=n.other, json=n.data).status_code == 403
    for fields in [
        {"user_id": "someone"}, {"tenant_id": "someone"}, {"project_note": False},
        {"pipeline": "../other"}, {"request_id": "unknown"}, {"context": " "},
        {"context": "界" * 3000}, {"code_snippets": [" "]}, {"decisions": ["x"] * 9},
    ]:
        assert n.client.post(ROOT, headers=n.owner, json={**n.data, **fields}).status_code == 422
    for query in [" ", "界" * 81]:
        assert n.client.post(ROOT + "/search", headers=n.owner, json={
            "pipeline": "game-1", "query": query,
        }).status_code == 422
    assert not n.store.rows
    n.vectors.upsert.assert_not_called()


def test_no_optional_legacy_fallback(notes, monkeypatch):
    monkeypatch.setattr(rag, "_full_guarded_required", False)
    response = notes.client.post(ROOT, headers=notes.owner, json=notes.data)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "guarded_context_unavailable"
    assert not notes.store.rows


def test_idempotent_save_repair_index_retire_and_delayed_replay(notes):
    n = notes
    n.vectors.upsert.side_effect = RuntimeError("index unavailable")
    first = n.client.post(ROOT, headers=n.owner, json=n.data)
    assert first.status_code == 200 and first.json()["indexed"] is False
    assert first.headers["cache-control"] == "private, no-store"
    key = first.json()["session_id"]
    n.vectors.upsert.side_effect = None
    replay = n.client.post(ROOT, headers=n.owner, json=n.data)
    assert replay.json() == {**first.json(), "indexed": True}
    assert len(n.store.rows) == 1
    assert n.client.post(ROOT, headers=n.owner, json={**n.data, "context": "changed"}).status_code == 409
    path = ROOT + "/" + key + "?pipeline=game-1"
    assert n.client.delete(path, headers=n.other).status_code == 403
    n.users["bob@example.test"]["role"] = "editor"
    assert n.client.delete(path, headers=n.other).status_code == 404
    assert n.client.delete(path + "other", headers=n.owner).status_code == 404
    assert n.client.get(ROOT + "?pipeline=game-1", headers=n.other).json() == {"items": []}
    n.users["alice@example.test"]["tenant_id"] = "tenant-b"
    assert n.client.get(ROOT + "?pipeline=game-1", headers=n.owner).json() == {"items": []}
    assert n.client.delete(path, headers=n.owner).status_code == 404
    n.users["alice@example.test"]["tenant_id"] = "tenant-a"
    assert n.client.get(ROOT + "?pipeline=game-1", headers=n.owner).json()["items"][0]["session_id"] == key
    n.vectors.delete.side_effect = RuntimeError("cleanup unavailable")
    assert n.client.delete(path, headers=n.owner).json()["projection_removed"] is False
    n.vectors.delete.side_effect = None
    for _ in range(2):
        assert n.client.delete(path, headers=n.owner).json()["projection_removed"] is True
    assert not {"context", "decisions", "code_snippets"}.intersection(n.store.rows[0])
    assert n.client.get(ROOT + "?pipeline=game-1", headers=n.owner).json() == {"items": []}
    assert n.client.post(ROOT, headers=n.owner, json=n.data).status_code == 409
    assert n.service.state.projection_inventory()["cocoding_context"] == []


def test_long_passages_dedup_authority_and_explicit_recall_only(notes):
    n = notes
    n.data.update(context="潮 ゲーム 🧭 " * 340, code_snippets=["jump()"], decisions=["Ocean gate"])
    first = n.client.post(ROOT, headers=n.owner, json=n.data)
    assert first.status_code == 200 and first.json()["indexed"]
    one = n.vectors.upsert.call_args.kwargs
    assert "documents" not in one and len(one["ids"]) > 5
    assert "Ocean gate" not in str(one["metadatas"])
    second = n.client.post(ROOT, headers=n.owner, json={**n.data, "context": "second", "request_id": str(uuid4())})
    two = n.vectors.upsert.call_args.kwargs
    ids = [one["ids"][-1], one["ids"][0], two["ids"][0]]
    evidence = [one["metadatas"][-1], one["metadatas"][0], two["metadatas"][0]]
    n.vectors.query.return_value = {"ids": [ids], "distances": [[0.04, 0.05, 0.1]], "metadatas": [evidence]}

    def read():
        r = n.client.post(ROOT + "/search", headers=n.owner, json={
            "query": "ocean", "pipeline": "game-1", "limit": 2,
        })
        assert r.status_code == 200 and r.headers["cache-control"] == "private, no-store"
        return r.json()["items"]

    one_id, two_id = first.json()["session_id"], second.json()["session_id"]
    assert [row["session_id"] for row in read()] == [one_id, two_id]
    assert "Ocean gate" in read()[0]["excerpt"]
    assert n.service.get_relevant_context("alice@example.test", "ocean", "game-1", tenant_id="tenant-a") == []
    evidence[0]["passage_sha256"] = "0" * 64
    evidence[1]["passage_index"] = True
    assert [row["session_id"] for row in read()] == [two_id]
    n.store.rows[1]["pipeline"] = "another"
    assert read() == []
    n.store.rows[1]["pipeline"] = "game-1"
    n.store.rows[1]["tombstoned"] = True
    assert read() == []


def test_concurrent_retirement_erases_late_projection(notes):
    n = notes
    fields = dict(n.data, user_id="private", tenant_id="a", code_snippets=[], decisions=[])
    n.vectors.upsert.side_effect = lambda **kw: n.service.state.retire_project_note(
        user_id="private", tenant_id="a", session_id=kw["ids"][0], pipeline="game-1",
    )
    with pytest.raises(RAGStateConflict):
        n.service.save_project_note(**fields)
    n.vectors.delete.assert_called_once()
    assert n.store.rows[0]["_id"] in n.vectors.delete.call_args.kwargs["ids"]


def test_projection_size_is_measured_in_utf8_and_respects_suffix():
    parts = rag._context_passages("🌌" * 2047 + "tail")
    assert all(1 <= len(p.encode()) <= 240 for p in parts)
    assert parts[-1].endswith("tail") and len(parts) <= 64
    with pytest.raises(ValueError):
        rag._context_passages("🌌" * 2049)
