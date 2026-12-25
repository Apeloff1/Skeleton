"""Account storage can lose a primary during a local service restart."""
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from pymongo.errors import ServerSelectionTimeoutError

from routes import gameforge_auth as auth


def unavailable(*args, **kwargs):
    raise ServerSelectionTimeoutError("internal-data-host:27017")


@pytest.mark.parametrize("stage", ["sessions", "users", "login", "register"])
def test_temporary_account_failure_is_retryable_and_redacted(monkeypatch, stage):
    app = FastAPI()
    app.include_router(auth.router)
    monkeypatch.setattr(auth, "_secret", lambda: "test-only-key".ljust(48, "-"))
    token = auth.create_access_token(sub="player@example.org", role="viewer")
    monkeypatch.setattr(auth, "_sessions", lambda: SimpleNamespace(
        find_one=unavailable if stage == "sessions" else lambda _: None,
    ))
    monkeypatch.setattr(auth, "_users", lambda: SimpleNamespace(find_one=unavailable))
    monkeypatch.setattr(auth, "_authenticate_account", unavailable)
    monkeypatch.setattr(auth, "_register_account", unavailable)
    with TestClient(app) as client:
        if stage in ("sessions", "users"):
            response = client.get("/api/auth/me", headers={"Authorization": "Bearer " + token})
        else:
            response = client.post("/api/auth/" + stage, json={
                "email": "player@example.org", "password": "fixture-only-password-297!",
            })
        assert response.status_code == 503
        assert response.headers["retry-after"] == "3"
        assert "internal-data-host" not in response.text
        assert token not in response.text
