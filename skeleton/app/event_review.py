"""Check a locally exported event journal without connecting to a server."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys


def review(raw: bytes) -> dict:
    from skeleton.client.events import frame_to_event
    from skeleton.client.realtime.envelope import CONTROL_TYPES, ControlEvent, RealtimeEvent, SCHEMA_VERSION
    from skeleton.jeeves.native_fabric.laptop_ops.strict_json import decode
    from skeleton.realtime.envelope import parse_ts

    if not 0 < len(raw) <= 4 * 1024 * 1024:
        raise ValueError("invalid capture length")
    channels, controls = Counter(), Counter()
    seen, unknown = 0, 0
    last = None
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        seen += 1
        if seen > 10000:
            raise ValueError("too many frames")
        row = decode(line, maximum=131072)
        if (type(row) is not dict or type(row.get("v")) is not int or row["v"] != SCHEMA_VERSION
                or type(row.get("payload")) is not dict):
            raise ValueError("invalid frame")
        parse_ts(row.get("ts"))
        if row.get("type") in CONTROL_TYPES:
            if "id" in row or "channel" in row:
                raise ValueError("unexpected control position")
            frame = ControlEvent.from_dict(row)
        else:
            frame = RealtimeEvent.from_dict(row)
        event = frame_to_event(frame)
        if event.is_control:
            controls[event.type] += 1
            if event.type == "stream.reset":
                last = None
        else:
            if last is not None and frame.seq <= last:
                raise ValueError("out-of-order cursor")
            last = frame.seq
            channels[event.channel] += 1
            unknown += int(not frame.known_type)
    if not channels:
        raise ValueError("capture has no events")
    return {"frames": seen, "channels": dict(channels), "controls": dict(controls),
            "unrecognized_types": unknown, "recovery_signals": controls["stream.reset"] + controls["stream.lagged"],
            "server_contacted": False, "continuity_proven": False}


def main(argv: list[str]) -> int:
    from skeleton.app.creator_design import _read

    parser = argparse.ArgumentParser(allow_abbrev=False, description=(
        "Validate local JSONL event frames and summarize channels and recovery signals. "
        "Filtered streams may skip IDs. This check cannot establish delivery completeness."))
    parser.add_argument("--input", type=Path, required=True, help="local .jsonl file, up to 4 MiB")
    args = parser.parse_args(argv)
    try:
        report = review(_read(args.input, ".jsonl", 4 * 1024 * 1024))
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        print("Cannot verify capture. Check local file, size, v1 frames and cursor order.", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0
