"""The core `branches` setting: dev and staging, read by pr, slots, tests --task and matt-flow."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib import gitinfo
from echo_lib.errors import EchoError
from echo_lib.install import install
from echo_lib.project import Project
from tests.helpers import git, make_git_dir

SOURCE = Path(__file__).resolve().parent.parent

FAKE_GH = """import json, os, sys
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["pr", "view"]:
    print("no pull requests found", file=sys.stderr)
    sys.exit(1)
print("https://example.test/pr/1")
"""

FAKE_LIST = """import json, subprocess
from pathlib import Path
files = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.fake"],
                       capture_output=True, text=True).stdout.split()
items = []
for f in files:
    for line in Path(f).read_text().splitlines():
        if line.strip():
            tid, *tags = line.split()
            items.append({"id": tid, "file": f, "tags": tags})
print(json.dumps(items))
"""


def configure(root: Path) -> None:
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
        git(root, "config", k, v)


def out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          check=True).stdout.strip()


def pushed(root: Path, refspec: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), "push", "-q", "origin", refspec], capture_output=True, text=True,
                          env={**os.environ, "ECHO_PR_PUSH": "1"})


class ProjectBranchTests(unittest.TestCase):
    def test_defaults_roles_and_validation(self):
        root = make_git_dir(self)
        p = Project(root)
        main = gitinfo.main_branch(root)
        self.assertEqual((p.branch("dev"), p.branch("staging")), (main, main))
        p.save_config({"branches": {"dev": "release/dev", "future": "ignored"}})
        self.assertEqual((p.branch("dev"), p.branch("staging")), ("release/dev", main))
        p.save_config({"branches": {"dev": "develop", "staging": "-x"}})
        with self.assertRaisesRegex(EchoError, r"branches\.staging"):
            p.branch("dev")
        for bad in ("dev", {"dev": ""}, {"dev": "-x"}, {"dev": "origin/dev"}, {"dev": "a..b"}):
            p.save_config({"branches": bad})
            with self.assertRaisesRegex(EchoError, "branches", msg=repr(bad)):
                p.branch("dev")

    def test_fetch_branch_tells_a_missing_branch_from_an_unreachable_origin(self):
        root = make_git_dir(self)
        git(root, "remote", "add", "origin", str(root / "nowhere.git"))
        with self.assertRaisesRegex(EchoError, "cannot read origin"):
            gitinfo.fetch_branch(root, "dev")


class PrBranchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        configure(self.repo)
        install(SOURCE, self.repo, ["pr"])
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "echo")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.log = self.tmp / "gh.log"

    def echo(self, *args: str, cwd: Path | None = None, **env) -> subprocess.CompletedProcess:
        cwd = cwd or self.repo
        e = {**os.environ, "ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.log), **env}
        return subprocess.run([sys.executable, str(cwd / "_echo/echo.py"), *args], cwd=cwd, capture_output=True,
                              text=True, env=e)

    def config(self, dev: str, staging: str | None = None) -> None:
        branches = {"dev": dev} | ({"staging": staging} if staging else {})
        (self.repo / "_echo/config.json").write_text(json.dumps({"branches": branches}), encoding="utf-8")

    def commit(self, name: str) -> None:
        (self.repo / name).write_text("x\n", encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def create_base(self) -> str:
        calls = [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()]
        create = [c for c in calls if c[:2] == ["pr", "create"]][-1]
        return create[create.index("--base") + 1]

    def test_start_open_an_explicit_base_and_staging(self):
        self.config("develop", "release/next")
        pushed(self.repo, "main:refs/heads/develop")
        r = self.echo("run", "pr", "start", "t1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "branch task/t1 from origin/develop"), r.stderr)
        self.commit("NOTE.md")
        self.assertEqual(self.echo("run", "pr", "open", "--title", "F").returncode, 0)
        self.assertEqual(self.create_base(), "develop")
        self.commit("MORE.md")
        self.assertEqual(self.echo("run", "pr", "open", "--title", "F", "--base", "main").returncode, 0)
        self.assertEqual(self.create_base(), "main")

        pushed(self.repo, "main:refs/heads/release/next")
        git(self.repo, "switch", "-q", "-c", "release/next", "origin/release/next")
        r = self.echo("run", "pr", "open", "--title", "F")
        self.assertIn("not on a task branch (on release/next)", r.stderr)

    def test_push_guard_allows_main_dev_and_staging_only(self):
        self.config("develop", "release/next")
        git(self.repo, "switch", "-q", "-c", "develop")
        self.commit("d.txt")
        r = subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "develop"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # dev is shared like main
        git(self.repo, "switch", "-q", "-c", "release/next")
        r = subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "release/next"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)  # staging: `new-version` pushes a version there
        git(self.repo, "switch", "-q", "-c", "task/held")
        r = subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "task/held"],
                           capture_output=True, text=True)
        self.assertIn("push of task/held only through", r.stdout + r.stderr)
        (self.repo / "_echo/config.json").write_text('{"branches": {"dev": "-x"}}', encoding="utf-8")
        git(self.repo, "switch", "-q", "-c", "task/free")
        r = subprocess.run(["git", "-C", str(self.repo), "push", "-q", "origin", "task/free"],
                           capture_output=True, text=True)  # a broken setting never blocks a push
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_branches_come_from_the_main_checkout_and_a_narrow_clone_fetches_dev(self):
        self.config("develop")
        pushed(self.repo, "main:refs/heads/develop")
        pushed(self.repo, "main:refs/heads/release/base")
        wt = self.tmp / "wt"
        git(self.repo, "worktree", "add", "-q", "-b", "task/w", str(wt), "origin/main")
        (wt / "NOTE.md").write_text("x\n", encoding="utf-8")
        git(wt, "add", "NOTE.md")
        git(wt, "commit", "-q", "-m", "note")
        self.assertEqual(self.echo("run", "pr", "open", "--title", "F", cwd=wt).returncode, 0)
        self.assertEqual(self.create_base(), "develop")

        narrow = self.tmp / "narrow"
        subprocess.run(["git", "clone", "-q", "--single-branch", "--branch", "main", str(self.origin), str(narrow)],
                       check=True)
        (narrow / "_echo/config.json").write_text(json.dumps({"branches": {"dev": "develop"}}), encoding="utf-8")
        r = self.echo("run", "pr", "start", "t1", cwd=narrow)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "branch task/t1 from origin/develop")
        r = self.echo("run", "pr", "start", "t2", "--base", "release/base", cwd=narrow)
        self.assertEqual(r.returncode, 0, r.stderr)  # an explicit base is fetched into a narrow clone too
        self.assertEqual(r.stdout.strip(), "branch task/t2 from origin/release/base")


class SlotBranchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        configure(self.repo)
        install(SOURCE, self.repo, ["slots"])
        (self.repo / "_echo/config.json").write_text('{"slots": 2}', encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "echo")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")
        (self.tmp / "fake_gh.py").write_text(FAKE_GH, encoding="utf-8")

    def run_echo(self, *args: str) -> subprocess.CompletedProcess:
        e = {**os.environ, "ECHO_GH": str(self.tmp / "fake_gh.py"), "FAKE_GH_LOG": str(self.tmp / "gh.log")}
        return subprocess.run([sys.executable, str(self.repo / "_echo/echo.py"), "run", *args], cwd=self.repo,
                              capture_output=True, text=True, env=e)

    def commit(self, name: str) -> None:
        (self.repo / name).write_text("x\n", encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def test_slots_init_and_reserve_at_dev_and_a_missing_dev(self):
        (self.repo / "_echo/config.json").write_text('{"slots": 2, "branches": {"dev": "develop"}}',
                                                     encoding="utf-8")
        git(self.repo, "switch", "-q", "-c", "develop")
        self.commit("dev-only.txt")
        git(self.repo, "push", "-q", "origin", "develop")
        git(self.repo, "switch", "-q", "main")
        r = self.run_echo("slots", "init")
        self.assertEqual(r.returncode, 0, r.stderr)
        dev = out(self.repo, "rev-parse", "origin/develop")
        self.assertNotEqual(dev, out(self.repo, "rev-parse", "refs/heads/main"))
        self.assertEqual(out(self.tmp / "repo.slots/1", "rev-parse", "HEAD"), dev)
        self.assertEqual(out(self.tmp / "repo.slots/2", "rev-parse", "HEAD"), dev)

        r = self.run_echo("pr", "start", "t1")
        self.assertIn("reserved slot 1 for t1: branch task/t1 from origin/develop", r.stdout, r.stderr)
        self.assertEqual(self.run_echo("slots", "release", "--force", "--slot", "1").returncode, 0)
        r = self.run_echo("pr", "start", "t2", "--base", "main")  # an explicit base never reads dev
        self.assertIn("branch task/t2 from origin/main", r.stdout, r.stderr)
        self.assertEqual(self.run_echo("slots", "release", "--force", "--slot", "1").returncode, 0)

        (self.repo / "_echo/config.json").write_text('{"slots": 2, "branches": {"dev": "no-such-dev"}}',
                                                     encoding="utf-8")
        r = self.run_echo("pr", "start", "t3")
        self.assertEqual(r.returncode, 1)
        self.assertIn("the dev branch 'no-such-dev' (`branches.dev` in _echo/config.json) is not on origin", r.stderr)
        self.assertIn("slot 1: free", self.run_echo("slots", "status").stdout)


class MattFlowChainBranchTests(unittest.TestCase):
    def repo_with(self) -> Path:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        repo = Path(tmp.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        configure(repo)
        install(SOURCE, repo, ["matt-flow"])
        (repo / "_echo/config.json").write_text('{"branches": {"dev": "develop"}}', encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "echo")
        return repo

    def run_chain(self, repo: Path) -> subprocess.CompletedProcess:
        code = "import mattflow; mattflow.ensure_chain('chain/x')"
        return subprocess.run([sys.executable, "-c", code], cwd=repo / "_echo/scripts", capture_output=True, text=True,
                              env={**os.environ, "ECHO_ROOT": str(repo), "PYTHONPATH": "."}, timeout=120)

    def dev_commit(self, repo: Path) -> None:
        git(repo, "switch", "-q", "-c", "develop")
        (repo / "dev-only.txt").write_text("x\n", encoding="utf-8")
        git(repo, "add", "dev-only.txt")
        git(repo, "commit", "-q", "-m", "dev")

    def test_chain_starts_from_dev_locally(self):
        repo = self.repo_with()
        self.dev_commit(repo)
        git(repo, "switch", "-q", "-c", "elsewhere", "main")  # checked out: neither main nor develop
        r = self.run_chain(repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(out(repo, "rev-parse", "chain/x"), out(repo, "rev-parse", "develop"))

    def test_chain_starts_from_dev_on_origin(self):
        repo = self.repo_with()
        self.dev_commit(repo)
        origin = repo.parent / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "-u", "origin", "main")
        git(repo, "push", "-q", "origin", "develop")
        git(repo, "switch", "-q", "main")
        r = self.run_chain(repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(out(origin, "rev-parse", "chain/x"), out(repo, "rev-parse", "develop"))

    def test_a_missing_local_dev_branch_says_how_to_create_it(self):
        repo = self.repo_with()
        r = self.run_chain(repo)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("the dev branch 'develop' (`branches.dev` in _echo/config.json) does not exist: "
                      "`git branch develop main` creates it", r.stderr)


class TestsTaskBranchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.origin = self.tmp / "origin.git"
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        configure(self.repo)
        install(SOURCE, self.repo, ["tests"])
        adapters = self.repo / "_echo/scripts/test-adapters"
        adapters.mkdir()
        (adapters / "fake.py").write_text(FAKE_LIST, encoding="utf-8")
        (self.repo / "base.fake").write_text("b1\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "echo")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        git(self.repo, "remote", "set-head", "origin", "main")

    def run_echo(self, *args: str) -> subprocess.CompletedProcess:
        e = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}
        return subprocess.run([sys.executable, str(self.repo / "_echo/echo.py"), "run", *args], cwd=self.repo,
                              capture_output=True, text=True, env=e)

    def commit(self, name: str, text: str) -> None:
        (self.repo / name).write_text(text, encoding="utf-8")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def test_task_uses_dev_and_refuses_a_base_it_cannot_resolve(self):
        self.commit("_echo/config.json", '{"branches": {"dev": "develop"}}')
        git(self.repo, "switch", "-q", "-c", "develop")
        self.commit("dev-only.fake", "d1\n")
        git(self.repo, "push", "-q", "origin", "develop")
        git(self.repo, "switch", "-q", "main")
        self.assertEqual(self.run_echo("pr", "start", "t1").returncode, 0)
        self.commit("task.fake", "n1\n")
        listed = lambda *args: [l.split()[0] for l in self.run_echo("tests", "list", *args).stdout.splitlines()[:-1]]
        self.assertIn("fake:d1", listed())  # on dev, not on this task's branch
        self.assertEqual(listed("--task"), ["fake:n1"])  # so --task compares with dev, not main

        (self.repo / "_echo/config.json").write_text('{"branches": {"dev": "-x"}}', encoding="utf-8")
        r = self.run_echo("tests", "list", "--task")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tests: _echo/config.json: branches.dev must be a branch name", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        (self.repo / "_echo/config.json").write_text('{"branches": {"dev": "no-such-dev"}}', encoding="utf-8")
        r = self.run_echo("tests", "list", "--task")  # a missing base is said, never a green empty run
        self.assertEqual(r.returncode, 1)
        self.assertIn("the dev branch 'no-such-dev' (`branches.dev` in _echo/config.json) is not on origin", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

        runs = self.repo / ".git/echo-tests/runs.jsonl"  # a newer version's group record is no test's run
        runs.parent.mkdir(parents=True, exist_ok=True)
        runs.write_text(json.dumps({"adapter": "python", "group": "tests.x", "commit": "0" * 40, "wall": 1.0,
                                    "tests": 0.5}) + "\n", encoding="utf-8")
        self.assertEqual(self.run_echo("tests", "list").returncode, 0)


if __name__ == "__main__":
    unittest.main()
