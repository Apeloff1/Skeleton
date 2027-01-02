"""Organism filesystem paths — single source of truth for state files."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from typing import Optional


def organism_dir(root: Optional[Path] = None) -> Path:
    """Root directory for organism state (policy, quality ledger)."""
    # Local and explicitly scoped clients retain their existing paths. Both
    # container roles bind a separate data volume under their read-only CWD.
    configured = os.environ.get("SKL_ORGANISM_STATE_ROOT")
    if root is not None or configured is None:
        return (Path(root) if root else Path(".skeleton")) / "organism"

    base = Path(configured)
    if not base.is_absolute() or base.resolve() != base or not base.is_dir():
        raise ValueError("SKL_ORGANISM_STATE_ROOT requires an existing absolute data directory")
    directory = base / "organism"
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        raise ValueError("Organism state must remain in a real directory on the data volume")
    if os.name == "posix":
        for path in (base, directory):
            if path.exists():
                info = path.stat()
                if info.st_uid != os.geteuid() or info.st_mode & 0o022:
                    raise ValueError("Organism state requires an owner-controlled data directory")
    return directory


def _state_file(root: Optional[Path], name: str) -> Path:
    path = organism_dir(root) / name
    if root is None and "SKL_ORGANISM_STATE_ROOT" in os.environ:
        try:
            info = path.lstat()
        except FileNotFoundError:
            return path
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Organism state requires an unlinked regular file")
    return path


def quality_path(root: Optional[Path] = None) -> Path:
    """JSONL ledger of quality and repair entries."""
    return _state_file(root, "quality.jsonl")


def organism_root(root: Optional[Path] = None) -> Path:
    """Compatibility name for the organism's state directory."""
    return organism_dir(root)


def state_path(root: Optional[Path] = None) -> Path:
    return _state_file(root, "state.json")


def galaxy_path(root: Optional[Path] = None) -> Path:
    return _state_file(root, "galaxy.json")


def kv_path(root: Optional[Path] = None) -> Path:
    return _state_file(root, "kv.json")


def ledger_path(root: Optional[Path] = None) -> Path:
    return _state_file(root, "ledger.jsonl")


def helix_sense_path(root: Optional[Path] = None) -> Path:
    return _state_file(root, "helix_sense.jsonl")


def helix_snap_path(root: Optional[Path] = None) -> Path:
    return _state_file(root, "helix_snap.jsonl")


def vault_path(root: Optional[Path] = None) -> Path:
    """Store the generated mesh with its owner, including in read-only installs."""
    return _state_file(root, "vault.ccl")
