"""The authenticated studio previews local rules. Saving is a separate user action."""

from backend.tests.test_jeeves_project_notes import ROOT, notes  # noqa: F401
from backend.tests.test_private_memory_boundary import memory_boundary  # noqa: F401
from routes import game_studio_tools
from skeleton.jeeves.ecosystem import mechanics

PATH = "/api/game-studio-tools/mechanics"
PREVIEW = PATH + "/preview"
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
