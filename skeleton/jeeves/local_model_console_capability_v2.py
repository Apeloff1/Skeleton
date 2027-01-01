"""Local model capability bridge v2 — 10× expanded for the 83-core console emulator fleet.

Governed, read-only, fail-closed access for the offline/local model.
Never loads native code, never downloads firmware, never executes retro_run.
"""

from __future__ import annotations

import csv
import io
import os
import re
from collections import defaultdict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from skeleton.jeeves.game_emulator_catalog import (
    ApprovedEmulatorCore, EmulatorCatalogError, GameEmulatorRegistry,
    MAX_MANIFEST_BYTES, REGISTRY_ENV, _json, _read_file,
)


CAPABILITY_SCHEMA = "skeleton.local_model.console_emulator_capability.v2"
MAX_PROMPT_CHARS = 16384
FLEET_DB_NAME = "fleet_database_v2.json"


@dataclass(frozen=True)
class CoreRecord:
    name: str
    hardware: tuple[str, ...]
    era: str
    category: str
    bios_required: bool
    accuracy: str
    notes: str
    installed: bool = False
    qualified: bool = False


class LocalModelConsoleCapabilityV2:
    """Read-only fleet metadata with optional operator-approved installation checks."""

    def __init__(self, db_path: str | Path | None = None, registry_path: str | Path | None = None):
        self._db_path = Path(db_path) if db_path else Path(__file__).with_name(FLEET_DB_NAME)
        self._records: dict[str, CoreRecord] = {}
        self._registry_checked = False
        self._load_static_db()
        self.load_registry(registry_path)

    def _load_static_db(self) -> None:
        data = _json(_read_file(self._db_path.absolute(), MAX_MANIFEST_BYTES))
        schemas = ("skeleton.local_model.console_emulator_fleet.v2",
                   "skeleton.local_model.console_emulator_fleet.v3")
        if not isinstance(data, dict) or data.get("schema") not in schemas:
            raise ValueError("unsupported console database")
        cores = data.get("cores")
        if (not isinstance(cores, dict) or not 1 <= len(cores) <= 512
                or type(data.get("total_cores")) is not int or data["total_cores"] != len(cores)):
            raise ValueError("invalid console inventory")

        def text(value: Any) -> str:
            if (not isinstance(value, str) or not 1 <= len(value) <= 512 or not value.isprintable()
                    or value != value.strip() or value.startswith(("=", "+", "-", "@"))
                    or any(char in value for char in "|<>")):
                raise ValueError("invalid console metadata")
            return value

        fields = {"hardware", "era", "category", "bios_required", "accuracy", "notes"}
        for name, info in cores.items():
            if (not re.fullmatch("[a-z0-9_]{1,80}", name)
                    or not isinstance(info, dict) or set(info) != fields
                    or not isinstance(info["hardware"], list) or not 1 <= len(info["hardware"]) <= 64
                    or type(info["bios_required"]) is not bool):
                raise ValueError("invalid console entry")
            self._records[name] = CoreRecord(
                name=name, hardware=tuple(text(item) for item in info["hardware"]),
                era=text(info["era"]), category=text(info["category"]),
                bios_required=info["bios_required"], accuracy=text(info["accuracy"]),
                notes=text(info["notes"]),
            )

    def load_registry(self, registry_path: str | Path | None = None) -> None:
        """Inspect approved bytes only. Installation is never proof of execution."""
        self._registry_checked = False
        self._records = {name: replace(record, installed=False, qualified=False)
                         for name, record in self._records.items()}
        if registry_path is None and not os.environ.get(REGISTRY_ENV, "").strip():
            return
        registry = (GameEmulatorRegistry.from_environment() if registry_path is None
                    else GameEmulatorRegistry(registry_path))
        installed = {}
        for name, record in self._records.items():
            try:
                binding = registry.resolve_core(name)
            except EmulatorCatalogError:
                continue
            if (isinstance(binding, ApprovedEmulatorCore) and binding.core_id == name
                    and binding.registry_digest == registry.registry_digest):
                installed[name] = replace(record, installed=True)
        if registry.live_manifest_digest != registry.registry_digest:
            raise ValueError("registry changed during inspection")
        self._records.update(installed)
        self._registry_checked = True

    # ── basic queries ──────────────────────────────────────────────
    def list_cores(self) -> list[str]:
        return sorted(self._records.keys())

    def get(self, name: str) -> CoreRecord | None:
        return self._records.get(name)

    def fleet_summary(self) -> dict[str, Any]:
        total = len(self._records)
        installed = sum(1 for r in self._records.values() if r.installed)
        qualified = sum(1 for r in self._records.values() if r.qualified)
        bios = sum(1 for r in self._records.values() if r.bios_required)
        by_era = defaultdict(int)
        by_cat = defaultdict(int)
        for r in self._records.values():
            by_era[r.era] += 1
            by_cat[r.category] += 1
        return {
            "schema": CAPABILITY_SCHEMA,
            "total_declared_cores": total,
            "installed_count": installed,
            "qualified_count": qualified,
            "bios_required_count": bios,
            "coverage_percent": round(100.0 * qualified / max(total, 1), 1),
            "by_era": dict(by_era),
            "by_category": dict(by_cat),
            "registry_checked": self._registry_checked,
            "execution_checked": False,
            "note": "Installation requires registry and byte checks. This catalog never qualifies cores.",
        }

    def validate_fleet(self) -> dict[str, Any]:
        cores = self.list_cores()
        return {
            "total": len(cores),
            "unique": len(set(cores)),
            "scope": "static_catalog",
            "healthy": len(cores) >= 70 and len(cores) == len(set(cores)),
            "bios_required": sum(1 for r in self._records.values() if r.bios_required),
            "cycle_accurate": sum(1 for r in self._records.values() if "cycle" in r.accuracy),
        }

    # ── filtering & search ─────────────────────────────────────────
    def filter(
        self,
        era: str | None = None,
        category: str | None = None,
        bios_required: bool | None = None,
        accuracy: str | None = None,
        hardware_contains: str | None = None,
    ) -> list[CoreRecord]:
        result = list(self._records.values())
        if era:
            result = [r for r in result if r.era == era.lower()]
        if category:
            result = [r for r in result if r.category == category.lower()]
        if bios_required is not None:
            result = [r for r in result if r.bios_required == bios_required]
        if accuracy:
            result = [r for r in result if accuracy.lower() in r.accuracy.lower()]
        if hardware_contains:
            hw = hardware_contains.lower()
            result = [r for r in result if any(hw in h.lower() for h in r.hardware)]
        return sorted(result, key=lambda r: r.name)

    def search(self, query: str) -> list[CoreRecord]:
        q = query.lower()
        return [
            r for r in self._records.values()
            if q in r.name.lower() or any(q in h.lower() for h in r.hardware) or q in r.notes.lower()
        ]

    def by_era(self) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = defaultdict(list)
        for r in self._records.values():
            groups[r.era].append(r.name)
        return {k: sorted(v) for k, v in groups.items()}

    def by_category(self) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = defaultdict(list)
        for r in self._records.values():
            groups[r.category].append(r.name)
        return {k: sorted(v) for k, v in groups.items()}

    # ── planning & recommendations ─────────────────────────────────
    def recommend_for_learning(self, goal: str = "general", limit: int = 5) -> list[str]:
        goal = goal.lower()
        if "arcade" in goal:
            prefer = ["fbneo", "mame2003_plus", "mame2016", "neocd"]
        elif "handheld" in goal:
            prefer = ["mgba", "gambatte", "melonds", "ppsspp", "sameboy"]
        elif "accuracy" in goal or "cycle" in goal:
            prefer = ["bsnes", "mesen", "nestopia", "sameboy", "vice_x64sc"]
        elif "home" in goal or "computer" in goal:
            prefer = ["dosbox_pure", "vice_x64", "hatari", "fuse", "puae"]
        elif "16bit" in goal or "snes" in goal:
            prefer = ["snes9x", "bsnes", "genesis_plus_gx", "picodrive"]
        elif "8bit" in goal or "nes" in goal:
            prefer = ["fceumm", "nestopia", "mesen", "gambatte"]
        else:
            prefer = ["snes9x", "fceumm", "mgba", "gambatte", "genesis_plus_gx"]
        available = set(self.list_cores())
        return [c for c in prefer if c in available][:limit]

    def plan_session(
        self,
        hardware: str | None = None,
        max_steps: int = 1000,
        prefer_accuracy: bool = False,
    ) -> dict[str, Any]:
        candidates = self.filter(hardware_contains=hardware) if hardware else list(self._records.values())
        if hardware:
            # Prefer exact hardware so a request for NES never silently selects SNES.
            exact = [r for r in candidates if any(h.casefold() == hardware.casefold() for h in r.hardware)]
            candidates = exact or candidates
        if prefer_accuracy:
            candidates = sorted(candidates, key=lambda r: (0 if "cycle" in r.accuracy else 1, r.name))
        names = [r.name for r in candidates[:8]]
        return {
            "schema": CAPABILITY_SCHEMA,
            "objective": "governed learning episode",
            "recommended_cores": names,
            "status": "plan_only" if names else "no_matching_hardware",
            "execution_authorized": False,
            "max_steps": max(1, min(max_steps, 10000)),
            "constraints": [
                "operator-approved registry only",
                "isolated worker owns all retro_run / serialize / memory",
                "no BIOS or firmware download",
                "content must pass catalog inspection (CRC, path, size)",
                "local model orchestrates only",
            ],
            "bios_warning": any(r.bios_required for r in candidates[:8]),
            "success_criteria": "episode evidence hashes present; no silent reference-sim fallback",
        }

    def curriculum(self, stages: int = 4) -> list[dict[str, Any]]:
        """Multi-stage learning curriculum ordered by complexity."""
        order = [
            ("handheld-simple", ["gambatte", "mgba"]),
            ("8bit-home", ["fceumm", "nestopia"]),
            ("16bit", ["snes9x", "genesis_plus_gx"]),
            ("accuracy", ["bsnes", "mesen"]),
            ("32bit", ["pcsx_rearmed", "flycast"]),
            ("arcade", ["fbneo", "mame2003"]),
            ("computer", ["dosbox_pure", "vice_x64"]),
        ]
        plan = []
        for i, (label, cores) in enumerate(order[:stages]):
            plan.append({
                "stage": i + 1,
                "label": label,
                "cores": [c for c in cores if c in self._records],
                "focus": "establish baseline evidence before advancing",
            })
        return plan

    # ── exports ────────────────────────────────────────────────────
    def emulator_console_choices(self) -> list[dict[str, Any]]:
        return [
            {
                "choice": f"emulator:{r.name}",
                "core": r.name,
                "hardware": list(r.hardware),
                "era": r.era,
                "category": r.category,
                "runtime_kind": "installed_libretro_emulator" if r.installed else "declared_only",
                "bios_required": r.bios_required,
            }
            for r in sorted(self._records.values(), key=lambda x: x.name)
        ]

    def qualification_matrix(self) -> list[dict[str, Any]]:
        return [
            {
                "core": r.name,
                "hardware": list(r.hardware),
                "era": r.era,
                "category": r.category,
                "accuracy": r.accuracy,
                "bios_required": r.bios_required,
                "installed": r.installed,
                "qualified": r.qualified,
                "capability_level": "native-isolated" if r.qualified else "orchestrate-only",
                "notes": r.notes,
            }
            for r in sorted(self._records.values(), key=lambda x: x.name)
        ]

    def to_csv(self) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["core", "hardware", "era", "category", "accuracy", "bios_required", "installed", "qualified", "notes"])
        for r in sorted(self._records.values(), key=lambda x: x.name):
            writer.writerow([
                r.name, ";".join(r.hardware), r.era, r.category, r.accuracy,
                r.bios_required, r.installed, r.qualified, r.notes,
            ])
        return buf.getvalue()

    def to_markdown_table(self) -> str:
        lines = ["| Core | Hardware | Era | Category | Accuracy | BIOS | Status |",
                 "|------|----------|-----|----------|----------|------|--------|"]
        for r in sorted(self._records.values(), key=lambda x: x.name):
            status = "qualified" if r.qualified else ("installed" if r.installed else "declared")
            lines.append(
                f"| {r.name} | {', '.join(r.hardware)} | {r.era} | {r.category} | {r.accuracy} | "
                f"{'yes' if r.bios_required else 'no'} | {status} |"
            )
        return "\n".join(lines)

    # ── model-facing surfaces ──────────────────────────────────────
    def model_card(self, style: str = "compact") -> str:
        s = self.fleet_summary()
        base = (
            f"You have governed access to {s['total_declared_cores']} declared libretro cores "
            f"({s['qualified_count']} qualified). Use console_emulator_capability to list, filter, "
            f"plan, or export. Native execution stays in the isolated host. Never request BIOS downloads."
        )
        if style == "detailed":
            eras = ", ".join(f"{k}:{v}" for k, v in s["by_era"].items())
            return base + f" Eras: {eras}. BIOS required on {s['bios_required_count']} cores."
        return base

    def inject_into_prompt(self, base_prompt: str, style: str = "compact") -> str:
        card = f"[CONSOLE_EMULATOR_CAPABILITY schema={CAPABILITY_SCHEMA}]\n{self.model_card(style)}\n"
        combined = card + "\n" + base_prompt
        if len(combined) > MAX_PROMPT_CHARS:
            return card + base_prompt[: MAX_PROMPT_CHARS - len(card) - 50]
        return combined

    def build_model_tool_schema(self) -> dict[str, Any]:
        return {
            "name": "console_emulator_capability",
            "description": "Query, filter, plan, and export the declared libretro fleet. Read-only; no native execution or downloads.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "list_cores", "fleet_summary", "validate_fleet", "get",
                            "filter", "search", "recommend_for_learning", "plan_session",
                            "curriculum", "qualification_matrix", "emulator_console_choices",
                            "by_era", "by_category", "model_card",
                        ],
                    },
                    "core_name": {"type": "string"},
                    "hardware": {"type": "string"},
                    "era": {"type": "string"},
                    "category": {"type": "string"},
                    "goal": {"type": "string"},
                    "query": {"type": "string"},
                    "max_steps": {"type": "integer"},
                    "style": {"type": "string"},
                },
                "required": ["action"],
            },
        }

    def dispatch(self, action: str, **kwargs: Any) -> Any:
        """Tool-dispatch entry point for local-model loops."""
        handlers = {
            "list_cores": lambda: self.list_cores(),
            "fleet_summary": lambda: self.fleet_summary(),
            "validate_fleet": lambda: self.validate_fleet(),
            "get": lambda: self.get(kwargs.get("core_name", "")),
            "filter": lambda: [r.__dict__ for r in self.filter(
                era=kwargs.get("era"), category=kwargs.get("category"),
                hardware_contains=kwargs.get("hardware"),
            )],
            "search": lambda: [r.__dict__ for r in self.search(kwargs.get("query", ""))],
            "recommend_for_learning": lambda: self.recommend_for_learning(kwargs.get("goal", "general")),
            "plan_session": lambda: self.plan_session(kwargs.get("hardware"), kwargs.get("max_steps", 1000)),
            "curriculum": lambda: self.curriculum(),
            "qualification_matrix": lambda: self.qualification_matrix(),
            "emulator_console_choices": lambda: self.emulator_console_choices(),
            "by_era": lambda: self.by_era(),
            "by_category": lambda: self.by_category(),
            "model_card": lambda: self.model_card(kwargs.get("style", "compact")),
        }
        fn = handlers.get(action)
        if fn is None:
            return {"error": "unknown_action", "available": list(handlers)}
        result = fn()
        if hasattr(result, "__dict__") and not isinstance(result, dict):
            return result.__dict__
        return result


def make_capability_v2(db_path: str | Path | None = None, registry_path: str | Path | None = None) -> LocalModelConsoleCapabilityV2:
    return LocalModelConsoleCapabilityV2(db_path, registry_path)
