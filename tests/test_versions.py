import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib import history, versions
from echo_lib.errors import EchoError
from echo_lib.install import install
from echo_lib.project import Project
from tests.helpers import git, make_git_dir

SOURCE = Path(__file__).resolve().parent.parent


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        write(self.root / "VERSION", "1.2.3\n")

    def test_bumped(self):
        self.assertEqual([versions.bumped("1.2.3", b) for b in versions.BUMPS], ["1.2.4", "1.3.0", "2.0.0"])
        with self.assertRaises(EchoError):
            versions.parse("1.2")

    def test_source_problems(self):
        write(self.root / "migrations/unreleased/a.md", "bump: huge\nDo it.\n")
        write(self.root / "migrations/unreleased/b.md", "bump: patch\n\n")
        write(self.root / "migrations/9.0.0/c.md", "bump: patch\nx\n")
        write(self.root / "migrations/junk/d.md", "x")
        errs = "\n".join(versions.source_problems(self.root))
        for part in ("unreleased/a.md: first line must be", "unreleased/b.md: no instructions",
                     "migrations/9.0.0: above VERSION 1.2.3", "migrations/junk: folder name"):
            self.assertIn(part, errs)

    def test_release(self):
        with self.assertRaisesRegex(EchoError, "nothing to release"):
            versions.release(self.root)
        write(self.root / "migrations/unreleased/a.md", "bump: patch\nRun bundle upgrade.\n")
        write(self.root / "migrations/unreleased/b.md", "bump: minor\nRename x.\n")
        self.assertEqual(versions.release(self.root), ("1.3.0", ["a.md", "b.md"]))
        self.assertEqual((self.root / "VERSION").read_text(), "1.3.0\n")
        self.assertEqual(sorted(p.name for p in (self.root / "migrations/1.3.0").iterdir()), ["a.md", "b.md"])
        self.assertEqual(list((self.root / "migrations/unreleased").iterdir()), [])

    def test_release_to_a_given_version(self):
        self.assertIsNone(versions.unreleased_bump(self.root))
        write(self.root / "migrations/unreleased/a.md", "bump: patch\nRun bundle upgrade.\n")
        write(self.root / "migrations/unreleased/b.md", "bump: major\nRename x.\n")
        self.assertEqual(versions.unreleased_bump(self.root), "major")
        with self.assertRaisesRegex(EchoError, "not above VERSION 1.2.3: the VERSION file is ahead of the tags; "
                                               "is the tag v1.2.3 lost"):
            versions.release(self.root, "1.2.3")
        (self.root / "migrations/3.0.0").mkdir()  # left empty by an undone try: not "above VERSION"
        self.assertEqual(versions.source_problems(self.root), [])
        self.assertEqual(versions.release(self.root, "3.0.0"), ("3.0.0", ["a.md", "b.md"]))
        self.assertEqual((self.root / "VERSION").read_text(), "3.0.0\n")


class ProjectTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.src = Path(tmp.name) / "echo"
        self.src.mkdir()
        shutil.copy2(SOURCE / "echo.py", self.src / "echo.py")
        for d in ("echo_lib", "bundles"):
            shutil.copytree(SOURCE / d, self.src / d, ignore=shutil.ignore_patterns("__pycache__"))
        write(self.src / "VERSION", "1.0.0\n")
        self.repo = make_git_dir(self)
        self.proj = Project(self.repo)

    def release(self, version: str, files: dict[str, str]) -> None:
        for name, text in files.items():
            write(self.src / "migrations" / version / name, text)
        write(self.src / "VERSION", version + "\n")

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.repo / "_echo/echo.py"), *args], cwd=self.repo,
                              capture_output=True, text=True)

    def test_fresh_install_has_nothing_pending(self):
        self.release("1.1.0", {"a.md": "bump: minor\nOld step.\n"})
        install(self.src, self.repo)
        self.assertEqual((versions.installed(self.proj), versions.migrated(self.proj)), ("1.1.0", "1.1.0"))
        self.assertEqual(versions.pending(self.proj), [])
        self.assertEqual(self.cli("migrations").stdout.strip(), "no pending migrations")

    def test_update_shows_pending_until_done(self):
        install(self.src, self.repo)
        self.release("1.1.0", {"a.md": "bump: minor\nRename the tag.\n"})
        self.release("1.1.1", {"b.md": "bump: patch\nRun `bundle upgrade`.\n"})
        out = install(self.src, self.repo)
        self.assertIn("echo 1.1.1: 2 migration(s) to apply: run `python _echo/echo.py migrations`", out)
        self.assertIn("echo was updated to 1.1.1; 2 migration(s) since 1.0.0 are not applied", "\n".join(versions.problems(self.proj)))
        r = self.cli("migrations")
        self.assertEqual(r.returncode, 1)
        self.assertIn("## 1.1.0/a.md\nRename the tag.\n\n## 1.1.1/b.md\nRun `bundle upgrade`.", r.stdout)
        self.assertEqual(self.cli("migrations", "done").stdout.strip(), "migrated to 1.1.1")
        self.assertEqual(versions.pending(self.proj), [])
        self.assertEqual(versions.problems(self.proj), [])
        self.assertIn("migrated", [e["event"] for e in history.events(self.proj)])
        self.assertEqual(self.cli("version").stdout.strip(), "echo 1.1.1, migrated to 1.1.1")

    def test_install_older_than_versioning_starts_at_zero(self):
        install(self.src, self.repo)
        for f in ("VERSION", "migrated"):
            (self.repo / "_echo" / f).unlink()
        self.release("1.1.0", {"a.md": "bump: minor\nStep.\n"})
        install(self.src, self.repo)
        self.assertEqual(versions.migrated(self.proj), "0.0.0")
        self.assertEqual(len(versions.pending(self.proj)), 1)


if __name__ == "__main__":
    unittest.main()
