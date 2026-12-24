"""dotnet-limits in `gates run`: a project over the limit is reported at its .csproj when a named file is its own."""
import json

from echo.testkit import TestCase

FILES = {"app/App.csproj": "<Project/>\n", "app/A.cs": "x\n" * 8, "app/sub/B.cs": "x\n" * 8,
         "app/obj/G.cs": "x\n" * 30, "lib/Lib.csproj": "<Project/>\n", "lib/C.cs": "x\n" * 3}


class DotnetLimitsGateTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["dotnet-limits"], local={
            "requires": {"dotnet-limits": ">=1"}, "configure": {"dotnet-limits": {"max_lines": 15}}}, files=FILES)
        self.runs = 0

    def gates(self, *argv, code):
        self.runs += 1
        out = self.p.tmp / f"out{self.runs}"
        r = self.p.run("gates", "run", "--out", str(out), *argv)
        self.assertEqual(code, r.returncode, r.stdout + r.stderr)
        doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
        return [v for v in doc["violations"] if v["validator"] == "max-project-lines"]

    def test_a_named_file_of_the_project_reports_it_at_the_manifest(self):
        (v,) = self.gates("app/sub/B.cs", code=10)
        self.assertEqual(("app/App.csproj", None), (v["path"], v["line"]))
        self.assertEqual("project app/App.csproj: 16 lines of C#, limit 15", v["why"].split("\n")[0])
        self.assertIn("A project is an area of responsibility", v["why"])
        self.assertIn(v["why"].split("\n")[0], self.p.run("check", "dotnet-limits").stderr)
        self.assertEqual(1, len(self.gates("app/App.csproj", code=10)))

    def test_files_the_project_does_not_count_do_not_report_it(self):
        self.assertEqual([], self.gates("lib", "app/obj/G.cs", code=0))
