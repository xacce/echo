"""The owner catalog (`tests owners`, the git store tests:owners) and the perma red tests (tests:perma), on a project
without an origin: the dev branch is the local main."""
import json
import sqlite3
import subprocess
import types

from echo.testkit import TestCase, module
from fixture import TestsProject, adapter_source, git

OWNERS = "_echo/data/tests/owners"
PERMA = "_echo/data/tests/perma/red.json"
WORK = {"tasks:types": [{"id": "work", "value": {"type": "work", "hand_in": True}}]}  # a move to done hands in
# A list-only adapter: one id and its file; a run would leave the file `ran` in the folder.
BARE = """import json
from pathlib import Path
def adapter(api, argv):
    if argv[0] == "list":
        print(json.dumps([{"id": "d", "file": "bare.txt"}]))
    else:
        (Path(argv[1]) / "ran").write_text("")
    return 0
"""
BROKEN = """import sys
def adapter(api, argv):
    if argv[0] == "list":
        print("list failed", file=sys.stderr)
        return 1
    return 0
"""
BAD_UTF8 = """import sys
def adapter(api, argv):
    if argv[0] == "list":
        sys.stdout.buffer.write(b'[{"id": "caf\\xe9", "file": "base.fake"}]')
        return 0
    return 0
"""


def git_status(repo) -> str:
    """The tracked files' changes, staged or not."""
    return subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
                          capture_output=True, text=True).stdout.strip()


class OwnersCatalogTests(TestsProject, TestCase):
    def setUp(self):
        super().setUp()
        git(self.repo, "remote", "remove", "origin")

    def commit(self, name: str, text: str = "x\n", hook: bool = False):
        r = super().commit(name, text, hook)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def seed_owners(self) -> None:
        """The catalog as it ships: every test there before it in base.json, committed on main; then a task's branch."""
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"owners: 1 test(s) into {OWNERS}/base.json", r.stdout)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        git(self.repo, "add", OWNERS)
        git(self.repo, "commit", "-q", "-m", "owners base")
        git(self.repo, "switch", "-q", "-c", "work")

    def record(self, task: str, *args: str):
        r = self.run_tests("owners", "record", "--task", task, *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_without_base_json_record_refuses_and_writes_nothing(self):
        """Every test would be the first task's: the catalog starts with base.json, on the dev branch."""
        r = self.run_tests("owners", "record", "--task", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn("owners base` on the dev branch", r.stderr)
        self.assertFalse((self.repo / OWNERS / "7.json").exists())
        self.assertIn(f"no owner catalog in {OWNERS}/ yet", self.run_tests("owners").stderr)

    def test_without_base_json_task_is_the_old_file_rule_and_says_so(self):
        """Refusing would stop every project without a catalog at its PR check: --task falls back to the files the
        branch changed, never silently; seeded, the line goes."""
        git(self.repo, "switch", "-q", "-c", "t")
        self.commit("base.fake", "b1\nn1\n")
        r = self.run_tests("list", "--task", "--json", "--branch", "main")
        self.assertEqual(sorted(t["id"] for t in json.loads(r.stdout)), ["fake:b1", "fake:n1"])
        self.assertIn(f"no owner catalog ({OWNERS}/base.json): --task takes the tests in the files the branch changed, "
                      "the old rule; `python _echo/client/echo.py tests owners base` on the dev branch", r.stderr)
        self.assertIn("no owner catalog", self.run_tests("check", "--task").stderr)
        git(self.repo, "switch", "-q", "main")
        self.seed_owners()
        self.assertNotIn("no owner catalog", self.run_tests("list", "--task", "--json", "--branch", "main").stderr)

    def test_without_a_base_to_compare_with_record_refuses(self):
        """A new test is told from an unowned one by the branch's base: no base, no telling them."""
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        r = self.run_tests("owners", "record", "--task", "7", "--base", "no-such-branch")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no base to compare the branch with", r.stderr)
        self.assertFalse((self.repo / OWNERS / "7.json").exists())

    def test_new_tests_go_to_the_task_s_file_committed_by_echo(self):
        self.seed_owners()
        self.commit("more.fake", "t1\nt2\n")
        first = git(self.repo, "rev-parse", "HEAD")
        self.record("7", "--chain", "chain/x", "--area", "api", "--area", "db")
        self.assertEqual(self.owners_file("7"), {"task": 7, "roots": [], "areas": ["api", "db"],
                                                 "tests": ["fake:t1", "fake:t2"],
                                                 "created": {"fake:t1": first, "fake:t2": first}})
        self.assertEqual(self.head(), ("#7 tests: owner of 2 new test(s)", [f"{OWNERS}/7.json"]))
        self.assertEqual(git_status(self.repo), "")
        self.assertIn("no new test on this branch", self.record("7").stdout)
        self.commit("more.fake", "t1\nt2\nt3\n")  # the work came back and added one
        self.write("half.txt", "not the agent's commit to make\n")
        second = git(self.repo, "rev-parse", "HEAD")
        r = self.record("7", "--area", "ui")  # a later call with less: the chain and areas it had stay
        self.assertIn(f"owners: 1 new test(s) of #7 in {OWNERS}/7.json, committed: fake:t3", r.stdout)
        self.assertEqual(self.owners_file("7"), {"task": 7, "roots": [], "areas": ["api", "db", "ui"],
                                                 "tests": ["fake:t1", "fake:t2", "fake:t3"],
                                                 "created": {"fake:t1": first, "fake:t2": first, "fake:t3": second}})
        self.assertEqual(self.head(), ("#7 tests: owner of 1 new test(s)", [f"{OWNERS}/7.json"]))  # only its file
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})

    def test_record_for_a_task_this_store_does_not_hold_says_the_base_is_dev(self):
        """A person recording for a task this clone's tasks store does not hold: its chain is unknown, so the dev
        branch is the base - and the note says so, never silently."""
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        r = self.record("7")
        self.assertIn("tests: task #7 is not in this clone's tasks store: its chain is unknown, the base is the dev "
                      "branch (--base or --chain names it)", r.stderr)
        self.assertEqual(self.owners_file("7")["roots"], [])
        self.assertEqual(self.owners_file("7")["tests"], ["fake:t1"])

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
        r = self.record("2", "--chain", "chain/c", "--base", "chain/c")
        self.assertEqual(self.owners_file("2")["tests"], ["fake:n1"])
        unowned = [l for l in r.stdout.splitlines() if l.startswith(module("tests.engine").UNOWNED)]
        self.assertEqual(len(unowned), 1, r.stdout)
        self.assertIn("2 test(s) not #2's (in no catalog file, and not new since its base: not in a file its own work "
                      "changed, or already there): fake:a1, fake:a2", unowned[0])
        self.assertIn(f"owners: 2 test(s) into {OWNERS}/base.json", self.run_tests("owners", "base").stdout)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:a1", "fake:a2", "fake:b1"]})

    def task_ids(self, base: str) -> list[str]:
        """`list --task --base BASE`: the ids."""
        r = self.run_tests("list", "--task", "--json", "--branch", "main", "--base", base)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return sorted(t["id"] for t in json.loads(r.stdout))

    def chain_with_a_recorded_task(self) -> None:
        """chain/c from main; its task 1 added a1, recorded to it, merged into chain/c; task/2 starts from chain/c."""
        self.seed_owners()
        git(self.repo, "switch", "-q", "-c", "chain/c", "main")
        git(self.repo, "switch", "-q", "-c", "task/1")
        self.commit("a.fake", "a1\n")
        self.record("1", "--chain", "chain/c", "--base", "chain/c")
        git(self.repo, "switch", "-q", "chain/c")
        git(self.repo, "merge", "-q", "task/1")
        git(self.repo, "switch", "-q", "-c", "task/2")

    def test_task_is_the_chain_s_tests_and_its_new_ones_never_a_file_it_only_edited(self):
        """An edit in the file of base.json's b1 does not make b1 the task's; the chain's a1 (task 1's) and the
        task's new n1, recorded or not yet, are its tests."""
        self.chain_with_a_recorded_task()
        self.commit("base.fake", "b1\nn1\n")
        self.assertEqual(self.task_ids("chain/c"), ["fake:a1", "fake:n1"])  # n1: not recorded yet, the task's still
        self.record("2", "--chain", "chain/c", "--base", "chain/c")
        self.assertEqual(self.owners_file("2")["tests"], ["fake:n1"])
        self.assertEqual(self.task_ids("chain/c"), ["fake:a1", "fake:n1"])  # recorded: the same

    def test_task_judges_new_by_the_id_and_its_class_in_the_file_at_the_base(self):
        """--task uses the hand-in's rule: an old unowned test in a file the task edits is not its own, and a new test
        named like an old one of another class is new (the class name is not in the file at the base)."""
        self.seed_owners()
        git(self.repo, "switch", "-q", "main")
        self.commit("old.fake", "A.test_x\n")  # dev got a test after the catalog was seeded: nobody owns it
        git(self.repo, "switch", "-q", "-c", "fix", "main")
        self.commit("old.fake", "A.test_x\nA.test_y\nB.test_x\n")
        self.assertEqual(self.task_ids("main"), ["fake:A.test_y", "fake:B.test_x"])
        r = self.run_tests("list", "--task", "--json", "--branch", "main")  # no --base: the dev branch is the base
        self.assertEqual(sorted(t["id"] for t in json.loads(r.stdout)), ["fake:A.test_y", "fake:B.test_x"])
        r = self.run_tests("run", "--task")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(" ".join(self.ran()).split()), ["A.test_y", "B.test_x"])

    def test_the_chain_s_hand_in_takes_every_task_s_tests_and_another_chain_none(self):
        self.chain_with_a_recorded_task()
        self.commit("n.fake", "n1\n")
        self.record("2", "--chain", "chain/c", "--base", "chain/c")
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
        self.local(adapters={"bare": "bare:adapter"}, files={"_echo/local/src/bare.py": BARE})
        self.record("9")
        self.assertEqual(self.owners_file("9")["tests"], ["bare:d"])
        self.assertFalse((self.repo / "ran").exists())

    def test_owners_reads_by_task_chain_and_area(self):
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        first = git(self.repo, "rev-parse", "HEAD")
        self.record("7", "--chain", "chain/x", "--area", "api")
        self.commit("other.fake", "o1\n")
        second = git(self.repo, "rev-parse", "HEAD")
        self.record("8", "--area", "ui")
        out = self.run_tests("owners").stdout.splitlines()
        self.assertEqual(out, ["fake:b1  base", f"fake:o1  #8  -  ui  {second[:10]}",
                               f"fake:t1  #7  -  api  {first[:10]}", "3 tests"])
        rows = lambda *a: json.loads(self.run_tests("owners", "--json", *a).stdout)  # noqa: E731
        ids = lambda *a: [r["id"] for r in rows(*a)]  # noqa: E731
        self.assertEqual(ids("--task", "8"), ["fake:o1"])
        self.assertEqual(ids("--chain", "x"), [])  # --chain reads records from before roots only
        self.assertEqual(ids("--area", "api"), ["fake:t1"])
        self.assertEqual(ids("--area", "api", "--task", "8"), [])
        self.assertEqual(ids("--area", "api", "--task", "7"), ["fake:t1"])
        self.assertEqual(ids("--root", "9"), [])  # no record of that chain
        (base,) = [r for r in rows() if r["id"] == "fake:b1"]
        self.assertEqual(base, {"id": "fake:b1", "task": None, "author": None, "basis": None, "chain": None,
                                "roots": [], "areas": [], "commit": None})
        (made,) = rows("--task", "7")
        self.assertEqual(made, {"id": "fake:t1", "task": 7, "author": 7, "basis": "created", "chain": None,
                                "roots": [], "areas": ["api"], "commit": first})

    def test_a_record_from_before_roots_reads_with_its_branch_and_no_maker(self):
        """A file written before roots and created: its chain's branch stands for the roots, its tests have no maker,
        and no root filter finds it - nothing is guessed."""
        self.seed_owners()
        self.commit("old.fake", "t1\n")  # the test is still there: its row carries no mark
        self.write(f"{OWNERS}/14.json", json.dumps({"task": 14, "chain": "chain/old", "areas": ["ui"],
                                                    "tests": ["fake:t1"]}, indent=1) + "\n")
        out = self.run_tests("owners", "--task", "14").stdout.splitlines()
        self.assertEqual(out, ["fake:t1  #14  chain/old  ui", "1 test"])
        (row,) = json.loads(self.run_tests("owners", "--json", "--task", "14").stdout)
        self.assertEqual(row, {"id": "fake:t1", "task": 14, "author": None, "basis": None, "chain": "chain/old",
                               "roots": [], "areas": ["ui"], "commit": None})
        r = self.run_tests("owners", "--chain", "old")
        self.assertEqual([x["id"] for x in json.loads(self.run_tests("owners", "--json", "--chain", "old").stdout)],
                         ["fake:t1"])
        self.assertNotIn("--chain reads records", r.stderr)  # only old-form records here: no note
        self.assertEqual(self.run_tests("owners", "--root", "14").stdout.splitlines(), ["0 tests"])

    def test_a_record_named_for_another_task_or_nameless_is_refused(self):
        """A file is named by its task and says the same: a mismatch or a missing task is an error naming the file
        (the catalog is read whole or not at all), so tests never leak from one record into another."""
        self.seed_owners()
        self.write(f"{OWNERS}/7.json", json.dumps({"task": 8, "tests": ["fake:t1"]}) + "\n")
        r = self.run_tests("owners", "--task", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{OWNERS}/7.json", r.stderr)
        self.assertIn('"task" 8 is not the file\'s task (7.json)', r.stderr)
        self.write(f"{OWNERS}/7.json", json.dumps({"tests": ["fake:t1"]}) + "\n")
        r = self.run_tests("owners", "--task", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn('"task": the id of the task the file is named by', r.stderr)
        self.write(f"{OWNERS}/7.json", json.dumps({"task": 7, "required": [1], "tests": ["fake:t1"]}) + "\n")
        r = self.run_tests("owners", "--task", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn('"required": [ID, ...]', r.stderr)

    def test_owners_marks_ids_no_adapter_lists_any_more(self):
        """A deleted or renamed test keeps its catalog entry, marked gone in the text and `listed: false` in JSON."""
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        made = git(self.repo, "rev-parse", "HEAD")
        self.record("7", "--chain", "chain/x", "--area", "api")
        self.commit("more.fake", "t1b\n")  # renamed
        self.commit("base.fake", "b1b\n")  # renamed
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "fake:b1  base  (no longer listed)",
            f"fake:t1  #7  -  api  {made[:10]}  (no longer listed)",
            "2 tests",
        ])
        rows = {row["id"]: row for row in json.loads(self.run_tests("owners", "--json").stdout)}
        self.assertEqual(rows["fake:t1"], {"id": "fake:t1", "task": 7, "author": 7, "basis": "created", "chain": None,
                                           "roots": [], "areas": ["api"], "commit": made, "listed": False})
        self.assertEqual(rows["fake:b1"], {"id": "fake:b1", "task": None, "author": None, "basis": None, "chain": None,
                                           "roots": [], "areas": [], "commit": None, "listed": False})
        self.assertNotIn("no longer listed", self.run_tests("owners", "--task", "8").stdout)

    def test_owners_base_drops_ids_no_longer_listed_from_base_json(self):
        """`owners base` drops base.json's gone ids and adds unowned listed ones; a still-listed id stays and another
        task's file with a gone id is only marked, never rewritten."""
        self.seed_owners()  # base: fake:b1
        self.commit("keep.fake", "k1\n")
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1", "fake:k1"]})
        git(self.repo, "add", OWNERS)
        git(self.repo, "commit", "-q", "-m", "owners base k1")
        self.commit("more.fake", "t1\nt2\n")
        made = git(self.repo, "rev-parse", "HEAD")[:10]
        self.record("7", "--chain", "chain/x")  # 7: fake:t1, fake:t2
        self.commit("more.fake", "t1\n")  # t2 deleted; t1 still listed
        self.commit("base.fake", "b1b\n")  # b1 renamed; k1 still listed
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "fake:b1  base  (no longer listed)",
            "fake:k1  base",
            f"fake:t1  #7  -  -  {made}",
            f"fake:t2  #7  -  -  {made}  (no longer listed)",
            "4 tests",
        ])
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1b", "fake:k1"]})  # k1 untouched
        self.assertEqual(self.owners_file("7")["tests"], ["fake:t1", "fake:t2"])  # only marked, not rewritten
        self.assertIn(f"owners: 1 test(s) into {OWNERS}/base.json (no owner); 1 test(s) no longer listed out of "
                      f"{OWNERS}/base.json; commit it", r.stdout)
        self.commit("base.fake", "")  # b1b gone too; k1 still listed and stays
        self.commit("keep.fake", "")  # k1 gone now: base.json's last test is no longer listed
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("base"), {"tests": []})
        self.assertIn(f"owners: 2 test(s) no longer listed out of {OWNERS}/base.json; commit it", r.stdout)

    def test_a_failing_adapter_is_not_gone_and_drops_nothing(self):
        """Discovery that failed is an error: owners does not mark ids gone and base.json stays as it was."""
        self.seed_owners()
        self.local(adapters={"broken": "broken:adapter"}, files={"_echo/local/src/broken.py": BROKEN})
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 1)
        self.assertIn("adapter broken", r.stderr)
        self.assertNotIn("no longer listed", r.stdout)
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 1)
        self.assertIn("adapter broken", r.stderr)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        self.assertEqual(git_status(self.repo), "")

    def test_invalid_adapter_list_output_is_refused_before_writing(self):
        """Bad JSON shape, a non-list and a row without a nonblank id are errors, never an empty or bogus listing."""
        self.seed_owners()
        for listing in ("json.dumps({})", 'json.dumps("")', 'json.dumps([{"id": None, "file": "base.fake"}])',
                        'json.dumps([{"id": "d"}])', 'json.dumps({"tests": []})',
                        'json.dumps({"tests": [{"id": "d", "file": "base.fake"}], "incomplete": False})'):
            with self.subTest(listing=listing):
                self.local(adapters={"broken": "broken:adapter"},
                           files={"_echo/local/src/broken.py": adapter_source(listing)})
                r = self.run_tests("owners")
                self.assertEqual(r.returncode, 1)
                self.assertIn("bad list output", r.stderr)
                self.assertNotIn("no longer listed", r.stdout)
                r = self.run_tests("owners", "base")
                self.assertEqual(r.returncode, 1)
                self.assertIn("bad list output", r.stderr)
                self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        self.assertEqual(git_status(self.repo), "")

    def test_owners_accepts_a_genuinely_empty_listing(self):
        """An adapter with no tests is a complete listing: its ids are gone, not an error."""
        self.seed_owners()
        self.local(adapters={"fake": "contract:adapter"},
                   files={"_echo/local/src/contract.py": adapter_source("json.dumps([])")})
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("fake:b1  base  (no longer listed)", r.stdout)
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("base"), {"tests": []})

    def test_adapter_list_stdout_must_be_strict_utf8(self):
        """A CP1252 byte is not decoded with replacement into a different id that looks gone and new."""
        self.seed_owners()
        self.local(adapters={"broken": "broken:adapter"}, files={"_echo/local/src/broken.py": BAD_UTF8})
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 1)
        self.assertIn("stdout is not UTF-8", r.stderr)
        self.assertNotIn("no longer listed", r.stdout)
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 1)
        self.assertIn("stdout is not UTF-8", r.stderr)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        self.assertEqual(git_status(self.repo), "")

    def test_incomplete_discovery_refuses_owners_marking_and_pruning(self):
        """A module that failed to import is still listed and runnable, but no missing id is known to be gone."""
        self.seed_owners()
        listing = ('json.dumps([{"id": "broken", "file": "base.fake", '
                   '"incomplete": "module did not import"}])')
        self.local(adapters={"fake": "contract:adapter"},
                   files={"_echo/local/src/contract.py": adapter_source(listing)})
        self.assertIn("fake:broken", self.run_tests("list").stdout)  # normal discovery keeps the runnable failure
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 1)
        self.assertIn("incomplete test discovery", r.stderr)
        self.assertNotIn("no longer listed", r.stdout)
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 1)
        self.assertIn("incomplete test discovery", r.stderr)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        r = self.run_tests("owners", "record", "--task", "7")
        self.assertEqual(r.returncode, 1)
        self.assertIn("incomplete test discovery", r.stderr)
        self.assertFalse((self.repo / OWNERS / "7.json").exists())
        self.assertEqual(git_status(self.repo), "")
        r = self.run_tests("owners", "bind", "--task", "7", "--id", "fake:broken")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("7"), {"task": 7, "roots": [], "areas": [], "tests": ["fake:broken"],
                                                 "required": ["fake:broken"]})

    def test_incomplete_listing_object_refuses_owners_marking_and_pruning(self):
        """The object form's tests list with an incomplete reason is also incomplete: base.json is left alone."""
        self.seed_owners()
        listing = ('json.dumps({"tests": [{"id": "broken", "file": "base.fake"}], '
                   '"incomplete": "module did not import"})')
        self.local(adapters={"fake": "contract:adapter"},
                   files={"_echo/local/src/contract.py": adapter_source(listing)})
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 1)
        self.assertIn("incomplete test discovery", r.stderr)
        self.assertEqual(self.owners_file("base"), {"tests": ["fake:b1"]})
        self.assertEqual(git_status(self.repo), "")

    def test_a_torn_catalog_file_is_named(self):
        self.seed_owners()
        self.write(f"{OWNERS}/9.json", "<<<<<<< HEAD\n")
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"{OWNERS}/9.json: not JSON", r.stderr)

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
        self.assertIn(f"perma red: 2 test(s) in {PERMA}; commit it", r.stdout)
        self.assertEqual(self.listed(), ["fake:t2"])
        self.assertEqual(self.listed("--id", "fake:b1"), ["fake:b1"])
        self.assertEqual(self.listed("--task"), ["fake:t1", "fake:t2"])  # the branch's new tests: its own
        rows = json.loads(self.run_tests("perma", "--json").stdout)
        self.assertEqual([(r["id"], r["file"], r["why"]) for r in rows],
                         [("fake:b1", "base.fake", "failed in a filler"), ("fake:t1", "more.fake", "failed in a filler")])
        speed = types.SimpleNamespace(name="fast")
        pool = [types.SimpleNamespace(id=i, speed=speed, problems=lambda: []) for i in ("fake:b1", "fake:t2")]
        self.assertEqual([t.id for t in module("tests.engine").filler_pool(pool, [], {"fake:b1"})], ["fake:t2"])
        self.assertIn("perma red: 1 test(s) cleared", self.run_tests("perma", "clear", "fake:b1").stdout)
        self.assertEqual(self.listed(), ["fake:b1", "fake:t2"])
        r = self.run_tests("perma", "add", "fake:zz", "--why", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:zz", r.stderr)

    def test_bound_tests_are_the_task_s_from_its_start_whoever_owned_them(self):
        """A task that fixes tests is given them: --task runs them though another task or base.json owns them; the task
        did not make them, so they are no `created` ones of it: the author stays."""
        self.seed_owners()
        r = self.run_tests("owners", "bind", "--task", "7", "--chain", "chain/r", "--id", "fake:b1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("7"), {"task": 7, "roots": [], "areas": [], "tests": ["fake:b1"],
                                                 "required": ["fake:b1"], "chain": "chain/r"})
        self.assertEqual(self.head(), ("#7 tests: bound 1 test(s)", [f"{OWNERS}/7.json"]))
        self.assertEqual(self.task_ids("main"), ["fake:b1"])
        (row,) = json.loads(self.run_tests("owners", "--json", "--task", "7").stdout)
        self.assertEqual((row["author"], row["basis"], row["commit"]), (None, "required", None))
        self.assertEqual(self.run_tests("owners", "--task", "7").stdout.splitlines(),
                         ["fake:b1  #7  chain/r  -  required", "1 test"])
        self.assertIn("are #7's already", self.run_tests("owners", "bind", "--task", "7", "--id", "fake:b1").stdout)
        r = self.run_tests("owners", "bind", "--task", "7", "--id", "fake:zz")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no such tests: fake:zz", r.stderr)

    def test_record_drops_deleted_tests_and_takes_the_task_s_out_of_perma_red(self):
        """On the task's branch: the dev branch loses the marks only with the chain's merge."""
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        self.run_tests("perma", "add", "fake:b1", "fake:t1", "--why", "x")
        git(self.repo, "add", "_echo/data/tests/perma")
        git(self.repo, "commit", "-q", "-m", "perma red")
        self.run_tests("owners", "bind", "--task", "7", "--id", "fake:b1")
        self.record("7")
        self.assertEqual(self.owners_file("7")["tests"], ["fake:b1", "fake:t1"])
        self.assertEqual(json.loads((self.repo / PERMA).read_text(encoding="utf-8")), {})
        self.assertEqual(self.head(), ("#7 tests: owner of 1 new test(s); 2 test(s) out of perma red",
                                       [f"{OWNERS}/7.json", PERMA]))
        self.commit("more.fake", "\n")  # the task deleted t1
        r = self.record("7")
        self.assertIn(f"owners: 1 deleted test(s) out of {OWNERS}/7.json, committed: fake:t1", r.stdout)
        self.assertEqual(self.owners_file("7")["tests"], ["fake:b1"])
        self.assertEqual(git_status(self.repo), "")



class HandInProject(TestsProject):
    """A tests project whose `work` type hands in: tasks and hand-ins as the runner's agent does them."""

    def add(self, *args: str) -> int:
        r = self.echo("tasks", "add", *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return int(r.stdout.strip())

    def tasks(self, *args: str) -> str:
        r = self.echo("tasks", *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def open_run(self, tid: int, cwd: str | None = None) -> int:
        """The run the runner leaves open on the task while its agent works it, started in `cwd` (none: the run names
        no folder)."""
        con = sqlite3.connect(self.p.api("tasks").store("tasks").path / "tasks.db")
        try:
            with con:
                return con.execute("INSERT INTO runs (task, backend, model, session, cwd, started, state) VALUES "
                                   "(?, 'script', 'm', 'ses_work', ?, '2026-01-01T00:00:00+00:00', 'running')",
                                   (tid, cwd)).lastrowid
        finally:
            con.close()

    def hand_in(self, tid: int, run: int | None = None, branch: str | None = None) -> subprocess.CompletedProcess:
        """The agent's move to done from its run, started in this checkout: the task waits in work, its new tests are
        linked. `branch`: the task's work branch (default: the one this checkout is on)."""
        env = {"ECHO_TASK_SCOPE": str(tid),
               "ECHO_TASK_RUN": str(run or self.open_run(tid, cwd=str(self.repo))),
               "ECHO_TASK_BRANCH": branch if branch is not None else git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")}
        r = self.echo("tasks", "move", str(tid), "done", **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("tasks:handed-in", r.stderr)  # a warning here says the hook could not link
        return r

    def hand_in_raw(self, tid: int, run: int, branch: str | None = None) -> subprocess.CompletedProcess:
        """A hand-in whose run and branch are given as they are (a run that names no folder, no branch): the hook's
        refusal is not an error; it is the caller's to assert."""
        env = {"ECHO_TASK_SCOPE": str(tid), "ECHO_TASK_RUN": str(run)}
        if branch is not None:
            env["ECHO_TASK_BRANCH"] = branch
        r = self.echo("tasks", "move", str(tid), "done", **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def seed_hand_in(self) -> None:
        """The catalog on main, the project's hand-in type, a task's branch."""
        git(self.repo, "remote", "remove", "origin")  # no origin: the dev branch is main
        self.local(contrib=WORK, requires={"tasks": ">=1"})
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "add", OWNERS)
        git(self.repo, "commit", "-q", "-m", "owners base")


class HandInLinkTests(HandInProject, TestCase):
    """The hand-in (`tasks:handed-in`, tests' hook): the tests a task made are linked to it, with its creator, the
    roots of the chains going that hold it, its areas and the commit; no link of an older test moves, and a test is
    new by its id, never by the file it lies in."""

    def setUp(self):
        super().setUp()
        self.seed_hand_in()
        git(self.repo, "switch", "-q", "-c", "work")

    def test_a_hand_in_links_its_new_tests_to_the_task_roots_areas_and_commit(self):
        self.commit("more.fake", "t1\n")  # the work's own new test
        work = self.add("Dress the login", "--type", "work", "--model-tag", "low", "--area", "api")
        roots = [self.add(f"Land it {n}", "--type", "work", "--model-tag", "low", "--dep", str(work))
                 for n in (1, 2)]  # a task can be in several chains
        for root in roots:
            self.tasks("release", str(root))
        self.tasks("move", str(work), "work")
        made = git(self.repo, "rev-parse", "HEAD")
        r = self.hand_in(work)
        self.assertIn(f"tests: 1 new test(s) of #{work} linked to it (committed): fake:t1", r.stdout)
        self.assertIn(f"tests: #{work} linked to chain root(s) {roots[0]}, {roots[1]} (committed)", r.stdout)
        self.assertNotIn("unowned", r.stdout)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": roots, "areas": ["api"],
                                                       "tests": ["fake:t1"], "created": {"fake:t1": made}})
        self.assertEqual(git(self.repo, "log", "-1", "--format=%s"), f"#{work} tests: owner of 1 new test(s)")
        self.assertEqual(git(self.repo, "show", "--name-only", "--format=").split(), [f"{OWNERS}/{work}.json"])
        shown = json.loads(self.tasks("show", str(work), "--json"))
        self.assertEqual((shown["status"], shown["handed_in"]["run"] is not None), ("work", True))
        for root in roots:  # both chains are over; the root finds the test still
            for status in ("work", "done"):
                self.tasks("move", str(root), status)
            out = self.run_tests("owners", "--root", str(root)).stdout.splitlines()
            self.assertEqual(out, [f"fake:t1  #{work}  roots #{roots[0]}, #{roots[1]}  api  {made[:10]}", "1 test"])
            rows = json.loads(self.run_tests("owners", "--json", "--root", str(root)).stdout)
            self.assertEqual(rows, [{"id": "fake:t1", "task": work, "author": work, "basis": "created",
                                     "chain": None, "roots": roots, "areas": ["api"], "commit": made}])
        # every --root asked for must hold the record
        both = json.loads(self.run_tests("owners", "--json", "--root", str(roots[0]), "--root", str(roots[1])).stdout)
        self.assertEqual([x["id"] for x in both], ["fake:t1"])
        self.assertEqual(self.run_tests("owners", "--root", str(roots[0]), "--root", "99").stdout.splitlines(),
                         ["0 tests"])
        # --chain reads a record's branch from before roots: with roots in the catalog it says so (JSON alike)
        for args in (("owners", "--chain", "chain/x"), ("owners", "--json", "--chain", "chain/x")):
            r = self.run_tests(*args)
            self.assertEqual(r.stdout.strip(), "[]" if "--json" in args else "0 tests")
            self.assertIn("--chain reads records from before roots", r.stderr)

    def test_a_chain_root_finds_every_task_s_new_test_with_its_own_author(self):
        first = self.add("Work 1", "--type", "work", "--model-tag", "low", "--area", "api")
        second = self.add("Work 2", "--type", "work", "--model-tag", "low", "--area", "ui")
        root = self.add("Land it", "--type", "work", "--model-tag", "low", "--dep", str(first), "--dep", str(second))
        self.tasks("release", str(root))
        self.commit("one.fake", "a1\n")
        made_first = git(self.repo, "rev-parse", "HEAD")
        self.tasks("move", str(first), "work")
        self.hand_in(first)
        self.commit("two.fake", "a2\n")
        made_second = git(self.repo, "rev-parse", "HEAD")
        self.tasks("move", str(second), "work")
        self.hand_in(second)
        for status in ("work", "done"):  # the chain is over
            self.tasks("move", str(root), status)
        out = self.run_tests("owners", "--root", str(root)).stdout.splitlines()
        self.assertEqual(out, [f"fake:a1  #{first}  root #{root}  api  {made_first[:10]}",
                               f"fake:a2  #{second}  root #{root}  ui  {made_second[:10]}", "2 tests"])
        rows = json.loads(self.run_tests("owners", "--json", "--root", str(root)).stdout)
        self.assertEqual([(r["id"], r["author"], r["areas"], r["commit"]) for r in rows],
                         [("fake:a1", first, ["api"], made_first), ("fake:a2", second, ["ui"], made_second)])

    def test_a_second_hand_in_adds_its_new_test_and_moves_no_author(self):
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--area", "api")
        self.tasks("release", str(work))  # it heads its own chain
        self.tasks("move", str(work), "work")
        first = git(self.repo, "rev-parse", "HEAD")
        run = self.open_run(work, cwd=str(self.repo))  # the work's folder this run started in
        self.hand_in(work, run)
        self.commit("more.fake", "t1\nt2\n")  # the work came back and made another one
        self.commit("base.fake", "b1 edited\n")  # an old test, in a file the work did change
        second = git(self.repo, "rev-parse", "HEAD")
        self.hand_in(work, run)  # the runner continued the same run
        self.assertEqual(self.owners_file(str(work)),
                         {"task": work, "roots": [work], "areas": ["api"], "tests": ["fake:t1", "fake:t2"],
                          "created": {"fake:t1": first, "fake:t2": second}})
        self.tasks("area", str(work), "ui")  # an area added later grows the record with the next change
        self.commit("more.fake", "t1\n")  # t2 is gone: it leaves the record, its author does not move
        r = self.hand_in(work, run)
        self.assertIn(f"tests: 1 deleted test(s) removed from #{work} (committed): fake:t2", r.stdout)
        self.assertIn(f"tests: #{work} linked to areas ui (committed)", r.stdout)
        self.assertEqual(self.owners_file(str(work)),
                         {"task": work, "roots": [work], "areas": ["api", "ui"], "tests": ["fake:t1"],
                          "created": {"fake:t1": first}})
        self.assertEqual(git(self.repo, "log", "-1", "--format=%s"), f"#{work} tests: 1 deleted test(s) out")
        r = self.hand_in(work, run)  # a hand-in that adds nothing says nothing and commits nothing
        self.assertNotIn("tests:", r.stdout)
        self.assertEqual(git(self.repo, "log", "-1", "--format=%s"), f"#{work} tests: 1 deleted test(s) out")
        self.assertEqual(self.owners_file(str(work))["created"], {"fake:t1": first})

    def test_a_task_branch_off_its_chain_takes_no_test_the_chain_made_before(self):
        """The base is the chain's branch its `chain:<name>` label names: a test an earlier task of the chain left
        unowned (its record failed) is not this task's new test, though the branch's history holds it."""
        git(self.repo, "switch", "-q", "-c", "chain/x", "main")
        self.commit("old.fake", "o1\n")
        git(self.repo, "switch", "-q", "-c", "fix", "chain/x")
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--label", "chain:x")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        made = git(self.repo, "rev-parse", "HEAD")
        r = self.hand_in(work)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": [work], "areas": [],
                                                       "tests": ["fake:t1"], "created": {"fake:t1": made}})
        self.assertIn(f"tests: 1 test(s) in no catalog file and not new for #{work} stay unowned (not your work; the "
                      "hand-in stands): fake:o1", r.stdout)

    def test_an_old_unowned_test_in_a_file_the_task_edited_is_not_its_new_one(self):
        """A test dev got after the catalog was seeded (no record holds it) in the file a repair task edits: the file
        changed, the id was there at the base - it is not the task's new test, the one it added is."""
        git(self.repo, "switch", "-q", "main")
        self.commit("old.fake", "p1\n")
        git(self.repo, "switch", "-q", "-c", "fix", "main")
        self.commit("old.fake", "p1\np2\n")
        work = self.add("Repair old tests", "--type", "work", "--model-tag", "low")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        made = git(self.repo, "rev-parse", "HEAD")
        r = self.hand_in(work)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": [work], "areas": [],
                                                       "tests": ["fake:p2"], "created": {"fake:p2": made}})
        self.assertIn("stay unowned", r.stdout)
        self.assertIn("fake:p1", r.stdout)

    def test_an_old_record_gains_the_roots_and_areas_the_hand_in_brings(self):
        """A file written before roots and created keeps its tests; the hand-in adds the roots and areas it has, and
        the old tests keep no maker (their author stays unknown, never the task by default)."""
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--area", "api")
        self.tasks("release", str(work))
        self.write(f"{OWNERS}/{work}.json", json.dumps({"task": work, "chain": "chain/x", "areas": [],
                                                        "tests": ["fake:t1"]}, indent=1) + "\n")
        git(self.repo, "add", f"{OWNERS}/{work}.json")
        git(self.repo, "commit", "-q", "-m", "old record")
        self.tasks("move", str(work), "work")
        r = self.hand_in(work)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": [work], "areas": ["api"],
                                                       "tests": ["fake:t1"], "chain": "chain/x"})
        self.assertIn(f"tests: #{work} linked to chain root(s) {work} (committed)", r.stdout)
        self.assertIn(f"tests: #{work} linked to areas api (committed)", r.stdout)
        self.assertNotIn("new test(s)", r.stdout)
        self.assertEqual(git(self.repo, "log", "-1", "--format=%s"), f"#{work} tests: roots {work}; areas api")
        rows = json.loads(self.run_tests("owners", "--json", "--root", str(work)).stdout)
        self.assertEqual([(x["id"], x["author"], x["basis"], x["commit"]) for x in rows],
                         [("fake:t1", None, None, None)])

    def test_a_hand_in_run_elsewhere_or_without_its_folder_or_branch_writes_nothing(self):
        """The link goes to the work's folder and branch only: a hand-in whose run started elsewhere (even in a folder
        gone by now), names no folder or no branch, or whose tree is on another branch says so and writes nothing;
        the right pair links."""
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        other = self.repo.parent / "elsewhere"
        other.mkdir()
        for run_cwd in (str(other), str(other / "gone"), None):  # a missing or unnamed folder is no excuse
            run = self.open_run(work, cwd=run_cwd)
            r = self.hand_in_raw(work, run, branch="work")
            self.assertIn("warning: tasks:handed-in: tests: the link of the task's new tests was not recorded; the "
                          "hand-in stands", r.stderr)
            self.assertIn("not in the work folder its run started in", r.stderr)
            self.assertFalse((self.repo / OWNERS / f"{work}.json").exists())
        for branch in ("task/1", None):  # the tree is on `work`: another branch or none named is refused
            run = self.open_run(work, cwd=str(self.repo))
            r = self.hand_in_raw(work, run, branch=branch)
            self.assertIn("warning: tasks:handed-in: tests: the link of the task's new tests was not recorded; the "
                          "hand-in stands", r.stderr)
            self.assertIn("the hand-in's tree is on work, the task's work branch is", r.stderr)
            self.assertFalse((self.repo / OWNERS / f"{work}.json").exists())
        run = self.open_run(work, cwd=str(self.repo))  # the right folder and its branch: it links
        self.hand_in(work, run, branch="work")
        self.assertEqual(self.owners_file(str(work))["tests"], ["fake:t1"])

    def test_a_chain_closed_before_the_hand_in_is_found_by_its_root(self):
        """The released chains a task was in stay recorded (chains, deps and joined), a closed one is no guess: a root
        already done at the hand-in is in the record and `--root` finds its tests."""
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low")
        root = self.add("Land it", "--type", "work", "--model-tag", "low", "--dep", str(work))
        self.tasks("release", str(root))
        for status in ("work", "done"):  # the chain is over before the work hands in
            self.tasks("move", str(root), status)
        self.tasks("move", str(work), "work")
        made = git(self.repo, "rev-parse", "HEAD")
        r = self.hand_in(work)
        self.assertIn(f"tests: 1 new test(s) of #{work} linked to it (committed): fake:t1", r.stdout)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": [root], "areas": [],
                                                       "tests": ["fake:t1"], "created": {"fake:t1": made}})
        rows = json.loads(self.run_tests("owners", "--json", "--root", str(root)).stdout)
        self.assertEqual([(x["id"], x["task"], x["author"], x["commit"]) for x in rows],
                         [("fake:t1", work, work, made)])
        self.assertEqual(self.run_tests("owners", "--root", str(root)).stdout.splitlines(),
                         [f"fake:t1  #{work}  root #{root}  -  {made[:10]}", "1 test"])

    def test_owners_migrate_gives_old_records_the_roots_and_areas_of_their_task(self):
        """Records from before roots: `owners migrate` gives them the roots of every released chain the tasks store
        says their task was in (closed ones too) and its areas; `created` stays out (the author stays unknown), the
        old branch stays, and a task the store does not hold keeps its file as it is."""
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--area", "api")
        root = self.add("Land it", "--type", "work", "--model-tag", "low", "--dep", str(work))
        self.tasks("release", str(root))
        for status in ("work", "done"):  # closed: the chains table and deps keep it
            self.tasks("move", str(root), status)
        self.write(f"{OWNERS}/{work}.json", json.dumps({"task": work, "chain": "chain/x", "areas": [],
                                                        "tests": ["fake:t1"]}, indent=1) + "\n")
        self.write(f"{OWNERS}/99.json", json.dumps({"task": 99, "chain": "chain/y", "areas": [],
                                                    "tests": ["fake:t2"]}, indent=1) + "\n")
        r = self.run_tests("owners", "migrate")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"owners: 1 record(s) got their roots and areas", r.stdout)
        self.assertIn(f"owners: 1 record(s) left as they are", r.stdout)
        self.assertIn("99", r.stdout)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": [root], "areas": ["api"],
                                                       "tests": ["fake:t1"], "chain": "chain/x"})
        self.assertEqual(self.owners_file("99"), {"task": 99, "chain": "chain/y", "areas": [], "tests": ["fake:t2"]})
        self.assertEqual(self.run_tests("owners", "migrate").stdout.splitlines()[0], "owners: nothing to migrate")
        rows = json.loads(self.run_tests("owners", "--json", "--root", str(root)).stdout)
        self.assertEqual([(x["id"], x["task"], x["author"], x["basis"], x["commit"]) for x in rows],
                         [("fake:t1", work, None, None, None)])

    def test_a_tasks_store_that_cannot_be_read_is_named_never_taken_for_no_chain(self):
        """A broken tasks store: a record or a --task run refuses (the task's chain would be unknown), it does not
        fall back to the dev branch and write."""
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--label", "chain:x")
        db = self.p.api("tasks").store("tasks").path / "tasks.db"
        db.write_bytes(b"not a database")
        r = self.run_tests("owners", "record", "--task", str(work))
        self.assertEqual(r.returncode, 1)
        self.assertIn("tests: the tasks store cannot be read", r.stderr)
        self.assertFalse((self.repo / OWNERS / f"{work}.json").exists())
        r = self.run_tests("list", "--task", "--json", ECHO_TASK_SCOPE=str(work))
        self.assertEqual(r.returncode, 1)
        self.assertIn("tests: the tasks store cannot be read", r.stderr)

    def test_a_hand_in_that_cannot_read_the_catalog_warns_and_still_hands_in(self):
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        self.write(f"{OWNERS}/9.json", "<<<<<<< HEAD\n")  # conflict markers a merge left in a record
        git(self.repo, "add", f"{OWNERS}/9.json")
        git(self.repo, "commit", "-q", "-m", "torn record")
        run = self.open_run(work, cwd=str(self.repo))
        r = self.hand_in_raw(work, run, branch="work")
        self.assertIn("warning: tasks:handed-in: tests: the link of the task's new tests was not recorded; the "
                      "hand-in stands", r.stderr)
        self.assertIn(f"{OWNERS}/9.json: not JSON", r.stderr)
        self.assertFalse((self.repo / OWNERS / f"{work}.json").exists())
        shown = json.loads(self.tasks("show", str(work), "--json"))
        self.assertEqual((shown["status"], shown["handed_in"]["run"]), ("work", run))

    def test_a_hand_in_without_a_catalog_links_nothing_and_says_nothing(self):
        git(self.repo, "rm", "-q", f"{OWNERS}/base.json")
        git(self.repo, "commit", "-q", "-m", "no catalog")
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        r = self.hand_in(work)
        self.assertNotIn("tests:", r.stdout)
        self.assertFalse((self.repo / OWNERS / f"{work}.json").exists())
        self.assertEqual(json.loads(self.tasks("show", str(work), "--json"))["status"], "work")

    def test_a_move_to_done_that_is_no_hand_in_links_nothing(self):
        self.commit("more.fake", "t1\n")
        plain = self.add("A plain task", "--type", "task", "--model-tag", "low")  # its type has no hand_in
        for status in ("open", "work"):
            self.tasks("move", str(plain), status)
        r = self.echo("tasks", "move", str(plain), "done", ECHO_TASK_SCOPE=str(plain),
                      ECHO_TASK_RUN=str(self.open_run(plain)))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(self.tasks("show", str(plain), "--json"))["status"], "done")
        self.assertNotIn("tests:", r.stdout)
        self.assertFalse((self.repo / OWNERS / f"{plain}.json").exists())
        work = self.add("Work", "--type", "work", "--model-tag", "low")
        for status in ("open", "work", "done"):  # a person's move, no run: no hand-in
            self.tasks("move", str(work), status)
        self.assertFalse((self.repo / OWNERS / f"{work}.json").exists())

    def test_outside_a_chain_the_link_is_found_by_its_task(self):
        self.commit("lone.fake", "l1\n")
        lone = self.add("A lone result", "--type", "work", "--model-tag", "low")
        for status in ("open", "work"):
            self.tasks("move", str(lone), status)
        made = git(self.repo, "rev-parse", "HEAD")
        self.hand_in(lone)
        self.assertEqual(self.owners_file(str(lone)), {"task": lone, "roots": [], "areas": [], "tests": ["fake:l1"],
                                                       "created": {"fake:l1": made}})
        out = self.run_tests("owners", "--task", str(lone)).stdout.splitlines()
        self.assertEqual(out, [f"fake:l1  #{lone}  -  -  {made[:10]}", "1 test"])
        rows = json.loads(self.run_tests("owners", "--json", "--task", str(lone)).stdout)
        self.assertEqual([(r["id"], r["author"], r["roots"], r["commit"]) for r in rows],
                         [("fake:l1", lone, [], made)])
        self.assertEqual(self.run_tests("owners", "--json", "--root", str(lone)).stdout.strip(), "[]")

    def test_binding_a_test_for_a_repair_leaves_its_author_alone(self):
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        made = git(self.repo, "rev-parse", "HEAD")
        self.hand_in(work)
        repair = self.add("Fix the base test", "--type", "work", "--model-tag", "low")
        r = self.run_tests("owners", "bind", "--task", str(repair), "--id", "fake:b1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file(str(repair)), {"task": repair, "roots": [], "areas": [],
                                                         "tests": ["fake:b1"], "required": ["fake:b1"]})
        out = self.run_tests("owners", "--task", str(repair)).stdout.splitlines()
        self.assertEqual(out, [f"fake:b1  #{repair}  -  -  required", "1 test"])
        (row,) = json.loads(self.run_tests("owners", "--json", "--task", str(repair)).stdout)
        self.assertEqual((row["id"], row["author"], row["basis"], row["commit"]), ("fake:b1", None, "required", None))
        for status in ("open", "work"):  # the repair hands in too: it made no test, so nothing changes
            self.tasks("move", str(repair), status)
        self.hand_in(repair)
        self.assertEqual(self.owners_file(str(repair)), {"task": repair, "roots": [], "areas": [],
                                                         "tests": ["fake:b1"], "required": ["fake:b1"]})
        # a test bound to the task that made t1 joins its tests as required, not its created ones
        r = self.run_tests("owners", "bind", "--task", str(work), "--id", "fake:b1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": [work], "areas": [],
                                                       "tests": ["fake:b1", "fake:t1"],
                                                       "created": {"fake:t1": made}, "required": ["fake:b1"]})
        out = self.run_tests("owners", "--task", str(work)).stdout.splitlines()
        self.assertEqual(out, [f"fake:b1  #{work}  root #{work}  -  required",
                               f"fake:t1  #{work}  root #{work}  -  {made[:10]}", "2 tests"])
        rows = json.loads(self.run_tests("owners", "--json", "--task", str(work)).stdout)
        self.assertEqual([(r["id"], r["author"], r["basis"], r["commit"]) for r in rows],
                         [("fake:b1", None, "required", None), ("fake:t1", work, "created", made)])
        self.hand_in(work)  # a later hand-in keeps the author and the binding
        self.assertEqual((self.owners_file(str(work))["created"], self.owners_file(str(work))["required"]),
                         ({"fake:t1": made}, ["fake:b1"]))
        # a test the repair is given that another task made shows that task as its author
        r = self.run_tests("owners", "bind", "--task", str(repair), "--id", "fake:t1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rows = json.loads(self.run_tests("owners", "--json", "--task", str(repair)).stdout)
        self.assertEqual([(x["id"], x["task"], x["author"], x["basis"], x["commit"]) for x in rows],
                         [("fake:b1", repair, None, "required", None),
                          ("fake:t1", repair, work, "required", made)])
        out = self.run_tests("owners", "--task", str(repair)).stdout.splitlines()
        self.assertEqual(out, [f"fake:b1  #{repair}  -  -  required",
                               f"fake:t1  #{repair}  -  -  {made[:10]}  required", "2 tests"])

    def test_a_test_a_merge_brought_in_is_named_unowned_not_the_task_s(self):
        self.commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        git(self.repo, "switch", "-q", "-c", "sibling", "main")
        self.commit("sibling.fake", "s1\n")  # a test whose record failed: no catalog file holds it
        git(self.repo, "switch", "-q", "work")
        git(self.repo, "merge", "-q", "--no-edit", "sibling")  # the work's branch only changed with the merge
        r = self.hand_in(work)
        self.assertEqual(self.owners_file(str(work))["tests"], ["fake:t1"])
        self.assertIn("stay unowned", r.stdout)
        self.assertIn("fake:s1", r.stdout)


class ChainBaseTests(HandInProject, TestCase):
    """The base a hand-in measures new tests from is the task's chain branch (its `chain:<name>` label names
    `chain/<name>`): the latest merge-base HEAD has with the refs this clone holds for it - a stale local branch or a
    stale remote-tracking one must not put the chain's own commits into the branch's work."""

    def setUp(self):
        super().setUp()
        self.local(contrib=WORK, requires={"tasks": ">=1"})  # origin stays: the chain's branch is its origin one
        r = self.run_tests("owners", "base")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        git(self.repo, "add", OWNERS)
        git(self.repo, "commit", "-q", "-m", "owners base")

    def write_commit(self, name: str, text: str) -> None:
        self.write(name, text)
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def test_a_stale_local_chain_branch_does_not_widen_the_base(self):
        git(self.repo, "switch", "-q", "-c", "chain/x", "main")
        self.write_commit("old.fake", "o1\n")
        git(self.repo, "push", "-q", "origin", "chain/x")
        git(self.repo, "switch", "-q", "main")
        git(self.repo, "branch", "-f", "chain/x", "main")  # the local chain branch lags behind origin's
        git(self.repo, "fetch", "-q", "origin")
        git(self.repo, "switch", "-q", "-c", "work", "origin/chain/x")  # cut from origin's branch, as pr start does
        self.write_commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--label", "chain:x")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        made = git(self.repo, "rev-parse", "HEAD")
        r = self.hand_in(work)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": [work], "areas": [],
                                                       "tests": ["fake:t1"], "created": {"fake:t1": made}})
        self.assertIn("fake:o1", r.stdout)
        self.assertIn("stay unowned", r.stdout)

    def test_a_chain_branch_ahead_of_origin_is_still_the_base(self):
        git(self.repo, "switch", "-q", "-c", "chain/x", "main")
        self.write_commit("old.fake", "o1\n")
        git(self.repo, "push", "-q", "origin", "chain/x")  # origin's branch stops here
        self.write_commit("local.fake", "o2\n")  # another task of the chain, in this clone only
        git(self.repo, "switch", "-q", "-c", "work", "chain/x")
        self.write_commit("more.fake", "t1\n")
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--label", "chain:x")
        self.tasks("release", str(work))
        self.tasks("move", str(work), "work")
        made = git(self.repo, "rev-parse", "HEAD")
        r = self.hand_in(work)
        self.assertEqual(self.owners_file(str(work)), {"task": work, "roots": [work], "areas": [],
                                                       "tests": ["fake:t1"], "created": {"fake:t1": made}})
        self.assertIn("fake:o1", r.stdout)
        self.assertIn("fake:o2", r.stdout)

    def test_a_given_chain_names_the_base_before_the_task_s_labels(self):
        """--chain is the base when no --base is given: the branches the task's `chain:<name>` labels name are not
        consulted then (a chain that has not made the test yet), unlike a record with no --chain."""
        self.write_commit("old.fake", "p0\n")  # dev got a test after the catalog was seeded: nobody owns it
        git(self.repo, "switch", "-q", "-c", "chain/x", "main")
        self.write_commit("old.fake", "p0\np1\n")  # the task's chain makes p1
        git(self.repo, "switch", "-q", "-c", "chain/y", "main")  # another chain: it stops before p1
        git(self.repo, "switch", "-q", "-c", "fix", "chain/x")  # the task's branch starts from chain/x
        self.write_commit("old.fake", "p0\np1\np2\n")  # it adds p2
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--label", "chain:x")
        r = self.run_tests("owners", "record", "--task", str(work))  # the label's branch: p1 came before the task
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(self.owners_file(str(work))["created"]), ["fake:p2"])
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")  # the record commit goes: try --chain
        r = self.run_tests("owners", "record", "--task", str(work), "--chain", "chain/y")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(self.owners_file(str(work))["created"]), ["fake:p1", "fake:p2"])

    def test_an_explicit_base_wins_over_the_chain_label(self):
        """--base is the base: the chain's branch is not consulted, and the old-test check reads that same base."""
        self.write_commit("old.fake", "p0\n")  # dev got a test after the catalog was seeded: nobody owns it
        git(self.repo, "switch", "-q", "-c", "chain/x", "main")
        self.write_commit("old.fake", "p0\np1\n")  # made on the chain, unowned
        git(self.repo, "switch", "-q", "-c", "fix", "chain/x")
        self.write_commit("old.fake", "p0\np1\np2\n")  # this task adds p2
        work = self.add("Dress it", "--type", "work", "--model-tag", "low", "--label", "chain:x")
        r = self.run_tests("owners", "record", "--task", str(work), "--base", "main")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rec = self.owners_file(str(work))
        self.assertEqual((rec["tests"], sorted(rec["created"])), (["fake:p1", "fake:p2"], ["fake:p1", "fake:p2"]))
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")  # the record commit goes: try again on the chain's branch
        r = self.run_tests("owners", "record", "--task", str(work))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rec = self.owners_file(str(work))
        self.assertEqual((rec["tests"], sorted(rec["created"])), (["fake:p2"], ["fake:p2"]))  # p1 was the chain's


class LinksTests(TestCase):
    """The link record's shape (`links`): a base keeps only ids the record holds, a test is `created` only with the
    commit it was made at, the bases stay apart, and a file must name its own task."""

    def test_a_made_test_needs_its_commit_and_bases_keep_only_recorded_ids(self):
        links = module("tests.links")
        rec = links.record(7, ["a", "b"], created={"a": "c1", "b": ""}, required=["b", "zz"], selected=["a"],
                           areas=["api"], roots=[3])
        self.assertEqual(rec, {"task": 7, "roots": [3], "areas": ["api"], "tests": ["a", "b"],
                               "created": {"a": "c1"}, "required": ["b"], "selected": ["a"]})
        rec = links.created(None, 7, {"a", "b"}, {"a", "b"}, "", areas=["api"], roots=[3])
        self.assertEqual(rec, {"task": 7, "roots": [3], "areas": ["api"], "tests": ["a", "b"]})  # no commit: none made
        rec = links.created(None, 7, {"a", "b"}, {"a"}, "c1")
        self.assertEqual(rec, {"task": 7, "roots": [], "areas": [], "tests": ["a"], "created": {"a": "c1"}})
        rec = links.created(rec, 7, {"a"}, {"b"}, "c2")  # b is gone from the listing: not made, not a test
        self.assertEqual(rec, {"task": 7, "roots": [], "areas": [], "tests": ["a"], "created": {"a": "c1"}})

    def test_bound_ids_are_required_apart_from_created_and_keep_no_author(self):
        links = module("tests.links")
        rec = links.created(None, 7, {"t1"}, {"t1"}, "c1")
        rec = links.bound(rec, 7, ["b1"])
        self.assertEqual((rec["tests"], rec.get("created"), rec["required"]), (["b1", "t1"], {"t1": "c1"}, ["b1"]))
        self.assertEqual((links.author(rec, "t1"), links.author(rec, "b1")), (7, None))
        self.assertEqual((links.basis(rec, "t1"), links.basis(rec, "b1"), links.basis(rec, "zz")),
                         ("created", "required", None))
        self.assertEqual(links.bound(rec, 7, ["b1"])["required"], ["b1"])  # again: once

    def test_a_given_test_shows_the_task_whose_record_made_it(self):
        links = module("tests.links")
        cat = {"1": links.created(None, 1, {"t1"}, {"t1"}, "c1"),
               "2": links.bound(None, 2, ["t1"])}
        (row,) = links.rows(cat, "base", task=2)
        self.assertEqual((row["id"], row["task"], row["author"], row["basis"], row["commit"]),
                         ("t1", 2, 1, "required", "c1"))
        self.assertEqual(links.line(row), "t1  #2  -  -  c1  required")
        self.assertEqual(links.line(links.rows(cat, "base", task=1)[0]), "t1  #1  -  -  c1")

    def test_a_record_must_name_its_own_task(self):
        links = module("tests.links")
        self.assertIsNone(links.problem({"task": 7, "tests": ["t1"]}, "7"))
        self.assertIsNone(links.problem({"tests": ["t1"]}, "base"))
        self.assertIn("not the file's task", links.problem({"task": 8, "tests": ["t1"]}, "7"))
        self.assertIn("the id of the task", links.problem({"tests": ["t1"]}, "7"))
        self.assertIn('"created"', links.problem({"task": 7, "tests": ["t1"], "created": {"t1": None}}, "7"))
        self.assertIn('"selected"', links.problem({"task": 7, "tests": ["t1"], "selected": "t1"}, "7"))

    def test_a_base_must_hold_ids_the_record_lists(self):
        links = module("tests.links")
        self.assertIn('"created": an id', links.problem({"task": 7, "tests": ["t1"], "created": {"x": "c"}}, "7"))
        self.assertIn('"required": an id', links.problem({"task": 7, "tests": ["t1"], "required": ["zz"]}, "7"))
        self.assertIn('"selected": an id', links.problem({"task": 7, "tests": ["t1"], "selected": ["zz"]}, "7"))
