"""Regressions for runtime NameError/AttributeError paths found by the Ruff floor.

Each test exercises a code path that crashed on main (4ac4c585f6) with a
NameError or AttributeError instead of its intended, fail-closed behaviour.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from skeleton.ai.runtime.inference.llama_cpp import LlamaCppConfig
from skeleton.app import offline_http, windows_first_install
from skeleton.app.offline_http import OfflineHTTPError


def test_llama_config_declares_split_gguf_shard_pins() -> None:
    # LlamaCppModel reads config.model_shard_sha256 at the spawn boundary.
    config = LlamaCppConfig(executable="llama-cli", model_path="local.gguf")
    assert config.model_shard_sha256 == ()


def test_review_controls_accept_defaults_and_bounded_nonce() -> None:
    assert offline_http._review_controls({}) == (False, None, False)
    assert offline_http._review_controls(
        {"again": True, "nonce": "retry-1", "reauthorize": True}
    ) == (True, "retry-1", True)


@pytest.mark.parametrize(
    "body",
    [
        {"again": "yes"},
        {"reauthorize": 1},
        {"nonce": ""},
        {"nonce": "   "},
        {"nonce": "x" * 129},
        {"nonce": "bad\nnonce"},
        {"nonce": 7},
    ],
)
def test_review_controls_reject_malformed_flags(body: dict) -> None:
    with pytest.raises(OfflineHTTPError) as caught:
        offline_http._review_controls(body)
    assert caught.value.status == 400


def test_offline_http_application_rejects_multihop_without_ranker() -> None:
    class _Backend:
        model_id = "fixture"

    with pytest.raises(OfflineHTTPError, match="multi-hop"):
        offline_http.OfflineHTTPApplication(
            _Backend(), ":memory:", token="t" * 40, semantic_multihop=True
        )
    with pytest.raises(OfflineHTTPError, match="multi-hop"):
        offline_http.OfflineHTTPApplication(
            _Backend(), ":memory:", token="t" * 40, semantic_multihop="yes"
        )


def test_first_install_error_reports_message_and_remediation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(windows_first_install, "find_godot", lambda: None)
    project = tmp_path / "game"
    project.mkdir()
    assert windows_first_install.main(["play", str(project)]) == 2
    err = capsys.readouterr().err
    assert "ERROR: Godot not found" in err
    assert "fix: Re-run bootstrap.ps1" in err

    assert windows_first_install.main(["--json", "play", str(project)]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"] == "Godot not found"
    assert payload["remediation"].startswith("Re-run bootstrap.ps1")
