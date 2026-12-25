"""echo test: one runner for the plain command and the tests:adapters faces (--list, --run) over a small source tree
(the core under test + a bundle with a passing, a failing and a broken test module + a bundle that requires it)."""
import io
import json
import os
import shutil
import stat
import time
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from echo import testkit, testing, trees
from echo.errors import EchoError
from echo.host import common_dir, remove_tree
from echo.testkit import TestCase, under_test

GOOD = "import unittest\n\nclass Good(unittest.TestCase):\n    def test_one(self):\n        pass\n\n" \
       "    def test_two(self):\n        pass\n"
BAD = "import unittest\n\nclass Bad(unittest.TestCase):\n    def test_fails(self):\n        self.fail('no')\n\n" \
      "    def test_passes(self):\n        pass\n"


def unit(name, requires=()):
    return json.dumps({"name": name, "description": f"{name}.", "api": 1, "requires": {r: ">=1" for r in requires}})


class TestingTests(TestCase):
    def setUp(self):
        self.tmp = self.temp_root()
        self.p = p = self.project(units=[])
        doc, builds = under_test()
        core = trees.installed("core", doc["core"], [builds])
        shutil.copytree(core.path / "py" / "echo", p.root / "core" / "src")
        shutil.copyfile(core.path / "unit.json", p.root / "core" / "unit.json")
        p.write("bundles/a/unit.json", unit("a"))
        p.write("bundles/a/tests/test_good.py", GOOD)
        p.write("bundles/b/unit.json", unit("b", ["a"]))
        p.write("bundles/b/tests/test_bad.py", BAD)
        p.write("bundles/b/tests/test_broken.py", "import no_such_module\n")
        p.write("bundles/c/unit.json", unit("c"))

    def face(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = testing.run_tree(self.p.root, common_dir(self.p.root), list(argv))
        return code, out.getvalue()

    def jobs(self, cores: int | None, slots: None | int | str = None) -> int:
        env = {testing.SLOTS_ENV: None if slots is None else str(slots)}
        with mock.patch.object(testing.os, "cpu_count", return_value=cores), testkit.environ(env):
            return testing.jobs()

    def test_jobs_share_the_cores_over_the_slots_a_run_is_split_over(self):
        for cores, slots, want in ((16, None, 16), (16, 0, 16), (16, 4, 3), (64, None, 16), (64, 4, 12),
                                   (2, 4, 1), (None, 1, 2), (16, "bad", 16)):
            with self.subTest(cores=cores, slots=slots):
                self.assertEqual(self.jobs(cores, slots), want)

    def test_a_run_sizes_its_processes_by_the_machine_and_borrowed_slots(self):
        groups = [f"a/test_x.G{i}.test_1" for i in range(5)]
        seen = []

        class FakePool:
            def __init__(self, max_workers=0, **kwargs):
                seen.append(max_workers)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def map(self, fn, items):
                return [fn(item) for item in items]

        tree = object.__new__(testing.Tree)
        tree.found = {"a": object()}
        tree.run_part = lambda unit, ids: ({f"{unit}/{i}": {"result": "passed"} for i in ids}, "", {})
        for slots, cores, want in ((None, 16, 5), (4, 16, 3), (4, 2, 1)):
            seen.clear()
            env = {testing.SLOTS_ENV: None if slots is None else str(slots)}
            with mock.patch.object(testing, "ThreadPoolExecutor", FakePool), \
                    mock.patch.object(testing.os, "cpu_count", return_value=cores), testkit.environ(env):
                results, _, _ = tree.run(groups)
            self.assertEqual((seen, len(results)), ([want], len(groups)), (slots, cores))

    def test_list_names_each_test_by_its_unit_with_its_group(self):
        code, out = self.face("--list", "a")
        self.assertEqual(code, 0)
        got = {t["id"]: t for t in json.loads(out)}
        self.assertEqual(sorted(got), ["a/alone", "a/test_good.Good.test_one", "a/test_good.Good.test_two",
                                       "b/alone", "b/test_bad.Bad.test_fails", "b/test_bad.Bad.test_passes",
                                       "b/test_broken"])  # b requires a; c does not
        self.assertEqual(got["a/test_good.Good.test_one"]["file"], "bundles/a/tests/test_good.py")
        self.assertEqual(got["a/test_good.Good.test_one"]["group"], "a/test_good.Good")
        self.assertEqual(got["a/alone"]["file"], "bundles/a/unit.json")
        self.assertNotIn("group", got["a/alone"])
        self.assertEqual(len(json.loads(self.face("--list")[1])), 9)  # every unit, core's alone included
        with self.assertRaisesRegex(EchoError, "no unit zz"):
            self.face("--list", "zz")

    def test_a_root_not_in_its_resolved_form_lists_the_same_files(self):
        # a root reached by another spelling (`..`, a link, a Windows 8.3 short name) is still the files' root
        root = self.p.root / "bundles" / ".."
        self.assertNotEqual(root, root.resolve())
        listed = testing.Tree(root, common_dir(self.p.root)).list(["c"])
        self.assertEqual([(t["id"], t["file"]) for t in listed], [("c/alone", "bundles/c/unit.json")])

    def test_discovery_failures_are_marked_incomplete_but_ordinary_skips_are_complete(self):
        self.p.write("bundles/b/tests/test_skipmod.py", "import unittest\nraise unittest.SkipTest('optional dep')\n")
        self.p.write("bundles/b/tests/test_skip_method.py",
                     "import unittest\n\nclass S(unittest.TestCase):\n    @unittest.skip('later')\n"
                     "    def test_skipped(self): pass\n")
        code, out = self.face("--list", "b")
        self.assertEqual(code, 0)
        got = {t["id"]: t for t in json.loads(out)}
        self.assertEqual(got["b/test_broken"]["incomplete"], "module did not import")
        skip = got["b/unittest.loader.ModuleSkipped.test_skipmod"]
        self.assertEqual(skip["incomplete"], "module skipped at import")
        self.assertNotIn("incomplete", got["b/test_skip_method.S.test_skipped"])
        code, out = self.face("b")
        self.assertEqual(code, 1)
        self.assertIn("  b/test_broken", out)

    def test_run_writes_the_adapters_report(self):
        ids = ["b/test_bad.Bad.test_passes", "a/alone", "b/test_bad.Bad.test_fails", "b/test_broken",
               "a/test_good.Good.test_one"]
        (self.tmp / "ids").write_text("\n".join(ids), encoding="utf-8")
        code, out = self.face("--run", str(self.tmp / "ids"), str(self.tmp / "report.json"))
        self.assertEqual(code, 0)
        report = json.loads((self.tmp / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([k for k in report if not k.startswith("$")], ids)
        self.assertEqual({i: report[i]["result"] for i in ids},
                         {"b/test_bad.Bad.test_passes": "passed", "a/alone": "passed",
                          "b/test_bad.Bad.test_fails": "failed", "b/test_broken": "failed",
                          "a/test_good.Good.test_one": "passed"})
        self.assertIs(report["$ordered"], True)
        self.assertEqual(sorted(report["$groups"]), ["a/test_good.Good", "b/test_bad.Bad", "b/test_broken"])
        self.assertIn("no_such_module", out)
        self.assertIn("AssertionError: no", out)
        with self.assertRaisesRegex(EchoError, "no test a"):
            (self.tmp / "ids").write_text("a\n", encoding="utf-8")
            self.face("--run", str(self.tmp / "ids"), str(self.tmp / "report.json"))

    def test_the_command_runs_the_same_tests_and_fails_on_one(self):
        code, out = self.face("a")
        self.assertEqual(code, 1)
        self.assertIn("a: 3 test(s), OK", out)
        self.assertIn("b: 4 test(s), FAILED 2", out)
        self.assertIn("  b/test_bad.Bad.test_fails", out)
        self.assertIn("  b/test_broken", out)
        code, out = self.face("c")
        self.assertEqual((code, out.strip().splitlines()[-1]), (0, "test: 1 unit(s) ok"))

    def test_a_run_sweeps_old_testkit_temp_roots_before_the_tests(self):
        base = self.tmp / "temp"
        base.mkdir()
        old, fresh = base / (testkit.TEMP_PREFIX + "old"), base / (testkit.TEMP_PREFIX + "fresh")
        for d in (old, fresh):
            d.mkdir()
        old_time = time.time() - testkit.TEMP_MAX_AGE - 60
        os.utime(old, (old_time, old_time))
        ids = self.tmp / "ids"
        ids.write_text("a/alone", encoding="utf-8")
        sweep = testkit.sweep_temp_dirs
        with mock.patch.object(testkit, "sweep_temp_dirs", lambda: sweep(base)):
            code, out = self.face("--run", str(ids), str(self.tmp / "report.json"))
        self.assertEqual(code, 0, out)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())


class TempRootTests(TestCase):
    """The temporary roots testkit hands out, and the sweep of old ones a run leaves behind."""
    tags = ("cpu-low", "disk-low")

    def old_time(self) -> float:
        return time.time() - testkit.TEMP_MAX_AGE - 60

    def test_temp_root_is_named_for_testkit_and_removed_with_read_only_git_pack_files(self):
        root = self.temp_root()
        self.assertTrue(root.is_dir())
        self.assertTrue(root.name.startswith(testkit.TEMP_PREFIX))
        pack = root / ".git" / "objects" / "pack" / "pack-abc.pack"
        pack.parent.mkdir(parents=True)
        pack.write_bytes(b"PACK")
        idx = pack.with_suffix(".idx")
        idx.write_bytes(b"IDX")
        for f in (pack, idx):
            os.chmod(f, stat.S_IREAD)
        remove_tree(root)
        self.assertFalse(root.exists())

    def test_sweep_removes_an_old_testkit_root_with_read_only_git_pack_files(self):
        base = self.temp_root()
        old = base / (testkit.TEMP_PREFIX + "old")
        pack = old / ".git" / "objects" / "pack" / "pack-abc.pack"
        pack.parent.mkdir(parents=True)
        pack.write_bytes(b"PACK")
        os.chmod(pack, stat.S_IREAD)
        old_time = self.old_time()
        os.utime(old, (old_time, old_time))
        self.assertEqual(testkit.sweep_temp_dirs(base), 1)
        self.assertFalse(old.exists())

    def test_a_dir_younger_than_a_day_survives_the_sweep(self):
        base = self.temp_root()
        fresh = base / (testkit.TEMP_PREFIX + "fresh")
        fresh.mkdir()
        self.assertEqual(testkit.sweep_temp_dirs(base), 0)
        self.assertTrue(fresh.exists())

    def test_a_dir_without_the_prefix_survives_the_sweep(self):
        base = self.temp_root()
        foreign = base / "other-old"
        foreign.mkdir()
        old_time = self.old_time()
        os.utime(foreign, (old_time, old_time))
        self.assertEqual(testkit.sweep_temp_dirs(base), 0)
        self.assertTrue(foreign.exists())

    def test_sweep_removes_an_old_legacy_tests_fixture_with_the_clone_layout(self):
        base = self.temp_root()
        old, fresh, unrelated = (base / "echo-tests-old", base / "echo-tests-fresh",
                                 base / "echo-tests-unrelated")
        for d in (old, fresh):
            (d / "origin.git").mkdir(parents=True)
            (d / "project").mkdir()
        unrelated.mkdir()
        (unrelated / "notes.txt").write_text("x", encoding="utf-8")
        old_time = self.old_time()
        for d in (old, unrelated):
            os.utime(d, (old_time, old_time))
        self.assertEqual(testkit.sweep_temp_dirs(base), 1)
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertTrue(unrelated.exists())

    def test_a_locked_file_does_not_fail_the_sweep(self):
        base = self.temp_root()
        locked, other = base / (testkit.TEMP_PREFIX + "locked"), base / (testkit.TEMP_PREFIX + "other")
        for d in (locked, other):
            d.mkdir()
            (d / "held.txt").write_text("x", encoding="utf-8")
        old_time = self.old_time()
        for d in (locked, other):
            os.utime(d, (old_time, old_time))
        real = testkit.remove_tree

        def fail_locked(path):
            if Path(path) == locked:
                raise PermissionError(13, "held by another process")
            real(path)

        with mock.patch.object(testkit, "remove_tree", fail_locked):
            self.assertEqual(testkit.sweep_temp_dirs(base), 1)
        self.assertTrue(locked.exists())
        self.assertFalse(other.exists())

    def test_temp_root_teardown_leaves_a_locked_root_for_the_sweep(self):
        case = TestCase()
        with mock.patch.object(testkit, "remove_tree", side_effect=PermissionError(13, "held by another process")):
            root = case.temp_root()
            case.doCleanups()
        self.assertTrue(root.exists())
        testkit.cleanup_temp_root(root)
        self.assertFalse(root.exists())

    def test_a_partially_deleted_legacy_root_is_removed_by_the_next_sweep(self):
        base = self.temp_root()
        legacy = base / "echo-tests-partial"
        (legacy / "origin.git").mkdir(parents=True)
        (legacy / "project").mkdir()
        (legacy / "project" / "held.txt").write_text("x", encoding="utf-8")
        old_time = self.old_time()
        os.utime(legacy, (old_time, old_time))
        real = testkit.remove_tree

        def partial(path):
            real(Path(path) / "origin.git")
            raise PermissionError(13, "held by another process")

        with mock.patch.object(testkit, "remove_tree", partial):
            self.assertEqual(testkit.sweep_temp_dirs(base), 0)
        claimed = list(base.glob(testkit.TEMP_PREFIX + "*"))
        self.assertEqual(len(claimed), 1)
        self.assertTrue((claimed[0] / "project").is_dir())
        self.assertFalse((claimed[0] / "origin.git").exists())
        self.assertEqual(testkit.sweep_temp_dirs(base), 1)
        self.assertFalse(claimed[0].exists())

    def test_a_failed_probe_of_a_legacy_root_does_not_stop_other_roots(self):
        base = self.temp_root()
        blocked = base / "echo-tests-blocked"
        (blocked / "origin.git").mkdir(parents=True)
        (blocked / "project").mkdir()
        other = base / (testkit.TEMP_PREFIX + "other")
        other.mkdir()
        old_time = self.old_time()
        for d in (blocked, other):
            os.utime(d, (old_time, old_time))
        real = Path.is_dir

        def denied(self, *args, **kwargs):
            if self == blocked / "origin.git":
                raise PermissionError(13, "access denied")
            return real(self, *args, **kwargs)

        with mock.patch.object(Path, "is_dir", denied):
            self.assertEqual(testkit.sweep_temp_dirs(base), 1)
        self.assertTrue(blocked.exists())
        self.assertFalse(other.exists())
