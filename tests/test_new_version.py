"""The core's project versions: schemes, `echo.py new-version`, and echo's own subscriber `_echo/scripts/release.py`."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

from echo_lib import versions
from echo_lib.errors import EchoError
from echo_lib.project import Project
from tests.helpers import git, make_git_dir

SOURCE = Path(__file__).resolve().parent.parent

SUBSCRIBER = """import os, sys
with open(os.path.join(os.environ["ECHO_ROOT"], "fired.txt"), "a", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
sys.exit(int(os.environ.get("FAIL_SUBSCRIBER", "0")))
"""

FAKE_GH = """import json, os, sys
log = os.environ["FAKE_GH_LOG"]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"args": sys.argv[1:], "stdin": "" if sys.argv[1:3] == ["release", "view"] else sys.stdin.read()}) + "\\n")
sys.exit(1 if sys.argv[1:3] == ["release", "view"] else 0)
"""


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def with_origin(case: unittest.TestCase, root: Path) -> Path:
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    bare = Path(tmp.name) / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(root, "remote", "add", "origin", str(bare))
    git(root, "push", "-q", "origin", "HEAD")
    return bare


class SchemeTests(unittest.TestCase):
    def test_semver_takes_the_highest_tag_and_needs_a_bump(self):
        tags = ["0.9.2", "0.10.0", "2026.01.01.1", "junk"]
        self.assertEqual(versions.next_version("semver", tags, "patch"), "0.10.1")
        self.assertEqual(versions.next_version("semver", tags, "major"), "1.0.0")
        self.assertEqual(versions.next_version("semver", [], "minor"), "0.1.0")
        with self.assertRaisesRegex(EchoError, "semver needs a bump"):
            versions.next_version("semver", tags)

    def test_calver_counts_within_the_day(self):
        day = date(2026, 12, 10)
        tags = ["2026.12.10.1", "2026.12.10.2", "2026.12.09.7", "3"]
        self.assertEqual(versions.next_version("calver", tags, today=day), "2026.12.10.3")
        self.assertEqual(versions.next_version("calver", tags, today=date(2026, 12, 11)), "2026.12.11.1")
        self.assertEqual(versions.next_version("calver", [], today=day), "2026.12.10.1")
        with self.assertRaisesRegex(EchoError, "takes no bump"):
            versions.next_version("calver", tags, "patch", today=day)

    def test_counter(self):
        self.assertEqual(versions.next_version("counter", ["1", "9", "10", "1.2.3"]), "11")
        self.assertEqual(versions.next_version("counter", []), "1")

    def test_config(self):
        root = make_git_dir(self)
        proj = Project(root)
        with self.assertRaisesRegex(EchoError, "no versioning scheme"):
            versions.versioning(proj)
        for cfg, want in (("counter", ("counter", None)),
                          ({"scheme": "semver", "bump": "scripts/b.py --x 'a b'"}, ("semver", ["scripts/b.py", "--x", "a b"]))):
            proj.save_config({"versioning": cfg})
            self.assertEqual(versions.versioning(proj), want)
        for bad in ("lunar", {"scheme": "calver", "bump": "scripts/b.py"}, {"scheme": "semver", "bump": ""}):
            proj.save_config({"versioning": bad})
            with self.assertRaises(EchoError):
                versions.versioning(proj)


class NewVersionTests(unittest.TestCase):
    """`echo.py new-version` in a project with a subscriber bound to echo:new-version."""

    def setUp(self):
        self.root = make_git_dir(self)
        git(self.root, "branch", "-M", "main")
        proj = Project(self.root)
        proj.save_config({"versioning": {"scheme": "semver", "bump": "scripts/bump.py"}})
        write(self.root / "_echo/scripts/bump.py", "print('minor')\n")
        write(self.root / "_echo/scripts/sub.py", SUBSCRIBER)
        write(self.root / "_echo/triggers.txt", "echo:new-version scripts/sub.py\n")
        write(self.root / ".gitignore", "fired.txt\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "setup")
        git(self.root, "tag", "v1.2.3")

    def cli(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SOURCE / "echo.py"), "--root", str(self.root), "new-version", *args],
                              capture_output=True, text=True, env={**os.environ, **env})

    def fired(self) -> str:
        p = self.root / "fired.txt"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def test_off_staging_and_dry_run_only_print(self):
        git(self.root, "checkout", "-q", "-b", "dev")
        r = self.cli("--bump", "patch")
        self.assertEqual((r.returncode, r.stdout), (0, "1.2.4\n"), r.stderr)
        git(self.root, "checkout", "-q", "main")
        self.assertEqual(self.cli("--dry-run").stdout, "1.3.0\n")
        self.assertEqual(out(self.root, "tag", "-l"), "v1.2.3")
        self.assertEqual(self.fired(), "")

    def test_on_staging_tags_fires_and_pushes(self):
        bare = with_origin(self, self.root)
        git(self.root, "commit", "-q", "--allow-empty", "-m", "work")
        head = out(self.root, "rev-parse", "HEAD")
        r = self.cli()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("1.3.0\n"), r.stdout)
        self.assertIn("pushed v1.3.0", r.stdout)
        self.assertEqual(self.fired(), f"1.3.0 {head}\n")
        self.assertEqual(out(bare, "rev-parse", "v1.3.0^{commit}"), head)
        r = self.cli()
        self.assertEqual(r.returncode, 1)
        self.assertIn("HEAD is already v1.3.0", r.stderr)

    def test_a_failed_subscriber_keeps_the_tag_local_and_says_how_to_go_on(self):
        bare = with_origin(self, self.root)
        git(self.root, "commit", "-q", "--allow-empty", "-m", "work")
        r = self.cli("--bump", "major", FAIL_SUBSCRIBER="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("trigger run echo:new-version -- 2.0.0 ", r.stdout)
        self.assertEqual(out(self.root, "tag", "-l", "v2*"), "v2.0.0")
        self.assertEqual(out(bare, "tag", "-l", "v2*"), "")

    def test_refuses_uncommitted_and_behind_origin(self):
        bare = with_origin(self, self.root)
        write(self.root / "README", "changed\n")
        self.assertIn("uncommitted changes", self.cli().stderr)
        git(self.root, "checkout", "-q", "README")
        other = make_git_dir(self, commit=False)
        git(other, "fetch", "-q", str(bare), "main")
        git(other, "checkout", "-q", "FETCH_HEAD")
        git(other, "commit", "-q", "--allow-empty", "-m", "ahead")
        git(other, "push", "-q", str(bare), "HEAD:refs/heads/main")
        r = self.cli()
        self.assertEqual(r.returncode, 1)
        self.assertIn("main is behind origin/main: pull first", r.stderr)

    def test_a_bad_bump_script(self):
        write(self.root / "_echo/scripts/bump.py", "print('huge')\n")
        self.assertIn("printed 'huge', not patch|minor|major", self.cli("--dry-run").stderr)
        write(self.root / "_echo/scripts/bump.py", "import sys; sys.exit('nothing to release')\n")
        self.assertIn("nothing to release", self.cli("--dry-run").stderr)


class EchoReleaseTests(unittest.TestCase):
    """echo's own versions: a copy of the echo source with `_echo/scripts/release.py` as the bump and the subscriber."""

    def setUp(self):
        self.root = make_git_dir(self)
        git(self.root, "branch", "-M", "main")
        shutil.copy2(SOURCE / "echo.py", self.root / "echo.py")
        shutil.copytree(SOURCE / "echo_lib", self.root / "echo_lib", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "bundles").mkdir()  # a release needs no bundles; copying them all is the slow part
        write(self.root / "VERSION", "1.2.3\n")
        write(self.root / "migrations/1.2.3/old.md", "bump: patch\nOld step.\n")
        subprocess.run([sys.executable, "echo.py", "install", "."], cwd=self.root, check=True, capture_output=True)
        (self.root / "_echo/scripts").mkdir(exist_ok=True)  # an install without bundles has no scripts
        for s in ("release.py", "gh_account.py"):
            shutil.copy2(SOURCE / "_echo/scripts" / s, self.root / "_echo/scripts" / s)
        Project(self.root).save_config({"versioning": {"scheme": "semver", "bump": "scripts/release.py bump"}})
        write(self.root / "_echo/triggers.txt", "echo:new-version scripts/release.py new-version\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "setup")
        git(self.root, "tag", "v1.2.3")
        # the work merged since v1.2.3
        write(self.root / "migrations/unreleased/a.md", "bump: patch\nRun `bundle upgrade`.\n")
        write(self.root / "migrations/unreleased/b.md", "bump: minor\nRename x.\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "work")
        self.bare = with_origin(self, self.root)
        self.log = self.root.parent / f"{self.root.name}-gh.log"
        self.addCleanup(lambda: self.log.unlink(missing_ok=True))
        self.fake = self.root.parent / f"{self.root.name}-gh.py"
        self.fake.write_text(FAKE_GH, encoding="utf-8")
        self.addCleanup(lambda: self.fake.unlink(missing_ok=True))

    def run_release(self, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "ECHO_GH": str(self.fake), "FAKE_GH_LOG": str(self.log)}
        return subprocess.run([sys.executable, "_echo/echo.py", "run", "release", *args], cwd=self.root,
                              capture_output=True, text=True, env=env)

    def test_bump_and_version_mismatch(self):
        r = subprocess.run([sys.executable, "_echo/scripts/release.py", "bump"], cwd=self.root, capture_output=True,
                           text=True)
        self.assertEqual(r.stdout, "minor\n", r.stderr)
        with self.assertRaisesRegex(EchoError, "VERSION 1.2.3 with the bump minor gives 1.3.0, not 1.4.0"):
            versions.release(self.root, "1.4.0")
        self.assertTrue((self.root / "migrations/unreleased/a.md").exists())
        write(self.root / "migrations/unreleased/c.md", "bump: major\nDrop y.\n")
        self.assertEqual(versions.unreleased_bump(self.root), "major")

    def test_no_unreleased_migrations_no_release(self):
        for f in (self.root / "migrations/unreleased").glob("*.md"):
            f.unlink()
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "nothing to release")
        r = self.run_release()
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing to release", r.stderr)
        self.assertEqual(out(self.root, "tag", "-l"), "v1.2.3")
        self.assertEqual((self.root / "VERSION").read_text(), "1.2.3\n")
        self.assertFalse(self.log.exists())

    def test_release_moves_commits_tags_pushes_and_publishes(self):
        r = self.run_release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.root / "VERSION").read_text(), "1.3.0\n")
        self.assertEqual(sorted(p.name for p in (self.root / "migrations/1.3.0").iterdir()), ["a.md", "b.md"])
        self.assertTrue((self.root / "_echo/migrations/1.3.0/b.md").exists())
        self.assertEqual(out(self.root, "log", "-1", "--format=%s"), "release v1.3.0")
        head = out(self.root, "rev-parse", "HEAD")
        self.assertEqual(out(self.root, "rev-parse", "v1.3.0^{commit}"), head)
        self.assertEqual(out(self.bare, "rev-parse", "v1.3.0^{commit}"), head)
        self.assertEqual(out(self.bare, "rev-parse", "main"), head)
        calls = [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()]
        create = [c for c in calls if c["args"][:2] == ["release", "create"]]
        self.assertEqual(len(create), 1)
        self.assertEqual(create[0]["args"][2:5], ["v1.3.0", "--verify-tag", "--title"])
        self.assertIn("## a (patch)\n\nRun `bundle upgrade`.", create[0]["stdin"])
        self.assertIn("## b (minor)\n\nRename x.", create[0]["stdin"])
        r = self.run_release()
        self.assertEqual(r.returncode, 1)
        self.assertIn("nothing to release", r.stderr)


if __name__ == "__main__":
    unittest.main()
