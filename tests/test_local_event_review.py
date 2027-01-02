"""Offline journal checks share the same envelope and client as the live stream."""
import json

import pytest

from skeleton.app.cli import run_app_cli
from skeleton.app.event_review import review
from skeleton.realtime.envelope import ControlEvent, RealtimeEvent

TS = "2026-10-17T17:00:00.000Z"


def data(seq):
    return RealtimeEvent(id=str(seq), ts=TS, channel="build", type="build.progress",
                         payload={"text": "private evidence"}).to_json().encode()


def control(name):
    return ControlEvent(type="stream." + name, ts=TS).to_json().encode()


def test_reauth_and_reset_reuse_sdk_without_disclosing_values(tmp_path, capsys):
    journal = tmp_path / "capture.jsonl"
    journal.write_bytes(b"\r\n".join([data(3), control("reauth"), data(7),
                                      control("lagged"), control("reset"), data(1)]))
    args = ["local-audit", "--trusted-local-operator", "events", "--input", str(journal)]
    assert run_app_cli(args) == 0
    result = capsys.readouterr()
    assert "private" not in result.out + result.err
    assert json.loads(result.out) == {
        "frames": 6, "channels": {"build": 3},
        "controls": {"stream.reauth": 1, "stream.lagged": 1, "stream.reset": 1},
        "unrecognized_types": 0, "recovery_signals": 2,
        "server_contacted": False, "continuity_proven": False,
    }
    journal.write_bytes(b"private")
    assert run_app_cli(args) == 2
    result = capsys.readouterr()
    assert not result.out and "private" not in result.err and str(journal) not in result.err


@pytest.mark.parametrize("raw", [
    b"", b" ", b"{}\n", data(1) + b"\n" + data(1), data(2) + b"\n" + data(1),
    data(1) + b"\n" + control("lagged") + b"\n" + data(1), control("reset"),
    b'{"v":2,' + data(1)[1:], data(1) + b'\n{"id":"5",' + control("reset")[1:],
    b" " * 4194305,
])
def test_reject_ambiguous_and_malformed_captures(raw):
    with pytest.raises(ValueError):
        review(raw)
