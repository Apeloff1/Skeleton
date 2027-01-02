"""Import and legacy-boundary fixtures; never installed retrieval qualification."""
from concurrent.futures import ThreadPoolExecutor
import importlib.util
from pathlib import Path
import sys
import threading
from unittest.mock import Mock

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from routes import jeeves_core
from services import rag_service as rag
from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable


def test_import_defers_client_and_mock_construction(monkeypatch, tmp_path):
    source = Path(rag.__file__).resolve()
    spec = importlib.util.spec_from_file_location("services._rag_import_boundary_probe", source)
    fresh = importlib.util.module_from_spec(spec)
    forbidden = []

    def watch(frame, event, _argument):
        if event != "call" or frame.f_code.co_filename != str(source):
            return
        if frame.f_code.co_name == "get_chroma_client" or (
            frame.f_code.co_name == "__init__"
            and type(frame.f_locals.get("self")).__name__ == "MockChromaClient"
        ):
            forbidden.append(frame.f_code.co_name)
            raise AssertionError("import attempted a retrieval client or mock constructor")

    # Stop forbidden calls at entry, before an old embedded client could touch
    # a filesystem. This executes the real module, not a copied implementation.
    monkeypatch.chdir(tmp_path)
    previous = sys.getprofile()
    sys.setprofile(watch)
    try:
        spec.loader.exec_module(fresh)
    finally:
        sys.setprofile(previous)
    assert forbidden == []
    assert fresh.rag_service is None and fresh._chroma_client is None
    assert fresh._collections == {}


def test_concurrent_ordinary_first_getters_construct_one_actual_owner(monkeypatch):
    monkeypatch.setattr(rag, "_full_guarded_required", False)
    monkeypatch.setattr(rag, "_trusted_full_configuration", None)
    monkeypatch.setattr(rag, "rag_service", None)
    original = rag.RAGService
    client = rag.MockChromaClient()  # Explicit ordinary-profile fixture only.
    entered, release = threading.Event(), threading.Event()
    constructed = []

    def construct():
        entered.set()
        assert release.wait(3)
        owner = original(state_repository=Mock(), chroma_client=client)
        constructed.append(owner)
        return owner

    monkeypatch.setattr(rag, "RAGService", construct)
    with ThreadPoolExecutor(max_workers=4) as workers:
        futures = [workers.submit(rag.get_rag_service) for _ in range(4)]
        assert entered.wait(3)
        release.set()
        results = [future.result(timeout=3) for future in futures]
    assert len(constructed) == 1
    assert all(owner is constructed[0] for owner in results)
    assert type(results[0]) is original
    assert results[0]._full_guarded is False


def test_pending_required_getter_never_constructs_a_legacy_owner(monkeypatch):
    monkeypatch.setattr(rag, "_full_guarded_required", True)
    monkeypatch.setattr(rag, "_trusted_full_configuration", None)
    monkeypatch.setattr(rag, "rag_service", None)
    monkeypatch.setattr(rag, "RAGService", lambda: pytest.fail("legacy constructor reached"))
    with pytest.raises(LocalEmbeddingUnavailable):
        rag.get_rag_service()
    assert rag.rag_service is None


def test_trusted_latch_during_ordinary_construction_cannot_publish_legacy_owner(monkeypatch):
    monkeypatch.setattr(rag, "_full_guarded_required", False)
    monkeypatch.setattr(rag, "_trusted_full_configuration", None)
    monkeypatch.setattr(rag, "rag_service", None)

    def construct():
        rag.require_full_guarded_rag()
        return object()

    monkeypatch.setattr(rag, "RAGService", construct)
    with pytest.raises(LocalEmbeddingUnavailable):
        rag.get_rag_service()
    assert rag.rag_service is None


class _UnadmittedCollection:
    def __bool__(self):
        raise AssertionError("legacy collection inspected before full-profile hold")

    def __getattr__(self, _name):
        raise AssertionError("legacy collection accessed before full-profile hold")


@pytest.fixture(params=[False, True])
def guarded_legacy(monkeypatch, request):
    monkeypatch.setattr(rag, "_full_guarded_required", True)
    memory = jeeves_core.JeevesMemoryRAG()
    memory.initialized = request.param
    memory.collection = _UnadmittedCollection()
    monkeypatch.setattr(jeeves_core, "jeeves_memory", memory)
    return memory


@pytest.mark.asyncio
async def test_direct_legacy_initialize_holds_outside_its_error_swallow(guarded_legacy):
    with pytest.raises(HTTPException) as denied:
        await guarded_legacy.initialize()
    assert denied.value.status_code == 503
    assert denied.value.detail["code"] == "legacy_memory_unavailable"


@pytest.mark.parametrize("method,path,body", [
    ("POST", "/api/jeeves-core/memory/store", {"memory_type": "private", "content": "fixture-never-stored"}),
    ("POST", "/api/jeeves-core/memory/retrieve", {"query": "fixture-never-retrieved"}),
    ("GET", "/api/jeeves-core/memory/stats", None),
    ("POST", "/api/jeeves-core/co-coding/session", {"pipeline": "python", "initial_prompt": "fixture-no-session"}),
])
def test_full_profile_legacy_routes_hold_before_any_collection_or_client_work(guarded_legacy, method, path, body):
    app = FastAPI()
    app.include_router(jeeves_core.router)
    app.dependency_overrides[jeeves_core.require_authenticated_identity] = lambda: {
        "owner_id": "fixture@example.invalid", "tenant_id": "fixture-tenant",
    }
    with TestClient(app) as client:
        response = client.request(method, path, json=body)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "legacy_memory_unavailable"
    assert "success" not in response.json() and "stored" not in response.json()
    assert "fixture-never" not in response.text
