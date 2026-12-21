"""The owner catalog (`tests owners`, the git store tests:owners) and the perma red tests (tests:perma), on a project
without an origin: the dev branch is the local main."""
import json
import subprocess
import types

from echo.testkit import TestCase, module
from fixture import TestsProject, adapter_source, git

OWNERS = "_echo/data/tests/owners"
PERMA = "_echo/data/tests/perma/red.json"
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

    def owners_file(self, name: str) -> dict:
        return json.loads((self.repo / OWNERS / f"{name}.json").read_text(encoding="utf-8"))

    def head(self) -> tuple[str, list[str]]:
        """HEAD's subject and the files it changed."""
        out = subprocess.run(["git", "-C", str(self.repo), "show", "--name-only", "--format=%s", "HEAD"],
                             capture_output=True, text=True).stdout.split("\n")
        return out[0], [l for l in out[1:] if l]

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
        self.record("7", "--chain", "chain/x", "--area", "api", "--area", "db")
        self.assertEqual(self.owners_file("7"), {"task": 7, "chain": "chain/x", "areas": ["api", "db"],
                                                 "tests": ["fake:t1", "fake:t2"]})
        self.assertEqual(self.head(), ("#7 tests: owner of 2 new test(s)", [f"{OWNERS}/7.json"]))
        self.assertEqual(git_status(self.repo), "")
        self.assertIn("no new test on this branch", self.record("7").stdout)
        self.commit("more.fake", "t1\nt2\nt3\n")  # the work came back and added one
        self.write("half.txt", "not the agent's commit to make\n")
        r = self.record("7", "--area", "ui")  # a later call with less: the chain and areas it had stay
        self.assertIn(f"owners: 1 new test(s) of #7 in {OWNERS}/7.json, committed: fake:t3", r.stdout)
        self.assertEqual(self.owners_file("7"), {"task": 7, "chain": "chain/x", "areas": ["api", "db", "ui"],
                                                 "tests": ["fake:t1", "fake:t2", "fake:t3"]})
        self.assertEqual(self.head(), ("#7 tests: owner of 1 new test(s)", [f"{OWNERS}/7.json"]))  # only its file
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
        r = self.record("2", "--chain", "chain/c", "--base", "chain/c")
        self.assertEqual(self.owners_file("2")["tests"], ["fake:n1"])
        unowned = [l for l in r.stdout.splitlines() if l.startswith(module("tests.engine").UNOWNED)]
        self.assertEqual(len(unowned), 1, r.stdout)
        self.assertIn("2 test(s) in no catalog file and in no file this branch changed, so not #2's: fake:a1, fake:a2",
                      unowned[0])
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

    def test_owners_marks_ids_no_adapter_lists_any_more(self):
        """A deleted or renamed test keeps its catalog entry, marked gone in the text and `listed: false` in JSON."""
        self.seed_owners()
        self.commit("more.fake", "t1\n")
        self.record("7", "--chain", "chain/x", "--area", "api")
        self.commit("more.fake", "t1b\n")  # renamed
        self.commit("base.fake", "b1b\n")  # renamed
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "fake:b1  base  (no longer listed)",
            "fake:t1  #7  chain/x  api  (no longer listed)",
            "2 tests",
        ])
        rows = {row["id"]: row for row in json.loads(self.run_tests("owners", "--json").stdout)}
        self.assertEqual(rows["fake:t1"], {"id": "fake:t1", "task": 7, "chain": "chain/x", "areas": ["api"],
                                           "listed": False})
        self.assertEqual(rows["fake:b1"], {"id": "fake:b1", "task": None, "chain": None, "areas": [],
                                           "listed": False})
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
        self.record("7", "--chain", "chain/x")  # 7: fake:t1, fake:t2
        self.commit("more.fake", "t1\n")  # t2 deleted; t1 still listed
        self.commit("base.fake", "b1b\n")  # b1 renamed; k1 still listed
        r = self.run_tests("owners")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "fake:b1  base  (no longer listed)",
            "fake:k1  base",
            "fake:t1  #7  chain/x  -",
            "fake:t2  #7  chain/x  -  (no longer listed)",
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
        self.assertEqual(self.owners_file("7"), {"task": 7, "chain": None, "areas": [], "tests": ["fake:broken"]})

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
        """A task that fixes tests is given them: --task runs them though another task or base.json owns them."""
        self.seed_owners()
        r = self.run_tests("owners", "bind", "--task", "7", "--chain", "chain/r", "--id", "fake:b1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.owners_file("7"), {"task": 7, "chain": "chain/r", "areas": [], "tests": ["fake:b1"]})
        self.assertEqual(self.head(), ("#7 tests: bound 1 test(s)", [f"{OWNERS}/7.json"]))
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
