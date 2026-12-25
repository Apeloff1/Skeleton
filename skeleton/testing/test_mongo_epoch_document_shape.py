"""Reject executable mapping subclasses from linearizable Mongo epoch reads."""
from __future__ import annotations

import unittest
from unittest.mock import AsyncMock

from skeleton.persistence.mongo_source_epoch import MongoSourceEpochError
from skeleton.testing.test_mongo_epoch_migration_guard import EpochDatabase


class _HostileDocument(dict):
    def get(self, key, default=None):
        raise AssertionError("untrusted mapping subclass executed")


class _ExecutableString(str):
    def __eq__(self, other):
        raise AssertionError("untrusted string comparison executed")


class MongoEpochDocumentShapeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.database = EpochDatabase(self)
        self.witness = self.database.epoch()
        self.scope = {
            "_id": self.witness._key("tenant", "actor"),
            "tenant_id": "tenant", "actor_id": "actor",
            "source_binding_sha256": self.database.binding.digest,
            "source_writer_protocol": self.database.binding.protocol_version,
        }
        self.stable = {**self.scope, "phase": "stable", "writer_token": None, "epoch": 2}

    async def _read(self, document):
        # Deliberately return the supplied row even when it violates the
        # query so the result validation itself must reject forged evidence.
        reader = AsyncMock(return_value=document)
        self.database.collection.find_one = reader
        try:
            return await self.witness.read_epoch(
                tenant_id="tenant", actor_id="actor", context_id="context",
            )
        finally:
            reader.assert_awaited_once_with(self.scope, max_time_ms=2000)

    async def test_hostile_mapping_subclass_never_executes(self):
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
            await self._read(_HostileDocument(self.stable))

    async def test_exact_stable_document_is_readable(self):
        self.assertEqual(await self._read(self.stable), 2)

    async def test_missing_mismatched_and_executable_binding_fields_denied(self):
        for field in ("source_binding_sha256", "source_writer_protocol"):
            missing = dict(self.stable)
            del missing[field]
            for document in (
                missing,
                self.stable | {field: "0" * 64 if field.endswith("sha256") else "source-writer-v1"},
                self.stable | {field: _ExecutableString(self.scope[field])},
            ):
                with self.subTest(field=field, value=repr(document.get(field))):
                    with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
                        await self._read(document)

    async def test_stable_document_rejects_executable_phase_and_epoch(self):
        class ExecutableInt(int):
            def __eq__(self, other):
                raise AssertionError("untrusted epoch comparison executed")

        for doc in (
            self.stable | {"phase": _ExecutableString("stable")},
            self.stable | {"epoch": ExecutableInt(2)},
        ):
            with self.subTest(document=repr(doc)):
                with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
                    await self._read(doc)

    async def test_noncanonical_phase_and_epoch_fail_closed(self):
        for document in (
            self.stable | {"epoch": True},
            self.stable | {"epoch": 3},
            self.stable | {"phase": "writing", "epoch": 4},
            self.stable | {"phase": "revoked", "epoch": 4},
            self.stable | {"writer_token": "active", "epoch": 4},
            None,
        ):
            with self.subTest(document=repr(document)):
                with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
                    await self._read(document)
