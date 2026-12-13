"""Format 2 fences legacy writers. Quotas, journals and existing session records are compatible."""
import json
import os
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone


def up(store):
    path = store / "state.json"
    if not path.exists():
        return
    state = json.loads(path.read_bytes())
    if state.get("active") or state.get("pending"):
        raise ValueError("finish or recover outstanding calls with the previous version first")
    now = datetime.now(timezone.utc)
    for item in state.get("reservations", {}).values():
        if datetime.fromisoformat(item["expires_at"].replace("Z", "+00:00")) > now:
            raise ValueError("release outstanding reservations or wait for them to expire")


@contextmanager
def exclusive(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def upgrade(store):
    # echo-install handles clone and git stores only. No data rewrite is needed.
    stamp = store / ".format"
    with exclusive(store / ".locks/broker.lock"), exclusive(store / ".lock"):
        version = json.loads(stamp.read_bytes())["format"]
        if version == 2:
            return
        if version != 1:
            raise ValueError(f"unsupported calls format {version}")
        up(store)
        with tempfile.NamedTemporaryFile(dir=store, delete=False) as tmp:
            tmp.write(b'{"format": 2}\n')
        try:
            os.replace(tmp.name, stamp)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
