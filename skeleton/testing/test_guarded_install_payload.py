"""Exact public source packaging; no Windows executable or laptop claim."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[2]
REQUIRED_GUARDED = {
    'Dockerfile.guarded', 'Dockerfile.guarded.dockerignore', 'scripts/build_guarded_images.py',
    'scripts/manage_guarded_local.py', 'scripts/windows/guarded-app.ps1',
    'scripts/windows/SkeletonFirstInstall.psm1', 'scripts/guarded_operator/health.py',
    'scripts/guarded_operator/process.py',
    'docker-compose.guarded.yml', 'docs/install/guarded-local-deployment.md',
    'docs/install/windows-first-install.md', 'skeleton/app/guarded_stack.py',
    'skeleton/app/guarded_migration.py', 'skeleton/persistence/guarded_source_reader.py',
    'skeleton/persistence/source_writer_custody.py', 'skeleton/persistence/mongo_source_epoch.py',
    'skeleton/context/review_envelope.py', 'skeleton/context/pre_delivery_guard.py',
    'skeleton/ai/runtime/inference/reviewer_service.py',
    'skeleton/ai/runtime/inference/signed_reviewer_client.py',
    'skeleton/ai/runtime/inference/reviewer_custody.py',
    'skeleton/ai/runtime/inference/compose_activation.py',
    'skeleton/ai/runtime/inference/guarded_composition.py',
    'skeleton/ai/runtime/inference/guarded_service.py',
    'skeleton/ai/runtime/inference/resident_guarded_gguf.py',
    'skeleton/ai/runtime/inference/resident_gguf_batch.py',
    'skeleton/memory/local_embeddings.py', 'skeleton/provider_runtime.py',
    'backend/services/guarded_bootstrap.py', 'backend/core/guarded_sources.py',
    'machine/ai_local_embedding_provisioning.json', 'machine/ai_local_model_provisioning.json',
    'packaging/windows/native-constraints.txt',
}
BOOTSTRAP_CONTRACTS = {
    'machine/manifest.json', 'machine/architecture.json', 'machine/ai_app_construction.json',
    'machine/capability_interfaces.json', 'machine/state_topology.json',
    'machine/ai_runtime_schemas.json', 'machine/ai_capabilities.json',
    'machine/ai_implementation_handoff.json', 'machine/ai_closure_evidence.json',
    'machine/enterprise_ai_superiority.json', 'machine/enterprise_ai_implementation_notes_index.json',
    'docs/AI_APP_CONSTRUCTION_MANUAL.md',
}


def required_paths():
    return json.loads((ROOT / 'skeleton/app/manifest.json').read_text())['required_paths']


def test_canonical_assembly_requires_actual_guarded_owners_and_contracts():
    paths = required_paths()
    assert REQUIRED_GUARDED | BOOTSTRAP_CONTRACTS <= set(paths)
    assert len(paths) == len(set(paths))
    assert all((ROOT / path).is_file() for path in paths)


def test_windows_archiver_admits_guarded_topology_and_guides_from_its_source_ref():
    script = (ROOT / 'scripts/windows/build_installer.ps1').read_text()
    section = script.split('$RuntimePaths = @(', 1)[1].split(') + @($SourceManifest.required_paths)', 1)[0]
    roots = set(re.findall(r'^\s*"([^"]+)"', section, flags=re.MULTILINE))
    for path in REQUIRED_GUARDED | BOOTSTRAP_CONTRACTS:
        assert any(path == root or path.startswith(root + '/') for root in roots), path
    assert 'git -C $RepoRoot show "$($SourceCommit):skeleton/app/manifest.json"' in script
    assert '$RuntimePaths = @($RuntimePaths | Select-Object -Unique)' in script


def test_real_git_archive_carries_exact_public_payload_bytes_without_private_state(tmp_path):
    # Serialize only declared public worktree inputs into a temporary Git tree.
    # The real shared index and branch are untouched, including concurrent
    # source changes. A release still requires the final reviewed SourceRef.
    paths = sorted(set(required_paths()) | {'skeleton/app/manifest.json'})
    env = {**os.environ, 'GIT_INDEX_FILE': str(tmp_path / 'qualification.index')}
    def git(*args):
        return subprocess.run(['git', '-C', str(ROOT), *args], env=env, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    git('read-tree', '--empty')
    git('add', '--', *paths)
    tree = git('write-tree').stdout.decode().strip()
    archived = git('archive', '--format=zip', tree).stdout
    with zipfile.ZipFile(io.BytesIO(archived)) as package:
        names = {row.filename for row in package.infolist() if not row.is_dir()}
        assert names == set(paths)
        for path in paths:
            assert package.read(path) == (ROOT / path).read_bytes(), path
        assert '.env' not in names
        assert not any(path.startswith(('data/', '.venv/', 'node_modules/', 'artifacts/')) for path in names)
        assert not any(path.endswith(('.gguf', '.pem', '.key')) for path in names)


def test_windows_workflow_sparse_checkout_carries_required_public_sources():
    workflow = (ROOT / '.github/workflows/windows-installer.yml').read_text()
    section = workflow.split('          sparse-checkout: |\n', 1)[1].split('\n\n', 1)[0]
    selected = [line.strip().strip('/') for line in section.splitlines() if line.strip()]
    assert 'docker-compose.guarded.yml' in selected
    for path in required_paths():
        assert any(path == entry or path.startswith(entry + '/') for entry in selected), path
    # The native first-install workflow selects all public roots, then omits
    # unrelated large historical trees. It already admits this new root file.
    native = (ROOT / '.github/workflows/windows-first-install.yml').read_text()
    native_section = native.split('          sparse-checkout: |\n', 1)[1].split('\n\n', 1)[0]
    assert '            /*' in native_section
    assert '!/docker-compose.guarded.yml' not in native_section
    for path in required_paths():
        assert not any(path == line.strip()[2:].rstrip('/') or path.startswith(line.strip()[2:])
                       for line in native_section.splitlines() if line.strip().startswith('!/')), path
