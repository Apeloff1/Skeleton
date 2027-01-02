"""Desktop compatibility clients share the real token, local workspace and journal."""
from contextlib import contextmanager
from hashlib import sha256
from importlib import import_module
import json
import secrets
from threading import Thread

import pytest

from extensive.jeeves_full_production import ExtensiveJeeves, WorkspaceError
from skeleton.ai.model_runtime.native_llm_runtime import NativeLLMRuntime
from skeleton.ai.runtime.inference.native_runtime import NativeRuntimeLocalModel
from skeleton.app.offline_http import LocalOnlyHTTPServer, OfflineHTTPApplication
from skeleton.cortex.transformer import TinyTransformer

App = import_module("jeeves-app.jeeves_app_integration").JeevesAppIntegration
Tutor = import_module("100x.jeeves.production_tutor_1").ProductionJeeves1
SingleChat = import_module("10x.enhanced_jeeves_v1").EnhancedJeevesV1


@contextmanager
def desktop(database):
    model = NativeRuntimeLocalModel(NativeLLMRuntime(TinyTransformer(
        vocab=("system:", "user:", "assistant:", "hello", "world", "answer"),
        dim=8, ctx=1024, seed=41, n_heads=2, n_layers=2, d_ff=16,
    )))
    token = secrets.token_urlsafe(48)
    app = OfflineHTTPApplication(model, database, token=token)
    try:
        with LocalOnlyHTTPServer(app) as server:
            worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
            worker.start()
            try:
                yield {"port": server.server_port, "token": token}, app
            finally:
                server.shutdown()
                worker.join(timeout=5)
    finally:
        app.close()


def test_all_clients_use_workspace_journal_and_native_receipts(tmp_path):
    db = tmp_path / "workspace.sqlite3"
    controls = {"request_id": "first-turn", "max_output_tokens": 2}
    with desktop(db) as (config, _):
        client = App(**config)
        assert client.full_status()["workspace"]["local_only"]
        assert not client.understand("build a game")["invoked"]
        sid = client.start("operator")
        result = client.use("jeeves_chat", {"session_id": sid, "message": "hello", **controls})["result"]
        assert result["revision"] == 1 and not result["replayed"]
        assert not {"quality", "beta_ready", "adversarial_passed"}.intersection(result)
        assert result["citations"] == []
        assert result["local_execution_receipt"]["output_sha256"] == sha256(result["response"].encode()).hexdigest()
        one = SingleChat(**config)
        assert one.respond("hello", context=controls)["session_id"] != sid
        assert one.respond("hello", context=controls)["replayed"]
    with desktop(db) as (config, _):
        tutor = Tutor(**config)
        assert tutor.reopen(sid)["revision"] == 1
        replay = tutor.respond(sid, "hello", controls)
        assert replay["replayed"] and replay["output_digest"] == result["output_digest"]
        tutor.remember(sid, "level", "sunrise")
        file = tmp_path / "save.json"
        tutor.persist(file)
        with pytest.raises(FileExistsError):
            tutor.persist(file)
        assert config["token"] not in file.read_text()
        saved = json.loads(file.read_bytes())[sid]
        assert saved["memory"] == {"level": "sunrise"}
        assert saved["revision"] == 1 and saved["history"][-1]["content"] == replay["response"]
        assert "sunrise" not in str(saved["history"])
        with pytest.raises(WorkspaceError) as conflict:
            tutor.respond(sid, "world", controls)
        assert conflict.value.status == 409 and conflict.value.request_id == "first-turn"


def test_authenticated_reference_search_and_unavailable_build(tmp_path):
    with desktop(tmp_path / "local.sqlite3") as (config, app):
        document = app.knowledge.add_text("Guide", "A silver bell opens the mountaintop tower.")
        client = App(**config)
        result = client.use("knowledge_search", {"query": "silver bell"})
        assert result["result"]["hits"][0]["document_id"] == document["document_id"]
        with pytest.raises(WorkspaceError) as denied:
            client.use("forge", {"brief": "A tiny platformer", "request_id": "first-game"})
        assert denied.value.status == 503 and denied.value.request_id == "first-game"
        with pytest.raises(WorkspaceError) as unauthorized:
            App(port=config["port"], token=secrets.token_urlsafe(48)).start("self")
        assert unauthorized.value.status == 401
        with pytest.raises(ValueError):
            client.use("crawler_intake", {"url": "https://example.invalid/"})
        with pytest.raises(ValueError):
            client.use("build_status", {"request_id": "../sessions"})
        with pytest.raises(ValueError):
            client.respond(client.start("owner"), "hello", {"endpoint": "remote"})


@pytest.mark.parametrize("port", [True, 0, 65536, "127.0.0.1", "https://example.invalid"])
def test_only_numeric_bound_port_is_accepted(port):
    with pytest.raises(ValueError):
        ExtensiveJeeves(port=port, token=secrets.token_urlsafe(48))


def test_client_rejects_unbound_output_and_invalid_credentials(monkeypatch):
    with pytest.raises(ValueError):
        App(port=8001, token="a" * 32 + "\n")
    client = App(port=8001, token=secrets.token_urlsafe(48))
    monkeypatch.setattr(client, "_request", lambda *a, **k: {"session_id": "s", "revision": 0})
    sid = client.start("owner")
    monkeypatch.setattr(client, "_request", lambda *a, **k: {
        "session_id": sid, "request_id": "r", "text": "fabricated", "output_digest": "0" * 64,
    })
    with pytest.raises(WorkspaceError) as invalid:
        client.respond(sid, "hello", {"request_id": "r"})
    assert invalid.value.status == 502 and invalid.value.request_id == "r"
