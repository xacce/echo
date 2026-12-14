"""matt-flow's core:import: `mattflow` of config.json becomes its settings; regenerate paths of echo 1's own copy go."""
import json

from echo.testkit import TestCase


class Echo1Test(TestCase):
    tags = ("cpu-low", "disk-low")

    def importing(self, mattflow):
        p = self.project(units=["matt-flow"], local={"requires": {"matt-flow": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps({"mattflow": mattflow})})
        return p, p.run("import", str(v1))

    def test_settings_come_over_and_echo_1_copy_regenerate_goes(self):
        p, r = self.importing({"findings_agent": "codex", "findings_model": "m", "merge": {
            "tiers": [{"glob": "*.py", "tier": "senior"}], "default": "middle",
            "union": ["x/*.jsonl"], "regenerate": {"paths": ["_echo/VERSION", "_echo/echo_lib/*"],
                                                    "run": [["python", "echo.py", "install", "."]]}}})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["matt-flow"],
                         {"merge": {"union": ["x/*.jsonl"]}})
        for name in ("findings_agent", "findings_model", "merge.tiers", "merge.default"):
            self.assertIn(f"mattflow.{name} dropped", r.stdout)
        self.assertIn("2 path(s) of echo 1's own copy under _echo/ dropped, and its commands with them", r.stdout)

    def test_a_project_regenerate_path_stays(self):
        p, r = self.importing({"merge": {"regenerate": {"paths": ["gen/*", "_echo/VERSION"], "run": [["make"]]}}})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["matt-flow"]["merge"]["regenerate"],
                         {"paths": ["gen/*"], "run": [["make"]]})

    def test_an_unknown_key_refuses(self):
        p, r = self.importing({"what": 1})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("mattflow has ['what']", r.stdout + r.stderr)
