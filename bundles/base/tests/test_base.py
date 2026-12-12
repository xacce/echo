"""base: its tags are in the catalog and pass its check."""
from echo.testkit import TestCase


class BaseTest(TestCase):
    def test_tags(self):
        p = self.project(units=["base"])
        r = p.run("catalog", "index")
        self.assertIn("- `code`: Task writes or changes code.", r.stdout, r.stderr)
        self.assertIn("- `feature`:", r.stdout)
        r = p.run("check", "catalog")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
