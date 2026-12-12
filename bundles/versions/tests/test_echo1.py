"""versions' core:import: the scheme comes over; the bump script is named as not carried."""
import json

from echo.testkit import TestCase


class Echo1Test(TestCase):
    def test_the_scheme_comes_over_and_the_bump_script_is_named(self):
        p = self.project(units=["versions"], local={"requires": {"versions": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps({"versioning": {"scheme": "calver", "bump": "scripts/bump.py"}})})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(p.local_doc()["configure"]["versions"], {"scheme": "calver"})
        self.assertIn("versioning.bump (scripts/bump.py) not carried: contribute it to versions:new-version", r.stdout)
