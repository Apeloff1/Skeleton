"""Include the reviewed, literal expedition policies in each frozen program.

The ten families are implicit namespace packages. Directory walking in a
generic collect-submodules hook can miss them. Only retain policy modules
referenced by the staged resolver, with both scenario and contract present.
"""
import ast
from pathlib import Path
import re

_root = Path(__file__).resolve().parents[3]
_source = _root / "skeleton" / "forge" / "expedition_profiles.py"
_targets = set()
for _call in ast.walk(ast.parse(_source.read_text(encoding="utf-8-sig"))):
    if not (isinstance(_call, ast.Call) and isinstance(_call.func, ast.Name)
            and _call.func.id == "import_module"):
        continue
    if (len(_call.args) != 1 or _call.keywords or not isinstance(_call.args[0], ast.Constant)
            or not isinstance(_call.args[0].value, str)):
        raise ValueError("Expedition imports must be literal")
    _name = _call.args[0].value
    if not re.fullmatch(r"skeleton\.forge\.[a-z_]+_v[12]\.[a-z0-9_]+", _name) or _name in _targets:
        raise ValueError("Unexpected expedition selector")
    _file = _root.joinpath(*_name.split("."))
    for _required in (_file.with_suffix(".py"), _file.parent / "scenarios" / (_file.name + ".json"),
                      _file.parent / "contracts" / (_file.name + ".schema.json")):
        if not _required.is_file() or _required.is_symlink():
            raise ValueError("Incomplete expedition payload")
    _targets.add(_name)
if len(_targets) != 500:
    raise ValueError("Expected all 500 expedition policies")
hiddenimports = sorted(_targets)
