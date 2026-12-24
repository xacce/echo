"""Projects using the v3.3.1 analysis contract upgrade through echo-install use."""
import json
import shutil
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

from echo import build, install, sets, trees
from echo.testkit import STAND_COMMANDS, STAND_PY, TestCase, environ, module, stand_registry
from test_analysis import BLOCKED, CODE, FAKE_AGENT, FAKE_GH

REPO = Path(__file__).resolve().parents[3]
BUILTIN = "analysis:analysis-profiles/defensive-checks"


class UpgradeTest(TestCase):
    tags = ("cpu-low", "disk-mid")

    def test_analysis_upgrade(self):
        tmp = self.temp_root()
        tree = trees.archive(REPO, "v3.3.1", tmp / "old")
        store = tmp / "store"
        units = trees.discover(tree)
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
        old = sets.document(list(needed.values())), store
        current = self.project(units=["analysis", "base"])
        offered = json.loads(current.set_path.read_text(encoding="utf-8"))
        schema = tree / "bundles/analysis/analysis-profiles/defensive-checks.json"
        original = json.loads(schema.read_text(encoding="utf-8"))
        gh = tmp / "gh.py"
        gh.write_text(FAKE_GH, encoding="utf-8")

        for disabled in (False, True):
            with self.subTest(disabled=disabled):
                cfg = {"models": [{"model_tag": "review"}], "parallel": 1, "retries": 0,
                       "max_lines": 100,
                       "analyses": [{"name": "custom", "profile": "mine", "paths": ["src"], "block": ["A"],
                                     "exclude": ["src/gen"], "notes": "own notes"}]}
                local = {"requires": {"analysis": ">=2", "base": ">=1"}, "commands": STAND_COMMANDS,
                         "configure": {"analysis": cfg}}
                files = {"src/a.cs": CODE, "_echo/local/src/stand.py": STAND_PY,
                         "_echo/local/stand/agent.py": FAKE_AGENT,
                         "_echo/local/analysis-profiles/mine.md": "# Project review",
                         "_echo/local/analysis-profiles/mine.json": json.dumps(original)}
                if disabled:
                    local["disable"] = ["analysis:gate", BUILTIN + ".md", BUILTIN + ".json"]
                else:
                    local["override"] = {}
                    for source in (schema, schema.with_suffix(".md")):
                        replacement = "overrides/analysis-profiles/" + source.name
                        local["override"][BUILTIN + source.suffix] = {
                            "file": replacement, "base": build.sha(build.content(source))}
                        files["_echo/local/" + replacement] = (
                            json.dumps({**original, "kinds": ["CUSTOM"]}) if source == schema else "# Custom prompt")
                p = self.project(under=old, local=local, files=files)
                stand_registry(p, {"review": "local stand agent"})
                self.ok(p.run("check"))
                # Supply the built artifacts locally in place of downloading a release.
                shutil.copytree(current.home / "store", p.home / "store", dirs_exist_ok=True)
                installer = install.Installer(p.home, confirm=lambda lines: True)
                with patch.object(installer, "resolve", return_value=offered):
                    installer.use(p.root, {"release": "0.0.0"})
                self.assertEqual("", p.git("status", "--porcelain", "--", "_echo/local"))
                self.ok(p.run("check"))
                profiles = self.ok(p.run("analysis", "profiles")).split()
                self.assertEqual(["mine"] if disabled else ["defensive-checks", "mine"], profiles)
                if not disabled:
                    p.set_path = installer.store / "sets" / (sets.set_hash(trees.read_pin(p.root)) + ".json")
                    prompt, actual = module("analysis.analysis").find_profile(p.api("analysis"), "defensive-checks")
                    self.assertEqual("# Custom prompt", prompt.read_text(encoding="utf-8"))
                    self.assertEqual(["CUSTOM"], actual["kinds"])
                self.assertIn("custom: problems=2", self.ok(p.run("analysis", "run")))
                with environ({"ECHO_HOME": str(p.home)}):  # Git hooks installed by use
                    self.check_gate(p, gh, disabled)

    def ok(self, result):
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertNotIn("deprecat", (result.stdout + result.stderr).lower())  # a word in the files, no nagging
        return result.stdout

    def check_gate(self, p, gh, disabled):
        origin = p.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        p.git("remote", "add", "origin", str(origin))
        p.git("add", "-A")
        p.git("commit", "-q", "--allow-empty", "-m", "upgrade")
        p.git("push", "-q", "-u", "origin", "main")
        p.git("remote", "set-head", "origin", "main")
        p.git("checkout", "-q", "-b", "task/x")

        def open_change(code):
            p.write("src/a.cs", code)
            p.git("commit", "-qam", "change")
            return p.run("pr", "open", "--title", "t", env={"ECHO_GH": str(gh)})

        result = open_change(BLOCKED)
        if not disabled:
            self.assertEqual(1, result.returncode, result.stdout + result.stderr)
            self.assertIn("src/a.cs:5: A SILENT-RETURN", result.stderr)
            result = open_change(CODE.replace("return 1;", "return 2;"))
        self.assertIn("https://example.test/pr/1", self.ok(result))
