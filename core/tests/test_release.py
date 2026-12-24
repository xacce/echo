"""echo release: an echo source repo (the core under test + a small bundle) with a bare origin, a release key and a
gh stand-in that keeps Releases in a folder; get-echo.py installs such a release on a new machine."""
import io
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from echo import build, install, release, trees, units
from echo.errors import EchoError
from echo.testkit import TestCase, environ, under_test

FAKE_GH = """import hashlib, json, os, shutil, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")
if os.environ.get("FAKE_GH_ENV_LOG"):
    with open(os.environ["FAKE_GH_ENV_LOG"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"args": args, "token": os.environ.get("GH_TOKEN"),
                            "owner": os.environ.get("ECHO_OWNER"),
                            "consent": os.environ.get("ECHO_RELEASE_CONSENT"),
                            "repo_env": os.environ.get("GH_REPO")}) + "\\n")
if args[:2] == ["auth", "token"]:
    if os.environ.get("FAKE_GH_NO_AUTH"):
        if os.environ.get("FAKE_GH_NO_AUTH_OUT"):
            print(os.environ["FAKE_GH_NO_AUTH_OUT"])
        msg = os.environ.get("FAKE_GH_NO_AUTH_MSG")
        sys.exit(msg if msg else 1)
    print(os.environ.get("FAKE_GH_TOKEN", "token-" + args[-1]))
    sys.exit(0)
fail = os.environ.get("FAKE_GH_FAIL")
if fail == "1" or (fail == "create" and args[:2] in (["release", "create"], ["release", "upload"])):
    message = "gh is down"
    if os.environ.get("FAKE_GH_LEAK"):
        message += " token=" + (os.environ.get("GH_TOKEN") or "")
    sys.exit(message)
d = Path(os.environ["FAKE_GH_RELEASES"])
url = "https://github.com/x/echo/releases/tag/"
def values(rest, flag):
    out = []
    for i, a in enumerate(rest):
        if a == flag and i + 1 < len(rest):
            out.append(rest[i + 1])
    return out
def files_of(rest):
    return [a for i, a in enumerate(rest)
            if not a.startswith("-") and not (i > 0 and rest[i - 1] in ("--repo", "--dir", "--pattern"))]
if args[:2] == ["release", "view"]:
    if os.environ.get("FAKE_GH_VIEW_ERROR"):
        sys.exit(os.environ["FAKE_GH_VIEW_ERROR"])
    if not (d / args[2]).is_dir():
        sys.exit("release not found")
    assets = []
    for p in (d / args[2]).iterdir():
        size = p.stat().st_size
        a = {"name": p.name, "size": size, "state": "uploaded" if size else "starter"}
        if not os.environ.get("FAKE_GH_NO_DIGEST"):
            a["digest"] = "sha256:" + hashlib.sha256(p.read_bytes()).hexdigest()
        assets.append(a)
    print(json.dumps({"assets": assets, "isDraft": (d / (args[2] + ".draft")).exists()}))
    sys.exit(0)
if args[:2] == ["release", "download"]:
    rest = args[3:]
    dest = Path(values(rest, "--dir")[0])
    dest.mkdir(parents=True, exist_ok=True)
    src = d / args[2]
    if not src.is_dir():
        sys.exit("release not found")
    patterns = values(rest, "--pattern") or ["*"]
    for pat in patterns:
        for p in src.glob(pat):
            shutil.copyfile(p, dest / p.name)
    sys.exit(0)
if args[:2] == ["release", "edit"]:
    if os.environ.get("FAKE_GH_EDIT_ERROR"):
        sys.exit(os.environ["FAKE_GH_EDIT_ERROR"])
    if "--draft=false" in args[3:]:
        (d / (args[2] + ".draft")).unlink(missing_ok=True)
    print(url + args[2])
    sys.exit(0)
if args[:2] == ["release", "create"]:
    i = args.index("--notes-file")
    (d / args[2]).mkdir(parents=True)
    if os.environ.get("FAKE_GH_DRAFT"):
        (d / (args[2] + ".draft")).write_text("", encoding="utf-8")
    shutil.copyfile(args[i + 1], d / (args[2] + ".notes.md"))
    files = args[i + 2:]
else:
    files = files_of(args[3:])
for f in files:
    shutil.copy(f, d / args[2])
print(url + args[2])
"""
NOTES = {"name": "notes", "description": "notes.", "api": 1, "commands": {"show": "cli:show"}}
CLI = "def show(api, argv):\n    print('notes')\n    return 0\n"


def yes(lines):
    return True


class ReleaseTests(TestCase):
    def setUp(self):
        self.tmp = self.temp_root()
        self.key = self.tmp / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "echo", "-f", str(self.key)], check=True)
        self.signers = "echo-release " + self.key.with_suffix(".pub").read_text().strip() + "\n"
        (self.tmp / "gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.releases = self.tmp / "releases"
        self.releases.mkdir()
        self.log = self.tmp / "gh.log"
        self.enterContext(environ({"ECHO_GH": str(self.tmp / "gh.py"), "FAKE_GH_LOG": str(self.log),
                                   "FAKE_GH_RELEASES": str(self.releases)}))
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

    def tag(self, version):
        """What `versions make` does on staging: the version tag on HEAD."""
        self.p.git("tag", f"v{version}")

    def on_origin(self, tag):
        return subprocess.run(["git", "-C", str(self.origin), "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"],
                              capture_output=True, text=True).stdout.strip()

    def gh_calls(self):
        return [json.loads(x)[:2] for x in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []

    def test_a_tag_is_published_once(self):
        self.tag("0.1.0")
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
        self.assertEqual(self.release(), release.NOTHING)  # published already
        self.assertEqual(self.release("0.1.0"), release.NOTHING)

        self.commit("nothing for a unit")
        with self.assertRaisesRegex(EchoError, "nothing to release: the units are those of v0.1.0"):
            release.check(self.p.root)
        self.tag("0.1.1")
        with self.assertRaisesRegex(EchoError, "nothing to release: the units are those of v0.1.0"):
            self.release()

    def test_the_notes_and_the_check_feed_versions(self):
        api = self.p.api("core")
        self.assertEqual([(n["unit"], n["bump"], n["text"]) for n in api.release_notes()],
                         [("core", "minor", "The first echo 2.")])
        self.assertEqual(sorted(api.release_check()), ["core", "notes"])  # a first release: every unit
        self.tag("0.1.0")
        self.assertEqual(api.release_notes(), [])  # nothing since v0.1.0
        self.p.write("bundles/notes/changes/two.md", "bump: patch\nShows notes 2.\n")
        self.commit("a note")
        self.assertEqual([(n["unit"], n["path"]) for n in api.release_notes()],
                         [("notes", "bundles/notes/changes/two.md")])
        self.p.write("bundles/notes/changes/bad.md", "big\n")
        self.commit("a bad note")
        with self.assertRaisesRegex(EchoError, "bad.md: the first line is `bump: major|minor|patch`"):
            api.release_notes()

    def test_release_check_lists_the_notes_it_checks(self):
        self.tag("0.1.0")
        self.p.write("bundles/notes/src/cli.py", CLI.replace("'notes'", "'notes 2'"))
        self.p.write("bundles/notes/changes/two.md", "bump: patch\nShows notes 2.\n")
        self.commit("notes 2")
        r = self.p.run("release", "check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("release check: releasable, changed: notes", r.stdout)
        self.assertIn("  note bundles/notes/changes/two.md: Shows notes 2. (patch)", r.stdout)

    def test_a_branchs_change_needs_a_note_over_its_base(self):
        self.p.git("branch", "dev")
        self.p.git("checkout", "-q", "-b", "work")
        self.p.write("bundles/notes/tests/test_x.py", "")
        self.commit("a test only")
        self.assertEqual(release.check(self.p.root, "HEAD", since="dev"), [])  # no unit changed: fine
        self.p.write("bundles/notes/src/cli.py", CLI.replace("'notes'", "'notes 2'"))
        self.commit("notes 2")
        with self.assertRaisesRegex(EchoError, "notes changed since dev without a note"):
            self.p.api("core").release_check("HEAD", since="dev")
        self.p.write("bundles/notes/changes/two.md", "bump: patch\nShows notes 2.\n")
        self.commit("its note")
        self.assertEqual(release.check(self.p.root, "HEAD", since="dev"), ["notes"])

    def test_a_change_needs_a_note_and_a_changed_contract_a_bigger_api(self):
        self.tag("0.1.0")
        self.assertEqual(self.release(), 0)
        self.p.write("bundles/notes/src/cli.py", CLI.replace("'notes'", "'notes 2'"))
        self.commit("notes 2")
        with self.assertRaisesRegex(EchoError, "notes changed since v0.1.0 without a note"):
            release.check(self.p.root)
        self.p.write("bundles/notes/changes/two.md", "bump: patch\nShows notes 2.\n")
        self.p.write("bundles/notes/unit.json", json.dumps({**NOTES, "commands": {"show": "cli:show", "all": "cli:show"}}))
        self.commit("notes: a command")
        with self.assertRaisesRegex(EchoError, "notes: its exports, points, commands, settings or stores changed "
                                               "since v0.1.0: raise its api above 1"):
            release.check(self.p.root)
        self.p.write("bundles/notes/unit.json", json.dumps({**NOTES, "api": 2,
                                                            "commands": {"show": "cli:show", "all": "cli:show"}}))
        self.commit("notes api 2")
        self.assertEqual(release.check(self.p.root), ["notes"])
        self.tag("0.1.1")
        self.assertEqual(self.release(), 0)
        self.assertTrue(self.on_origin("v0.1.1"))
        text = (self.releases / "v0.1.1.notes.md").read_text(encoding="utf-8")
        self.assertIn("## notes\n\nShows notes 2.", text)
        self.assertNotIn("The first echo 2.", text)

    def test_a_failed_push_or_github_release_is_finished_by_releasing_again(self):
        self.tag("0.1.0")
        self.p.git("remote", "set-url", "--push", "origin", str(self.tmp / "missing.git"))
        with self.assertRaisesRegex(EchoError, "the push of v0.1.0 failed"):
            self.release()
        self.p.git("config", "--unset", "remote.origin.pushurl")
        with environ({"FAKE_GH_FAIL": "create"}):
            with self.assertRaisesRegex(EchoError, "v0.1.0 is on origin, the GitHub Release failed"):
                self.release()
        self.assertTrue(self.on_origin("v0.1.0"))
        self.assertEqual(self.release(), 0)
        (self.releases / "v0.1.0" / "get-echo.py").unlink()  # an upload that stopped half way
        self.assertEqual(self.release("0.1.0"), 0)
        self.assertTrue((self.releases / "v0.1.0" / "get-echo.py").is_file())
        upload = json.loads(self.log.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(upload[:3], ["release", "upload", "v0.1.0"])
        self.assertEqual([Path(x).name for x in upload[3:]], ["get-echo.py"])

    def test_a_failed_lookup_is_not_a_missing_release(self):
        self.tag("0.1.0")
        with environ({"FAKE_GH_FAIL": "1"}):
            with self.assertRaisesRegex(EchoError, "cannot read GitHub Release v0.1.0: gh is down"):
                self.release()
        self.assertFalse(self.on_origin("v0.1.0"))
        self.assertFalse(any(a == ["release", "create"] for a in self.gh_calls()))
        for said in ("Get https://api.github.com/repos/x/y/releases/tags/v0.1.0: dial tcp: lookup: no such host",
                     "HTTP 404: Not Found (https://api.github.com/repos/x/y/releases/tags/v0.1.0)",
                     "proxy error: release not found in cache (HTTP 503)"):
            with environ({"FAKE_GH_VIEW_ERROR": said}):
                with self.assertRaisesRegex(EchoError, "cannot read GitHub Release v0.1.0"):
                    self.release()
        self.assertFalse(self.on_origin("v0.1.0"))
        self.assertFalse(any(a == ["release", "create"] for a in self.gh_calls()))

    def test_artifact_zipping_is_identical_across_platforms(self):
        artifact = self.p.root / "core"
        data = release.pack(artifact)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            names = [i.filename for i in infos]
            self.assertEqual(names, sorted(names))
            self.assertTrue(all(i.create_system == 3 for i in infos), [i.create_system for i in infos])
        self.assertEqual(data, release.pack(artifact))

    def test_no_tag_or_no_yes_nothing_is_published(self):
        with self.assertRaisesRegex(EchoError, "no version tag in HEAD: a version is made by `versions make`"):
            self.release()
        with self.assertRaisesRegex(EchoError, "no version tag v9.9.9"):
            self.release("9.9.9")
        self.tag("0.1.0")
        with self.assertRaisesRegex(EchoError, "nothing was done"):
            self.release(confirm=lambda lines: False)
        self.assertFalse(self.on_origin("v0.1.0"))
        self.assertNotIn(["release", "create"], self.gh_calls())

    def test_without_a_key_its_signature_or_the_owner_nothing_is_published(self):
        self.tag("0.1.0")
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
        self.assertFalse(self.on_origin("v0.1.0"))

    def test_the_tree_runs_its_own_installer(self):
        r = subprocess.run([sys.executable, str(self.p.root / "core/src/client.py"), "--from", str(self.p.root),
                            "echo-install", "--help"], cwd=self.p.root, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("echo-install import", r.stdout)

    def test_get_echo_puts_the_release_on_a_new_machine(self):
        self.tag("0.1.0")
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
        self.tag("0.1.0")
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


class RepoPublishTests(TestCase):
    """A test project standing in for the echo repo: its local unit contributes versions:published with the repo's
    own handler; `versions make` on staging publishes the tagged version through the tree's core."""

    def setUp(self):
        self.tmp = self.temp_root()
        self.key = self.tmp / "key"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "echo", "-f", str(self.key)], check=True)
        self.signers = "echo-release " + self.key.with_suffix(".pub").read_text().strip() + "\n"
        (self.tmp / "gh.py").write_text(FAKE_GH, encoding="utf-8")
        self.releases = self.tmp / "releases"
        self.releases.mkdir()
        self.log = self.tmp / "gh.log"
        self.envlog = self.tmp / "gh-env.log"
        self.enterContext(environ({"ECHO_GH": str(self.tmp / "gh.py"), "FAKE_GH_LOG": str(self.log),
                                   "FAKE_GH_RELEASES": str(self.releases)}))
        self.p = p = self.project(units=["pr", "versions"])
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
        local = Path(__file__).resolve().parents[2] / "_echo" / "local" / "src" / "repo.py"
        p.write("_echo/local/src/repo.py", local.read_text(encoding="utf-8"))
        p.write("_echo/local/unit.json", json.dumps({
            "name": "local", "description": "the echo repo's local unit.", "api": 1,
            "requires": {"pr": ">=1", "versions": ">=1"},
            "contrib": {"versions:published": [{"id": "release", "run": "repo:publish"}]},
            "configure": {"pr": {"staging": "main", "gh_user": "echo-bot"}, "versions": {"scheme": "semver"}}},
            indent=1))
        self.commit("echo source")
        self.origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        p.git("remote", "add", "origin", str(self.origin))
        p.git("push", "-q", "origin", "main")

    def commit(self, message):
        self.p.git("add", "-A")
        self.p.git("commit", "-q", "--allow-empty", "-m", message)

    def repo_env(self, **extra):
        return {"ECHO_GH": str(self.tmp / "gh.py"), "FAKE_GH_LOG": str(self.log),
                "FAKE_GH_RELEASES": str(self.releases), **extra}

    def on_origin(self, tag):
        return subprocess.run(["git", "-C", str(self.origin), "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}"],
                              capture_output=True, text=True).stdout.strip()

    def gh_entries(self):
        if not self.envlog.exists():
            return []
        return [json.loads(x) for x in self.envlog.read_text(encoding="utf-8").splitlines()]

    def release_actions(self):
        return [e["args"] for e in self.gh_entries() if e["args"][:1] == ["release"]]

    def add_env_probe(self):
        """A local versions:published handler that runs after repo:publish in the same process and records whether
        ECHO_OWNER or the publication consent stayed in its environment."""
        self.p.write("_echo/local/src/probe.py",
                     "import json, os\n\n"
                     "def record(api, payload):\n"
                     "    keys = ('ECHO_OWNER', 'ECHO_RELEASE_CONSENT')\n"
                     "    (api.project.root / 'probe.json').write_text(json.dumps({k: os.environ.get(k) for k in keys}),\n"
                     "                                               encoding='utf-8')\n")
        doc = self.p.local_doc()
        doc["contrib"]["versions:published"].append({"id": "zprobe", "run": "probe:record"})
        self.p.write("_echo/local/unit.json", json.dumps(doc, indent=1))
        self.commit("probe")

    def test_versions_make_publishes_the_version_with_every_asset(self):
        self.add_env_probe()
        with environ({"ECHO_OWNER": None}):
            r = self.p.run("versions", "make", "--bump", "minor", env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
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
        entries = self.gh_entries()
        self.assertIn(["auth", "token", "-u", "echo-bot"], [e["args"] for e in entries])
        actions = self.release_actions()
        self.assertTrue(any(a[:2] == ["release", "create"] for a in actions), actions)
        gh = [e for e in entries if e["args"][:1] == ["release"]]
        self.assertTrue(all(e["token"] == "token-echo-bot" for e in gh), gh)
        self.assertTrue(all(e["owner"] is None and e["consent"] is None for e in entries), entries)
        probe = json.loads((self.p.root / "probe.json").read_text(encoding="utf-8"))
        self.assertEqual(probe, {"ECHO_OWNER": None, "ECHO_RELEASE_CONSENT": None})

    def test_published_already_succeeds_and_missing_assets_are_uploaded(self):
        env = self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog))
        r = self.p.run("versions", "make", "--bump", "minor", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = self.p.git("rev-parse", "HEAD")
        before = self.release_actions()
        self.assertFalse(any(a[:2] == ["release", "upload"] for a in before), before)
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("published already", r.stdout + r.stderr)
        after = self.release_actions()
        self.assertEqual([a[:2] for a in after if a[:2] != ["release", "view"]],
                         [a[:2] for a in before if a[:2] != ["release", "view"]])
        (self.releases / "v0.1.0" / "get-echo.py").unlink()
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.releases / "v0.1.0" / "get-echo.py").is_file())
        actions = self.release_actions()
        self.assertEqual(actions[-1][:3], ["release", "upload", "v0.1.0"])
        self.assertNotIn("--clobber", actions[-1])
        self.assertEqual([Path(x).name for x in actions[-1][3:]], ["get-echo.py"])
        self.assertEqual(sum(1 for a in actions if a[:2] == ["release", "create"]),
                         sum(1 for a in before if a[:2] == ["release", "create"]))

    def test_a_plain_release_is_still_refused_without_a_terminal_or_echo_owner(self):
        r = self.p.run("versions", "make", "--bump", "minor", env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        before = self.release_actions()
        with environ({"ECHO_OWNER": None}):
            r = self.p.run("release", "0.1.0", env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 1)
        self.assertIn("only the owner makes this change", r.stderr)
        after = self.release_actions()
        self.assertEqual([a[:2] for a in after if a[:2] != ["release", "view"]],
                         [a[:2] for a in before if a[:2] != ["release", "view"]])

    def test_a_gh_failure_keeps_its_cause_without_the_token(self):
        r = self.p.run("versions", "make", "--bump", "minor",
                       env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog), FAKE_GH_FAIL="1", FAKE_GH_LEAK="1"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("versions:published failed", r.stderr)
        self.assertIn("gh is down", r.stderr)
        self.assertIn("token=***", r.stderr)
        self.assertNotIn("token-echo-bot", r.stderr)
        self.assertEqual(self.on_origin("v0.1.0"), self.p.git("rev-parse", "HEAD"))

    def test_no_release_key_fails_the_handler_with_its_cause(self):
        (self.p.home / "settings.json").write_text("{}", encoding="utf-8")
        r = self.p.run("versions", "make", "--bump", "minor", env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 1)
        self.assertIn("versions:published failed", r.stderr)
        self.assertIn("no release key", r.stderr)
        self.assertNotIn("token-echo-bot", r.stderr)
        self.assertFalse((self.releases / "v0.1.0").exists())

    def test_a_refused_push_fails_the_handler_with_its_cause_and_no_token(self):
        head = self.p.git("rev-parse", "HEAD")
        self.p.git("tag", "v0.1.0", head)
        self.p.git("remote", "set-url", "--push", "origin", str(self.tmp / "missing.git"))
        r = self.p.run("versions", "publish", "0.1.0", head, env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 1)
        self.assertIn("versions:published failed", r.stderr)
        self.assertIn("the push of v0.1.0 failed", r.stderr)
        self.assertNotIn("token-echo-bot", r.stderr)
        self.assertFalse((self.releases / "v0.1.0").exists())

    def test_a_caller_core_older_than_the_tree_still_publishes(self):
        pinned = next((self.p.home / "store" / "core").iterdir()) / "py" / "echo" / "release.py"
        pinned.chmod(0o666)
        pinned.write_text("raise RuntimeError('the pinned old core must not run release')\n", encoding="utf-8")
        r = self.p.run("versions", "make", "--bump", "minor", env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.releases / "v0.1.0" / "manifest.json").is_file())

    def test_a_remote_tag_at_another_commit_is_refused(self):
        head = self.p.git("rev-parse", "HEAD")
        self.p.git("commit", "-q", "--allow-empty", "-m", "another release")
        other = self.p.git("rev-parse", "HEAD")
        self.p.git("tag", "-a", "v0.1.0", "-m", "remote release", other)
        self.p.git("push", "-q", "origin", "refs/tags/v0.1.0")
        self.p.git("reset", "-q", "--hard", head)
        self.p.git("tag", "-d", "v0.1.0")
        self.p.git("tag", "v0.1.0", head)
        r = self.p.run("versions", "publish", "0.1.0", head, env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"origin has v0.1.0 at {other[:12]}, not {head[:12]}", r.stderr)
        self.assertFalse((self.releases / "v0.1.0").exists())
        self.assertFalse(any(a[:2] in (["release", "create"], ["release", "upload"]) for a in self.release_actions()))

    def test_a_client_startup_failure_is_not_published_already(self):
        head = self.p.git("rev-parse", "HEAD")
        self.p.git("tag", "v0.1.0", head)
        self.p.write("core/src/client.py", "import sys\nprint('echo: not in a git worktree', file=sys.stderr)\n"
                                           "sys.exit(3)\n")
        r = self.p.run("versions", "publish", "0.1.0", head, env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 1)
        self.assertIn("versions:published failed", r.stderr)
        self.assertIn("not in a git worktree", r.stderr)

    def test_a_non_version_never_dispatches_release_check(self):
        r = self.p.run("versions", "publish", "check", "HEAD", env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not a release version X.Y.Z", r.stderr)
        self.assertNotIn("vcheck published", r.stdout + r.stderr)
        self.assertFalse((self.releases / "vcheck").exists())

    def test_the_manual_release_command_does_not_take_the_publish_shortcut(self):
        head = self.p.git("rev-parse", "HEAD")
        self.p.git("tag", "v0.1.0", head)
        with environ({"ECHO_OWNER": None}):
            r = self.p.run("release", "publish", "0.1.0", head, env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog)))
        self.assertEqual(r.returncode, 1)
        self.assertIn("only the owner makes this change", r.stderr)
        self.assertFalse((self.releases / "v0.1.0").exists())
        r = self.p.run("release", "publish", "0.1.0", head,
                       env=self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog), ECHO_OWNER="1"))
        self.assertEqual(r.returncode, 1)
        self.assertFalse((self.releases / "v0.1.0").exists())
        self.assertFalse(any(a[:2] in (["release", "create"], ["release", "upload"])
                             for a in self.release_actions()))

    def test_a_draft_is_filled_and_published(self):
        env = self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog))
        r = self.p.run("versions", "make", "--bump", "minor", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = self.p.git("rev-parse", "HEAD")
        draft = self.releases / "v0.1.0.draft"
        draft.write_text("", encoding="utf-8")
        before = len(self.release_actions())
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(draft.exists())
        actions = self.release_actions()[before:]
        self.assertEqual(actions[-1][:4], ["release", "edit", "v0.1.0", "--draft=false"])
        self.assertFalse(any(a[:2] in (["release", "create"], ["release", "upload"]) for a in actions))
        draft.write_text("", encoding="utf-8")
        (self.releases / "v0.1.0" / "get-echo.py").unlink()
        before = len(self.release_actions())
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(draft.exists())
        self.assertTrue((self.releases / "v0.1.0" / "get-echo.py").is_file())
        actions = self.release_actions()[before:]
        self.assertEqual([a[:2] for a in actions if a[:2] != ["release", "view"]],
                         [["release", "upload"], ["release", "edit"]])
        self.assertEqual([Path(x).name for x in actions[-2][3:]], ["get-echo.py"])

    def test_a_draft_publication_failure_is_propagated(self):
        env = self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog))
        r = self.p.run("versions", "make", "--bump", "minor", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = self.p.git("rev-parse", "HEAD")
        draft = self.releases / "v0.1.0.draft"
        draft.write_text("", encoding="utf-8")
        r = self.p.run("versions", "publish", "0.1.0", head,
                       env={**env, "FAKE_GH_EDIT_ERROR": "draft edit timed out"})
        self.assertEqual(r.returncode, 1)
        self.assertIn("versions:published failed", r.stderr)
        self.assertIn("draft edit timed out", r.stderr)
        self.assertTrue(draft.exists())

    def test_a_failed_placeholder_is_replaced_selectively(self):
        env = self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog))
        r = self.p.run("versions", "make", "--bump", "minor", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = self.p.git("rev-parse", "HEAD")
        release_dir = self.releases / "v0.1.0"
        untouched = {p.name: p.read_bytes() for p in release_dir.iterdir() if p.name != "get-echo.py"}
        (release_dir / "get-echo.py").write_bytes(b"")
        before = len(self.release_actions())
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertGreater((release_dir / "get-echo.py").stat().st_size, 0)
        self.assertEqual({p.name: p.read_bytes() for p in release_dir.iterdir() if p.name != "get-echo.py"},
                         untouched)
        actions = self.release_actions()[before:]
        uploads = [a for a in actions if a[:2] == ["release", "upload"]]
        self.assertEqual(len(uploads), 1, actions)
        self.assertIn("--clobber", uploads[0])
        self.assertEqual([Path(x).name for x in uploads[0][4:]], ["get-echo.py"])

    def test_missing_files_and_placeholders_are_uploaded_separately(self):
        env = self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog))
        r = self.p.run("versions", "make", "--bump", "minor", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = self.p.git("rev-parse", "HEAD")
        release_dir = self.releases / "v0.1.0"
        core_zip = next(release_dir.glob("core-*.zip"))
        (release_dir / "get-echo.py").unlink()
        core_zip.write_bytes(b"")
        before = len(self.release_actions())
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((release_dir / "get-echo.py").is_file())
        self.assertGreater(core_zip.stat().st_size, 0)
        actions = self.release_actions()[before:]
        uploads = [a for a in actions if a[:2] == ["release", "upload"]]
        self.assertEqual(len(uploads), 2, actions)
        plain = next(a for a in uploads if "--clobber" not in a)
        clobber = next(a for a in uploads if "--clobber" in a)
        self.assertEqual([Path(x).name for x in plain[3:]], ["get-echo.py"])
        self.assertEqual([Path(x).name for x in clobber[4:]], [core_zip.name])

    def test_a_retained_asset_mismatch_stops_publication(self):
        env = self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog))
        r = self.p.run("versions", "make", "--bump", "minor", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = self.p.git("rev-parse", "HEAD")
        release_dir = self.releases / "v0.1.0"
        manifest = (release_dir / "manifest.json").read_bytes()
        sig = release_dir / "manifest.json.sig"
        saved_sig = sig.read_bytes()
        (release_dir / "manifest.json").write_text('{"made": "up"}\n', encoding="utf-8", newline="\n")
        sig.unlink()
        (self.releases / "v0.1.0.draft").write_text("", encoding="utf-8")
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("retained asset manifest.json of v0.1.0 does not match", r.stderr)
        self.assertFalse(sig.exists())
        self.assertTrue((self.releases / "v0.1.0.draft").exists())
        (release_dir / "manifest.json").write_bytes(manifest)
        sig.write_bytes(saved_sig)
        core_zip = next(release_dir.glob("core-*.zip"))
        core_zip.write_bytes(core_zip.read_bytes() + b"x")
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn(f"retained asset {core_zip.name} of v0.1.0 does not match", r.stderr)
        self.assertTrue((self.releases / "v0.1.0.draft").exists())

    def test_gh_release_commands_use_the_origin_repository(self):
        self.p.git("remote", "set-url", "origin", "https://github.com/owner/echo.git")
        gh = release.Gh(self.p.root)
        with environ({"GH_REPO": "other/fork", "FAKE_GH_ENV_LOG": str(self.envlog)}):
            gh("release", "view", "v0.1.0", "--json", "assets,isDraft")
        calls = [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(calls[-1][:3], ["release", "view", "v0.1.0"])
        self.assertEqual(calls[-1][3:5], ["--repo", "owner/echo"])
        entries = self.gh_entries()
        self.assertIsNone(entries[-1]["repo_env"])

    def test_a_login_failure_hides_raw_credential_output(self):
        r = self.p.run("versions", "make", "--bump", "minor",
                       env=self.repo_env(FAKE_GH_NO_AUTH="1", FAKE_GH_NO_AUTH_OUT="standin-secret-xyz"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("versions:published failed", r.stderr)
        self.assertIn("gh: account echo-bot", r.stderr)
        self.assertIn("not logged in", r.stderr)
        self.assertNotIn("standin-secret-xyz", r.stdout + r.stderr)
        self.assertFalse((self.releases / "v0.1.0").exists())

    def test_retained_assets_are_checked_by_download_without_digests(self):
        env = self.repo_env(FAKE_GH_ENV_LOG=str(self.envlog), FAKE_GH_NO_DIGEST="1")
        r = self.p.run("versions", "make", "--bump", "minor", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head = self.p.git("rev-parse", "HEAD")
        (self.releases / "v0.1.0" / "get-echo.py").unlink()
        r = self.p.run("versions", "publish", "0.1.0", head, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.releases / "v0.1.0" / "get-echo.py").is_file())
        self.assertTrue(any(a[:2] == ["release", "download"] for a in self.release_actions()))
