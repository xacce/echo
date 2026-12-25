"""Exercise the public command against real dev commits, the task store and a script instance."""
import json
import subprocess
import sys

from echo import build, testkit
from echo.testkit import TestCase

FILE = "пример file.txt"
SCRIPT = "_echo/local/script-validators/words.py"
PASSPORT = {"extensions": [".txt"], "description": "Check words", "kinds": ["word"], "grades": ["A"]}


LOOP = r'''
import json, subprocess, sys
entry, = json.load(sys.stdin)["entries"]
# Simulate a rule that passes verification but objects again on the next scan.
if subprocess.check_output(["git", "branch", "--show-current"]).startswith(b"upkeep/"):
    print(json.dumps(dict(path=entry["path"], line=1, kind="word", grade="A", why="increment")))
'''

AGENT = r'''
import json, os, subprocess, sys
from pathlib import Path


def echo(*args):
    return subprocess.check_output([sys.executable, "_echo/client/echo.py", *args], encoding="utf-8")


tid = os.environ["ECHO_TASK_SCOPE"]
task = json.loads(echo("tasks", "show", tid, "--json"))
if task["type"] == "upkeep-fix":
    path, = Path(".").glob("*.txt")
    path.write_text(str(int(path.read_text()) + 1) + "\n")
    subprocess.run(["git", "commit", "-qam", "increment"], check=True)
    echo("tasks", "section", tid, "result", "Incremented")
    echo("upkeep-tasks", "check", tid)
elif task["type"] == "owner-check":
    echo("tasks", "section", tid, "opinion", "OK")
else:
    assert task["type"] == "chain-end"
echo("tasks", "move", tid, "done")
'''

GH = r'''
import json, os, subprocess, sys
from pathlib import Path


def git(*args):
    return subprocess.check_output(["git", "-C", os.environ["CLONE"], *args], text=True).strip()


file = Path(os.environ["PRS"])
prs = json.loads(file.read_text()) if file.exists() else {}
args = sys.argv[1:]
if args[:2] == ["auth", "token"]:
    print("test")
    sys.exit(0)
if args[:2] == ["pr", "create"]:
    head = args[args.index("--head") + 1]
    url = "https://example.test/pr/" + str(len(prs)+1)
    prs[head] = dict(url=url, base=args[args.index("--base") + 1], state="OPEN", headRefName=head)
    print(url)
elif args[:2] == ["pr", "view"]:
    pr = next((p for p in prs.values() if args[2] in (p["url"], p["headRefName"])), None)
    if not pr:
        sys.exit("no pull requests found")
    print(json.dumps(pr))
elif args[:2] == ["pr", "merge"]:
    pr = next(p for p in prs.values() if p["url"] == args[2])
    base = pr["base"]
    git("fetch", "-q", "origin")
    head = git("rev-parse", "origin/" + pr["headRefName"])
    git("checkout", "-q", "-B", base, "origin/" + base)
    git("merge", "-q", "--no-ff", "-m", "merge", head)
    git("push", "-q", "origin", base)
    pr.update(state="MERGED", headRefOid=head, mergeCommit={"oid": git("rev-parse", "HEAD")})
else:
    sys.exit(str(args))
file.write_text(json.dumps(prs))
'''


class Picker(TestCase):
    tags = ("cpu-low", "disk-mid")

    def setup_project(self, size=8, names=None, loop=False, files=None):
        self.env = {}
        self.p = p = self.project(units=["upkeep", "script-gates", "runner"], local={
            "requires": {name: ">=1" for name in ("upkeep", "gates", "script-gates", "runner", "pr", "slots", "tasks")},
            "commands": testkit.STAND_COMMANDS,
            "configure": {"upkeep": {"validators": names or ["words"], "lines": size},
                          "slots": {"count": 2, "tags": {"Work": [1], "Upkeep": [2]}},
                          "pr": {"dev": "develop", "gh_user": "owner"}, "runner": {"poll_seconds": 0.01}}},
            files={FILE: "0\n" if loop else "".join(f"line {i}\n" for i in range(1, 31)),
                   SCRIPT: LOOP if loop else "# clean\n",
                   SCRIPT[:-2] + "json": json.dumps(PASSPORT), **(files or {})})
        unexpected = (f"from pathlib import Path\nPath({str(p.tmp / 'model-called')!r}).touch()\n"
                      "raise AssertionError('unexpected model call')")
        cmd = testkit.stand_in(p, "agent", AGENT if loop else unexpected)
        testkit.stand_registry(p, dict.fromkeys(["medium", "review", "high", "text"], cmd),
                               ["upkeep-tasks", "matt-flow"], in_process=True)
        p.git("add", "-A")
        p.git("commit", "-qm", "stand")
        p.git("switch", "-qc", "develop")

    def call(self, *args):
        r = self.p.run(*args, env=self.env)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_preview_uses_dev_and_reserves_nothing(self):
        self.setup_project()
        p = self.p
        for line in (10, 25):
            p.write(FILE, (p.root / FILE).read_text().replace(f"line {line}\n", f"new {line}\n"))
            p.git("commit", "-qam", "edit")
        p.git("switch", "-q", "main")
        preview = self.call("upkeep", "run", "--dry-run")
        self.assertEqual([], self.call("tasks", "list", "--json"))
        first = preview["picks"][0]
        self.assertEqual("changed", first["why"][0]["reason"])
        self.assertIn([23, 27], first["entries"][0]["ranges"])
        self.assertIn("unseen", str(first["why"]))
        self.assertEqual(FILE, first["entries"][0]["path"])
        actual = self.call("upkeep", "run")["picks"][0]
        self.assertEqual(first["entries"], actual["entries"])
        self.assertEqual("open", self.call("tasks", "show", str(actual["id"]), "--json")["status"])

    def test_unknown_aborts_before_submission(self):
        self.setup_project(names=["words", "absent"])
        result = self.p.run("upkeep", "run")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("absent", result.stderr)
        self.assertEqual([], self.call("tasks", "list", "--json"))

    def test_guard_reserves_content_and_leaves_new_prefix_available(self):
        self.setup_project(size=2, files={FILE: "A\nB\n"})
        self.call("upkeep", "run")
        self.p.write(FILE, "X\nA\nB\n")
        self.p.git("commit", "-qam", "insert before reserved lines")
        job, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual([dict(path=FILE, ranges=[[1, 1]])], job["entries"])

    def test_partial_revert_and_block_move_preserve_distinct_answers(self):
        self.setup_project(size=20, files={FILE: "a\nb\nc\n", "blocks.txt": "a\nb\nc\nd\ne\nf\n"})
        self.call("upkeep", "run")
        self.drain()
        p = self.p
        p.write(FILE, "b\nc\n")
        p.git("commit", "-qam", "remove a")
        p.write(FILE, "b\nc\nZ\n")
        p.git("commit", "-qam", "unrelated addition")
        self.call("upkeep", "run")
        self.drain()
        p.write(FILE, "a\nb\nc\nZ\n")
        p.write("blocks.txt", "d\ne\nf\na\nb\nc\n")
        p.git("commit", "-qam", "restore a and swap blocks")
        self.assertEqual([], self.call("upkeep", "run")["picks"])

    def test_other_picker_can_reconcile_but_cannot_read_the_original_scan(self):
        self.setup_project(size=1, files={FILE: "a\nb\n"})
        a, b = [str(self.call("tasks", "add", title, "--model-tag", "medium", "--json")["id"])
                for title in ("First picker", "Next picker")]
        self.env["ECHO_TASK_SCOPE"] = a
        first, = self.call("upkeep", "run")["picks"]
        self.env.clear()
        self.drain()
        self.env["ECHO_TASK_SCOPE"] = b
        preview, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual([[2, 2]], preview["entries"][0]["ranges"])
        self.env.clear()
        second, = self.call("upkeep", "run")["picks"]
        self.assertEqual([[2, 2]], second["entries"][0]["ranges"])
        self.env["ECHO_TASK_SCOPE"] = b
        for job in (first, second):
            denied = self.p.run("upkeep-tasks", "result", str(job["id"]), env=self.env)
            self.assertNotEqual(0, denied.returncode)
        self.assertEqual([], self.call("upkeep", "run")["picks"])

    def test_package_override_tracks_initializer_and_relative_import(self):
        self.setup_project(size=100000, names=["custom"])
        p = self.p
        original = p.api("script-gates").unit.path / "py/echo_ext/script_gates/scripts.py"
        doc = p.local_doc()
        doc["override"] = {"script-gates:scripts": {"base": build.sha(build.content(original)),
                                                    "run": "rules:check"}}
        p.local(doc)
        module = "_echo/local/src/rules/__init__.py"
        helper = "_echo/local/src/rules/helper.py"
        code = ("from . import helper\n"
                "def check(api, data):\n"
                "    return dict(validators=[helper.NAME], violations=[], unchecked=[])\n")
        p.write(module, code)
        p.write(helper, "NAME = 'custom'\n")
        p.git("add", "-A")
        p.git("commit", "-qm", "override installed kind")
        self.call("upkeep", "run")
        self.drain()
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        for path, text in ((module, code + "# new rule\n"), (helper, "NAME = 'custom'  # revision\n")):
            p.write(path, text)
            p.git("commit", "-qam", "update rule")
            job, = self.call("upkeep", "run", "--dry-run")["picks"]
            self.assertIn(FILE, [e["path"] for e in job["entries"]])
            p.git("revert", "--no-edit", "HEAD")

    def test_insert_above_queued_range_releases_it_without_answering_for_shifted_code(self):
        self.setup_project(size=1, files={FILE: "A\nB\n"})
        first, = self.call("upkeep", "run")["picks"]
        self.assertEqual([[1, 1]], first["entries"][0]["ranges"])
        self.drain()
        second, = self.call("upkeep", "run")["picks"]
        self.assertEqual([[2, 2]], second["entries"][0]["ranges"])
        self.p.write(FILE, "X\nA\nB\n")
        self.p.git("commit", "-qam", "shift queued lines")
        self.drain()
        answer = self.call("upkeep-tasks", "result", str(second["id"]))
        self.assertTrue(answer["stale"])
        self.assertEqual("not checked", answer["outcomes"][0]["outcome"])
        for line in (1, 3):
            job, = self.call("upkeep", "run")["picks"]
            self.assertEqual([[line, line]], job["entries"][0]["ranges"])
        self.assertEqual([], self.call("upkeep", "run")["picks"])

    def test_unrelated_dev_commit_still_advances_coverage(self):
        self.setup_project(size=2, files={FILE: "A\nB\n", "notes.md": "before\n"})
        job, = self.call("upkeep", "run")["picks"]
        task = self.call("tasks", "show", str(job["id"]), "--json")
        self.assertEqual(self.p.git("rev-parse", "HEAD").strip(), task["fields"]["selection"]["expected_commit"])
        self.p.write("notes.md", "after\n")
        self.p.git("commit", "-qam", "unrelated")
        self.drain()
        answer = self.call("upkeep-tasks", "result", str(job["id"]))
        self.assertEqual(self.p.git("rev-parse", "HEAD").strip(), answer["commit"])
        self.assertEqual("clean", answer["outcomes"][0]["outcome"])
        self.assertEqual([], self.call("upkeep", "run")["picks"])

    def test_direct_start_without_commit_is_independent_of_picker_memory(self):
        self.setup_project(size=1, files={FILE: "A\nB\n"})
        pick = {"entries": [{"path": FILE, "ranges": [[2, 2]]}], "validators": ["words"]}
        result = self.p.run("upkeep-tasks", "start", "-", input=json.dumps(pick))
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        tid = json.loads(result.stdout)["id"]
        self.p.write(FILE, "X\nA\nB\n")
        self.p.git("commit", "-qam", "shift unguarded lines")
        self.drain()
        answer = self.call("upkeep-tasks", "result", str(tid))
        self.assertEqual("clean", answer["outcomes"][0]["outcome"])
        self.assertEqual(self.p.git("rev-parse", "HEAD").strip(), answer["commit"])
        job, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual([[1, 1]], job["entries"][0]["ranges"])

    def test_empty_validator_filters_are_errors_even_on_preview(self):
        self.setup_project()
        p = self.p
        doc = p.local_doc()
        doc["configure"]["script-gates"] = {"validators": {"words": {"paths": []}}}
        p.local(doc)
        p.git("commit", "-qam", "empty paths")
        for field in ("paths", "extensions"):
            if field == "extensions":
                p.git("revert", "--no-edit", "HEAD")
                p.write(SCRIPT[:-2] + "json", json.dumps(dict(PASSPORT, extensions=[])))
                p.git("commit", "-qam", "empty extensions")
            r = p.run("upkeep", "run", "--dry-run")
            self.assertNotEqual(0, r.returncode)
            self.assertIn("words", r.stderr)
            self.assertIn(field, r.stderr)

    def test_initial_origins_survive_repeated_blocks_and_a_rebuilt_file(self):
        repeated = "one\ntwo\nthree\nfour\n" * 60
        self.setup_project(size=300, files={FILE: repeated, "short.txt": "a\nb\nc\n"})
        p = self.p
        self.call("upkeep", "run")
        self.drain()
        p.write(FILE, "prefix\n" + repeated)
        for body in ("b\nc\n", "x\nb\nc\n", "a\nb\nc\n"):
            p.write("short.txt", body)
            p.git("commit", "-qam", "edit")
        job, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual([dict(path=FILE, ranges=[[1, 3]])], job["entries"])

    def test_stale_answers_get_a_turn_under_constant_new_changes(self):
        self.setup_project(size=2, files={FILE: "checked\n"})
        self.call("upkeep", "run")
        self.drain()
        p = self.p
        p.write(SCRIPT, "# version two\n")
        for day in range(1, 5):
            for suffix in ("a", "b"):
                p.write(f"{day}{suffix}.txt", "fresh\n")
            p.git("add", "-A")
            p.git("commit", "-qm", "daily additions")
            job, = self.call("upkeep", "run")["picks"]
            if day == 4:
                self.assertIn(dict(path=FILE, ranges=[[1, 1]]), job["entries"])
                self.assertEqual("changed", job["why"][0]["reason"])

    def test_disabling_half_a_bundle_pair_leaves_the_local_validator(self):
        tmp = testkit.temp_root()
        self.addCleanup(testkit.remove_tree, tmp)
        unit = tmp / "word-rules"
        folder = unit / "script-validators"
        folder.mkdir(parents=True)
        (unit / "unit.json").write_text(json.dumps(dict(name="word-rules", description="rules", api=1,
                                                       requires={"script-gates": ">=1"})), encoding="utf-8")
        (folder / "words.json").write_text(json.dumps(dict(PASSPORT, extensions=[".abc"])), encoding="utf-8")
        (folder / "words.py").write_text("# disabled", encoding="utf-8")
        self.env = {}
        self.p = self.project(units=["upkeep", "script-gates"], extra=[unit], local={
            "requires": {"upkeep": ">=1", "script-gates": ">=1", "word-rules": ">=1"},
            "disable": ["word-rules:script-validators/words.py"],
            "configure": {"upkeep": {"validators": ["words"]}}},
            files={FILE: "local\n", "ignored.abc": "disabled\n", SCRIPT: "# local",
                   SCRIPT[:-2] + "json": json.dumps(PASSPORT)})
        job, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual([dict(path=FILE, ranges=[[1, 1]])], job["entries"])

    def test_explicit_coverage_exclusion_frees_budget_until_scope_changes(self):
        self.setup_project(size=1, names=["custom"], files={"0.md": "intro\n", "1.py": "pass\n"})
        p = self.p
        doc = p.local_doc()
        doc["contrib"] = {"gates:kinds": [{"id": "custom", "run": "custom:check"}]}
        p.local(doc)
        handler = '''
def check(api, data):
    covered = [e["path"] for e in data["entries"] if e["path"].endswith(".py")]
    return dict(validators=["custom"], coverage={"custom": covered}, violations=[], unchecked=[])
'''
        p.write("_echo/local/src/custom.py", handler)
        p.git("add", "-A")
        p.git("commit", "-qm", "register custom kind")
        # The registration commit is itself a recent change. Put the two inputs ahead of it.
        p.write("1.py", "print(1)\n")
        p.git("commit", "-qam", "code")
        p.write("0.md", "updated\n")
        p.git("commit", "-qam", "manual")
        first, = self.call("upkeep", "run")["picks"]
        self.assertEqual("0.md", first["entries"][0]["path"])
        self.drain()
        result = self.call("upkeep-tasks", "result", str(first["id"]))
        self.assertEqual("not checked", result["outcomes"][0]["outcome"])
        second, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual("1.py", second["entries"][0]["path"])
        p.write("_echo/local/src/custom.py", handler.replace(".py", ".md"))
        p.git("commit", "-qam", "change coverage")
        p.write("0.md", "temporarily different\n")
        p.git("commit", "-qam", "touch manual")
        p.git("revert", "--no-edit", "HEAD")
        again, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual("0.md", again["entries"][0]["path"])

    def test_scoped_custom_rule_filters_ranges_and_tracks_its_resource_only(self):
        self.setup_project(size=1, names=["annotated"])
        p = self.p
        doc = p.local_doc()
        doc["contrib"] = {"gates:kinds": [{"id": "annotations", "run": "annotations:check"}]}
        p.local(doc)
        p.write("_echo/local/rules.md", "@")
        p.write("_echo/local/src/annotations.py", '''
def check(api, data):
    marker = api.unit.resource("rules.md").read_text()
    covered = []
    for entry in data["entries"]:
        lines = (api.project.root / entry["path"]).read_text(encoding="utf-8").splitlines()
        if any(marker in line for a, b in entry["ranges"] for line in lines[a-1:b]):
            covered.append(entry["path"])
    return dict(validators=["annotated"], coverage={"annotated": covered}, violations=[], unchecked=[])
''')
        p.git("add", "-A")
        p.git("commit", "-qm", "register")
        p.write(FILE, "plain\n@marked\n")
        p.git("commit", "-qam", "input")
        owner = self.call("tasks", "add", "Picker", "--model-tag", "medium", "--json")
        self.env["ECHO_TASK_SCOPE"] = str(owner["id"])
        for line in (1, 2):
            job, = self.call("upkeep", "run")["picks"]
            self.assertEqual([dict(path=FILE, ranges=[[line, line]])], job["entries"])
            scope = self.env.pop("ECHO_TASK_SCOPE")
            self.drain()
            self.env["ECHO_TASK_SCOPE"] = scope
        doc["configure"]["upkeep"]["lines"] = 100000
        p.local(doc)
        p.git("commit", "-qam", "budget only")
        job, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertNotIn(FILE, [entry["path"] for entry in job["entries"]])
        p.write("_echo/local/rules.md", "plain")
        p.git("commit", "-qam", "new marker")
        job, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertIn(dict(path=FILE, ranges=[[1, 2]]), job["entries"])

    def test_identical_lines_belong_to_their_own_files_and_functions(self):
        body = "def a():\n    return None\ndef b():\n    return None\n"
        self.setup_project(size=2, files={FILE: body, "a.txt": "def c():\n    return None\n"})
        first, = self.call("upkeep", "run")["picks"]
        # One Upkeep slot. A second scan waiting on it can outlive runner --once.
        self.drain()
        second, = self.call("upkeep", "run")["picks"]
        self.assertEqual([dict(path="a.txt", ranges=[[1, 2]])], first["entries"])
        self.assertEqual([dict(path=FILE, ranges=[[1, 2]])], second["entries"])
        self.drain()
        for job in (first, second):
            answer = self.call("upkeep-tasks", "result", str(job["id"]))
            self.assertEqual("done", answer["status"], answer)
            self.assertEqual("clean", answer["outcomes"][0]["outcome"])
        self.p.write(FILE, "def b():\n    return None\n")
        self.p.git("commit", "-qam", "remove the checked function")
        remaining, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual([dict(path=FILE, ranges=[[1, 2]])], remaining["entries"])

    def test_old_share_prefers_unseen_edits_to_a_previous_versions_answers(self):
        self.setup_project(size=2, files={FILE: "checked\n"})
        self.call("upkeep", "run")
        self.drain()
        p = self.p
        p.write(SCRIPT, "# version two\n")
        p.write(FILE, "checked\nearlier\n")
        p.git("commit", "-qam", "earlier")
        p.write(FILE, "checked\nearlier\nlatest\n")
        p.git("commit", "-qam", "latest")
        job, = self.call("upkeep", "run")["picks"]
        self.assertEqual(3, job["why"][0]["first"])
        self.assertEqual([[2, 3]], job["entries"][0]["ranges"])
        stale, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual([[1, 1]], stale["entries"][0]["ranges"])
        self.assertEqual("older validator", stale["why"][0]["reason"])

    def test_no_task_created_replans_after_slot_and_settings_change(self):
        self.setup_project()
        p = self.p
        doc = p.local_doc()
        tags = doc["configure"]["slots"]["tags"]
        tags.pop("Upkeep")
        p.local(doc)
        p.git("commit", "-qam", "no upkeep slot")
        failed = p.run("upkeep", "run")
        self.assertNotEqual(0, failed.returncode)
        self.assertIn("Upkeep", failed.stderr)
        self.assertEqual([], self.call("tasks", "list", "--json"))
        tags["Upkeep"] = [2]
        doc["configure"]["upkeep"] = dict(validators=["other"], lines=1)
        p.local(doc)
        p.write("_echo/local/script-validators/other.py", "# clean\n")
        p.write("_echo/local/script-validators/other.json", json.dumps(PASSPORT))
        p.write(FILE, (p.root / FILE).read_text().replace("line 22", "newest"))
        p.git("add", "-A")
        p.git("commit", "-qm", "switch validators")
        for args in (["--dry-run"], []):
            job, = self.call("upkeep", "run", *args)["picks"]
            self.assertEqual("other", job["validator"])
            self.assertEqual([[22, 22]], job["entries"][0]["ranges"])

    def test_daily_edits_leave_room_for_old_code_while_previous_scans_are_open(self):
        self.setup_project(size=5)
        p = self.p
        # An earlier edit remains eligible throughout. Each newer edit must lead its portion.
        p.write(FILE, (p.root / FILE).read_text().replace("line 7\n", "earlier\n"))
        p.git("commit", "-qam", "earlier")
        requested = set()
        for day, line in enumerate((26, 19, 12), 1):
            p.write(FILE, (p.root / FILE).read_text().replace(f"line {line}\n", f"day {day}\n"))
            p.git("commit", "-qam", f"day {day}")
            job, = self.call("upkeep", "run")["picks"]
            entry, = job["entries"]
            self.assertEqual(("changed", line), (job["why"][0]["reason"], job["why"][0]["first"]))
            chosen = {n for a, b in entry["ranges"] for n in range(a, b + 1)}
            self.assertEqual(5, len(chosen))
            self.assertIn(day, chosen)
            self.assertNotIn(7, chosen)
            self.assertTrue(requested.isdisjoint(chosen))
            requested.update(chosen)
        next_job, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual(7, next_job["why"][0]["first"])

    def test_budget_is_shared_by_distinct_validators_and_respects_their_passports(self):
        self.setup_project(size=8, names=["words", "short", "words"])
        p = self.p
        p.write("_echo/local/script-validators/short.json", json.dumps(dict(PASSPORT, extensions=[".abc"])))
        p.write("_echo/local/script-validators/short.py", "raise AssertionError('preview ran validator')")
        p.write("tiny.abc", "line 1\nline 2\n")
        p.git("add", "-A")
        p.git("commit", "-qm", "another rule")
        p.git("switch", "-q", "main")
        report = self.call("upkeep", "run", "--dry-run")
        self.assertEqual(2, len(report["picks"]))
        self.assertEqual({"words": [{"path": FILE, "ranges": [[1, 6]]}],
                          "short": [{"path": "tiny.abc", "ranges": [[1, 2]]}]},
                         {job["validator"]: job["entries"] for job in report["picks"]})

    def test_open_scans_skip_forward_and_dropped_ranges_return(self):
        self.setup_project(size=15)
        first = self.call("upkeep", "run")["picks"][0]
        second = self.call("upkeep", "run")["picks"][0]
        self.assertEqual([[1, 15]], first["entries"][0]["ranges"])
        self.assertEqual([[16, 30]], second["entries"][0]["ranges"])
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        r = self.p.run("tasks", "move", str(first["id"]), "dropped", "--reason", "cancelled")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        again = self.call("upkeep", "run")["picks"][0]
        self.assertEqual(first["entries"], again["entries"])
        self.assertNotEqual(first["id"], again["id"])

    def drain(self):
        run = subprocess.run([sys.executable, "_echo/client/echo.py", "runner", "start", "--once"],
                             cwd=self.p.root, env=self.p.env(**self.env), capture_output=True, text=True,
                             encoding="utf-8", timeout=240)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)

    def test_answer_follows_content_and_version(self):
        self.setup_project(size=50)
        p = self.p
        job = self.call("upkeep", "run")["picks"][0]
        self.drain()
        answer = self.call("upkeep-tasks", "result", str(job["id"]))
        self.assertEqual("clean", answer["outcomes"][0]["outcome"])
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        p.git("mv", FILE, "new name.txt")
        p.git("commit", "-qm", "rename")
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        p.write("new name.txt", "inserted\n" + (p.root / "new name.txt").read_text())
        p.git("commit", "-qam", "shift")
        shifted = self.call("upkeep", "run", "--dry-run")["picks"][0]
        self.assertEqual([{"path": "new name.txt", "ranges": [[1, 3]]}], shifted["entries"])
        p.git("revert", "--no-edit", "HEAD")
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        p.write(SCRIPT, "# changed validator\n")
        p.git("commit", "-qam", "new version")
        due = self.call("upkeep", "run", "--dry-run")["picks"][0]
        self.assertEqual("older validator", due["why"][0]["reason"])
        self.assertEqual([[1, 30]], due["entries"][0]["ranges"])
        p.git("revert", "--no-edit", "HEAD")
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        p.write(SCRIPT[:-2] + "json", json.dumps(dict(PASSPORT, description="Revised rules")))
        p.git("commit", "-qam", "passport only")
        revised, = self.call("upkeep", "run", "--dry-run")["picks"]
        self.assertEqual(due["entries"], revised["entries"])

    def test_incomplete_answer_releases_the_pick(self):
        self.setup_project(size=50)
        self.p.write(SCRIPT, "raise SystemExit(2)\n")
        self.p.git("commit", "-qam", "unavailable")
        job = self.call("upkeep", "run")["picks"][0]
        self.drain()
        answer = self.call("upkeep-tasks", "result", str(job["id"]))
        self.assertEqual("blocked", answer["status"])
        self.assertEqual(job["entries"], self.call("upkeep", "run")["picks"][0]["entries"])

    def test_idle_run_has_no_side_effects_on_tasks_or_agents_and_lost_memory_only_rechecks(self):
        self.setup_project(size=50)
        p = self.p
        first, = self.call("upkeep", "run")["picks"]
        self.drain()
        task = self.call("tasks", "show", str(first["id"]), "--json")
        self.assertEqual("done", task["status"])
        before = self.call("tasks", "list", "--json")
        idle = self.call("upkeep", "run")
        self.assertEqual([], idle["picks"])
        self.assertEqual("Nothing to check", idle["message"])
        after = self.call("tasks", "list", "--json")
        self.assertEqual(len(before), len(after))
        for old, current in zip(before, after):
            # Only the clock of the current status keeps ticking, even for done tasks.
            status = old["status"]
            elapsed = old["times"].pop(status)
            self.assertGreaterEqual(current["times"].pop(status), elapsed)
            self.assertEqual(old, current)
        self.assertFalse((p.tmp / "model-called").exists())

        # Simulate loss of just this unit's store. The project's task history survives.
        memory = p.api("upkeep").store("memory").path
        memory.rename(p.tmp / "lost-memory")
        repeated, = self.call("upkeep", "run")["picks"]
        self.assertEqual(first["entries"], repeated["entries"])
        self.assertNotEqual(first["id"], repeated["id"])
        self.assertEqual("done", self.call("tasks", "show", str(first["id"]), "--json")["status"])
        self.assertEqual([], self.call("upkeep", "run")["picks"])

    def test_third_consecutive_repair_needs_a_person_until_an_outside_edit(self):
        self.setup_project(loop=True)
        p = self.p
        p.git("switch", "-q", "main")
        clone, origin = str(p.tmp / "clone"), str(p.tmp / "origin.git")
        self.env = {"CLONE": clone, "ECHO_GH": str(p.tmp / "gh.py"), "PRS": str(p.tmp / "prs")}
        (p.tmp / "gh.py").write_text(GH, encoding="utf-8")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", origin], check=True)
        p.git("remote", "add", "origin", origin)
        p.git("push", "-q", "origin", "main", "develop")
        p.git("remote", "set-head", "origin", "main")
        subprocess.run(["git", "clone", "-q", origin, clone], check=True)
        p.git("-C", clone, "config", "user.name", "test")
        p.git("-C", clone, "config", "user.email", "test@example.test")
        for _ in range(3):
            job, = self.call("upkeep", "run")["picks"]
            self.drain()
            answer = self.call("upkeep-tasks", "result", str(job["id"]))
            self.assertEqual("done", answer.get("land_status"), answer)
        report = self.call("upkeep", "run")
        self.assertEqual([], report["picks"])
        self.assertEqual([dict(validator="words", path=FILE, ranges=[[1, 1]])], report["review"])
        p.git("fetch", "-q", "origin")
        p.git("switch", "-qc", "outside", "origin/develop")
        p.write(FILE, "10\n")
        p.git("commit", "-qam", "outside edit")
        p.git("push", "-q", "origin", "HEAD:develop")
        report = self.call("upkeep", "run", "--dry-run")
        self.assertEqual([], report["review"])
        self.assertEqual(1, len(report["picks"]))
