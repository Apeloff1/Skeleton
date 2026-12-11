"""Real scoped Mongo credentials, sessions and migration admission controls."""
from __future__ import annotations

from dataclasses import replace
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from pymongo import MongoClient

from skeleton.app.guarded_migration import (
    GuardedMigrationAuthority, create_scoped_source_principals, migration_record_digest,
    publish_fresh_migration, retire_source_principal, scope_record_id,
)
from skeleton.persistence.source_writer_custody import SourceDeploymentBinding

_CONFIG = os.environ.get("GUARDED_MONGO_OPERATOR_CONFIG")
pytestmark = pytest.mark.skipif(not _CONFIG, reason="explicit actual authenticated replica set required")


@contextmanager
def _qualification(tmp_path: Path):
    path = Path(_CONFIG)
    config = json.loads(path.read_text())
    original = SourceDeploymentBinding.from_wire(json.loads((path.parent / "source-binding.json").read_text()))
    suffix = uuid4().hex[:12]
    binding = replace(original, deployment_id="migration-" + suffix,
        conversation_database="migration_app_" + suffix, memory_database="migration_memory_" + suffix,
        epoch_database="migration_epoch_" + suffix)
    operator = MongoClient(config["uri"], serverSelectionTimeoutMS=3000, socketTimeoutMS=5000)
    credentials = None
    try:
        credentials = create_scoped_source_principals(operator, binding,
            seed_hosts=",".join("127.0.0.1:" + str(port) for port in config["ports"]),
            private_manifest=tmp_path / "source-principals.json")
        custody = dict(config, deployment_id=binding.deployment_id,
            conversation_database=binding.conversation_database, memory_database=binding.memory_database,
            epoch_database=binding.epoch_database)
        custody_path = tmp_path / "custody.json"
        custody_path.write_text(json.dumps(custody)); custody_path.chmod(0o600)
        record = publish_fresh_migration(operator, binding, custody_path=custody_path)
        yield operator, binding, credentials, record
    finally:
        if credentials:
            for kind in ("backend", "engine"):
                user = credentials[kind + "_user"]
                if operator.admin.command("usersInfo", user)["users"]:
                    operator.admin.command("dropUser", user)
                operator.admin.command("dropRole", credentials[kind + "_role"])
        for name in (binding.conversation_database, binding.memory_database, binding.epoch_database):
            operator.drop_database(name)
        operator.close()


@pytest.mark.asyncio
async def test_real_authority_requires_account_scope_and_no_orphaned_source(tmp_path: Path) -> None:
    from motor.motor_asyncio import AsyncIOMotorClient
    with _qualification(tmp_path) as (operator, binding, credentials, record):
        client = AsyncIOMotorClient(credentials["backend_uri"], serverSelectionTimeoutMS=3000, retryWrites=False, retryReads=False)
        try:
            authority = GuardedMigrationAuthority(client[binding.epoch_database], binding)
            scope = dict(tenant_id="test-tenant", actor_id="actor@example.invalid",
                         database_name=binding.epoch_database, purpose="authenticated-new-actor-v2")
            assert not await authority(**scope)
            operator[binding.conversation_database]["gameforge_users"].insert_one({
                "email": scope["actor_id"], "tenant_id": scope["tenant_id"], "disabled": False,
                "role": "editor", "created_at": datetime.now(timezone.utc)})
            assert await authority(**scope)
            assert not await authority(**dict(scope, tenant_id="other-tenant"))
            assert not await authority(**dict(scope, database_name=binding.memory_database))
            assert not await authority(**dict(scope, purpose="caller-approved"))
            for name in ("canonical_memory_revisions", "canonical_memory_projection_outbox"):
                rows = operator[binding.memory_database][name]
                identifier = rows.insert_one({"tenant_id": scope["tenant_id"],
                    "record": {"subject_id": scope["actor_id"]}}).inserted_id
                assert not await authority(**scope), name
                rows.delete_one({"_id": identifier})
            reservations = operator[binding.memory_database]["canonical_memory_idempotency"]
            identifier = reservations.insert_one({"tenant_id": scope["tenant_id"], "status": "pending"}).inserted_id
            assert not await authority(**scope)
            reservations.delete_one({"_id": identifier})
            assert await authority(**scope)
            assert operator[binding.epoch_database]["canonical_source_epochs"].count_documents({}) == 0
        finally:
            client.close()


@pytest.mark.asyncio
async def test_real_migration_authority_requires_exact_admitted_inventory_and_active_generation(tmp_path: Path) -> None:
    from motor.motor_asyncio import AsyncIOMotorClient
    with _qualification(tmp_path) as (operator, binding, credentials, record):
        client = AsyncIOMotorClient(credentials["backend_uri"], serverSelectionTimeoutMS=3000, retryWrites=False, retryReads=False)
        try:
            authority = GuardedMigrationAuthority(client[binding.epoch_database], binding)
            scope = dict(tenant_id="test-tenant", actor_id="existing@example.invalid",
                         database_name=binding.epoch_database, purpose="quiescent-initial-epoch-v2")
            assert not await authority(**scope)
            inventory = {"_id": scope_record_id(binding, scope["tenant_id"], scope["actor_id"]),
                "schema": record["schema"], "kind": "actor-scope", "phase": "admitted",
                "binding_sha256": binding.digest, "tenant_id": scope["tenant_id"], "actor_id": scope["actor_id"],
                "migration_authorization_sha256": record["authorization_sha256"],
                "source_inventory_sha256": record["source_scope_inventory_sha256"],
                "conversation_source_count": 3, "memory_source_count": 2}
            migrations = operator[binding.epoch_database]["canonical_source_migrations"]
            migrations.insert_one(inventory)
            assert await authority(**scope)
            assert not await authority(**dict(scope, actor_id="other@example.invalid"))
            migrations.update_one({"_id": inventory["_id"]}, {"$set": {"memory_source_count": True}})
            assert not await authority(**scope)
            migrations.update_one({"_id": inventory["_id"]}, {"$set": {"memory_source_count": 2}})
            inactive = dict(record, phase="maintenance")
            inactive["authorization_sha256"] = migration_record_digest(inactive)
            migrations.replace_one({"_id": binding.digest}, inactive)
            assert not await authority(**scope)
        finally:
            client.close()


def test_actual_scoped_roles_existing_session_retirement_preserves_source(tmp_path: Path) -> None:
    config_path = Path(_CONFIG)
    config = json.loads(config_path.read_text())
    original = SourceDeploymentBinding.from_wire(json.loads((config_path.parent / "source-binding.json").read_text()))
    suffix = uuid4().hex[:12]
    binding = replace(original, deployment_id="retirement-" + suffix,
                      conversation_database="retire_app_" + suffix,
                      memory_database="retire_memory_" + suffix,
                      epoch_database="retire_epoch_" + suffix)
    operator = MongoClient(config["uri"], serverSelectionTimeoutMS=3000, socketTimeoutMS=5000)
    credentials = None
    try:
        credentials = create_scoped_source_principals(operator, binding,
            seed_hosts=",".join("127.0.0.1:" + str(port) for port in config["ports"]),
            private_manifest=tmp_path / "source-credentials.json")
        with MongoClient(credentials["backend_uri"], serverSelectionTimeoutMS=2000) as writer:
            source = writer[binding.conversation_database]["conversation_threads"]
            source.insert_one({"_id": "existing-source", "tenant_id": "retirement-tenant",
                               "owner_id": "retirement@example.invalid", "version": 7,
                               "created_at": datetime.now(timezone.utc), "content": "preserved real Mongo document"})
        before = operator[binding.conversation_database]["conversation_threads"].find_one({"_id": "existing-source"})
        receipt = retire_source_principal(operator, binding,
            username=credentials["backend_user"], authentication_database="admin",
            old_uri=credentials["backend_uri"], source_database=binding.conversation_database,
            source_collection="conversation_threads")
        assert receipt["prior_live_session_denial_code"] in {13, 18}
        assert receipt["fresh_authentication_denial_code"] == 18
        assert receipt["sessions_kill_acknowledged"] is True
        assert all(item["observed_retired"] for item in receipt["retired_processes"])
        assert operator[binding.conversation_database]["conversation_threads"].find_one({"_id": "existing-source"}) == before
        assert receipt["current_operator_still_authenticated"] is True
        output = os.environ.get("GUARDED_RETIREMENT_RECEIPT")
        if output:
            Path(output).write_text(json.dumps(dict(receipt, actual_source_document_preserved=True,
                profile="declared-local-process", full_stack_activation_authorized=False), indent=2) + "\n")
    finally:
        if credentials:
            for kind in ("backend", "engine"):
                user = credentials[kind + "_user"]
                if operator.admin.command("usersInfo", user)["users"]:
                    operator.admin.command("dropUser", user)
                operator.admin.command("dropRole", credentials[kind + "_role"])
        for name in (binding.conversation_database, binding.memory_database, binding.epoch_database):
            operator.drop_database(name)
        operator.close()
