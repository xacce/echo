import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent

# A stand-in model (backend `script`): answers the compress and keys prompts from what it is given.
FAKE_MODEL = """import os, sys
prompt = sys.stdin.read()
mode = open(os.environ["MODEL_MODE"]).read().strip() if os.path.exists(os.environ["MODEL_MODE"]) else "ok"
text = prompt.split("\\n\\n---\\n\\n", 1)[1]
if mode == "silent":
    print("sorry")
elif "<<<KEYS" in prompt:
    print("<<<KEYS\\nmoney\\ncents\\nKEYS>>>")
elif mode == "longer":
    print("<<<TEXT\\n" + text + " and more\\nTEXT>>>")
else:
    print("<<<TEXT\\n" + text.split(".")[0].lower() + "\\nTEXT>>>")
"""


class CompressTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        install(SOURCE, self.repo, ["compress"])
        model = self.tmp / "model.py"
        model.write_text(FAKE_MODEL, encoding="utf-8")
        self.mode = self.tmp / "mode"
        (self.repo / "_echo/config.json").write_text(json.dumps({
            "runner": {"poll_seconds": 0.2}, "compress": {"agent": "script", "model": str(model)}}), encoding="utf-8")
        self.echo("area", "add", "billing", "Billing.")

    def echo(self, *args) -> str:
        env = {**os.environ, "MODEL_MODE": str(self.mode)}
        for k in ("ECHO_ROOT", "ECHO_TASK_SCOPE"):
            env.pop(k, None)
        r = subprocess.run([sys.executable, "_echo/echo.py", *args], cwd=self.repo, capture_output=True, text=True,
                           encoding="utf-8", env=env, timeout=120)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stdout}{r.stderr}")
        return r.stdout

    def tasks(self) -> list[dict]:
        return json.loads(self.echo("run", "tasks", "list", "--json"))

    def text(self) -> str:
        return (self.repo / "_echo/knowledge/billing.md").read_text(encoding="utf-8")

    def keys(self) -> dict:
        p = self.repo / "_echo/search/keys.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def test_set_text_is_compressed_then_gets_keys(self):
        self.echo("set", "billing", "Amounts are INT CENTS. Never floats, please.", "--tag", "code")
        self.assertEqual([(t["type"], t["status"]) for t in self.tasks()], [("compress", "open"), ("keys", "open")])
        self.echo("run", "runner", "start", "--once")
        self.assertEqual([t["status"] for t in self.tasks()], ["done", "done"])
        self.assertIn("amounts are int cents\n", self.text())
        self.assertNotIn("floats", self.text())
        self.assertEqual(self.keys()["billing\tcode"]["keys"], ["money", "cents"])
        self.assertIn("money", self.echo("search", "money", "--no-count"))
        self.assertEqual(len(self.tasks()), 2)  # its own `set` makes no new tasks

    def test_a_second_set_before_the_run_makes_no_second_task(self):
        self.echo("set", "billing", "First. Text.")
        self.echo("set", "billing", "Second. Text.")
        self.assertEqual(len(self.tasks()), 2)
        self.echo("run", "runner", "start", "--once")
        self.assertIn("second\n", self.text())

    def test_no_shorter_text_is_left_as_it_is(self):
        self.mode.write_text("longer", encoding="utf-8")
        self.echo("set", "billing", "Amounts are int cents.")
        self.echo("run", "runner", "start", "--once")
        self.assertIn("Amounts are int cents.", self.text())
        self.assertIn("no shorter", self.tasks()[0]["sections"][0]["text"])

    def test_no_answer_blocks(self):
        self.mode.write_text("silent", encoding="utf-8")
        self.echo("set", "billing", "Amounts are int cents.")
        self.echo("run", "runner", "start", "--once")
        self.assertEqual([t["status"] for t in self.tasks()], ["blocked", "open"])
        self.assertIn("Amounts are int cents.", self.text())


if __name__ == "__main__":
    unittest.main()
