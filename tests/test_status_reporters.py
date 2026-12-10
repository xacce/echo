"""The bundles' `echo:status` reporters: matt-flow lists the chains merged into dev and not yet in staging and the
release task; tests gives the journal's verdict at the dev and staging heads and what holds the release. One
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


def common(root: Path) -> Path:
    return Path(out(root, "rev-parse", "--path-format=absolute", "--git-common-dir"))


def journal(root: Path, *records: dict) -> None:
    """What the tests journal holds: the tests bundle's runs.jsonl (local to the clone)."""
    p = common(root) / "echo-tests" / "runs.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec) + "\n")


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


def build(case: unittest.TestCase) -> Path:
    """main (staging) and dev ahead of it by two first-parent commits, one a chain's PR title and one a direct fix;
    core, matt-flow and tests installed, the release task made later by each test."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    git(root, "init", "-q", "-b", "main")
    configure(root)
    install(SOURCE, root, ["matt-flow", "tests"])
    (root / "_echo/config.json").write_text(json.dumps(config()), encoding="utf-8")
    commit(root, "echo", 1, {"README": "x\n"})
    git(root, "checkout", "-q", "-b", "dev")
    commit(root, "#6 Finish: feature B (#42)", 2, {"b.txt": "b\n"})
    commit(root, "fix: after release", 3, {"fix.txt": "x\n"})
    return root


class StatusReporterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo = template_of(cls, build)  # built once; each test copies it

    def dev_tests(self, data: dict) -> dict:
        return next(i for i in data["in_dev"]["items"] if i["id"] == "tests" and i["title"].startswith("dev @"))

    def staging_tests(self, data: dict) -> dict:
        return next(i for i in data["in_dev"]["staging_report"]["items"]
                    if i["id"] == "tests" and i["title"].startswith("main @"))

    def test_tests_reporter_names_the_dev_hold(self):
        """A test with a run only on older code: stale; a run at dev's code: green; a failed one: red."""
        repo = copy_of(self, self.repo)
        main, dev = out(repo, "rev-parse", "main"), out(repo, "rev-parse", "dev")
        journal(repo, {"test": "python:a", "commit": main, "result": "passed"})
        lines, data = status(repo)
        self.assertEqual(lines[-1], "  -> held: dev tests stale")
        self.assertIn("    stale: 1 of 1 without a run at this code", lines)  # named in dev's card
        self.assertEqual(self.dev_tests(data)["state"], "stale")
        self.assertEqual(self.staging_tests(data)["state"], "green")  # its run is on staging's code

        journal(repo, {"test": "python:a", "commit": dev, "result": "passed"})
        lines, data = status(repo)
        self.assertEqual(lines[-1], "  -> nothing holds it")  # green holds nothing
        self.assertIn("    green: 1 test(s) passed at this code", lines)
        self.assertEqual(self.dev_tests(data)["state"], "green")
        self.assertEqual(self.dev_tests(data)["detail"], "1 test(s) passed at this code")

        journal(repo, {"test": "python:b", "commit": dev, "result": "failed"})
        lines, data = status(repo)
        self.assertEqual(lines[-1], "  -> held: dev red (1 failed)")
        self.assertIn("    red: 1 of 2 failed", lines)
        self.assertEqual(self.dev_tests(data)["state"], "red")
        self.assertEqual(self.staging_tests(data)["state"], "stale")  # b has no run at staging's code

    def test_mattflow_lists_merged_chains_and_the_release_task(self):
        repo = copy_of(self, self.repo)
        added = echo(repo, "run", "tasks", "add", "Release", "--type", "release")
        self.assertEqual(added.returncode, 0, added.stderr)
        lines, data = status(repo)
        items = data["in_dev"]["items"]
        self.assertIn(("#6", "Finish: feature B", "in dev", "not in staging"),
                      [(i["id"], i["title"], i["state"], i["detail"]) for i in items])
        self.assertNotIn("fix: after release", [i["title"] for i in items])  # a direct commit: core's line only
        release = next(i for i in data["in_dev"]["staging_report"]["items"] if i["id"] == "#1")
        self.assertEqual((release["title"], release["state"], release["detail"]), ("Release", "draft", "not released"))
        self.assertIn("  #6 Finish: feature B (#42) · 2001-01-02", lines)
        self.assertIn("  #6 Finish: feature B", lines)
        self.assertIn("    in dev: not in staging", lines)
        self.assertEqual(lines[lines.index("  staging:") + 1:][:2], ["    #1 Release", "      draft: not released"])

    def test_a_red_or_stale_run_holds_a_release_task_too(self):
        repo = copy_of(self, self.repo)
        journal(repo, {"test": "python:a", "commit": out(repo, "rev-parse", "dev"), "result": "failed"})
        echo(repo, "run", "tasks", "add", "Release", "--type", "release")
        lines, data = status(repo)
        self.assertEqual(data["in_dev"]["staging_report"]["items"][0]["title"], "Release")
        self.assertEqual(lines[-1], "  -> held: dev red (1 failed)")


class OneBranchReporterTests(unittest.TestCase):
    """dev and staging are one branch: nothing to release, whatever the reporters say."""

    def test_nothing_to_release(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        git(root, "init", "-q", "-b", "main")
        configure(root)
        install(SOURCE, root, ["tests"])
        (root / "_echo/config.json").write_text(json.dumps({"branches": {"dev": "main", "staging": "main"}}),
                                                encoding="utf-8")
        sha = commit(root, "echo", 1, {"README": "x\n"})
        git(root, "tag", "v1.0.0")
        journal(root, {"test": "python:a", "commit": sha, "result": "failed"})
        lines, data = status(root)
        self.assertEqual(lines[-1], "  -> nothing to release")  # the tests are red, but nothing waits for a release
        self.assertEqual(data["in_dev"]["items"][0]["state"], "red")


class MigrationNoteTests(unittest.TestCase):
    def test_the_status_reporters_migration_note(self):
        note = SOURCE / "migrations/unreleased/task-105.md"
        self.assertEqual(versions.check_migration(note), ("minor", []))
        text = note.read_text(encoding="utf-8")
        self.assertIn("echo:status", text)
        self.assertIn("matt-flow", text)
        self.assertIn("dev tests stale", text)
        self.assertTrue(text.rstrip().splitlines()[-2].startswith("Nothing to do"), text)


if __name__ == "__main__":
    unittest.main()
