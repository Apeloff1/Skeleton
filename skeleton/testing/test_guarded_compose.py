"""Deployment topology checks; rendering is not image or laptop qualification."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

yaml = pytest.importorskip('yaml')
ROOT = Path(__file__).resolve().parents[2]
PATH = ROOT / 'docker-compose.guarded.yml'


def model():
    return yaml.safe_load(PATH.read_text())


def test_guarded_roles_have_no_cyclic_http_startup_or_secret_mounts():
    config = model()
    services = config['services']
    for name, uid, role in [('skeleton', '21028:21028', 'engine'), ('backend', '21029:21029', 'backend'), ('local-reviewer', '21027:21027', 'reviewer')]:
        service = services[name]
        assert 'build' not in service
        assert service['user'] == uid
        assert service['command'] == ['python', '-m', 'skeleton.app.guarded_stack', role, '--supervise', '--manifest', f'/run/skeleton/{role}.json']
        assert service['read_only'] is True and service['cap_drop'] == ['ALL']
        assert service['security_opt'] == ['no-new-privileges:true']
        assert f'{role}_role:/run/skeleton:ro' in service['volumes']
        assert not any('/var/run/docker.sock' in mount or './skeleton' in mount for mount in service['volumes'])
    for name in ('skeleton', 'backend'):
        assert set(services[name]['depends_on']) == {'mongo-0', 'mongo-1', 'mongo-2', 'local-reviewer'}
    assert set(services['frontend']['depends_on']) == {'skeleton', 'backend'}
    assert services['local-reviewer']['healthcheck']['disable'] is True
    assert services['local-reviewer']['networks'] == ['guarded']
    assert services['skeleton']['networks'] == ['guarded']
    assert services['backend']['networks'] == ['guarded', 'product_egress']
    assert config['networks']['guarded']['internal'] is True


def test_guarded_persistence_is_external_distinct_and_not_legacy_retargeting():
    config = model()
    assert all(value['external'] is True for value in config['volumes'].values())
    assert len({value['name'] for value in config['volumes'].values()}) == len(config['volumes'])
    for index in range(3):
        service = config['services'][f'mongo-{index}']
        assert service['image'].endswith('@sha256:b096b4cb9269f3ebcf363be63f1c50920f786879d03a1890347a3bf33f1f0df0')
        assert '--replSet' in service['command'] and 'guarded-local' in service['command']
        assert f'mongo_{index}_data:/data/db' in service['volumes']
        assert f'mongo_{index}_config:/data/configdb' in service['volumes']
        assert 'ports' not in service
    chroma = config['services']['chroma']
    assert chroma['volumes'] == ['chroma_data:/data']
    assert chroma['profiles'] == ['full-guarded-local']
    assert 'ports' not in chroma
    for name in ('backend', 'skeleton', 'frontend'):
        assert all(port.startswith('127.0.0.1:') for port in config['services'][name]['ports'])
    assert 'ports' not in config['services']['local-reviewer']


@pytest.mark.parametrize('profile', ['guarded-local', 'full-guarded-local'])
def test_actual_compose_renderer_accepts_selected_profile_without_daemon_or_secrets(profile, tmp_path):
    docker = shutil.which('docker')
    if docker is None:
        pytest.skip('Docker Compose CLI unavailable; no deployment is inferred')
    env = {key: value for key, value in os.environ.items() if not key.startswith('SKL_GUARDED_')}
    config = model()
    for kind in ('ENGINE', 'BACKEND', 'REVIEWER', 'FRONTEND'):
        env[f'SKL_GUARDED_{kind}_IMAGE'] = 'example.invalid/qualification-only/' + kind.lower() + '@sha256:' + '1' * 64
    for volume in config['volumes'].values():
        variable = volume['name'].split('${', 1)[1].split(':?', 1)[0]
        env[variable] = 'qualification-only-' + variable.lower().replace('_', '-')
    env['SKL_GUARDED_NATIVE_DIR'] = str(tmp_path / 'native')
    env['SKL_GUARDED_EMBEDDING_DIR'] = str(tmp_path / 'embeddings')
    result = subprocess.run([docker, 'compose', '--env-file', os.devnull, '-f', str(PATH), '--profile', profile, 'config', '--format', 'json'], env=env, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    rendered = json.loads(result.stdout)
    assert not any('build' in value for value in rendered['services'].values())
    assert rendered['services']['backend']['depends_on']['mongo-0']['condition'] == 'service_healthy'
    assert 'skeleton' not in rendered['services']['backend']['depends_on']
    assert rendered['services']['skeleton']['command'][-1] == '/run/skeleton/engine.json'
