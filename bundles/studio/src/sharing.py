"""Sharing Studio with other machines: the token lives in the machine's own settings only (ECHO_HOME/settings.json,
"studio"), never a project's configure, so no project turns sharing on and `share --off` leaves nothing behind;
where the server listens follows from it."""
import json
import os
import tempfile

LOOPBACK = "127.0.0.1"
EVERY = "0.0.0.0"
LOCAL_PORT = 80  # http://echo.localhost without a port: this machine's only, shared or not


def _doc(api) -> tuple[dict, dict]:
    """The machine settings and their "studio" object (the same dict, to update in place)."""
    path = api.machine / "settings.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        doc = {}
    except ValueError as e:
        raise api.EchoError(f"{path}: {e}")
    if not isinstance(doc, dict) or not isinstance(doc.get("studio", {}), dict):
        raise api.EchoError(f"{path}: expected an object with a studio object")
    return doc, doc.setdefault("studio", {})


def machine_token(api) -> str:
    """The machine's token; "" shares nothing."""
    token = _doc(api)[1].get("token")
    return token if isinstance(token, str) else ""


def set_token(api, token: str) -> None:
    """The machine setting `token`, every other key kept; "" removes it (the default); the file is left alone when it
    holds that already. The caller holds `lock(api)`."""
    doc, studio = _doc(api)
    if studio.get("token", "") == token and (token or "token" not in studio):
        return
    if token:
        studio["token"] = token
    else:
        studio.pop("token", None)
    path = api.machine / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def lock(api):
    """One share at a time on the machine: its token read, written and Studio restarted under it (independent of
    the runners store's own lock, which `beacon.start` takes)."""
    return api.store("runners").lock(key="share")


def bind_host(port: int, token: str) -> str:
    """Every address when the machine shares Studio, except port 80, which stays this machine's only."""
    return EVERY if token and port != LOCAL_PORT else LOOPBACK


class Live:
    """The machine's token as it is now, read again whenever settings.json changes: a shared server checks every
    request against it, so a token cleared (`share --off`, whichever port it restarted) stops working at once;
    unreadable settings share nothing."""

    def __init__(self, api):
        self.api, self.seen, self.value = api, None, ""
        self()

    def __call__(self) -> str:
        path = self.api.machine / "settings.json"
        try:
            st = path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if stamp != self.seen:
            try:
                value = machine_token(self.api)
            except (OSError, self.api.EchoError):
                value = ""
            self.seen, self.value = stamp, value
        return self.value
