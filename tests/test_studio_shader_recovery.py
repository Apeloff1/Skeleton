"""Historical source: 8b3ef4653a1d65af8fadc1b1509e37bb3f1aa327."""
import pytest

from skeleton.jeeves.studio.shader_compiler import ShaderCompiler


@pytest.mark.parametrize("mode,kind", [
    ("2D", "canvas_item"), ("2.9D", "canvas_item"),
    ("3D", "spatial"), ("4d", "spatial"),
])
@pytest.mark.parametrize("optical", [0, 0.5, 1])
def test_shader_source(mode, kind, optical):
    result = ShaderCompiler().compile("modern", mode, optical)
    assert result["ok"]
    assert result["schema"] == "skeleton.shader.v1"
    assert result["source"].startswith(f"shader_type {kind};")
    assert result["uniforms"]["optical"] == optical
    assert "void vertex()" in result["source"]
    assert "void fragment()" in result["source"]
    assert ("time" in result["uniforms"]) == (mode == "4d")
    assert ("uniform float time" in result["source"]) == (mode == "4d")


@pytest.mark.parametrize("value", [True, False, None, "0.5", -1, 2,
                                  float("nan"), float("inf"), -float("inf"), 10**400])
def test_invalid_optical(value):
    result = ShaderCompiler().compile("modern", "3D", value)
    assert not result["ok"]
    assert result["reason"] == "bad_optical"
    assert "source" not in result


@pytest.mark.parametrize("mode", ["unknown", None, [], {}])
def test_invalid_mode(mode):
    result = ShaderCompiler().compile("modern", mode, 0.5)
    assert not result["ok"]
    assert result["reason"] == "bad_mode"
    assert "source" not in result
