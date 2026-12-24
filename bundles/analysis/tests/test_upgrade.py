"""Projects on the v3.3.1 analysis upgrade through echo-install use with no edit: what `analysis` and the gate of
`pr open` print, write and exit with is byte for byte what it was."""
import json
import re
import shutil
import subprocess
import sys
import time
from unittest.mock import patch

from echo import build, install, sets, trees
from echo.testkit import (STAND_COMMANDS, STAND_PY, TestCase, cleanup_temp_root, environ, module, stand_registry,
                          temp_root)
from test_analysis import BLOCKED, CODE, FAKE_AGENT, FAKE_GH, UNIT

REPO = UNIT.parents[1]
BUILTIN = "analysis:analysis-profiles/defensive-checks"
PROFILE = "defensive-checks"
# The time in the name of a run's folder is all that may differ between two runs of one command.
RUN_TIME = re.compile(rb"\d{8}-\d{6}(-\d+)?")


class UpgradeTest(TestCase):
    tags = ("cpu-low", "disk-mid")

    @classmethod
    def setUpClass(cls):
        tmp = temp_root()
        cls.addClassCleanup(cleanup_temp_root, tmp)
        cls.tree = trees.archive(REPO, "v3.3.1", tmp / "old")
        store = tmp / "store"
        units = trees.discover(cls.tree)
        needed = {n: units[n] for n in sets.closure(units, ["analysis", "base"])}
        # Windows can briefly lock a newly written artifact during the atomic rename.
        for attempt in range(3):
            try:
                trees.build_units(needed, units, store, "release:3.3.1")
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) != 5 or attempt == 2:
                    raise
                time.sleep(0.1)
        cls.old = sets.document(list(needed.values())), store
        cls.schema = cls.tree / "bundles/analysis/analysis-profiles/defensive-checks.json"
        cls.original = json.loads(cls.schema.read_text(encoding="utf-8"))

    def test_own_profile_and_settings(self):
        self.upgrade()

    def test_disabled_gate(self):
        self.upgrade(refuses=False, local={"disable": ["analysis:gate"]})

    def test_disabled_builtin_profile(self):
        self.upgrade(builtin=False, local={"disable": [BUILTIN + ".md", BUILTIN + ".json"]})

    def test_overridden_builtin_profile(self):
        guidance = {"SILENT-RETURN": "the project's own guidance"}
        texts = {".md": "# Custom prompt", ".json": json.dumps({**self.original, "guidance": guidance})}
        override, files = {}, {}
        for suffix, text in texts.items():
            source = self.schema.with_suffix(suffix)
            replacement = "overrides/analysis-profiles/" + source.name
            override[BUILTIN + suffix] = {"file": replacement, "base": build.sha(build.content(source))}
            files["_echo/local/" + replacement] = text
        p, seen = self.upgrade(local={"override": override}, files=files)
        self.assertIn(b"SILENT-RETURN: the project's own guidance", seen["pr refused"][2])
        prompt, profile = module("analysis.analysis").find_profile(p.api("analysis"), PROFILE)
        self.assertEqual("# Custom prompt", prompt.read_text(encoding="utf-8"))
        self.assertEqual(guidance, profile["guidance"])

    def upgrade(self, *, local=None, files=None, builtin=True, refuses=True):
        """A project on v3.3.1 with its own profile and settings: everything it sees, before and after the move."""
        analyses = [{"name": "custom", "profile": "mine", "paths": ["src"], "block": ["A"], "exclude": ["src/gen"],
                     "notes": "own notes"}]
        if builtin:
            analyses.append({"profile": PROFILE, "paths": ["src"]})
        cfg = {"models": [{"model_tag": "review"}], "parallel": 1, "retries": 0, "max_lines": 100,
               "analyses": analyses}
        current = self.project(units=["analysis", "base"])
        p = self.project(under=self.old, local={
            "requires": {"analysis": ">=2", "base": ">=1"}, "commands": STAND_COMMANDS,
            "configure": {"analysis": cfg}, **(local or {})},
            files={"src/a.cs": CODE, "src/gen/g.cs": CODE, "_echo/local/src/stand.py": STAND_PY,
                   "_echo/local/stand/agent.py": FAKE_AGENT,
                   "_echo/local/analysis-profiles/mine.md": "# Project review",
                   "_echo/local/analysis-profiles/mine.json": json.dumps(self.original), **(files or {})})
        stand_registry(p, {"review": "local stand agent"})
        self.gh = p.tmp / "gh.py"
        self.gh.write_text(FAKE_GH, encoding="utf-8")
        self.origin(p)
        before = self.observe(p, builtin, refuses)
        old_pin = trees.read_pin(p.root)["units"]["analysis"]["hash"]

        # Supply the built artifacts locally in place of downloading a release.
        shutil.copytree(current.home / "store", p.home / "store", dirs_exist_ok=True)
        installer = install.Installer(p.home, confirm=lambda lines: True)
        offered = json.loads(current.set_path.read_text(encoding="utf-8"))
        with patch.object(installer, "resolve", return_value=offered):
            installer.use(p.root, {"release": "0.0.0"})
        self.assertEqual("", p.git("status", "--porcelain", "--", "_echo/local"))
        self.assertNotEqual(old_pin, trees.read_pin(p.root)["units"]["analysis"]["hash"])  # it did move
        p.set_path = installer.store / "sets" / (sets.set_hash(trees.read_pin(p.root)) + ".json")
        with environ({"ECHO_HOME": str(p.home)}):  # Git hooks installed by use
            p.git("add", "-A")
            p.git("commit", "-q", "--allow-empty", "-m", "upgrade")
            p.git("push", "-q", "origin", "main")
            after = self.observe(p, builtin, refuses)
        self.assertEqual(list(before), list(after))
        self.assertIn("custom/report.md", after["run"][3])
        for name in before:
            self.assertEqual(before[name], after[name], name)
        check = p.run("check")
        self.assertEqual(0, check.returncode, check.stdout + check.stderr)
        self.assertNotIn("deprecat", (check.stdout + check.stderr).lower())  # a word in the files, no nagging
        return p, after

    def origin(self, p):
        origin = p.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        p.git("remote", "add", "origin", str(origin))
        p.git("push", "-q", "-u", "origin", "main")
        p.git("remote", "set-head", "origin", "main")

    def observe(self, p, builtin, refuses) -> dict:
        """name -> (exit code, stdout, stderr, the files written), as bytes."""
        seen = {}
        out = p.tmp / "out"

        def run(name, *argv, code=0, **env):
            shutil.rmtree(out, ignore_errors=True)
            r = subprocess.run([sys.executable, str(p.root / "_echo" / "client" / "echo.py"), *argv], cwd=p.root,
                               capture_output=True, env=p.env(ECHO_GH=str(self.gh), **env))
            self.assertEqual(code, r.returncode, (name, r.stdout, r.stderr))
            written = {f.relative_to(out).as_posix(): f.read_bytes() for f in sorted(out.rglob("*"))
                       if f.name in ("report.md", "merged.jsonl", "units.json")}
            seen[name] = (r.returncode, RUN_TIME.sub(b"TIME", r.stdout), RUN_TIME.sub(b"TIME", r.stderr), written)

        run("profiles", "analysis", "profiles")
        run("split", "analysis", "split", "--paths", "src")
        run("run", "analysis", "run", "--out", str(out))
        run("run only", "analysis", "run", "--only", "custom", "--changed-from", "HEAD", "--out", str(out))
        flaky = p.tmp / "flaky"
        flaky.unlink(missing_ok=True)
        run("run not trusted", "analysis", "run", "--only", "custom", "--out", str(out), code=1,
            FAKE_FLAKY=str(flaky))
        answer = p.tmp / "answer.jsonl"
        answer.write_text("garbage\n", encoding="utf-8")
        run("merge rejected", "analysis", "merge", "--profile", "mine", "--out", str(out), str(answer), code=1)
        run("merge builtin", "analysis", "merge", "--profile", PROFILE, "--out", str(out), str(answer), code=1)
        run("unknown profile", "analysis", "merge", "--profile", "nope", "--out", str(out), str(answer), code=1)

        p.git("checkout", "-q", "-b", "task/x")

        def open_change(name, text, code):
            p.write("src/a.cs", text)
            p.git("commit", "-qam", "change")
            run(name, "pr", "open", "--title", "t", code=code)

        open_change("pr refused" if refuses else "pr not gated", BLOCKED, 1 if refuses else 0)
        if refuses:
            self.assertIn(b"src/a.cs:5: A SILENT-RETURN", seen["pr refused"][2])
            open_change("pr passed", CODE.replace("return 1;", "return 2;"), 0)
        self.assertIn(b"https://example.test/pr/1", seen["pr passed" if refuses else "pr not gated"][1])
        p.git("checkout", "-q", "main")
        p.git("branch", "-q", "-D", "task/x")
        p.git("push", "-q", "origin", "--delete", "task/x")
        return seen
