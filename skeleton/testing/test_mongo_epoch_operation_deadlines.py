"""Bounded majority-CAS mutation drills: timeout is never a successful write.

No real database, provisioning, or network access is performed by these tests.
Real replica-set durability must still be qualified separately.
"""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import patch

from skeleton.persistence.mongo_source_epoch import (
    MongoCanonicalSourceEpoch, MongoSourceEpochError,
)
from skeleton.testing.test_mongo_source_epoch import Collection, Database, _unit_test_migration_authorizer


class StalledCollection(Collection):
    def __init__(self):
        super().__init__()
        self.stall_on = ""
        self.calls = []
        self.release = asyncio.Event()

    async def _wait(self, name):
        self.calls.append(name)
        if self.stall_on == name:
            await self.release.wait()

    async def insert_one(self, document):
        await self._wait("insert")
        return await super().insert_one(document)

    async def find_one_and_update(self, query, update, *, return_document):
        operation = "complete" if query.get("phase") == "writing" else (
            "revoke" if update.get("$set", {}).get("phase") == "revoked" else "admit"
        )
        await self._wait(operation)
        row = await super().find_one_and_update(query, update, return_document=return_document)
        if self.stall_on == operation + "-ack":
            await self._wait(self.stall_on)
        return row

    @property
    def doc(self):
        return self.records[MongoCanonicalSourceEpoch._key("tenant", "actor")]


class MutationDeadlineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.collection = StalledCollection()
        database = Database()
        database.collection = self.collection
        self.epoch = MongoCanonicalSourceEpoch(
            database, revocation_authorizer=self._authorize,
            migration_authorizer=_unit_test_migration_authorizer,
        )
        self.limit = patch(
            "skeleton.persistence.mongo_source_epoch."
            "_EPOCH_MUTATION_DEADLINE_SECONDS", 0.02
        )
        self.limit.start()
        self.addCleanup(self.limit.stop)

    async def _authorize(self, **scope):
        return scope == {
            "tenant_id": "tenant", "actor_id": "actor", "expected_epoch": 2,
            "reason_code": "operator-revoke",
        }

    async def _provision(self):
        await self.epoch.provision_migration_epoch(tenant_id="tenant", actor_id="actor")

    async def test_admission_timeout_is_denied_without_body_execution(self):
        await self._provision()
        self.collection.stall_on = "admit"
        entered = False
        with self.assertRaisesRegex(MongoSourceEpochError, "admission unavailable") as caught:
            async with self.epoch.writer(tenant_id="tenant", actor_id="actor"):
                entered = True
        self.assertIsInstance(caught.exception.__cause__, TimeoutError)
        self.assertFalse(entered)
        self.assertEqual(self.collection.calls, ["insert", "admit"])
        self.assertEqual(self.collection.doc["phase"], "stable")

    async def test_completion_timeout_never_reports_success(self):
        await self._provision()
        self.collection.stall_on = "complete"
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined") as caught:
            async with self.epoch.writer(tenant_id="tenant", actor_id="actor"):
                self.epoch.require_actor_writer(tenant_id="tenant", actor_id="actor")
        self.assertIsInstance(caught.exception.__cause__, TimeoutError)
        self.assertEqual(self.collection.calls, ["insert", "admit", "complete"])
        self.assertEqual(self.collection.doc["phase"], "writing")
        self.assertEqual(self.collection.doc["epoch"], 3)
        with self.assertRaises(MongoSourceEpochError):
            self.epoch.require_actor_writer(tenant_id="tenant", actor_id="actor")

    async def test_revocation_timeout_is_uncertain_and_not_retried(self):
        await self._provision()
        self.collection.stall_on = "revoke"
        with self.assertRaisesRegex(MongoSourceEpochError, "uncertain"):
            await self.epoch.revoke_actor(
                tenant_id="tenant", actor_id="actor", expected_epoch=2,
                reason_code="operator-revoke",
            )
        self.assertEqual(self.collection.calls, ["insert", "revoke"])
        self.assertEqual(self.collection.doc["phase"], "stable")

    async def test_provision_timeout_never_retries_or_claims_success(self):
        self.collection.stall_on = "insert"
        with self.assertRaisesRegex(MongoSourceEpochError, "migration unavailable") as caught:
            await self._provision()
        self.assertIsInstance(caught.exception.__cause__, TimeoutError)
        self.assertEqual(self.collection.calls, ["insert"])
        self.assertEqual(self.collection.records, {})

    async def test_lost_admission_ack_does_not_release_or_replay_the_committed_lease(self):
        await self._provision()
        self.collection.stall_on = "admit-ack"
        with self.assertRaisesRegex(MongoSourceEpochError, "admission unavailable") as caught:
            async with self.epoch.writer(tenant_id="tenant", actor_id="actor"):
                self.fail("unacknowledged lease admitted")
        self.assertIsInstance(caught.exception.__cause__, TimeoutError)
        self.assertEqual(self.collection.calls, ["insert", "admit", "admit-ack"])
        self.assertEqual(self.collection.doc["phase"], "writing")
        self.assertEqual(self.collection.doc["epoch"], 3)
        self.assertIsInstance(self.collection.doc["writer_token"], str)
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
            await self.epoch.read_epoch(tenant_id="tenant", actor_id="actor", context_id="context")

    async def test_normal_writer_still_advances_odd_to_even(self):
        await self._provision()
        async with self.epoch.writer(tenant_id="tenant", actor_id="actor"):
            self.assertEqual(self.collection.doc["phase"], "writing")
            self.assertEqual(self.collection.doc["epoch"], 3)
        self.assertEqual(self.collection.doc["phase"], "stable")
        self.assertEqual(self.collection.doc["epoch"], 4)
        self.assertEqual(self.collection.calls, ["insert", "admit", "complete"])

    async def test_operator_revocation_is_terminal_after_normal_cas(self):
        await self._provision()
        result = await self.epoch.revoke_actor(
            tenant_id="tenant", actor_id="actor", expected_epoch=2,
            reason_code="operator-revoke",
        )
        self.assertEqual(result, 3)
        self.assertEqual(self.collection.doc["phase"], "revoked")
        with self.assertRaises(MongoSourceEpochError):
            async with self.epoch.writer(tenant_id="tenant", actor_id="actor"):
                self.fail("revoked actor was admitted")

    async def test_cancelled_writer_leaves_quarantine(self):
        await self._provision()
        entered = asyncio.Event()
        async def cancelled():
            async with self.epoch.writer(tenant_id="tenant", actor_id="actor"):
                entered.set()
                await asyncio.Event().wait()
        task = asyncio.create_task(cancelled())
        await asyncio.wait_for(entered.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.collection.doc["phase"], "writing")
        self.assertEqual(self.collection.doc["epoch"], 3)


if __name__ == "__main__":
    unittest.main()
