"""Exercise the PR dispatcher and the actual required-check summary."""

import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

from scripts.ci_qualification_paths import REGISTRY, selected_checks

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"


def _workflow(name):
    return yaml.load((WORKFLOWS / name).read_text(encoding="utf-8"), Loader=yaml.BaseLoader)


def test_focused_workflows_are_read_only_callable_and_covered():
    scopes = json.loads((ROOT / REGISTRY).read_text(encoding="utf-8"))
    dispatcher = _workflow("focused-source.yml")
    assert dispatcher["permissions"] == {"contents": "read"}
    assert set(dispatcher["on"]) == {"pull_request"}
    assert len(scopes) == 18
    assert set(dispatcher["jobs"]) == {"scope", *scopes}
    for name, scope in scopes.items():
        caller = dispatcher["jobs"][name]
        file = name.replace("_", "-") + ".yml"
        assert caller["uses"] == "./.github/workflows/" + file
        assert caller["needs"] == "scope"
        assert f"contains(fromJSON(needs.scope.outputs.selected), '{name}')" in caller["if"]
        assert set(caller) == {"uses", "needs", "if"}
        child = _workflow(file)
        assert child["permissions"] == {"contents": "read"}
        assert "workflow_call" in child["on"] and "pull_request" not in child["on"]
        assert scope["paths"]
    for name, job in (("draft19_gguf_source_qualification", "source_04"),
                      ("first_install_source_qualification", "source_07")):
        focused = dispatcher["jobs"][name]
        assert "github.base_ref != 'main' || github.event.pull_request.draft" in focused["if"]
        assert _workflow("merge-readiness.yml")["jobs"][job]["uses"] == focused["uses"]


def test_real_git_diff_tracks_rename_deletion_branch_and_large_pr(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True, timeout=15).strip()

    def commit():
        git("add", ".")
        git("-c", "user.name=Check", "-c", "user.email=check@example.org", "commit", "-qm", "fixture")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    registry = tmp_path / REGISTRY
    registry.parent.mkdir(parents=True)
    registry.write_bytes((ROOT / REGISTRY).read_bytes())
    original = tmp_path / "backend/core/engine_client.py"
    original.parent.mkdir(parents=True)
    original.write_text("old")
    removed = tmp_path / "frontend/src/features/Jeeves/deep/view.ts"
    removed.parent.mkdir(parents=True)
    removed.write_text("old")
    base = commit()
    for i in range(305):
        (tmp_path / f"a {i}").touch()
    dest = tmp_path / "tests/test_game_frontier_authoring.py"
    dest.parent.mkdir()
    (tmp_path / "tests/test_consumer_first_install_stress.py").touch()
    original.rename(dest)
    removed.unlink()
    head = commit()
    for branch in ("main", "integration/other"):
        selected = selected_checks(tmp_path, base, head, branch)
        assert "engine_transport_source_qualification" in selected
        assert "dragon_hoarder_qualification" in selected
        assert "first_install_source_qualification" in selected
        assert "game_frontier_recovered_source_qualification" in selected
        assert ("game_frontier_validation" in selected) == (branch == "main")
    assert not selected_checks(tmp_path, head, head, "main")
    with pytest.raises(ValueError):
        selected_checks(tmp_path, base, base, "main")
    with pytest.raises(ValueError):
        selected_checks(tmp_path, "--all", head, "main")
    with pytest.raises(subprocess.CalledProcessError):
        selected_checks(tmp_path, "0" * 40, head, "main")


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "pull_request"])
@pytest.mark.parametrize("source", ["success", "skipped", "cancelled", "failure"])
def test_required_summary_rejects_incomplete_source_on_every_event(tmp_path, event, source):
    step = _workflow("merge-readiness.yml")["jobs"]["readiness"]["steps"][0]
    code = step["run"].split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    summary = tmp_path / "summary"
    env = {key: "success" for key in step["env"]}
    env.update(GITHUB_STEP_SUMMARY=str(summary), SOURCE_EVENT=event, SOURCE_QUALIFICATION_RESULT=source)
    result = subprocess.run([sys.executable, "-I", "-"], input=code, text=True, env=env,
                            capture_output=True, timeout=10, check=False)
    assert (result.returncode == 0) == (source == "success"), result.stderr
    report = summary.read_text()
    assert f"| `source_qualification_gate` | `{source}` |" in report
    assert ("**NOT READY:**" in report) == (source != "success")
    assert ("cannot substitute for a PR head check" in report) == (event != "pull_request")
