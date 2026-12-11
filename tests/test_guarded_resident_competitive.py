"""Holdout admission and guarded residency ownership regression fixtures."""
import hashlib,json
from pathlib import Path
from types import SimpleNamespace
import threading
import time

import pytest
from skeleton.ai.runtime.inference.competitive_holdout import Competitor, read_holdout
from skeleton.ai.runtime.inference.resident_gguf_batch import ResidentGGUFBatch,ResidentBatchPolicy
from skeleton.ai.runtime.inference.resident_guarded_gguf import ResidentGuardedGGUF
from skeleton.ai.runtime.inference.llama_cpp import LlamaCppRuntimeError
from skeleton.provider_runtime import ProviderPolicyError


def test_holdout_raw_pin_and_duplicate_prompt_rejected(tmp_path):
    path=tmp_path/"data.json"
    data=[dict(id=str(i),category="math",prompt=f"Question {i}",exact=str(i)) for i in range(4)]
    raw=json.dumps(data).encode()
    path.write_bytes(raw)
    assert read_holdout(path,hashlib.sha256(raw).hexdigest())==data
    with pytest.raises(ValueError,match="identity"):
        read_holdout(path,"0"*64)
    data[1]["prompt"]=data[0]["prompt"]
    raw=json.dumps(data).encode()
    path.write_bytes(raw)
    with pytest.raises(ValueError,match="duplicate"):
        read_holdout(path,hashlib.sha256(raw).hexdigest())
    with pytest.raises(ValueError):
        Competitor("bad label",Path("m"),"a"*64)


def test_guarded_resident_exclusive_owner_and_no_unprepared_infer():
    session=object.__new__(ResidentGGUFBatch)
    session._lock=threading.RLock()
    session._ready=threading.Event()
    session._ready.set()
    session._closed=False
    session._batches=0
    session._spill_temp=None
    session._guarded_owner=None
    session._assert_source=lambda:None
    session._policy=ResidentBatchPolicy(2,128,1,1024**3)
    session._model=SimpleNamespace(model_id="jeeves",model_digest="a"*64,execution_profile_digest="b"*64)
    session._server=SimpleNamespace(sha256="c"*64)
    session._pins=()
    session._proc=SimpleNamespace(pid=12345)
    backend=ResidentGuardedGGUF(session)
    with pytest.raises(ProviderPolicyError,match="fresh"):
        ResidentGuardedGGUF(session)
    with pytest.raises(ProviderPolicyError,match="prepared"):
        backend.infer(None,threading.Event())
    with pytest.raises(RuntimeError,match="guarded resident"):
        session.generate(["one","two"],max_new_tokens=1)


@pytest.fixture
def owned_live_native_session():
    """Real owner objects, explicit child stand-in; no artifact admission claim."""
    class OwnedChild:
        pid = 12345
        returncode = None

        def poll(self):
            return self.returncode

    session = object.__new__(ResidentGGUFBatch)
    session._lock = threading.RLock()
    session._ready = threading.Event()
    session._ready.set()
    session._closed = False
    session._batches = 0
    session._spill_temp = None
    session._guarded_owner = None
    session._policy = ResidentBatchPolicy(1, 128, 0, 1024**3, cpu_only=True)
    session._model = SimpleNamespace(model_id="jeeves", model_digest="a"*64,
                                    execution_profile_digest="b"*64)
    session._server = SimpleNamespace(sha256="c"*64)
    session._pins = ()
    session._proc = OwnedChild()
    session._deadline = time.monotonic() + 60
    full_checks = []
    session._assert_source = lambda: full_checks.append("full-source-check")
    backend = ResidentGuardedGGUF(session)
    original = backend.session_custody_digest
    return backend, session, original, full_checks


def test_final_live_session_check_is_fresh_but_does_not_claim_artifact_rehash(owned_live_native_session, monkeypatch):
    backend, session, original, full_checks = owned_live_native_session
    before = len(full_checks)
    def forbidden_full_check():
        pytest.fail("cheap final liveness cannot perform or stand in for full artifact hashing")
    monkeypatch.setattr(backend, "assert_identity", forbidden_full_check)
    monkeypatch.setattr(session, "_assert_source", forbidden_full_check)
    assert backend.assert_live_session(original) is None
    assert len(full_checks) == before
    # Each observation polls the exact current retained child, rather than
    # reusing the previous observation's successful liveness result.
    session._proc.returncode = 0
    with pytest.raises(LlamaCppRuntimeError, match="unavailable"):
        backend.assert_live_session(original)


@pytest.mark.parametrize("drift", [
    "dead-child", "changed-child-same-pid", "expired-lease", "changed-model-id",
    "changed-issuer", "closed-session", "not-ready",
])
def test_final_live_session_denies_current_owned_runtime_drift(owned_live_native_session, drift):
    backend, session, original, _ = owned_live_native_session
    if drift == "dead-child":
        session._proc.returncode = -15
    elif drift == "changed-child-same-pid":
        session._proc = type(session._proc)()
    elif drift == "expired-lease":
        session._deadline = time.monotonic() - 1
    elif drift == "changed-model-id":
        backend.model_id = "different-model"
    elif drift == "changed-issuer":
        session._guarded_owner = object()
    elif drift == "closed-session":
        session._closed = True
    else:
        session._ready.clear()
    with pytest.raises(LlamaCppRuntimeError, match="unavailable"):
        backend.assert_live_session(original)


@pytest.mark.parametrize("field,replacement", [
    ("session_id", "f"*64), ("pid", 54321), ("uid", -1), ("schema", "different-session"),
])
def test_final_live_session_denies_original_custody_changes(owned_live_native_session, field, replacement):
    backend, _, original, _ = owned_live_native_session
    backend._custody[field] = replacement
    with pytest.raises(LlamaCppRuntimeError, match="custody changed"):
        backend.assert_live_session(original)


@pytest.mark.parametrize("pin", [None, True, 1, b"a"*64, "", "a"*63, "A"*64, "g"*64, "0"*64])
def test_final_live_session_denies_invalid_or_different_expected_custody(owned_live_native_session, pin):
    backend, _, _, _ = owned_live_native_session
    with pytest.raises(LlamaCppRuntimeError, match="custody changed"):
        backend.assert_live_session(pin)
