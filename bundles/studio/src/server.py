"""Studio's server: runners' beats in, the page and its API out. Standard library only, one process per machine.
Every project's data comes from the project itself: `studio feed <unit> <command>` through its own client, on the set
it pins, with the python and PATH of its runner's last beat. Identical reads in flight at once share one process,
whoever asks; a timeout ends a call's whole process tree (calls.py).

Shared (the machine setting `token` set): it listens on every address and answers another machine's Studio that
brings the token; this machine's browser and runners need none. Remotes: other machines' Studios this one shows,
their page API forwarded through `/api/remote/<id>/` with their token."""
import hmac
import http.client
import ipaddress
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import calls, sharing
from .beacon import client_of

DEAD_AFTER = 30  # seconds without a beat: the runner is gone
DEFAULT_PORT = 4747  # with it Studio also takes port 80, for http://echo.localhost
HOSTS = ("localhost", "127.0.0.1", "echo.localhost", "[::1]")  # what the browser may call Studio
STATUS_TIMEOUT = 40  # the pipeline status: its reporters run in parallel, git reads on top
TESTS_TIMEOUT = 60  # the tests list
REMOTE_TIMEOUT = 90  # a remote Studio's answer: longer than its own longest read (status, tests)
HEALTH_TIMEOUT = 5  # a remote being added: does it answer
# what the page asks a remote Studio, by method; nothing else is forwarded
REMOTE_GET = frozenset({"runners", "runners/details", "tasks", "tasks/log", "tests", "status", "health"})
REMOTE_POST = frozenset({"runners/start", "runners/stop", "runners/forget"})
SCHEMA = """
CREATE TABLE IF NOT EXISTS runners (root TEXT PRIMARY KEY, name TEXT, host TEXT, pid INTEGER, started TEXT,
    last_beat TEXT, stopped INTEGER NOT NULL DEFAULT 0, threads INTEGER, busy INTEGER, version TEXT, python TEXT,
    path TEXT, first_seen TEXT NOT NULL, forgotten INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS remotes (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, url TEXT, token TEXT,
    added TEXT);
"""
BEAT_FIELDS = ("name", "host", "pid", "started", "threads", "busy", "version", "python", "path")
STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {"studio.js": "text/javascript; charset=utf-8", "tests_view.js": "text/javascript; charset=utf-8",
                "pipeline_view.js": "text/javascript; charset=utf-8", "studios_view.js": "text/javascript; charset=utf-8",
                "studio.css": "text/css; charset=utf-8"}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A Studio never redirects: one that does is not answered for, and the token never follows it elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# a remote Studio: never the system's proxy, never a redirect
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ago(iso: str | None) -> float:
    if not iso:
        return float("inf")
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()


class DB:
    def __init__(self, file: Path):
        file.parent.mkdir(parents=True, exist_ok=True)
        self.file = file
        self.lock = threading.Lock()
        with self.connect() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def connect(self):
        """One connection per use, committed and closed: an open one keeps the file busy (Windows)."""
        c = sqlite3.connect(self.file, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            with c:
                yield c
        finally:
            c.close()

    def beat(self, data: dict) -> None:
        root = str(data["root"])
        cols = {k: data.get(k) for k in BEAT_FIELDS}
        with self.lock, self.connect() as c:
            c.execute("INSERT OR IGNORE INTO runners (root, first_seen) VALUES (?, ?)", (root, now()))
            sets = ", ".join(f"{k}=?" for k in cols)
            c.execute(f"UPDATE runners SET {sets}, last_beat=?, stopped=?, forgotten=0 WHERE root=?",
                      (*cols.values(), now(), int(bool(data.get("stopped"))), root))

    def runners(self) -> list[dict]:
        with self.connect() as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM runners WHERE forgotten=0 ORDER BY name, root")]
        for r in rows:
            del r["path"]  # for starting the runner only
            r["alive"] = not r["stopped"] and ago(r["last_beat"]) < DEAD_AFTER
            r["missing"] = not client_of(r["root"]).exists()
        return rows

    def get(self, root: str) -> dict | None:
        with self.connect() as c:
            r = c.execute("SELECT * FROM runners WHERE root=?", (root,)).fetchone()
        return dict(r) if r else None

    def forget(self, root: str) -> bool:
        with self.lock, self.connect() as c:
            return bool(c.execute("UPDATE runners SET forgotten=1 WHERE root=?", (root,)).rowcount)

    def remotes(self) -> list[dict]:
        """Other machines' Studios, for the page: never their tokens."""
        with self.connect() as c:
            return [dict(r) for r in c.execute("SELECT id, name, url FROM remotes ORDER BY id")]

    def remote(self, rid: int) -> dict | None:
        with self.connect() as c:
            r = c.execute("SELECT * FROM remotes WHERE id=?", (rid,)).fetchone()
        return dict(r) if r else None

    def add_remote(self, name: str, url: str, token: str) -> int:
        """Its id is never reused (AUTOINCREMENT): a page or link of a removed remote reaches no other one."""
        with self.lock, self.connect() as c:
            return c.execute("INSERT INTO remotes (name, url, token, added) VALUES (?, ?, ?, ?)",
                             (name, url, token, now())).lastrowid

    def remove_remote(self, rid: int) -> bool:
        with self.lock, self.connect() as c:
            return bool(c.execute("DELETE FROM remotes WHERE id=?", (rid,)).rowcount)


def project_env(r: dict) -> dict:
    """The project's own environment: none of the echo variables of the run that started Studio (its set, a
    chain's build, a pipeline's test selection) and no PYTHONPATH of Studio's set; the PATH of the runner's beat."""
    env = {k: v for k, v in os.environ.items() if k == "ECHO_HOME" or not k.startswith("ECHO_")}
    env.pop("PYTHONPATH", None)
    if r.get("path"):
        env["PATH"] = r["path"]
    return env


def project_call(r: dict, *args: str, timeout: float = 20) -> subprocess.CompletedProcess:
    """`python _echo/client/echo.py ...` in the runner's project, with the python of its last beat; TimeoutExpired
    once nothing of it runs any more."""
    python = r.get("python") if r.get("python") and Path(r["python"]).exists() else sys.executable
    return calls.run([python, str(client_of(r["root"])), *args], timeout, cwd=r["root"], env=project_env(r))


READS = calls.Reads()  # this machine's projects, whichever server of this process is asked
ABSENT = object()


def feed(r: dict, unit: str, command: str, *args: str, timeout: float = 20, absent=None):
    """A unit's `--json` output in the project; {"error"} when it fails; `absent` (None: an error saying so) when
    the project's set has no `unit`. Its data may be another asker's too: never changed."""
    asked = ("studio", "feed", unit, command, *args)
    data = READS.get(r["root"], asked, lambda: read(r, *asked, timeout=timeout))
    if data == {"absent": unit}:
        return {"error": f"the project has no {unit} unit"} if absent is None else absent
    return data


def read(r: dict, *args: str, timeout: float):
    """The JSON a command prints in the project; {"error"} when it fails."""
    try:
        p = project_call(r, *args, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": str(e)}
    if p.returncode != 0:
        return {"error": (p.stderr or p.stdout).strip()}
    try:
        return json.loads(p.stdout)
    except ValueError:
        return {"error": p.stdout.strip()[:500]}


def act(db: DB, r: dict, action: str) -> tuple[int, dict]:
    """start / stop / forget: the answer's status and body. A read asked once it began, or once it is done, never
    joins one begun before."""
    READS.renew(r["root"])
    try:
        if action == "forget":
            return 200, {"ok": db.forget(r["root"])}
        if missing(r):
            return 409, {"error": "the project folder is gone"}
        p = project_call(r, "runner", *(("start", "--detach") if action == "start" else ("stop",)))
        return 200 if p.returncode == 0 else 500, {"ok": p.returncode == 0, "output": (p.stdout + p.stderr).strip()}
    except (OSError, subprocess.TimeoutExpired) as e:
        return 500, {"error": str(e)}
    finally:
        READS.renew(r["root"])


def missing(r: dict) -> bool:
    return not client_of(r["root"]).exists()


def status(r: dict) -> dict:
    """The project's pipeline status, verbatim (`versions status`): Studio gathers nothing of its own."""
    if missing(r):
        return {"missing": True}
    return feed(r, "versions", "status", timeout=STATUS_TIMEOUT)


def details(r: dict) -> dict:
    if missing(r):
        return {"missing": True}
    out = {"status": feed(r, "runner", "status"), "events": feed(r, "runner", "log", "--tail", "30")}
    problems = feed(r, "problems", "list", absent=ABSENT)
    if problems is not ABSENT:
        out["problems"] = problems
    return out


def tasks(r: dict) -> dict:
    """Every task in full (deps, fields, sections, findings, times) and the statuses in their order."""
    if missing(r):
        return {"missing": True}
    return {"tasks": feed(r, "tasks", "list"), "statuses": feed(r, "tasks", "statuses")}


def tests(r: dict) -> dict:
    """Every test: group, measured speed and its median, actuality on dev, last run and its commit."""
    return {"tests": feed(r, "tests", "list", timeout=TESTS_TIMEOUT, absent=[])}  # no tests unit: nothing to list


def host_ok(host: str | None) -> bool:
    if not host:
        return False
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name.lower() in HOSTS


def loopback(address: str) -> bool:
    """A client on this machine: what the Host header cannot prove once Studio listens on every address."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return ip.is_loopback or bool(mapped and mapped.is_loopback)


def bearer(header: str | None, token: str) -> bool:
    """`Authorization: Bearer <token>` matching the machine's token; never when the machine shares nothing."""
    if not token or not header:
        return False
    scheme, _, value = header.strip().partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode("utf-8"), token.encode("utf-8"))


def local_only(path: str) -> bool:
    """This machine's own business, never another machine's by token: beats, exit, its remotes and their proxy (a
    token never reaches a third machine through this one)."""
    return path in ("/api/beat", "/api/exit", "/api/remotes") or path.startswith(("/api/remotes/", "/api/remote/"))


def local(client: str, host: str | None, origin: str | None, post: bool) -> bool:
    """This machine's browser or runner: a loopback client with a known Host (DNS rebinding) and, for a POST, no
    Origin (runners) or Studio's own page's (another site's page cannot press start)."""
    return loopback(client) and host_ok(host) and not (post and origin and not host_ok(urlsplit(origin).netloc))


def access(client: str, host: str | None, origin: str | None, authorization: str | None, token: str, post: bool,
           path: str) -> str | None:
    """None: the request may go on; else why it is refused. `local` needs no token; anything else needs the
    machine's token, which skips the Host and Origin checks; local-only paths never take it."""
    near = loopback(client)
    if local(client, host, origin, post):
        return None
    if bearer(authorization, token):
        return "only this machine may ask that" if local_only(path) else None
    why = "not this machine" if not near else "unknown host" if not host_ok(host) else "foreign origin"
    if authorization:
        return f"{why}: {'wrong token' if token else 'this machine shares nothing (studio share)'}"
    return f"{why}: a token is required" if token and not near else why


def normal_url(text: str) -> str:
    """A remote's address as typed (`host:port` or `http://host:port`, the port always): the scheme added, a trailing
    `/` cut."""
    typed = (text or "").strip()
    text = typed.rstrip("/")
    if "://" not in typed:
        text = "http://" + text
    u = urlsplit(text)
    try:
        port = u.port
    except ValueError:
        port = None
    if u.scheme not in ("http", "https") or not u.hostname or not port or u.path or u.query or u.fragment:
        raise ValueError(f"{typed!r} is not an address: host:port or http://host:port (the port `studio share` "
                         f"prints)")
    return text


def this_machine(url: str) -> bool:
    """An address that reaches this machine's loopback: its own Studio would answer it as its own page, token or
    not, so it is never a remote."""
    u = urlsplit(url)
    name = (u.hostname or "").lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        found = socket.getaddrinfo(name, u.port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return False  # not resolved: its health check says it does not answer
    return any(loopback(str(a[4][0])) for a in found)


class Unreachable(Exception):
    """A remote Studio does not answer."""


def remote_call(remote: dict, path: str, query: str = "", body: dict | None = None,
                timeout: float = REMOTE_TIMEOUT) -> tuple[int, bytes, str]:
    """`<url>/api/<path>` of a remote Studio with its token, straight (no system proxy, no redirect): its status, body
    and content type, an error status too; Unreachable when it does not answer in full or answers with a redirect."""
    req = urllib.request.Request(f"{remote['url']}/api/{path}" + (f"?{query}" if query else ""),
                                 data=None if body is None else json.dumps(body).encode("utf-8"),
                                 headers={"Authorization": f"Bearer {remote['token']}",
                                          "Content-Type": "application/json"})
    try:
        r = DIRECT.open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        r = e  # an error status: its body is the answer
    except urllib.error.URLError as e:
        raise Unreachable(str(e.reason)) from e
    except (OSError, ValueError, http.client.HTTPException) as e:  # a timeout, a reset, a broken answer
        raise Unreachable(str(e) or type(e).__name__) from e
    with r:
        if 300 <= r.status < 400:
            raise Unreachable(f"it redirects to {r.headers.get('Location') or 'elsewhere'}; a Studio never does")
        try:
            data = r.read()
        except (OSError, ValueError, http.client.HTTPException) as e:  # the answer broke off
            raise Unreachable(f"its answer broke off ({type(e).__name__}: {e})") from e
        return r.status, data, r.headers.get("Content-Type", "application/json")


def check_remote(url: str, token: str, contract: int) -> str | None:
    """None when the Studio at `url` is another machine's, shared, lets this one in by this token and is not older
    than this one; else why."""
    if this_machine(url):
        return f"{url} is this machine: add another machine's Studio (`studio share` there prints its address)"
    try:
        code, data, _ = remote_call({"url": url, "token": token}, "health", timeout=HEALTH_TIMEOUT)
    except Unreachable as e:
        return f"{url} does not answer: {e}"
    try:
        h = json.loads(data)
    except ValueError:
        h = None
    if code == 403:
        return f"{url} refuses: {h.get('error') if isinstance(h, dict) else 'forbidden'}"
    if code != 200 or not isinstance(h, dict) or not isinstance(h.get("contract"), int):
        return f"{url} is not an echo Studio (it answers {code})"
    if h["contract"] < contract:
        return f"{url} runs an older Studio (contract {h['contract']}, this one {contract}): update echo there"
    if h.get("shared") is not True or h.get("access") != "token":
        return f"{url} did not let this Studio in by its token (it is not shared, or took the call for its own page's)"
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "echo-studio"
    db: DB
    stop: threading.Event
    about: dict  # /api/health: contract (what runners compare), version (the unit's hash), pid
    sharing: "sharing.Live | None"  # listening on every address: the machine's token now, another machine brings it
    via = ""  # how the request came in: "local" (this machine's page or runner) or "token"

    def log_message(self, *args) -> None:  # quiet: no console under autostart
        pass

    def reply(self, code: int, body, kind: str = "application/json") -> None:
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        try:
            self.end_headers()
            self.wfile.write(data)
        except ConnectionError:  # the asker left (the page lets go of reads it no longer shows): nothing failed
            self.close_connection = True

    def guard(self, post: bool, path: str) -> bool:
        """This machine's browser and runners, or another machine's Studio with the token (`access`)."""
        h = self.headers
        token = self.sharing() if self.sharing else ""
        why = access(self.client_address[0], h.get("Host"), h.get("Origin"), h.get("Authorization"), token, post, path)
        self.via = "local" if local(self.client_address[0], h.get("Host"), h.get("Origin"), post) else "token"
        if why:
            self.reply(403, {"error": why})
            return False
        return True

    def proxy(self, path: str, query: str, body: dict | None) -> None:
        """`/api/remote/<id>/<path>`: the page's API call to a remote Studio, its answer passed through."""
        rid, _, rest = path[len("/api/remote/"):].partition("/")
        if rest not in (REMOTE_GET if body is None else REMOTE_POST):
            return self.reply(404, {"error": "not found"})
        remote = self.db.remote(int(rid)) if rid.isascii() and rid.isdigit() and len(rid) < 19 else None
        if not remote:
            return self.reply(404, {"error": "unknown studio"})
        try:
            code, data, kind = remote_call(remote, rest, query, body)
        except Unreachable as e:
            return self.reply(502, {"error": f"{remote['name']} does not answer: {e}"})
        self.reply(code, data, kind)

    def do_GET(self) -> None:
        u = urlsplit(self.path)
        if not self.guard(False, u.path):
            return
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path.startswith("/api/remote/"):
            return self.proxy(u.path, u.query, None)
        if u.path == "/api/remotes":
            return self.reply(200, self.db.remotes())
        if u.path in ("/", "/index.html"):
            return self.reply(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        name = u.path.lstrip("/")
        if name in STATIC_FILES:
            return self.reply(200, (STATIC / name).read_bytes(), STATIC_FILES[name])
        if u.path == "/api/health":
            return self.reply(200, {**self.about, "access": self.via})
        if u.path == "/api/runners":
            return self.reply(200, self.db.runners())
        if u.path in ("/api/runners/details", "/api/tasks", "/api/tasks/log", "/api/tests", "/api/status"):
            r = self.db.get(q.get("root", ""))
            if not r:
                return self.reply(404, {"error": "unknown runner"})
            if u.path == "/api/tasks/log":
                if not q.get("id", "").isdigit():
                    return self.reply(400, {"error": "id is required"})
                return self.reply(200, feed(r, "tasks", "log", q["id"]))
            if u.path == "/api/tests":
                return self.reply(200, tests(r))
            if u.path == "/api/status":
                return self.reply(200, status(r))
            return self.reply(200, (details if u.path.endswith("details") else tasks)(r))
        self.reply(404, {"error": "not found"})

    def do_POST(self) -> None:
        try:  # read before any answer: a body left unread makes Windows reset the connection before the 403 arrives
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        except ValueError:
            raw = None
        path = urlsplit(self.path).path
        if not self.guard(True, path):
            return
        try:
            if raw is None:
                raise ValueError
            data = json.loads(raw or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self.reply(400, {"error": "a JSON body is expected"})
        if path.startswith("/api/remote/"):
            return self.proxy(path, "", data)
        if path == "/api/remotes/add":
            return self.add_remote(data)
        if path == "/api/remotes/remove":
            rid = data.get("id")
            if not isinstance(rid, int) or isinstance(rid, bool):
                return self.reply(400, {"error": "id is required"})
            return self.reply(200, {"ok": self.db.remove_remote(rid)})
        if path == "/api/beat":
            if not data.get("root"):
                return self.reply(400, {"error": "root is required"})
            self.db.beat(data)
            return self.reply(200, {"ok": True})
        if path == "/api/exit":
            self.reply(200, {"ok": True})
            self.stop.set()
            return
        if path in ("/api/runners/start", "/api/runners/stop", "/api/runners/forget"):
            r = self.db.get(str(data.get("root", "")))
            if not r:
                return self.reply(404, {"error": "unknown runner"})
            return self.reply(*act(self.db, r, path.rsplit("/", 1)[1]))
        self.reply(404, {"error": "not found"})

    def add_remote(self, data: dict) -> None:
        """A remote Studio saved only once it answers its health with the token."""
        token = data.get("token")
        if not isinstance(token, str) or not token.strip():
            return self.reply(400, {"error": "the token is required: `studio share` prints it on that machine"})
        try:
            url = normal_url(data.get("url") if isinstance(data.get("url"), str) else "")
        except ValueError as e:
            return self.reply(400, {"error": str(e)})
        token = token.strip()
        why = check_remote(url, token, self.about["contract"])
        if why:
            return self.reply(400, {"error": why})
        name = data.get("name").strip() if isinstance(data.get("name"), str) else ""
        rid = self.db.add_remote(name or urlsplit(url).hostname, url, token)
        self.reply(200, {"id": rid, "name": name or urlsplit(url).hostname, "url": url})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows: SO_REUSEADDR lets a second server bind the same port; there it must fail instead
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def log_without_console(api) -> None:
    """pythonw (autostart) runs Studio with no stdout and stderr: what it prints or fails with goes to Studio's log."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log = api.store("log").path / "studio.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    stream = open(log, "a", encoding="utf-8", errors="replace", buffering=1)
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def serve(api, port: int | None = None) -> int:
    """Serves until /api/exit. The port must bind (else another Studio runs: exit 1); on every address when the
    machine shares Studio (its machine token set, sharing.bind_host), else on 127.0.0.1 and answering no token; the
    token cleared meanwhile, it goes on on 127.0.0.1 within a second (and refuses it at once). Port 80, for
    http://echo.localhost without a port, only with the default port and only on 127.0.0.1; taken (also by a Studio
    being replaced): tried again every 10 s."""
    log_without_console(api)
    port = port or api.settings["port"]
    live = sharing.Live(api)
    shared = sharing.bind_host(port, live()) == sharing.EVERY
    stop = threading.Event()
    # version: a text, so a runner from before units (it compares a number) never takes this Studio for older;
    # shared: what `studio share` confirms after the restart
    about = {"contract": api.unit.contract, "version": api.unit.version, "pid": os.getpid(), "shared": shared}
    handler = type("H", (Handler,), {"db": DB(api.store("runners").path / "studio.db"), "stop": stop, "about": about,
                                     "sharing": live if shared else None})
    try:
        servers = [Server((sharing.EVERY if shared else sharing.LOOPBACK, port), handler)]
    except OSError as e:
        print(f"studio: port {port} is taken ({e})", file=sys.stderr)
        return 1
    lock = threading.Lock()

    def run(s: Server) -> None:
        with lock:
            servers.append(s) if s not in servers else None
        s.serve_forever()

    def port80() -> None:
        while not stop.is_set():
            try:
                s = Server((sharing.LOOPBACK, sharing.LOCAL_PORT), handler)
            except OSError:
                stop.wait(10)
                continue
            if stop.is_set():
                s.server_close()
                return
            threading.Thread(target=run, args=(s,), daemon=True).start()
            return

    def unshare() -> bool:
        """The machine's token cleared: off every address, on 127.0.0.1 on the same port; False when that fails."""
        handler.sharing = None
        about["shared"] = False
        wide = servers[0]
        wide.shutdown()
        wide.server_close()
        with lock:
            servers.remove(wide)
        try:
            near = Server((sharing.LOOPBACK, port), handler)
        except OSError as e:
            print(f"studio: port {port} on 127.0.0.1 is taken ({e})", file=sys.stderr)
            return False
        with lock:
            servers.insert(0, near)
        threading.Thread(target=run, args=(near,), daemon=True).start()
        return True

    threading.Thread(target=run, args=(servers[0],), daemon=True).start()
    if port == DEFAULT_PORT:
        threading.Thread(target=port80, daemon=True).start()
    try:
        while not stop.wait(1):  # a timeout keeps Ctrl+C working on Windows
            if handler.sharing and not handler.sharing() and not unshare():
                stop.set()
    except KeyboardInterrupt:
        stop.set()
    with lock:
        for s in servers:
            s.shutdown()
            s.server_close()
    return 0
