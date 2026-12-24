"""A project on the last release (v3.3.1) moves to the limit units that are also gates, with no edit by hand."""
import json
import shutil
import time
from pathlib import Path
from unittest.mock import patch

from echo import build, install, sets, trees
from echo.testkit import TestCase, environ

REPO = Path(__file__).resolve().parents[3]
LAST = "v3.3.1"
UNITS = ["file-limits", "rust-limits", "dotnet-limits", "unity-limits"]
DISABLED = "dotnet-limits:max-project-lines-commit"
# One override in every unit: each pins the shipped check it replaces by that file's hash.
OVERRIDDEN = {"file-limits:max-file-lines-commit": "file-limits", "rust-limits:max-crate-lines-commit": "rust-limits",
              "dotnet-limits:max-project-lines": "dotnet-limits", "unity-limits:max-assembly-lines": "unity-limits"}
MINE = '''
def run(api, payload):
    if (api.project.root / "big.cs").read_text(encoding="utf-8").count("\\n") > 1:
        raise api.Refuse("the project's own rule")
'''
CONFIGURE = {"file-limits": {"max_lines": 10, "extensions": [".cs", ".rs"]}, "rust-limits": {"max_lines": 15},
             "dotnet-limits": {"max_lines": 15}, "unity-limits": {"max_lines": 15}}
MANIFESTS = {"crate/Cargo.toml": "[package]\n", "app/App.csproj": "<Project/>\n",
             "Game/Assets/Core/Core.asmdef": '{"name": "Game.Core"}\n'}
# Every file alone is inside the file limit but big.cs; every pair is over its crate's, project's or assembly's.
SOURCES = {"big.cs": 12, "crate/src/a.rs": 8, "crate/src/b.rs": 8, "app/A.cs": 8, "app/B.cs": 8,
           "Game/Assets/Core/A.cs": 8, "Game/Assets/Core/B.cs": 8}


class LimitsUpgradeTest(TestCase):
    tags = ("cpu-low", "disk-mid")

    def old_release(self):
        tmp = self.temp_root()
        tree = trees.archive(REPO, LAST, tmp / "old")
        store = tmp / "store"
        units = trees.discover(tree)
        needed = {n: units[n] for n in sets.closure(units, UNITS)}
        # Windows can briefly lock a newly written artifact during the atomic rename.
        for attempt in range(3):
            try:
                trees.build_units(needed, units, store, "release:3.3.1")
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.1)
        return tree, (sets.document(list(needed.values())), store)

    def answers(self, p) -> dict:
        """What `echo check` and the commit hook say about the grown sources, staged; the sources are put back."""
        for path, lines in SOURCES.items():
            p.write(path, "x\n" * lines)
        p.git("add", *SOURCES)
        said = {}
        for name, argv in (("check", ("check",)), ("commit", ("git-hook", "pre-commit"))):
            r = p.run(*argv)
            said[name] = (r.returncode, r.stdout, r.stderr)
        p.git("checkout", "-q", "HEAD", "--", *SOURCES)
        return said

    def test_the_limits_move_to_gates_with_no_edits(self):
        tree, old = self.old_release()
        override = {}
        for cid, unit in OVERRIDDEN.items():
            override[cid] = {"run": "mine:run", "base": build.sha(build.content(tree / "bundles" / unit / "src" / "check.py"))}
        p = self.project(under=old, local={"requires": dict.fromkeys(UNITS, ">=1"), "configure": CONFIGURE,
                                           "disable": [DISABLED], "override": override},
                         files={**MANIFESTS, **dict.fromkeys(SOURCES, "x\n"), "_echo/local/src/mine.py": MINE})
        before = self.answers(p)
        self.assertEqual([2, 2], [before[n][0] for n in ("check", "commit")], before)
        current = self.project(units=UNITS)
        offered = json.loads(current.set_path.read_text(encoding="utf-8"))
        # Supply the built artifacts locally in place of downloading a release.
        shutil.copytree(current.home / "store", p.home / "store", dirs_exist_ok=True)
        installer = install.Installer(p.home, confirm=lambda lines: True)
        with patch.object(installer, "resolve", return_value=offered):
            installer.use(p.root, {"release": "0.0.0"})

        self.assertEqual("", p.git("status", "--porcelain", "--", "_echo/local"))
        self.assertLessEqual({"gates", "script-gates"}, set(trees.read_pin(p.root)["units"]))
        with environ({"ECHO_HOME": str(p.home)}):  # git hooks installed by use
            self.assertEqual(before, self.answers(p))

        for path, lines in SOURCES.items():
            p.write(path, "x\n" * lines)
        out = p.tmp / "out"
        r = p.run("gates", "run", "--all", "--out", str(out))
        self.assertEqual(10, r.returncode, r.stdout + r.stderr)
        doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([("max-assembly-lines", "Game/Assets/Core/Core.asmdef"), ("max-crate-lines", "crate/Cargo.toml"),
                          ("max-file-lines", "big.cs"), ("max-project-lines", "app/App.csproj")],
                         sorted((v["validator"], v["path"]) for v in doc["violations"]))
