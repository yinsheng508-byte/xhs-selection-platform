"""One runtime writer and a separate, durable control intent."""

from pathlib import Path

from xhs_platform.contracts.core import CoreError
from xhs_platform.selection.state import State


class CampaignState:
    def __init__(self, root, campaign_id):
        self.state, self.id = State(Path(root)), campaign_id

    @property
    def path(self):
        return self.state.path("campaigns", self.id)

    def read(self):
        value = self.state.read("campaigns", self.id)
        if not value or value.get("campaign_id") != self.id:
            raise CoreError("CAMPAIGN_NOT_FOUND", "validation")
        return value

    def write(self, value):
        self.state.write("campaigns", self.id, value)

    def owner(self):
        return self.state.lock("campaign-owners", self.id)

    def control(self, operation, request_id):
        if operation not in ("pause", "resume", "cancel"):
            raise CoreError("INVALID_CAMPAIGN_ACTION", "validation")
        with self.state.lock("campaign-controls", self.id):
            current = self.intent()
            if current.get("request_id") == request_id:
                return current
            if current.get("operation") == "cancel":
                raise CoreError("CAMPAIGN_CANCELLED", "conflict")
            value = {"operation": operation, "request_id": request_id,
                     "revision": current.get("revision", 0) + 1}
            self.state.write("campaign-controls", self.id, value)
            return value

    def intent(self):
        return self.state.read("campaign-controls", self.id)

    @classmethod
    def from_path(cls, path):
        import json
        path = Path(path).absolute()
        value = json.loads(path.read_text())
        store = cls(path.parent.parent, value["campaign_id"])
        if store.path != path:
            raise CoreError("CAMPAIGN_PATH_MISMATCH", "validation")
        return store
