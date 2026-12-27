"""Replay the editor assembly with every registered reference runtime."""
from copy import deepcopy

import pytest

from skeleton.ai.game_builder import system_editor_assembly as assembly
from skeleton.ai.game_builder.advanced_gameplay_runtime import ENGINES, run_advanced_session
from skeleton.ai.game_builder.advanced_level_scenes import make_advanced_scene
from skeleton.ai.game_builder.system_editors import ADVANCED_ENGINE_IDS, make_editor_document


def test_every_registered_engine_and_authored_scene_has_replayable_evidence():
    assert set(ENGINES) == ADVANCED_ENGINE_IDS
    # Match the platformer's gravity, as required by the composition contract.
    docs = {name: make_editor_document(name, {"gravity": 3} if name == "physics" else None)
            for name in sorted(ENGINES)}
    scenes = {name: make_advanced_scene(name, doc["settings"], seed=3)
              for name, doc in docs.items() if name not in {"maze", "rpg"}}
    original = deepcopy((docs, scenes))
    result = assembly.compile_system_assembly(
        "review", list(docs.values()), scenes=list(scenes.values()), authorized=True,
    )
    assert (docs, scenes) == original
    assert not result["ready_for_release"]
    for key, sources in (("advanced_runtime_evidence", docs), ("authored_scene_evidence", scenes)):
        assert {row["editor"] for row in result[key]} == set(sources)
        for row in result[key]:
            name = row["editor"]
            assert row["actions"]
            scene = scenes[name] if key == "authored_scene_evidence" else None
            replay = run_advanced_session(name, docs[name]["settings"], row["actions"],
                                          seed=scene["seed"] if scene else 0, scene=scene)
            assert row["gameplay_session_digest"] == replay["digest"]
            assert replay["configuration_digest"] == docs[name]["digest"]
            if scene:
                assert replay["scene_digest"] == row["scene_digest"] == scene["digest"]


def test_assembly_requires_real_replay_for_an_authored_scene(monkeypatch):
    original = assembly.verify_advanced_session

    def reject_scene(receipt, rules):
        return original(receipt, rules) and receipt["scene"] is None

    monkeypatch.setattr(assembly, "verify_advanced_session", reject_scene)
    with pytest.raises(assembly.AssemblyError, match="does not replay"):
        assembly.compile_system_assembly(
            "review", [make_editor_document("quest_director")],
            scenes=[make_advanced_scene("quest_director", seed=5)], authorized=True,
        )


def test_contact_cost_drives_actual_arena_stamina_and_changes_source_evidence():
    stamina = []
    digests = []
    for cost in (0, 9):
        doc = make_editor_document("sports", {"rules": "arena", "contact_cost": cost})
        proof = assembly.compile_system_assembly("match", [doc], authorized=True)
        digests.append(proof["advanced_runtime_evidence"][0]["gameplay_session_digest"])
        run = run_advanced_session("sports", doc["settings"], ["tackle"])
        stamina.append(run["state"]["stamina"])
    assert stamina[0] - stamina[1] == 9
    assert digests[0] != digests[1]


def test_app_editor_lists_and_plays_a_real_course(tmp_path, capsys):
    import json
    from skeleton.app.cli import run_app_cli

    assert run_app_cli(["editor", "list"]) == 0
    editors = json.loads(capsys.readouterr().out)["editors"]
    assert {item["id"] for item in editors} == set(ENGINES)
    assert all(len(spec["fields"]) == len({field["key"] for field in spec["fields"]}) for spec in editors)
    actions = tmp_path / "moves.json"
    actions.write_text('["run"]')
    assert run_app_cli(["editor", "play", "--editor", "parkour", "--actions", str(actions)]) == 0
    assert json.loads(capsys.readouterr().out)["digest"] == run_advanced_session("parkour", None, ["run"])["digest"]


@pytest.mark.parametrize("name", ["sports", "voxel", "parkour", "procedural_world", "dialogue", "npc_society", "ecosystem"])
def test_previous_source_needs_explicit_upgrade_and_fresh_review(name, tmp_path, capsys):
    import json
    from hashlib import sha256
    from skeleton.app.cli import run_app_cli
    from skeleton.ai.game_builder.system_editors import (
        _canonical, editor_spec, SCHEMA, SystemEditorError, validate_editor_document,
    )

    original = {f["key"]: f["default"] for f in editor_spec(name)["fields"][:5]}
    old = {"schema": SCHEMA, "editor": name, "settings": original}
    old["digest"] = sha256(_canonical(old).encode()).hexdigest()
    with pytest.raises(SystemEditorError):
        validate_editor_document(old)
    source = tmp_path / "previous.json"
    source.write_text(json.dumps(old))
    args = ["editor", "upgrade", "--document", str(source)]
    assert run_app_cli(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["review_required"] and not report["project_changed"]
    assert report["added_defaults"] and not set(original).intersection(report["added_defaults"])
    assert run_app_cli([*args, "--accept-defaults"]) == 0
    candidate = json.loads(capsys.readouterr().out)
    assert validate_editor_document(candidate) == report["candidate"]
    assert candidate["settings"] == {**original, **report["added_defaults"]}
    assert json.loads(source.read_text()) == old
    source.write_text(json.dumps({**old, "digest": "a" * 64}))
    assert run_app_cli([*args, "--accept-defaults"]) == 2
    assert not capsys.readouterr().out
