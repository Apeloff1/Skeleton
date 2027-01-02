"""Freeze only the rule modules selected by the staged Jeeves registries."""
import ast
from pathlib import Path

_root = Path(__file__).resolve().parents[3]
_targets = set()
for _registry in ("variants_a", "variants_m"):
    _path = _root / "skeleton" / "jeeves" / "ecosystem" / (_registry + ".py")
    for _node in ast.walk(ast.parse(_path.read_text(encoding="utf-8-sig"))):
        if not (isinstance(_node, ast.Call) and isinstance(_node.func, ast.Name)
                and _node.func.id == "_load"):
            continue
        if (len(_node.args) != 1 or _node.keywords or not isinstance(_node.args[0], ast.Constant)
                or type(_node.args[0].value) is not str):
            raise ValueError("Jeeves selectors must use literal module names")
        _name = _node.args[0].value
        _parts = _name.split(".")
        if (_parts[:3] != ["skeleton", "jeeves", "ecosystem"] or len(_parts) < 4
                or not all(p.isidentifier() for p in _parts) or _name in _targets):
            raise ValueError("Invalid or duplicate Jeeves rule")
        _file = _root.joinpath(*_parts).with_suffix(".py")
        if _file.is_symlink() or not _file.is_file() or not _file.resolve().is_relative_to(_root):
            raise ValueError("Missing or linked Jeeves rule " + _name)
        _targets.add(_name)
if len(_targets) != 7248:
    raise ValueError("Expected all 7248 Jeeves rule variants")
hiddenimports = sorted(_targets)
