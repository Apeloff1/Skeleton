"""Capacity planning for genuinely local, consumer-grade GGUF deployment."""
from __future__ import annotations

import pytest

from skeleton.ai.runtime.inference import (
    ConsumerHardwareBudget,
    LlamaCppConfig,
    LlamaCppRuntimeError,
    plan_consumer_llama_cpp,
)

GIB = 1024 ** 3
MIB = 1024 ** 2


def _config(**overrides):
    values = dict(
        executable="llama-cli", model_path="local.gguf",
        context_size=8192, threads=32, batch_size=1024,
    )
    values.update(overrides)
    return LlamaCppConfig(**values)


def test_consumer_plan_clamps_context_threads_and_batch_without_mutation():
    config = _config(gpu_layers=8)
    budget = ConsumerHardwareBudget(
        ram_bytes=8 * GIB, physical_cpu_cores=8,
        kv_bytes_per_token=1 * MIB, target_context_tokens=8192,
    )
    plan = plan_consumer_llama_cpp(config, budget, model_bytes=4 * GIB)
    assert plan.context_clamped is True
    assert 128 <= plan.configuration.context_size < config.context_size
    assert plan.configuration.context_size % 128 == 0
    assert plan.configuration.threads == 8
    assert plan.configuration.batch_size == 256
    assert plan.configuration.gpu_layers == 8
    assert config.context_size == 8192 and config.threads == 32
    assert plan.estimated_total_bytes <= budget.ram_bytes
    assert plan.reserved_kv_bytes == (
        plan.configuration.context_size * budget.kv_bytes_per_token
    )


def test_consumer_plan_preserves_short_request_and_missing_optional_values():
    config = _config(context_size=None, threads=None, batch_size=None, gpu_layers=None)
    budget = ConsumerHardwareBudget(
        ram_bytes=16 * GIB, physical_cpu_cores=6,
        kv_bytes_per_token=128 * 1024, target_context_tokens=2048,
    )
    plan = plan_consumer_llama_cpp(config, budget, model_bytes=3 * GIB)
    assert plan.context_clamped is False
    assert plan.configuration.context_size == 2048
    assert plan.configuration.threads == 6
    assert plan.configuration.batch_size == 256
    assert plan.configuration.gpu_layers is None


@pytest.mark.parametrize("model_bytes", [0, True, -2])
def test_consumer_plan_rejects_invalid_artifact_sizes(model_bytes):
    budget = ConsumerHardwareBudget(
        ram_bytes=8 * GIB, physical_cpu_cores=4,
        kv_bytes_per_token=128 * 1024,
    )
    with pytest.raises(ValueError, match="model_bytes"):
        plan_consumer_llama_cpp(_config(), budget, model_bytes=model_bytes)


def test_consumer_plan_fails_closed_when_weights_headroom_or_kv_cannot_fit():
    budget = ConsumerHardwareBudget(
        ram_bytes=4 * GIB, physical_cpu_cores=4,
        kv_bytes_per_token=1 * MIB,
    )
    with pytest.raises(LlamaCppRuntimeError, match="RAM budget"):
        plan_consumer_llama_cpp(_config(), budget, model_bytes=4 * GIB)
    with pytest.raises(LlamaCppRuntimeError, match="RAM budget"):
        plan_consumer_llama_cpp(_config(), budget, model_bytes=3 * GIB)


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_consumer_budget_validates_types_and_rejects_boolean_numbers(bad):
    with pytest.raises(ValueError):
        ConsumerHardwareBudget(
            ram_bytes=8 * GIB, physical_cpu_cores=4,
            kv_bytes_per_token=bad,
        )


def test_consumer_hardware_probe_respects_available_memory_and_cgroup_quotas(monkeypatch):
    import posixpath
    import sys
    from io import StringIO
    from types import SimpleNamespace
    from skeleton.ai.runtime.inference import detect_consumer_hardware_budget
    import skeleton.ai.runtime.inference.llama_cpp as module
    import skeleton.ai.runtime.inference.local as local

    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(
        virtual_memory=lambda: SimpleNamespace(available=12 * GIB),
        cpu_count=lambda logical=False: 8,
    ))
    # Feed the bounded resource reader the whole process-local topology.
    # A Path.read_text mock misses both mount discovery and controller reads.
    cgroups = {
        "/proc/self/cgroup": "0::/worker",
        "/proc/self/mountinfo": "32 22 0:26 / /sys/fs/cgroup rw - cgroup2 cgroup rw",
        "/sys/fs/cgroup/memory.max": str(6 * GIB),
        "/sys/fs/cgroup/memory.current": str(2 * GIB),
        "/sys/fs/cgroup/worker/cpu.max": "250000 100000",
    }

    def open_resource(path, *, encoding):
        assert encoding == "ascii"
        if path not in cgroups:
            raise FileNotFoundError(path)
        return StringIO(cgroups[path] + "\n")

    linux_os = SimpleNamespace(path=posixpath, sched_getaffinity=lambda pid: set(range(8)))
    monkeypatch.setattr(local, "open", open_resource, raising=False)
    monkeypatch.setattr(local, "os", linux_os)
    monkeypatch.setattr(module, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(module, "os", linux_os)
    budget = detect_consumer_hardware_budget(
        kv_bytes_per_token=128 * 1024, target_context_tokens=2048
    )
    assert budget.ram_bytes == 4 * GIB
    assert budget.physical_cpu_cores == 3
    assert budget.target_context_tokens == 2048

    del cgroups["/sys/fs/cgroup/memory.current"]
    with pytest.raises(LlamaCppRuntimeError, match="cannot resolve effective consumer cgroup limits"):
        detect_consumer_hardware_budget(kv_bytes_per_token=128 * 1024)


def test_consumer_hardware_probe_never_uses_total_ram_as_available(monkeypatch):
    import sys
    from pathlib import Path
    from types import SimpleNamespace
    from skeleton.ai.runtime.inference import detect_consumer_hardware_budget
    import skeleton.ai.runtime.inference.llama_cpp as module

    monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(
        virtual_memory=lambda: SimpleNamespace(total=128 * GIB, available=2 * GIB),
        cpu_count=lambda logical=False: 4,
    ))
    monkeypatch.setattr(Path, "read_text", lambda *args, **kw: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(module, "_linux_cgroup_paths", lambda: {})
    budget = detect_consumer_hardware_budget(kv_bytes_per_token=1000)
    assert budget.ram_bytes == 2 * GIB


def test_consumer_probe_fails_closed_without_memory_or_physical_core_evidence(monkeypatch):
    import sys
    from pathlib import Path
    from skeleton.ai.runtime.inference import detect_consumer_hardware_budget

    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(Path, "read_text", lambda *args, **kw: (_ for _ in ()).throw(OSError()))
    with pytest.raises(LlamaCppRuntimeError, match="cannot determine available RAM"):
        detect_consumer_hardware_budget(kv_bytes_per_token=1024)


def test_grouped_query_kv_geometry_reduces_consumer_memory_requirements():
    from dataclasses import replace

    from skeleton.ai.runtime.inference import estimate_gqa_kv_bytes_per_token

    common = dict(layers=32, query_heads=32, key_head_dim=128,
                  value_head_dim=128, key_bytes_per_element=2,
                  value_bytes_per_element=2)
    multihead = estimate_gqa_kv_bytes_per_token(kv_heads=32, **common)
    grouped = estimate_gqa_kv_bytes_per_token(kv_heads=8, **common)
    multiquery = estimate_gqa_kv_bytes_per_token(kv_heads=1, **common)
    assert multihead == 524288
    assert grouped == 131072
    assert multiquery == 16384
    assert multihead == 4 * grouped == 32 * multiquery

    config = _config(context_size=8192)
    budget = ConsumerHardwareBudget(
        ram_bytes=8 * GIB, physical_cpu_cores=8,
        kv_bytes_per_token=grouped, target_context_tokens=8192,
    )
    plan = plan_consumer_llama_cpp(config, budget, model_bytes=4 * GIB)
    assert plan.configuration.context_size == 8192
    assert plan.reserved_kv_bytes == 1 * GIB
    assert plan.estimated_total_bytes <= budget.ram_bytes
    full = plan_consumer_llama_cpp(
        config, replace(budget, kv_bytes_per_token=multihead), model_bytes=4 * GIB
    )
    assert full.context_clamped and full.configuration.context_size < 8192


def test_consumer_context_request_cannot_expand_default_hardware_target():
    budget = ConsumerHardwareBudget(
        ram_bytes=16 * GIB, physical_cpu_cores=8, kv_bytes_per_token=128 * 1024,
    )
    plan = plan_consumer_llama_cpp(_config(context_size=8192), budget, model_bytes=4 * GIB)
    assert plan.context_clamped
    assert plan.configuration.context_size == budget.target_context_tokens == 4096
    assert plan.reserved_kv_bytes == 512 * MIB


@pytest.mark.parametrize("kv_heads", [0, 3, 33, True])
def test_grouped_query_rejects_inconsistent_head_geometry(kv_heads):
    from skeleton.ai.runtime.inference import estimate_gqa_kv_bytes_per_token

    with pytest.raises(ValueError):
        estimate_gqa_kv_bytes_per_token(
            layers=8, query_heads=32, kv_heads=kv_heads,
            key_head_dim=128, value_head_dim=128,
        )


def test_offline_gguf_cli_produces_model_specific_plan_without_inference(
    tmp_path, capsys
):
    import json
    import struct
    from scripts.plan_consumer_gguf import main

    model = tmp_path / "verified.gguf"
    model.write_bytes(struct.pack("<4sIQQ", b"GGUF", 3, 1, 0) + bytes(4096))
    argv = [
        "--model", str(model), "--layers", "16",
        "--query-heads", "16", "--kv-heads", "4",
        "--key-head-dim", "64", "--value-head-dim", "64",
        "--key-bytes", "2", "--value-bytes", "2",
        "--context", "512", "--cpu-cores", "8", "--ram-mib", "4096",
        "--reserve-mib", "8", "--scratch-mib", "8",
        "--prefill-batch", "128", "--max-threads", "4",
    ]
    assert main(argv) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "skeleton.consumer-gguf-plan.v1"
    assert data["model"]["gguf_version"] == 3
    assert data["model"]["kv_bytes_per_token"] == 16 * 4 * (64 * 2 + 64 * 2)
    assert data["admission"]["context_tokens"] == 512
    assert data["admission"]["decode_threads"] <= 4
    assert data["admission"]["prefill_batch_tokens"] == 128
    assert data["admission"]["estimated_total_bytes"] <= (
        data["hardware"]["available_ram_bytes"]
    )


def test_offline_gguf_cli_fails_on_untrusted_artifact_and_ram_limits(tmp_path):
    import struct
    from scripts.plan_consumer_gguf import build_parser, plan_from_args

    model = tmp_path / "local.gguf"
    model.write_bytes(struct.pack("<4sIQQ", b"GGUF", 3, 1, 0) + bytes(4096))
    argv = [
        "--model", str(model), "--layers", "32",
        "--query-heads", "32", "--kv-heads", "8",
        "--key-head-dim", "128", "--value-head-dim", "128",
        "--ram-mib", "1", "--cpu-cores", "4",
        "--reserve-mib", "0", "--scratch-mib", "0",
    ]
    with pytest.raises(LlamaCppRuntimeError, match="RAM budget"):
        plan_from_args(build_parser().parse_args(argv))

    model.write_bytes(b"not a model" * 5)
    with pytest.raises(LlamaCppRuntimeError, match="GGUF"):
        plan_from_args(build_parser().parse_args(argv))

    target = tmp_path / "symlink.gguf"
    target.symlink_to(model)
    argv[1] = str(target)
    with pytest.raises(LlamaCppRuntimeError, match="symlink"):
        plan_from_args(build_parser().parse_args(argv))
