"""Dispatch supported desktop operations to the single local workspace."""
from extensive.jeeves_full_production import ExtensiveJeeves, WorkspaceError, identifier


class JeevesAppIntegration(ExtensiveJeeves):
    app_knowledge = {
        "jeeves_chat": "Send a turn in a local conversation.",
        "knowledge_search": "Search imported local references.",
        "forge_execute": "Submit a local game build for admission.",
        "build_status": "Check the saved build request without submitting it again.",
    }
    capabilities = tuple(app_knowledge)
    _build = frozenset({"forge_execute", "forge", "godot_emit", "godot", "sota_build", "sota"})

    def understand(self, query: str) -> dict:
        """Suggest a destination without dispatching a request."""
        if not isinstance(query, str) or not query.strip():
            raise ValueError("A nonempty question is required")
        q = query.casefold()
        relevant = []
        if any(word in q for word in ("game", "build", "forge", "godot")):
            relevant.append("build_status" if "status" in q else "forge_execute")
        if any(word in q for word in ("source", "reference", "search")):
            relevant.append("knowledge_search")
        if not relevant:
            relevant = ["jeeves_chat"]
        return {"query": query, "relevant_verticals": relevant, "invoked": False,
                "knowledge": {k: self.app_knowledge[k] for k in relevant}}

    def use(self, vertical: str, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("A structured request is required")
        fields = set(payload)
        if vertical == "jeeves_chat" and {"session_id", "message"} <= fields:
            options = {k: v for k, v in payload.items() if k not in {"session_id", "message"}}
            result = self.respond(payload["session_id"], payload["message"], options)
        elif vertical == "knowledge_search" and "query" in fields and fields <= {"query", "limit", "document_ids"}:
            result = self._request("/v1/knowledge/search", payload)
        elif (vertical in self._build and fields == {"request_id", "brief"}
              or vertical == "build_status" and fields == {"request_id"}):
            rid = identifier(payload["request_id"])
            result = (self._request("/v1/game-builds/" + rid) if vertical == "build_status"
                      else self._request("/v1/game-builds", payload, expected=202))
            if result.get("request_id") != rid or not isinstance(result.get("state"), str):
                raise WorkspaceError(502, rid)
        else:
            raise ValueError("Unsupported local operation or payload")
        return {"vertical": vertical, "invoked": True, "result": result}

    def full_status(self) -> dict:
        status = self._request("/v1/status")
        if status.get("local_only") is not True or type(status.get("ready")) is not bool:
            raise WorkspaceError(502)
        return {"capabilities": list(self.capabilities), "workspace": status}
