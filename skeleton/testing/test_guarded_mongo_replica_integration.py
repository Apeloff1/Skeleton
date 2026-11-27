"""Actual local-process replica-set qualification; never a fake Mongo witness.

Run only against the explicitly selected private operator configuration, with
the owner-coordinated failure window enabled. The named qualification database
is isolated from application/source authority and is removed after the test.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import time
from uuid import uuid4

import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from pymongo.read_concern import ReadConcern
from pymongo.read_preferences import ReadPreference
from pymongo.write_concern import WriteConcern


_CONFIG = os.environ.get("GUARDED_MONGO_OPERATOR_CONFIG")
pytestmark = pytest.mark.skipif(not _CONFIG, reason="explicit real local Mongo operator configuration required")

_CLIENT = r'''
import json,sys
from pymongo import MongoClient
from pymongo.read_concern import ReadConcern
from pymongo.read_preferences import ReadPreference
config=json.load(open(sys.argv[1])); client=MongoClient(config['uri'],serverSelectionTimeoutMS=2000,socketTimeoutMS=2500)
collection=client[sys.argv[2]].get_collection('epochs',read_concern=ReadConcern('linearizable'),read_preference=ReadPreference.PRIMARY)
print(json.dumps({'pid':__import__('os').getpid(),'authenticated':bool(client.admin.command('connectionStatus')['authInfo']['authenticatedUsers'])}),flush=True)
for line in sys.stdin:
 if line.strip()=='close':break
 try:
  value=collection.find_one({'_id':'stable'},max_time_ms=1200)
  print(json.dumps({'epoch':value['epoch']}),flush=True)
 except Exception as error:print(json.dumps({'error':type(error).__name__,'code':getattr(error,'code',None)}),flush=True)
client.close()
'''


def _reply(process: subprocess.Popen[str]) -> dict:
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        assert selector.select(8), "independent Mongo client exceeded its deadline"
        line = process.stdout.readline(8193)
    assert line and len(line) <= 8192
    return json.loads(line)


def _healthy(client: MongoClient, deadline: float) -> dict:
    while time.monotonic() < deadline:
        try:
            status = client.admin.command("replSetGetStatus")
            if len(status["members"]) == 3 and sorted(item["state"] for item in status["members"]) == [1, 2, 2]:
                return status
        except PyMongoError:
            pass
        time.sleep(.15)
    raise AssertionError("replica set failed to restore one primary and two secondaries")


def test_real_dual_process_majority_linearizable_primary_change_and_quarantine() -> None:
    assert os.environ.get("GUARDED_MONGO_ALLOW_FAILURE_TESTS") == "1", "reserve the real replica failure window first"
    path = Path(_CONFIG).resolve()
    config = json.loads(path.read_text())
    assert config["schema"] == "skeleton.guarded-local-mongo-operator.v2"
    custody = json.loads((path.parent / "processes.json").read_text())
    processes = {item["port"]: item for item in custody["processes"]}
    assert len(processes) == 3 and custody["replica_set"] == config["replica_set"]
    for item in processes.values():
        arguments = Path(f"/proc/{item['pid']}/cmdline").read_bytes().split(b"\0")
        assert str(Path(item["data"])).encode() in arguments and b"--replSet" in arguments
    database = "source_replica_" + uuid4().hex[:16] + "_qualification"
    client = MongoClient(config["uri"], serverSelectionTimeoutMS=2000, socketTimeoutMS=3000)
    collection = client[database].get_collection("epochs", write_concern=WriteConcern(w="majority", j=True, wtimeout=1200))
    reader = client[database].get_collection("epochs", read_concern=ReadConcern("linearizable"), read_preference=ReadPreference.PRIMARY)
    child = None
    paused = []
    report = {"profile": "declared-local-process", "real_replica_members": 3,
              "production_container_images_qualified": False}
    try:
        status = _healthy(client, time.monotonic() + 15)
        initial_primary = next(item["name"] for item in status["members"] if item["state"] == 1)
        collection.insert_one({"_id": "stable", "epoch": 2})
        child = subprocess.Popen([sys.executable, "-u", "-c", _CLIENT, str(path), database],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        first = _reply(child)
        assert first["pid"] != os.getpid() and first["authenticated"] is True
        child.stdin.write("read\n"); child.stdin.flush()
        assert _reply(child) == {"epoch": 2}
        collection.update_one({"_id": "stable", "epoch": 2}, {"$set": {"epoch": 4}})
        child.stdin.write("read\n"); child.stdin.flush()
        assert _reply(child) == {"epoch": 4}
        report["independent_os_clients_observed_epochs"] = [2, 4]
        try:
            client.admin.command({"replSetStepDown": 8, "secondaryCatchUpPeriodSecs": 3})
        except PyMongoError:
            pass  # The old primary may close this connection during election.
        deadline = time.monotonic() + 20
        while True:
            status = _healthy(client, deadline)
            new_primary = next(item["name"] for item in status["members"] if item["state"] == 1)
            if new_primary != initial_primary:
                break
            assert time.monotonic() < deadline
            time.sleep(.1)
        assert reader.find_one({"_id": "stable"}, max_time_ms=1500)["epoch"] == 4
        collection.update_one({"_id": "stable", "epoch": 4}, {"$set": {"epoch": 6}})
        child.stdin.write("read\n"); child.stdin.flush()
        assert _reply(child) == {"epoch": 6}
        report["primary_changed_with_durable_epoch_preserved"] = True
        for member in status["members"]:
            if member["state"] == 2:
                pid = processes[int(member["name"].rsplit(":", 1)[1])]["pid"]
                os.kill(pid, signal.SIGSTOP); paused.append(pid)
        started = time.monotonic()
        with pytest.raises(PyMongoError):
            reader.find_one({"_id": "stable"}, max_time_ms=900)
        report["majority_loss_linearizable_read_denied_seconds"] = round(time.monotonic() - started, 3)
        with pytest.raises(PyMongoError):
            collection.insert_one({"_id": "uncertain", "epoch": 7, "phase": "writing"})
        report["ambiguous_write_not_retried_or_cleared"] = True
        for pid in paused:
            os.kill(pid, signal.SIGCONT)
        paused.clear()
        _healthy(client, time.monotonic() + 20)
        assert reader.find_one({"_id": "stable"}, max_time_ms=1500)["epoch"] == 6
        uncertain = reader.find_one({"_id": "uncertain"}, max_time_ms=1500)
        assert uncertain is None or uncertain == {"_id": "uncertain", "epoch": 7, "phase": "writing"}
        report["recovery_preserved_ambiguous_writing_state"] = uncertain is not None
        report["all_members_recovered"] = True
    finally:
        for pid in paused:
            os.kill(pid, signal.SIGCONT)
        if child is not None:
            if child.poll() is None:
                child.stdin.write("close\n"); child.stdin.flush()
                try: child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill(); child.wait(timeout=3)
            assert child.poll() is not None
        client.drop_database(database)
        client.close()
    output = Path(os.environ.get("GUARDED_MONGO_RECEIPT", "/tmp/guarded-mongo-replica-receipt.json"))
    output.write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
