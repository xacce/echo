"""Exercise the public command against real dev commits, the task store and a script instance."""
import json
import subprocess
import sys

from echo import testkit
from echo.testkit import TestCase

FILE = "пример file.txt"
SCRIPT = "_echo/local/script-validators/words.py"
PASSPORT = {"extensions": [".txt"], "description": "Check words", "kinds": ["word"], "grades": ["A"]}


class Picker(TestCase):
    tags = ("cpu-low", "disk-mid")

    def setup_project(self, size=8, names=None):
        self.p = p = self.project(units=["upkeep", "script-gates", "runner"], local={
            "requires": {name: ">=1" for name in ("upkeep", "script-gates", "runner", "pr", "slots", "tasks")},
            "commands": testkit.STAND_COMMANDS,
            "configure": {"upkeep": {"validators": names or ["words"], "lines": size},
                          "slots": {"count": 2, "tags": {"Work": [1], "Upkeep": [2]}},
                          "pr": {"dev": "develop", "gh_user": "owner"}, "runner": {"poll_seconds": 0.01}}},
            files={FILE: "".join(f"line {i}\n" for i in range(1, 31)), SCRIPT: "# clean\n",
                   SCRIPT[:-2] + "json": json.dumps(PASSPORT)})
        cmd = testkit.stand_in(p, "agent", "raise AssertionError('unexpected model call')")
        testkit.stand_registry(p, {"medium": cmd}, ["upkeep-tasks", "matt-flow"], in_process=True)
        p.git("add", "-A")
        p.git("commit", "-qm", "stand")
        p.git("switch", "-qc", "develop")

    def call(self, *args):
        r = self.p.run(*args)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def test_preview_uses_dev_and_reserves_nothing(self):
        self.setup_project()
        p = self.p
        for line in (10, 25):
            p.write(FILE, (p.root / FILE).read_text().replace(f"line {line}\n", f"new {line}\n"))
            p.git("commit", "-qam", "edit")
        p.git("switch", "-q", "main")
        preview = self.call("upkeep", "run", "--dry-run")
        self.assertEqual([], self.call("tasks", "list", "--json"))
        first = preview["picks"][0]
        self.assertEqual("changed", first["why"][0]["reason"])
        self.assertIn([23, 27], first["entries"][0]["ranges"])
        self.assertIn("unseen", str(first["why"]))
        self.assertEqual(FILE, first["entries"][0]["path"])
        actual = self.call("upkeep", "run")["picks"][0]
        self.assertEqual(first["entries"], actual["entries"])
        self.assertEqual("open", self.call("tasks", "show", str(actual["id"]), "--json")["status"])

    def test_unknown_aborts_before_submission(self):
        self.setup_project(names=["words", "absent"])
        result = self.p.run("upkeep", "run")
        self.assertNotEqual(0, result.returncode)
        self.assertIn("absent", result.stderr)
        self.assertEqual([], self.call("tasks", "list", "--json"))

    def test_open_scans_skip_forward_and_dropped_ranges_return(self):
        self.setup_project(size=15)
        first = self.call("upkeep", "run")["picks"][0]
        second = self.call("upkeep", "run")["picks"][0]
        self.assertEqual([[1, 15]], first["entries"][0]["ranges"])
        self.assertEqual([[16, 30]], second["entries"][0]["ranges"])
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        r = self.p.run("tasks", "move", str(first["id"]), "dropped", "--reason", "cancelled")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        again = self.call("upkeep", "run")["picks"][0]
        self.assertEqual(first["entries"], again["entries"])
        self.assertNotEqual(first["id"], again["id"])

    def drain(self):
        run = subprocess.run([sys.executable, "_echo/client/echo.py", "runner", "start", "--once"],
                             cwd=self.p.root, env=self.p.env(), capture_output=True, text=True,
                             encoding="utf-8", timeout=240)
        self.assertEqual(0, run.returncode, run.stdout + run.stderr)

    def test_answer_follows_content_and_version(self):
        self.setup_project(size=50)
        p = self.p
        job = self.call("upkeep", "run")["picks"][0]
        self.drain()
        answer = self.call("upkeep-tasks", "result", str(job["id"]))
        self.assertEqual("clean", answer["outcomes"][0]["outcome"])
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        p.git("mv", FILE, "new name.txt")
        p.git("commit", "-qm", "rename")
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        p.write("new name.txt", "inserted\n" + (p.root / "new name.txt").read_text())
        p.git("commit", "-qam", "shift")
        shifted = self.call("upkeep", "run", "--dry-run")["picks"][0]
        self.assertEqual([{"path": "new name.txt", "ranges": [[1, 3]]}], shifted["entries"])
        p.git("revert", "--no-edit", "HEAD")
        self.assertEqual([], self.call("upkeep", "run")["picks"])
        p.write(SCRIPT, "# changed validator\n")
        p.git("commit", "-qam", "new version")
        due = self.call("upkeep", "run", "--dry-run")["picks"][0]
        self.assertEqual("older validator", due["why"][0]["reason"])
        self.assertEqual([[1, 30]], due["entries"][0]["ranges"])

    def test_incomplete_answer_releases_the_pick(self):
        self.setup_project(size=50)
        self.p.write(SCRIPT, "raise SystemExit(2)\n")
        self.p.git("commit", "-qam", "unavailable")
        job = self.call("upkeep", "run")["picks"][0]
        self.drain()
        answer = self.call("upkeep-tasks", "result", str(job["id"]))
        self.assertEqual("blocked", answer["status"])
        self.assertEqual(job["entries"], self.call("upkeep", "run")["picks"][0]["entries"])
