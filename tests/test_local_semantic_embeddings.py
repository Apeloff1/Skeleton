"""Closed local semantic model contract; native execution is qualified separately."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from skeleton.memory import local_embeddings as local


def test_declared_profile_matches_exact_runtime_pins_and_upstream_license():
    recipe = json.loads((Path(__file__).parents[1] / "machine/ai_local_embedding_provisioning.json").read_text())
    identity = local.embedding_identity()
    assert recipe["license"] == "Apache-2.0"
    assert recipe["revision"] == identity["revision"]
    assert recipe["artifacts"]["model"]["sha256"] == identity["model_sha256"]
    assert recipe["artifacts"]["tokenizer"]["sha256"] == identity["tokenizer_sha256"]
    assert recipe["inference"]["dimension"] == identity["dimension"] == 384
    assert identity["maximum_tokens"] == 256
    assert local.embedding_identity() == identity
    identity["dimension"] = 1
    assert local.embedding_identity()["dimension"] == 384


@pytest.mark.parametrize("texts", [None, "text", [], [""], [" "], [True], ["\ud800"],
                                    ["a"] * 17, ["x" * 8193], ["\u00e9" * 4097],
                                    ["x" * 8192] * 5])
def test_embedding_texts_are_strict_and_finite(texts):
    with pytest.raises(local.LocalEmbeddingInputError):
        local.validate_texts(texts)


@pytest.mark.parametrize("value", [True, float("nan"), float("inf"), "0", 10 ** 1000])
def test_embedding_vectors_reject_boolean_nonfinite_and_unbounded_values(value):
    vector = [0.0] * 384
    vector[0] = value
    with pytest.raises(local.LocalEmbeddingInputError):
        local.validate_vectors([vector], count=1)


def test_vector_dimension_norm_and_batch_are_bound():
    for vectors in ([], [[1.0]], [[0.0] * 384], [[1.0] * 384]):
        with pytest.raises(local.LocalEmbeddingInputError):
            local.validate_vectors(vectors, count=1)
    unit = [[1.0] + [0.0] * 383]
    assert local.validate_vectors(unit, count=1) == unit


def test_manifest_refuses_unknown_fields_duplicate_keys_and_wrong_pins_before_native_load(tmp_path):
    path = tmp_path / "manifest.json"
    base = {"schema": "skeleton.local-embedding-deployment.v1", "profile": local.PROFILE,
            "model_path": "/owned/model.onnx", "tokenizer_path": "/owned/tokenizer.json",
            "model_sha256": local.MODEL_SHA256, "tokenizer_sha256": local.TOKENIZER_SHA256}
    unread = Mock(side_effect=AssertionError("invalid manifest must not read a model"))
    with patch.object(local, "_read_pinned", unread):
        for value in ({**base, "download": True}, {**base, "model_sha256": "0" * 64},
                      {**base, "profile": "hosted-fallback"}, {}):
            path.write_text(json.dumps(value))
            with pytest.raises(local.LocalEmbeddingUnavailable):
                local.PinnedLocalEmbeddings.from_manifest(path)
        path.write_text('{"schema":"a","schema":"b"}')
        with pytest.raises(local.LocalEmbeddingUnavailable):
            local.PinnedLocalEmbeddings.from_manifest(path)
        path.write_bytes(b"x" * 8193)
        with pytest.raises(local.LocalEmbeddingUnavailable):
            local.PinnedLocalEmbeddings.from_manifest(path)
    unread.assert_not_called()


def test_pinned_artifact_reader_rejects_changed_bytes_symlinks_and_relative_paths(tmp_path):
    artifact = tmp_path / "model"
    artifact.write_bytes(b"abcd")
    import hashlib
    digest = hashlib.sha256(b"abcd").hexdigest()
    assert local._read_pinned(str(artifact), digest=digest, size=4) == b"abcd"
    artifact.write_bytes(b"wxyz")
    with pytest.raises(local.LocalEmbeddingUnavailable):
        local._read_pinned(str(artifact), digest=digest, size=4)
    link = tmp_path / "link"
    link.symlink_to(artifact)
    with pytest.raises(local.LocalEmbeddingUnavailable):
        local._read_pinned(str(link), digest=digest, size=4)
    with pytest.raises(local.LocalEmbeddingUnavailable):
        local._read_pinned("relative/model", digest=digest, size=4)


@pytest.mark.skipif(not hasattr(__import__("os"), "mkfifo"), reason="POSIX special-file rejection")
@pytest.mark.parametrize("mode", ["artifact", "manifest"])
def test_special_files_cannot_block_embedding_admission(tmp_path, mode):
    import os
    import subprocess
    import sys

    fifo = tmp_path / "not-a-regular-file"
    os.mkfifo(fifo)
    script = """
import sys
from skeleton.memory.local_embeddings import LocalEmbeddingUnavailable, PinnedLocalEmbeddings, _read_pinned
try:
    if sys.argv[2] == 'manifest':
        PinnedLocalEmbeddings.from_manifest(sys.argv[1])
    else:
        _read_pinned(sys.argv[1], digest='0'*64, size=4)
except LocalEmbeddingUnavailable:
    raise SystemExit(0)
raise SystemExit(1)
"""
    completed = subprocess.run([sys.executable, "-c", script, str(fifo), mode],
        cwd=Path(__file__).parents[1], timeout=5, capture_output=True)
    assert completed.returncode == 0, completed.stderr.decode()
