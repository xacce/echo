import os
import shlex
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
from tests.helpers import copy_of, git, make_git_dir, template_of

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


SUBSCRIBER = """import os, subprocess, sys
from pathlib import Path
root = Path(os.environ["ECHO_ROOT"])
name, args = sys.argv[1], sys.argv[2:]
with open(root / "fired.log", "a", encoding="utf-8") as f:
    f.write(" ".join([os.environ["ECHO_TRIGGER"], name, *args]) + "\\n")
if (root / f"fail-{name}.flag").exists():
    (root / "half-done.txt").write_text("x")
    sys.exit(f"{name} broke")
if (root / f"litter-{name}.flag").exists():
    (root / "notes").mkdir()
    (root / "notes" / f"{name}.txt").write_text(args[0])
if (root / f"commit-{name}.flag").exists():
    (root / f"{name}.txt").write_text(args[0])
    subprocess.run(["git", "add", f"{name}.txt"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", name], cwd=root, check=True)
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


def undo_commands(message: str) -> list[list[str]]:
    """The recovery `make` prints after "to drop them: `...`", as argv lists."""
    line = message.split("to drop them: `", 1)[1].split("`", 1)[0]
    return [shlex.split(c) for c in line.split(" && ")]


class MakeTests(unittest.TestCase):
    def setUp(self):
        self.repo = make_git_dir(self)
        self.proj = Project(self.repo)
        self.branch = out("git", "-C", self.repo, "branch", "--show-current").stdout.strip()
        write(self.repo / ".gitignore", "fired.log\n*.flag\n")
        write(self.repo / "_echo/scripts/sub.py", SUBSCRIBER)
        write(self.repo / "_echo/scripts/bump.py",
              "import sys\nprint(sys.argv[1])\nsys.exit(sys.argv[1] == 'broken')\n")
        write(self.repo / "_echo/triggers.txt", "echo:new-version scripts/sub.py a\necho:new-version scripts/sub.py b\n"
                                                "echo:version-published scripts/sub.py pub\n")
        self.config({"scheme": "counter"})

    def config(self, versioning: dict) -> None:
        self.proj.save_config({"branches": {"staging": self.branch}, "versioning": versioning})
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "config")

    def flag(self, name: str) -> None:
        write(self.repo / f"{name}.flag", "")

    def tags(self) -> list[str]:
        return out("git", "-C", self.repo, "tag").stdout.split()

    def fired(self) -> list[str]:
        log = self.repo / "fired.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def cli(self, *args: str) -> subprocess.CompletedProcess:
        return out(sys.executable, SOURCE / "echo.py", "--root", self.repo, "version", *args)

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
        git(self.repo, "checkout", "-q", "-b", "side")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "side")
        git(self.repo, "tag", "v9.0.0")
        git(self.repo, "checkout", "-q", self.branch)
        self.assertEqual(versions.next_version(self.proj, "major"), "2.0.0")
        self.config({"scheme": "semver", "bump": "scripts/bump.py minor"})
        self.assertEqual(versions.next_version(self.proj), "1.5.0")
        self.config({"scheme": "semver", "bump": "scripts/bump.py huge"})
        with self.assertRaisesRegex(EchoError, "printed 'huge'"):
            versions.next_version(self.proj)

    def test_nothing_to_release_has_its_own_exit_code(self):
        self.config({"scheme": "semver", "bump": "scripts/bump.py ''"})
        with self.assertRaisesRegex(versions.NothingToRelease, "nothing to release"):
            versions.next_version(self.proj)
        for action in ("next", "make"):
            r = self.cli(action)
            self.assertEqual(r.returncode, versions.NOTHING_EXIT, r.stderr)
            self.assertIn("nothing to release", r.stderr)
        self.config({"scheme": "semver", "bump": "scripts/bump.py broken"})
        r = self.cli("make")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual((self.tags(), self.fired()), ([], []))

    def test_make_prepares_tags_the_result_and_publishes(self):
        base = gitinfo.head_sha(self.repo)
        self.flag("commit-a")
        self.flag("commit-b")
        version, commit = versions.make(self.proj)
        self.assertEqual(version, "1")
        self.assertEqual(commit, gitinfo.head_sha(self.repo))
        self.assertEqual(out("git", "-C", self.repo, "rev-list", "--count", f"{base}..{commit}").stdout.strip(), "2")
        self.assertEqual(gitinfo.verify_sha(self.repo, "v1"), commit)
        self.assertEqual(self.fired(), [f"echo:new-version a 1 {base}", f"echo:new-version b 1 {base}",
                                        f"echo:version-published pub 1 {commit}"])
        with self.assertRaisesRegex(EchoError, "HEAD is already v1$"):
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
        self.assertEqual((self.tags(), self.fired()), ([], []))

    def test_make_refuses_when_behind_origin(self):
        bare = bare_origin(self, self.repo)
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "made in another clone")
        git(self.repo, "tag", "v1")
        git(self.repo, "push", "-q", "origin", self.branch, "v1")
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")
        git(self.repo, "tag", "-d", "v1")
        head = gitinfo.head_sha(self.repo)
        with self.assertRaisesRegex(EchoError, f"1 commit\\(s\\) behind origin/{self.branch}.*nothing was done"):
            versions.make(self.proj)
        self.assertEqual(gitinfo.head_sha(self.repo), head)
        self.assertEqual(self.fired(), [])
        self.assertEqual(out("git", "-C", bare, "tag").stdout.split(), ["v1"])
        self.assertEqual(out("git", "-C", self.repo, "tag", "--points-at", "HEAD").stdout, "")

    def test_failed_prepare_tags_nothing_and_says_how_to_undo(self):
        base = gitinfo.head_sha(self.repo)
        self.flag("commit-a")
        self.flag("fail-b")
        r = self.cli("make")
        self.assertEqual(r.returncode, 1)
        self.assertIn("b broke", r.stderr)
        self.assertIn("1 echo:new-version script(s) failed", r.stderr)
        self.assertIn(f"`git reset --hard {base} && git clean -fd -- half-done.txt`", r.stderr)
        self.assertEqual(self.tags(), [])
        for cmd in undo_commands(r.stderr):
            out(*cmd, cwd=self.repo)
        self.assertEqual(gitinfo.head_sha(self.repo), base)
        self.assertEqual(out("git", "-C", self.repo, "status", "--porcelain").stdout, "")

    def test_make_pushes_to_origin(self):
        bare = bare_origin(self, self.repo)
        r = self.cli("make")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("v1 at ", r.stdout)
        remote = out("git", "-C", bare, "show-ref").stdout
        self.assertIn("refs/tags/v1", remote)
        self.assertIn(f"refs/heads/{self.branch}", remote)

    def test_failed_push_says_how_to_push_and_publish(self):
        bare_origin(self, self.repo)
        git(self.repo, "push", "-q", "origin", self.branch)
        git(self.repo, "remote", "set-url", "--push", "origin", str(self.repo / "missing.git"))
        r = self.cli("make")
        head = gitinfo.head_sha(self.repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"v1 is tagged at {head[:12]} but the push failed", r.stderr)
        self.assertIn("If origin accepts the push (a network or account error", r.stderr)
        self.assertIn(f"`git push origin {self.branch} refs/tags/v1`", r.stderr)
        self.assertIn(f"`python _echo/echo.py trigger run echo:version-published -- 1 {head}`", r.stderr)
        self.assertNotIn("echo:version-published", "\n".join(self.fired()))
        r = self.cli("make")
        self.assertIn("HEAD is already v1 and is not on origin: push by hand", r.stderr)

    def test_new_file_left_uncommitted_is_refused(self):
        base = gitinfo.head_sha(self.repo)
        self.flag("commit-a")
        self.flag("litter-b")
        r = self.cli("make")
        self.assertEqual(r.returncode, 1)
        self.assertIn("left uncommitted changes or new files; nothing is tagged", r.stderr)
        self.assertIn(f"`git reset --hard {base} && git clean -fd -- notes/`", r.stderr)
        self.assertEqual(self.tags(), [])
        self.assertNotIn("echo:version-published", "\n".join(self.fired()))
        for cmd in undo_commands(r.stderr):
            out(*cmd, cwd=self.repo)
        self.assertFalse((self.repo / "notes").exists())
        self.assertEqual(gitinfo.head_sha(self.repo), base)

    def test_push_refused_as_non_fast_forward_says_drop_and_redo(self):
        bare_origin(self, self.repo)
        git(self.repo, "push", "-q", "origin", self.branch)
        base = gitinfo.head_sha(self.repo)
        # another clone pushed staging after make's fetch: a push target whose staging moved on
        moved = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, moved, True)
        git(moved, "init", "-q", "--bare")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "pushed by another clone")
        git(self.repo, "push", "-q", str(moved), self.branch)
        git(self.repo, "reset", "-q", "--hard", base)
        git(self.repo, "remote", "set-url", "--push", "origin", str(moved))
        r = self.cli("make")
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"origin/{self.branch} moved since the fetch", r.stderr)
        self.assertIn(f"`git tag -d v1 && git reset --hard {base} && git pull --ff-only origin {self.branch}`",
                      r.stderr)
        self.assertNotIn("push by hand", r.stderr)

    def test_failed_publish_says_how_to_rerun(self):
        self.flag("fail-pub")
        r = self.cli("make")
        head = gitinfo.head_sha(self.repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"v1 is made at {head[:12]}; 1 echo:version-published script(s) failed", r.stderr)
        self.assertIn(f"`python _echo/echo.py trigger run echo:version-published -- 1 {head}`", r.stderr)
        self.assertEqual(self.tags(), ["v1"])


FAKE_GH = """import os, sys
if os.environ.get("FAKE_GH_FAIL"):
    sys.exit("gh is down")
args = sys.argv[1:]
notes = open(args[args.index("--notes-file") + 1], encoding="utf-8").read()
with open(os.environ["FAKE_GH_LOG"], "w", encoding="utf-8") as f:
    f.write(" ".join(args[:args.index("--notes-file")]) + "\\n" + notes)
print("https://github.com/x/echo/releases/tag/" + args[2])
"""


def echo_source(case: unittest.TestCase) -> Path:
    """A folder with `repo/` (a copy of the echo source, released at VERSION, with two unreleased migrations on
    top, echo's release config and bindings) and `origin.git/` (its bare origin, current)."""
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    top = Path(tmp.name)
    repo = top / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
        git(repo, "config", k, v)
    for f in ("echo.py", "VERSION"):
        shutil.copy2(SOURCE / f, repo / f)
    for d in ("echo_lib", "bundles"):
        shutil.copytree(SOURCE / d, repo / d, ignore=shutil.ignore_patterns("__pycache__"))
    write(repo / ".gitignore", "__pycache__/\n")
    install(repo, repo)
    (repo / "_echo/scripts").mkdir(exist_ok=True)
    for f in ("release.py", "gh_account.py"):
        shutil.copy2(SOURCE / "_echo/scripts" / f, repo / "_echo/scripts" / f)
    branch = out("git", "-C", repo, "branch", "--show-current").stdout.strip()
    Project(repo).save_config({"branches": {"staging": branch},
                               "versioning": {"scheme": "semver", "bump": "scripts/release.py bump"}})
    write(repo / "_echo/triggers.txt", "echo:new-version scripts/release.py new-version\n"
                                       "echo:version-published scripts/release.py published\n")
    (top / "origin.git").mkdir()
    git(top / "origin.git", "init", "-q", "--bare")
    git(repo, "remote", "add", "origin", "../origin.git")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "echo source")
    git(repo, "tag", "v" + versions.read_version(repo / "VERSION"))
    write(repo / "migrations/unreleased/a.md", "bump: patch\nRun bundle upgrade.\n")
    write(repo / "migrations/unreleased/b.md", "bump: minor\nRename x.\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "work since the last version")
    git(repo, "push", "-q", "origin", branch, "--tags")
    write(top / "gh.py", FAKE_GH)
    return top


class EchoReleaseTests(unittest.TestCase):
    """echo's own release on a copy of the echo source: `_echo/scripts/release.py` is the versioning.bump script,
    the echo:new-version subscriber (moves the migrations, commits) and the echo:version-published one (GitHub
    release)."""

    @classmethod
    def setUpClass(cls):
        cls.template = template_of(cls, echo_source)

    def setUp(self):
        top = copy_of(self, self.template)
        self.repo, self.bare = top / "repo", top / "origin.git"
        self.branch = out("git", "-C", self.repo, "branch", "--show-current").stdout.strip()
        self.old = versions.read_version(self.repo / "VERSION")
        self.new = versions.bumped(self.old, "minor")
        self.base = gitinfo.head_sha(self.repo)
        self.log = top / "gh.log"
        self.env = {**os.environ, "ECHO_ROOT": str(self.repo), "ECHO_GH": str(top / "gh.py"),
                    "FAKE_GH_LOG": str(self.log)}

    def release(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return out(sys.executable, "_echo/scripts/release.py", *args, cwd=self.repo, env={**self.env, **env})

    def on_origin(self, ref: str) -> str:
        return out("git", "-C", self.bare, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").stdout.strip()

    def test_release_moves_migrations_tags_and_publishes(self):
        r = self.release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(versions.read_version(self.repo / "VERSION"), self.new)
        for d in ("migrations", "_echo/migrations"):
            self.assertEqual(sorted(p.name for p in (self.repo / d / self.new).iterdir()), ["a.md", "b.md"])
        head = gitinfo.head_sha(self.repo)
        self.assertEqual(out("git", "-C", self.repo, "log", "-1", "--format=%s").stdout.strip(), f"release v{self.new}")
        self.assertEqual(gitinfo.verify_sha(self.repo, f"v{self.new}"), head)
        self.assertEqual(out("git", "-C", self.repo, "status", "--porcelain").stdout, "")
        self.assertEqual([self.on_origin(f"v{self.new}"), self.on_origin(self.branch)], [head, head])
        published = self.log.read_text(encoding="utf-8")
        self.assertTrue(published.startswith(f"release create v{self.new} --verify-tag --title v{self.new}\n"))
        self.assertIn("### a\n\nRun bundle upgrade.", published)
        self.assertIn("### b\n\nRename x.", published)

        self.assertEqual(self.release("bump").stdout.strip(), "")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "no migration")
        again = self.release()
        self.assertEqual(again.returncode, versions.NOTHING_EXIT, again.stderr)
        self.assertIn("nothing to release", again.stderr)
        self.assertEqual(out("git", "-C", self.repo, "tag", "--points-at", "HEAD").stdout, "")

    def test_failed_install_tags_nothing_and_says_how_to_undo(self):
        write(self.repo / "echo.py", "import sys\nsys.exit('install broke')\n")
        git(self.repo, "commit", "-q", "-am", "broken echo.py")
        git(self.repo, "push", "-q", "origin", self.branch)
        base = gitinfo.head_sha(self.repo)
        r = self.release()
        self.assertEqual(r.returncode, 1)
        self.assertIn("install broke", r.stderr)
        self.assertIn(f"`git reset --hard {base} && git clean -fd -- migrations/{self.new}/`", r.stderr)
        self.assertEqual(out("git", "-C", self.repo, "tag", "--list", f"v{self.new}").stdout, "")
        self.assertEqual(self.on_origin(f"v{self.new}"), "")
        for cmd in undo_commands(r.stderr):
            out(*cmd, cwd=self.repo)
        self.assertEqual(out("git", "-C", self.repo, "status", "--porcelain").stdout, "")
        self.assertFalse((self.repo / "migrations" / self.new).exists())
        self.assertEqual(versions.read_version(self.repo / "VERSION"), self.old)
        self.assertEqual(sorted(p.name for p in (self.repo / "migrations/unreleased").iterdir()), ["a.md", "b.md"])

        # the undone tree is retryable: fix the cause, release again
        git(self.repo, "checkout", "HEAD~1", "--", "echo.py")
        git(self.repo, "commit", "-q", "-m", "echo.py fixed")
        git(self.repo, "push", "-q", "origin", self.branch)
        r = self.release()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.on_origin(f"v{self.new}"), gitinfo.head_sha(self.repo))

    def test_failed_push_says_how_to_push_and_publish(self):
        git(self.repo, "remote", "set-url", "--push", "origin", "../missing.git")
        r = self.release()
        head = gitinfo.head_sha(self.repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"v{self.new} is tagged at {head[:12]} but the push failed", r.stderr)
        self.assertFalse(self.log.exists())
        git(self.repo, "config", "--unset", "remote.origin.pushurl")
        git(self.repo, "push", "-q", "origin", self.branch, f"refs/tags/v{self.new}")
        r = out(sys.executable, "_echo/echo.py", "trigger", "run", "echo:version-published", "--", self.new, head,
                cwd=self.repo, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.on_origin(f"v{self.new}"), head)
        self.assertIn(f"release create v{self.new}", self.log.read_text(encoding="utf-8"))

    def test_failed_github_release_says_how_to_rerun(self):
        r = self.release(FAKE_GH_FAIL="1")
        head = gitinfo.head_sha(self.repo)
        self.assertEqual(r.returncode, 1)
        self.assertIn("gh is down", r.stderr)
        self.assertIn(f"v{self.new} is made at {head[:12]} and pushed", r.stderr)
        self.assertIn(f"trigger run echo:version-published -- {self.new} {head}", r.stderr)
        self.assertEqual(self.on_origin(f"v{self.new}"), head)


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
