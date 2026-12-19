"""Generate deterministic Godot shader source; does not compile GPU binaries."""
from typing import Any, Dict

_MODES = ("2D", "2.9D", "3D", "4d")


class ShaderCompiler:
    def compile(self, era: str, mode: str, optical: float) -> Dict[str, Any]:
        result = {"era": era, "mode": mode, "schema": "skeleton.shader.v1"}
        if not isinstance(mode, str) or mode not in _MODES:
            return {**result, "ok": False, "reason": "bad_mode"}
        if (
            isinstance(optical, bool)
            or not isinstance(optical, (int, float))
            or not 0 <= optical <= 1
        ):
            return {**result, "ok": False, "reason": "bad_optical"}
        value = float(optical)
        if value == 0:
            value = 0.0
        uniforms = {"optical": value, "scale": 1.0}
        spatial = mode in ("3D", "4d")
        source = "shader_type spatial;\n" if spatial else "shader_type canvas_item;\n"
        source += f"uniform float optical = {value};\nuniform float scale = 1.0;\n"
        if mode == "4d":
            uniforms["time"] = 0.0
            source += "uniform float time = 0.0;\n"
        source += "void vertex() {\n    VERTEX *= scale;\n}\n"
        source += "void fragment() {\n"
        source += (
            "    ALBEDO = vec3(optical);\n"
            if spatial
            else "    COLOR = vec4(vec3(optical), 1.0);\n"
        )
        source += "}\n"
        return {
            **result,
            "ok": True,
            "reason": "ok",
            "uniforms": uniforms,
            "stages": ["vertex", "fragment"],
            "source": source,
        }
