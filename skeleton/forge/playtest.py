"""Headless Godot playtest gate: does the emitted project actually boot?

The forge verifier and ``gdscript_check`` are static. This module is the
dynamic half of "verified, playable": it writes the emitted files to a
scratch directory, runs ``godot --headless --import`` and then boots the main
scene for a bounded number of frames (``--quit-after``), and scans the engine
log for script/parse/runtime errors.

Binary resolution (first hit wins):

1. explicit ``binary=`` argument (operator choice);
2. :class:`skeleton.artifact_plane.godot_locate.GodotLocator` (fail-closed,
   sha256-verified against ``backend/godot.artifact.json``);
3. ``SKELETON_GODOT_BIN`` / ``GODOT_BINARY`` environment variables;
4. ``godot4`` / ``godot`` on ``PATH``.

Sources 1, 3 and 4 are reported with ``verified: False`` — the build ran, but
not against the admitted engine artefact. With no binary at all the result is
``status="unavailable"``; callers decide whether that is fatal
(``GameForgeRun.execute(playtest="require")``) or informative
(``playtest="auto"``).
"""
from __future__ import annotations

import math
import os
import sys
from contextlib import contextmanager
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

PLAYTEST_MODES = ("off", "auto", "require")
DEFAULT_FRAMES = 300
DEFAULT_TIMEOUT_S = 120.0

# Engine log lines that mean the build is not playable. Godot prints the
# offending location on the following "at:" line; we keep the headline.
_ERROR_PATTERNS = (
    re.compile(r"^\s*SCRIPT ERROR:"),
    re.compile(r"^\s*Parse Error:"),
    re.compile(r"^\s*ERROR:"),
    re.compile(r"Failed to load script"),
    re.compile(r"Cannot open file"),
)
# Known-benign engine noise under --headless (no GPU / audio / templates).
_BENIGN = (
    re.compile(r"No export template found"),
    re.compile(r"Project export for preset"),
    re.compile(r"audio driver", re.I),
    re.compile(r"Condition \"!_is_class_editor_hint"),
    re.compile(r"_fs_changed"),
)


def normalise_mode(mode: Optional[str]) -> str:
    if mode is None or mode is False:
        return "off"
    if mode is True:
        return "auto"
    value = str(mode).strip().lower()
    if value not in PLAYTEST_MODES:
        raise ValueError(f"playtest mode must be one of {PLAYTEST_MODES}, got {mode!r}")
    return value


def resolve_binary(binary: Optional[str] = None,
                   root: Optional[str | Path] = None) -> Tuple[Optional[str], str, bool]:
    """Return ``(path, source, verified)``; ``path`` is None when absent."""
    if binary:
        path = Path(binary)
        return (str(path), "argument", False) if path.is_file() else (None, "argument-missing", False)
    try:
        from skeleton.artifact_plane.godot_locate import GodotLocator
        card = GodotLocator(root or Path(__file__).resolve().parents[2]).locate()
        found = card.get("found") if isinstance(card, dict) else None
        if found is None and isinstance(card, dict):
            found = (card.get("extra") or {}).get("found")
        path = card.get("path") if isinstance(card, dict) else None
        if path is None and isinstance(card, dict):
            path = (card.get("extra") or {}).get("path")
        if found and path and Path(path).is_file():
            return str(path), "artifact-plane", True
    except Exception:
        pass
    for env in ("SKELETON_GODOT_BIN", "GODOT_BINARY"):
        value = os.environ.get(env)
        if value and Path(value).is_file():
            return value, f"env:{env}", False
    for name in ("godot4", "godot"):
        found_path = shutil.which(name)
        if found_path:
            return found_path, f"path:{name}", False
    return None, "missing-godot-binary", False


def scan_log(text: str) -> List[str]:
    """Return the error headlines in a Godot log (benign noise removed)."""
    errors: List[str] = []
    for line in (text or "").splitlines():
        if not any(p.search(line) for p in _ERROR_PATTERNS):
            continue
        # Never hide explicit script/parse errors merely because a benign
        # substring (e.g. "audio driver") occurs in the failing source.
        if not re.match(r"^\s*(?:SCRIPT ERROR:|Parse Error:)", line) and any(b.search(line) for b in _BENIGN):
            continue
        errors.append(line.strip())
    return errors


def _run(cmd: List[str], cwd: Path, timeout: float) -> Tuple[int, str, bool]:
    reason = _native_run_unavailable_reason(cmd[0])
    if reason:
        raise ValueError(reason)
    try:
        with _isolated_native_environment() as environment:
            proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                                  timeout=timeout, check=False, env=environment)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or ""), False
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or b""
        err = exc.stderr or b""
        text = (out.decode("utf-8", "replace") if isinstance(out, bytes) else str(out)) + \
               (err.decode("utf-8", "replace") if isinstance(err, bytes) else str(err))
        return -1, text, True


def _native_userdata_supported() -> bool:
    """Per-process mechanisms checked against the actual admitted engines."""
    return sys.platform.startswith("linux") or sys.platform == "win32"


def _native_run_unavailable_reason(binary: str | Path) -> str | None:
    if not _native_userdata_supported():
        return "native-userdata-isolation-unavailable"
    if sys.platform == "win32" and str(binary).lower().endswith(
        ("_console.exe", ".console.exe", " console.exe", "console.exe")
    ):
        return "native-console-wrapper-unavailable-use-main-godot-executable"
    return None


def _native_environment_at(folder: Path) -> dict[str, str]:
    """Build child-only paths inside an owned, temporary proof namespace."""
    if not _native_userdata_supported():
        raise ValueError("native user-data isolation is unavailable on this host")
    folder = Path(folder).absolute()
    if folder.is_symlink():
        raise ValueError("native user-data scope cannot be a symbolic link")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    environment = {**os.environ, "GODOT_SILENCE_ROOT_WARNING": "1",
                   "SKELETON_FORGE_NATIVE_PROOF": "1"}
    if sys.platform == "win32":
        roaming, local = folder / "Roaming", folder / "Local"
        roaming.mkdir(mode=0o700, exist_ok=True)
        local.mkdir(mode=0o700, exist_ok=True)
        environment.update(APPDATA=str(roaming), LOCALAPPDATA=str(local),
                           SKELETON_FORGE_NATIVE_USERDATA_ROOT=str(folder))
    else:
        environment["XDG_DATA_HOME"] = str(folder)
    return environment


@contextmanager
def _isolated_native_environment():
    """Keep qualification out of player data, until the child physically exits."""
    if not _native_userdata_supported():
        raise ValueError("native user-data isolation is unavailable on this host")
    with tempfile.TemporaryDirectory(prefix="forge-native-userdata-") as folder:
        yield _native_environment_at(Path(folder))


def playtest(files: Mapping[str, str], *, binary: Optional[str] = None,
             frames: int = DEFAULT_FRAMES, timeout: float = DEFAULT_TIMEOUT_S,
             workdir: Optional[str | Path] = None, keep: bool = False,
             deadline: Optional[float] = None) -> Dict[str, Any]:
    """Boot the emitted project headless and report whether it is playable.

    Returns ``{"status": "passed"|"failed"|"unavailable", "passed": bool, ...}``.
    """
    if not isinstance(files, Mapping) or "project.godot" not in files:
        raise ValueError("playtest needs an emitted Godot file map with project.godot")
    if type(frames) is not int or not 1 <= frames <= 12000:
        raise ValueError("frames must be an integer in 1..12000")
    if type(timeout) not in (int, float) or not 1 <= timeout <= 300:
        raise ValueError("timeout must be a finite number in 1..300 seconds")
    if deadline is not None and (type(deadline) not in (int, float) or not math.isfinite(deadline)):
        raise ValueError("deadline must be a finite monotonic timestamp")
    path, source, verified = resolve_binary(binary)
    base: Dict[str, Any] = {
        "binary": path, "binary_source": source, "verified": verified,
        "frames": frames, "errors": [], "passed": False,
    }
    if path is None:
        return {**base, "status": "unavailable", "reason": source}
    unavailable = _native_run_unavailable_reason(path)
    if unavailable:
        return {**base, "status": "unavailable", "reason": unavailable}

    started = time.monotonic()
    owned = workdir is None
    root = Path(tempfile.mkdtemp(prefix="forge-playtest-")) if owned else Path(workdir)
    try:
        from skeleton.forge.projector import write_project
        write_project(root, dict(files), overwrite=True)
        steps: List[Dict[str, Any]] = []
        errors: List[str] = []
        for name, cmd in (
            ("import", [path, "--headless", "--path", str(root), "--import"]),
            ("boot", [path, "--headless", "--path", str(root), "--quit-after", str(frames)]),
        ):
            step_timeout = timeout
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    errors.append("deadline exceeded")
                    steps.append({
                        "step": name, "returncode": None, "timed_out": True,
                        "errors": ["deadline exceeded"], "log_tail": "",
                    })
                    break
                step_timeout = min(timeout, remaining)
            code, log, timed_out = _run(cmd, root, step_timeout)
            found = scan_log(log)
            steps.append({"step": name, "returncode": code, "timed_out": timed_out,
                          "errors": found[:20], "log_tail": log[-2000:]})
            errors.extend(found)
            if timed_out:
                errors.append(f"{name}: timed out after {step_timeout:.0f}s")
            if code != 0:
                errors.append(f"{name}: engine exited {code}")
            if name == "import" and (timed_out or found or code != 0):
                break
        boot = next((s for s in steps if s["step"] == "boot"), None)
        passed = bool(boot) and not errors and boot["returncode"] == 0
        return {
            **base,
            "status": "passed" if passed else "failed",
            "passed": passed,
            "errors": errors[:50],
            "steps": steps,
            "elapsed_s": round(time.monotonic() - started, 3),
            "workdir": str(root) if keep or not owned else None,
        }
    finally:
        if owned and not keep:
            shutil.rmtree(root, ignore_errors=True)


def playtest_archetype_scene(
    files: Mapping[str, str], archetype: str, *,
    frames: int = 6000, timeout: float = 180.0,
) -> Dict[str, Any]:
    """Boot the separately emitted archetype scene, not just the main world.

    Success requires Godot exit 0 and the scene's exact completion marker;
    failures, unavailability and timeouts are never accepted as passes.
    No remote services, shell, downloads or persistent project publication.
    """
    from skeleton.forge.archetype_content import (
        COMPLETE_MARKER, FAILED_MARKER, content_archetypes,
    )
    from skeleton.forge.projector import write_project

    if type(archetype) is not str or archetype not in content_archetypes():
        raise ValueError("unknown playable archetype")
    if type(frames) is not int or not 1 <= frames <= 12000:
        raise ValueError("playable scene frame budget must be 1..12000")
    if type(timeout) not in (int, float) or not 1 <= timeout <= 300:
        raise ValueError("playable scene timeout must be 1..300 seconds")
    scene = f"scenes/archetypes/{archetype}/main.tscn"
    required = (
        "project.godot", scene,
        f"scripts/archetypes/{archetype}/core_loop.gd",
        f"scripts/archetypes/{archetype}/player_controller.gd",
    )
    if not isinstance(files, Mapping) or any(
        path not in files or not isinstance(files[path], str) for path in required
    ):
        raise ValueError("playable scene source is incomplete")

    binary, source, verified = resolve_binary()
    base = {"scene": scene, "archetype": archetype, "binary_source": source,
            "verified": verified, "frames": frames, "passed": False}
    if binary is None:
        return {**base, "status": "unavailable", "errors": [], "reason": source}
    unavailable = _native_run_unavailable_reason(binary)
    if unavailable:
        return {**base, "status": "unavailable", "errors": [],
                "reason": unavailable}

    root = Path(tempfile.mkdtemp(prefix="forge-playable-"))
    deadline = time.monotonic() + float(timeout)
    steps: List[Dict[str, Any]] = []
    errors: List[str] = []
    completed = False
    try:
        write_project(root, dict(files), overwrite=True)
        for step, cmd in (
            ("import", [binary, "--headless", "--path", str(root), "--import"]),
            ("scene", [
                binary, "--headless", "--fixed-fps", "60",
                "--quit-after", str(frames), "--path", str(root), f"res://{scene}",
            ]),
        ):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                errors.append("playable scene deadline exceeded")
                break
            rc, log, timed_out = _run(cmd, root, remaining)
            found = scan_log(log)
            # A prefix-only match accepts puzzle_extra as puzzle. Admit only
            # complete tokens for the selected scene and reject contradictory
            # output from any authored archetype in the same invocation.
            records = [line.strip().split(maxsplit=2) for line in log.splitlines()]
            success_records = [row for row in records if row and row[0] == COMPLETE_MARKER]
            failure_records = [row for row in records if row and row[0] == FAILED_MARKER]
            has_failure = bool(failure_records)
            has_success = (len(success_records) == 1 and len(success_records[0]) >= 2
                           and success_records[0][1] == archetype)
            if success_records and (step != "scene" or not has_success):
                errors.append("unexpected native completion marker")
            steps.append({
                "step": step, "returncode": rc, "timed_out": timed_out,
                "errors": found[:12], "log_tail": log[-2000:],
                "complete_marker": has_success, "failed_marker": has_failure,
            })
            errors.extend(found[:12])
            if timed_out:
                errors.append(f"{step}: deadline exceeded")
            if rc != 0:
                errors.append(f"{step}: engine exited {rc}")
            if has_failure:
                errors.append("native playable loop reported failure")
            if step == "scene":
                completed = has_success and not has_failure
                if not has_success:
                    errors.append("native playable completion marker missing")
            if errors:
                break
        passed = completed and not errors and len(steps) == 2
        return {
            **base, "status": "passed" if passed else "failed",
            "passed": bool(passed), "errors": errors[:24], "steps": steps,
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)


__all__ = ["PLAYTEST_MODES", "normalise_mode", "resolve_binary", "scan_log", "playtest", "playtest_archetype_scene"]
