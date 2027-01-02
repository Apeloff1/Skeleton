"""Compatibility client for the existing single-operator Jeeves workspace.

Pass the numeric port and bearer issued by skeleton.app.offline_http. Session
identifiers and model results come from its SQLite journal. User labels do
not grant access. Application credentials are never reused as desktop tokens.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
import re
from typing import Any
from uuid import uuid4


class WorkspaceError(RuntimeError):
    """Safe error. Reuse request_id with the same input after ambiguous delivery."""

    def __init__(self, status: int, request_id: str | None = None):
        self.status = status
        self.request_id = request_id
        super().__init__(f"Local workspace request failed (status {status})")


def identifier(raw: object) -> str:
    if not isinstance(raw, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", raw):
        raise ValueError("Invalid workspace identifier")
    return raw


@dataclass
class FullSession:
    id: str
    # Explicit client annotations are exported only on request. They are
    # never interpolated into a model prompt or cited as retrieved evidence.
    memory: dict[str, Any] = field(default_factory=dict)


class ExtensiveJeeves:
    def __init__(self, *, port: int, token: str):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("Expected the numeric desktop workspace port")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]{32,4096}", token):
            raise ValueError("Expected a desktop bearer token")
        self._port = port
        self._token = token
        self.sessions: dict[str, FullSession] = {}

    def _request(self, route: str, body: dict | None = None, *, expected: int = 200) -> dict:
        headers = {"Authorization": "Bearer " + self._token}
        payload = None
        rid = None
        if body is not None:
            if "request_id" in body:
                rid = identifier(body["request_id"])
            payload = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
            if len(payload) > 65536:
                raise ValueError("Workspace request too large")
            headers["Content-Type"] = "application/json"
        # HTTPConnection neither follows redirects nor reads proxy settings.
        conn = HTTPConnection("127.0.0.1", self._port, timeout=120)
        try:
            conn.request("GET" if body is None else "POST", route, payload, headers)
            response = conn.getresponse()
            if response.status != expected:
                raise WorkspaceError(response.status, rid)
            if response.headers.get_content_type() != "application/json":
                raise WorkspaceError(502, rid)
            raw = response.read(16 * 1024 * 1024 + 1)
            if len(raw) > 16 * 1024 * 1024:
                raise WorkspaceError(502, rid)
            result = json.loads(raw.decode("utf-8"))
            if not isinstance(result, dict):
                raise WorkspaceError(502, rid)
            return result
        except (OSError, HTTPException):
            raise WorkspaceError(0, rid) from None
        except (ValueError, RecursionError):
            raise WorkspaceError(502, rid) from None
        finally:
            conn.close()

    def start(self, user_id: str) -> str:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("A workspace user label is required")
        row = self._request("/v1/sessions", {}, expected=201)
        sid = identifier(row.get("session_id"))
        if row.get("revision") != 0 or sid in self.sessions:
            raise WorkspaceError(502)
        self.sessions[sid] = FullSession(sid)
        return sid

    def reopen(self, sid: str) -> dict:
        row = self._request("/v1/sessions/" + identifier(sid))
        if row.get("session_id") != sid or not isinstance(row.get("messages"), list):
            raise WorkspaceError(502)
        self.sessions.setdefault(sid, FullSession(sid))
        return row

    def _session(self, sid: str) -> FullSession:
        session = self.sessions.get(identifier(sid))
        if session is None:
            raise ValueError("Start or reopen this conversation first")
        return session

    def respond(self, sid: str, query: str, context: dict | None = None) -> dict:
        self._session(sid)
        if not isinstance(query, str) or not query.strip():
            raise ValueError("A nonempty message is required")
        if context is None:
            context = {}
        if not isinstance(context, dict) or set(context) - {
            "request_id", "max_output_tokens", "grounded", "document_ids", "require_full_history",
        }:
            raise ValueError("Unsupported turn controls")
        rid = identifier(context.get("request_id", uuid4().hex))
        body = {**context, "message": query, "request_id": rid}
        row = self._request(f"/v1/sessions/{sid}/turn", body)
        receipt = row.get("local_execution_receipt")
        text = row.get("text")
        if (row.get("request_id") != rid or row.get("session_id") != sid
                or not isinstance(text, str) or sha256(text.encode()).hexdigest() != row.get("output_digest")
                or not isinstance(receipt, dict)
                or receipt.get("schema") != "skeleton.ai.local-runtime-receipt.v1"
                or receipt.get("output_sha256") != row["output_digest"]
                or receipt.get("revision") != row.get("revision")
                or receipt.get("model_digest") != row.get("model_digest")
                or not all(isinstance(receipt.get(key), str) and re.fullmatch(r"[0-9a-f]{64}", receipt[key])
                           for key in ("model_digest", "tokenizer_digest", "execution_receipt_digest"))):
            raise WorkspaceError(502, rid)
        evidence = row.get("evidence")
        citations = evidence.get("citations", []) if isinstance(evidence, dict) else []
        return {**row, "response": text, "citations": citations}

    def remember(self, sid: str, key: str, value: Any) -> None:
        session = self._session(sid)
        if not isinstance(key, str) or not key.strip():
            raise ValueError("A note name is required")
        encoded = json.dumps({**session.memory, key: value}, allow_nan=False)
        if len(encoded) > 65536:
            raise ValueError("Session notes are too large")
        session.memory = json.loads(encoded)

    def persist(self, path: str) -> None:
        """Create an owner-only snapshot. Live chat persists in the server's SQLite store."""
        snapshot = {}
        for sid, session in self.sessions.items():
            row = self.reopen(sid)
            snapshot[sid] = {"id": sid, "revision": row["revision"],
                             "history": row["messages"], "memory": session.memory}
        data = json.dumps(snapshot, allow_nan=False).encode()
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
            stream.write(data)
