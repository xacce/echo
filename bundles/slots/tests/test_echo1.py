"""slots' (and pr's, which it requires) core:import: count, tags, branches, gh account; a held slot refuses."""
import json

from echo.testkit import TestCase

CONFIG = {"slots": 4, "slot_tags": {"ARC": "all", "Work": [1, 2]}, "branches": {"dev": "dev", "staging": "main"},
          "pr": {"gh_user": "someone"}}


class Echo1Test(TestCase):
    def test_slots_and_branches_come_over(self):
        p = self.project(units=["slots"], local={"requires": {"slots": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps(CONFIG)})
        (p.root / ".git" / "echo-slots").mkdir()
        (p.root / ".git" / "echo-slots" / "1.ready").write_text("", encoding="utf-8")
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = p.local_doc()["configure"]
        self.assertEqual(doc["slots"], {"count": 4, "tags": {"ARC": "all", "Work": [1, 2]}})
        self.assertEqual(doc["pr"], {"dev": "dev", "staging": "main", "gh_user": "someone"})
        self.assertNotIn("not carried", r.stdout)

    def test_a_slot_echo_1_holds_refuses(self):
        p = self.project(units=["slots"], local={"requires": {"slots": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps(CONFIG)})
        (p.root / ".git" / "echo-slots").mkdir()
        (p.root / ".git" / "echo-slots" / "2.json").write_text("{}", encoding="utf-8")
        r = p.run("import", str(v1))
        self.assertIn("echo 1 holds slots 2", r.stderr)
