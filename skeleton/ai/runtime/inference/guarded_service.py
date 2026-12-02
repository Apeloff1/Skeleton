"""Fail-closed pre/postflight facade over Skeleton's canonical local inference engine.

Production composition MUST use a trusted reader that derives snapshots from
authorized conversation state, an independent reviewer, the actual backend
tokenizer and native sampler constraints. This interface never promotes a
client-supplied root or a model's own review into authority.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import math
import time
from typing import Any, Protocol

from skeleton.context.pre_delivery_guard import (
    DeliveryContract,
    GuardedLocalInference,
    PreDeliveryReceipt,
    TrustedContextSnapshot,
)
from skeleton.context.sealed_sandwich import (
    SealedContextBoundaryError,
    SealedContextError,
    SealedContextReplayError,
)


class TrustedSnapshotReader(Protocol):
    """Resolve an independently authorized canonical snapshot, not user metadata."""

    async def resolve(
        self, *, tenant_scope_id: str, context_id: str, request_digest: str
    ) -> TrustedContextSnapshot: ...


@dataclass(frozen=True, slots=True)
class GuardedGeneration:
    result: Any
    receipt: PreDeliveryReceipt
    canonical_snapshot_version: int
    delivery_authorization: Any | None = None


class CanonicalGuardedLocalService:
    """Local inference with mandatory admission and double-checked authority.

    The app's composition root must route protected operations to this facade
    rather than invoking the unguarded LocalInferenceEngine.generate path.
    """

    def __init__(
        self, guard: GuardedLocalInference, *, snapshots: TrustedSnapshotReader,
        source_timeout_seconds: float = 5.0,
        activation_gate: Any | None = None,
    ) -> None:
        if not isinstance(guard, GuardedLocalInference) or not callable(
            getattr(snapshots, "resolve", None)
        ):
            raise SealedContextError("guard and authoritative snapshot reader required")
        if (isinstance(source_timeout_seconds, bool)
                or not isinstance(source_timeout_seconds, (int, float))
                or not math.isfinite(source_timeout_seconds)
                or not 0 < source_timeout_seconds <= 30):
            raise SealedContextError("source authority timeout must be finite and within 30 seconds")
        self.guard = guard
        self.snapshots = snapshots
        self.source_timeout_seconds = float(source_timeout_seconds)
        if activation_gate is not None:
            from .compose_activation import MongoGuardedActivation, ExecutionScopedMongoGuardedActivation
            if type(activation_gate) not in (MongoGuardedActivation, ExecutionScopedMongoGuardedActivation):
                raise SealedContextBoundaryError("trusted Compose activation gate required")
        self.activation_gate = activation_gate

    async def _read(
        self, *, tenant_scope_id: str, context_id: str, request_digest: str,
        deadline: float | None = None,
    ) -> TrustedContextSnapshot:
        timeout = self.source_timeout_seconds
        if deadline is not None:
            if (isinstance(deadline, bool) or not isinstance(deadline, (int, float))
                    or not math.isfinite(deadline)):
                raise SealedContextBoundaryError("local inference deadline is invalid")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SealedContextBoundaryError("local inference deadline elapsed before authority read")
            timeout = min(timeout, remaining)
        # The canonical source permit belongs to the owning asyncio task.
        # timeout() preserves that custody while bounding initial admission,
        # pre-dispatch revalidation and final delivery checks alike.
        try:
            async with asyncio.timeout(timeout):
                snapshot = await self.snapshots.resolve(
                    tenant_scope_id=tenant_scope_id, context_id=context_id,
                    request_digest=request_digest,
                )
        except TimeoutError:
            raise SealedContextBoundaryError("canonical source authority timed out") from None
        except Exception:
            # Source callbacks may include private conversation or connection
            # data in their exception text or causes. Authority failure still
            # denies admission/delivery, without publishing callback details.
            raise SealedContextBoundaryError("canonical source authority unavailable") from None
        if deadline is not None and time.monotonic() >= deadline:
            raise SealedContextBoundaryError("local inference deadline elapsed during authority read")
        if not isinstance(snapshot, TrustedContextSnapshot):
            raise SealedContextBoundaryError("snapshot reader returned unverified state")
        if snapshot.tenant_id != tenant_scope_id or snapshot.context_id != context_id:
            raise SealedContextBoundaryError("snapshot reader crossed authorized scope")
        return snapshot

    async def generate(
        self, request: Any, *, tenant_scope_id: str, context_id: str,
        contract: DeliveryContract = DeliveryContract(), **engine_options: Any,
    ) -> GuardedGeneration:
        from .compose_activation import ExecutionScopedMongoGuardedActivation
        if type(self.activation_gate) is ExecutionScopedMongoGuardedActivation:
            metadata=await self.activation_gate.resolve_execution_scope(
                tenant_scope_id=tenant_scope_id,context_id=context_id,
                request_digest=getattr(request,"digest",None))
            async with self.activation_gate.execution_scope(metadata):
                return await self._generate_in_scope(request,tenant_scope_id=tenant_scope_id,
                    context_id=context_id,contract=contract,**engine_options)
        return await self._generate_in_scope(request,tenant_scope_id=tenant_scope_id,
            context_id=context_id,contract=contract,**engine_options)

    async def _generate_in_scope(
        self, request: Any, *, tenant_scope_id: str, context_id: str,
        contract: DeliveryContract = DeliveryContract(), **engine_options: Any,
    ) -> GuardedGeneration:
        if (
            not isinstance(tenant_scope_id, str) or not tenant_scope_id
            or not isinstance(context_id, str) or not context_id
            or not isinstance(contract, DeliveryContract)
        ):
            raise SealedContextBoundaryError("canonical guard scope or contract missing")
        if any(key in engine_options for key in (
            "snapshot", "tenant_scope_id", "contract", "prepared_input", "_before_dispatch",
        )):
            raise SealedContextBoundaryError("caller attempted to override guarded authority")
        digest = getattr(request, "digest", None)
        if not isinstance(digest, str) or not digest:
            raise SealedContextError("request needs a deterministic input digest")
        # Compose may require an independently verified Mongo activation. The
        # permit is rechecked across dispatch and before the answer is released.
        permit = (
            await self.activation_gate.assert_active()
            if self.activation_gate is not None else None
        )
        before = await self._read(
            tenant_scope_id=tenant_scope_id, context_id=context_id,
            request_digest=digest, deadline=engine_options.get("deadline"),
        )

        async def check_before_dispatch() -> None:
            if self.activation_gate is not None:
                await self.activation_gate.assert_active(permit)
            current = await self._read(
                tenant_scope_id=tenant_scope_id, context_id=context_id,
                request_digest=digest, deadline=engine_options.get("deadline"),
            )
            if current != before:
                raise SealedContextReplayError("canonical context changed before local inference")
            # An epoch may be revoked while the source reader awaits Mongo.
            # Recheck after that await, not only before it.
            if self.activation_gate is not None:
                await self.activation_gate.assert_active(permit)

        result, receipt = await self.guard.generate(
            request, snapshot=before, tenant_scope_id=tenant_scope_id,
            contract=contract, _before_dispatch=check_before_dispatch, **engine_options,
        )
        # Local model generation happened, but no answer has been released.
        # Reject concurrent edits, revocations and policy/version changes.
        after = await self._read(
            tenant_scope_id=tenant_scope_id, context_id=context_id,
            request_digest=digest, deadline=engine_options.get("deadline"),
        )
        if after != before:
            raise SealedContextReplayError("canonical context changed during local inference")
        if self.activation_gate is not None:
            await self.activation_gate.assert_active(permit)
        from .compose_activation import ExecutionScopedMongoGuardedActivation
        authorization = None
        if type(self.activation_gate) is ExecutionScopedMongoGuardedActivation:
            authorization = await self.activation_gate.authorize_delivery(
                permit, request=request, result=result, receipt=receipt,
            )
        return GuardedGeneration(result, receipt, after.snapshot_version, authorization)

    async def generate_adaptive(self, requests, *, tenant_scope_id: str, context_id: str,
                                policy, evaluator_id: str, assess,
                                contract: DeliveryContract = DeliveryContract(), deadline=None):
        """Trusted app-owned adaptive generation; every round crosses this guard."""
        from .adaptive_reasoning import run_guarded
        return await run_guarded(self, requests, tenant_scope_id=tenant_scope_id,
                                 context_id=context_id, policy=policy, evaluator_id=evaluator_id,
                                 assess=assess, contract=contract, deadline=deadline)
