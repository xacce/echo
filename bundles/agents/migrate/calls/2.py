"""Fence clients that cannot distinguish provisional starts from completed handoffs."""
import json
from datetime import datetime, timezone


def up(store):
    path = store / "state.json"
    if not path.exists():
        return
    state = json.loads(path.read_bytes())
    if state.get("active") or state.get("outbox"):
        raise ValueError("recover outstanding calls and complete publication with the old set first")
    now = datetime.now(timezone.utc)
    for grant in state.get("reservations", {}).values():
        if datetime.fromisoformat(grant["expires_at"].replace("Z", "+00:00")) > now:
            raise ValueError("release outstanding reservations or wait for them to expire")
