"""The runner uses real slots and git, a local validator, stand-in agents and a local stand-in for gh."""
import json
import subprocess
import sys

from echo import testkit
from echo.testkit import TestCase

FILE = "пример file.txt"

PICKER = r'''
import json
from echo_ext.upkeep_tasks import upkeep


def pick(api, argv):
    if argv:
        print(json.dumps(upkeep.result(api, int(argv[0]))))
    else:
        print(json.dumps([upkeep.start(api, [{"path": "пример file.txt", "ranges": [[n, n]]}], ["words"])
                          for n in (1, 2)]))
    return 0
'''

KIND = r'''
import json
import os
import time
from pathlib import Path

from echo_ext.tasks.store import Store


def check(api, data):
    log = Path(os.environ["CHECK_LOG"])
    with Store(api, readonly=True, scoped=False) as store:
        held = [row for row in store.exclusion().table() if row["key"] == "dev" and row["held_by"]]
        assert not held, held
    if os.environ.get("PAIR"):
        # A separate rendezvous for scans and fixes. Both slots must be occupied at the same time.
        phase = "fix" if api.git("branch", "--show-current").startswith("task/") else "scan"
        marker = log.parent / (phase + "-" + api.project.root.name)
        marker.touch()
        deadline = time.monotonic() + 40
        while len(list(log.parent.glob(phase + "-*"))) < 2:
            if time.monotonic() >= deadline:
                raise RuntimeError("no second validator in " + phase)
            time.sleep(0.05)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps([api.project.root.name, data["entries"], data["only"]]) + "\n")
    found, missed = [], []
    for entry in data["entries"]:
        path = entry["path"]
        lines = (api.project.root / path).read_text(encoding="utf-8").splitlines()
        for a, b in entry["ranges"] or [[1, len(lines)]]:
            for n in range(a, b + 1):
                if lines[n-1] == "ERROR":
                    missed.append({"validator": "words", "path": path, "why": "reader offline"})
                if lines[n-1] in ("BAD", "EXAMPLE", "URGENT"):
                    grade = "A" if lines[n-1] == "URGENT" else "Z"
                    found.append({"path": path, "line": n, "grade": grade, "kind": "word", "validator": "words",
                                  "why": "replace the stale word"})
    return {"validators": data["only"], "violations": found, "unchecked": missed}
'''

AGENT = r'''
import json, os, subprocess, sys
from pathlib import Path


def echo(*args):
    return subprocess.check_output([sys.executable, "_echo/client/echo.py", *args], encoding="utf-8")


tid = os.environ["ECHO_TASK_SCOPE"]
task = json.loads(echo("tasks", "show", tid, "--json"))
assert os.environ["ECHO_SLOT_TAG"] == "Upkeep"
if task["type"] == "upkeep-fix":
    prompt = sys.stdin.read()
    assert "replace the stale word" in prompt
    path = Path("пример file.txt")
    if "BAD" in path.read_text(encoding="utf-8"):
        assert '"grade": "A"' in prompt and '"grade": "Z"' in prompt
        path.write_text("OK\nOK\n", encoding="utf-8")
        Path("other.txt").write_text("OK\n", encoding="utf-8")
        subprocess.run(["git", "commit", "-qam", "replace stale words"], check=True)
        result = "Replaced stale words"
    else:
        result = "false 1: a quoted example in the documentation"
    echo("tasks", "section", tid, "result", result)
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


class Upkeep(TestCase):
    tags = ("cpu-low", "disk-mid")

    def setup_project(self, content, tagged=True, count=2):
        self.p = p = self.project(units=["upkeep-tasks", "runner"], local={
            "requires": {"upkeep-tasks": ">=1", "gates": ">=1", "runner": ">=1", "pr": ">=1", "slots": ">=4",
                         "tasks": ">=4"},
            "commands": {**testkit.STAND_COMMANDS, "pick": "picker:pick"},
            "configure": {"slots": {"count": count, "tags": {"Work": [1],
                                                            **({"Upkeep": list(range(2, count+1))} if tagged else {})}},
                          "pr": {"dev": "develop", "gh_user": "owner"}, "runner": {"poll_seconds": 0.01}},
            "contrib": {"gates:kinds": [{"id": "words", "run": "kind:check"}]}},
            files={"_echo/local/src/kind.py": KIND, "_echo/local/src/picker.py": PICKER,
                   FILE: "main\n", "other.txt": "original\n"})
        cmd = testkit.stand_in(p, "agent", AGENT)
        testkit.stand_registry(p, dict.fromkeys(["medium", "review", "high", "text"], cmd),
                               ["upkeep-tasks", "matt-flow"], in_process=True)
        p.git("add", "-A")
        p.git("commit", "-qm", "stand")
        p.git("switch", "-qc", "develop")
        p.write(FILE, content)
        p.git("commit", "-qam", "dev")
        self.head = p.git("rev-parse", "HEAD").strip()
        p.git("switch", "-q", "main")
        self.log, self.prs = p.tmp / "checks", p.tmp / "prs"
        self.env = {"CHECK_LOG": str(self.log), "PRS": str(self.prs), "ECHO_GH": str(p.tmp / "gh.py"),
                    "CLONE": str(p.tmp / "clone")}
        (p.tmp / "gh.py").write_text(GH, encoding="utf-8")

    def call(self, *args, **kw):
        r = self.p.run(*args, env=self.env, **kw)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return r.stdout

    def start(self, line=2, key="pick"):
        pick = {"entries": [{"path": FILE, "ranges": [[line, line]]}], "validators": ["words"]}
        return json.loads(self.call("upkeep-tasks", "start", "-", "--key", key, input=json.dumps(pick)))["id"]

    def drain(self, tid):
        run = subprocess.run([sys.executable, "_echo/client/echo.py", "runner", "start", "--once"],
                             cwd=self.p.root, env=self.p.env(**self.env), capture_output=True, text=True,
                             encoding="utf-8", timeout=240)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)
        return json.loads(self.call("upkeep-tasks", "result", str(tid)))

    def calls(self):
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def advance_dev(self, path, text):
        self.p.git("switch", "-q", "develop")
        self.p.write(path, text)
        self.p.git("commit", "-qam", "advance dev after start")
        self.p.git("switch", "-q", "main")
        return self.p.git("rev-parse", "develop").strip()

    def test_insert_above_retires_entire_guarded_pick_without_calling_the_gate(self):
        self.setup_project("first\nsecond\n")
        pick = {"entries": [{"path": FILE, "ranges": [[2, 2]]}, {"path": "other.txt"}],
                "validators": ["words"], "expected_commit": self.head}
        tid = json.loads(self.call("upkeep-tasks", "start", "-", input=json.dumps(pick)))["id"]
        self.advance_dev(FILE, "inserted\nfirst\nsecond\n")
        answer = self.drain(tid)
        self.assertEqual("done", answer["status"])
        self.assertTrue(answer["stale"])
        self.assertIsNone(answer["commit"])
        self.assertEqual(["not checked", "not checked"], [row["outcome"] for row in answer["outcomes"]])
        self.assertFalse(self.log.exists())
        self.assertNotIn("work", answer)

    def test_expected_commit_allows_an_unrelated_change(self):
        self.setup_project("first\nsecond\n")
        pick = {"entries": [{"path": FILE, "ranges": [[2, 2]]}], "validators": ["words"]}
        tid = json.loads(self.call("upkeep-tasks", "start", "-", "--expected-commit", self.head,
                                   input=json.dumps(pick)))["id"]
        head = self.advance_dev("other.txt", "changed\n")
        answer = self.drain(tid)
        self.assertEqual(head, answer["commit"])
        self.assertEqual("clean", answer["outcomes"][0]["outcome"])
        self.assertEqual([pick["entries"]], [entries for _, entries, _ in self.calls()])

    def test_removed_case_alias_is_stale_before_gate_resolution(self):
        self.setup_project("first\nsecond\n")
        self.p.git("config", "core.ignorecase", "true")
        pick = {"entries": [{"path": FILE.upper(), "ranges": [[2, 2]]}], "validators": ["words"]}
        tid = json.loads(self.call("upkeep-tasks", "start", "-", "--expected-commit", self.head,
                                   input=json.dumps(pick)))["id"]
        self.p.git("switch", "-q", "develop")
        self.p.git("mv", FILE, "renamed.txt")
        self.p.git("commit", "-qm", "rename before scan")
        self.p.git("switch", "-q", "main")
        answer = self.drain(tid)
        self.assertEqual("done", answer["status"])
        self.assertTrue(answer["stale"])
        self.assertFalse(self.log.exists())

    def test_unguarded_pick_keeps_requested_coordinates_on_new_dev(self):
        self.setup_project("first\nsecond\n")
        tid = self.start()
        head = self.advance_dev(FILE, "inserted\nfirst\nsecond\n")
        answer = self.drain(tid)
        self.assertEqual(head, answer["commit"])
        self.assertEqual("clean", answer["outcomes"][0]["outcome"])
        self.assertEqual([[{"path": FILE, "ranges": [[2, 2]]}]], [entries for _, entries, _ in self.calls()])

    def test_two_picks_on_dev_clean_and_unchecked_neither_makes_a_pr(self):
        self.setup_project("ERROR\nOK\n", count=3)
        clean, failed = self.start(), self.start(1, "other")
        self.assertNotEqual(clean, failed)
        answer = self.drain(clean)
        self.assertEqual(clean, self.start())
        self.assertEqual(("done", self.head, "clean"),
                         (answer["status"], answer["commit"], answer["outcomes"][0]["outcome"]))
        blocked = json.loads(self.call("upkeep-tasks", "result", str(failed)))
        self.assertEqual("blocked", blocked["status"])
        self.assertEqual("not checked", blocked["outcomes"][0]["outcome"])
        self.assertIn("reader offline", str(blocked["unchecked"]))
        calls = self.calls()
        self.assertTrue(all(slot in ("2", "3") for slot, _, _ in calls))
        self.assertCountEqual([[[{"path": FILE, "ranges": [[n, n]]}], ["words"]] for n in (2, 1, 1)],
                              [call[1:] for call in calls])
        self.assertEqual(2, len(json.loads(self.call("tasks", "list", "--json"))))
        self.assertFalse(self.prs.exists())

    def test_missing_tag_refuses_without_using_work(self):
        self.setup_project("OK\n", tagged=False)
        r = self.p.run("upkeep-tasks", "start", "-", input=json.dumps(
            {"entries": [{"path": FILE}], "validators": ["words"]}))
        self.assertNotEqual(0, r.returncode)
        self.assertIn("no slot has the tag Upkeep", r.stderr)
        self.assertFalse(self.log.exists())

    def test_scoped_picker_can_read_its_scan_and_repair_but_another_task_cannot(self):
        self.setup_project("OK\nEXAMPLE\n")
        picker, other = [str(json.loads(self.call("tasks", "add", title, "--model-tag", "medium", "--json"))["id"])
                         for title in ("Picker", "Other")]
        self.env["ECHO_TASK_SCOPE"] = picker
        tid = self.start()
        args = ("upkeep-tasks", "result", str(tid))
        self.assertEqual("open", json.loads(self.call(*args))["status"])
        del self.env["ECHO_TASK_SCOPE"]
        self.drain(tid)
        self.env["ECHO_TASK_SCOPE"] = picker
        answer = json.loads(self.call(*args))
        self.assertEqual("done", answer["work_status"])
        self.assertEqual("false", answer["outcomes"][0]["outcome"])
        denied = self.p.run(*args, env={"ECHO_TASK_SCOPE": other})
        self.assertNotEqual(0, denied.returncode)
        self.assertNotIn("quoted example", denied.stdout + denied.stderr)

    def test_false_positive_needs_no_dummy_commit(self):
        self.setup_project("OK\nEXAMPLE\n")
        answer = self.drain(self.start())
        self.assertEqual("done", answer["work_status"])
        self.assertEqual("false", answer["outcomes"][0]["outcome"])
        self.assertIn("quoted example", answer["result"])
        self.assertFalse(self.prs.exists())
        self.assertEqual(self.head, self.p.git("rev-parse", "develop").strip())

    def test_a_repair_chain_gets_no_critic_with_matt_flow_s_setting_on(self):
        p = self.project(units=["upkeep-tasks"], local={"requires": {"upkeep-tasks": ">=1", "matt-flow": ">=1"},
                                                        "configure": {"matt-flow": {"critic": True}}})
        upkeep = testkit.module("upkeep-tasks.upkeep")
        flow = upkeep.flow
        flow.bind(p.api("upkeep-tasks").of("matt-flow"))
        self.assertTrue(flow.settings()["critic"])
        tid = flow.tasks("add", "Scan", "--type", "upkeep-scan", "--field", 'token="abcdefabcdef"')["id"]
        upkeep.make_plan(flow.tasks("show", str(tid)), {"violations": [{"path": FILE, "line": 1}]}, "HEAD")
        chain = sorted(flow.tasks("list", "--label", f"chain:upkeep-{tid}-abcdefabcdef"), key=lambda t: t["id"])
        self.assertEqual(["upkeep-fix", "owner-check", "tests", "chain-end", "merge-dev", "post-merge-tests", "land"],
                         [t["type"] for t in chain])
        self.assertEqual([], chain[0]["deps"])

    def test_project_picker_without_upkeep_runs_two_chains_concurrently_without_holding_dev(self):
        self.setup_project("EXAMPLE\nEXAMPLE\n", count=3)
        self.env["PAIR"] = "1"
        ids = json.loads(self.call("local", "pick"))
        self.drain(ids[0])
        answers = [json.loads(self.call("local", "pick", str(tid))) for tid in ids]
        for field in ("chain", "work", "land"):
            self.assertNotEqual(answers[0][field], answers[1][field])
        for line, answer in enumerate(answers, 1):
            self.assertEqual("done", answer["work_status"])
            row, = answer["outcomes"]
            self.assertEqual(([[line, line]], "false", line), (row["ranges"], row["outcome"], row["false"][0]["line"]))
        for phase in ("scan", "fix"):
            for slot in ("2", "3"):
                self.assertTrue((self.p.tmp / f"{phase}-{slot}").exists())
        self.assertFalse(self.prs.exists())

    def test_all_grades_are_fixed_rechecked_reviewed_and_landed_through_matt_flow(self):
        self.setup_project("URGENT\nBAD\n")
        p = self.p
        origin = str(p.tmp / "origin.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", origin], check=True)
        p.git("remote", "add", "origin", origin)
        p.git("push", "-q", "origin", "main", "develop")
        p.git("remote", "set-head", "origin", "main")
        subprocess.run(["git", "clone", "-q", origin, self.env["CLONE"]], check=True)
        for k, v in (("user.name", "test"), ("user.email", "test@example.test")):
            p.git("-C", self.env["CLONE"], "config", k, v)
        pick = {"entries": [{"path": FILE, "ranges": None}], "validators": ["words"]}
        tid = json.loads(self.call("upkeep-tasks", "start", "-", input=json.dumps(pick)))["id"]
        answer = self.drain(tid)
        tasks = json.loads(self.call("tasks", "list", "--json"))
        self.assertEqual(["upkeep-scan", "upkeep-fix", "owner-check", "tests", "chain-end", "merge-dev",
                          "post-merge-tests", "land"], [t["type"] for t in sorted(tasks, key=lambda t: t["id"])])
        for task in tasks:
            self.assertEqual("done", task["status"], task)
            self.assertLess(task["priority"], 0)
            self.assertEqual("Upkeep", task["fields"]["matt_flow_slot_tag"])
            if task["type"] in ("upkeep-scan", "upkeep-fix"):
                self.assertNotIn("dev", task["exclusive"]["keys"])
        self.assertEqual("fixed", answer["outcomes"][0]["outcome"])
        self.assertEqual("done", answer["land_status"])
        self.assertEqual(2, len(self.calls()))
        slot, entries, validators = self.calls()[-1]
        self.assertEqual(("2", ["words"]), (slot, validators))
        self.assertCountEqual([{"path": f, "ranges": None} for f in (FILE, "other.txt")], entries)
        self.assertEqual(2, len(json.loads(self.prs.read_text())))
        p.git("fetch", "-q", "origin")
        self.assertEqual("OK\nOK", p.git("show", "origin/develop:" + FILE).strip())
