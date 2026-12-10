import subprocess
import unittest
from pathlib import Path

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
        git(self.root, "commit", "-q", "-m", "echo")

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
        self.assertEqual(triggers.missing_hooks(self.proj), ["pre-commit"])
        self.assertEqual(triggers.install_hooks(self.proj), ["pre-commit"])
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


if __name__ == "__main__":
    unittest.main()
