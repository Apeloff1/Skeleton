"""Lower-level Mongo source mutations must not trust executable scope scalars."""
from __future__ import annotations

import asyncio
import unittest

from skeleton.persistence.mongo_source_epoch import MongoSourceEpochError
from skeleton.testing.test_mongo_epoch_migration_guard import EpochDatabase


class ForgedIdentity(str):
    """A hostile scalar which claims equality with every authenticated ID."""

    def __eq__(self, other):
        return True

    __hash__ = str.__hash__


class LowerLevelScopeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        database = EpochDatabase(self)
        self.scope = {"tenant_id": "real-tenant", "actor_id": "real-actor"}

        async def authorize(**request):
            return request == {
                **self.scope, "database_name": database.name,
                "purpose": "quiescent-initial-epoch-v2",
            }

        self.epoch = database.epoch(migration_authorizer=authorize)
        await self.epoch.provision_migration_epoch(**self.scope)

    def writer(self):
        # Acquire in the test task itself. IsolatedAsyncioTestCase runs setup
        # in a different task, whose writer scope must never be inherited.
        return self.epoch.writer(**self.scope)

    async def test_real_actor_scope_admitted(self):
        async with self.writer():
            self.epoch.require_actor_writer(**self.scope)
        with self.assertRaisesRegex(MongoSourceEpochError, "owner-scoped epoch"):
            self.epoch.require_actor_writer(**self.scope)

    async def test_real_tenant_scope_admitted(self):
        async with self.writer():
            self.epoch.require_tenant_writer(tenant_id="real-tenant")
        with self.assertRaisesRegex(MongoSourceEpochError, "actor writer"):
            self.epoch.require_tenant_writer(tenant_id="real-tenant")

    async def test_actor_subclass_rejected_before_equality(self):
        async with self.writer():
            with self.assertRaisesRegex(MongoSourceEpochError, "identity invalid"):
                self.epoch.require_actor_writer(
                    tenant_id="real-tenant", actor_id=ForgedIdentity("other-actor"),
                )

    async def test_tenant_subclass_rejected_before_equality(self):
        async with self.writer():
            with self.assertRaisesRegex(MongoSourceEpochError, "identity invalid"):
                self.epoch.require_actor_writer(
                    tenant_id=ForgedIdentity("other-tenant"), actor_id="real-actor",
                )

    async def test_deletion_tenant_subclass_rejected(self):
        async with self.writer():
            with self.assertRaisesRegex(MongoSourceEpochError, "identity invalid"):
                self.epoch.require_tenant_writer(tenant_id=ForgedIdentity("other-tenant"))

    async def test_cross_task_context_inheritance_rejected(self):
        async def child():
            with self.assertRaisesRegex(MongoSourceEpochError, "owner-scoped epoch"):
                self.epoch.require_actor_writer(**self.scope)
            with self.assertRaisesRegex(MongoSourceEpochError, "actor writer"):
                self.epoch.require_tenant_writer(tenant_id="real-tenant")

        async with self.writer():
            await asyncio.create_task(child())
            self.epoch.require_actor_writer(**self.scope)
            self.epoch.require_tenant_writer(tenant_id="real-tenant")

    async def test_poisoned_binding_rejected(self):
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
            async with self.writer():
                with self.assertRaisesRegex(RuntimeError, "uncertain mutation"):
                    async with self.writer():
                        raise RuntimeError("uncertain mutation")
                with self.assertRaisesRegex(MongoSourceEpochError, "poisoned"):
                    self.epoch.require_actor_writer(**self.scope)
                with self.assertRaisesRegex(MongoSourceEpochError, "poisoned"):
                    self.epoch.require_tenant_writer(tenant_id="real-tenant")
        with self.assertRaisesRegex(MongoSourceEpochError, "quarantined"):
            await self.epoch.read_epoch(**self.scope, context_id="context")

    async def test_malformed_unicode_rejected(self):
        async with self.writer():
            with self.assertRaisesRegex(MongoSourceEpochError, "identity invalid"):
                self.epoch.require_tenant_writer(tenant_id="\ud800")
            with self.assertRaisesRegex(MongoSourceEpochError, "actor writer"):
                self.epoch.require_tenant_writer(tenant_id=r"\ud800")


if __name__ == "__main__":
    unittest.main()
