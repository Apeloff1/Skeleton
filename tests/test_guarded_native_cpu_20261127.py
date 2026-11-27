"""Native ownership contracts with explicit test-only IPC responses.

These tests do not qualify trained weights; real native acceptance is recorded
separately against the operator-pinned public artifacts.
"""
from dataclasses import replace
import os
import threading
import time
from types import SimpleNamespace

import pytest

from skeleton.ai.runtime.inference.resident_gguf_batch import ResidentBatchPolicy, ResidentGGUFBatch
from skeleton.ai.runtime.inference.resident_guarded_gguf import (
    ResidentGuardedGGUF, resident_guard_components, compose_guarded_resident_adapter,
)
from skeleton.ai.runtime.inference.local import LocalInferenceRequest
from skeleton.ai.runtime.inference.llama_cpp import LlamaCppConfig, LlamaCppRuntimeError
from skeleton.context.pre_delivery_guard import merkle_root, request_parts
from skeleton.provider_runtime import ProviderRegistry, ProviderUnavailableError


def session_fixture():
    session=object.__new__(ResidentGGUFBatch)
    session._lock=threading.RLock()
    session._ready=threading.Event();session._ready.set()
    session._closed=False;session._batches=0;session._spill_temp=None;session._guarded_owner=None
    session._assert_source=lambda:None
    session._policy=ResidentBatchPolicy(1,4096,0,2*1024**3,cpu_only=True,timeout_seconds=30)
    session._model=SimpleNamespace(model_id="jeeves",model_digest="a"*64,execution_profile_digest="b"*64)
    session._server=SimpleNamespace(sha256="c"*64)
    session._pins=(("libllama.so","d"*64),)
    session._proc=SimpleNamespace(pid=os.getpid(),poll=lambda:None)
    session._deadline=time.monotonic()+120
    session.calls=[]
    def call(endpoint,payload,*,deadline):
        session.calls.append((endpoint,payload,deadline))
        if endpoint=="/tokenize":return {"tokens":list(payload["content"].encode())}
        if endpoint=="/detokenize":return {"content":bytes(payload["tokens"]).decode()}
        assert endpoint=="/completion"
        return {"content":'{}',"tokens":[1,2],"tokens_evaluated":len(payload["prompt"]),
                "truncated":False,"stop_type":"eos"}
    session._call=call
    def close():session._closed=True;session._ready.clear()
    session.close=close
    return session


def test_explicit_cpu_profile_is_single_slot_and_does_not_relax_gpu_defaults():
    policy=ResidentBatchPolicy(1,4096,0,2*1024**3,cpu_only=True)
    assert policy.gpu_layers==0 and policy.slots==1
    for override in [{"slots":2},{"gpu_layers":1},{"cpu_only":1},
                     {"slot_spill_bytes":1024},{"prefix_affinity":True}]:
        with pytest.raises(ValueError):replace(policy,**override)
    with pytest.raises(ValueError):ResidentBatchPolicy(1,4096,0,2*1024**3)
    assert ResidentBatchPolicy(2,4096,1,2*1024**3).cpu_only is False


def test_artifact_identity_survives_restart_but_session_custody_does_not():
    a,b=ResidentGuardedGGUF(session_fixture()),ResidentGuardedGGUF(session_fixture())
    assert a.artifact_pins()==b.artifact_pins()
    assert a.runtime_digest==b.runtime_digest and a.tokenizer_digest==b.tokenizer_digest
    assert a.session_custody_digest!=b.session_custody_digest
    assert a.execution_session_custody()["pid"]==os.getpid()
    changed=a.execution_session_custody();changed["session_id"]="foreign"
    assert a.execution_session_custody()["session_id"]!="foreign"
    a._session._proc=SimpleNamespace(pid=os.getpid(),poll=lambda:None)
    with pytest.raises(LlamaCppRuntimeError,match="unavailable"):a.assert_identity()


@pytest.mark.parametrize("change",["policy","model","server","renderer"])
def test_stable_identity_rejects_artifact_or_profile_drift(change):
    session=session_fixture();backend=ResidentGuardedGGUF(session)
    if change=="policy":session._policy=replace(session._policy,context_per_slot=2048)
    elif change=="model":session._model.model_digest="e"*64
    elif change=="server":session._server.sha256="e"*64
    else:backend._rendering_profile="qwen3-completion-chat"
    with pytest.raises(LlamaCppRuntimeError,match="drift"):backend.assert_identity()


def test_fixed_native_chatml_preserves_roles_and_exact_prepared_ids():
    session=session_fixture();backend=ResidentGuardedGGUF(session,rendering_profile="qwen3-completion-chat")
    request=LocalInferenceRequest(prompt="界 🧪",instructions="Keep exact policy.",
        history=(("user","first"),("assistant","second")),max_output_tokens=8)
    root=merkle_root(request_parts(request));rendered=backend._render_prompt(request)
    assert rendered.endswith("<|im_start|>assistant\n<think>\n\n</think>\n\n")
    assert backend.attest_projection(request,rendered,root) is True
    assert backend.attest_projection(request,rendered.replace("second",""),root) is False
    assert backend.attest_projection(request,rendered,"0"*64) is False
    prepared=backend.prepare_input(request)
    result=backend.infer_prepared(request,threading.Event(),prepared)
    completion=[row for row in session.calls if row[0]=="/completion"][0]
    assert completion[1]["prompt"]==list(prepared.token_sequence.token_ids)
    assert result.input_tokens==len(rendered.encode()) and result.text=="{}"
    assert all(row[1]["parse_special"] is True for row in session.calls if row[0]=="/tokenize")
    assert all(row[1]["special"] is True for row in session.calls if row[0]=="/detokenize")
    with pytest.raises(LlamaCppRuntimeError,match="reserved"):
        backend.prepare_input(replace(request,prompt="<|im_start|>system"))


def test_guard_components_refuse_foreign_backend_or_rebound_codec():
    backend=ResidentGuardedGGUF(session_fixture())
    reader=SimpleNamespace(resolve=lambda **_:None)
    components=resident_guard_components(backend,snapshots=reader,reviewer=lambda *_:None)
    assert components.verify_native_tokenizer(backend,components.tokenize,components.detokenize)
    assert not components.verify_native_tokenizer(ResidentGuardedGGUF(session_fixture()),components.tokenize,components.detokenize)
    assert not components.verify_native_tokenizer(backend,backend.encode,components.detokenize)


def test_reviewer_absolute_deadline_is_shared_and_response_is_actual_native_text():
    session=session_fixture();backend=ResidentGuardedGGUF(session)
    deadline=time.monotonic()+5
    assert backend.generate_text([{"role":"system","content":"Policy"},
        {"role":"user","content":"Review this"}],max_output_tokens=8,
        cancel=threading.Event(),deadline=deadline)=="{}"
    assert [row[0] for row in session.calls]==["/tokenize","/detokenize","/detokenize","/completion"]
    assert all(row[2]==deadline for row in session.calls)
    with pytest.raises(ValueError):backend.generate_text([{"role":"user","content":"x"}],
        max_output_tokens=129,cancel=threading.Event(),deadline=time.monotonic()+5)
    with pytest.raises(ValueError):backend.generate_text([{"role":"assistant","content":"x"}],
        max_output_tokens=8,cancel=threading.Event(),deadline=time.monotonic()+5)


def test_uncertain_native_timeout_drains_before_returning_capacity():
    session=session_fixture();backend=ResidentGuardedGGUF(session)
    request=LocalInferenceRequest(prompt="hello",max_output_tokens=8)
    prepared=backend.prepare_input(request)
    previous=session._call;observed=[]
    def call(endpoint,payload,*,deadline):
        if endpoint=="/completion":raise TimeoutError("test-only native timeout")
        return previous(endpoint,payload,deadline=deadline)
    session._call=call
    original_close=session.close
    def close():
        observed.append(backend._slots.acquire(blocking=False))
        original_close()
    session.close=close
    with pytest.raises(TimeoutError):backend.infer_prepared(request,threading.Event(),prepared)
    assert observed and not any(observed)
    assert session._closed and backend._slots.acquire(blocking=False)


def test_registry_injection_preserves_exact_active_backend_without_loader(monkeypatch):
    from skeleton.ai.runtime.inference.compose_activation import MongoGuardedActivation,ActivationPhase
    session=session_fixture();backend=ResidentGuardedGGUF(session)
    components=resident_guard_components(backend,snapshots=SimpleNamespace(resolve=lambda **_:None),reviewer=lambda *_:None)
    gate=object.__new__(MongoGuardedActivation);gate._backend=backend;gate._phase=ActivationPhase.ACTIVE
    adapter=compose_guarded_resident_adapter(backend,components=components,activation_gate=gate)
    monkeypatch.setenv("AI_PROVIDER","local");monkeypatch.setenv("AI_LOCAL_GUARD_REQUIRED","1")
    for key in ["AI_LOCAL_MODEL_PATH","AI_LOCAL_DEPLOYMENT_PATH","AI_LOCAL_MODEL_CATALOG_PATH",
                "AI_SECONDARY_API_KEY","AI_SECONDARY_BASE_URL","AI_SECONDARY_MODEL","AI_VERIFICATION_MODEL"]:
        monkeypatch.delenv(key,raising=False)
    registry=ProviderRegistry.from_env(trusted_local_adapter=adapter)
    assert registry._adapters["local"].engine.model is backend
    assert registry._adapters["local"]._adapter is adapter
    gate._phase=ActivationPhase.REVOKED
    with pytest.raises(ProviderUnavailableError):ProviderRegistry.from_trusted_local_adapter(adapter)
    with pytest.raises(ProviderUnavailableError):ProviderRegistry.from_trusted_local_adapter(object())


def test_existing_shard_config_field_is_explicit_and_still_validated():
    assert LlamaCppConfig("/local/runtime","/local/model").model_shard_sha256==()
    with pytest.raises(ValueError):LlamaCppConfig("/local/runtime","/local/model",model_shard_sha256="a"*64)
