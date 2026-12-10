import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from echo_lib import gitinfo, history, versions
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
        with self.assertRaisesRegex(EchoError, "not above VERSION 1.2.3"):
            versions.release(self.root, "1.2.3")
        self.assertEqual(versions.release(self.root, "3.0.0"), ("3.0.0", ["a.md", "b.md"]))
        self.assertEqual((self.root / "VERSION").read_text(), "3.0.0\n")


class SchemeTests(unittest.TestCase):
    def test_next_after(self):
        day = date(2026, 3, 7)
        self.assertEqual(versions.next_after("semver", ["0.9.1", "0.10.0", "0.2.0"], "patch"), "0.10.1")
        self.assertEqual(versions.next_after("semver", [], "minor"), "0.1.0")
        self.assertEqual(versions.next_after("counter", ["2", "10", "9"]), "11")
        self.assertEqual(versions.next_after("counter", []), "1")
        self.assertEqual(versions.next_after("calver", [], today=day), "2026.03.07.1")
        self.assertEqual(versions.next_after("calver", ["2026.03.06.4"], today=day), "2026.03.07.1")
        self.assertEqual(versions.next_after("calver", ["2026.03.07.1", "2026.03.07.2"], today=day), "2026.03.07.3")
        with self.assertRaisesRegex(EchoError, "semver needs a bump"):
            versions.next_after("semver", ["1.0.0"], None)


SUBSCRIBER = """import os, sys
from pathlib import Path
root = Path(os.environ["ECHO_ROOT"])
with open(root / "fired.log", "a", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
if (root / "fail.flag").exists():
    sys.exit("subscriber broke")
"""


def bare_origin(case: unittest.TestCase, repo: Path) -> Path:
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    bare = Path(tmp.name)
    git(bare, "init", "-q", "--bare")
    git(repo, "remote", "add", "origin", str(bare))
    return bare


def out(*cmd, cwd=None, env=None) -> subprocess.CompletedProcess:
    return subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")


class MakeTests(unittest.TestCase):
    def setUp(self):
        self.repo = make_git_dir(self)
        self.proj = Project(self.repo)
        self.branch = out("git", "-C", self.repo, "branch", "--show-current").stdout.strip()
        write(self.repo / ".gitignore", "fired.log\nfail.flag\n")
        write(self.repo / "_echo/scripts/sub.py", SUBSCRIBER)
        write(self.repo / "_echo/scripts/bump.py", "import sys\nprint(sys.argv[1])\n")
        write(self.repo / "_echo/triggers.txt", "echo:new-version scripts/sub.py\n")
        self.config({"scheme": "counter"})

    def config(self, versioning: dict) -> None:
        self.proj.save_config({"branches": {"staging": self.branch}, "versioning": versioning})
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "config")

    def tags(self) -> list[str]:
        return out("git", "-C", self.repo, "tag").stdout.split()

    def make_cli(self) -> subprocess.CompletedProcess:
        return out(sys.executable, SOURCE / "echo.py", "--root", self.repo, "version", "make")

    def test_config_errors(self):
        for bad, part in (({"scheme": "roman"}, "versioning.scheme"), ({"step": 1}, "unknown keys"),
                          ({"bump": ""}, "versioning.bump")):
            self.proj.save_config({"versioning": bad})
            with self.assertRaisesRegex(EchoError, part):
                versions.versioning(self.proj)

    def test_semver_bump_from_caller_or_script(self):
        self.config({"scheme": "semver"})
        with self.assertRaisesRegex(EchoError, "--bump"):
            versions.next_version(self.proj)
        git(self.repo, "tag", "v1.4.2")
        git(self.repo, "tag", "vjunk")
        self.assertEqual(versions.next_version(self.proj, "major"), "2.0.0")
        self.config({"scheme": "semver", "bump": "scripts/bump.py minor"})
        self.assertEqual(versions.next_version(self.proj), "1.5.0")
        self.config({"scheme": "semver", "bump": "scripts/bump.py ''"})
        with self.assertRaisesRegex(EchoError, "nothing to release"):
            versions.next_version(self.proj)
        self.config({"scheme": "semver", "bump": "scripts/bump.py huge"})
        with self.assertRaisesRegex(EchoError, "printed 'huge'"):
            versions.next_version(self.proj)

    def test_make_tags_and_fires(self):
        head = gitinfo.head_sha(self.repo)
        self.assertEqual(versions.make(self.proj), ("1", head, []))
        self.assertEqual(self.tags(), ["v1"])
        self.assertEqual((self.repo / "fired.log").read_text(encoding="utf-8"), f"1 {head}\n")
        with self.assertRaisesRegex(EchoError, "HEAD is already v1"):
            versions.make(self.proj)
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "more")
        self.assertEqual(versions.make(self.proj)[0], "2")

    def test_make_refuses_off_staging_and_dirty(self):
        git(self.repo, "checkout", "-q", "-b", "dev")
        with self.assertRaisesRegex(EchoError, "staging branch"):
            versions.make(self.proj)
        git(self.repo, "checkout", "-q", self.branch)
        write(self.repo / "README", "changed\n")
        with self.assertRaisesRegex(EchoError, "uncommitted"):
            versions.make(self.proj)
        self.assertEqual(self.tags(), [])

    def test_failed_subscriber_drops_the_tag(self):
        write(self.repo / "fail.flag", "")
        r = self.make_cli()
        self.assertEqual(r.returncode, 1)
        self.assertIn("subscriber broke", r.stdout)
        self.assertIn("echo:new-version script(s) failed", r.stdout)
        self.assertEqual(self.tags(), [])

    def test_make_pushes_to_origin(self):
        bare = bare_origin(self, self.repo)
        r = self.make_cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("v1 at ", r.stdout)
        remote = out("git", "-C", bare, "show-ref").stdout
        self.assertIn("refs/tags/v1", remote)
        self.assertIn(f"refs/heads/{self.branch}", remote)


FAKE_GH = """import os, sys
args = sys.argv[1:]
notes = open(args[args.index("--notes-file") + 1], encoding="utf-8").read()
with open(os.environ["FAKE_GH_LOG"], "w", encoding="utf-8") as f:
    f.write(" ".join(args[:args.index("--notes-file")]) + "\\n" + notes)
print("https://github.com/x/echo/releases/tag/" + args[2])
"""


class EchoReleaseTests(unittest.TestCase):
    """echo's own release on a copy of the echo source: `_echo/scripts/release.py` is the versioning.bump script
    and the echo:new-version subscriber."""

    def test_release_moves_migrations_tags_and_publishes(self):
        repo = make_git_dir(self)
        for f in ("echo.py", "VERSION"):
            shutil.copy2(SOURCE / f, repo / f)
        for d in ("echo_lib", "bundles"):
            shutil.copytree(SOURCE / d, repo / d, ignore=shutil.ignore_patterns("__pycache__"))
        write(repo / ".gitignore", "__pycache__/\n")
        old = versions.read_version(repo / "VERSION")
        install(repo, repo)
        (repo / "_echo/scripts").mkdir(exist_ok=True)
        for f in ("release.py", "gh_account.py"):
            shutil.copy2(SOURCE / "_echo/scripts" / f, repo / "_echo/scripts" / f)
        branch = out("git", "-C", repo, "branch", "--show-current").stdout.strip()
        Project(repo).save_config({"branches": {"staging": branch},
                                   "versioning": {"scheme": "semver", "bump": "scripts/release.py bump"}})
        write(repo / "_echo/triggers.txt", "echo:new-version scripts/release.py new-version\n")
        bare = bare_origin(self, repo)
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "echo source")
        git(repo, "tag", f"v{old}")
        git(repo, "push", "-q", "origin", branch, f"v{old}")
        write(repo / "migrations/unreleased/a.md", "bump: patch\nRun bundle upgrade.\n")
        write(repo / "migrations/unreleased/b.md", "bump: minor\nRename x.\n")
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", "work since the last version")
        git(repo, "push", "-q", "origin", branch)
        tools = make_git_dir(self, commit=False)
        write(tools / "gh.py", FAKE_GH)
        env = {**os.environ, "ECHO_ROOT": str(repo), "ECHO_GH": str(tools / "gh.py"), "FAKE_GH_LOG": str(tools / "gh.log")}

        new = versions.bumped(old, "minor")
        r = out(sys.executable, "_echo/scripts/release.py", cwd=repo, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(versions.read_version(repo / "VERSION"), new)
        for d in ("migrations", "_echo/migrations"):
            self.assertEqual(sorted(p.name for p in (repo / d / new).iterdir()), ["a.md", "b.md"])
        head = gitinfo.head_sha(repo)
        self.assertEqual(gitinfo.verify_sha(repo, f"v{new}"), head)
        self.assertEqual(out("git", "-C", repo, "status", "--porcelain").stdout, "")
        self.assertEqual(out("git", "-C", bare, "rev-parse", f"v{new}^{{commit}}", branch).stdout.split(), [head, head])
        published = (tools / "gh.log").read_text(encoding="utf-8")
        self.assertTrue(published.startswith(f"release create v{new} --verify-tag --title v{new}\n"), published)
        self.assertIn("### a\n\nRun bundle upgrade.", published)
        self.assertIn("### b\n\nRename x.", published)
        self.assertEqual(out(sys.executable, "_echo/scripts/release.py", "bump", cwd=repo, env=env).stdout.strip(), "")
        git(repo, "commit", "-q", "--allow-empty", "-m", "no migration")
        again = out(sys.executable, "_echo/scripts/release.py", cwd=repo, env=env)
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("nothing to release", again.stderr)
        self.assertEqual(gitinfo.verify_sha(repo, f"v{new}"), head)
        self.assertNotIn(f"v{versions.bumped(new, 'patch')}", out("git", "-C", repo, "tag").stdout.split())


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
