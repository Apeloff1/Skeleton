"""Initial epoch provisioning is operator-only, never implicit on startup."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from motor.motor_asyncio import AsyncIOMotorClient

from skeleton.persistence.mongo_source_epoch import (
    MongoCanonicalSourceEpoch, MongoSourceEpochError,
)
from skeleton.persistence.source_writer_custody import SourceCustodyError, SourceDeploymentBinding
from skeleton.testing.test_mongo_source_epoch import Database


class EpochDatabase(Database):
    """Use the shared in-memory CAS collection and real offline driver options."""

    name = "canonical"
    binding = SourceDeploymentBinding(
        "unit-source", 1, "rs0", "unit_app", "unit_memory", name, "a" * 64,
    )

    def __init__(self, case):
        super().__init__()
        # Only the local client options are inspected. All commands and I/O
        # remain in the test database, including the authentication probe.
        self.client = AsyncIOMotorClient(
            "mongodb://127.0.0.1:27017", connect=False, retryReads=False, retryWrites=False,
        )
        case.addCleanup(self.client.close)
        self.hello = {"setName": "rs0", "isWritablePrimary": True}
        self.auth = {"authInfo": {
            "authenticatedUsers": [{"user": "unit-operator", "db": "admin"}],
            "authenticatedUserRoles": [{"role": "readWrite", "db": self.name}],
        }}
        self.error = None
        self.commands = []

    def epoch(self, **authorizers):
        return MongoCanonicalSourceEpoch(self, source_binding=self.binding, **authorizers)

    async def command(self, name):
        self.commands.append(name)
        if self.error is not None:
            raise self.error
        if name == "connectionStatus":
            return self.auth
        assert name == "hello"
        return self.hello


class MigrationCustodyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.database = EpochDatabase(self)
        self.collection = self.database.collection
        self.insert = AsyncMock(wraps=self.collection.insert_one)
        self.collection.insert_one = self.insert
        self.authorized = True
        self.calls = []
        self.failure = None
        self.wait = None
        self.entered = asyncio.Event()
        self.epoch = self.database.epoch(migration_authorizer=self.authorize)

    async def authorize(self, **kwargs):
        self.calls.append(kwargs)
        self.entered.set()
        if self.failure is not None:
            raise self.failure
        if self.wait is not None:
            await self.wait.wait()
        return self.authorized

    async def provision(self):
        await self.epoch.provision_migration_epoch(
            tenant_id="tenant", actor_id="owner",
        )

    async def test_explicit_operator_authority_and_initial_epoch(self):
        await self.provision()
        self.assertEqual(self.database.commands, ["hello", "hello", "connectionStatus"])
        self.assertEqual(self.calls, [{
            "tenant_id": "tenant", "actor_id": "owner",
            "database_name": "canonical",
            "purpose": "quiescent-initial-epoch-v2",
        }])
        key = self.epoch._key("tenant", "owner")
        self.assertEqual(self.collection.records, {key: {
            "_id": key, "tenant_id": "tenant", "actor_id": "owner",
            "epoch": 2, "phase": "stable", "writer_token": None,
            "source_binding_sha256": self.database.binding.digest,
            "source_writer_protocol": self.database.binding.protocol_version,
            "delivery_sequence": 0, "delivery_window_epoch": 2,
            "delivery_authorizations": {},
        }})

    async def test_unbound_operator_migration_remains_distinct(self):
        self.epoch = MongoCanonicalSourceEpoch(self.database, migration_authorizer=self.authorize)
        await self.provision()
        self.assertEqual(self.calls, [{
            "tenant_id": "tenant", "actor_id": "owner",
            "database_name": "canonical",
            "purpose": "quiescent-initial-epoch-v1",
        }])
        doc = self.collection.records[self.epoch._key("tenant", "owner")]
        self.assertEqual(doc["epoch"], 2)
        self.assertEqual(doc["phase"], "stable")
        self.assertIsNone(doc["writer_token"])
        self.assertNotIn("source_binding_sha256", doc)
        self.assertNotIn("source_writer_protocol", doc)
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
            await self.database.epoch().read_epoch(
                tenant_id="tenant", actor_id="owner", context_id="context",
            )

    async def test_standalone_or_secondary_denied_before_operator_callback(self):
        for hello in (
            {"isWritablePrimary": True},
            {"setName": "rs0", "isWritablePrimary": False},
            {"setName": "rs0", "isWritablePrimary": 1},
        ):
            with self.subTest(hello=hello):
                self.database.hello = hello
                with self.assertRaisesRegex(MongoSourceEpochError, "replica-set primary"):
                    await self.provision()
        self.assertEqual(self.calls, [])
        self.insert.assert_not_awaited()

    async def test_untrusted_replica_set_name_rejected_before_operator_authority(self):
        class ForgedName(str):
            def __bool__(self):
                return True

        for set_name in (ForgedName("rs0"), "rs\x00evil", "rs\nother",
                         "r" * 129, "rs\ud800", ""):
            with self.subTest(repr=repr(set_name)):
                self.database.hello = {
                    "setName": set_name, "isWritablePrimary": True,
                }
                with self.assertRaisesRegex(MongoSourceEpochError, "replica-set primary"):
                    await self.provision()
        self.assertEqual(self.calls, [])
        self.insert.assert_not_awaited()

    async def test_unexpected_replica_set_or_missing_auth_denied_before_operator(self):
        for name in ("another-set", r"rs\x00evil", r"rs\nother", r"rs\ud800"):
            with self.subTest(name=name):
                self.database.hello["setName"] = name
                with self.assertRaisesRegex(SourceCustodyError, "replica-set primary"):
                    await self.provision()
        self.database.hello["setName"] = "rs0"
        for key in ("authenticatedUsers", "authenticatedUserRoles"):
            with self.subTest(missing=key):
                with patch.dict(self.database.auth["authInfo"], {key: []}):
                    with self.assertRaisesRegex(SourceCustodyError, "principal and roles"):
                        await self.provision()
        self.assertEqual(self.calls, [])
        self.insert.assert_not_awaited()

    async def test_primary_probe_error_redacted(self):
        self.database.error = RuntimeError("secret mongo credentials")
        with self.assertRaisesRegex(MongoSourceEpochError, "probe unavailable") as caught:
            await self.provision()
        self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(self.calls, [])
        self.insert.assert_not_awaited()

    async def test_unconfigured_denied_without_writes(self):
        self.epoch = self.database.epoch()
        with self.assertRaisesRegex(MongoSourceEpochError, "authority required"):
            await self.provision()
        self.insert.assert_not_awaited()

    async def test_denied_or_truthy_nonboolean_denied(self):
        for decision in (False, None, 1, "yes"):
            with self.subTest(decision=decision):
                self.authorized = decision
                with self.assertRaisesRegex(MongoSourceEpochError, "authorization denied"):
                    await self.provision()
        self.assertEqual(len(self.calls), 4)
        self.insert.assert_not_awaited()

    async def test_operator_error_redacted(self):
        self.failure = RuntimeError("private migration key")
        with self.assertRaisesRegex(MongoSourceEpochError, "authorization unavailable") as caught:
            await self.provision()
        self.assertNotIn("private", str(caught.exception))
        self.insert.assert_not_awaited()

    async def test_duplicate_cannot_reset_existing_epoch(self):
        await self.provision()
        async with self.epoch.writer(tenant_id="tenant", actor_id="owner"):
            pass
        with self.assertRaisesRegex(MongoSourceEpochError, "already initialized"):
            await self.provision()
        self.assertEqual(self.insert.await_count, 2)
        self.assertEqual(len(self.collection.records), 1)
        self.assertEqual(await self.epoch.read_epoch(
            tenant_id="tenant", actor_id="owner", context_id="context",
        ), 4)

    async def test_uncertain_write_does_not_retry(self):
        self.insert.side_effect = TimeoutError("possibly committed")
        with self.assertRaisesRegex(MongoSourceEpochError, "migration unavailable"):
            await self.provision()
        self.insert.assert_awaited_once()

    async def test_bad_actor_scope_denied_before_authority(self):
        with self.assertRaisesRegex(MongoSourceEpochError, "identity invalid"):
            await self.epoch.provision_migration_epoch(
                tenant_id="tenant", actor_id="bad\x00owner",
            )
        self.assertEqual(self.database.commands, [])
        self.assertEqual(self.calls, [])
        self.insert.assert_not_awaited()

    async def test_authorizer_cancellation_propagates_without_insert(self):
        self.wait = asyncio.Event()
        task = asyncio.create_task(self.provision())
        await asyncio.wait_for(self.entered.wait(), timeout=1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.insert.assert_not_awaited()

    async def test_authorizer_timeout_is_bounded(self):
        self.wait = asyncio.Event()
        with self.assertRaisesRegex(MongoSourceEpochError, "authorization unavailable"):
            await asyncio.wait_for(self.provision(), timeout=5)
        self.assertEqual(len(self.calls), 1)
        self.insert.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
