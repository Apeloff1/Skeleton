"""Local deployment operator helpers; never imported by a consumer runtime."""
from __future__ import annotations

from contextlib import contextmanager
import base64
import json
import math
import os
from pathlib import Path
import stat
import subprocess


class OperatorError(RuntimeError):
    """A concrete installation observation is absent or contradicts custody."""


def closed_json(raw: bytes, *, maximum=262144):
    if not 0 < len(raw) <= maximum:
        raise OperatorError("bounded JSON input required")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise OperatorError("duplicate JSON field denied")
            result[key] = value
        return result
    def constant(_):
        raise OperatorError("nonfinite JSON value denied")
    def finite(number):
        value = float(number)
        if not math.isfinite(value):
            raise OperatorError("nonfinite JSON value denied")
        return value
    try:
        value = json.loads(raw.decode("utf-8", "strict"), object_pairs_hook=unique, parse_constant=constant, parse_float=finite)
    except (ValueError, UnicodeError, RecursionError):
        raise OperatorError("invalid JSON input") from None
    if type(value) is not dict:
        raise OperatorError("JSON object required")
    return value


def read_bounded(path, *, maximum=262144):
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(descriptor, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= maximum:
            raise OperatorError("bounded regular input file required")
        value = source.read(maximum + 1)
    if len(value) != info.st_size:
        raise OperatorError("input file changed during bounded read")
    return value


def write_new(path, value):
    raw = value if type(value) is bytes else (json.dumps(value, sort_keys=True, indent=2, allow_nan=False) + "\n").encode()
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(descriptor, "wb") as output:
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())


# The path is passed through one explicit environment variable, never shell
# interpolation. ACL inspection is independent of chmod/st_uid on Windows.
_ACL_SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$p = $env:SKL_OPERATOR_ACL_PATH
$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$item = Get-Item -Force -LiteralPath $p
if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'linked custody denied' }
if ($env:SKL_OPERATOR_ACL_CREATE -eq '1') {
  # Fresh descriptors modify only Owner/Access; existing SACL/group remain
  # untouched and no SeSecurityPrivilege or elevation is requested.
  $acl = if ($item.PSIsContainer) {
    New-Object System.Security.AccessControl.DirectorySecurity
  } else {
    New-Object System.Security.AccessControl.FileSecurity
  }
  $acl.SetAccessRuleProtection($true, $false)
  $acl.SetOwner($sid)
  $inherit = if ($item.PSIsContainer) { 'ContainerInherit,ObjectInherit' } else { 'None' }
  $rule = New-Object System.Security.AccessControl.FileSystemAccessRule($sid, 'FullControl', $inherit, 'None', 'Allow')
  $acl.AddAccessRule($rule)
  if ($item.PSIsContainer) {
    [IO.Directory]::SetAccessControl($p, $acl)
  } else {
    [IO.File]::SetAccessControl($p, $acl)
  }
}
$observed = Get-Acl -LiteralPath $p
if ($observed.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -ne $sid.Value) { throw 'foreign owner' }
if (-not $observed.AreAccessRulesProtected -and $item.PSIsContainer) { throw 'inherited root ACL' }
$rules = @($observed.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier]))
if ($rules.Count -eq 0) { throw 'missing ACL' }
foreach ($rule in $rules) {
  if ($rule.IdentityReference.Value -ne $sid.Value -or $rule.AccessControlType -ne 'Allow') { throw 'nonprivate ACL' }
}
[Console]::Out.Write('private-current-user')
'''


def private_path(path, *, directory=False, create_acl=False):
    path = Path(path).absolute()
    if path.resolve() != path or any(part.is_symlink() for part in (path, *path.parents)):
        raise OperatorError("linked operator custody denied")
    info = path.lstat()
    if directory and not stat.S_ISDIR(info.st_mode) or not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
        raise OperatorError("regular private operator custody required")
    if os.name == "nt":
        env = {**os.environ, "SKL_OPERATOR_ACL_PATH": str(path), "SKL_OPERATOR_ACL_CREATE": "1" if create_acl else "0"}
        # Windows PowerShell 5.1 can accept multiline stdin with exit zero
        # without executing it. Encode only this fixed public script; paths and
        # all private values remain outside argv in the existing environment.
        encoded = base64.b64encode(_ACL_SCRIPT.encode("utf-16-le")).decode("ascii")
        result = subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=30)
        if result.returncode or result.stdout.strip() != b"private-current-user":
            raise OperatorError("current-user-only Windows ACL could not be independently established")
    elif info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600):
        raise OperatorError("owner-only POSIX operator custody required")
    return path


@contextmanager
def installation_lock(root, nonce):
    """OS-backed exclusive operator coordination; never a runtime writer lease."""
    path = Path(root) / "operator.lock"
    if not path.exists():
        try:
            write_new(path, (nonce + "\n").encode())
            private_path(path, create_acl=os.name == "nt")
        except FileExistsError:
            pass
    private_path(path)
    if path.read_bytes() != (nonce + "\n").encode():
        raise OperatorError("operator coordination identity differs")
    with path.open("r+b", buffering=0) as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise OperatorError("this exact installation already has an active operator") from None
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
