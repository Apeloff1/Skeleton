"""Only three exact, public source lines in the original commits are exempt."""

import re
from pathlib import Path

import pytest

try:
    import tomllib
except ImportError:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
DIGEST = "be50c3628f2bf5bb5e3a7f17b1f74611" "b2561a3a27eeab05e5aa30f411572037"
TOKENIZER_LINE = f'TOKENIZER_SHA256 = "{DIGEST}"'
CASES = [
    (
        "9d1b4f677286165737845c11051d0eea179819fd",
        "backend/services/guarded_bootstrap.py",
        "    private_key" + ": Ed25519PrivateKey = field(repr=False)",
    ),
    ("1bec8073f430a03176de7e012ecb3203d2705588", "skeleton/memory/local_embeddings.py", TOKENIZER_LINE),
    ("961dcd0fc9ea58eb5b55c16b2a8432760e227e6f", "skeleton/ai/runtime/memory/local_embeddings.py", TOKENIZER_LINE),
]


@pytest.mark.parametrize("commit,path,line", CASES)
def test_guarded_exceptions_require_original_commit_and_exact_file_and_line(commit, path, line):
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text(encoding="utf-8"))
    assert config["extend"]["useDefault"] is True
    assert commit not in config.get("allowlist", {}).get("commits", [])
    (rule,) = (rule for rule in config["rules"] if rule["id"] == "generic-api-key")
    (entry,) = (item for item in rule["allowlists"] if commit in item.get("commits", []))
    assert entry["condition"] == "AND" and entry["regexTarget"] == "line"
    assert entry["commits"] == [commit]
    assert entry["paths"] == ["^" + re.escape(path) + "$"]
    (pattern,) = entry["regexes"]
    # Gitleaks 8.24 includes the preceding newline except at a fragment start.
    assert re.search(pattern, line) and re.search(pattern, "\n" + line)
    for changed in ("other_" + line, line + " # additional input", line[:-2] + "a" + line[-1], line + "\nanother"):
        assert not re.search(pattern, changed)
