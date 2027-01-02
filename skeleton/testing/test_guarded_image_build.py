"""Guarded build provenance and failure semantics; Docker executions are fixtures.

These tests use real Git archives, but synthetic Docker metadata/build results.
They cannot certify a production image, target installation or guarded model.
"""
from __future__ import annotations

import json
import io
from pathlib import Path
import subprocess
import sys
import tarfile
import threading
from types import SimpleNamespace

import pytest

from scripts import build_guarded_images as builder


@pytest.fixture
def committed_repository(tmp_path):
    repo=tmp_path/'source'
    repo.mkdir()
    files={
        'Dockerfile.guarded':'FROM fixture-only\n', 'Dockerfile.guarded.dockerignore':'**\n',
        'pyproject.toml':'[project]\nname="fixture"\n', 'README.md':'public build fixture',
        'backend/requirements.txt':'# fixture only\n','backend/pyproject.toml':'# fixture only\n',
        'machine/ai_app_construction.json':'{}', 'skeleton/app/guarded_stack.py':'# fixture only\n',
        'docs/AI_APP_CONSTRUCTION_MANUAL.md':'public fixture',
        'scripts/check_jeeves_training_modules.py':'# fixture only\n',
        'skeleton/Case.py':'UPPER=1\n','skeleton/case.py':'lower=1\n',
        'backend/.env':'DO_NOT_COPY_PRIVATE=fixture', 'backend/credentials-prod.json':'{"fixture":"secret"}',
        'backend/credentials.py':'# legitimate public module\n','skeleton/weights.gguf':'fixture weight, not a real model',
        'frontend/Dockerfile':'FROM fixture-only\n','frontend/package.json':'{}',
        'frontend/yarn.lock':'# fixture only\n','frontend/nginx.conf':'# fixture only\n',
        'frontend/.env.local':'DO_NOT_COPY_PRIVATE=frontend-fixture',
    }
    for name,value in files.items():
        path=repo/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(value)
    subprocess.run(['git','init','-q',str(repo)],check=True)
    subprocess.run(['git','-C',str(repo),'add','.'],check=True)
    subprocess.run(['git','-C',str(repo),'-c','user.name=Build fixture','-c','user.email=fixture@example.invalid','commit','-qm','public fixture'],check=True)
    return repo


def test_actual_git_context_uses_committed_bytes_filters_private_data_and_preserves_case(committed_repository,tmp_path):
    identity=builder.source_identity(committed_repository,'HEAD')
    (committed_repository/'skeleton/Case.py').write_text('UNCOMMITTED=1\n')
    path=tmp_path/'context.tar'
    receipt=builder.archive_context(committed_repository,identity['commit'],path)
    with tarfile.open(path) as archive:
        names=set(archive.getnames())
        assert archive.extractfile('skeleton/Case.py').read()==b'UPPER=1\n'
        assert archive.extractfile('skeleton/case.py').read()==b'lower=1\n'
        assert 'backend/credentials.py' in names
        assert 'backend/.env' not in names and 'backend/credentials-prod.json' not in names
        assert 'skeleton/weights.gguf' not in names
        assert all(item.isfile() and item.uid==0 and item.gid==0 for item in archive)
    assert receipt['files']==len(names) and len(receipt['sha256'])==64


def test_committed_archive_normalizes_private_host_modes_and_omits_directory_metadata(committed_repository,tmp_path):
    """Real Git bytes/modes, not a synthetic tar or Docker permission claim."""
    repo=committed_repository
    private=repo/'skeleton/private-host-parent'
    private.mkdir(mode=0o700)
    ordinary=private/'ordinary.py'
    ordinary.write_text('PUBLIC_FIXTURE=1\n')
    ordinary.chmod(0o600)
    executable=private/'executable.py'
    executable.write_text('#!/usr/bin/env python3\nPUBLIC_FIXTURE=2\n')
    subprocess.run(['git','-C',str(repo),'add','skeleton/private-host-parent'],check=True)
    # Git's executable bit is authoritative even on native Windows checkouts.
    subprocess.run(['git','-C',str(repo),'update-index','--chmod=+x','skeleton/private-host-parent/executable.py'],check=True)
    subprocess.run(['git','-C',str(repo),'-c','user.name=Build fixture','-c','user.email=fixture@example.invalid',
                    'commit','-qm','public source mode fixture'],check=True)
    executable.chmod(0o600)
    identity=builder.source_identity(repo,'HEAD')
    target=tmp_path/'normalized-context.tar'
    builder.archive_context(repo,identity['commit'],target)
    with tarfile.open(target) as archive:
        entries=archive.getmembers()
        assert entries and all(item.isfile() for item in entries)
        assert all(item.mode in {0o644,0o755} and item.mode&0o444==0o444 for item in entries)
        assert archive.getmember('skeleton/private-host-parent/ordinary.py').mode==0o644
        assert archive.getmember('skeleton/private-host-parent/executable.py').mode==0o755
        assert 'skeleton/private-host-parent' not in archive.getnames()
        assert archive.extractfile('skeleton/private-host-parent/ordinary.py').read()==b'PUBLIC_FIXTURE=1\n'


def test_frontend_context_strips_only_known_prefix_and_never_embeds_local_environment(committed_repository,tmp_path):
    identity=builder.source_identity(committed_repository,'HEAD')
    path=tmp_path/'frontend.tar'
    builder.archive_context(committed_repository,identity['commit'],path,frontend=True)
    with tarfile.open(path) as archive:
        assert set(archive.getnames())=={'Dockerfile','package.json','yarn.lock','nginx.conf'}


@pytest.mark.parametrize('kind',['padding','buffered-nonzero','oversized','stalled-padding','late-exit','failed-exit'])
def test_archive_drains_real_pipe_padding_and_retires_producer(committed_repository,tmp_path,monkeypatch,kind):
    """Real Git tar bytes plus padding exceeding either Windows or Linux pipe capacity."""
    identity=builder.source_identity(committed_repository,'HEAD')
    raw=subprocess.check_output(['git','archive','--format=tar',identity['commit'],'--',*builder._CONTEXT_PATHS],
                                cwd=committed_repository)
    padding=b'\0'*(256*1024)
    if kind=='buffered-nonzero':
        with tarfile.open(fileobj=io.BytesIO(raw)) as source:
            start=max(item.offset_data+((item.size+511)//512)*512 for item in source.getmembers())
        # Inside tarfile's buffered end padding, not merely the OS pipe tail.
        offset=start+1024
        assert raw[offset:offset+1]==b'\0'
        raw=raw[:offset]+b'X'+raw[offset+1:]
    elif kind=='oversized':
        padding=b'\0'*(builder._ARCHIVE_TAIL_BYTES+65536)
    payload=tmp_path/'producer.tar'
    payload.write_bytes(raw+padding)
    actual_popen=subprocess.Popen
    children=[]
    producer='''import os,sys,time
with open(sys.argv[1], 'rb') as source:
    while True:
        chunk=source.read(32768)
        if not chunk: break
        view=memoryview(chunk)
        while view:
            written=os.write(1,view)
            view=view[written:]
if sys.argv[2]=='stalled-padding': time.sleep(60)
os.close(1)
if sys.argv[2]=='late-exit': time.sleep(60)
sys.exit(19 if sys.argv[2]=='failed-exit' else 0)
'''
    def pipe_producer(command,**options):
        assert command[:3]==['git','archive','--format=tar']
        child=actual_popen([sys.executable,'-c',producer,str(payload),kind],**options)
        children.append(child)
        return child
    monkeypatch.setattr(builder.subprocess,'Popen',pipe_producer)
    monkeypatch.setattr(builder,'_ARCHIVE_EXIT_SECONDS',.5 if kind in {'late-exit','stalled-padding'} else 5)
    target=tmp_path/'context.tar'
    try:
        if kind=='padding':
            receipt=builder.archive_context(committed_repository,identity['commit'],target)
            assert receipt['files']>0
            with tarfile.open(target) as archive:
                assert archive.extractfile('skeleton/Case.py').read()==b'UPPER=1\n'
                assert archive.extractfile('skeleton/case.py').read()==b'lower=1\n'
                assert 'backend/.env' not in archive.getnames()
                assert all(item.mode in {0o644,0o755} for item in archive)
        else:
            with pytest.raises(builder.ImageBuildError,match='padding|archive'):
                builder.archive_context(committed_repository,identity['commit'],target)
        assert len(children)==1 and children[0].poll() is not None
        assert not any(thread.name=='guarded-git-archive-tail' for thread in threading.enumerate())
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)


@pytest.mark.parametrize('path',['../private','/root/key','x/../secret','C:/secret','x\\secret','x\nsecret'])
def test_archive_paths_cannot_escape_or_change_windows_drive(path):
    with pytest.raises(builder.ImageBuildError):builder.public_member(path)


@pytest.mark.parametrize('path',['backend/.env','backend/.env.local','skeleton/native/model.gguf','foo/key.pem','foo/data.sqlite','foo/node_modules/a.js','backend/data/source.json'])
def test_private_or_derived_data_never_becomes_build_input(path):
    assert builder.public_member(path) is False


def test_role_commands_are_known_digest_probed_and_match_runtime_identity():
    identity={'commit':'a'*40}
    command=builder.build_command('reviewer',identity,Path('/tmp/reviewer.iid'),'linux/amd64')
    assert command[command.index('--target')+1]=='reviewer'
    assert command[-1]=='-' and '--pull' in command
    for role,uid in builder.UIDS.items():
        probe=builder.probe_command(role,'sha256:'+'b'*64)
        assert probe[probe.index('--user')+1]==f'{uid}:{uid}'
        assert '--read-only' in probe and probe[probe.index('--network')+1]=='none'
        assert '--cap-drop' in probe and 'ALL' in probe and 'no-new-privileges:true' in probe
    frontend=builder.probe_command('frontend','sha256:'+'b'*64)
    assert '/docker-entrypoint.sh nginx -t' in frontend[-1]
    assert 'uid=10001,gid=10001' in ' '.join(frontend)
    with pytest.raises(builder.ImageBuildError):builder.build_command('injected',identity,Path('/tmp/a'),'linux/amd64')


def install_docker_fixtures(monkeypatch,*,fail_role=None,wrong_uid=False):
    invocations=[]
    def observe(command,**options):
        invocations.append(command)
        if command[1]=='info':return {'OSType':'linux','Architecture':'x86_64'}
        if command[1:3]==['image','inspect']:
            role='engine'
            return [{'Id':command[-1],'Os':'linux','Architecture':'amd64','Config':{'User':'21028:21028'}}]
        assert command[1]=='run'
        return {'uid':0 if wrong_uid else 21028,'model_loaded':False,'packages':{'fixture':True}}
    def build(command,context,log,**options):
        role=command[command.index('--target')+1]
        assert context.is_file()
        log.write_text('private fixture build log')
        if fail_role==role:raise builder.ImageBuildError('explicit fixture build failure')
        Path(command[command.index('--iidfile')+1]).write_text('sha256:'+'e'*64)
    monkeypatch.setattr(builder,'_json_command',observe)
    monkeypatch.setattr(builder,'run_build',build)
    monkeypatch.setattr(builder,'_cleanup_probe',lambda nonce:None)
    monkeypatch.setattr(builder.shutil,'disk_usage',lambda _:SimpleNamespace(free=32*1024**3))
    return invocations


def test_build_receipt_distinguishes_local_ids_and_never_promotes_model_or_laptop(committed_repository,tmp_path,monkeypatch):
    calls=install_docker_fixtures(monkeypatch)
    destination=tmp_path/'new-build'
    receipt=builder.build(committed_repository,'HEAD',['engine'],destination)
    assert receipt['phase']=='built-and-import-probed'
    assert receipt['images']['engine']['local_image_id']=='sha256:'+'e'*64
    assert receipt['images']['engine']['registry_manifest_digest'] is None
    assert receipt['guarded_activation_qualified'] is False and receipt['laptop_installation_qualified'] is False
    assert receipt['models_acquired'] is False and receipt['private_role_custody_created'] is False
    assert (destination/'guarded-images.env').read_text()=='SKL_GUARDED_ENGINE_IMAGE=sha256:'+'e'*64+'\n'
    assert any(call[1]=='run' for call in calls)


@pytest.mark.parametrize('kind',['build','uid'])
def test_failed_build_or_role_probe_never_publishes_successful_environment(committed_repository,tmp_path,monkeypatch,kind):
    install_docker_fixtures(monkeypatch,fail_role='engine' if kind=='build' else None,wrong_uid=kind=='uid')
    destination=tmp_path/'held-build'
    with pytest.raises(builder.ImageBuildError):builder.build(committed_repository,'HEAD',['engine'],destination)
    assert not (destination/'guarded-images.env').exists()
    assert json.loads((destination/'image-build-receipt.json').read_text())['phase']=='held'


def test_low_disk_or_windows_daemon_fails_before_writing_build_outputs(committed_repository,tmp_path,monkeypatch):
    monkeypatch.setattr(builder.shutil,'disk_usage',lambda _:SimpleNamespace(free=2*1024**3))
    with pytest.raises(builder.ImageBuildError,match='reserve'):
        builder.build(committed_repository,'HEAD',['engine'],tmp_path/'absent')
    assert not (tmp_path/'absent').exists()
    monkeypatch.setattr(builder.shutil,'disk_usage',lambda _:SimpleNamespace(free=32*1024**3))
    monkeypatch.setattr(builder,'_json_command',lambda *args,**kwargs:{'OSType':'windows','Architecture':'x86_64'})
    with pytest.raises(builder.ImageBuildError,match='Linux engine'):
        builder.build(committed_repository,'HEAD',['engine'],tmp_path/'also-absent')
    assert not (tmp_path/'also-absent').exists()


def test_guarded_recipe_keeps_roles_and_backend_dependency_graph_separate():
    root=Path(__file__).resolve().parents[2]
    docker=(root/'Dockerfile.guarded').read_text()
    assert 'python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34' in docker
    assert "project['optional-dependencies']['guarded-local']" in docker
    assert "backend['project']['optional-dependencies']['guarded-local']" in docker
    assert 'hosted-inference' not in docker
    for uid in (21027,21028,21029):assert f'USER {uid}:{uid}' in docker
    assert docker.count('"--supervise"')==3
    assert 'chmod -R' not in docker
    assert 'install -d -o engine -g engine -m 0700 /app/data /run/skeleton' in docker
    assert 'install -d -o reviewer -g reviewer -m 0700 /run/skeleton' in docker
    assert 'install -d -o backend -g backend -m 0700 /app/data /run/skeleton' in docker
    policy=(root/'Dockerfile.guarded.dockerignore').read_text()
    for excluded in ('**/.env','**/*.gguf','**/*.onnx','**/*.key','backend/data/'):
        assert excluded in policy


def test_moving_source_reference_derives_tree_from_captured_commit(monkeypatch,tmp_path):
    commands=[]
    def run(command,**options):
        commands.append(command)
        value='a'*40 if len(commands)==1 else 'b'*40
        return SimpleNamespace(returncode=0,stdout=(value+'\n').encode())
    monkeypatch.setattr(builder.subprocess,'run',run)
    assert builder.source_identity(tmp_path,'main')=={'commit':'a'*40,'tree':'b'*40}
    assert commands[1][-1]=='a'*40+'^{tree}'


def test_probe_timeout_always_retires_exact_owned_container(monkeypatch,tmp_path):
    events=[]
    def timed_out(command,**options):
        assert '--cidfile' in command and '--label' in command and '--memory' in command
        events.append('run-timeout')
        raise subprocess.TimeoutExpired(command,90)
    monkeypatch.setattr(builder,'_json_command',timed_out)
    monkeypatch.setattr(builder,'_cleanup_probe',lambda nonce:events.append(('retired',nonce)))
    with pytest.raises(subprocess.TimeoutExpired):
        builder.probe_image('engine','sha256:'+'e'*64,tmp_path)
    assert events[0]=='run-timeout' and events[1][0]=='retired' and len(events[1][1])==32


def test_cleanup_only_targets_unique_name_and_label_then_observes_absence(monkeypatch):
    calls=[]
    identifier='d'*64
    outputs=iter([(identifier+'\n').encode(),(identifier+'\n').encode(),b''])
    def output(command,**options):
        calls.append(command)
        return next(outputs)
    monkeypatch.setattr(builder,'_output_command',output)
    nonce='f'*32
    builder._cleanup_probe(nonce)
    assert calls[0]==calls[2]
    assert 'name=^/skeleton-guarded-probe-'+nonce+'$' in calls[0]
    assert 'label=io.skeleton.build-probe='+nonce in calls[0]
    assert calls[1]==['docker','container','rm','--force',identifier]


def test_cleanup_auto_remove_race_needs_positive_absence_observation(monkeypatch):
    calls=[]
    def output(command,**options):
        calls.append(command)
        if len(calls)==1:return ('d'*64+'\n').encode()
        if len(calls)==2:raise builder.ImageBuildError('auto-remove already retired fixture')
        return b''
    monkeypatch.setattr(builder,'_output_command',output)
    builder._cleanup_probe('e'*32)
    assert len(calls)==3
