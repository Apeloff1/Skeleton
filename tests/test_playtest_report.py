"""Local capture, access and presentation boundaries for the Game Room timer."""
import json
import time

import pytest

from skeleton.app import creator_desktop, playtest_report
from skeleton.app.offline_cli import main


def capture(**changes):
    record = dict(schema="skeleton.room.times.v1", project_sha256="a" * 64, activity=2,
                  target_ms=2000, times_ms=[2500, 2000, 1500, 1750] * 3)
    record.update(changes)
    return json.dumps(record)


def test_console_requires_access_and_reports_in_seconds(tmp_path, capsys):
    from skeleton.app.cli import run_app_cli

    path = tmp_path / "times.json"
    path.write_text(capture())
    args = ["playtest-times", str(path)]
    assert main(args) == 2
    assert "local access" in capsys.readouterr().err
    args.append("--trusted-local-operator")
    assert main(args + ["--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["missed_target"] == 3 and result["target_seconds"] == 2
    assert result["activity"] == 2 and result["project_sha256"] == "a" * 64 and result["self_reported"]
    assert run_app_cli(args) == 0
    text = capsys.readouterr().out
    assert "Estimated range" in text and "Activity 3" in text and "over 2.0 s" in text
    path.write_text("untrusted-content")
    assert main(args) == 2
    message = capsys.readouterr().err
    assert "untrusted-content" not in message and str(path) not in message


@pytest.mark.parametrize("raw", [
    "{}", "[]", " " * 8193, capture(activity=True), capture(activity=-1),
    capture(schema="v2"), capture(project_sha256="x" * 64), capture(user="profile"),
    capture(times_ms=[1000] * 257), capture(times_ms=[]), capture(times_ms="12"),
    capture(times_ms=[0]), capture(times_ms=[1.0]), capture(times_ms=[True]),
    capture(times_ms=[86400001]), capture(target_ms=0), capture(target_ms=False),
    capture().replace("{", '{"target_ms":42,'),
])
def test_invalid_capture(tmp_path, raw):
    path = tmp_path / "times.json"
    path.write_text(raw)
    with pytest.raises(ValueError):
        playtest_report.read_times(path, authorized=True)


def test_desktop_review_is_separate_from_project_approval(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from tkinter import filedialog, messagebox

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("display needed")
    try:
        app = creator_desktop.Creator(root)
        root.update()
        path = tmp_path / "times.json"
        path.write_text(capture())
        output = []
        monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(path))
        monkeypatch.setattr(messagebox, "showinfo", lambda title, body, **kw: output.append(body))
        assert app.times_button.instate(["disabled"])
        app.permission.invoke()
        app.times_button.invoke()
        deadline = time.monotonic() + 90
        while app.busy:
            assert time.monotonic() < deadline
            root.update()
            time.sleep(0.01)
        assert len(output) == 1 and "12 timed runs" in output[0]
        assert app.review is None and not app.accepted.get()
    finally:
        root.destroy()
