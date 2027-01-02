"""One portable Godot source policy for app, operator and queued game builds."""

from __future__ import annotations

import re
from typing import Any

_EXPORT_SEGMENT = re.compile(r"^[A-Za-z0-9_.-]{1,120}$")
_EXPORT_DEVICES = {"con", "nul", "aux", "prn"} | {
    f"{prefix}{index}" for prefix in ("com", "lpt") for index in range(1, 10)
}


def safe_export_path(name: str) -> bool:
    """Match the limited portable ZIP path contract before returning files."""
    if not isinstance(name, str) or not name or len(name) > 240:
        return False
    if "\\" in name or ":" in name or name.startswith("/"):
        return False
    parts = name.split("/")
    return all(
        part and part not in {".", ".."} and not part.startswith(".")
        and part.rstrip(" .") == part
        and _EXPORT_SEGMENT.fullmatch(part) is not None
        and part.split(".")[0].casefold() not in _EXPORT_DEVICES
        for part in parts
    )


def project_source(payload: dict[str, Any], *, admitted: bool, queued: bool = False) -> None:
    """Project the exact response in place. Drop bytes on any failed check.

    App and operator builds must carry their engine manifest. The frozen
    game-builder queue contract has no manifest field. For those authenticated
    results alone we issue a transport checksum, never a playtest attestation.
    """
    files = payload.get("files")
    manifest = payload.get("source_manifest")
    payload["source_export"] = {
        "status": "unavailable",
        "reason": "Godot source export unavailable (build failed, unsealed, or exceeds 256 files / 8 MiB)",
    }
    payload.pop("files", None)
    if not admitted or not isinstance(files, dict) or not 0 < len(files) <= 256:
        return
    if not all(safe_export_path(name) for name in files) or len({name.casefold() for name in files}) != len(files):
        return
    if payload.get("file_names") != sorted(files) or payload.get("files_omitted"):
        return
    if not queued and not isinstance(manifest, dict):
        return

    from skeleton.forge.source_manifest import source_manifest

    size = 0
    try:
        for body in files.values():
            if not isinstance(body, str) or len(body) > 8 * 1024 * 1024 - size:
                return
            size += len(body.encode("utf-8"))
            if size > 8 * 1024 * 1024:
                return
        actual = source_manifest(files)
    except (ValueError, TypeError, UnicodeError):
        return
    if manifest is not None and (manifest != actual or type(manifest.get("file_count")) is not int):
        return
    payload["files"] = files
    payload["source_manifest"] = actual
    payload["source_export"] = {
        "status": "ready",
        "bytes": size,
        "file_count": len(files),
        "manifest_sha256": actual["sha256"],
        **({"origin": "gateway_transport"} if queued else {}),
    }
