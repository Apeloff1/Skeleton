"""The explicit full manifest option includes both trees and single backend files."""
from __future__ import annotations

import json

import pytest

from scripts import reconcile_ai_tree_source_pins as pins


def test_all_mappings_include_backend_without_weakening_the_baseline(tmp_path, monkeypatch):
    old, new = "1" * 40, "2" * 40
    rows = [
        {"id": key, "source": "skeleton/" + key, "source_git_object_sha": old}
        for key in sorted(pins.INTEGRATED_SOURCE_PIN_IDS)
    ]
    rows.append({"id": "additional", "source": "backend/core/game.py", "source_git_object_sha": new})
    path = tmp_path / pins.MANIFEST
    path.parent.mkdir()
    path.write_text(json.dumps({"mappings": rows}, indent=2))
    monkeypatch.setattr(pins, "_git", lambda *args: old)
    assert pins.main(["--check"], root=tmp_path) == 0
    assert pins.main(["--check", "--all-mappings"], root=tmp_path) == 1
    assert pins.main(["--write", "--all-mappings"], root=tmp_path) == 0
    assert json.loads(path.read_text())["mappings"][-1]["source_git_object_sha"] == old
    assert pins.main(["--check", "--all-mappings"], root=tmp_path) == 0
    path.write_text(json.dumps({"mappings": rows[1:]}))
    assert pins.main(["--all-mappings"], root=tmp_path) == 2


@pytest.mark.parametrize("source", ["skeleton/ai/owner.py", "backend/../other", "unrelated/p.py", "backend/.git"])
def test_reject_self_pins_and_noncanonical_sources(source):
    with pytest.raises(pins.SourcePinError):
        pins.compare_pins({"mappings": [{"id": "additional", "source": source, "source_git_object_sha": "a"*40}]},
                          lambda *_: "a"*40, ids=frozenset({"additional"}))
