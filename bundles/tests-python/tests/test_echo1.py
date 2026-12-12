"""tests-python's core:import: tests-python.json into its settings."""
from echo.testkit import TestCase


class Echo1Test(TestCase):
    def test_the_settings_come_over(self):
        p = self.project(units=["tests-python"], local={"requires": {"tests-python": ">=1"}})
        v1 = p.echo1({"tests-python.json": '{"dirs": ["tests"], "jobs": 2}'})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["tests-python"], {"dirs": ["tests"], "jobs": 2})
        self.assertNotIn("not carried", r.stdout)
