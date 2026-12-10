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

# a chain and a task outside any chain: the same card
GOOD = """import json, sys
print(json.dumps([
    {"stage": "chains", "items": [
        {"id": "#72", "title": "status-core", "state": "tests running", "detail": "#72 tests 4m",
         "since": "2000-01-01T00:00:00Z", "link": "https://example.test/72", "progress": {"done": 5, "total": 10}},
        {"id": "#80", "title": "lone task " + " ".join(sys.argv[1:]), "state": "waits", "detail": "dev tests stale",
         "progress": {"done": 1, "total": 2}}]},
    {"stage": "dev", "items": [], "holds": ["dev tests stale"]}]))
"""
BAD = {
    "fail.py": "import sys\nprint('boom', file=sys.stderr)\nsys.exit(1)\n",
    "garbage.py": "print('not json')\n",
    "shape.py": "print('{\"stage\": \"nowhere\"}')\n",
    "slow.py": "import time\ntime.sleep(30)\n",
}


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit(root: Path, message: str, day: int, files: dict[str, str]) -> None:
    """A commit dated `day` of January 2001: ages on the cards are whole days, the same in every run."""
    for name, text in files.items():
        write(root / name, text)
    git(root, "add", "-A")
    when = f"2001-01-{day:02d}T00:00:00Z"
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", message], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})


def pipeline(case: unittest.TestCase) -> Path:
    """Core alone: main (staging) at v1.0.0 plus one fix; dev branched after it with two finished chains, one with
    a migration. No reporter is bound."""
    root = make_git_dir(case, commit=False)
    git(root, "checkout", "-q", "-b", "main")
    commit(root, "config", 1, {"_echo/config.json": json.dumps({"branches": {"dev": "dev", "staging": "main"},
                                                                 "versioning": {"scheme": "semver"}}),
                               **{f"_echo/scripts/{n}": t for n, t in BAD.items()}})
    git(root, "tag", "v1.0.0")
    commit(root, "fix: after release", 2, {"fix.txt": "x\n"})
    git(root, "checkout", "-q", "-b", "dev")
    commit(root, "#5 Finish: feature A", 3, {"migrations/unreleased/task-5.md": "bump: minor\n\nRun the thing.\n"})
    commit(root, "#6 Finish: feature B", 4, {"b.txt": "b\n"})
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
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--short", ref], capture_output=True,
                              text=True).stdout.strip()

    def test_core_alone_prints_the_four_stages(self):
        lines, data = text_and_json(self, self.repo)
        self.assertEqual(lines[0], "chains: no reporter: a bundle binds `echo:status` (docs/design/status.md) "
                                   "-> nothing reported")
        self.assertEqual(lines[1], f"dev: dev @{self.sha('dev')}: 3 commit(s) since v1.0.0, 2 not in staging")
        self.assertRegex(lines[2], rf"^  {self.sha('dev')} #6 Finish: feature B · \d+d$")
        self.assertRegex(lines[3], r"^  \w+ #5 Finish: feature A · \d+d$")
        self.assertRegex(lines[4], r"^  \w+ fix: after release · \d+d$")
        self.assertEqual(lines[5], "  -> nothing holds it")
        self.assertEqual(lines[6], f"staging: main @{self.sha('main')}: 1 commit(s) since v1.0.0")
        self.assertRegex(lines[7], r"^  \w+ fix: after release · \d+d$")
        self.assertEqual(lines[8:], ["  -> nothing holds it",
                                     "version: v1.0.0; next 1.1.0 (1 unreleased migration(s), minor) "
                                     "-> nothing holds it"])
        st = {s["name"]: s for s in data["stages"]}
        self.assertEqual([s["name"] for s in data["stages"]], ["chains", "dev", "staging", "version"])
        self.assertEqual((st["dev"]["branch"], st["dev"]["count"], st["dev"]["not_in_staging"]), ("dev", 3, 2))
        self.assertEqual((st["staging"]["branch"], st["staging"]["head"]), ("main", self.sha("main")))
        self.assertEqual(st["version"]["version"], "1.0.0")
        self.assertEqual([(i["id"], i["state"], i["title"]) for i in st["version"]["items"]],
                         [("task-5.md", "minor", "Run the thing.")])
        self.assertEqual(data["problems"], [])

    def test_json_equals_the_text(self):
        lines, data = text_and_json(self, self.repo)
        self.assertEqual(status.render(data), lines)

    def test_a_bundles_reporter_lands_under_its_stage(self):
        repo, src = copy_of(self, self.repo), reporter_bundle(self)
        self.assertEqual(bundles.validate(src), [])
        bundles.install(Project(repo), src, "board")
        lines, data = text_and_json(self, repo)
        self.assertEqual(lines[0], "chains: 2 in work")
        self.assertRegex(lines[1], r"^  #72 status-core \[#####-----\] 5/10 · tests running: #72 tests 4m · \d+d$")
        self.assertEqual(lines[2:4], ["  #80 lone task now [#####-----] 1/2 · waits: dev tests stale",
                                      "  -> nothing holds them"])
        self.assertEqual(lines[4], f"dev: dev @{self.sha('dev')}: 3 commit(s) since v1.0.0, 2 not in staging")
        self.assertEqual(lines[8], "  -> held: dev tests stale")
        self.assertNotIn("https://example.test/72", "\n".join(lines))
        self.assertEqual([i["source"] for i in data["stages"][0]["items"]], ["scripts/board.py now"] * 2)
        self.assertEqual(status.render(data), lines)
        verbose = cli(repo, "-v").stdout
        self.assertIn("\n    https://example.test/72\n", verbose)
        self.assertIn("version: v1.0.0; next 1.1.0 (1 unreleased migration(s), minor)\n"
                      "  task-5.md Run the thing. · minor\n  -> nothing holds it\n", verbose)

    def test_failing_garbage_and_slow_reporters_are_one_line_each(self):
        repo = copy_of(self, self.repo)
        write(repo / "_echo/scripts/good.py", GOOD)
        write(repo / "_echo/triggers.txt", "".join(f"echo:status scripts/{s}\n" for s in (
            "good.py", "fail.py", "garbage.py", "shape.py", "gone.py", "slow.py")))
        lines = status.render(status.collect(Project(repo), timeout=2.0))
        self.assertEqual(lines[-5:], [
            "! status reporter scripts/fail.py: exit code 1: boom",
            "! status reporter scripts/garbage.py: printed no JSON (Expecting value: line 1 column 1 (char 0))",
            "! status reporter scripts/shape.py: stage must be one of chains, dev, staging, version, not 'nowhere'",
            "! status reporter scripts/gone.py: script not found",
            "! status reporter scripts/slow.py: timed out after 2s"])
        self.assertEqual(lines[0], "chains: 2 in work")
        self.assertEqual([l.split(":")[0] for l in lines if not l.startswith((" ", "!"))],
                         ["chains", "dev", "staging", "version"])

    def test_origin_ref_is_read_when_the_clone_has_one(self):
        repo = copy_of(self, self.repo)
        git(repo, "update-ref", "refs/remotes/origin/dev", "dev~1")
        data = status.collect(Project(repo))
        self.assertEqual(data["stages"][1]["summary"],
                         f"origin/dev @{self.sha('dev~1')}: 2 commit(s) since v1.0.0, 1 not in staging")


class OneBranchTests(unittest.TestCase):
    """No config: dev and staging are the main branch."""

    def setUp(self):
        self.repo = make_git_dir(self)
        run = lambda *a: subprocess.run(["git", "-C", str(self.repo), *a], capture_output=True, text=True)  # noqa: E731
        self.branch, self.head = run("branch", "--show-current").stdout.strip(), run("rev-parse", "--short",
                                                                                     "HEAD").stdout.strip()

    def test_dev_equals_staging_says_nothing_to_release(self):
        git(self.repo, "tag", "v1.0.0")
        self.assertEqual(status.render(status.collect(Project(self.repo)))[1:], [
            "dev: the staging branch itself -> nothing to release",
            f"staging: {self.branch} @{self.head}: nothing new since v1.0.0 -> nothing to release",
            "version: v1.0.0 -> nothing holds it"])

    def test_no_version_yet(self):
        lines = status.render(status.collect(Project(self.repo)))
        self.assertEqual(lines[1], "dev: the staging branch itself -> nothing holds it")
        self.assertEqual(lines[2], f"staging: {self.branch} @{self.head}: 1 commit(s) and no version yet")
        self.assertEqual(lines[-2:], ["  -> nothing holds it", "version: no version yet -> nothing holds it"])

    def test_bad_config_is_a_problem_not_a_crash(self):
        write(self.repo / "_echo/config.json",
              json.dumps({"branches": {"dev": "-x"}, "versioning": {"scheme": "roman"}}))
        r = cli(self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("dev: no dev branch: see the problem below -> nothing holds it", r.stdout)
        self.assertIn(f"staging: {self.branch} @{self.head}: unknown: see the problem below", r.stdout)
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
