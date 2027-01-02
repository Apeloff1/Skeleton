"""Read-only resource-check exercises live admission code with controlled counter snapshots."""
import json

import pytest

from skeleton.app import offline_cpu_budget as cpu
from skeleton.app import offline_energy_budget as energy
from skeleton.app.cli import run_app_cli
from skeleton.app.offline_cgroup_events import CgroupEvents
from skeleton.app.offline_cgroup_memory_headroom import CgroupMemoryHeadroom, CgroupMemoryUnavailable
from skeleton.app.offline_cpu_thermal import CPUThermalSensor
from skeleton.app.offline_cpu_throttle import CPUThrottleSample
from skeleton.app.offline_io_pressure import IOPressure

MIB = 1 << 20


@pytest.fixture
def probes(monkeypatch):
    def supply(owner, *values):
        samples = iter(values)
        monkeypatch.setattr(
            "skeleton.app.offline_" + owner,
            lambda: next(samples, values[-1]),
        )

    supply("cpu_budget.probe_cpu_topology",
           cpu.CpuTopology(8, 4, 6.0, None, "affinity", "quota", "unavailable", "fixture"))
    supply("cpu_budget.probe_memory_topology", cpu.MemoryTopology(8192 * MIB, 4096 * MIB, "fixture"))
    supply("energy_budget.probe_power", energy.PowerObservation(90, True, 42, "bat", "ac", "thermal"))
    supply("cpu_thermal.probe_cpu_thermal", ())
    for owner in ("cgroup_memory_headroom", "cgroup_swap_headroom", "cgroup_events",
                  "cpu_throttle", "io_pressure", "reclaim_counters", "swap_counters"):
        module = {"reclaim_counters": "reclaim_pressure", "swap_counters": "swap_churn"}.get(owner, owner)
        supply(f"{module}.probe_{owner}", None)
    monkeypatch.setattr("time.sleep", lambda _: None)
    return supply


def report(capsys, *args):
    assert run_app_cli(["resource-check", "--json", *args]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["advisory_only"] and result["workers_started"] == 0
    assert 0 <= result["estimated_workers"] <= result["energy"]["allowed_workers"] <= result["cpu"]["workers"]
    return result


def test_missing_sensors_stay_unknown_and_do_not_authorize_work(probes, capsys, monkeypatch):
    probes("energy_budget.probe_power", energy.PowerObservation(None, None, None, "unknown", "unknown", "unknown"))
    probes("cpu_budget.probe_memory_topology", cpu.MemoryTopology(None, None, "unknown"))
    monkeypatch.setattr("subprocess.run", lambda *a, **kw: pytest.fail("unexpected process"))
    monkeypatch.setattr("socket.create_connection", lambda *a, **kw: pytest.fail("unexpected network"))
    result = report(capsys)
    assert result["estimated_workers"] <= 1
    assert {"available_memory", "ac_power", "battery", "temperature"} <= set(result["unknown"])
    assert all(row["hold"] is None for row in result["pressure"].values())
    assert run_app_cli(["resource-check"]) == 0
    assert "Unknown" in capsys.readouterr().out


def test_ancestor_capacity_and_explicit_reserves_reduce_workers(probes, capsys):
    probes("cgroup_memory_headroom.probe_cgroup_memory_headroom",
           CgroupMemoryHeadroom(4096 * MIB, 3328 * MIB, 768 * MIB, 812500, False))
    result = report(capsys, "--memory-per-worker-mib", "256", "--memory-reserve-mib", "512")
    assert result["cpu"]["memory"]["available_bytes"] == 768 * MIB
    assert result["estimated_workers"] == 1
    assert report(capsys, "--memory-reserve-mib", "768")["estimated_workers"] == 0


def test_pressure_holds_take_precedence_over_a_positive_budget(probes, capsys):
    probes("cpu_throttle.probe_cpu_throttle", CPUThrottleSample(5, 0, 0), CPUThrottleSample(10, 2, 10))
    probes("cgroup_events.probe_cgroup_events", CgroupEvents("local", 0, 0, 1, 1), CgroupEvents("local", 0, 0, 2, 2))
    probes("cpu_thermal.probe_cpu_thermal", (CPUThermalSensor("zone0", "cpu", 70, 65),), ())
    probes("io_pressure.probe_io_pressure", IOPressure("host", 22, 12, 100, 50), None)
    result = report(capsys)
    assert result["energy"]["allowed_workers"] > 0
    assert result["estimated_workers"] == 0
    assert set(result["holds"]) == {"cpu_thermal", "cpu_throttle", "io", "cgroup_events"}
    assert result["pressure"]["cpu_throttle"]["ratio"] == 0.4
    assert result["pressure"]["cgroup_events"]["oom_transitions"] == 1


def test_counter_reset_cannot_claim_clear_pressure(probes, capsys):
    probes("cpu_throttle.probe_cpu_throttle", CPUThrottleSample(6, 3, 8), CPUThrottleSample(1, 0, 1))
    probes("cgroup_events.probe_cgroup_events", CgroupEvents("local", 5, 0, 3, 0), CgroupEvents("local", 0, 0, 0, 0))
    result = report(capsys)
    assert result["pressure"]["cpu_throttle"]["ratio"] is None
    assert result["pressure"]["cgroup_events"]["oom_transitions"] is None
    assert {"cpu_throttle", "cgroup_events"} <= set(result["unknown"])


@pytest.mark.parametrize("battery,temperature,reason", [(5, 40, "battery_critical"), (90, 95, "cpu_thermal_critical")])
def test_critical_power_and_temperature(probes, capsys, battery, temperature, reason):
    probes("energy_budget.probe_power", energy.PowerObservation(battery, False, temperature, "bat", "ac", "cpu"))
    result = report(capsys)
    assert result["estimated_workers"] == 0
    assert result["energy"]["reason"] == reason


def test_unsafe_cgroup_sample_stops_estimate_and_redacts_details(probes, capsys, monkeypatch):
    def changed():
        raise CgroupMemoryUnavailable("private path")

    monkeypatch.setattr("skeleton.app.offline_cgroup_memory_headroom.probe_cgroup_memory_headroom", changed)
    result = report(capsys)
    assert result["estimated_workers"] == 0 and result["holds"] == ["cgroup_limit_unverified"]
    assert "private path" not in str(result)


@pytest.mark.parametrize("args", [
    ["--max-workers", "0"], ["--max-workers", "257"], ["--memory-per-worker-mib", "0"],
    ["--interactive-reserve", "-1"], ["--memory-reserve-mib", "-1"], ["--max-w", "2"],
    ["--execute"], ["--thermal", "normal"],
])
def test_reject_unsafe_or_abbreviated_options_before_sampling(args, monkeypatch):
    monkeypatch.setattr(cpu, "probe_cpu_topology", lambda: pytest.fail("unexpected measurement"))
    with pytest.raises(SystemExit) as err:
        run_app_cli(["resource-check", *args])
    assert err.value.code == 2


def test_recovery_uses_independent_observations_and_sheds_immediately(probes, capsys):
    healthy = energy.PowerObservation(90, True, 45, "bat", "ac", "cpu")
    hot = energy.PowerObservation(90, True, 94, "bat", "ac", "cpu")
    probes("energy_budget.probe_power", healthy, healthy, hot)
    result = report(capsys, "--sample-recovery")
    assert [row["healthy_streak"] for row in result["recovery"]] == [1, 2, 0]
    assert result["recovery"][-1]["reason"] == "cpu_thermal_critical"
    assert result["estimated_workers"] == 0


def test_cold_start_increases_slowly(probes, capsys):
    result = report(capsys, "--sample-recovery")
    assert [row["admitted_workers"] for row in result["recovery"]] == [0, 0, 1]
    assert result["estimated_workers"] == 1
