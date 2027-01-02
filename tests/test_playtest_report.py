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


def test_appended_runs_share_the_later_deadline_and_do_not_recount_history(tmp_path, capsys):
    previous = tmp_path / "before.json"
    current = tmp_path / "after.json"
    previous.write_text(capture(times_ms=[1000, 2000], target_ms=1000))
    current.write_text(capture(times_ms=[1000, 2000, 1500, 2500]))
    command = ["playtest-times", str(current), "--baseline", str(previous)]
    assert main(command) == 2 and "local access" in capsys.readouterr().err
    assert main(command + ["--trusted-local-operator", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["runs"] == 4
    assert report["comparison"] == {
        "mode": "appended", "previous_runs": 2, "current_runs": 2, "common_target_seconds": 2,
        "previous_on_time_percent": 100, "current_on_time_percent": 50, "on_time_change_points": -50,
        "median_change_seconds": 0.5, "p90_change_seconds": 0.5, "wasserstein_seconds": 0.5,
    }
    assert "new runs only" in playtest_report.describe(report)
    assert report["pacing"]["on_time_percent"] == 75
    assert report["pacing"]["median_absolute_deviation_seconds"] == 0.5
    assert [v["seconds"] for v in report["pacing"]["observed_limits"]] == [1.5, 2, 2.5, 2.5]


def test_separate_sessions_preserve_ties_and_unequal_sizes(tmp_path):
    earlier, later = tmp_path / "earlier.json", tmp_path / "later.json"
    earlier.write_text(capture(times_ms=[3000, 3000, 3000]))
    later.write_text(capture(times_ms=[2000, 2000]))
    report = playtest_report.read_times(later, authorized=True, baseline=earlier)
    assert report["comparison"]["mode"] == "separate"
    assert report["comparison"]["median_change_seconds"] == -1
    assert report["comparison"]["wasserstein_seconds"] == 1
    assert report["comparison"]["on_time_change_points"] == 100
    assert all(item["covered_runs"] == 2 for item in report["pacing"]["observed_limits"])


@pytest.mark.parametrize("changed", [
    {"project_sha256": "b" * 64}, {"activity": 1}, {"times_ms": [100, 200]}, {"times_ms": [100]},
])
def test_reject_wrong_project_activity_duplicate_and_reversed_snapshot(tmp_path, changed):
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(capture(times_ms=[100, 200]))
    after.write_text(capture(**changed))
    with pytest.raises(ValueError):
        playtest_report.read_times(after, authorized=True, baseline=before)
