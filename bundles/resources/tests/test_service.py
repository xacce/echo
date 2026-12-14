"""resources: the machine-wide service — one collector for every project, runner and slot, its successor, the runner's
own lifecycle, a parent that dies, the machine's settings, and a consumer unit reading through `api.of("resources")`."""
import importlib
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from echo.host import remove_tree
from echo.testkit import TestCase, module

api_ = module("resources.api")
service = module("resources.service")
transport = module("resources.transport")
runner_services = module("runner.services")

CONSUMER = {"name": "consumer", "description": "A fixture unit: reads the machine's snapshot through resources' api.",
            "api": 1, "requires": {"resources": ">=1"}, "exports": {"modules": ["consumer"]}}
CONSUMER_PY = """from echo_ext.resources.api import snapshot


def read(api):
    return snapshot(api)
"""


def unit_dir(root: Path, doc: dict, files: dict) -> Path:
    d = root / doc["name"]
    for rel, text in {"unit.json": json.dumps(doc), **files}.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_text(text, encoding="utf-8")
    return d


class ServiceTests(TestCase):
    """The machine's collector across projects: a reader never waits for the history write."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"], local={"requires": {"resources": ">=1"}})
        self.api = self.p.api("resources")
        (self.p.home / "settings.json").write_text(json.dumps({"resources": {"poll_seconds": 0.1}}), encoding="utf-8")

    def service(self, project):
        """A `resources serve` of `project` on this test's machine, started as a runner starts it."""
        api = project.api("resources")
        log = (self.p.tmp / f"collector-{project.tmp.name}.log").open("w", encoding="utf-8")
        self.addCleanup(log.close)
        proc = subprocess.Popen(api.command("resources", "serve"), cwd=project.root,
                                env={**api.env(), "ECHO_HOME": str(self.p.home)},
                                stdout=log, stderr=subprocess.STDOUT)
        self.addCleanup(self.stop, proc)
        return proc

    def stop(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=20)

    def read(self):
        return api_.snapshot(self.api)

    def current(self):
        try:
            return self.read()
        except self.api.EchoError:
            return None

    def until(self, condition, what, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def history(self):
        path = self.api.store("history").path / service.Sink.FILE
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    def test_a_reader_answers_while_a_history_write_is_stuck(self):
        self.service(self.p)
        self.until(lambda: self.current() is not None, "the collector to answer")
        with self.api.store("history").lock():  # the writer cannot get a batch in
            written = self.history()
            first = self.read()["seq"]
            self.until(lambda: self.read()["seq"] >= first + 2, "samples while the history store is locked")
            began = time.monotonic()
            sample = self.read()
            took = time.monotonic() - began
            self.assertEqual(self.history(), written, "the history must be stuck")
        self.assertLess(took, 0.5)
        self.assertGreaterEqual(sample["seq"], first + 2)
        self.until(lambda: self.history() > written, "the stuck batch to be written after the lock is free")


class SharedServicesTests(TestCase):
    """Two projects on one machine, each through its own runner's `Services` on the same `ECHO_HOME`: one collector
    serves both, the standby runner's collector takes over when the first runner stops, and the last stop leaves no
    collector — then a runner starting again brings one back."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"], local={"requires": {"resources": ">=1"}})
        self.peer = self.project(units=["resources"])
        (self.p.home / "settings.json").write_text(json.dumps({"resources": {"poll_seconds": 0.1}}), encoding="utf-8")
        self.api = self.p.api("resources")
        self.events = []

    def event(self, kind, **fields):
        self.events.append((kind, fields.get("name")))

    def services(self, project):
        """The project's runner services on this machine: its own set and root, the one `ECHO_HOME`."""
        from echo.api import Api
        from echo.runtime import Runtime
        runtime = Runtime(project.root, project.set_path, self.p.home)
        self.addCleanup(runtime.close)
        logs = self.p.tmp / f"logs-{project.tmp.name}"
        logs.mkdir(exist_ok=True)
        services = runner_services.Services(Api(runtime, "runner"), logs, self.event)
        self.addCleanup(services.stop)
        return services

    @staticmethod
    def collector_pid(services):
        return services.items["resources:collector"].proc.pid

    def read(self):
        return api_.snapshot(self.api)

    def current(self):
        try:
            return self.read()
        except self.api.EchoError:
            return None

    def pid(self):
        return (self.current() or {}).get("collector", {}).get("pid")

    def until(self, condition, what, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def assert_held(self):
        """The machine's lock has exactly one holder: its collector."""
        with self.assertRaises(self.api.Busy):
            with self.api.store("runtime").lock(key="collector", wait=0):
                self.fail("the machine's collector must hold the lock")

    def test_two_runners_of_two_projects_share_one_collector_one_successor_then_nothing_and_again(self):
        first, second = self.services(self.p), self.services(self.peer)
        first.check()
        second.check()
        leader_pids = {self.collector_pid(first), self.collector_pid(second)}
        self.until(lambda: self.current() is not None, "the collector to answer")
        leader = self.pid()
        self.assertIn(leader, leader_pids)
        self.assert_held()  # exactly one collector, whichever runner started it
        # Both projects read that one collector, and it keeps sampling.
        sequence = self.read()["seq"]
        self.until(lambda: self.read()["seq"] > sequence, "a second sample")
        self.assertEqual({self.pid() for _ in range(10)}, {leader})
        peer_view = self.peer.run("resources", "snapshot", "--json", env={"ECHO_HOME": str(self.p.home)})
        self.assertEqual(json.loads(peer_view.stdout)["collector"]["pid"], leader, peer_view.stderr)
        # The owner's runner stops: its collector ends cleanly and the standby runner's takes over.
        owner, standby = (first, second) if leader == self.collector_pid(first) else (second, first)
        survivor = self.collector_pid(standby)
        self.assertIsNone(standby.items["resources:collector"].proc.poll(), "the standby lives to take over")
        owner.stop()
        self.until(lambda: self.pid() == survivor, "the standby runner's collector to take over")
        self.assert_held()
        # The last runner stops: the machine has no collector and its lock is free.
        standby.stop()
        self.until(lambda: self.current() is None, "the machine to have no collector")
        with self.api.store("runtime").lock(key="collector", wait=0):
            pass
        with self.assertRaisesRegex(self.api.EchoError, "collector is not running"):
            self.read()
        # A runner starting again brings a collector back.
        again = self.services(self.peer)
        again.check()
        again_pid = self.collector_pid(again)
        self.until(lambda: self.pid() == again_pid, "a collector to serve again")
        self.assert_held()


class ParentTests(TestCase):
    """The collector lives as long as the runner that started it: the runner here is a process that starts it and
    waits, and is killed without touching its collector."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"], local={"requires": {"resources": ">=1"}})
        self.api = self.p.api("resources")
        (self.p.home / "settings.json").write_text(json.dumps({"resources": {"poll_seconds": 0.1}}), encoding="utf-8")

    def current(self):
        try:
            return api_.snapshot(self.api)
        except self.api.EchoError:
            return None

    def read(self):
        return api_.snapshot(self.api)

    def until(self, condition, what, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def test_the_collector_ends_cleanly_with_the_runner_that_started_it(self):
        runner = self.p.write("runner.py", """
import subprocess, sys, time
child = subprocess.Popen(sys.argv[1:], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(child.pid, flush=True)
time.sleep(600)
""")
        parent = subprocess.Popen([sys.executable, str(runner), *self.api.command("resources", "serve")],
                                  cwd=self.p.root, env=self.p.env(), stdout=subprocess.PIPE, text=True)
        self.addCleanup(self.clean, parent)
        collector_pid = int(parent.stdout.readline())
        self.until(lambda: self.current() is not None, "the collector to answer")
        sample = self.read()
        self.assertEqual(sample["collector"]["pid"], collector_pid)
        parent.kill()  # the runner dies; its collector is not touched
        parent.wait(timeout=20)
        self.until(self.cleaned, "the collector to notice its runner is gone and stop")
        with self.assertRaisesRegex(self.api.EchoError, "collector is not running"):
            self.read()
        lines = (self.api.store("history").path / service.Sink.FILE).read_text(encoding="utf-8").splitlines()
        records = [json.loads(line) for line in lines]
        epoch = sample["collector"]["epoch"]
        self.assertIn("end", [record.get("event") for record in records if record.get("epoch") == epoch])

    def cleaned(self):
        """The collector released the machine's lock and removed its endpoint."""
        try:
            with self.api.store("runtime").lock(key="collector", wait=0):
                return not (self.api.store("runtime").path / transport.ENDPOINT).exists()
        except self.api.Busy:
            return False

    def clean(self, parent):
        """Whatever the test did, the runner and the collector it started are gone before the temp folders go."""
        if parent.poll() is None:
            parent.kill()
            parent.wait(timeout=20)
        end = time.monotonic() + 15
        while time.monotonic() < end and not self.cleaned():
            time.sleep(0.05)


class RunnerTests(TestCase):
    """The runner's own lifecycle: `runner:services` gives it the collector, and it stops it when it stops."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"], local={"requires": {"resources": ">=1"}})
        self.api = self.p.api("resources")
        self.runner = self.p.api("runner")
        self.events = []
        self.logs = self.p.tmp / "logs"
        self.logs.mkdir()

    def event(self, kind, **fields):
        self.events.append((kind, fields.get("name")))

    def mine(self):
        """What the runner did with this unit's service, out of every service it runs (its broker is one)."""
        return [event for event in self.events if event[1] == "resources:collector"]

    def until(self, condition, what, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def test_the_runner_starts_the_collector_once_and_stops_it_with_itself(self):
        declared = runner_services.declared(self.runner)
        self.assertIn("resources:collector", declared)
        entry = declared["resources:collector"]
        self.assertEqual(entry.cmd[-2:], ["resources", "serve"])
        self.assertEqual(entry.stop, "stdin")  # the runner asks it to stop through its stdin
        services = runner_services.Services(self.runner, self.logs, self.event)
        self.addCleanup(services.stop)
        services.check()
        self.assertEqual(self.mine(), [("service-started", "resources:collector")])
        self.until(self.reads, "the collector to answer")
        pid = services.items["resources:collector"].proc.pid
        self.assertEqual(api_.snapshot(self.api)["collector"]["pid"], pid)
        services.check()  # a service that runs is not started a second time
        self.assertEqual(self.mine(), [("service-started", "resources:collector")])
        sample = api_.snapshot(self.api)
        self.assertEqual(sample["collector"]["pid"], pid)
        services.stop()  # asked to stop through its stdin: it ends cleanly within the grace
        self.assertEqual(self.mine(), [("service-started", "resources:collector"),
                                       ("service-stopped", "resources:collector")])
        epoch = sample["collector"]["epoch"]
        records = [json.loads(line) for line in
                   (self.api.store("history").path / service.Sink.FILE).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([record.get("event") for record in records if record.get("epoch") == epoch
                          and "event" in record], ["start", "end"], "a clean stop closes the collector's epoch")
        self.assertFalse((self.api.store("runtime").path / transport.ENDPOINT).exists(),
                         "a clean stop removes the endpoint")
        # After the runner's normal stop a reader is told the collector is not running, never a dead port.
        with self.assertRaisesRegex(self.api.EchoError, "collector is not running"):
            api_.snapshot(self.api)
        with self.api.store("runtime").lock(key="collector", wait=0):  # the next runner may take the machine
            pass

    def reads(self):
        try:
            return api_.snapshot(self.api)["seq"] >= 1
        except self.api.EchoError:
            return False


class ConsumerTests(TestCase):
    """The exported contract from another unit's side: `snapshot(api)` reaches resources' own stores itself."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        tmp = Path(tempfile.mkdtemp(prefix="echo-consumer-"))
        self.addCleanup(remove_tree, tmp)
        extra = unit_dir(tmp, CONSUMER, {"src/consumer.py": CONSUMER_PY})
        self.p = self.project(units=["resources"], local={"requires": {"resources": ">=1"}}, extra=[extra])

    def stop(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=20)

    def test_another_unit_reads_the_snapshot_through_its_own_api(self):
        api = self.p.api("consumer")
        consumer = importlib.import_module("echo_ext.consumer.consumer")
        resources = self.p.api("resources")
        log = (self.p.tmp / "collector.log").open("w", encoding="utf-8")
        self.addCleanup(log.close)
        proc = subprocess.Popen(resources.command("resources", "serve"), cwd=self.p.root,
                                env={**resources.env(), "ECHO_HOME": str(self.p.home)},
                                stdout=log, stderr=subprocess.STDOUT)
        self.addCleanup(self.stop, proc)
        document = None
        for _ in range(300):
            try:
                document = consumer.read(api)
                break
            except api.EchoError:
                time.sleep(0.05)
        self.assertIsNotNone(document, "the collector never answered a consumer unit's api")
        self.assertEqual(document["collector"]["pid"], proc.pid)
        self.assertEqual(document["snapshot"], api_.SNAPSHOT)

    def test_a_unit_that_does_not_require_resources_is_refused_by_name(self):
        runner = self.p.api("runner")
        with self.assertRaisesRegex(runner.EchoError, "runner does not require resources"):
            api_.snapshot(runner)


class SettingsTests(TestCase):
    """The collector's settings are the machine's: a project's local configure cannot change how the machine is
    sampled, `ECHO_HOME/settings.json` can, the collector says what it ignored, and a broken local configure neither
    applies nor stops it."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"],
                              local={"requires": {"resources": ">=1"},
                                     "configure": {"resources": {"poll_seconds": 60}}})
        self.api = self.p.api("resources")
        self.log = self.p.tmp / "collector.log"

    def stop(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=20)

    def machine(self, **settings):
        (self.p.home / "settings.json").write_text(json.dumps({"resources": settings}), encoding="utf-8")

    def start(self):
        """The collector as a runner starts it, its output in self.log; waits until it answers."""
        with self.log.open("w", encoding="utf-8") as out:
            proc = subprocess.Popen(self.api.command("resources", "serve"), cwd=self.p.root,
                                    env={**self.api.env(), "ECHO_HOME": str(self.p.home)},
                                    stdout=out, stderr=subprocess.STDOUT)
        self.addCleanup(self.stop, proc)
        end = time.monotonic() + 20

        def read():
            try:
                return api_.snapshot(self.api)
            except self.api.EchoError:
                return None

        while time.monotonic() < end and read() is None:
            time.sleep(0.05)
        self.assertIsNotNone(read(), f"the collector never answered; its output: {self.log.read_text(encoding='utf-8')}")
        return read

    def test_local_configure_alone_is_ignored_and_said_so(self):
        self.assertEqual(service.Collector(self.api).settings, service.default_settings(self.api))
        read = self.start()
        self.assertIn("ignores the local configure of poll_seconds", self.log.read_text(encoding="utf-8"))
        self.assertEqual(set(read()["collector"]), {"pid", "birth", "epoch", "unit_api"})

    def test_the_machine_s_settings_win_over_local_and_the_service_says_so(self):
        self.machine(poll_seconds=0.05)
        read = self.start()
        first = read()
        end = time.monotonic() + 10
        while time.monotonic() < end and read()["seq"] < first["seq"] + 3:
            time.sleep(0.05)
        self.assertGreaterEqual(read()["seq"], first["seq"] + 3,
                                "the collector polls at the machine's 0.05 s, not the project's 60 s")
        self.assertIn("ignores the local configure of poll_seconds", self.log.read_text(encoding="utf-8"))

    def test_a_broken_local_configure_neither_applies_nor_stops_the_service(self):
        self.p.local({"requires": {"resources": ">=1"}, "configure": {"resources": {"poll_seconds": "fast"}}})
        api = self.p.api("resources")
        self.machine(poll_seconds=0.05)
        self.api = api
        self.assertEqual(service.Collector(api).settings["poll_seconds"], 0.05)
        read = self.start()
        first = read()
        end = time.monotonic() + 10
        while time.monotonic() < end and read()["seq"] < first["seq"] + 3:
            time.sleep(0.05)
        self.assertGreaterEqual(read()["seq"], first["seq"] + 3, "the machine's 0.05 s, not the broken local 60")
        self.assertIn("ignores the local configure of poll_seconds", self.log.read_text(encoding="utf-8"))

    def test_a_local_unit_with_a_bom_is_read_the_way_the_runtime_reads_it(self):
        local = {"name": "local", "description": "the test project.", "api": 1, "requires": {"resources": ">=1"},
                 "configure": {"resources": {"poll_seconds": 60}}}
        self.p.write("_echo/local/unit.json", "\ufeff" + json.dumps(local))
        self.start()
        self.assertIn("ignores the local configure of poll_seconds", self.log.read_text(encoding="utf-8"))

    def test_a_bad_machine_setting_stops_the_collector_with_one_line(self):
        self.machine(poll_seconds="fast")
        result = subprocess.run(self.api.command("resources", "serve"), cwd=self.p.root,
                                env={**self.api.env(), "ECHO_HOME": str(self.p.home)}, capture_output=True,
                                text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("resources: bad poll_seconds", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
