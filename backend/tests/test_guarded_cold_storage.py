"""Canonical authorities cannot escape writer custody through cold storage."""
from __future__ import annotations

from contextlib import ExitStack
import unittest
from unittest.mock import MagicMock, Mock, patch

from core import cold_storage as cold


RESERVED = (
    "conversation_threads", "conversation_messages", "conversation_memento_frames",
    "memento_frames", "canonical_memory_records", "canonical_memory_idempotency",
    "canonical_memory_revisions", "canonical_memory_projection_outbox",
    "canonical_source_epochs", "canonical_source_writer_sessions",
    "canonical_source_custody_challenges", "canonical_source_custody_responses",
    "canonical_source_migrations",
)


class MisleadingString(str):
    """Do not let overridden equality/prefix checks select a protected owner."""
    def __eq__(self, other):
        return False

    __hash__ = str.__hash__

    def startswith(self, *args):
        return False


class CoercedName:
    def __str__(self):
        return "conversation_threads"


class GuardedColdStorageTests(unittest.TestCase):
    def no_storage(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        failures = []
        for name in ("_handles", "get_sync_db", "write_shard", "iter_shard", "get_shard_entry"):
            forbidden = Mock(side_effect=AssertionError("unexpected cold-storage I/O: " + name))
            stack.enter_context(patch.object(cold, name, forbidden))
            failures.append(forbidden)
        return failures

    def assert_all_mutation_entrypoints_deny(self, name):
        operations = (
            lambda: cold.freeze(name),
            lambda: cold.freeze(name, force=True),
            lambda: cold.freeze(name, force=True, drop_after=False, compact=False),
            lambda: cold.thaw(name),
            lambda: cold.thaw(name, mark_hot=False),
            lambda: cold.heat_touch(name),
            lambda: cold.heat_touch(name, hydrate=False),
            lambda: cold.cold_query(name),
            lambda: list(cold._iter_coll(name)),
        )
        for operation in operations:
            with self.subTest(name=repr(name), operation=operation):
                with self.assertRaises(ValueError):
                    operation()

    def test_every_canonical_collection_denies_before_database_or_shard_work(self):
        boundaries = self.no_storage()
        for name in RESERVED:
            self.assert_all_mutation_entrypoints_deny(name)
        # Reservation cannot be weakened by the ordinary force-overridable set.
        with patch.object(cold, "PROTECTED", set()):
            self.assert_all_mutation_entrypoints_deny("conversation_threads")
        for boundary in boundaries:
            boundary.assert_not_called()

    def test_reserved_authority_namespaces_include_future_custody_and_memory_collections(self):
        boundaries = self.no_storage()
        for name in ("canonical_memory_new_revision_format", "canonical_source_reconciliation"):
            self.assert_all_mutation_entrypoints_deny(name)
        for boundary in boundaries:
            boundary.assert_not_called()

    def test_malicious_types_and_noncanonical_names_cannot_reach_io(self):
        boundaries = self.no_storage()
        for name in (
            None, True, 1, b"conversation_threads", [], {}, CoercedName(),
            MisleadingString("conversation_threads"), MisleadingString("canonical_memory_records"),
            "", " conversation_threads", "conversation_threads ", "conversation_threads\x00",
            "canonical_source_epochs\n", "../conversation_threads", "x\\conversation_threads",
            "x" * 256, "\ud800", "\u00e9" * 128,
        ):
            self.assert_all_mutation_entrypoints_deny(name)
        for boundary in boundaries:
            boundary.assert_not_called()

    def test_admin_route_force_and_thaw_cannot_override_reservation(self):
        from fastapi import HTTPException
        from routes.swarm_cold_legion import FreezeReq, ThawReq, cold_freeze, cold_thaw

        boundaries = self.no_storage()
        for name in RESERVED:
            with self.subTest(name=name):
                with self.assertRaises(HTTPException) as denied:
                    cold_freeze(FreezeReq(name=name, force=True))
                self.assertEqual(denied.exception.status_code, 400)
                with self.assertRaises(ValueError):
                    cold_thaw(ThawReq(name=name))
        for boundary in boundaries:
            boundary.assert_not_called()

    def test_freeze_all_skips_reserved_even_when_admin_disables_protected_filter(self):
        db, registry = MagicMock(), MagicMock()
        normal = "ordinary_archive"
        db.list_collection_names.return_value = [*RESERVED, normal, None, [], MisleadingString(normal)]
        db.__getitem__.side_effect = AssertionError("sweep must not inspect collections")

        def command(*args):
            if args == ("collStats", normal):
                return {"storageSize": 4096, "count": 2}
            if args == ({"compact": "cold_registry", "force": True},):
                return {"ok": 1}
            raise AssertionError("sweep inspected a reserved collection")

        db.command.side_effect = command
        with patch.object(cold, "_handles", return_value=(db, registry)), \
                patch.object(cold, "freeze", return_value={"name": normal, "status": "frozen"}) as freeze:
            dry = cold.freeze_all(skip_protected=False, dry_run=True)
            self.assertEqual(dry["names"], [normal])
            self.assertEqual(dry["would_freeze"], 1)
            freeze.assert_not_called()
            result = cold.freeze_all(skip_protected=False)
            self.assertEqual(result["frozen"], 1)
            freeze.assert_called_once_with(normal, drop_after=True, compact=False, force=False)
        db.__getitem__.assert_not_called()

    def test_evictor_skips_reserved_registry_entries_and_phantom_collections(self):
        db, registry = MagicMock(), MagicMock()
        normal_hot, normal_empty = "normal_hot", "normal_empty"
        poisoned = [*RESERVED, None, [], MisleadingString("canonical_source_epochs")]
        registry.find.side_effect = [
            [{"name": name, "last_accessed": 1} for name in [*poisoned, normal_hot]],
            [{"name": name} for name in [*poisoned, normal_empty]],
        ]
        db.list_collection_names.return_value = [*poisoned, normal_empty]
        empty = MagicMock()
        empty.estimated_document_count.return_value = 0

        def collection(name):
            if type(name) is str and name == normal_empty:
                return empty
            raise AssertionError("evictor touched a reserved collection")

        db.__getitem__.side_effect = collection
        with patch.object(cold, "_handles", return_value=(db, registry)), \
                patch.object(cold.time, "time", return_value=100), \
                patch.object(cold, "freeze", return_value={"status": "frozen"}) as freeze:
            result = cold.evictor_tick(ttl=5)
        self.assertEqual(result, {"candidates": 1, "re_frozen": 1,
                                  "phantoms_purged": 1, "ttl_sec": 5})
        freeze.assert_called_once_with(normal_hot, drop_after=True, compact=False, force=True)
        self.assertEqual([call.args for call in db.__getitem__.call_args_list],
                         [(normal_empty,), (normal_empty,)])
        empty.drop.assert_called_once_with()

    def test_normal_collection_freeze_streams_and_drops_only_after_shard_write(self):
        db, registry, collection = MagicMock(), MagicMock(), MagicMock()
        name = "ordinary.archive-v1"
        db.list_collection_names.return_value = [name]
        db.__getitem__.return_value = collection
        collection.estimated_document_count.return_value = 2
        collection.find.return_value = iter([{"_id": 1, "text": "a"}, {"_id": 2, "text": "b"}])

        def write(shard, rows, **kwargs):
            self.assertEqual(shard, "coll__" + name)
            collection.drop.assert_not_called()
            self.assertEqual(list(rows), [{"text": "a"}, {"text": "b"}])
            return {"rows": 2, "compressed_bytes": 10, "raw_bytes": 30, "compression_ratio": 3}

        with patch.object(cold, "_handles", return_value=(db, registry)), \
                patch.object(cold, "write_shard", side_effect=write):
            result = cold.freeze(name, compact=False)
        self.assertEqual(result["status"], "frozen")
        self.assertEqual(result["rows"], 2)
        collection.drop.assert_called_once_with()
        self.assertEqual(registry.update_one.call_args.args[0], {"name": name})

    def test_normal_collection_thaw_still_uses_bounded_batches(self):
        db, registry, collection = MagicMock(), MagicMock(), MagicMock()
        name = "archive_\u00e9"
        db.list_collection_names.return_value = []
        db.__getitem__.return_value = collection
        rows = [{"text": str(index)} for index in range(3)]
        with patch.object(cold, "_handles", return_value=(db, registry)), \
                patch.object(cold, "get_shard_entry", return_value={"rows": 3}), \
                patch.object(cold, "iter_shard", return_value=iter(rows)):
            result = cold.thaw(name, batch_size=2)
        self.assertEqual(result, {"name": name, "status": "thawed", "rows": 3})
        self.assertEqual([call.args[0] for call in collection.insert_many.call_args_list],
                         [rows[:2], rows[2:]])
        collection.drop.assert_not_called()

    def test_existing_hot_data_force_policy_remains_distinct(self):
        db, registry = MagicMock(), MagicMock()
        db.list_collection_names.return_value = []
        with patch.object(cold, "_handles", return_value=(db, registry)) as handles:
            with self.assertRaises(ValueError):
                cold.freeze("academy_tracks")
            handles.assert_not_called()
            self.assertEqual(cold.freeze("academy_tracks", force=True)["status"], "missing")
            handles.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
