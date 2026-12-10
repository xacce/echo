"""The core's project versions: schemes, `echo.py new-version`, and echo's own subscriber `_echo/scripts/release.py`."""
import json
import os
import re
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
    f.write(" ".join([os.environ["ECHO_TRIGGER"], *sys.argv[1:]]) + "\\n")
sys.exit(1 if os.environ.get("FAIL_ON") == os.environ["ECHO_TRIGGER"] else 0)
"""

# a subscriber that does what a changelog step would: commits on top and moves the tag onto its commit
MOVING_SUBSCRIBER = """import os, subprocess, sys
root = os.environ["ECHO_ROOT"]
with open(os.path.join(root, "fired.txt"), "a", encoding="utf-8") as f:
    f.write(" ".join([os.environ["ECHO_TRIGGER"], *sys.argv[1:]]) + "\\n")
if os.environ["ECHO_TRIGGER"] == "echo:new-version":
    v = sys.argv[1]
    with open(os.path.join(root, "CHANGELOG"), "a", encoding="utf-8") as f:
        f.write(v + "\\n")
    for args in (["add", "CHANGELOG"], ["commit", "-q", "-m", "release v" + v], ["tag", "-f", "v" + v, "HEAD"]):
        subprocess.run(["git", "-C", root, *args], check=True, capture_output=True)
"""

# gh: logs every call; keeps the releases it made next to the log; FAKE_GH_FAIL_ONCE fails one create
FAKE_GH = """import json, os, sys
args = sys.argv[1:]
stdin = sys.stdin.read() if args[:2] == ["release", "create"] else ""
log = os.environ["FAKE_GH_LOG"]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"args": args, "stdin": stdin}) + "\\n")
made = log + ".made"
have = open(made, encoding="utf-8").read().split() if os.path.exists(made) else []
if args[:2] == ["release", "view"]:
    sys.exit(0 if args[2] in have else 1)
once = os.environ.get("FAKE_GH_FAIL_ONCE")
if once and not os.path.exists(once):
    open(once, "w").close()
    print("HTTP 401: Bad credentials", file=sys.stderr)
    sys.exit(1)
with open(made, "a", encoding="utf-8") as f:
    f.write(args[2] + "\\n")
"""

# an agent session sets these; a test must not run against the session's repo or gh
AMBIENT = ("ECHO_ROOT", "ECHO_TRIGGER", "ECHO_GH", "ECHO_PR_PUSH", "FAKE_GH_LOG", "FAKE_GH_FAIL_ONCE", "FAIL_ON")


def env(**extra: str) -> dict:
    return {**{k: v for k, v in os.environ.items() if k not in AMBIENT}, **extra}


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
    git(root, "push", "-q", "--tags", "origin", "HEAD")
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
        proj.save_config({"versioning": {"scheme": "semver", "bump": "scripts\\bump.py"}})
        with self.assertRaisesRegex(EchoError, "write paths with /"):
            versions.versioning(proj)


class NewVersionTests(unittest.TestCase):
    """`echo.py new-version` in a project with a subscriber bound to echo:new-version and echo:version-published."""

    def setUp(self):
        self.root = make_git_dir(self)
        git(self.root, "branch", "-M", "main")
        proj = Project(self.root)
        proj.save_config({"versioning": {"scheme": "semver", "bump": "scripts/bump.py"}})
        write(self.root / "_echo/scripts/bump.py", "print('minor')\n")
        write(self.root / "_echo/scripts/sub.py", SUBSCRIBER)
        write(self.root / "_echo/triggers.txt",
              "echo:new-version scripts/sub.py\necho:version-published scripts/sub.py\n")
        write(self.root / ".gitignore", "fired.txt\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "setup")
        git(self.root, "tag", "v1.2.3")

    def echo(self, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SOURCE / "echo.py"), "--root", str(self.root), *args],
                              capture_output=True, text=True, env=env(**extra))

    def cli(self, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return self.echo("new-version", *args, **extra)

    def fired(self) -> str:
        p = self.root / "fired.txt"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def work(self) -> str:
        git(self.root, "commit", "-q", "--allow-empty", "-m", "work")
        return out(self.root, "rev-parse", "HEAD")

    def test_off_staging_only_prints_and_make_refuses(self):
        git(self.root, "checkout", "-q", "-b", "dev")
        r = self.cli("--bump", "patch")
        self.assertEqual((r.returncode, r.stdout), (0, "1.2.4\n"), r.stderr)
        self.assertIn("only printed: versions are made on the staging branch main", r.stderr)
        with self.assertRaisesRegex(EchoError, "only on the staging branch 'main'"):
            versions.make(Project(self.root), "1.2.4")
        self.assertIn("only on the staging branch", self.cli("--resume", "1.2.3").stderr)
        git(self.root, "checkout", "-q", "main")
        self.assertEqual(self.cli("--dry-run").stdout, "1.3.0\n")
        self.assertEqual(out(self.root, "tag", "-l"), "v1.2.3")
        self.assertEqual(self.fired(), "")

    def test_on_staging_tags_fires_pushes_and_publishes(self):
        bare = with_origin(self, self.root)
        head = self.work()
        r = self.cli()
        self.assertEqual((r.returncode, r.stdout), (0, "1.3.0\n"), r.stderr)
        self.assertIn(f"v1.3.0 at {head[:12]}, pushed with main", r.stderr)
        self.assertEqual(self.fired(), f"echo:new-version 1.3.0 {head}\necho:version-published 1.3.0 {head}\n")
        self.assertEqual(out(bare, "rev-parse", "v1.3.0^{commit}"), head)
        self.assertEqual(out(bare, "rev-parse", "main"), head)
        r = self.cli()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("HEAD is already v1.3.0: nothing new to version", r.stderr)
        self.assertNotIn("--resume", r.stderr)

    def test_the_success_line_names_the_commit_a_subscriber_moved_the_tag_to(self):
        bare = with_origin(self, self.root)
        self.work()
        write(self.root / "_echo/scripts/sub.py", MOVING_SUBSCRIBER)
        git(self.root, "commit", "-qam", "a subscriber that commits")
        r = self.cli()
        self.assertEqual(r.returncode, 0, r.stderr)
        moved = out(self.root, "rev-parse", "v1.3.0^{commit}")
        self.assertEqual(out(self.root, "log", "-1", "--format=%s"), "release v1.3.0")
        self.assertEqual(out(self.root, "rev-parse", "HEAD"), moved)
        self.assertIn(f"v1.3.0 at {moved[:12]}, pushed with main", r.stderr)
        self.assertEqual(out(bare, "rev-parse", "v1.3.0^{commit}"), moved)

    def test_resume_takes_only_the_pending_version(self):
        bare = with_origin(self, self.root)
        released = self.work()
        self.assertEqual(self.cli().returncode, 0)
        self.work()
        for v, why in (("1.3.0", "v1.3.0 is on origin already: nothing to resume"),
                       ("1.2.3", "v1.2.3 is on origin already"), ("9.9.9", "no tag v9.9.9 here")):
            r = self.cli("--resume", v)
            self.assertEqual((r.returncode, r.stdout), (1, ""), v)
            self.assertIn(why, r.stderr)
        self.assertEqual(out(self.root, "rev-parse", "v1.3.0^{commit}"), released)
        self.assertEqual(out(bare, "rev-parse", "v1.3.0^{commit}"), released)
        self.assertEqual(self.fired().count("echo:new-version"), 1)

    def test_a_tag_that_differs_from_origin_stops_new_version(self):
        with_origin(self, self.root)
        head = self.work()
        git(self.root, "tag", "-f", "v1.2.3", head)
        r = self.cli()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn(f"v1.2.3 is at {head[:12]} here but at", r.stderr)
        self.assertEqual(self.fired(), "")

    def test_a_rejected_push_leaves_the_version_pending_and_resume_pushes_it(self):
        bare = with_origin(self, self.root)
        hook = bare / "hooks/pre-receive"
        hook.write_text('#!/bin/sh\n[ -f "$GIT_DIR/rejected" ] && exit 0\ntouch "$GIT_DIR/rejected"\n'
                        'echo "origin says no"\nexit 1\n', encoding="utf-8", newline="\n")
        hook.chmod(0o755)
        head = self.work()
        r = self.cli()
        self.assertEqual((r.returncode, r.stdout), (1, "1.3.0\n"))
        self.assertIn("origin says no", r.stderr)
        self.assertIn("v1.3.0 was made here and is not on origin", r.stderr)
        self.assertEqual(out(bare, "tag", "-l"), "v1.2.3")
        self.assertNotIn("version-published", self.fired())
        r = self.cli()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("new-version --resume 1.3.0", r.stderr)
        r = self.cli("--resume", "1.3.0")
        self.assertEqual((r.returncode, r.stdout), (0, "1.3.0\n"), r.stderr)
        self.assertEqual(out(bare, "rev-parse", "v1.3.0^{commit}"), head)
        self.assertEqual(self.fired().splitlines()[-1], f"echo:version-published 1.3.0 {head}")

    def test_without_origin_the_version_is_made_and_published_here(self):
        head = self.work()
        r = self.cli(FAIL_ON="echo:new-version")
        self.assertEqual((r.returncode, r.stdout), (1, "1.3.0\n"))
        self.assertIn("--resume 1.3.0", r.stderr)
        r = self.cli("--resume", "1.2.3")
        self.assertIn("v1.2.3 is not the newest version here (v1.3.0)", r.stderr)
        r = self.cli("--resume", "1.3.0")
        self.assertEqual((r.returncode, r.stdout), (0, "1.3.0\n"), r.stderr)
        self.assertIn("no origin: not pushed", r.stderr)
        self.assertEqual(self.fired().splitlines()[-2:], [f"echo:new-version 1.3.0 {head}",
                                                          f"echo:version-published 1.3.0 {head}"])

    def test_dry_run_on_staging_reads_no_network_and_names_a_pending_version(self):
        git(self.root, "remote", "add", "origin", str(self.root.parent / f"{self.root.name}-gone.git"))
        r = self.cli("--dry-run")
        self.assertEqual((r.returncode, r.stdout), (0, "1.3.0\n"), r.stderr)
        self.assertIn("origin not read", r.stderr)

    def test_a_failed_subscriber_leaves_the_version_pending_until_resumed(self):
        bare = with_origin(self, self.root)
        head = self.work()
        r = self.cli("--bump", "major", FAIL_ON="echo:new-version")
        self.assertEqual((r.returncode, r.stdout), (1, "2.0.0\n"))
        self.assertIn(f"v2.0.0 is at {head[:12]}; v2.0.0 was made here and is not on origin", r.stderr)
        self.assertIn("new-version --resume 2.0.0", r.stderr)
        self.assertEqual(out(self.root, "tag", "-l", "v2*"), "v2.0.0")
        self.assertEqual(out(bare, "tag", "-l", "v2*"), "")
        self.assertNotIn("version-published", self.fired())
        r = self.cli("--dry-run", "--bump", "patch")
        self.assertEqual((r.returncode, r.stdout), (0, "2.0.1\n"), r.stderr)
        self.assertIn("v2.0.0 was made here and is not on origin", r.stderr)
        r = self.cli()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("v2.0.0 was made here and is not on origin", r.stderr)
        r = self.cli("--resume", "2.0.0")
        self.assertEqual((r.returncode, r.stdout), (0, "2.0.0\n"), r.stderr)
        self.assertEqual(out(bare, "rev-parse", "v2.0.0^{commit}"), head)
        self.assertEqual(self.fired().splitlines()[-2:], [f"echo:new-version 2.0.0 {head}",
                                                          f"echo:version-published 2.0.0 {head}"])

    def test_a_failed_publish_says_the_version_is_out_and_reruns_only_the_publish(self):
        bare = with_origin(self, self.root)
        head = self.work()
        r = self.cli(FAIL_ON="echo:version-published")
        self.assertEqual((r.returncode, r.stdout), (1, "1.3.0\n"))
        self.assertIn("released and pushed v1.3.0; echo:version-published failed", r.stderr)
        self.assertNotIn("not pushed", r.stderr)
        self.assertEqual(out(bare, "rev-parse", "v1.3.0^{commit}"), head)
        rerun = re.search(r"trigger run echo:version-published -- (\S+) (\S+)`", r.stderr).groups()
        self.assertEqual(rerun, ("1.3.0", head))
        r = self.echo("trigger", "run", "echo:version-published", "--", *rerun)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.fired().count("echo:new-version"), 1)

    def test_a_scheme_switch_does_not_version_a_tagged_commit_again(self):
        Project(self.root).save_config({"versioning": "counter"})
        git(self.root, "commit", "-q", "-am", "counter")
        git(self.root, "tag", "v1.2.4")
        self.assertEqual(self.cli("--dry-run").stdout, "1\n")
        r = self.cli()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("HEAD is already v1.2.4", r.stderr)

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
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("main is behind origin/main: pull first", r.stderr)

    def test_a_bad_bump_script(self):
        write(self.root / "_echo/scripts/bump.py", "print('huge')\n")
        self.assertIn("printed 'huge', not patch|minor|major", self.cli("--dry-run").stderr)
        write(self.root / "_echo/scripts/bump.py", "import sys; sys.exit('nothing to release')\n")
        self.assertIn("nothing to release", self.cli("--dry-run").stderr)


class EchoReleaseTests(unittest.TestCase):
    """echo's own versions: a copy of the echo source with `_echo/scripts/release.py` as the bump and the subscriber.
    Its VERSION (1.2.0) lags its tags (v1.2.3), as a dev branch's does: the tags give the number."""

    def setUp(self):
        self.root = make_git_dir(self)
        git(self.root, "branch", "-M", "main")
        shutil.copy2(SOURCE / "echo.py", self.root / "echo.py")
        shutil.copytree(SOURCE / "echo_lib", self.root / "echo_lib", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "bundles").mkdir()  # a release needs no bundles; copying them all is the slow part
        write(self.root / "VERSION", "1.2.0\n")
        write(self.root / "migrations/1.2.0/old.md", "bump: patch\nOld step.\n")
        subprocess.run([sys.executable, "echo.py", "install", "."], cwd=self.root, check=True, capture_output=True,
                       env=env())
        (self.root / "_echo/scripts").mkdir(exist_ok=True)  # an install without bundles has no scripts
        for s in ("release.py", "gh_account.py"):
            shutil.copy2(SOURCE / "_echo/scripts" / s, self.root / "_echo/scripts" / s)
        Project(self.root).save_config({"versioning": {"scheme": "semver", "bump": "scripts/release.py bump"}})
        write(self.root / "_echo/triggers.txt", "echo:new-version scripts/release.py new-version\n"
                                                "echo:version-published scripts/release.py publish\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "setup")
        git(self.root, "tag", "v1.2.3")
        # the work merged since v1.2.3
        write(self.root / "migrations/unreleased/task-1.md", "bump: patch\nRun `bundle upgrade`.\n")
        write(self.root / "migrations/unreleased/task-2.md", "bump: minor\nRename x.\n")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "work")
        self.bare = with_origin(self, self.root)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.gh_dir = Path(tmp.name)
        self.log = self.gh_dir / "gh.log"
        self.fake = self.gh_dir / "gh.py"
        self.fake.write_text(FAKE_GH, encoding="utf-8")

    def gh_env(self, **extra: str) -> dict:
        return env(ECHO_GH=str(self.fake), FAKE_GH_LOG=str(self.log), **extra)

    def run_release(self, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "_echo/echo.py", "run", "release", *args], cwd=self.root,
                              capture_output=True, text=True, env=self.gh_env(**extra))

    def gh_calls(self, what: str) -> list[dict]:
        calls = [json.loads(l) for l in self.log.read_text(encoding="utf-8").splitlines()]
        return [c for c in calls if c["args"][:2] == ["release", what]]

    def releases(self) -> list[str]:
        made = Path(f"{self.log}.made")
        return made.read_text(encoding="utf-8").split() if made.exists() else []

    def test_bump_from_migrations_and_the_version_from_the_tags(self):
        r = subprocess.run([sys.executable, "_echo/scripts/release.py", "bump"], cwd=self.root, capture_output=True,
                           text=True, env=env())
        self.assertEqual(r.stdout, "minor\n", r.stderr)
        with self.assertRaisesRegex(EchoError, "the highest tag v1.2.3 with the bump minor gives 1.3.0, not 1.4.0"):
            versions.release(self.root, "1.4.0")
        self.assertTrue((self.root / "migrations/unreleased/task-1.md").exists())
        write(self.root / "migrations/unreleased/task-3.md", "bump: major\nDrop y.\n")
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
        self.assertEqual((self.root / "VERSION").read_text(), "1.2.0\n")
        self.assertFalse(self.log.exists())

    def test_run_release_refuses_off_staging(self):
        git(self.root, "checkout", "-q", "-b", "dev")
        r = self.run_release()
        self.assertEqual(r.returncode, 1)
        self.assertIn("versions are made only on the staging branch 'main'", r.stderr)
        git(self.root, "checkout", "-q", "--detach")
        self.assertIn("not on a detached HEAD", self.run_release().stderr)
        self.assertEqual(out(self.root, "tag", "-l"), "v1.2.3")

    def test_release_moves_commits_tags_pushes_and_publishes(self):
        r = self.run_release()
        self.assertEqual((r.returncode, r.stdout), (0, "1.3.0\n"), r.stderr)
        self.assertEqual((self.root / "VERSION").read_text(), "1.3.0\n")
        self.assertEqual(sorted(p.name for p in (self.root / "migrations/1.3.0").iterdir()), ["task-1.md", "task-2.md"])
        self.assertTrue((self.root / "_echo/migrations/1.3.0/task-2.md").exists())
        self.assertEqual(out(self.root, "log", "-1", "--format=%s"), "release v1.3.0")
        head = out(self.root, "rev-parse", "HEAD")
        self.assertEqual(out(self.root, "rev-parse", "v1.3.0^{commit}"), head)
        self.assertEqual(out(self.bare, "rev-parse", "v1.3.0^{commit}"), head)
        self.assertEqual(out(self.bare, "rev-parse", "main"), head)
        create = self.gh_calls("create")
        self.assertEqual(len(create), 1)
        self.assertEqual(create[0]["args"][2:5], ["v1.3.0", "--verify-tag", "--title"])
        body = create[0]["stdin"]
        self.assertEqual(body, "## New\n\nRename x.\n\n## Fixes\n\nRun `bundle upgrade`.\n")
        self.assertNotIn("task", body)
        r = self.run_release()
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertIn("HEAD is already v1.3.0", r.stderr)
        # the subscriber run again on a released version, after a later commit: the tag stays where it was released
        git(self.root, "commit", "-q", "--allow-empty", "-m", "later")
        r = subprocess.run([sys.executable, "_echo/echo.py", "trigger", "run", "echo:new-version", "--", "1.3.0", head],
                           cwd=self.root, capture_output=True, text=True, env=self.gh_env())
        self.assertEqual(r.returncode, 1)
        self.assertIn("v1.3.0 is on origin already: it is released, not moved onto HEAD", r.stdout)
        self.assertEqual(out(self.root, "rev-parse", "v1.3.0^{commit}"), head)
        self.assertEqual(out(self.root, "log", "-1", "--format=%s"), "later")

    def test_a_failed_github_release_is_reported_apart_and_its_rerun_publishes_once(self):
        r = self.run_release(FAKE_GH_FAIL_ONCE=str(self.gh_dir / "failed-once"))
        self.assertEqual((r.returncode, r.stdout), (1, "1.3.0\n"))
        self.assertIn("released and pushed v1.3.0; echo:version-published failed", r.stderr)
        self.assertIn("HTTP 401: Bad credentials", r.stderr)
        head = out(self.root, "rev-parse", "HEAD")
        self.assertEqual(out(self.bare, "rev-parse", "v1.3.0^{commit}"), head)
        self.assertEqual(self.releases(), [])
        rerun = re.search(r"`python _echo/echo\.py (trigger run echo:version-published -- \S+ \S+)`", r.stderr).group(1)
        for _ in range(2):
            r = subprocess.run([sys.executable, "_echo/echo.py", *rerun.split()], cwd=self.root, capture_output=True,
                               text=True, env=self.gh_env())
            self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.releases(), ["v1.3.0"])
        self.assertEqual(len(self.gh_calls("create")), 2)
        self.assertEqual(out(self.root, "log", "--format=%s").splitlines().count("release v1.3.0"), 1)
        self.assertEqual(out(self.root, "rev-parse", "HEAD"), head)


if __name__ == "__main__":
    unittest.main()
