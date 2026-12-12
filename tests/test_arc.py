import importlib.util
import os
import subprocess
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent


def load_arc():
    spec = importlib.util.spec_from_file_location("arc_unit", SOURCE / "bundles/arc/files/scripts/arc.py")
    arc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(arc)
    return arc


def done(rc=0, out="", err=""):
    return types.SimpleNamespace(returncode=rc, stdout=out, stderr=err)


class ArcTests(unittest.TestCase):
    """The ARC system: a queue of (commit, tests) in the git common dir; serve's tick runs the oldest on a free
    ARC slot; a run says per test passed or failed. The arc task type: queues, waits, calls its callback."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        git(self.root, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t")):
            git(self.root, "config", k, v)
        (self.root / "a.txt").write_text("a\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "a")
        self.head = subprocess.run(["git", "-C", str(self.root), "rev-parse", "HEAD"], capture_output=True,
                                   text=True).stdout.strip()
        patcher = mock.patch.dict(os.environ, {"ECHO_ROOT": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.arc = load_arc()
        self.echoes, self.answers, self.calls, self.popens = [], [], [], []
        self.arc.run_echo = self.run_echo
        self.arc.tasks = lambda *a: self.calls.append(a) or self.shown
        self.shown = None
        self.arc.start_run = self.popens.append

    def run_echo(self, *args, cwd, env=None):
        self.echoes.append((args, cwd, env))
        return self.answers.pop(0) if self.answers else done()

    def test_requests_queue_in_the_common_dir_numbered(self):
        a = self.arc.request("HEAD", ["t1", "t2", "t1"])
        b = self.arc.request(self.head[:8], ["t3"])
        self.assertEqual((a["id"], b["id"]), (1, 2))
        self.assertEqual(a["tests"], ["t1", "t2"])
        self.assertEqual(a["commit"], self.head)
        self.assertEqual(a["state"], "queued")
        self.assertTrue((self.root / ".git/echo-arc/1.json").exists())
        self.assertEqual([r["id"] for r in self.arc.requests()], [1, 2])
        with self.assertRaisesRegex(self.arc.ArcError, "no such commit"):
            self.arc.request("nope", ["t"])
        with self.assertRaisesRegex(self.arc.ArcError, "needs tests"):
            self.arc.request("HEAD", [])

    def test_tick_runs_the_oldest_on_a_tests_only_slot_and_the_rest_wait(self):
        self.arc.request("HEAD", ["t1"])
        self.arc.request("HEAD", ["t2"])
        slot = self.root / "slots" / "2"
        self.answers = [done(0, f"reserved slot 2 for arc-1: at {self.head}\nwork only in: {slot}\n"),
                        done(1, "", "slots: all slots of the tag ARC are taken (2: arc-1)")]
        self.arc.tick()
        self.assertEqual(self.echoes[0][0], ("slots", "reserve", "arc-1", "--detach", self.head, "--tag", "ARC"))
        one, two = self.arc.requests()
        self.assertEqual((one["state"], one["slot"], one["path"]), ("running", 2, str(slot)))
        self.assertEqual((two["state"], two["waits"]), ("queued", "all slots of the tag ARC are taken (2: arc-1)"))
        self.assertEqual(self.popens, [1])

    def test_a_run_names_the_tests_that_failed_and_frees_its_slot(self):
        req = self.arc.request("HEAD", ["py:t1", "py:t2", "py:t3"])
        req.update(state="running", slot=2, path=str(self.root))
        self.arc.save(req)
        self.answers = [done(1, "failed: py:t2\ntoo-slow: py:t3 (9s > 5s)\nnote: too-slow is over the limit ...\n"
                                "1 passed, 2 failed"), done()]
        self.arc.execute(1)
        (args, cwd, env), release = self.echoes
        self.assertEqual(args, ("tests", "run", "--id", "py:t1", "--id", "py:t2", "--id", "py:t3"))
        self.assertEqual(env["ECHO_SLOT_TAG"], "ARC")
        self.assertEqual(release[0], ("slots", "release", "--slot", "2", "--force"))
        got = self.arc.load(1)
        self.assertEqual((got["state"], got["slot"]), ("done", None))
        self.assertEqual(got["results"], {"py:t1": "passed", "py:t2": "failed", "py:t3": "too-slow"})
        self.assertIn("1 passed, 2 failed (py:t2, py:t3)", self.arc.summary(got))

    def test_a_line_that_is_no_test_s_result_names_no_test(self):
        """tests.py's prose may start like a result: only `RESULT: adapter:id` names a test."""
        req = self.arc.request("HEAD", ["py:t1"])
        req.update(state="running", slot=2, path=str(self.root))
        self.arc.save(req)
        self.answers = [done(1, "too-slow: over the limit of the speed\ntoo-slow: py:t1 (9s > 5s)\n0 passed, 1 failed"),
                        done()]
        self.arc.execute(1)
        self.assertEqual(self.arc.load(1)["results"], {"py:t1": "too-slow"})

    def test_a_run_that_fails_naming_none_is_an_error(self):
        req = self.arc.request("HEAD", ["t1"])
        req.update(state="running", slot=2, path=str(self.root))
        self.arc.save(req)
        self.answers = [done(2, "tests: no such test t1")]
        self.arc.execute(1)
        got = self.arc.load(1)
        self.assertNotIn("results", got)
        self.assertIn("naming none of the tests (exit 2)", got["error"])

    def test_a_lost_run_is_queued_again_then_an_error(self):
        req = self.arc.request("HEAD", ["t1"])
        req.update(state="running", slot=2, path="x", tries=1)
        self.arc.save(req)
        old = time.time() - 120
        self.arc.beat_file(1).write_text("", encoding="utf-8")
        os.utime(self.arc.beat_file(1), (old, old))
        self.answers = [done(), done(1, "", "slots: no slot")]
        self.arc.tick()
        self.assertEqual(self.echoes[0][0], ("slots", "release", "--slot", "2", "--force"))
        got = self.arc.load(1)
        self.assertEqual((got["state"], got["tries"], got["waits"]), ("queued", 2, "no slot"))
        got.update(state="running", slot=2)
        self.arc.save(got)
        self.answers = []
        self.arc.tick()
        got = self.arc.load(1)
        self.assertEqual(got["state"], "done")
        self.assertIn("lost 3 times", got["error"])

    def task(self, **fields):
        return {"id": 5, "fields": {"tests": ["t1", "t2"], "commit": "HEAD", "data": {"x": 1},
                                    "callback": ["scripts/cb.py", "go"], **fields}}

    def test_the_task_queues_its_request_and_waits_until_it_is_done(self):
        got = self.arc.prepare({"task": self.task()})
        self.assertEqual(got, {"wait": "ARC request 1 queued"})
        self.assertEqual(self.calls, [("field", "5", "request", "1")])
        req = self.arc.load(1)
        req.update(state="done", results={"t1": "passed", "t2": "passed"})
        self.arc.save(req)
        got = self.arc.prepare({"task": self.task(request=1)})
        self.assertEqual(got["agent"], "script")
        self.assertEqual(len(self.arc.requests()), 1)
        with self.assertRaisesRegex(self.arc.ArcError, "needs the fields"):
            self.arc.prepare({"task": self.task(callback="scripts/cb.py")})

    def test_a_task_opened_again_after_its_request_s_error_queues_a_new_one(self):
        req = self.arc.request("HEAD", ["t1"])
        req.update(state="done", error="the run stopped")
        self.arc.save(req)
        got = self.arc.prepare({"task": self.task(request=1)})
        self.assertEqual(got, {"wait": "ARC request 2 queued"})
        self.assertIn(("field", "5", "request", "2"), self.calls)

    def test_the_task_calls_its_callback_with_the_task_and_the_results(self):
        (self.root / "_echo/scripts").mkdir(parents=True)
        (self.root / "_echo/scripts/cb.py").write_text(
            "import json, sys\nd = json.load(sys.stdin)\nprint(sys.argv[1], d['task']['fields']['data'], "
            "d['request']['results'])\nsys.exit(d['task']['fields']['data'].get('fail', 0))\n", encoding="utf-8")
        req = self.arc.request("HEAD", ["t1"])
        req.update(state="done", results={"t1": "failed"})
        self.arc.save(req)
        self.shown = self.task(request=1)
        self.arc.finish_task(5)
        section, move = self.calls[1:]
        self.assertEqual(section[:3], ("section", "5", "result"))
        self.assertIn("0 passed, 1 failed (t1)", section[3])
        self.assertIn("go {'x': 1} {'t1': 'failed'}", section[3])
        self.assertEqual(move, ("move", "5", "done"))
        self.shown = self.task(request=1, data={"fail": 3})
        with self.assertRaisesRegex(self.arc.ArcError, "the callback scripts/cb.py failed"):
            self.arc.finish_task(5)
        req.update(error="the run was lost 3 times")
        self.arc.save(req)
        with self.assertRaisesRegex(self.arc.ArcError, "lost 3 times"):
            self.arc.finish_task(5)


if __name__ == "__main__":
    unittest.main()
