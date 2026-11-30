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


@pytest.mark.parametrize("moment", ["exp_avg", "exp_avg_sq", "step"])
def test_optimizer_rejects_nonfinite_history_with_finite_weights(moment):
    torch = pytest.importorskip("torch")
    parameter = torch.nn.Parameter(torch.tensor([1.0]))
    optimizer = ratchet._fresh_optimizer([parameter], 0.001)
    assert ratchet._optimizer_is_finite(optimizer)
    parameter.grad = torch.ones_like(parameter)
    optimizer.step()
    assert ratchet._optimizer_is_finite(optimizer)
    optimizer.state[parameter][moment].fill_(float("inf"))
    assert bool(torch.isfinite(parameter).all())
    assert not ratchet._optimizer_is_finite(optimizer)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_gradient_gate_rejects_nonfinite_before_clipping(value):
    torch = pytest.importorskip("torch")
    parameter = torch.nn.Parameter(torch.tensor([1.0]))
    parameter.grad = torch.tensor([value])
    assert not ratchet._clip_finite_gradients([parameter])
    assert parameter.item() == 1.0


def test_gradient_gate_requires_at_least_one_gradient():
    torch = pytest.importorskip("torch")
    parameter = torch.nn.Parameter(torch.tensor([1.0]))
    assert not ratchet._clip_finite_gradients([parameter])


def test_gradient_gate_accepts_and_clips_finite_gradient():
    torch = pytest.importorskip("torch")
    parameter = torch.nn.Parameter(torch.tensor([1.0]))
    parameter.grad = torch.tensor([100.0])
    assert ratchet._clip_finite_gradients([parameter])
    assert abs(parameter.grad.item()) <= ratchet.GRAD_CLIP + 1e-6


def test_gradient_gate_rechecks_after_clipping(monkeypatch):
    torch = pytest.importorskip("torch")
    parameter = torch.nn.Parameter(torch.tensor([1.0]))
    parameter.grad = torch.ones_like(parameter)

    def corrupt(parameters, max_norm):
        parameters[0].grad.fill_(float("nan"))
        return torch.tensor(1.0)

    monkeypatch.setattr(torch.nn.utils, "clip_grad_norm_", corrupt)
    assert not ratchet._clip_finite_gradients([parameter])
