"""analysis' core:import: analysis.json into its settings, the project's profiles into the local unit."""
import json

from echo.testkit import TestCase


class Echo1Test(TestCase):
    tags = ("cpu-low", "disk-low")

    def test_import_reports_global_and_profile_model_overrides(self):
        p = self.project(units=["analysis"], local={"requires": {"analysis": ">=1"}})
        profiles = [{"profile": name, "paths": ["src"]} for name in ("first", "second", "third")]
        cfg = {"models": [{"agent": "claude", "model": "global"}],
               "analyses": [dict(profiles[0], models=["old"]), profiles[1], dict(profiles[2], models=[])]}
        r = p.run("import", str(p.echo1({"analysis.json": json.dumps(cfg)})))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["analysis"], {"analyses": profiles})
        self.assertIn("analysis.json models dropped", r.stdout)
        self.assertIn("analyses[0].models (profile 'first')", r.stdout)
        self.assertIn("analyses[2].models (profile 'third')", r.stdout)
        self.assertNotIn("analyses[1].models", r.stdout)
        self.assertIn('"model_tag":"medium"', r.stdout)
        self.assertIn('"agent_tags":["local"]', r.stdout)

    def test_settings_and_own_profiles_come_over(self):
        p = self.project(units=["analysis"], local={"requires": {"analysis": ">=1"}})
        cfg = {"analyses": [{"profile": "mine", "paths": ["src"]}], "parallel": 2}
        v1 = p.echo1({"analysis.json": json.dumps(cfg), "analysis/profiles/mine.md": "look for x\n",
                      "analysis/profiles/mine.json": '{"checks": []}'})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["analysis"], cfg)
        prof = p.root / "_echo" / "local" / "analysis-profiles"
        self.assertEqual(sorted(x.name for x in prof.iterdir()), ["mine.json", "mine.md"])
        self.assertNotIn("not carried", r.stdout)
