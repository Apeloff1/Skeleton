"""Real bounded HTTP protocol + source-only installer admission regressions.

The HTTP peer emits qualification fixtures, never real inference. Compose runner
fixtures validate sequencing only; none of these tests certify a laptop/model.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import threading
from types import SimpleNamespace

import pytest

from skeleton.app import installer
from skeleton.app.first_install import canonical_ai_readiness_report


def status(*, available=True, active='local'):
    return {'engine': 'skeleton-engine', 'configured': True, 'availability_observed': True,
            'active': active, 'llm_available': available, 'providers': [
                {'id': 'local', 'model': 'jeeves', 'available': available, 'ownership': 'engine-process'},
                {'id': 'openai', 'model': None, 'available': False, 'ownership': 'engine-process'}]}


@contextmanager
def actual_http(payload, on_request=None):
    requests = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if on_request is not None:
                on_request()
            raw = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', requests
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=2)


@pytest.mark.parametrize('available', [True, False])
def test_actual_public_provider_rows_are_observed_over_http(available):
    with actual_http(status(available=available)) as (base, requests):
        observed = canonical_ai_readiness_report(base, provider='local', configured=True)
    assert observed['observed'] is True and observed['available'] is available
    assert requests == ['/api/ai/providers']
    assert 'quality claim' in observed['scope']


@pytest.mark.parametrize('mutate', [
    lambda row: row.update(active='openai'),
    lambda row: row.update(configured=False),
    lambda row: row.update(availability_observed=False),
    lambda row: row.update(providers=['local']),
    lambda row: row.update(providers=[row['providers'][1]]),
    lambda row: row['providers'].append(deepcopy(row['providers'][0])),
    lambda row: row['providers'][0].update(ownership='browser-assertion'),
    lambda row: row['providers'][0].update(available=False),
    lambda row: row.update(active_readiness_code='local_guard_unavailable'),
])
def test_foreign_malformed_and_contradictory_readiness_never_qualifies(mutate):
    payload = status()
    mutate(payload)
    with actual_http(payload) as (base, _):
        observed = canonical_ai_readiness_report(base, provider='local', configured=True)
    assert observed['observed'] is False and observed['available'] is None


def test_unconfigured_selection_never_uses_other_service_readiness():
    with actual_http(status()) as (base, requests):
        observed = canonical_ai_readiness_report(base, provider='local', configured=False)
    assert observed['observed'] is False and requests == []


def _installer(monkeypatch, root: Path, base: str):
    env = root / '.env'
    env.write_text('AI_PROVIDER=local\nAI_LOCAL_DEPLOYMENT_PATH=/models/qualification-only.json\n')
    monkeypatch.setattr(installer, 'inspect_host', lambda *a, **kw: SimpleNamespace(checks=[]))
    monkeypatch.setattr(installer, 'ensure_runtime_environment', lambda *a, **kw: SimpleNamespace(
        created=False, changed=False, env_path=env, configured_keys=[], warnings=[]))
    monkeypatch.setattr(installer, 'preflight', lambda *a, **kw: ())
    monkeypatch.setattr(installer, 'checks_ok', lambda *a, **kw: True)
    monkeypatch.setattr(installer, 'compose_command', lambda action, **kw: ['qualification-only-compose', action])
    monkeypatch.setattr(installer, 'public_service_urls', lambda *a, **kw: {'backend': base})
    monkeypatch.setattr('skeleton.app.health.wait_for_application', lambda **kw: ())
    monkeypatch.setattr('skeleton.app.health.probes_ok', lambda *a: True)
    monkeypatch.setattr('skeleton.app.first_install.critical_backend_route_report', lambda *a, **kw: {'ready': True})
    # Retain the bounded transport's public diagnostic code for a useful test
    # failure without changing its child execution or wall-clock budget.
    from skeleton.app import studio_readiness
    original = studio_readiness._bounded_server
    def record_transport(*args, **kwargs):
        result = original(*args, **kwargs)
        print("qualification transport:", result.get("observed"), result.get("code"))
        return result
    monkeypatch.setattr(studio_readiness, '_bounded_server', record_transport)
    for key in ('AI_PROVIDER', 'AI_LOCAL_MODEL_PATH', 'AI_LOCAL_MODEL_CATALOG_PATH', 'AI_LOCAL_DEPLOYMENT_PATH'):
        monkeypatch.delenv(key, raising=False)
    return env


def test_require_ai_without_start_rejects_before_any_installation_mutation(tmp_path, monkeypatch):
    def forbidden(*a, **kw):
        pytest.fail('argument failure must precede filesystem and child operations')
    monkeypatch.setattr(installer, 'inspect_host', forbidden)
    receipt = installer.install_application(tmp_path, require_ai=True)
    assert receipt.ok is False and receipt.phases[0].name == 'arguments'
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize('available', [True, False])
def test_required_ai_receipt_tracks_selected_real_http_status(tmp_path, monkeypatch, available):
    with actual_http(status(available=available)) as (base, requests):
        _installer(monkeypatch, tmp_path, base)
        receipt = installer.install_application(tmp_path, install_python=False, start=True, require_ai=True,
            runner=lambda args, **kw: subprocess.CompletedProcess(args, 0))
    assert receipt.ok is available
    assert receipt.phases[-1].name == 'ai-readiness'
    assert receipt.phases[-1].required is True and receipt.phases[-1].ok is available
    assert requests == ['/api/ai/providers']


def test_configuration_change_during_ai_readiness_cannot_certify_startup(tmp_path, monkeypatch):
    def drift():
        (tmp_path / '.env').write_text('AI_PROVIDER=openai\nOPENAI_API_KEY=not-a-real-test-key\n')
    with actual_http(status(), on_request=drift) as (base, requests):
        _installer(monkeypatch, tmp_path, base)
        receipt = installer.install_application(tmp_path, install_python=False, start=True, require_ai=True,
            runner=lambda args, **kw: subprocess.CompletedProcess(args, 0))
    assert receipt.ok is False and receipt.phases[-1].name == 'runtime-source-epoch'
    assert 'not-a-real-test-key' not in repr(receipt.to_dict())
    assert requests == ['/api/ai/providers']
