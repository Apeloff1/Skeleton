"""Desktop access to the same local simulations and evidence as SkeletonOffline."""
from __future__ import annotations

from pathlib import Path

ENCOUNTER = "Salvage run"
ECONOMY = "Crafting and trade"
VOYAGE = "Sky Atlas voyage"
QUALITY = "Jeeves project check"
COMPARE = "Compare playtests"

_HELP = {
    ENCOUNTER: "Compare three escape routes on one map. Save the replay as HTML to scrub through the chase offline.",
    ECONOMY: "Smelt ingots and test an offer against the market. Every run starts with fresh accounts and stock.",
    VOYAGE: "Simulate a route, test seven scenarios or check release requirements for the selected world.",
    QUALITY: "Select a Signal Deep design, saved run or game ZIP. Rebuild the project twice and check the solution.",
    COMPARE: "Choose the earlier timer export, then the later one from the same activity. Both use the later deadline.",
}


def _controls(lab):
    from skeleton.app import creator_economy, creator_encounter

    if lab == ENCOUNTER:
        return creator_encounter._CONTROLS, {"tactic": ("pursue", "seek")}
    if lab == ECONOMY:
        return creator_economy._CONTROLS, {}
    if lab == VOYAGE:
        return {"seed": (0, 99999, 84, "World seed"), "islands": (5, 9, 7, "Island count")}, {
            "action": ("preview", "qa", "review")
        }
    return {}, {}


def _evaluate(lab, fields, paths, *, authorized):
    """Only Python values cross the worker boundary. Return text and optional replay bytes."""
    if authorized is not True:
        raise PermissionError("Local access required.")
    if lab == ENCOUNTER:
        from skeleton.app.creator_encounter import compare_routes
        from skeleton.app.encounter_replay import page

        rows = compare_routes(**fields)
        lines = []
        for row in rows:
            lines.extend([
                f"{row['settings']['route'].title()}   /   {row['status']} at {row['tick'] / row['hz']:.2f} s",
                f"{row['parts']} parts collected   ·   {len(row['alerts'])} guards alerted",
                row["advice"], "",
            ])
        return "\n".join(lines), page(rows).encode()
    if lab == ECONOMY:
        from skeleton.app.creator_economy import simulate

        result = simulate(**fields)
        lines = [
            f"Tick {fields['tick']}   /   {result['status']}",
            f"Materials needed   {result['required']['ore']} ore, {result['required']['coal']} coal",
            f"Installation fee   {result['sinks']['install_fees']} gold",
            f"Break-even price   {result['break_even_price']} gold per ingot",
        ]
        if result["sale"]:
            lines.extend([f"Sale tax   {result['sale']['tax']} gold", f"Margin   {result['margin']} gold"])
        lines.extend(["", result["advice"]])
    elif lab == VOYAGE:
        from skeleton.app.expedition_voyage import inspect_world

        row = inspect_world(**fields)
        result = row["receipt"]["result"]
        lines = [f"Destination   {row['goal']}   /   World {row['world_digest'][:12]}", ""]
        if fields["action"] == "preview":
            lines.extend(["Winning route" if result["won"] else "Route attempted", *result["route"]])
        elif fields["action"] == "qa":
            lines.extend([f"Scenarios tested   {result['scenarios_executed']}",
                          f"Routes tested   {result['routes_executed']}", f"Blocked cases   {result['blocked_cases']}"])
        else:
            lines.extend([f"Release status   {result['status']}", *result["blocked_axes"]])
        lines.extend(["", "Simulated locally. Native validation remains separate."])
    elif lab == QUALITY:
        from skeleton.app.creator_quality import review

        result = review(paths[0], authorized=authorized)
        checks = result["gates"]
        sim = result["simulation"]
        lines = [f"{sum(checks.values())} of {len(checks)} checks passed",
                 f"Simulated {sim['solution_moves']} moves across {sim['rooms']} rooms.",
                 f"Build   {result['source_sha256'][:16]}", "", f"{result['findings_count']} findings"]
        lines.extend(dict.fromkeys(f"{t['gate']}   /   {t['code']}\n{t['advice']}" for t in result["tasks"]))
        lines.extend(["", "A local check grants no release approval."])
    elif lab == COMPARE:
        from skeleton.app.playtest_report import describe, read_times

        return describe(read_times(paths[1], authorized=authorized, baseline=paths[0])), None
    else:
        raise ValueError("Unknown lab")
    return "\n".join(lines), None


class Labs:
    """A modal workbench. Editing inputs invalidates a previously generated replay."""

    def __init__(self, app):
        import tkinter as tk
        from tkinter import ttk
        from tkinter.scrolledtext import ScrolledText

        self.app = app
        self.window = root = tk.Toplevel(app.root)
        root.title("Game Creator   /   Labs")
        root.transient(app.root)
        root.configure(bg="#101a26", padx=16, pady=16)
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind("<Escape>", self.close)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(1, weight=1)
        self.lab = tk.StringVar(root, ENCOUNTER)
        self.selector = ttk.Combobox(root, state="readonly", textvariable=self.lab, values=tuple(_HELP), width=23)
        self.selector.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        self.selector.bind("<<ComboboxSelected>>", self.select)
        self.help = ttk.Label(root, wraplength=400, style="Status.TLabel")
        self.help.grid(row=0, column=1, padx=(14, 0), sticky="w", pady=(0, 10))
        self.form = ttk.Frame(root, padding=12)
        self.form.grid(row=1, column=0, sticky="nsew")
        self.output = ScrolledText(root, width=43, height=18, wrap="word", font="TkDefaultFont",
                                   bg="#1b2b3d", fg="#edf4fb", padx=12, pady=12, borderwidth=0)
        self.output.grid(row=1, column=1, sticky="nsew", padx=(12, 0))
        self.run_button = ttk.Button(root, command=self.run, style="Action.TButton")
        self.run_button.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        actions = ttk.Frame(root, style="Base.TFrame")
        actions.grid(row=2, column=1, sticky="ew", padx=(12, 0), pady=(12, 0))
        self.save_button = ttk.Button(actions, text="Save replay…", command=self.save)
        self.save_button.pack(side="left")
        ttk.Button(actions, text="Close", command=self.close).pack(side="right")
        self.select()
        root.grab_set()
        self.selector.focus_set()

    def close(self, *_):
        if not self.app.busy:
            self.window.destroy()

    def show(self, text):
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("1.0", text)
        self.output.configure(state="disabled")

    def invalidate(self, *_):
        self.replay = None
        self.save_button.configure(state="disabled")
        self.show("Run a check to see the results here. Your current design stays unchanged.")

    def select(self, *_):
        import tkinter as tk
        from tkinter import ttk

        for widget in self.form.winfo_children():
            widget.destroy()
        self.fields = {}
        lab = self.lab.get()
        self.help.configure(text=_HELP[lab])
        self.run_button.configure(text={COMPARE: "Choose two sessions…", QUALITY: "Choose project…"}.get(lab, "Run check"))
        numeric, choices = _controls(lab)
        for i, key in enumerate([*numeric, *choices]):
            if key in numeric:
                low, high, default, _ = numeric[key]
                var = tk.StringVar(self.form, str(default))
                widget = ttk.Spinbox(self.form, from_=low, to=high, width=9, textvariable=var)
                name = f"{key.replace('_', ' ').capitalize()} ({low}–{high})"
            else:
                var = tk.StringVar(self.form, choices[key][0])
                widget = ttk.Combobox(self.form, values=choices[key], width=9, state="readonly", textvariable=var)
                name = key.capitalize()
            ttk.Label(self.form, text=name).grid(row=i, column=0, sticky="w", padx=(0, 10))
            widget.grid(row=i, column=1, sticky="ew", pady=2)
            var.trace_add("write", self.invalidate)
            self.fields[key] = var
        if not self.fields:
            ttk.Label(self.form, text="Local files only\n\n" + (
                "Earlier times JSON\nLater times JSON" if lab == COMPARE else "Design or run JSON\nGame ZIP"
            ), style="Heading.TLabel").pack(anchor="nw")
        self.invalidate()

    def run(self):
        from tkinter import filedialog

        if self.app.busy or not self.app.authorized.get():
            return
        lab = self.lab.get()
        numeric, choices = _controls(lab)
        fields = {key: var.get() for key, var in self.fields.items()}
        for key, (low, high, _, label) in numeric.items():
            raw = fields[key]
            if not raw.isascii() or not raw.isdigit() or len(raw) > 6 or not low <= int(raw) <= high:
                self.show(f"Use {low} to {high} for {label}.")
                return
            fields[key] = int(raw)
        if any(fields[k] not in choices[k] for k in choices):
            return
        paths = []
        if lab in (COMPARE, QUALITY):
            titles = ("Choose earlier times", "Choose later times") if lab == COMPARE else ("Choose a Signal Deep project",)
            for title in titles:
                allowed = ("*.json",) if lab == COMPARE else ("*.json", "*.zip")
                path = filedialog.askopenfilename(parent=self.window, title=title, filetypes=[("Local project", allowed)])
                if not path:
                    return
                paths.append(Path(path))
        if self.app.busy or not self.app.authorized.get():
            return
        self.invalidate()
        self.show("Running locally…")
        self.run_button.configure(state="disabled")
        self.selector.configure(state="disabled")
        for widget in self.form.winfo_children():
            widget.state(["disabled"])

        def evaluate():
            try:
                return _evaluate(lab, fields, paths, authorized=True)
            except Exception:
                from skeleton.app.playtest_report import INVALID_PAIR

                message = {COMPARE: INVALID_PAIR, QUALITY: "Choose an intact Signal Deep design, run or game ZIP."}
                return message.get(lab, "Check these settings and the installed game files, then try again."), None

        def finish(result):
            self.run_button.configure(state="normal")
            self.selector.configure(state="readonly")
            for widget in self.form.winfo_children():
                widget.state(["!disabled"])
            if self.app.authorized.get():
                text, self.replay = result
                self.show(text)
                if self.replay:
                    self.save_button.configure(state="normal")
            self.app.status.set("Your current design is unchanged.")

        self.app.work(evaluate, finish, "Running a local check…")

    def save(self):
        from tkinter import filedialog, messagebox
        from skeleton.app.creator_design import _local
        from skeleton.app.mechanic_build import _publish_bytes

        if self.app.busy or not self.app.authorized.get() or not self.replay:
            return
        path = filedialog.asksaveasfilename(parent=self.window, defaultextension=".html",
                                            initialfile="Salvage-run.html", filetypes=[("Replay", "*.html")],
                                            confirmoverwrite=False)
        if path and self.app.authorized.get() and self.replay:
            try:
                _local(Path(path), ".html")
                _publish_bytes(Path(path), self.replay)
            except (ValueError, OSError):
                messagebox.showerror("Replay", "Choose a new HTML file in a writable local folder.", parent=self.window)
            else:
                self.show("Replay saved. Open it in a browser to compare all three routes offline.")
