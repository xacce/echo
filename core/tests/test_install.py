"""echo-install: signed releases and published commits into the store, init / attach / use / remove, the hook
dispatcher. Releases are local folders (the URL base is a path); commits come from a local bare repo."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo import build, install, release, stores, trees, units
from echo.errors import EchoError
from echo.host import remove_tree
from echo.testkit import under_test

NOTES = {"name": "notes", "description": "notes.", "api": 1, "commands": {"add": "cli:add", "show": "cli:show"},
         "data": {"n": {"scope": "git", "format": 1}}}
CLI = '''def add(api, argv):
    s = api.store("n")
    s.append("notes.txt", argv[0])
    return 0


def show(api, argv):
    print(api.store("n").path.joinpath("notes.txt").read_text(encoding="utf-8").strip())
    return 0
'''
UPPER = "def up(store):\n    p = store / 'notes.txt'\n    p.write_text(p.read_text(encoding='utf-8').upper(), encoding='utf-8')\n"


def git(cwd: Path, *args: str, env: dict | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {r.stdout}{r.stderr}")
    return r.stdout.strip()


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="echo-install-"))
        self.addCleanup(remove_tree, self.tmp)
        self.home = self.tmp / "home"
        self.releases = self.tmp / "releases"
        key = self.tmp / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "echo", "-f", str(key)], check=True)
        self.key = key
        trust = self.home / "trust" / "allowed_signers"
        trust.parent.mkdir(parents=True)
        trust.write_text("echo-release " + key.with_suffix(".pub").read_text().strip() + "\n", encoding="utf-8")
        doc, builds = under_test()
        self.core = trees.installed("core", doc["core"], [builds])
        self.root = self.tmp / "project"
        self.root.mkdir()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.email", "t@echo")
        git(self.root, "config", "user.name", "t")
        self.yes = install.Installer(self.home, confirm=lambda lines: True, releases=str(self.releases))

    def notes(self, tag: str, fmt: int = 1, migrate: dict | None = None) -> Path:
        d = self.tmp / "src" / tag / "notes"
        files = {"src/cli.py": CLI, **{f"migrate/n/{k}.py": v for k, v in (migrate or {}).items()}}
        for rel, text in files.items():
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_text(text, encoding="utf-8", newline="\n")
        data = json.loads(json.dumps(NOTES))
        data["data"]["n"]["format"] = fmt
        (d / "unit.json").write_text(json.dumps(data), encoding="utf-8")
        return d

    def publish(self, version: str, notes: Path) -> None:
        """A signed release of the core under test and `notes`, as `echo release` lays it out."""
        out = self.tmp / "relbuild" / version
        u = units.read(notes)
        u.hash, _ = build.build(u, {"core": self.core, "notes": u}, set(), out)
        core_dir = build.artifact_dir(out, self.core, self.core.hash)
        if not core_dir.is_dir():
            shutil.copytree(self.core.path, core_dir)
        manifest = release.assets(version, "0" * 40, [self.core, u], out, self.releases / f"v{version}")
        release.sign(manifest, self.key)

    def run_client(self, *argv: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}
        env.update(ECHO_HOME=str(self.home), PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, str(self.root / "_echo/client/echo.py"), *argv], cwd=self.root,
                              capture_output=True, text=True, encoding="utf-8", env=env)

    def pin(self) -> dict:
        return trees.read_pin(self.root)

    def test_init_from_a_signed_release_gives_a_working_project(self):
        self.publish("1.0.0", self.notes("a"))
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"])
        self.assertEqual(self.run_client("notes", "add", "hi").returncode, 0)
        r = self.run_client("notes", "show")
        self.assertEqual(r.stdout.strip(), "hi", r.stderr)
        self.assertEqual(json.loads((self.root / "_echo/local/unit.json").read_text())["requires"], {"notes": ">=1"})
        self.assertEqual(self.pin()["units"]["notes"]["from"], "release:1.0.0")
        art = build.artifact_dir(self.home / "store", self.core, self.core.hash)
        self.assertFalse(os.access(art / "unit.json", os.W_OK))
        self.assertEqual(build.verify(art), self.core.hash)

    def test_a_tampered_manifest_is_refused(self):
        self.publish("1.0.0", self.notes("a"))
        m = self.releases / "v1.0.0" / "manifest.json"
        m.write_text(m.read_text().replace("0" * 40, "1" * 40), encoding="utf-8")
        with self.assertRaisesRegex(EchoError, "signature does not verify"):
            self.yes.get_release("1.0.0")
        self.assertFalse((self.home / "store" / "core").exists())

    def test_without_yes_nothing_is_written(self):
        self.publish("1.0.0", self.notes("a"))
        no = install.Installer(self.home, confirm=lambda lines: False, releases=str(self.releases))
        with self.assertRaisesRegex(EchoError, "nothing was done"):
            no.init(self.root, {"release": "1.0.0"}, ["notes"])
        self.assertFalse((self.root / "_echo").exists())

    def test_no_terminal_no_change(self):
        stdin = sys.stdin
        sys.stdin = open(os.devnull)
        self.addCleanup(lambda: (sys.stdin.close(), setattr(sys, "stdin", stdin)))
        with self.assertRaisesRegex(EchoError, "person at a terminal"):
            install.terminal_confirm(["x"])

    def test_use_migrates_the_data_and_moves_the_pin(self):
        self.publish("1.0.0", self.notes("a"))
        self.publish("2.0.0", self.notes("b", fmt=2, migrate={1: UPPER}))
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"])
        self.run_client("notes", "add", "hi")
        self.yes.use(self.root, {"release": "2.0.0"})
        self.assertEqual(self.pin()["units"]["notes"]["from"], "release:2.0.0")
        self.assertEqual(stores.stamp(self.root / "_echo/data/notes/n"), 2)
        r = self.run_client("notes", "show")
        self.assertEqual(r.stdout.strip(), "HI", r.stderr)

    def test_a_failing_migration_leaves_pin_and_data_as_they_were(self):
        self.publish("1.0.0", self.notes("a"))
        self.publish("3.0.0", self.notes("c", fmt=2, migrate={1: "def up(store):\n    raise RuntimeError('boom')\n"}))
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"])
        self.run_client("notes", "add", "hi")
        before = self.pin()
        with self.assertRaisesRegex(RuntimeError, "boom"):
            self.yes.use(self.root, {"release": "3.0.0"})
        self.assertEqual(self.pin(), before)
        self.assertEqual(self.run_client("notes", "show").stdout.strip(), "hi")

    def test_a_migration_missing_from_the_new_unit_is_refused_before_anything(self):
        self.publish("1.0.0", self.notes("a"))
        self.publish("2.0.0", self.notes("b", fmt=2))
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"])
        self.run_client("notes", "add", "hi")
        with self.assertRaisesRegex(EchoError, "no migration from format 1"):
            self.yes.use(self.root, {"release": "2.0.0"})

    def test_a_foreign_hook_keeps_running_as_local_and_echo_runs_after_it(self):
        self.publish("1.0.0", self.notes("a"))
        hooks = self.root / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "pre-commit").write_text("#!/bin/sh\necho mine > \"$(git rev-parse --show-toplevel)/mine.txt\"\n",
                                          encoding="utf-8", newline="\n")
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"])
        self.assertIn("echo mine", (hooks / "pre-commit.local").read_text())
        self.assertIn(install.STUB_MARK, (hooks / "pre-commit").read_text())
        env = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}
        env["ECHO_HOME"] = str(self.home)
        git(self.root, "add", "-A", env=env)
        git(self.root, "commit", "-q", "-m", "x", env=env)
        self.assertTrue((self.root / "mine.txt").is_file())
        self.yes.remove(self.root, data=False)
        self.assertIn("echo mine", (hooks / "pre-commit").read_text())
        self.assertFalse((self.root / "_echo/client").exists())

    def test_init_from_a_published_commit_builds_it_into_the_store(self):
        repo = self.tmp / "echo-src"
        src = repo / "core" / "src"
        shutil.copytree(self.core.path / "py" / "echo", src)
        shutil.copyfile(self.core.path / "unit.json", repo / "core" / "unit.json")
        if (self.core.path / "migrate").is_dir():
            shutil.copytree(self.core.path / "migrate", repo / "core" / "migrate")
        shutil.copytree(self.notes("a"), repo / "bundles" / "notes")
        git(repo, "init", "-q", "-b", "main")
        git(repo, "-c", "user.email=t@echo", "-c", "user.name=t", "add", "-A")
        git(repo, "-c", "user.email=t@echo", "-c", "user.name=t", "commit", "-q", "-m", "src")
        sha = git(repo, "rev-parse", "HEAD")
        self.yes.init(self.root, {"commit": sha, "repo": str(repo)}, ["notes"])
        pin = self.pin()
        self.assertEqual(pin["core"]["hash"], self.core.hash)
        self.assertEqual(pin["units"]["notes"]["from"], f"git:{repo}@{sha}")
        self.assertEqual(self.run_client("notes", "add", "x").returncode, 0)

    def test_attach_on_a_new_machine_installs_what_the_pin_names(self):
        self.publish("1.0.0", self.notes("a"))
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"])
        remove_tree(self.home / "store")
        self.assertEqual(self.run_client("notes", "show").returncode, 3)
        self.yes.attach(self.root)
        self.assertEqual(self.run_client("notes", "add", "x").returncode, 0)

    def test_the_shim_runs_the_installer_of_its_core_and_refuses_without_a_terminal(self):
        self.publish("1.0.0", self.notes("a"))
        self.yes.get_release("1.0.0")
        install.write_shim(self.home, self.core.hash)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ECHO_", "PYTHONPATH"))}
        env["ECHO_RELEASES"] = str(self.releases)
        shim = [sys.executable, "-P", str(self.home / "bin" / "echo-install.py")]
        r = subprocess.run([*shim, "--help"], capture_output=True, text=True, env=env)
        self.assertIn("echo-install init", r.stdout, r.stderr)
        r = subprocess.run([*shim, "init", "--release", "1.0.0"], cwd=self.root, capture_output=True, text=True,
                           env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 1)
        self.assertIn("person at a terminal", r.stderr)
        self.assertFalse((self.root / "_echo").exists())


if __name__ == "__main__":
    unittest.main()
