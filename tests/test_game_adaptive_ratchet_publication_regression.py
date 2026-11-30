"""Regression coverage for adaptive training persistence and accounting."""
import pytest

from skeleton.ai.runtime.inference import game_adaptive_ratchet as ratchet


def test_interrupted_publication_preserves_previous_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.pt"
    path.write_bytes(b"previous")

    def interrupted(handle):
        handle.write(b"incomplete")
        raise OSError("simulated write interruption")

    with pytest.raises(OSError, match="simulated write interruption"):
        ratchet._atomic_publish(path, interrupted)
    assert path.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_publication_replaces_complete_file(tmp_path):
    path = tmp_path / "status.json"
    ratchet._atomic_text(path, "previous")
    ratchet._atomic_text(path, "complete")
    assert path.read_text(encoding="utf-8") == "complete"
    assert list(tmp_path.iterdir()) == [path]


def test_rejection_window_adapts_scale_and_restores_history():
    gate = ratchet.AdaptiveRatchet()
    scores = {"track": 1.0}
    for _ in range(16):
        assert not gate.observe(scores, scores)
    assert gate.rejects == 16
    assert gate.accepts == 0
    assert gate.scale < 1.0
    restored = ratchet.AdaptiveRatchet()
    ratchet._restore_ratchet(restored, {"ratchet": gate.snapshot()})
    assert restored.snapshot() == gate.snapshot()
    assert restored.observe(scores, {"track": 0.9})
    assert restored.accepts == 1
    assert restored.stall == 0
