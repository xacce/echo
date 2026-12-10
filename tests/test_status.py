import json
import re
import subprocess
import sys
import unittest
from pathlib import Path

from echo_lib import status, versions
from echo_lib.project import Project
from tests.helpers import copy_of, git, make_git_dir, template_of

SOURCE = Path(__file__).resolve().parent.parent

GOOD = """import json
print(json.dumps([
    {"stage": "chains", "items": [
        {"id": "#72", "title": "status-core", "state": "tests running", "detail": "#72 tests 4m",
         "since": "2000-01-01T00:00:00Z", "link": "https://example.test/72", "progress": {"done": 5, "total": 10}},
        {"id": "#80", "title": "lone task"}]},
    {"stage": "dev", "items": [], "holds": ["dev tests stale"]}]))
"""
REPORTERS = {
    "good.py": GOOD,
    "fail.py": "import sys\nprint('boom', file=sys.stderr)\nsys.exit(1)\n",
    "bad.py": "print('not json')\n",
    "shape.py": "print('{\"stage\": \"nowhere\"}')\n",
    "slow.py": "import time\ntime.sleep(30)\n",
}
BOUND = "".join(f"echo:status scripts/{s}\n" for s in ("good.py", "fail.py", "bad.py", "shape.py", "gone.py"))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit(root: Path, message: str, files: dict[str, str]) -> None:
    for name, text in files.items():
        write(root / name, text)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


def pipeline(case: unittest.TestCase) -> Path:
    """main (staging) at v1.0.0 plus one fix; dev two finished chains ahead of it, one with a migration; the
    reporters of every kind bound (none of them slow)."""
    root = make_git_dir(case, commit=False)
    git(root, "checkout", "-q", "-b", "main")
    commit(root, "config", {"_echo/config.json": json.dumps({"branches": {"dev": "dev", "staging": "main"},
                                                              "versioning": {"scheme": "semver"}}),
                            **{f"_echo/scripts/{n}": t for n, t in REPORTERS.items()}})
    git(root, "tag", "v1.0.0")
    commit(root, "fix: after release", {"fix.txt": "x\n"})
    git(root, "checkout", "-q", "-b", "dev")
    commit(root, "#5 Finish: feature A", {"migrations/unreleased/task-5.md": "bump: minor\n\nRun the thing.\n"})
    commit(root, "#6 Finish: feature B", {"b.txt": "b\n"})
    write(root / "_echo/triggers.txt", BOUND)
    return root


def cli(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SOURCE / "echo.py"), "--root", str(root), "status", *args],
                          capture_output=True, text=True, encoding="utf-8")


class StatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = template_of(cls, pipeline)  # read only: status writes nothing

    def sha(self, ref: str) -> str:
        return subprocess.run(["git", "-C", str(self.repo), "rev-parse", "--short", ref], capture_output=True,
                              text=True).stdout.strip()

    def test_text_is_cards_then_one_line_per_stage_then_problems(self):
        r = cli(self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0], "chains: 2 in work")
        self.assertRegex(lines[1], r"^  #72 status-core \[#####-----\] 5/10 · tests running: #72 tests 4m · \d+d$")
        self.assertEqual(lines[2:4], ["  #80 lone task", "  -> nothing holds them"])
        self.assertEqual(lines[4], f"dev: dev @{self.sha('dev')}: 2 commit(s) staging lacks")
        self.assertRegex(lines[5], rf"^  {self.sha('dev')} #6 Finish: feature B · \d+[smhd]$")
        self.assertRegex(lines[6], r"^  \w+ #5 Finish: feature A")
        self.assertEqual(lines[7], "  -> held: dev tests stale")
        self.assertEqual(lines[8], f"staging: main @{self.sha('main')}: 1 commit(s) since v1.0.0")
        self.assertRegex(lines[9], r"^  \w+ fix: after release")
        self.assertEqual(lines[10], "  -> nothing holds it")
        self.assertEqual(lines[11], "version: v1.0.0; next 1.1.0 (1 unreleased migration(s), minor) -> nothing holds it")
        self.assertEqual(lines[12:], [
            "! status reporter scripts/fail.py: exit code 1: boom",
            "! status reporter scripts/bad.py: printed no JSON (Expecting value: line 1 column 1 (char 0))",
            "! status reporter scripts/shape.py: stage must be one of chains, dev, staging, version, not 'nowhere'",
            "! status reporter scripts/gone.py: script not found"])
        self.assertNotIn("https://example.test/72", r.stdout)

    def test_verbose_adds_links_and_the_migrations(self):
        out = cli(self.repo, "-v").stdout
        self.assertIn("  #72 status-core", out)
        self.assertIn("\n    https://example.test/72\n", out)
        self.assertIn("version: v1.0.0; next 1.1.0 (1 unreleased migration(s), minor)\n"
                      "  task-5.md Run the thing. · minor\n  -> nothing holds it\n", out)

    def test_json_is_the_same_picture(self):
        r = cli(self.repo, "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        st = {s["name"]: s for s in data["stages"]}
        self.assertEqual([s["name"] for s in data["stages"]], ["chains", "dev", "staging", "version"])
        self.assertEqual([(i["id"], i["source"]) for i in st["chains"]["items"]],
                         [("#72", "scripts/good.py"), ("#80", "scripts/good.py")])
        self.assertEqual(st["chains"]["items"][0]["progress"], {"done": 5, "total": 10})
        self.assertEqual((st["dev"]["branch"], st["dev"]["head"], st["dev"]["count"]), ("dev", self.sha("dev"), 2))
        self.assertEqual(st["dev"]["holds"], ["dev tests stale"])
        self.assertEqual([i["title"] for i in st["staging"]["items"]], ["fix: after release"])
        self.assertEqual(st["version"]["version"], "1.0.0")
        self.assertEqual([(i["id"], i["state"]) for i in st["version"]["items"]], [("task-5.md", "minor")])
        self.assertEqual(len(data["problems"]), 4)
        self.assertEqual(status.render(data, now=None)[0], "chains: 2 in work")

    def test_origin_ref_is_read_when_the_clone_has_one(self):
        repo = copy_of(self, self.repo)
        git(repo, "update-ref", "refs/remotes/origin/dev", "dev~1")
        data = status.collect(Project(repo))
        self.assertEqual(data["stages"][1]["summary"], f"origin/dev @{self.sha('dev~1')}: 1 commit(s) staging lacks")

    def test_slow_reporter_is_one_line(self):
        repo = copy_of(self, self.repo)
        write(repo / "_echo/triggers.txt", "echo:status scripts/slow.py\necho:status scripts/good.py\n")
        data = status.collect(Project(repo), timeout=2.0)
        self.assertEqual(data["problems"], ["status reporter scripts/slow.py: timed out after 2s"])
        self.assertEqual(len(data["stages"][0]["items"]), 2)


class BareRepoTests(unittest.TestCase):
    """No config, no version, no reporter: dev and staging are the main branch."""

    def test_one_branch_no_version_no_reporter(self):
        repo = make_git_dir(self)
        lines = status.render(status.collect(Project(repo)))
        branch = subprocess.run(["git", "-C", str(repo), "branch", "--show-current"], capture_output=True,
                                text=True).stdout.strip()
        self.assertEqual(lines[0], "chains: no reporter: a bundle binds `echo:status` (docs/design/status.md) "
                                   "-> nothing reported")
        self.assertEqual(lines[1], "dev: the staging branch itself -> nothing holds it")
        self.assertTrue(lines[2].startswith(f"staging: {branch} @"), lines[2])
        self.assertTrue(lines[2].endswith("1 commit(s) and no version yet"), lines[2])
        self.assertIn("  -> nothing holds it", lines)
        self.assertEqual(lines[-1], "version: no version yet -> nothing holds it")

    def test_bad_config_is_a_problem_not_a_crash(self):
        repo = make_git_dir(self)
        write(repo / "_echo/config.json", json.dumps({"branches": {"dev": "-x"}, "versioning": {"scheme": "roman"}}))
        r = cli(repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("dev: no dev branch: see the problem below -> nothing holds it", r.stdout)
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
