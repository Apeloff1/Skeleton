#!/usr/bin/env python3
"""Validate the small active CI set against archived specialized qualifications.

Archive files deliberately do not run on GitHub Actions; restoring an archived
workflow to .github/workflows is a separate reviewed operation.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

SCHEMA = "skeleton.ci.workflow_tiers.v1"
ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = Path(".github/workflows")
ARCHIVE = Path(".github/workflows-archive")
INDEX = Path("machine/ci_workflow_tiers.json")

# One independently guarded queue-drain lane survives the owner-directed
# backlog pause. Housekeeping and three-hour expiry stay dispatch-only.
SCHEDULED_RECOVERY = frozenset({"queue-drain.yml"})
PAUSED_RECOVERY = frozenset({
    "actions-housekeeping-cli.yml",
    "three-hour-actions-queue-expiry.yml",
})

# Both formerly independent, PR-path-scoped source qualifications execute
# inside the required quality_security lane. Manual workflows remain for
# additional operator evidence, not as a replacement for the required gate.
MANUAL_SOURCE_QUALIFICATIONS = {
    "godot-provenance-source-qualification.yml": (
        "test_godot_provenance_ancestor_custody_20261110.py",
        "test_forge_native_output_custody_20261110.py",
        "test_godot_export_provenance.py",
        "test_godot_export_provenance_negative.py",
        "test_forge_export_quarantine.py",
    ),
    "strict-replay-source-qualification.yml": (
        "test_postmerge_environment_checkpoint_custody.py",
        "test_replay_checkpoint_v6.py",
        "test_environment_replay_admission_bounds.py",
    ),
}


# Each source lane is still required at the exact PR head; they now execute
# through the existing protected Merge Readiness check instead of creating
# 25 independent webhook subscriptions. Keep the registry and caller explicit.
CONSOLIDATED_SOURCE_WORKFLOWS = (
    "backend-literal-lazy-loader-qualification.yml",
    "ci-surface-hold-source-qualification.yml",
    "discourse-job-identity-qualification.yml",
    "draft19-gguf-source-qualification.yml",
    "ecosystem-api-import-qualification.yml",
    "expo-export-content-evidence-qualification.yml",
    "first-install-source-qualification.yml",
    "frontier-cpu-determinism-qualification.yml",
    "galaxy-forge-roundtrip-qualification.yml",
    "gameforge-conductor-b039-qualification.yml",
    "gameforge-eight-native-scene-qualification.yml",
    "gameforge-source-archive-qualification.yml",
    "harbor-patrol-cli-qualification.yml",
    "harbor-studio-source-qualification.yml",
    "jeeves-bounded-canonical-evidence.yml",
    "jeeves-game-builder-quality-qualification.yml",
    "jeeves-integrated-source-qualification.yml",
    "jeeves-laptop-dispatcher-source-tests.yml",
    "jeeves-native-sqlite-source-qualification.yml",
    "mainline-failure-regression-qualification.yml",
    "masterplan-421-dossier-integrity.yml",
    "native-batch-operator-admission-qualification.yml",
    "native-qualification-report-custody.yml",
    "operational-literal-dispatch-qualification.yml",
    "perf-profiler-literal-target-qualification.yml",
)

def events(source: str) -> set[str]:
    """Count inline and block triggers without expanding untrusted YAML."""
    lines = source.splitlines()
    headers = [i for i, line in enumerate(lines)
               if re.match(r"""^(?:on|'on'|"on")\s*:""", line)]
    if len(headers) != 1 or lines[headers[0]] != "on:":
        raise ValueError("workflow must have exactly one multiline 'on:' trigger")
    found: set[str] = set()
    for line in lines[headers[0] + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        if "\t" in line[:len(line) - len(line.lstrip())]:
            raise ValueError("unsupported trigger indentation")
        indent = len(line) - len(line.lstrip(" "))
        if indent > 2:
            if not found:
                raise ValueError("nested trigger data without event")
            continue
        if indent != 2:
            raise ValueError("unsupported trigger indentation")
        match = re.fullmatch(r"""  (?:([a-z_]+)|'([a-z_]+)'|"([a-z_]+)")\s*:(.*)""", line)
        if not match:
            raise ValueError("unsupported trigger entry")
        event = next(value for value in match.groups()[:3] if value is not None)
        if event in found:
            raise ValueError("duplicate workflow event")
        found.add(event)
    if not found:
        raise ValueError("empty workflow trigger inventory")
    return found


MANUAL_MAINTENANCE = frozenset({"expo54-lockfile-repair.yml", "historical-zero-job-canary.yml"})


def self_only_maintenance_trigger(name: str, source: str) -> bool:
    """Both legacy self-change jobs now require a bare manual dispatch."""
    if name not in MANUAL_MAINTENANCE:
        return False
    try:
        if events(source) != {"workflow_dispatch"}:
            return False
    except ValueError:
        return False
    lines = source.splitlines()
    entries = []
    for line in lines[lines.index("on:") + 1:]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if not line[0].isspace():
            break
        entries.append(line.rstrip())
    return entries == ["  workflow_dispatch:"]


def independently_triggered(found: set[str]) -> bool:
    """Count only independent Actions admissions, not manually dispatched or called jobs.

    workflow_call never subscribes to repository events. Its caller consumes
    the existing PR workflow admission, while required native checks still run.
    """
    return bool(found - {"workflow_dispatch", "workflow_call"})


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate registry key: {key}")
        result[key] = value
    return result


def _job_block(workflow: str, job_id: str) -> str:
    match = re.search(r"(?m)^  " + re.escape(job_id) + r":\s*$", workflow)
    if match is None:
        return ""
    following = re.search(r"(?m)^  [A-Za-z0-9_-]+:\s*$", workflow[match.end():])
    return workflow[match.start():match.end() + following.start()] if following else workflow[match.start():]


def audit(root: Path = ROOT) -> list[str]:
    failures: list[str] = []
    try:
        policy = json.loads((root / INDEX).read_text(encoding="utf-8"), object_pairs_hook=_unique_pairs)
    except (OSError, ValueError, UnicodeError) as exc:
        return [f"cannot read CI tier registry: {exc}"]
    if not isinstance(policy, dict) or policy.get("schema") != SCHEMA:
        return ["unrecognized CI tier registry schema"]
    specialised = policy.get("specialized_manual_only")
    core = policy.get("core_automatic_pr")
    reusable = policy.get("required_reusable_workflows")
    consolidated = policy.get("consolidated_required_source_workflows")
    tiers = (specialised, core, reusable)
    if (any(not isinstance(group, list) or not group for group in tiers)
            or any(not isinstance(name, str) or not name.endswith(".yml") or "/" in name
                   for group in tiers for name in group)):
        return ["CI tiers require nonempty sets of plain .yml file names"]
    if (type(consolidated) is not list
            or len(consolidated) != len(CONSOLIDATED_SOURCE_WORKFLOWS)
            or tuple(consolidated) != CONSOLIDATED_SOURCE_WORKFLOWS):
        failures.append("consolidated source registry must preserve all 25 required lanes")
        consolidated = list(CONSOLIDATED_SOURCE_WORKFLOWS)
    scheduled = policy.get("operational_scheduled_non_pr")
    paused = policy.get("operational_paused_manual_only")
    if (type(scheduled) is not list
            or len(scheduled) != len(SCHEDULED_RECOVERY)
            or any(type(name) is not str for name in scheduled)
            or set(scheduled) != SCHEDULED_RECOVERY):
        failures.append("scheduled operational registry must be the exact queue-drain lane")
        scheduled = []
    if (type(paused) is not list
            or len(paused) != len(PAUSED_RECOVERY)
            or any(type(name) is not str for name in paused)
            or set(paused) != PAUSED_RECOVERY):
        failures.append("paused operational registry must contain exactly two manual lanes")
        paused = []
    for name in SCHEDULED_RECOVERY | PAUSED_RECOVERY | MANUAL_MAINTENANCE:
        if not (root / WORKFLOWS / name).is_file():
            failures.append(f"{name}: required operational workflow missing")
    # Do not solve the workflow budget by dropping source custody tests:
    # these exact source qualifications are required within Merge Readiness.
    readiness_source = ""
    try:
        readiness_source = (root / WORKFLOWS / "merge-readiness.yml").read_text(encoding="utf-8")
        required_quality = readiness_source.split("\n  quality_security:\n", 1)[1].split("\n  pr_automation:\n", 1)[0]
    except (OSError, UnicodeError, IndexError) as exc:
        failures.append(f"protected source qualification lane missing ({exc})")
        required_quality = ""
    for name, cases in MANUAL_SOURCE_QUALIFICATIONS.items():
        try:
            source = (root / WORKFLOWS / name).read_text(encoding="utf-8")
            if events(source) != {"workflow_dispatch"}:
                failures.append(f"{name}: source qualification must be manually dispatched, not automatically subscribed")
            # A manually dispatched source suite must never run a caller-
            # selected commit. The platform-owned dispatch SHA is bound to
            # the guarded main ref, checkout and independent concurrency.
            if ("inputs.candidate_sha" in source or
                    re.search(r"(?m)^    inputs\s*:", source)):
                failures.append(f"{name}: manual candidate inputs are forbidden")
            for invariant in (
                "if: github.repository == 'Apeloff1/Skeleton' && github.ref == 'refs/heads/main'",
                'ref: ${{ github.sha }}',
                'CANDIDATE_SHA: ${{ github.sha }}',
                '[[ "$CANDIDATE_SHA" =~ ^[0-9a-f]{40}$ ]]',
                'test "$(git rev-parse HEAD)" = "$CANDIDATE_SHA"',
            ):
                if invariant not in source:
                    failures.append(f"{name}: immutable SHA admission or checkout attestation missing")
            expected_group = (
                "group: " + name.removesuffix("-qualification.yml")
                + "-${{ github.sha }}"
            )
            if (expected_group not in source or "cancel-in-progress: false" not in source):
                failures.append(f"{name}: manual candidate concurrency must preserve independent immutable evidence")
        except (OSError, UnicodeError, ValueError) as exc:
            failures.append(f"{name}: cannot inspect manual source qualification ({exc})")
        for case in cases:
            if case not in required_quality:
                failures.append(f"{name}: required quality gate lost source test {case}")
    # Called source checks must never silently become optional. Every PR
    # source lane is executed by the existing Merge Readiness workflow as a
    # same-commit, read-only reusable workflow, then required by CI/CD.
    for position, name in enumerate(consolidated, 1):
        job_id = f"source_{position:02d}"
        path = root / WORKFLOWS / name
        try:
            child = path.read_text(encoding="utf-8")
            child_events = events(child)
        except (OSError, ValueError, UnicodeError) as exc:
            failures.append(f"{name}: missing consolidated callable source workflow ({type(exc).__name__})")
            continue
        if "workflow_call" not in child_events or independently_triggered(child_events):
            failures.append(f"{name}: consolidated source must be callable without standalone PR/schedule triggers")
        if "permissions:\n  contents: read" not in child or "continue-on-error: true" in child:
            failures.append(f"{name}: consolidated source must retain read-only fail-closed policy")
        group = re.search(r"(?m)^  group:[ \t]*(.+)$", child)
        if (not group or
                ("github.event.pull_request.number" in group.group(1)
                 and not any(fallback in group.group(1)
                             for fallback in ("|| github.sha", "|| github.ref", "|| github.run_id")))):
            failures.append(f"{name}: consolidated source concurrency needs an immutable fallback")
        call = _job_block(readiness_source, job_id)
        if not call:
            failures.append(f"{name}: missing mandatory consolidated source caller {job_id}")
            continue
        call_lines = [line for line in call.splitlines() if not line.lstrip().startswith("#")]
        if (f"    uses: ./.github/workflows/{name}" not in call_lines
                or "    if: ${{ github.event_name == 'pull_request' && !github.event.pull_request.draft && github.event.action != 'converted_to_draft' && github.event.action != 'closed' || github.event_name == 'push' || github.event_name == 'workflow_dispatch' }}" not in call_lines
                or "    permissions:\n      contents: read" not in "\n".join(call_lines)
                or any(re.match(r"^    (?:continue-on-error|secrets|with):", line) for line in call_lines)):
            failures.append(f"{name}: consolidated source caller is not exact-head, read-only and required")
    gate = _job_block(readiness_source, "source_qualification_gate")
    ci = _job_block(readiness_source, "ci")
    summary = _job_block(readiness_source, "readiness")
    expected_jobs = {f"source_{i:02d}" for i in range(1, len(consolidated) + 1)}
    actual_jobs = set(re.findall(r"(?m)^      - (source_[0-9]+)$", gate))
    if actual_jobs != expected_jobs:
        failures.append("required consolidated source gate dependency missing or unexpected")
    if ("SOURCE_RESULTS: ${{ toJSON(needs) }}" not in gate
            or 'item.get("result") != "success"' not in gate
            or "set(observed) != expected" not in gate
            or "'source qualification gates incomplete/failed" not in gate
            or "needs: source_qualification_gate" not in ci
            or "needs.source_qualification_gate.result == 'success'" not in ci
            or "      - source_qualification_gate\n" not in summary
            or "needs.source_qualification_gate.result" not in summary):
        failures.append("required CI/CD lane lost fail-closed consolidated source qualification")
    if ("python -m pytest -q" not in required_quality
            or "python -m unittest discover" not in required_quality
            or "python -m compileall -q" not in required_quality
            or "continue-on-error: true" in required_quality):
        failures.append("protected source qualification steps must compile, execute and fail closed")

    names = specialised + core + reusable + scheduled + paused + consolidated
    if len(set(names)) != len(names):
        return ["workflow cannot belong to multiple CI tiers"]
    rules = policy.get("release_rules")
    if not isinstance(rules, dict) or not rules or any(x is not True for x in rules.values()):
        failures.append("release rules must preserve explicit qualification")
    active = sorted((root / WORKFLOWS).glob("*.yml"))
    active += sorted((root / WORKFLOWS).glob("*.yaml"))
    if not active:
        failures.append("unexpected active workflow count: 0")
    # Count every independently triggered workflow except the one independently
    # guarded queue-drain recovery lane. All paused writers remain manual.
    automatic = 0
    for path in active:
        try:
            source = path.read_text(encoding="utf-8")
            found = events(source)
        except (OSError, UnicodeError, ValueError) as exc:
            failures.append(
                f"{path.name}: cannot inspect active workflow ({exc})"
            )
            continue
        if path.name in MANUAL_MAINTENANCE and not self_only_maintenance_trigger(path.name, source):
            failures.append(f"{path.name}: legacy maintenance must stay manual without inputs")
        if path.name == "queue-drain.yml":
            source = path.read_text(encoding="utf-8")
            if (found != {"workflow_dispatch", "schedule", "push"}
                    or not re.search(
                        r"(?m)^  push:\n    branches: \[main\]\n    paths: \['\.github/workflows/queue-drain\.yml'\]$", source
                    )
                    or not re.search(r"(?m)^permissions: \{\}$", source)):
                failures.append(f"{path.name}: operational-only trigger or permission drift")
            continue
        if path.name in PAUSED_RECOVERY:
            source = path.read_text(encoding="utf-8")
            if (found != {"workflow_dispatch"}
                    or not re.search(r"(?m)^permissions: \{\}$", source)):
                failures.append(f"{path.name}: paused workflow gained automatic admission or permissions")
            continue
        if independently_triggered(found):
            automatic += 1
    if automatic > 20:
        failures.append(f"unexpected active workflow count: {automatic}")
    for name in specialised:
        path = root / ARCHIVE / name
        if (root / WORKFLOWS / name).exists():
            failures.append(f"{name}: specialist unexpectedly active")
        try:
            source = path.read_text(encoding="utf-8")
            label = re.search(r"^name:\s*(.+?)\s*$", source, re.MULTILINE)
            if not label or "[Specialized]" not in label.group(1):
                failures.append(f"{name}: missing [Specialized] tag")
            found = events(source)
            if found != {"workflow_dispatch"}:
                failures.append(f"{name}: archived specialist must retain manual-only definition; got {sorted(found)}")
        except (OSError, UnicodeError, ValueError) as exc:
            failures.append(f"{name}: cannot inspect archived specialist ({exc})")
    for name in reusable:
        try:
            found = events((root / WORKFLOWS / name).read_text(encoding="utf-8"))
            if found != {"workflow_call", "workflow_dispatch"}:
                failures.append(
                    f"{name}: required reusable workflow must be callable and manually dispatchable, "
                    f"without standalone push/PR triggers; got {sorted(found)}"
                )
        except (OSError, UnicodeError, ValueError) as exc:
            failures.append(f"{name}: cannot inspect required reusable workflow ({exc})")
        try:
            archived = (root / ARCHIVE / name).read_text(encoding="utf-8")
            if events(archived) != {"workflow_dispatch"}:
                failures.append(f"{name}: archived predecessor must remain dispatch-only")
        except (OSError, UnicodeError, ValueError) as exc:
            failures.append(f"{name}: missing archived reusable predecessor ({exc})")
    for name in core:
        try:
            found = events((root / WORKFLOWS / name).read_text(encoding="utf-8"))
            if "pull_request" not in found:
                failures.append(f"{name}: core PR trigger missing")
        except (OSError, UnicodeError, ValueError) as exc:
            failures.append(f"{name}: cannot inspect active gate ({exc})")
    try:
        readiness = (root / WORKFLOWS / "merge-readiness.yml").read_text(encoding="utf-8")
        if ("name: Merge Readiness" not in readiness
                or "python -m compileall -q skeleton" not in readiness
                or "  pull_request:" not in readiness):
            failures.append("fast Merge Readiness smoke contract missing")
        for name in reusable:
            if f"uses: ./.github/workflows/{name}" not in readiness:
                failures.append(f"{name}: required reusable workflow not called by Merge Readiness")
    except (OSError, UnicodeError) as exc:
        failures.append(f"Merge Readiness missing ({exc})")
    try:
        backend = (root / WORKFLOWS / "backend-quality.yml").read_text(encoding="utf-8")
        # Backend Quality declares defaults.run.working-directory: backend.
        # Scanner commands are correctly relative to that working directory;
        # require the actual invocations rather than impossible backend/backend paths.
        for required in (
            "python scripts/check_ci_workflow_tiers.py",
            "python scripts/check_workflow_permissions.py",
            "python scripts/check_repository_python_sast.py",
            "python scripts/check_malware_iocs.py",
        ):
            if required not in backend:
                failures.append(f"Backend Quality missing scan: {required}")
        for name in (
            "Jeeves game development, fidelity and continuous production contracts",
            "Security, provider-chaos, and developer-tooling adversarial regression tests",
        ):
            if not re.search(
                r"^      - name: " + re.escape(name)
                + r"\n        if: .*github\.event_name == 'workflow_dispatch'",
                backend, re.MULTILINE,
            ):
                failures.append(f"Backend Quality must dispatch deep suite: {name}")
    except (OSError, UnicodeError) as exc:
        failures.append(f"Backend Quality missing ({exc})")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    problems = audit(args.root)
    for problem in problems:
        print("CI TIER ERROR:", problem)
    if problems:
        return 1
    print("CI tiers: compact active PR gates and offline archived specialists verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
