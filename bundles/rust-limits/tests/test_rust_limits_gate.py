"""rust-limits in `gates run`: a crate over the limit is reported at its Cargo.toml when a named file is its own."""
import json

from echo.testkit import TestCase

FILES = {"Cargo.toml": "[package]\n", "src/main.rs": "x\n" * 3,
         "big/Cargo.toml": "[package]\n", "big/src/lib.rs": "x\n" * 8, "big/src/deep/m.rs": "x\n" * 8,
         "big/tests/t.rs": "x\n" * 30, "big/README.md": "about\n"}


class RustLimitsGateTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["rust-limits"], local={
            "requires": {"rust-limits": ">=1"}, "configure": {"rust-limits": {"max_lines": 15}}}, files=FILES)
        self.runs = 0

    def gates(self, *argv, code):
        self.runs += 1
        out = self.p.tmp / f"out{self.runs}"
        r = self.p.run("gates", "run", "--out", str(out), *argv)
        self.assertEqual(code, r.returncode, r.stdout + r.stderr)
        doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
        return [v for v in doc["violations"] if v["validator"] == "max-crate-lines"]

    def test_a_named_file_of_the_crate_reports_it_at_the_manifest(self):
        (v,) = self.gates("big/src/lib.rs:1-1", code=10)
        self.assertEqual(("big/Cargo.toml", None), (v["path"], v["line"]))
        self.assertEqual("crate big: 16 lines in src/, limit 15", v["why"].split("\n")[0])
        self.assertIn("A crate is an area of responsibility", v["why"])
        self.assertIn(v["why"].split("\n")[0], self.p.run("check", "rust-limits").stderr)
        self.assertEqual(1, len(self.gates("big/Cargo.toml", code=10)))
        self.assertEqual(1, len(self.gates("--all", code=10)))

    def test_files_the_crate_does_not_count_do_not_report_it(self):
        self.assertEqual([], self.gates("src/main.rs", "big/tests/t.rs", "big/README.md", code=0))
