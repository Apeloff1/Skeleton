#!/usr/bin/env python3
"""Sample an already running guarded local install with concurrent GET probes.

Run with the project's Python environment. Exit 0 requires every observation to
pass. This cannot establish installation custody, model or release qualification.
"""
from __future__ import annotations

import asyncio
from collections import Counter
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.guarded_operator import OperatorError, closed_json, health

_PORTS = {"backend": 8001, "engine": 8010}
_PATHS = {
    "backend_live": "/api/health/live",
    "backend_ready": "/api/health/ready",
    "engine_live": "/api/v1/health/live",
    "engine_ready": "/api/v1/health/ready",
}
_ROUNDS = 3
_TIMEOUT = 5.0
_MAX_BYTES = 65536


def _healthy(name, value):
    if name == "backend_live":
        return value.get("status") == "live"
    if name == "backend_ready":
        return health.backend_ready(value)
    if name == "engine_live":
        return health.engine_live(value)
    return name == "engine_ready" and health.engine_ready(value)


async def _probe(name):
    import httpx

    port = _PORTS[name.split("_", 1)[0]]
    url = f"http://127.0.0.1:{port}{_PATHS[name]}"
    try:
        # Isolate cookies even across ports. The outer deadline covers slow
        # streams whose individual reads never exceed the socket timeout.
        async with asyncio.timeout(_TIMEOUT), httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=_TIMEOUT,
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        ) as client:
            async with client.stream("GET", url) as response:
                if response.status_code != 200:
                    return f"http_{response.status_code}"
                if (response.headers.get("content-type", "").partition(";")[0].strip().lower()
                        != "application/json" or response.headers.get("content-encoding", "identity") != "identity"):
                    return "invalid_response"
                body = bytearray()
                async for chunk in response.aiter_raw():
                    if len(body) + len(chunk) > _MAX_BYTES:
                        return "oversized"
                    body.extend(chunk)
                return "ok" if _healthy(name, closed_json(bytes(body), maximum=_MAX_BYTES)) else "unhealthy"
    except (TimeoutError, httpx.TimeoutException):
        return "timeout"
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        return "transport_error"
    except (OperatorError, ValueError):
        return "invalid_response"


async def observe():
    outcomes = {name: Counter() for name in _PATHS}
    elapsed_ms = []
    for _ in range(_ROUNDS):
        started = time.monotonic()
        results = await asyncio.gather(*(_probe(name) for name in _PATHS))
        elapsed_ms.append(round((time.monotonic() - started) * 1000))
        for name, result in zip(_PATHS, results, strict=True):
            outcomes[name][result] += 1
    return {
        "schema": "skeleton.consumer.loopback_observation.v1",
        "round_elapsed_ms": elapsed_ms,
        "outcomes": outcomes,
        "passed": all(counts["ok"] == _ROUNDS for counts in outcomes.values()),
        "qualified": False,
    }


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args:
        if args in (["-h"], ["--help"]):
            print(__doc__)
            return 0
        print("No arguments accepted. Use --help for usage.", file=sys.stderr)
        return 2
    try:
        report = asyncio.run(observe())
    except ImportError:
        print("Run with the installed project's Python dependencies.", file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
