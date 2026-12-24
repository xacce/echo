"""Exercise the public command against real dev commits, the task store and a script instance."""
import json
import subprocess
import sys

from echo import testkit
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

    def setup_project(self, size=8, names=None, loop=False):
        self.env = {}
        self.p = p = self.project(units=["upkeep", "script-gates", "runner"], local={
            "requires": {name: ">=1" for name in ("upkeep", "script-gates", "runner", "pr", "slots", "tasks")},
            "commands": testkit.STAND_COMMANDS,
            "configure": {"upkeep": {"validators": names or ["words"], "lines": size},
                          "slots": {"count": 2, "tags": {"Work": [1], "Upkeep": [2]}},
                          "pr": {"dev": "develop", "gh_user": "owner"}, "runner": {"poll_seconds": 0.01}}},
            files={FILE: "0\n" if loop else "".join(f"line {i}\n" for i in range(1, 31)),
                   SCRIPT: LOOP if loop else "# clean\n",
                   SCRIPT[:-2] + "json": json.dumps(PASSPORT)})
        cmd = testkit.stand_in(p, "agent", AGENT if loop else "raise AssertionError('unexpected model call')")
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

    def test_incomplete_answer_releases_the_pick(self):
        self.setup_project(size=50)
        self.p.write(SCRIPT, "raise SystemExit(2)\n")
        self.p.git("commit", "-qam", "unavailable")
        job = self.call("upkeep", "run")["picks"][0]
        self.drain()
        answer = self.call("upkeep-tasks", "result", str(job["id"]))
        self.assertEqual("blocked", answer["status"])
        self.assertEqual(job["entries"], self.call("upkeep", "run")["picks"][0]["entries"])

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
