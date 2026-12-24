"""file-limits in `gates run`: the script validator max-file-lines, on the same settings as the checks."""
import json

from echo.testkit import TestCase


class FileLimitsGateTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["file-limits"], local={
            "requires": {"file-limits": ">=1"}, "configure": {"file-limits": {"max_lines": 10}}},
            files={"Папка с пробелом/big.cs": "x\n" * 11, "ok.cs": "x\n" * 10, "data.json": "x\n" * 50})
        self.runs = 0

    def gates(self, *argv, code):
        self.runs += 1
        out = self.p.tmp / f"out{self.runs}"
        r = self.p.run("gates", "run", "--out", str(out), *argv)
        self.assertEqual(code, r.returncode, r.stdout + r.stderr)
        return json.loads((out / "report.json").read_text(encoding="utf-8"))

    def test_a_long_file_is_one_violation_with_the_guidance(self):
        doc = self.gates("--all", code=10)
        # The project's own client is a tracked .py file: both the check and the gate count it.
        said = self.p.run("check").stderr
        self.assertEqual(["_echo/client/echo.py", "Папка с пробелом/big.cs"], sorted(v["path"] for v in doc["violations"]))
        for v in doc["violations"]:
            self.assertIn(f"{v['path']}: {v['why'].splitlines()[0]}", said)
        (v,) = [v for v in doc["violations"] if v["path"].endswith("big.cs")]
        self.assertEqual(("max-file-lines", "Папка с пробелом/big.cs", None), (v["validator"], v["path"], v["line"]))
        self.assertEqual("11 lines, limit 10", v["why"].split("\n")[0])
        self.assertIn("name the responsibilities", v["why"])

    def test_the_whole_file_is_judged_whatever_lines_were_asked_and_only_named_files(self):
        self.assertEqual(1, len(self.gates("Папка с пробелом/big.cs:1-2", code=10)["violations"]))
        self.assertEqual([], self.gates("ok.cs", "data.json", code=0)["violations"])

    def test_extensions_and_the_limit_are_the_units_settings(self):
        doc = self.p.local_doc()
        doc["configure"] = {"file-limits": {"max_lines": 40, "extensions": [".json"]}}
        self.p.write("_echo/local/unit.json", json.dumps(doc))
        (v,) = self.gates("Папка с пробелом", "data.json", code=10)["violations"]
        self.assertEqual(("data.json", "50 lines, limit 40"), (v["path"], v["why"].split("\n")[0]))

    def test_a_new_file_git_does_not_ignore_is_judged(self):
        self.p.write("new.cs", "x\n" * 12)
        (v,) = self.gates("new.cs", code=10)["violations"]
        self.assertEqual("new.cs", v["path"])

    def test_the_gate_is_turned_off_by_its_own_settings_and_leaves_the_checks(self):
        doc = self.p.local_doc()
        doc["configure"]["script-gates"] = {"validators": {"max-file-lines": {"enabled": False}}}
        self.p.write("_echo/local/unit.json", json.dumps(doc))
        r = self.p.run("gates", "run", "--all", "--out", str(self.p.tmp / "off"))
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)  # it was the only gate
        self.assertIn("script-gates:scripts hold none", r.stderr)
        self.assertEqual(2, self.p.run("check").returncode)
