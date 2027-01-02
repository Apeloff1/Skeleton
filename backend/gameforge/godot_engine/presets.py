"""presets.py — export_presets.cfg generation for scaffolded projects.

Covers Linux, Windows, Web, Android, and macOS so `export` jobs work out of the box.
"""
from __future__ import annotations

EXPORT_PRESETS: dict[str, dict] = {
    "linux":   {"platform": "Linux/X11", "runnable": True,  "out": "builds/linux/game.x86_64"},
    "windows": {"platform": "Windows Desktop", "runnable": True, "out": "builds/windows/game.exe"},
    "web":     {"platform": "Web", "runnable": False, "out": "builds/web/index.html"},
    "android": {"platform": "Android", "runnable": False, "out": "builds/android/game.apk"},
    "macos":   {"platform": "macOS", "runnable": False, "out": "builds/macos/game.zip"},
}

def render_export_presets(project_name: str) -> str:
    parts: list[str] = []
    for i, (label, preset) in enumerate(EXPORT_PRESETS.items()):
        parts.append(f"""[preset.{i}]

name="{label}"
platform="{preset['platform']}"
runnable={str(preset['runnable']).lower()}
advanced_options=false
dedicated_server=false
custom_features=""
export_filter="all_resources"
include_filter=""
exclude_filter=""
export_path="{preset['out']}"
encryption_include_filters=""
encryption_exclude_filters=""
encrypt_pck=false
encrypt_directory=false
script_export_mode=2

[preset.{i}.options]

custom_template/debug=""
custom_template/release=""
variant/export_type=0
""")
    return "\n".join(parts)


def preset_names() -> list[str]:
    return list(EXPORT_PRESETS)
