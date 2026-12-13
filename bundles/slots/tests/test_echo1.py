"""slots' (and pr's, which it requires) core:import: count, tags, branches, gh account; a held slot refuses."""
import json
import subprocess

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

    def test_echo_1_leftovers_leave_the_slots(self):
        """What echo 1 left untracked in a slot's _echo/ would be an uncommitted change on an echo 2 branch."""
        p = self.project(units=["slots"], local={"requires": {"slots": ">=1"}})
        v1 = p.echo1({"config.json": json.dumps(CONFIG)})
        slot = p.root.parent / f"{p.root.name}.slots" / "1"
        p.git("worktree", "add", "-q", "--detach", str(slot), "HEAD")
        (slot / "_echo" / "bundles").mkdir(parents=True, exist_ok=True)
        (slot / "_echo" / "base.json").write_text("{}", encoding="utf-8")
        (slot / "_echo" / "bundles" / "x.txt").write_text("x", encoding="utf-8")
        (slot / "mine.txt").write_text("not echo's", encoding="utf-8")
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("slot 1: echo 1's untracked _echo/ files out", r.stdout)
        self.assertFalse((slot / "_echo" / "base.json").exists())
        self.assertFalse((slot / "_echo" / "bundles").exists())
        self.assertTrue((slot / "_echo" / "client" / "echo.py").is_file())  # tracked: stays
        self.assertTrue((slot / "mine.txt").is_file())  # outside _echo/: not echo 1's
        status = subprocess.run(["git", "-C", str(slot), "status", "--porcelain", "--", "_echo"],
                                capture_output=True, text=True, check=True).stdout
        self.assertEqual(status, "")
