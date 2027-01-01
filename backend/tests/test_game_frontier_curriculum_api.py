"""Jeeves' real catalog, lesson and authoring contracts through the HTTP boundary."""
from hashlib import sha256
from io import BytesIO
from unittest.mock import AsyncMock
from zipfile import ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core import game_frontier_authoring as forge
from core.game_learning import workspace
from core.game_studio_tools import studio_application_schemas
from routes import game_frontier_authoring, game_studio_tools
from routes.gameforge_auth import get_current_user
from skeleton.jeeves.game_studio_tools import OPERATIONS

LIBRARY = "/api/game-frontier-authoring"
CURRICULUM = LIBRARY + "/curriculum"
EXECUTE = "/api/game-studio-tools/execute"


@pytest.fixture
def session():
    user = {"tenant_id": "forge-team", "email": "author@example.test", "role": "viewer"}
    app = FastAPI()
    app.include_router(game_frontier_authoring.router, prefix="/api")
    app.include_router(game_studio_tools.router, prefix="/api")
    app.dependency_overrides[get_current_user] = lambda: user or None
    with TestClient(app) as client:
        yield client, user


def test_lesson_assessment_and_archive_share_actual_source(session):
    client, user = session
    catalog = client.get(CURRICULUM).json()
    assert len(catalog["curriculum_levels"]) == 7 and catalog["weight_promoted"] is False
    ref = client.get(CURRICULUM + "/book/epic/0").json()
    lesson = client.get(CURRICULUM + "/lesson/epic/0").json()
    assert ref == lesson["reference"]
    path = client.get(CURRICULUM + "/path/epic/0").json()
    assert path["target"] == ref["ref"] and len(path["modules"]) == 7
    work = client.get(CURRICULUM + "/worklist?generation=epic&index=0&sessions=2").json()
    assert len(work["tasks"]) == 2 and work["issued_jobs"] == 0
    result = client.post(CURRICULUM + "/assess/epic/0", json={"answers": ref["identity"]}).json()
    assert result["score"] == 1 and not result["weight_trained"] and not result["practical_preview_verified"]
    manifest = client.get(CURRICULUM + "/manifest/epic/0").json()
    archive = client.get(CURRICULUM + "/download/epic/0")
    assert archive.headers["x-content-sha256"] == sha256(archive.content).hexdigest()
    assert "no-store" in archive.headers["cache-control"]
    with ZipFile(BytesIO(archive.content)) as z:
        assert z.read(manifest["path"]) == manifest["markdown"].encode()
    book = {"generation": "epic", "index": 0}
    pair = client.post(CURRICULUM + "/download", json={"books": [book, dict(book, index=1)]})
    with ZipFile(BytesIO(pair.content)) as z:
        assert len([name for name in z.namelist() if name.endswith(".md")]) == 2
    assert client.post(CURRICULUM + "/download", json={"books": [book, book]}).status_code == 422
    assert client.get(CURRICULUM + "/book/epic/9000000000").status_code == 404
    assert client.get(CURRICULUM + "/worklist?generation=epic&sessions=17").status_code == 422
    user.clear()
    for route in ("", "/download/epic/0", "/path/epic/0", "/lesson/epic/0"):
        assert client.get(CURRICULUM + route).status_code == 401


@pytest.mark.parametrize("family", ["epic", "saga"])
def test_handbook_lookup_and_rank(session, family):
    client, _ = session
    prefix = LIBRARY + "/" + family + "-handbooks"
    index = client.get(prefix + "?limit=1").json()
    assert len(index["items"]) == 1
    identity = client.get(CURRICULUM + f"/book/{family}/0").json()["identity"]
    manual = client.get(prefix + "/" + "/".join(identity)).json()
    assert manual["markdown"]
    ranked = client.get(prefix + "/rank/" + "/".join(identity[:-1])).json()
    assert ranked["compared"] == len(ranked["items"]) == 10


def test_scoped_plan_honors_desktop_revision_and_no_implicit_write(session, monkeypatch):
    client, user = session
    operations = {op for op in OPERATIONS if op.startswith("game.studio.curriculum.") or op == "game.studio.book.manifest"}
    assert len(operations) == 11 and operations <= studio_application_schemas().keys()
    owner = AsyncMock(return_value={"id": "owned"})
    authority = AsyncMock(return_value=True)
    monkeypatch.setattr(workspace, "_project", owner)
    monkeypatch.setattr(workspace, "_input", AsyncMock(return_value={"input": True}))
    monkeypatch.setattr(workspace, "_authority", authority)
    doc = AsyncMock(return_value={"expected_version": 11, "source_sha256": "a" * 64})
    edit = AsyncMock()
    monkeypatch.setattr(forge, "document", doc)
    monkeypatch.setattr(forge, "edit", edit)
    fields = {"books": [{"generation": "epic", "index": 0}], "parameters": {},
              "expected_revision": 11, "expected_sha256": "a" * 64}

    def send(mode, payload):
        return client.post(EXECUTE, json={"operation": "game.studio.curriculum.automation." + mode,
                                          "project_id": "owned", "payload": payload})

    result = send("plan", fields).json()["result"]
    assert result["books"] == ["forgebook:epic:0"] and result["persisted"] is False
    owner.assert_awaited_once_with("owned", {"tenant_id": "forge-team", "owner_id": user["email"]})
    authority.assert_awaited_once()
    for change in ({"expected_revision": True}, {"expected_revision": 10},
                   {"expected_sha256": "b" * 64}, {"idempotency_key": "unused"}):
        assert send("plan", dict(fields, **change)).status_code == 422
    assert send("plan", {k: v for k, v in fields.items() if k != "expected_revision"}).status_code == 422
    assert send("commit", fields).status_code == 403
    user["role"] = "editor"
    assert send("commit", fields).status_code == 422
    edit.assert_not_awaited()
