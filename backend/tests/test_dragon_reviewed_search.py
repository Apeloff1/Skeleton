"""Dragon reviewed search against real JWT auth, offline captures and SQLite.

Only the transport and Mongo lookups use in-process fixtures. No external site
or role provider is contacted. CrawlRun, source witnesses, review, search,
practice discovery and the current-use checks run with their actual owners.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import sqlite3
import secrets
import time
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core import dragon_runtime as runtime
from core.dragon_checkpoint_replica import checkpoint_fields
from core.dragon_crawler import DragonCrawlerApplication, authenticated_scope
from core.game_learning import GameLearningError
from routes import dragon_academy, gameforge_auth
from skeleton.ai.game_builder.reviewed_knowledge import KnowledgeError
from skeleton.ai.webcrawler.core import FetchResponse
from skeleton.ai.webcrawler.operations import CrawlRequest, CrawlRun

ROOT = "/api/dragon-academy/knowledge"
QUOTE = "🪁 Windcatchers rise above the windcatchers on the terrace."
EDITOR = {"email": "reviewer@example.com", "role": "editor", "tenant_id": "team-a"}


class LocalPages:
    timeout_seconds = 1

    def fetch_once(self, url, *, user_agent, max_bytes):
        pages = {
            "https://example.com/robots.txt": ("text/plain", "User-agent: *\nAllow: /\n"),
            "https://example.com/build": (
                "text/html",
                f"<html><title>Game design</title><p>⛰ Unreviewed marshland. {QUOTE} End.</p></html>",
            ),
        }
        content_type, body = pages[url]
        return FetchResponse(
            url, 200, {"content-type": content_type + "; charset=utf-8"}, body.encode(), time.time()
        )


def capture(scope):
    now = int(time.time()) - 10
    run = CrawlRun.create(
        CrawlRequest(("https://example.com/build",), ("example.com",)),
        scope=scope,
        consent={
            "consent_id": "offline-review",
            "capture_acknowledged": True,
            "source_rights_acknowledged": True,
            "expires_at": now + 3600,
        },
        now=now,
        fetcher=LocalPages(),
    )
    for offset in (1, 4):
        with patch("skeleton.ai.webcrawler.operations.time.time", return_value=now + offset):
            run.run_slice(max_steps=1, max_seconds=1)
    snapshot = run.snapshot()
    binding = snapshot["binding"]
    return {
        "_id": "review-run",
        **scope,
        "status": "completed",
        "version": 7,
        "consent_expires_at": datetime.fromtimestamp(binding["consent"]["expires_at"], timezone.utc),
        "consent": binding["consent"],
        "request": binding["request"],
        "request_digest": binding["request_digest"],
        **checkpoint_fields(snapshot),
    }


def draft(row):
    source = next(iter(row["snapshot"]["sources"].values()))
    start = source["text"].index(QUOTE)
    return {
        "source_id": source["source_id"],
        "session_id": row["_id"],
        "start": start,
        "end": start + len(QUOTE),
        "mechanic": "movement",
        "statement": "A visible marker can communicate air currents to the player.",
        "idempotency_key": "proposal-1",
    }


DECISION = {
    "expected_version": 1,
    "decision": "approve_design_reference",
    "rationale": "A bounded visual reference in this original fixture.",
    "rights_reference": "local-original-01",
    "rights_acknowledged": True,
    "idempotency_key": "decision-1",
}


@pytest.fixture
def reviewed_app(monkeypatch, tmp_path):
    monkeypatch.setenv("GAMEFORGE_AUTH_ENFORCE", "true")
    monkeypatch.setenv("GAMEFORGE_JWT_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setenv("SKL_DRAGON_RUNTIME_BOOTSTRAP", "1")
    monkeypatch.setenv("SKL_DRAGON_GAME_CORPUS_DB_PATH", str(tmp_path / "corpus.sqlite"))
    monkeypatch.setenv("SKL_DRAGON_KNOWLEDGE_DB_PATH", str(tmp_path / "approved.sqlite"))
    monkeypatch.setenv("SKL_DRAGON_PRACTICE_DB_PATH", str(tmp_path / "practice.sqlite"))
    monkeypatch.setattr(runtime, "_seen", {})
    assert asyncio.run(runtime.initialize_dragon_runtime())["initialized"]
    row = capture(authenticated_scope(EDITOR))
    account = EDITOR.copy()
    accounts = Mock()
    accounts.find_one.side_effect = lambda query, *_: account.copy() if query["email"] == account["email"] else None
    monkeypatch.setattr(gameforge_auth, "_users", lambda: accounts)
    sessions = Mock()
    sessions.find_one.return_value = None
    monkeypatch.setattr(gameforge_auth, "_sessions", lambda: sessions)

    async def read(query):
        assert set(query) == {"_id", "tenant_id", "owner_id"}
        return row if all(row[key] == value for key, value in query.items()) else None

    crawler = DragonCrawlerApplication({"dragon_crawler_sessions": Mock(find_one=read), "dragon_crawler_commands": None})
    monkeypatch.setattr(runtime, "crawler_application", crawler)
    app = FastAPI()
    app.include_router(dragon_academy.router)
    with TestClient(app) as client:
        yield client, row, account


def sign_in(client, account):
    token = gameforge_auth.create_access_token(sub=account["email"], role=account["role"])
    client.headers["authorization"] = "Bearer " + token


def approve(client, row, account):
    sign_in(client, account)
    proposed = client.post(ROOT + "/candidates", json=draft(row))
    assert proposed.status_code == 200, proposed.text
    identifier = proposed.json()["candidate"]["candidate_id"]
    decision = client.post(f"{ROOT}/candidates/{identifier}/review", json=DECISION)
    assert decision.status_code == 200, decision.text
    return decision.json()["candidate"]


def test_reviewed_quote_published_only_after_editor_decision_and_reopen(reviewed_app):
    client, row, account = reviewed_app
    query = ROOT + "/search?q=Windcatchers"
    assert client.get(query).status_code == 401
    sign_in(client, account)
    proposal = client.post(ROOT + "/candidates", json=draft(row)).json()["candidate"]
    assert not client.get(query).json()["references"]
    path = ROOT + "/candidates/" + proposal["candidate_id"]
    account["role"] = "viewer"
    assert client.post(path + "/review", json=DECISION).status_code == 403
    account["role"] = "editor"
    assert client.post(path + "/review", json={**DECISION, "rights_acknowledged": False}).status_code >= 400
    approved = approve(client, row, account)
    assert approved["state"] == "approved"
    assert asyncio.run(runtime.initialize_dragon_runtime())["initialized"]
    response = client.get(query)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    result = response.json()
    item, = result["references"]
    pin, = result["evidence_refs"]
    assert item["valid_until"] == approved["valid_until"]
    assert item["review_pin"] == pin
    assert item["citation"]["relevance"] == 1
    assert item["exact_quote"] == QUOTE
    assert item["citation"]["end"] - item["citation"]["start"] == len(QUOTE)
    assert item["training_allowed"] is False and item["truth_verified"] is False
    assert pin["content_digest"] == hashlib.sha256(item["text"].encode()).hexdigest()
    assert pin["crawler_reference"] == approved["source_ref"]
    assert pin["review_id"] == approved["review"]["review_id"]
    assert pin["revision_digest"] == approved["knowledge"]["revision_digest"]
    assert client.get(path).headers["cache-control"] == "private, no-store"
    assert client.get(path).json()["candidate"]["current_source_usable"] is True
    assert not client.get(ROOT + "/search?q=marshland").json()["references"]
    assert client.get(ROOT + "/search?q=movement").json()["evidence_refs"] == [pin]

    scope = authenticated_scope(account)
    with runtime._library() as (store, _):
        store.source_verifier = lambda source: source["revision_digest"] == pin["revision_digest"]
        assert not store.search(scope["owner_id"], "Windcatchers", authorized=True)
        with pytest.raises(KnowledgeError):
            store.search(scope["owner_id"], "Windcatchers", match_quoted_terms="false", authorized=True)
    for key in ("content_digest", "revision_digest", "review_id", "candidate_id"):
        with pytest.raises(GameLearningError, match="no longer usable"):
            asyncio.run(runtime.assert_reviewed_references(scope, [{**pin, key: "0" * 64}]))


@pytest.mark.parametrize("change", [{"tenant_id": "team-b"}, {"email": "other@example.com"}])
def test_private_reference_does_not_cross_account_or_tenant(reviewed_app, change):
    client, row, account = reviewed_app
    approved = approve(client, row, account)
    account.update(change)
    sign_in(client, account)
    assert client.get(ROOT + "/search?q=Windcatchers").json()["references"] == []
    assert client.get(ROOT + "/candidates").json()["candidates"] == []
    assert client.get(ROOT + "/candidates/" + approved["candidate_id"]).status_code == 404
    assert client.post(ROOT + "/citations/resolve", json=citation_pin(approved)).status_code == 404


def citation_pin(candidate):
    return {key: candidate["knowledge"][key] for key in ("source_id", "revision_digest")}


def test_creator_resolves_only_the_exact_reviewed_revision_without_crawling(reviewed_app):
    client, row, account = reviewed_app
    path = ROOT + "/citations/resolve"
    empty = {"source_id": "crawler-review:" + "0" * 64, "revision_digest": "0" * 64}
    assert client.post(path, json=empty).status_code == 401
    sign_in(client, account)
    proposal = client.post(ROOT + "/candidates", json=draft(row)).json()["candidate"]
    unknown = {"source_id": "crawler-review:" + proposal["candidate_id"], "revision_digest": "0" * 64}
    pending = client.post(path, json=unknown)
    assert pending.status_code == 409 and QUOTE not in pending.text
    approved = approve(client, row, account)
    pin = citation_pin(approved)
    account["role"] = "viewer"
    result = client.post(path, json=pin)
    assert result.status_code == 200, result.text
    assert result.headers["cache-control"] == "private, no-store"
    data = result.json()
    assert data["schema_version"] == "skeleton.dragon.creator_citation.v1"
    assert data["candidate"] == approved
    assert data["candidate"]["exact_quote"] == QUOTE
    assert data["network_executed"] is data["training_allowed"] is data["truth_verified"] is False
    assert client.post(path, json=unknown).status_code == 409
    for mutation in (
        {"source_id": "local-notes"}, {"revision_digest": "bad"},
        {"url": "https://example.com/other"}, {"approved": True}, {"owner_id": "other"},
    ):
        assert client.post(path, json={**pin, **mutation}).status_code == 422
    assert client.post(path, json=pin).json() == data


def test_creator_rechecks_consent_at_materialization(reviewed_app, monkeypatch):
    client, row, account = reviewed_app
    pin = citation_pin(approve(client, row, account))
    original = runtime.assert_reviewed_references

    async def withdraw(*args):
        row["status"] = "cancelled"
        return await original(*args)

    monkeypatch.setattr(runtime, "assert_reviewed_references", withdraw)
    result = client.post(ROOT + "/citations/resolve", json=pin)
    assert result.status_code == 409
    assert QUOTE not in result.text
    assert result.json()["detail"]["code"] == "dragon_reviewed_reference_withdrawn"


def test_withdrawn_then_reenabled_capture_does_not_restore_old_note(reviewed_app):
    client, row, account = reviewed_app
    approved = approve(client, row, account)
    query = ROOT + "/search?q=Windcatchers"
    pins = client.get(query).json()["evidence_refs"]
    assert len(pins) == 1
    for version, enabled in ((1, False), (2, True)):
        row["source_use_policies"] = {
            approved["source_id"]: {
                "enabled": enabled, "version": version, "max_age_seconds": 3600,
                "changed_at": datetime.now(timezone.utc).isoformat(),
            }
        }
        assert client.get(query).json()["evidence_refs"] == []
        retrieved = client.get(ROOT + "/candidates/" + approved["candidate_id"]).json()["candidate"]
        assert retrieved["current_source_usable"] is False
        result = client.post(ROOT + "/citations/resolve", json=citation_pin(approved))
        assert result.status_code == 409 and QUOTE not in result.text
        with pytest.raises(GameLearningError, match="no longer usable"):
            asyncio.run(runtime.assert_reviewed_references(authenticated_scope(account), pins))


def test_withdrawal_during_materialization_rejects_entire_search(reviewed_app, monkeypatch):
    client, row, account = reviewed_app
    approve(client, row, account)
    previous = runtime._practice_discovery

    async def withdraw(*args):
        row["status"] = "cancelled"
        return await previous(*args)

    monkeypatch.setattr(runtime, "_practice_discovery", withdraw)
    result = client.get(ROOT + "/search?q=Windcatchers")
    assert result.status_code == 409
    assert QUOTE not in result.text
    assert result.json()["detail"]["code"] == "dragon_reviewed_reference_withdrawn"


def test_extensive_compatibility_reopens_existing_approved_reference_only(reviewed_app):
    from extensive.crawler_full_production import ExtensiveCrawler
    from core.dragon_crawler import CrawlerError

    client, row, account = reviewed_app
    bridge = ExtensiveCrawler()
    url = "https://example.com/build"
    with pytest.raises(PermissionError):
        bridge.crawl(url)
    for bad_depth in [-1, 3, True, 0.5]:
        with pytest.raises(ValueError):
            bridge.crawl(url, bad_depth)
    for bad_id in ("0" * 63, "F" * 64, "c" * 65, "d" * 64 + "\n", None):
        with pytest.raises(ValueError):
            bridge.crawl(url, token="example", candidate_id=bad_id)
    for bad_address in ("http://example.com/build", "https://" + "e" * 2050, None):
        with pytest.raises(ValueError):
            bridge.crawl(bad_address, token="example", candidate_id="a" * 64)
    sign_in(client, account)
    proposal = client.post(ROOT + "/candidates", json=draft(row)).json()["candidate"]
    token = client.headers["authorization"].split()[1]
    proof = {"token": token, "candidate_id": proposal["candidate_id"]}

    def read(address=url):
        return asyncio.run(bridge.crawl(address, **proof))

    with pytest.raises(CrawlerError):
        asyncio.run(bridge.crawl(url, token="signed-out", candidate_id=proof["candidate_id"]))
    with pytest.raises(PermissionError):
        read()
    approved = approve(client, row, account)
    with pytest.raises(PermissionError):
        read(url + "/unreviewed")
    result = read()
    assert result["entry"]["status"] == "reviewed_reference"
    assert result["entry"]["candidate_id"] == approved["candidate_id"]
    assert result["entry"]["review_id"] == approved["review"]["review_id"]
    assert result["entry"]["exact_quote"] == QUOTE
    assert result["entry"]["end"] - result["entry"]["start"] == len(QUOTE)
    assert result["entry"]["valid_until"] == approved["valid_until"]
    assert result["entry"]["source_ref"] == approved["source_ref"]
    assert result["entry"]["revision_digest"] == approved["knowledge"]["revision_digest"]
    assert result["network_executed"] is result["truth_verified"] is result["training_allowed"] is False
    assert token not in str(result)
    account["tenant_id"] = "team-b"
    with pytest.raises(GameLearningError) as denied:
        read()
    assert denied.value.status == 404
    account["tenant_id"] = "team-a"
    row["status"] = "cancelled"
    with pytest.raises(PermissionError):
        read()


def test_release_import_roundtrip_uses_caller_operation_for_deduplication(reviewed_app):
    client, _, account = reviewed_app
    route = ROOT + "/game-corpus/release-imports"
    form = {
        "adapter": "steam",
        "payload": '{"applist":{"apps":[{"appid":10000001,"name":"Synthetic fixture"}]}}',
        "operation": "local-import-1",
    }
    assert client.post(route, json=form).status_code == 401
    account["role"] = "viewer"
    sign_in(client, account)
    assert client.post(route, json=form).status_code == 403
    account["role"] = "editor"
    sign_in(client, account)
    created = client.post(route, json=form)
    assert created.status_code == 200, created.text
    batch = created.json()["batch_id"]
    assert created.json()["network_executed"] is False and created.json()["replayed"] is False
    replay = client.post(route, json=form).json()
    assert replay["batch_id"] == batch and replay["replayed"] is True
    changed = {**form, "payload": form["payload"].replace("fixture", "other")}
    assert client.post(route, json=changed).status_code == 409
    check = route + "/" + batch
    assert client.get(check).json()["counts"]["queued"] == 1
    account["tenant_id"] = "team-b"
    sign_in(client, account)
    assert client.get(check).status_code == 404


def test_individual_and_batch_lead_reviews_require_live_editor_role(reviewed_app, tmp_path, monkeypatch):
    from core.dragon_hoarder_bulk import owner_key
    from core.dragon_lead_graph import LeadGraph, ZERO, _schema_row

    # An isolated database and a fixed local row exercise real dispatcher and
    # replay behavior without discovery traffic or a provisioned graph cluster.
    for variable in ("SKL_DRAGON_CANONICAL_GRAPH_REQUIRED", "SKL_DRAGON_LEAD_INDEX_ROOT", "SKL_DRAGON_LEAD_EDGE_ROOT"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr("core.dragon_lead_graph.MIN_RESERVE", 0)
    client, _, account = reviewed_app
    sign_in(client, account)
    route = ROOT + "/game-corpus/lead-graph"
    configure = client.post(route + "/configure", json={"enabled": True, "acknowledged": True})
    assert configure.status_code == 200, configure.text
    path = tmp_path / "corpus.sqlite"
    graph = LeadGraph(path)
    with graph._db() as db:
        db.execute("BEGIN IMMEDIATE")
        lead = graph._add(
            db, owner_key(authenticated_scope(account)),
            _schema_row("https://example.org/lead/1", "Fixture", "storefront", "fixture"),
            parent=ZERO, relation="seed", witness="f" * 64, now=1,
        )
        db.execute("COMMIT")

    body = {"decision": "held", "reason": "Missing source rights", "operation": "review-1"}
    single = f"{route}/leads/{lead}/review"
    batch = route + "/review-batch"
    account["role"] = "viewer"
    for endpoint, payload in ((single, body), (batch, {"items": [{"lead": lead, **body}]})):
        assert client.get(endpoint).status_code == 405
        denied = client.post(endpoint, json=payload)
        assert denied.status_code == 403
        assert denied.json()["detail"]["code"] == "dragon_review_role_required"
    account["role"] = "editor"
    result = client.post(single, json=body)
    assert result.status_code == 200, result.text
    assert result.json() == {
        "lead_id": lead, "decision": "held", "verified": False, "network_authorized": False,
    }
    assert client.post(single, json=body).json() == result.json()
    assert client.post(single, json={**body, "decision": "retired"}).status_code == 409
    assert client.post(single, json={**body, "decision": "approve_design_reference"}).status_code == 422
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM lead_review_events").fetchone()[0] == 1
        assert db.execute("SELECT state FROM lead_nodes WHERE id=?", (lead,)).fetchone()[0] == "held"


def test_review_context_checks_the_exact_quote_without_authorizing_a_claim(reviewed_app):
    client, row, account = reviewed_app
    sign_in(client, account)
    body = {**draft(row), "statement": "In 2022 and 2025 the windcatchers became easier to see."}
    response = client.post(ROOT + "/candidates", json=body)
    assert response.status_code == 200
    candidate = response.json()["candidate"]
    url = ROOT + "/search?q=Windcatchers"
    assert client.get(url).json()["references"] == []
    review = client.post(f"{ROOT}/candidates/{candidate['candidate_id']}/review", json=DECISION)
    assert review.status_code == 200, review.text
    first = client.get(url).json()
    item, = first["references"]
    assert item["review_context"] == {"statement_only_years": [2022, 2025], "related": [], "reasons": []}
    assert not item["truth_verified"] and not item["training_allowed"]
    assert "review_context" not in first["evidence_refs"][0]
    assert item["review_pin"] == first["evidence_refs"][0]
    assert client.get(url).json()["references"][0]["review_context"] == item["review_context"]
    account["tenant_id"] = "unrelated-team"
    assert client.get(url).json()["references"] == []
