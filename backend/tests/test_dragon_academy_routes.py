"""Dragon Academy product routes: real auth, tenant isolation and offline artifacts."""
from __future__ import annotations

import hashlib
import sqlite3

import pytest
from fastapi import HTTPException

from core.routes_registry import KNOWN_ROUTES
from routes import dragon_academy as route
from skeleton.ai.webcrawler.dragon_game_mechanics import Mechanic
from skeleton.ai.webcrawler.dragon_knowledge_promotion import PromotionDecision
from skeleton.ai.webcrawler.dragon_practice_lab import ApprovedLesson,DragonPracticeLab


def identity(email="alice@example.test", tenant="tenant-a"):
    return route._principal({"email":email,"tenant_id":tenant,"role":"viewer"})


def approved(owner):
    decision=PromotionDecision(
        "claim-physics", True, .99,"calibrated",None,(),
        hashlib.sha256(b"evidence").hexdigest(),
    )
    return ApprovedLesson(owner, "Gravity and collisions",decision,"a"*64,
        (Mechanic.MOVEMENT,Mechanic.PLATFORMING,Mechanic.PHYSICS),
        True,
    )


def test_registered_with_existing_auth_and_no_authority_mint_endpoints():
    assert ("routes.dragon_academy","router") in KNOWN_ROUTES
    paths={r.path for r in route.router.routes}
    assert "/api/dragon-academy/status" in paths
    assert "/api/dragon-academy/practice/run" in paths
    assert "/api/dragon-academy/practice/subscribe" in paths
    # Native Academy endpoints must not mint crawler-authoritative lessons
    # or progress. Dedicated /knowledge/.../review operations are legitimate,
    # but they must remain separately editor-gated and POST-only.
    forbidden_mint_segments = {"offer", "approve", "xp"}
    assert not any(
        forbidden_mint_segments.intersection(path.strip("/").split("/"))
        for path in paths
    )
    review_routes = {
        r.path: r for r in route.router.routes
        if {"review", "review-batch"}.intersection(r.path.strip("/").split("/"))
    }
    assert set(review_routes) == {
        "/api/dragon-academy/knowledge/candidates/{candidate_id}/review",
        "/api/dragon-academy/knowledge/candidates/{candidate_id}/review/resume",
        "/api/dragon-academy/knowledge/game-corpus/lead-graph/leads/{lead}/review",
        "/api/dragon-academy/knowledge/game-corpus/lead-graph/review-batch",
    }
    for candidate in review_routes.values():
        assert candidate.methods == {"POST"}
        assert any(
            dependency.call.__name__ == "get_current_user"
            for dependency in candidate.dependant.dependencies
        )
    assert '/api/dragon-academy/native/generate' in paths
    assert '/api/dragon-academy/native/targets' in paths


@pytest.mark.parametrize("user",[
    None,{},{"email":"foo@example.test","role":"viewer","dev_mode":True},
    {"email":"foo@example.test","role":"unknown"},
    {"email":"foo@example.test","tenant_id":"","role":"editor","disabled":True},
])
def test_missing_or_anonymous_principal_cannot_access_practice(user):
    with pytest.raises(HTTPException) as err:
        route._principal(user)
    assert err.value.status_code in (401,403)


def test_principal_is_tenant_scoped_and_not_request_controllable():
    assert identity()==identity()
    assert identity()!=identity("bob@example.test")
    assert identity()!=identity(tenant="tenant-b")
    assert len(identity())==64
    with pytest.raises(HTTPException):
        route._principal({"email":"alice@example.test","tenant_id":123,"role":"viewer"})


def test_storage_is_fail_closed(monkeypatch):
    monkeypatch.delenv("SKL_DRAGON_PRACTICE_DB_PATH",raising=False)
    with pytest.raises(HTTPException) as exc:
        route.academy_status(owner=identity())
    assert exc.value.status_code==503


def test_real_playable_artifact_is_only_returned_as_data(tmp_path,monkeypatch):
    db_path=tmp_path/"dragon-practice.sqlite"
    monkeypatch.setenv("SKL_DRAGON_PRACTICE_DB_PATH",str(db_path))
    owner=identity()
    with sqlite3.connect(db_path) as db:
        DragonPracticeLab(db).offer(approved(owner),authorized=True,now=10)
    first=route.academy_status(owner=owner)
    assert first["progress"]["xp"]==30
    assert first["progress"]["level"]==1
    assert first["attempts"]==[]
    result=route.run_practice(route.RunPracticeRequest(max_demos=2),owner=owner)
    assert len(result["created"])==2
    assert result["progress"]["demos_built"]==2
    assert result["progress"]["xp"]==30  # generating alone never gains XP
    demo=result["created"][0]
    artifact=route.practice_artifact(demo["attempt_id"],owner=owner)
    assert artifact["sandbox_required"] is True
    assert artifact["sha256"]==demo["artifact_digest"]
    assert hashlib.sha256(artifact["html"].encode()).hexdigest()==artifact["sha256"]
    assert "<canvas" in artifact["html"]
    assert 'data-key="KeyA"' in artifact["html"]
    with pytest.raises(HTTPException) as denied:
        route.practice_artifact(demo["attempt_id"],owner=identity("bob@example.test"))
    assert denied.value.status_code==404
    second=route.academy_status(owner=owner)
    assert second["progress"]["demo_attempts"]==2


def test_subscription_requires_explicit_confirm_and_stops(tmp_path,monkeypatch):
    monkeypatch.setenv("SKL_DRAGON_PRACTICE_DB_PATH",str(tmp_path/"academy.sqlite"))
    owner=identity()
    with pytest.raises(HTTPException) as missing:
        route.subscribe_practice(route.SubscribeRequest(approved=False),owner=owner)
    assert missing.value.status_code==403
    sub=route.subscribe_practice(route.SubscribeRequest(
        approved=True,hours=24,max_ticks=3,demos_per_tick=2),owner=owner)
    assert sub["subscription"]["enabled"]
    assert sub["subscription"]["remaining_ticks"]==3
    stopped=route.stop_practice(owner=owner)
    assert not stopped["subscription"]["enabled"]
    assert stopped["progress"]["xp"]==0
    with sqlite3.connect(tmp_path/"academy.sqlite") as db:
        lab=DragonPracticeLab(db)
        original=lab.offer(approved(owner),authorized=True,now=9)
    stop_again=route.stop_practice(owner=owner)
    assert stop_again["progress"]["verified_lessons"]==1
    revoked=route.revoke_practice(owner=owner)
    assert not revoked["subscription"]["enabled"]
    assert route.run_practice(route.RunPracticeRequest(max_demos=2),owner=owner)["created"]==[]
    with sqlite3.connect(tmp_path/"academy.sqlite") as db:
        lab=DragonPracticeLab(db)
        assert lab.offer(approved(owner),authorized=True,now=12)==original
    # Regranting the same reviewed claim does not double XP.
    assert route.academy_status(owner=owner)["progress"]["xp"]==30
    with pytest.raises(HTTPException) as not_found:
        route.practice_artifact("b"*64,owner=owner)
    assert not_found.value.status_code==404


def test_native_console_source_is_downloadable_by_authenticated_owner_only(
    tmp_path,monkeypatch,
):
    from zipfile import ZipFile
    from io import BytesIO
    monkeypatch.setenv("SKL_DRAGON_PRACTICE_DB_PATH",str(tmp_path/"native.sqlite"))
    owner=identity("alice@example.test")
    with sqlite3.connect(tmp_path/"native.sqlite") as db:
        DragonPracticeLab(db).offer(approved(owner),authorized=True,now=2)
    targets=route.native_targets(owner=owner)
    assert len(targets["targets"])>=45
    assert any(t["id"]=="game_boy" for t in targets["targets"])
    created=route.generate_native(route.NativeGenerateRequest(
        target_id="game_boy",style="arcade_score_attack"),owner=owner)
    item=created["created_native"]
    assert item["state"]=="source_generated"
    assert created["progress"]["xp"]==30
    response=route.native_archive(item["attempt_id"],owner=owner)
    assert response.media_type=="application/zip"
    with ZipFile(BytesIO(response.body)) as z:
        assert "src/main.asm" in z.namelist()
        assert "Makefile" in z.namelist()
        assert "dragon-native-manifest.json" in z.namelist()
        assert "rgbasm" in z.read("Makefile").decode()
    assert hashlib.sha256(response.body).hexdigest()==response.headers["x-content-sha256"]
    with pytest.raises(HTTPException) as denied:
        route.native_archive(item["attempt_id"],owner=identity("bob@example.test"))
    assert denied.value.status_code==404
    with pytest.raises(HTTPException) as denied_sdk:
        route.generate_native(route.NativeGenerateRequest(
            target_id="xbox_series",style="racing"),owner=owner)
    assert denied_sdk.value.status_code==403

def test_new_subscriptions_produce_native_projects_not_html(
    tmp_path,monkeypatch,
):
    from skeleton.ai.webcrawler.dragon_practice_cycles import DragonPracticeCycles
    monkeypatch.setenv("SKL_DRAGON_PRACTICE_DB_PATH",str(tmp_path/"native.sqlite"))
    owner=identity()
    with sqlite3.connect(tmp_path/"native.sqlite") as db:
        parent=DragonPracticeLab(db)
        parent.offer(approved(owner),authorized=True,now=3)
    scheduled=route.subscribe_practice(route.SubscribeRequest(
        approved=True,max_ticks=2,demos_per_tick=2,native_target="game_boy"),
        owner=owner)
    assert scheduled["subscription"]["generation_mode"]=="native"
    with sqlite3.connect(tmp_path/"native.sqlite") as db:
        parent=DragonPracticeLab(db)
        cycles=DragonPracticeCycles(db,parent)
        emitted=cycles.pulse(owner,authorized=True,now=scheduled["subscription"]["next_due"])
    assert emitted and emitted[0].target_id=="game_boy"
    snapshot=route.academy_status(owner=owner)
    assert snapshot["native_attempts"] and snapshot["attempts"]==[]
    assert snapshot["progress"]["xp"]==30


def test_native_build_evidence_route_never_allows_browser_to_mint_builds(
    tmp_path,monkeypatch,
):
    from skeleton.ai.webcrawler.dragon_native_practice import DragonNativePracticeLab
    from skeleton.ai.webcrawler.dragon_build_evidence import DragonBuildEvidence
    path=tmp_path/"builds.sqlite"
    monkeypatch.setenv("SKL_DRAGON_PRACTICE_DB_PATH",str(path))
    monkeypatch.delenv("SKL_DRAGON_BUILD_SIGNING_KEY_HEX",raising=False)
    owner=identity()
    with sqlite3.connect(path) as db:
        parent=DragonPracticeLab(db)
        parent.offer(approved(owner),authorized=True,now=1)
        native=DragonNativePracticeLab(db,parent)
        attempt=native.generate(owner,target_id="nes",style="arcade_score_attack",
                                authorized=True,consent=True,now=2)
        key=bytes.fromhex("ab"*32)
        signer=DragonBuildEvidence(db,native,private_signing_key=key)
        fixture=bytearray(16+32768+8192)
        fixture[:6]=b"NES\x1a\x02\x01"
        signer.attest_rom(owner,attempt.attempt_id,bytes(fixture),
                          toolchain="cc65",trusted_worker=True,
                          authorized=True,now=3)
    with pytest.raises(HTTPException) as not_ready:
        route.native_build_evidence(owner=owner)
    assert not_ready.value.status_code==503
    monkeypatch.setenv("SKL_DRAGON_BUILD_SIGNING_KEY_HEX","ab"*32)
    result=route.native_build_evidence(owner=owner)
    assert result["ok"] and len(result["receipts"])==1
    assert result["receipts"][0]["source_digest"]==attempt.source_digest
    assert "not executed gameplay" in result["claim_boundary"]
    assert route.native_build_evidence(owner=identity("other@example.test"))["receipts"]==[]
    paths={r.path for r in route.router.routes}
    assert "/api/dragon-academy/native/evidence" in paths
    assert not any("attest" in x or "mint-build" in x for x in paths)


def test_native_curriculum_backend_is_consent_bound_and_owner_scoped(
    tmp_path,monkeypatch,
):
    path=tmp_path/"curriculum.sqlite"
    monkeypatch.setenv("SKL_DRAGON_PRACTICE_DB_PATH",str(path))
    monkeypatch.delenv("SKL_DRAGON_BUILD_SIGNING_KEY_HEX",raising=False)
    owner=identity()
    with sqlite3.connect(path) as db:
        parent=DragonPracticeLab(db)
        parent.offer(approved(owner),authorized=True,now=1)
    before=route.native_curriculum(owner=owner)
    assert before["ok"] and before["curriculum_level"]==1
    assert before["next_recommendation"]["target"]=="game_boy"
    with pytest.raises(HTTPException) as denied:
        route.native_curriculum_generate(route.CurriculumGenerateRequest(
            approved=False),owner=owner)
    assert denied.value.status_code==403
    accepted=route.native_curriculum_generate(route.CurriculumGenerateRequest(
        approved=True),owner=owner)
    assert accepted["created_native"]["target_id"]=="game_boy"
    assert accepted["curriculum"]["native_source_attempts"]==1
    assert accepted["progress"]["xp"]==30
    assert route.native_curriculum(owner=identity("another@example.test"))[
        "native_source_attempts"]==0
    paths={item.path for item in route.router.routes}
    assert "/api/dragon-academy/native/curriculum" in paths
    assert "/api/dragon-academy/native/curriculum/generate" in paths


def test_adaptive_practice_subscriptions_preserve_opt_in_and_finite_ticks(
    tmp_path,monkeypatch,
):
    from skeleton.ai.webcrawler.dragon_practice_cycles import DragonPracticeCycles
    monkeypatch.setenv("SKL_DRAGON_PRACTICE_DB_PATH",str(tmp_path/"adaptive.sqlite"))
    monkeypatch.delenv("SKL_DRAGON_BUILD_SIGNING_KEY_HEX",raising=False)
    owner=identity()
    with sqlite3.connect(tmp_path/"adaptive.sqlite") as db:
        DragonPracticeLab(db).offer(approved(owner),authorized=True,now=1)
    subscription=route.subscribe_practice(route.SubscribeRequest(
        approved=True,adaptive=True,max_ticks=2,demos_per_tick=1),owner=owner)
    assert subscription["subscription"]["generation_mode"]=="curriculum"
    with sqlite3.connect(tmp_path/"adaptive.sqlite") as db:
        lab=DragonPracticeLab(db)
        cycles=DragonPracticeCycles(db,lab)
        created=cycles.pulse(
            owner,authorized=True,now=subscription["subscription"]["next_due"])
    assert len(created)==1
    assert created[0].target_id=="game_boy"
    assert route.academy_status(owner=owner)["native_attempts"]



def test_creator_source_bundle_auth_requires_editor_and_no_dev_bypass():
    for user in (
        None,
        {"email": "a@example.test", "role": "editor", "dev_mode": True},
        {"email": "a@example.test", "role": "viewer"},
    ):
        with pytest.raises(HTTPException) as denied:
            route._native_source_editor(user)
        assert denied.value.status_code in (401, 403)
    good = {"email": "maker@example.test", "tenant_id": "studio-x", "role": "editor"}
    assert route._native_source_editor(good) == route._principal(good)


def test_creator_bundle_emits_real_native_source_without_build_or_database():
    from io import BytesIO
    from zipfile import ZipFile
    from skeleton.ai.webcrawler.dragon_native_production import verify_source_bundle

    owner = identity()
    catalog = route.native_production_capabilities(owner=owner)
    assert catalog["ok"]
    assert any(x["id"] == "game_boy" and x["native_source_emitter"]
               for x in catalog["targets"])
    assert all("certificate" not in str(x.get("claims", "")).lower()
               for x in catalog["targets"])

    body = route.NativeProductionSourceRequest(
        title="Original Lunar Drifter",
        style="arcade_score_attack", targets=["game_boy", "nes"],
        original_work_attested=True, approved=True,
    )
    response = route.native_production_source_bundle(body, owner=owner)
    assert response.media_type == "application/zip"
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-dragon-claim"] == "source-only-not-a-compiled-game"
    assert hashlib.sha256(response.body).hexdigest() == response.headers["x-content-sha256"]
    audit = verify_source_bundle(response.body)
    assert audit["status"] == "verified_source_bundle"
    assert audit["target_count"] == 2
    with ZipFile(BytesIO(response.body)) as payload:
        assert "production-index.json" in payload.namelist()
        assert sum(x.startswith("releases/dragon-") for x in payload.namelist()) == 2


def test_creator_bundle_fail_closed_on_rights_and_unimplemented_platform():
    owner = identity()
    no_rights = route.NativeProductionSourceRequest(
        title="Original Lantern", style="arcade_score_attack",
        targets=["game_boy"], original_work_attested=False, approved=True,
    )
    with pytest.raises(HTTPException) as denied:
        route.native_production_source_bundle(no_rights, owner=owner)
    assert denied.value.status_code == 403

    unsupported = route.NativeProductionSourceRequest(
        title="Original Lantern", style="arcade_score_attack",
        targets=["ps5"], original_work_attested=True, approved=True,
    )
    with pytest.raises(HTTPException) as denied:
        route.native_production_source_bundle(unsupported, owner=owner)
    assert denied.value.status_code == 422

    no_publication = route.NativeProductionSourceRequest(
        title="Original Lantern", style="arcade_score_attack",
        targets=["game_boy"], original_work_attested=True, approved=False,
    )
    with pytest.raises(HTTPException) as denied:
        route.native_production_source_bundle(no_publication, owner=owner)
    assert denied.value.status_code == 403



@pytest.mark.parametrize("changes", [
    {"approved": 1},
    {"approved": "true"},
    {"original_work_attested": 1},
    {"original_work_attested": "yes"},
    {"seed": True},
    {"seed": "1"},
    {"compile_roms": True},
    {"allow_licensed_sdk": True},
    {"targets": ["game_boy"] * 4},
])
def test_native_creator_request_rejects_coerced_authority_and_extra_fields(changes):
    from pydantic import ValidationError
    payload = {
        "title": "Original River Quest",
        "style": "arcade_score_attack",
        "targets": ["game_boy"],
        "original_work_attested": True,
        "approved": True,
    }
    payload.update(changes)
    with pytest.raises(ValidationError):
        route.NativeProductionSourceRequest(**payload)



def test_native_creator_portable_design_is_downloaded_as_original_native_source():
    from zipfile import ZipFile
    from io import BytesIO
    import json
    from skeleton.ai.webcrawler.dragon_native_production import verify_source_bundle

    approved = route.NativeProductionSourceRequest(
        title="Original Galaxy Puzzle", style="arcade_score_attack",
        targets=["game_boy", "pc_linux"],
        original_work_attested=True, approved=True, seed=337,
        portable_design=route.NativeProductionDesignBody(
            palette="modern_neon", hero="astronaut", quest_theme="space",
            difficulty=8, stages=6, candidates=13,
        ),
    )
    response = route.native_production_source_bundle(approved, owner=identity())
    assert verify_source_bundle(response.body)["target_count"] == 2
    with ZipFile(BytesIO(response.body)) as archive:
        manifest = json.loads(archive.read("production-index.json"))
        assert manifest["target_count"] == 2
        assert all(item["port_profile_digest"] for item in manifest["entries"])
        for zip_name in archive.namelist():
            if not zip_name.startswith("releases/"):
                continue
            with ZipFile(BytesIO(archive.read(zip_name))) as nested:
                receipt = json.loads(nested.read("release-receipt.json"))
                assert receipt["port_plan"]["production_seed"] == 337
                assert receipt["port_plan"]["portable_profile"]["hero"] == "astronaut"
                assert receipt["evidence"] == "source_generated"


@pytest.mark.parametrize("fields", [
    {"portable_design": {"difficulty": 11}},
    {"portable_design": {"difficulty": True}},
    {"portable_design": {"stages": "4"}},
    {"portable_design": {"candidates": 25}},
    {"portable_design": {"hero": "hatchling", "private_script": "import os"}},
])
def test_portable_creator_api_does_not_coerce_or_execute_design(fields):
    from pydantic import ValidationError
    data = {
        "title": "Original Homebrew", "style": "arcade_score_attack",
        "targets": ["game_boy"], "approved": True, "original_work_attested": True,
    }
    data.update(fields)
    with pytest.raises(ValidationError):
        route.NativeProductionSourceRequest(**data)



def test_authenticated_creator_preview_is_read_only_and_exposes_hardware_degradations(
    monkeypatch,
):
    from skeleton.ai.webcrawler import dragon_native_production as production
    def fail_if_emitted(**kwargs):
        raise AssertionError("source emitter must never execute during preview")
    monkeypatch.setattr(production, "render_native_project", fail_if_emitted)
    body = route.NativeProductionSourceRequest(
        title="Original Trail Quest", style="arcade_score_attack",
        targets=["game_boy", "pc_linux"], approved=False,
        original_work_attested=True,
        portable_design=route.NativeProductionDesignBody(
            palette="modern_neon", hero="explorer",
            stages=6, candidates=12, difficulty=7,
        ),
    )
    result = route.native_production_preview(body, owner=identity())
    assert result["ok"]
    assert result["status"] == "source_ready"
    assert result["can_export_sources"]
    assert result["evidence"] == "none"
    assert result["candidate_count"] == 2
    rows = {item["target"]: item for item in result["targets"]}
    assert rows["game_boy"]["target_stages"] == 1
    assert rows["game_boy"]["target_palette"] == "handheld"
    assert rows["pc_linux"]["target_stages"] == 6
    assert not rows["pc_linux"]["adaptations"]


def test_native_creator_preview_cannot_bypass_original_rights_declaration():
    body = route.NativeProductionSourceRequest(
        title="Original Trail Quest", style="arcade_score_attack",
        targets=["game_boy"], approved=False, original_work_attested=False,
    )
    with pytest.raises(HTTPException) as denied:
        route.native_production_preview(body, owner=identity())
    assert denied.value.status_code == 403


def test_native_creator_preview_discloses_blocked_licensed_sdk():
    body = route.NativeProductionSourceRequest(
        title="Original Trail Quest", style="arcade_score_attack",
        targets=["game_boy", "ps5"], approved=False,
        original_work_attested=True,
    )
    report = route.native_production_preview(body, owner=identity())
    assert not report["can_export_sources"]
    assert {t["target"]: t["state"] for t in report["targets"]} == {
        "game_boy": "source_ready",
        "ps5": "blocked",
    }
    assert "no generated code" in report["claim_boundary"]



@pytest.mark.parametrize("hero,theme,palette", [
    ("hatchling", "crystals", "dmg_green"),
    ("robot", "clockwork", "modern_neon"),
    ("astronaut", "space", "vga_dusk"),
    ("pilot", "volcano", "handheld"),
    ("explorer", "forest", "cga"),
    ("knight", "ice", "crt_arcade"),
])
def test_original_native_2bpp_pixel_preview_matches_real_emitter(hero, theme, palette):
    from skeleton.ai.webcrawler.dragon_native_artforge import original_tiles
    req = route.NativeProductionPixelArtPreview(
        hero=hero, quest_theme=theme, palette=palette,
        seed=41, target="game_boy",
    )
    result = route.native_production_art_preview(req, owner=identity())
    assert result["ok"] and result["hero"] == hero
    assert result["target"] == "game_boy"
    assert len(result["frames"]) == 4
    expected = original_tiles(
        hero=hero, theme=theme, seed=41,
        palette=result["applied_palette"],
    )
    assert result["frames"]["hero"] == expected["dragon"]
    assert result["frames"]["collectible"] == expected["star"]
    assert len(result["gb_tiles_sha256"]) == 64
    assert all(set("".join(frame)) <= set("0123")
               for frame in result["frames"].values())
    assert "not certified" in result["claim_boundary"]


@pytest.mark.parametrize("changes", [
    {"target": "ps5"},
    {"target": "../../local"},
    {"hero": "third_party_famous_character"},
    {"quest_theme": "game_franchise"},
    {"palette": "unknown_video_palette"},
])
def test_original_pixel_preview_denies_nonexistent_or_unlicensed_assets(changes):
    req = route.NativeProductionPixelArtPreview(**changes)
    with pytest.raises(HTTPException) as denied:
        route.native_production_art_preview(req, owner=identity())
    assert denied.value.status_code == 422


@pytest.mark.parametrize("fields", [
    {"seed": True},
    {"seed": "42"},
    {"seed": -1},
    {"hero": "robot", "custom_rom_path": "third_party.gb"},
])
def test_original_pixel_preview_is_strictly_typed_and_has_no_unsafe_inputs(fields):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        route.NativeProductionPixelArtPreview(**fields)



def test_original_puzzle_creator_can_explicitly_request_solver_proven_new_stages():
    from zipfile import ZipFile
    from io import BytesIO
    import json
    from skeleton.ai.webcrawler.dragon_native_production import verify_source_bundle
    spec = route.NativeProductionSourceRequest(
        title="Original Clockwork Crate Labyrinth",
        style="fixed_screen_puzzle", targets=["pc_linux"],
        seed=1977, original_work_attested=True, approved=True,
        portable_design=route.NativeProductionDesignBody(
            palette="vga_dusk", hero="explorer",
            quest_theme="clockwork", stages=2,
            candidates=4, difficulty=7, procedural_levels=True,
        ),
    )
    preview = route.native_production_preview(spec, owner=identity())
    assert preview["can_export_sources"]
    released = route.native_production_source_bundle(spec, owner=identity())
    assert verify_source_bundle(released.body)["target_count"] == 1
    with ZipFile(BytesIO(released.body)) as archive:
        inner = next(name for name in archive.namelist() if name.startswith("releases/"))
        with ZipFile(BytesIO(archive.read(inner))) as project:
            proof = json.loads(project.read("source/dragon-puzzle-proof.json"))
            assert proof["stages"] == 2 and proof["procedural"] is True


@pytest.mark.parametrize("bad", [
    {"procedural_levels": "true"},
    {"procedural_levels": 1},
    {"procedural_levels": []},
])
def test_original_creator_procedural_option_rejects_coerced_input(bad):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        route.NativeProductionDesignBody(**bad)



def test_original_game_board_editor_validates_user_drawn_source_before_compilation():
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    from skeleton.ai.webcrawler.dragon_native_puzzle_authoring import validate_authored_levels
    boards=[list(BASE_LEVELS[0]),list(BASE_LEVELS[2])]
    payload=route.NativePuzzleGridValidationRequest(levels=boards)
    result=route.native_production_validate_puzzle(payload,owner=identity())
    assert result["ok"] and result["total_stages"]==2
    assert len(result["digest"])==64
    assert all(row["shortest_moves"]>0 for row in result["stages"])
    assert all(set(row["shortest_solution"])<=set("wasd") and
               len(row["shortest_solution"])==row["shortest_moves"]
               for row in result["stages"])
    assert all(row["shortest_moves"]<=400 for row in result["stages"])
    assert result["digest"]==validate_authored_levels(
        tuple(tuple(x) for x in boards)).digest


def test_starter_level_api_produces_real_solvable_non_duplicate_boards():
    from skeleton.ai.webcrawler.dragon_native_puzzle_authoring import parse_authored_document
    response=route.native_production_puzzle_starter(stages=6,owner=identity())
    assert response["ok"]
    original={k:v for k,v in response.items() if k!="ok"}
    parsed=parse_authored_document(original)
    assert len(parsed.levels)==6
    assert len(set(row.layout_sha256 for row in parsed.levels))==6


def test_user_authored_source_export_uses_exact_requested_original_grid():
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    from skeleton.ai.webcrawler.dragon_native_production import verify_source_bundle
    from zipfile import ZipFile
    from io import BytesIO
    import json
    body=route.NativeProductionSourceRequest(
        title="Original User Level Campaign",
        style="fixed_screen_puzzle",
        targets=["pc_linux"], seed=19,
        approved=True,original_work_attested=True,
        portable_design=route.NativeProductionDesignBody(stages=2),
        authored_puzzles=[list(BASE_LEVELS[0]),list(BASE_LEVELS[3])],
    )
    result=route.native_production_source_bundle(body,owner=identity())
    assert verify_source_bundle(result.body)["target_count"]==1
    with ZipFile(BytesIO(result.body)) as outer:
        zipname=next(x for x in outer.namelist() if x.startswith("releases/"))
        with ZipFile(BytesIO(outer.read(zipname))) as native:
            proof=json.loads(native.read("source/dragon-puzzle-proof.json"))
            assert proof["authored_level_rows"]==[
                list(BASE_LEVELS[0]),list(BASE_LEVELS[3])]
            assert proof["authoring_mode"]=="authored"


@pytest.mark.parametrize("bad",[
    {"levels":[["#"]*10]},
    {"levels":[["."*12]*11]},
    {"levels":[["x"*12]*10]},
    {"levels":[["@"*12]*10]},
    {"levels":[["."*12]*10]*9},
])
def test_native_original_level_editor_rejects_malformed_or_unbounded_canvas(bad):
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        route.NativePuzzleGridValidationRequest(**bad)



@pytest.mark.parametrize("endpoint",[
    "/api/dragon-academy/native/production/puzzle/validate",
    "/api/dragon-academy/native/production/puzzle/starter",
])
def test_original_puzzle_cpu_budgets_are_editor_only(endpoint):
    """Authenticated viewers cannot trigger expensive exact BFS source design."""
    selected=next(x for x in route.router.routes if x.path==endpoint)
    assert any(item.call is route._native_source_editor
               for item in selected.dependant.dependencies)
    visitor={"email":"guest@example.test","tenant_id":"tenant-a","role":"viewer"}
    with pytest.raises(HTTPException) as denied:
        route._native_source_editor(visitor)
    assert denied.value.status_code==403
    editor={"email":"maker@example.test","tenant_id":"tenant-a","role":"editor"}
    assert len(route._native_source_editor(editor))==64



def test_editor_shortest_solution_sequence_completes_original_game_in_independent_physics():
    """Creator walkthrough comes from exact BFS and is a real playable route."""
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    from skeleton.ai.webcrawler.dragon_native_puzzle_trace import simulate_grid
    from skeleton.ai.webcrawler.dragon_native_puzzle_authoring import preview_authored_levels
    boards=(BASE_LEVELS[0],BASE_LEVELS[3])
    approved=preview_authored_levels(boards)
    assert approved["total_stages"]==len(boards)
    for index,record in enumerate(approved["stages"]):
        moves=record["shortest_solution"]
        assert moves and len(moves)==record["shortest_moves"]
        simulated=simulate_grid(boards[index],moves,level=index+1)
        assert simulated.solved
        assert simulated.moves==record["shortest_moves"]
        assert simulated.pushes>=1



def test_live_editor_hint_solves_actual_modified_game_state_not_only_first_move():
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    from skeleton.ai.webcrawler.dragon_native_puzzle_trace import simulate_grid
    world=BASE_LEVELS[0]
    played=simulate_grid(world,"d")
    question=route.NativePuzzleCurrentHintRequest(
        rows=list(world),player=played.player,crates=list(played.crates))
    result=route.native_production_current_puzzle_hint(question,owner=identity())
    assert result["ok"]
    assert result["schema"]=="skeleton.ai.dragon.original_puzzle_current_hint.v1"
    assert result["remaining_moves"]==len(result["shortest_route"])
    assert result["next_move"]==result["shortest_route"][0]
    assert set(result["shortest_route"])<=set("wasd")
    completed=simulate_grid(world,"d"+result["shortest_route"])
    assert completed.solved
    assert result["solved"] is False
    terminal=route.NativePuzzleCurrentHintRequest(
        rows=list(world),player=completed.player,crates=list(completed.crates))
    done=route.native_production_current_puzzle_hint(terminal,owner=identity())
    assert done["solved"] is True
    assert done["remaining_moves"]==0
    assert done["next_move"] is None


@pytest.mark.parametrize("bad", [
    {"player":-1,"crates":[52]},
    {"player":120,"crates":[52]},
    {"player":True,"crates":[52]},
    {"player":43,"crates":[]},
    {"player":43,"crates":[52,53,54,55]},
    {"player":43,"crates":["52"]},
])
def test_live_editor_hint_rejects_malformed_current_player_and_crate_inputs(bad):
    from pydantic import ValidationError
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    with pytest.raises(ValidationError):
        route.NativePuzzleCurrentHintRequest(rows=list(BASE_LEVELS[0]),**bad)


def test_live_hint_denies_overlapping_or_unreachable_original_grid_state():
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    from fastapi import HTTPException
    board=list(BASE_LEVELS[0])
    for player,crates in [(0,[65]),(52,[52]),(52,[0])]:
        request=route.NativePuzzleCurrentHintRequest(
            rows=board,player=player,crates=crates)
        with pytest.raises(HTTPException) as denied:
            route.native_production_current_puzzle_hint(request,owner=identity())
        assert denied.value.status_code==422


def test_original_live_hint_cpu_entry_is_creator_role_protected():
    current=next(x for x in route.router.routes if x.path==
                 "/api/dragon-academy/native/production/puzzle/current-hint")
    assert any(dep.call is route._native_source_editor
               for dep in current.dependant.dependencies)



def test_original_campaign_api_builds_real_multistage_forks_and_solver_diversity():
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    from skeleton.ai.webcrawler.dragon_native_campaign_paths import verify_graph_report
    from skeleton.ai.webcrawler.dragon_native_multipath import verify_route_report
    from skeleton.ai.webcrawler.dragon_native_challenge_director import SCHEMA
    args=route.NativeOriginalCampaignAnalysisRequest(
        levels=[list(x) for x in BASE_LEVELS],
        mode="branching",challenge_profile="spicy",route_budget=1500,
    )
    result=route.native_production_analyze_campaign(args,owner=identity())
    assert result["ok"]
    assert result["schema"]=="skeleton.ai.dragon.native_campaign_design_preview.v1"
    assert len(result["stages"])==4
    graph=verify_graph_report(result["chapter_paths"])
    assert graph.ending_count==2 and graph.choice_nodes>=1
    assert len(graph.complete_routes)>=2
    assert result["challenge"]["schema"]==SCHEMA
    assert result["challenge"]["profile"]=="spicy"
    assert result["challenge"]["has_player_observations"] is False
    for index,stage in enumerate(result["stages"]):
        assert stage["stage"]==index+1
        # Direct Python and HTTP JSON callers see the identical documented
        # array contract; tuple-shaped internal dataclasses cannot leak here.
        assert isinstance(stage["routes"]["routes"],list)
        # Direct Python invocation must expose the same JSON-compatible shape
        # as HTTP serialization. Tuple-only reports cannot be replayed by the
        # independent verifier even when their paths are real.
        assert isinstance(stage["routes"]["routes"], list)
        proof=verify_route_report(BASE_LEVELS[index],stage["routes"])
        assert proof["routes"]>=1
    assert "no human" in result["claim"]


@pytest.mark.parametrize("bad",[
    {"mode":"nonlinear_forever"},
    {"challenge_profile":"sadistic"},
    {"route_budget":False},
    {"route_budget":1000000},
])
def test_original_campaign_preview_rejects_unbounded_game_or_coercible_choices(bad):
    from pydantic import ValidationError
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    with pytest.raises(ValidationError):
        route.NativeOriginalCampaignAnalysisRequest(
            levels=[list(BASE_LEVELS[0])],**bad)


def test_original_campaigned_multisolver_and_challenge_editor_routes_are_role_guarded():
    for path in (
        "/api/dragon-academy/native/production/puzzle/multiple-routes",
        "/api/dragon-academy/native/production/puzzle/campaign/analyze",
    ):
        selected=next(x for x in route.router.routes if x.path==path)
        assert any(item.call is route._native_source_editor
                   for item in selected.dependant.dependencies)


def test_original_campaign_does_not_invent_branch_choices_for_two_stages():
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    args=route.NativeOriginalCampaignAnalysisRequest(
        levels=[list(BASE_LEVELS[0]),list(BASE_LEVELS[1])],
        mode="branching",route_budget=1000,
    )
    report=route.native_production_analyze_campaign(args,owner=identity())
    assert report["chapter_paths"]["ending_count"]==1
    assert report["chapter_paths"]["choice_nodes"]==0
    assert len(report["chapter_paths"]["complete_routes"])==1


def test_standalone_original_routes_round_trip_through_independent_verifier():
    from skeleton.ai.webcrawler.dragon_native_puzzle import BASE_LEVELS
    from skeleton.ai.webcrawler.dragon_native_multipath import verify_route_report

    board = BASE_LEVELS[0]
    request = route.NativeRouteAnalysisRequest(
        rows=list(board), max_routes=4, search_budget=4000,
    )
    report = route.native_production_multiple_routes(request, owner=identity())
    assert report["ok"] is True
    assert isinstance(report["routes"], list)
    assert report["routes"]
    verified = verify_route_report(board, report)
    assert verified["status"] == "original_routes_replayed"
    assert verified["routes"] == len(report["routes"])
