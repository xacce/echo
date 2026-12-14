"""resources: the collector's parts — the CPU counters, the snapshot's contract, the collector's poller and history
writer, the reader's messages, and process identity.

Everything is observed from outside: the document a reader gets, the message it gets when the machine has no collector
or the answer is not one, and the history a collector leaves behind."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from echo.testkit import TestCase, module

api_ = module("resources.api")
cpu = module("resources.cpu")
proc = module("resources.proc")
service = module("resources.service")
transport = module("resources.transport")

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


def unit_settings() -> tuple[dict, set]:
    """(the settings defaults, the setting names) the unit declares in its own unit.json schema."""
    unit = json.loads((Path(__file__).resolve().parents[1] / "unit.json").read_text(encoding="utf-8"))
    properties = unit["settings"]["schema"]["properties"]
    return {key: spec["default"] for key, spec in properties.items()}, set(properties)


class Good:
    """A stand-in source that answers the same values every sample."""

    name = "good"
    metrics = {"good.used": "count"}

    def __init__(self, values=None):
        self.values = values if values is not None else {"good.used": api_.measured(7, "count", source="test")}

    def sample(self):
        return {"values": self.values, "resources": {}, "problems": []}


class Broken:
    """A stand-in source that answers once and then breaks."""

    name = "ram"
    metrics = {"ram.used": "bytes"}

    def __init__(self):
        self.calls = 0

    def sample(self):
        self.calls += 1
        if self.calls == 1:
            return {"values": {"ram.used": api_.measured(100, "bytes", source="test")}, "resources": {}, "problems": []}
        raise RuntimeError("the driver exploded")


class Partial:
    """A stand-in source that answers a partly measured value once and then breaks."""

    name = "ram"
    metrics = {"ram.used": "bytes"}

    def __init__(self):
        self.calls = 0

    def sample(self):
        self.calls += 1
        if self.calls == 1:
            return {"values": {"ram.used": api_.measured(100, "bytes", source="test", quality="partial",
                                                         reason="one device did not answer")},
                    "resources": {}, "problems": []}
        raise RuntimeError("the driver exploded")


class Device:
    """A stand-in source with what the machine has as well as what it measures: answers once, then breaks."""

    name = "gpu"
    metrics = {"gpu.used": "fraction"}
    resources = {"gpu.count": "count"}

    def __init__(self, calls_before_breaking=1):
        self.calls = 0
        self.calls_before_breaking = calls_before_breaking

    def sample(self):
        self.calls += 1
        if self.calls <= self.calls_before_breaking:
            return {"values": {"gpu.used": api_.measured(0.5, "fraction", source="test")},
                    "resources": {"gpu.count": api_.measured(2, "count", source="test")}, "problems": []}
        raise RuntimeError("no driver")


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

    def test_a_counter_that_did_not_move_at_all_is_pending(self):
        readings = iter([{"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 2.0, "busy": 0.5, "total": 2.5, "own": 2.0}])
        ticks = iter([0.0, 1.0, 2.0])
        unit = cpu.CPU(read=lambda: next(readings), clock=lambda: next(ticks))
        unit.sample()
        still = unit.sample()["values"]  # the counter did not advance: no interval passed for it
        self.assertEqual((still["cpu.used"]["value"], still["cpu.used"]["quality"]), (None, "pending"))
        self.assertIn("did not move", still["cpu.used"]["reason"])
        self.assertEqual(still["cpu.seconds"]["value"], 1.0)  # a total since boot is still a measurement
        backwards = unit.sample()["values"]
        self.assertEqual((backwards["cpu.used"]["value"], backwards["cpu.used"]["quality"]), (None, "pending"))
        self.assertIn("went backwards", backwards["cpu.used"]["reason"])  # a reset counter is no negative load

    def test_a_clock_that_went_back_keeps_the_baseline(self):
        readings = iter([{"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 1.5, "busy": 1.5, "total": 3.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 1.75, "busy": 1.75, "total": 3.5, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 2.5, "busy": 3.5, "total": 5.0, "own": 1.0}])
        ticks = iter([0.0, 1.0, 0.5, 2.0])
        unit = cpu.CPU(read=lambda: next(readings), clock=lambda: next(ticks))
        unit.sample()
        unit.sample()
        late = unit.sample()["values"]  # the clock went back: nothing is measured and the baseline stays
        self.assertEqual(late["cpu.used"]["quality"], "pending")
        self.assertIn("no time passed", late["cpu.used"]["reason"])
        caught_up = unit.sample()["values"]  # measured from the sample before the clock went back, not from it
        self.assertEqual((caught_up["cpu.used"]["value"], caught_up["cpu.used"]["interval"]), (1.0, 1.0))

    def test_a_reset_counter_is_a_gap_and_starts_a_new_baseline(self):
        readings = iter([{"source": "test", "own_source": "test", "idle": 10.0, "busy": 10.0, "total": 20.0,
                          "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 1.5, "busy": 1.5, "total": 3.0, "own": 1.0}])
        ticks = iter([0.0, 1.0, 2.0])
        unit = cpu.CPU(read=lambda: next(readings), clock=lambda: next(ticks))
        unit.sample()
        reset = unit.sample()["values"]  # the whole counter went backwards: a reboot, not a negative interval
        self.assertEqual((reset["cpu.used"]["value"], reset["cpu.used"]["quality"]), (None, "pending"))
        self.assertIn("went backwards", reset["cpu.used"]["reason"])
        after = unit.sample()["values"]  # measured from the reset sample
        self.assertEqual((after["cpu.used"]["value"], after["cpu.used"]["interval"]), (0.5, 1.0))

    def test_an_idle_machine_is_a_measured_zero_not_a_gap(self):
        readings = iter([{"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 2.0, "busy": 1.0, "total": 3.0, "own": 1.0}])
        ticks = iter([0.0, 1.0])
        unit = cpu.CPU(read=lambda: next(readings), clock=lambda: next(ticks))
        unit.sample()
        idle = unit.sample()["values"]  # the whole grew (idle time) and the busy time did not move at all
        self.assertEqual((idle["cpu.used"]["value"], idle["cpu.used"]["quality"], idle["cpu.used"]["interval"]),
                         (0.0, "ok", 1.0))
        self.assertEqual((idle["monitor.used"]["value"], idle["monitor.used"]["quality"]), (0.0, "ok"))

    def test_a_non_finite_reading_is_missing_not_a_zero(self):
        readings = iter([{"source": "test", "own_source": "test", "idle": 1.0, "busy": float("nan"), "total": 2.0,
                          "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": float("inf"),
                          "own": float("inf")}])
        ticks = iter([0.0, 1.0])
        unit = cpu.CPU(read=lambda: next(readings), clock=lambda: next(ticks))
        first = unit.sample()
        for name in ("cpu.used", "cpu.seconds"):
            self.assertEqual((first["values"][name]["value"], first["values"][name]["quality"]), (None, "missing"))
        self.assertIn("not finite", first["values"]["cpu.used"]["reason"])
        self.assertIn("not finite", first["problems"][0])
        second = unit.sample()
        for name in ("cpu.used", "cpu.seconds", "monitor.used", "monitor.seconds"):
            self.assertEqual((second["values"][name]["value"], second["values"][name]["quality"]),
                             (None, "missing"), name)
        self.assertIn("not finite", second["values"]["monitor.used"]["reason"])

    def test_a_partial_sample_keeps_the_baselines_of_the_other_counters(self):
        readings = iter([{"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 1.5, "busy": 1.5, "total": 3.0, "own": None},
                         {"source": "test", "own_source": "test", "idle": 2.0, "busy": 2.0, "total": 4.0, "own": 3.0}])
        ticks = iter([0.0, 1.0, 2.0])
        unit = cpu.CPU(read=lambda: next(readings), clock=lambda: next(ticks))
        unit.sample()
        partial = unit.sample()["values"]
        self.assertEqual((partial["cpu.used"]["quality"], partial["cpu.used"]["value"]), ("ok", 0.5))
        self.assertEqual((partial["monitor.used"]["quality"], partial["monitor.used"]["value"]), ("missing", None))
        full = unit.sample()["values"]  # the machine counter kept counting from the previous sample
        self.assertEqual((full["cpu.used"]["quality"], full["cpu.used"]["value"]), ("ok", 0.5))
        self.assertEqual(full["cpu.used"]["interval"], 1.0)
        self.assertEqual(full["monitor.used"]["quality"], "ok")  # this process's own baseline is the sample before
        self.assertEqual(full["monitor.used"]["interval"], 2.0)
        self.assertAlmostEqual(full["monitor.used"]["value"], 1 / (os.cpu_count() or 1))

    def test_machine_counters_that_started_late_are_a_baseline_not_a_crash(self):
        readings = iter([{"source": "test", "own_source": "test", "idle": None, "busy": None, "total": None, "own": 1.0},
                         {"source": "test", "own_source": "test", "idle": 2.0, "busy": 2.0, "total": 4.0, "own": 2.0}])
        ticks = iter([0.0, 1.0])
        unit = cpu.CPU(read=lambda: next(readings), clock=lambda: next(ticks))
        no_machine = unit.sample()["values"]
        self.assertEqual((no_machine["cpu.seconds"]["quality"], no_machine["cpu.used"]["quality"]),
                         ("missing", "missing"))
        self.assertEqual(no_machine["monitor.seconds"]["quality"], "ok")
        full = unit.sample()["values"]
        self.assertEqual(full["cpu.seconds"]["quality"], "ok")
        self.assertEqual(full["cpu.used"]["quality"], "pending")  # its first measured sample is its baseline
        self.assertEqual(full["monitor.used"]["quality"], "ok")  # this process was measured before: 1 -> 2 in 1 s
        self.assertAlmostEqual(full["monitor.used"]["value"], 1 / (os.cpu_count() or 1))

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
        logical = got["resources"]["cpu.logical"]  # the machine is still described, as a record of its own
        self.assertEqual((logical["value"], logical["unit"], logical["quality"]),
                         (float(os.cpu_count()), "count", "ok"))

    def test_a_short_counter_line_is_missing_not_a_crash(self):
        def short():
            raise IndexError("the cpu line is too short")

        got = cpu.CPU(read=short).sample()
        self.assertEqual(sorted(got["values"]), ["cpu.seconds", "cpu.used", "monitor.seconds", "monitor.used"])
        self.assertTrue(all(record["quality"] == "missing" for record in got["values"].values()), got["values"])

    def test_a_counter_without_a_source_keeps_the_others(self):
        def no_own():
            return {"source": "test", "own_source": "test", "idle": 1.0, "busy": 1.0, "total": 2.0, "own": None}

        got = cpu.CPU(read=no_own).sample()
        self.assertEqual(got["values"]["cpu.seconds"]["quality"], "ok")
        self.assertEqual(got["values"]["monitor.seconds"]["quality"], "missing")
        self.assertIsNone(got["values"]["monitor.seconds"]["value"])
        self.assertIn("this process", got["values"]["monitor.seconds"]["reason"])
        self.assertEqual(len(got["problems"]), 1)


class ProcTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def test_a_pid_belongs_to_one_run_and_a_reused_pid_is_not_it(self):
        birth = proc.birth(os.getpid())
        self.assertIsNotNone(birth)
        self.assertTrue(proc.running({"pid": os.getpid(), "birth": birth}))
        self.assertFalse(proc.running({"pid": os.getpid(), "birth": "an-earlier-run"}))  # the pid is reused
        self.assertTrue(proc.running({"pid": os.getpid(), "birth": "unknown"}))  # cannot tell: assume alive
        self.assertFalse(proc.running({"pid": 0}))
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        birth = proc.birth(child.pid)
        child.wait(timeout=20)
        self.assertFalse(proc.running({"pid": child.pid, "birth": birth}))  # gone, or its pid is another process


class ContractTests(TestCase):
    """The snapshot's document: every record has the contract's shape, and a broken one never reaches a reader."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"])
        self.api = self.p.api("resources")

    def collector(self, **kw):
        collector = service.Collector(self.api, settings=ACTIVE, **kw)
        self.addCleanup(collector.stop)
        return collector

    def test_the_document_says_what_it_is_and_every_record_has_its_shape(self):
        sample = self.collector().poll()
        for key in ("snapshot", "seq", "at", "interval", "collector", "values", "resources", "stats", "problems"):
            self.assertIn(key, sample)
        self.assertEqual(sample["snapshot"], api_.SNAPSHOT)
        self.assertEqual(set(sample["collector"]), {"pid", "birth", "epoch", "unit_api"})
        self.assertEqual(set(sample["stats"]), {"written", "buffered", "lost"})
        self.assertIn("cpu.used", sample["values"])
        self.assertIn("cpu.logical", sample["resources"])
        for section in ("values", "resources"):
            for name, record in sample[section].items():
                for key in ("value", "unit", "interval", "source", "quality"):
                    self.assertIn(key, record, name)
                self.assertIn(record["quality"], api_.QUALITIES, name)
                self.assertTrue(record["value"] is None or isinstance(record["value"], float), name)
                self.assertIsInstance(record["unit"], str, name)
        json.dumps(sample, allow_nan=False)  # a reader can carry it

    def test_a_malformed_record_is_a_missing_one_and_never_hides_the_others(self):
        values = {"good.used": api_.measured(7, "count", source="test"),
                  "nan.used": {"value": float("nan"), "unit": "s", "interval": None, "source": "x", "quality": "ok"},
                  "junk": "not a record"}
        sample = self.collector(sources=[Good(values)]).poll()
        self.assertEqual(sample["values"]["good.used"]["value"], 7.0)
        for name in ("nan.used", "junk"):
            self.assertIsNone(sample["values"][name]["value"], name)
            self.assertEqual(sample["values"][name]["quality"], "missing", name)
            self.assertIn(name, " ".join(sample["problems"]))
        json.dumps(sample, allow_nan=False)  # no NaN leaves the collector

    def test_a_number_that_is_not_finite_is_not_a_measurement(self):
        record = api_.measured(float("inf"), "s", source="test")
        self.assertEqual((record["value"], record["quality"]), (None, "missing"))
        self.assertIn("finite", record["reason"])

    def test_measured_enforces_the_record_contract_too(self):
        weird = api_.measured(3.0, "s", source="test", quality="fine")
        self.assertEqual((weird["value"], weird["quality"]), (None, "missing"))
        self.assertIn("unknown quality", weird["reason"])
        gap_value = api_.measured(3.0, "s", source="test", quality="missing", reason="x")
        self.assertEqual((gap_value["value"], gap_value["quality"]), (None, "missing"))
        self.assertIn("carried a value", gap_value["reason"])
        no_reason = api_.measured(None, "s", source="test", quality="missing")
        self.assertIn("without a reason", no_reason["reason"])
        no_value = api_.measured(None, "s", source="test", quality="ok")
        self.assertEqual(no_value["quality"], "missing")
        self.assertIn("without a value", no_value["reason"])
        bad_unit = api_.measured(1.0, 5, source="test")
        self.assertEqual(bad_unit["quality"], "missing")
        self.assertIn("unit", bad_unit["reason"])

    def test_checked_enforces_the_quality_and_the_value_agreeing(self):
        bad = [
            {"value": None, "unit": "s", "interval": None, "source": "test", "quality": "ok"},
            {"value": 3.0, "unit": "s", "interval": None, "source": "test", "quality": "missing", "reason": "x"},
            {"value": 3.0, "unit": "s", "interval": None, "source": "test", "quality": "pending", "reason": "x"},
            {"value": None, "unit": "s", "interval": None, "source": "test", "quality": "stale", "reason": "x"},
            {"value": 3.0, "unit": "s", "interval": -1.0, "source": "test", "quality": "ok"},
            {"value": 3.0, "unit": "s", "interval": None, "source": "test", "quality": "fine"},
            {"value": None, "unit": "s", "interval": None, "source": "test", "quality": "missing"},
            {"value": None, "unit": "s", "interval": None, "source": "test", "quality": "pending"},
            {"value": 3.0, "unit": 5, "interval": None, "source": "test", "quality": "ok"},
            {"value": 3.0, "unit": "s", "interval": None, "source": 5, "quality": "ok"},
        ]
        for record in bad:
            fixed, problem = api_.checked(record)
            self.assertEqual((fixed["value"], fixed["quality"]), (None, "missing"), record)
            self.assertIsNotNone(problem, record)
            self.assertTrue(fixed.get("reason"), record)
        good, problem = api_.checked({"value": 0.0, "unit": "fraction", "interval": 1.0, "source": "t", "quality": "ok"})
        self.assertIsNone(problem)
        self.assertEqual((good["value"], good["quality"]), (0.0, "ok"))
        gap, problem = api_.checked({"value": None, "unit": "s", "interval": None, "source": "t", "quality": "missing",
                                     "reason": "no rights"})
        self.assertIsNone(problem)
        self.assertEqual((gap["value"], gap["quality"], gap["reason"]), (None, "missing", "no rights"))

    def test_the_document_checks_its_own_interval(self):
        for interval in (-1.0, float("nan")):
            sample = api_.document(1, "now", interval, {}, {}, {}, {}, [])
            self.assertIsNone(sample["interval"])
            self.assertIn("interval: not seconds", sample["problems"])
        good = api_.document(1, "now", 1.5, {}, {}, {}, {}, [])
        self.assertEqual((good["interval"], good["problems"]), (1.5, []))


class CollectorTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["resources"])
        self.api = self.p.api("resources")

    def collector(self, sink=None, clock=time.monotonic, sources=None, **settings):
        collector = service.Collector(self.api, sources=sources, settings={**ACTIVE, **settings}, sink=sink,
                                      clock=clock)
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
        collector.start()  # sample 1, and the epoch's start record: the writer is stuck on it
        self.assertTrue(started.wait(5), "the writer never took a batch")
        for _ in range(10):  # ten more: eleven samples into a buffer of four
            collector.poll()
        sample = collector.snapshot()
        self.assertEqual(sample["seq"], 11)
        self.assertEqual(sample["stats"]["buffered"], 4)  # the buffer holds four, this sample is one of them
        self.assertEqual(sample["stats"]["lost"], 7)  # eleven samples into a buffer of four
        release.set()
        collector.stop()
        samples = [record for record in written if "seq" in record]
        self.assertEqual(len(samples) + sample["stats"]["lost"], 11)  # accounted for, never dropped in silence

    def test_a_failed_write_is_counted_lost_and_the_collector_serves_on(self):
        def sink(batch):
            if any("seq" in record for record in batch):  # the epoch opens, then the samples cannot be written
                raise OSError(28, "no space left")

        collector = self.collector(sink, poll_seconds=60, history_samples=600)  # only a failed write loses here
        collector.start()
        self.until(lambda: collector.poll()["stats"]["lost"] >= 1, "the failed writes to be counted")
        sample = collector.snapshot()
        self.assertEqual(sample["stats"]["written"], 0)
        self.assertGreaterEqual(sample["stats"]["lost"], 1)
        self.assertIn("cpu.seconds", sample["values"])  # the reader still gets its sample

    def test_a_stuck_writer_released_after_the_stop_budget_drains_and_closes_the_epoch(self):
        started, release, written = threading.Event(), threading.Event(), []

        def sink(batch):
            started.set()
            release.wait(10)
            written.extend(batch)

        collector = self.collector(sink, poll_seconds=60, history_samples=8)
        collector.start()  # sample 1 buffered; the writer is stuck on the epoch's start record
        self.assertTrue(started.wait(5), "the writer never took a batch")
        for _ in range(3):
            collector.poll()  # samples 2..4 wait in the buffer
        began = time.monotonic()
        collector.stop()
        self.assertLess(time.monotonic() - began, service.JOIN_SECONDS + 1.0)  # one budget for the stop
        self.assertFalse(collector.closed)  # the writer still owns the buffer and the epoch's end
        release.set()  # it unblocks after stop returned: it writes what was buffered and closes the epoch once
        self.until(lambda: collector.closed, "the writer to drain and close the epoch")
        events = [record for record in written if "event" in record]
        self.assertEqual([record["event"] for record in events], ["start", "end"])
        self.assertEqual([record["seq"] for record in written if "seq" in record], [1, 2, 3, 4])
        self.assertEqual((events[1]["samples"], events[1]["stats"]), (4, {"written": 4, "lost": 0}))

    def test_a_collector_run_opens_and_closes_its_history(self):
        records = []
        collector = self.collector(records.extend, poll_seconds=60)
        collector.start()
        self.until(lambda: any("seq" in record for record in records), "the first sample to be written")
        collector.poll()
        collector.stop()
        events = [record for record in records if "event" in record]
        self.assertEqual([record["event"] for record in events], ["start", "end"])
        start, end = events
        self.assertEqual((start["epoch"], end["epoch"]), (collector.epoch, collector.epoch))
        self.assertEqual(start["collector"], collector.identity)
        self.assertEqual(end["samples"], 2)
        self.assertEqual(end["stats"], {"written": 2, "lost": 0})
        samples = [record for record in records if "seq" in record]
        self.assertEqual([record["seq"] for record in samples], [1, 2])
        self.assertTrue(all(record["collector"]["epoch"] == collector.epoch for record in samples))

    def test_a_stop_is_idempotent_and_closes_the_epoch_once(self):
        records = []
        collector = self.collector(records.extend, poll_seconds=60)
        collector.start()
        self.until(lambda: any("seq" in record for record in records), "the first sample to be written")
        collector.poll()
        collector.stop()
        collector.stop()  # a second stop does nothing: no second end, no more records
        self.assertEqual([record["event"] for record in records if "event" in record], ["start", "end"])
        self.assertEqual([record["seq"] for record in records if "seq" in record], [1, 2])

    def test_two_concurrent_stops_drain_and_close_once(self):
        records = []
        collector = self.collector(records.extend, poll_seconds=60)
        collector.start()
        self.until(lambda: any("seq" in record for record in records), "the first sample to be written")
        collector.poll()
        errors = []

        def stop():
            try:
                collector.stop()
            except Exception as exc:  # noqa: BLE001 - the test reports it
                errors.append(exc)

        stoppers = [threading.Thread(target=stop) for _ in range(2)]
        for stopper in stoppers:
            stopper.start()
        for stopper in stoppers:
            stopper.join(timeout=10)
        self.assertEqual(errors, [])
        self.assertTrue(collector.closed)
        self.assertEqual([record["event"] for record in records if "event" in record], ["start", "end"])
        self.assertEqual([record["seq"] for record in records if "seq" in record], [1, 2])

    def test_a_poll_that_returns_after_stop_publishes_nothing(self):
        entered, release = threading.Event(), threading.Event()

        class Slow:
            name = "slow"
            metrics = {"slow.used": "s"}

            def __init__(self):
                self.calls = 0

            def sample(self):
                self.calls += 1
                if self.calls > 1:
                    entered.set()
                    release.wait(10)
                return {"values": {"slow.used": api_.measured(1, "s", source="test")}, "resources": {},
                        "problems": []}

        collector = self.collector(sources=[Slow()], poll_seconds=0.05)
        collector.start()
        self.assertTrue(entered.wait(5), "the poller never took a second sample")
        collector.stop()  # the poller is inside its source: the stop budget ends with it still alive
        self.assertEqual(collector.snapshot()["seq"], 1)
        release.set()  # it comes back from sample(): a stopping collector takes nothing from it
        time.sleep(0.3)
        self.assertEqual(collector.snapshot()["seq"], 1)
        self.assertEqual(collector.snapshot()["values"]["slow.used"]["quality"], "ok")

    def test_a_reader_back_after_idle_wakes_the_collector(self):
        collector = self.collector(None, poll_seconds=0.05, idle_seconds=60, idle_after=0.2)
        collector.start()
        time.sleep(0.35)  # nobody reads: the collector is idle and would sleep 60 s
        last = collector.published["seq"]
        waking = collector.snapshot()  # the reader is back: this read gets the last sample, up to idle_seconds old
        self.assertEqual(waking["seq"], last)
        self.until(lambda: collector.snapshot()["seq"] > last, "a fresh sample right after the reader returned",
                   seconds=5)
        self.assertLess(collector.delay(), 60)

    def test_a_partial_value_is_remembered_for_a_later_failure(self):
        collector = self.collector(sources=[Partial()])
        first = collector.poll()
        self.assertEqual((first["values"]["ram.used"]["quality"], first["values"]["ram.used"]["value"]),
                         ("partial", 100.0))
        second = collector.poll()
        self.assertEqual((second["values"]["ram.used"]["quality"], second["values"]["ram.used"]["value"]),
                         ("stale", 100.0))

    def test_every_collector_run_has_its_own_epoch_and_identity(self):
        first = service.Collector(self.api, settings=ACTIVE)
        second = service.Collector(self.api, settings=ACTIVE)
        self.assertNotEqual(first.epoch, second.epoch)
        self.assertEqual(first.identity["epoch"], first.epoch)
        self.assertEqual(first.identity["pid"], os.getpid())
        self.assertEqual(first.identity["birth"], proc.birth(os.getpid()))

    def test_a_stop_gives_a_stuck_writer_one_bounded_wait(self):
        started, release = threading.Event(), threading.Event()

        def sink(batch):
            started.set()
            release.wait(10)

        collector = self.collector(sink)
        collector.start()
        self.assertTrue(started.wait(5), "the writer never took a batch")
        began = time.monotonic()
        collector.stop()
        took = time.monotonic() - began
        release.set()
        self.assertLess(took, service.JOIN_SECONDS + 1.0)  # one budget for the stop, not one per thread

    def test_a_source_that_breaks_keeps_the_others_and_leaves_its_last_values_stale(self):
        collector = self.collector(sources=[Broken(), Good()])
        first = collector.poll()
        self.assertEqual((first["values"]["ram.used"]["quality"], first["values"]["ram.used"]["value"]), ("ok", 100.0))
        second = collector.poll()
        self.assertEqual(second["values"]["good.used"]["value"], 7.0)  # the other source still measured
        self.assertEqual((second["values"]["ram.used"]["quality"], second["values"]["ram.used"]["value"]),
                         ("stale", 100.0))  # the last value it measured, not a zero and not gone
        self.assertIn("RuntimeError", second["values"]["ram.used"]["reason"])
        self.assertIn("ram: the source failed (RuntimeError)", second["problems"])

    def test_a_source_that_never_answered_is_missing_not_absent(self):
        sample = self.collector(sources=[Device(calls_before_breaking=0)]).poll()
        for section, name in (("values", "gpu.used"), ("resources", "gpu.count")):
            self.assertEqual((sample[section][name]["quality"], sample[section][name]["value"]), ("missing", None))
            self.assertIn("RuntimeError", sample[section][name]["reason"])
        self.assertIn("gpu: the source failed (RuntimeError)", sample["problems"])

    def test_a_source_that_breaks_keeps_its_resources_as_stale_too(self):
        collector = self.collector(sources=[Device()])
        first = collector.poll()
        self.assertEqual((first["values"]["gpu.used"]["quality"], first["values"]["gpu.used"]["value"]), ("ok", 0.5))
        self.assertEqual((first["resources"]["gpu.count"]["quality"], first["resources"]["gpu.count"]["value"]),
                         ("ok", 2.0))
        second = collector.poll()
        self.assertEqual((second["values"]["gpu.used"]["quality"], second["values"]["gpu.used"]["value"]),
                         ("stale", 0.5))
        self.assertEqual((second["resources"]["gpu.count"]["quality"], second["resources"]["gpu.count"]["value"]),
                         ("stale", 2.0))
        self.assertIn("RuntimeError", second["resources"]["gpu.count"]["reason"])

    def test_the_history_keeps_one_previous_file(self):
        limit = 1024
        sink = service.Sink(self.api.store("history"), limit)
        sink.write([{"seq": 1}] * 50)  # 500-odd bytes: opens the file
        sink.write([{"seq": 3}] * 60)  # would pass the limit: the file turns before this batch
        sink.write([{"seq": 2}])
        history = self.api.store("history").path
        previous = (history / "samples.1.jsonl").read_text(encoding="utf-8").splitlines()
        current = (history / "samples.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(previous, [json.dumps({"seq": 1}, separators=(",", ":"))] * 50)
        self.assertEqual(current[:60], [json.dumps({"seq": 3}, separators=(",", ":"))] * 60)
        self.assertEqual(current[-1], json.dumps({"seq": 2}, separators=(",", ":")))
        self.assertEqual(len(current), 61)

    def test_a_batch_larger_than_the_limit_is_written_whole_and_the_next_one_turns_the_file(self):
        limit = 512
        sink = service.Sink(self.api.store("history"), limit)
        sink.write([{"seq": i} for i in range(100)])  # one batch past the limit: written whole, never split
        history = self.api.store("history").path
        self.assertEqual(len((history / "samples.jsonl").read_text(encoding="utf-8").splitlines()), 100)
        self.assertFalse((history / "samples.1.jsonl").exists())
        sink.write([{"seq": 100}])
        self.assertEqual(len((history / "samples.1.jsonl").read_text(encoding="utf-8").splitlines()), 100)
        self.assertEqual((history / "samples.jsonl").read_text(encoding="utf-8").splitlines(), ['{"seq":100}'])

    def test_a_batch_that_cannot_be_written_leaves_no_partial_line(self):
        sink = service.Sink(self.api.store("history"), 1024)
        sink.write([{"seq": 1}])
        history = self.api.store("history").path / "samples.jsonl"
        before = history.read_bytes()
        with self.assertRaises(TypeError):
            sink.write([{"seq": 2}, {"seq": {1, 2}}])  # not JSON at all: fails before a byte is written
        self.assertEqual(history.read_bytes(), before)
        sink.write([{"seq": 3}])
        self.assertEqual([line["seq"] for line in (json.loads(x) for x in
                                                   history.read_text(encoding="utf-8").splitlines())], [1, 3])

    def test_the_collector_s_settings_are_the_unit_schema_defaults_and_the_machine_s(self):
        defaults, properties = unit_settings()
        self.p.local({"requires": {"resources": ">=1"}, "configure": {"resources": {"poll_seconds": 0.05}}})
        api = self.p.api("resources")
        self.assertEqual(service.Collector(api).settings, defaults)  # the local configure is not the machine's
        self.assertEqual(service.settings_of(api), defaults)  # read from the unit's own schema, no second table
        (self.p.home / "settings.json").write_text(
            json.dumps({"resources": {"poll_seconds": 0.25, "history_samples": 50}}), encoding="utf-8")
        settings = service.Collector(api).settings
        self.assertEqual((settings["poll_seconds"], settings["history_samples"]), (0.25, 50))
        self.assertEqual(settings["idle_seconds"], defaults["idle_seconds"])
        for table, pattern in (({"poll_seconds": 0}, "bad poll_seconds"),
                               ({"poll_seconds": "fast"}, "bad poll_seconds"),
                               ({"history_samples": 1.5}, "bad history_samples"),
                               ({"nonsense": 1}, "nonsense may not be set by a machine"),
                               ({"poll_seconds": 1, "nonsense": 1}, "nonsense may not be set by a machine")):
            (self.p.home / "settings.json").write_text(json.dumps({"resources": table}), encoding="utf-8")
            with self.subTest(table=table), self.assertRaisesRegex(api.EchoError, pattern):
                service.Collector(api)
        (self.p.home / "settings.json").write_text(json.dumps({"resources": ["not", "a", "table"]}), encoding="utf-8")
        with self.assertRaisesRegex(api.EchoError, "not a table of settings"):
            service.Collector(api)
        (self.p.home / "settings.json").write_text(json.dumps([]), encoding="utf-8")
        with self.assertRaisesRegex(api.EchoError, "not a table of settings"):
            service.Collector(api)
        (self.p.home / "settings.json").write_text(json.dumps({"resources": None, "other": {"x": 1}}), encoding="utf-8")
        self.assertEqual(service.Collector(api).settings, defaults)  # another unit's table is not ours to judge
        self.assertEqual(properties, {"poll_seconds", "idle_seconds", "idle_after", "history_samples", "history_bytes"})

    def test_the_machine_may_set_exactly_what_the_unit_declares(self):
        defaults, properties = unit_settings()
        unit = json.loads((Path(__file__).resolve().parents[1] / "unit.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(unit["settings"]["machine"]), sorted(properties))
        self.assertEqual(service.default_settings(self.api), defaults)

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
            {"protocol": transport.PROTOCOL, "pid": os.getpid(), "birth": proc.birth(os.getpid()), "epoch": "an-epoch",
             "port": 1, "token": "secret", **fields}))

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
        for text in ("not an endpoint", "[1, 2]", '{"version": 1, "port": 1}', '{"protocol": 1, "port": 1}'):
            path.write_text(text, encoding="utf-8")
            with self.subTest(endpoint=text), self.assertRaisesRegex(self.api.EchoError, "endpoint is unreadable"):
                api_.snapshot(self.api)

    def test_a_collector_of_another_echo_is_refused_with_its_protocol(self):
        self.endpoint(protocol=9)
        self.assert_unavailable(f"speaks protocol 9, this echo {transport.PROTOCOL}")

    def test_an_endpoint_left_by_a_collector_that_is_gone_is_not_running(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            birth = proc.birth(child.pid)
        finally:
            child.kill()
            child.wait(timeout=20)
        self.assertIsNotNone(birth)
        # A stranger now has the dead collector's port: the reader must not even ask it.
        self.endpoint(pid=child.pid, birth=birth, port=stranger({"token": "secret", "snapshot": {"seq": 1}}))
        self.assert_unavailable("collector is not running")

    def test_a_reused_pid_is_not_the_collector_that_wrote_the_endpoint(self):
        self.endpoint(pid=os.getpid(), birth="an-earlier-run")  # this pid is alive: another process now
        self.assert_unavailable("collector is not running")

    def test_a_birth_token_the_os_cannot_give_is_taken_for_alive(self):
        nobody = unattended()
        self.addCleanup(nobody.close)
        self.endpoint(birth="unknown", port=nobody.getsockname()[1])  # a platform without a start token: ask the port
        self.assert_unavailable("collector did not answer")

    def test_a_collector_that_stopped_does_not_answer(self):
        nobody = unattended()
        self.addCleanup(nobody.close)
        self.endpoint(port=nobody.getsockname()[1])
        self.assert_unavailable("collector did not answer")

    def test_a_stranger_on_the_port_is_not_the_collector(self):
        self.endpoint(port=stranger({"token": "someone-else", "snapshot": {"snapshot": 1, "seq": 1}}))
        self.assert_unavailable("another process answers")

    def test_a_stranger_whose_answer_is_not_a_document_is_not_trusted(self):
        self.endpoint(port=stranger(["not", "an", "answer"]))
        self.assert_unavailable("another process answers")

    def test_a_collector_without_a_sample_says_so(self):
        self.endpoint(port=stranger({"token": "secret", "snapshot": None}))
        self.assert_unavailable("no sample yet")

    def test_a_collector_of_another_snapshot_shape_is_refused(self):
        self.endpoint(port=stranger({"token": "secret", "snapshot": {"snapshot": 9, "seq": 1}}))
        self.assert_unavailable(f"serves snapshot 9, this echo reads {api_.SNAPSHOT}")

    def test_an_endpoint_with_the_wrong_field_types_is_unreadable(self):
        for fields in ({"pid": "x"}, {"pid": True}, {"port": "x"}, {"port": 0}, {"port": 70000}, {"token": 5},
                       {"birth": 5}, {"epoch": None}):
            self.endpoint(**fields)
            with self.subTest(endpoint=fields), self.assertRaisesRegex(self.api.EchoError, "endpoint is unreadable"):
                api_.snapshot(self.api)
