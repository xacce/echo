"""The gate on pr:before that the deprecation note tells a project to write, taken from the note and run."""
import json
import re
import subprocess
from pathlib import Path

from echo.testkit import STAND_COMMANDS, STAND_PY, TestCase, stand_registry
from test_analysis import BLOCKED, CODE, FAKE_AGENT, FAKE_GH

NOTE = Path(__file__).resolve().parents[1] / "changes" / "deprecated.md"


def block(language: str) -> str:
    return re.search(rf"^```{language}\n(.*?)^```$", NOTE.read_text(encoding="utf-8"), re.M | re.S)[1]


class OwnGate(TestCase):
    tags = ("cpu-low", "disk-low")

    def test_the_gate_of_the_note_refuses_and_passes(self):
        tmp = self.temp_root()
        gh = tmp / "gh.py"
        gh.write_text(FAKE_GH, encoding="utf-8")
        local = json.loads("{" + block("json") + "}")
        local["commands"] = STAND_COMMANDS
        local["configure"] = {"llm-gates": {"models": [{"model_tag": "review"}], "retries": 0}}
        p = self.project(units=["defensive-checks", "pr", "base"],  # base: the tag code pr's knowledge uses
                         local=local, files={"src/a.cs": CODE, "_echo/local/src/review.py": block("python"),
                                             "_echo/local/src/stand.py": STAND_PY,
                                             "_echo/local/stand/agent.py": FAKE_AGENT})
        stand_registry(p, {"review": "local stand agent"})
        origin = p.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        p.git("remote", "add", "origin", str(origin))
        p.git("push", "-q", "-u", "origin", "main")
        p.git("remote", "set-head", "origin", "main")
        p.git("checkout", "-q", "-b", "task/x")

        def open_change(code):
            p.write("src/a.cs", code)
            p.git("commit", "-qam", "change")
            return p.run("pr", "open", "--title", "t", env={"ECHO_GH": str(gh)})

        r = open_change(BLOCKED)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("src/a.cs:5: A SILENT-RETURN", r.stderr)
        r = open_change(CODE.replace("return -1", "return 0"))
        self.assertIn("https://example.test/pr/1", r.stdout, r.stderr)
