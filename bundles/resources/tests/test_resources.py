"""resources: the machine's collector — one per machine, elected by the machine store's lock, gone with its runner;
the snapshot contract (unit, interval, source, quality: a gap is null, never zero); the CPU counters; the history
writer off the reader's path."""
import json
import os
import subprocess
import threading
import time

from echo.testkit import TestCase, module

api_ = module("resources.api")
cpu = module("resources.cpu")
service = module("resources.service")

ACTIVE = {"poll_seconds": 0.05, "idle_seconds": 60, "idle_after": 60, "history_samples": 4, "history_bytes": 1 << 20}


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

    def until(self, condition, what, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if condition():
                return
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def assertHeld(self):  # noqa: N802 - an assertion helper
        with self.assertRaises(self.api.Busy):
            with self.api.store("runtime").lock(key="collector", wait=0):
                self.fail("the machine's collector must hold the lock")

    def history(self):
        path = self.api.store("history").path / service.Sink.FILE
        return len(path.read_text(encoding="utf-8").splitlines()) if path.exists() else 0

    def test_two_projects_share_one_collector_then_one_successor_and_then_nothing(self):
        first, second = self.service(self.p), self.service(self.peer)
        self.until(lambda: self.current() is not None, "the collector to answer")
        sample = self.read()
        leader = sample["collector"]["pid"]
        self.assertIn(leader, (first.pid, second.pid))
        self.assertHeld()
        sequence = sample["seq"]
        self.until(lambda: self.read()["seq"] > sequence, "a second sample")
        peer_view = self.peer.run("resources", "snapshot", "--json", env={"ECHO_HOME": str(self.p.home)})
        self.assertEqual(json.loads(peer_view.stdout)["collector"]["pid"], leader, peer_view.stderr)
        survivor = second if leader == first.pid else first
        self.stop(first if leader == first.pid else second)
        self.until(lambda: (self.current() or {}).get("collector", {}).get("pid") == survivor.pid,
                   "the standby to take over")
        self.assertHeld()  # exactly one collector, after the owner is gone
        self.stop(survivor)
        self.until(lambda: self.current() is None, "the machine to have no collector")
        with self.assertRaisesRegex(self.api.EchoError, "collector"):
            self.read()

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
