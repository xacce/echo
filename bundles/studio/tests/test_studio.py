"""studio: the server (beats, the page, this machine only unless shared), what it reads from a project through the
project's own client, starting and replacing it, sharing it with another machine's Studio (token, guard, proxy), the
page's pure views (node)."""
import contextlib
import http.client
import io
import json
import os
import re
import shutil
import socket
import struct
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from echo import detach
from echo.testkit import TestCase, environ, module

server = module("studio.server")
calls = module("studio.calls")
beacon = module("studio.beacon")
cli = module("studio.cli")
sharing = module("studio.sharing")
autostart = module("studio.autostart")
STATIC = server.STATIC

# A fixture unit named like the one Studio reads tasks from: its commands print what they were given.
TASKS = {"name": "tasks", "description": "a fixture: prints its arguments.", "api": 1,
         "commands": {"list": "fx:list", "statuses": "fx:statuses", "log": "fx:log"}}
FX = '''import json, os


def list(api, argv):
    print(json.dumps([{"id": 1, "argv": argv, "leaked": bool(os.environ.get("ECHO_LEAK"))}]))


def statuses(api, argv):
    print(json.dumps({"statuses": ["draft", "done"]}))


def log(api, argv):
    if argv[0] == "9":
        raise api.EchoError("no task 9")
    print(json.dumps([{"event": "created", "task": argv[0]}]))
'''


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def tags(*names):
    """Tags of the tests adapter (`@tags` as tests-python reads it), as a decorator on a class or method."""
    return lambda item: item


def lan_ip() -> str | None:
    """An IPv4 address of this machine other than loopback: a client from it is not loopback to a server here."""
    for ip in cli.addresses()[1:]:
        try:
            with socket.socket() as s:
                s.bind((ip, 0))
            return ip
        except OSError:
            continue
    return None


def request(port, method, path, body=None, host=None, origin=None, address="127.0.0.1", token=None):
    c = http.client.HTTPConnection(address, port, timeout=30)
    headers = {"Host": host or f"echo.localhost:{port}", "Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    c.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if r.getheader("Content-Type", "").startswith("application/json") else data


def machine(project, **settings) -> None:
    (project.home / "settings.json").write_text(json.dumps({"studio": settings}), encoding="utf-8")


class StudioServerTests(TestCase):
    """The server in this process, on a free port, its database in the machine store of a temporary ECHO_HOME."""

    def setUp(self):
        tmp = self.temp_root()
        u = tmp / "tasks"
        (u / "src").mkdir(parents=True)
        (u / "unit.json").write_text(json.dumps(TASKS), encoding="utf-8")
        (u / "src" / "fx.py").write_text(FX, encoding="utf-8")
        self.p = self.project(units=["studio"], extra=[u])
        self.port = free_port()
        machine(self.p, port=self.port, autostart=False)
        self.api = self.p.api("studio")
        self.enterContext(environ({"ECHO_HOME": str(self.p.home), "ECHO_LEAK": "1"}))
        t = threading.Thread(target=server.serve, args=(self.api,), daemon=True)
        t.start()
        self.addCleanup(lambda: (request(self.port, "POST", "/api/exit", {}), t.join(5)))
        self.assertTrue(beacon.wait(self.api, 10, up=True), "the server does not answer")

    def beat(self, root, **kw):
        return request(self.port, "POST", "/api/beat", {"root": str(root), "python": sys.executable, **kw})

    def test_health_is_the_units_contract_and_hash(self):
        h = request(self.port, "GET", "/api/health")[1]
        self.assertEqual((h["contract"], h["version"], h["pid"]), (self.api.unit.contract, self.api.unit.version,
                                                                   os.getpid()))
        self.assertTrue((self.api.store("runners").path / "studio.db").is_file())

    def test_beats_list_and_forget(self):
        root = str(self.p.tmp / "gone")
        self.assertEqual(self.beat(root, name="proj", pid=7, threads=8, busy=2)[0], 200)
        [r] = request(self.port, "GET", "/api/runners")[1]
        self.assertEqual((r["root"], r["name"], r["busy"], r["alive"], r["missing"]), (root, "proj", 2, True, True))
        self.beat(root, stopped=True)
        self.assertFalse(request(self.port, "GET", "/api/runners")[1][0]["alive"])
        self.assertEqual(request(self.port, "POST", "/api/runners/forget", {"root": root})[1], {"ok": True})
        self.assertEqual(request(self.port, "GET", "/api/runners")[1], [])
        self.beat(root)  # a runner that starts again is back
        self.assertEqual(len(request(self.port, "GET", "/api/runners")[1]), 1)
        self.assertEqual(request(self.port, "POST", "/api/runners/start", {"root": root})[0], 409)  # folder gone

    def test_page(self):
        status, page = request(self.port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"echo studio", page)
        self.assertIn(b"pipeline_view.js", page)
        self.assertIn(b'<script src="/studios_view.js">', page)
        self.assertIn(b'<nav id="studios">', page)
        for name in ("studio.js", "tests_view.js", "pipeline_view.js", "studios_view.js", "studio.css"):
            self.assertEqual(request(self.port, "GET", "/" + name)[0], 200)
        for name in ("/server.py", "/../server.py", "/static/index.html"):
            self.assertEqual(request(self.port, "GET", name)[0], 404)

    def test_a_project_is_read_through_its_own_client_on_its_own_set(self):
        """Every read is `studio feed` in the project: a unit its set lacks is absent, not an error; Studio's own
        echo variables (its set, a chain's build) never reach the project."""
        root = self.p.root
        self.beat(root, name="p")
        q = "?root=" + quote(str(root))
        d = request(self.port, "GET", "/api/tasks" + q)[1]
        self.assertEqual(d["tasks"], [{"id": 1, "argv": ["--json"], "leaked": False}])
        self.assertEqual(d["statuses"], {"statuses": ["draft", "done"]})
        with environ({"ECHO_BUILD": str(self.p.tmp / "not-a-set")}):
            self.assertEqual(request(self.port, "GET", "/api/tasks/log" + q + "&id=2")[1],
                             [{"event": "created", "task": "2"}])
        self.assertIn("no task 9", request(self.port, "GET", "/api/tasks/log" + q + "&id=9")[1]["error"])
        self.assertEqual(request(self.port, "GET", "/api/tasks/log" + q + "&id=x")[0], 400)
        self.assertEqual(request(self.port, "GET", "/api/tests" + q)[1], {"tests": []})  # no tests unit: empty
        self.assertEqual(request(self.port, "GET", "/api/status" + q)[1],
                         {"error": "the project has no versions unit"})
        self.assertEqual(request(self.port, "GET", "/api/runners/details" + q)[1]["status"],
                         {"error": "the project has no runner unit"})
        self.assertNotIn("problems", request(self.port, "GET", "/api/runners/details" + q)[1])
        for path in ("/api/tasks", "/api/status", "/api/tests"):
            self.assertEqual(request(self.port, "GET", path + "?root=nowhere")[0], 404)

    def test_feed_of_a_unit_the_set_lacks(self):
        r = self.p.run("studio", "feed", "tests", "list")
        self.assertEqual((r.returncode, json.loads(r.stdout)), (0, {"absent": "tests"}), r.stderr)

    def test_only_this_machine(self):
        self.assertEqual(request(self.port, "GET", "/api/runners", host="evil.example")[0], 403)
        self.assertEqual(request(self.port, "GET", "/api/runners", host=f"localhost:{self.port}")[0], 200)
        beat = {"root": "x"}
        self.assertEqual(request(self.port, "POST", "/api/beat", beat, origin="https://evil.example")[0], 403)
        self.assertEqual(request(self.port, "POST", "/api/beat", beat,
                                 origin=f"http://echo.localhost:{self.port}")[0], 200)

    def test_a_refused_post_gets_its_403_when_the_body_comes_late(self):
        body = b'{"root": "x"}'
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as c:
            c.sendall(f"POST /api/beat HTTP/1.1\r\nHost: echo.localhost:{self.port}\r\nOrigin: https://evil.example\r\n"
                      f"Content-Length: {len(body)}\r\n\r\n".encode())
            time.sleep(0.2)  # a busy client: http.client sends the body apart from the headers
            c.sendall(body)
            time.sleep(0.2)  # an answer sent before the body was read: Windows resets and drops it
            self.assertIn(b" 403 ", c.recv(65536).split(b"\r\n")[0])

    def test_second_server_on_the_port_fails(self):
        self.assertEqual(server.serve(self.api), 1)


# Fixture units of a slow project: a read writes a line per process into `began` and answers once `go` is there (fails
# when `fail` is), with a child of its own that holds its output while `nest` is there; a runner whose start detaches a process of its own and, while `hang` is there, does not return.
SLOW = {"tasks": ("list statuses log", '''import json, os, subprocess, sys, time
from pathlib import Path


def list(api, argv):
    if Path("nest").exists():
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
        Path("child").write_text(str(child.pid))
    with open("began", "a") as f:
        f.write(f"{os.getpid()}\\n")
    while not Path("go").exists():
        time.sleep(0.05)
    if Path("fail").exists():
        raise api.EchoError("the tasks are broken")
    print(json.dumps([{"pid": os.getpid()}]))


def statuses(api, argv):
    print(json.dumps({"statuses": []}))


log = statuses
'''), "runner": ("start stop", '''import os, sys, time
from pathlib import Path

CHILD = "import os, sys, time; open(sys.argv[1] + '.tmp', 'w').write(str(os.getpid())); " \\
        "os.replace(sys.argv[1] + '.tmp', sys.argv[1]); time.sleep(300)"


def start(api, argv):
    Path("starter").write_text(str(os.getpid()))
    print(api.detach([sys.executable, "-c", CHILD, str(Path("runner").resolve())]) or "started")
    while Path("hang").exists():
        time.sleep(0.05)
    return 0


def stop(api, argv):
    print("asked")
''')}


def alive(pid: int) -> bool:
    """The process runs: an ended one nobody waited for yet (a zombie) does not."""
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"], capture_output=True, text=True,
                           errors="replace")
        return f'"{pid}"' in r.stdout
    r = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
    return bool(r.stdout.strip()) and not r.stdout.strip().startswith("Z")


def until(fact, what: str, seconds: float = 60):
    """What `fact` returns once it is true."""
    end = time.time() + seconds
    while not (got := fact()):
        if time.time() > end:
            raise AssertionError(f"never: {what}")
        time.sleep(0.05)
    return got


def kill(pid: int) -> None:
    """The process ended and gone."""
    subprocess.run(["taskkill", "/F", "/PID", str(pid)] if os.name == "nt" else ["kill", "-9", str(pid)],
                   capture_output=True)
    until(lambda: not alive(pid), f"{pid} killed", 10)


def pid_in(file: Path) -> int:
    return int(until(lambda: file.exists() and file.read_text().strip(), f"{file.name} written"))


# A Studio's process in a session's job (killed when it closes, no breakaway), WMI failing with a CIM error: a call
# that detaches a runner and is then timed out while its starter still lives.
IN_SESSION = '''import ctypes, ctypes.wintypes as w, json, subprocess, sys, time
from pathlib import Path
sys.path += sys.argv[1:3]
import calls
tmp = Path(sys.argv[3])
k = ctypes.WinDLL("kernel32")
k.CreateJobObjectW.restype = k.OpenProcess.restype = w.HANDLE
job = w.HANDLE(k.CreateJobObjectW(None, None))
info = (ctypes.c_byte * 144)()
info[16:20] = (0x2000).to_bytes(4, "little")  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
assert k.SetInformationJobObject(job, 9, info, 144) and k.AssignProcessToJobObject(job, w.HANDLE(-1))
RUNNER = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(300)"
STARTER = """
import os, sys, time
from pathlib import Path
sys.path.append(sys.argv[1])
import detach
broken = detach.WMI_CREATE.replace("Win32_Process", "Win32_EchoNoSuchClass")
assert broken != detach.WMI_CREATE
detach.WMI_CREATE = broken
tmp = Path(sys.argv[2])
(tmp / "starter").write_text(str(os.getpid()))
note = detach.start([sys.executable, "-c", sys.argv[3], str(tmp / "runner")], tmp)
(tmp / "note").write_text(note or "none")
time.sleep(300)
"""


def read(name):
    end = time.time() + 60
    while time.time() < end:
        if (tmp / name).exists() and (tmp / name).read_text():
            return (tmp / name).read_text()
        time.sleep(0.05)
    raise SystemExit(f"{name} never appeared")


def alive(pid):
    h = w.HANDLE(k.OpenProcess(0x100000, False, pid))  # SYNCHRONIZE
    return bool(h) and k.WaitForSingleObject(h, 1000) == 258  # WAIT_TIMEOUT: a second on, it still runs


def wait(tree, timeout):
    read("runner"), read("note")
    raise subprocess.TimeoutExpired("start", timeout)


calls.Tree.wait = wait
try:
    calls.run([sys.executable, "-c", STARTER, sys.argv[2], str(tmp), RUNNER], 20, cwd=tmp)
except subprocess.TimeoutExpired:
    pass
starter, runner = int(read("starter")), int(read("runner"))
print(json.dumps({"runner": runner, "note": read("note"), "starter_alive": alive(starter),
                  "runner_alive": alive(runner)}))
'''

# A runner's start: held (argv[4]) where detach looks at the helper that broke away, its pid written, or let through
STARTER = """
import os, sys, time
from pathlib import Path
sys.path.append(sys.argv[1])
import detach
tmp = Path(sys.argv[2])

def look(p):
    (tmp / "helper.tmp").write_text(str(p.pid))
    os.replace(tmp / "helper.tmp", tmp / "helper")
    time.sleep(300)

if sys.argv[4:]:
    detach._in_job = look
detach.start([sys.executable, "-c", sys.argv[3], str(tmp / "runner")], tmp)
"""
RUNNER = """
import os, sys, time
open(sys.argv[1] + ".tmp", "w").write(str(os.getpid()))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(300)
"""


@tags("cpu-low")
class SlowProjectTests(TestCase):
    """A project slower than whoever asks: one process per distinct read, and none left behind by a timeout."""

    def setUp(self):
        tmp, units = self.temp_root(), []
        for name, (commands, code) in SLOW.items():
            u = tmp / name
            (u / "src").mkdir(parents=True)
            (u / "unit.json").write_text(json.dumps({
                "name": name, "description": "a fixture: a slow project.", "api": 1,
                "commands": {c: f"fx:{c}" for c in commands.split()}}), encoding="utf-8")
            (u / "src" / "fx.py").write_text(code, encoding="utf-8")
            units.append(u)
        self.p = self.project(units=["studio"], extra=units)
        self.port = free_port()
        machine(self.p, port=self.port, autostart=False)
        self.enterContext(environ({"ECHO_HOME": str(self.p.home)}))
        api, self.root = self.p.api("studio"), self.p.root
        t = threading.Thread(target=server.serve, args=(api,), daemon=True)
        t.start()
        self.addCleanup(stop_server, self.port, t)
        self.assertTrue(beacon.wait(api, 10, up=True), "the server does not answer")
        request(self.port, "POST", "/api/beat", {"root": str(self.root), "python": sys.executable})
        self.r = server.DB(api.store("runners").path / "studio.db").get(str(self.root))
        self.addCleanup((self.root / "go").touch)  # no read of a failed test waits on

    def ask(self, answers: list) -> threading.Thread:
        """/api/tasks asked in a thread of its own, its tasks added to `answers`."""
        t = threading.Thread(target=lambda: answers.append(
            request(self.port, "GET", "/api/tasks?root=" + quote(str(self.root)))[1]["tasks"]), daemon=True)
        t.start()
        self.addCleanup(t.join, 60)
        return t

    def began(self) -> int:
        file = self.root / "began"
        return len(file.read_text().splitlines()) if file.exists() else 0

    def joined(self, n: int) -> None:
        """`n` askers have come for the tasks list."""
        until(lambda: self.asked.count("list") >= n, f"{n} askers")

    def watch_askers(self) -> None:
        self.asked, get = [], server.READS.get

        def counted(root, args, run):
            self.asked.append(args[3])
            return get(root, args, run)
        self.enterContext(mock.patch.object(server.READS, "get", counted))

    def test_identical_reads_in_flight_share_one_process(self):
        self.watch_askers()
        answers = []
        threads = [self.ask(answers) for _ in range(5)]
        self.joined(5)
        until(self.began, "the read began")
        (self.root / "go").touch()
        for t in threads:
            t.join(60)
        self.assertEqual((len(answers), self.began()), (5, 1), answers)
        self.assertEqual(answers, [answers[0]] * 5)
        self.ask(answers).join(60)  # answered: the next one asks the project again
        self.assertEqual(self.began(), 2)

    def test_a_failed_read_answers_every_asker_of_it(self):
        self.watch_askers()
        (self.root / "fail").touch()
        answers = []
        threads = [self.ask(answers) for _ in range(3)]
        self.joined(3)
        until(self.began, "the read began")
        (self.root / "go").touch()
        for t in threads:
            t.join(60)
        self.assertEqual((len(answers), self.began()), (3, 1), answers)
        for a in answers:
            self.assertIn("the tasks are broken", a["error"])
        (self.root / "fail").unlink()
        self.ask(answers).join(60)  # the failure is not kept: the next read is a new one
        self.assertEqual((self.began(), len(answers[3])), (2, 1), answers)

    def test_a_read_asked_after_a_change_never_joins_one_begun_before(self):
        answers, threads = [], []
        for n, action in enumerate(("start", "stop", "forget"), 1):
            threads.append(self.ask(answers))
            until(lambda: self.began() == n, f"read {n} began, after the change before it")
            code, body = request(self.port, "POST", f"/api/runners/{action}", {"root": str(self.root)})
            self.assertEqual(code, 200, body)
            if action == "start":
                self.kill_later(pid_in(self.root / "runner"))
        threads.append(self.ask(answers))
        until(lambda: self.began() == 4, "the read after the forget began")
        (self.root / "go").touch()
        for t in threads:
            t.join(60)
        self.assertEqual(len({a[0]["pid"] for a in answers}), 4, answers)  # each got its own process's answer

    def test_an_asker_gone_before_its_answer_is_no_failure(self):
        """The page aborts the reads of what it no longer shows: no traceback in Studio's log for each."""
        replied, reply = threading.Event(), server.Handler.reply

        def answered(handler, *args):
            reply(handler, *args)
            replied.set()
        with mock.patch.object(server.Handler, "reply", answered):
            with socket.create_connection(("127.0.0.1", self.port), timeout=30) as c:
                c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh" if os.name == "nt" else "ii", 1, 0))
                c.sendall(f"GET /api/tasks?root={quote(str(self.root))} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
                until(self.began, "the read began")
            (self.root / "go").touch()
            self.assertTrue(replied.wait(60), "the reply to the asker that left failed")

    def kill_later(self, pid: int) -> None:
        self.addCleanup(kill, pid)

    def timed_out(self, once) -> contextlib.AbstractContextManager:
        """Calls whose time is up as soon as `once` returns: a real tree at the moment that matters, no guessed
        seconds."""
        def wait(tree, timeout):
            once()
            raise subprocess.TimeoutExpired(tree.p.args, timeout)
        return mock.patch.object(calls.Tree, "wait", wait)

    def test_a_timeout_leaves_no_process_of_the_read(self):
        (self.root / "nest").touch()
        over = []

        def time_is_up():
            pid_in(self.root / "began")
            over.append(time.monotonic())
        with self.timed_out(time_is_up):
            got = server.feed(self.r, "tasks", "list")
        took = time.monotonic() - over[0]
        command, child = pid_in(self.root / "began"), pid_in(self.root / "child")
        self.kill_later(child)  # only when the test fails
        self.assertIn("timed out after 20 seconds", got["error"])
        self.assertLess(took, 10)  # the child would hold the output for 300 s
        until(lambda: not alive(command), "the read's command ended", 10)
        until(lambda: not alive(child), "the command's own child ended", 10)

    def test_a_started_runner_outlives_the_call_and_a_timeout_of_it(self):
        file, starter = self.root / "runner", self.root / "starter"
        code, body = request(self.port, "POST", "/api/runners/start", {"root": str(self.root)})
        self.assertEqual((code, body["ok"]), (200, True), body)
        first = pid_in(file)
        self.kill_later(first)
        for f in (file, starter):
            f.unlink()
        (self.root / "hang").touch()  # its starter lives on: the runner is still a child of the call
        self.addCleanup((self.root / "hang").unlink, missing_ok=True)
        with self.timed_out(lambda: pid_in(file)):
            code, body = request(self.port, "POST", "/api/runners/start", {"root": str(self.root)})
        self.assertEqual(code, 500, body)
        second = pid_in(file)
        self.kill_later(second)
        until(lambda: not alive(pid_in(starter)), "the call's process ended", 10)
        self.assertEqual((alive(first), alive(second)), (True, True))


class CallTests(unittest.TestCase):
    """calls.py alone, on plain processes."""

    def test_its_output_and_code(self):
        r = calls.run([sys.executable, "-c", "import sys; print('out'); sys.stderr.write('err'); "
                                             "sys.exit(3)"], 60)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (3, "out\n", "err"))

    def test_the_call_ends_with_its_client_whoever_still_holds_the_output(self):
        """A child left behind with the output open: neither an end nor a timeout waits for it."""
        child = "import time; time.sleep(120)"
        leave = f"import subprocess, sys; print(subprocess.Popen([sys.executable, '-c', {child!r}]).pid)"
        began = time.monotonic()
        r = calls.run([sys.executable, "-c", leave], 60)
        self.addCleanup(kill, int(r.stdout))
        self.assertLess(time.monotonic() - began, 60)
        self.assertTrue(alive(int(r.stdout)), "the child was to hold the output")
        with self.assertRaises(subprocess.TimeoutExpired):
            calls.run([sys.executable, "-c", leave + "; import time; time.sleep(60)"], 1)
        self.assertLess(time.monotonic() - began, 60)

    @unittest.skipUnless(os.name == "nt", "Windows jobs")
    def test_a_runner_that_cannot_leave_the_session_still_outlives_a_timeout_of_its_call(self):
        """Studio in a session's job that allows no breakaway, WMI answering with an error: detach's last way. The
        runner is out of the call, lives while the session does, and the warning says it dies with it."""
        tmp = self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        script = Path(tmp) / "session.py"
        script.write_text(IN_SESSION, encoding="utf-8")
        r = subprocess.run([sys.executable, str(script), str(Path(calls.__file__).parent),
                            str(Path(detach.__file__).parent), tmp], capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = json.loads(r.stdout)
        self.addCleanup(kill, got["runner"])
        self.assertEqual((got["starter_alive"], got["runner_alive"]), (False, True), got)
        self.assertIn("dies with the session", got["note"])
        until(lambda: not alive(got["runner"]), "the runner ended with the session, as warned", 10)

    @unittest.skipUnless(os.name == "nt", "Windows jobs")
    def test_a_timeout_amid_a_runners_start_leaves_nothing_and_the_next_start_runs(self):
        """The timeout falls where detach looks at what broke away: that is out of the call, its end is its own."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        argv = [sys.executable, "-c", STARTER, str(Path(detach.__file__).parent), str(tmp), RUNNER]

        def wait(tree, timeout):
            until((tmp / "helper").exists, "the start looks at its helper", 60)
            raise subprocess.TimeoutExpired("start", timeout)

        with mock.patch.object(calls.Tree, "wait", wait), self.assertRaises(subprocess.TimeoutExpired):
            calls.run([*argv, "held"], 20, cwd=tmp)
        helper = int((tmp / "helper").read_text())
        self.addCleanup(kill, helper)
        until(lambda: not alive(helper), "what broke away ended by itself", 20)
        self.assertFalse((tmp / "runner").exists())
        self.assertEqual(calls.run(argv, 60, cwd=tmp).returncode, 0)
        until((tmp / "runner").exists, "the next start runs", 60)
        self.addCleanup(kill, int((tmp / "runner").read_text()))

    def test_a_program_that_is_not_there_is_an_os_error(self):
        with self.assertRaises(OSError):
            calls.run([str(STATIC / "no-such-program")], 5)

    def test_a_feed_is_shared_only_by_the_same_project_unit_command_and_arguments(self):
        go, lock, ran, answers = threading.Event(), threading.Lock(), [], []

        def project_call(r, *args, timeout):
            with lock:
                ran.append((r["root"], *args[2:]))
            go.wait(30)
            return subprocess.CompletedProcess(args, 0, json.dumps([r["root"], *args[2:]]), "")

        distinct = [("/p", "tasks", "list"), ("/p", "tasks", "statuses"), ("/p", "tasks", "log", "1"),
                    ("/p", "tasks", "log", "2"), ("/p", "tests", "list"), ("/q", "tasks", "list")]
        with mock.patch.object(server, "project_call", project_call):
            threads = [threading.Thread(target=lambda a=a: answers.append((a, server.feed({"root": a[0]}, *a[1:]))))
                       for a in distinct]
            for t in threads:
                t.start()
            until(lambda: len(ran) == len(distinct), "every distinct read has its own run", 10)
            go.set()
            for t in threads:
                t.join(30)
        self.assertEqual(sorted(ran), sorted(distinct))
        self.assertEqual([list(a) for a, _ in answers], [got for _, got in answers])  # each its own answer

    def test_a_read_that_raises_reaches_every_asker_and_is_over(self):
        reads, asking, go = calls.Reads(), threading.Event(), threading.Event()
        got = []

        def fail():
            asking.set()
            go.wait(30)
            raise ValueError("broken")

        def ask():
            try:
                reads.get("/p", ("list",), fail)
            except ValueError as e:
                got.append(str(e))
        threads = [threading.Thread(target=ask) for _ in range(2)]
        for t in threads:
            t.start()
        asking.wait(30)
        self.assertEqual(reads.get("/p", ("other",), lambda: 1), 1)  # another read, another project: their own
        self.assertEqual(reads.get("/q", ("list",), lambda: 2), 2)
        go.set()
        for t in threads:
            t.join(30)
        self.assertEqual(got, ["broken", "broken"])
        self.assertEqual(reads.get("/p", ("list",), lambda: 3), 3)


class StartTests(TestCase):
    """`studio start` runs Studio as a process of its own from the project's set; a Studio of the same contract is
    kept, --force replaces it, one from before units (no contract) is replaced."""

    def setUp(self):
        self.p = self.project(units=["studio"])
        self.port = free_port()
        machine(self.p, port=self.port, autostart=False)
        self.api = self.p.api("studio")
        self.addCleanup(lambda: beacon.call(self.api, "/api/exit", {}) and beacon.wait(self.api, 10, up=False))

    def test_start_keep_force_status_stop(self):
        r = self.p.run("studio", "start")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"Studio started at http://echo.localhost:{self.port}", r.stdout)
        h = beacon.health(self.api)
        self.assertEqual((h["contract"], h["version"]), (self.api.unit.contract, self.api.unit.version))
        self.assertIn("runs at", self.p.run("studio", "start").stdout)  # the same contract: kept
        self.assertEqual(beacon.health(self.api)["pid"], h["pid"])
        self.assertIn("Studio replaced", self.p.run("studio", "start", "--force").stdout)
        self.assertNotEqual(beacon.health(self.api)["pid"], h["pid"])
        self.assertIn(f"runs at http://echo.localhost:{self.port}", self.p.run("studio", "status").stdout)
        self.assertIn("asked Studio to exit", self.p.run("studio", "stop").stdout)
        self.assertIsNone(beacon.wait(self.api, 10, up=False))
        r = self.p.run("studio", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not answer", r.stdout)

    def test_a_studio_from_before_units_is_replaced(self):
        self.assertEqual(beacon.contract({"version": 15, "pid": 1}), 0)
        self.assertEqual(beacon.contract({"contract": 1}), 1)


@tags("cpu-low")
class ServeLogTests(TestCase):
    """Studio's serve command without a console (pythonw autostart): what it prints or fails with goes to its log."""

    def test_failed_serve_without_console_is_in_the_studio_log(self):
        p = self.project(units=["studio"])
        port = free_port()
        machine(p, port=port, autostart=False)
        api = p.api("studio")
        holder = socket.socket()
        self.addCleanup(holder.close)
        holder.bind(("127.0.0.1", port))
        holder.listen(1)
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            code = cli.serve(api, [])
        self.assertEqual(code, 1)
        log = api.store("log").path / "studio.log"
        self.assertTrue(log.is_file())
        self.assertIn(f"port {port} is taken", log.read_text(encoding="utf-8"))

    def test_without_console_serves_and_logs_a_failed_request(self):
        p = self.project(units=["studio"])
        port = free_port()
        machine(p, port=port, autostart=False)
        api = p.api("studio")
        log = api.store("log").path / "studio.log"

        def run():
            with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
                server.serve(api)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        self.addCleanup(stop_server, port, t)
        self.assertTrue(beacon.wait(api, 10, up=True), studio_log(api))
        self.assertEqual(request(port, "GET", "/")[0], 200)
        self.assertEqual(request(port, "GET", "/api/health")[0], 200)
        root = str(p.root)
        beat = {"root": root, "python": sys.executable, "name": "p"}
        self.assertEqual(request(port, "POST", "/api/beat", beat)[0], 200)

        def broken(*args, **kwargs):
            raise RuntimeError("a failed request's error")

        with mock.patch.object(server, "feed", broken):
            with self.assertRaises((OSError, http.client.HTTPException)):
                request(port, "GET", "/api/tasks?root=" + quote(root))
        end = time.monotonic() + 10
        while time.monotonic() < end and "a failed request's error" not in log.read_text(encoding="utf-8"):
            time.sleep(0.1)
        self.assertIn("a failed request's error", log.read_text(encoding="utf-8"))
        self.assertEqual(request(port, "GET", "/api/health")[0], 200)
        self.assertEqual(request(port, "GET", "/")[0], 200)

    def run_client_without_streams(self, p, *client_args, env=None):
        """The project's client in a process whose stdout and stderr are None, as under pythonw."""
        client = str(p.root / "_echo/client/echo.py")
        script = ("import runpy, sys\n"
                  "client = sys.argv[1]\n"
                  "sys.stdout = sys.stderr = None\n"
                  "sys.argv = [client, *sys.argv[2:]]\n"
                  "runpy.run_path(client, run_name='__main__')\n")
        return subprocess.run([sys.executable, "-c", script, client, *client_args], cwd=self.temp_root(),
                              env=p.env(**(env or {})), capture_output=True, text=True, encoding="utf-8", timeout=60)

    def test_a_client_bootstrap_failure_without_console_is_in_the_studio_log(self):
        p = self.project(units=["studio"])
        machine(p, port=free_port(), autostart=False)
        api = p.api("studio")
        empty = self.temp_root()
        r = self.run_client_without_streams(p, "studio", "serve", env={"PATH": str(empty)})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("echo: git not found", studio_log(api))

    def test_a_missing_pinned_set_without_console_is_in_the_studio_log(self):
        p = self.project(units=["studio"])
        machine(p, port=free_port(), autostart=False)
        api = p.api("studio")
        p.set_path.unlink()
        r = self.run_client_without_streams(p, "studio", "serve")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("the pinned set is not installed", studio_log(api))


def no_std_handles():
    """What Windows gives a process started by the Run key: no standard handles, so pythonw sets no streams."""
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESTDHANDLES
    si.hStdInput = si.hStdOutput = si.hStdError = None
    return si


def studio_log(api) -> str:
    log = api.store("log").path / "studio.log"
    return log.read_text(encoding="utf-8") if log.is_file() else f"(no {log})"


def stop_process(proc: subprocess.Popen, api) -> None:
    if proc.poll() is None:
        beacon.call(api, "/api/exit", {})
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=15)


@tags("cpu-low")
@unittest.skipUnless(os.name == "nt", "Windows autostart runs Studio under pythonw")
class AutostartWindowsTests(TestCase):
    """The registered Run command: pythonw runs Studio from C:\\Windows\\System32 with no console streams."""

    def setUp(self):
        self.p = self.project(units=["studio"])
        self.port = free_port()
        machine(self.p, port=self.port, autostart=True)
        self.api = self.p.api("studio")
        self.cwd = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"

    def command(self) -> list[str]:
        return beacon.serve_argv(self.api, autostart.background_python(self.api.python()))

    def test_pythonw_from_system32_serves_the_page_and_the_api(self):
        argv = self.command()
        self.assertEqual(Path(argv[0]).name.lower(), "pythonw.exe")
        proc = subprocess.Popen(argv, cwd=self.cwd, env=self.p.env(), startupinfo=no_std_handles(), close_fds=True)
        self.addCleanup(stop_process, proc, self.api)
        self.assertTrue(beacon.wait(self.api, 30, up=True, min_contract=self.api.unit.contract), studio_log(self.api))
        status, page = request(self.port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"echo studio", page)
        self.assertEqual(request(self.port, "GET", "/api/health")[1]["contract"], self.api.unit.contract)
        self.assertEqual(request(self.port, "GET", "/api/runners"), (200, []))
        self.assertEqual(beacon.call(self.api, "/api/exit", {}), {"ok": True})
        self.assertEqual(proc.wait(timeout=15), 0)

    def test_a_failed_autostart_is_in_the_studio_log(self):
        holder = socket.socket()
        self.addCleanup(holder.close)
        holder.bind(("127.0.0.1", self.port))
        holder.listen(1)
        r = subprocess.run(self.command(), cwd=self.cwd, env=self.p.env(), timeout=60,
                           startupinfo=no_std_handles(), close_fds=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"port {self.port} is taken", studio_log(self.api))

    def test_a_bootstrap_failure_without_git_is_in_the_studio_log(self):
        empty = self.temp_root()
        r = subprocess.run(self.command(), cwd=self.cwd, env=self.p.env(PATH=str(empty)), timeout=60,
                           startupinfo=no_std_handles(), close_fds=True)
        self.assertEqual(r.returncode, 3)
        self.assertIn("echo: git not found", studio_log(self.api))


class OffTests(TestCase):
    def test_disabled_runners_leave_studio_alone(self):
        p = self.project(units=["studio"])
        machine(p, enabled=False, port=free_port())
        api = p.api("studio")
        self.assertIsNone(beacon.ensure(api))
        self.assertFalse(beacon.Beacon(api, dict).start().thread.is_alive())

    def test_a_setting_only_the_machine_may_not_set_is_refused(self):
        p = self.project(units=["studio"])
        (p.home / "settings.json").write_text(json.dumps({"studio": {"colour": "red"}}), encoding="utf-8")
        with self.assertRaises(Exception) as e:
            p.api("studio").settings
        self.assertIn("colour", str(e.exception))


def node(view: Path, expr: str, *argv: str):
    r = subprocess.run(["node", "-e", f"const v = require(process.argv[1]); console.log(JSON.stringify({expr}))",
                        str(view), *argv], capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    return json.loads(r.stdout)


@unittest.skipUnless(shutil.which("node"), "node runs the tests tab's pure functions")
class TestsTabTests(unittest.TestCase):
    """tests_view.js: the sorting and the cells of the tests tab, run by node."""
    VIEW = STATIC / "tests_view.js"

    def view(self, expr: str):
        return node(self.VIEW, expr)

    OLD = '{id: "a", speed: "fast", median: 0.5, measured: 3, runs: 3, state: "passed", tags: [], problems: []}'
    NEW = ('{id: "b", group: "py:G", group_size: 2, speed: "slow", median: 9, state: "stale", tags: ["perf"], '
           'problems: [], actuality: 0.5, branch: "dev", last: null}')

    def test_a_row_of_an_older_tests_bundle_is_unknown_never_run(self):
        got = self.view(f"[v.testCells({self.OLD}), v.testCells({self.NEW}), v.testBranch([{self.OLD}]), "
                        f"v.testBranch([{self.OLD}, {self.NEW}]), v.testsFromOlderBundle([{self.OLD}, {self.NEW}])]")
        old, new, branch_old, branch_new, skewed = got
        self.assertEqual((old["last"], old["actuality"], old["group"], old["speed"]),
                         ({"kind": "unknown"}, None, "", "fast 0.50s"))  # not "never run", not "0.00"
        self.assertEqual((new["last"], new["actuality"], new["group"], new["groupSize"], new["speed"]),
                         ({"kind": "never"}, "0.50", "py:G", 2, "slow 9.00s"))
        self.assertEqual((branch_old, branch_new, skewed), (None, "dev", 1))

    def test_a_run_shows_its_short_commit_and_a_singleton_has_no_group(self):
        t = ('{id: "c", group: "c", group_size: 1, speed: null, median: null, state: "never", tags: [], '
             'actuality: 0, last: {result: "failed", commit: "0123456789abcdef", at: "2026-12-10T04:08:13"}}')
        c = self.view(f"v.testCells({t})")
        self.assertEqual((c["group"], c["groupSize"], c["speed"], c["last"]["commit"], c["last"]["result"]),
                         ("", 0, "new", "0123456789", "failed"))

    def test_sorting_keeps_the_order_of_ties_and_flips(self):
        rows = ('[{id: "a", actuality: 0.5, last: null}, {id: "b", actuality: 0, last: {at: "2026-12-10T05:00:00"}}, '
                '{id: "c", actuality: 0.5, last: {at: "2026-12-09T05:00:00"}}, {id: "d", actuality: 0, last: undefined}]')
        ids = lambda expr: [t["id"] for t in self.view(expr)]  # noqa: E731
        self.assertEqual(ids(f'v.sortTests({rows}, "actuality", 1)'), ["b", "d", "a", "c"])
        self.assertEqual(ids(f'v.sortTests({rows}, "actuality", -1)'), ["a", "c", "b", "d"])
        self.assertEqual(ids(f'v.sortTests({rows}, "last", 1)'), ["d", "a", "c", "b"])  # unknown, never, oldest...

    def test_a_test_alone_sorts_as_its_blank_group_cell(self):
        rows = ('[{id: "a", group: "a", group_size: 1}, {id: "b", group: "p:B", group_size: 2}, '
                '{id: "c", group: "c", group_size: 1}, {id: "d", group: "p:A", group_size: 2}]')
        ids = lambda expr: [t["id"] for t in self.view(expr)]  # noqa: E731
        self.assertEqual(ids(f'v.sortTests({rows}, "group", 1)'), ["a", "c", "d", "b"])  # alone first, list order

    def test_the_page_is_made_of_rows_with_a_colour_for_each_result(self):
        rows = ('[{id: "a", group: "a", group_size: 1, speed: "fast", median: 0.5, state: "failed", tags: ["perf"], '
                'problems: [], actuality: 0, branch: "dev", last: {result: "too-slow", commit: "0123456789abcdef", '
                'at: "x"}}, {id: "b", speed: "slow", median: 9, state: "passed", tags: [], problems: []}]')
        stubs = "{esc: (x) => `<${x}>`, pill: (x) => `[${x}]`, ago: () => 'ago'}"
        html = self.view(f'v.testsPage({rows}, ["last", 1], {stubs})')
        for part in ("2 tests", "fast 1 · slow 1", "[failed]", "[too-slow] <ago> <span class=\"mono\"><0123456789>",
                     "actuality on <dev>", "this project's runs", "1 of the tests come from a tests bundle older",
                     "unknown", "<th class=\"sort\" data-sort=\"last\">Last run ▲</th>"):
            self.assertIn(part, html)
        self.assertNotIn("Actuality ▲", html)
        flipped = self.view(f'v.testsPage({rows}, ["last", -1], {stubs})')
        self.assertIn("Last run ▼", flipped)

    def test_every_result_the_tab_shows_has_a_colour(self):
        text = (STATIC / "studio.js").read_text(encoding="utf-8")
        colors = text[text.index("const COLORS"):text.index("function color")]
        for name in ("passed", "failed", "too-slow", "skipped", "missing", "stale", "never"):
            self.assertRegex(colors, rf'(?<![\w-])"?{name}"?:', name)

    def test_while_actuality_tells_nothing_the_tab_sorts_by_last_run(self):
        flat = '[{id: "a", actuality: 0, last: null}, {id: "b", actuality: 0, last: {at: "2026-12-10T05:00:00"}}]'
        varied = '[{id: "a", actuality: 0, last: null}, {id: "b", actuality: 0.1, last: null}]'
        self.assertEqual(self.view(f"[v.autoSort({flat}), v.autoSort({varied}), v.sameValues({flat}, 'actuality')]"),
                         [["last", 1], ["actuality", 1], True])


@unittest.skipUnless(shutil.which("node"), "node runs the pipeline tab's pure functions")
class PipelineTabTests(unittest.TestCase):
    """pipeline_view.js: the project's pipeline status laid out in its three blocks, run by node."""
    VIEW = STATIC / "pipeline_view.js"
    STATUS = {
        "in_work": {"title": "in work", "summary": "1 unit(s)", "reporters": 1, "holds": [],
                    "hold": "nothing holds them", "items": [
            {"id": "#72", "title": "status-core", "state": "work", "detail": "#73 идёт",
             "branch": "chain/status-core", "since": "2026-12-01T10:00:00+00:00",
             "link": "https://example.test/72", "progress": {"done": 5, "total": 10}}]},
        "not_in_dev": {"dev": "origin/dev", "title": "done, not in dev",
                       "summary": "1 branch(es) origin/dev lacks", "hold": "nothing holds them",
                       "items": [{"branch": "chain/open", "head": "abc1234",
                                  "since": "2026-12-08T10:00:00+00:00", "unit": "#72 status-core"}]},
        "in_dev": {
            "title": "in dev, not in a version",
            "dev": {"branch": "dev", "ref": "origin/dev", "head": "1a2b3c4"},
            "staging": {"branch": "main", "ref": "origin/main", "head": "5d6e7f8"}, "same_as_staging": False,
            "version": "1.0.0", "next": "1.1.0", "count": 1, "not_in_staging": 1,
            "commits": [{"commit": "f" * 40, "id": "f" * 7, "title": "#6 Finish: feature B",
                         "since": "2026-12-04T10:00:00+00:00", "items": [
                             {"id": "#6", "title": "Finish: feature B", "state": "in dev",
                              "detail": "chain/login, not in staging",
                              "link": "https://example.test/pull/6", "commit": "f" * 40},
                             {"id": "#7", "title": "Another", "state": "in dev",
                              "detail": "chain/two, not in staging",
                              "link": "https://example.test/pull/7", "commit": "f" * 40}]}],
            "notes": [{"id": "task-5.md", "title": "Run the thing.", "bump": "minor"}],
            "items": [{"id": "#8", "title": "Unhung", "state": "in dev", "detail": "chain/unhung, not in staging",
                       "branch": "chain/unhung", "since": "2026-12-02T10:00:00+00:00"}],
            "holds": [],
            "staging_report": {"label": "staging", "items": [
                {"id": "#123", "title": "Release", "state": "blocked", "detail": "the tests fail at dev"}],
                "holds": ["dev red (1 failed)"]},
            "summary": "1 since v1.0.0, 1 not in staging", "hold": "held: dev red (1 failed)",
            "where": "origin/dev @1a2b3c4 · staging origin/main @5d6e7f8 · v1.0.0; next 1.1.0 "
                     "(1 note(s) for it)",
            "version_known": True},
        "problems": ["status reporter scripts/x.py: timed out after 10s"],
    }
    EMPTY = {
        "in_work": {"title": "in work", "summary": "no reporter: a unit contributes to `versions:report`",
                    "reporters": 0, "items": [], "holds": [], "hold": "nothing reported"},
        "not_in_dev": {"dev": "origin/dev", "title": "done, not in dev",
                       "summary": "none, every branch is in origin/dev", "hold": "nothing holds them", "items": []},
        "in_dev": {"title": "in dev, not in a version",
                   "dev": {"branch": "dev", "ref": "origin/dev", "head": None},
                   "staging": {"branch": "main", "ref": "origin/main", "head": None},
                   "same_as_staging": False, "version": None, "next": None, "count": 0, "not_in_staging": 0,
                   "commits": [], "notes": [], "items": [], "holds": [],
                   "staging_report": {"label": "staging", "items": [], "holds": []},
                   "summary": "none", "hold": "nothing holds it",
                   "where": "dev unknown · staging unknown · version unknown", "version_known": False},
        "problems": [],
    }

    def view(self, expr: str):
        return node(self.VIEW, expr)

    def test_three_blocks_carry_the_items_cells_summaries_and_holds(self):
        model = self.view(f"v.pipelineModel({json.dumps(self.STATUS)})")
        self.assertEqual([(c["key"], c["title"]) for c in model["columns"]],
                         [("work", "in work"), ("not-in-dev", "done, not in dev"),
                          ("in-dev", "in dev, not in a version")])
        work, lacked, dev = model["columns"]
        self.assertEqual((work["summary"], work["hold"]), ("1 unit(s)", "nothing holds them"))
        self.assertEqual((lacked["summary"], lacked["hold"]),
                         ("1 branch(es) origin/dev lacks", "nothing holds them"))
        self.assertEqual((dev["summary"], dev["hold"]),
                         ("1 since v1.0.0, 1 not in staging", "held: dev red (1 failed)"))
        self.assertTrue(dev["where"].startswith("origin/dev @1a2b3c4"), dev["where"])
        self.assertEqual(work["items"][0]["progress"], {"done": 5, "total": 10})
        self.assertEqual((work["items"][0]["id"], work["items"][0]["now"], work["items"][0]["link"]),
                         ("#72", "work: #73 идёт", "https://example.test/72"))
        self.assertEqual((work["items"][0]["branch"], work["items"][0]["date"]), ("", ""))
        self.assertEqual((lacked["items"][0]["title"], lacked["items"][0]["unit"], lacked["items"][0]["date"]),
                         ("chain/open", "#72 status-core", "2026-12-08"))
        self.assertEqual([i["kind"] for i in dev["items"]], ["commit", "note", "card", "heading", "card"])
        self.assertEqual([(i["detail"], i["link"]) for i in dev["items"][0]["items"]],
                         [("chain/login, not in staging", "https://example.test/pull/6"),
                          ("chain/two, not in staging", "https://example.test/pull/7")])
        self.assertEqual((dev["items"][2]["id"], dev["items"][2]["branch"], dev["items"][2]["date"]),
                         ("#8", "chain/unhung", "2026-12-02"))
        self.assertEqual((dev["items"][3]["kind"], dev["items"][3]["title"]), ("heading", "staging"))
        self.assertEqual((dev["items"][4]["id"], dev["items"][4]["now"]),
                         ("#123", "blocked: the tests fail at dev"))
        self.assertEqual(model["problems"], ["status reporter scripts/x.py: timed out after 10s"])

    def test_the_page_draws_the_three_blocks_the_links_and_the_problems(self):
        stubs = "{esc: (x) => String(x)}"
        html = self.view(f"v.pipelinePage(v.pipelineModel({json.dumps(self.STATUS)}), {stubs})")
        for part in ('data-col="work"', 'data-col="not-in-dev"', 'data-col="in-dev"',
                     "<h3>in work</h3>", "<h3>done, not in dev</h3>", "<h3>in dev, not in a version</h3>",
                     "1 unit(s)", "1 branch(es) origin/dev lacks", "1 since v1.0.0, 1 not in staging",
                     "origin/dev @1a2b3c4", "#72", "status-core", "chain/open", "chain/unhung",
                     'class="pipe-heading dim mono">staging:', "Release",
                     'href="https://example.test/72"', 'href="https://example.test/pull/6"',
                     'href="https://example.test/pull/7"', "chain/login, not in staging",
                     "chain/two, not in staging", "hold:", "nothing holds them", "held: dev red (1 failed)",
                     "! status reporter scripts/x.py: timed out after 10s", "data-pipe-refresh"):
            self.assertIn(part, html)
        self.assertEqual(html.count("f" * 7), 1)  # the commit's short id once: the title, not the date line
        self.assertNotIn("chain/status-core", html)  # in-work cards have no branch line

    def test_an_empty_pipeline_renders_three_blocks_with_their_own_words(self):
        model = self.view(f"v.pipelineModel({json.dumps(self.EMPTY)})")
        self.assertEqual([(c["key"], c["items"]) for c in model["columns"]],
                         [("work", []), ("not-in-dev", []), ("in-dev", [])])
        work, lacked, dev = model["columns"]
        self.assertEqual((work["summary"], work["hold"]),
                         ("no reporter: a unit contributes to `versions:report`", "nothing reported"))
        self.assertEqual((lacked["summary"], lacked["hold"]),
                         ("none, every branch is in origin/dev", "nothing holds them"))
        self.assertEqual((dev["summary"], dev["hold"], dev["where"]),
                         ("none", "nothing holds it", "dev unknown · staging unknown · version unknown"))
        self.assertEqual(model["problems"], [])
        html = self.view(f"v.pipelinePage(v.pipelineModel({json.dumps(self.EMPTY)}), {{esc: (x) => String(x)}})")
        for part in ("<h3>in work</h3>", "<h3>done, not in dev</h3>", "<h3>in dev, not in a version</h3>",
                     "no reporter: a unit contributes to `versions:report`", "none, every branch is in origin/dev",
                     "dev unknown · staging unknown · version unknown", "nothing reported", "nothing holds them",
                     "nothing holds it"):
            self.assertIn(part, html)

    def test_a_failing_reporters_line_reaches_the_page(self):
        data = {**self.EMPTY, "problems": ["status reporter scripts/x.py: timed out after 10s"]}
        html = self.view(f"v.pipelinePage(v.pipelineModel({json.dumps(data)}), {{esc: (x) => String(x)}})")
        self.assertIn("! status reporter scripts/x.py: timed out after 10s", html)

    def test_an_error_or_a_gone_folder_is_said_not_drawn_as_blocks(self):
        self.assertEqual(self.view("v.pipelineModel({error: 'no status'})"), {"error": "no status"})
        self.assertEqual(self.view("v.pipelineModel({missing: true})"), {"missing": True})
        self.assertIn("no status", self.view("v.pipelinePage({error: 'no status'}, {esc: (x) => x})"))
        for word in ("in work", "pipe-col"):
            self.assertNotIn(word, self.view("v.pipelinePage({error: 'no status'}, {esc: (x) => x})"))


class PipelineSourceTests(unittest.TestCase):
    def test_the_pipeline_is_a_tab_with_a_load_and_no_polling_loop(self):
        studio = (STATIC / "studio.js").read_text(encoding="utf-8")
        self.assertIn('"pipeline", "overview"', studio)  # the first tab
        self.assertIn('url.get("tab") || "pipeline"', studio)  # and the page's first screen
        self.assertIn("/api/status", studio)
        self.assertNotRegex(studio, r"every\(\d+, \"status\"")  # refreshed on load and on the button only
        self.assertIn('every(8000, "tasks", loadTasks)', studio)  # how a poll is written


@tags("cpu-low")
class AccessTests(unittest.TestCase):
    """Who may ask Studio what (server.access): this machine's browser and runners as before; anything else with the
    machine's token only, which never opens beats, exit, the remotes or their proxy."""
    TOKEN = "s3cret-token"

    def access(self, client="127.0.0.1", host="localhost:4747", origin=None, auth=None, token=TOKEN, post=False,
               path="/api/runners"):
        return server.access(client, host, origin, auth, token, post, path)

    def test_this_machine_needs_no_token(self):
        self.assertIsNone(self.access())
        self.assertIsNone(self.access(token=""))
        self.assertIsNone(self.access(client="::1", host="[::1]:4747"))
        self.assertIsNone(self.access(client="::ffff:127.0.0.1"))
        self.assertIsNone(self.access(post=True, origin="http://echo.localhost:4747", path="/api/beat"))
        self.assertEqual(self.access(host="evil.example", token=""), "unknown host")
        self.assertEqual(self.access(post=True, origin="https://evil.example", token=""), "foreign origin")

    def test_another_address_needs_the_token_whatever_its_host_says(self):
        far = "192.168.10.20"
        self.assertIn("a token is required", self.access(client=far))  # Host spoofed to localhost: not enough
        self.assertIn("wrong token", self.access(client=far, auth="Bearer nope"))
        self.assertIn("wrong token", self.access(client=far, auth=f"Basic {self.TOKEN}"))
        self.assertIn("shares nothing", self.access(client=far, auth=f"Bearer {self.TOKEN}", token=""))
        self.assertEqual(self.access(client=far, token=""), "not this machine")
        self.assertIsNone(self.access(client=far, auth=f"Bearer {self.TOKEN}"))
        self.assertIsNone(self.access(client=far, auth=f"bearer  {self.TOKEN} ", host="b.lan:4747", post=True,
                                      origin="http://a.lan:4747", path="/api/runners/start"))  # no Host/Origin check
        self.assertIsNone(self.access(host="evil.example", auth=f"Bearer {self.TOKEN}"))

    def test_this_machines_own_business_is_never_answered_by_token(self):
        for path in ("/api/beat", "/api/exit", "/api/remotes", "/api/remotes/add", "/api/remotes/remove",
                     "/api/remote/1/runners"):
            self.assertEqual(self.access(client="10.0.0.9", auth=f"Bearer {self.TOKEN}", post=True, path=path),
                             "only this machine may ask that", path)
            self.assertIsNone(self.access(post=True, path=path), path)

    def test_an_address_as_typed(self):
        for typed, url in (("b.lan:4747", "http://b.lan:4747"), (" http://10.0.0.5:4747/ ", "http://10.0.0.5:4747"),
                           ("https://studio.example:443", "https://studio.example:443"),
                           ("[fe80::1]:4747", "http://[fe80::1]:4747")):
            self.assertEqual(server.normal_url(typed), url)
        for bad in ("", "ftp://b.lan:4747", "http://b.lan:4747/api", "b.lan:port", "http://:4747", "b.lan:4747?x=1",
                    "b.lan", "b.lan:", "http://", "http:", "https://studio.example", "b.lan:0"):  # the port always
            with self.assertRaises(ValueError, msg=bad):
                server.normal_url(bad)

    def test_this_machine_is_never_a_remote(self):
        for url in ("http://localhost:4747", "http://127.0.0.1:4747", "http://127.8.0.1:1", "http://[::1]:4747",
                    "http://echo.localhost:4747", "http://studio.localhost.:4747"):
            self.assertTrue(server.this_machine(url), url)
        self.assertFalse(server.this_machine("http://10.255.255.1:4747"))


def stop_server(port: int, thread: threading.Thread) -> None:
    try:
        request(port, "POST", "/api/exit", {})
    except OSError:
        pass  # already gone
    thread.join(5)


class NotAStudio:
    """A server on `ip` that is no Studio: `answer(handler)` answers every request; `seen` keeps the Authorization
    header each request brought."""

    def __init__(self, test: unittest.TestCase, answer, ip: str):
        seen = self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                # the body read first, as any server does: a socket closed with a body unread is reset (Windows), and
                # the reset drops the answer before the caller reads it, so the answer itself would never be tried
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                answer(self)

            do_POST = do_GET

        self.httpd = ThreadingHTTPServer((ip, 0), H)
        self.url = f"http://{ip}:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        test.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))


def redirect_to(url: str):
    def answer(h):
        h.send_response(302)
        h.send_header("Location", url)
        h.send_header("Content-Length", "0")
        h.end_headers()
    return answer


def broken(status: int):
    """An answer that breaks off: it promises 100 bytes, sends a few and closes."""
    def answer(h):
        h.send_response(status)
        h.send_header("Content-Type", "application/json")
        h.send_header("Content-Length", "100")
        h.end_headers()
        h.wfile.write(b'{"error": "fo')
        h.close_connection = True
    return answer


@tags("cpu-low")
class RemoteStudioTests(TestCase):
    """Two Studios in this process: A (this machine's, not shared) and B (shared, on another port and ECHO_HOME), A
    showing B through its proxy. A runner of A's project beats to B, so B reads that project."""
    TOKEN = "b-token-0123456789"

    def setUp(self):
        tmp = self.temp_root()
        u = tmp / "tasks"
        (u / "src").mkdir(parents=True)
        (u / "unit.json").write_text(json.dumps(TASKS), encoding="utf-8")
        (u / "src" / "fx.py").write_text(FX, encoding="utf-8")
        self.a = self.project(units=["studio"], extra=[u])
        self.b = self.project(units=["studio"])
        self.pa, self.pb = free_port(), free_port()
        machine(self.a, port=self.pa, autostart=False)
        machine(self.b, port=self.pb, autostart=False, token=self.TOKEN)
        self.enterContext(environ({"ECHO_HOME": str(self.a.home)}))
        self.api_a, self.api_b = self.a.api("studio"), self.b.api("studio")
        for api, port in ((self.api_a, self.pa), (self.api_b, self.pb)):
            t = threading.Thread(target=server.serve, args=(api,), daemon=True)
            t.start()
            self.addCleanup(stop_server, port, t)
            self.assertTrue(beacon.wait(api, 10, up=True), f"the server on {port} does not answer")

    def lan(self) -> str:
        ip = lan_ip()
        if not ip:
            self.skipTest("this machine has no IPv4 address but loopback")
        return ip

    def add(self, url, token=None, name=None):
        body = {"url": url, "token": self.TOKEN if token is None else token}
        if name is not None:
            body["name"] = name
        return request(self.pa, "POST", "/api/remotes/add", body)

    def test_shared_b_answers_another_address_only_with_the_token(self):
        ip = self.lan()
        spoofed = f"localhost:{self.pb}"
        self.assertEqual(request(self.pb, "GET", "/api/health", address=ip, host=spoofed)[0], 403)
        self.assertEqual(request(self.pb, "GET", "/api/runners", address=ip, host=spoofed, token="wrong")[0], 403)
        status, h = request(self.pb, "GET", "/api/health", address=ip, host=f"{ip}:{self.pb}", token=self.TOKEN)
        self.assertEqual((status, h["contract"]), (200, self.api_b.unit.contract))
        self.assertEqual(request(self.pb, "POST", "/api/beat", {"root": str(self.a.root), "name": "on-b"})[0], 200)
        status, runners = request(self.pb, "GET", "/api/runners", address=ip, host=spoofed, token=self.TOKEN)
        self.assertEqual((status, [r["name"] for r in runners]), (200, ["on-b"]))
        self.assertEqual(request(self.pb, "POST", "/api/exit", {}, address=ip, token=self.TOKEN)[0], 403)
        self.assertEqual(request(self.pb, "POST", "/api/beat", {"root": "x"}, address=ip, token=self.TOKEN)[0], 403)
        self.assertEqual(request(self.pb, "GET", "/api/health")[0], 200)  # B's own browser: no token, still up
        with self.assertRaises(ConnectionRefusedError):  # A shares nothing: it listens on 127.0.0.1 only
            request(self.pa, "GET", "/api/health", address=ip)
        status, r = request(self.pa, "GET", "/api/runners", host="b.lan", token=self.TOKEN)  # no token set: none fits
        self.assertEqual(status, 403)
        self.assertIn("shares nothing", r["error"])

    def test_a_remote_is_added_only_when_it_answers_with_the_token(self):
        ip = self.lan()
        url = f"http://{ip}:{self.pb}"
        status, r = self.add(f"{ip}:{self.pb}", token="wrong")
        self.assertEqual(status, 400)
        self.assertIn("wrong token", r["error"])
        status, r = self.add(f"{ip}:{free_port()}")
        self.assertEqual(status, 400)
        self.assertIn("does not answer", r["error"])
        for here in (f"127.0.0.1:{self.pb}", f"localhost:{self.pb}", f"localhost:{self.pa}"):  # B's port or A's own
            status, r = self.add(here, token="wrong")
            self.assertEqual(status, 400, here)
            self.assertIn("is this machine", r["error"])
        for typed in (ip, f"{ip}:", "http://"):  # no port: the token never goes to a port guessed
            self.assertIn("not an address", self.add(typed)[1]["error"])
        self.assertEqual(self.add(f"{ip}:{self.pb}", token=" ")[0], 400)
        self.assertEqual(self.add("ftp://b")[0], 400)
        self.assertEqual(request(self.pa, "GET", "/api/remotes")[1], [])  # nothing saved
        status, r = self.add(f"{ip}:{self.pb}/")
        self.assertEqual((status, r["name"], r["url"]), (200, ip, url))
        self.assertEqual(request(self.pa, "GET", "/api/remotes")[1], [{"id": r["id"], "name": ip, "url": url}])
        self.assertEqual(self.add(url, name=" B ")[1]["name"], "B")

    def test_the_page_api_of_b_through_a(self):
        """Every tab's read and the runner's actions reach B over the network with B's token; answers pass through."""
        ip = self.lan()
        root = str(self.a.root)
        self.assertEqual(request(self.pb, "POST", "/api/beat", {"root": root, "name": "on-b", "python": sys.executable})[0],
                         200)
        rid = self.add(f"{ip}:{self.pb}", name="B")[1]["id"]
        base, q = f"/api/remote/{rid}", "?root=" + quote(root)
        status, runners = request(self.pa, "GET", base + "/runners")
        self.assertEqual((status, [(r["root"], r["name"]) for r in runners]), (200, [(root, "on-b")]))
        self.assertEqual(request(self.pa, "GET", "/api/runners")[1], [])  # A's own list is not B's
        self.assertEqual(request(self.pa, "GET", base + "/tasks" + q)[1]["tasks"],
                         [{"id": 1, "argv": ["--json"], "leaked": False}])
        self.assertEqual(request(self.pa, "GET", base + "/tasks/log" + q + "&id=2")[1], [{"event": "created", "task": "2"}])
        self.assertEqual(request(self.pa, "GET", base + "/tests" + q)[1], {"tests": []})
        self.assertEqual(request(self.pa, "GET", base + "/status" + q)[1], {"error": "the project has no versions unit"})
        self.assertIn("status", request(self.pa, "GET", base + "/runners/details" + q)[1])
        self.assertEqual(request(self.pa, "GET", base + "/health")[1]["contract"], self.api_b.unit.contract)
        self.assertEqual(request(self.pa, "GET", base + "/tasks?root=nowhere"), (404, {"error": "unknown runner"}))
        self.assertEqual(request(self.pa, "POST", base + "/runners/forget", {"root": root})[1], {"ok": True})
        self.assertEqual(request(self.pb, "GET", "/api/runners")[1], [])  # forgotten on B
        for method, path in (("GET", "/exit"), ("POST", "/beat"), ("POST", "/exit"), ("GET", "/runners/start"),
                             ("POST", "/runners"), ("GET", "/../health"), ("GET", "/remotes")):
            self.assertEqual(request(self.pa, method, base + path, {} if method == "POST" else None)[0], 404, path)
        self.assertEqual(request(self.pa, "GET", "/api/remote/999/runners")[0], 404)
        self.assertEqual(request(self.pa, "GET", "/api/remote/x/runners")[0], 404)
        self.assertEqual(request(self.pa, "POST", "/api/remotes/remove", {"id": rid})[1], {"ok": True})
        self.assertEqual((request(self.pa, "GET", "/api/remotes")[1], request(self.pa, "GET", base + "/runners")[0]),
                         ([], 404))

    def test_a_remote_that_stops_answering_is_a_502_naming_it(self):
        rid = self.add(f"{self.lan()}:{self.pb}", name="B")[1]["id"]
        self.assertEqual(request(self.pa, "GET", f"/api/remote/{rid}/runners")[0], 200)
        port = free_port()
        dead = server.DB(self.api_a.store("runners").path / "studio.db").add_remote("gone", f"http://127.0.0.1:{port}",
                                                                                  "t")
        status, r = request(self.pa, "GET", f"/api/remote/{dead}/runners")
        self.assertEqual(status, 502)
        self.assertTrue(r["error"].startswith("gone does not answer: "), r)

    def test_a_removed_remotes_id_is_never_given_again(self):
        """A tab or link still on a removed remote reaches no remote added after it."""
        ip = self.lan()
        first = self.add(f"{ip}:{self.pb}", name="B")[1]["id"]
        request(self.pa, "POST", "/api/remotes/remove", {"id": first})
        second = self.add(f"{ip}:{self.pb}", name="C")[1]["id"]
        self.assertGreater(second, first)
        self.assertEqual(request(self.pa, "GET", f"/api/remote/{first}/runners"), (404, {"error": "unknown studio"}))
        self.assertEqual(request(self.pa, "GET", f"/api/remote/{second}/runners")[0], 200)

    def test_a_redirect_is_never_followed_and_the_token_stays(self):
        """An address that redirects (a login page, another host) is no Studio: never added, a 502 through the proxy,
        and the place it points to never sees the token."""
        ip = self.lan()
        sink = NotAStudio(self, lambda h: (h.send_response(200), h.send_header("Content-Length", "0"), h.end_headers()),
                          ip)
        moved = NotAStudio(self, redirect_to(sink.url + "/api/health"), ip)
        status, r = self.add(moved.url)
        self.assertEqual(status, 400)
        self.assertIn("redirects", r["error"])
        rid = server.DB(self.api_a.store("runners").path / "studio.db").add_remote("odd", moved.url, "t")
        status, r = request(self.pa, "GET", f"/api/remote/{rid}/runners")
        self.assertEqual(status, 502)
        self.assertTrue(r["error"].startswith("odd does not answer: it redirects"), r)
        self.assertEqual((len(moved.seen), sink.seen), (2, []))

    def test_an_answer_that_breaks_off_is_a_refusal_or_a_502_never_a_dropped_connection(self):
        ip = self.lan()
        for status in (403, 200):
            half = NotAStudio(self, broken(status), ip)
            code, r = self.add(half.url)
            self.assertEqual(code, 400, status)
            self.assertIn("broke off", r["error"])
            rid = server.DB(self.api_a.store("runners").path / "studio.db").add_remote("half", half.url, "t")
            for method, path in (("GET", "runners"), ("POST", "runners/start")):
                code, r = request(self.pa, method, f"/api/remote/{rid}/{path}", {} if method == "POST" else None)
                self.assertEqual(code, 502, (status, path))
                self.assertIn("broke off", r["error"])

    def test_a_server_that_did_not_let_a_in_by_the_token_is_not_added(self):
        """Health must say B is shared and took this call by the token: a look-alike without that is never saved."""
        def look_alike(h):
            data = json.dumps({"contract": 99}).encode("utf-8")
            h.send_response(200)
            h.send_header("Content-Type", "application/json")
            h.send_header("Content-Length", str(len(data)))
            h.end_headers()
            h.wfile.write(data)
        status, r = self.add(NotAStudio(self, look_alike, self.lan()).url)
        self.assertEqual(status, 400)
        self.assertIn("did not let this Studio in by its token", r["error"])
        self.assertEqual(request(self.pa, "GET", "/api/remotes")[1], [])
        ip = self.lan()
        _, h = request(self.pb, "GET", "/api/health", address=ip, host=f"{ip}:{self.pb}", token=self.TOKEN)
        self.assertEqual((h["shared"], h["access"]), (True, "token"))
        self.assertEqual(request(self.pb, "GET", "/api/health")[1]["access"], "local")

    def test_a_cleared_token_is_refused_at_once_and_b_goes_back_to_loopback(self):
        """`share --off` restarts the Studio on the port set now; one still running elsewhere (another port, a
        `serve --port`) refuses the token with the next request and stops listening on other addresses."""
        ip = self.lan()
        machine(self.b, port=free_port(), autostart=False)  # B's port moved on, the token cleared
        status, r = request(self.pb, "GET", "/api/runners", address="127.0.0.1", host="b.lan", token=self.TOKEN)
        self.assertEqual((status, "shares nothing" in r["error"]), (403, True))
        end = time.monotonic() + 5
        while True:  # the fact: B no longer takes connections on the LAN address (checked every second)
            try:
                request(self.pb, "GET", "/api/health", address=ip, token=self.TOKEN)
            except ConnectionRefusedError:
                break
            except ConnectionResetError:  # caught while it closes that socket
                pass
            self.assertLess(time.monotonic(), end, "B still listens on every address")
            time.sleep(0.1)
        self.assertFalse(request(self.pb, "GET", "/api/health")[1]["shared"])  # still B's own browser's

    def test_the_tokens_never_leave_a(self):
        self.add(f"{self.lan()}:{self.pb}")
        [r] = request(self.pa, "GET", "/api/remotes")[1]
        self.assertEqual(sorted(r), ["id", "name", "url"])
        far = request(self.pa, "GET", "/api/remotes", host="evil.example")
        self.assertEqual(far[0], 403)


@tags("cpu-low")
class ShareTests(TestCase):
    """`studio share`: the token made once into the machine settings, Studio restarted on every address; --off."""

    def setUp(self):
        self.p = self.project(units=["studio"])
        self.port = free_port()
        settings = {"studio": {"port": self.port, "autostart": False}, "other": {"kept": True}}
        (self.p.home / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        self.addCleanup(lambda: beacon.call(self.p.api("studio"), "/api/exit", {})
                        and beacon.wait(self.p.api("studio"), 10, up=False))

    def share(self, *argv):
        out = io.StringIO()
        with mock.patch.object(cli, "firewall", lambda port: f"firewall {port}"), contextlib.redirect_stdout(out):
            code = cli.share(self.p.api("studio"), list(argv))
        return code, out.getvalue()

    def settings(self) -> dict:
        return json.loads((self.p.home / "settings.json").read_text(encoding="utf-8"))

    def test_share_prints_the_token_and_addresses_then_off(self):
        code, out = self.share()
        self.assertEqual(code, 0, out)
        doc = self.settings()
        token = doc["studio"]["token"]
        self.assertGreaterEqual(len(token), 32)
        self.assertEqual((doc["other"], doc["studio"]["port"], doc["studio"]["autostart"]),
                         ({"kept": True}, self.port, False))
        self.assertIn(f"token:   {token}", out)
        self.assertIn(f"address: http://{socket.gethostname()}:{self.port}", out)
        self.assertIn(f"firewall {self.port}", out)
        ip = lan_ip()
        if ip:
            self.assertEqual(request(self.port, "GET", "/api/health", address=ip, token=token)[0], 200)
            self.assertEqual(request(self.port, "GET", "/api/health", address=ip,
                                     host=f"localhost:{self.port}")[0], 403)
        self.assertEqual(self.share()[0], 0)
        self.assertEqual(self.settings()["studio"]["token"], token)  # made once
        code, out = self.share("--off")
        self.assertEqual(code, 0, out)
        self.assertNotIn("token", self.settings()["studio"])
        self.assertEqual(self.settings()["other"], {"kept": True})
        self.assertIn("this machine's only", out)
        self.assertEqual(request(self.port, "GET", "/api/health")[0], 200)
        if ip:
            with self.assertRaises(ConnectionRefusedError):
                request(self.port, "GET", "/api/health", address=ip, token=token)


@tags("cpu-low")
class TokenFileTests(TestCase):
    """The token is the machine's own (ECHO_HOME/settings.json): written once under one lock, never a project's, never
    on port 80; `share` says the new mode only once the restarted Studio answers in it."""

    def share(self, api, *argv):
        out = io.StringIO()
        with mock.patch.object(cli, "firewall", lambda port: ""), contextlib.redirect_stdout(out):
            code = cli.share(api, list(argv))
        return code, out.getvalue()

    def test_a_settings_file_that_is_not_an_object_is_refused_untouched(self):
        p = self.project(units=["studio"])
        (p.home / "settings.json").write_text('{"studio": [1]}', encoding="utf-8")
        with self.assertRaises(Exception) as e:
            sharing.set_token(p.api("studio"), "t")
        self.assertIn("studio object", str(e.exception))
        self.assertEqual((p.home / "settings.json").read_text(encoding="utf-8"), '{"studio": [1]}')

    def test_a_projects_token_shares_nothing(self):
        """configure.studio.token of a project's local unit neither shares Studio nor is answered."""
        p = self.project(units=["studio"], local={"configure": {"studio": {"token": "from-project"}}})
        port = free_port()
        machine(p, port=port, autostart=False)
        api = p.api("studio")
        self.assertEqual((api.settings["token"], sharing.machine_token(api)), ("from-project", ""))
        self.enterContext(environ({"ECHO_HOME": str(p.home)}))
        t = threading.Thread(target=server.serve, args=(api,), daemon=True)
        t.start()
        self.addCleanup(stop_server, port, t)
        self.assertFalse(beacon.wait(api, 10, up=True)["shared"])
        status, r = request(port, "GET", "/api/runners", host="b.lan", token="from-project")
        self.assertEqual(status, 403)
        self.assertIn("shares nothing", r["error"])
        ip = lan_ip()
        if ip:
            with self.assertRaises(ConnectionRefusedError):
                request(port, "GET", "/api/health", address=ip, token="from-project")

    def test_port_80_is_never_shared(self):
        p = self.project(units=["studio"])
        (p.home / "settings.json").write_text(json.dumps({"studio": {"port": 80}}), encoding="utf-8")
        with self.assertRaises(Exception) as e:
            self.share(p.api("studio"))
        self.assertIn("this machine's only", str(e.exception))
        self.assertEqual(json.loads((p.home / "settings.json").read_text(encoding="utf-8")), {"studio": {"port": 80}})
        self.assertEqual([sharing.bind_host(80, "t"), sharing.bind_host(4747, "t"), sharing.bind_host(4747, "")],
                         [sharing.LOOPBACK, sharing.EVERY, sharing.LOOPBACK])

    def test_a_studio_that_was_not_replaced_is_said_and_no_mode_announced(self):
        p = self.project(units=["studio"])
        machine(p, port=free_port(), autostart=False)
        api = p.api("studio")
        old = {"pid": 7, "contract": api.unit.contract, "shared": False}
        not_exiting = mock.patch.object(cli.beacon, "start", lambda api, force=False: "Studio does not exit")
        with not_exiting, mock.patch.object(cli.beacon, "health", lambda api: old):
            code, out = self.share(api)
            self.assertEqual(code, 1, out)
            self.assertIn("was not restarted shared (pid 7, shared: False)", out)
            self.assertNotIn("token:", out)
            old["shared"] = True
            code, out = self.share(api, "--off")
            self.assertEqual(code, 1, out)
            self.assertIn("was not restarted this machine's only", out)
            self.assertNotIn("only again", out)
        answers = iter([old, None])
        with not_exiting, mock.patch.object(cli.beacon, "health", lambda api: next(answers)):
            code, out = self.share(api)
        self.assertEqual(code, 1, out)
        self.assertIn("(does not answer)", out)

    def test_two_first_shares_at_once_give_one_token(self):
        """The share lock spans the token's read, its write and the restart: the second share finds the first's."""
        p = self.project(units=["studio"])
        machine(p, port=free_port(), autostart=False)
        inside, go, pids = threading.Event(), threading.Event(), iter(range(1, 100))

        def health(api):  # the first share holds inside its lock until the second one has started
            if not inside.is_set():
                inside.set()
                go.wait(10)
            return {"pid": next(pids), "shared": True}

        out, codes = io.StringIO(), []

        def run():
            codes.append(cli.share(p.api("studio"), []))

        with mock.patch.object(cli, "firewall", lambda port: ""), contextlib.redirect_stdout(out), \
                mock.patch.object(cli.beacon, "health", health), \
                mock.patch.object(cli.beacon, "start", lambda api, force=False: "Studio replaced"):
            first, second = threading.Thread(target=run), threading.Thread(target=run)
            first.start()
            self.assertTrue(inside.wait(10))
            with self.assertRaises(Exception) as e:
                with p.api("studio").store("runners").lock(key="share", wait=0):
                    pass
            self.assertIn("held by another process", str(e.exception))
            second.start()
            go.set()
            first.join(10)
            second.join(10)
        tokens = re.findall(r"token:\s+(\S+)", out.getvalue())
        self.assertEqual((codes, len(tokens), len(set(tokens))), ([0, 0], 2, 1), out.getvalue())
        self.assertEqual(sharing.machine_token(p.api("studio")), tokens[0])


@unittest.skipUnless(shutil.which("node"), "node runs the studio switcher's pure functions")
class StudiosViewTests(unittest.TestCase):
    """studios_view.js: which Studio the page's API calls reach, the per-Studio runner and the header's switcher."""
    VIEW = STATIC / "studios_view.js"

    def view(self, expr: str):
        return node(self.VIEW, expr)

    def test_the_api_of_a_remote_goes_through_the_proxy(self):
        got = self.view('[v.apiPath("/api/runners", null), v.apiPath("/api/runners", "3"), '
                        'v.apiPath("/api/tasks/log?root=C%3A%5Cp&id=2", "3"), v.apiPath("/api/runners/start", "12"), '
                        'v.apiPath("/studio.css", "3"), v.runnerKey(null), v.runnerKey("3")]')
        self.assertEqual(got, ["/api/runners", "/api/remote/3/runners", "/api/remote/3/tasks/log?root=C%3A%5Cp&id=2",
                               "/api/remote/12/runners/start", "/studio.css", "runner", "runner@3"])

    def test_the_switcher_marks_the_studio_shown_and_escapes_names(self):
        remotes = '[{id: 3, name: "<b>", url: "http://b:4747"}, {id: 4, name: "", url: "http://c:4747"}]'
        stubs = "{esc: (x) => String(x).replace(/</g, '&lt;')}"
        html = self.view(f"v.studioBar({remotes}, '3', null, {stubs})")
        self.assertIn('class="studio " data-studio="">This machine', html)
        self.assertIn('class="studio on" data-studio="3"', html)
        self.assertIn("&lt;b>", html)
        self.assertIn(">http://c:4747</button>", html)  # no name: its address
        self.assertIn('data-remove="4"', html)
        self.assertIn("+ Add", html)
        self.assertNotIn("data-add-form", html)
        self.assertEqual(self.view(f"[v.studioName({remotes}, '3'), v.studioName({remotes}, null), "
                                   f"v.studioName({remotes}, 4)]"), ["<b>", "This machine", "http://c:4747"])
        form = self.view(f"v.studioBar([], null, {{url: 'b:1', error: 'b does not answer', busy: false}}, {stubs})")
        for part in ('class="studio on" data-studio=""', "data-add-form", 'value="b:1"', 'name="token"',
                     "b does not answer", "data-add disabled"):
            self.assertIn(part, form)
        self.assertEqual(self.view(f"v.studioName({remotes}, '9')"), "studio 9")  # not in the list read
        self.assertIn('<span class="err">B was not removed: &lt;x></span>',
                      self.view(f"v.studioBar([], null, null, {stubs}, 'B was not removed: <x>')"))

    def test_the_url_names_the_studio_shown_storage_only_when_it_names_none(self):
        got = self.view('[v.studioFromUrl("local", "3"), v.studioFromUrl("", "3"), v.studioFromUrl("4", "3"), '
                        'v.studioFromUrl(null, "3"), v.studioFromUrl(null, null), v.studioParam(null), v.studioParam("3")]')
        self.assertEqual(got, [None, None, "4", "3", None, "local", "3"])

    def test_the_page_calls_only_what_the_proxy_forwards(self):
        """Every path studio.js asks the Studio shown through api()/q() is one the proxy forwards; the remotes are
        always this Studio's own (here(), never through a remote)."""
        studio = (STATIC / "studio.js").read_text(encoding="utf-8")
        called = set(re.findall(r'\b(?:api|q)\("/api/([a-z/]+?)/?["?]', studio))
        self.assertTrue({"runners", "runners/details", "tasks", "tasks/log", "tests", "status"} <= called, called)
        self.assertLessEqual(called, server.REMOTE_GET | server.REMOTE_POST)
        self.assertIn('api("/api/runners/" + action', studio)
        self.assertEqual(server.REMOTE_POST, {f"runners/{a}" for a in ("start", "stop", "forget")})
        self.assertEqual(set(re.findall(r'data-act="(\w+)"', studio)), {"start", "stop", "forget"})
        self.assertNotRegex(studio, r'\b(?:api|q)\("/api/remotes')
        self.assertEqual(studio.count("fetch("), 1)  # every call: here(), the shown Studio's through apiPath
        self.assertIn("here(apiPath(path, S.studio)", studio)


@unittest.skipUnless(shutil.which("node"), "node runs the page")
class PageTests(unittest.TestCase):
    """studio.js itself in node (tests/page_harness.js: a stand-in DOM, fetch, storage): what the page shows when
    answers come late, fail or belong to a Studio no longer shown."""
    HARNESS = Path(__file__).resolve().parent / "page_harness.js"

    def scenario(self, name: str) -> dict:
        r = subprocess.run(["node", str(self.HARNESS), name], capture_output=True, text=True, encoding="utf-8",
                           timeout=60)
        if r.returncode != 0:
            raise AssertionError(r.stderr)
        return json.loads(r.stdout)

    def test_a_tab_reloads_the_studio_its_url_names(self):
        got = self.scenario("url")
        self.assertEqual((got["local"]["studio"], got["local"]["selected"]), (None, "/a"))
        self.assertTrue(got["local"]["url"].startswith("?studio=local"), got["local"])
        self.assertEqual((got["none"]["studio"], got["none"]["selected"]), ("3", "/b"))  # no studio in the URL: storage
        self.assertTrue(got["none"]["url"].startswith("?studio=3"), got["none"])

    def test_an_unread_list_keeps_the_remote_shown_and_says_so(self):
        got = self.scenario("unread")
        self.assertEqual(got["unread"]["studio"], "3")
        self.assertIn("could not be read", got["unread"]["note"])
        self.assertTrue(got["unread"]["url"].startswith("?studio=3"))
        self.assertIsNone(got["gone"]["studio"])  # read, and 9 is not in it: this machine's

    def test_an_actions_late_answer_never_lands_on_another_studio(self):
        got = self.scenario("late")
        self.assertTrue(got["asked"]["busy"])
        after = got["after"]
        self.assertEqual((after["studio"], after["selected"], after["busy"], after["output"]), ("4", "/c", False, ""))
        self.assertEqual(got["runnerOfC"], "/c")

    def test_a_failed_forget_keeps_the_runner_and_says_why(self):
        got = self.scenario("failedForget")
        self.assertEqual((got["selected"], got["runnerOfB"], got["busy"]), ("/b", "/b", False))
        self.assertEqual(got["output"], "B: unknown runner")

    def test_an_add_moves_the_page_only_while_it_is_still_the_forms(self):
        got = self.scenario("add")
        self.assertEqual((got["cancelled"]["studio"], got["cancelled"]["adding"]), (None, None))
        self.assertIn(5, got["cancelled"]["remotes"])  # saved all the same, listed, not switched to
        self.assertEqual((got["cancelledFailing"]["studio"], got["cancelledFailing"]["adding"]), (None, None))
        self.assertEqual(got["switched"]["studio"], "4")
        self.assertEqual((got["plain"]["studio"], got["plain"]["name"], got["plain"]["adding"]), ("5", "E", None))
        self.assertEqual((got["failing"]["studio"], got["failing"]["adding"]["token"]), (None, "t"))
        self.assertIn("wrong token", got["failing"]["adding"]["error"])
        self.assertEqual((got["listFails"]["studio"], got["listFails"]["name"]), ("5", "E"))  # the returned record
        # a switch closes the form: its answer, late, neither reopens it nor moves the page back
        self.assertEqual((got["switchedFailing"]["studio"], got["switchedFailing"]["adding"]), ("4", None))
        self.assertEqual(got["switchedBack"]["studio"], None)
        self.assertIn(5, got["switchedBack"]["remotes"])
        self.assertEqual(got["draftKept"]["adding"], {"url": "f:1"})  # a new draft survives the old add's list redraw
        self.assertEqual(got["typedOn"]["adding"]["url"], "e:4748")  # typed during the check: kept with the error

    def test_a_failed_removal_keeps_the_remote_its_runner_and_the_page(self):
        got = self.scenario("remove")["failed"]
        self.assertEqual((got["studio"], got["runnerOfB"], got["remotes"]), ("3", "/b", [3, 4]))
        self.assertIn("B was not removed", got["note"])

    def test_a_removal_done_leaves_the_list_even_when_the_list_is_not_read(self):
        got = self.scenario("remove")["done"]
        self.assertEqual((got["studio"], got["remotes"], got["runnerOfB"], got["stale"]), (None, [4], None, True))

    def test_a_runner_its_studio_lists_late_is_drawn_and_read_then(self):
        got = self.scenario("offline")
        self.assertEqual((got["before"]["shown"], got["before"]["asked"]), (False, [1, 1]))  # asked at once, failed
        after = got["after"]
        self.assertEqual((after["selected"], after["shown"], after["pipeline"]), ("/b", True, {"read": True}))
        self.assertEqual(after["asked"], [2, 1])  # the pipeline has no poll to read it again; the details' poll will

    def test_a_studio_switched_to_reads_its_saved_runner_once_whenever_its_list_comes(self):
        for name in ("switched", "opened"):
            got = self.scenario("saved")[name]
            with self.subTest(name):
                self.assertEqual(got["atOnce"], ["/api/remote/3/runners", "/api/remote/3/runners/details?root=%2Fb",
                                                 "/api/remote/3/tasks?root=%2Fb"])
                self.assertEqual((got["beforeList"], got["drawn"], got["tasksShown"]), (1, True, [7]))
                self.assertEqual((got["afterList"], got["pause"], got["next"]), (1, 1, 2))

    def test_the_reads_of_a_saved_runner_the_list_lacks_are_dropped(self):
        got = self.scenario("saved")["gone"]
        self.assertEqual((got["selected"], got["tasks"], got["asked"]), (None, 0, 1))

    def test_answers_asked_before_the_same_runner_was_shown_again_are_dropped(self):
        got = self.scenario("again")
        self.assertEqual((got["statusAsked"], got["startAsked"]), (2, 2))
        self.assertEqual(got["pipeline"], {"fresh": True})  # the older status, answered last, never overwrote it
        self.assertEqual((got["busy"], got["output"]), (True, ""))  # the older start never ended the newer one

    def test_tasks_not_read_are_said_never_shown_as_none(self):
        got = self.scenario("tasksFail")
        self.assertTrue(got["summary"].endswith("· B does not answer: timed out (tasks)"), got["summary"])
        self.assertIn("B does not answer: timed out", got["errs"])
        self.assertNotIn("read before is shown", got["errs"])  # nothing of the tasks was read before
        self.assertIn("The tasks could not be read.", got["view"])
        self.assertNotIn("No tasks", got["view"])

    def test_a_remotes_list_asked_before_a_removal_never_brings_it_back(self):
        got = self.scenario("remotesOrder")
        self.assertEqual(got["removedNow"]["remotes"], [4])
        self.assertEqual((got["after"]["remotes"], got["after"]["stale"]), ([4], False))

    def test_a_read_slower_than_its_poll_is_asked_once_at_a_time(self):
        got = self.scenario("slow")
        once = {"runners": 1, "runners/details": 1, "tasks": 1, "tests": 1}
        self.assertEqual(got["waiting"], once)  # two minutes of polls, no answer
        self.assertEqual((got["answered"], got["pause"]), (once, once))  # the next poll is timed from the answer
        self.assertEqual(got["next"], {k: 2 for k in once})  # a failed read (tasks) goes on as well
        self.assertEqual(got["most"], 1)

    def test_the_pause_is_whole_after_every_read_whoever_asked_it(self):
        got = self.scenario("pace")
        # asked by: the page opening; held 15,999 ms; 7,999 ms after its answer; 8,000; a click between turns; the same
        self.assertEqual(got["answered"], [1, 1, 1, 2, 2, 3, 4])
        self.assertEqual(got["failed"], got["answered"])

    def test_another_runner_or_studio_is_asked_at_once_whatever_is_in_flight(self):
        got = self.scenario("slow")
        api = "/api/remote/3/"
        self.assertEqual(sorted(got["picked"]), [api + "runners/details?root=%2Fb2", api + "tasks?root=%2Fb2",
                                                 api + "tests?root=%2Fb2"])
        self.assertEqual(got["back"], [x.replace("b2", "b") for x in got["picked"]])
        self.assertEqual(got["studio"], ["/api/remote/4/runners"])
        self.assertEqual((got["studio_shown"], got["tasks"]), ("4", 0))  # nothing of the reads left landed
        self.assertGreaterEqual(got["polled"], 2)  # and polling goes on there

    def test_reads_asked_before_a_stop_are_asked_anew_after_it(self):
        got = self.scenario("change")
        self.assertEqual((got["before"], got["after"]), ({"runners": 2, "details": 2}, {"runners": 3, "details": 3}))
        self.assertEqual((got["alive"], got["busy"], got["output"]), (False, False, "stopped"))

    def test_another_tasks_log_is_asked_at_once(self):
        got = self.scenario("logs")
        self.assertEqual((got["task"], got["log"]), (8, [{"event": "eight"}]))

    def test_every_failing_read_of_what_is_shown_is_in_the_summary_until_read_or_left(self):
        got = self.scenario("failures")
        self.assertTrue(got["pipeline"].endswith("· B does not answer: timed out (pipeline)"), got["pipeline"])
        self.assertIn("data-pipe-refresh", got["pipelineBody"])
        self.assertEqual(got["recovered"], "1 running · 1 known")
        self.assertTrue(got["tests"].endswith("· B: tests: timed out (tests)"), got["tests"])
        self.assertTrue(got["log"].endswith("· B: no task 7 (task log)"), got["log"])  # the tests tab left: not said
        self.assertEqual(got["closed"], "1 running · 1 known")

    def test_reads_that_fail_keep_the_last_ones_shown_marked(self):
        got = self.scenario("lastRead")
        self.assertEqual((got["tasks"], got["running"]), ([7], [7]))  # the runner's own tasks error keeps them
        self.assertIn("B: tasks: timed out (tasks)", got["summary"])
        self.assertIn("B does not answer: reset (runner)", got["summary"])
        self.assertIn("What was read before is shown.", got["body"])
        self.assertIn("#7 seven", got["body"])  # still in work, as last read
        self.assertIn("Not read: the runner does not answer.", got["neverRead"])
        self.assertNotIn("not installed", got["neverRead"])
