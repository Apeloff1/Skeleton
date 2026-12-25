"""CCL vault — compact on-disk codec lines in the organism state directory.

One atom per line: T|kind|topic|conf|cite
No prose. Reload is parse-only; atoms are rebuilt as citation/index
handles, not as original stimuli.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from skeleton.distributed.galaxy.codec import parse_ccl, render_ccl
from skeleton.organism.caps import live as live_caps
from skeleton.organism.paths import vault_path

CAP = 400


def vault_dir(root: Optional[Path] = None) -> Path:
    return vault_path(root).parent


def dump(mesh, *, root: Optional[Path] = None) -> Dict[str, Any]:
    seen = {}
    for lib in (*mesh.brains.values(), mesh.wiki):
        for atom in lib.all():
            if not atom.superseded_by:
                seen[atom.id] = atom
    cap = int(getattr(live_caps(), "vault", CAP) or CAP)
    atoms = sorted(seen.values(), key=lambda a: a.ts)[-cap:]
    lines = [render_ccl(a) for a in atoms]
    path = vault_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return {"path": str(path), "n": len(lines), "stored_prose": 0}


def load(root: Optional[Path] = None) -> List[Dict[str, str]]:
    path = vault_path(root)
    if root is not None and not path.exists():
        # A caller selecting its own legacy tree can still read its earlier
        # snapshot. Never fall back to a shared package for an implicit root.
        legacy = root / "skeleton" / "acquired" / "galaxy" / "vault.ccl"
        if legacy.is_file() and not legacy.is_symlink() and legacy.resolve().is_relative_to(root.resolve()):
            path = legacy
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(parse_ccl(line))
    return rows
