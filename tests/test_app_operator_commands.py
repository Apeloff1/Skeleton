"""Exercise the real application dispatch without credentials or running a model."""
import json

import pytest

from skeleton.app.cli import run_app_cli
from skeleton.app.operator_commands import COMMANDS


@pytest.mark.parametrize("group,tool", [(g, t) for g in COMMANDS for t in COMMANDS[g]])
def test_every_operator_has_help_and_requires_exact_outer_consent(group, tool, capsys):
    with pytest.raises(SystemExit) as result:
        run_app_cli([group, tool, "--help"])
    assert result.value.code == 0
    assert "usage:" in capsys.readouterr().out
    assert run_app_cli([group, tool, "--trusted-local-operator", "ignored"]) == 2
    assert "before" in capsys.readouterr().err


def test_list_and_rejection_do_not_load_a_tool(monkeypatch, capsys):
    from skeleton.app import operator_commands
    monkeypatch.setattr(operator_commands, "_owner", lambda *a: pytest.fail("unexpected dispatch"))
    for name in COMMANDS:
        assert run_app_cli([name, "--list"]) == 0
        assert json.loads(capsys.readouterr().out) == COMMANDS[name]
        for options in (["arbitrary.module"], ["--trusted-local-op", next(iter(COMMANDS[name]))]):
            with pytest.raises(SystemExit) as exit_code:
                run_app_cli([name, *options])
            assert exit_code.value.code == 2


def test_source_only_and_owner_boundary(tmp_path, capsys):
    args = ["local-audit", "--trusted-local-operator"]
    assert run_app_cli(args + ["laptop", "--catalog"]) == 0
    assert json.loads(capsys.readouterr().out)
    assert run_app_cli(args + ["trust", "selftest"]) == 0
    assert json.loads(capsys.readouterr().out)["gates"] > 0
    target = tmp_path / "cast.json"
    assert run_app_cli(["studio-tools", "--trusted-local-operator", "npc",
                        "--director-blueprint", "missing", "--output", str(target)]) == 2
    assert "trusted local operator" in capsys.readouterr().err and not target.exists()
