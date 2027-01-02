"""Opt-in real local encoder/HTTP Chroma/Mongo qualification in two phases.

Run seed, restart the separately owned Chroma process with the same data, then
run after_restart_rebuild. SKL_CHROMA_LIVE_CONFIG names a private operator file;
the test never downloads a model, starts a service or touches application DBs.
This is retrieval acceptance, not protected-stack or model-quality certification.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

import pytest

from skeleton.memory.local_embeddings import PinnedLocalEmbeddings
from skeleton.memory.rag import CHROMA_CLIENT_VERSION, CHROMA_SERVER_VERSION, ChromaDBStore, create_chroma_http_client
from skeleton.memory.types import MemoryChunk


QUERY = "Where can I see a doctor for medical care?"
SCOPE = {"tenant_id": "semantic-tenant-a", "namespace": "medical-notes"}
CORPUS = {
    "physician": "A physician treats patients in a hospital and prescribes medicine.",
    "mechanic": "A mechanic repairs an automobile engine and changes the oil.",
    "baker": "The baker kneads dough and bakes fresh bread.",
}


@pytest.fixture
def live_configuration():
    path = os.environ.get("SKL_CHROMA_LIVE_CONFIG")
    if not path:
        pytest.skip("Explicit local Chroma/model/Mongo qualification configuration required")
    config = json.loads(Path(path).read_text())
    assert set(config) == {"chroma_host", "chroma_port", "model_manifest", "mongo_config", "workdir", "restart_receipt"}
    directory = Path(config["workdir"])
    assert directory.is_absolute() and directory.is_dir() and not directory.is_symlink()
    return config


def open_actual(config, database_name):
    from pymongo import MongoClient
    private = json.loads(Path(config["mongo_config"]).read_text())
    try:
        mongo = MongoClient(private["uri"], serverSelectionTimeoutMS=5000)
        assert mongo.admin.command("ping")["ok"] == 1
    except Exception:
        raise RuntimeError("Configured local qualification Mongo unavailable") from None
    assert database_name.endswith("_qualification")
    database = mongo[database_name]
    client = create_chroma_http_client(host=config["chroma_host"], port=config["chroma_port"])
    provider = PinnedLocalEmbeddings.from_manifest(config["model_manifest"])
    return mongo, database, client, provider


def owner_store(database, client, provider, collection_name):
    records = database["canonical_memory_records"]

    def current_source(record_id, scope):
        row = records.find_one({"_id": record_id, **scope})
        if row is None:
            return None
        return MemoryChunk(row["_id"], row["text"], {key: row[key] for key in ("tenant_id", "namespace", "state")})

    return ChromaDBStore(collection_name, full_guarded=True, chroma_client=client,
                          embedding_provider=provider, source_resolver=current_source)


def test_real_semantic_chroma_seed(live_configuration):
    config = live_configuration
    directory = Path(config["workdir"])
    control = directory / "semantic-seed-control.json"
    assert not control.exists(), "Use a fresh qualification directory"
    suffix = uuid4().hex[:12]
    database_name = "semantic_" + suffix + "_qualification"
    collection_name = "semantic_qualification_" + suffix
    mongo, database, client, provider = open_actual(config, database_name)
    store = owner_store(database, client, provider, collection_name)
    try:
        for record_id, text in CORPUS.items():
            row = {"_id": record_id, "text": text, **SCOPE, "state": "active"}
            database.canonical_memory_records.insert_one(row)
            store.add(MemoryChunk(record_id, text, {**SCOPE, "state": "active"}))
        foreign = {"_id": "foreign-physician", "text": CORPUS["physician"],
                   "tenant_id": "semantic-tenant-b", "namespace": SCOPE["namespace"], "state": "active"}
        database.canonical_memory_records.insert_one(foreign)
        store.add(MemoryChunk(foreign["_id"], foreign["text"], {
            key: foreign[key] for key in ("tenant_id", "namespace", "state")}))
        hits = store.query_scoped(QUERY, top_k=3, scope=SCOPE)
        assert hits[0].chunk.id == "physician"
        assert hits[0].score > 0.5
        assert hits[0].score > hits[1].score + 0.2
        assert {hit.chunk.id for hit in hits} == set(CORPUS)
        receipt = {"schema": "skeleton.local-semantic-retrieval-seed.v1",
                   "database": database_name, "collection": collection_name,
                   "physical_collection": store._collection_name,
                   "embedding_identity": provider.identity(), "server_api_version": client.get_version(),
                   "client_version": CHROMA_CLIENT_VERSION,
                   "semantic_order": [hit.chunk.id for hit in hits],
                   "scores": [round(hit.score, 6) for hit in hits],
                   "chroma_count": store._collection.count(),
                   "real_onnx_execution": provider.health()["executed_texts"] > 0,
                   "real_mongo_source_fixture": True,
                   "guarded_stack_qualified": False}
        assert receipt["server_api_version"] == CHROMA_SERVER_VERSION
        with control.open("x") as output:
            os.chmod(control, 0o600)
            json.dump(receipt, output, indent=2, sort_keys=True)
    finally:
        client.close()
        mongo.close()


def test_real_semantic_chroma_after_restart_rebuild(live_configuration):
    config = live_configuration
    directory = Path(config["workdir"])
    seed = json.loads((directory / "semantic-seed-control.json").read_text())
    restart = json.loads(Path(config["restart_receipt"]).read_text())
    assert restart["schema"] == "skeleton.chroma-restart-observation.v1"
    assert type(restart["before_pid"]) is int and type(restart["after_pid"]) is int
    assert restart["before_pid"] != restart["after_pid"]
    assert restart["persistence_preserved"] is True
    mongo, database, client, provider = open_actual(config, seed["database"])
    store = owner_store(database, client, provider, seed["collection"])
    try:
        assert store._collection.count() == seed["chroma_count"] == 4
        assert provider.identity() == seed["embedding_identity"]
        hits = store.query_scoped(QUERY, top_k=3, scope=SCOPE)
        assert [hit.chunk.id for hit in hits] == seed["semantic_order"]
        # The real vector remains stale while current Mongo authority is changed.
        for mutation in ({"state": "tombstoned"}, {"namespace": "retired"},
                         {"text": "This source was edited after indexing."}):
            database.canonical_memory_records.update_one({"_id": "physician"}, {"$set": mutation})
            assert "physician" not in {hit.chunk.id for hit in store.query_scoped(QUERY, top_k=3, scope=SCOPE)}
            database.canonical_memory_records.replace_one({"_id": "physician"}, {
                "_id": "physician", "text": CORPUS["physician"], **SCOPE, "state": "active"})
        database.canonical_memory_records.delete_one({"_id": "physician"})
        assert "physician" not in {hit.chunk.id for hit in store.query_scoped(QUERY, top_k=3, scope=SCOPE)}
        database.canonical_memory_records.insert_one({"_id": "physician", "text": CORPUS["physician"],
                                                     **SCOPE, "state": "active"})
        # Only this run's derived index is deleted. Mongo survives and rebuilds it.
        client.delete_collection(store._collection_name)
        rebuilt = owner_store(database, client, provider, seed["collection"])
        assert rebuilt._collection.count() == 0
        for row in database.canonical_memory_records.find({"state": "active"}):
            rebuilt.add(MemoryChunk(row["_id"], row["text"], {
                key: row[key] for key in ("tenant_id", "namespace", "state")}))
        recovered = rebuilt.query_scoped(QUERY, top_k=3, scope=SCOPE)
        assert recovered[0].chunk.id == "physician"
        receipt = {"schema": "skeleton.local-semantic-retrieval-acceptance.v1",
                   "embedding_identity": provider.identity(), "server_api_version": client.get_version(),
                   "client_version": CHROMA_CLIENT_VERSION,
                   "real_chroma_http": True, "persisted_across_process_restart": True,
                   "restart": restart, "current_mongo_scope_lifecycle_and_content_rechecked": True,
                   "stale_deleted_tombstoned_foreign_namespace_or_edited_hits_denied": True,
                   "derived_index_rebuilt_from_same_mongo": True,
                   "semantic_order": [hit.chunk.id for hit in recovered],
                   "semantic_scores": [round(hit.score, 6) for hit in recovered],
                   "fallback_used": False, "source_fixture_setup_direct": True,
                   "guarded_stack_qualified": False, "model_quality_certified": False}
        with (directory / "semantic-retrieval-acceptance.json").open("x") as output:
            json.dump(receipt, output, indent=2, sort_keys=True)
    finally:
        client.delete_collection(store._collection_name)
        client.close()
        mongo.drop_database(seed["database"])
        mongo.close()
