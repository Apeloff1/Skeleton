"""Exact ACL transport fixtures and a native Windows owner/foreign-rule proof.

The CLI proof is stdlib-only and touches only a new public-fixture directory.
It never reads or changes an installation/account file.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import guarded_operator as operator


_FOREIGN_FIXTURE_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$p = $env:SKL_OPERATOR_ACL_PATH
$sid = New-Object System.Security.Principal.SecurityIdentifier('S-1-1-0')
$acl = [IO.File]::GetAccessControl($p, [System.Security.AccessControl.AccessControlSections]::Access)
$rule = New-Object System.Security.AccessControl.FileSystemAccessRule($sid, 'Read', 'Allow')
$acl.AddAccessRule($rule)
[IO.File]::SetAccessControl($p, $acl)
$observed = Get-Acl -LiteralPath $p
$foreign = @($observed.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]) | Where-Object { $_.IdentityReference.Value -eq 'S-1-1-0' })
if ($foreign.Count -ne 1) { throw 'foreign fixture rule was not independently observed' }
[Console]::Out.Write('foreign-test-rule-present')
'''


def physical_acl_proof(directory):
    if os.name != "nt":
        raise operator.OperatorError("native Windows execution is required for physical ACL proof")
    directory = Path(directory).absolute()
    if directory.exists() or not directory.parent.is_dir() or directory.parent.resolve() != directory.parent:
        raise operator.OperatorError("new ACL proof directory under an existing nonsymlink parent required")
    directory.mkdir(mode=0o700)
    operator.private_path(directory, directory=True, create_acl=True)
    fixture = directory / "public-acl-fixture.txt"
    operator.write_new(fixture, b"public fixture; contains no account credentials\n")
    operator.private_path(fixture, create_acl=True)
    operator.private_path(fixture)
    encoded = base64.b64encode(_FOREIGN_FIXTURE_SCRIPT.encode("utf-16-le")).decode("ascii")
    try:
        observed = subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env={**os.environ, "SKL_OPERATOR_ACL_PATH": str(fixture)}, timeout=30)
        if observed.returncode or observed.stdout.strip() != b"foreign-test-rule-present":
            raise operator.OperatorError("controlled foreign ACL fixture was not observed")
        try:
            operator.private_path(fixture)
        except operator.OperatorError:
            foreign_denied = True
        else:
            raise operator.OperatorError("foreign ACL fixture was incorrectly admitted")
    finally:
        # Restore only this known public fixture, including a failed proof.
        operator.private_path(fixture, create_acl=True)
    operator.private_path(fixture)
    receipt = {"schema": "skeleton.guarded-windows-private-acl-proof.v1",
        "current_user_only_acl_observed": True, "foreign_everyone_read_rule_observed": True,
        "foreign_acl_denied": foreign_denied, "private_fixture_acl_restored": True,
        "installation_or_account_file_touched": False, "installation_qualified": False}
    operator.write_new(directory / "windows-private-acl-proof.json", receipt)
    operator.private_path(directory / "windows-private-acl-proof.json", create_acl=True)
    return receipt


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--proof-directory", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(physical_acl_proof(args.proof_directory), sort_keys=True, indent=2))
        return 0
    except (operator.OperatorError, OSError, ValueError, subprocess.SubprocessError):
        print("Windows ACL proof held; inspect only the retained public fixture directory.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
else:
    import pytest

    def test_fixed_acl_script_uses_utf16_encoded_command_and_environment_path(tmp_path, monkeypatch):
        fixture = tmp_path / "private-fixture.txt"
        fixture.write_text("public fixture")
        calls = []
        def run(command, **options):
            calls.append((command, options))
            return SimpleNamespace(returncode=0, stdout=b"private-current-user", stderr=b"")
        # Replace this module's OS view, preserving pathlib's real POSIX class.
        monkeypatch.setattr(operator, "os", SimpleNamespace(name="nt", environ={"FIXTURE_PRIVATE_ENV": "never-in-argv"}))
        monkeypatch.setattr(operator.subprocess, "run", run)
        assert operator.private_path(fixture) == fixture.absolute()
        command, options = calls[0]
        assert command[:5] == ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand"]
        assert base64.b64decode(command[5]).decode("utf-16-le") == operator._ACL_SCRIPT
        assert options["stdin"] == subprocess.DEVNULL and "input" not in options
        assert options["timeout"] == 30
        assert options["env"]["SKL_OPERATOR_ACL_PATH"] == str(fixture.absolute())
        assert options["env"]["SKL_OPERATOR_ACL_CREATE"] == "0"
        assert str(fixture) not in " ".join(command) and "never-in-argv" not in " ".join(command)
        assert "$ProgressPreference = 'SilentlyContinue'" in operator._ACL_SCRIPT
        assert "New-Object System.Security.AccessControl.FileSecurity" in operator._ACL_SCRIPT
        assert "New-Object System.Security.AccessControl.DirectorySecurity" in operator._ACL_SCRIPT
        assert "[IO.File]::SetAccessControl($p, $acl)" in operator._ACL_SCRIPT
        assert "[IO.Directory]::SetAccessControl($p, $acl)" in operator._ACL_SCRIPT
        assert "Set-Acl" not in operator._ACL_SCRIPT
        assert "SetAudit" not in operator._ACL_SCRIPT and "SetGroup" not in operator._ACL_SCRIPT
        assert "[System.Security.AccessControl.AccessControlSections]::Access" in _FOREIGN_FIXTURE_SCRIPT
        assert "[IO.File]::SetAccessControl($p, $acl)" in _FOREIGN_FIXTURE_SCRIPT
        assert "Set-Acl" not in _FOREIGN_FIXTURE_SCRIPT
        for invariant in ("GetOwner", "AreAccessRulesProtected", "GetAccessRules", "IdentityReference.Value -ne $sid.Value", "ReparsePoint"):
            assert invariant in operator._ACL_SCRIPT

    @pytest.mark.parametrize("result", [
        SimpleNamespace(returncode=0, stdout=b"", stderr=b""),
        SimpleNamespace(returncode=1, stdout=b"", stderr=b"explicit foreign ACL fixture denial"),
        SimpleNamespace(returncode=0, stdout=b"private-current-user-extra", stderr=b""),
    ])
    def test_empty_noop_foreign_or_ambiguous_acl_observation_is_still_denied(tmp_path, monkeypatch, result):
        fixture = tmp_path / "public-fixture.txt"
        fixture.write_text("public fixture")
        monkeypatch.setattr(operator, "os", SimpleNamespace(name="nt", environ={}))
        monkeypatch.setattr(operator.subprocess, "run", lambda *_args, **_options: result)
        with pytest.raises(operator.OperatorError, match="independently established"):
            operator.private_path(fixture)

    @pytest.mark.skipif(os.name != "nt", reason="actual Windows current-user/foreign ACL observation required")
    def test_actual_windows_private_positive_and_foreign_rule_denial(tmp_path):
        receipt = physical_acl_proof(tmp_path / "physical-acl-proof")
        assert receipt["current_user_only_acl_observed"] is True
        assert receipt["foreign_acl_denied"] is True
        assert receipt["private_fixture_acl_restored"] is True
        assert receipt["installation_or_account_file_touched"] is False
