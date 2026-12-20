"""Bounded Chroma v2 transport for the existing guarded RAG stores.

Only explicit vectors are accepted. The server owns derived indexes, never a
model or the canonical content. Keep one client per endpoint and auth context.
"""
from __future__ import annotations

from importlib.metadata import version
from ipaddress import IPv6Address
import json
import re
from uuid import UUID

from skeleton.kernel.errors import RagUnavailableError

CHROMA_CLIENT_VERSION = "0.29.0"  # httpx transport, not the Chroma release.
CHROMA_SERVER_BINARY_VERSION = "1.4.4"
# The pinned Rust binary reports this API version. Its provenance is verified
# separately by the operator, never inferred from a version endpoint.
CHROMA_SERVER_VERSION = "1.0.0"

_TENANT = "default_tenant"
_DATABASE = "default_database"
_TENANT_PATH = f"tenants/{_TENANT}"
_DATABASE_PATH = f"{_TENANT_PATH}/databases/{_DATABASE}"
_COLLECTIONS = f"{_DATABASE_PATH}/collections"
_MAX_RESPONSE_BYTES = 4 * 1024 * 1024
_RESERVED_HEADERS = {
    "host", "connection", "content-length", "transfer-encoding", "content-type",
    "accept-encoding", "content-encoding", "upgrade", "proxy-authorization",
}


def _endpoint(host, port, ssl):
    if (type(host) is not str or not 1 <= len(host) <= 253 or type(port) is not int
            or not 1 <= port <= 65535 or type(ssl) is not bool):
        raise ValueError("endpoint")
    if ":" in host and "%" not in host:
        address = host[1:-1] if host.startswith("[") and host.endswith("]") else host
        host = f"[{IPv6Address(address)}]"
    elif not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", host):
        raise ValueError("host")
    return f"{'https' if ssl else 'http'}://{host}:{port}/api/v2/"


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate JSON key")
    return obj


def _reject_constant(value):
    raise ValueError("non-finite JSON number")


def _collection_name(name):
    if type(name) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,510}[A-Za-z0-9]", name):
        raise ValueError("collection name")
    return name


class _ChromaClient:
    def __init__(self, session):
        self._session = session

    def close(self):
        self._session.close()

    def _request(self, method, path, payload=None):
        try:
            with self._session.stream(method, path, json=payload) as response:
                if (response.status_code != 200
                        or response.headers.get("content-encoding", "identity") != "identity"
                        or response.headers.get("content-type", "").split(";")[0].strip() != "application/json"
                        or int(response.headers.get("content-length", "0")) > _MAX_RESPONSE_BYTES):
                    raise ValueError("response")
                body = bytearray()
                for chunk in response.iter_raw():
                    if len(body) + len(chunk) > _MAX_RESPONSE_BYTES:
                        raise ValueError("response size")
                    body.extend(chunk)
                return json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                                  parse_constant=_reject_constant)
        except Exception:
            # Never propagate server detail, request headers or projection data.
            raise RagUnavailableError("Chroma HTTP operation unavailable") from None

    def _check_identity(self):
        identity = self._request("GET", "auth/identity")
        if (type(identity.get("user_id")) is not str or identity.get("tenant") != _TENANT
                or type(identity.get("databases")) is not list or _DATABASE not in identity["databases"]):
            raise ValueError("auth identity")
        if self._request("GET", _TENANT_PATH).get("name") != _TENANT:
            raise ValueError("tenant")
        database = self._request("GET", _DATABASE_PATH)
        if (database.get("tenant") != _TENANT or database.get("name") != _DATABASE
                or str(UUID(database["id"])) != database["id"]):
            raise ValueError("database")
        if self.heartbeat() <= 0 or self.get_version() != CHROMA_SERVER_VERSION:
            raise ValueError("service identity")

    def heartbeat(self):
        pulse = self._request("GET", "heartbeat").get("nanosecond heartbeat")
        if type(pulse) is not int or pulse <= 0:
            raise RagUnavailableError("Chroma heartbeat unavailable")
        return pulse

    def get_version(self):
        return self._request("GET", "version")

    def get_or_create_collection(self, name, *, metadata, embedding_function):
        if embedding_function is not None:
            raise ValueError("Explicit vectors required")
        row = self._request("POST", _COLLECTIONS, {
            "name": _collection_name(name), "metadata": metadata, "get_or_create": True,
        })
        if (row.get("name") != name or row.get("tenant") != _TENANT or row.get("database") != _DATABASE
                or type(row.get("metadata")) is not dict or str(UUID(row["id"])) != row["id"]):
            raise RagUnavailableError("Chroma collection identity mismatch")
        return _Collection(self, row["id"], row["metadata"])

    def delete_collection(self, name):
        if self._request("DELETE", f"{_COLLECTIONS}/{_collection_name(name)}") != {}:
            raise RagUnavailableError("Chroma collection deletion unconfirmed")


class _Collection:
    def __init__(self, client, collection_id, metadata):
        self._client = client
        self._path = f"{_COLLECTIONS}/{collection_id}"
        self.metadata = metadata

    def count(self):
        count = self._client._request("GET", f"{self._path}/count")
        if type(count) is not int or count < 0:
            raise RagUnavailableError("Chroma count unavailable")
        return count

    def upsert(self, *, ids, embeddings, metadatas, documents=None):
        if (not ids or len(ids) != len(embeddings) or len(ids) != len(metadatas)
                or (documents is not None and len(ids) != len(documents))):
            raise ValueError("Unaligned Chroma vector batch")
        payload = {"ids": ids, "embeddings": embeddings, "metadatas": metadatas}
        if documents is not None:
            payload["documents"] = documents
        if self._client._request("POST", f"{self._path}/upsert", payload) != {}:
            raise RagUnavailableError("Chroma upsert unconfirmed")

    def query(self, *, query_embeddings, n_results, where, include):
        if (len(query_embeddings) != 1 or type(n_results) is not int or not 1 <= n_results <= 64
                or include != ["metadatas", "distances"]):
            raise ValueError("Bounded Chroma vector query required")
        payload = {"query_embeddings": query_embeddings, "n_results": n_results, "include": include}
        if where is not None:
            payload["where"] = where
        result = self._client._request("POST", f"{self._path}/query", payload)
        for key in ("ids", "metadatas", "distances"):
            rows = result.get(key)
            if type(rows) is not list or len(rows) != 1 or type(rows[0]) is not list:
                raise RagUnavailableError("Malformed Chroma query result")
        return result

    def delete(self, *, ids, where=None):
        if type(ids) is not list or not ids:
            raise ValueError("Explicit Chroma IDs required")
        payload = {"ids": ids}
        if where is not None:
            payload["where"] = where
        result = self._client._request("POST", f"{self._path}/delete", payload)
        if type(result.get("deleted")) is not int or not 0 <= result["deleted"] <= len(ids):
            raise RagUnavailableError("Chroma deletion unconfirmed")


def create_chroma_http_client(*, host: str, port: int, ssl: bool = False, headers=None):
    """Admit one bounded connection pool before exposing any collection methods."""
    try:
        endpoint = _endpoint(host, port, ssl)
    except ValueError:
        raise RagUnavailableError("Explicit Chroma HTTP endpoint required") from None
    if headers is not None and (type(headers) is not dict or len(headers) > 32
            or any(type(key) is not str or re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]{1,128}", key) is None
                   or key.lower() in _RESERVED_HEADERS
                   or type(value) is not str or len(value) > 2048
                   or any(ord(char) < 32 or ord(char) > 126 for char in value)
                   for key, value in headers.items())
            or len({key.lower() for key in headers}) != len(headers)):
        raise RagUnavailableError("Explicit bounded Chroma HTTP headers required")
    try:
        import httpx
        if version("httpx") != CHROMA_CLIENT_VERSION:
            raise ValueError("client pin")
        session = httpx.Client(
            base_url=endpoint, headers={**(headers or {}), "Accept-Encoding": "identity"},
            timeout=httpx.Timeout(10.0, connect=3.0, pool=3.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=8),
            trust_env=False, follow_redirects=False, verify=True,
        )
        client = _ChromaClient(session)
        try:
            client._check_identity()
        except Exception:
            session.close()
            raise
        return client
    except Exception:
        raise RagUnavailableError("Pinned Chroma HTTP service unavailable") from None
