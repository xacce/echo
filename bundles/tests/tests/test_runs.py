"""tests: runs through the commands on a project with a stand-in adapter: proof per code, selection, speed, load,
budget, slots, groups, lint, the slower-test task, the PR's check, actuality and the filler."""
import contextlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import time
import types
from pathlib import Path
from unittest import mock

from echo.testkit import TestCase, module
from fixture import (ADAPTERS, GOOD_LIST, GOOD_REPORT, TestsProject, adapter_printing, adapter_source, git,
                     local_unit, logged)

tests_script = module("tests.engine")


class RunTests(TestsProject, TestCase):
    tags = ("cpu-low", "disk-low")

    def slots_and_six_tests(self, reserve: bool = False) -> None:
        """Two slots initialized and six tests in two groups of three; RESERVE: one slot is taken by a task."""
        self.local(configure={"slots": {"count": 2}})
        self.commit("more.fake", "".join(f"t{i} group={'AB'[i // 3]}\n" for i in range(6)))
        r = self.echo("slots", "init")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        if reserve:
            r = self.echo("slots", "reserve", "busy")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_runs_once_per_code_exclusive_alone(self):
        self.commit("more.fake", "t1\nt2 exclusive\nt3 exclusive cpu-high\n")
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["b1 t1", "t2", "t3"])

        r = self.run_tests("run")
        self.assertIn("4 test(s) already passed on this code", r.stdout)
        self.assertEqual(len(self.ran()), 3)

        self.commit("README.md", "docs only\n")
        self.assertEqual(self.run_tests("check").returncode, 0)
        self.run_tests("run")
        self.assertEqual(len(self.ran()), 3)

        self.commit("code.txt")
        self.assertIn("fake:t1: stale", self.run_tests("check").stdout)
        self.run_tests("run", "--tag", "fast", "--not", "exclusive")
        self.assertEqual(self.ran()[-1], "b1 t1")
        self.assertIn("fake:t1  fast (0.10s, median of 2)  []  passed, 2 runs", self.run_tests("list").stdout)

    def test_failed_and_missing_are_not_proven(self):
        self.commit("more.fake", "t1\nt2\n")
        r = self.run_tests("run", FAKE_FAIL="t1", FAKE_DROP="t2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("failed: fake:t1", r.stdout)
        self.assertIn("missing: fake:t2", r.stdout)
        r = self.run_tests("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fake:t1: failed", r.stdout)
        self.assertIn("run `python _echo/client/echo.py tests run`", r.stdout)
        self.run_tests("run")
        self.assertEqual(self.ran()[-1], "t1 t2")  # b1 passed already
        self.assertEqual(self.run_tests("check").returncode, 0)

    def test_a_journal_line_that_is_no_test_run_is_skipped(self):
        """The journal is shared by the clone's worktrees: a worktree on another version may write other records."""
        self.assertEqual(self.run_tests("run").returncode, 0)
        with (self.journal() / "runs.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"adapter": "fake", "group": "g", "commit": "0" * 40, "wall": 1.2, "tests": 1.1}) + "\n")
            f.write('{"test": "fake:b1", "comm\n')
            f.write("[]\nnot json\n")
        r = self.run_tests("check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("fake:b1  fast (0.10s, median of 1)  []  passed, 1 run", self.run_tests("list").stdout)

    def test_uncommitted_changes_are_not_recorded(self):
        self.write("wip.txt", "x\n")
        r = self.run_tests("run")
        self.assertIn("not recorded: uncommitted changes (wip.txt)", r.stdout)
        self.assertIn("fake:b1  new (no time yet)  []  never, 0 runs", self.run_tests("list").stdout)
        self.write("notes.md", "x\n")
        (self.repo / "wip.txt").unlink()
        self.run_tests("run")
        self.assertIn("fake:b1  fast (0.10s, median of 1)  []  passed, 1 run", self.run_tests("list").stdout)

    def test_selection_by_tags_and_measured_speed(self):
        self.commit("more.fake", "t1 cpu-high\nt2 gpu-mid perf\n")
        listed = lambda *a: [l.split()[0] for l in self.run_tests("list", *a).stdout.splitlines()[:-1]]  # noqa: E731
        self.assertEqual(listed("--tag", "fast"), [])  # new: no speed yet
        self.assertEqual(listed("--not", "very-slow"), [])  # new: selects as very-slow until its first run
        r = self.run_tests("run", FAKE_SECONDS="t1=10")  # new: the very-slow limit; this run gives the speed
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("new test fake:t1: slow (10.00s, median of 1)", r.stdout)
        self.assertEqual(listed("--tag", "cpu-low"), ["fake:b1", "fake:t2"])
        self.assertEqual(listed("--tag", "perf"), ["fake:t2"])
        self.assertEqual(listed("--tag", "slow"), ["fake:t1"])
        self.assertEqual(listed("--not", "fast", "--not", "perf"), ["fake:t1"])
        got = json.loads(self.run_tests("list", "--json", "--id", "fake:t1").stdout)
        self.assertEqual({k: got[0][k] for k in ("speed", "median", "measured", "state", "tags")},
                         {"speed": "slow", "median": 10.0, "measured": 1, "state": "passed", "tags": ["cpu-high"]})

    def test_selection_by_id(self):
        self.commit("more.fake", "t1\nt2\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t2").returncode, 0)
        self.assertEqual(self.ran(), ["t2"])
        r = self.run_tests("run", "--id", "fake:nope")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:nope", r.stderr)

    def test_a_test_over_its_speed_limit_fails(self):
        self.commit("more.fake", "t1\nt2\n")
        self.assertEqual(self.run_tests("run", FAKE_SECONDS="t2=3").returncode, 0)  # measured: t1 fast, t2 medium
        self.commit("code.txt")
        r = self.run_tests("run", FAKE_SECONDS="t1=6,t2=2")  # fast t1 over medium's 5s; the median keeps it fast
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("too-slow: fake:t1 (6.0s > 5s)", r.stdout)
        self.assertIn("make the test (or the code it runs) faster", r.stdout)
        self.assertNotIn("fake:t2", r.stdout)
        self.assertIn("fake:t1: too-slow", self.run_tests("check").stdout)

    def measured_under_load(self, configure: dict | None = None):
        """The project with t1 and t2 measured fast, a code commit, and a run under 50% load: (the run, t1's record)."""
        if configure is not None:
            self.local(configure=configure)
        self.commit("more.fake", "t1\nt2\n")
        self.assertEqual(self.run_tests("run").returncode, 0)  # measured: fast
        self.commit("code.txt")
        r = self.run_tests("run", FAKE_SECONDS="t1=9.5,t2=10.5", FAKE_LOAD="t1=0.5,t2=0.5")  # too-slow over 5s
        runs = [json.loads(l) for l in (self.journal() / "runs.jsonl").read_text(encoding="utf-8").splitlines()]
        t1 = next(x for x in runs if x["test"] == "fake:t1" and x["seconds"] == 9.5)
        return r, t1

    def null_load_diagnostics(self, configure: dict | None, deep: bool, load_cap: float):
        """run_selected on a passed test whose adapter reported an explicit null load, under the configured
        test_deep_performance and load_cap settings (deep and load_cap assert the raw settings; cmd_run counts
        load_cap only with deep performance on). configure None: the project's defaults, without the fixture's
        deep override."""
        if configure is None:
            unit = local_unit(ADAPTERS)
            unit["configure"] = {}
            self.write("_echo/local/unit.json", json.dumps(unit, indent=1))
            git(self.repo, "add", "-A")
            git(self.repo, "commit", "-q", "-m", "local")
        else:
            self.local(configure=configure)
        cfg = self.p.api("tests").settings
        self.assertEqual((bool(cfg["test_deep_performance"]), float(cfg["load_cap"])), (deep, load_cap))
        cap = load_cap if deep else 1.0
        test = tests_script.Test("python:t1", "python", "a.py", frozenset(), tests_script.Speed("fast", 0.1, 5))
        run = tests_script.Run(None, dict(tests_script.LIMITS), cap=cap, deep=deep)
        results = {test.id: run.judge(test, {"result": "passed", "seconds": 0.1, "load": None})}
        out = io.StringIO()
        with mock.patch.multiple(tests_script, execute=lambda *a, **k: (results, {}),
                                 settle=lambda *a, **k: [], marked_red=lambda: {}), \
                mock.patch.object(tests_script, "record") as record, contextlib.redirect_stdout(out):
            rc = tests_script.run_selected([test], types.SimpleNamespace(by_test={}), run, ["wip.txt"],
                                           verdict=False)
        return rc, out.getvalue(), record

    def test_the_limit_grows_with_the_load_when_a_project_turns_accounting_on(self):
        r, t1 = self.measured_under_load({"tests": {"load_cap": 5}})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("passed only under load: fake:t1 (9.5s <= 5s x2 = 10.0s; load cpu 50%, disk 0%)", r.stdout)
        self.assertIn("too-slow: fake:t2 (10.5s > 5s x2 = 10.0s; load cpu 50%, disk 0%)", r.stdout)
        self.assertEqual((t1["result"], t1["load"], t1["multiplier"]),
                         ("passed", {"cpu": 0.5, "own": 0.5, "disk": 0.0}, 2.0))

        r = self.run_tests("run", "--force", "--id", "fake:t1", FAKE_NO_LOAD="1")
        self.assertIn("limits unscaled for 1 test(s): adapter fake reports no load per test", r.stdout)

    def test_load_accounting_is_off_by_default(self):
        r, t1 = self.measured_under_load()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("too-slow: fake:t1 (9.5s > 5s)", r.stdout)  # the load by others does not excuse it
        self.assertIn("too-slow: fake:t2 (10.5s > 5s)", r.stdout)
        self.assertNotIn("passed only under load", r.stdout)
        self.assertEqual(t1["multiplier"], 1.0)

    def test_psutil_missing_is_reported_only_with_load_accounting_on(self):
        for name, configure, deep, load_cap in (
                ("default", None, False, 1.0),
                ("deep off with load_cap 5", {"tests": {"test_deep_performance": False, "load_cap": 5}}, False, 5.0),
                ("explicit load_cap 1", {"tests": {"load_cap": 1}}, True, 1.0)):
            with self.subTest(name):
                rc, out, record = self.null_load_diagnostics(configure, deep, load_cap)
                self.assertEqual(rc, 0, out)
                self.assertNotIn("unscaled", out)
                record.assert_not_called()
        rc, out, record = self.null_load_diagnostics(
            {"tests": {"test_deep_performance": True, "load_cap": 5}}, True, 5.0)
        self.assertEqual(rc, 0, out)
        self.assertEqual(out.count("limits unscaled"), 1, out)
        self.assertIn("limits unscaled for 1 test(s): psutil is missing for", out)
        record.assert_called_once()
        self.assertEqual(record.call_args[0][0], tests_script.NO_PSUTIL)

    def test_a_bad_setting_is_refused_by_its_schema(self):
        self.local(configure={"tests": {"load_cap": 0.5}})
        r = self.run_tests("list")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("load_cap", r.stderr)

    def test_over_budget_the_run_is_killed(self):
        self.commit("more.fake", "t1\n")
        start = time.monotonic()
        r = self.run_tests("run", "--budget", "2", FAKE_SLEEP="t1=60")
        self.assertLess(time.monotonic() - start, 40)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("over budget: the run spent its 2s of budget and was killed", r.stdout)
        verdict = re.search(r"^budget: ([\d.]+)s clean of 2s spent in ([\d.]+)s wall; ", r.stdout, re.M)
        self.assertIsNotNone(verdict, r.stdout)
        self.assertGreaterEqual(float(verdict[1]), 2.0)  # spent: killed only then
        # off by default: a wall second is a clean second
        self.assertAlmostEqual(float(verdict[2]), float(verdict[1]), delta=0.2)
        self.assertIn("timeout: fake:t1", r.stdout)
        self.assertIn("fake:t1  new (no time yet)  []  never, 0 runs", self.run_tests("list").stdout)  # not a run
        self.assertFalse((self.journal() / "actuality.json").exists())  # killed: actuality untouched

    def test_a_long_run_borrows_free_slots(self):
        self.slots_and_six_tests(reserve=True)
        where = self.tmp / "where.log"
        r = self.run_tests("run", FAKE_WHERE_LOG=str(where))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("running in parallel: this folder and 1 slot(s)", r.stdout)
        self.assertEqual(sorted(" ".join(self.ran()).split()), sorted(["b1"] + [f"t{i}" for i in range(6)]))
        for group in ({"t0", "t1", "t2"}, {"t3", "t4", "t5"}):  # a group went whole into one call
            self.assertEqual(sum(bool(group & set(call.split())) for call in self.ran()), 1, self.ran())
        self.assertEqual(len({Path(l).resolve() for l in logged(where)}), 2)
        status = self.echo("slots", "status").stdout
        self.assertIn("slot 2: free", status)  # the borrowed slot is free again
        self.assertIn("busy", status)

    def test_a_run_capped_to_no_slots_stays_in_its_folder(self):
        self.slots_and_six_tests()
        r = self.run_tests("run", "--parallel", "0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("running in parallel", r.stdout)
        self.assertEqual(sorted(" ".join(self.ran()).split()), sorted(["b1"] + [f"t{i}" for i in range(6)]))
        self.assertEqual(self.run_tests("run", "--parallel", "-1").returncode, 2)
        self.local(configure={"slots": {"count": 2}, "tests": {"parallel": 0}})
        r = self.run_tests("run", "--force", "--parallel", "4")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("running in parallel", r.stdout)  # the setting still caps: 4 does not raise 0

    def test_the_cost_of_a_group_is_printed_and_kept(self):
        self.commit("more.fake", "t1 group=G\nt2 group=G\nt3 group=H\nt4\n")
        self.assertIn("fake:t1  new (no time yet)  []  group G  never, 0 runs", self.run_tests("list").stdout)
        rows = {t["id"]: t for t in json.loads(self.run_tests("list", "--json").stdout)}
        self.assertEqual([(rows[i]["group"], rows[i]["group_size"]) for i in ("fake:t1", "fake:t3", "fake:t4")],
                         [("fake:G", 2), ("fake:H", 1), ("fake:t4", 1)])  # a test without a group: its own
        self.assertIsNone(rows["fake:t1"]["last"])
        self.assertEqual(rows["fake:t1"]["setup"], 0.0)  # not prepared yet: unknown
        none = self.run_tests("groups")  # nothing known yet: no numbers, no error
        self.assertEqual((none.returncode, none.stdout), (0, ""))
        r = self.run_tests("run", FAKE_GROUP_SECONDS="G=4,H=0.5", FAKE_SECONDS="t1=0.5,t2=0.5,t3=0.1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("fake:G: 4.0s wall, 1.0s in its 2 tests, 3.0s overhead", r.stdout)
        self.assertNotIn("fake:H", r.stdout)  # prepared in under a second: not worth a line
        rows = {t["id"]: t for t in json.loads(self.run_tests("list", "--json").stdout)}
        last = rows["fake:t3"]["last"]
        self.assertEqual((last["result"], last["commit"], last["seconds"] is not None, bool(last["at"])),
                         ("passed", git(self.repo, "rev-parse", "HEAD"), True, True))
        self.assertEqual([rows[i]["setup"] for i in ("fake:t1", "fake:t2", "fake:t4")], [3.0, 3.0, 0.0])  # G's, once
        r = self.run_tests("run", "--force", "--id", "fake:t1", "--id", "fake:t2", "--budget", "auto",
                           FAKE_GROUP_SECONDS="G=4", FAKE_SECONDS="t1=0.5,t2=0.5")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # fast: each the medium limit (5), G's 3s once, a minute
        self.assertIn("budget auto: 73s, the 2 test(s)' too-slow bounds, their groups' preparation and 60s", r.stdout)
        self.assertIn("a finite number of seconds over 0 or auto", self.run_tests("run", "--budget", "inf").stderr)
        shown = self.run_tests("groups", "--id", "fake:t2", "--id", "fake:t4").stdout  # t4: no group, no time
        self.assertEqual(shown.splitlines(), ["fake:G: 4.0s wall, 1.0s in its 2 tests, 3.0s overhead"])
        self.assertIn("fake:H: 0.5s wall", self.run_tests("groups", "--id", "fake:t3", "--all").stdout)

    def test_a_commit_of_no_test_code_lists_no_adapter_for_the_pre_commit(self):
        """The pre-commit lint lists adapters only for staged test code: a doc or echo's data changes no test, so a
        project whose adapter is broken still commits them; a changed test source lists them."""
        self.local(adapters={"broken": "broken:adapter"},
                   files={"_echo/local/src/broken.py": adapter_printing("not json")})
        r = self.commit("notes.md", "a doc\n", hook=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.commit("bad.fake", "t1\n", hook=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("adapter broken", r.stdout + r.stderr)
        self.assertIn("bad list output", r.stdout + r.stderr)

    def test_a_flaky_test_is_recorded_once_and_shown_by_list(self):
        """A test found red that passes at a commit is flaky: one journal record (the commit it was red at when the
        source knew it, the commit it passed at, the source); the runs, so the proof, stay as they were."""
        self.commit("more.fake", "t1\nt2\n")
        head, red = git(self.repo, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "HEAD~1")
        self.assertEqual(self.run_tests("flaky").stdout, "0 flaky tests\n")
        r = self.run_tests("flaky", "add", "fake:t1", "fake:t2", "--passed", head, "--source", "sweep #1")
        self.assertEqual((r.returncode, r.stdout), (0, "flaky: 2 of 2 test(s) recorded in the journal\n"), r.stderr)
        r = self.run_tests("flaky", "add", "fake:t1", "--passed", head, "--red", red, "--source", "sweep #2")
        self.assertEqual(r.returncode, 0, r.stderr)
        again = self.run_tests("flaky", "add", "fake:t1", "--passed", head, "--red", red, "--source", "sweep #2")
        self.assertIn("0 of 1 test(s) recorded in the journal, 1 were there", again.stdout)  # a task run twice
        rows = {t["id"]: t for t in json.loads(self.run_tests("list", "--json").stdout)}
        got = [(f["red"], f["passed"], f["source"], bool(f["at"])) for f in rows["fake:t1"]["flaky"]]
        self.assertEqual(got, [(None, head, "sweep #1", True), (red, head, "sweep #2", True)])
        self.assertEqual(rows["fake:b1"]["flaky"], [])
        self.assertEqual((rows["fake:t1"]["state"], rows["fake:t1"]["runs"]), ("never", 0))  # no run was made up
        self.assertIn("never, 0 runs, actuality 0 on main, flaky 2x", self.run_tests("list", "--id", "fake:t1").stdout)
        listed = json.loads(self.run_tests("flaky", "--json").stdout)
        self.assertEqual([(row["id"], len(row["records"])) for row in listed], [("fake:t1", 2), ("fake:t2", 1)])
        self.assertIn(f"fake:t1  2x  last: red at {red[:10]}, passed at {head[:10]}  sweep #2",
                      self.run_tests("flaky").stdout)

    def test_flaky_add_refuses_what_is_no_test_or_no_commit(self):
        head = git(self.repo, "rev-parse", "HEAD")
        r = self.run_tests("flaky", "add", "fake:zz", "--passed", head, "--source", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:zz", r.stderr)
        r = self.run_tests("flaky", "add", "fake:b1", "--passed", "nope", "--source", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--passed: no such commit: nope", r.stderr)
        r = self.run_tests("flaky", "add", "fake:b1", "--passed", head, "--red", "nope", "--source", "x")
        self.assertIn("--red: no such commit: nope", r.stderr)
        self.assertEqual(self.run_tests("flaky", "add", "fake:b1", "--source", "x").returncode, 2)  # --passed missing
        self.assertEqual(self.run_tests("flaky", "add", "--passed", head, "--source", "x").returncode, 2)  # no ids
        self.assertEqual(self.run_tests("flaky").stdout, "0 flaky tests\n")

    def test_allow_missing_returns_missing_ids_runs_the_rest_and_writes_the_report(self):
        """--ids-file keeps a large selection off the command line; --allow-missing returns an unknown id as missing
        instead of refusing the batch, runs the rest, and --report writes every test\'s own outcome."""
        self.commit("more.fake", "t1\nt2\n")
        ids = self.tmp / "ids.txt"
        ids.write_text("fake:t1\nfake:gone\nfake:t2\n", encoding="utf-8")
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--force", "--allow-missing", "--ids-file", str(ids), "--report", str(report),
                           FAKE_FAIL="t2")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("failed: fake:t2", r.stdout)
        self.assertIn("missing: fake:gone", r.stdout)
        self.assertEqual(self.ran(), ["t1 t2"])
        got = {k: v["result"] for k, v in json.loads(report.read_text(encoding="utf-8")).items()}
        self.assertEqual(got, {"fake:t1": "passed", "fake:gone": "missing", "fake:t2": "failed"})
        strict = self.run_tests("run", "--ids-file", str(ids))
        self.assertEqual(strict.returncode, 1)
        self.assertIn("no such tests: fake:gone", strict.stderr)
        listed = json.loads(self.run_tests("list", "--json", "--allow-missing", "--ids-file", str(ids)).stdout)
        self.assertEqual([t["id"] for t in listed], ["fake:t1", "fake:t2"])

    def test_an_all_missing_bound_never_runs_an_adapter_and_reports_each_missing(self):
        ids = self.tmp / "gone.txt"
        ids.write_text("fake:gone1\nfake:gone2\n", encoding="utf-8")
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--force", "--allow-missing", "--ids-file", str(ids), "--report", str(report))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.ran(), [])  # no adapter was called
        self.assertIn("missing: fake:gone1", r.stdout)
        self.assertIn("missing: fake:gone2", r.stdout)
        got = {k: v["result"] for k, v in json.loads(report.read_text(encoding="utf-8")).items()}
        self.assertEqual(got, {"fake:gone1": "missing", "fake:gone2": "missing"})

    def test_a_large_selection_of_long_ids_travels_in_a_file_and_is_reported_whole(self):
        names = [f"long_test_name_{i:03d}_" + "x" * 40 for i in range(240)]
        self.commit("more.fake", "".join(n + "\n" for n in names))
        ids = self.tmp / "ids.txt"
        ids.write_text("".join(f"fake:{n}\n" for n in names), encoding="utf-8")
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--force", "--allow-missing", "--ids-file", str(ids), "--report", str(report))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(len(got), 240)
        self.assertTrue(all(v["result"] == "passed" for v in got.values()))
        listed = json.loads(self.run_tests("list", "--json", "--ids-file", str(ids)).stdout)
        self.assertEqual(len(listed), 240)

    def test_an_empty_id_selection_selects_nothing_for_list_and_run(self):
        """An explicit empty selection (an empty --ids-file) is not the absent filter: it selects no test at all."""
        self.commit("more.fake", "t1\nt2\n")
        ids = self.tmp / "empty.txt"
        ids.write_text("", encoding="utf-8")
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--ids-file", str(ids), "--report", str(report))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), [])
        self.assertEqual(json.loads(report.read_text(encoding="utf-8")), {})
        self.assertEqual(json.loads(self.run_tests("list", "--json", "--ids-file", str(ids)).stdout), [])

    def test_a_dropped_adapter_result_is_not_a_discovery_miss_in_the_report(self):
        self.commit("more.fake", "t1\nt2\n")
        ids = self.tmp / "ids.txt"
        ids.write_text("fake:t1\nfake:gone\nfake:t2\n", encoding="utf-8")
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--force", "--allow-missing", "--ids-file", str(ids), "--report", str(report),
                           FAKE_DROP="t2")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        got = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(got["fake:t1"]["result"], "passed")
        self.assertEqual(got["fake:gone"], {"result": "missing", "listed": False})
        self.assertEqual(got["fake:t2"], {"result": "missing"})  # listed, the adapter omitted it

    def test_the_report_has_the_final_result_after_settle_moves_the_speed(self):
        self.commit("more.fake", "t1\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)  # measured fast
        self.commit("code.txt")
        first = self.tmp / "first.json"
        r = self.run_tests("run", "--id", "fake:t1", "--report", str(first), FAKE_SECONDS="t1=6")
        self.assertEqual(r.returncode, 1)  # too-slow while it stays fast
        self.assertEqual(json.loads(first.read_text(encoding="utf-8"))["fake:t1"]["result"], "too-slow")
        second = self.tmp / "second.json"
        r = self.run_tests("run", "--id", "fake:t1", "--report", str(second), FAKE_SECONDS="t1=6")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # the median moved it to slow: passed
        self.assertEqual(json.loads(second.read_text(encoding="utf-8"))["fake:t1"]["result"], "passed")
        self.assertNotIn("too-slow: fake:t1", r.stdout)

    def test_the_report_represents_cached_tests_explicitly(self):
        self.commit("more.fake", "t1\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--id", "fake:t1", "--report", str(report))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.ran()), 1)  # cached: nothing ran again
        self.assertEqual(json.loads(report.read_text(encoding="utf-8")),
                         {"fake:t1": {"result": "passed", "cached": True}})

    def test_report_with_the_filler_is_rejected(self):
        self.commit("more.fake", "t1\n")
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--fill", "--budget", "5", "--report", str(report))
        self.assertEqual(r.returncode, 2)
        self.assertIn("--report cannot be combined with --fill", r.stderr)
        self.assertFalse(report.exists())

    def test_a_budget_killed_run_report_has_timeout_and_started(self):
        self.commit("more.fake", "t1\n")
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--force", "--id", "fake:t1", "--budget", "1", "--report", str(report),
                           FAKE_SLEEP="t1=30")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(json.loads(report.read_text(encoding="utf-8")),
                         {"fake:t1": {"result": "timeout", "started": True}})

    def test_missing_ids_are_resolved_against_discovery_before_unmeasured(self):
        self.commit("more.fake", "t1\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)  # measured
        ids = self.tmp / "ids.txt"
        ids.write_text("fake:t1\nfake:gone\n", encoding="utf-8")
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--unmeasured", "--allow-missing", "--ids-file", str(ids), "--report", str(report))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        got = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(got, {"fake:gone": {"result": "missing", "listed": False}})  # t1 was found, not missing

    def test_a_journal_write_failure_leaves_no_report(self):
        self.commit("more.fake", "t1\n")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)
        runs = self.journal() / "runs.jsonl"
        report = self.tmp / "report.json"
        os.chmod(runs, stat.S_IREAD)
        try:
            r = self.run_tests("run", "--force", "--id", "fake:t1", "--report", str(report))
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(report.exists())
        finally:
            os.chmod(runs, stat.S_IWRITE | stat.S_IREAD)

    def test_a_cached_and_a_fresh_skip_are_not_passes(self):
        """A skipped run counts as proven (not red), so a second run without --force skips it; --force runs it fresh
        and --report says skipped, never passing it off as passed."""
        self.commit("more.fake", "t1\nt2\n")
        self.assertEqual(self.run_tests("run", FAKE_SKIP="t1").returncode, 0)
        r = self.run_tests("run")
        self.assertIn("already passed on this code", r.stdout)
        self.assertEqual(len(self.ran()), 1)  # cached: nothing ran
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--force", "--id", "fake:t1", "--report", str(report), FAKE_SKIP="t1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.ran()), 2)  # fresh: it ran
        self.assertEqual(json.loads(report.read_text(encoding="utf-8"))["fake:t1"]["result"], "skipped")

    def test_two_identical_flaky_adds_under_the_journal_lock_make_one_record(self):
        head = git(self.repo, "rev-parse", "HEAD")
        cmd = [sys.executable, str(self.repo / "_echo" / "client" / "echo.py"), "tests", "flaky", "add", "fake:b1",
               "--passed", head, "--source", "sweep #1"]
        procs = [subprocess.Popen(cmd, cwd=self.repo, env=self.p.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True) for _ in range(2)]
        outs = [p.communicate(timeout=60) for p in procs]
        self.assertEqual([p.returncode for p in procs], [0, 0])
        lines = (self.journal() / "flaky.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        said = sorted(o[0].strip() for o in outs)
        self.assertIn("flaky: 1 of 1 test(s) recorded in the journal", said)
        self.assertIn("flaky: 0 of 1 test(s) recorded in the journal, 1 were there", said)

    def test_unclassified_tests_block_commit_and_run(self):
        r = self.commit("bad.fake", "t1 fast cpu-high cpu-low\n", hook=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("fake:t1 (bad.fake): several cpu levels: cpu-low, cpu-high; speed tag fast: speed is measured",
                      r.stderr + r.stdout)
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tag them first", r.stderr)
        self.assertEqual(self.ran(), [])
        r = self.commit("bad.fake", "t1 cpu-high\n", hook=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_speed_tag_in_a_source_is_ignored_and_reported(self):
        self.write("wip.fake", "t2 slow\n")  # not committed: the pre-commit lint refuses it
        self.assertIn("fake:t2  new (no time yet)  []  never, 0 runs, actuality 0 on main  UNCLASSIFIED: speed tag slow",
                      self.run_tests("list").stdout)
        self.assertEqual(self.run_tests("list", "--tag", "slow").stdout.splitlines(), ["0 tests"])
        r = self.run_tests("lint")
        self.assertEqual(r.returncode, 1)
        self.assertIn("fake:t2 (wip.fake): speed tag slow: speed is measured from the test's runs", r.stdout)
        r = self.run_tests("run", "--id", "fake:t2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("new test fake:t2: fast", r.stdout)

    def test_a_slower_median_moves_the_test_and_makes_a_task(self):
        self.commit("more.fake", "t1\n")
        self.assertEqual(self.run_tests("run").returncode, 0)  # fast: 0.1s
        self.commit("a.txt")
        r = self.run_tests("run", FAKE_SECONDS="t1=2")  # within medium's 5s: no red; the median of 0.1s, 2s: fast
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("slower:", r.stdout)  # one slow outlier does not move it
        self.assertIn("fake:t1  fast (0.10s, median of 2)", self.run_tests("list").stdout)  # the lower middle
        self.commit("b.txt")
        r = self.run_tests("run", FAKE_SECONDS="t1=2")  # the median of 0.1s, 2s, 2s: medium
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = git(self.repo, "rev-parse", "HEAD")
        self.assertIn("slower: fake:t1 moved from fast to medium (2.00s, median of 3); draft task #1: make test "
                      "fake:t1 faster", r.stdout)
        task = json.loads(self.echo("tasks", "show", "1", "--json").stdout)
        self.assertEqual((task["status"], task["fields"]["model_tag"]), ("draft", "medium"))
        description = next(x["text"] for x in task["sections"] if x["name"] == "description")
        self.assertIn(f"moved from fast to medium at commit {head}", description)
        self.assertIn("fake:t1  medium (2.00s, median of 3)", self.run_tests("list").stdout)
        for name in ("c.txt", "d.txt", "e.txt"):  # 20s three times: the median goes to very-slow
            self.commit(name)
            r = self.run_tests("run", FAKE_SECONDS="t1=20")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("slower: fake:t1 moved from medium to very-slow (20.00s, median of 5); task #1 is already "
                      "there", r.stdout)
        made = json.loads(self.echo("tasks", "list", "--json").stdout)
        self.assertEqual([t["title"] for t in made], ["make test fake:t1 faster"])  # one draft, not two

    def test_measured_very_slow_runs_only_as_the_task_own_tests(self):
        git(self.repo, "switch", "-q", "-c", "task/t1")
        self.commit("task.fake", "n1\n")

        def listed(*args: str, **env) -> list[str]:
            return [l.split()[0] for l in self.run_tests("list", *args, **env).stdout.splitlines()[:-1]]
        self.assertEqual(listed("--not", "very-slow"), [])  # no runs yet: every test new, so very-slow
        self.assertEqual(listed("--task", ECHO_TESTS_NOT="very-slow"), ["fake:n1"])  # but its own task runs it
        r = self.run_tests("run", "--task", FAKE_SECONDS="n1=20")  # new: the very-slow limit; measured very-slow
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("new test fake:n1: very-slow (20.00s, median of 1)", r.stdout)
        self.assertEqual(listed("--task"), ["fake:n1"])  # the task's own tests: every speed
        self.assertEqual(listed(ECHO_TESTS_NOT="very-slow"), [])  # every other run skips it (b1: still new)
        self.assertEqual(listed("--not", "slow", "--not", "very-slow"), [])

    def test_named_ids_are_the_tasks_own_for_speed_exclusions_but_measured_slow_stays_out(self):
        """Ordinary named filters are unchanged; --own gives the preserved merge selection the task test's first
        run (unmeasured is not hidden by very-slow) while a measured slow test is still excluded."""
        self.commit("more.fake", "t1\nt2\n")
        r = self.run_tests("run", "--id", "fake:t2", FAKE_SECONDS="t2=20")  # measured very-slow
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        listed = lambda *a, **env: [l.split()[0] for l in self.run_tests("list", *a, **env).stdout.splitlines()[:-1]]  # noqa: E731
        self.assertEqual(listed("--id", "fake:t1", ECHO_TESTS_NOT="slow,very-slow"), [])  # ordinary: hidden
        self.assertEqual(listed("--id", "fake:t1", "--tag", "very-slow"), ["fake:t1"])  # ordinary: still very-slow
        self.assertEqual(listed("--id", "fake:t1", "--own", ECHO_TESTS_NOT="slow,very-slow"), ["fake:t1"])  # first run
        self.assertEqual(listed("--id", "fake:t2", "--own", ECHO_TESTS_NOT="slow,very-slow"), [])  # measured slow out
        self.assertEqual(listed("--id", "fake:t1", "--own", ECHO_TESTS_NOT="very-slow"), ["fake:t1"])
        self.assertEqual(listed("--id", "fake:t2", "--own", ECHO_TESTS_NOT="very-slow"), [])

    def test_unmeasured_tests_a_selection_hides_are_said_and_measured_on_demand(self):
        self.commit("more.fake", "t1\n")  # a fresh clone: no runs, every test new
        r = self.run_tests("check", "--not", "very-slow")
        self.assertIn("2 unmeasured test(s) not selected (very-slow until their first run, e.g. fake:b1): "
                      "`python _echo/client/echo.py tests run --unmeasured` measures them", r.stdout)  # never silent
        self.assertIn("unmeasured test(s) not selected", self.run_tests("run", "--not", "very-slow").stdout)
        r = self.run_tests("run", "--unmeasured", "--not", "very-slow")  # a speed selection does not hide them
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[-1], "b1 t1")
        r = self.run_tests("check", "--not", "very-slow")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("unmeasured", r.stdout)

    def seed_owners(self) -> None:
        """The owner catalog as it ships: every test on main in base.json, committed and pushed."""
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "add", "_echo/data/tests/owners")
        git(self.repo, "commit", "-q", "-m", "owners base")
        git(self.repo, "push", "-q", "origin", "main")

    def test_a_task_editing_a_big_old_test_file_runs_only_its_new_tests(self):
        old = "".join(f"o{i}\n" for i in range(1, 9))
        self.commit("big.fake", old)
        self.seed_owners()
        git(self.repo, "switch", "-q", "-c", "task/t1")
        self.commit("big.fake", old + "n1\n")
        r = self.run_tests("run", "--task")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["n1"])  # not the file's eight old ones: base.json owns them
        r = self.run_tests("run", "--not", "slow", "--not", "very-slow", "--base", "main")  # a fast selection
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # the file's old tests are nobody's to add by file: unmeasured, they count as very-slow and are left out
        self.assertFalse([i for run in self.ran()[1:] for i in run.split() if i.startswith("o")])

    def test_a_chain_s_second_task_runs_the_first_task_s_tests_too(self):
        self.seed_owners()
        git(self.repo, "switch", "-q", "-c", "chain/c")
        git(self.repo, "switch", "-q", "-c", "task/1")
        self.commit("one.fake", "a1\n")
        r = self.run_tests("owners", "record", "--task", "1", "--chain", "chain/c", "--base", "chain/c")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        git(self.repo, "switch", "-q", "-c", "task/2")
        self.commit("two.fake", "a2\n")
        r = self.run_tests("run", "--task", "--base", "chain/c")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(" ".join(self.ran()).split()), ["a1", "a2"])  # task 1's a1 too, never b1

    def test_check_lists_the_tests_that_moved_on_the_branch(self):
        git(self.repo, "switch", "-q", "-c", "task/t1")
        self.commit("task.fake", "n1\n")
        self.assertEqual(self.run_tests("run", "--task").returncode, 0)  # fast: 0.1s
        for name in ("a.txt", "b.txt"):  # 2s twice: the median of 0.1s, 2s, 2s is medium
            self.commit(name)
            r = self.run_tests("run", "--task", FAKE_SECONDS="n1=2")
        self.assertIn("slower: fake:n1 moved from fast to medium", r.stdout)
        self.assertRegex(self.run_tests("check").stdout, r"tests that became slower on this branch .*\n"
                         r"  fake:n1: fast -> medium at [0-9a-f]{10}")

    def test_pr_needs_the_task_tests(self):
        git(self.repo, "switch", "-q", "-c", "task/t1")
        self.commit("task.fake", "n1\n")
        r = self.echo("pr", "open", "--title", "F")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("tests:check", r.stderr)
        self.assertIn("fake:n1: never", r.stderr)
        self.assertIn("tests run --task --base origin/main", r.stderr)
        self.assertNotIn("fake:b1", r.stderr)

        self.assertEqual(self.run_tests("run", "--task").returncode, 0)
        self.assertEqual(self.ran(), ["n1"])
        r = self.echo("pr", "open", "--title", "F")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("refs/heads/task/t1", git(self.origin, "ls-remote", "--heads", "."))

    def test_pr_lets_tests_excused_at_this_head_and_fork_point_only(self):
        git(self.repo, "switch", "-q", "-c", "task/t1")
        self.commit("task.fake", "n1\nn2\n")
        self.assertEqual(self.run_tests("run", "--task", FAKE_FAIL="n2").returncode, 1)
        head, start = git(self.repo, "rev-parse", "HEAD"), git(self.repo, "merge-base", "origin/main", "HEAD")

        def excusal(head: str, start: str) -> str:
            return json.dumps({"head": head, "start": start, "tests": {"fake:n2": "failed at the start too"}})

        r = self.echo("pr", "open", "--title", "F", ECHO_TESTS_EXCUSED=excusal("0" * 40, start))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("fake:n2: failed", r.stderr)
        self.assertIn("ECHO_TESTS_EXCUSED ignored", r.stderr)
        r = self.echo("pr", "open", "--title", "F", ECHO_TESTS_EXCUSED=excusal(head, head))  # another fork point
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("fake:n2: failed", r.stderr)

        r = self.echo("pr", "open", "--title", "F", ECHO_TESTS_EXCUSED=excusal(head, start))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("tests red before this branch's change, not its own (excused):\n"
                      "  fake:n2: failed; failed at the start too", r.stdout)
        self.assertIn("refs/heads/task/t1", git(self.origin, "ls-remote", "--heads", "."))

        self.commit("more.txt")  # a later HEAD: the excusal holds no more
        r = self.echo("pr", "open", "--title", "F", ECHO_TESTS_EXCUSED=excusal(head, start))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("  fake:n2: ", r.stderr)
        self.assertIn("ECHO_TESTS_EXCUSED ignored", r.stderr)

    def actuality(self, values: dict[str, float], branch: str = "main") -> None:
        path = self.journal() / "actuality.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        data[branch] = {"tests": {f"fake:{k}": v for k, v in values.items()}}
        path.write_text(json.dumps(data), encoding="utf-8")

    def actual(self, branch: str = "main") -> dict[str, float]:
        got = json.loads((self.journal() / "actuality.json").read_text(encoding="utf-8"))
        return {k[5:]: v for k, v in got.get(branch, {}).get("tests", {}).items()}

    def test_the_filler_runs_the_lowest_actuality_and_is_never_red(self):
        self.commit("more.fake", "t1\nt2\nt3\nt4\nt5\n")
        measured = {f"t{i}": 4.0 for i in range(2, 6)} | {"b1": 4.0}  # 4s each: in 10s two fit, a third must run
        self.assertEqual(self.run_tests("run", FAKE_SECONDS=",".join(f"{k}={v}" for k, v in measured.items()))
                         .returncode, 0)
        self.assertEqual(self.run_tests("run", "--fill").returncode, 2)  # no budget: nothing to fill
        self.commit("code.txt")
        self.actuality({"b1": 1.0, "t2": 0.2, "t3": 0.1, "t4": 0.9, "t5": 0.3})
        r = self.run_tests("run", "--id", "fake:t1", "--budget", "10", "--fill", FAKE_FAIL="t3", FAKE_FAIL_SHARED="t2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # the selected t1 passed; the filler never counts
        self.assertEqual(self.ran()[-4], "t1")
        self.assertEqual(sorted(self.ran()[-3].split()), ["t2", "t3", "t5"])  # the three lowest, shuffled
        self.assertEqual(sorted(self.ran()[-2:]), ["t2", "t3"])  # the failed ones again, each alone
        head = git(self.repo, "rev-parse", "HEAD")
        section = r.stdout[r.stdout.index(f"filler at {head}: "):].splitlines()
        self.assertEqual(section[0], f"filler at {head}: 3 ran, 2 to fix (never red)")
        verdicts = [i for i, line in enumerate(section) if line.startswith("budget: ")]  # one, after the filler
        self.assertEqual(len(re.findall(r"^budget: ", r.stdout, re.M)), 1, r.stdout)
        self.assertEqual(len(verdicts), 1, r.stdout)
        self.assertRegex(section.pop(verdicts[0]), r"^budget: [\d.]+s clean of 10s \+ [\d.]+s for the filler spent "
                                                   r"in [\d.]+s wall; .*; the filler's window included$")  # 3 > 2 fit
        self.assertEqual(sorted(section[1:]), ["  failed: fake:t3",
                                               "  order-dependent: fake:t2 (failed in the shuffled order, passed alone)"])
        self.assertEqual(self.actual(), {"b1": 1.0, "t1": 1.0, "t2": 1.0, "t3": 1.0, "t4": 0.9, "t5": 1.0})

    def test_skip_id_leaves_a_test_out_of_the_selection_and_the_filler(self):
        """A caller that judged a test already (matt-flow: a sibling's test red before the work's change) runs the
        rest without it: neither selected nor picked by the filler."""
        self.commit("more.fake", "t1\nt2\nt3\nt4\nt5\n")
        measured = {f"t{i}": 4.0 for i in range(2, 6)} | {"b1": 4.0}  # 4s each: in 10s two fit, a third must run
        self.assertEqual(self.run_tests("run", FAKE_SECONDS=",".join(f"{k}={v}" for k, v in measured.items()))
                         .returncode, 0)
        self.commit("code.txt")
        self.actuality({"b1": 1.0, "t2": 0.2, "t3": 0.1, "t4": 0.9, "t5": 0.3})
        report = self.tmp / "report.json"
        r = self.run_tests("run", "--id", "fake:t1", "--id", "fake:t2", "--skip-id", "fake:t2", "--report", str(report))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran()[-1], "t1")
        self.assertEqual(list(json.loads(report.read_text(encoding="utf-8"))), ["fake:t1"])
        r = self.run_tests("run", "--id", "fake:t1", "--budget", "10", "--fill", "--skip-id", "fake:t3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # t1 passed on this HEAD already: only the filler ran
        self.assertEqual(sorted(self.ran()[-1].split()), ["t2", "t4", "t5"])  # t3, the lowest, was skipped

    def test_a_filler_test_the_window_kills_keeps_its_actuality(self):
        self.commit("more.fake", "t1\nt2\nt3\nt4\n")
        self.assertEqual(self.run_tests("run", FAKE_SECONDS="b1=10,t2=1,t3=1,t4=1").returncode, 0)  # b1 never fits
        self.commit("code.txt")
        self.actuality({"t1": 1.0, "b1": 1.0, "t2": 0.5, "t3": 0.4, "t4": 0.3})
        r = self.run_tests("run", "--id", "fake:t1", "--budget", "5", "--fill", FAKE_SLEEP="t4=60")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # killed by the window: not over the budget
        self.assertIn(": 0 ran, 3 not run: the window ended (actuality kept) (never red)", r.stdout)
        self.assertEqual(self.actual(), {"t1": 1.0, "b1": 1.0, "t2": 0.5, "t3": 0.4, "t4": 0.3})
        self.assertIn("fake:t4  fast (1.00s, median of 1)  []  stale", self.run_tests("list").stdout)

    def test_actuality_per_branch_and_merges(self):
        self.commit("more.fake", "t1\nt2\n")
        git(self.repo, "checkout", "-q", "-b", "task/1")
        self.assertEqual(self.run_tests("run", "--id", "fake:t1", FAKE_FAIL="t1").returncode, 1)  # failed: finished
        listed = self.run_tests("list", "--branch", "task/1").stdout
        self.assertIn("fake:t1  new (no time yet)  []  failed, 1 run, actuality 1 on task/1", listed)
        self.assertIn("fake:t2  new (no time yet)  []  never, 0 runs, actuality 0 on task/1", listed)
        self.assertIn("fake:t1  new (no time yet)  []  failed, 1 run, actuality 0 on main", self.run_tests("list").stdout)

        r = self.run_tests("merged", "task/9", "--into", "main")  # a typo: no branch, no runs
        self.assertEqual(r.returncode, 1)
        self.assertIn("no branch task/9", r.stderr)
        git(self.repo, "branch", "chain")
        r = self.run_tests("merged", "task/1", "--into", "chain")
        self.assertIn("task/1 merged into chain: 1 test(s) run on it handed in", r.stdout)
        self.assertIn("(no decay: not the dev branch)", r.stdout)
        self.actuality({"t2": 0.8, "b1": 0.05}, branch="main")
        r = self.run_tests("merged", "chain", "--into", "main", "--conflicts")
        self.assertIn("2 test(s) that did not run on chain lost 0.2", r.stdout)
        got = json.loads(self.run_tests("list", "--json").stdout)
        self.assertEqual({t["id"]: t["actuality"] for t in got}, {"fake:b1": 0.0, "fake:t1": 1.0, "fake:t2": 0.6})
        self.run_tests("merged", "chain", "--into", "main")  # its runs were handed in: now everything decays
        self.assertEqual(self.actual(), {"t1": 0.9, "t2": 0.5, "b1": 0.0})

    def test_no_decay_hands_in_a_side_branch_s_runs_and_takes_nothing(self):
        self.commit("more.fake", "t1\nt2\n")
        git(self.repo, "checkout", "-q", "-b", "refresh/1")  # a tests refresh: runs on a branch of its own, no code
        self.assertEqual(self.run_tests("run", "--id", "fake:t1").returncode, 0)
        git(self.repo, "checkout", "-q", "main")
        self.actuality({"t2": 0.8, "b1": 0.05}, branch="main")
        r = self.run_tests("merged", "refresh/1", "--into", "main", "--no-decay")
        self.assertIn("refresh/1 merged into main: 1 test(s) run on it handed in", r.stdout)
        self.assertIn("(no decay: --no-decay)", r.stdout)
        self.assertEqual(self.actual(), {"t1": 1.0, "t2": 0.8, "b1": 0.05})  # t2 and b1 lost nothing

    def test_a_refresh_run_raises_what_it_ran_on_dev_and_never_picks_very_slow(self):
        """The commands of a tests-refresh task: on a branch of its own at dev's head, `run --task --fill` (nothing is
        the branch's own, so only the filler runs), then `merged --no-decay`."""
        self.commit("more.fake", "t1\nt2\nt3\n")
        seconds = "t1=1,t2=1,t3=20,b1=1"  # t3: measured very-slow by its first run
        self.assertEqual(self.run_tests("run", FAKE_SECONDS=seconds).returncode, 0)
        self.commit("code.txt")
        git(self.repo, "checkout", "-q", "-b", "refresh/1")
        self.actuality({"t1": 0.1, "t2": 0.2, "t3": 0.0, "b1": 0.9})
        before = len(self.ran())
        r = self.run_tests("run", "--task", "--base", "main", "--budget", "20", "--fill", FAKE_SECONDS=seconds)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = git(self.repo, "rev-parse", "HEAD")
        self.assertIn(f"filler at {head}: 3 ran, all passed (never red)", r.stdout)
        self.assertEqual(sorted(" ".join(self.ran()[before:]).split()), ["b1", "t1", "t2"])  # t3: very-slow, never
        git(self.repo, "checkout", "-q", "main")
        r = self.run_tests("merged", "refresh/1", "--into", "main", "--no-decay")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.actual(), {"t1": 1.0, "t2": 1.0, "b1": 1.0, "t3": 0.0})  # what it ran is up, nothing lost


class AdapterTests(TestsProject, TestCase):
    """Adapters are contributions to tests:adapters: echo's (tests-python, tests-dotnet) and the project's own."""

    def test_a_projects_own_adapter_is_found_and_its_tests_listed(self):
        self.local(adapters={"own": "fake:own"}, files={"own.own": "o1\n"})
        self.assertIn("own:o1  new (no time yet)", self.run_tests("list").stdout)
        r = self.run_tests("run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.ran(), ["b1", "o1"])  # one call per adapter

    def test_a_name_contributed_twice_is_an_error_naming_both(self):
        unit = local_unit(ADAPTERS)
        unit["contrib"]["tests:adapters"].append({"id": "fake2", "value": {"name": "fake", "command": "fake"}})
        self.write("_echo/local/unit.json", json.dumps(unit, indent=1))
        git(self.repo, "commit", "-qam", "two")
        r = self.run_tests("list")
        self.assertEqual(r.returncode, 1)
        self.assertIn("adapter fake: local:fake and local:fake2: one name, one adapter", r.stderr)

    def check_of(self, source: str) -> subprocess.CompletedProcess:
        self.local(adapters={"bad": "contract:adapter"}, files={"_echo/local/src/contract.py": source})
        return self.run_tests("adapter", "bad")

    def test_adapter_check_passes_an_adapter_that_answers_its_contract(self):
        r = self.run_tests("adapter", "fake")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("adapter fake (local:fake): list 1 test(s), run b1: the contract holds", r.stdout)
        self.assertEqual(self.ran(), ["b1"])

    def test_adapter_check_passes_an_adapter_with_no_test_yet(self):
        r = self.check_of(adapter_source("json.dumps([])"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("adapter bad (local:bad): list 0 test(s): the contract holds", r.stdout)

    def test_adapter_check_accepts_an_incomplete_listing_object_and_names_its_reason(self):
        listing = ('json.dumps({"tests": [{"id": "d", "file": "base.fake"}], '
                   '"incomplete": "module did not import"})')
        r = self.check_of(adapter_source(listing))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("adapter bad (local:bad): list 1 test(s), incomplete: module did not import, run d: "
                      "the contract holds", r.stdout)

    def test_adapter_check_names_a_path_that_is_not_repo_relative(self):
        """`--task` and lint match `file` against `git diff --name-only`: a path that only looks right never does."""
        for bad in ("C:/a/b.py", "tests\\sub\\test_x.py", "./tests/test_x.py", "tests//test_x.py"):
            r = self.check_of(adapter_printing(json.dumps([{"id": "d", "file": bad}])))
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn("is not repo-relative with forward slashes", r.stderr)

    def test_adapter_check_names_what_breaks_the_contract(self):
        for listing, report, said in (
                ("'hello'", GOOD_REPORT, "list: stdout is not JSON"),
                ('json.dumps([{"file": "base.fake"}])', GOOD_REPORT, "list: item 0 has no id"),
                ('json.dumps([{"id": "d", "file": "missing.fake"}])', GOOD_REPORT, "list: d: no such file: missing.fake"),
                ('json.dumps([{"id": "d", "file": "base.fake"}, {"id": "d", "file": "base.fake"}])', GOOD_REPORT,
                 "list: id d is listed 2 times"),
                ('json.dumps({"tests": []})', GOOD_REPORT, "list: JSON object without an incomplete reason"),
                (GOOD_LIST, "'not json'", "run d: the report is not JSON"),
                (GOOD_LIST, "json.dumps({})", "run d: the report has no result for the id it was given"),
                (GOOD_LIST, 'json.dumps({"d": {"result": "passed"}})', "run d: no seconds (a number)")):
            r = self.check_of(adapter_source(listing, report))
            self.assertEqual(r.returncode, 1, said)
            self.assertIn(f"adapter bad (local:bad): {said}", r.stderr)

    def test_adapter_check_names_an_adapter_that_is_not_there(self):
        r = self.run_tests("adapter", "nothing")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no adapter nothing in tests:adapters (there: fake)", r.stderr)
