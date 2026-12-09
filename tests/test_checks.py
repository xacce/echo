import subprocess
import sys
import unittest
from pathlib import Path

from tests.helpers import copy_of, git, make_git_dir, tags, template_of

BUNDLES = Path(__file__).resolve().parent.parent / "bundles"
FILE_LINES = BUNDLES / "file-limits/files/checks/max_file_lines.py"
UNITY = BUNDLES / "unity-limits/files/checks/max_assembly_lines_unity.py"
CSPROJ = BUNDLES / "dotnet-limits/files/checks/max_assembly_lines_csproj.py"
RUST = BUNDLES / "rust-limits/files/checks/max_crate_lines_rust.py"


class ChecksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = template_of(cls, make_git_dir)

    def setUp(self):
        self.root = copy_of(self, self.template)

    def put(self, path: str, lines: int = 0, text: str | None = None, stage=True) -> None:
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text if text is not None else "x\n" * lines, encoding="utf-8")
        if stage:
            git(self.root, "add", path)

    def run_check(self, script: Path, *args: str) -> tuple[int, str]:
        r = subprocess.run([sys.executable, str(script), *args], cwd=self.root, capture_output=True, text=True)
        return r.returncode, r.stdout.strip()

    def check(self, script: Path, *args: str) -> tuple[int, str]:
        """The violation lines, without the guidance under them."""
        rc, out = self.run_check(script, *args)
        return rc, out.split("\n\n")[0]

    @tags("fast")
    def test_guidance_once_under_the_violations(self):
        self.put("a.cs", 11)
        self.put("b.cs", 11)
        rc, out = self.run_check(FILE_LINES, "10")
        facts, guidance = out.split("\n\n")
        self.assertEqual(facts.splitlines(), ["a.cs: 11 lines, limit 10", "b.cs: 11 lines, limit 10"])
        self.assertIn("responsibilit", guidance)
        self.assertIn("stop and tell the user", guidance)
        self.assertNotIn("split the file", out)
        self.put("Game/Assets/Core/Core.asmdef", text='{"name": "Game.Core"}')
        self.put("Game/Assets/Core/A.cs", 2)
        self.put("Game/Assets/Core/B.cs", 2)
        self.put("src/App/App.csproj", text="<Project/>")
        self.put("src/App/A.cs", 2)
        self.put("crates/a/Cargo.toml", text="[package]\n")
        self.put("crates/a/src/lib.rs", 2)
        for script in (UNITY, CSPROJ, RUST):
            rc, out = self.run_check(script, "1", "--all")
            self.assertEqual(rc, 1, script.name)
            self.assertEqual(out.count("area of responsibility"), 1, script.name)
            self.assertNotIn("split the", out, script.name)

    @tags("medium")
    def test_file_lines_staged_and_all(self):
        self.put("old.cs", 20)
        git(self.root, "commit", "-q", "-m", "old")
        self.assertEqual(self.check(FILE_LINES, "10"), (0, ""))  # nothing staged: the old file is not checked
        self.put("new.cs", 11)
        self.put("ok.cs", 10)
        self.put("data.json", 50)
        self.assertEqual(self.check(FILE_LINES, "10"), (1, "new.cs: 11 lines, limit 10"))
        rc, out = self.check(FILE_LINES, "10", "--all")
        self.assertEqual((rc, out.splitlines()), (1, ["new.cs: 11 lines, limit 10",
                                                      "old.cs: 20 lines, limit 10"]))
        self.assertEqual(self.check(FILE_LINES, "10", "--ext", ".json")[0], 1)

    @tags("medium")
    def test_unity_assemblies(self):
        self.put("Game/Assets/Core/Core.asmdef", text='{"name": "Game.Core"}')
        self.put("Game/Assets/Core/Core.asmdef.meta", text="fileFormatVersion: 2\nguid: abc123\n")
        self.put("Game/Assets/Core/A.cs", 6)
        self.put("Game/Assets/Core/Sub/B.cs", 6)
        self.put("Game/Assets/Core/Own/Own.asmdef", text='{"name": "Game.Own"}')
        self.put("Game/Assets/Core/Own/C.cs", 20)
        self.put("Game/Assets/Ext/Ext.asmref", text='{"reference": "GUID:abc123"}')
        self.put("Game/Assets/Ext/D.cs", 1)
        self.put("Game/Assets/Scripts/E.cs", 4)
        self.put("Game/Assets/Scripts/Editor/F.cs", 30)
        self.put("Game/Assets/Plugins/G.cs", 30)
        rc, out = self.check(UNITY, "12", "--all")
        self.assertEqual((rc, out.splitlines()), (1, [
            "assembly Assembly-CSharp-Editor (Game): 30 lines of C#, limit 12",
            "assembly Assembly-CSharp-firstpass (Game): 30 lines of C#, limit 12",
            "assembly Game.Core (Game/Assets/Core): 13 lines of C#, limit 12",  # .asmref folder counts here
            "assembly Game.Own (Game/Assets/Core/Own): 20 lines of C#, limit 12",
        ]))
        git(self.root, "commit", "-q", "-m", "all")
        self.put("Game/Assets/Scripts/E.cs", 5)
        self.assertEqual(self.check(UNITY, "13"), (0, ""))  # only touched assemblies are checked
        self.put("Game/Assets/Ext/D.cs", 2)
        self.assertEqual(self.check(UNITY, "13"), (1, "assembly Game.Core (Game/Assets/Core): 14 lines of C#, limit 13"))

    @tags("fast")
    def test_csproj(self):
        self.put("src/App/App.csproj", text="<Project/>")
        self.put("src/App/A.cs", 6)
        self.put("src/App/obj/Gen.cs", 100)
        self.put("src/App/Lib/Lib.csproj", text="<Project/>")
        self.put("src/App/Lib/L.cs", 3)
        rc, out = self.check(CSPROJ, "5", "--all")
        self.assertEqual((rc, out), (1, "project src/App/App.csproj: 6 lines of C#, limit 5"))
        git(self.root, "commit", "-q", "-m", "all")
        self.put("src/App/Lib/L.cs", 4)
        self.assertEqual(self.check(CSPROJ, "5"), (0, ""))

    @tags("medium")
    def test_rust(self):
        self.put("Cargo.toml", text="[workspace]\n")
        self.put("crates/a/Cargo.toml", text="[package]\nname = 'a'\n")
        self.put("crates/a/src/lib.rs", 4)
        self.put("crates/a/src/m/x.rs", 4)
        self.put("crates/a/tests/t.rs", 100)
        rc, out = self.check(RUST, "7", "--all")
        self.assertEqual((rc, out), (1, "crate crates/a: 8 lines in src/, limit 7"))
        self.assertEqual(self.check(RUST, "8"), (0, ""))


if __name__ == "__main__":
    unittest.main()
