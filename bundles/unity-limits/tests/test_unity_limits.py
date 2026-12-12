"""unity-limits: lines of C# per assembly (.asmdef, .asmref, the Assembly-CSharp defaults)."""
from echo.testkit import TestCase

FILES = {
    "Game/Assets/Core/Core.asmdef": '{"name": "Game.Core"}',
    "Game/Assets/Core/Core.asmdef.meta": "fileFormatVersion: 2\nguid: abc123\n",
    "Game/Assets/Core/A.cs": "x\n" * 6,
    "Game/Assets/Core/Sub/B.cs": "x\n" * 6,
    "Game/Assets/Core/Own/Own.asmdef": '{"name": "Game.Own"}',
    "Game/Assets/Core/Own/C.cs": "x\n" * 20,
    "Game/Assets/Ext/Ext.asmref": '{"reference": "GUID:abc123"}',
    "Game/Assets/Ext/D.cs": "x\n",
    "Game/Assets/Scripts/E.cs": "x\n" * 4,
    "Game/Assets/Scripts/Editor/F.cs": "x\n" * 30,
    "Game/Assets/Plugins/G.cs": "x\n" * 30,
}


class UnityLimitsTests(TestCase):
    def test_assemblies(self):
        p = self.project(units=["unity-limits"], local={
            "requires": {"unity-limits": ">=1"}, "configure": {"unity-limits": {"max_lines": 12}}})
        for path, text in FILES.items():
            p.write(path, text)
        p.git("add", "-A")
        r = p.run("check", "unity-limits")
        self.assertEqual(r.returncode, 2)
        facts = r.stderr.split("\n\n")[0].replace("unity-limits:max-assembly-lines: ", "").splitlines()[1:]
        self.assertEqual(facts, [
            "assembly Assembly-CSharp-Editor (Game): 30 lines of C#, limit 12",
            "assembly Assembly-CSharp-firstpass (Game): 30 lines of C#, limit 12",
            "assembly Game.Core (Game/Assets/Core): 13 lines of C#, limit 12",  # the .asmref folder counts here
            "assembly Game.Own (Game/Assets/Core/Own): 20 lines of C#, limit 12",
        ])
        p.git("commit", "-q", "-m", "all", "--no-verify")
        local = '{"name": "local", "description": "t", "api": 1, "requires": {"unity-limits": ">=1"}, ' \
                '"configure": {"unity-limits": {"max_lines": 13}}}'
        p.write("_echo/local/unit.json", local)
        p.write("Game/Assets/Scripts/E.cs", "x\n" * 5)
        p.git("add", "Game")
        self.assertEqual(p.run("git-hook", "pre-commit").returncode, 0, "only touched assemblies are checked")
        p.write("Game/Assets/Ext/D.cs", "x\n" * 2)
        p.git("add", "Game")
        r = p.run("git-hook", "pre-commit")
        self.assertIn("assembly Game.Core (Game/Assets/Core): 14 lines of C#, limit 13", r.stderr)
