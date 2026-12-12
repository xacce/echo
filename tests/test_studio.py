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

from echo_lib import versions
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
        self.assertIn(b"pipeline_view.js", page)
        for name in ("studio.js", "tests_view.js", "pipeline_view.js", "studio.css"):
            self.assertEqual(request(self.port, "GET", "/" + name)[0], 200)
        for name in ("/server.py", "/../server.py", "/static/index.html"):
            self.assertEqual(request(self.port, "GET", name)[0], 404)

    def test_the_pipeline_is_the_projects_status_json(self):
        """`/api/status` is the project's `echo status --json`, verbatim: Studio adds and reads nothing of its own."""
        repo = self.home / "statusrepo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(repo, "config", k, v)
        install(SOURCE, repo)
        (repo / "README").write_text("x\n", encoding="utf-8")
        git(repo, "add", "README")
        git(repo, "commit", "-q", "--no-verify", "-m", "init")
        root = str(repo)
        request(self.port, "POST", "/api/beat", {"root": root, "name": "repo", "python": sys.executable})
        direct = subprocess.run([sys.executable, "_echo/echo.py", "status", "--json"], cwd=repo,
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(direct.returncode, 0, direct.stderr)
        self.assertEqual(request(self.port, "GET", "/api/status?root=" + quote(root))[1],
                         json.loads(direct.stdout))
        self.assertEqual(request(self.port, "GET", "/api/status?root=nowhere")[0], 404)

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
        adapters = repo / "echo-adapters"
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


@unittest.skipUnless(shutil.which("node"), "node runs the pipeline tab's pure functions")
class PipelineTabTests(unittest.TestCase):
    """pipeline_view.js: `echo status --json` laid out in its three blocks, run by node, like the tests tab's view."""
    VIEW = SOURCE / "bundles/studio/files/scripts/studio_lib/static/pipeline_view.js"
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
            "migrations": [{"id": "task-5.md", "title": "Run the thing.", "bump": "minor"}],
            "items": [{"id": "#8", "title": "Unhung", "state": "in dev", "detail": "chain/unhung, not in staging",
                       "branch": "chain/unhung", "since": "2026-12-02T10:00:00+00:00"}],
            "holds": [],
            "staging_report": {"label": "staging", "items": [
                {"id": "#123", "title": "Release", "state": "blocked", "detail": "the tests fail at dev"}],
                "holds": ["dev red (1 failed)"]},
            "summary": "1 since v1.0.0, 1 not in staging", "hold": "held: dev red (1 failed)",
            "where": "origin/dev @1a2b3c4 · staging origin/main @5d6e7f8 · v1.0.0; next 1.1.0 "
                     "(1 unreleased migration(s))",
            "version_known": True},
        "problems": ["status reporter scripts/x.py: timed out after 10s"],
    }
    EMPTY = {
        "in_work": {"title": "in work", "summary": "no reporter: a bundle binds `echo:status` (echo README: Status)",
                    "reporters": 0, "items": [], "holds": [], "hold": "nothing reported"},
        "not_in_dev": {"dev": "origin/dev", "title": "done, not in dev",
                       "summary": "none, every branch is in origin/dev", "hold": "nothing holds them", "items": []},
        "in_dev": {"title": "in dev, not in a version",
                   "dev": {"branch": "dev", "ref": "origin/dev", "head": None},
                   "staging": {"branch": "main", "ref": "origin/main", "head": None},
                   "same_as_staging": False, "version": None, "next": None, "count": 0, "not_in_staging": 0,
                   "commits": [], "migrations": [], "items": [], "holds": [],
                   "staging_report": {"label": "staging", "items": [], "holds": []},
                   "summary": "none", "hold": "nothing holds it",
                   "where": "dev unknown · staging unknown · version unknown", "version_known": False},
        "problems": [],
    }

    def view(self, expr: str):
        r = subprocess.run(["node", "-e", f"const v = require(process.argv[1]); console.log(JSON.stringify({expr}))",
                            str(self.VIEW)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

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
        # in work: the card's id, progress, one line of what happens now, its link; no branch or date
        self.assertEqual(work["items"][0]["progress"], {"done": 5, "total": 10})
        self.assertEqual((work["items"][0]["id"], work["items"][0]["now"], work["items"][0]["link"]),
                         ("#72", "work: #73 идёт", "https://example.test/72"))
        self.assertEqual((work["items"][0]["branch"], work["items"][0]["date"]), ("", ""))
        # done, not in dev: the branch, its unit and the last commit date
        self.assertEqual((lacked["items"][0]["title"], lacked["items"][0]["unit"], lacked["items"][0]["date"]),
                         ("chain/open", "#72 status-core", "2026-12-08"))
        # in dev: commit (both hung items), migration, unhung card, the staging label, the staging card
        self.assertEqual([i["kind"] for i in dev["items"]], ["commit", "migration", "card", "heading", "card"])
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
                         ("no reporter: a bundle binds `echo:status` (echo README: Status)", "nothing reported"))
        self.assertEqual((lacked["summary"], lacked["hold"]),
                         ("none, every branch is in origin/dev", "nothing holds them"))
        self.assertEqual((dev["summary"], dev["hold"], dev["where"]),
                         ("none", "nothing holds it", "dev unknown · staging unknown · version unknown"))
        self.assertEqual(model["problems"], [])
        html = self.view(f"v.pipelinePage(v.pipelineModel({json.dumps(self.EMPTY)}), "
                         f"{{esc: (x) => String(x)}})")
        for part in ("<h3>in work</h3>", "<h3>done, not in dev</h3>", "<h3>in dev, not in a version</h3>",
                     "no reporter: a bundle binds", "none, every branch is in origin/dev",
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


class FailingReporterViewTests(unittest.TestCase):
    """A reporter that fails is one `!` line in the project's `status --json`, and the Pipeline view draws it."""

    VIEW = SOURCE / "bundles/studio/files/scripts/studio_lib/static/pipeline_view.js"

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name) / "repo"
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(root, "config", k, v)
        install(SOURCE, root)
        (root / "_echo/scripts").mkdir(parents=True, exist_ok=True)
        (root / "_echo/scripts/boom.py").write_text("import sys\nprint('boom', file=sys.stderr)\nsys.exit(1)\n",
                                                    encoding="utf-8", newline="\n")
        (root / "_echo/triggers.txt").write_text("echo:status scripts/boom.py\n", encoding="utf-8", newline="\n")
        (root / "README").write_text("x\n", encoding="utf-8")
        git(root, "add", "README")
        git(root, "commit", "-q", "--no-verify", "-m", "init")
        r = subprocess.run([sys.executable, "_echo/echo.py", "status", "--json"], cwd=root, capture_output=True,
                           text=True, encoding="utf-8")
        if r.returncode != 0:
            raise AssertionError(r.stderr)
        cls.data = json.loads(r.stdout)

    def test_the_status_json_names_the_failing_reporter(self):
        self.assertEqual(self.data["problems"], ["status reporter scripts/boom.py: exit code 1: boom"])

    @unittest.skipUnless(shutil.which("node"), "node runs the pipeline tab's pure functions")
    def test_the_pipeline_view_shows_the_line(self):
        r = subprocess.run(
            ["node", "-e", "const v = require(process.argv[1]); console.log(v.pipelinePage("
             "v.pipelineModel(JSON.parse(process.argv[2])), {esc: (x) => String(x)}))",
             str(self.VIEW), json.dumps(self.data)], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("! status reporter scripts/boom.py: exit code 1: boom", r.stdout)


class PipelineMigrationNoteTests(unittest.TestCase):
    def test_the_pipeline_migration_note(self):
        note = SOURCE / "migrations/unreleased/studio-pipeline-tab.md"
        self.assertEqual(versions.check_migration(note), ("minor", []))
        text = note.read_text(encoding="utf-8")
        self.assertIn("status --json", text)
        self.assertIn("Pipeline", text)
        self.assertIn("bundle upgrade", text)


class PipelineSourceTests(unittest.TestCase):
    def test_the_pipeline_is_a_tab_with_a_load_and_no_polling_loop(self):
        static = SOURCE / "bundles/studio/files/scripts/studio_lib/static"
        studio = (static / "studio.js").read_text(encoding="utf-8")
        self.assertIn('"pipeline", "overview"', studio)  # the first tab
        self.assertIn('url.get("tab") || "pipeline"', studio)  # and the page's first screen
        self.assertIn("/api/status", studio)
        self.assertNotIn("setInterval(loadPipeline", studio)  # refreshed on load and on the button only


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
