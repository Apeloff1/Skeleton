"""Fail-closed BSON int64 boundary contracts for canonical Mongo writer epochs."""
import unittest
from unittest.mock import AsyncMock

from bson.int64 import Int64

from skeleton.persistence.mongo_source_epoch import MongoSourceEpochError
from skeleton.testing.test_mongo_epoch_migration_guard import EpochDatabase


class EpochBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.database = EpochDatabase(self)
        self.epoch = self.database.epoch()
        self.scope = {
            "_id": self.epoch._key("tenant", "actor"),
            "tenant_id": "tenant", "actor_id": "actor",
            "source_binding_sha256": self.database.binding.digest,
            "source_writer_protocol": self.database.binding.protocol_version,
        }

    async def read(self, value, *, phase="stable", token=None):
        reader = AsyncMock(return_value={
            **self.scope, "phase": phase, "writer_token": token, "epoch": value,
        })
        self.database.collection.find_one = reader
        try:
            return await self.epoch.read_epoch(
                tenant_id="tenant", actor_id="actor", context_id="context",
            )
        finally:
            reader.assert_awaited_once_with(self.scope, max_time_ms=2000)

    async def test_linearizable_reader_rejects_out_of_range_epochs(self):
        for value in (True, -2, 0, 1, 3, (1 << 63), (1 << 64),
                      (1 << 128), "2", 2.0, Int64(-2), Int64(3), Int64(1 << 63)):
            with self.subTest(value=value, kind=type(value)):
                with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
                    await self.read(value)

    async def test_linearizable_reader_accepts_max_even_bson_epoch(self):
        value = (1 << 63) - 2
        for number in (value, Int64(value)):
            with self.subTest(kind=type(number)):
                self.assertEqual(await self.read(number), value)

    async def test_exact_driver_int64_is_readable(self):
        value = (1 << 40)
        read = await self.read(Int64(value))
        self.assertIs(type(read), int)
        self.assertEqual(read, value)

    async def test_int_subclass_is_not_driver_evidence(self):
        class Forged(int):
            pass

        class ForgedInt64(Int64):
            pass

        for value in (Forged(2), ForgedInt64(2)):
            with self.subTest(kind=type(value)):
                with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
                    await self.read(value)

    async def test_linearizable_reader_rejects_poisoned_writer(self):
        for phase, token in (("writing", "lease"), ("revoked", None),
                             ("stable", "lease")):
            with self.subTest(phase=phase, token=token):
                with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
                    await self.read(2, phase=phase, token=token)

    async def test_revocation_rejects_overflow_before_authorization(self):
        authorize = AsyncMock(return_value=True)
        epoch = self.database.epoch(revocation_authorizer=authorize)
        self.database.collection.find_one_and_update = AsyncMock()
        for value in ((1 << 63) - 1, (1 << 63), (1 << 64),
                      (1 << 128), True, -2, 3):
            with self.subTest(value=value):
                with self.assertRaisesRegex(MongoSourceEpochError, "stable expected epoch"):
                    await epoch.revoke_actor(
                        tenant_id="tenant", actor_id="actor",
                        expected_epoch=value, reason_code="operator-revoke",
                    )
        authorize.assert_not_awaited()
        self.database.collection.find_one_and_update.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
