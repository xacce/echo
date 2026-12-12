import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib import bundles, status, versions
from echo_lib.project import Project
from tests.helpers import copy_of, git, make_git_dir, template_of

SOURCE = Path(__file__).resolve().parent.parent

# a chain and a task outside any chain: the same card; the chain names its branch
GOOD = """import json, sys
print(json.dumps([
    {"stage": "work", "items": [
        {"id": "#72", "title": "status-core", "state": "#73 идёт", "branch": "chain/open",
         "since": "2000-01-01T00:00:00Z", "link": "https://example.test/72", "progress": {"done": 5, "total": 10}},
        {"id": "#80", "title": "lone task " + " ".join(sys.argv[1:]), "state": "ждёт", "detail": "dev tests stale",
         "progress": {"done": 1, "total": 2}}]},
    {"stage": "dev", "items": [], "holds": ["dev tests stale"]}]))
"""
BAD = {
    "fail.py": "import sys\nprint('boom', file=sys.stderr)\nsys.exit(1)\n",
    "garbage.py": "print('not json')\n",
    "shape.py": "print('{\"stage\": \"nowhere\"}')\n",
    "slow.py": "import time\ntime.sleep(30)\n",
}

HANG = """import json, subprocess
sha = subprocess.run(["git", "rev-parse", "dev"], capture_output=True, text=True).stdout.strip()
print(json.dumps([{"stage": "dev", "items": [{"id": "%s", "title": "%s", "state": "in dev",
    "detail": "%s detail", "commit": sha}], "holds": []}]))
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(root: Path, message: str, day: int, files: dict[str, str]) -> None:
    """A commit dated `day` of January 2001: dates on the lines are the same in every run."""
    for name, text in files.items():
        write(root / name, text)
    git(root, "add", "-A")
    when = f"2001-01-{day:02d}T00:00:00Z"
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", message], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})


def pipeline(case: unittest.TestCase) -> Path:
    """Core alone: main (staging) at v1.0.0 plus one fix; dev branched after it with two finished chains, one with
    a migration. chain/merged is merged into dev, chain/open is not (origin has it at the same head; origin's
    chain/old is merged). No reporter is bound."""
    root = make_git_dir(case, commit=False)
    git(root, "checkout", "-q", "-b", "main")
    commit(root, "config", 1, {"_echo/config.json": json.dumps({"branches": {"dev": "dev", "staging": "main"},
                                                                 "versioning": {"scheme": "semver"}}),
                               **{f"_echo/scripts/{n}": t for n, t in BAD.items()}})
    git(root, "tag", "v1.0.0")
    commit(root, "fix: after release", 2, {"fix.txt": "x\n"})
    git(root, "checkout", "-q", "-b", "dev")
    commit(root, "#5 Finish: feature A", 3, {"migrations/unreleased/task-5.md": "bump: minor\n\nRun the thing.\n"})
    git(root, "branch", "chain/merged")
    commit(root, "#6 Finish: feature B", 4, {"b.txt": "b\n"})
    git(root, "checkout", "-q", "-b", "chain/open", "main")
    commit(root, "open work", 5, {"o.txt": "o\n"})
    git(root, "update-ref", "refs/remotes/origin/chain/open", "chain/open")
    git(root, "update-ref", "refs/remotes/origin/chain/old", "chain/merged")
    git(root, "checkout", "-q", "dev")
    return root


def reporter_bundle(case: unittest.TestCase) -> Path:
    """A bundle source with one bundle that names its reporter in its manifest, as a bundle author writes it."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    src = Path(tmp.name)
    write(src / "board/bundle.json", json.dumps({
        "name": "board", "version": "1", "description": "Reports the chains.",
        "triggers": [["echo:status", "scripts/board.py", "now"]]}))
    write(src / "board/files/scripts/board.py", GOOD)
    return src


def hang_bundle(case: unittest.TestCase, name: str, item: str) -> Path:
    """A bundle whose reporter hangs one `dev` card on the head of `dev`, as any reporter may name a commit."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    src = Path(tmp.name)
    write(src / name / "bundle.json", json.dumps({
        "name": name, "version": "1", "description": "A dev card on a commit.",
        "triggers": [["echo:status", f"scripts/{name}.py", name]]}))
    write(src / name / f"files/scripts/{name}.py", HANG % (item, name, name))
    return src


def cli(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SOURCE / "echo.py"), "--root", str(root), "status", *args],
                          capture_output=True, text=True, encoding="utf-8")


def text_and_json(case: unittest.TestCase, root: Path) -> tuple[list[str], dict]:
    text, data = cli(root), cli(root, "--json")
    case.assertEqual((text.returncode, data.returncode), (0, 0), text.stderr + data.stderr)
    return text.stdout.splitlines(), json.loads(data.stdout)


class StatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = template_of(cls, pipeline)  # read only: status writes nothing

    def sha(self, ref: str) -> str:
        return out(self.repo, "rev-parse", "--short", ref)

    def test_core_alone_prints_the_three_blocks(self):
        lines, data = text_and_json(self, self.repo)
        self.assertEqual(lines, [
            "in work: no reporter: a bundle binds `echo:status` (echo README: Status) -> nothing reported",
            "done, not in dev: 1 branch(es) dev lacks",
            "  chain/open · 2001-01-05",
            "  -> nothing holds them",
            "in dev, not in a version: 3 since v1.0.0, 2 not in staging",
            f"  dev @{self.sha('dev')} · staging main @{self.sha('main')} · v1.0.0; next 1.1.0 "
            "(1 unreleased migration(s))",
            "  #6 Finish: feature B · 2001-01-04",
            "  #5 Finish: feature A · 2001-01-03",
            "  fix: after release · 2001-01-02",
            "  migration task-5.md: Run the thing. (minor)",
            "  -> nothing holds it"])
        self.assertEqual(list(data), ["in_work", "not_in_dev", "in_dev", "problems"])
        self.assertEqual([data["in_work"]["title"], data["not_in_dev"]["title"], data["in_dev"]["title"]],
                         ["in work", "done, not in dev", "in dev, not in a version"])
        dev = data["in_dev"]
        self.assertEqual((dev["dev"]["branch"], dev["staging"]["branch"], dev["count"], dev["not_in_staging"]),
                         ("dev", "main", 3, 2))
        self.assertEqual((dev["version"], dev["next"]), ("1.0.0", "1.1.0"))
        self.assertEqual(dev["migrations"], [{"id": "task-5.md", "title": "Run the thing.", "bump": "minor"}])
        self.assertEqual(dev["staging_report"]["label"], "staging")
        self.assertEqual([(b["branch"], b["head"]) for b in data["not_in_dev"]["items"]],
                         [("chain/open", self.sha("chain/open"))])
        self.assertEqual((data["not_in_dev"]["summary"], data["not_in_dev"]["hold"]),
                         ("1 branch(es) dev lacks", "nothing holds them"))
        self.assertEqual(dev["where"], f"dev @{self.sha('dev')} · staging main @{self.sha('main')} · v1.0.0; "
                                      "next 1.1.0 (1 unreleased migration(s))")
        self.assertEqual(data["problems"], [])

    def test_json_equals_the_text(self):
        lines, data = text_and_json(self, self.repo)
        self.assertEqual(status.render(data), lines)

    def test_a_bundles_reporter_lands_under_its_stage(self):
        repo, src = copy_of(self, self.repo), reporter_bundle(self)
        self.assertEqual(bundles.validate(src), [])
        bundles.install(Project(repo), src, "board")
        lines, data = text_and_json(self, repo)
        self.assertEqual(lines[:8], ["in work: 2 unit(s)",
                                     "  #72 status-core [#####-----] 5/10",
                                     "    #73 идёт",
                                     "  #80 lone task now [#####-----] 1/2",
                                     "    ждёт: dev tests stale",
                                     "  -> nothing holds them",
                                     "done, not in dev: 1 branch(es) dev lacks",
                                     "  chain/open · #72 status-core · 2001-01-05"])
        self.assertEqual(lines[8], "  -> nothing holds them")
        self.assertEqual(lines[-1], "  -> held: dev tests stale")
        self.assertNotIn("https://example.test/72", "\n".join(lines))
        self.assertEqual([i["source"] for i in data["in_work"]["items"]], ["scripts/board.py now"] * 2)
        self.assertEqual(status.render(data), lines)
        self.assertIn("    #73 идёт\n    https://example.test/72\n", cli(repo, "-v").stdout)

    def test_failing_garbage_and_slow_reporters_are_one_line_each(self):
        repo = copy_of(self, self.repo)
        write(repo / "_echo/scripts/good.py", GOOD)
        write(repo / "_echo/triggers.txt", "".join(f"echo:status scripts/{s}\n" for s in (
            "good.py", "fail.py", "garbage.py", "shape.py", "gone.py", "slow.py")))
        lines = status.render(status.collect(Project(repo), timeout=2.0))
        self.assertEqual(lines[-5:], [
            "! status reporter scripts/fail.py: exit code 1: boom",
            "! status reporter scripts/garbage.py: printed no JSON (Expecting value: line 1 column 1 (char 0))",
            "! status reporter scripts/shape.py: stage must be one of work, dev, staging, not 'nowhere'",
            "! status reporter scripts/gone.py: script not found",
            "! status reporter scripts/slow.py: timed out after 2s"])
        self.assertEqual(lines[0], "in work: 2 unit(s)")
        self.assertEqual([l.split(":")[0] for l in lines if not l.startswith((" ", "!"))],
                         ["in work", "done, not in dev", "in dev, not in a version"])

    def test_origin_refs_are_read_when_the_clone_has_them(self):
        repo = copy_of(self, self.repo)
        git(repo, "update-ref", "refs/remotes/origin/dev", "dev~1")
        git(repo, "checkout", "-q", "chain/open")
        commit(repo, "more work", 6, {"o.txt": "o2\n"})  # the local branch is ahead of origin's: both are listed
        lines = status.render(status.collect(Project(repo)))
        self.assertEqual(lines[1:6], ["done, not in dev: 2 branch(es) origin/dev lacks",
                                      "  chain/open · 2001-01-06",
                                      "  origin/chain/open · 2001-01-05",
                                      "  -> nothing holds them",
                                      "in dev, not in a version: 2 since v1.0.0, 1 not in staging"])
        self.assertTrue(lines[6].startswith(f"  origin/dev @{self.sha('dev~1')} · "), lines[6])

    def test_two_dev_cards_on_one_commit_both_stay(self):
        repo = copy_of(self, self.repo)
        for name, item in (("one", "#1"), ("two", "#2")):
            src = hang_bundle(self, name, item)
            self.assertEqual(bundles.validate(src), [])
            bundles.install(Project(repo), src, name)
        lines, data = text_and_json(self, repo)
        head = out(repo, "rev-parse", "dev")
        commit = next(c for c in data["in_dev"]["commits"] if c["commit"] == head)
        self.assertEqual([(i["id"], i["detail"]) for i in commit["items"]],
                         [("#1", "one detail"), ("#2", "two detail")])  # both stay: no overwrite
        self.assertEqual([i["id"] for i in data["in_dev"]["items"]], [])  # neither is a second card
        self.assertIn("one detail", "\n".join(lines))
        self.assertIn("two detail", "\n".join(lines))


class OneBranchTests(unittest.TestCase):
    """No config: dev and staging are the main branch."""

    def setUp(self):
        self.repo = make_git_dir(self)
        self.branch, self.head = out(self.repo, "branch", "--show-current"), out(self.repo, "rev-parse", "--short",
                                                                                 "HEAD")

    def test_dev_equals_staging_says_nothing_to_release(self):
        git(self.repo, "tag", "v1.0.0")
        self.assertEqual(status.render(status.collect(Project(self.repo)))[1:], [
            f"done, not in dev: none, every branch is in {self.branch}",
            "  -> nothing holds them",
            "in dev, not in a version: none, dev = v1.0.0",
            f"  {self.branch} @{self.head} = staging · v1.0.0",
            "  -> nothing to release"])

    def test_no_version_yet(self):
        lines = status.render(status.collect(Project(self.repo)))
        self.assertEqual(lines[2], "  -> nothing holds them")
        self.assertEqual(lines[3:5], ["in dev, not in a version: 1, no version yet",
                                      f"  {self.branch} @{self.head} = staging · no version yet"])
        self.assertRegex(lines[5], r"^  init · \d{4}-\d\d-\d\d$")
        self.assertEqual(lines[6:], ["  -> nothing holds it"])

    def test_bad_config_is_a_problem_not_a_crash(self):
        write(self.repo / "_echo/config.json",
              json.dumps({"branches": {"dev": "-x"}, "versioning": {"scheme": "roman"}}))
        r = cli(self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("done, not in dev: unknown, no dev branch\n"
                      "  -> unknown, no dev branch\n"
                      "in dev, not in a version: no dev branch: see the problem below\n"
                      f"  dev unknown · staging {self.branch} @{self.head} · version unknown\n", r.stdout)
        self.assertIn("! dev: _echo/config.json: branches.dev must be a branch name", r.stdout)
        self.assertIn("! version: _echo/config.json: versioning.scheme must be one of", r.stdout)


class MigrationNoteTests(unittest.TestCase):
    def test_the_status_migration_note(self):
        note = SOURCE / "migrations/unreleased/task-99.md"
        self.assertEqual(versions.check_migration(note), ("minor", []))
        text = note.read_text(encoding="utf-8")
        self.assertIn("python _echo/echo.py status", text)
        self.assertIn("echo:status", text)
        self.assertTrue(re.search(r"^Nothing to do", text, re.M), text)


if __name__ == "__main__":
    unittest.main()
