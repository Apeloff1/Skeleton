from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from skeleton.app.installer import install_application
from skeleton.app.preloader import PreloadCheck, PreloadReport, inspect_host
from skeleton.app.setup_runtime import SetupResult


def test_bundled_preloader_does_not_probe_system_pip(monkeypatch, tmp_path):
    monkeypatch.setattr("skeleton.app.preloader.preflight", lambda *args, **kwargs: ())
    monkeypatch.setattr("skeleton.app.preloader.checks_ok", lambda checks: True)
    monkeypatch.setattr("skeleton.app.preloader.shutil.which", lambda name: None)
    monkeypatch.setattr(
        "skeleton.app.preloader.shutil.disk_usage",
        lambda path: type("Usage", (), {"free": 20 * 1024**3})(),
    )

    calls = []

    def runner(command, **kwargs):
        calls.append(tuple(command))
        return subprocess.CompletedProcess(command, 0, stdout="ok", stderr="")

    report = inspect_host(
        tmp_path,
        runner=runner,
        require_python=False,
        require_pip=False,
    )

    pip_check = next(check for check in report.checks if check.code == "host:pip")
    assert pip_check.ok is True
    assert pip_check.required is False
    assert "bundled application runtime" in pip_check.detail
    assert not any("-m" in call and "pip" in call for call in calls)


def test_bundled_installer_disables_external_python_requirements(monkeypatch, tmp_path):
    captured = {}

    def fake_preload(root, **kwargs):
        captured.update(kwargs)
        return PreloadReport(
            root=Path(root),
            platform="Windows AMD64",
            python="3.14",
            checks=(PreloadCheck("host:ready", True, "ready"),),
        )

    monkeypatch.setattr("skeleton.app.installer.inspect_host", fake_preload)
    monkeypatch.setattr(
        "skeleton.app.installer.ensure_runtime_environment",
        lambda root, rotate_secrets=False, **kwargs: SetupResult(
            env_path=Path(root) / ".env",
            created=False,
            changed=False,
            configured_keys=(),
            preserved_keys=(),
            warnings=(),
        ),
    )
    monkeypatch.setattr("skeleton.app.installer.preflight", lambda *args, **kwargs: ())
    monkeypatch.setattr("skeleton.app.installer.checks_ok", lambda checks: True)
    monkeypatch.setattr(
        "skeleton.app.installer.compose_command",
        lambda action, **kwargs: ("docker", "compose", "config"),
    )

    def runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout="valid", stderr="")

    receipt = install_application(
        tmp_path,
        install_python=False,
        bundled_runtime=True,
        runner=runner,
    )

    assert receipt.ok is True
    assert captured["require_python"] is False
    assert captured["require_pip"] is False
    python_phase = next(phase for phase in receipt.phases if phase.name == "python-install")
    assert python_phase.required is False
    assert "bundled runtime" in python_phase.detail


def test_inno_setup_defaults_to_per_user_and_allows_machine_install():
    source = Path("packaging/windows/SkeletonSetup.iss").read_text(encoding="utf-8")

    assert "DefaultDirName={autopf}\\Skeleton" in source
    assert "PrivilegesRequired=lowest" in source
    assert "ArchitecturesAllowed=x64compatible" in source
    assert "Uninstallable=yes" in source
    assert 'Filename: "{app}\\{#AppExeName}"' in source
    assert 'Parameters: "--stop --quiet"' in source
    # Uninstall retains database volumes: credentials must survive for reinstall.
    assert 'Type: files; Name: "{app}\\.env"' not in source
    assert "User-generated .env intentionally remains" in source
    assert "{autodesktop}\\Skeleton" in source
    assert "PrivilegesRequiredOverridesAllowed=commandline dialog" in source
    assert "UsePreviousPrivileges=no" in source
    assert "not IsAdminInstallMode" in source and "not IsAdmin" in source
    assert source.count("Check: CanRunUserApp") == 2
    assert "Target := ExpandConstant('{commonpf}\\Skeleton')" in source
    assert "CompareText(WizardDirValue, Target) <> 0" in source
    assert "DirExists(Target) or FileExists(Target)" in source
    assert "Permissions:" not in source


def test_windows_launcher_is_bundled_runtime_control_surface():
    source = Path("skeleton/app/windows_launcher.py").read_text(encoding="utf-8")

    assert "bundled_runtime=True" in source
    assert 'install_python=False' in source
    assert 'APP_URL = "http://localhost:3000"' in source
    assert "production: bool = True" in source
    assert 'compose_command("down"' in source
    assert "shell=True" not in source
    assert "shell=False" in source
    assert "CREATE_NO_WINDOW" in source


def test_windows_build_is_pinned_and_hashes_installer():
    source = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")

    assert '"pyinstaller==6.22.3"' in source
    assert r'Join-Path $PayloadDir "packaging\windows\native-constraints.txt"' in source
    assert '--requirement $NativeDependencies' in source
    assert '"pydantic[email]>=2.14.4,<3"' in source
    assert 'Join-Path $PayloadDir "packaging\\windows\\launcher_entry.py"' in source
    assert 'Join-Path $PayloadDir "packaging\\windows\\offline_cli_entry.py"' in source
    assert 'Join-Path $PayloadDir "packaging\\windows\\SkeletonSetup.iss"' in source
    assert '"--paths", $PayloadDir' in source
    assert "Push-Location -LiteralPath $PayloadDir" in source
    assert "Pop-Location" in source
    assert '$env:PYTHONPATH = $PayloadDir' in source
    assert '$env:PYTHONPATH = $PreviousPythonPath' in source
    assert '"machine/manifest.json"' in source
    assert "Installer version does not match archived SourceRef" in source
    assert "& subst $ShortDrive /D | Out-Null" in source
    assert '"--paths", $RepoRoot' not in source
    assert "$RuntimePaths = @(" in source
    assert '"backend"' in source
    assert '"frontend"' in source
    assert '"skeleton"' in source
    assert '"machine"' in source
    assert '":(exclude)backend/gameforge/jeeves/jeeves_mastermap_*.json"' in source
    assert "$MaxRuntimeRelativePathChars = 190" in source
    assert "$MaxRuntimeDefaultInstallChars = 240" in source
    assert "--install-root $DefaultInstallRoot" in source
    assert "[Text.Encoding]::UTF8.GetByteCount($portable)" in source
    assert "[Text.Encoding]::UTF8.GetByteCount($absolute)" in source
    assert "& python $ArchivePreflight --archive $ArchivePath" in source
    assert "$PathBudgetViolations" in source
    assert "& git @ArchiveArgs" in source
    assert 'git -C $RepoRoot show "$($SourceCommit):skeleton/app/manifest.json"' in source
    assert '$RuntimePaths = @($RuntimePaths | Select-Object -Unique)' in source
    assert 'Windows payload missing required assembly path' in source
    assert "Get-FileHash -Algorithm SHA256" in source
    assert "Skeleton-Setup-*-windows-x64.exe" in source
    assert "ISCC.exe" in source


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is required")
@pytest.mark.parametrize("version_args", [[], ["-Version", "1.2.3"]])
def test_invalid_installer_source_preserves_existing_outputs(tmp_path, version_args):
    """A bad revision must fail before cleaning build or release artifacts."""
    root = tmp_path / "source"
    script_dir = root / "scripts" / "windows"
    script_dir.mkdir(parents=True)
    shutil.copyfile("scripts/windows/build_installer.ps1", script_dir / "build_installer.ps1")
    build_marker = root / ".build" / "windows-installer" / "keep.txt"
    output_marker = root / "dist" / "windows" / "old-installer.exe"
    for marker in (build_marker, output_marker):
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("preserve", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    result = subprocess.run(
        ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script_dir / "build_installer.ps1"),
         "-SourceRef", "refs/heads/does-not-exist", *version_args],
        cwd=root, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode != 0
    assert "Unable to resolve SourceRef to a commit" in result.stderr
    assert build_marker.read_text(encoding="utf-8") == "preserve"
    assert output_marker.read_text(encoding="utf-8") == "preserve"


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is required")
@pytest.mark.parametrize("existing_suffix", ["", ".sha256"])
def test_installer_output_collision_preserves_existing_release(tmp_path, existing_suffix):
    root = tmp_path / "source"
    script_dir = root / "scripts" / "windows"
    script_dir.mkdir(parents=True)
    shutil.copyfile("scripts/windows/build_installer.ps1", script_dir / "build_installer.ps1")
    (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3"\n', encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "pyproject.toml"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Installer Test", "-c",
                    "user.email=installer@example.invalid", "commit", "-qm", "fixture"], check=True)
    output = root / "dist" / "windows" / f"Skeleton-Setup-1.2.3-windows-x64.exe{existing_suffix}"
    output.parent.mkdir(parents=True)
    output.write_text("preserve", encoding="utf-8")
    result = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script_dir / "build_installer.ps1")],
                            cwd=root, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "Installer output already exists" in result.stderr
    assert output.read_text(encoding="utf-8") == "preserve"
    assert not (root / ".build" / "windows-installer").exists()


@pytest.mark.skipif(shutil.which("pwsh") is None, reason="PowerShell 7 is required")
def test_installer_rejects_unsafe_source_version_before_cleanup(tmp_path):
    root = tmp_path / "source"
    script_dir = root / "scripts" / "windows"
    script_dir.mkdir(parents=True)
    shutil.copyfile("scripts/windows/build_installer.ps1", script_dir / "build_installer.ps1")
    (root / "pyproject.toml").write_text('[project]\nversion = "1.2.3/escape"\n', encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "pyproject.toml"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Installer Test", "-c",
                    "user.email=installer@example.invalid", "commit", "-qm", "fixture"], check=True)
    result = subprocess.run(["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(script_dir / "build_installer.ps1")],
                            cwd=root, capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert "filename-safe" in result.stderr
    assert not (root / ".build" / "windows-installer").exists()



def test_windows_runtime_payload_respects_portable_path_budget():
    # The installer payload is created by git archive, so validate exactly the
    # tracked files that can enter that archive. CI creates frontend/node_modules
    # before this test runs; walking the workspace would incorrectly treat those
    # transient dependencies as installer payload.
    completed = subprocess.run(
        [
            "git",
            "ls-files",
            "--",
            "backend",
            "frontend",
            "skeleton",
            "scripts",
            "packaging",
            "machine",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    tracked_paths = [line.strip().replace("\\", "/") for line in completed.stdout.splitlines()]
    # Assembly-required paths are archived even when outside the primary
    # runtime roots. The same portability budget applies to those files.
    import json

    required = json.loads(
        Path("skeleton/app/manifest.json").read_text(encoding="utf-8")
    )["required_paths"]
    tracked_paths.extend(required)
    tracked_paths.append("machine/manifest.json")
    violations: list[tuple[int, str]] = []

    for relative in tracked_paths:
        if not relative:
            continue
        if (
            (
                relative.startswith("backend/gameforge/jeeves/jeeves_mastermap_")
                or relative.startswith("skeleton/ai/research/legacy/gameforge/jeeves/jeeves_mastermap_")
            )
            and relative.endswith(".json")
        ):
            continue
        if len(relative) > 190:
            violations.append((len(relative), relative))

    assert violations == [], (
        "Windows runtime payload exceeds the 190-character relative path budget: "
        + ", ".join(f"{length}:{path}" for length, path in sorted(violations, reverse=True))
    )

def test_windows_workflow_builds_and_uploads_setup_exe():
    source = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")

    assert "runs-on: windows-latest" in source
    assert 'PYTHON_VERSION: "3.11"' in source
    assert '"pydantic[email]>=2.14.4,<3"' in source
    assert source.index("--requirement packaging/windows/native-constraints.txt") < source.index("python -m pytest")
    dependencies = Path("packaging/windows/native-constraints.txt").read_text(encoding="utf-8").splitlines()
    for name in ("pydantic", "pydantic-settings", "cryptography", "Pillow", "numpy"):
        assert any(line.startswith(name + "==") for line in dependencies)
    assert '"/CURRENTUSER"' in source and '"/ALLUSERS"' in source
    assert source.index("Shared payload preflight") < source.index("Upload Windows installer")
    assert "JRSoftware.InnoSetup.7" in source
    assert "--version 7.1.0" in source
    assert "core.longpaths true" in source
    assert "sparse-checkout-cone-mode: false" in source
    assert "scripts/windows/build_installer.ps1" in source
    assert "Smoke install generated Setup.exe" in source
    assert '"/VERYSILENT"' in source
    assert 'Start-Process -FilePath $launcher -ArgumentList @("--help") -Wait -PassThru' in source
    assert "$launch.ExitCode" in source
    assert '"unins000.exe"' in source
    assert "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1" in source
    assert "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0" in source
    assert "actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9" in source
    assert "dist/windows/Skeleton-Setup-*-windows-x64.exe" in source


def test_windows_payload_includes_chroma_recovery_and_local_ai_guides():
    source = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    paths = source.split("$RuntimePaths = @(\n", 1)[1].split(") + @($SourceManifest.required_paths)", 1)[0]
    assert '"docs/APP_ASSEMBLY.md"' in paths
    assert '"docs/ai/FIRST_INSTALL_AI_AND_CRAWLER.md"' in paths
    assert '"docs/ai/LOCAL_CODING_PROFILE.md"' in paths


def test_windows_installer_workflow_is_manual_and_read_only():
    source = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    triggers = source.split("\npermissions:", 1)[0]
    assert "workflow_dispatch:" in triggers
    assert "pull_request:" not in triggers and "push:" not in triggers
    assert "pull_request_target:" not in source
    assert "permissions:\n  contents: read\n" in source
    artifact = source.split("      - name: Upload Windows installer\n", 1)[1]
    assert "if: always()" not in artifact

def test_windows_installer_packages_jeeves_curriculum_and_mirror_routes():
    workflow = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    launcher = Path("skeleton/app/windows_launcher.py").read_text(encoding="utf-8")
    builder = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    assert "/machine/jeeves_training_modules.json" in workflow
    assert "test_jeeves_multidomain.py" in workflow
    assert 'ArgumentList @("--training-modules")' in workflow
    assert '"Jeeves Training Modules", self.inspect_jeeves_modules' in launcher
    assert "No model weights were trained or promoted by this check." in launcher
    assert '"skeleton.ai.training.jeeves_parallel_mirrors"' in builder
    assert '"skeleton.ai.training.jeeves_multidomain"' in builder

def test_windows_bundle_includes_cutscene_multi_sim_and_review_runtime():
    workflow = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    launcher = Path("skeleton/app/windows_launcher.py").read_text(encoding="utf-8")
    builder = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    assert "test_jeeves_cinematic_simulation.py" in workflow
    assert '"--cinematic-sim", "--help"' in workflow
    assert '"Cutscene Multi-Sim", self.run_cutscene_sim' in launcher
    assert "args.cinematic_sim" not in launcher
    assert '"skeleton.ai.training.jeeves_cinematic_simulation"' in builder

def test_installed_adaptive_scenario_training_is_packaged_without_auto_training():
    workflow = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    app = Path("skeleton/app/windows_launcher.py").read_text(encoding="utf-8")
    builder = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    assert "test_jeeves_adaptive_sim_training.py" in workflow
    assert '"--adaptive-sim", "--help"' in workflow
    assert '"Adaptive Simulation", self.run_adaptive_sim' in app
    assert '"skeleton.ai.training.jeeves_adaptive_sim_training"' in builder
    assert '"source-bound rehearsals"' not in app.lower()

def test_windows_capacity_growth_is_opt_in_candidate_only():
    workflow = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    installer = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    trainer = Path("skeleton/ai/training/jeeves_production_game_train.py").read_text(encoding="utf-8")
    assert "test_jeeves_capacity_growth.py" in workflow
    assert '"skeleton.ai.training.jeeves_capacity_growth"' in installer
    assert '"--capacity-growth"' in trainer
    assert '"--max-added-parameters"' in trainer
    assert "candidate_promoted" in trainer

def test_windows_packages_capability_replay_and_attested_parameter_training():
    workflow = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    installer = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    trainer = Path("skeleton/ai/training/jeeves_production_game_train.py").read_text(encoding="utf-8")
    assert "test_jeeves_capability_replay.py" in workflow
    assert '"skeleton.ai.training.jeeves_capability_replay"' in installer
    assert '"--adaptive-replay"' in trainer
    assert '"--max-scored-examples"' in trainer

def test_installed_boomerang_sim_queue_is_source_pinned_and_review_only():
    workflow = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    launcher = Path("skeleton/app/windows_launcher.py").read_text(encoding="utf-8")
    packager = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    assert "test_jeeves_boomerang_queue.py" in workflow
    assert '"--boomerang-queue", "--help"' in workflow
    assert '"Boomerang Sim Queue", self.run_boomerang_queue' in launcher
    assert '"skeleton.ai.training.jeeves_boomerang_queue"' in packager
    assert "candidate evidence only" in launcher


def test_windows_payload_covers_manifest_and_docker_copy_inputs():
    """Installed copies must have every file required by their own preflight."""
    import json
    import re

    source = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    paths_section = source.split("$RuntimePaths = @(", 1)[1].split("\n)\n$ArchiveArgs", 1)[0]
    staged = set(re.findall(r'^\s*"([^"]+)"', paths_section, flags=re.MULTILINE))

    def included(path: str) -> bool:
        return any(path == entry or path.startswith(entry + "/") for entry in staged
                   if not entry.startswith(":("))

    manifest = json.loads(Path("skeleton/app/manifest.json").read_text(encoding="utf-8"))
    sources = set(manifest["required_paths"])
    for dockerfile in ("Dockerfile", "backend/Dockerfile"):
        docker_text = Path(dockerfile).read_text(encoding="utf-8")
        sources.update(re.findall(
            r"^\s*COPY\s+(?:--\S+\s+)*((?:machine|docs)/\S+)\s",
            docker_text,
            flags=re.MULTILINE,
        ))

    missing = sorted(path for path in sources if not included(path))
    assert not missing, f"first-install payload excludes required files: {missing}"
    assert "$MissingPayloadPaths.Count -gt 0" in source
    assert "Windows payload lacks required app/Docker inputs" in source


def test_host_preload_rejects_stopped_docker_daemon(monkeypatch, tmp_path):
    from skeleton.app.preloader import inspect_host
    from subprocess import CompletedProcess

    monkeypatch.setattr("skeleton.app.preloader.preflight", lambda *args, **kwargs: ())
    monkeypatch.setattr("skeleton.app.preloader.checks_ok", lambda checks: True)
    monkeypatch.setattr("skeleton.app.preloader.shutil.which", lambda name: "docker")
    monkeypatch.setattr(
        "skeleton.app.preloader.shutil.disk_usage",
        lambda path: type("Usage", (), {"free": 20 * 1024**3})(),
    )
    def runner(command, **kwargs):
        if command[1] == "info":
            return CompletedProcess(command, 1, stdout="", stderr="Docker daemon unavailable")
        return CompletedProcess(command, 0, stdout="ok", stderr="")

    report = inspect_host(tmp_path, runner=runner, require_python=False, require_pip=False)
    daemon = next(check for check in report.checks if check.code == "host:docker-daemon")
    assert report.ready is False
    assert daemon.required is True
    assert "Start Docker Desktop" in daemon.remediation

def test_windows_launcher_failure_receipts_do_not_show_ready_status(tmp_path):
    from skeleton.app.installer import InstallPhase, InstallReceipt
    from skeleton.app.preloader import PreloadCheck, PreloadReport
    from skeleton.app.windows_launcher import _action_succeeded

    failure = InstallReceipt(tmp_path, (InstallPhase("runtime-preflight", False, "Docker missing"),))
    passed = InstallReceipt(tmp_path, (InstallPhase("runtime-preflight", True, "ok"),))
    blocked = PreloadReport(
        tmp_path, "Windows AMD64", "3.14",
        (PreloadCheck("host:docker-daemon", False, "Docker stopped"),),
    )
    assert not _action_succeeded(failure)
    assert _action_succeeded(passed)
    assert not _action_succeeded(blocked)
    assert not _action_succeeded((False, "cannot stop services"))
    assert _action_succeeded((True, "stopped"))

def test_default_uninstall_retains_credentials_needed_by_existing_mongo_volume():
    source = Path("packaging/windows/SkeletonSetup.iss").read_text(encoding="utf-8")
    assert "[UninstallRun]" in source
    assert 'Parameters: "--stop --quiet"' in source
    assert "[UninstallDelete]" not in source
    assert "preserves named database volumes" in source

def test_windows_installer_runs_actual_frozen_payload_preflight():
    launcher = Path("skeleton/app/windows_launcher.py").read_text(encoding="utf-8")
    workflow = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    assert 'mode.add_argument("--verify-payload"' in launcher
    assert "preflight(root, runtime=False, manifest=load_manifest())" in launcher
    assert "return 0 if checks_ok(checks) else 1" in launcher
    assert 'ArgumentList @("--verify-payload")' in workflow
    assert "SkeletonOffline.exe" in workflow
    assert 'ArgumentList @("--help") -Wait -PassThru' in workflow

def test_open_app_does_not_spawn_browser_when_application_is_down(monkeypatch):
    from skeleton.app import windows_launcher as launcher
    from skeleton.app.health import ProbeResult

    monkeypatch.setattr(launcher, "probe_local_setup", lambda *args, **kwargs: ProbeResult("frontend", "", False, 503, "frontend offline"))
    calls = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls.append(url) or True)
    ok, detail = launcher.open_running_application()
    assert not ok
    assert "frontend offline" in detail
    assert calls == []


def test_open_app_reports_browser_failure_after_successful_health_probe(monkeypatch):
    from skeleton.app import windows_launcher as launcher
    from skeleton.app.health import ProbeResult

    monkeypatch.setattr(launcher, "probe_local_setup", lambda *args, **kwargs: ProbeResult("frontend", "", True, 200, "setup ready"))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: False)
    ok, detail = launcher.open_running_application()
    assert not ok
    assert "no browser accepted" in detail

    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: True)
    ok, detail = launcher.open_running_application()
    assert ok
    assert "Setup UI opened" in detail

def test_windows_ci_sparse_checkout_contains_every_installer_root():
    source = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    for required in (
        "/machine/", "/docs/", "/AGENTS.md", "/CLAUDE.md",
        "/GEMINI.md", "/.cursor/rules/architecture.mdc",
        "/.github/copilot-instructions.md",
    ):
        assert required in source


def test_open_app_uses_configured_frontend_port(monkeypatch, tmp_path):
    from skeleton.app import windows_launcher as launcher
    from skeleton.app.health import ProbeResult

    (tmp_path / ".env").write_text("FRONTEND_PORT=3300\n", encoding="utf-8")
    monkeypatch.setattr(launcher, "probe_local_setup", lambda *args, **kwargs: ProbeResult("frontend", "", True, 200, "setup ready"))
    opened = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: opened.append(url) or True)

    success, detail = launcher.open_running_application(tmp_path)
    assert success
    assert opened == ["http://localhost:3300/setup"]
    assert "http://localhost:3300" in detail


def test_docker_stop_failure_never_echoes_credentials(monkeypatch, tmp_path):
    from skeleton.app import windows_launcher as launcher

    secret = "sensitive-compose-secret"
    def runner(command, **kwargs):
        return subprocess.CompletedProcess(
            command, 5, stdout=f"MONGO_URL={secret}", stderr=f"JWT_SECRET={secret}",
        )

    monkeypatch.setattr(launcher, "_hidden_runner", runner)
    success, detail = launcher.stop_runtime(tmp_path)
    assert not success
    assert "exit 5" in detail
    assert secret not in detail


def test_windows_stop_preserves_containers_and_chroma_writable_data(monkeypatch, tmp_path):
    from skeleton.app import windows_launcher as launcher

    calls = []
    monkeypatch.setenv("COMPOSE_REMOVE_ORPHANS", "1")

    def runner(command, **kwargs):
        calls.append((command, kwargs["env"], kwargs["timeout"]))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(launcher, "_hidden_runner", runner)
    ok, detail = launcher.stop_runtime(tmp_path)
    assert ok and "stopped" in detail.lower()
    assert len(calls) == 1 and calls[0][0][-3:] == ["stop", "--timeout", "120"]
    assert calls[0][2] > len(launcher.load_manifest().services) * 120
    assert "--profile" in calls[0][0] and "full" in calls[0][0]
    assert "down" not in calls[0][0] and "--remove-orphans" not in calls[0][0]
    assert calls[0][1]["COMPOSE_REMOVE_ORPHANS"] == "0"

def test_disk_preflight_fails_closed_when_installation_drive_disappears(tmp_path, monkeypatch):
    monkeypatch.setattr("skeleton.app.preloader.preflight", lambda *args, **kwargs: ())
    monkeypatch.setattr("skeleton.app.preloader.checks_ok", lambda checks: True)
    monkeypatch.setattr("skeleton.app.preloader.shutil.which", lambda name: None)
    def disk_missing(root):
        raise OSError("drive missing")
    monkeypatch.setattr("skeleton.app.preloader.shutil.disk_usage", disk_missing)

    report = inspect_host(tmp_path, require_python=False, require_pip=False)
    disk = next(item for item in report.checks if item.code == "host:disk")
    assert not disk.ok
    assert report.ready is False
    assert "cannot inspect installation filesystem" in disk.detail
    assert "drive missing" not in disk.detail


def test_windows_hidden_runner_forwards_streaming_compose_output(monkeypatch, tmp_path):
    from skeleton.app import windows_launcher

    observed = {}
    def fake_run(command, **kwargs):
        observed.update(kwargs)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(windows_launcher.subprocess, "run", fake_run)
    log_path = tmp_path / "build.log"
    with log_path.open("w", encoding="utf-8") as output:
        result = windows_launcher._hidden_runner(
            ["docker", "compose", "up", "-d", "--build"],
            cwd=tmp_path, check=False,
            stdout=output, stderr=subprocess.STDOUT, text=True,
            env={"APP_MODE": "production"},
        )
    assert result.returncode == 0
    assert observed["stdout"].closed
    assert observed["stderr"] is subprocess.STDOUT
    assert observed["capture_output"] is False
    assert observed["cwd"] == tmp_path
    assert observed["env"]["APP_MODE"] == "production"
    assert observed["shell"] is False


def test_host_preloader_never_echoes_docker_daemon_credentials(monkeypatch, tmp_path):
    from skeleton.app.preloader import _command_check

    credential = "private-token-present-only-in-child-output"
    for status in (0, 17):
        def runner(command, **kwargs):
            return subprocess.CompletedProcess(
                command, status,
                stdout=f"DOCKER_HOST=https://user:{credential}@daemon.internal",
                stderr=f"DOCKER_HOST=https://user:{credential}@daemon.internal",
            )

        probe = _command_check(
            ["docker", "info"], code="host:docker-daemon",
            label="Docker daemon", remediation="Start Docker Desktop",
            runner=runner,
        )
        assert probe.ok is (status == 0)
        assert credential not in probe.detail
        assert "DOCKER_HOST" not in probe.detail


def test_windows_stop_command_raised_error_does_not_show_sensitive_text(monkeypatch, tmp_path):
    from skeleton.app import windows_launcher as launcher

    def runner(command, **kwargs):
        raise OSError("Secret environment variable JWT_SECRET=internal-test-secret")

    monkeypatch.setattr(launcher, "_hidden_runner", runner)
    ok, detail = launcher.stop_runtime(tmp_path)
    assert not ok
    assert "OSError" in detail
    assert "internal-test-secret" not in detail
    assert "JWT_SECRET" not in detail


def test_windows_runtime_probe_exception_uses_type_only(monkeypatch, tmp_path):
    from skeleton.app import windows_launcher as launcher

    def raise_probe(*args, **kwargs):
        raise RuntimeError("private service token leaked from diagnostic")

    monkeypatch.setattr(launcher, "public_service_urls", raise_probe)
    ok, detail = launcher.runtime_status(tmp_path)
    assert not ok
    assert "RuntimeError" in detail
    assert "private service token" not in detail

def test_windows_archive_includes_root_engine_docker_allowlist():
    """The installed engine must use its reviewed context policy, not fallback."""
    from pathlib import Path

    source = Path("scripts/windows/build_installer.ps1").read_text(encoding="utf-8")
    workflow = Path(".github/workflows/windows-installer.yml").read_text(encoding="utf-8")
    manifest = Path("skeleton/app/manifest.json").read_text(encoding="utf-8")
    assert '"Dockerfile.dockerignore",' in source
    assert '"Dockerfile.dockerignore"' in manifest
    assert '"backend/Dockerfile.dockerignore"' in manifest
    assert '"frontend/.dockerignore"' in manifest
    assert "/Dockerfile.dockerignore" in workflow
    assert "skeleton/app/install_source_contracts.py" in manifest


def test_open_app_does_not_spawn_browser_when_setup_ui_is_down(monkeypatch):
    from skeleton.app import windows_launcher as launcher

    monkeypatch.setattr(launcher, "runtime_status", lambda root: (False, "backend offline"))
    monkeypatch.setattr(
        launcher, "probe_local_setup",
        lambda *args, **kwargs: SimpleNamespace(
            ok=False, status=503, detail="setup endpoint unavailable",
        ),
    )
    calls = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: calls.append(url) or True)
    ok, detail = launcher.open_running_application()
    assert not ok
    assert "Setup UI unavailable" in detail
    assert calls == []


def test_open_app_stays_available_for_setup_while_backend_is_down(monkeypatch):
    from skeleton.app import windows_launcher as launcher

    monkeypatch.setattr(launcher, "runtime_status", lambda root: (False, "backend offline"))
    monkeypatch.setattr(
        launcher, "probe_local_setup",
        lambda *args, **kwargs: SimpleNamespace(
            ok=True, status=200, detail="local setup route available",
        ),
    )
    opened = []
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: opened.append(url) or True)
    ok, detail = launcher.open_running_application()
    assert ok
    assert opened == ["http://localhost:3000/setup"]
    assert "guarded AI readiness are NOT established" in detail
    assert "backend offline" not in detail


@pytest.mark.parametrize("host", (
    "https://example.com:3000",
    "http://example.com:3000",
    "http://localhost:3000/admin",
    "http://localhost:3000?token=unsafe",
    "http://localhost:3000#fragment",
    "http://user:secret@localhost:3000",
    "http://localhost:3000@evil.example",
))
def test_open_app_denies_nonlocal_or_credentialed_setup_urls(monkeypatch, host):
    from skeleton.app import windows_launcher as launcher

    monkeypatch.setattr(
        launcher, "public_service_urls",
        lambda *args, **kwargs: {"frontend": host},
    )
    monkeypatch.setattr(
        launcher, "probe_local_setup",
        lambda *args, **kwargs: pytest.fail("unsafe URL must not be probed"),
    )
    monkeypatch.setattr(
        launcher.webbrowser, "open",
        lambda url: pytest.fail("unsafe URL must not reach the browser"),
    )
    allowed, detail = launcher.open_running_application()
    assert allowed is False
    assert "local HTTP endpoint" in detail


@pytest.fixture
def desktop_state(tmp_path, monkeypatch):
    from skeleton.app import assembly, preloader, setup_runtime, windows_launcher

    program = tmp_path / "Program Files" / "Skeleton"
    profile = tmp_path / "Alice" / "Skeleton Desktop"
    program.mkdir(parents=True)
    profile.mkdir(parents=True)
    shutil.copyfile(".env.example", program / ".env.example")
    shutil.copyfile("docker-compose.yml", program / "docker-compose.yml")
    for module in (assembly, preloader, setup_runtime, windows_launcher):
        monkeypatch.setattr(module, "runtime_directory", lambda root: profile if root == program else root)
    return program, profile


def test_machine_profile_keeps_private_state_out_of_program_files(desktop_state):
    from skeleton.app import assembly, setup_runtime

    program, profile = desktop_state
    before = set(program.iterdir())
    first = setup_runtime.ensure_runtime_environment(program)
    assert first.created and first.env_path == profile / ".env"
    assert (profile / ".skeleton-setup.lock").is_file()
    assert (profile / "data/local-ai").is_dir()
    assert set(program.iterdir()) == before
    fingerprint = setup_runtime.runtime_source_fingerprint(program)
    assert not setup_runtime.ensure_runtime_environment(program).created
    assert setup_runtime.runtime_source_fingerprint(program) == fingerprint
    with first.env_path.open("a") as stream:
        stream.write("\nFRONTEND_PORT=3993\n")
    assert assembly.public_service_urls(program, environ={})["frontend"].endswith(":3993")
    assert setup_runtime.runtime_source_fingerprint(program) != fingerprint


def test_real_compose_scopes_machine_services_and_named_volumes_to_one_profile(desktop_state, monkeypatch):
    import json
    from skeleton.app import setup_runtime, windows_launcher

    if not shutil.which("docker"):
        pytest.skip("needs Docker Compose CLI, no daemon required")
    program, profile = desktop_state
    setup_runtime.ensure_runtime_environment(program)
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "development")
    monkeypatch.setenv("COMPOSE_REMOVE_ORPHANS", "1")
    base = ["docker", "compose", "-f", "docker-compose.yml"]
    result = windows_launcher._hidden_runner(
        [*base, "--profile", "full", "config", "--format", "json"], cwd=program,
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0
    model = json.loads(result.stdout)
    assert model["name"].startswith("skeleton-desktop-")
    for name, service in model["services"].items():
        assert service["container_name"] == model["name"] + "-" + name
    for volume in model["volumes"].values():
        assert volume["name"].startswith(model["name"] + "_")
    bind = next(mount for mount in model["services"]["skeleton"]["volumes"]
                if mount["target"] == "/app/local-ai")
    assert Path(bind["source"]) == profile / "data/local-ai"
    stop = windows_launcher.compose_command("down")
    scoped, env, _ = windows_launcher._machine_compose(stop, program, profile, {})
    assert scoped[-3:] == ["stop", "--timeout", "120"] and model["name"] in scoped
    assert env["COMPOSE_REMOVE_ORPHANS"] == "0"
    second_profile = profile.parent.parent / "Bob" / profile.name
    second_profile.mkdir(parents=True)
    (second_profile / ".env").write_text("")
    second, _, _ = windows_launcher._machine_compose(stop, program, second_profile, {})
    assert model["name"] not in second


def test_machine_launcher_rejects_foreign_frontend_and_unverified_acl(desktop_state, monkeypatch):
    from skeleton.app import windows_launcher as launcher

    program, profile = desktop_state
    monkeypatch.setattr(launcher, "_windows_folder", lambda identifier: program)
    monkeypatch.setattr(launcher, "_hidden_runner", lambda *args, **kwargs:
                        subprocess.CompletedProcess([], 0, stdout=b""))
    monkeypatch.setattr(launcher, "probe_local_setup", lambda *args, **kwargs: pytest.fail("foreign UI"))
    with pytest.raises(OSError, match="could not be verified"):
        launcher._prepare_machine_profile(program)
    assert launcher.open_running_application(program)[0] is False
    (program / ".env").write_text("shared")
    with pytest.raises(OSError, match="shared configuration"):
        launcher._prepare_machine_profile(program)


def test_machine_profile_cannot_follow_a_user_directory_redirect(desktop_state, tmp_path):
    from skeleton.app import windows_launcher as launcher

    program, profile = desktop_state
    profile.rmdir()
    try:
        profile.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("account cannot create directory symlinks")
    with pytest.raises(OSError, match="linked user profile"):
        launcher._prepare_machine_profile(program)


def test_machine_state_is_selected_only_for_the_shared_frozen_executable(tmp_path, monkeypatch):
    from skeleton.app import assembly

    program = tmp_path / "Program Files" / "Skeleton"
    profile = tmp_path / "Private"
    monkeypatch.setattr(assembly, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(assembly, "sys", SimpleNamespace(executable=str(program / "Skeleton.exe"), frozen=True))
    monkeypatch.setattr(assembly, "_windows_folder", {0x26: program.parent, 0x1C: profile}.__getitem__)
    assert assembly.runtime_directory(program) == profile / "Skeleton Desktop"
    assert assembly.runtime_directory(tmp_path) == tmp_path
    assembly.sys.frozen = False
    assert assembly.runtime_directory(program) == program


@pytest.mark.parametrize("actual_port", [3000, 4000])
def test_machine_open_requires_this_accounts_published_port(desktop_state, actual_port, monkeypatch):
    import json
    from skeleton.app import windows_launcher as launcher
    from skeleton.app.health import ProbeResult

    program, _ = desktop_state
    opened = []
    running = {"Service": "frontend", "State": "running",
               "Publishers": [{"URL": "127.0.0.1", "PublishedPort": actual_port, "Protocol": "tcp"}]}
    monkeypatch.setattr(launcher, "_hidden_runner", lambda *args, **kwargs:
                        subprocess.CompletedProcess([], 0, stdout=json.dumps([running])))
    monkeypatch.setattr(launcher, "probe_local_setup", lambda *args, **kwargs:
                        ProbeResult("frontend", "", True, 200, "setup ready"))
    monkeypatch.setattr(launcher.webbrowser, "open", lambda url: opened.append(url) or True)
    assert launcher.open_running_application(program)[0] is (actual_port == 3000)
    assert bool(opened) is (actual_port == 3000)


def test_public_package_verification_never_creates_an_admin_profile(monkeypatch):
    from skeleton.app import windows_launcher as launcher

    monkeypatch.setattr(launcher, "_prepare_machine_profile", lambda root: pytest.fail("privileged state access"))
    monkeypatch.setattr(launcher, "preflight", lambda *args, **kwargs: ())
    assert launcher.main(["--verify-payload", "--quiet"]) == 0


def test_machine_bind_does_not_expose_credentials_or_shared_application(desktop_state):
    from skeleton.app.setup_runtime import local_model_directory

    program, profile = desktop_state
    for invalid in (".", "../another-user", str(program), str(profile), str(profile.parent)):
        with pytest.raises(ValueError, match="private model"):
            local_model_directory(program, {"SKELETON_LOCAL_MODEL_DIR": invalid})
    private = profile / "user-models"
    assert local_model_directory(program, {"SKELETON_LOCAL_MODEL_DIR": str(private)}) == private
