"""pr: task branches, PRs opened through checks and a fake gh, the push guard, the gh account, branch roles."""
import json
import subprocess
import tempfile
from pathlib import Path

from echo.host import remove_tree
from echo.testkit import TestCase

FAKE_GH = """import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps([sys.argv[1:], os.environ.get("GH_TOKEN")]) + "\\n")
if sys.argv[1:3] == ["auth", "token"]:
    if sys.argv[4] not in os.environ.get("FAKE_GH_USERS", "").split(","):
        print("no oauth token found for github.com account " + sys.argv[4], file=sys.stderr); sys.exit(1)
    print("tok-" + sys.argv[4]); sys.exit(0)
if sys.argv[1:3] == ["pr", "view"] and os.environ.get("FAKE_GH_VIEW_FAIL"):
    print("GraphQL: Could not resolve to a Repository", file=sys.stderr); sys.exit(1)
if sys.argv[1:3] == ["pr", "view"]:
    if "FAKE_GH_VIEW" not in os.environ:
        print("no pull requests found", file=sys.stderr); sys.exit(1)
    print(os.environ["FAKE_GH_VIEW"])
else:
    print("https://example.test/pr/1")
"""

GATE = {"name": "gate", "description": "a check before a PR.", "api": 1, "requires": {"pr": ">=1"},
        "contrib": {"pr:before": [{"id": "note", "run": "gate:note"}], "pr:after": [{"id": "log", "run": "gate:log"}]}}
GATE_PY = """def note(api, p):
    if not (api.project.root / "NOTE.md").exists():
        raise api.Refuse("add NOTE.md")
def log(api, p):
    (api.project.root.parent / "post.log").write_text(p["branch"] + " " + p["url"], encoding="utf-8")
"""


class PrTest(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="echo-pr-"))
        self.addCleanup(remove_tree, self.tmp)
        gate = self.tmp / "gate"
        (gate / "src").mkdir(parents=True)
        (gate / "unit.json").write_text(json.dumps(GATE), encoding="utf-8")
        (gate / "src" / "gate.py").write_text(GATE_PY, encoding="utf-8")
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.log = self.tmp / "gh.log"

    def proj(self, configure=None):
        p = self.project(units=["pr"], extra=[self.tmp / "gate"], local={"configure": {"pr": configure or {}}})
        self.origin = p.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        p.git("remote", "add", "origin", str(self.origin))
        p.git("push", "-q", "-u", "origin", "main")
        p.git("remote", "set-head", "origin", "main")
        return p

    def pr(self, p, *argv, **env):
        return p.run("pr", *argv, env={"ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.log), **env})

    def commit(self, p, name):
        p.write(name, "x\n")
        p.git("add", name)
        p.git("commit", "-q", "-m", name)

    def heads(self) -> str:
        return subprocess.run(["git", "ls-remote", "--heads", str(self.origin)], capture_output=True,
                              text=True).stdout

    def calls(self) -> list:
        return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def test_start_checks_open(self):
        p = self.proj()
        r = self.pr(p, "start", "t1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "branch task/t1 from origin/main"), r.stderr)
        self.commit(p, "feature.txt")
        r = self.pr(p, "open", "--title", "F")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("PR not opened. Do what the checks say", r.stderr)
        self.assertIn("gate:note: add NOTE.md", r.stderr)
        self.assertNotIn("task/t1", self.heads())
        self.assertEqual(self.calls(), [])
        self.commit(p, "NOTE.md")
        r = self.pr(p, "open", "--title", "F", "--body", "B")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("refs/heads/task/t1", self.heads())
        create = self.calls()[-1][0]
        self.assertEqual(create[:2], ["pr", "create"])
        self.assertIn("<!-- echo-pr: branch=task/t1 -->", create[create.index("--body") + 1])
        self.assertEqual((p.tmp / "post.log").read_text(), "task/t1 https://example.test/pr/1")
        n = len(self.calls())
        self.commit(p, "more.txt")
        r = self.pr(p, "open", "--title", "F", FAKE_GH_VIEW=json.dumps({"url": "https://example.test/pr/1",
                                                                         "state": "OPEN"}))
        self.assertEqual(r.stdout.strip(), "pushed to the open PR https://example.test/pr/1", r.stderr)
        self.assertEqual(len(self.calls()), n + 1)  # only a view

    def test_the_push_guard(self):
        p = self.proj({"dev": "develop", "staging": "stable"})
        zero = "0" * 40
        lines = {"task": f"refs/heads/task/x {'1' * 40} refs/heads/task/x {zero}\n",
                 "dev": f"refs/heads/develop {'1' * 40} refs/heads/develop {zero}\n",
                 "staging": f"refs/heads/stable {'1' * 40} refs/heads/stable {zero}\n",
                 "main": f"refs/heads/main {'1' * 40} refs/heads/main {zero}\n",
                 "tag": f"refs/tags/v1 {'1' * 40} refs/tags/v1 {zero}\n",
                 "delete": f"(delete) {zero} refs/heads/task/x {'1' * 40}\n"}
        for name, line in lines.items():
            r = p.run("git-hook", "pre-push", "origin", "url", input=line)
            self.assertEqual(r.returncode != 0, name == "task", (name, r.stdout, r.stderr))
        r = p.run("git-hook", "pre-push", "origin", "url", input=lines["task"], env={"ECHO_PR_PUSH": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_gh_account(self):
        p = self.proj({"gh_user": "owner"})
        self.pr(p, "start", "t1")
        self.commit(p, "NOTE.md")
        r = self.pr(p, "open", "--title", "F", FAKE_GH_USERS="me")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("gh: account owner (pr setting gh_user) is not logged in", r.stderr)
        self.assertNotIn("task/t1", self.heads())
        r = self.pr(p, "open", "--title", "F", FAKE_GH_USERS="me,owner")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c[1] for c in self.calls() if c[0][:1] == ["pr"]], ["tok-owner", "tok-owner"])

    def test_gh_failing_to_read_the_pr_is_not_no_pr(self):
        p = self.proj()
        self.pr(p, "start", "t1")
        self.commit(p, "NOTE.md")
        r = self.pr(p, "open", "--title", "F", FAKE_GH_VIEW_FAIL="1")
        self.assertIn("gh cannot read the PR of task/t1: GraphQL", r.stderr)
        self.assertNotIn(["pr", "create"], [c[0][:2] for c in self.calls()])

    def test_the_dev_branch_and_the_remembered_base(self):
        p = self.proj({"dev": "develop"})
        self.assertIn("is not on origin", self.pr(p, "start", "t1").stderr)
        p.git("push", "-q", "origin", "main:refs/heads/develop")
        r = self.pr(p, "start", "t1")
        self.assertEqual(r.stdout.strip(), "branch task/t1 from origin/develop", r.stderr)
        self.assertIn("no commits on task/t1", self.pr(p, "open", "--title", "F").stderr)
        p.git("switch", "-q", "main")
        p.git("push", "-q", "origin", "main:refs/heads/rel")
        self.assertEqual(self.pr(p, "start", "t2", "--base", "rel").returncode, 0)
        self.commit(p, "NOTE.md")
        self.assertEqual(self.pr(p, "open", "--title", "F").returncode, 0)
        create = self.calls()[-1][0]
        self.assertEqual(create[create.index("--base") + 1], "rel")
        p.git("switch", "-q", "main")
        self.assertIn("not on a task branch (on main)", self.pr(p, "open", "--title", "F").stderr)

    def test_echo_is_released_from_the_staging_branch_only(self):
        p = self.proj({"staging": "stage"})
        point = p.api("core").point("core:release")
        with self.assertRaisesRegex(Exception, "released from the staging branch stage, not main"):
            point.veto({"version": "1.0.0", "commit": "0" * 40, "branch": "main"})
        point.veto({"version": "1.0.0", "commit": "0" * 40, "branch": "stage"})

    def test_verify(self):
        p = self.proj()
        ok = json.dumps({"body": "x\n<!-- echo-pr: branch=task/a -->", "headRefName": "task/a"})
        self.assertEqual(self.pr(p, "verify", "1", FAKE_GH_VIEW=ok).returncode, 0)
        bad = json.dumps({"body": "x\n<!-- echo-pr: branch=task/a -->", "headRefName": "task/b"})
        self.assertIn("do not merge", self.pr(p, "verify", "1", FAKE_GH_VIEW=bad).stderr)
        self.assertIn("no mark", self.pr(p, "verify", "1", FAKE_GH_VIEW=json.dumps({"body": "", "headRefName": "a"})).stderr)
