import contextlib
import io
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import echo
from echo_lib import triggers
from echo_lib.errors import EchoError
from echo_lib.install import install
from echo_lib.project import Project
from echo_lib.triggers import Binding
from tests.helpers import git, make_git_dir, make_repo

SOURCE = Path(__file__).resolve().parent.parent

ECHO_ARGS = "import sys; print('args', sys.argv[1:], 'stdin', sys.stdin.read().strip()); sys.exit({rc})"


def write_check(root: Path, name: str, body: str) -> str:
    p = root / "_echo" / "checks" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body + "\n", encoding="utf-8")
    return f"checks/{name}"


class TriggerTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.proj = Project(self.root)

    def test_add_list_remove(self):
        s = write_check(self.root, "a.py", "pass")
        self.assertTrue(triggers.add(self.proj, Binding("git:pre-commit", s, ("800", "two words"))))
        self.assertFalse(triggers.add(self.proj, Binding("git:pre-commit", s, ("800", "two words"))))
        self.assertEqual((self.root / "_echo/triggers.txt").read_text(encoding="utf-8"),
                         "git:pre-commit checks/a.py 800 'two words'\n")
        self.assertEqual(triggers.load(self.proj), [Binding("git:pre-commit", s, ("800", "two words"))])
        self.assertTrue(triggers.remove(self.proj, Binding("git:pre-commit", s, ("800", "two words"))))
        self.assertEqual(triggers.load(self.proj), [])

    def test_bad_bindings(self):
        s = write_check(self.root, "a.py", "pass")
        for trigger, script in (("pre-commit", s), ("git:pre-coffee", s), ("svn:pre-commit", s),
                                ("git:pre-commit", "../outside.py"), ("git:pre-commit", "checks/a.txt")):
            with self.assertRaises(EchoError, msg=(trigger, script)):
                triggers.add(self.proj, Binding(trigger, script))

    def test_a_newer_echos_trigger_is_kept_and_never_fired(self):
        s = write_check(self.root, "a.py", ECHO_ARGS.format(rc=1))
        (self.root / "_echo/triggers.txt").write_text(f"echo:from-a-newer-echo {s}\n", encoding="utf-8")
        self.assertEqual(triggers.load(self.proj), [Binding("echo:from-a-newer-echo", s)])
        self.assertEqual(triggers.run(self.proj, "echo:slot-reserved", []), [])
        b = write_check(self.root, "b.py", "pass")
        triggers.add(self.proj, Binding("git:pre-commit", b))
        self.assertIn(f"echo:from-a-newer-echo {s}", (self.root / "_echo/triggers.txt").read_text(encoding="utf-8"))
        (self.root / "_echo/triggers.txt").write_text(f"svn:pre-commit {s}\n", encoding="utf-8")
        with self.assertRaises(EchoError):
            triggers.load(self.proj)

    def test_run_collects_every_failure(self):
        ok = write_check(self.root, "ok.py", ECHO_ARGS.format(rc=0))
        bad = write_check(self.root, "bad.py", ECHO_ARGS.format(rc=1))
        silent = write_check(self.root, "silent.py", "import sys; sys.exit(3)")
        for s in (ok, bad, silent):
            triggers.add(self.proj, Binding("git:commit-msg", s, ("x",)))
        triggers.add(self.proj, Binding("git:pre-commit", bad))
        errs = triggers.run(self.proj, "git:commit-msg", ["MSGFILE"], b"input")
        self.assertEqual(errs, ["checks/bad.py: args ['x', 'MSGFILE'] stdin input", "checks/silent.py: exit code 3"])
        self.assertEqual(triggers.run(self.proj, "git:post-commit", []), [])


class HookTests(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        install(SOURCE, self.root)
        self.proj = Project(self.root)
        git(self.root, "add", "-A")
        # setup runs no hook (each would start python); the state is seen in-process, as the stub would see it
        self.no_hooks = f"core.hooksPath={(self.root / '.git' / 'no-hooks').as_posix()}"
        git(self.root, "-c", self.no_hooks, "commit", "-q", "-m", "echo")
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])

    def commit(self, name: str) -> subprocess.CompletedProcess:
        (self.root / name).write_text("x\n", encoding="utf-8")
        git(self.root, "add", name)
        return subprocess.run(["git", "-C", str(self.root), "commit", "-q", "-m", name], capture_output=True, text=True)

    def test_hook_blocks_commit_and_keeps_own_hook(self):
        hooks = triggers.hooks_dir(self.proj)
        hooks.mkdir(parents=True, exist_ok=True)
        (hooks / "pre-commit").write_text("#!/bin/sh\necho own >> \"$(git rev-parse --show-toplevel)/own.log\"\n",
                                          encoding="utf-8", newline="\n")
        (hooks / "pre-commit").chmod(0o755)
        gate = write_check(self.root, "gate.py",
                           "import pathlib, sys\nif pathlib.Path('block').exists():\n    print('blocked by gate'); sys.exit(1)")
        triggers.add(self.proj, Binding("git:pre-commit", gate))
        self.assertEqual(triggers.missing_hooks(self.proj), ["pre-commit"])  # echo's own came with the install
        self.assertEqual(triggers.install_hooks(self.proj),
                         ["post-checkout", "post-commit", "post-merge", "pre-commit"])
        self.assertEqual(triggers.missing_hooks(self.proj), [])
        self.assertTrue((hooks / "pre-commit.local").exists())

        self.assertEqual(self.commit("a.txt").returncode, 0)
        (self.root / "block").write_text("", encoding="utf-8")
        r = self.commit("b.txt")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("blocked by gate", r.stdout + r.stderr)
        self.assertEqual((self.root / "own.log").read_text(encoding="utf-8"), "own\nown\n")
        triggers.install_hooks(self.proj)  # idempotent: stub stays, .local untouched
        self.assertTrue((hooks / "pre-commit.local").exists())

    def run_git(self, *args: str) -> subprocess.CompletedProcess:
        """A git command with the hooks (the stubs speak on stderr). It never fails."""
        r = subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def branch_with(self, branch: str, *paths: str) -> None:
        """Branch `branch` from HEAD with one commit that writes `paths`; HEAD stays where it was. No hook runs
        (each would start python): HEAD comes back, so the state seen stays right."""
        here = self.run_git("branch", "--show-current").stdout.strip()
        self.run_git("-c", self.no_hooks, "checkout", "-q", "-b", branch)
        for path in paths:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(f"{branch}\n", encoding="utf-8")
        self.run_git("add", *paths)
        self.run_git("-c", self.no_hooks, "commit", "-q", "-m", branch)
        self.run_git("-c", self.no_hooks, "checkout", "-q", here)

    def bind_fired(self, root: Path = None):
        """Binds echo:bundles-changed (in `root`, this repo by default) to a script that counts its runs and fails
        while `.git/fail` exists; returns the count. The binding is not committed: it rides every checkout, merge and
        rebase."""
        root = root or self.root
        log = self.root / ".git" / "fired.log"
        s = write_check(root, "fired.py", "import pathlib, sys\nprint('fired', file=open(sys.argv[1], 'a'))\n"
                        "if pathlib.Path(sys.argv[1]).with_name('fail').exists(): sys.exit('boom')")
        triggers.add(Project(root), Binding("echo:bundles-changed", s, (log.as_posix(),)))
        return lambda: log.read_text(encoding="utf-8").count("fired") if log.exists() else 0

    def test_pull_or_checkout_of_other_bundles_fires_bundles_changed_once(self):
        self.branch_with("record", "_echo/bundles.json")
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        self.branch_with("plain", "a.txt")
        fired = self.bind_fired()
        hooks = triggers.hooks_dir(self.proj)
        own = (self.root / ".git" / "own.log").as_posix()
        (hooks / "post-merge").write_text(f"#!/bin/sh\necho own >> '{own}'\n", encoding="utf-8", newline="\n")
        (hooks / "post-merge").chmod(0o755)
        self.assertIn("post-merge", triggers.install_hooks(self.proj))
        self.assertTrue((hooks / "post-merge.local").exists())  # a foreign hook is kept and runs first

        self.run_git("checkout", "-q", "record")
        self.assertEqual(fired(), 1)
        self.run_git("checkout", "-q", "plain")  # back from the record's change
        self.assertEqual(fired(), 2)
        self.run_git("pull", "-q", "--no-rebase", "--no-edit", ".", "sources")  # ORIG_HEAD..HEAD
        self.assertEqual(fired(), 3)
        self.run_git("checkout", "-q", "-b", "after")  # a branch at HEAD: the same bundles
        self.branch_with("more", "b.txt")
        self.run_git("pull", "-q", "--no-rebase", ".", "more")  # nothing of the bundles in the range
        self.run_git("checkout", "-q", "record", "--", "_echo/bundles.json")  # a file checkout (flag 0)
        self.assertEqual(fired(), 3)
        self.assertEqual(Path(own).read_text(encoding="utf-8"), "own\nown\n")  # both pulls ran the foreign hook

    def test_rebase_pull_of_other_bundles_fires_once_each(self):
        main = self.run_git("branch", "--show-current").stdout.strip()
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        self.run_git("checkout", "-q", "sources")
        self.branch_with("more", "_echo/bundles/more/bundle.json")
        self.run_git("checkout", "-q", main)
        fired = self.bind_fired()
        self.run_git("pull", "-q", "--rebase", ".", "sources")  # a fast-forward: post-merge
        self.assertEqual(fired(), 1)
        self.assertEqual(self.commit("a.txt").returncode, 0)  # a local commit: the next rebase replays it
        self.run_git("pull", "-q", "--rebase", ".", "more")  # post-checkout onto `more`, flag 1
        self.assertEqual(fired(), 2)
        self.assertTrue((self.root / "a.txt").exists())

    def test_conflicted_pull_fires_on_the_commit_that_concludes_it(self):
        self.branch_with("upstream", "a.txt", "_echo/bundles.json")
        self.assertEqual(self.commit("a.txt").returncode, 0)  # the same file, other text: a conflict
        fired = self.bind_fired()
        r = subprocess.run(["git", "-C", str(self.root), "pull", "-q", "--no-rebase", ".", "upstream"],
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(fired(), 0)  # git runs no post-merge for a merge that stopped
        (self.root / "a.txt").write_text("both\n", encoding="utf-8")
        self.run_git("add", "a.txt")
        self.run_git("commit", "-q", "--no-verify", "--no-edit")
        self.assertEqual(fired(), 1)
        self.assertEqual(self.commit("b.txt").returncode, 0)  # a commit that is no merge
        self.assertEqual(fired(), 1)

    def test_squash_merge_fires_on_its_commit(self):
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        fired = self.bind_fired()
        self.run_git("merge", "-q", "--squash", "sources")
        self.assertEqual(fired(), 0)  # nothing committed yet: HEAD holds the old bundles
        self.run_git("commit", "-q", "--no-verify", "-m", "squash")
        self.assertEqual(fired(), 1)

    def test_what_no_hook_sees_fires_from_python_once(self):
        """`reset --hard` and a fresh clone run no hook: `fire_if_bundles_changed` (echo's commands) sees the state."""
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        self.run_git("reset", "-q", "--hard", "sources")  # before the binding: reset drops what is not committed
        fired = self.bind_fired()
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])
        self.assertEqual(fired(), 1)
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])
        self.run_git("checkout", "-q", "-b", "after")  # the stub reads what python wrote: the same state
        self.assertEqual(fired(), 1)
        seen = self.root / ".git" / triggers.SEEN
        seen.unlink()  # a worktree no hook ran in yet: once
        self.run_git("checkout", "-q", "-b", "fresh")
        self.assertEqual(fired(), 2)
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])  # python reads what the stub wrote
        seen.unlink()
        triggers.fire_if_bundles_changed(self.proj)
        triggers.fire_if_bundles_changed(self.proj)
        self.assertEqual(fired(), 3)

    def test_a_failed_run_is_not_seen_and_fires_again(self):
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        self.run_git("reset", "-q", "--hard", "sources")
        fired = self.bind_fired()
        fail = self.root / ".git" / "fail"
        fail.touch()
        self.assertEqual(len(triggers.fire_if_bundles_changed(self.proj)), 1)  # its failure, never raised
        self.assertEqual(len(triggers.fire_if_bundles_changed(self.proj)), 1)  # not seen: once more
        self.assertEqual(fired(), 2)
        err = self.run_git("checkout", "-q", "-b", "after").stderr  # run_git: the failure never fails git
        self.assertEqual(fired(), 3)
        self.assertIn("echo: echo:bundles-changed failed (ignored)", err)
        fail.unlink()
        self.run_git("checkout", "-q", "-b", "fixed")
        self.assertEqual(fired(), 4)
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])
        self.assertEqual(fired(), 4)

    def test_a_run_going_on_is_left_alone(self):
        """The lock next to the state: a second check (another command, a hook) starts nothing; a lock older than
        STALE_LOCK is a run that died and is taken over (by python, never by the stub)."""
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        self.run_git("reset", "-q", "--hard", "sources")
        fired = self.bind_fired()
        lock = self.root / ".git" / (triggers.SEEN + ".lock")
        lock.touch()
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])
        self.run_git("checkout", "-q", "-b", "after")
        self.assertEqual(fired(), 0)
        old = time.time() - triggers.STALE_LOCK - 1
        os.utime(lock, (old, old))
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])
        self.assertEqual(fired(), 1)
        self.assertFalse(lock.exists())

    def test_echo_commands_run_the_check(self):
        """Every echo command but `trigger` (the stubs' own call) runs the check first."""
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        self.run_git("reset", "-q", "--hard", "sources")
        fired = self.bind_fired()
        root = ["--root", str(self.root)]
        with contextlib.redirect_stdout(io.StringIO()):
            echo.run(echo._parser().parse_args([*root, "trigger", "list"]))
            self.assertEqual(fired(), 0)
            echo.run(echo._parser().parse_args([*root, "version"]))
            self.assertEqual(fired(), 1)
            echo.run(echo._parser().parse_args([*root, "version"]))
            self.assertEqual(fired(), 1)

    def test_a_bad_triggers_txt_fails_no_echo_command(self):
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        self.run_git("reset", "-q", "--hard", "sources")
        with open(self.root / "_echo/triggers.txt", "a", encoding="utf-8") as f:
            f.write("git:post-merge\n")  # one field: triggers.txt cannot be read
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(echo.run(echo._parser().parse_args(["--root", str(self.root), "version"])), 0)
        self.assertIn("echo: echo:bundles-changed failed: ", err.getvalue())
        self.assertTrue(triggers.bundles_changed(self.proj))  # not seen: it fires again once fixed

    def test_the_agents_hook_never_waits_for_the_scripts(self):
        """The hook (its caller kills it after a while) starts the check detached and returns: the script still
        waits for `.git/go` when it is back."""
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        self.run_git("reset", "-q", "--hard", "sources")
        log = self.root / ".git" / "fired.log"
        s = write_check(self.root, "slow.py", "import pathlib, sys, time\ngo = pathlib.Path(sys.argv[1]).with_name('go')\n"
                        "end = time.time() + 30\nwhile not go.exists() and time.time() < end:\n    time.sleep(0.05)\n"
                        "print('fired', file=open(sys.argv[1], 'a'))")
        triggers.add(self.proj, Binding("echo:bundles-changed", s, (log.as_posix(),)))
        with contextlib.redirect_stdout(io.StringIO()) as out, contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(echo._hook(self.root, ["hook", "session"]), 0)
        self.assertFalse(log.exists())
        self.assertEqual(out.getvalue() + err.getvalue(), "")
        (self.root / ".git" / "go").touch()
        lock, end = self.root / ".git" / (triggers.SEEN + ".lock"), time.time() + 30
        while (triggers.bundles_changed(self.proj) or lock.exists()) and time.time() < end:
            time.sleep(0.1)  # the detached check ends: its state is written, its lock gone
        self.assertFalse(triggers.bundles_changed(self.proj))
        self.assertFalse(lock.exists())
        self.assertEqual(log.read_text(encoding="utf-8"), "fired\n")

    def other_dir(self) -> Path:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name) / "repo"

    def test_fresh_clone_fires_once(self):
        """A clone has no hooks and no state seen: its first echo command's check fires, the next ones do not."""
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        clone = self.other_dir()
        self.run_git("clone", "-q", str(self.root), str(clone))
        fired = self.bind_fired(clone)
        self.assertEqual(fired(), 0)
        self.assertEqual(triggers.fire_if_bundles_changed(Project(clone)), [])
        self.assertEqual(triggers.fire_if_bundles_changed(Project(clone)), [])
        self.assertEqual(fired(), 1)
        triggers.install_hooks(Project(clone))
        subprocess.run(["git", "-C", str(clone), "checkout", "-q", "-b", "mine"], check=True, capture_output=True)
        self.assertEqual(fired(), 1)  # the stub reads the state the check wrote
        subprocess.run(["git", "-C", str(clone), "checkout", "-q", "sources"], check=True, capture_output=True)
        self.assertEqual(fired(), 2)

    def test_a_second_worktree_keeps_its_own_state(self):
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        fired = self.bind_fired()
        self.run_git("add", "_echo")
        self.run_git("commit", "-q", "--no-verify", "-m", "bind")  # the new worktree checks out the binding
        self.assertEqual(fired(), 0)
        wt = self.other_dir()
        self.run_git("worktree", "add", "-q", "-b", "wt", str(wt))
        self.assertEqual(fired(), 1)  # a worktree with no state seen yet: once
        r = subprocess.run(["git", "-C", str(wt), "merge", "-q", "--no-edit", "sources"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(fired(), 2)
        self.assertEqual(triggers.fire_if_bundles_changed(Project(wt)), [])
        self.assertEqual(triggers.fire_if_bundles_changed(self.proj), [])  # this worktree's state did not move
        self.assertEqual(fired(), 2)
        self.run_git("merge", "-q", "--no-edit", "sources")  # its own change of state, seen by its own stub
        self.assertEqual(fired(), 3)

    def test_no_bundle_change_starts_no_python(self):
        self.branch_with("plain", "a.txt")
        self.branch_with("sources", "_echo/bundles/new/bundle.json")
        started = (self.root / ".git" / "started").as_posix()
        (self.root / "_echo/echo.py").write_text(f"open({started!r}, 'a').write('x')\n", encoding="utf-8")
        self.run_git("checkout", "-q", "plain")
        self.run_git("checkout", "-q", "-")
        self.run_git("merge", "-q", "plain")
        self.assertEqual(self.commit("c.txt").returncode, 0)
        self.assertFalse(Path(started).exists())
        self.run_git("checkout", "-q", "sources")
        self.assertTrue(Path(started).exists())


if __name__ == "__main__":
    unittest.main()
