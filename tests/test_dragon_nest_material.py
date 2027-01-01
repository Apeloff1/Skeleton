"""Parent material custody survives reopening the local Dragon database."""

from contextlib import closing
import json
import sqlite3

import pytest

from skeleton.ai.webcrawler.dragon_nest_store import DragonNestStore

OWNER = "local-studio"
AT = "2026-12-10T10:00:00Z"
TEST_KEY = b"offline-fixture-only-" * 2


def grow(store, source, digest):
    return store.record_parent(
        OWNER, source, content_sha256=digest, at=AT, authorized=True, reviewed=True, lawful=True
    )


def initialize(store):
    store.initialize(OWNER, ("source-a", "source-b"), focus_tags=("game",), at=AT, authorized=True)
    return grow(store, "source-a", "b" * 64)


def test_reopen_preserves_material_and_rolls_back_duplicate_credit(tmp_path):
    path = tmp_path / "nest.sqlite"
    with closing(sqlite3.connect(path)) as db:
        first = initialize(DragonNestStore(db, signing_key=TEST_KEY))
    with closing(sqlite3.connect(path)) as db:
        store = DragonNestStore(db, signing_key=TEST_KEY)
        assert store.read(OWNER, authorized=True) == first
        with pytest.raises(ValueError, match="duplicate content"):
            grow(store, "source-b", "b" * 64)
        assert store.read(OWNER, authorized=True) == first
        final = grow(store, "source-b", "a" * 64)
        assert final.consumed_material == ("a" * 64, "b" * 64)
        assert final.stage == "adult" and len(final.children) == 3
    with closing(sqlite3.connect(path)) as db:
        store = DragonNestStore(db, signing_key=TEST_KEY)
        assert store.read(OWNER, authorized=True) == final
        assert "consumed_material" not in store.view(OWNER, authorized=True)


@pytest.mark.parametrize("material", [None, [], {}, ["bad"], ["b" * 64, "b" * 64], ["c" * 64]])
def test_signed_snapshot_cannot_drop_or_substitute_committed_receipts(material):
    with closing(sqlite3.connect(":memory:")) as db:
        store = DragonNestStore(db, signing_key=TEST_KEY)
        initialize(store)
        body, count, head = db.execute(
            "SELECT state_json, event_count, head FROM dragon_nest_state WHERE owner=?", (OWNER,)
        ).fetchone()
        value = json.loads(body)
        if material is None:
            del value["consumed_material"]
        else:
            value["consumed_material"] = material
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
        # Simulate a faulty writer with the correct key but inconsistent state.
        with db:
            db.execute(
                "UPDATE dragon_nest_state SET state_json=?, snapshot_mac=? WHERE owner=?",
                (encoded, store._mac(OWNER, encoded, count, head), OWNER),
            )
        with pytest.raises(ValueError, match="cannot be reconstructed"):
            store.read(OWNER, authorized=True)
