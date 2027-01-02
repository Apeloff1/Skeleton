"""A production job's inputs and waste must debit one inventory together."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from skeleton.economy.gameplay.save import load, save
from skeleton.economy.gameplay.tests.conftest import build_econ
from skeleton.simulation.economy.sim import EconomySimError


@pytest.mark.parametrize("last", [
    ("craft_loss", "ore", 4),  # affordable alone, overdrawn across both sinks
    ("craft_input", "ore", 4),
    ("craft_loss", "missing", 1),
    ("craft_loss", "ore", 0),
    ("craft_loss", "ore", -1),
    ("craft_loss", "ore", True),
    ("craft_loss", "ore", 1.5),
    ("vendor", "ore", 1),
    ("trade", "ore", 1),
    ("move", "ore", 1),
    ("", "ore", 1),
    ("craft_loss", "ore"),
    ("craft_loss", "ore", 1, "unexpected"),
    None,
])
def test_late_refusal_preserves_inventory_binding_and_item_ledgers(econ, last):
    econ.grant_items("ore_vein", "ana", "ore", 5)
    econ.grant_items("forage", "ana", "herb", 1)
    econ.bind("ana", "herb")
    before = save(econ)
    with pytest.raises(EconomySimError):
        econ.consume_items_batch("ana", [
            ("craft_input", "herb", 1), ("craft_input", "ore", 2), last,
        ])
    assert save(econ) == before


def test_stream_failure_cannot_commit_a_prefix(econ):
    econ.grant_items("ore_vein", "ana", "ore", 1)
    before = save(econ)

    def interrupted():
        yield "craft_input", "ore", 1
        raise RuntimeError("interrupted recipe")

    with pytest.raises(RuntimeError, match="interrupted recipe"):
        econ.consume_items_batch("ana", interrupted())
    assert save(econ) == before


def test_repeated_sinks_free_before_bound_and_save_roundtrip(econ):
    econ.grant_items("ore_vein", "ana", "ore", 9)
    econ.grant_items("forage", "ana", "herb", 1)
    econ.grant_items("ore_vein", "bo", "ore", 2)
    econ.bind("ana", "ore", 5)
    econ.bind("ana", "herb")
    recipe = (
        ("craft_input", "ore", 3),
        ("craft_loss", "ore", 1),
        ("craft_input", "herb", 1),
        ("craft_input", "ore", 2),
    )
    assert econ.consume_items_batch("ana", iter(recipe)) == 7
    assert econ.inventory("ana").stacks == {"ore": 3}
    assert econ.bound_count("ana", "ore") == 3 and econ.free_count("ana", "ore") == 0
    assert econ.bound_count("ana", "herb") == 0
    assert econ.inventory("bo").stacks == {"ore": 2}
    assert econ.weight("ana") == 3
    assert econ.item_report("ore")["by_sink"] == {"craft_input": 5, "craft_loss": 1}
    assert econ.item_report("herb")["by_sink"] == {"craft_input": 1}
    restored = load(save(econ), lambda: build_econ(owners=()))
    assert save(restored) == save(econ)
    assert restored.item_audit()["ok"] and restored.audit()["ok"]


def test_concurrent_builds_cannot_both_spend_the_last_input(econ):
    econ.grant_items("ore_vein", "ana", "ore", 3)
    econ.grant_items("forage", "ana", "herb", 2)
    ready = Barrier(2)

    def spend(sink):
        ready.wait(timeout=10)
        try:
            return econ.consume_items_batch("ana", [(sink, "herb", 1), (sink, "ore", 2)])
        except EconomySimError as exc:
            assert "not enough" in str(exc)
            return 0

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(spend, ("smith", "brewer"))) == [0, 3]
    assert econ.inventory("ana").stacks == {"ore": 1, "herb": 1}
    assert econ.item_report("ore")["by_sink"].keys() == econ.item_report("herb")["by_sink"].keys()
    assert econ.item_audit()["ok"]
