"""Use private temporary state below an actual trusted home, never system-wide tmp."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from skeleton.ai.runtime.operational_ai.model.gguf.file_guard import is_artifact_path
from skeleton.ai.runtime.operational_ai.native_candidate.artifact_doctor import verify_checkpoint
from skeleton.ai.runtime.operational_ai.native_candidate.process_fence import model_training_fence
from skeleton.ai.runtime.operational_ai.native_qualification.cli import main as qualify
from skeleton.ai.runtime.operational_ai.native_qualification.canonical import MAX_BYTES
from skeleton.ai.runtime.operational_ai.native_supervised import artifact_store
from skeleton.ai.model_runtime.native_llm_runtime import NativeLLMRuntime
from skeleton.cortex.transformer import TinyTransformer


@pytest.fixture
def private():
    if os.name != "posix":
        pytest.skip("POSIX artifact directory descriptors required")
    with TemporaryDirectory(dir=Path.home()) as temp:
        yield Path(temp)


@pytest.fixture
def candidate():
    model = NativeLLMRuntime(TinyTransformer(
        vocab=("up", "left", "right"), dim=8, ctx=32, seed=17, d_ff=0,
    ))
    return model.checkpoint_json().encode(), dict(
        model_sha256=model.model_digest, tokenizer_sha256=model.tokenizer.digest,
        kind="untrained-genesis", source_sha256="b"*64,
    )


def test_concrete_local_path_without_traversal(private):
    assert is_artifact_path(private)
    assert not any(is_artifact_path(bad) for bad in (
        private / ".." / private.name, str(private), Path("relative"), Path("/"), Path("//server/share"),
    ))


def test_reject_linked_ancestor_before_creating_any_leaf(private, candidate):
    alias = private / "alias"
    alias.symlink_to(private, target_is_directory=True)
    raw, opts = candidate
    with pytest.raises(ValueError):
        artifact_store.publish(alias / "unwanted", raw, **opts)
    assert not (private / "unwanted").exists()
    with pytest.raises(ValueError):
        artifact_store.publish(private / "x" / ".." / "unwanted", raw, **opts)
    assert not (private / "unwanted").exists()


def test_private_file_and_manifest_required_on_restore(private, candidate):
    raw, opts = candidate
    receipt = artifact_store.publish(private, raw, **opts)
    digest = sha256(raw).hexdigest()
    assert receipt["checkpoint_sha256"] == digest
    assert artifact_store.read(private, digest) == raw
    assert verify_checkpoint(private, digest)["model_activated"] is False
    model = private / (digest + ".native.json")
    manifest = private / (digest + ".manifest.json")
    for path in (manifest, model):
        path.chmod(0o644)
        with pytest.raises(ValueError):
            artifact_store.read(private, digest)
        if path == model:
            with pytest.raises(ValueError):
                verify_checkpoint(private, digest)
        path.chmod(0o600)
    original = json.loads(manifest.read_bytes())
    for change in ({"production_authorized": True}, {"release_certified": True}, {"schema": "old"},
                   {"kind": "sft-candidate"}, {"source_sha256": "bogus"}, {"training_receipt_sha256": "c"*64}):
        manifest.write_text(json.dumps({**original, **change}))
        with pytest.raises(ValueError):
            artifact_store.read(private, digest)


def test_exclusive_lease_and_reopen(private):
    with model_training_fence(private, "b"*64):
        with pytest.raises(ValueError, match="training-lock-timeout"):
            with model_training_fence(private, "b"*64, deadline_ms=1):
                pytest.fail("concurrent lease admitted")
    with model_training_fence(private, "b"*64) as state:
        assert state["distributed_lease"] is False


def test_report_reader_rejects_oversized_or_linked_files(private, capsys):
    path = private / "report.json"
    with path.open("wb") as stream:
        stream.truncate(MAX_BYTES + 1)
    assert qualify(["--doctor-report", str(path)]) == 2
    assert json.loads(capsys.readouterr().err)["reason"] == "doctor-report-size"
    link = private / "report-link"
    link.symlink_to(path)
    assert qualify(["--doctor-report", str(link)]) == 2
    assert json.loads(capsys.readouterr().err)["reason"] == "doctor-report-file"
