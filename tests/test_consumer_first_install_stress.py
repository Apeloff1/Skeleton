"""Real ephemeral loopback traffic, isolated from installed services and users."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Barrier, Event, Thread
from types import SimpleNamespace

import pytest

from scripts import consumer_first_install_stress as stress


def _backend():
    checks = {name: {"ok": True} for name in ("mongo", "critical_routes", "vault_galaxy", "vault_builds")}
    checks["guarded_local"] = {"ok": True, "profile": "full-guarded-local", "phase": "ready"}
    return {"status": "ready", "checks": checks, "canonical_application": {
        "name": "Skeleton", "component": "backend", "ingress_prefix": "/api"}}


@pytest.fixture
def loopback(monkeypatch):
    state = SimpleNamespace(requests=[], barrier=None, stalled=Event(), release=Event(), replies={
        "/api/health/live": (200, {"status": "live"}),
        "/api/health/ready": (200, _backend()),
        "/api/v1/health/live": (200, {"alive": True, "application": {
            "name": "Skeleton", "component": "engine", "ingress_prefix": "/api/v1"}}),
        "/api/v1/health/ready": (200, {"ready": True, "subsystems": 8}),
    })

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            state.requests.append((self.path, self.headers))
            if state.barrier:
                state.barrier.wait(timeout=3)
            status, value = state.replies.get(self.path, (404, {}))
            body = value if isinstance(value, bytes) else json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", getattr(state, "mime", "application/json; charset=utf-8"))
            self.send_header("Set-Cookie", "fixture_cookie=private; Path=/")
            if status == 302:
                self.send_header("Location", "/must-not-follow")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if value is None:
                self.wfile.write(body[:1])
                state.stalled.set()
                state.release.wait(timeout=5)
                return
            self.wfile.write(body)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setattr(stress, "_PORTS", dict.fromkeys(("backend", "engine"), server.server_port))
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("NO_PROXY", "")
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield state
        finally:
            state.release.set()
            server.shutdown()
            thread.join(timeout=2)


def test_concurrent_rounds_ignore_proxies_and_share_no_credentials(loopback, capsys):
    loopback.barrier = Barrier(4)
    assert stress.main([]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["passed"] is True and report["qualified"] is False
    assert report["outcomes"] == {name: {"ok": 3} for name in stress._PATHS}
    assert len(report["round_elapsed_ms"]) == 3
    assert len(loopback.requests) == 12
    for path, headers in loopback.requests:
        assert path in loopback.replies
        assert not {"cookie", "authorization", "proxy-authorization"}.intersection(k.lower() for k in headers)


@pytest.mark.parametrize("code,body,reason", [
    (200, {"ready": False, "status": "up", "detail": "private"}, "unhealthy"),
    (200, {"ready": True, "status": "down"}, "unhealthy"),
    (200, {"status": "up", "probes": [{"ok": 1}]}, "unhealthy"),
    (200, {"detail": "private"}, "unhealthy"),
    (200, b'{"ready":false,"ready":true}', "invalid_response"),
    (200, b'{"ready":true}' + b" " * 65536, "oversized"),
    (503, {"ready": True}, "http_503"),
    (302, {"ready": True}, "http_302"),
    (401, {"ready": True}, "http_401"),
    (200, None, "timeout"),
])
def test_unhealthy_http_fails_without_echo_or_redirect(loopback, capsys, monkeypatch, code, body, reason):
    monkeypatch.setattr(stress, "_ROUNDS", 1)
    if body is None:
        monkeypatch.setattr(stress, "_TIMEOUT", 0.65)
    loopback.replies["/api/v1/health/ready"] = (code, body)
    assert stress.main([]) == 1
    output = capsys.readouterr().out
    assert "private" not in output
    report = json.loads(output)
    assert report["passed"] is False
    assert report["outcomes"]["engine_ready"] == {reason: 1}
    assert len(loopback.requests) == 4
    assert all(path in loopback.replies for path, _ in loopback.requests)
    if body is None:
        assert loopback.stalled.is_set()


@pytest.mark.parametrize("key", ["mongo", "vault_builds", "vault_galaxy", "critical_routes", "guarded_local"])
def test_contradictory_backend_check_fails(key):
    payload = _backend()
    payload["checks"][key]["ok"] = False
    assert not stress._healthy("backend_ready", payload)


def test_absent_guarded_profile_or_wrong_component_fails():
    assert stress._healthy("engine_ready", {"status": "up", "probes": [{"ok": True}]})
    payload = _backend()
    payload["checks"]["guarded_local"]["profile"] = "development"
    assert not stress._healthy("backend_ready", payload)
    payload = _backend()
    payload["canonical_application"]["component"] = "engine"
    assert not stress._healthy("backend_ready", payload)


def test_no_user_supplied_target_credential_or_workload(loopback, capsys):
    assert stress.main(["--mongo-uri", "private"]) == 2
    assert stress.main(["--rounds", "1000"]) == 2
    assert stress.main(["--engine-port", "1"]) == 2
    assert "private" not in capsys.readouterr().err
    assert not loopback.requests


def _source(phase="source-ready"):
    return {"configured": True, "profile": "full-guarded-local", "source_ready": True,
            "phase": phase, "ready": phase == "ready", "full_stack_qualified": False}


@pytest.mark.parametrize("backend,engine,expected", [
    ((200, _backend()), (200, {"ready": True}), True),
    ((200, _backend()), (200, {"status": "up", "probes": []}), True),
    ((200, _backend()), (200, {"ready": False}), False),
    ((200, _backend()), (200, {"status": "up", "ready": False}), False),
    ((200, _backend()), (200, {"status": "down", "ready": True}), False),
    ((200, _backend()), (200, {"status": "up", "probes": [{"ok": False}]}), False),
    ((200, _backend()), (200, {"ready": 1}), False),
    ((200, _backend()), (200, {"detail": "warming up"}), False),
    ((200, _backend()), (202, {"ready": True}), False),
    ((503, _backend()), (200, {"ready": True}), False),
    ((200, {"status": "ready"}), (200, {"ready": True}), False),
    ((200, dict(_backend(), ready=False)), (200, {"ready": True}), False),
])
def test_daily_status_requires_two_current_verdicts(monkeypatch, backend, engine, expected):
    from scripts import manage_guarded_local as lifecycle

    def observe(origin, path):
        return {
            "http://127.0.0.1:8001/api/health/ready": backend,
            "http://127.0.0.1:8010/api/v1/health/ready": engine,
        }[origin + path]

    monkeypatch.setattr(lifecycle.installer, "_http", observe)
    assert lifecycle._ready() is expected


@pytest.mark.parametrize("phase,backend,engine,services", [
    ("retrieval-held", _backend(), {"ready": True}, ["backend"]),
    ("source-ready", {"status": "ready"}, {"ready": True}, ["backend", "skeleton"]),
    ("source-ready", _backend(), {"ready": False}, ["backend", "skeleton"]),
    ("ready", _backend(), {"status": "down"}, ["backend", "skeleton"]),
    ("source-ready", _backend(), {"status": "up", "probes": [{"ok": True}]},
     ["backend", "skeleton", "frontend"]),
])
def test_activation_withholds_frontend_until_ready(tmp_path, monkeypatch, phase, backend, engine, services):
    from scripts import provision_guarded_local as installer

    started = []
    operator = SimpleNamespace(root=tmp_path, state={"bootstrap_owner": False}, verify_custody=lambda: None,
                               compose=lambda *args, **kwargs: started.append(args[-1]))
    account = tmp_path / "local.json"
    account.write_text(json.dumps({"email": "example@example.invalid", "password": "fixture-password"}))
    account.chmod(0o600)
    monkeypatch.setattr(installer, "_authenticate_account", lambda *args: ("unused", "viewer"))
    monkeypatch.setattr(installer, "_write_owned", lambda *args: None)
    monkeypatch.setattr(installer, "_wait_frontend", lambda *args: {"browser_journey_qualified": False})
    clock = [0]
    monkeypatch.setattr(installer, "time", SimpleNamespace(
        monotonic=lambda: clock[0], sleep=lambda seconds: clock.__setitem__(0, clock[0] + 151)))
    observations = {"/api/health/guarded": _source(phase),
                    "/api/health/ready": backend, "/api/v1/health/ready": engine}
    monkeypatch.setattr(installer, "_http", lambda origin, path, **kwargs: (200, observations[path]))
    if services[-1] == "frontend":
        receipt = installer._activate(operator, account)
        assert receipt["engine_ready_observed"] and receipt["backend_ready_observed"]
        assert receipt["full_stack_qualified"] is False
    else:
        with pytest.raises(installer.OperatorError, match="hold|deadline"):
            installer._activate(operator, account)
    assert started == services


def test_installer_preserves_http_verdict_and_json_type(loopback):
    from scripts import provision_guarded_local as installer

    port = stress._PORTS["engine"]
    path = "/api/v1/health/ready"
    origin = f"http://127.0.0.1:{port}"
    assert installer._http(origin, path) == (200, {"ready": True, "subsystems": 8})
    loopback.replies[path] = (202, {"ready": True})
    assert installer._http(origin, path) == (0, {})
    loopback.mime = "text/html"
    loopback.replies[path] = (200, {"ready": True})
    assert installer._http(origin, path) == (0, {})
    assert len(loopback.requests) == 3
