"""echo release: an echo source repo (the core under test + a small bundle) with a bare origin, a release key and a
gh stand-in that keeps Releases in a folder; get-echo.py installs such a release on a new machine."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import mock

from echo import build, install, release, trees, units
from echo.errors import EchoError
from echo.host import remove_tree
from echo.testkit import TestCase, under_test

FAKE_GH = """import json, os, shutil, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")
if os.environ.get("FAKE_GH_FAIL"):
    sys.exit("gh is down")
d = Path(os.environ["FAKE_GH_RELEASES"])
if args[:2] == ["release", "view"]:
    if not (d / args[2]).is_dir():
        sys.exit("release not found")
    print(json.dumps({"assets": [{"name": p.name} for p in (d / args[2]).iterdir()]}))
    sys.exit(0)
if args[:2] == ["release", "create"]:
    i = args.index("--notes-file")
    (d / args[2]).mkdir(parents=True)
    shutil.copyfile(args[i + 1], d / (args[2] + ".notes.md"))
    files = args[i + 2:]
else:
    files = [a for a in args[3:] if a != "--clobber"]
for f in files:
    shutil.copy(f, d / args[2])
print("https://github.com/x/echo/releases/tag/" + args[2])
"""
NOTES = {"name": "notes", "description": "notes.", "api": 1, "commands": {"show": "cli:show"}}
CLI = "def show(api, argv):\n    print('notes')\n    return 0\n"


def yes(lines):
    return True


class ReleaseTests(TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="echo-release-"))
        self.addCleanup(remove_tree, self.tmp)
        self.key = self.tmp / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "echo", "-f", str(self.key)], check=True)
        self.signers = "echo-release " + self.key.with_suffix(".pub").read_text().strip() + "\n"
        (self.tmp / "gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.releases = self.tmp / "releases"
        self.releases.mkdir()
        self.log = self.tmp / "gh.log"
        env = mock.patch.dict(os.environ, {"ECHO_GH": str(self.tmp / "gh.py"), "FAKE_GH_LOG": str(self.log),
                                           "FAKE_GH_RELEASES": str(self.releases)})
        env.start()
        self.addCleanup(env.stop)
        self.p = p = self.project(units=["pr"], local={"configure": {"pr": {"staging": "main"}}})
        doc, builds = under_test()
        core = trees.installed("core", doc["core"], [builds])
        shutil.copytree(core.path / "py" / "echo", p.root / "core" / "src")
        shutil.copyfile(core.path / "unit.json", p.root / "core" / "unit.json")
        p.write("core/src/allowed_signers.txt", self.signers)
        p.write("bundles/notes/unit.json", json.dumps(NOTES))
        p.write("bundles/notes/src/cli.py", CLI)
        p.write("core/changes/first.md", "bump: minor\nThe first echo 2.\n")
        p.write(".gitignore", "__pycache__/\n")
        (p.home / "settings.json").write_text(json.dumps({"core": {"release_key": str(self.key)}}), encoding="utf-8")
        self.commit("echo source")
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        p.git("remote", "add", "origin", str(self.origin))
        p.git("push", "-q", "origin", "main")

    def commit(self, message):
        self.p.git("add", "-A")
        self.p.git("commit", "-q", "--allow-empty", "-m", message)

    def release(self, *argv, confirm=yes):
        return release.make(self.p.api("core")._rt, list(argv), confirm=confirm)

    def on_origin(self, tag):
        return subprocess.run(["git", "-C", str(self.origin), "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"],
                              capture_output=True, text=True).stdout.strip()

    def gh_calls(self):
        return [json.loads(x)[:2] for x in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def test_a_release_is_tagged_pushed_published_and_not_made_twice(self):
        self.assertEqual(self.release(), 0)
        head = self.p.git("rev-parse", "HEAD")
        self.assertEqual(self.on_origin("v0.1.0"), head)
        assets = sorted(x.name for x in (self.releases / "v0.1.0").iterdir())
        self.assertEqual(len(assets), 5, assets)
        self.assertIn("get-echo.py", assets)
        manifest = (self.releases / "v0.1.0" / "manifest.json").read_bytes()
        release.verify(manifest, (self.releases / "v0.1.0" / "manifest.json.sig").read_bytes(),
                       self.p.root / "core/src/allowed_signers.txt")
        doc = json.loads(manifest)
        self.assertEqual((doc["release"], doc["commit"], sorted(doc["units"])), ("0.1.0", head, ["notes"]))
        text = (self.releases / "v0.1.0.notes.md").read_text(encoding="utf-8")
        self.assertIn("## core\n\nThe first echo 2.", text)

        self.assertEqual(self.release(), release.NOTHING)  # the same commit: published already
        self.commit("nothing for a unit")
        self.p.git("push", "-q", "origin", "main")
        self.assertEqual(self.release(), release.NOTHING)  # the same artifacts
        self.assertEqual(self.p.git("tag", "--points-at", "HEAD"), "")

    def test_a_change_needs_a_note_and_a_changed_contract_a_bigger_api(self):
        self.assertEqual(self.release(), 0)
        self.p.write("bundles/notes/src/cli.py", CLI.replace("'notes'", "'notes 2'"))
        self.commit("notes 2")
        with self.assertRaisesRegex(EchoError, "notes changed since v0.1.0 without a note"):
            self.release()
        self.p.write("bundles/notes/changes/two.md", "bump: patch\nShows notes 2.\n")
        self.p.write("bundles/notes/unit.json", json.dumps({**NOTES, "commands": {"show": "cli:show", "all": "cli:show"}}))
        self.commit("notes: a command")
        with self.assertRaisesRegex(EchoError, "notes: its exports, points, commands, settings or stores changed "
                                               "since v0.1.0: raise its api above 1"):
            self.release()
        self.p.write("bundles/notes/unit.json", json.dumps({**NOTES, "api": 2,
                                                            "commands": {"show": "cli:show", "all": "cli:show"}}))
        self.commit("notes api 2")
        self.p.git("push", "-q", "origin", "main")
        self.assertEqual(self.release(), 0)
        self.assertTrue(self.on_origin("v0.1.1"))
        text = (self.releases / "v0.1.1.notes.md").read_text(encoding="utf-8")
        self.assertIn("## notes\n\nShows notes 2.", text)
        self.assertNotIn("The first echo 2.", text)

    def test_a_failed_push_or_github_release_is_finished_by_releasing_again(self):
        self.p.git("remote", "set-url", "--push", "origin", str(self.tmp / "missing.git"))
        with self.assertRaisesRegex(EchoError, "v0.1.0 is tagged at .* but the push failed"):
            self.release()
        self.assertTrue(self.p.git("tag", "--list", "v0.1.0"))
        self.p.git("config", "--unset", "remote.origin.pushurl")
        with mock.patch.dict(os.environ, {"FAKE_GH_FAIL": "1"}):
            with self.assertRaisesRegex(EchoError, "v0.1.0 is tagged at .* and pushed, the GitHub Release failed"):
                self.release()
        self.assertTrue(self.on_origin("v0.1.0"))
        self.assertEqual(self.release(), 0)
        (self.releases / "v0.1.0" / "get-echo.py").unlink()  # an upload that stopped half way
        self.assertEqual(self.release(), 0)
        self.assertTrue((self.releases / "v0.1.0" / "get-echo.py").is_file())
        self.assertEqual(self.gh_calls()[-1], ["release", "upload"])

    def test_off_the_staging_branch_or_without_yes_nothing_is_tagged(self):
        self.p.git("checkout", "-q", "-b", "other")
        with self.assertRaisesRegex(EchoError, "released from the staging branch main, not other"):
            self.release()
        self.p.git("checkout", "-q", "main")
        with self.assertRaisesRegex(EchoError, "nothing was done"):
            self.release(confirm=lambda lines: False)
        self.assertEqual(self.p.git("tag", "--list"), "")
        self.assertNotIn(["release", "create"], self.gh_calls())
        self.p.write("core/changes/first.md", "bump: minor\nchanged\n")
        with self.assertRaisesRegex(EchoError, "uncommitted changes"):
            self.release()

    def test_without_a_key_its_signature_or_a_terminal_nothing_is_made(self):
        (self.p.home / "settings.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(EchoError, "no release key"):
            self.release()
        other = self.tmp / "other"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other)], check=True)
        (self.p.home / "settings.json").write_text(json.dumps({"core": {"release_key": str(other)}}), encoding="utf-8")
        with self.assertRaisesRegex(EchoError, "signature does not verify"):
            self.release()
        (self.p.home / "settings.json").write_text(json.dumps({"core": {"release_key": str(self.key)}}),
                                                   encoding="utf-8")
        r = self.p.run("release", input="", env={k: os.environ[k] for k in ("ECHO_GH", "FAKE_GH_LOG",
                                                                             "FAKE_GH_RELEASES")})
        self.assertEqual(r.returncode, 1)
        self.assertIn("only the owner makes this change", r.stderr)
        self.assertEqual(self.p.git("tag", "--list"), "")

    def test_get_echo_puts_the_release_on_a_new_machine(self):
        self.assertEqual(self.release(), 0)
        script = self.releases / "v0.1.0" / "get-echo.py"
        home = self.tmp / "machine"
        run = ("import runpy, sys\nm = runpy.run_path(sys.argv[1], run_name='get_echo')\n"
               "sys.exit(m['main']([], confirm=lambda lines: True))\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ECHO_", "PYTHONPATH"))}
        env.update(ECHO_HOME=str(home), ECHO_RELEASES=str(self.releases))
        r = subprocess.run([sys.executable, "-P", "-c", run, str(script)], capture_output=True, text=True, env=env,
                           cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("echo 0.1.0 is in", r.stdout)
        self.assertEqual((home / "trust" / "allowed_signers").read_text(encoding="utf-8"), self.signers)
        doc = json.loads((self.releases / "v0.1.0" / "manifest.json").read_text(encoding="utf-8"))
        core = build.artifact_dir(home / "store", units.Unit(Path(), {"name": "core"}), doc["core"]["hash"])
        self.assertEqual(build.verify(core), doc["core"]["hash"])
        self.assertTrue((home / "bin" / "echo-install.py").is_file())

        project = self.tmp / "consumer"
        project.mkdir()
        subprocess.run(["git", "init", "-q", str(project)], check=True)
        installer = install.Installer(home, confirm=yes, releases=str(self.releases))
        installer.init(project, {"release": "0.1.0"}, ["notes"])
        r = subprocess.run([sys.executable, str(project / "_echo/client/echo.py"), "notes", "show"], cwd=project,
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.stdout.strip(), "notes", r.stderr)

    def test_a_tampered_get_echo_core_is_refused(self):
        self.assertEqual(self.release(), 0)
        doc = json.loads((self.releases / "v0.1.0" / "manifest.json").read_text(encoding="utf-8"))
        asset = self.releases / "v0.1.0" / doc["core"]["asset"]
        asset.write_bytes(asset.read_bytes() + b"x")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ECHO_", "PYTHONPATH"))}
        env.update(ECHO_HOME=str(self.tmp / "machine"), ECHO_RELEASES=str(self.releases))
        r = subprocess.run([sys.executable, "-P", str(self.releases / "v0.1.0" / "get-echo.py")], capture_output=True,
                           text=True, env=env, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not the one released as 0.1.0", r.stderr)
        self.assertFalse((self.tmp / "machine").exists())
