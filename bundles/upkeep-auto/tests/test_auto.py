"""upkeep-auto: the runner service calls `upkeep run` at an interval, at most so many times a day, keeps when it
started a call across stops, and only logs the answer. Upkeep is the real one, on a real project; no agent runs."""
import importlib.util
import json
import queue
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from contextlib import redirect_stdout
from datetime import timedelta

from echo import testkit
from echo.testkit import TestCase, module

SCRIPT = "_echo/local/script-validators/words.py"
PASSPORT = {"extensions": [".txt"], "description": "Check words", "kinds": ["word"], "grades": ["A"]}


class Stop(BaseException):
    """The test ends the service's endless loop here."""


def fresh():
    """The service's module as a new process of it has it."""
    built = module("upkeep-auto.auto")
    spec = importlib.util.spec_from_file_location(built.__name__, built.__file__)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Auto(TestCase):
    tags = ("cpu-low", "disk-mid")

    def setup_project(self, validators=("words",), **settings):
        self.p = p = self.project(units=["upkeep-auto", "script-gates"], local={
            "requires": {name: ">=1" for name in ("upkeep-auto", "upkeep", "script-gates", "pr", "slots", "tasks")},
            "commands": testkit.STAND_COMMANDS,
            "configure": {"upkeep-auto": settings, "upkeep": {"validators": list(validators), "lines": 2},
                          "slots": {"count": 2, "tags": {"Work": [1], "Upkeep": [2]}},
                          "pr": {"dev": "develop", "gh_user": "owner"}}},
            files={"a.txt": "one\ntwo\n", SCRIPT: "# clean\n", SCRIPT[:-2] + "json": json.dumps(PASSPORT)})
        cmd = testkit.stand_in(p, "agent", "raise AssertionError('unexpected model call')")
        testkit.stand_registry(p, dict.fromkeys(["medium", "review", "high", "text"], cmd),
                               ["upkeep-tasks", "matt-flow"], in_process=True)
        p.git("add", "-A")
        p.git("commit", "-qm", "stand")
        p.git("switch", "-qc", "develop")

    def service(self):
        api = self.p.api("upkeep-auto")
        return fresh(), api

    def round(self, auto, api):
        """One round in this process: the seconds it asks to wait and what the service's log got."""
        with tempfile.TemporaryFile("w+", encoding="utf-8") as log, redirect_stdout(log):
            wait = auto.round_(api)
            log.seek(0)
            return wait, log.read()

    def scans(self):
        r = self.p.run("tasks", "list", "--json")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return [t for t in json.loads(r.stdout) if t["type"] == "upkeep-scan"]

    def later(self, auto, seconds):
        """The module's clock moved SECONDS ahead."""
        real = auto.now
        auto.now = lambda: real() + timedelta(seconds=seconds)

    def test_contributed_off_by_default_and_off_it_calls_nothing(self):
        self.setup_project()
        r = self.p.run("explain", "runner:services")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("upkeep-auto:serve", r.stdout)
        auto, api = self.service()

        def sleep(seconds):
            raise Stop()
        auto.time.sleep, real = sleep, auto.time.sleep
        self.addCleanup(setattr, auto.time, "sleep", real)
        with tempfile.TemporaryFile("w+", encoding="utf-8") as log, redirect_stdout(log):
            with self.assertRaises(Stop):
                auto.serve(api)
            log.seek(0)
            self.assertIn("off", log.read())
        self.assertEqual([], self.scans())
        self.assertEqual([], auto.started(api))

    def test_calls_once_an_interval_and_a_restart_or_an_unfinished_scan_makes_nothing_twice(self):
        self.setup_project(enabled=True, interval=1000)
        auto, api = self.service()
        wait, log = self.round(auto, api)
        self.assertEqual(0.0, wait)
        self.assertIn('"picks"', log)  # upkeep's own answer
        first, = self.scans()
        wait, log = self.round(auto, api)
        self.assertTrue(990 < wait <= 1000, wait)
        self.assertEqual("", log)
        auto, api = self.service()  # the runner restarted
        self.assertGreater(self.round(auto, api)[0], 990)
        self.later(auto, 1001)  # the first scan is still open: upkeep is called all the same, and skips it
        wait, log = self.round(auto, api)
        self.assertEqual(0.0, wait)
        self.assertIn("Nothing to check", log)
        self.assertEqual([first["id"]], [t["id"] for t in self.scans()])
        self.assertEqual(2, len(auto.started(api)))

    def test_at_most_per_day_calls_in_24_hours_and_zero_lifts_the_limit(self):
        self.setup_project(enabled=True, interval=1, per_day=1)
        auto, api = self.service()
        self.round(auto, api)
        self.later(auto, 3600)
        wait, log = self.round(auto, api)
        self.assertTrue(82000 < wait < 82900, wait)
        self.assertEqual("", log)
        api.settings["per_day"] = 0
        self.assertEqual(0.0, self.round(auto, api)[0])
        api.settings["per_day"] = 1
        self.later(auto, 86400)
        self.assertEqual(0.0, self.round(auto, api)[0])

    def test_a_failed_call_is_logged_and_tried_again_at_the_next_interval(self):
        self.setup_project(validators=["absent"], enabled=True, interval=100)
        auto, api = self.service()
        wait, log = self.round(auto, api)
        self.assertEqual(0.0, wait)
        self.assertIn("absent", log)
        self.assertIn("failed (exit 1)", log)
        self.assertGreater(self.round(auto, api)[0], 90)
        self.later(auto, 101)
        self.assertIn("failed (exit 1)", self.round(auto, api)[1])

    def test_a_call_that_hangs_is_stopped_and_logged(self):
        self.setup_project(enabled=True, interval=100)
        auto, api = self.service()
        api.command = lambda *a, **kw: [sys.executable, "-c", "import time; time.sleep(600)"]
        auto.TIMEOUT = 0.5
        wait, log = self.round(auto, api)
        self.assertEqual(0.0, wait)
        self.assertIn("stopped", log)
        self.assertEqual(1, len(auto.started(api)))

    def test_an_unreadable_state_calls_nothing_and_the_service_goes_on(self):
        self.setup_project(enabled=True, interval=100)
        auto, api = self.service()
        api.store("runs").write(auto.FILE, "not json")
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            raise Stop()
        auto.time.sleep, real = sleep, auto.time.sleep
        self.addCleanup(setattr, auto.time, "sleep", real)
        with tempfile.TemporaryFile("w+", encoding="utf-8") as log, redirect_stdout(log):
            with self.assertRaises(Stop):
                auto.serve(api)
            log.seek(0)
            self.assertIn("runs.json", log.read())
        self.assertEqual([100], waits)
        self.assertEqual([], self.scans())

    def test_a_runner_stopped_in_the_middle_of_a_call_makes_nothing_twice(self):
        self.setup_project(enabled=True, interval=1000)
        auto, api = self.service()
        left = []

        class Stopped(subprocess.Popen):
            def wait(self, timeout=None):
                left.append(self)
                raise Stop()  # the service is gone; the call it started goes on
        auto.subprocess = types.SimpleNamespace(Popen=Stopped, DEVNULL=subprocess.DEVNULL, STDOUT=subprocess.STDOUT,
                                                TimeoutExpired=subprocess.TimeoutExpired)
        with tempfile.TemporaryFile("w+", encoding="utf-8") as log, redirect_stdout(log):
            with self.assertRaises(Stop):
                auto.round_(api)
            auto, api = self.service()  # the runner is back while that call still runs
            self.assertGreater(auto.round_(api), 990)
            self.assertEqual(0, subprocess.Popen.wait(left[0], 120))
        first, = self.scans()
        self.later(auto, 1001)
        self.assertIn("Nothing to check", self.round(auto, api)[1])
        self.assertEqual([first["id"]], [t["id"] for t in self.scans()])

    def test_failing_calls_hold_up_neither_the_runner_nor_its_tasks(self):
        self.setup_project(validators=["absent"], enabled=True, interval=1)
        pick = {"entries": [{"path": "a.txt", "ranges": None}], "validators": ["words"]}
        r = self.p.run("upkeep-tasks", "start", "-", input=json.dumps(pick))
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        run = subprocess.run([sys.executable, "_echo/client/echo.py", "runner", "start", "--once"], cwd=self.p.root,
                             env=self.p.env(), capture_output=True, text=True, encoding="utf-8", timeout=240)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        self.assertEqual(["done"], [t["status"] for t in self.scans()])
        log = self.p.run("runner", "log")
        self.assertIn("upkeep-auto:serve", log.stdout)

    def test_the_service_process_calls_upkeep_and_a_second_one_ends(self):
        self.setup_project(enabled=True)
        argv = [sys.executable, "_echo/client/echo.py", "upkeep-auto", "serve"]
        first = subprocess.Popen(argv, cwd=self.p.root, env=self.p.env(), stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        lines = queue.Queue()
        reader = threading.Thread(target=lambda: [lines.put(line) for line in first.stdout], daemon=True)
        reader.start()

        def stop():
            stop_tree(first)
            reader.join(10)
            first.stdout.close()
        self.addCleanup(stop)
        seen = ""
        while '"picks"' not in seen:
            seen += lines.get(timeout=120)
        second = self.p.run("upkeep-auto", "serve")
        self.assertEqual(1, second.returncode, second.stdout + second.stderr)
        self.assertIn("another one", second.stdout)
        self.assertEqual(1, len(self.scans()))


def stop_tree(proc):
    """The client and the command under it, gone: the client alone would leave its child."""
    module("agents.client").stop(proc)


if __name__ == "__main__":
    unittest.main()
