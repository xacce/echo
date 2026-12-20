"""studio: the server (beats, the page, this machine only), what it reads from a project through the project's own
client, starting and replacing it, the page's pure views (node)."""
import http.client
import json
import os
import shutil
import socket
import sys
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

from echo.host import remove_tree
from echo.testkit import TestCase, module

server = module("studio.server")
beacon = module("studio.beacon")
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


def machine(project, **settings) -> None:
    (project.home / "settings.json").write_text(json.dumps({"studio": settings}), encoding="utf-8")


class StudioServerTests(TestCase):
    """The server in this process, on a free port, its database in the machine store of a temporary ECHO_HOME."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="echo-studio-"))
        self.addCleanup(remove_tree, tmp)
        u = tmp / "tasks"
        (u / "src").mkdir(parents=True)
        (u / "unit.json").write_text(json.dumps(TASKS), encoding="utf-8")
        (u / "src" / "fx.py").write_text(FX, encoding="utf-8")
        self.p = self.project(units=["studio"], extra=[u])
        self.port = free_port()
        machine(self.p, port=self.port, autostart=False)
        self.api = self.p.api("studio")
        env = mock.patch.dict(os.environ, {"ECHO_HOME": str(self.p.home), "ECHO_LEAK": "1"})
        env.start()
        self.addCleanup(env.stop)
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
        for name in ("studio.js", "tests_view.js", "pipeline_view.js", "studio.css"):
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
        with mock.patch.dict(os.environ, {"ECHO_BUILD": str(self.p.tmp / "not-a-set")}):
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


def remote(port, method, path, body=None, token=None, host="127.0.0.2"):
    """A request from another machine: a Host that is not this machine's, maybe the token."""
    c = http.client.HTTPConnection(host, port, timeout=30)
    headers = {"Host": f"{host}:{port}", "Content-Type": "application/json"}
    if token is not None:
        headers[server.TOKEN_HEADER] = token
    c.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, json.loads(data) if r.getheader("Content-Type", "").startswith("application/json") else data


class PeerTests(TestCase):
    """Two machines: FAR shares (every interface, a token), NEAR has it as a peer and shows its runners as its own,
    passing their requests on; the data is read where the clone is. 127.0.0.2 stands for the other machine."""

    def studio(self, project, **settings) -> int:
        port = free_port()
        machine(project, port=port, autostart=False, **settings)
        api = project.api("studio")
        t = threading.Thread(target=server.serve, args=(api,), daemon=True)
        t.start()
        self.addCleanup(lambda: (request(port, "POST", "/api/exit", {}), t.join(5)))
        self.assertTrue(beacon.wait(api, 10, up=True), "the server does not answer")
        return port

    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="echo-studio-"))
        self.addCleanup(remove_tree, tmp)
        u = tmp / "tasks"
        (u / "src").mkdir(parents=True)
        (u / "unit.json").write_text(json.dumps(TASKS), encoding="utf-8")
        (u / "src" / "fx.py").write_text(FX, encoding="utf-8")
        self.far_p = self.project(units=["studio"], extra=[u])
        env = mock.patch.dict(os.environ, {"ECHO_HOME": str(self.far_p.home)})  # the far one reads its project
        env.start()
        self.addCleanup(env.stop)
        self.far = self.studio(self.far_p, share=True, token="s3cret")
        request(self.far, "POST", "/api/beat", {"root": str(self.far_p.root), "name": "far-proj", "python": sys.executable})
        self.near_p = self.project(units=["studio"])
        self.near = self.studio(self.near_p, peers=[
            {"name": "far", "url": f"http://127.0.0.2:{self.far}", "token": "s3cret"},
            {"name": "gone", "url": f"http://127.0.0.2:{free_port()}", "token": "x"}])

    def test_another_machine_gets_the_api_only_and_only_with_the_token(self):
        self.assertEqual(remote(self.far, "GET", "/api/runners")[0], 403)
        self.assertEqual(remote(self.far, "GET", "/api/runners", token="wrong")[1], {"error": "wrong token"})
        status, runners = remote(self.far, "GET", "/api/runners", token="s3cret")
        self.assertEqual((status, [r["name"] for r in runners]), (200, ["far-proj"]))
        self.assertEqual(remote(self.far, "GET", "/", token="s3cret")[0], 403)  # no page
        self.assertEqual(remote(self.far, "POST", "/api/beat", {"root": "x"}, token="s3cret")[0], 403)
        self.assertEqual(remote(self.far, "POST", "/api/exit", {}, token="s3cret")[0], 403)
        self.assertEqual(request(self.far, "GET", "/api/health")[0], 200)  # this machine as before

    def test_a_studio_not_shared_answers_no_other_machine(self):
        with self.assertRaises(ConnectionRefusedError):  # this machine's loopback only
            remote(self.near, "GET", "/api/runners", token="s3cret")
        self.assertEqual(request(self.near, "GET", "/api/runners", host=f"far-name:{self.near}")[0], 403)

    def test_the_peer_s_runners_show_beside_and_their_requests_go_to_it(self):
        runners = request(self.near, "GET", "/api/runners")[1]
        far = next(r for r in runners if r.get("peer") == "far")
        self.assertEqual((far["root"], far["name"]), (f"far::{self.far_p.root}", "far-proj"))
        gone = next(r for r in runners if r.get("peer") == "gone")
        self.assertIn("does not answer", gone["name"])
        self.assertFalse(gone["alive"])
        d = request(self.near, "GET", "/api/tasks?root=" + quote(far["root"]))[1]
        self.assertEqual(d["tasks"][0]["argv"], ["--json"])  # read in the far project, by the far Studio
        self.assertIn("no peer 'nobody'", request(self.near, "GET", "/api/tasks?root=" + quote("nobody::x"))[1]["error"])
        self.assertEqual(request(self.near, "POST", "/api/runners/forget", {"root": far["root"]})[1], {"ok": True})
        self.assertEqual(remote(self.far, "GET", "/api/runners", token="s3cret")[1], [])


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
        self.assertNotIn("setInterval(loadPipeline", studio)  # refreshed on load and on the button only
