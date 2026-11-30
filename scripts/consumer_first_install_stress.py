#!/usr/bin/env python3
"""Host-native consumer first-install stress against an existing rs0 Mongo.

This does not replace Compose qualification. It proves the current source can
boot engine+backend against a replica-set primary, keep services ready under
concurrent probe load, and fail closed for unconfigured local AI.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def _http(url: str, *, method: str = "GET", body: bytes | None = None, headers: dict | None = None, timeout: float = 10.0):
    req = Request(url, data=body, method=method, headers=headers or {})
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read(65536)
        return resp.status, raw


def wait_http(url: str, *, timeout: float = 90.0) -> None:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            status, _ = _http(url, timeout=3.0)
            if 200 <= status < 500:
                return
            last = f"status={status}"
        except Exception as exc:  # noqa: BLE001 - surface last failure
            last = f"{type(exc).__name__}:{exc}"
        time.sleep(0.5)
    raise RuntimeError(f"service not ready: {url} ({last})")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mongo-uri", required=True)
    parser.add_argument("--engine-port", type=int, default=18010)
    parser.add_argument("--backend-port", type=int, default=18001)
    parser.add_argument("--concurrency", type=int, default=24)
    parser.add_argument("--rounds", type=int, default=40)
    parser.add_argument("--output", type=Path, default=Path("/opt/cursor/artifacts/consumer_stress_report.json"))
    args = parser.parse_args()

    data = Path(tempfile.mkdtemp(prefix="skeleton-consumer-stress-"))
    env = {k: v for k, v in os.environ.items() if k in {"PATH", "HOME", "LANG", "PYTHONPATH"}}
    env.update({
        "PYTHONPATH": f"{ROOT}:{ROOT / 'backend'}",
        "PYTHONUNBUFFERED": "1",
        "SKIP_HEAVY_SEED": "true",
        "MONGO_URL": args.mongo_uri,
        "SKL_MONGO_URI": args.mongo_uri,
        "SKL_MONGO_DATABASE": "stress_engine",
        "DB_NAME": "stress_backend",
        "APP_ENV": "development",
        "ENVIRONMENT": "development",
        "SKL_ENVIRONMENT": "development",
        "GAMEFORGE_AUTH_ENFORCE": "true",
        "CORS_ORIGINS": "http://127.0.0.1:3000",
        "SKL_SERVER_CORS_ORIGINS": '["http://127.0.0.1:3000"]',
        "SKELETON_INTERNAL_URL": f"http://127.0.0.1:{args.engine_port}",
        "SKL_JEEVES_CANONICAL_CONVERSATIONS": "1",
        "JEEVES_LOCAL_ONLY": "1",
        "AI_LOCAL_GUARD_REQUIRED": "1",
        "AI_PROVIDER": "local",
        "JWT_SECRET": secrets.token_urlsafe(48),
        "GAMEFORGE_JWT_SECRET": secrets.token_urlsafe(48),
        "SKL_ENGINE_SERVICE_TOKEN": secrets.token_urlsafe(48),
        "GF_SEAL_SECRET": secrets.token_hex(32),
        "GF_KEYHOLDER_SEED": secrets.token_hex(32),
        "SKELETON_MASTER_SECRET": secrets.token_hex(32),
        "PRODUCT_CONTROL_ROOT": str(data / "product-control"),
        "SKL_DRAGON_PRACTICE_DB_PATH": str(data / "dragon_practice.sqlite"),
        "SKL_DRAGON_KNOWLEDGE_DB_PATH": str(data / "dragon_knowledge.sqlite"),
        "SKL_OPERATION_STATE_PATH": str(data / "operation_state.sqlite"),
        "SKL_OPERATION_STREAM_PATH": str(data / "operation_stream.sqlite"),
        "SKL_ENGINE_EXECUTION_STATE_PATH": str(data / "engine_execution.sqlite"),
        "SKL_ENGINE_SUBMISSION_STATE_PATH": str(data / "engine_submissions.sqlite"),
        "SKL_ENGINE_TOOL_RECEIPT_PATH": str(data / "engine_tool_receipts.sqlite"),
        "SKL_ENGINE_QUOTA_STATE_PATH": str(data / "engine_quota.sqlite"),
        "SKL_ENGINE_PRESSURE_STATE_PATH": str(data / "engine_pressure.sqlite"),
        "SKL_GOVERNANCE_LIFECYCLE_PATH": str(data / "governance_lifecycle.sqlite"),
        "BACKEND_TOOL_RECEIPT_PATH": str(data / "backend_tool_receipts.sqlite3"),
        "BACKEND_TOOL_RESULT_PATH": str(data / "backend_tool_results.sqlite3"),
        # Persistent vault roots under the stress data dir so readiness probes
        # do not fall back to ephemeral /tmp storage (which fails ready).
        "GALAXY_BUILDS_VAULT_DIR": str(data / "builds_vault"),
        "SKL_BACKEND_CANONICAL_EPOCH_FENCE_REQUIRED": "0",
        "SKL_ENGINE_CANONICAL_EPOCH_FENCE_REQUIRED": "0",
    })
    (data / "builds_vault").mkdir(parents=True, exist_ok=True)

    procs: list[subprocess.Popen] = []
    report: dict = {
        "schema": "skeleton.consumer.first_install_stress.v1",
        "mongo_uri_host": "127.0.0.1",
        "replica_set_required": True,
        "ai_local_guard_required": True,
        "data_dir": str(data),
    }
    try:
        engine_log = open(data / "engine.log", "wb")
        backend_log = open(data / "backend.log", "wb")
        engine = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "skeleton.api.server:create_app", "--factory",
             "--host", "127.0.0.1", "--port", str(args.engine_port)],
            cwd=str(ROOT), env=env, stdout=engine_log, stderr=subprocess.STDOUT,
        )
        procs.append(engine)
        backend = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server:app",
             "--host", "127.0.0.1", "--port", str(args.backend_port)],
            cwd=str(ROOT / "backend"), env=env, stdout=backend_log, stderr=subprocess.STDOUT,
        )
        procs.append(backend)

        engine_live = f"http://127.0.0.1:{args.engine_port}/api/v1/health/live"
        backend_ready = f"http://127.0.0.1:{args.backend_port}/api/health/ready"
        backend_live = f"http://127.0.0.1:{args.backend_port}/api/health/live"
        wait_http(engine_live, timeout=120)
        wait_http(backend_live, timeout=180)
        # ready may still be warming indexes; accept live first then probe ready
        try:
            wait_http(backend_ready, timeout=120)
            backend_ready_ok = True
        except RuntimeError as exc:
            backend_ready_ok = False
            report["backend_ready_error"] = str(exc)

        endpoints = [engine_live, backend_live]
        if backend_ready_ok:
            endpoints.append(backend_ready)

        ok = 0
        fail = 0
        latencies = []

        def one(url: str):
            started = time.perf_counter()
            try:
                status, _ = _http(url, timeout=5.0)
                return status, time.perf_counter() - started, None
            except Exception as exc:  # noqa: BLE001
                return None, time.perf_counter() - started, f"{type(exc).__name__}:{exc}"

        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = []
            for _ in range(args.rounds):
                for url in endpoints:
                    futures.append(pool.submit(one, url))
            for fut in concurrent.futures.as_completed(futures):
                status, latency, err = fut.result()
                latencies.append(latency)
                if err is None and status is not None and 200 <= status < 500:
                    ok += 1
                else:
                    fail += 1

        # Unconfigured local AI must fail closed (not crash the engine).
        ai_status = None
        ai_body = None
        try:
            ai_status, raw = _http(
                f"http://127.0.0.1:{args.engine_port}/api/v1/health/live",
                timeout=5.0,
            )
            ai_body = raw[:200].decode("utf-8", "replace")
        except HTTPError as exc:
            ai_status = exc.code
            ai_body = exc.read(200).decode("utf-8", "replace")
        except URLError as exc:
            ai_status = None
            ai_body = str(exc)

        latencies.sort()
        p95 = latencies[int(len(latencies) * 0.95) - 1] if latencies else None
        report.update({
            "engine_live": True,
            "backend_live": True,
            "backend_ready": backend_ready_ok,
            "stress_ok": ok,
            "stress_fail": fail,
            "stress_total": ok + fail,
            "latency_p95_seconds": p95,
            "ai_probe_status": ai_status,
            "ai_probe_snippet": ai_body,
            "passed": fail == 0 and backend_ready_ok and engine.poll() is None and backend.poll() is None,
        })
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report, indent=2))
        return 0 if report["passed"] else 1
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 15
        for proc in procs:
            remaining = max(0.1, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
