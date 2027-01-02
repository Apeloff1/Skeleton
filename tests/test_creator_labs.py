"""Real creator labs, including replay publication and desktop stale-result handling."""
import json
import time

import pytest

from skeleton.app import creator_labs as labs


@pytest.mark.parametrize("lab", labs._HELP)
def test_desktop_tools_require_acknowledgement(lab):
    with pytest.raises(PermissionError):
        labs._evaluate(lab, {}, [], authorized=False)


@pytest.mark.parametrize(("lab", "options", "expected"), [
    (labs.ECONOMY, {"tick": 100}, "Margin"),
    (labs.VOYAGE, {"action": "preview"}, "spire_gateway"),
    (labs.VOYAGE, {"action": "qa"}, "Scenarios tested   7"),
    (labs.VOYAGE, {"action": "review"}, "native_validation"),
])
def test_simulations(lab, options, expected):
    report, replay = labs._evaluate(lab, options, [], authorized=True)
    assert expected in report and replay is None


def test_desktop_labs(tmp_path, monkeypatch):
    tk = pytest.importorskip("tkinter")
    from tkinter import filedialog, messagebox
    from skeleton.app.creator_desktop import Creator

    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("display needed")

    def wait_for_job():
        until = time.monotonic() + 120
        while app.busy:
            assert time.monotonic() < until
            root.update()
            time.sleep(0.02)

    try:
        app = Creator(root)
        root.geometry("835x615")
        root.update()
        wait_for_job()
        assert app.labs_button.instate(["disabled"])
        app.permission.invoke()
        app.labs_button.invoke()
        root.update()
        panel = app.workbench
        assert app.labs_button.winfo_ismapped()
        assert panel.window.winfo_reqheight() < 600
        panel.fields["guards"].set("9")
        panel.run_button.invoke()
        assert "1 to 6" in panel.output.get("1.0", "end")
        panel.fields["guards"].set("2")
        panel.run_button.invoke()
        wait_for_job()
        assert all(k in panel.output.get("1.0", "end") for k in ("Direct", "North", "South"))
        assert panel.save_button.instate(["!disabled"])
        target = tmp_path / "replay.html"
        monkeypatch.setattr(filedialog, "asksaveasfilename", lambda **kw: str(target))
        panel.save_button.invoke()
        assert target.read_bytes() == panel.replay and b"Salvage run" in panel.replay
        errors = []
        monkeypatch.setattr(messagebox, "showerror", lambda *args, **kw: errors.append(args))
        panel.save_button.invoke()
        assert len(errors) == 1 and target.read_bytes() == panel.replay
        panel.fields["guards"].set("1")
        assert panel.replay is None and panel.save_button.instate(["disabled"])

        panel.lab.set(labs.COMPARE)
        panel.select()
        paths = [tmp_path / "earlier.json", tmp_path / "later.json"]
        for i, file in enumerate(paths):
            file.write_text(json.dumps(dict(schema="skeleton.room.times.v1", project_sha256="a" * 64,
                                            activity=1, target_ms=2000, times_ms=[1900, 1800 + i * 100])))
        monkeypatch.setattr(filedialog, "askopenfilename", lambda **kw: str(paths.pop(0)))
        panel.run_button.invoke()
        wait_for_job()
        assert "Median change" in panel.output.get("1.0", "end")
        assert not app.accepted.get() and app.review is None
        panel.close()
    finally:
        root.destroy()
