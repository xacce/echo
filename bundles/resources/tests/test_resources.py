"""resources: the machine's collector — one per machine, elected by the machine store's lock and gone with its
runner; the snapshot's contract (a value with its unit, interval, source and quality, a gap null and never a zero);
the CPU counters; the history writer off the reader's path.

Everything is observed from outside: the document a reader gets, the message it gets when the machine has no
collector or the answer is not one, the processes a runner starts and stops, and the machine's lock."""
import json
import os
import socket
import subprocess
import threading
import time

from echo.testkit import TestCase, module

api_ = module("resources.api")
cpu = module("resources.cpu")
service = module("resources.service")
transport = module("resources.transport")
runner_services = module("runner.services")

ACTIVE = {"poll_seconds": 0.05, "idle_seconds": 60, "idle_after": 60, "history_samples": 4, "history_bytes": 1 << 20}


def stranger(answer) -> int:
    """A port of a process that is not the collector: it answers one request with `answer`."""
    listening = socket.socket()
    listening.bind(("127.0.0.1", 0))
    listening.listen(1)
    port = listening.getsockname()[1]

    def answer_once():
        with listening, listening.accept()[0] as conn, conn.makefile("rwb") as stream:
            stream.readline()
            stream.write(json.dumps(answer).encode() + b"\n")
            stream.flush()

    threading.Thread(target=answer_once, daemon=True).start()
    return port


def unattended() -> socket.socket:
    """A port nobody listens on: a socket bound but never listening. The caller closes it."""
    idle = socket.socket()
    idle.bind(("127.0.0.1", 0))
    return idle


class CpuTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def test_a_counter_reads_totals_and_a_rate_over_the_interval(self):
        unit = cpu.CPU()
        first = unit.sample()["values"]
        self.assertEqual(first["cpu.used"]["quality"], "pending")
        self.assertIsNone(first["cpu.used"]["value"])
        self.assertIn("baseline", first["cpu.used"]["reason"])
        if first["cpu.seconds"]["quality"] != "ok":
            self.skipTest(f"no machine-wide CPU counters here: {first['cpu.seconds']['reason']}")
        began = time.perf_counter()
        while time.perf_counter() - began < 0.05:
            pass  # this process's own time, so the monitor's cost is measurable
        values = unit.sample()["values"]
        self.assertEqual((values["cpu.used"]["unit"], values["cpu.used"]["quality"]), ("fraction", "ok"))
        self.assertGreater(values["cpu.used"]["interval"], 0)
        self.assertTrue(0 <= values["cpu.used"]["value"] <= 1, values["cpu.used"])
        self.assertIsNone(values["cpu.seconds"]["interval"])  # a counter: since boot, not a rate
        self.assertGreater(values["monitor.seconds"]["value"], first["monitor.seconds"]["value"])
        self.assertGreater(values["monitor.used"]["value"], 0, values["monitor.used"])

    def test_a_counter_that_does_not_move_is_pending_never_a_zero(self):
        readings = iter([{"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 2.0, "busy": 0.5, "total": 2.5, "own": 2.0}])
        ticks = iter([0.0, 1.0, 2.0])
        unit = cpu.CPU(read=lambda: next(readings), clock=lambda: next(ticks))
        unit.sample()
        still = unit.sample()["values"]
        self.assertEqual((still["cpu.used"]["value"], still["cpu.used"]["quality"]), (None, "pending"))
        self.assertIn("did not move", still["cpu.used"]["reason"])
        self.assertEqual(still["cpu.seconds"]["value"], 1.0)  # a total since boot is still a measurement
        backwards = unit.sample()["values"]
        self.assertEqual((backwards["cpu.used"]["value"], backwards["cpu.used"]["quality"]), (None, "pending"))
        self.assertIn("went backwards", backwards["cpu.used"]["reason"])  # a reset counter is no negative load

    def test_a_source_that_cannot_be_read_is_a_reason_not_a_zero(self):
        def broken():
            raise OSError(5, "access denied")

        got = cpu.CPU(read=broken).sample()
        self.assertEqual(sorted(got["values"]), ["cpu.seconds", "cpu.used", "monitor.seconds", "monitor.used"])
        for name, record in got["values"].items():
            self.assertIsNone(record["value"], name)
            self.assertEqual(record["quality"], "missing", name)
            self.assertIn("OSError", record["reason"], name)
        self.assertIn("OSError", got["problems"][0])
        self.assertEqual(got["resources"]["cpu"]["logical"], os.cpu_count() or 1)  # the machine is still described

    def test_a_counter_without_a_source_keeps_the_others(self):
        def no_own():
            return {"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": None}

        got = cpu.CPU(read=no_own).sample()
        self.assertEqual(got["values"]["cpu.seconds"]["quality"], "ok")
        self.assertEqual(got["values"]["monitor.seconds"]["quality"], "missing")
        self.assertIsNone(got["values"]["monitor.seconds"]["value"])
        self.assertIn("this process", got["values"]["monitor.seconds"]["reason"])
        self.assertEqual(len(got["problems"]), 1)


class ReaderTests(TestCase):
    """What a reader gets when the machine has no collector, or when the answer on its port is not one."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"])
        self.api = self.p.api("resources")

    def endpoint(self, **fields) -> None:
        """The rendezvous written by hand: what the collector would write, or something else entirely."""
        self.api.store("runtime").write(transport.ENDPOINT, json.dumps(
            {"version": transport.VERSION, "pid": os.getpid(), "port": 0, "token": "secret", **fields}))

    def assert_unavailable(self, pattern: str) -> None:
        with self.assertRaisesRegex(self.api.EchoError, pattern):
            api_.snapshot(self.api)

    def test_no_collector_says_why_in_one_line(self):
        result = self.p.run("resources", "snapshot")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("resources: the collector is not running", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assert_unavailable("collector is not running")

    def test_an_endpoint_that_is_not_one_is_unreadable(self):
        path = self.api.store("runtime").path / transport.ENDPOINT
        for text in ("not an endpoint", "[1, 2]", '{"version": 1, "port": 1}'):
            path.write_text(text, encoding="utf-8")
            with self.subTest(endpoint=text), self.assertRaisesRegex(self.api.EchoError, "endpoint is unreadable"):
                api_.snapshot(self.api)

    def test_a_collector_of_another_echo_is_refused_with_its_protocol(self):
        self.endpoint(version=9)
        self.assert_unavailable(f"speaks protocol 9, this echo {transport.VERSION}")

    def test_a_collector_that_stopped_does_not_answer(self):
        nobody = unattended()
        self.addCleanup(nobody.close)
        self.endpoint(port=nobody.getsockname()[1])
        self.assert_unavailable("collector did not answer")

    def test_a_stranger_on_the_port_is_not_the_collector(self):
        self.endpoint(port=stranger({"token": "someone-else", "snapshot": {"seq": 1}}))
        self.assert_unavailable("another process answers")

    def test_a_stranger_whose_answer_is_not_a_document_is_not_trusted(self):
        self.endpoint(port=stranger(["not", "an", "answer"]))
        self.assert_unavailable("another process answers")

    def test_a_collector_without_a_sample_says_so(self):
        self.endpoint(port=stranger({"token": "secret", "snapshot": None}))
        self.assert_unavailable("no sample yet")


class CollectorTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"])
        self.api = self.p.api("resources")

    def collector(self, sink, clock=time.monotonic, **settings):
        collector = service.Collector(self.api, settings={**ACTIVE, **settings}, sink=sink, clock=clock)
        self.addCleanup(collector.stop)
        return collector

    def until(self, condition, what, seconds=10):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.02)
        self.fail(f"timed out waiting for {what}")

    def test_a_reader_never_waits_for_the_history_writer(self):
        started, release, written = threading.Event(), threading.Event(), []

        def sink(batch):
            started.set()
            release.wait(10)
            written.extend(batch)

        collector = self.collector(sink)
        collector.start()
        self.assertTrue(started.wait(5), "the writer never took a batch")
        began = time.monotonic()
        for _ in range(50):
            self.assertGreaterEqual(collector.snapshot()["seq"], 1)
        took = time.monotonic() - began
        self.assertFalse(release.is_set())  # the writer is still stuck in the sink
        self.assertLess(took, 0.5)
        release.set()
        self.until(lambda: written, "the stuck batch to be written")

    def test_a_full_buffer_marks_the_samples_it_lost(self):
        started, release, written = threading.Event(), threading.Event(), []

        def sink(batch):
            started.set()
            release.wait(10)
            written.extend(batch)

        collector = self.collector(sink, poll_seconds=60, history_samples=4)
        collector.start()
        self.assertTrue(started.wait(5), "the writer never took a batch")
        for _ in range(10):
            collector.poll()
        sample = collector.snapshot()
        self.assertEqual(sample["stats"]["buffered"], 4)
        self.assertEqual(sample["stats"]["lost"], 6)  # ten samples into a buffer of four
        release.set()
        collector.stop()
        self.assertEqual(len(written) + sample["stats"]["lost"], 11)  # accounted for, never dropped in silence

    def test_a_failed_write_is_counted_lost_and_the_collector_serves_on(self):
        def sink(batch):
            raise OSError(28, "no space left")

        collector = self.collector(sink, poll_seconds=60, history_samples=600)  # only a failed write loses here
        collector.start()
        self.until(lambda: collector.poll()["stats"]["lost"] >= 1, "the failed writes to be counted")
        sample = collector.snapshot()
        self.assertEqual(sample["stats"]["written"], 0)
        self.assertGreaterEqual(sample["stats"]["lost"], 1)
        self.assertIn("cpu.seconds", sample["values"])  # the reader still gets its sample

    def test_a_clean_stop_writes_what_is_buffered(self):
        written = []
        collector = self.collector(written.extend, poll_seconds=60)  # no threads: the buffer waits for the stop
        collector.poll()
        collector.poll()
        collector.stop()
        self.assertEqual([row["seq"] for row in written], [1, 2])

    def test_the_history_keeps_one_previous_file(self):
        sink = service.Sink(self.api.store("history"), 1024)
        sink.write([{"seq": 1}] * 200)  # a batch past the limit
        sink.write([{"seq": 2}])
        history = self.api.store("history").path
        self.assertEqual(len((history / "samples.1.jsonl").read_text(encoding="utf-8").splitlines()), 200)
        self.assertEqual((history / "samples.jsonl").read_text(encoding="utf-8").strip(),
                         json.dumps({"seq": 2}, separators=(",", ":")))

    def test_polling_falls_back_when_nobody_reads(self):
        now = [0.0]
        collector = self.collector(lambda batch: None, clock=lambda: now[0], poll_seconds=1, idle_seconds=10,
                                   idle_after=5)
        self.assertEqual(collector.delay(), 1)  # a fresh collector polls for a reader
        now[0] = 4.0
        self.assertEqual(collector.delay(), 1)
        now[0] = 6.0
        self.assertEqual(collector.delay(), 10)  # nobody has read for 5 s: idle
        collector.snapshot()  # a reader is back
        self.assertEqual(collector.delay(), 1)
        now[0] = 11.0
        self.assertEqual(collector.delay(), 1)
        now[0] = 11.1
        self.assertEqual(collector.delay(), 10)


class ServiceTests(TestCase):
    """The machine's collector across projects: one serves, the next takes over, and a reader never waits for it."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"],
                              local={"requires": {"resources": ">=1"},
                                     "configure": {"resources": {"poll_seconds": 0.1}}})
        self.peer = self.project(units=["resources"])  # another project on the same machine: its own client and set
        self.api = self.p.api("resources")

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

    def assert_free(self):
        with self.api.store("runtime").lock(key="collector", wait=0):
            pass

    def history(self):
        path = self.api.store("history").path / service.Sink.FILE
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    def test_two_projects_share_one_collector_one_successor_then_nothing_and_again(self):
        first, second = self.service(self.p), self.service(self.peer)
        self.until(lambda: self.current() is not None, "the collector to answer")
        leader = self.pid()
        self.assertIn(leader, (first.pid, second.pid))
        self.assert_held()  # exactly one collector, whichever project's runner started it
        # Both projects read that one collector, and it keeps sampling.
        sequence = self.read()["seq"]
        self.until(lambda: self.read()["seq"] > sequence, "a second sample")
        self.assertEqual({self.pid() for _ in range(10)}, {leader})
        peer_view = self.peer.run("resources", "snapshot", "--json", env={"ECHO_HOME": str(self.p.home)})
        self.assertEqual(json.loads(peer_view.stdout)["collector"]["pid"], leader, peer_view.stderr)
        # The owner dies: the one standby takes over, and nothing else serves.
        dead, survivor = (first, second) if leader == first.pid else (second, first)
        self.assertIsNone(survivor.poll(), "the standby lives to take over")
        self.stop(dead)
        self.until(lambda: self.pid() == survivor.pid, "the standby to take over")
        self.assert_held()
        # The last runner stops: the machine has no collector and its lock is free.
        self.stop(survivor)
        self.until(lambda: self.current() is None, "the machine to have no collector")
        self.assert_free()
        with self.assertRaisesRegex(self.api.EchoError, "collector"):
            self.read()
        # A runner starting again brings a collector back.
        again = self.service(self.peer)
        self.until(lambda: self.pid() == again.pid, "a collector to serve again")
        self.assert_held()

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


class RunnerTests(TestCase):
    """The runner's own lifecycle: `runner:services` gives it the collector, and it stops it when it stops."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"],
                              local={"requires": {"resources": ">=1"},
                                     "configure": {"resources": {"poll_seconds": 0.1}}})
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
        self.assertEqual(declared["resources:collector"][-2:], ["resources", "serve"])
        services = runner_services.Services(self.runner, self.logs, self.event)
        self.addCleanup(services.stop)
        services.check()
        self.assertEqual(self.mine(), [("service-started", "resources:collector")])
        self.until(self.reads, "the collector to answer")
        pid = services.items["resources:collector"].proc.pid
        self.assertEqual(api_.snapshot(self.api)["collector"]["pid"], pid)
        services.check()  # a service that runs is not started a second time
        self.assertEqual(self.mine(), [("service-started", "resources:collector")])
        self.assertEqual(api_.snapshot(self.api)["collector"]["pid"], pid)
        services.stop()
        self.assertEqual(self.mine(), [("service-started", "resources:collector"),
                                       ("service-stopped", "resources:collector")])
        with self.assertRaisesRegex(self.api.EchoError, "collector"):
            api_.snapshot(self.api)
        with self.api.store("runtime").lock(key="collector", wait=0):  # the next runner may take the machine
            pass

    def reads(self):
        try:
            return api_.snapshot(self.api)["seq"] >= 1
        except self.api.EchoError:
            return False
