"""echo-install: signed releases and published commits into the store, init / attach / use / remove, the hook
dispatcher. Releases are local folders (the URL base is a path); commits come from a local bare repo."""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from echo import build, echo1, host, install, release, stores, testkit, trees, units
from echo.errors import EchoError
from echo.host import remove_tree
from echo.testkit import environ, under_test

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
AGENTS = {"name": "agents", "description": "agents stand-in.", "api": 1,
          "contrib": {"core:sync": [{"id": "agent-files", "run": "session:sync"}]}}
SESSION = '''def sync(api, payload):
    hook = {"json": ["hooks", "SessionStart"], "value": [{"matcher": "startup", "hooks": []}]}
    return {"files": [{"path": ".claude/skills/s/SKILL.md", "text": "skill"}],
            "fragments": [{"path": f, "marker": "agents", "text": "line"} for f in ("CLAUDE.md", "AGENTS.md")]
            + [{"path": f, **hook} for f in (".claude/settings.local.json", ".codex/hooks.json")]}
'''
UPPER = "def up(store):\n    p = store / 'notes.txt'\n    p.write_text(p.read_text(encoding='utf-8').upper(), encoding='utf-8')\n"


def git(cwd: Path, *args: str, env: dict | None = None) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise AssertionError(f"git {' '.join(args)}: {r.stdout}{r.stderr}")
    return r.stdout.strip()


class InstallTests(testkit.TestCase):
    def setUp(self):
        self.tmp = self.temp_root()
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

    def publish(self, version: str, notes: Path, core: units.Unit | None = None, extra: tuple[Path, ...] = ()) -> None:
        """A signed release of `core` (default: the core under test) and `notes`, as `echo release` lays it out."""
        core = core or self.core
        out = self.tmp / "relbuild" / version
        u = units.read(notes)
        u.hash, _ = build.build(u, {"core": core, "notes": u}, set(), out)
        others = [units.read(d) for d in extra]
        for x in others:
            x.hash, _ = build.build(x, {"core": core, x.name: x}, set(), out)
        core_dir = build.artifact_dir(out, core, core.hash)
        if not core_dir.is_dir():
            shutil.copytree(core.path, core_dir)
        manifest = release.assets(version, "0" * 40, [core, u, *others], out, self.releases / f"v{version}")
        release.sign(manifest, self.key)
        tree = self.tmp / "release-tree"
        (tree / "core" / "src").mkdir(parents=True, exist_ok=True)
        for name in ("get_echo.py", "allowed_signers.txt"):
            shutil.copyfile(core.path / "py" / "echo" / name, tree / "core" / "src" / name)
        doc = json.loads(manifest.read_text(encoding="utf-8"))
        (self.releases / f"v{version}" / "get-echo.py").write_text(
            release.get_echo(tree, version, doc["core"], str(self.releases)), encoding="utf-8", newline="\n")

    def previous_core(self) -> units.Unit:
        """The previous release's core: its generated launchers always say `python`."""
        src = self.tmp / "previous-core"
        shutil.copytree(self.core.path / "py" / "echo", src / "src")
        shutil.copyfile(self.core.path / "unit.json", src / "unit.json")
        host_py = src / "src" / "host.py"
        host_py.write_text(host_py.read_text(encoding="utf-8").replace(
            'return "python" if sys.platform.startswith("win") else "python3"', 'return "python"'),
            encoding="utf-8", newline="\n")
        u = units.read(src)
        h, out = build.build(u, {"core": u}, set(), self.tmp / "previous-store")
        u.hash, u.path, u.origin = h, out, "release:1.0.0"
        return u

    def install_env(self) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ECHO_", "PYTHONPATH"))}
        env.update(ECHO_HOME=str(self.home), ECHO_RELEASES=str(self.releases), ECHO_OWNER="1")
        return env

    def run_get_echo(self, version: str, platform: str | None = None) -> subprocess.CompletedProcess:
        script = self.releases / f"v{version}" / "get-echo.py"
        if platform is None:
            argv = [sys.executable, "-P", str(script)]
        else:
            code = (f"import runpy, sys\nsys.platform = {platform!r}\n"
                    "m = runpy.run_path(sys.argv[1], run_name='get_echo')\n"
                    "sys.exit(m['main']([], confirm=lambda lines: True))\n")
            argv = [sys.executable, "-P", "-c", code, str(script)]
        return subprocess.run(argv, cwd=self.tmp, env=self.install_env(), capture_output=True, text=True,
                              encoding="utf-8")

    def run_echo_install(self, *args: str, platform: str | None = None) -> subprocess.CompletedProcess:
        script = self.home / "bin" / "echo-install.py"
        if platform is None:
            command = [sys.executable, "-P", str(script), *args]
        else:
            code = (f"import runpy, sys\nsys.platform = {platform!r}\n"
                    "script = sys.argv[1]\nsys.argv = [script, *sys.argv[2:]]\n"
                    "runpy.run_path(script, run_name='__main__')\n")
            command = [sys.executable, "-P", "-c", code, str(script), *args]
        return subprocess.run(command, cwd=self.root, env=self.install_env(), capture_output=True, text=True,
                              encoding="utf-8")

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
        self.assertEqual(stores.stamp(self.root / "_echo/data/notes/n"), 1)  # in the commit with the pin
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
        with environ({"ECHO_OWNER": ""}), self.assertRaisesRegex(EchoError, "only the owner"):
            install.owner_confirm(["x"])
        with environ({"ECHO_OWNER": "1"}), contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertTrue(install.owner_confirm(["x"]))  # an agent the owner told to
        self.assertIn("ECHO_OWNER=1: the owner said so", out.getvalue())

    def test_the_owners_word_never_reaches_a_child(self):
        p = testkit.Project(["core"])
        self.addCleanup(p.close)
        with environ({"ECHO_OWNER": "1"}):
            self.assertNotIn("ECHO_OWNER", p.api("core").env())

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

    def importing_notes(self, tag: str, fail: bool = False, scope: str = "git", fail_after: bool = False) -> Path:
        """notes with an importer: echo 1 kept them in `_echo/notes.txt` and a config key."""
        d = self.notes(tag)
        data = json.loads((d / "unit.json").read_text(encoding="utf-8"))
        data["data"]["n"]["scope"] = scope
        data["contrib"] = {"core:import": [{"id": "notes", "run": "imp:take"}]}
        data["settings"] = {"schema": {"type": "object", "properties": {"loud": {"type": "boolean", "default": False}}}}
        (d / "unit.json").write_text(json.dumps(data), encoding="utf-8")
        (d / "src" / "imp.py").write_text(
            "import json\nfrom pathlib import Path\n\n\ndef take(api, payload):\n"
            + ("    raise api.EchoError('the old notes do not parse')\n" if fail else "")
            + "    v1 = Path(payload['v1'])\n"
            "    for line in (v1 / 'notes.txt').read_text(encoding='utf-8').split():\n"
            "        api.store('n').append('notes.txt', line)\n"
            "    cfg = json.loads((v1 / 'config.json').read_text(encoding='utf-8'))\n"
            + ("    raise api.EchoError('broke after writing')\n" if fail_after else "")
            + "    return {'configure': {'notes': {'loud': cfg['notes_loud']}}, 'notes': ['took the notes'],\n"
            "            'took': ['notes.txt', 'config.json:notes_loud']}\n",
            encoding="utf-8", newline="\n")
        return d

    def echo1(self) -> None:
        old = self.root / "_echo"
        old.mkdir()
        (old / "echo.py").write_text("# echo 1\n", encoding="utf-8")
        (old / "notes.txt").write_text("a b\n", encoding="utf-8")
        (old / "config.json").write_text('{"notes_loud": true}', encoding="utf-8")

    def test_import_takes_an_echo_1_project_once(self):
        self.publish("1.0.0", self.importing_notes("a"))
        self.echo1()
        (self.root / ".git/echo-slots").mkdir()
        (self.root / ".git/echo-slots/1.ready").write_text("", encoding="utf-8")
        self.yes.import_v1(self.root, {"release": "1.0.0"}, None)
        self.assertFalse((self.root / "_echo/echo.py").exists())
        kept = list((self.root / ".git").glob("echo/v1/*/_echo/echo.py"))
        self.assertEqual(len(kept), 1)
        self.assertFalse((self.root / ".git/echo-slots").exists())
        self.assertTrue((kept[0].parent.parent / "git/echo-slots/1.ready").is_file())
        self.assertEqual(self.run_client("notes", "show").stdout.split(), ["a", "b"])
        local = json.loads((self.root / "_echo/local/unit.json").read_text(encoding="utf-8"))
        self.assertEqual((local["requires"], local["configure"]), ({"notes": ">=1"}, {"notes": {"loud": True}}))
        r = self.run_client("import", str(kept[0].parent))
        self.assertEqual(r.returncode, 1)
        self.assertIn("imported echo 1 already", r.stderr)

    def test_import_keeps_the_projects_own_unit_and_gives_it_the_settings(self):
        self.publish("1.0.0", self.importing_notes("a"))
        self.echo1()
        own = self.root / "_echo/local"
        (own / "src").mkdir(parents=True)
        (own / "src" / "mine.py").write_text("def hi(api, argv):\n    print('hi')\n    return 0\n", encoding="utf-8")
        (own / "unit.json").write_text(json.dumps({"name": "local", "description": "mine.", "api": 1,
                                                   "requires": {"notes": ">=1"}, "commands": {"hi": "mine:hi"}}),
                                       encoding="utf-8")
        self.yes.import_v1(self.root, {"release": "1.0.0"}, None)
        local = json.loads((own / "unit.json").read_text(encoding="utf-8"))
        self.assertEqual((local["description"], local["commands"], local["configure"]),
                         ("mine.", {"hi": "mine:hi"}, {"notes": {"loud": True}}))
        self.assertEqual(self.run_client("local", "hi").stdout.strip(), "hi")
        self.assertEqual(self.run_client("notes", "show").stdout.split(), ["a", "b"])
        self.assertFalse(list((self.root / ".git").glob("echo/v1/*/_echo/local")))

    def test_a_failed_import_keeps_the_projects_own_unit_in_place(self):
        self.publish("1.0.0", self.importing_notes("a", fail=True))
        self.echo1()
        own = self.root / "_echo/local"
        own.mkdir()
        (own / "unit.json").write_text(json.dumps({"name": "local", "description": "mine.", "api": 1,
                                                   "requires": {"notes": ">=1"}}), encoding="utf-8")
        with self.assertRaises(EchoError):
            self.yes.import_v1(self.root, {"release": "1.0.0"}, None)
        self.assertEqual(sorted(p.name for p in (self.root / "_echo").iterdir()),
                         ["config.json", "echo.py", "local", "notes.txt"])
        self.assertIn("mine.", (own / "unit.json").read_text(encoding="utf-8"))

    def test_a_failed_import_puts_echo_1_back(self):
        self.publish("1.0.0", self.importing_notes("a", fail=True))
        self.echo1()
        with self.assertRaisesRegex(EchoError, "the old notes do not parse"):
            self.yes.import_v1(self.root, {"release": "1.0.0"}, None)
        self.assertEqual(sorted(p.name for p in (self.root / "_echo").iterdir()), ["config.json", "echo.py", "notes.txt"])

    def test_import_says_what_of_echo_1_nobody_carried(self):
        self.publish("1.0.0", self.importing_notes("a"))
        self.echo1()
        old = self.root / "_echo"
        (old / "own.txt").write_text("mine\n", encoding="utf-8")
        (old / "knowledge").mkdir()
        (old / "knowledge" / "same.md").write_text("*\nsame\n", encoding="utf-8")
        (old / "knowledge" / "changed.md").write_text("*\nchanged here\n", encoding="utf-8")
        record = {"files": {"file:knowledge/same.md": "", "file:knowledge/changed.md": "0" * 16,
                            "trigger:git:pre-commit checks/x.py": ""}}
        record["files"]["file:knowledge/same.md"] = echo1.file_hash(old / "knowledge" / "same.md")
        (old / "bundles.json").write_text(json.dumps({"files": {"items": record["files"], "version": "1"}}),
                                          encoding="utf-8")
        (old / "triggers.txt").write_text("git:pre-commit checks/x.py\ngit:pre-commit checks/mine.py\n",
                                          encoding="utf-8")
        (old / "config.json").write_text('{"notes_loud": true, "mode": "private"}', encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.yes.import_v1(self.root, {"release": "1.0.0"}, None)
        left = [line for line in out.getvalue().splitlines() if line.startswith("not carried: ")]
        self.assertEqual(left, ["not carried: knowledge/changed.md (a bundle's file, changed in the project)",
                                "not carried: own.txt", "not carried: triggers.txt: git:pre-commit checks/mine.py",
                                "not carried: config.json: mode"])

    def test_a_failed_import_takes_back_the_clone_stores_it_made(self):
        self.publish("1.0.0", self.importing_notes("a", scope="clone", fail_after=True))
        self.echo1()
        with self.assertRaisesRegex(EchoError, "broke after writing"):
            self.yes.import_v1(self.root, {"release": "1.0.0"}, None)
        self.assertFalse((self.root / ".git/echo/data/notes/n").exists())
        self.assertTrue((self.root / "_echo/echo.py").is_file())

    def test_settings_two_importers_give_add_up_and_a_clash_refuses(self):
        into = {"type_agents": {"a": 1}}
        echo1._merge(into, {"type_agents": {"b": 2}}, "tasks' settings", "compress")
        self.assertEqual(into, {"type_agents": {"a": 1, "b": 2}})
        with self.assertRaisesRegex(EchoError, r"compress's import sets tasks' settings.type_agents.a to 3, already 1"):
            echo1._merge(into, {"type_agents": {"a": 3}}, "tasks' settings", "compress")

    def test_echo_1_tables_go_into_an_empty_database_by_column_with_ids_kept(self):
        src = self.tmp / "old.db"
        old = sqlite3.connect(src)
        old.execute("PRAGMA journal_mode=WAL")
        old.executescript("CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT); CREATE TABLE gone (x); "
                          "CREATE TABLE dead (x); INSERT INTO t VALUES (7, 'seven'); INSERT INTO dead VALUES (1);")
        old.commit()  # the rows stay in the write-ahead log while this connection is open
        new = sqlite3.connect(":memory:")
        new.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, a TEXT, b TEXT DEFAULT 'b')")
        try:
            with self.assertRaisesRegex(EchoError, "table dead has no place"):
                echo1.tables(src, new, ("gone",))
            self.assertEqual(echo1.tables(src, new, ("gone", "dead")), {"t": 1, "-dead": 1})
            self.assertEqual(new.execute("SELECT * FROM t").fetchall(), [(7, "seven", "b")])
            with self.assertRaisesRegex(EchoError, "holds rows already"):
                echo1.tables(src, new, ("gone", "dead"))
        finally:
            old.close()
            new.close()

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
        self.assertIn("only the owner makes this change", r.stderr)
        self.assertFalse((self.root / "_echo").exists())

    def test_python_launcher_names_the_interpreter_by_platform(self):
        for platform, want in (("win32", "python"), ("linux", "python3"), ("darwin", "python3")):
            with self.subTest(platform=platform), mock.patch("sys.platform", platform):
                self.assertEqual(host.python_launcher(), want)

    def test_the_hook_stub_and_shim_use_the_platforms_python_launcher(self):
        self.publish("1.0.0", self.notes("a"))
        for platform, launcher in (("win32", "python"), ("linux", "python3")):
            with self.subTest(platform=platform), mock.patch("sys.platform", platform):
                root = self.tmp / f"project-{launcher}"
                root.mkdir()
                git(root, "init", "-q", "-b", "main")
                git(root, "config", "user.email", "t@echo")
                git(root, "config", "user.name", "t")
                self.yes.init(root, {"release": "1.0.0"}, ["notes"])
                stub = (root / ".git" / "hooks" / "pre-commit").read_text(encoding="utf-8")
                self.assertIn(f'exec {launcher} "$root/_echo/client/echo.py" git-hook pre-commit', stub)
                install.write_shim(self.home, self.core.hash)
                self.assertIn(f"exec {launcher} -P",
                              (self.home / "bin" / "echo-install").read_text(encoding="utf-8"))
                self.assertIn(f"@{launcher} -P",
                              (self.home / "bin" / "echo-install.cmd").read_text(encoding="utf-8"))

    def test_a_next_attach_rewrites_an_existing_old_hook_stub(self):
        self.publish("1.0.0", self.notes("a"))
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"])
        hook = self.root / ".git" / "hooks" / "pre-commit"
        hook.write_text(f'#!/bin/sh\n{install.STUB_MARK}\n'
                        'exec python "$root/_echo/client/echo.py" git-hook pre-commit "$@"\n', encoding="utf-8")
        with mock.patch("sys.platform", "linux"):
            self.yes.attach(self.root)
        self.assertIn('exec python3 "$root/_echo/client/echo.py" git-hook pre-commit',
                      hook.read_text(encoding="utf-8"))

    def test_a_local_hook_still_runs_before_echos_git_hook(self):
        d = self.notes("order")
        data = json.loads((d / "unit.json").read_text(encoding="utf-8"))
        data["contrib"] = {"core:git-pre-commit": [{"id": "order", "run": "cli:order"}]}
        (d / "unit.json").write_text(json.dumps(data), encoding="utf-8")
        (d / "src" / "cli.py").write_text(
            (d / "src" / "cli.py").read_text(encoding="utf-8") +
            "\n\ndef order(api, payload):\n"
            "    p = api.project.root / 'order.txt'\n"
            "    p.write_text((p.read_text(encoding='utf-8') if p.exists() else '') + 'echo\\n', encoding='utf-8')\n",
            encoding="utf-8", newline="\n")
        self.publish("1.0.0", d)
        hooks = self.root / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        local = hooks / "pre-commit"
        local.write_text('#!/bin/sh\necho local >> "$(git rev-parse --show-toplevel)/order.txt"\n',
                         encoding="utf-8", newline="\n")
        local.chmod(0o755)
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"])
        (hooks / "pre-commit.local").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}
        env["ECHO_HOME"] = str(self.home)
        git(self.root, "add", "-A", env=env)
        git(self.root, "commit", "-q", "-m", "x", env=env)
        self.assertEqual((self.root / "order.txt").read_text(encoding="utf-8").splitlines(), ["local", "echo"])

    def test_an_existing_install_upgrades_by_get_echo_then_refreshed_echo_install(self):
        """A non-Windows machine on the previous installer: get-echo.py runs the new writer for the shim, then
        the refreshed echo-install's `use` runs it for the project's hook stubs."""
        self.publish("1.0.0", self.notes("a"), core=self.previous_core())
        self.publish("2.0.0", self.notes("b"))
        r = self.run_get_echo("1.0.0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = self.run_echo_install("init", "--release", "1.0.0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        hook = self.root / ".git" / "hooks" / "pre-commit"
        shim = self.home / "bin" / "echo-install"
        self.assertIn('exec python "$root/_echo/client/echo.py"', hook.read_text(encoding="utf-8"))
        self.assertIn("exec python -P", shim.read_text(encoding="utf-8"))

        r = self.run_get_echo("2.0.0", platform="linux")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("exec python3 -P", shim.read_text(encoding="utf-8"))
        self.assertIn(self.core.hash, (self.home / "bin" / "echo-install.py").read_text(encoding="utf-8"))
        r = self.run_echo_install("use", "2.0.0", platform="linux")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('exec python3 "$root/_echo/client/echo.py"', hook.read_text(encoding="utf-8"))
        self.assertEqual(self.pin()["core"]["from"], "release:2.0.0")

    def agents(self) -> Path:
        d = self.tmp / "src" / "agents"
        (d / "src").mkdir(parents=True, exist_ok=True)
        (d / "src" / "session.py").write_text(SESSION, encoding="utf-8", newline="\n")
        (d / "unit.json").write_text(json.dumps(AGENTS), encoding="utf-8")
        return d

    def recording(self) -> tuple[install.Installer, list[str]]:
        """An installer that says yes and keeps the lines of every plan it showed."""
        seen: list[str] = []
        return install.Installer(self.home, confirm=lambda lines: seen.extend(lines) or True,
                                 releases=str(self.releases)), seen

    def own_hooks(self, root: Path) -> dict:
        """The project's own hooks, one of them under a name echo would rename it to; returns the hooks folder."""
        hooks = root / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        for name in ("pre-commit", "post-checkout", "post-checkout.local"):
            (hooks / name).write_text(f"#!/bin/sh\n# mine: {name}\n", encoding="utf-8", newline="\n")
        return self.hooks_of(root)

    @staticmethod
    def hooks_of(root: Path) -> dict:
        return {p.name: p.read_bytes() for p in (root / ".git" / "hooks").iterdir()}

    def assert_no_agent_files(self, root: Path) -> None:
        self.assertEqual((root / "CLAUDE.md").read_text(encoding="utf-8"), "mine\n")
        for rel in ("AGENTS.md", ".claude", ".codex/hooks.json"):
            self.assertFalse((root / rel).exists(), rel)

    def test_a_light_init_stays_light_through_sync_attach_and_use(self):
        self.publish("1.0.0", self.notes("a"), extra=(self.agents(),))
        self.publish("2.0.0", self.notes("b", fmt=2, migrate={1: UPPER}), extra=(self.agents(),))
        hooks = self.own_hooks(self.root)
        (self.root / "CLAUDE.md").write_text("mine\n", encoding="utf-8", newline="\n")
        (self.root / ".codex").mkdir()
        inst, plan = self.recording()
        inst.init(self.root, {"release": "1.0.0"}, ["notes", "agents"], light=True)
        self.assertTrue([x for x in plan if x.startswith("  light: no git hook dispatcher")], plan)
        local = json.loads((self.root / "_echo/local/unit.json").read_text(encoding="utf-8"))
        self.assertEqual((local["configure"], local["disable"]),
                         ({"core": {"git_hooks": False, "agent_files": False}}, ["agents:agent-files"]))
        self.assertEqual(self.run_client("notes", "add", "hi").returncode, 0)
        r = self.run_client("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.hooks_of(self.root), hooks)
        self.assert_no_agent_files(self.root)

        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "--no-verify", "-m", "echo")
        clone = self.tmp / "clone"
        git(self.tmp, "clone", "-q", str(self.root), str(clone))
        theirs = self.own_hooks(clone)
        inst, plan = self.recording()
        inst.attach(clone)  # a colleague's
        self.assertTrue([x for x in plan if x.startswith("  light:")], plan)
        self.assertEqual(self.hooks_of(clone), theirs)
        self.assert_no_agent_files(clone)

        inst, plan = self.recording()
        inst.use(self.root, {"release": "2.0.0"})
        self.assertTrue([x for x in plan if x.startswith("  light:")], plan)
        self.assertEqual(self.pin()["units"]["notes"]["from"], "release:2.0.0")
        self.assertEqual(self.hooks_of(self.root), hooks)
        self.assert_no_agent_files(self.root)

        inst, plan = self.recording()
        inst.remove(self.root, data=False)
        self.assertTrue([x for x in plan if "the hooks folder is not touched" in x], plan)
        self.assertEqual(self.hooks_of(self.root), hooks)
        self.assertFalse((self.root / "_echo/client").exists())

    def test_git_hooks_off_in_the_projects_unit_keeps_the_hooks_folder_and_the_agent_files_are_written(self):
        self.publish("1.0.0", self.notes("a"), extra=(self.agents(),))
        hooks = self.own_hooks(self.root)
        own = self.root / "_echo/local"
        own.mkdir(parents=True)
        (own / "unit.json").write_text(json.dumps({
            "name": "local", "description": "mine.", "api": 1, "requires": {"notes": ">=1", "agents": ">=1"},
            "configure": {"core": {"git_hooks": False}}}), encoding="utf-8")
        inst, plan = self.recording()
        inst.init(self.root, {"release": "1.0.0"}, None)
        self.assertIn("  agent files (sync); git hooks are off (configure.core.git_hooks): the hooks folder is not "
                      "touched", plan)
        self.assertEqual(self.hooks_of(self.root), hooks)
        self.assertIn("line", (self.root / "AGENTS.md").read_text(encoding="utf-8"))

    def test_a_git_hooks_setting_that_is_no_boolean_is_refused_before_anything(self):
        self.publish("1.0.0", self.notes("a"))
        own = self.root / "_echo/local"
        own.mkdir(parents=True)
        (own / "unit.json").write_text(json.dumps({
            "name": "local", "description": "mine.", "api": 1, "requires": {"notes": ">=1"},
            "configure": {"core": {"git_hooks": "false"}}}), encoding="utf-8")
        hooks = self.own_hooks(self.root)
        with self.assertRaisesRegex(EchoError, "git_hooks is true or false"):
            self.yes.init(self.root, {"release": "1.0.0"}, None)
        self.assertEqual(self.hooks_of(self.root), hooks)
        self.assertFalse((self.root / "_echo/client").exists())

    def test_light_is_refused_for_an_echo_without_it(self):
        src = self.tmp / "older-core"
        shutil.copytree(self.core.path / "py" / "echo", src / "src")
        data = json.loads((self.core.path / "unit.json").read_text(encoding="utf-8"))
        del data["settings"]["schema"]["properties"]["git_hooks"]
        (src / "unit.json").write_text(json.dumps(data), encoding="utf-8")
        older = units.read(src)
        older.hash, older.path = build.build(older, {"core": older}, set(), self.tmp / "older-store")
        self.publish("1.0.0", self.notes("a"), core=older)
        with self.assertRaisesRegex(EchoError, "has no light mode"):
            self.yes.init(self.root, {"release": "1.0.0"}, ["notes"], light=True)
        self.assertFalse((self.root / "_echo").exists())

    def test_echo_install_init_takes_light(self):
        self.publish("1.0.0", self.notes("a"))
        self.run_get_echo("1.0.0")
        hooks = self.own_hooks(self.root)
        r = self.run_echo_install("init", "--light", "--release", "1.0.0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.hooks_of(self.root), hooks)
        local = json.loads((self.root / "_echo/local/unit.json").read_text(encoding="utf-8"))
        self.assertEqual(local["configure"], {"core": {"git_hooks": False, "agent_files": False}})
        self.assertNotIn("disable", local)  # no agents in that set

    def test_a_light_set_without_agents_stays_light_through_sync_attach_use_and_remove(self):
        self.publish("1.0.0", self.notes("a"))
        self.publish("2.0.0", self.notes("b", fmt=2, migrate={1: UPPER}))
        hooks = self.own_hooks(self.root)
        (self.root / "CLAUDE.md").write_text("mine\n", encoding="utf-8", newline="\n")
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes"], light=True)
        self.assertEqual(self.run_client("notes", "add", "hi").returncode, 0)
        steps = (("sync", lambda _: self.assertEqual(self.run_client("sync").returncode, 0)),
                 ("attach", lambda inst: inst.attach(self.root)),
                 ("use", lambda inst: inst.use(self.root, {"release": "2.0.0"})),
                 ("remove", lambda inst: inst.remove(self.root, data=False)))
        for name, step in steps:
            inst, plan = self.recording()
            step(inst)
            if name in ("attach", "use"):
                self.assertTrue([x for x in plan if x.startswith("  light:")], (name, plan))
            self.assertEqual(self.hooks_of(self.root), hooks, name)
            self.assert_no_agent_files(self.root)
        self.assertFalse((self.root / "_echo/client").exists())

    def test_without_light_the_plans_the_unit_the_hooks_and_the_agent_files_are_as_before(self):
        self.publish("1.0.0", self.notes("a"), extra=(self.agents(),))
        hooks = self.root / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        (hooks / "pre-commit").write_text("#!/bin/sh\n# mine\n", encoding="utf-8", newline="\n")
        client, unit = self.root / "_echo" / "client", self.root / "_echo/local/unit.json"
        inst, plan = self.recording()
        inst.init(self.root, {"release": "1.0.0"}, ["notes", "agents"])
        self.assertEqual(plan, [f"init echo in {self.root}:", f"  {client / 'echo.py'}, {client / 'echo.pin'}",
                                f"  {unit} requiring notes, agents", "  git hook dispatcher, agent files (sync)"])
        self.assertEqual(json.loads(unit.read_text(encoding="utf-8")),
                         {"name": "local", "description": "This project's own unit.", "api": 1,
                          "requires": {"notes": ">=1", "agents": ">=1"}})
        inst, plan = self.recording()
        inst.attach(self.root)
        self.assertEqual(plan, [f"attach {self.root} to echo:", "  git hook dispatcher, agent files (sync)"])
        self.assertIn("# mine", (hooks / "pre-commit.local").read_text(encoding="utf-8"))
        self.assertIn(install.STUB_MARK, (hooks / "pre-commit").read_text(encoding="utf-8"))
        for rel in ("CLAUDE.md", "AGENTS.md", ".claude/settings.local.json", ".codex/hooks.json",
                    ".claude/skills/s/SKILL.md"):
            self.assertTrue((self.root / rel).is_file(), rel)
        inst, plan = self.recording()
        inst.remove(self.root, data=False)
        self.assertEqual(plan, [f"remove echo from {self.root}:", f"  delete {client}", "  git hook dispatcher"])
        self.assertIn("# mine", (hooks / "pre-commit").read_text(encoding="utf-8"))

    def test_import_leaves_the_hooks_alone_only_when_the_projects_unit_says_so(self):
        self.publish("1.0.0", self.importing_notes("a"))
        for off in (False, True):
            with self.subTest(git_hooks_off=off):
                root = self.tmp / f"import-{off}"
                git(self.tmp, "init", "-q", str(root))
                old = root / "_echo"
                (old / "local").mkdir(parents=True)
                (old / "echo.py").write_text("# echo 1\n", encoding="utf-8")
                (old / "notes.txt").write_text("a b\n", encoding="utf-8")
                (old / "config.json").write_text('{"notes_loud": true}', encoding="utf-8")
                doc = {"name": "local", "description": "mine.", "api": 1, "requires": {"notes": ">=1"}}
                if off:
                    doc["configure"] = {"core": {"git_hooks": False}}
                (old / "local/unit.json").write_text(json.dumps(doc), encoding="utf-8")
                hooks = self.own_hooks(root) if off else {}
                inst, plan = self.recording()
                inst.import_v1(root, {"release": "1.0.0"}, None)
                paths = f"  {old / 'client'}, {old / 'local/unit.json'}, "
                line = next(x for x in plan if x.startswith(paths))[len(paths):]
                if off:
                    self.assertIn("git hooks are off", line)
                    self.assertIn("sync writes agent files if agents is in the set", line)
                    self.assertEqual(self.hooks_of(root), hooks)
                else:
                    self.assertEqual(line, "git hook dispatcher, agent files (sync)")
                    self.assertIn(install.STUB_MARK, (root / ".git/hooks/pre-commit").read_text(encoding="utf-8"))

    def test_import_accounts_for_agents_required_indirectly(self):
        notes = self.importing_notes("a") / "unit.json"
        manifest = json.loads(notes.read_text(encoding="utf-8"))
        manifest["requires"] = {"agents": ">=1"}
        notes.write_text(json.dumps(manifest), encoding="utf-8")
        self.publish("1.0.0", notes.parent, extra=(self.agents(),))
        self.echo1()
        local = self.root / "_echo/local"
        local.mkdir()
        doc = {"name": "local", "description": "mine.", "api": 1, "requires": {"notes": ">=1"},
               "configure": {"core": {"git_hooks": False}}}
        (local / "unit.json").write_text(json.dumps(doc), encoding="utf-8")
        hooks = self.own_hooks(self.root)
        inst, plan = self.recording()
        inst.import_v1(self.root, {"release": "1.0.0"}, ["notes"])
        self.assertIn("sync writes agent files if agents is in the set", plan[2])
        self.assertNotIn("light:", plan[2])
        self.assertTrue((self.root / "CLAUDE.md").is_file())
        self.assertEqual(self.hooks_of(self.root), hooks)
        doc["disable"] = ["agents:agent-files"]
        self.assertTrue(install.beside(doc).startswith("light:"))

    def ship_local(self, **fields) -> Path:
        """The project's own unit, there before echo; returns its unit.json."""
        path = self.root / "_echo/local/unit.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"name": "local", "description": "mine.", "api": 1, **fields}), encoding="utf-8")
        return path

    def test_use_keeps_a_light_project_light_when_agents_leaves_or_joins_the_set(self):
        self.publish("1.0.0", self.notes("a"), extra=(self.agents(),))
        self.publish("2.0.0", self.notes("b"), extra=(self.agents(),))
        hooks = self.own_hooks(self.root)
        (self.root / "CLAUDE.md").write_text("mine\n", encoding="utf-8", newline="\n")
        unit = self.ship_local(requires={"notes": ">=1"})
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes", "agents"], light=True)  # agents only for this init
        self.assertEqual(json.loads(unit.read_text(encoding="utf-8"))["disable"], ["agents:agent-files"])

        inst, plan = self.recording()
        inst.use(self.root, {"release": "2.0.0"})
        self.assertIn(f"  {unit}: no disable agents:agent-files (agents is not in the set)", plan)
        doc = json.loads(unit.read_text(encoding="utf-8"))
        self.assertNotIn("disable", doc)
        self.assertNotIn("agents", self.pin()["units"])

        doc["requires"]["agents"] = ">=1"
        unit.write_text(json.dumps(doc), encoding="utf-8")
        inst, plan = self.recording()
        inst.use(self.root, {"release": "1.0.0"})
        self.assertIn(f"  {unit}: disable agents:agent-files", plan)
        self.assertTrue([x for x in plan if x.startswith("  light:")], plan)
        self.assertEqual(json.loads(unit.read_text(encoding="utf-8"))["disable"], ["agents:agent-files"])
        self.assertIn("agents", self.pin()["units"])
        self.assertEqual(self.run_client("sync").returncode, 0)
        self.assert_no_agent_files(self.root)
        self.assertEqual(self.hooks_of(self.root), hooks)

    def test_a_failed_use_puts_the_projects_unit_back(self):
        self.publish("1.0.0", self.notes("a"), extra=(self.agents(),))
        self.publish("2.0.0", self.notes("b"), extra=(self.agents(),))
        unit = self.ship_local(requires={"notes": ">=1"})
        self.yes.init(self.root, {"release": "1.0.0"}, ["notes", "agents"], light=True)
        before, pin = unit.read_bytes().replace(b"\n", b"\r\n"), self.pin()
        unit.write_bytes(before)
        real, seen = install.Installer._client, []

        def client(inst, root, *argv):
            if argv[0] == "check":
                seen.append(json.loads(unit.read_text(encoding="utf-8")))
                return subprocess.CompletedProcess(argv, 1, "", "no")
            return real(inst, root, *argv)

        with mock.patch.object(install.Installer, "_client", client), self.assertRaises(EchoError):
            self.yes.use(self.root, {"release": "2.0.0"})
        self.assertNotIn("disable", seen[0])  # the new set was checked with its own local
        self.assertEqual((unit.read_bytes(), self.pin()), (before, pin))
        self.assertEqual(self.run_client("check").returncode, 0)

    def test_a_disable_without_the_light_setting_is_the_projects_own(self):
        self.publish("1.0.0", self.notes("a"), extra=(self.agents(),))
        self.publish("2.0.0", self.notes("b"), extra=(self.agents(),))
        unit = self.ship_local(requires={"notes": ">=1", "agents": ">=1"}, disable=["agents:agent-files"])
        before = unit.read_bytes()
        self.yes.init(self.root, {"release": "1.0.0"}, None)
        inst, plan = self.recording()
        inst.use(self.root, {"release": "2.0.0"})
        self.assertFalse([x for x in plan if str(unit) in x or "agent files" in x], plan)
        self.assertEqual(unit.read_bytes(), before)

    def test_a_light_init_leaves_what_an_earlier_echo_wrote_for_agents(self):
        self.publish("1.0.0", self.notes("a"), extra=(self.agents(),))
        (self.root / "CLAUDE.md").write_bytes(b"mine\r\n")
        unit = self.ship_local(requires={"notes": ">=1", "agents": ">=1"},
                               contrib={"core:sync": [{"id": "own", "run": "own:files"}]})
        own = unit.parent / "src" / "own.py"
        own.parent.mkdir()
        own.write_text("def files(api, payload):\n    return {'files': [{'path': 'one.txt', 'text': 'x'}]}\n",
                       encoding="utf-8")
        self.yes.init(self.root, {"release": "1.0.0"}, None)
        self.yes.remove(self.root, data=False)
        (self.root / ".claude/skills/s/SKILL.md").write_text("edited", encoding="utf-8")
        (self.root / "AGENTS.md").write_bytes((self.root / "AGENTS.md").read_bytes().replace(b"\n", b"\r\n"))
        files = [self.root / f for f in ("CLAUDE.md", "AGENTS.md", ".claude/settings.local.json", ".codex/hooks.json",
                                         ".claude/skills/s/SKILL.md")]
        before = {p: p.read_bytes() for p in files}
        own.write_text(own.read_text(encoding="utf-8").replace("one.txt", "two.txt"), encoding="utf-8")

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.yes.init(self.root, {"release": "1.0.0"}, None, light=True)
        self.assertIn("agent files are off, left as they are: .claude/settings.local.json", out.getvalue())
        self.assertEqual({p: p.read_bytes() for p in files}, before)
        self.assertEqual(((self.root / "one.txt").exists(), (self.root / "two.txt").exists()), (False, True))
        self.assertEqual(self.run_client("sync").returncode, 0)  # and the next one
        self.assertEqual({p: p.read_bytes() for p in files}, before)
        self.assertNotIn(".claude", git(self.root, "status", "--porcelain"))

    def test_a_malformed_projects_unit_is_named_before_anything_is_written(self):
        self.publish("1.0.0", self.notes("a"), extra=(self.agents(),))
        for fields, said in (({"configure": None}, "configure is an object"),
                             ({"configure": {"core": None}}, "configure.core is an object"),
                             ({"disable": None}, "disable is a list of ids"),
                             ({"disable": [1]}, "disable is a list of ids"),
                             ({"requires": None}, "requires is an object")):
            with self.subTest(fields=fields):
                unit = self.ship_local(**{"requires": {"notes": ">=1", "agents": ">=1"}, **fields})
                before = unit.read_bytes()
                with self.assertRaisesRegex(EchoError, said):
                    self.yes.init(self.root, {"release": "1.0.0"}, ["notes", "agents"], light=True)
                self.assertEqual(unit.read_bytes(), before)
                self.assertFalse((self.root / "_echo/client").exists())

    def test_import_of_a_project_that_turned_agent_files_off_keeps_them_off(self):
        notes = self.importing_notes("a") / "unit.json"
        manifest = json.loads(notes.read_text(encoding="utf-8"))
        manifest["requires"] = {"agents": ">=1"}
        notes.write_text(json.dumps(manifest), encoding="utf-8")
        self.publish("1.0.0", notes.parent, extra=(self.agents(),))
        self.echo1()
        (self.root / "CLAUDE.md").write_text("mine\n", encoding="utf-8", newline="\n")
        unit = self.ship_local(requires={"notes": ">=1"},
                               configure={"core": {"git_hooks": False, "agent_files": False}})
        hooks = self.own_hooks(self.root)
        inst, plan = self.recording()
        inst.import_v1(self.root, {"release": "1.0.0"}, None)
        self.assertIn("light:", plan[2])
        self.assertEqual(json.loads(unit.read_text(encoding="utf-8"))["disable"], ["agents:agent-files"])
        self.assert_no_agent_files(self.root)
        self.assertEqual(self.hooks_of(self.root), hooks)


if __name__ == "__main__":
    unittest.main()
