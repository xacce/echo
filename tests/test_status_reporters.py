"""matt-flow's `echo:status` reporter: the chains merged into dev and not yet in staging and the release task (tests'
verdict at the dev and staging heads is unit tests' versions:report, bundles/tests/tests/test_report.py). One
installed, committed project per class (installing echo takes seconds); each test copies it."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib import status as status_lib
from echo_lib import versions
from echo_lib.install import install
from tests.helpers import copy_of, git, template_of

SOURCE = Path(__file__).resolve().parent.parent


def configure(root: Path) -> None:
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
        git(root, "config", k, v)


def out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(root: Path, message: str, day: int, files: dict[str, str]) -> str:
    """A commit dated `day` of January 2001 (the same dates in every run); its full sha."""
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    git(root, "add", "-A")
    when = f"2001-01-{day:02d}T00:00:00Z"
    subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", message], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})
    return out(root, "rev-parse", "HEAD")


def echo(root: Path, *args: str) -> subprocess.CompletedProcess:
    outer = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}
    return subprocess.run([sys.executable, str(root / "_echo/echo.py"), "--root", str(root), *args],
                          capture_output=True, text=True, encoding="utf-8", env=outer)


def status(root: Path) -> tuple[list[str], dict]:
    """One `status --json`; the text is what core renders from it (test_status proves the CLI prints that)."""
    r = echo(root, "status", "--json")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    return status_lib.render(data), data


def config() -> dict:
    tiers = {t: {"agent": "fake", "model": t} for t in ("junior", "middle", "senior")}
    return {"branches": {"dev": "dev", "staging": "main"}, "tiers": tiers}


def add_release(root: Path) -> int:
    r = echo(root, "run", "tasks", "add", "Release", "--type", "release")
    assert r.returncode == 0, r.stderr
    return int(r.stdout.strip())


def build(case: unittest.TestCase) -> Path:
    """main (staging) and dev ahead of it by two first-parent commits, one a chain's PR title and one a direct fix;
    core, matt-flow and tests installed, a GitHub origin (for the PR link), the tasks each test makes."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    git(root, "init", "-q", "-b", "main")
    configure(root)
    git(root, "remote", "add", "origin", "https://github.com/acme/demo.git")
    install(SOURCE, root, ["matt-flow", "tests"])
    (root / "_echo/config.json").write_text(json.dumps(config()), encoding="utf-8")
    commit(root, "echo", 1, {"README": "x\n"})
    git(root, "checkout", "-q", "-b", "dev")
    commit(root, "#1 Finish: feature B (#42)", 2, {"b.txt": "b\n"})
    commit(root, "fix: after release", 3, {"fix.txt": "x\n"})
    return root


class StatusReporterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = template_of(cls, build)  # built once; each test copies it

    def test_mattflow_hangs_the_chain_and_the_link_on_the_merge_line(self):
        repo = copy_of(self, self.repo)
        work = echo(repo, "run", "tasks", "add", "Do the work", "--tier", "middle")
        self.assertEqual(work.returncode, 0, work.stderr)
        tid = int(work.stdout.strip())
        self.assertEqual(echo(repo, "run", "tasks", "field", str(tid), "chain", "chain/login").returncode, 0)
        rel = add_release(repo)
        lines, data = status(repo)
        items = data["in_dev"]["items"]
        hung = next(i for c in data["in_dev"]["commits"] for i in c.get("items", []) if i["id"] == "#1")
        self.assertEqual((hung["id"], hung["title"], hung["state"], hung["detail"]),
                         ("#1", "Finish: feature B", "in dev", "chain/login, not in staging"))  # the direct fix absent
        self.assertNotIn("#1", [i["id"] for i in items])  # hung on its commit, not a second card
        self.assertNotIn("fix: after release", [i["title"] for i in items])
        self.assertIn("  #1 Finish: feature B (#42) · 2001-01-02 · chain/login, not in staging", lines)
        self.assertNotIn("  #1 Finish: feature B", lines)  # one line per merge: no card as well
        release = next(i for i in data["in_dev"]["staging_report"]["items"] if i["id"] == f"#{rel}")
        self.assertEqual((release["title"], release["state"], release["detail"]), ("Release", "draft", "not released"))
        self.assertNotIn(f"#{rel}", [i["id"] for i in data["in_work"]["items"]])  # matt-flow owns that card, once
        self.assertIn(f"    #{rel} Release", lines)
        self.assertIn("      draft: not released", lines)
        verbose = status_lib.render(data, verbose=True)
        self.assertIn("  #1 Finish: feature B (#42) · 2001-01-02 · chain/login, not in staging · "
                      "https://github.com/acme/demo/pull/42", verbose)

    def test_a_real_merge_commit_is_named_too(self):
        repo = copy_of(self, self.repo)
        commit(repo, "Merge pull request #77 from acme/chain/login", 4, {"merge.txt": "m\n"})
        lines, data = status(repo)
        item = next(i for c in data["in_dev"]["commits"] for i in c.get("items", [])
                    if i["id"] == "chain/login")
        self.assertEqual((item["title"], item["detail"], item["link"]),
                         ("Merge pull request #77 from acme/chain/login", "chain/login, not in staging",
                          "https://github.com/acme/demo/pull/77"))
        self.assertIn("  Merge pull request #77 from acme/chain/login · 2001-01-04 · chain/login, not in staging",
                      lines)

    def test_a_release_is_one_card_through_its_life(self):
        repo = copy_of(self, self.repo)
        self.assertEqual(echo(repo, "run", "tasks", "add", "A filler", "--tier", "middle").returncode, 0)
        rel = add_release(repo)  # id 2: not the "#1" of the fixture's old commit
        self.assertEqual(echo(repo, "run", "tasks", "release", str(rel)).returncode, 0)  # the real command

        def cards(data: dict) -> list[dict]:
            return (data["in_work"]["items"] + data["in_dev"]["items"]
                    + data["in_dev"]["staging_report"]["items"])

        def mine(data: dict) -> list[dict]:
            return [i for i in cards(data) if i["id"] == f"#{rel}"]

        lines, data = status(repo)  # open, registered as a chain
        self.assertEqual(len(mine(data)), 1)
        self.assertEqual(mine(data)[0]["state"], "open")
        for st in ("work", "blocked"):
            move = ["run", "tasks", "move", str(rel), st]
            self.assertEqual(echo(repo, *move, *(["--reason", "the tests fail at dev"] if st == "blocked" else []))
                             .returncode, 0)
            lines, data = status(repo)
            self.assertEqual(len(mine(data)), 1, st)  # never twice: the tasks reporter delegates it
            self.assertEqual(mine(data)[0]["source"], "scripts/mattflow.py status")
        self.assertEqual((mine(data)[0]["state"], mine(data)[0]["detail"]), ("blocked", "the tests fail at dev"))
        self.assertIn("      blocked: the tests fail at dev", lines)


class MigrationNoteTests(unittest.TestCase):
    def test_the_status_reporters_migration_note(self):
        note = SOURCE / "migrations/unreleased/task-105.md"
        self.assertEqual(versions.check_migration(note), ("minor", []))
        text = note.read_text(encoding="utf-8")
        self.assertIn("echo:status", text)
        self.assertIn("matt-flow", text)
        self.assertIn("Nothing to do by hand", text)
        self.assertIn("echo.py install .", text)
        self.assertIn("bundle upgrade matt-flow tests", text)
        self.assertIn("does nothing before the refresh", text)
        self.assertIn("one unit by the owner's call", text)


if __name__ == "__main__":
    unittest.main()
