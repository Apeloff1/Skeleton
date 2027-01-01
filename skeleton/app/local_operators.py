"""Explicit local tools for checking authored projects and model candidates."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

# These are the only non-help operations callable without acknowledging local
# control. They accept no further arguments, including abbreviated switches.
_READ_ONLY = {
    "guards": (),
    "candidate": ("--inventory",),
    "supervised": ("--inventory",),
    "genesis": ("--vectors",),
    "qualification": ("--inventory",),
}


def model_lab(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m skeleton app model-lab", allow_abbrev=False,
        description="Run an offline policy check or inspect the installed native AI datasets. "
                    "Choose an owner and use --help for its candidate and measurement options.",
        epilog="Place --trusted-local-operator before the owner for any other operation. "
               "Training also needs --approve-candidate-only. No command promotes or serves weights.",
    )
    parser.add_argument("--trusted-local-operator", action="store_true")
    parser.add_argument("owner", choices=tuple(_READ_ONLY))
    parser.add_argument("options", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    owner, options = args.owner, args.options
    if owner == "guards":
        if options in (["--help"], ["-h"]):
            print("Run the installed guard scenarios locally without a model or network.")
            return 0
        if options:
            parser.error("guards takes no options")
        from skeleton.ai.runtime.operational_ai.guarded_request.cli import main as guards
        return guards()
    if not options:
        options = list(_READ_ONLY[owner])
    elif tuple(options) != _READ_ONLY[owner] and options not in (["--help"], ["-h"]):
        if not args.trusted_local_operator:
            parser.error("place --trusted-local-operator before the owner to use operator options")
    if owner == "candidate":
        from skeleton.ai.runtime.operational_ai.native_candidate import cli
        strict = cli.parser()
    elif owner == "supervised":
        from skeleton.ai.runtime.operational_ai.native_supervised import cli
        strict = cli.parser()
    elif owner == "genesis":
        from skeleton.ai.runtime.operational_ai.native_genesis import cli
        strict = cli.build_parser()
    else:
        from skeleton.ai.runtime.operational_ai.native_qualification import cli
        strict = cli._parser()
    # Check the exact operator switches before handing control to the original
    # owner. The standalone legacy CLIs may accept prefix abbreviations.
    strict.prog = f"{parser.prog} {owner}"
    strict.allow_abbrev = False
    request = strict.parse_args(options)
    if owner == "qualification" and request.run_native and not request.tokenizer_sha256:
        parser.error("native measurements require an explicit --tokenizer-sha256 pin")
    return cli.main(options)


def add_godot_parser(sub) -> None:
    parser = sub.add_parser(
        "godot-check", allow_abbrev=False,
        help="inspect local Godot project settings, scenes, scripts and export presets",
        description="Static project checks only. No engine, export, custom scripts or plugins run.",
    )
    parser.add_argument("projects", type=Path, nargs="*")
    parser.add_argument("--trusted-local-operator", action="store_true")
    parser.add_argument("--cases", action="store_true", help="list available checks without opening any project")
    parser.add_argument("--json", action="store_true", dest="as_json")


def godot_check(args) -> int:
    if args.cases:
        if args.projects:
            print("Choose --cases or supply project directories.", file=sys.stderr)
            return 2
        from skeleton.godot_export.cases import CASES
        checks = [{"case": c.id, "severity": int(c.severity), "title": c.title} for c in CASES.values()]
        if args.as_json:
            print(json.dumps(checks, sort_keys=True))
        else:
            for c in checks:
                print(f"{c['case']}  {c['title']}")
        return 0
    if not args.trusted_local_operator or not 1 <= len(args.projects) <= 16:
        print("Supply --trusted-local-operator and 1 to 16 trusted project folders.", file=sys.stderr)
        return 2
    from skeleton.godot_export.certify import Options, certify_many
    try:
        reports = certify_many(args.projects, Options())
        checked = [{
            "project": str(path), "passed": bool(rep.results) and not rep.failures,
            "checks": [case.to_dict() for case in rep.results],
        } for path, rep in zip(args.projects, reports, strict=True)]
    except (ValueError, OSError, UnicodeError, RecursionError, RuntimeError):
        print("Cannot inspect project. Check local project files and permissions.", file=sys.stderr)
        return 2
    report = {"scope": "static", "engine_run": False, "export_run": False,
              "release_certified": False, "projects": checked}
    if args.as_json:
        print(json.dumps(report, sort_keys=True, default=str))
    else:
        for row in checked:
            print(f"{row['project']}  {'PASS' if row['passed'] else 'CHECK'} (static only)")
            for check in row["checks"]:
                if not check["passed"]:
                    print("  ", check)
    return 0 if all(row["passed"] for row in checked) else 1


def _pressure_window() -> dict:
    """Compare live counters. An absent or reset baseline cannot prove low pressure."""
    import os
    import time

    from skeleton.app.offline_cgroup_events import CgroupPressureTracker, probe_cgroup_events
    from skeleton.app.offline_cpu_thermal import CPUThermalController, probe_cpu_thermal
    from skeleton.app.offline_cpu_throttle import CPUThrottleController, probe_cpu_throttle
    from skeleton.app.offline_io_pressure import IOPressureController, probe_io_pressure
    from skeleton.app.offline_reclaim_pressure import ReclaimPressureController, probe_reclaim_counters
    from skeleton.app.offline_swap_churn import SwapChurnController, probe_swap_counters

    events = CgroupPressureTracker()
    thermal = CPUThermalController()
    throttle = CPUThrottleController()
    io = IOPressureController()
    reclaim = ReclaimPressureController()
    swap = SwapChurnController()
    # Host VM rates need physical RAM, which can exceed the process's cgroup limit.
    try:
        pages, size = os.sysconf("SC_PHYS_PAGES"), os.sysconf("SC_PAGE_SIZE")
        physical_ram = pages * size if pages > 0 and size > 0 else None
    except (AttributeError, OSError, ValueError):
        physical_ram = None
    event_samples = []
    for sample in range(2):
        if sample:
            time.sleep(0.15)
        event_samples.append(probe_cgroup_events())
        events.sample(event_samples[-1])
        thermal.observe(probe_cpu_thermal())
        throttle.observe(probe_cpu_throttle())
        io.observe(probe_io_pressure())
        if physical_ram:
            reclaim.observe(probe_reclaim_counters(), physical_ram_bytes=physical_ram)
            swap.observe(probe_swap_counters(), physical_ram_bytes=physical_ram)

    before, after = event_samples
    comparable = (before is not None and after is not None and before.scope == after.scope
                  and all(getattr(after, key) >= getattr(before, key)
                          for key in ("high", "maximum", "oom", "oom_kill")))
    cg = events.snapshot()
    cpu = throttle.snapshot()
    heat = thermal.snapshot()
    stalls = io.snapshot()
    vm = reclaim.snapshot()
    churn = swap.snapshot()

    # A hold can persist across missing readings. Never replace one with "unknown".
    def pressure(hold, measured):
        return hold if measured or hold else None

    return {
        "cgroup_events": {
            "scope": cg["scope"],
            "hold": pressure(cg["high_backpressure"] or cg["oom_backpressure"], comparable),
            "oom_transitions": cg["oom_transitions"] if comparable else None,
        },
        "cpu_thermal": {
            "hold": pressure(heat["thermal_backpressure"], heat["trip_measured"]),
            "sensor_identity_drift": heat["sensor_identity_drift"] if heat["measured"] else None,
            "sensors": heat["sensors"],
        },
        "cpu_throttle": {
            "hold": pressure(cpu["backpressure"], cpu["observed_throttled_ratio"] is not None),
            "ratio": cpu["observed_throttled_ratio"],
        },
        "io": {
            "scope": stalls["scope"],
            "hold": pressure(stalls["congested"], stalls["measured"]),
            "some_avg10_percent": stalls["some_avg10_percent"],
            "full_avg10_percent": stalls["full_avg10_percent"],
        },
        "reclaim": {
            "scope": vm["scope"],
            "hold": pressure(vm["backpressure"], vm["scanned_ram_fraction_per_s"] is not None),
            "scanned_ram_fraction_per_s": vm["scanned_ram_fraction_per_s"],
            "major_fault_ram_fraction_per_s": vm["major_fault_ram_fraction_per_s"],
        },
        "swap": {
            "scope": churn["scope"],
            "hold": pressure(churn["backpressure"], churn["observed_bytes_per_second"] is not None),
            "bytes_per_second": churn["observed_bytes_per_second"],
        },
    }


def _resource_report(args: argparse.Namespace) -> dict:
    from dataclasses import asdict, replace
    import time

    from skeleton.app.offline_cgroup_memory_headroom import (
        CgroupMemoryUnavailable, probe_cgroup_memory_headroom,
    )
    from skeleton.app.offline_cgroup_swap_headroom import CgroupSwapUnavailable, probe_cgroup_swap_headroom
    from skeleton.app.offline_cpu_budget import plan_cpu_workers, probe_cpu_topology, probe_memory_topology
    from skeleton.app.offline_energy_budget import plan_energy_workers, probe_power
    from skeleton.app.offline_energy_hysteresis import EnergyHysteresis

    topology = probe_cpu_topology()
    pressure = _pressure_window()
    memory = probe_memory_topology()
    holds = [name for name, reading in pressure.items() if reading["hold"]]
    unknown = [name for name, reading in pressure.items() if reading["hold"] is None]
    try:
        group = probe_cgroup_memory_headroom()
    except (CgroupMemoryUnavailable, OSError):
        group = None
        holds.append("cgroup_limit_unverified")
    try:
        swap = probe_cgroup_swap_headroom()
    except (CgroupMemoryUnavailable, CgroupSwapUnavailable, OSError):
        swap = None

    if group is not None:
        if group.hard_hold:
            holds.append("cgroup_memory")
        if (group.headroom_bytes is not None and memory.available_bytes is not None
                and group.headroom_bytes < memory.available_bytes):
            memory = replace(memory, available_bytes=group.headroom_bytes, source="cgroup-ancestor-bound")

    budget = plan_cpu_workers(
        topology, memory, operator_max_workers=args.max_workers,
        bytes_per_worker=args.memory_per_worker_mib << 20,
        memory_reserve_bytes=args.memory_reserve_mib << 20,
        interactive_cpu_reserve=args.interactive_reserve,
    )
    # A recovery check starts with a fresh gate and independent readings.
    # The operator's CPU/memory ceiling stays fixed throughout this short window.
    gate = EnergyHysteresis() if args.sample_recovery else None
    history = []
    for index in range(gate.policy.recovery_samples if gate else 1):
        if index:
            time.sleep(0.15)
        sampled_ns = time.monotonic_ns()
        power = probe_power()
        energy = plan_energy_workers(budget, power)
        if gate:
            receipt = gate.step(energy, sampled_ns=sampled_ns, now_ns=time.monotonic_ns())
            history.append(asdict(receipt))
    estimate = history[-1]["admitted_workers"] if history else energy.allowed_workers

    for name, value in (
        ("available_memory", memory.available_bytes), ("physical_cores", topology.physical_cores),
        ("temperature", power.cpu_temperature_c), ("battery", power.battery_percent),
        ("ac_power", power.on_ac), ("cgroup_memory", group), ("cgroup_swap", swap),
    ):
        if value is None:
            unknown.append(name)
    if "unavailable" in topology.quota_source:
        unknown.append("cpu_quota")

    return {
        "schema": "skeleton.app.resource-check.v1",
        "advisory_only": True,
        "workers_started": 0,
        "estimated_workers": 0 if holds else estimate,
        "recovery": history,
        "holds": holds,
        "unknown": sorted(unknown),
        "policy": {name: value for name, value in vars(args).items() if name != "as_json"},
        "cpu": asdict(budget),
        "energy": asdict(energy),
        "pressure": pressure,
        "cgroup_memory": asdict(group) if group is not None else None,
        "cgroup_swap": asdict(swap) if swap is not None else None,
    }


def resource_check(argv: list[str]) -> int:
    """Report a local workload estimate without granting or starting any work."""
    parser = argparse.ArgumentParser(
        prog="python -m skeleton app resource-check", allow_abbrev=False,
        description="Estimate CPU workers for local jobs. Checks live memory, power and pressure. "
                    "Read-only. No workers start and no OS settings change.",
    )
    parser.add_argument("--max-workers", type=int, default=8, help="worker ceiling (1 to 256, default 8)")
    parser.add_argument("--memory-per-worker-mib", type=int, default=256, help="expected MiB per worker (default 256)")
    parser.add_argument("--memory-reserve-mib", type=int, default=512, help="MiB to keep free (default 512)")
    parser.add_argument("--interactive-reserve", type=int, default=1, help="CPUs left for interactive work (default 1)")
    parser.add_argument("--sample-recovery", action="store_true",
                        help="estimate a cold start after three live power samples with gradual recovery")
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)
    if not (1 <= args.max_workers <= 256 and 1 <= args.memory_per_worker_mib <= 2**31
            and 0 <= args.memory_reserve_mib <= 2**31 and 0 <= args.interactive_reserve <= 4096):
        parser.error("use a positive worker count and memory size with nonnegative reserves")
    try:
        report = _resource_report(args)
    except (OSError, ValueError, OverflowError):
        print("Cannot estimate workers. Check CPU reserve, memory settings and local telemetry.", file=sys.stderr)
        return 2
    if args.as_json:
        print(json.dumps(report, sort_keys=True, allow_nan=False))
    else:
        print(f"Estimated workers  {report['estimated_workers']} of {args.max_workers}   (advisory only)")
        print(f"CPU and memory     {report['cpu']['workers']}   {report['cpu']['reason']}")
        print(f"Power and heat     {report['energy']['allowed_workers']}   {report['energy']['reason']}")
        if report["recovery"]:
            latest = report["recovery"][-1]
            print(f"Cold start         {latest['admitted_workers']}   {latest['reason']}")
        if report["holds"]:
            print("Pause local work  ", ", ".join(report["holds"]))
        if report["unknown"]:
            print("Unknown           ", ", ".join(report["unknown"]))
    return 0
