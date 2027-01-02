"""Pinned, bounded local semantic embeddings; engine construction only.

Importing this module does not load native libraries, open files or acquire
artifacts. The backend can use the lightweight identity/vector validators while
delegating execution to its already authenticated engine boundary.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import stat
import threading
from typing import Any

PROFILE = "minilm-l6-v2-onnx-v1"
MODEL_ID = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
MODEL_SHA256 = "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452"
TOKENIZER_SHA256 = "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"
DIMENSION = 384
MAX_TOKENS = 256
MAX_BATCH = 16
MAX_TEXT_BYTES = 8192
MAX_BATCH_BYTES = 32768


class LocalEmbeddingUnavailable(RuntimeError):
    """An explicitly configured local embedding dependency is unavailable."""


class LocalEmbeddingInputError(ValueError):
    """Embedding input or result exceeds the closed contract."""


def embedding_identity() -> dict[str, Any]:
    identity = {"schema": "skeleton.local-embedding-identity.v1", "profile": PROFILE,
                "model_id": MODEL_ID, "revision": REVISION, "dimension": DIMENSION,
                "model_sha256": MODEL_SHA256, "tokenizer_sha256": TOKENIZER_SHA256,
                "pooling": "attention-mask-weighted-mean", "normalization": "l2",
                "maximum_tokens": MAX_TOKENS, "runtime": "onnxruntime",
                "runtime_version": "1.24.4", "tokenizer_runtime": "tokenizers",
                "tokenizer_runtime_version": "0.22.2", "execution_provider": "CPUExecutionProvider"}
    identity["digest"] = hashlib.sha256(json.dumps(
        identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return identity


def validate_texts(texts: object) -> list[str]:
    if type(texts) is not list or not 1 <= len(texts) <= MAX_BATCH:
        raise LocalEmbeddingInputError("Embedding batch must contain 1..16 texts")
    total = 0
    for text in texts:
        if type(text) is not str or not text.strip() or len(text) > MAX_TEXT_BYTES:
            raise LocalEmbeddingInputError("Embedding text must be nonempty and bounded")
        try:
            size = len(text.encode("utf-8", "strict"))
        except UnicodeError:
            raise LocalEmbeddingInputError("Embedding text must be valid UTF-8") from None
        if size > MAX_TEXT_BYTES:
            raise LocalEmbeddingInputError("Embedding text exceeds UTF-8 budget")
        total += size
    if total > MAX_BATCH_BYTES:
        raise LocalEmbeddingInputError("Embedding batch exceeds UTF-8 budget")
    return list(texts)


def validate_vectors(vectors: object, *, count: int) -> list[list[float]]:
    if type(count) is not int or not 1 <= count <= MAX_BATCH or type(vectors) is not list or len(vectors) != count:
        raise LocalEmbeddingInputError("Embedding result batch mismatch")
    checked = []
    for vector in vectors:
        if type(vector) is not list or len(vector) != DIMENSION:
            raise LocalEmbeddingInputError("Embedding dimension mismatch")
        if any(type(value) not in (int, float) or abs(value) > 1.00001
               or not math.isfinite(value) for value in vector):
            raise LocalEmbeddingInputError("Embedding vector must be finite normalized numbers")
        row = [float(value) for value in vector]
        if not 0.999 <= math.fsum(value * value for value in row) <= 1.001:
            raise LocalEmbeddingInputError("Embedding vector must have unit L2 norm")
        checked.append(row)
    return checked


def _read_pinned(path: object, *, digest: str, size: int) -> bytes:
    if type(path) is not str or not Path(path).is_absolute():
        raise LocalEmbeddingUnavailable("Embedding artifact must be an absolute local file")
    try:
        if Path(path).is_symlink():
            raise LocalEmbeddingUnavailable("Embedding artifact must not be a symlink")
        # O_NOFOLLOW prevents final-component symlinks; opening once and loading
        # verified bytes also fences replacement between hashing and native load.
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                             | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(descriptor, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size != size:
                raise LocalEmbeddingUnavailable("Embedding artifact size/type mismatch")
            payload = source.read(size + 1)
    except (OSError, ValueError):
        raise LocalEmbeddingUnavailable("Embedding artifact unavailable") from None
    if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
        raise LocalEmbeddingUnavailable("Embedding artifact digest mismatch")
    return payload


class PinnedLocalEmbeddings:
    """Actual local ONNX model, with explicit artifacts and no download path."""

    @classmethod
    def from_manifest(cls, path: str | Path) -> "PinnedLocalEmbeddings":
        try:
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                                 | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(descriptor, "rb") as manifest:
                info = os.fstat(manifest.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= 8192:
                    raise ValueError
                raw = manifest.read(8193)
            if not 0 < len(raw) <= 8192:
                raise ValueError
            def unique(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError
                    result[key] = value
                return result
            data = json.loads(raw.decode("utf-8", "strict"), object_pairs_hook=unique)
        except (OSError, UnicodeError, ValueError):
            raise LocalEmbeddingUnavailable("Embedding deployment manifest invalid") from None
        keys = {"schema", "profile", "model_path", "tokenizer_path", "model_sha256", "tokenizer_sha256"}
        if (type(data) is not dict or set(data) != keys
                or data["schema"] != "skeleton.local-embedding-deployment.v1"
                or data["profile"] != PROFILE or data["model_sha256"] != MODEL_SHA256
                or data["tokenizer_sha256"] != TOKENIZER_SHA256):
            raise LocalEmbeddingUnavailable("Embedding deployment profile/pins invalid")
        return cls(model_path=data["model_path"], tokenizer_path=data["tokenizer_path"])

    def __init__(self, *, model_path: str, tokenizer_path: str) -> None:
        model = _read_pinned(model_path, digest=MODEL_SHA256, size=90405214)
        tokenizer = _read_pinned(tokenizer_path, digest=TOKENIZER_SHA256, size=466247)
        try:
            from importlib.metadata import version
            import onnxruntime as ort
            from tokenizers import Tokenizer
            if version("onnxruntime") != "1.24.4" or version("tokenizers") != "0.22.2":
                raise ValueError("embedding runtime pins")
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            self._session = ort.InferenceSession(model, sess_options=options,
                                                 providers=["CPUExecutionProvider"])
            self._tokenizer = Tokenizer.from_str(tokenizer.decode("utf-8", "strict"))
            # Upstream JSON must not conceal a truncation policy.
            self._tokenizer.no_truncation()
            self._tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
            if ({item.name for item in self._session.get_inputs()}
                    != {"input_ids", "attention_mask", "token_type_ids"}):
                raise ValueError("unexpected model inputs")
        except Exception:
            raise LocalEmbeddingUnavailable("Pinned local embedding runtime unavailable") from None
        self._slot = threading.BoundedSemaphore(1)
        self._completed = 0
        self._closed = False

    def identity(self) -> dict[str, Any]:
        return embedding_identity()

    def embed(self, texts: list[str]) -> list[list[float]]:
        texts = validate_texts(texts)
        if not self._slot.acquire(blocking=False):
            raise LocalEmbeddingUnavailable("Local embedding capacity occupied")
        try:
            if self._closed:
                raise LocalEmbeddingUnavailable("Local embedding runtime closed")
            import numpy as np
            encoded = self._tokenizer.encode_batch(texts)
            if any(len(row.ids) > MAX_TOKENS for row in encoded):
                raise LocalEmbeddingInputError("Embedding text exceeds 256 tokens; explicit chunking required")
            inputs = {"input_ids": np.asarray([row.ids for row in encoded], dtype=np.int64),
                      "attention_mask": np.asarray([row.attention_mask for row in encoded], dtype=np.int64),
                      "token_type_ids": np.asarray([row.type_ids for row in encoded], dtype=np.int64)}
            hidden = self._session.run(None, inputs)[0]
            if hidden.shape != (*inputs["input_ids"].shape, DIMENSION):
                raise LocalEmbeddingUnavailable("Embedding model output shape changed")
            mask = inputs["attention_mask"][..., None].astype(np.float32)
            pooled = (hidden * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            if not np.isfinite(norms).all() or (norms <= 0).any():
                raise LocalEmbeddingUnavailable("Embedding output invalid")
            result = validate_vectors((pooled / norms).tolist(), count=len(texts))
            self._completed += len(texts)
            return result
        except (LocalEmbeddingInputError, LocalEmbeddingUnavailable):
            raise
        except Exception:
            raise LocalEmbeddingUnavailable("Local embedding execution failed") from None
        finally:
            self._slot.release()

    def health(self) -> dict[str, Any]:
        return {"schema": "skeleton.local-embedding-health.v1", "loaded": not self._closed,
                "executed_texts": self._completed, "semantic_quality_certified": False,
                "execution": "local-onnx-cpu", "identity": self.identity()}

    def close(self) -> None:
        """Drain actual native execution before releasing the model resources."""
        if not self._slot.acquire(timeout=30.0):
            raise LocalEmbeddingUnavailable("Embedding runtime is still draining")
        try:
            self._closed = True
            self._session = None
            self._tokenizer = None
        finally:
            self._slot.release()
