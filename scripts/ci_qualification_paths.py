"""Route read-only PR checks from the complete Git change set, including deletions."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ".github/ci/qualification-paths.json"
ROUTER = (REGISTRY, "scripts/ci_qualification_paths.py", ".github/workflows/focused-source.yml")


def selected_checks(root: Path, base: str, head: str, branch: str) -> list[str]:
    if not branch or not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (base, head)):
        raise ValueError("missing PR identity")
    actual = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True, timeout=10)
    if actual.strip() != head:
        raise ValueError("checkout differs from the event head")
    scopes = json.loads((root / REGISTRY).read_text(encoding="utf-8"))
    if not isinstance(scopes, dict) or not scopes:
        raise ValueError("missing source qualifications")
    selected = []
    for name, scope in scopes.items():
        if not re.fullmatch("[a-z0-9_]+", name) or not scope["paths"]:
            raise ValueError("invalid qualification")
        if scope["branches"] and branch not in scope["branches"]:
            continue
        # Use Git glob semantics for * within a name and ** across directories.
        # With no rename coalescing, both the removed and new paths qualify.
        patterns = [":(glob)" + path for path in (*scope["paths"], *ROUTER)]
        result = subprocess.run(
            ["git", "diff", "--quiet", "--no-ext-diff", "--no-renames", f"{base}...{head}", "--", *patterns],
            cwd=root, timeout=20, check=False,
        )
        if result.returncode == 1:
            selected.append(name)
        else:
            result.check_returncode()
    return selected


if __name__ == "__main__":
    checks = selected_checks(ROOT, os.environ["BASE_SHA"], os.environ["HEAD_SHA"], os.environ["GITHUB_BASE_REF"])
    print("selected=" + json.dumps(checks, separators=(",", ":")))
