"""Studio's server: runners' beats in, the page and its API out. Standard library only, one process per machine.
Every project's data comes from the project itself: `studio feed <unit> <command>` through its own client, on the set
it pins, with the python and PATH of its runner's last beat.

Other machines (machine settings `share`, `token`, `peers`): a Studio with `share` on listens on every interface and
answers another machine's request only with its `token` (header X-Echo-Token; any Host then, an IP or a name), the
read API and start/stop/forget, never a beat or an exit. A Studio with `peers` ({name, url, token}) shows their
runners beside its own, each as `<peer>::<root>`, and passes their requests on: the data stays where the clone is."""
import hmac
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit
import urllib.error
import urllib.request

from .beacon import client_of

DEAD_AFTER = 30  # seconds without a beat: the runner is gone
DEFAULT_PORT = 4747  # with it Studio also takes port 80, for http://echo.localhost
HOSTS = ("localhost", "127.0.0.1", "echo.localhost", "[::1]")  # what the browser may call Studio
STATUS_TIMEOUT = 40  # the pipeline status: its reporters run in parallel, git reads on top
TOKEN_HEADER = "X-Echo-Token"
SEP = "::"  # a peer's runner: "<peer>::<its root>" (a path never holds "::")
PEER_TIMEOUT = 5  # seconds for a peer's runner list: one gone machine must not hold the page
DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a peer is on the own network: no proxy
PEER_PATHS = ("/api/runners/details", "/api/tasks", "/api/tasks/log", "/api/tests", "/api/status")
SCHEMA = """
CREATE TABLE IF NOT EXISTS runners (root TEXT PRIMARY KEY, name TEXT, host TEXT, pid INTEGER, started TEXT,
    last_beat TEXT, stopped INTEGER NOT NULL DEFAULT 0, threads INTEGER, busy INTEGER, version TEXT, python TEXT,
    path TEXT, first_seen TEXT NOT NULL, forgotten INTEGER NOT NULL DEFAULT 0);
"""
BEAT_FIELDS = ("name", "host", "pid", "started", "threads", "busy", "version", "python", "path")
STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {"studio.js": "text/javascript; charset=utf-8", "tests_view.js": "text/javascript; charset=utf-8",
                "pipeline_view.js": "text/javascript; charset=utf-8", "studio.css": "text/css; charset=utf-8"}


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


def project_env(r: dict) -> dict:
    """The project's own environment: none of the echo variables of the run that started Studio (its set, a
    chain's build, a pipeline's test selection) and no PYTHONPATH of Studio's set; the PATH of the runner's beat."""
    env = {k: v for k, v in os.environ.items() if k == "ECHO_HOME" or not k.startswith("ECHO_")}
    env.pop("PYTHONPATH", None)
    if r.get("path"):
        env["PATH"] = r["path"]
    return env


def project_call(r: dict, *args: str, timeout: float = 20) -> subprocess.CompletedProcess:
    """`python _echo/client/echo.py ...` in the runner's project, with the python of its last beat."""
    python = r.get("python") if r.get("python") and Path(r["python"]).exists() else sys.executable
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return subprocess.run([python, str(client_of(r["root"])), *args], cwd=r["root"], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=project_env(r), timeout=timeout,
                          creationflags=flags, stdin=subprocess.DEVNULL)


ABSENT = object()


def feed(r: dict, unit: str, command: str, *args: str, timeout: float = 20, absent=None):
    """A unit's `--json` output in the project; {"error"} when it fails; `absent` (None: an error saying so) when
    the project's set has no `unit`."""
    try:
        p = project_call(r, "studio", "feed", unit, command, *args, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return {"error": str(e)}
    if p.returncode != 0:
        return {"error": (p.stderr or p.stdout).strip()}
    try:
        data = json.loads(p.stdout)
    except ValueError:
        return {"error": p.stdout.strip()[:500]}
    if data == {"absent": unit}:
        return {"error": f"the project has no {unit} unit"} if absent is None else absent
    return data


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
    return {"tests": feed(r, "tests", "list", timeout=60, absent=[])}  # no tests unit: nothing to list


# --- other machines ---

def peer_of(peers: list[dict], root: str) -> tuple[dict, str] | None:
    """(the peer, its runner's root) for a `<peer>::<root>` key; None for a runner of this machine."""
    name, sep, real = root.partition(SEP)
    if not sep:
        return None
    return next(((p, real) for p in peers if p.get("name") == name), None) or ({"name": name, "missing": True}, real)


def peer_call(peer: dict, path: str, query: dict | None = None, body: dict | None = None,
              timeout: float = STATUS_TIMEOUT + 5):
    """A peer Studio's answer as JSON ({"error"} when it does not answer or refuses)."""
    if peer.get("missing"):
        return {"error": f"no peer {peer['name']!r} in the machine setting studio.peers"}
    url = peer["url"].rstrip("/") + path + ("?" + urlencode(query) if query else "")
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers={TOKEN_HEADER: str(peer.get("token") or ""),
                                                          "Content-Type": "application/json"})
    try:
        with DIRECT.open(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8"))
        except ValueError:
            return {"error": f"{peer['name']}: HTTP {e.code}"}
    except (OSError, ValueError) as e:
        return {"error": f"{peer['name']} ({peer['url']}) does not answer: {e}"}


def peer_runners(peers: list[dict]) -> list[dict]:
    """Every peer's runners, keyed `<peer>::<root>`, asked at once; a peer that does not answer is one row saying so."""
    out: dict[str, list[dict]] = {}

    def ask(p: dict) -> None:
        got = peer_call(p, "/api/runners", timeout=PEER_TIMEOUT)
        if isinstance(got, list):
            out[p["name"]] = [{**r, "root": f"{p['name']}{SEP}{r['root']}", "peer": p["name"]} for r in got]
        else:
            out[p["name"]] = [{"root": f"{p['name']}{SEP}", "name": str(got.get("error")), "peer": p["name"],
                               "host": p["name"], "alive": False, "missing": False, "stopped": 1, "last_beat": None}]

    threads = [threading.Thread(target=ask, args=(p,), daemon=True) for p in peers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(PEER_TIMEOUT + 1)
    return [r for p in peers for r in out.get(p["name"], [])]


def host_ok(host: str | None) -> bool:
    if not host:
        return False
    name = host.rsplit(":", 1)[0] if not host.endswith("]") else host
    return name.lower() in HOSTS


class Handler(BaseHTTPRequestHandler):
    server_version = "echo-studio"
    db: DB
    stop: threading.Event
    about: dict  # /api/health: contract (what runners compare), version (the unit's hash), pid
    token: str = ""  # share on: what another machine's request carries; "" (share off): none comes in
    peers: list = []  # [{name, url, token}]: other machines' Studios shown here
    remote: bool = False  # this request came from another machine, with the token

    def log_message(self, *args) -> None:  # quiet: no console under autostart
        pass

    def reply(self, code: int, body, kind: str = "application/json") -> None:
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def guard(self, post: bool) -> bool:
        """Only this machine's browser and runners: a known Host (DNS rebinding); a POST without an Origin
        (runners) or from Studio's own page (another site's page cannot press start)."""
        self.remote = False
        if not host_ok(self.headers.get("Host")):
            given = self.headers.get(TOKEN_HEADER) or ""
            if not (self.token and hmac.compare_digest(given.encode(), self.token.encode())):
                self.reply(403, {"error": "unknown host" if not given else "wrong token"})
                return False
            self.remote = True  # another machine's Studio: the API only, no beat, no exit, no page
            return True
        origin = self.headers.get("Origin")
        if post and origin and not host_ok(urlsplit(origin).netloc):
            self.reply(403, {"error": "foreign origin"})
            return False
        return True

    def do_GET(self) -> None:
        if not self.guard(False):
            return
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if self.remote and not u.path.startswith("/api/"):
            return self.reply(403, {"error": "another machine gets the API only"})
        if u.path in PEER_PATHS and (at := peer_of(self.peers, q.get("root", ""))):
            return self.reply(200, peer_call(at[0], u.path, {**q, "root": at[1]}))
        if u.path in ("/", "/index.html"):
            return self.reply(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        name = u.path.lstrip("/")
        if name in STATIC_FILES:
            return self.reply(200, (STATIC / name).read_bytes(), STATIC_FILES[name])
        if u.path == "/api/health":
            return self.reply(200, self.about)
        if u.path == "/api/runners":
            return self.reply(200, self.db.runners() + ([] if self.remote else peer_runners(self.peers)))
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
        if not self.guard(True):
            return
        try:
            if raw is None:
                raise ValueError
            data = json.loads(raw or b"{}")
        except ValueError:
            return self.reply(400, {"error": "a JSON body is expected"})
        path = urlsplit(self.path).path
        if self.remote and path in ("/api/beat", "/api/exit"):
            return self.reply(403, {"error": "not from another machine"})
        if path in ("/api/runners/start", "/api/runners/stop", "/api/runners/forget") and \
                (at := peer_of(self.peers, str(data.get("root", "")))):
            return self.reply(200, peer_call(at[0], path, body={**data, "root": at[1]}))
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
            action = path.rsplit("/", 1)[1]
            if action == "forget":
                return self.reply(200, {"ok": self.db.forget(r["root"])})
            if missing(r):
                return self.reply(409, {"error": "the project folder is gone"})
            args = ("runner", "start", "--detach") if action == "start" else ("runner", "stop")
            try:
                p = project_call(r, *args)
            except (OSError, subprocess.TimeoutExpired) as e:
                return self.reply(500, {"error": str(e)})
            return self.reply(200 if p.returncode == 0 else 500,
                              {"ok": p.returncode == 0, "output": (p.stdout + p.stderr).strip()})
        self.reply(404, {"error": "not found"})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # Windows: SO_REUSEADDR lets a second server bind the same port; there it must fail instead
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(api, port: int | None = None) -> int:
    """Serves until /api/exit. The port must bind (else another Studio runs: exit 1). Port 80, for
    http://echo.localhost without a port, only with the default port; taken (also by a Studio being replaced):
    tried again every 10 s."""
    port = port or api.settings["port"]
    stop = threading.Event()
    # version: a text, so a runner from before units (it compares a number) never takes this Studio for older
    about = {"contract": api.unit.contract, "version": api.unit.version, "pid": os.getpid()}
    share = bool(api.settings.get("share"))
    token = str(api.settings.get("token") or "") if share else ""
    if share and not token:
        print("studio: share is on but the machine setting studio.token is empty: `studio share` makes one",
              file=sys.stderr)
        return 1
    handler = type("H", (Handler,), {"db": DB(api.store("runners").path / "studio.db"), "stop": stop, "about": about,
                                     "token": token, "peers": list(api.settings.get("peers") or [])})
    try:
        servers = [Server(("0.0.0.0" if share else "127.0.0.1", port), handler)]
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
                s = Server(("127.0.0.1", 80), handler)
            except OSError:
                stop.wait(10)
                continue
            if stop.is_set():
                s.server_close()
                return
            threading.Thread(target=run, args=(s,), daemon=True).start()
            return

    threading.Thread(target=run, args=(servers[0],), daemon=True).start()
    if port == DEFAULT_PORT:
        threading.Thread(target=port80, daemon=True).start()
    try:
        while not stop.wait(1):  # a timeout keeps Ctrl+C working on Windows
            pass
    except KeyboardInterrupt:
        stop.set()
    with lock:
        for s in servers:
            s.shutdown()
            s.server_close()
    return 0
