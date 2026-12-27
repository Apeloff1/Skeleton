"""Read-only checks on the installed Jeeves libraries and explicit laptop evidence.

The default check only exercises local input validation. No command in this
module can start inference, approve a model, repair a database or run a game.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

from skeleton.app import ai_preflight


def add_diagnostics_parser(sub) -> None:
    parser = sub.add_parser(
        "ai-diagnostics", allow_abbrev=False,
        help="check Jeeves safeguards, offline reasoning and game content without starting a model",
        description="Check installed Jeeves safeguards using local examples. No network or model startup.",
        epilog=('For context.available_token_margin, supply a JSON object on stdin with numeric '
                'context_ceiling, prompt_tokens and output_tokens. A successful check never enables generation.'),
    )
    parser.add_argument(
        "--suite", choices=("safeguards", "payloads", "reasoning", "worlds", "preflight", "all"),
        default="safeguards", help="Use payloads for local validation and desktop message limits. "
                                   "Use preflight for laptop controls, trust rules and benchmark files.",
    )
    parser.add_argument("--require-qualified", action="store_true",
                        help="list independent release requirements and exit 3 when qualification is unproven. "
                             "These local checks alone cannot qualify a release.")
    stdin = parser.add_mutually_exclusive_group()
    stdin.add_argument("--check-claims", choices=("inference", "all"),
                       help="check 9 inference or all 40 reliability input records keyed by domain in JSON on stdin "
                            "(512 KiB maximum). Supply --tenant, --subject and --model-sha256. "
                            "Checks consistency only. No proof of origin or current freshness.")
    stdin.add_argument("--measure", metavar="DOMAIN.METRIC", help="compute a local metric from JSON on stdin")
    stdin.add_argument("--check-profile", action="store_true",
                       help="validate a CPU profile on stdin (4 KiB JSON with n_ctx, max_new_tokens, threads, "
                            "gpu_layers, capacity_slots, capacity_budget_bytes, inference_ms). "
                            "Add --state-dir to check live CPU, memory and disk limits.")
    parser.add_argument("--state-dir", type=Path, help="inspect memory and disk for this absolute local folder")
    group = parser.add_argument_group("identity and optional model check (for installed model supply all five plus --state-dir)")
    group.add_argument("--model-root", type=Path, help="absolute folder with the installed model receipt")
    group.add_argument("--tenant")
    group.add_argument("--subject")
    group.add_argument("--model-sha256")
    group.add_argument("--tokenizer-sha256")
    parser.add_argument("--json", action="store_true", dest="as_json")


def _safeguards() -> dict:
    from skeleton.jeeves.native_fabric.laptop_ops.casebook import mutation_cases, successful_evidence
    from skeleton.jeeves.native_fabric.laptop_ops.runner import evaluate_domain, list_domains, registry_module

    checked = 0
    domains = list_domains()
    if len(domains) != 20:
        raise ValueError("incomplete laptop controls")
    for domain in domains:
        stages = registry_module(domain).STAGE_TYPES
        if not evaluate_domain(domain, successful_evidence(stages)).accepted:
            raise ValueError("positive control failed")
        for name, evidence in mutation_cases(stages):
            verdict = evaluate_domain(domain, evidence)
            if [v.stage for v in verdict.stages if not v.accepted] != [name]:
                raise ValueError("incorrect failed stage")
            checked += 1
    return {"domains": len(domains), "positive_examples": len(domains), "rejections_checked": checked}


def _payloads() -> dict:
    """Check every numbered entry to the shared gate, including non-echoing refusals."""
    from hashlib import sha256

    from skeleton.local_ai.gap_filler import GapFiller
    from skeleton.local_ai.ops_status import status
    from skeleton.local_ai.seam_runtime import MAX_SEAM

    def canonical(value: dict) -> bytes:
        return json.dumps(
            value, ensure_ascii=True, allow_nan=False, sort_keys=True, separators=(",", ":"),
        ).encode("ascii")

    registry = GapFiller()
    routes = [f"seam_{index:03d}" for index in range(200)]
    if MAX_SEAM != 199 or sorted(name for name in registry.list() if name.startswith("seam_")) != routes:
        raise ValueError("payload entry mismatch")
    refusals = ({"notes": ["token=example"]}, {"label": "x" * 2001}, {"count": 10**12 + 1})
    for index, name in enumerate(routes):
        payload = {"scene": "Fjelløy", "flags": [index, False, None]}
        digest = sha256(canonical(payload)).hexdigest()
        expected = canonical({"seam": index, "ok": True, "keys": 2, "data": payload, "digest": digest})
        if canonical(registry.call(name, payload)) != expected:
            raise ValueError("payload receipt mismatch")
        denied = canonical({"seam": index, "ok": False, "error": "payload refused"})
        for invalid in refusals:
            if canonical(registry.call(name, invalid.copy())) != denied:
                raise ValueError("unsafe payload refusal")

    cases = (
        ("gameforge_workflow", {"step": "export"}, {"index": 6, "next": "vision"}),
        ("artifact_plane", {"path": "notes/readme.md"}, {"path": "notes/readme.md"}),
        ("artifact_plane", {"path": "../engine.dll"}, {"error": "binary stays off the plane"}),
        ("security_ace", {"path": "secrets.env"}, {"error": "path is forbidden"}),
        ("mobile_bank_card", {"sse": True}, {"error": "mobile flag stays dark"}),
    )
    for card, data, fields in cases:
        accepted = "error" not in fields
        receipt = registry.call(card, data)
        if (receipt.get("card") != card or receipt.get("ok") is not accepted
                or any(receipt.get(key) != value for key, value in fields.items())):
            raise ValueError("local card mismatch")
    legacy = status()
    if (legacy["operational"] is not False or legacy["health"]["inference_ready"] is not False
            or legacy["seams"] != len(registry.list())):
        raise ValueError("unexpected legacy readiness or registry drift")
    return {"numbered_entries": len(routes), "receipts_checked": len(routes),
            "rejections_checked": len(routes) * len(refusals), "card_cases": len(cases),
            "legacy_inference_ready": False}


def _desktop_messages() -> dict:
    """Exercise private command framing entirely in memory, without a host or worker."""
    from io import BytesIO

    from skeleton.ai.runtime.operational_ai.laptop_runtime.contracts import ContractViolation
    from skeleton.ai.runtime.operational_ai.laptop_runtime.desktop_host import DesktopHostHold, DesktopHostLimits
    from skeleton.ai.runtime.operational_ai.laptop_runtime import desktop_protocol as protocol

    limits = DesktopHostLimits()
    # Test the UTF-8 byte limit with two-byte characters at and over the ceiling.
    prompt = "ø" * (32768 // 2)
    request = protocol.command("turn", request_id="check", prompt=prompt, context=False)
    frame = protocol.encoded(request, limit=protocol.MAX_INBOUND)
    if protocol.require_command(protocol.read_frame(BytesIO(frame))) != request:
        raise ValueError("desktop command changed")
    invalid = (
        (DesktopHostHold, lambda: DesktopHostLimits(maximum_commands=0)),
        (DesktopHostHold, lambda: DesktopHostLimits(maximum_history_messages=True)),
        (protocol.DesktopProtocolHold, lambda: protocol.read_frame(BytesIO(frame[:-1]))),
        (protocol.DesktopProtocolHold, lambda: protocol.command("status", prompt="unexpected")),
        (ContractViolation, lambda: protocol.command("turn", request_id="check", prompt=prompt + "x")),
    )
    for refusal, check in invalid:
        try:
            check()
        except refusal:
            continue
        raise ValueError("invalid desktop input admitted")
    return {"maximum_commands": limits.maximum_commands, "maximum_prompt_bytes": protocol.MAX_PROMPT,
            "rejections_checked": len(invalid), "worker_started": False}


def _check_refusal(operation, module, scope) -> None:
    """Probe absent owners only. Never substitute a test worker or temporary store."""
    from skeleton.ai.runtime.operational_ai.offline_cognition.core.contracts import CognitionError

    try:
        if operation == "memory":
            module.recall(None, scope, now_ns=1)
        elif operation == "native":
            module.probe(None, scope)
        elif operation == "replay":
            module.read(None, scope, "session", "request", "check")
        elif operation == "recover":
            module.reconcile(None, scope, "session", "request", "check")
        else:
            raise ValueError("unknown refusal check")
    except CognitionError:
        return
    raise ValueError("operation admitted an absent owner")


def _reasoning() -> dict:
    from skeleton.ai.runtime.operational_ai.offline_cognition.catalog import FAMILIES
    from skeleton.ai.runtime.operational_ai.offline_cognition.core.approved_imports import OPERATIONS, resolve_module
    from skeleton.ai.runtime.operational_ai.offline_cognition.core.casebook import run_all
    from skeleton.ai.runtime.operational_ai.offline_cognition.core.contracts import Scope
    from skeleton.ai.runtime.operational_ai.offline_cognition.core.testing import exercise

    # Closed list of pure exercises. Reject drift before allowing a new operation.
    pure = {"source", "search", "fusion", "rank", "context", "plan", "resource", "schedule",
            "permission", "privacy", "evaluate", "audit", "stream", "tool", "checkpoint", "health"}
    refusal = {"memory", "native", "replay", "recover"}
    if pure | refusal != OPERATIONS:
        raise ValueError("unexpected operation")
    cases = run_all(FAMILIES)
    scope = Scope("local", "owner", "a" * 64, "b" * 64)
    for family in FAMILIES:
        for operation in sorted(OPERATIONS):
            module = resolve_module(family, operation)
            if module.PROFILE.name != family:
                raise ValueError("profile identity mismatch")
            if operation in refusal:
                _check_refusal(operation, module, scope)
            elif not exercise(family, operation) or not exercise(family, operation, attack=True):
                raise ValueError("incorrect local reasoning outcome")
    return {"families": len(cases), "profile_cases": sum(row["cases"] for row in cases),
            "pure_checks": 2 * len(FAMILIES) * len(pure), "absent_owner_checks": len(FAMILIES) * len(refusal)}


def _reliability() -> dict:
    from skeleton.ai.runtime.operational_ai.reliability_fabric import fixtures

    cases = fixtures.run_all()
    if len({row["domain"] for row in cases}) != 40:
        raise ValueError("incomplete reliability checks")
    return {"domains": len(cases), "input_examples": sum(x["cases"] for x in cases),
            "rejections_checked": sum(x["rejected"] for x in cases)}


def _claim_owners(name: str):
    """Resolve only reviewed adapters. Input never becomes a module path."""
    if name == "native_identity":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import native_identity as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import native_identity as ledger
    elif name == "weight_custody":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import weight_custody as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import weight_custody as ledger
    elif name == "tokenizer_custody":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import tokenizer_custody as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import tokenizer_custody as ledger
    elif name == "model_capacity":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import model_capacity as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import model_capacity as ledger
    elif name == "memory_pressure":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import memory_pressure as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import memory_pressure as ledger
    elif name == "admission_queue":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import admission_queue as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import admission_queue as ledger
    elif name == "request_dedupe":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import request_dedupe as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import request_dedupe as ledger
    elif name == "context_packing":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import context_packing as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import context_packing as ledger
    elif name == "prompt_roles":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import prompt_roles as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import prompt_roles as ledger
    elif name == "output_receipt":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import output_receipt as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import output_receipt as ledger
    elif name == "stream_sequence":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import stream_sequence as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import stream_sequence as ledger
    elif name == "stream_backpressure":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import stream_backpressure as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import stream_backpressure as ledger
    elif name == "cancellation":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import cancellation as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import cancellation as ledger
    elif name == "retry_budget":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import retry_budget as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import retry_budget as ledger
    elif name == "session_scope":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import session_scope as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import session_scope as ledger
    elif name == "memory_consent":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import memory_consent as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import memory_consent as ledger
    elif name == "memory_deletion":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import memory_deletion as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import memory_deletion as ledger
    elif name == "retrieval_integrity":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import retrieval_integrity as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import retrieval_integrity as ledger
    elif name == "citation_provenance":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import citation_provenance as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import citation_provenance as ledger
    elif name == "tool_grant":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import tool_grant as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import tool_grant as ledger
    elif name == "tool_intent":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import tool_intent as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import tool_intent as ledger
    elif name == "audit_journal":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import audit_journal as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import audit_journal as ledger
    elif name == "outbox_ack":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import outbox_ack as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import outbox_ack as ledger
    elif name == "snapshot_cas":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import snapshot_cas as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import snapshot_cas as ledger
    elif name == "backup_integrity":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import backup_integrity as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import backup_integrity as ledger
    elif name == "restore_order":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import restore_order as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import restore_order as ledger
    elif name == "key_rotation":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import key_rotation as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import key_rotation as ledger
    elif name == "lease_epoch":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import lease_epoch as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import lease_epoch as ledger
    elif name == "transport_local":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import transport_local as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import transport_local as ledger
    elif name == "http_framing":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import http_framing as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import http_framing as ledger
    elif name == "device_probe":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import device_probe as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import device_probe as ledger
    elif name == "installer_attestation":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import installer_attestation as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import installer_attestation as ledger
    elif name == "process_isolation":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import process_isolation as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import process_isolation as ledger
    elif name == "health_circuit":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import health_circuit as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import health_circuit as ledger
    elif name == "metrics_sampling":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import metrics_sampling as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import metrics_sampling as ledger
    elif name == "evaluation_evidence":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import evaluation_evidence as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import evaluation_evidence as ledger
    elif name == "canary_evidence":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import canary_evidence as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import canary_evidence as ledger
    elif name == "rollout_authority":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import rollout_authority as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import rollout_authority as ledger
    elif name == "release_qualification":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import release_qualification as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import release_qualification as ledger
    elif name == "privacy_boundary":
        from skeleton.ai.runtime.operational_ai.reliability_fabric.bindings import privacy_boundary as binding
        from skeleton.ai.runtime.operational_ai.reliability_fabric.states import privacy_boundary as ledger
    else:
        raise ValueError("unknown reliability domain")
    return binding.inspect, ledger.Evidence


class _ClaimIssue(ValueError):
    """Public hint built only from fixed messages and installed domain names."""

    def __init__(self, hint: str):
        super().__init__(hint)
        self.hint = hint


def _bundle(records: dict, required: tuple, *, tenant: str, subject: str, model_sha256: str) -> dict:
    """Cross-check the independent binding, ephemeral ledger and bundle receipts."""
    from skeleton.ai.runtime.operational_ai.reliability_fabric.contracts import Rejected
    from skeleton.ai.runtime.operational_ai.reliability_fabric.flows.evidence_bundle import EvidenceBundle

    if type(records) is not dict or set(records) != set(required) or len(required) != len(records):
        raise _ClaimIssue("Supply exactly one record for each domain including " + ", ".join(required) + ".")
    bundle = EvidenceBundle(maximum=len(required))
    for name in required:
        inspect, evidence = _claim_owners(name)
        record = records[name]
        try:
            receipt = inspect(record, tenant=tenant, subject=subject, model_sha256=model_sha256)
        except Rejected as error:
            raise _ClaimIssue(f"Check the {name} record against the expected identity and model digest.") from error
        if (receipt["domain"] != name or receipt["status"] != "input-claim-validated-not-proven"
                or receipt["real_native_inference_tested"] is not False or receipt["release_certified"] is not False):
            raise ValueError("invalid input receipt")
        ledger = evidence(maximum=1)
        observed = ledger.observe(name, record)
        try:
            if observed != receipt or ledger.read(name) != receipt or bundle.add(name, record) != receipt:
                raise ValueError("receipt disagreement")
        except Rejected as error:
            raise _ClaimIssue(f"Check that {name} uses the same scope and observation time as earlier records.") from error
        finally:
            ledger.forget(name)
        if ledger.read(name) is not None:
            raise ValueError("failed to clear ephemeral ledger")
    sealed = bundle.seal(required=required)
    if (sealed.domains != tuple(sorted(required)) or sealed.source_only is not True
            or sealed.release_certified is not False):
        raise ValueError("unexpected bundle scope")
    return {"domains_checked": len(required), "bundle_sha256": sealed.evidence_sha256,
            "source_only": True, "origin_verified": False, "live_freshness_verified": False}


def _binding_controls() -> dict:
    from importlib.resources import files
    from skeleton.ai.runtime.operational_ai import reliability_fabric
    from skeleton.ai.runtime.operational_ai.reliability_fabric.catalog import domains
    from skeleton.ai.runtime.operational_ai.reliability_fabric.contracts import strict_json

    records = {}
    for name in domains():
        path = files(reliability_fabric).joinpath("cases", name, "00_valid.json")
        if path.is_symlink() or not path.is_file():
            raise ValueError("unsafe reliability example")
        with path.open("rb") as stream:
            case = strict_json(stream.read(131073), maximum=131072)
        if case["domain"] != name or case["expected"] != "accept" or case["release_claim"] is not False:
            raise ValueError("incorrect reliability example")
        records[name] = case["record"]
    return _bundle(records, domains(), tenant="local", subject="operator", model_sha256="a" * 64)


def _claims(args) -> dict:
    from skeleton.ai.runtime.operational_ai.reliability_fabric.catalog import domains
    from skeleton.ai.runtime.operational_ai.reliability_fabric.contracts import Rejected, strict_json
    from skeleton.ai.runtime.operational_ai.reliability_fabric.flows.preflight import REQUIRED_INFERENCE

    required = REQUIRED_INFERENCE if args.check_claims == "inference" else domains()
    if len(required) != (9 if args.check_claims == "inference" else 40) or sys.stdin.isatty():
        raise ValueError("incomplete claims or missing input")
    try:
        records = strict_json(sys.stdin.buffer.read(524289), maximum=524288)
    except Rejected as error:
        raise _ClaimIssue("Supply up to 512 KiB of UTF-8 JSON with unique keys and finite numbers.") from error
    return _bundle(records, required, tenant=args.tenant, subject=args.subject, model_sha256=args.model_sha256)


def _worlds() -> dict:
    from skeleton.ai.runtime.production_fabric.contracts.spec import parse_world
    from skeleton.ai.runtime.production_fabric.evaluation.structural import evaluate
    from skeleton.ai.runtime.production_fabric.planning.dialogue import validate
    from skeleton.ai.runtime.production_fabric.planning.quests import compile_quests
    from skeleton.ai.runtime.production_fabric.product.content.catalog import DIALOGUES, QUEST_ARCS, WORLDS

    if (len(WORLDS) != 72 or len(QUEST_ARCS) != 24 or QUEST_ARCS.keys() != DIALOGUES.keys()
            or {name.rsplit("_", 1)[0] for name in WORLDS} != QUEST_ARCS.keys()):
        raise ValueError("incomplete world catalog")
    states = endings = nodes = quests = 0
    for name, recipe in WORLDS.items():
        world = parse_world(recipe)
        result = evaluate(world, max_states=4096)
        if world.id != name or result["status"] != "pass" or result["structure"]["dangling"]:
            raise ValueError("invalid scene or unreachable ending")
        states += result["state_search"]["states_explored"]
        endings += len(result["state_search"]["reachable_endings"])
    for name, arc in QUEST_ARCS.items():
        nodes += validate(DIALOGUES[name], "greeting")["nodes"]
        flags = set()
        for quest in compile_quests(list(arc)):
            if not flags.issuperset(quest.requires):
                raise ValueError("unobtainable quest requirement")
            flags.update(quest.rewards)
            quests += 1
    return {"worlds": len(WORLDS), "states_explored": states, "reachable_endings": endings,
            "dialogue_nodes": nodes, "quests": quests}


def _measure(selector: str) -> dict:
    from skeleton.ai.runtime.operational_ai.agent_fabric.assurance.measurements import measure
    from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode

    domain, metric = selector.split(".")
    if sys.stdin.isatty():
        raise ValueError("supply a pipe or redirected JSON")
    counters = decode(sys.stdin.buffer.read(4097), maximum=4096)
    return measure(domain, metric, counters)


def _device(path: Path) -> dict:
    from skeleton.ai.runtime.operational_ai.laptop_runtime.device_admission import admit
    from skeleton.ai.runtime.operational_ai.laptop_runtime.device_observer import inspect_device

    if not path.is_absolute() or ".." in path.parts or not path.is_dir() or path.resolve(strict=True) != path:
        raise ValueError("expected absolute existing local state folder")
    observed = inspect_device(path)
    if observed.get("measurement_only") is not True:
        raise ValueError("expected device measurement")
    capacity = admit(observed, minimum_available_memory=0, minimum_state_bytes=0)
    return {"available_ram_bytes": capacity["memory_headroom_bytes"],
            "available_disk_bytes": capacity["storage_headroom_bytes"]}


def _profile(checks: dict, *, check_device: bool) -> dict:
    if check_device and "device" not in checks:
        raise ai_preflight.ProfileHold("Resolve the device hold before checking the requested CPU profile.")
    if sys.stdin.isatty():
        raise ai_preflight.ProfileHold("Supply the CPU profile as piped or redirected JSON.")
    return ai_preflight.check_profile(sys.stdin.buffer.read(4097), checks.get("device"))


def _model(args) -> dict:
    from skeleton.jeeves.native_fabric.laptop_doctor import inspect_laptop

    record = inspect_laptop(
        model_root=args.model_root, state_dir=args.state_dir, tenant=args.tenant, subject=args.subject,
        model_sha256=args.model_sha256, tokenizer_sha256=args.tokenizer_sha256,
    ).to_public_record()
    record["next_steps"] = [ai_preflight.MODEL_ACTIONS[code] for code in record["holds"]]
    return record


def run_diagnostics(args) -> int:
    """Keep separate failures visible. Only fixed remediation messages leave the CLI."""
    report = {"schema": "skeleton.app.ai_diagnostics.v1", "checks": {}, "holds": [],
              "model_activated": False, "release_certified": False}
    checks = [("safeguards", _safeguards, "Check the bundled laptop safeguards.")]
    if args.suite in ("payloads", "all"):
        checks.extend([
            ("payloads", _payloads, "Check the installed local payload validators and legacy readiness checks."),
            ("desktop_messages", _desktop_messages, "Check private desktop command framing and limits."),
        ])
    if args.suite in ("reasoning", "all"):
        checks.extend([
            ("reasoning", _reasoning, "Check the installed reasoning profiles and cases."),
            ("reliability", _reliability, "Check the installed reliability policies and cases."),
            ("binding_controls", _binding_controls, "Check the installed identity bindings and evidence ledgers."),
        ])
    if args.suite in ("worlds", "all"):
        checks.append(("worlds", _worlds, "Check the installed worlds, quests and dialogue."))
    if args.suite in ("preflight", "all"):
        checks.extend([
            ("laptop_controls", ai_preflight.laptop_cases, "Check the bundled laptop scenarios and validators."),
            ("trust_controls", ai_preflight.trust_cases, "Check the bundled trust examples and gate policies."),
            ("native_benchmark", ai_preflight.native_benchmark,
             "Verify the native benchmark files and execution limits against this version."),
        ])
    if args.suite in ("preflight", "all") or args.require_qualified:
        checks.append(("release_requirements", ai_preflight.release_requirements,
                       "Check the independent release requirements for this build."))
    if args.measure is not None:
        checks.append(("measurement", lambda: _measure(args.measure),
                       "Provide a known metric and its exact numeric counters as JSON on stdin."))
    if args.state_dir is not None:
        checks.append(("device", lambda: _device(args.state_dir),
                       "Check the state directory and Linux memory and disk telemetry."))
    if args.check_profile:
        checks.append(("profile", lambda: _profile(report["checks"], check_device=args.state_dir is not None),
                       "Supply all seven numeric CPU profile fields as JSON on stdin and check any device holds."))
    model = (args.model_root, args.tenant, args.subject, args.model_sha256, args.tokenizer_sha256)
    if args.check_claims is not None:
        if not all((args.tenant, args.subject, args.model_sha256)) or (
                args.model_root is not None or args.tokenizer_sha256 is not None):
            report["holds"].append("For claim checks supply only tenant, subject and model digest as identity options.")
        else:
            checks.append(("claims", lambda: _claims(args),
                           "Check the domain records, expected identity, model digest and shared observation time."))
    elif any(field is not None for field in model):
        if args.state_dir is None or not all(model):
            report["holds"].append("Provide all five model options and the state directory together.")
        else:
            checks.append(("model", lambda: _model(args), "Verify the model and state paths, identities and digests."))
    for name, check, hint in checks:
        try:
            data = check()
        except _ClaimIssue as issue:
            report["holds"].append(issue.hint if name == "claims" else hint)
        except ai_preflight.ProfileHold as issue:
            report["holds"].append(str(issue) if name == "profile" else hint)
        except Exception:
            # Never echo supplied private paths, raw counters or exception text.
            report["holds"].append(hint)
        else:
            report["checks"][name] = data
            if name == "model":
                report["holds"].extend(data["holds"])
    if args.require_qualified and report["release_certified"] is not True:
        report["holds"].append("Independent release qualification remains unverified by these local checks.")
    if args.as_json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    else:
        print("Offline checks only. No model started or release approved.")
        for name, values in report["checks"].items():
            print(name.replace("_", " ").capitalize())
            for key, value in values.items():
                if key == "next_steps":
                    for step in value:
                        print("  - " + step)
                elif isinstance(value, list) and key != "holds":
                    print(f"  {key.replace('_', ' ')}  {', '.join(value)}")
                elif key not in {"schema", "holds", "assessment"} and not key.endswith("sha256"):
                    print(f"  {key.replace('_', ' ')}  {value}")
        for hint in report["holds"]:
            print("Hold · " + (hint if " " in hint else hint.replace("_", " ")))
    return 3 if report["holds"] else 0
