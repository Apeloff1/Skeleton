"""Read a single Game Room stopwatch export for the desktop or offline console."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

INVALID_TIMES = "Choose a local Game Room times JSON with 1 to 256 completed runs from one activity."


def read_times(path: Path, *, authorized: bool) -> dict:
    if authorized is not True:
        raise PermissionError("local operator acknowledgement required")
    from skeleton.app.creator_design import _read
    from skeleton.app.playtest_timing import analyze_times
    from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode

    data = decode(_read(path, ".json", 8192), maximum=8192)
    if (type(data) is not dict
            or set(data) != {"schema", "project_sha256", "activity", "target_ms", "times_ms"}
            or data["schema"] != "skeleton.room.times.v1"
            or type(data["project_sha256"]) is not str
            or not re.fullmatch("[0-9a-f]{64}", data["project_sha256"])
            or type(data["activity"]) is not int or not 0 <= data["activity"] < 256
            or type(data["times_ms"]) is not list or not 1 <= len(data["times_ms"]) <= 256
            or any(type(v) is not int or not 1 <= v <= 86400000 for v in [data["target_ms"], *data["times_ms"]])):
        raise ValueError(INVALID_TIMES)
    result = analyze_times([t / 1000 for t in data["times_ms"]], data["target_ms"] / 1000)
    return dict(result, project_sha256=data["project_sha256"], activity=data["activity"], self_reported=True)


def describe(report: dict) -> str:
    lines = [
        f"Project {report['project_sha256'][:12]}   /   Activity {report['activity'] + 1}",
        f"{report['runs']} timed runs   ·   {report['missed_target']} over {report['target_seconds']} s",
        f"Median {report['median_seconds']} s   ·   Fastest {report['fastest_seconds']} s   ·   "
        f"Slowest {report['slowest_seconds']} s",
    ]
    if report["forecast_seconds"] is not None:
        lines.append(f"Next run estimate   {report['forecast_seconds']} s")
    if report["interval_seconds"]:
        low, high = report["interval_seconds"]
        lines.append(f"Estimated range   {low} to {high} s")
    check = report["backtest"]
    if check["predictions"]:
        lines.append(f"Average absolute error   {check['mean_absolute_error_seconds']} s "
                     f"across {check['predictions']} past estimates")
    lines.extend(["", report["guidance"], "", "Times are self-reported.", *report["cautions"]])
    return "\n".join(lines)


def add_parser(sub):
    p = sub.add_parser("playtest-times", allow_abbrev=False, help="review a local Game Room times export")
    p.add_argument("file", type=Path, help="times JSON saved from the Playtest timer")
    p.add_argument("--trusted-local-operator", action="store_true")
    p.add_argument("--json", action="store_true", dest="as_json")


def run(args) -> int:
    try:
        report = read_times(args.file, authorized=args.trusted_local_operator)
    except (ValueError, OSError, TypeError, ArithmeticError, RecursionError):
        print(INVALID_TIMES if args.trusted_local_operator else "Confirm local access with --trusted-local-operator.",
              file=sys.stderr)
        return 2
    print(json.dumps(report, allow_nan=False, sort_keys=True) if args.as_json else describe(report))
    return 0
