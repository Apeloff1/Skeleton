"""Read-only checks on the installed Jeeves libraries and explicit laptop evidence.

The default check only exercises local input validation. No command in this
module can start inference, approve a model, repair a database or run a game.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys


def add_diagnostics_parser(sub) -> None:
    parser = sub.add_parser(
        "ai-diagnostics", allow_abbrev=False,
        help="check Jeeves safeguards, offline reasoning and game content without starting a model",
        description="Check installed Jeeves safeguards using local examples. No network or model access.",
        epilog=('For context.available_token_margin, supply a JSON object on stdin with numeric '
                'context_ceiling, prompt_tokens and output_tokens. A successful check never enables generation.'),
    )
    parser.add_argument("--suite", choices=("safeguards", "reasoning", "worlds", "all"),
                        default="safeguards", help="run additional checks on the installed software")
    parser.add_argument("--measure", metavar="DOMAIN.METRIC", help="compute a local metric from JSON on stdin")
    parser.add_argument("--state-dir", type=Path, help="inspect memory and disk for this absolute local folder")
    group = parser.add_argument_group("optional read-only installed model check (supply all five plus --state-dir)")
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
    from skeleton.ai.runtime.operational_ai.laptop_runtime.device_observer import inspect_device

    if not path.is_absolute() or ".." in path.parts or path.is_symlink() or not path.is_dir():
        raise ValueError("expected absolute existing local state folder")
    observed = inspect_device(path)
    return {"available_ram_bytes": observed["effective_memory_available_bytes"],
            "available_disk_bytes": observed["state_storage_available_bytes"]}


def _model(args) -> dict:
    from skeleton.jeeves.native_fabric.laptop_doctor import inspect_laptop

    return inspect_laptop(
        model_root=args.model_root, state_dir=args.state_dir, tenant=args.tenant, subject=args.subject,
        model_sha256=args.model_sha256, tokenizer_sha256=args.tokenizer_sha256,
    ).to_public_record()


def run_diagnostics(args) -> int:
    """Keep separate failures visible. Only fixed remediation messages leave the CLI."""
    report = {"schema": "skeleton.app.ai_diagnostics.v1", "checks": {}, "holds": [],
              "model_activated": False, "release_certified": False}
    checks = [("safeguards", _safeguards, "Check the bundled laptop safeguards.")]
    if args.suite in ("reasoning", "all"):
        checks.extend([
            ("reasoning", _reasoning, "Check the installed reasoning profiles and cases."),
            ("reliability", _reliability, "Check the installed reliability policies and cases."),
        ])
    if args.suite in ("worlds", "all"):
        checks.append(("worlds", _worlds, "Check the installed worlds, quests and dialogue."))
    if args.measure is not None:
        checks.append(("measurement", lambda: _measure(args.measure),
                       "Provide a known metric and its exact numeric counters as JSON on stdin."))
    if args.state_dir is not None:
        checks.append(("device", lambda: _device(args.state_dir),
                       "Check the state directory and Linux memory and disk telemetry."))
    model = (args.model_root, args.tenant, args.subject, args.model_sha256, args.tokenizer_sha256)
    if any(field is not None for field in model):
        if args.state_dir is None or not all(model):
            report["holds"].append("Provide all five model options and the state directory together.")
        else:
            checks.append(("model", lambda: _model(args), "Verify the model and state paths, identities and digests."))
    for name, check, hint in checks:
        try:
            data = check()
        except Exception:
            # Never echo supplied private paths, raw counters or exception text.
            report["holds"].append(hint)
        else:
            report["checks"][name] = data
            if name == "model":
                report["holds"].extend(data["holds"])
    if args.as_json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    else:
        print("Offline checks only. No model started or release approved.")
        for name, values in report["checks"].items():
            print(name.replace("_", " ").capitalize())
            for key, value in values.items():
                if key not in {"schema", "holds", "assessment"} and not key.endswith("sha256"):
                    print(f"  {key.replace('_', ' ')}  {value}")
        for hint in report["holds"]:
            print("Hold · " + hint.replace("_", " "))
    return 3 if report["holds"] else 0
