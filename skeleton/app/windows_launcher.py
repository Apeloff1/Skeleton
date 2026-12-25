"""Windows GUI launcher for the installed Skeleton application.

The launcher is packaged with PyInstaller and therefore does not require a
system Python installation. Docker Desktop / Compose remains the external
runtime boundary for the assembled application services.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
from urllib.parse import urlsplit
import webbrowser

from skeleton.app.assembly import (
    COMPOSE_STOP_SECONDS, _runtime_env, _windows_folder, checks_ok, compose_command, load_manifest,
    preflight, public_service_urls, runtime_directory,
)
from skeleton.app.health import probe_application, probe_local_setup, probes_ok
from skeleton.app.installer import InstallReceipt, install_application
from skeleton.app.preloader import PreloadReport, inspect_host
from skeleton.app.setup_runtime import local_model_directory


APP_URL = "http://localhost:3000"
DOCKER_DESKTOP_URL = "https://www.docker.com/products/docker-desktop/"


def installation_root() -> Path:
    """Resolve the public application payload, including read-only installs."""

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


_PRIVATE_PROFILE = r"""
$ErrorActionPreference = 'Stop'
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'Run as a standard user' }
$sid = $identity.User
$path = $env:SKELETON_DESKTOP_PROFILE
if (-not [IO.Directory]::Exists($path)) {
  $acl = New-Object Security.AccessControl.DirectorySecurity
  $acl.SetOwner($sid)
  $acl.SetAccessRuleProtection($true, $false)
  $rule = New-Object Security.AccessControl.FileSystemAccessRule($sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
  $acl.AddAccessRule($rule)
  [void][IO.Directory]::CreateDirectory($path, $acl)
}
foreach ($file in @('', '.env', '.skeleton-setup.lock')) {
  $item = [IO.Path]::Combine($path, $file)
  if ($file -and -not [IO.File]::Exists($item)) { continue }
  if ([IO.File]::GetAttributes($item) -band [IO.FileAttributes]::ReparsePoint) { throw 'Linked profile' }
  $acl = if ($file) { [IO.File]::GetAccessControl($item) } else { [IO.Directory]::GetAccessControl($item) }
  if (-not $file -and -not $acl.AreAccessRulesProtected) { throw 'Inherited directory permissions' }
  if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $sid.Value) { throw 'Unexpected owner' }
  $rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
  if ($rules.Count -ne 1 -or $rules[0].IdentityReference.Value -ne $sid.Value -or
      $rules[0].AccessControlType -ne 'Allow' -or $rules[0].FileSystemRights -ne 'FullControl') { throw 'Profile ACL mismatch' }
  if (-not $file -and [int]$rules[0].InheritanceFlags -ne 3) { throw 'Missing private inheritance' }
}
[Console]::Out.Write('private-current-user')
"""


def _prepare_machine_profile(root: Path) -> None:
    """Create state with a protected DACL at creation, never widen an existing ACL."""
    state = runtime_directory(root)
    if state == root:
        return
    if state.resolve() != state or (root / ".env").exists():
        raise OSError("Untrusted shared configuration or linked user profile")
    # Windows PowerShell 5.1 ships with the supported desktop versions. Do
    # not search PATH or execute a file from the writable user directory.
    executable = _windows_folder(0x25) / "WindowsPowerShell/v1.0/powershell.exe"
    encoded = base64.b64encode(_PRIVATE_PROFILE.encode("utf-16-le")).decode("ascii")
    result = _hidden_runner(
        [str(executable), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        cwd=root, capture_output=True, timeout=30,
        env={**os.environ, "SKELETON_DESKTOP_PROFILE": str(state)},
    )
    if result.returncode or result.stdout != b"private-current-user" or not state.is_dir() or state.resolve() != state:
        raise OSError("Per-user Windows profile could not be verified")


def _machine_compose(command, root: Path, state: Path, env):
    """Scope the installed Compose model without writing overrides in Program Files."""
    if not (state / ".env").is_file() or state.resolve() != state:
        raise OSError("Private user configuration unavailable")
    # Compose project names separate named volumes, but this application's
    # explicit container names must also be isolated between Windows users.
    identity = sha256(os.path.normcase(str(state)).encode()).hexdigest()[:24]
    project = "skeleton-desktop-" + identity
    overlay = {"services": {
        service: {"container_name": project + "-" + service}
        for service in load_manifest().service_names
    }}
    child = {key: value for key, value in (os.environ if env is None else env).items()
             if not key.upper().startswith("COMPOSE_")}
    try:
        model = local_model_directory(root, _runtime_env(root, child))
    except (ValueError, RuntimeError) as error:
        raise OSError("Private model configuration unavailable") from error
    child["SKELETON_LOCAL_MODEL_DIR"] = str(model)
    child["COMPOSE_REMOVE_ORPHANS"] = "0"
    scoped = [*command[:2], "--project-name", project, "--env-file", str(state / ".env"),
              *command[2:4], "-f", "-", *command[4:]]
    return scoped, child, json.dumps(overlay)


def _hidden_runner(
    command,
    *,
    cwd=None,
    check: bool = False,
    capture_output: bool = False,
    text: bool = False,
    timeout: float | None = None,
    env=None,
    stdout=None,
    stderr=None,
):
    """Run an argument-vector child process without a Windows console flash."""

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    overlay = None
    if cwd is not None and list(command[:3]) == ["docker", "compose", "-f"]:
        root = Path(cwd)
        state = runtime_directory(root)
        if state != root:
            command, env, overlay = _machine_compose(command, root, state, env)
    return subprocess.run(
        command,
        cwd=cwd,
        check=check,
        capture_output=capture_output,
        text=text,
        timeout=timeout,
        env=env,
        input=overlay if text or overlay is None else overlay.encode(),
        stdout=stdout,
        stderr=stderr,
        shell=False,
        creationflags=creationflags,
    )


def _format_preload(report: PreloadReport) -> str:
    lines = [
        f"Host: {report.platform}",
        f"Application files: {report.root}",
        "",
    ]
    for check in report.checks:
        state = "PASS" if check.ok else ("WARN" if not check.required else "FAIL")
        suffix = " (optional)" if not check.required else ""
        lines.append(f"[{state}] {check.code}{suffix}: {check.detail}")
        if not check.ok and check.remediation:
            lines.append(f"       {check.remediation}")
    lines.append("")
    lines.append("System is ready." if report.ready else "System needs attention before startup.")
    return "\n".join(lines)


def _format_receipt(receipt: InstallReceipt) -> str:
    lines = []
    for phase in receipt.phases:
        state = "PASS" if phase.ok else ("WARN" if not phase.required else "FAIL")
        suffix = " (optional)" if not phase.required else ""
        lines.append(f"[{state}] {phase.name}{suffix}: {phase.detail}")
    lines.append("")
    lines.append("Runtime is ready." if receipt.ok else "Setup stopped at a failed phase.")
    return "\n".join(lines)


def _action_succeeded(result: object) -> bool:
    """Do not report GUI success when an operation returns a failure receipt."""
    if isinstance(result, InstallReceipt):
        return result.ok
    if isinstance(result, PreloadReport):
        return result.ready
    if isinstance(result, tuple) and result and isinstance(result[0], bool):
        return result[0]
    return True


def check_host(root: Path | None = None) -> PreloadReport:
    return inspect_host(
        root or installation_root(),
        runner=_hidden_runner,
        require_python=False,
        require_pip=False,
    )


def repair_runtime(root: Path | None = None) -> InstallReceipt:
    return install_application(
        root or installation_root(),
        install_python=False,
        bundled_runtime=True,
        start=False,
        runner=_hidden_runner,
    )


def start_runtime(
    root: Path | None = None,
    *,
    production: bool = True,
    full: bool = False,
) -> InstallReceipt:
    return install_application(
        root or installation_root(),
        install_python=False,
        bundled_runtime=True,
        start=True,
        production=production,
        full=full,
        runner=_hidden_runner,
    )


def stop_runtime(root: Path | None = None) -> tuple[bool, str]:
    root = (root or installation_root()).resolve()
    try:
        manifest = load_manifest()
        completed = _hidden_runner(
            list(compose_command("down", manifest=manifest)),
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
            # Compose stops dependants before dependencies. A single global
            # timeout shorter than one service's grace could orphan the CLI.
            timeout=COMPOSE_STOP_SECONDS * len(manifest.services) + 30,
            env={**os.environ, "COMPOSE_REMOVE_ORPHANS": "0"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Unable to stop services: {type(exc).__name__}; check Docker Desktop"
    if completed.returncode == 0:
        return True, "Skeleton services stopped."
    # Docker may echo environment values in diagnostics. Do not surface
    # unredacted child stderr/stdout in the installed GUI or CLI.
    return False, f"Stop command failed with exit {completed.returncode}"


def runtime_status(root: Path | None = None) -> tuple[bool, str]:
    root = (root or installation_root()).resolve()
    try:
        manifest = load_manifest()
        urls = public_service_urls(root, manifest=manifest)
        results = probe_application(
            manifest=manifest, timeout=2.0, public_url_overrides=urls,
        )
    except Exception as exc:
        return False, f"Runtime probe failed: {type(exc).__name__}; check local port configuration"
    if not results:
        return False, "No public health probes are configured."
    lines = []
    for result in results:
        state = "ONLINE" if result.ok else "OFFLINE"
        status = result.status if result.status is not None else "-"
        lines.append(f"[{state}] {result.service}: HTTP {status} — {result.detail}")
    return probes_ok(results), "\n".join(lines)


def open_running_application(root: Path | None = None) -> tuple[bool, str]:
    """Open the local setup UI without granting backend or guarded-AI readiness.

    First-install diagnostics must remain reachable while a protected service
    fails closed. Only the frontend's own nonredirecting health probe can admit
    browser launch; runtime_status remains the separate whole-app diagnostic.
    """
    try:
        root = (root or installation_root()).resolve()
        manifest = load_manifest()
        frontend = manifest.service("frontend")
        app_url = public_service_urls(root, manifest=manifest).get(
            "frontend", frontend.public_url
        )
        parsed = urlsplit(app_url)
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.port is None
            or not 1 <= parsed.port <= 65535
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            return False, "Setup UI address must be a local HTTP endpoint"
        if runtime_directory(root) != root:
            # Another logged-in Windows user can own the configured port.
            current = _hidden_runner(
                [*compose_command("ps", manifest=manifest), "--status", "running",
                 "--format", "json", "frontend"],
                cwd=root, capture_output=True, text=True, timeout=20,
            )
            if current.returncode or not current.stdout.strip():
                return False, "Start Skeleton for this Windows account before opening the app."
            record = json.loads(current.stdout)
            if isinstance(record, list) and len(record) == 1:
                record = record[0]
            if (not isinstance(record, dict) or record.get("Service") != "frontend"
                    or record.get("State") != "running"
                    or not any(isinstance(item, dict) and item.get("URL") == "127.0.0.1"
                               and item.get("PublishedPort") == parsed.port and item.get("Protocol") == "tcp"
                               for item in (record.get("Publishers") or []))):
                return False, "This Windows account is not serving the configured frontend port."
        # Probe the actual exported setup route, not just a generic SPA root
        # that could return 200 while the first-run page is unavailable.
        frontend_probe = probe_local_setup(
            replace(frontend, public_url=app_url, health_path="/setup"),
            timeout=2.0,
        )
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        # Never echo operator environment values or failing URL to the GUI.
        return False, f"Setup UI probe failed: {type(exc).__name__}"

    if not frontend_probe.ok:
        status = frontend_probe.status if frontend_probe.status is not None else "-"
        return False, (
            f"Setup UI unavailable (HTTP {status}): {frontend_probe.detail}. "
            "Inspect frontend container logs."
        )
    try:
        opened = webbrowser.open(app_url.rstrip("/") + "/setup")
    except (OSError, ValueError, webbrowser.Error) as exc:
        return False, f"Setup UI is reachable; browser failed: {type(exc).__name__}"
    if not opened:
        return False, "Setup UI is reachable; no browser accepted the local URL"
    return True, (
        f"Setup UI opened at {app_url.rstrip('/')}/setup. "
        "Backend, storage and guarded AI readiness are NOT established. "
        "Use System Check and runtime diagnostics before attempting gameplay."
    )


class WindowsLauncher:
    """Small Windows setup/runtime control surface."""

    def __init__(self, root: Path) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.app_root = root.resolve()
        self.window = tk.Tk()
        self.window.title("Skeleton Setup & Runtime")
        self.window.geometry("820x610")
        self.window.minsize(720, 520)

        self.status = tk.StringVar(value="Checking system…")
        self._buttons: list[ttk.Button] = []
        self._browser_lock = threading.RLock()
        self._browser_server = None
        self._browser_app = None
        self._browser_worker = None
        self._browser_token_file: Path | None = None
        self._launcher_closed = False

        outer = ttk.Frame(self.window, padding=20)
        outer.pack(fill="both", expand=True)

        title = ttk.Label(outer, text="Skeleton", font=("Segoe UI", 22, "bold"))
        title.pack(anchor="w")
        subtitle = ttk.Label(
            outer,
            text="Windows setup, repair and application runtime",
            font=("Segoe UI", 10),
        )
        subtitle.pack(anchor="w", pady=(0, 16))

        status_frame = ttk.Frame(outer)
        status_frame.pack(fill="x", pady=(0, 12))
        ttk.Label(status_frame, textvariable=self.status, font=("Segoe UI", 10, "bold")).pack(
            side="left"
        )
        self.progress = ttk.Progressbar(status_frame, mode="indeterminate", length=170)
        self.progress.pack(side="right")

        buttons = ttk.Frame(outer)
        buttons.pack(fill="x", pady=(0, 14))
        self._add_button(buttons, "System Check", self.system_check)
        self._add_button(buttons, "Install / Repair", self.repair)
        self._add_button(buttons, "Start Skeleton", self.start)
        self._add_button(buttons, "Open App", self.open_app)
        self._add_button(buttons, "Local AI (offline)", self.local_ai)
        self._add_button(buttons, "Stop", self.stop)

        offline_buttons = ttk.Frame(outer)
        offline_buttons.pack(fill="x", pady=(0, 12))
        self._add_button(
            offline_buttons, "Launch Offline Browser AI", self.browser_ai
        )
        self._add_button(
            offline_buttons, "Stop Offline Browser", self.stop_browser_ai
        )
        self._add_button(
            offline_buttons, "Jeeves Training Modules", self.inspect_jeeves_modules
        )
        self._add_button(
            offline_buttons, "Cutscene Multi-Sim", self.run_cutscene_sim
        )
        self._add_button(
            offline_buttons, "Adaptive Simulation", self.run_adaptive_sim
        )
        self._add_button(
            offline_buttons, "Boomerang Sim Queue", self.run_boomerang_queue
        )

        helper = ttk.Frame(outer)
        helper.pack(fill="x", pady=(0, 10))
        ttk.Label(
            helper,
            text="Docker Desktop with Docker Compose is required to run the assembled services.",
            font=("Segoe UI", 9),
        ).pack(side="left")
        ttk.Button(helper, text="Get Docker Desktop", command=self.open_docker).pack(side="right")

        self.log = tk.Text(
            outer,
            wrap="word",
            height=24,
            font=("Consolas", 9),
            relief="solid",
            borderwidth=1,
        )
        self.log.pack(fill="both", expand=True)
        self.log.configure(state="disabled")

        footer = ttk.Label(
            outer,
            text=f"Installed at {self.app_root}",
            font=("Segoe UI", 8),
        )
        footer.pack(anchor="w", pady=(10, 0))

        self.window.after(200, self.system_check)

    def _add_button(self, parent, text: str, command) -> None:
        button = self.ttk.Button(parent, text=text, command=command)
        button.pack(side="left", padx=(0, 8))
        self._buttons.append(button)

    def _set_log(self, value: str) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.insert("1.0", value)
        self.log.configure(state="disabled")

    def _busy(self, value: bool, status: str = "") -> None:
        state = "disabled" if value else "normal"
        for button in self._buttons:
            button.configure(state=state)
        if value:
            self.progress.start(12)
        else:
            self.progress.stop()
        if status:
            self.status.set(status)

    def _run_worker(self, label: str, work, render) -> None:
        if any(str(button.cget("state")) == "disabled" for button in self._buttons):
            return
        self._busy(True, label)

        def worker() -> None:
            try:
                result = work()
                rendered = render(result)
                error = None if _action_succeeded(result) else RuntimeError("operation returned unsuccessful result")
            except Exception as exc:
                rendered = f"{type(exc).__name__}: operation failed; see local runtime diagnostics"
                error = exc

            def finish() -> None:
                self._set_log(rendered)
                self._busy(False, "Ready" if error is None else "Action failed")

            if not self._launcher_closed:
                try:
                    self.window.after(0, finish)
                except (RuntimeError, self.tk.TclError):
                    # The window can be destroyed while model admission or
                    # a long-running offline inference service is starting.
                    pass

        threading.Thread(target=worker, name="skeleton-windows-launcher", daemon=True).start()

    def system_check(self) -> None:
        self._run_worker(
            "Checking Windows host…",
            lambda: check_host(self.app_root),
            _format_preload,
        )

    def repair(self) -> None:
        self._run_worker(
            "Installing / repairing runtime…",
            lambda: repair_runtime(self.app_root),
            _format_receipt,
        )

    def start(self) -> None:
        self._run_worker(
            "Building and starting Skeleton…",
            lambda: start_runtime(self.app_root),
            _format_receipt,
        )

    def stop(self) -> None:
        self._run_worker(
            "Stopping services…",
            lambda: stop_runtime(self.app_root),
            lambda result: result[1],
        )

    def open_app(self) -> None:
        self._run_worker(
            "Checking application before opening…",
            lambda: open_running_application(self.app_root),
            lambda result: result[1],
        )

    def local_ai(self) -> None:
        """Run real native checkpoint inference inside the installed GUI.

        This path is deliberately independent of Docker and provider tokens.
        """
        from skeleton.app.local_ai import open_offline_ai

        self._local_ai_window = open_offline_ai(self.window)
        self.status.set("Local AI window opened")

    def inspect_jeeves_modules(self) -> None:
        """Display actual curriculum readiness without starting model training."""
        from skeleton.ai.training.jeeves_multidomain import validate_catalog

        def check() -> str:
            manifest = self.app_root / "machine" / "jeeves_training_modules.json"
            result = validate_catalog(manifest)
            return (
                f"Jeeves curriculum: {result['modules']} specializations across "
                "gaming, AI and coding.\n"
                "Four concurrent data evidence mirrors available for approved data.\n"
                "Two candidate optimizer processes require an attested production "
                "checkpoint and human-reviewed corpus.\n"
                "No model weights were trained or promoted by this check.\n"
                f"Catalog SHA256: {result['catalog_sha256']}"
            )

        self._run_worker("Inspecting Jeeves curriculum...", check, lambda value: value)

    def run_cutscene_sim(self) -> None:
        """Opt-in original cutscene rehearsal; never perform model training."""
        from tkinter import filedialog
        chosen = filedialog.askopenfilename(
            parent=self.window, title="Select rights-reviewed original cutscene",
            filetypes=[("Scene JSON", "*.json"), ("All files", "*.*")])
        if not chosen:
            return
        destination = filedialog.asksaveasfilename(
            parent=self.window, title="Save new cinematic simulation evidence",
            defaultextension=".json", filetypes=[("Evidence JSON", "*.json")])
        if not destination:
            return
        path = Path(destination)
        if path.exists() or path.is_symlink():
            self._set_log("A new evidence filename is required; existing output is not overwritten.")
            return

        def simulate() -> str:
            from skeleton.ai.training.jeeves_cinematic_simulation import (
                _read_json, _write_new, run_batch, variation_controls)
            source = _read_json(Path(chosen), 128 * 1024)
            adjustments = variation_controls(
                offsets=(-15, 0, 15), pan_rates=(75, 100, 125),
                item_mass_deltas=(0, 250), apparel_drag_deltas=(0, 15),
                limit=36)
            result = run_batch(source, variations=adjustments, workers=2)
            _write_new(path, result)
            return (
                f"Cutscene rehearsals: {result['simulations_executed']}\n"
                f"Camera/item/apparel observations: {result['forward_observations']}\n"
                f"Reverse audit observations: {result['reverse_observations']}\n"
                f"Unique trace sources: {result['unique_trace_digests']}\n"
                f"Audit failures: {result['reverse_audit_failures']}\n"
                "Training examples pending independent review; no weights changed.\n"
                f"Evidence: {path}"
            )

        self._run_worker("Simulating camera and cutscene variants...", simulate,
                         lambda value: value)

    def run_adaptive_sim(self) -> None:
        """Opt-in coverage-guided situation and edge-case stress rehearsal."""
        from tkinter import filedialog
        scene_file = filedialog.askopenfilename(
            parent=self.window, title="Select original, rights-reviewed scenario",
            filetypes=[("Scene JSON", "*.json"), ("All files", "*.*")])
        if not scene_file:
            return
        output_file = filedialog.asksaveasfilename(
            parent=self.window, title="Save new adaptive scenario evidence",
            defaultextension=".json", filetypes=[("Evidence JSON", "*.json")])
        if not output_file:
            return
        evidence = Path(output_file)
        if evidence.exists() or evidence.is_symlink():
            self._set_log("Adaptive evidence must use an unused filename.")
            return

        def simulate() -> str:
            from skeleton.ai.training.jeeves_adaptive_sim_training import run_campaign
            from skeleton.ai.training.jeeves_cinematic_simulation import _read_json, _write_new
            original = _read_json(Path(scene_file), 128*1024)
            result = run_campaign(original, budget=24, workers=2)
            _write_new(evidence, result)
            return (
                f"Source-bound rehearsals: {result['simulations_executed']}\n"
                f"Feedback-selected cases: {result['feedback_guided_runs']}\n"
                f"Coverage features: {result['coverage_feature_count']}\n"
                f"Recorded failure families: {len(result['risk_families_observed'])}\n"
                f"Forward observations: {result['forward_observations']}\n"
                f"Reverse observations: {result['reverse_observations']}\n"
                "Candidate training remains quarantined pending independent review.\n"
                f"Evidence file: {evidence}"
            )

        self._run_worker("Running adaptive environment and adversarial sims...",
                         simulate, lambda result: result)

    def run_boomerang_queue(self) -> None:
        """Explicitly queue an archived sim or execute one extra evidence pass."""
        from tkinter import filedialog, messagebox
        make_new = messagebox.askyesno(
            "Jeeves Boomerang Queue",
            "Create a queue from an earlier adaptive simulation?\n"
            "Choose No to run the next pass of an existing queue.",
            parent=self.window)
        if make_new:
            original = filedialog.askopenfilename(
                parent=self.window, title="Select rights-reviewed original scene",
                filetypes=[("JSON", "*.json")])
            if not original:
                return
            archive = filedialog.askopenfilename(
                parent=self.window, title="Select existing adaptive sim report",
                filetypes=[("JSON", "*.json")])
            if not archive:
                return
            queue_file = None
        else:
            queue_file = filedialog.askopenfilename(
                parent=self.window, title="Select previous boomerang queue generation",
                filetypes=[("JSON", "*.json")])
            if not queue_file:
                return
            original = archive = None
        target = filedialog.asksaveasfilename(
            parent=self.window, title="Save NEW boomerang queue generation",
            defaultextension=".json", filetypes=[("JSON", "*.json")])
        if not target:
            return
        destination = Path(target)
        if destination.exists() or destination.is_symlink():
            self._set_log("Boomerang queue output must not overwrite prior evidence.")
            return

        def execute() -> str:
            from skeleton.ai.training.jeeves_boomerang_queue import (
                create_queue, enable_reshuffle, advance_queue, verify_queue)
            from skeleton.ai.training.jeeves_cinematic_simulation import _read_json, _write_new
            if make_new:
                result = enable_reshuffle(create_queue(Path(original), Path(archive)))
            else:
                existing = _read_json(Path(queue_file), 16 * 1024 * 1024)
                result = advance_queue(existing, max_entries=1, probes=8,
                                       workers=2)
            summary = verify_queue(result, verify_sources=True)
            _write_new(destination, result)
            return (
                f"Archive sources: {summary['queued_sources']}\n"
                f"Pending second pass: {summary['pending_second_pass']}\n"
                f"Pending third pass: {summary['pending_third_pass']}\n"
                f"Scheduled randomized returns: {summary['scheduled_returns']}\n"
                f"Next return UTC epoch: {summary['next_return_epoch']}\n"
                f"Retired sources: {summary['complete_sources']}\n"
                f"Queue generation: {summary['generation']}\n"
                "Prior runs were reused; new probes are candidate evidence only.\n"
                f"Immutable queue: {destination}"
            )
        self._run_worker("Running Jeeves Boomerang queue...", execute, lambda x: x)

    def _start_browser_service(self, selected: Path, *, gguf: bool) -> str:
        """Start one authenticated loopback service owned by this launcher.

        Admission happens without Docker or any remote-model fallback. The
        file contains the only browser credential and is created mode 0600.
        """
        from skeleton.app.local_ai import (
            load_gguf_deployment, load_native_checkpoint,
            private_desktop_database,
        )
        from skeleton.app.offline_http import (
            LocalOnlyHTTPServer, OfflineHTTPApplication, create_token_file,
        )

        with self._browser_lock:
            if self._launcher_closed:
                raise RuntimeError("offline browser launcher has closed")
            existing = self._browser_server
            worker = self._browser_worker
            if existing is not None and worker is not None and worker.is_alive():
                url = "http://127.0.0.1:" + str(existing.server_port) + "/"
                return "Offline browser already running at " + url

        # An old server reference is not evidence that its serving thread
        # survived. Reclaim the bound port and ephemeral credential file
        # before starting a new local service.
        if existing is not None:
            self._stop_browser_service()

        backend = (
            load_gguf_deployment(selected) if gguf
            else load_native_checkpoint(selected)
        )
        db = private_desktop_database(backend.model_digest)
        token = secrets.token_urlsafe(48)
        app = OfflineHTTPApplication(backend, db, token=token)
        server = None
        credential_file = (
            db.parent / ("browser-" + secrets.token_hex(12) + ".secret")
        )
        try:
            with self._browser_lock:
                if self._launcher_closed:
                    raise RuntimeError("offline browser launcher closed during model admission")
            server = LocalOnlyHTTPServer(app, port=0)
            # Do not write a credential until the socket is definitely bound.
            create_token_file(credential_file, token=token)
            thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.1},
                name="skeleton-offline-browser-service",
                daemon=True,
            )
            with self._browser_lock:
                if self._launcher_closed:
                    raise RuntimeError("offline browser launcher closed before service start")
                thread.start()
                self._browser_server = server
                self._browser_app = app
                self._browser_worker = thread
                self._browser_token_file = credential_file
            url = "http://127.0.0.1:" + str(server.server_port) + "/"
            try:
                webbrowser.open(url)
            except (OSError, webbrowser.Error):
                # A missing default browser must not destroy a correctly
                # admitted local model service. The operator can open its
                # recorded localhost URL manually.
                pass
            return (
                "Offline AI browser: " + url + "\n"
                "Paste the local bearer token from this owner-only file:\n"
                + str(credential_file) + "\n"
                "The server stops when Skeleton closes. No hosted provider."
            )
        except BaseException:
            if server is not None:
                server.server_close()
            app.close()
            credential_file.unlink(missing_ok=True)
            raise

    def browser_ai(self) -> None:
        from tkinter import filedialog, messagebox

        with self._browser_lock:
            if self._browser_server is not None and self._browser_worker is not None and self._browser_worker.is_alive():
                url = "http://127.0.0.1:" + str(
                    self._browser_server.server_port
                ) + "/"
                try:
                    opened = webbrowser.open(url)
                except (OSError, webbrowser.Error):
                    opened = False
                self.status.set("Opened existing offline browser." if opened else "Offline browser running; open the loopback URL manually.")
                return
        gguf = messagebox.askyesno(
            "Choose local AI model",
            "Use an installed GGUF/llama.cpp deployment manifest?\n\n"
            "Yes: select GGUF manifest. No: select native checkpoint.",
            parent=self.window,
        )
        chosen = filedialog.askopenfilename(
            parent=self.window,
            title=("Select local GGUF deployment manifest"
                   if gguf else "Select local native model checkpoint"),
            filetypes=[("JSON model manifest", "*.json"), ("All files", "*.*")],
        )
        if not chosen:
            return
        path = Path(chosen)
        self._run_worker(
            "Admitting local model and starting offline browser…",
            lambda: self._start_browser_service(path, gguf=gguf),
            lambda text: text,
        )

    def _stop_browser_service(self) -> str:
        with self._browser_lock:
            server, app, thread, token_path = (
                self._browser_server, self._browser_app,
                self._browser_worker, self._browser_token_file,
            )
            self._browser_server = None
            self._browser_app = None
            self._browser_worker = None
            self._browser_token_file = None
        if server is None:
            return "Offline browser service is not running."
        try:
            # socketserver.shutdown() waits for serve_forever() to be running;
            # calling it on an already-dead thread can block indefinitely.
            if thread is not None and thread.is_alive():
                server.shutdown()
            server.server_close()
            if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=10)
        finally:
            if app is not None:
                app.close()
            if token_path is not None:
                token_path.unlink(missing_ok=True)
        return "Offline browser stopped. Ephemeral bearer-token file deleted."

    def stop_browser_ai(self) -> None:
        self._run_worker(
            "Stopping offline browser…",
            self._stop_browser_service,
            lambda outcome: outcome,
        )

    def open_docker(self) -> None:
        try:
            webbrowser.open(DOCKER_DESKTOP_URL)
        except (OSError, webbrowser.Error):
            self.status.set("Browser unavailable; open Docker Desktop's website manually.")

    def run(self) -> int:
        try:
            self.window.mainloop()
            return 0
        finally:
            with self._browser_lock:
                self._launcher_closed = True
            self._stop_browser_service()


def _headless(args: argparse.Namespace, root: Path) -> int:
    if args.local_ai_dataset_smoke:
        from skeleton.app.local_ai_dataset import smoke_offline_native_dataset
        try:
            return 0 if smoke_offline_native_dataset() else 1
        except Exception:
            return 1
    if args.local_ai_benchmark_smoke:
        from skeleton.app.local_ai_benchmark import smoke_offline_native_benchmark
        try:
            return 0 if smoke_offline_native_benchmark() else 1
        except Exception:
            return 1
    if args.local_ai_training_smoke:
        from skeleton.app.local_ai_training import smoke_offline_native_training
        try:
            return 0 if smoke_offline_native_training() else 1
        except Exception:
            return 1
    if args.local_http_smoke:
        from skeleton.app.offline_http import smoke_offline_http_inference
        try:
            return 0 if smoke_offline_http_inference() else 1
        except Exception:
            return 1
    if args.local_ai_smoke:
        from skeleton.app.local_ai import smoke_offline_native_inference

        try:
            return 0 if smoke_offline_native_inference() else 1
        except Exception:
            return 1
    if args.local_gguf_smoke is not None:
        from skeleton.app.local_ai import smoke_offline_gguf_deployment

        try:
            ready = smoke_offline_gguf_deployment(args.local_gguf_smoke)
            if not args.quiet:
                print("GGUF offline inference + restart: " +
                      ("PASS" if ready else "FAIL"))
            return 0 if ready else 1
        except Exception as exc:
            if not args.quiet:
                print("GGUF local acceptance failed: " + type(exc).__name__)
            return 1
    if args.verify_payload:
        # Docker-free verification of the real installed, frozen payload.
        # Check the same architecture manifest paths that runtime setup uses.
        checks = preflight(root, runtime=False, manifest=load_manifest())
        # Exercise the frozen import table and bundled data without launching
        # Compose, opening user state or invoking tools from the source tree.
        try:
            from skeleton.app.capability_index import load_capability
            from skeleton.forge.expedition_profiles import expedition
            load_capability("skeleton.audio.eras.caps", 5120)
            load_capability("skeleton.cue.gb46.caps", 2560)
            plan = expedition({"spec_id": "installed-check", "genre": "platformer"}, {"difficulty": "normal"})
            if len(plan["profiles"]) != 10:
                raise ValueError("Incomplete policy families")
        except Exception as exc:
            if not args.quiet:
                print("Game library verification failed " + type(exc).__name__)
            return 1
        if not args.quiet:
            for check in checks:
                state = "PASS" if check.ok else ("WARN" if not check.required else "FAIL")
                print(f"[{state}] {check.code}: {check.message}")
        return 0 if checks_ok(checks) else 1
    if args.check:
        report = check_host(root)
        if not args.quiet:
            print(_format_preload(report))
        return 0 if report.ready else 1
    if args.repair:
        receipt = repair_runtime(root)
        if not args.quiet:
            print(_format_receipt(receipt))
        return 0 if receipt.ok else 1
    if args.start:
        receipt = start_runtime(root, production=not args.development, full=args.full)
        if not args.quiet:
            print(_format_receipt(receipt))
        return 0 if receipt.ok else 1
    if args.stop:
        ok, detail = stop_runtime(root)
        if not args.quiet:
            print(detail)
        return 0 if ok else 1
    if args.open:
        opened, detail = open_running_application(root)
        if not args.quiet:
            print(detail)
        return 0 if opened else 1
    return -1


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="Skeleton.exe")
    mode = result.add_mutually_exclusive_group()
    mode.add_argument("--verify-payload", action="store_true",
                      help="verify installed application source payload without Docker")
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--repair", action="store_true")
    mode.add_argument("--start", action="store_true")
    mode.add_argument("--stop", action="store_true")
    mode.add_argument("--open", action="store_true")
    mode.add_argument(
        "--studio-tool",
        choices=("modules", "adaptive", "boomerang"),
        help="open a studio tool in the visible launcher",
    )
    mode.add_argument("--local-ai", action="store_true", help="open Docker-free native AI conversation")
    mode.add_argument("--local-ai-smoke", action="store_true", help="verify bundled native CPU inference without Docker")
    mode.add_argument("--local-ai-dataset-smoke", action="store_true", help="check local dataset split contracts")
    mode.add_argument("--local-ai-benchmark-smoke", action="store_true", help="check offline benchmark receipts")
    mode.add_argument("--local-ai-training-smoke", action="store_true", help="check native CPU training")
    mode.add_argument("--local-http-smoke", action="store_true",
                      help="test installed loopback AI auth, generation, retries, and SQLite recovery")
    mode.add_argument("--local-gguf-smoke", metavar="MANIFEST", type=Path,
                      help="execute operator GGUF/llama.cpp model and verify offline durable resume")
    mode.add_argument("--local-http", action="store_true",
                      help="serve authenticated offline AI web UI on numeric loopback only")
    result.add_argument("--local-native-checkpoint", type=Path,
                        help="with --local-http: native model checkpoint")
    result.add_argument("--local-gguf-deployment", type=Path,
                        help="with --local-http: digest-pinned GGUF deployment manifest")
    result.add_argument("--local-token-file", type=Path,
                        help="with --local-http: new, private bearer-token file")
    result.add_argument("--local-port", type=int, default=0,
                        help="with --local-http: local TCP port (0 = ephemeral)")
    result.add_argument(
        "--development",
        action="store_true",
        help="start development image stages instead of the installed production topology",
    )
    result.add_argument("--full", action="store_true")
    result.add_argument("--quiet", action="store_true")
    return result


def main(argv: list[str] | None = None) -> int:
    from multiprocessing import freeze_support
    freeze_support()  # required for the two spawned optimizers in frozen Windows.
    arguments = list(sys.argv[1:] if argv is None else argv)
    root = installation_root()
    try:
        # Read-only package verification creates no elevated profile.
        if arguments not in (["--verify-payload"], ["--verify-payload", "--quiet"], ["--help"], ["-h"]):
            _prepare_machine_profile(root)
    except (OSError, subprocess.SubprocessError):
        if "--quiet" not in arguments:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, "Open Skeleton as your normal Windows user. Check permissions on the "
                "Skeleton Desktop folder in Local AppData if the problem continues.", "Skeleton", 0x10,
            )
        return 2
    if arguments and arguments[0] == "--training-modules":
        from skeleton.ai.training.jeeves_parallel_mirrors import main as training_main
        return training_main(arguments[1:])
    if arguments and arguments[0] == "--cinematic-sim":
        from skeleton.ai.training.jeeves_cinematic_simulation import main as cinema_main
        return cinema_main(arguments[1:])
    if arguments and arguments[0] == "--adaptive-sim":
        from skeleton.ai.training.jeeves_adaptive_sim_training import main as adaptive_main
        return adaptive_main(arguments[1:])
    if arguments and arguments[0] == "--boomerang-queue":
        from skeleton.ai.training.jeeves_boomerang_queue import main as boomerang_main
        return boomerang_main(arguments[1:])
    if "--offline-command" in arguments:
        # The frozen executable shares the canonical offline CLI. This path
        # is usable on a headless host and never initializes Tk or Compose.
        if arguments[0] != "--offline-command" or len(arguments) < 2:
            print("Use --offline-command followed by local-ai or serve-local-ai.")
            return 2
        if arguments[1] not in {"local-ai", "serve-local-ai"}:
            print("Unsupported offline command.")
            return 2
        from skeleton.app.cli import run_app_cli

        return run_app_cli(arguments[1:])
    args = parser().parse_args(arguments)
    if args.local_http:
        if (bool(args.local_native_checkpoint) ==
                bool(args.local_gguf_deployment) or args.local_token_file is None):
            print("Offline HTTP requires one local model and --local-token-file.")
            return 2
        from skeleton.app.offline_http import main as serve_local_http
        model_arg = (
            ["--native-checkpoint", str(args.local_native_checkpoint)]
            if args.local_native_checkpoint is not None else
            ["--gguf-deployment", str(args.local_gguf_deployment)]
        )
        return serve_local_http(
            model_arg + ["--token-file", str(args.local_token_file),
                         "--port", str(args.local_port)]
        )
    if (args.local_native_checkpoint is not None
            or args.local_gguf_deployment is not None
            or args.local_token_file is not None or args.local_port != 0):
        print("Offline HTTP model/token flags require --local-http.")
        return 2
    if args.local_ai:
        if os.name != "nt":
            print("Skeleton Windows launcher requires Windows.")
            return 2
        from skeleton.app.local_ai import run_offline_ai

        return run_offline_ai()
    headless = _headless(args, root)
    if headless >= 0:
        return headless
    if os.name != "nt":
        print("Skeleton Windows launcher requires Windows.")
        return 2
    launcher = WindowsLauncher(root)
    if args.studio_tool:
        action = {
            "modules": launcher.inspect_jeeves_modules,
            "adaptive": launcher.run_adaptive_sim,
            "boomerang": launcher.run_boomerang_queue,
        }[args.studio_tool]
        launcher.window.after(150, action)
    return launcher.run()


if __name__ == "__main__":
    raise SystemExit(main())
