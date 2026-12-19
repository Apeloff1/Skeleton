"""Private Windows process-tree custody for the known public image builder.

This is operator tooling. No consumer imports it, no PID search grants custody,
and no process can start Docker before its retained wrapper handle belongs to
one private kill-on-close Windows Job Object. POSIX builds keep their existing
runner. The optional proof command launches only bounded Python test children.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time


class ProcessCustodyError(RuntimeError):
    """The exact known build tree was not admitted or physically drained."""
    def __init__(self, message, *, reason=None):
        super().__init__(message)
        self.reason = reason


DWORD = ctypes.c_uint32
BOOL = ctypes.c_int32
HANDLE = ctypes.c_void_p
SIZE_T = ctypes.c_size_t


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("length", DWORD), ("descriptor", ctypes.c_void_p), ("inherit", BOOL)]


class _BasicLimits(ctypes.Structure):
    _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", DWORD),
                ("minimum_working_set", SIZE_T), ("maximum_working_set", SIZE_T),
                ("active_process_limit", DWORD), ("affinity", SIZE_T),
                ("priority_class", DWORD), ("scheduling_class", DWORD)]


class _IOCounters(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint64) for name in (
        "read_operations", "write_operations", "other_operations", "read_bytes", "write_bytes", "other_bytes")]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("basic", _BasicLimits), ("io", _IOCounters), ("process_memory", SIZE_T),
                ("job_memory", SIZE_T), ("peak_process_memory", SIZE_T), ("peak_job_memory", SIZE_T)]


class _Accounting(ctypes.Structure):
    _fields_ = [("user_time", ctypes.c_int64), ("kernel_time", ctypes.c_int64),
                ("period_user_time", ctypes.c_int64), ("period_kernel_time", ctypes.c_int64),
                ("page_faults", DWORD), ("total_processes", DWORD), ("active_processes", DWORD),
                ("terminated_processes", DWORD)]


class _WindowsJobAPI:
    def __init__(self):
        if os.name != "nt":
            raise ProcessCustodyError("Windows Job Objects require native Windows execution")
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        signatures = {
            "CreateJobObjectW": ([ctypes.c_void_p, ctypes.c_wchar_p], HANDLE),
            "SetInformationJobObject": ([HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD], BOOL),
            "QueryInformationJobObject": ([HANDLE, ctypes.c_int, ctypes.c_void_p, DWORD, ctypes.c_void_p], BOOL),
            "AssignProcessToJobObject": ([HANDLE, HANDLE], BOOL),
            "IsProcessInJob": ([HANDLE, HANDLE, ctypes.POINTER(BOOL)], BOOL),
            "TerminateJobObject": ([HANDLE, ctypes.c_uint], BOOL),
            "CreateEventW": ([ctypes.POINTER(_SecurityAttributes), BOOL, BOOL, ctypes.c_wchar_p], HANDLE),
            "SetEvent": ([HANDLE], BOOL), "CloseHandle": ([HANDLE], BOOL),
            "OpenProcess": ([DWORD, BOOL, DWORD], HANDLE),
            "WaitForSingleObject": ([HANDLE, DWORD], DWORD),
        }
        for name, (arguments, result) in signatures.items():
            function = getattr(self.api, name)
            function.argtypes, function.restype = arguments, result

    def create_job(self):
        job = self.api.CreateJobObjectW(None, None)
        if not job:
            raise ProcessCustodyError("private Windows build job could not be created")
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.api.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self.api.CloseHandle(job)
            raise ProcessCustodyError("Windows build job kill-on-close could not be established")
        return job

    def create_event(self):
        attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), None, True)
        event = self.api.CreateEventW(ctypes.byref(attributes), True, False, None)
        if not event:
            raise ProcessCustodyError("private Windows build start gate could not be created")
        return event

    def assign(self, job, process):
        if not self.api.AssignProcessToJobObject(job, process):
            raise ProcessCustodyError("Windows build job assignment failed; Docker was not admitted")

    def contains(self, job, process):
        result = BOOL()
        if not self.api.IsProcessInJob(process, job, ctypes.byref(result)):
            raise ProcessCustodyError("Windows build job membership observation failed")
        return bool(result.value)

    def signal(self, event):
        if not self.api.SetEvent(event):
            raise ProcessCustodyError("Windows build start gate could not be released")

    def active(self, job):
        result = _Accounting()
        if not self.api.QueryInformationJobObject(job, 1, ctypes.byref(result), ctypes.sizeof(result), None):
            raise ProcessCustodyError("Windows build active process observation failed")
        return int(result.active_processes)

    def terminate(self, job):
        if not self.api.TerminateJobObject(job, 125):
            raise ProcessCustodyError("Windows build job retirement failed")

    def close(self, handle):
        if not self.api.CloseHandle(handle):
            raise ProcessCustodyError("Windows build custody handle could not be closed")

    def open_process(self, pid):
        # Used only by the physical proof: membership is checked immediately
        # before retaining the handle. This never supplies kill authority.
        handle = self.api.OpenProcess(0x00100000 | 0x1000, False, pid)
        if not handle:
            raise ProcessCustodyError("proof child handle could not be retained")
        return handle

    def exited(self, handle, *, timeout_ms=0):
        if type(timeout_ms) is not int or not 0 <= timeout_ms <= 5000:
            raise ProcessCustodyError("bounded retained proof handle wait required")
        result = self.api.WaitForSingleObject(handle, timeout_ms)
        if result not in {0, 258}:
            raise ProcessCustodyError("proof child physical exit could not be observed")
        return result == 0


def _wait_retained_proof_handles(kernel, handles, *, timeout=5):
    """Wait under one deadline on the already verified retained handles only."""
    if type(timeout) not in (int, float) or not 0 < timeout <= 5:
        raise ProcessCustodyError("bounded retained proof handle deadline required")
    deadline = time.monotonic() + timeout
    for handle in handles:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not kernel.exited(handle, timeout_ms=min(5000, int(remaining * 1000))):
            raise ProcessCustodyError("retained proof child handles have not physically exited before bounded deadline")


# The gate has a hard wait bound even if the parent dies before assigning the
# wrapper. stdin remains untouched: the exact archive handle goes to Docker.
_GATED_WRAPPER = r'''
import ctypes,json,subprocess,sys
try:
    api=ctypes.WinDLL("kernel32",use_last_error=True)
    api.WaitForSingleObject.argtypes=[ctypes.c_void_p,ctypes.c_uint32]
    api.WaitForSingleObject.restype=ctypes.c_uint32
    api.CloseHandle.argtypes=[ctypes.c_void_p]
    api.CloseHandle.restype=ctypes.c_int
    event=int(sys.argv[1])
    result=api.WaitForSingleObject(event,30000)
    api.CloseHandle(event)
    if result!=0:sys.exit(125)
    command=json.loads(sys.argv[2])
    code=subprocess.call(command,stdin=sys.stdin.buffer)
    sys.exit(code)
except Exception:
    print("Known Windows build wrapper failed; inspect private operator custody.",file=sys.stderr)
    sys.exit(125)
'''


def _spawn_wrapper(command, event, *, stdin, stdout, environment):
    startup = subprocess.STARTUPINFO()
    startup.lpAttributeList = {"handle_list": [event]}
    return subprocess.Popen([sys.executable, "-I", "-S", "-c", _GATED_WRAPPER, str(event),
        json.dumps(command, ensure_ascii=True, separators=(",", ":"))], stdin=stdin, stdout=stdout,
        stderr=subprocess.STDOUT, env=environment, close_fds=True, startupinfo=startup,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)


class WindowsBuildProcess:
    """A retained wrapper plus its private inherited Windows process job."""
    def __init__(self, command, *, stdin, stdout, environment, _kernel=None, _spawn=None):
        if (type(command) is not list or not 1 <= len(command) <= 64
                or any(type(item) is not str or not item or "\0" in item for item in command)
                or sum(len(item) for item in command) > 16000):
            raise ProcessCustodyError("bounded exact public build command required")
        self.kernel = _WindowsJobAPI() if _kernel is None else _kernel
        self.job = self.event = self.process = None
        self.membership_verified = False
        self.drained = False
        try:
            self.job = self.kernel.create_job()
            self.event = self.kernel.create_event()
            spawn = _spawn_wrapper if _spawn is None else _spawn
            self.process = spawn(command, self.event, stdin=stdin, stdout=stdout, environment=environment)
            # _handle is Popen's retained Windows process handle, not a PID.
            self.kernel.assign(self.job, int(self.process._handle))
            if not self.kernel.contains(self.job, int(self.process._handle)):
                raise ProcessCustodyError("Windows build wrapper membership was not observed")
            self.membership_verified = True
            self.kernel.signal(self.event)
            self.kernel.close(self.event)
            self.event = None
        except BaseException:
            self.close(cancel=True)
            raise

    def close(self, *, cancel, timeout=15):
        """Keep exact handles until zero active job processes and wrapper exit."""
        if self.drained:
            return
        if type(timeout) not in (int, float) or not 0 < timeout <= 30:
            raise ProcessCustodyError("bounded Windows build drain deadline required")
        deadline = time.monotonic() + timeout
        if self.job is not None:
            if cancel:
                self.kernel.terminate(self.job)
            while self.kernel.active(self.job):
                if time.monotonic() >= deadline:
                    if not cancel:
                        # A nominally successful CLI with lingering descendants
                        # is a failed build. Retire that exact job before hold.
                        self.close(cancel=True, timeout=timeout)
                        raise ProcessCustodyError("Windows build left active descendants; exact job retired, inspect daemon build history before retry")
                    # The live job handle remains retained; no success receipt
                    # or unverified custody release can follow this hold.
                    raise ProcessCustodyError("Windows build process tree has not physically drained")
                time.sleep(0.05)
        if self.process is not None:
            if self.process.poll() is None:
                # Before successful membership admission the wrapper is gated
                # and cannot have started Docker. Retire this retained handle.
                if not self.membership_verified:
                    self.process.terminate()
                try:
                    self.process.wait(timeout=max(0.01, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    raise ProcessCustodyError("retained Windows build wrapper has not physically exited") from None
        if self.event is not None:
            self.kernel.close(self.event)
            self.event = None
        if self.job is not None:
            self.kernel.close(self.job)
            self.job = None
        self.drained = True

    def observation(self):
        if not self.membership_verified or not self.drained:
            raise ProcessCustodyError("Windows build process proof is incomplete")
        return {"schema": "skeleton.guarded-build-process-custody.v1", "platform": "windows",
            "gate_assignment_and_membership_observed": True, "active_job_processes": 0,
            "process_tree_drained": True}


def _monitor(tree, output, *, timeout, maximum=16 * 1024**2):
    if type(timeout) not in (int, float) or not 0 < timeout <= 7200:
        raise ProcessCustodyError("bounded Windows build deadline required")
    deadline = time.monotonic() + timeout
    completed = False
    try:
        while tree.process.poll() is None:
            if time.monotonic() >= deadline:
                raise ProcessCustodyError("role build exceeded its deadline; inspect daemon build history before retry", reason="deadline")
            if os.fstat(output.fileno()).st_size > maximum:
                raise ProcessCustodyError("role build exceeded its log bound; inspect daemon build history before retry", reason="log-bound")
            time.sleep(0.1)
        if tree.process.returncode or os.fstat(output.fileno()).st_size > maximum:
            raise ProcessCustodyError("role image build failed; inspect private log and daemon build history before retry", reason="exit-code")
        completed = True
    finally:
        # A successful CLI must also prove that every inherited descendant has
        # exited; a failed/cancelled CLI retires the entire exact private job.
        tree.close(cancel=not completed)
    return tree.observation()


def run_windows_build(command, context, log, *, timeout, environment):
    with Path(context).open("rb") as source, Path(log).open("xb") as output:
        tree = WindowsBuildProcess(command, stdin=source, stdout=output, environment=environment)
        return _monitor(tree, output, timeout=timeout)


def _proof_child(kind, marker):
    """Fixed bounded child/grandchild fixture; no arbitrary command input."""
    if kind not in {"child", "grandchild"}:
        raise ProcessCustodyError("known process proof child required")
    child = None
    if kind == "child":
        child = subprocess.Popen([sys.executable, "-I", "-S", str(Path(__file__).resolve()),
            "--proof-child", "grandchild", str(marker)], stdin=subprocess.DEVNULL)
    print(json.dumps({"kind": kind, "pid": os.getpid()}), flush=True)
    deadline = time.monotonic() + 60
    while not marker.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not marker.exists():
        return 125
    if child is not None:
        return child.wait(timeout=10)
    return 0


def prove_windows_custody(directory):
    """Actual Windows handle/job proof; no Docker or installation certificate."""
    if os.name != "nt":
        raise ProcessCustodyError("physical Windows process proof requires native Windows")
    directory = Path(directory).absolute()
    if directory.exists() or not directory.parent.is_dir() or directory.parent.resolve() != directory.parent:
        raise ProcessCustodyError("new proof directory under an existing nonsymlink parent required")
    directory.mkdir(mode=0o700)
    result = {"schema": "skeleton.guarded-windows-build-process-proof.v1", "cases": {},
        "docker_daemon_build_work_observed": False, "installation_qualified": False}
    sibling = subprocess.Popen([sys.executable, "-I", "-S", "-c", "import time; time.sleep(60)"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for mode in ("success", "timeout"):
            handles = []
            tree = None
            marker = directory / (mode + ".release")
            log = directory / (mode + ".log")
            with log.open("xb") as output:
                try:
                    tree = WindowsBuildProcess([sys.executable, "-I", "-S", str(Path(__file__).resolve()),
                        "--proof-child", "child", str(marker)], stdin=subprocess.DEVNULL,
                        stdout=output, environment=dict(os.environ))
                    observed = {}
                    deadline = time.monotonic() + 15
                    while len(observed) != 2 and time.monotonic() < deadline:
                        raw = log.read_bytes()
                        if len(raw) > 16384:
                            raise ProcessCustodyError("process proof output exceeds bound")
                        for line in raw.split(b"\n")[:-1]:
                            value = json.loads(line)
                            if set(value) != {"kind", "pid"} or value["kind"] not in {"child", "grandchild"} or type(value["pid"]) is not int:
                                raise ProcessCustodyError("closed process proof handshake required")
                            if value["kind"] not in observed:
                                handle = tree.kernel.open_process(value["pid"])
                                handles.append(handle)
                                if not tree.kernel.contains(tree.job, handle) or tree.kernel.exited(handle):
                                    raise ProcessCustodyError("live proof child membership was not observed")
                                observed[value["kind"]] = value["pid"]
                        if len(observed) != 2:
                            time.sleep(0.05)
                    if len(observed) != 2:
                        raise ProcessCustodyError("both physical process proof children were not observed")
                    if mode == "success":
                        marker.write_bytes(b"known proof release\n")
                        observation = _monitor(tree, output, timeout=10)
                    else:
                        try:
                            _monitor(tree, output, timeout=1)
                        except ProcessCustodyError as failure:
                            if failure.reason != "deadline":
                                raise
                            observation = tree.observation()
                        else:
                            raise ProcessCustodyError("timeout proof unexpectedly returned success")
                    _wait_retained_proof_handles(tree.kernel, handles)
                    if sibling.poll() is not None:
                        raise ProcessCustodyError("outside-job sibling did not survive process proof")
                    result["cases"][mode] = {**observation, "child_and_grandchild_membership_observed": True,
                        "retained_child_handles_exited": True, "outside_job_sibling_alive": True,
                        "pids": observed}
                finally:
                    if tree is not None:
                        tree.close(cancel=True)
                        for handle in handles:
                            tree.kernel.close(handle)
    finally:
        if sibling.poll() is None:
            sibling.terminate()
            sibling.wait(timeout=10)
    path = directory / "windows-build-process-proof.json"
    with path.open("x", encoding="utf-8") as output:
        json.dump(result, output, sort_keys=True, indent=2)
        output.write("\n")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proof-directory", type=Path, help="new directory for actual bounded Windows child/grandchild proof")
    parser.add_argument("--proof-child", nargs=2, metavar=("KIND", "MARKER"), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.proof_child:
            return _proof_child(args.proof_child[0], Path(args.proof_child[1]))
        if args.proof_directory is None:
            parser.error("--proof-directory is required")
        print(json.dumps(prove_windows_custody(args.proof_directory), sort_keys=True, indent=2))
        return 0
    except (ProcessCustodyError, OSError, ValueError, subprocess.SubprocessError):
        print("Windows build process proof held; retain private observations and inspect exact owned process custody.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
