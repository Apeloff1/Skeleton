"""Revocation CAS is terminal and cannot bypass active Mongo writers."""
from __future__ import annotations

import unittest

from skeleton.persistence.mongo_source_epoch import (
    MongoCanonicalSourceEpoch, MongoSourceEpochError,
)
from skeleton.testing.test_mongo_source_epoch import Collection, Database


class FakeMajorityCollection(Collection):
    """Use the standard atomic actor-row fake and count physical mutations."""

    def __init__(self):
        super().__init__()
        self.doc = {
            "_id": MongoCanonicalSourceEpoch._key("tenant", "owner"),
            "tenant_id": "tenant", "actor_id": "owner",
            "phase": "stable", "writer_token": None, "epoch": 2,
        }
        self.records[self.doc["_id"]] = self.doc
        self.calls = 0
        self.error = None

    async def find_one_and_update(self, query, update, *, return_document):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return await super().find_one_and_update(query, update, return_document=return_document)


def majority_database():
    database = Database()
    database.collection = FakeMajorityCollection()
    return database


class EpochRevocationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = 0
        self.authorized = True

        async def authorize(**kwargs):
            self.calls += 1
            self.assertEqual(kwargs, {
                "tenant_id": "tenant", "actor_id": "owner",
                "expected_epoch": 2, "reason_code": "operator-revoke",
            })
            return self.authorized

        self.authorize = authorize
        self._new_witness()

    def _new_witness(self):
        self.database = majority_database()
        self.collection = self.database.collection
        self.epoch = MongoCanonicalSourceEpoch(self.database, revocation_authorizer=self.authorize)

    async def revoke(self, **overrides):
        options = dict(
            tenant_id="tenant", actor_id="owner",
            expected_epoch=2, reason_code="operator-revoke",
        )
        options.update(overrides)
        return await self.epoch.revoke_actor(**options)

    async def test_nested_writer_failure_caught_by_caller_still_quarantines(self):
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
            async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
                try:
                    async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
                        raise RuntimeError("partial nested write")
                except RuntimeError:
                    pass
                with self.assertRaisesRegex(MongoSourceEpochError, "poisoned"):
                    self.epoch.require_actor_writer(tenant_id="tenant", actor_id="owner")
                with self.assertRaisesRegex(MongoSourceEpochError, "poisoned"):
                    self.epoch.require_tenant_writer(tenant_id="tenant")
                with self.assertRaisesRegex(MongoSourceEpochError, "poisoned"):
                    async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
                        self.fail("poisoned writer entered a new nested mutation")
        self.assertEqual(self.collection.doc["phase"], "writing")
        self.assertEqual(self.collection.doc["epoch"], 3)
        self.assertEqual(self.collection.calls, 1)
        with self.assertRaises(MongoSourceEpochError):
            async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
                self.fail("uncertain nested mutation silently recovered")

    async def test_successful_nested_writer_closes_exactly_once(self):
        async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
            async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
                self.epoch.require_actor_writer(tenant_id="tenant", actor_id="owner")
        self.assertEqual(self.collection.doc["phase"], "stable")
        self.assertEqual(self.collection.doc["epoch"], 4)
        self.assertEqual(self.collection.calls, 2)

    async def test_nested_writer_cancellation_quarantines_even_if_caught(self):
        import asyncio
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
            async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
                try:
                    async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
                        raise asyncio.CancelledError()
                except asyncio.CancelledError:
                    pass
        self.assertEqual(self.collection.doc["phase"], "writing")

    async def test_control_character_writer_identity_denied_before_mongo(self):
        for invalid in ("tenant\nother", "tenant\r", "tenant\x7f",
                        "tenant\x00", "\ud800"):
            with self.subTest(value=repr(invalid)):
                with self.assertRaises(MongoSourceEpochError):
                    await self.revoke(tenant_id=invalid)
        self.assertEqual(self.calls, 0)
        self.assertEqual(self.collection.calls, 0)

    async def test_terminal_revocation_cas(self):
        self.assertEqual(await self.revoke(), 3)
        self.assertEqual(self.collection.doc["phase"], "revoked")
        self.assertEqual(self.collection.doc["writer_token"], None)
        self.assertEqual(self.collection.doc["epoch"], 3)
        with self.assertRaises(MongoSourceEpochError):
            await self.revoke()
        self.assertEqual(self.collection.doc["phase"], "revoked")

    async def test_active_writer_cannot_be_preempted(self):
        self.collection.doc.update(
            {"phase": "writing", "epoch": 3, "writer_token": "writer"}
        )
        with self.assertRaises(MongoSourceEpochError):
            await self.revoke()
        self.assertEqual(self.collection.doc["phase"], "writing")
        self.assertEqual(self.collection.doc["writer_token"], "writer")

    async def test_stale_expected_epoch_cannot_revoke_new_writer(self):
        self.collection.doc["epoch"] = 4
        with self.assertRaises(MongoSourceEpochError):
            await self.revoke()
        self.assertEqual(self.collection.doc["epoch"], 4)

    async def test_missing_operator_authorizer_denies_before_mongo(self):
        self.epoch = MongoCanonicalSourceEpoch(self.database)
        with self.assertRaises(MongoSourceEpochError):
            await self.revoke()
        self.assertEqual(self.collection.calls, 0)

    async def test_denied_authorizer_denies_before_mongo(self):
        self.authorized = False
        with self.assertRaises(MongoSourceEpochError):
            await self.revoke()
        self.assertEqual(self.collection.calls, 0)

    async def test_hostile_reason_subclass_denied_before_authorizer(self):
        class ForgedReason(str):
            def __eq__(self, other):
                return True

        with self.assertRaisesRegex(MongoSourceEpochError, "reason"):
            await self.revoke(reason_code=ForgedReason("not-admitted"))
        self.assertEqual(self.calls, 0)
        self.assertEqual(self.collection.calls, 0)

    async def test_revocation_result_must_clear_writer_token(self):
        original = self.collection.find_one_and_update

        async def forged(filter, update, *, return_document):
            result = await original(filter, update, return_document=return_document)
            result["writer_token"] = "stale-writer"
            return result

        self.collection.find_one_and_update = forged
        with self.assertRaisesRegex(MongoSourceEpochError, "unverified"):
            await self.revoke()
        self.assertEqual(self.collection.calls, 1)

    async def test_revocation_result_rejects_scalar_subclasses(self):
        original = self.collection.find_one_and_update

        class ForgedEpoch(int):
            pass

        async def forged(filter, update, *, return_document):
            result = await original(filter, update, return_document=return_document)
            result["epoch"] = ForgedEpoch(result["epoch"])
            return result

        self.collection.find_one_and_update = forged
        with self.assertRaisesRegex(MongoSourceEpochError, "unverified"):
            await self.revoke()

    async def test_revocation_rejects_forged_returned_scope(self):
        for field, value in (
            ("_id", "wrong-id"), ("tenant_id", "other-tenant"),
            ("actor_id", "other-actor"),
        ):
            with self.subTest(field=field):
                self._new_witness()
                original = self.collection.find_one_and_update

                async def forged(*args, **kwargs):
                    result = await original(*args, **kwargs)
                    result[field] = value
                    return result

                self.collection.find_one_and_update = forged
                with self.assertRaisesRegex(MongoSourceEpochError, "unverified"):
                    await self.revoke()
                self.assertEqual(self.collection.calls, 1)

    async def test_linearizable_read_rejects_forged_returned_scope(self):
        for field, value in (
            ("_id", "wrong-id"), ("tenant_id", "other-tenant"),
            ("actor_id", "other-actor"),
        ):
            with self.subTest(field=field):
                database = majority_database()
                collection = database.collection
                original = collection.find_one

                async def forged(*args, **kwargs):
                    result = await original(*args, **kwargs)
                    result[field] = value
                    return result

                collection.find_one = forged
                reader = MongoCanonicalSourceEpoch(database)
                with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
                    await reader.read_epoch(
                        tenant_id="tenant", actor_id="owner", context_id="context",
                    )

    async def test_invalid_reason_denies_before_authorizer(self):
        with self.assertRaises(MongoSourceEpochError):
            await self.revoke(reason_code="migration")
        self.assertEqual(self.calls, 0)

    async def test_invalid_epoch_denies_before_authorizer(self):
        for value in (0, 1, 3, True, None, -2):
            with self.subTest(value=value), self.assertRaises(MongoSourceEpochError):
                await self.revoke(expected_epoch=value)
        self.assertEqual(self.calls, 0)

    async def test_mongo_failure_is_ambiguous_and_not_retried(self):
        self.collection.error = RuntimeError("secret connection details")
        with self.assertRaisesRegex(MongoSourceEpochError, "outcome uncertain") as caught:
            await self.revoke()
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(self.collection.calls, 1)

    async def test_authorizer_exception_is_redacted(self):
        async def failing(**kwargs):
            raise RuntimeError("secret operator credential")
        self.epoch = MongoCanonicalSourceEpoch(self.database, revocation_authorizer=failing)
        with self.assertRaises(MongoSourceEpochError) as caught:
            await self.revoke()
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(self.collection.calls, 0)

    async def test_restart_reader_rejects_persisted_revocation(self):
        await self.revoke()
        restarted = MongoCanonicalSourceEpoch(self.database)
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
            await restarted.read_epoch(
                tenant_id="tenant", actor_id="owner", context_id="context",
            )

    async def test_revocation_is_not_an_automatic_epoch_reset(self):
        await self.revoke()
        # The existing reader requires phase=stable and even epoch. A
        # revoked actor can never be silently re-admitted by writer().
        self.assertNotEqual(self.collection.doc["phase"], "stable")
        self.assertEqual(self.collection.doc["epoch"] % 2, 1)


if __name__ == "__main__":
    unittest.main()
