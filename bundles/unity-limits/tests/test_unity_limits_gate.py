"""unity-limits in `gates run`: an assembly over the limit, at its .asmdef; a predefined one has none."""
import json

from echo.testkit import TestCase

FILES = {
    "Game/Assets/Core/Core.asmdef": '{"name": "Game.Core"}',
    "Game/Assets/Core/Core.asmdef.meta": "fileFormatVersion: 2\nguid: abc123\n",
    "Game/Assets/Core/A.cs": "x\n" * 8,
    "Game/Assets/Ext/Ext.asmref": '{"reference": "GUID:abc123"}',
    "Game/Assets/Ext/D.cs": "x\n" * 8,
    "Game/Assets/Pkg/Pkg.asmref": '{"reference": "Unity.Elsewhere"}',
    "Game/Assets/Pkg/P.cs": "x\n" * 20,
    "Game/Assets/Scripts/E.cs": "x\n" * 8,
    "Game/Assets/Scripts/F.cs": "x\n" * 8,
}


class UnityLimitsGateTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["unity-limits"], local={
            "requires": {"unity-limits": ">=1"}, "configure": {"unity-limits": {"max_lines": 15}}}, files=FILES)
        self.runs = 0

    def gates(self, *argv, code):
        self.runs += 1
        out = self.p.tmp / f"out{self.runs}"
        r = self.p.run("gates", "run", "--out", str(out), *argv)
        self.assertEqual(code, r.returncode, r.stdout + r.stderr)
        doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
        return sorted((v["path"], v["line"], v["why"].split("\n")[0])
                      for v in doc["violations"] if v["validator"] == "max-assembly-lines")

    def test_a_named_file_reports_its_assembly_at_the_asmdef(self):
        core = [("Game/Assets/Core/Core.asmdef", None, "assembly Game.Core (Game/Assets/Core): 16 lines of C#, "
                                                       "limit 15")]
        self.assertEqual(core, self.gates("Game/Assets/Ext/D.cs", code=10))  # an .asmref folder's file is its own
        self.assertEqual(core, self.gates("Game/Assets/Core/Core.asmdef", code=10))

    def test_an_asmref_into_an_assembly_reports_it(self):
        # Pointing a folder at an assembly can put it over the limit with no .cs file changed.
        core = [("Game/Assets/Core/Core.asmdef", None, "assembly Game.Core (Game/Assets/Core): 16 lines of C#, "
                                                       "limit 15")]
        self.assertEqual(core, self.gates("Game/Assets/Ext/Ext.asmref", code=10))
        self.assertEqual(core, self.gates("Game/Assets/Ext/Ext.asmref", "Game/Assets/Ext/D.cs", code=10))

    def test_the_reported_path_run_again_reports_the_same(self):
        found = self.gates("--all", code=10)
        self.assertEqual(3, len(found))
        for violation in found:
            self.assertEqual([violation], self.gates(violation[0], code=10))

    def test_many_entries_inside_an_assembly_report_it_once(self):
        found = self.gates("Game/Assets/Core", "Game/Assets/Core/A.cs:2-3", "Game/Assets/Ext/D.cs", code=10)
        self.assertEqual(["Game/Assets/Core/Core.asmdef"], [path for path, _, _ in found])

    def test_an_assembly_with_no_asmdef_in_the_project_is_reported_at_a_file_of_its_own(self):
        self.assertEqual([("Game/Assets/Pkg/Pkg.asmref", None,
                           "assembly Unity.Elsewhere (Game/Assets/Pkg): 20 lines of C#, limit 15")],
                         self.gates("Game/Assets/Pkg/P.cs", code=10))
        self.assertEqual([("Game/Assets/Scripts/E.cs", None, "assembly Assembly-CSharp (Game): 16 lines of C#, "
                                                             "limit 15")],
                         self.gates("Game/Assets/Scripts/F.cs", code=10))

    def test_all_reports_what_the_check_does(self):
        found = self.gates("--all", code=10)
        said = self.p.run("check", "unity-limits").stderr.split("\n\n")[0].splitlines()[1:]
        self.assertEqual(sorted(line.replace("unity-limits:max-assembly-lines: ", "") for line in said),
                         sorted(why for _, _, why in found))
