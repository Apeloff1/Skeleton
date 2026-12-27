"""Authenticated Studio previews and exports. Neither writes a project note."""

import base64
import hashlib
import io
from threading import BoundedSemaphore
import zipfile

import pytest

from backend.tests.test_jeeves_project_notes import ROOT, notes  # noqa: F401
from backend.tests.test_private_memory_boundary import memory_boundary  # noqa: F401
from core.route_policy_catalog import default_route_domain_policy
from core.routes_registry import KNOWN_ROUTES_WITH_PREFIX, register_routes
from routes import game_studio_tools
from skeleton.jeeves.ecosystem import mechanics

PATH = "/api/game-studio-tools/mechanics"
PREVIEW = PATH + "/preview"
BUILD = PATH + "/build"
COMBAT = {"family": "combat", "variant": 20, "controls": {"attack": 35, "defense": 20, "power": 90}}


def test_mechanics_require_auth_and_leave_notes_alone_until_saved(notes):  # noqa: F811
    n = notes
    n.client.app.include_router(game_studio_tools.router, prefix="/api")
    assert n.client.get(PATH).status_code == 401
    assert n.client.post(PREVIEW, json=COMBAT).status_code == 401
    n.users["alice@example.test"]["role"] = "viewer"
    response = n.client.get(PATH, headers=n.owner)
    assert response.status_code == 200 and response.json() == mechanics.mechanic_catalog()
    preview = n.client.post(PREVIEW, json=COMBAT, headers=n.owner)
    assert preview.status_code == 200 and preview.json() == mechanics.mechanic_preview(**COMBAT)
    assert b"example.test" not in preview.content
    assert not n.store.rows
    n.vectors.query.assert_not_called()
    n.vectors.upsert.assert_not_called()
    n.users["alice@example.test"]["role"] = "editor"
    note = preview.json()["note"]
    saved = n.client.post(ROOT, json={**n.data, "context": note}, headers=n.owner)
    assert saved.status_code == 200 and saved.json()["indexed"]
    assert n.client.get(ROOT + "?pipeline=game-1", headers=n.owner).json()["items"][0]["context"] == note
    assert n.client.get(ROOT + "?pipeline=game-1", headers=n.other).json()["items"] == []
    n.users["alice@example.test"]["disabled"] = True
    assert n.client.post(PREVIEW, json=COMBAT, headers=n.owner).status_code == 401


def test_reject_invalid_and_unavailable_previews_before_any_write(notes, monkeypatch):  # noqa: F811
    n = notes
    n.client.app.include_router(game_studio_tools.router, prefix="/api")
    for patch in (
        {"family": "../os"}, {"family": "unknown"}, {"variant": 0}, {"variant": 21}, {"variant": True},
        {"variant": "1"}, {"controls": {}}, {"controls": {**COMBAT["controls"], "power": 101}},
        {"controls": {**COMBAT["controls"], "attack": True}}, {"controls": {**COMBAT["controls"], "power": 0.4}},
        {"project_id": "another-owner"}, {"text": "user text"}, {"controls": {"module": 1}},
    ):
        assert n.client.post(PREVIEW, json={**COMBAT, **patch}, headers=n.owner).status_code == 422

    def missing(*args):
        raise ImportError("internal path")

    monkeypatch.setattr(mechanics, "mechanic_preview", missing)
    response = n.client.post(PREVIEW, json=COMBAT, headers=n.owner)
    assert response.status_code == 503 and b"internal path" not in response.content
    assert not n.store.rows
    n.vectors.upsert.assert_not_called()


@pytest.fixture
def studio(notes):  # noqa: F811
    module = "routes.game_studio_tools"
    bindings = [entry for entry in KNOWN_ROUTES_WITH_PREFIX if entry[0] == module]
    report = register_routes(notes.client.app, bindings)
    assert report["mounted_paths"][module].count(BUILD) == 1
    admission = default_route_domain_policy().admit(BUILD, None)
    assert not admission.allowed and admission.domain == "studio"
    yield notes
    assert not notes.store.rows
    notes.vectors.query.assert_not_called()
    notes.vectors.upsert.assert_not_called()


def test_build_requires_current_editor_before_generation(studio):
    n = studio
    request = {**COMBAT, "genre": "platformer"}
    assert n.client.post(BUILD, json=request).status_code == 401
    assert n.client.get(BUILD, headers=n.owner).status_code == 405
    # Exercise live account permissions, including a downgrade under the same token.
    account = n.users["alice@example.test"]
    for changes, status in [
        ({"role": "viewer"}, 403),
        ({"role": "editor", "dev_mode": True}, 401),
        ({"role": "admin", "dev_mode": False, "disabled": True}, 401),
    ]:
        account.update(changes)
        assert n.client.post(BUILD, headers=n.owner, json=request).status_code == status


def test_build_rejects_unspecified_or_untrusted_material(studio):
    n = studio
    assert n.client.post(BUILD, json=COMBAT, headers=n.owner).status_code == 422
    for patch in [
        {"genre": "unknown"}, {"genre": None}, {"genre": ["platformer"]},
        {"path": "/tmp/project.godot"}, {"project_id": "unowned"}, {"brief": "a game"},
        {"user_id": "bob"}, {"preview": {}}, {"family": "../os"}, {"family": "unknown"},
        {"variant": True}, {"variant": "1"}, {"variant": 21},
        {"controls": {**COMBAT["controls"], "power": 101}},
        {"controls": {**COMBAT["controls"], "power": False}},
        {"controls": {"a" * 31: 1}}, {"controls": {"attack": 1}},
        {"family": "a11y", "variant": 1, "controls": {}},
    ]:
        request = {**COMBAT, "genre": "puzzle", **patch}
        assert n.client.post(BUILD, headers=n.owner, json=request).status_code == 422, patch


def test_build_capacity_and_failure_recovery(studio, monkeypatch):
    from skeleton.forge import mechanic_game

    request = {**COMBAT, "genre": "roguelike"}
    n = studio
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(game_studio_tools, "_build_slots", slots)
    with slots:
        assert n.client.post(BUILD, headers=n.other, json=request).status_code == 403
        busy = n.client.post(BUILD, headers=n.owner, json=request)
        assert busy.status_code == 429 and busy.headers["retry-after"] == "3"
        assert n.client.post(PREVIEW, headers=n.owner, json=COMBAT).status_code == 200

    def unavailable(*args):
        raise RuntimeError("private operator detail")

    with monkeypatch.context() as patch:
        for build in [
            unavailable,
            lambda *args: {"bytes": 512 * 1024 + 1},
            lambda *args: {"bytes": 1, "archive_base64": "A" * (700 * 1024)},
        ]:
            patch.setattr(mechanic_game, "build_mechanic_game", build)
            reply = n.client.post(BUILD, headers=n.owner, json=request)
            assert reply.status_code == 503
            assert "private operator detail" not in reply.text
    # The next request can reach Jeeves again after a failed build.
    assert n.client.post(BUILD, headers=n.owner, json={**request, "variant": 21}).status_code == 422


@pytest.mark.parametrize("genre", ["platformer", "top_down_shooter", "puzzle", "roguelike"])
def test_build_exact_mechanic_returns_a_readable_game_archive(studio, genre):
    n = studio
    if genre == "roguelike":
        n.users["alice@example.test"]["role"] = "admin"
    request = {**COMBAT, "genre": genre}
    response = n.client.post(BUILD, json=request, headers=n.owner)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert len(response.content) <= 700 * 1024 and b"example.test" not in response.content
    game = response.json()
    assert game["schema_version"] == "skeleton.jeeves.mechanic_game.v1"
    assert game["input"] == COMBAT and game["genre"] == genre
    assert game["preview"] == mechanics.mechanic_preview(**COMBAT)
    assert game["filename"] == f"jeeves-combat-20-{genre}.zip"
    assert 0 < len(game["effect"]) <= 200
    data = base64.b64decode(game["archive_base64"], validate=True)
    assert len(data) == game["bytes"] <= 512 * 1024
    assert hashlib.sha256(data).hexdigest() == game["archive_sha256"]
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.testzip() is None
        assert {"project.godot", "scripts/runtime/playable_game.gd", "PLAY.md"} <= set(archive.namelist())
        assert all(b"example.test" not in archive.read(name) for name in archive.namelist())
