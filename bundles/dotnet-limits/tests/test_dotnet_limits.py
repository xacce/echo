"""dotnet-limits: lines of C# per .csproj project; only projects the staged change touches on commit."""
from echo.testkit import TestCase


class DotnetLimitsTests(TestCase):
    def test_projects(self):
        p = self.project(units=["dotnet-limits"], local={
            "requires": {"dotnet-limits": ">=1"}, "configure": {"dotnet-limits": {"max_lines": 5}}})
        for path, text in {"src/App/App.csproj": "<Project/>", "src/App/A.cs": "x\n" * 6,
                           "src/App/obj/Gen.cs": "x\n" * 100, "src/App/Lib/Lib.csproj": "<Project/>",
                           "src/App/Lib/L.cs": "x\n" * 3}.items():
            p.write(path, text)
        p.git("add", "-A")
        r = p.run("check", "dotnet-limits")
        self.assertEqual(r.returncode, 2)
        self.assertIn("project src/App/App.csproj: 6 lines of C#, limit 5\n", r.stderr)
        self.assertNotIn("Lib.csproj", r.stderr)
        self.assertIn("area of responsibility", r.stderr)
        p.git("commit", "-q", "-m", "all", "--no-verify")
        p.write("src/App/Lib/L.cs", "x\n" * 4)
        p.git("add", "-A")
        self.assertEqual(p.run("git-hook", "pre-commit").returncode, 0)
