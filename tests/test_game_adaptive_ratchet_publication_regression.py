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


def test_ledger_retry_after_intervening_cycle(tmp_path):
    import json

    path = tmp_path / "cycles.json"
    first = {
        "schema": ratchet.SCHEMA,
        "bytes_trained": 10,
        "cycle_start": 0,
        "cycle_bytes": 10,
        "goal": 10,
        "official_tracks": {"track": 1.0},
        "torch_best_tracks": {"track": 1.0},
        "ratchet": {},
        "model_digest": "first",
        "seconds": 1.0,
    }
    second = dict(first, bytes_trained=20, cycle_start=10, goal=20,
                  model_digest="second")
    ratchet._append_ledger(path, first)
    ratchet._append_ledger(path, second)
    ratchet._append_ledger(path, dict(first, seconds=2.0))
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert [row["model_digest"] for row in rows] == ["first", "second"]
    assert rows[0]["seconds"] == 2.0


def test_ledger_distinguishes_cycles_with_same_model_and_byte_count(tmp_path):
    import json

    path = tmp_path / "cycles.json"
    receipt = {
        "schema": ratchet.SCHEMA,
        "bytes_trained": 10,
        "cycle_start": 0,
        "cycle_bytes": 10,
        "goal": 10,
        "official_tracks": {},
        "torch_best_tracks": {},
        "ratchet": {},
        "model_digest": "unchanged",
        "seconds": 1.0,
    }
    ratchet._append_ledger(path, receipt)
    ratchet._append_ledger(path, dict(receipt, cycle_start=10, cycle_bytes=0, goal=20))
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert [row["goal"] for row in rows] == [10, 20]


def test_concurrent_ledger_writers_preserve_all_cycles(tmp_path):
    import json
    from concurrent.futures import ThreadPoolExecutor

    path = tmp_path / "cycles.json"

    def publish(index):
        ratchet._append_ledger(path, {
            "schema": ratchet.SCHEMA,
            "bytes_trained": index + 1,
            "cycle_start": index,
            "cycle_bytes": 1,
            "goal": index + 1,
            "official_tracks": {},
            "torch_best_tracks": {},
            "ratchet": {},
            "model_digest": str(index),
            "seconds": 1.0,
        })

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(publish, range(32)))
    rows = json.loads(path.read_text(encoding="utf-8"))
    assert len(rows) == 32
    assert {row["model_digest"] for row in rows} == {str(i) for i in range(32)}


def test_ledger_lock_released_after_invalid_json(tmp_path):
    path = tmp_path / "cycles.json"
    path.write_text("invalid", encoding="utf-8")
    with pytest.raises(ValueError):
        ratchet._append_ledger(path, {})
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(KeyError):
        ratchet._append_ledger(path, {})


@pytest.mark.parametrize("before,after", [
    (1.0, float("nan")),
    (1.0, float("inf")),
    (1.0, -float("inf")),
    (float("inf"), 1.0),
    (-float("inf"), 1.0),
])
def test_ratchet_never_accepts_nonfinite_track_scores(before, after):
    gate = ratchet.AdaptiveRatchet()
    assert not gate.observe({"track": before}, {"track": after})
    assert gate.accepts == 0
    assert gate.rejects == 1


def test_replace_failure_preserves_previous_publication(tmp_path, monkeypatch):
    path = tmp_path / "checkpoint.pt"
    path.write_bytes(b"previous")

    def fail_replace(source, target):
        raise OSError("simulated replacement failure")

    monkeypatch.setattr(ratchet.os, "replace", fail_replace)
    with pytest.raises(OSError, match="replacement failure"):
        ratchet._atomic_publish(path, lambda handle: handle.write(b"complete"))
    assert path.read_bytes() == b"previous"
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("training", [False, True])
def test_scoring_failure_restores_original_training_mode(monkeypatch, training):
    from contextlib import nullcontext
    from types import SimpleNamespace

    model = SimpleNamespace(training=training)
    model.eval = lambda: setattr(model, "training", False)
    model.train = lambda mode=True: setattr(model, "training", mode)
    monkeypatch.setattr(ratchet, "_require_torch", lambda: None)
    monkeypatch.setattr(ratchet, "torch", SimpleNamespace(no_grad=nullcontext))

    def fail_score(*args, **kwargs):
        raise RuntimeError("scoring interrupted")

    monkeypatch.setattr(ratchet, "_batch_loss", fail_score)
    with pytest.raises(RuntimeError, match="scoring interrupted"):
        ratchet._scores(model, {"track": ("text",)})
    assert model.training is training


def test_interrupted_maximal_candidate_restores_accepted_weights(monkeypatch):
    from types import SimpleNamespace

    class Value:
        def __init__(self, value):
            self.value = value

        def detach(self):
            return self

        def cpu(self):
            return self

        def clone(self):
            return Value(self.value)

    class Model:
        def __init__(self):
            self.weight = Value("accepted")

        def state_dict(self):
            return {"weight": self.weight}

        def load_state_dict(self, state):
            self.weight = state["weight"].clone()

    model = Model()
    monkeypatch.setattr(ratchet, "_pin", lambda model: None)
    monkeypatch.setattr(ratchet, "_fresh_optimizer", lambda *args: object())

    def interrupted_update(model, *args):
        model.weight = Value("partial update")
        raise RuntimeError("candidate interrupted")

    monkeypatch.setattr(ratchet, "_prediction_loss", interrupted_update)
    stream = SimpleNamespace(next_from=lambda domain: ("text", ()))
    with pytest.raises(RuntimeError, match="candidate interrupted"):
        ratchet._maximal_round(
            model, [], peak_lr=0.001, groups={"one": ("domain",)},
            stream=stream, source_docs=1, modes=("uniform",),
            best_scores={"track": 1.0}, tracks={"track": ("held",)},
        )
    assert model.weight.value == "accepted"


@pytest.mark.parametrize("additional", [1.5, "1", True])
def test_invalid_additional_byte_budget_fails_before_checkpoint_creation(tmp_path, additional):
    root = tmp_path / "training"
    with pytest.raises(ValueError, match="additional_bytes"):
        ratchet.train_budget(budget_bytes=1, additional_bytes=additional, checkpoint_dir=root)
    assert not root.exists()


@pytest.mark.parametrize("field", ["margin", "slack", "scale", "ceiling"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, 0.0])
def test_corrupt_saved_ratchet_rejected_before_gate_mutation(field, value):
    gate = ratchet.AdaptiveRatchet()
    previous = gate.snapshot()
    saved = dict(previous, **{field: value}, accepts=99)
    with pytest.raises(ValueError, match="positive and finite"):
        ratchet._restore_ratchet(gate, {"ratchet": saved})
    assert gate.snapshot() == previous


@pytest.mark.parametrize("saved", [
    {"accepts": -1},
    {"stall": -1},
    {"steps_since_adapt": -1},
    {"recent": [0, 2]},
    {"recent": "01"},
])
def test_corrupt_saved_ratchet_counters_and_history_rejected(saved):
    gate = ratchet.AdaptiveRatchet()
    previous = gate.snapshot()
    with pytest.raises(ValueError):
        ratchet._restore_ratchet(gate, {"ratchet": saved})
    assert gate.snapshot() == previous


@pytest.mark.parametrize("field", ["best_state", "model"])
def test_nonfinite_checkpoint_weights_rejected_without_replacing_checkpoint(tmp_path, monkeypatch, field):
    torch = pytest.importorskip("torch")
    monkeypatch.setattr(ratchet, "track_holdouts", lambda: {"track": ("held",)})
    monkeypatch.setattr(ratchet, "_scores", lambda *args: {"track": 1.0})
    root = tmp_path / "training"
    root.mkdir()
    model = ratchet.ByteRNN(2)
    parameters = [parameter for parameter in model.parameters() if parameter.requires_grad]
    accepted = {name: value.detach().clone() for name, value in model.state_dict().items()}
    saved = {
        "hidden": 2,
        "model": {name: value.clone() for name, value in accepted.items()},
        "best_state": {name: value.clone() for name, value in accepted.items()},
        "optimizer": ratchet._fresh_optimizer(parameters, 0.001).state_dict(),
        "bytes_done": 1,
        "goal": 1,
        "ratchet": ratchet.AdaptiveRatchet().snapshot(),
    }
    saved[field]["out.bias"][0] = float("nan")
    checkpoint = root / "checkpoint.pt"
    torch.save(saved, checkpoint)
    previous = checkpoint.read_bytes()
    with pytest.raises(ValueError, match="non-finite .* weights"):
        ratchet.train_budget(budget_bytes=1, checkpoint_dir=root, hidden=2)
    assert checkpoint.read_bytes() == previous
    assert sorted(path.name for path in root.iterdir()) == ["checkpoint.pt"]
