"""The owner catalog (`tests owners`, the tests bundle) and its record at the work's hand-in (matt-flow).

The catalog runs in-process on a small git repo with a list-only adapter: no echo install, no echo subprocess."""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import git
from tests.test_mattflow import load_flow
from tests.test_tests import SOURCE, configure, script

# Lists `ID` lines of the *.fake files in the repo root; it is never asked to run.
LISTER = """import json
from pathlib import Path
print(json.dumps([{"id": l.split()[0], "file": p.name} for p in sorted(Path().glob("*.fake"))
                  for l in p.read_text().splitlines() if l.strip()]))
"""
# An adapter as bare as it gets: one id and its file; a run would leave the file `ran`.
BARE = """import json, sys
if sys.argv[1] == "list":
    print(json.dumps([{"id": "d", "file": "bare.txt"}]))
else:
    open("ran", "w").close()
"""


def git_status(repo: Path) -> str:
    """The tracked files' changes, staged or not."""
    return subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
                          capture_output=True, text=True).stdout.strip()


@contextlib.contextmanager
def env_set(**values: str):
    """Set variables for the block and put only them back. `mock.patch.dict(os.environ, ...)` restores by clearing
    the whole environment, which on Windows drops a variable that is set to the empty string (GIT_CONFIG_VALUE_0 is
    one here): every git subprocess after it dies with `missing config value GIT_CONFIG_VALUE_0`."""
    old = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class OwnersCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """One committed project with one test, fake:b1; each test copies it. The script's bundle includes pr, whose
        scripts lie next to it once installed: here they come from pr's sources."""
        for patch in (mock.patch.object(sys, "path", [str(SOURCE / "bundles/pr/files/scripts"), *sys.path]),
                      mock.patch.dict(sys.modules)):
            patch.start()
            cls.addClassCleanup(patch.stop)
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.template = Path(tmp.name).resolve() / "repo"
        (cls.template / "echo-adapters").mkdir(parents=True)
        git(cls.template, "init", "-q", "-b", "main")
        configure(cls.template)
        (cls.template / "echo-adapters/fake.py").write_text(LISTER, encoding="utf-8")
        (cls.template / "base.fake").write_text("b1\n", encoding="utf-8")
        git(cls.template, "add", "-A")
        git(cls.template, "commit", "-q", "-m", "project")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve() / "repo"
        shutil.copytree(self.template, self.repo)
        echo = self.repo / "_echo"
        for patch in [mock.patch.object(script, name, value) for name, value in (
                ("ROOT", self.repo), ("ECHO", echo), ("OWNERS", echo / "tests/owners"),
                ("ADAPTERS", echo / "scripts/test-adapters"), ("SETTINGS", {}))]:
            patch.start()
            self.addCleanup(patch.stop)
        task_env = env_set(ECHO_PR_BASE="main")  # a task's branch starts from main
        task_env.__enter__()
        self.addCleanup(task_env.__exit__, None, None, None)

    def run_tests(self, *args: str) -> types.SimpleNamespace:
        """`tests ARGS` in-process: its exit code, stdout and stderr."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = script.main(list(args))
        return types.SimpleNamespace(returncode=code, stdout=out.getvalue(), stderr=err.getvalue())

    def write(self, name: str, text: str) -> None:
        (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
        (self.repo / name).write_text(text, encoding="utf-8")

    def commit(self, name: str, text: str) -> None:
        self.write(name, text)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def owners_file(self, name: str) -> dict:
        return json.loads((self.repo / f"_echo/tests/owners/{name}.json").read_text(encoding="utf-8"))

    def head(self) -> tuple[str, list[str]]:
        """HEAD's subject and the files it changed."""
        out = subprocess.run(["git", "-C", str(self.repo), "show", "--name-only", "--format=%s", "HEAD"],
                             capture_output=True, text=True).stdout.split("\n")
        return out[0], [l for l in out[1:] if l]

    def seed_owners(self) -> None:
        """The catalog as it ships: every test there before it in base.json, committed on main; then a task's branch."""
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("owners: 1 test(s) into _echo/tests/owners/base.json", r.stdout)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        git(self.repo, "add", "_echo/tests/owners/base.json")
        git(self.repo, "commit", "-q", "-m", "owners base")
        git(self.repo, "switch", "-q", "-c", "work")

    def record(self, task: str, *args: str) -> types.SimpleNamespace:
        r = self.run_tests("owners", "record", "--task", task, *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_without_base_json_record_refuses_and_writes_nothing(self):
        """Every test would be the first task's: the catalog starts with base.json, on the dev branch."""
        r = self.run_tests("owners", "record", "--task", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn("owners base` on the dev branch", r.stderr)
        self.assertFalse((self.repo / "_echo/tests/owners").exists())
        self.assertIn("no owner catalog in _echo/tests/owners/ yet", self.run_tests("owners").stderr)

    def test_without_base_json_task_is_the_old_file_rule_and_says_so(self):
        """Refusing would stop every project without a catalog at its PR check: --task falls back to the files the
        branch changed (task 50's case with it), never silently; seeded, the line goes."""
        git(self.repo, "switch", "-q", "-c", "t")
        self.commit("base.fake", "b1\nn1\n")
        r = self.run_tests("list", "--task", "--json", "--branch", "main")
        self.assertEqual(sorted(t["id"] for t in json.loads(r.stdout)), ["fake:b1", "fake:n1"])
        self.assertIn("no owner catalog (_echo/tests/owners/base.json): --task takes the tests in the files the branch "
                      "changed, the old rule; `python _echo/echo.py run tests owners base` on the dev branch", r.stderr)
        self.assertIn("no owner catalog", self.run_tests("check", "--task").stderr)  # nothing runs: the lister can't
        git(self.repo, "switch", "-q", "main")
        self.seed_owners()
        self.assertNotIn("no owner catalog", self.run_tests("list", "--task", "--json", "--branch", "main").stderr)

    def test_without_a_base_to_compare_with_record_refuses(self):
        """A new test is told from an unowned one by the branch's base: no base, no telling them."""
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        with env_set(ECHO_PR_BASE="no-such-branch"):
            r = self.run_tests("owners", "record", "--task", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no base to compare the branch with", r.stderr)
        self.assertFalse((self.repo / "_echo/tests/owners/7.json").exists())

    def test_new_tests_go_to_the_task_s_file_committed_by_echo(self):
        self.seed_owners()
        self.commit("more.fake", "t1\nt2\n")
        self.record("7", "--chain", "chain/x", "--area", "api", "--area", "db")
        self.assertEqual(self.owners_file("7"), {"task": 7, "chain": "chain/x", "areas": ["api", "db"],
                                                 "tests": ["fake:t1", "fake:t2"]})
        self.assertEqual(self.head(), ("#7 tests: owner of 2 new test(s)", ["_echo/tests/owners/7.json"]))
        self.assertEqual(git_status(self.repo), "")
        self.assertIn("no new test on this branch", self.record("7").stdout)
        self.commit("more.fake", "t1\nt2\nt3\n")  # the work came back and added one
        self.write("half.txt", "not the agent's commit to make\n")
        r = self.record("7", "--area", "ui")  # a later call with less: the chain and areas it had stay
        self.assertIn("owners: 1 new test(s) of #7 in _echo/tests/owners/7.json, committed: fake:t3", r.stdout)
        self.assertEqual(self.owners_file("7"), {"task": 7, "chain": "chain/x", "areas": ["api", "db", "ui"],
                                                 "tests": ["fake:t1", "fake:t2", "fake:t3"]})
        self.assertEqual(self.head(), ("#7 tests: owner of 1 new test(s)",  # only the newer id
                                       ["_echo/tests/owners/7.json"]))  # only the catalog's file
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})

    def test_another_task_writes_its_own_file_and_a_renamed_test_is_new(self):
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        self.record("7", "--chain", "chain/x")
        self.commit("more.fake", "t1b\n")  # renamed
        self.commit("other.fake", "o1\n")
        self.record("8", "--chain", "chain/y")
        self.assertEqual(self.owners_file("8")["tests"], ["fake:o1", "fake:t1b"])
        self.assertEqual(self.owners_file("7")["tests"], ["fake:t1"])  # the old id stays where it was

    def test_two_tasks_in_parallel_merge_without_a_conflict(self):
        """Each task writes only its own file: two branches from the same dev both record, both merge cleanly."""
        self.seed_owners()
        for task, name in (("7", "x"), ("8", "y")):
            git(self.repo, "switch", "-q", "-c", f"task/{task}", "main")
            self.commit(f"{name}.fake", f"{name}1\n{name}2\n")
            self.record(task, "--chain", f"chain/{name}")
        git(self.repo, "switch", "-q", "main")
        for branch in ("task/7", "task/8"):
            r = subprocess.run(["git", "-C", str(self.repo), "merge", "-q", "--no-edit", branch], capture_output=True,
                               text=True)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.owners_file("7")["tests"], self.owners_file("8")["tests"]),
                         (["fake:x1", "fake:x2"], ["fake:y1", "fake:y2"]))
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        self.assertEqual(self.run_tests("owners").stdout.splitlines()[-1], "5 tests")  # base's one and two of each task

    def test_a_test_from_outside_the_branch_s_files_is_never_the_task_s(self):
        """Task A's record failed (a note, never red) and A merged into the chain: B's hand-in on the same chain does
        not take A's tests, it names them, unowned, until `owners base` takes them."""
        self.seed_owners()
        git(self.repo, "switch", "-q", "-c", "chain/c", "main")
        git(self.repo, "switch", "-q", "-c", "task/1")
        self.commit("a.fake", "a1\na2\n")  # no record: it failed
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        git(self.repo, "switch", "-q", "-c", "task/2")
        self.commit("n.fake", "n1\n")
        with env_set(ECHO_PR_BASE="chain/c"):
            r = self.record("2", "--chain", "chain/c")
        self.assertEqual(self.owners_file("2")["tests"], ["fake:n1"])
        unowned = [l for l in r.stdout.splitlines() if l.startswith(script.UNOWNED)]
        self.assertEqual(len(unowned), 1, r.stdout)
        self.assertIn("2 test(s) in no catalog file and in no file this branch changed, so not #2's: fake:a1, fake:a2",
                      unowned[0])
        self.assertIn("owners: 2 test(s) into _echo/tests/owners/base.json", self.run_tests("owners", "base").stdout)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:a1", "fake:a2", "fake:b1"]})

    def task_ids(self, base: str) -> list[str]:
        """`list --task` with the base BASE (ECHO_PR_BASE, as the workflow gives it): the ids."""
        with env_set(ECHO_PR_BASE=base):
            r = self.run_tests("list", "--task", "--json", "--branch", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return sorted(t["id"] for t in json.loads(r.stdout))

    def chain_with_a_recorded_task(self) -> None:
        """chain/c from main; its task 1 added a1, recorded to it, merged into chain/c; task/2 starts from chain/c."""
        self.seed_owners()
        git(self.repo, "switch", "-q", "-c", "chain/c", "main")
        git(self.repo, "switch", "-q", "-c", "task/1")
        self.commit("a.fake", "a1\n")
        with env_set(ECHO_PR_BASE="chain/c"):
            self.record("1", "--chain", "chain/c")
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        git(self.repo, "switch", "-q", "-c", "task/2")

    def test_task_is_the_chain_s_tests_and_its_new_ones_never_a_file_it_only_edited(self):
        """#50: an edit in the file of base.json's b1 does not make b1 the task's; the chain's a1 (task 1's) and the
        task's new n1, recorded or not yet, are its tests."""
        self.chain_with_a_recorded_task()
        self.commit("base.fake", "b1\nn1\n")
        self.assertEqual(self.task_ids("chain/c"), ["fake:a1", "fake:n1"])  # n1: not recorded yet, the task's still
        with env_set(ECHO_PR_BASE="chain/c"):
            self.record("2", "--chain", "chain/c")
        self.assertEqual(self.owners_file("2")["tests"], ["fake:n1"])
        self.assertEqual(self.task_ids("chain/c"), ["fake:a1", "fake:n1"])  # recorded: the same

    def test_the_chain_s_hand_in_takes_every_task_s_tests_and_another_chain_none(self):
        self.chain_with_a_recorded_task()
        self.commit("n.fake", "n1\n")
        with env_set(ECHO_PR_BASE="chain/c"):
            self.record("2", "--chain", "chain/c")
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/2")
        self.assertEqual(self.task_ids("main"), ["fake:a1", "fake:n1"])  # the chain against dev: both tasks'
        git(self.repo, "switch", "-q", "-c", "chain/d", "main")
        self.commit("base.fake", "b1\nd1\n")
        self.assertEqual(self.task_ids("main"), ["fake:d1"])  # its new test only: no other chain's, no base's

    def test_an_adapter_that_only_lists_ids_and_files_is_enough(self):
        """Nothing is read from test code and nothing runs: `list` with an id and a file per test is all it takes."""
        self.seed_owners()
        self.commit("bare.txt", "d\n")
        self.commit("echo-adapters/bare.py", BARE)
        self.record("9")
        self.assertEqual(self.owners_file("9")["tests"], ["bare:d"])
        self.assertFalse((self.repo / "ran").exists())

    def test_owners_reads_by_task_chain_and_area(self):
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        self.record("7", "--chain", "chain/x", "--area", "api")
        self.commit("other.fake", "o1\n")
        self.record("8", "--chain", "chain/y")
        out = self.run_tests("owners").stdout.splitlines()
        self.assertEqual(out, ["fake:b1  base", "fake:o1  #8  chain/y  -", "fake:t1  #7  chain/x  api", "3 tests"])
        ids = lambda *a: [r["id"] for r in json.loads(self.run_tests("owners", "--json", *a).stdout)]  # noqa: E731
        self.assertEqual(ids("--task", "8"), ["fake:o1"])
        self.assertEqual(ids("--chain", "x"), ["fake:t1"])  # the short name too
        self.assertEqual(ids("--chain", "chain/y"), ["fake:o1"])
        self.assertEqual(ids("--area", "api"), ["fake:t1"])
        self.assertEqual(ids("--area", "api", "--task", "8"), [])
        (base,) = [r for r in json.loads(self.run_tests("owners", "--json").stdout) if r["id"] == "fake:b1"]
        self.assertEqual(base, {"id": "fake:b1", "task": None, "chain": None, "areas": []})

    def test_a_torn_catalog_file_is_named(self):
        self.seed_owners()
        self.write("_echo/tests/owners/9.json", "<<<<<<< HEAD\n")
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 1)
        self.assertIn("_echo/tests/owners/9.json: not JSON", r.stderr)

    def listed(self, *args: str) -> list[str]:
        r = self.run_tests("list", *args, "--json", "--branch", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return sorted(t["id"] for t in json.loads(r.stdout))

    def test_perma_red_is_never_selected_but_as_the_task_s_own_or_named(self):
        """A perma red test failed outside the responsibility of whoever ran it: no selection and no filler takes
        it; the task that fixes it (--task) and a person naming it (--id) do."""
        self.seed_owners()
        self.commit("more.fake", "t1\nt2\n")
        r = self.run_tests("perma", "add", "fake:b1", "fake:t1", "--why", "failed in a filler")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("perma red: 2 test(s) in _echo/tests/perma_red.json; commit it", r.stdout)
        self.assertEqual(self.listed(), ["fake:t2"])
        self.assertEqual(self.listed("--id", "fake:b1"), ["fake:b1"])
        self.assertEqual(self.listed("--task"), ["fake:t1", "fake:t2"])  # the branch's new tests: its own
        rows = json.loads(self.run_tests("perma", "--json").stdout)
        self.assertEqual([(r["id"], r["file"], r["why"]) for r in rows],
                         [("fake:b1", "base.fake", "failed in a filler"), ("fake:t1", "more.fake", "failed in a filler")])
        speed = types.SimpleNamespace(name="fast")
        pool = [types.SimpleNamespace(id=i, speed=speed, problems=lambda: []) for i in ("fake:b1", "fake:t2")]
        self.assertEqual([t.id for t in script.filler_pool(pool, [], {"fake:b1"})], ["fake:t2"])
        self.assertIn("perma red: 1 test(s) cleared", self.run_tests("perma", "clear", "fake:b1").stdout)
        self.assertEqual(self.listed(), ["fake:b1", "fake:t2"])
        r = self.run_tests("perma", "add", "fake:zz", "--why", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:zz", r.stderr)

    def test_bound_tests_are_the_task_s_from_its_start_whoever_owned_them(self):
        """A task that fixes tests is given them: --task runs them though another task or base.json owns them."""
        self.seed_owners()
        r = self.run_tests("owners", "bind", "--task", "7", "--chain", "chain/r", "--id", "fake:b1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("7"), {"task": 7, "chain": "chain/r", "areas": [], "tests": ["fake:b1"]})
        self.assertEqual(self.head(), ("#7 tests: bound 1 test(s)", ["_echo/tests/owners/7.json"]))
        self.assertEqual(self.task_ids("main"), ["fake:b1"])
        self.assertIn("are #7's already", self.run_tests("owners", "bind", "--task", "7", "--id", "fake:b1").stdout)
        r = self.run_tests("owners", "bind", "--task", "7", "--id", "fake:zz")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:zz", r.stderr)

    def test_record_drops_deleted_tests_and_takes_the_task_s_out_of_perma_red(self):
        """On the task's branch: the dev branch loses the marks only with the chain's merge."""
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        self.run_tests("perma", "add", "fake:b1", "fake:t1", "--why", "x")
        git(self.repo, "add", "_echo/tests/perma_red.json")
        git(self.repo, "commit", "-q", "-m", "perma red")
        self.run_tests("owners", "bind", "--task", "7", "--id", "fake:b1")
        self.record("7")
        self.assertEqual(self.owners_file("7")["tests"], ["fake:b1", "fake:t1"])
        self.assertEqual(json.loads((self.repo / "_echo/tests/perma_red.json").read_text(encoding="utf-8")), {})
        self.assertEqual(self.head(), ("#7 tests: owner of 1 new test(s); 2 test(s) out of perma red",
                                       ["_echo/tests/owners/7.json", "_echo/tests/perma_red.json"]))
        self.commit("more.fake", "\n")  # the task deleted t1
        r = self.record("7")
        self.assertIn("owners: 1 deleted test(s) out of _echo/tests/owners/7.json, committed: fake:t1", r.stdout)
        self.assertEqual(self.owners_file("7")["tests"], ["fake:b1"])
        self.assertEqual(git_status(self.repo), "")


class RecordOwnersTests(unittest.TestCase):
    """At hand-in the work's new tests are recorded to it; a failure is a note, never red."""

    def setUp(self):
        self.flow = load_flow()
        self.asked, self.calls = [], []
        self.answer = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.flow.echo = lambda *a, **k: self.asked.append((a, k)) or self.answer
        self.flow.tasks = lambda *a: self.calls.append(a)
        self.flow.has_tests = lambda: True
        self.flow.bundle_version = lambda cwd, name: 18
        self.flow.chain_base = lambda cwd, chain: f"origin/{chain}"
        self.work = {"id": 7, "areas": ["api", "db"], "fields": {"chain": "chain/x"}, "sections": []}

    def record(self):
        self.flow.record_owners(self.work, Path("slot"))

    def test_the_task_its_chain_areas_and_base_go_to_the_record_in_its_slot(self):
        self.record()
        (args, kwargs), = self.asked
        self.assertEqual(args, ("tests", "owners", "record", "--task", "7", "--chain", "chain/x",
                                "--area", "api", "--area", "db"))
        self.assertEqual((kwargs["cwd"], kwargs["check"]), (Path("slot"), False))
        self.assertEqual(kwargs["env"], {"ECHO_PR_BASE": "origin/chain/x"})  # its files: changed since the chain's
        self.assertEqual(self.calls, [])  # nothing to say, nothing moved

    def test_a_failure_is_a_note_and_the_hand_in_goes_on(self):
        self.answer.returncode, self.answer.stderr = 1, "tests: no _echo/tests/owners/base.json: ..."
        self.record()
        (call,) = self.calls
        self.assertEqual(call[:3], ("section", "7", "owners"))
        self.assertIn("not your work to fix", call[3])
        self.assertTrue(call[3].endswith("no _echo/tests/owners/base.json: ..."))

    def test_tests_left_unowned_are_a_note_too(self):
        self.answer.stdout = "owners: 1 new test(s) of #7 in x, committed: fake:n1\nowners: unowned 2 test(s) ...\n"
        self.record()
        (call,) = self.calls
        self.assertEqual(call[:3], ("section", "7", "owners"))
        self.assertTrue(call[3].endswith("\nowners: unowned 2 test(s) ..."))

    def test_the_note_goes_when_a_later_hand_in_records(self):
        self.work["sections"] = [{"name": "owners"}]
        self.record()
        self.assertEqual(self.calls, [("section", "7", "owners", "--remove")])

    def test_without_the_tests_bundle_nothing_is_asked(self):
        self.flow.has_tests = lambda: False
        self.record()
        self.assertEqual((self.asked, self.calls), ([], []))

    def test_an_older_tests_bundle_is_a_precise_note_not_an_argparse_error(self):
        self.flow.bundle_version = lambda cwd, name: 17
        self.record()
        self.assertEqual(self.asked, [])
        (call,) = self.calls
        self.assertEqual(call[:3], ("section", "7", "owners"))
        self.assertIn("the tests bundle here is version 17, `tests owners` came with 18", call[3])

    def test_the_version_is_the_slot_s_installed_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp)
            self.assertIsNone(load_flow().bundle_version(slot, "tests"))  # no record: unknown, not refused
            (slot / "_echo").mkdir()
            (slot / "_echo/bundles.json").write_text(json.dumps({"tests": {"version": "17"}}), encoding="utf-8")
            self.assertEqual(load_flow().bundle_version(slot, "tests"), 17)


class BindTestsTests(unittest.TestCase):
    """A work task the plan gave tests (field `repair_tests`) gets them bound at its start; refused: it does not start."""

    def setUp(self):
        self.flow = load_flow()
        self.asked = []
        self.answer = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.flow.echo = lambda *a, **k: self.asked.append((a, k)) or self.answer
        self.work = {"id": 7, "fields": {"chain": "chain/r", "repair_tests": ["fake:b1", "fake:b2"]}}

    def test_the_given_tests_are_bound_in_its_slot(self):
        self.flow.bind_tests(self.work, Path("slot"), "chain/r")
        (args, kwargs), = self.asked
        self.assertEqual(args, ("tests", "owners", "bind", "--task", "7", "--chain", "chain/r",
                                "--id", "fake:b1", "--id", "fake:b2"))
        self.assertEqual(kwargs["cwd"], Path("slot"))

    def test_none_given_nothing_asked_and_a_refusal_stops_the_start(self):
        self.flow.bind_tests({"id": 7, "fields": {}}, Path("slot"), "chain/r")
        self.assertEqual(self.asked, [])
        self.answer.returncode, self.answer.stderr = 1, "tests: no such tests: fake:b2"
        with self.assertRaisesRegex(self.flow.FlowError, "no such tests: fake:b2"):
            self.flow.bind_tests(self.work, Path("slot"), "chain/r")


class FinishWorkOwnersTests(unittest.TestCase):
    """finish_work records the owners after the clean-tree check and before the tests, with a tests task too."""

    def setUp(self):
        self.flow = load_flow()
        self.log, self.clean = [], True
        self.work = {"id": 7, "status": "done", "areas": [], "sections": [],
                     "fields": {"chain": "chain/x", "slot": "slot"}}
        self.flow.tasks = lambda *a: self.work if a[0] == "show" else self.log.append(a)
        self.flow.uncommitted = lambda task, cwd: self.log.append("clean?") or self.clean
        self.flow.record_owners = lambda task, cwd: self.log.append(("owners", cwd))
        self.flow.chain_base = lambda cwd, chain: f"origin/{chain}"
        self.flow.suite = lambda *a, **k: self.log.append("tests") or (0, "")
        self.flow.settled = lambda *a: None
        self.flow.open_pr = lambda *a, **k: self.log.append("pr")

    def finish(self):
        self.flow.finish_work({"task": {"id": 7}})

    def test_after_the_clean_tree_and_before_the_tests(self):
        self.finish()
        self.assertEqual(self.log, ["clean?", ("owners", Path("slot")), "tests", "pr"])

    def test_with_a_tests_task_too(self):
        self.work["fields"]["tests"] = 8  # its tests task runs the tests: the record is still the work's hand-in
        self.finish()
        self.assertEqual(self.log, ["clean?", ("owners", Path("slot"))])

    def test_not_with_a_dirty_tree(self):
        self.clean = False  # the changes go back to the agent first: nothing is recorded or committed
        self.finish()
        self.assertEqual(self.log, ["clean?"])


if __name__ == "__main__":
    unittest.main()
