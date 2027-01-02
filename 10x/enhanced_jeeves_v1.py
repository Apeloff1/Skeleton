"""Single-conversation interface to the authenticated desktop workspace."""
from extensive.jeeves_full_production import ExtensiveJeeves, FullSession as SessionV1

__all__ = ["EnhancedJeevesV1", "SessionV1"]


class EnhancedJeevesV1:
    def __init__(self, *, port: int, token: str):
        self.client = ExtensiveJeeves(port=port, token=token)
        self.session_id: str | None = None

    def respond(self, query: str, *, context: dict | None = None) -> dict:
        if not self.session_id:
            self.session_id = self.client.start("desktop")
        return self.client.respond(self.session_id, query, context)
