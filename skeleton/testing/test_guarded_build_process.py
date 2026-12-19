"""Windows job API fixtures plus an opt-in native physical process proof.

Fixture tests do not qualify native Windows or a Docker daemon build. The
physical case executes only on Windows and uses Python children, not Docker.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import build_guarded_images as builder
from scripts.guarded_operator import process as custody


class FakeProcess:
    _handle = 901  # retained handle fixture; deliberately unrelated to PID
    pid = 812

    def __init__(self):
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 125

    def wait(self, timeout):
        assert timeout > 0
        return self.returncode


class FakeKernel:
    def __init__(self, process, *, admission_failure=None):
        self.events = []
        self.process = process
        self.count = 0
        self.admission_failure = admission_failure
        self.ignore_retirement = False

    def create_job(self):
        self.events.append("create-kill-on-close-job")
        return 101

    def create_event(self):
        self.events.append("create-unsignalled-event")
        return 202

    def assign(self, job, process):
        assert (job, process) == (101, 901)
        self.events.append("assign-retained-wrapper-handle")
        if self.admission_failure == "assign":
            raise custody.ProcessCustodyError("explicit fixture assignment denial")
        self.count = 1

    def contains(self, job, process):
        assert (job, process) == (101, 901)
        self.events.append("observe-wrapper-membership")
        return self.admission_failure != "membership"

    def signal(self, event):
        assert event == 202
        self.events.append("release-gate")

    def active(self, job):
        assert job == 101
        self.events.append(("active", self.count))
        return self.count

    def terminate(self, job):
        assert job == 101
        self.events.append("retire-exact-job")
        if not self.ignore_retirement:
            self.count = 0
            self.process.returncode = 125

    def close(self, handle):
        self.events.append(("close", handle))


def fake_tree(*, admission_failure=None):
    child = FakeProcess()
    kernel = FakeKernel(child, admission_failure=admission_failure)
    def spawn(command, event, **options):
        assert command == ["docker", "build", "-"] and event == 202
        kernel.events.append("spawn-gated-wrapper")
        return child
    tree = custody.WindowsBuildProcess(["docker", "build", "-"], stdin="fixture-archive-handle",
        stdout="fixture-private-log", environment={"DOCKER_BUILDKIT": "1"}, _kernel=kernel, _spawn=spawn)
    return tree, child, kernel


def fake_clock(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(custody.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(custody.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return clock


def test_win32_structures_use_fixed_dword_and_native_pointer_layout():
    assert ctypes.sizeof(custody.DWORD) == ctypes.sizeof(custody.BOOL) == 4
    assert ctypes.sizeof(custody.HANDLE) == ctypes.sizeof(ctypes.c_void_p)
    assert ctypes.sizeof(custody._Accounting) == 48
    if ctypes.sizeof(ctypes.c_void_p) == 8:
        assert ctypes.sizeof(custody._SecurityAttributes) == 24
        assert ctypes.sizeof(custody._BasicLimits) == 64
        assert ctypes.sizeof(custody._ExtendedLimits) == 144


def test_gate_is_released_only_after_retained_handle_assignment_and_membership():
    tree, child, kernel = fake_tree()
    assert kernel.events[:7] == ["create-kill-on-close-job", "create-unsignalled-event", "spawn-gated-wrapper",
        "assign-retained-wrapper-handle", "observe-wrapper-membership", "release-gate", ("close", 202)]
    with pytest.raises(custody.ProcessCustodyError, match="incomplete"):
        tree.observation()
    child.returncode = 0
    kernel.count = 0
    tree.close(cancel=False)
    assert tree.observation()["active_job_processes"] == 0
    assert "retire-exact-job" not in kernel.events
    assert kernel.events[-1] == ("close", 101)


@pytest.mark.parametrize("failure", ["assign", "membership"])
def test_failed_admission_never_releases_gate_and_drains_only_owned_custody(failure):
    child = FakeProcess()
    kernel = FakeKernel(child, admission_failure=failure)
    with pytest.raises(custody.ProcessCustodyError):
        custody.WindowsBuildProcess(["docker", "build", "-"], stdin=None, stdout=None, environment={},
            _kernel=kernel, _spawn=lambda *_args, **_kwargs: child)
    assert "release-gate" not in kernel.events
    assert "retire-exact-job" in kernel.events
    assert child.poll() is not None
    assert kernel.events[-2:] == [("close", 202), ("close", 101)]


def test_spawn_has_only_explicit_inherited_event_preserves_stdin_and_bounds_gate(monkeypatch):
    calls = []
    monkeypatch.setattr(custody.subprocess, "STARTUPINFO", SimpleNamespace, raising=False)
    monkeypatch.setattr(custody.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, raising=False)
    monkeypatch.setattr(custody.subprocess, "Popen", lambda command, **options: calls.append((command, options)))
    custody._spawn_wrapper(["docker", "build", "-"], 202, stdin="unchanged-tar-handle", stdout="private-log", environment={})
    command, options = calls[0]
    assert command[:4] == [custody.sys.executable, "-I", "-S", "-c"]
    assert options["stdin"] == "unchanged-tar-handle" and options["close_fds"] is True
    assert options["startupinfo"].lpAttributeList == {"handle_list": [202]}
    assert "WaitForSingleObject(event,30000)" in command[4]
    assert "stdin=sys.stdin.buffer" in command[4]
    assert "sys.stdin.read" not in command[4] and "sys.stdin.buffer.read" not in command[4]


@pytest.mark.parametrize("failure", ["deadline", "log", "exit"])
def test_deadline_log_or_exit_failure_retires_job_and_observes_zero_before_hold(tmp_path, monkeypatch, failure):
    fake_clock(monkeypatch)
    tree, child, kernel = fake_tree()
    with (tmp_path / "private.log").open("w+b") as output:
        if failure == "log":
            output.write(b"explicit fixture output over bound")
            output.flush()
        elif failure == "exit":
            child.returncode = 1
            kernel.count = 1  # a remaining owned plugin must also be retired
        with pytest.raises(custody.ProcessCustodyError):
            custody._monitor(tree, output, timeout=0.2, maximum=8)
    assert tree.drained is True
    assert "retire-exact-job" in kernel.events
    assert ("active", 0) in kernel.events
    assert kernel.events.index(("active", 0)) < kernel.events.index(("close", 101))


def test_nominal_cli_success_with_lingering_descendant_is_retired_and_held(tmp_path, monkeypatch):
    fake_clock(monkeypatch)
    tree, child, kernel = fake_tree()
    child.returncode = 0
    kernel.count = 1
    with (tmp_path / "private.log").open("w+b") as output:
        with pytest.raises(custody.ProcessCustodyError, match="left active descendants"):
            custody._monitor(tree, output, timeout=1)
    assert tree.drained is True and "retire-exact-job" in kernel.events


def test_unknown_physical_retirement_retains_job_handle_and_never_emits_proof(monkeypatch):
    fake_clock(monkeypatch)
    tree, child, kernel = fake_tree()
    kernel.ignore_retirement = True
    with pytest.raises(custody.ProcessCustodyError, match="not physically drained"):
        tree.close(cancel=True, timeout=0.1)
    assert tree.job == 101 and ("close", 101) not in kernel.events
    with pytest.raises(custody.ProcessCustodyError, match="incomplete"):
        tree.observation()
    kernel.ignore_retirement = False
    tree.close(cancel=True)


def test_builder_uses_windows_custody_only_on_windows(tmp_path, monkeypatch):
    calls = []
    observation = {"process_tree_drained": True}
    monkeypatch.setattr(builder, "os", SimpleNamespace(name="nt", environ={"EXPLICIT_FIXTURE": "1"}))
    monkeypatch.setattr(custody, "run_windows_build", lambda *args, **options: calls.append((args, options)) or observation)
    assert builder.run_build(["docker", "build", "-"], tmp_path / "context", tmp_path / "log", timeout=60) == observation
    assert calls[0][1]["environment"] == {"EXPLICIT_FIXTURE": "1", "DOCKER_BUILDKIT": "1"}
    def failed(*_args, **_options):
        raise custody.ProcessCustodyError("explicit fixture physical hold")
    monkeypatch.setattr(custody, "run_windows_build", failed)
    with pytest.raises(builder.ImageBuildError, match="physical hold"):
        builder.run_build(["docker", "build", "-"], tmp_path / "context", tmp_path / "log", timeout=60)


@pytest.mark.skipif(os.name != "nt", reason="actual Windows retained-handle and Job Object execution required")
def test_actual_windows_child_grandchild_success_timeout_and_unrelated_sibling(tmp_path):
    proof = custody.prove_windows_custody(tmp_path / "physical-windows-proof")
    assert set(proof["cases"]) == {"success", "timeout"}
    for observation in proof["cases"].values():
        assert observation["active_job_processes"] == 0
        assert observation["retained_child_handles_exited"] is True
        assert observation["outside_job_sibling_alive"] is True
    assert proof["docker_daemon_build_work_observed"] is False
    assert proof["installation_qualified"] is False


def test_retained_proof_handles_wait_for_non_immediate_signals_under_one_deadline(monkeypatch):
    now = [0.0]
    calls = []
    signalled_at = {10001: 0.125, 20002: 0.25}
    def wait(handle, milliseconds):
        calls.append((handle, milliseconds))
        allowed = milliseconds / 1000
        delay = max(0, signalled_at[handle] - now[0])
        now[0] += min(delay, allowed)
        return 0 if delay <= allowed else 258
    kernel = custody._WindowsJobAPI.__new__(custody._WindowsJobAPI)
    kernel.api = SimpleNamespace(WaitForSingleObject=wait)
    monkeypatch.setattr(custody.time, "monotonic", lambda: now[0])
    custody._wait_retained_proof_handles(kernel, [10001, 20002])
    assert now[0] == 0.25
    assert calls == [(10001, 5000), (20002, 4875)]


def test_retained_proof_handle_wait_holds_at_joint_deadline_without_new_process_authority(monkeypatch):
    now = [0.0]
    calls = []
    signalled_at = {10001: 4.5, 20002: 8.0}
    def wait(handle, milliseconds):
        calls.append((handle, milliseconds))
        allowed = milliseconds / 1000
        delay = max(0, signalled_at[handle] - now[0])
        now[0] += min(delay, allowed)
        return 0 if delay <= allowed else 258
    kernel = custody._WindowsJobAPI.__new__(custody._WindowsJobAPI)
    # No PID lookup, termination or active-job function is available here.
    kernel.api = SimpleNamespace(WaitForSingleObject=wait)
    monkeypatch.setattr(custody.time, "monotonic", lambda: now[0])
    with pytest.raises(custody.ProcessCustodyError, match="bounded deadline"):
        custody._wait_retained_proof_handles(kernel, [10001, 20002])
    assert now[0] == 5
    assert calls == [(10001, 5000), (20002, 500)]
