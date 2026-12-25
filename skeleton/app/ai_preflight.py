"""Local contract checks and resource planning for Jeeves before model startup.

Only bundled examples and explicitly provided inputs are inspected. Source
checks cannot establish live inference, device performance or release status.
"""
from __future__ import annotations

# Digest of the ordered canonical records used by NativeQualificationRunner.
# Updating the v1 benchmark needs an explicit review of this pin.
_CORPUS_V1 = "b88ced3d40aec0baced49dad37b1a6989f455d885cc4bc440e6f9c5b167b80af"

MODEL_ACTIONS = {
    "installed_model_unavailable": "Select the approved, installed model directory.",
    "installed_source_verification_failed": "Check the installed archive receipt and verify the model files.",
    "installed_source_unverified": "Verify the installation receipt against the approved source and archive.",
    "source_rights_not_approved": "Obtain the operator's rights approval for this exact model.",
    "installed_model_digest_mismatch": "Compare the installed bytes with the independently pinned model digest.",
    "protected_native_state_unavailable": "Check private state permissions and the bound account and model.",
    "unresolved_native_custody": "Review unresolved operations before retrying any native request.",
    "insufficient_observed_memory": "Free memory within the host and container limits.",
    "insufficient_observed_disk": "Free disk space on the private state volume.",
    "device_memory_or_disk_unknown": "Verify Linux or WSL2 memory counters and access to the state volume.",
    "active_tokenizer_identity_unverified": "Verify the active tokenizer digest in the supervised acceptance run.",
    "physical_native_inference_unverified": "Obtain a real local first turn and a durable replay after restart.",
    "independent_model_rights_review_outstanding": "Obtain independent license review for these exact weights.",
    "device_pressure_and_cancellation_unqualified": "Test memory pressure and cancellation on the target device.",
    "consumer_windows_install_unqualified": "Verify a clean Windows and WSL2 installation on the target device.",
}


def laptop_cases() -> dict:
    from skeleton.ai.runtime.operational_ai.laptop_runtime.qualification.runner import DOMAINS, run_all

    rows = run_all()
    if len(DOMAINS) != 26 or len(set(DOMAINS)) != 26 or tuple(row["domain"] for row in rows) != DOMAINS:
        raise ValueError("incomplete laptop boundary coverage")
    for row in rows:
        redactions = 11 if row["domain"] == "privacy" else 0
        if (row["cases"], row["accepted"], row["rejected"], row["redacted"]) != (14, 1, 13 - redactions, redactions):
            raise ValueError("unexpected laptop case outcomes")
    return {"domains": len(rows), **{name: sum(row[name] for row in rows)
                                    for name in ("cases", "accepted", "rejected", "redacted")}}


def trust_cases() -> dict:
    from skeleton.ai.runtime.operational_ai.trust_gates.engine import domains
    from skeleton.ai.runtime.operational_ai.trust_gates.fixtures import run_all

    rows = run_all()
    if (len(set(domains())) != 20 or len(rows) != 20 or tuple(row["gate"] for row in rows) != domains()
            or any((row["total"], row["accepted"], row["rejected"]) != (12, 2, 10) for row in rows)):
        raise ValueError("incomplete trust gate coverage")
    return {"domains": len(rows), "cases": sum(row["total"] for row in rows),
            "accepted": sum(row["accepted"] for row in rows), "rejected": sum(row["rejected"] for row in rows)}


def native_benchmark() -> dict:
    """Check the exact source benchmark against the runner's limits without generating answers."""
    from skeleton.ai.runtime.operational_ai.native_qualification.canonical import encode, sha256
    from skeleton.ai.runtime.operational_ai.native_qualification.contracts import ExecutionLimits
    from skeleton.ai.runtime.operational_ai.native_qualification.corpus import CASES_PER_DOMAIN, DOMAINS, iter_cases
    from skeleton.ai.runtime.operational_ai.native_qualification.policy import Threshold

    limits = ExecutionLimits()
    policy = Threshold()
    cases = tuple(iter_cases())
    unique_inputs = len({tuple(step.prompt for step in case.steps) for case in cases})
    if unique_inputs != len(cases) or len(cases) != len(DOMAINS) * CASES_PER_DOMAIN:
        raise ValueError("incomplete benchmark or duplicate input")
    digest = sha256(encode([case.record() for case in cases]))
    if digest != _CORPUS_V1 or len(cases) > limits.max_cases or any(
        len(case.steps) > limits.max_steps_per_case for case in cases
    ):
        raise ValueError("native corpus changed or exceeds execution limits")
    return {
        "corpus_sha256": digest, "domains": len(DOMAINS), "planned_cases": len(cases),
        "unique_inputs": unique_inputs,
        "planned_turns": sum(len(case.steps) for case in cases),
        "planned_checks": sum(len(step.checks) for case in cases for step in case.steps),
        "critical_cases": sum(case.severity == "critical" for case in cases),
        "minimum_total_passes": (len(cases) * policy.minimum_total_percent + 99) // 100,
        "minimum_passes_per_domain": (CASES_PER_DOMAIN * policy.minimum_domain_percent + 99) // 100,
        "all_critical_required": policy.critical_must_pass, "maximum_failed_calls": policy.maximum_failed_calls,
        "run_budget_ms": limits.max_total_wall_ms, "cases_executed": 0, "qualification_issued": False,
    }


def release_requirements() -> dict:
    """Report unproven independent evidence. Never treat a CLI flag as proof."""
    from skeleton.ai.runtime.operational_ai.laptop_runtime.readiness import release_holds
    from skeleton.ai.runtime.operational_ai.native_qualification.quality_hold import assess
    from skeleton.ai.runtime.operational_ai.trust_gates.applications.release_evidence import REQUIRED

    evidence = assess(())
    laptop = release_holds()
    if (evidence["release_qualified"] is not False or evidence["evidence_inventory_complete"] is not False
            or evidence["proven"] != 0 or evidence["required"] != len(set(evidence["missing"]))
            or not evidence["missing"] or not REQUIRED or laptop.get("release_certified") is not False
            or any(value is not False for value in laptop.values())):
        raise ValueError("unexpected qualification without independent evidence")
    return {"status": "held", "independent_evidence_required": evidence["required"],
            "independent_evidence_verified": evidence["proven"], "unverified": evidence["missing"],
            "laptop_unverified": [name for name in laptop if name != "release_certified"],
            "required_head_checks": list(REQUIRED), "release_certified": False,
            "evidence_scope": "local checks only",
            "next_steps": [
                "Verify approved weights, tokenizer and the private state directory with the model options.",
                "Collect real local generation, restart, privacy and target-device acceptance evidence.",
                "Obtain independent review and successful checks for the exact revision.",
            ]}


class ProfileHold(ValueError):
    """Fixed, non-sensitive guidance suitable for display in the CLI."""


def check_profile(raw: bytes, device: dict | None) -> dict:
    """Check one proposed CPU profile. No data is written and no limits change."""
    from skeleton.ai.runtime.operational_ai.laptop_runtime.contracts import exact, safe_json
    from skeleton.ai.runtime.operational_ai.laptop_runtime.deployment_profile import LaptopProfile
    from skeleton.ai.runtime.operational_ai.laptop_runtime.preflight import validate_native_shape

    fields = LaptopProfile.__dataclass_fields__
    try:
        values = exact(safe_json(raw, ceiling=4096), required=fields)
    except ValueError as error:
        raise ProfileHold("Supply one JSON object up to 4 KiB containing exactly "
                          + ", ".join(fields) + ".") from error
    try:
        profile = LaptopProfile(**values)
    except ValueError as error:
        raise ProfileHold("Use whole numbers within the laptop profile limits. "
                          "Keep max_new_tokens below n_ctx.") from error
    validate_native_shape(n_ctx=profile.n_ctx, max_new_tokens=profile.max_new_tokens,
                          n_threads=profile.threads, gpu_layers=profile.gpu_layers,
                          capacity_budget_bytes=profile.capacity_budget_bytes,
                          capacity_slots=profile.capacity_slots, inference_ms=profile.inference_ms)
    if profile.gpu_layers:
        raise ProfileHold("Set gpu_layers to 0 for this CPU-only check. GPU memory cannot be verified.")
    result = {"prompt_token_ceiling": profile.n_ctx - profile.max_new_tokens,
              "limits_applied": False, "model_fit_verified": False, "gpu_memory_verified": False,
              "resource_floors_checked": False, "device_certified": False}
    if device is None:
        return result

    from skeleton.ai.runtime.operational_ai.laptop_runtime.desktop_capacity_plan import (
        CgroupObservation, observe_cgroup, observe_cpu,
    )
    from skeleton.ai.runtime.operational_ai.laptop_runtime.desktop_preload_admission import PreloadPolicy

    # Reuse the validated device snapshot from diagnostics. The process-specific
    # controller may impose a lower limit than the visible filesystem root.
    try:
        controller = observe_cgroup()
        cpu = observe_cpu()
        if type(controller) is not CgroupObservation or type(cpu) is not int or not 1 <= cpu <= 4096:
            raise ValueError("invalid resource observation")
    except (OSError, ValueError) as error:
        raise ProfileHold("Check Linux or WSL2 CPU affinity and process resource counters.") from error
    if controller.cpu_quota_cores is not None:
        cpu = min(cpu, controller.cpu_quota_cores)
    effective = device["available_ram_bytes"]
    if controller.memory_available_bytes is not None:
        effective = min(effective, controller.memory_available_bytes)
    policy = PreloadPolicy()
    reserve = max(policy.minimum_system_reserve_bytes, effective // 8)
    requested = profile.capacity_budget_bytes + reserve
    if profile.threads > cpu:
        raise ProfileHold("Lower threads to fit the CPU affinity and process quota.")
    if effective < requested:
        raise ProfileHold("Free memory or lower capacity_budget_bytes to leave the required system reserve.")
    if device["available_disk_bytes"] < policy.minimum_state_free_bytes:
        raise ProfileHold("Free space on the state volume before using this profile.")
    return {**result, "resource_floors_checked": True, "available_cpu_cores": cpu,
            "effective_available_ram_bytes": effective, "controller": controller.source,
            "memory_headroom_bytes": effective - requested, "system_reserve_bytes": reserve,
            "storage_headroom_bytes": device["available_disk_bytes"] - policy.minimum_state_free_bytes}
