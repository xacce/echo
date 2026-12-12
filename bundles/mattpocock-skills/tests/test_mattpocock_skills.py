"""mattpocock-skills: every skill is in the catalog with a description, none is bound."""
from echo.testkit import TestCase


class SkillsTest(TestCase):
    def test_skills(self):
        p = self.project(units=["mattpocock-skills"])
        r = p.run("catalog", "skills")
        self.assertIn("grill-me (mattpocock-skills)  [not bound]", r.stdout, r.stderr)
        r = p.run("check", "catalog")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
