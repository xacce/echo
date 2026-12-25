"""The runner's test project: the runner on the set under test, a stand-in agent (backend `script`) and task types of
the project's own unit, each a script run by the local command `step`."""
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

from echo.testkit import STAND_COMMANDS, module, stand_in, stand_registry

CLIENT = "_echo/client/echo.py"
TREE_ENV = "ECHO_TEST_FIXTURE_TREE"

# A stand-in agent (backend `script`, testkit.stand_in): what it does is the task's field `mode`; `fail` always fails.
FAKE_AGENT = """import json, os, subprocess, sys, time
prompt = sys.stdin.read()
tid = os.environ["ECHO_TASK_SCOPE"]
def tasks(*a):
    return subprocess.run([sys.executable, "_echo/client/echo.py", "tasks", *a], capture_output=True, text=True,
                          encoding="utf-8")
t = json.loads(tasks("show", tid, "--json").stdout)
mode = "fail" if __file__.endswith("fail.py") else t["fields"].get("mode", "ok")
with open(os.environ["AGENT_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"task": int(tid), "mode": mode, "session": os.environ["ECHO_AGENT_SESSION"],
                        "resume": os.environ["ECHO_AGENT_RESUME"], "job": os.environ["ECHO_AGENT_JOB"],
                        "build": os.environ.get("ECHO_BUILD"), "prompt": prompt}) + "\\n")
if mode == "fail":
    sys.exit(3)
if mode in ("limit", "limit-hour") and not os.path.exists(os.environ["AGENT_LOG"] + ".limited"):
    open(os.environ["AGENT_LOG"] + ".limited", "w").close()
    print("Claude AI usage limit reached|" + str(int(time.time()) + (3 if mode == "limit" else 3600)))
    sys.exit(1)
if mode in ("net", "net-always"):
    tries = os.environ["AGENT_LOG"] + ".net"
    n = int(open(tries).read()) if os.path.exists(tries) else 0
    if mode == "net-always" or n == 0:
        open(tries, "w").write(str(n + 1))
        print("Error: read ECONNRESET")
        sys.exit(1)
if mode in ("orphan", "resumed"):  # a process of its session that left its tree (opencode's launcher on Windows)
    spawn = ("import subprocess, sys; p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)', "
             "'--session', sys.argv[1]], creationflags=0x208 if sys.platform == 'win32' else 0, "
             "start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
             "print(p.pid)")
    session = os.environ["ECHO_AGENT_SESSION"] or os.environ["ECHO_AGENT_RESUME"]
    pid = subprocess.run([sys.executable, "-c", spawn, session], capture_output=True,
                         text=True).stdout.strip()  # its parent is gone when this returns
    with open(os.environ["AGENT_LOG"] + ".orphan.tmp", "w") as f:
        f.write(pid)
    os.replace(os.environ["AGENT_LOG"] + ".orphan.tmp", os.environ["AGENT_LOG"] + ".orphan")
if mode in ("silent", "orphan"):  # hangs; "resumed" goes on to hand its task in
    time.sleep(600)
if mode == "lazy":
    sys.exit(0)
tasks("section", tid, "result", "done by the fake agent")
tasks("move", tid, "done")
if mode == "linger":  # handed in, its process goes on
    time.sleep(600)
"""

# The project's command `step`: runs the type's script `_echo/local/types/<type>.py <step>` in this process, the
# payload on its stdin (the runner calls `local step prepare|finish`).
STEP_PY = """import io, json, os, runpy, sys


def step(api, argv):
    data = sys.stdin.read()
    task = json.loads(data)["task"]
    started = os.environ.get("FINISH_STARTED")
    if started and task.get("type") == "slow":
        with open(started, "a", encoding="utf-8") as f:
            f.write(json.dumps({"task": int(task["id"]), "step": argv[0] if argv else "", "pid": os.getpid()}) + "\\n")
    script = api.project.root / "_echo/local/types" / (task["type"] + ".py")
    sys.stdin, sys.argv = io.StringIO(data), [str(script), *argv]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    finally:
        sys.stdout.flush()
    return 0


def svc(api, argv):
    import os, sys, time
    print("up", argv[0], flush=True)
    if argv[0] == "wait":
        print("stdin", "stop" if os.environ.get("ECHO_STOP_ON_STDIN") else "none", flush=True)
        time.sleep(60)
    elif argv[0] == "gentle":
        sys.stdin.read()  # the runner closes the pipe: the stop request, answered cleanly
        print("bye", flush=True)
    return 0
"""

TASKS = "[sys.executable, '_echo/client/echo.py', 'tasks', *a]"

# Type `wishes`: its first `finish` sends the task back to its session.
WISHES_TYPE = f"""import json, subprocess, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
tid = str(data["task"]["id"])
if step == "finish" and data["task"]["handed_in"] and not data["task"]["fields"].get("sent"):
    for a in (("field", tid, "sent", "true"), ("move", tid, "repeat")):
        subprocess.run({TASKS}, check=True, capture_output=True)
"""

# Type `full`: its prepare gives the whole input to a fresh session, nothing to a resumed one.
FULL_TYPE = """import json, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "prepare":
    print(json.dumps({} if data["resume"] else {"input": "THE WHOLE INPUT"}))
"""

# Type `gated`, no hand-in type: its `finish` does its work only on a task at done.
GATED_TYPE = f"""import json, subprocess, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
if step == "finish" and data["task"]["status"] == "done":
    a = ("field", str(data["task"]["id"]), "finished", "1")
    subprocess.run({TASKS}, check=True, capture_output=True)
"""

# Type `failing`: its `finish` fails.
FAILING_TYPE = """import sys
sys.stdin.read()
if sys.argv[1] == "finish":
    print("the finish broke")
    sys.exit(1)
"""

# Type `check`: after its run, the first time, asks for changes in the task it depends on.
CHECK_TYPE = f"""import json, subprocess, sys
step, data = sys.argv[1], json.loads(sys.stdin.read())
def tasks(*a):
    subprocess.run({TASKS}, check=True, capture_output=True)
if step == "prepare":
    print(json.dumps({{"input": "Look at task " + str(data["deps"][0]["id"]) + "."}}))
elif step == "finish":
    t = data["task"]
    rounds = t["fields"].get("rounds", 0) + 1
    tasks("field", str(t["id"]), "rounds", str(rounds))
    if rounds == 1:
        work = str(t["deps"][0])
        tasks("section", work, "notes", "Rename the handler.")
        tasks("move", work, "repeat")
        tasks("move", str(t["id"]), "open")
"""

# Type `slow`: its `finish` (or, with the task's field hold=prepare, its `prepare`) logs itself and waits for the
# gate file, then marks the task.
SLOW_TYPE = f"""import json, os, subprocess, sys, time
step, data = sys.argv[1], json.loads(sys.stdin.read())
tid = str(data["task"]["id"])
if step == data["task"]["fields"].get("hold", "finish"):
    delay = float(os.environ.get("FINISH_START_DELAY", "0"))
    if delay > 0:
        time.sleep(delay)
    with open(os.environ["FINISH_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps({{"task": int(tid), "step": step, "pid": os.getpid(),
                            "run": data.get("run", {{}}).get("id")}}) + "\\n")
    stop = os.environ.get("FINISH_STOP")
    def stopped():
        return bool(stop) and os.path.exists(stop)
    def acknowledge():
        with open(os.environ["FINISH_ACK"], "a", encoding="utf-8") as f:
            f.write(json.dumps({{"task": int(tid), "step": step, "pid": os.getpid(),
                                "run": data.get("run", {{}}).get("id")}}) + "\\n")
    if stopped():
        acknowledge()
        sys.exit(5)
    seconds = float(os.environ.get("FINISH_DEADLINE", "60"))
    deadline = time.monotonic() + seconds
    while (not os.path.exists(os.environ["FINISH_GATE"]) and not stopped()
           and time.monotonic() < deadline):
        time.sleep(0.1)
    if stopped():
        acknowledge()
        sys.exit(5)
    if not os.path.exists(os.environ["FINISH_GATE"]):
        print(f"slow fake: FINISH_GATE did not open in {{seconds:g}}s", file=sys.stderr)
        sys.exit(4)
if step == "finish":
    a = ("field", tid, "finished", str(data["task"]["fields"].get("finished", 0) + 1))
    subprocess.run({TASKS}, check=True, capture_output=True)
"""

PLAIN_TYPE = "import sys; sys.stdin.read()\n"
BAD_TYPE = "import sys\nprint('no input')\nsys.exit(1)\n"
RUN_SECONDS = 90  # a `start --once` of a handful of tasks: each session and step a few processes of the client

# A fixture-side watchdog for the test process: if the adapter or a budget kills the test process without its
# cleanups running, it kills every process left with this test's marker.
WATCHDOG = r'''import os, sys, time
from pathlib import Path

parent, birth, token = int(sys.argv[1]), sys.argv[2], sys.argv[3]
needle = ("ECHO_TEST_FIXTURE_TREE=" + token).encode()


def parent_gone():
    proc = Path("/proc")
    if (proc / "self" / "stat").is_file():
        try:
            text = (proc / str(parent) / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return True
        try:
            fields = text.rsplit(") ", 1)[1].split()
        except IndexError:
            return True
        if fields[0] in ("Z", "X"):
            return True
        return birth not in ("", "unknown") and fields[19] != birth
    try:
        os.kill(parent, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def victims():
    proc = Path("/proc")
    if not (proc / "self").is_dir():
        return []
    found = []
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            env = (entry / "environ").read_bytes()
        except OSError:
            continue
        if needle in env.split(b"\0"):
            found.append(int(entry.name))
    return found


while not parent_gone():
    time.sleep(0.05)
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    pids = victims()
    if not pids:
        break
    for pid in pids:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    time.sleep(0.05)
'''


class RunnerProject:
    """Mixed into an echo.testkit TestCase: `self.p`, the project, and its helpers."""

    finish_deadline = 60  # seconds the slow fake waits for its gate
    finish_start_delay = 0  # seconds the slow fake takes to start, before it logs its pid

    def setUp(self):
        super().setUp()
        self.types: dict[str, dict] = {}  # the project's task types: what their `tasks:types` entry adds
        self.scripts: dict[str, str] = {}
        self.services: dict[str, dict] = {}
        self.workflow: dict = {}  # the project's `tasks:workflow` entry, when it has one
        self.make()

    def make(self, extra=()) -> None:
        """The project, its agent and its unit; `extra`: source directories of more units built with it."""
        self.p = self.project(units=["runner"], local={"requires": {"tasks": ">=1", "runner": ">=1"}},
                              files={"_echo/local/src/types.py": STEP_PY}, extra=list(extra))
        self.tmp = self.p.tmp
        self.agent = stand_in(self.p, "agent", FAKE_AGENT)
        self.fail_agent = stand_in(self.p, "fail", FAKE_AGENT)
        stand_registry(self.p, {"medium": self.agent, "low": self.agent, "fail": self.fail_agent})
        self.agent_log = self.tmp / "agent.jsonl"
        self.finish_log, self.gate = self.tmp / "finish.jsonl", self.tmp / "gate"
        self.finish_started = self.tmp / "finish.started.jsonl"
        self.finish_stop, self.finish_ack = self.tmp / "finish.stop", self.tmp / "finish.ack.jsonl"
        self.tree_token = uuid.uuid4().hex
        self._held: dict[int, str | None] = {}  # slow step pids and birth identities
        self._job = self._kernel = None
        if os.name == "nt":
            self._job, self._kernel = _new_job()
            self.addCleanup(self._close_job, self._job, self._kernel)
        else:
            self._start_watchdog()
        for name in self.scripts:
            self.p.write(f"_echo/local/types/{name}.py", self.scripts[name])
        self.configure()
        self.db_path = self.p.api("tasks").store("tasks").path / "tasks.db"

    def _start_watchdog(self) -> None:
        p = subprocess.Popen([sys.executable, "-c", WATCHDOG, str(os.getpid()), str(_birth(os.getpid()) or ""),
                              self.tree_token], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env={k: v for k, v in os.environ.items() if k != TREE_ENV},
                             start_new_session=True)
        self.addCleanup(self._stop_process, p)

    @staticmethod
    def _stop_process(p: subprocess.Popen) -> None:
        if p.poll() is None:
            p.kill()
        p.wait()

    def _close_job(self, job, kernel) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and _job_active(job, kernel) != 0:
            time.sleep(0.05)
        if _job_active(job, kernel) != 0:
            kernel.TerminateJobObject(job, 1)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and _job_active(job, kernel) != 0:
                time.sleep(0.05)
        kernel.CloseHandle(job)

    # --- the project's unit ---

    def configure(self, **cfg):
        self.settings = {"poll_seconds": 0.2, "stuck_minutes": 10, **cfg}
        self.write_local()

    def write_local(self):
        local = {"name": "local", "description": "the test project.", "api": 1,
                 "requires": {"tasks": ">=1", "runner": ">=1"},
                 "commands": {"step": "types:step", "svc": "types:svc", **STAND_COMMANDS},
                 "configure": {"runner": self.settings},
                 "contrib": {"tasks:types": [{"id": t, "value": {"type": t, "command": "step", **v}}
                                             for t, v in self.types.items()],
                             "runner:services": [{"id": k, "value": v} for k, v in self.services.items()],
                             "tasks:workflow": [{"id": "flow", "value": self.workflow}] if self.workflow else []}}
        self.p.write("_echo/local/unit.json", json.dumps(local, indent=1))

    def type_script(self, name: str, code: str, hand_in: bool = False) -> None:
        """Task type `name` of the project, run by `code`; with `hand_in`, done only after its finish."""
        self.p.write(f"_echo/local/types/{name}.py", code)
        self.types[name] = {"hand_in": True} if hand_in else {}
        self.scripts[name] = code
        self.write_local()

    def slow_type(self, hand_in: bool = False) -> None:
        self.type_script("slow", SLOW_TYPE, hand_in)

    # --- commands ---

    def env(self, **extra) -> dict:
        values = {"AGENT_LOG": str(self.agent_log), "FINISH_LOG": str(self.finish_log),
                  "FINISH_GATE": str(self.gate), "FINISH_DEADLINE": str(self.finish_deadline),
                  "FINISH_START_DELAY": str(self.finish_start_delay), "FINISH_STARTED": str(self.finish_started),
                  "FINISH_STOP": str(self.finish_stop), "FINISH_ACK": str(self.finish_ack),
                  TREE_ENV: self.tree_token}
        values.update(extra)
        return self.p.env(**values)

    def echo(self, *args, check=True, env=None, timeout=60, input=None) -> subprocess.CompletedProcess:
        r = subprocess.run([sys.executable, CLIENT, *args], cwd=self.p.root, input=input, capture_output=True,
                           text=True, encoding="utf-8", env=self.env(**(env or {})), timeout=timeout)
        if check and r.returncode != 0:
            self.fail(f"{args}: {r.stdout}{r.stderr}")
        return r

    def tasks(self, *args) -> str:
        return self.echo("tasks", *args).stdout.strip()

    def task(self, tid) -> dict:
        return json.loads(self.tasks("show", str(tid), "--json"))

    def add(self, title, *args) -> str:
        if not {"backlog", "--backlog", "--model-tag", "--agent-tag"} & set(args):
            args = (*args, "--model-tag", "medium")
        return self.tasks("add", title, *args)

    def run_once(self) -> str:
        return self.echo("runner", "start", "--once", timeout=RUN_SECONDS).stdout

    def bg(self, *args) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, CLIENT, "runner", "start", *args], cwd=self.p.root,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env())
        if os.name == "nt":
            _job_assign(self._job, self._kernel, p)
        self.addCleanup(self.kill_tree, p)
        return p

    def kill_tree(self, p: subprocess.Popen) -> None:
        """Stop the runner, its process tree, and any slow step of its test, waiting for them to exit."""
        self.holding()
        self.started()
        self.finish_stop.touch()
        runner_alive = p.poll() is None
        try:
            if os.name == "nt":
                if runner_alive:
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
            else:
                _stop_descendants(p.pid)
        finally:
            p.wait()
        if runner_alive:  # the tree kill reached them; finish any that survived it
            for pid, ident in list(self._held.items()):
                if ident is None:
                    continue
                current = _birth(pid)
                if current is None or current not in (ident, "unknown"):
                    continue  # gone, or the pid now belongs to another process
                if os.name == "nt":
                    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
                else:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                self._wait_gone(pid, ident)
        self._wait_tree_gone()

    def _wait_gone(self, pid: int, ident: str) -> None:
        def gone():
            current = _birth(pid)
            return current is None or (ident != "unknown" and current not in (ident, "unknown"))
        self.wait(gone, f"process {pid} to exit cleanup", seconds=10)

    def _tracked_alive(self) -> list[int]:
        alive = []
        for pid, ident in self._held.items():
            if ident is None:
                continue
            current = _birth(pid)
            if current is not None and current in (ident, "unknown"):
                alive.append(pid)
        return alive

    def _tree_pids(self) -> list[int]:
        proc = Path("/proc")
        if not (proc / "self").is_dir():
            return []
        needle = f"{TREE_ENV}={self.tree_token}".encode()
        found = []
        for entry in proc.iterdir():
            if not entry.name.isdigit() or int(entry.name) == os.getpid():
                continue
            try:
                env = (entry / "environ").read_bytes()
            except OSError:
                continue
            if needle in env.split(b"\0"):
                found.append(int(entry.name))
        return found

    def _wait_tree_gone(self) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if os.name == "nt":
                active = _job_active(self._job, self._kernel)
                left = [f"{active} job process(es)"] if active else []
            else:
                left = [f"pid {pid}" for pid in sorted(set(self._tree_pids()) | set(self._tracked_alive()))]
            if not left:
                return
            time.sleep(0.05)
        if os.name == "nt":
            self._kernel.TerminateJobObject(self._job, 1)
        else:
            for pid in set(self._tree_pids()) | set(self._tracked_alive()):
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        self.fail(f"processes left after runner test cleanup: {', '.join(left)}")

    def _acks(self) -> list[dict]:
        if not self.finish_ack.exists():
            return []
        return [json.loads(x) for x in self.finish_ack.read_text(encoding="utf-8").splitlines()]

    def stop(self, p: subprocess.Popen) -> None:
        self.echo("runner", "stop")
        p.wait(timeout=RUN_SECONDS)

    def wait(self, cond, what: str, seconds=RUN_SECONDS):
        end = time.time() + seconds
        while time.time() < end:
            if cond():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def calls(self) -> list[dict]:
        if not self.agent_log.exists():
            return []
        return [json.loads(x) for x in self.agent_log.read_text(encoding="utf-8").splitlines()]

    def events(self, tid) -> list[str]:
        return [e["event"] for e in json.loads(self.echo("runner", "log", "--task", str(tid), "--json").stdout)]

    def events_now(self, tid) -> list[str]:  # the same events, read from the database: a poll costs no process
        if not self.db_path.exists():
            return []
        c = sqlite3.connect(self.db_path)
        try:
            return [r[0] for r in c.execute("SELECT event FROM runner_events WHERE task=? ORDER BY id", (tid,))]
        except sqlite3.OperationalError:
            return []
        finally:
            c.close()

    def sql(self, query: str, args=()) -> list[tuple]:
        c = sqlite3.connect(self.db_path, timeout=20)
        try:
            with c:
                return c.execute(query, args).fetchall()
        finally:
            c.close()

    def holding(self) -> list[dict]:
        if not self.finish_log.exists():
            return []
        held = [json.loads(x) for x in self.finish_log.read_text(encoding="utf-8").splitlines()]
        self._track(held)
        return held

    def started(self) -> list[dict]:
        if not self.finish_started.exists():
            return []
        started = [json.loads(x) for x in self.finish_started.read_text(encoding="utf-8").splitlines()]
        self._track(started)
        return started

    def _track(self, entries: list[dict]) -> None:
        for h in entries:
            pid = int(h["pid"])
            if pid not in self._held:
                self._held[pid] = _birth(pid)

    def status(self) -> dict:
        return json.loads(self.echo("runner", "status", "--json").stdout)

    def problems(self, *args) -> list[dict]:
        return json.loads(self.echo("problems", "list", *args, "--json").stdout)

    def assert_beats(self) -> None:
        first = self.status()["heartbeat"]
        self.wait(lambda: self.status()["heartbeat"] != first, "a fresh heartbeat")
        self.assertTrue(self.status()["alive"])

    @staticmethod
    def alive(pid: int) -> bool:
        if os.name == "nt":
            r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
            return f" {pid} " in r.stdout
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True


def _birth(pid: int) -> str | None:
    """The process's birth identity through the agents client, None when it is gone."""
    global _process
    if _process is None:
        _process = module("runner.loop").client.process
    return _process.birth(pid)


_process = None

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    class _BasicLimits(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD),
                    ("working_set", ctypes.c_size_t * 2), ("count", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                    ("scheduling", wintypes.DWORD)]

    class _Limits(ctypes.Structure):
        _fields_ = [("basic", _BasicLimits), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    class _Accounting(ctypes.Structure):
        _fields_ = [("times", ctypes.c_int64 * 4), ("faults", wintypes.DWORD), ("total", wintypes.DWORD),
                    ("active", wintypes.DWORD), ("terminated", wintypes.DWORD)]

    def _new_job():
        """A job whose processes die with the test process, even when its cleanups do not run."""
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        job = wintypes.HANDLE(kernel.CreateJobObjectW(None, None))
        limits = _Limits(_BasicLimits(flags=0x2000))  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise ctypes.WinError(ctypes.get_last_error())
        return job, kernel

    def _job_assign(job, kernel, proc: subprocess.Popen) -> None:
        if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
            raise ctypes.WinError(ctypes.get_last_error())

    def _job_active(job, kernel) -> int | None:
        info = _Accounting()
        if not kernel.QueryInformationJobObject(job, 1, ctypes.byref(info), ctypes.sizeof(info), None):
            return None
        return info.active


def _children(pid: int) -> list[int]:
    """The pid's direct children, from /proc on Linux and ps elsewhere."""
    proc = Path("/proc")
    if (proc / "self" / "stat").is_file():
        found = []
        try:
            entries = list(proc.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                fields = (entry / "stat").read_text(encoding="utf-8", errors="replace").rsplit(") ", 1)[1].split()
                if int(fields[1]) == pid:
                    found.append(int(entry.name))
            except (OSError, IndexError, ValueError):
                continue
        return found
    try:
        rows = subprocess.check_output(["ps", "-A", "-o", "pid=,ppid="], text=True)
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for row in rows.splitlines():
        parts = row.split()
        if len(parts) == 2 and parts[1].isdigit() and int(parts[1]) == pid:
            found.append(int(parts[0]))
    return found


def _stop_descendants(pid: int) -> None:
    """Kill a process and its children by parentage, even those in a session of their own (a finish step's)."""
    try:
        os.kill(pid, signal.SIGSTOP)
    except ProcessLookupError:
        return
    try:
        for child in _children(pid):
            _stop_descendants(child)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def unit_dir(root: Path, doc: dict, files: dict) -> Path:
    """A fixture unit's source directory (testkit's `extra`)."""
    d = root / doc["name"]
    for rel, text in {"unit.json": json.dumps(doc), **files}.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    return d
