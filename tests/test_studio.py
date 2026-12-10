import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from echo_lib.install import install
from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SOURCE / "bundles" / "studio" / "files" / "scripts"))

from studio_lib import server  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def request(port, method, path, body=None, host=None, origin=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    headers = {"Host": host or f"echo.localhost:{port}", "Content-Type": "application/json"}
    if origin:
        headers["Origin"] = origin
    c.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if r.getheader("Content-Type", "").startswith("application/json") else data


class StudioServerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.port = free_port()
        t = threading.Thread(target=server.serve, args=(self.port, self.home), daemon=True)
        t.start()
        self.addCleanup(lambda: (request(self.port, "POST", "/api/exit", {}), t.join(5)))
        end = time.time() + 10
        while time.time() < end:
            try:
                request(self.port, "GET", "/api/health")
                return
            except OSError:
                time.sleep(0.05)
        self.fail("the server does not answer")

    def test_beats_list_and_forget(self):
        root = str(self.home / "proj")
        self.assertEqual(request(self.port, "POST", "/api/beat", {"root": root, "name": "proj", "pid": 7,
                                                                  "threads": 8, "busy": 2})[0], 200)
        [r] = request(self.port, "GET", "/api/runners")[1]
        self.assertEqual((r["root"], r["name"], r["busy"], r["alive"], r["missing"]), (root, "proj", 2, True, True))
        request(self.port, "POST", "/api/beat", {"root": root, "stopped": True})
        self.assertFalse(request(self.port, "GET", "/api/runners")[1][0]["alive"])
        self.assertEqual(request(self.port, "POST", "/api/runners/forget", {"root": root})[1], {"ok": True})
        self.assertEqual(request(self.port, "GET", "/api/runners")[1], [])
        request(self.port, "POST", "/api/beat", {"root": root})  # a runner that starts again is back
        self.assertEqual(len(request(self.port, "GET", "/api/runners")[1]), 1)
        self.assertEqual(request(self.port, "POST", "/api/runners/start", {"root": root})[0], 409)  # folder gone

    def test_page(self):
        status, page = request(self.port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"echo studio", page)
        for name in ("studio.js", "tests_view.js", "studio.css"):
            self.assertEqual(request(self.port, "GET", "/" + name)[0], 200)
        for name in ("/server.py", "/../server.py", "/static/index.html"):
            self.assertEqual(request(self.port, "GET", name)[0], 404)

    def test_tasks_of_a_project(self):
        repo = self.home / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        install(SOURCE, repo, ["tasks"])
        tiers = {t: {"agent": "claude", "model": "m"} for t in ("junior", "middle", "senior")}
        (repo / "_echo/config.json").write_text(json.dumps({"tiers": tiers}), encoding="utf-8")

        def tasks(*args):
            subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", *args], cwd=repo, check=True,
                           capture_output=True)
        tasks("add", "Design", "--tier", "middle", "--label", "auth")
        tasks("add", "Build", "--tier", "middle", "--dep", "1", "--body", "What and why.")
        tasks("finding", "2", "A loose end.")
        root = str(repo)
        request(self.port, "POST", "/api/beat", {"root": root, "name": "repo", "python": sys.executable})
        q = "?root=" + quote(root)
        d = request(self.port, "GET", "/api/tasks" + q)[1]
        self.assertEqual([(t["id"], t["status"], t["deps"]) for t in d["tasks"]], [(1, "draft", []), (2, "draft", [1])])
        self.assertEqual(d["tasks"][0]["dependents"], [2])
        self.assertEqual(d["tasks"][1]["sections"][0]["text"], "What and why.")
        self.assertEqual(d["tasks"][1]["findings"][0]["text"], "A loose end.")
        self.assertIn("done", d["statuses"]["statuses"])
        log = request(self.port, "GET", "/api/tasks/log" + q + "&id=2")[1]
        self.assertEqual(log[0]["event"], "created")
        self.assertEqual(request(self.port, "GET", "/api/tasks/log" + q + "&id=x")[0], 400)
        self.assertEqual(request(self.port, "GET", "/api/tests" + q), (200, {"tests": []}))  # no tests bundle: empty
        self.assertEqual(request(self.port, "GET", "/api/tasks?root=nowhere")[0], 404)

    def test_tests_of_a_project_with_their_measured_speed(self):
        repo = self.home / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            git(repo, "config", k, v)
        install(SOURCE, repo, ["tests"])
        adapters = repo / "_echo/scripts/test-adapters"
        adapters.mkdir()
        (adapters / "fake.py").write_text('print(\'[{"id": "t1", "file": "a.fake", "tags": ["fast", "perf"]}, '
                                          '{"id": "t2", "file": "a.fake", "tags": []}]\')\n', encoding="utf-8")
        git(repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", "echo")  # a HEAD; adding _echo is slow
        runs = repo / ".git/echo-tests/runs.jsonl"
        runs.parent.mkdir(exist_ok=True)
        runs.write_text("".join(json.dumps({"test": "fake:t1", "commit": "x", "result": "passed", "seconds": s,
                                            "load": None, "multiplier": m}) + "\n"
                                for s, m in ((4.0, 2.0), (3.0, 1.0), (9.0, 1.0))), encoding="utf-8")
        request(self.port, "POST", "/api/beat", {"root": str(repo), "name": "repo", "python": sys.executable})
        with mock.patch.dict(os.environ, {"ECHO_TESTS_NOT": "very-slow"}):  # started by a pipeline: t2 still shows
            d = request(self.port, "GET", "/api/tests?root=" + quote(str(repo)))[1]
        t1, t2 = d["tests"]
        self.assertEqual({k: t1[k] for k in ("id", "speed", "median", "measured", "runs", "tags")},
                         {"id": "fake:t1", "speed": "medium", "median": 3.0, "measured": 3, "runs": 3,
                          "tags": ["perf"]})
        self.assertIn("speed tag fast", t1["problems"][0])
        self.assertEqual((t2["speed"], t2["median"], t2["state"]), (None, None, "never"))
        self.assertEqual((t1["group"], t1["group_size"], t1["last"]["result"], t2["last"]),
                         ("fake:t1", 1, "passed", None))  # the tab's columns
        self.assertEqual((t1["actuality"], t1["branch"]), (0.0, "main"))
        self.assertEqual(request(self.port, "GET", "/api/tests?root=nowhere")[0], 404)

    def test_backlog_items_reach_the_page(self):
        repo = self.home / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        install(SOURCE, repo, ["tasks"])
        tiers = {t: {"agent": "claude", "model": "m"} for t in ("junior", "middle", "senior")}
        (repo / "_echo/config.json").write_text(json.dumps({"tiers": tiers}), encoding="utf-8")

        def tasks(*args):
            subprocess.run([sys.executable, "_echo/echo.py", "run", "tasks", *args], cwd=repo, check=True,
                           capture_output=True)
        tasks("backlog", "Idle runner", "--body", "It waits for nothing.")
        tasks("add", "Old one", "--label", "backlog")  # made before the backlog existed
        tasks("add", "Plain", "--tier", "middle")
        root = str(repo)
        request(self.port, "POST", "/api/beat", {"root": root, "name": "repo", "python": sys.executable})
        d = request(self.port, "GET", "/api/tasks?root=" + quote(root))[1]
        self.assertEqual([(t["id"], t["backlog"]) for t in d["tasks"]], [(1, True), (2, True), (3, False)])
        self.assertEqual(d["tasks"][0]["sections"][0]["text"], "It waits for nothing.")
        self.assertIn("closed", d["statuses"]["statuses"])

    def test_only_this_machine(self):
        self.assertEqual(request(self.port, "GET", "/api/runners", host="evil.example")[0], 403)
        self.assertEqual(request(self.port, "GET", "/api/runners", host=f"localhost:{self.port}")[0], 200)
        beat = {"root": "x"}
        self.assertEqual(request(self.port, "POST", "/api/beat", beat, origin="https://evil.example")[0], 403)
        self.assertEqual(request(self.port, "POST", "/api/beat", beat, origin=f"http://echo.localhost:{self.port}")[0], 200)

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
        self.assertEqual(server.serve(self.port, self.home), 1)


@unittest.skipUnless(shutil.which("node"), "node runs the tests tab's pure functions")
class TestsTabTests(unittest.TestCase):
    """tests_view.js: the sorting and the cells of the tests tab, run by node."""
    VIEW = SOURCE / "bundles/studio/files/scripts/studio_lib/static/tests_view.js"

    def view(self, expr: str):
        r = subprocess.run(["node", "-e", f"const v = require(process.argv[1]); console.log(JSON.stringify({expr}))",
                            str(self.VIEW)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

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
        text = (self.VIEW.parent / "studio.js").read_text(encoding="utf-8")
        colors = text[text.index("const COLORS"):text.index("function color")]
        for name in ("passed", "failed", "too-slow", "skipped", "missing", "stale", "never"):
            self.assertRegex(colors, rf'(?<![\w-])"?{name}"?:', name)

    def test_while_actuality_tells_nothing_the_tab_sorts_by_last_run(self):
        flat = '[{id: "a", actuality: 0, last: null}, {id: "b", actuality: 0, last: {at: "2026-12-10T05:00:00"}}]'
        varied = '[{id: "a", actuality: 0, last: null}, {id: "b", actuality: 0.1, last: null}]'
        self.assertEqual(self.view(f"[v.autoSort({flat}), v.autoSort({varied}), v.sameValues({flat}, 'actuality')]"),
                         [["last", 1], ["actuality", 1], True])


class StudioWithRunnerTests(unittest.TestCase):
    """A project with the runner: the runner installs Studio, beats to it; the page starts and stops it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        install(SOURCE, self.repo, ["runner"])
        tiers = {t: {"agent": "claude", "model": "m"} for t in ("junior", "middle", "senior")}
        (self.repo / "_echo/config.json").write_text(json.dumps({"tiers": tiers, "runner": {"poll_seconds": 0.2}}),
                                                     encoding="utf-8")
        self.port = free_port()
        self.studio_env = {"ECHO_STUDIO": "1", "ECHO_STUDIO_PORT": str(self.port),
                           "ECHO_STUDIO_HOME": str(self.tmp / "studio"), "ECHO_STUDIO_AUTOSTART": "0"}
        self.addCleanup(lambda: self.echo("runner", "stop", check=False))
        self.addCleanup(self.exit_studio)

    def env(self) -> dict:
        e = {**os.environ, **self.studio_env}
        for k in ("ECHO_ROOT", "ECHO_TASK_SCOPE"):
            e.pop(k, None)
        return e

    def echo(self, *args, check=True):
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", *args], cwd=self.repo, capture_output=True,
                           text=True, encoding="utf-8", env=self.env(), timeout=120)
        if check and r.returncode != 0:
            self.fail(f"{args}: {r.stdout}{r.stderr}")
        return r

    def api(self, method, path, body=None):
        return request(self.port, method, path, body)[1]

    def exit_studio(self):
        try:
            self.api("POST", "/api/exit", {})
        except OSError:
            pass

    def wait(self, cond, what, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            try:
                if cond():
                    return
            except OSError:
                pass
            time.sleep(0.2)
        self.fail(f"timed out waiting for {what}")

    def mine(self) -> dict | None:
        return next((r for r in self.api("GET", "/api/runners") if Path(r["root"]).samefile(self.repo)), None)

    def version(self) -> int:
        return int(json.loads((self.repo / "_echo/bundles.json").read_text(encoding="utf-8"))["studio"]["version"])

    def test_runner_installs_studio_and_the_page_drives_it(self):
        p = subprocess.Popen([sys.executable, "_echo/echo.py", "run", "runner", "start"], cwd=self.repo,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.env())
        self.addCleanup(lambda: p.poll() is None and p.kill())
        self.wait(lambda: (self.mine() or {}).get("alive"), "the runner in Studio")
        self.assertEqual(self.api("GET", "/api/health")["version"], self.version())
        self.assertTrue((self.tmp / "studio" / "app" / "studio.py").exists())
        r = self.mine()
        self.assertEqual((r["name"], r["threads"], r["busy"]), ("repo", 8, 0))
        d = self.api("GET", "/api/runners/details?root=" + quote(r["root"]))
        self.assertTrue(d["status"]["alive"])
        self.assertEqual(d["events"][0]["event"], "runner-started")
        self.assertEqual(d["problems"], [])
        self.echo("problems", "add", "a red flag")
        d = self.api("GET", "/api/runners/details?root=" + quote(r["root"]))
        self.assertEqual([x["text"] for x in d["problems"]], ["a red flag"])
        self.assertEqual(self.api("GET", "/api/tasks?root=" + quote(r["root"]))["tasks"], [])

        self.assertTrue(self.api("POST", "/api/runners/stop", {"root": r["root"]})["ok"])
        p.wait(30)
        self.wait(lambda: not self.mine()["alive"], "the runner gone from Studio")

        self.assertTrue(self.api("POST", "/api/runners/start", {"root": r["root"]})["ok"])
        self.wait(lambda: self.mine()["alive"], "the runner started from the page")
        self.wait(lambda: json.loads(self.echo("runner", "status", "--json").stdout)["alive"], "the runner alive")

    def test_install_updates_an_older_studio(self):
        self.assertIn(f"Studio {self.version()} started", self.echo("studio", "install").stdout)
        self.assertIn("runs at", self.echo("studio", "install").stdout)  # as new: nothing to do
        old_pid = self.api("GET", "/api/health")["pid"]
        b = json.loads((self.repo / "_echo/bundles.json").read_text(encoding="utf-8"))
        b["studio"]["version"] = str(self.version() + 1)
        (self.repo / "_echo/bundles.json").write_text(json.dumps(b), encoding="utf-8")
        self.assertIn(f"Studio {self.version()} updated", self.echo("studio", "start").stdout)
        h = self.api("GET", "/api/health")
        self.assertEqual(h["version"], self.version())
        self.assertNotEqual(h["pid"], old_pid)
        self.assertIn(f"Studio {self.version()} runs", self.echo("studio", "status").stdout)


class StudioOffTests(unittest.TestCase):
    def test_disabled_runner_leaves_studio_alone(self):
        from studio_lib import client
        with mock.patch.dict(os.environ, {"ECHO_STUDIO": "0"}):
            self.assertIsNone(client.ensure())
            self.assertFalse(client.Beacon(dict).start().thread.is_alive())


if __name__ == "__main__":
    unittest.main()
