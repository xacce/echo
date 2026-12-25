"""A project moves off `analysis` by the steps of the deprecation note, with the note's own gate on pr:before."""
import json
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

from echo import install, sets, trees
from echo.testkit import STAND_COMMANDS, STAND_PY, TestCase, environ, stand_registry
from test_analysis import BLOCKED, CODE, FAKE_AGENT, FAKE_GH, SCHEMA

NOTE = Path(__file__).resolve().parents[1] / "changes" / "deprecated.md"


def block(language: str) -> str:
    return re.search(rf"^```{language}\n(.*?)^```$", NOTE.read_text(encoding="utf-8"), re.M | re.S)[1]


class Move(TestCase):
    tags = ("cpu-low", "disk-mid")

    def test_a_project_moves_by_the_note(self):
        offer = self.project(units=["analysis", "defensive-checks", "base"])
        cfg = {"models": [{"model_tag": "review"}], "retries": 0}
        local = {"requires": {"analysis": ">=1", "base": ">=1"}, "commands": STAND_COMMANDS,
                 "configure": {"analysis": {**cfg, "analyses": [{"profile": "mine", "paths": ["src"]}]}}}
        profile = {".md": "# Project review", ".json": json.dumps(SCHEMA)}
        p = self.project(units=["analysis", "base"], local=local, files={
            "src/a.cs": CODE, "README.md": "one\n", "_echo/local/src/stand.py": STAND_PY,
            "_echo/local/stand/agent.py": FAKE_AGENT,
            **{f"_echo/local/analysis-profiles/mine{ext}": text for ext, text in profile.items()}})
        stand_registry(p, {"review": "local stand agent"})
        shutil.copytree(offer.home / "store", p.home / "store", dirs_exist_ok=True)

        # The note's own commands, through the installer's command line: one for a release, one for a commit.
        sha, url = "a" * 40, "https://example.test/echo.git"
        release, commit = (shlex.split(c.replace("X.Y.Z", "0.0.0").replace("SHA", sha).replace("URL", url))
                           for c in re.findall(r"`~/\.echo/bin/echo-install (use [^`]+)`",
                                               NOTE.read_text(encoding="utf-8")))

        def use(argv, source):
            offered = json.loads(offer.set_path.read_text(encoding="utf-8"))
            here = os.getcwd()
            os.chdir(p.root)
            try:
                with patch.object(install.Installer, "resolve", return_value=offered) as resolve:
                    self.assertEqual(0, install.main(p.home, argv, confirm=lambda lines: True), argv)
            finally:
                os.chdir(here)
            resolve.assert_called_once_with(source)
            return trees.read_pin(p.root)["units"]

        def ok(*argv, code=0):
            r = p.run(*argv)
            self.assertEqual(code, r.returncode, r.stdout + r.stderr)
            return r.stdout

        # Steps 1-4; before step 5 the pin does not have the new units.
        local["requires"].update({"llm-gates": ">=1", "defensive-checks": ">=1"})
        local["configure"]["llm-gates"] = {**cfg, "validators": {
            "mine": {"paths": ["src"]}, "defensive-checks": {"off": True}}}
        p.local(local)
        for ext, text in profile.items():
            p.write(f"_echo/local/llm-gates/mine{ext}", text)
        ok("check", code=1)
        # Step 5: both work side by side.
        self.assertIn("llm-gates", use(release, {"release": "0.0.0"}))
        ok("analysis", "run")
        ok("gates", "run", "--all", code=10)
        # Step 7 and the gate of the note.
        del local["requires"]["analysis"], local["configure"]["analysis"]
        own = json.loads("{" + block("json") + "}")
        local["requires"].update(own["requires"])
        local["contrib"] = own["contrib"]
        local["configure"]["llm-gates"] = cfg
        p.local(local)
        p.write("_echo/local/src/review.py", block("python"))
        self.assertNotIn("analysis", use(commit, {"commit": sha, "repo": url}))
        self.check_gate(p)

    def check_gate(self, p):
        gh = p.tmp / "gh.py"
        gh.write_text(FAKE_GH, encoding="utf-8")
        origin = p.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        with environ({"ECHO_HOME": str(p.home)}):  # Git hooks installed by use
            p.git("remote", "add", "origin", str(origin))
            p.git("add", "-A")
            p.git("commit", "-q", "-m", "moved")
            p.git("push", "-q", "-u", "origin", "main")
            p.git("remote", "set-head", "origin", "main")

            def open_change(branch, path, text):
                p.git("checkout", "-q", "-b", branch, "main")
                p.write(path, text)
                p.git("commit", "-qam", "change")
                return p.run("pr", "open", "--title", "t", env={"ECHO_GH": str(gh)})

            r = open_change("task/code", "src/a.cs", BLOCKED)
            self.assertEqual(1, r.returncode, r.stdout + r.stderr)
            self.assertIn("src/a.cs:5: A SILENT-RETURN", r.stderr)
            r = open_change("task/docs", "README.md", "two\n")
            self.assertIn("https://example.test/pr/1", r.stdout, r.stderr)
