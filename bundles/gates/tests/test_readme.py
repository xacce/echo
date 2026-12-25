"""The examples of README.md's Gates section, copied into a project as they are printed, do what the text says."""
import json
import re
from pathlib import Path

from echo.testkit import STAND_COMMANDS, STAND_PY, TestCase, stand_registry

README = Path(__file__).resolve().parents[3] / "README.md"
CODE = [f"Assets/Сцена {n}/Логика.rift" for n in range(1, 8)]

# The model of lost-errors: every line that catches.
AGENT = r'''
import json, re, sys
from pathlib import Path
text = sys.stdin.read()
found = []
for path in json.loads(re.search(r"^LINES: (.+)$", text, re.M)[1]):
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if "catch" in line:
            found.append(dict(type="problem", grade="B", kind="LOST-ERROR", source="external input", path=path, line=n,
                              check=line, reachable="always", why="nobody hears of it"))
found.append(dict(type="summary", candidates=len(found), problems=len(found), keep=0, normal=0, findings=0))
Path(re.search(r"^OUT: (.+)$", text, re.M)[1].strip()).write_text(
    "".join(json.dumps(r) + "\n" for r in found), encoding="utf-8")
'''


class ReadmeTest(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        section = README.read_text(encoding="utf-8").split("\n## Gates\n")[1].split("\n## ")[0]
        blocks = re.findall(r"```(\w+)\n(.*?)```", section, re.S)
        self.assertEqual(["json", "python", "markdown", "json", "python", "json"], [lang for lang, _ in blocks])
        meta, script, prompt, profile, picker, unit = (text for _, text in blocks)
        local = json.loads(unit)
        self.p = self.project(units=["gates", "script-gates", "llm-gates"], local={
            **local, "commands": {**local["commands"], **STAND_COMMANDS},
            "configure": {"llm-gates": {"models": [{"model_tag": "review"}], "retries": 0}}}, files={
            "_echo/local/script-validators/meta.json": meta, "_echo/local/script-validators/meta.py": script,
            "_echo/local/llm-gates/lost-errors.md": prompt, "_echo/local/llm-gates/lost-errors.json": profile,
            "_echo/local/src/picker.py": picker, "_echo/local/src/stand.py": STAND_PY,
            "_echo/local/stand/review.py": AGENT,
            **dict.fromkeys(CODE, "read\ncatch\n"), "Assets/Стена.mat": "%YAML\n",
            "Assets/Стена.mat.meta": "guid: 1\n"})
        stand_registry(self.p, {"review": "local stand review"})

    def found(self, name) -> list[tuple]:
        """What the validator NAME alone finds in the whole project."""
        out = self.p.tmp / "out"
        r = self.p.run("gates", "run", "--all", "--only", name, "--out", str(out))
        self.assertEqual(10, r.returncode, r.stdout + r.stderr)
        doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
        return sorted((v["path"], v["line"], v["grade"], v["kind"]) for v in doc["violations"])

    def test_the_script_validator_works_as_printed(self):
        self.assertEqual([(path, None, "A", "no-meta") for path in CODE], self.found("meta"))

    def test_the_prompt_validator_works_as_printed(self):
        self.assertEqual([(path, 2, "B", "LOST-ERROR") for path in CODE], self.found("lost-errors"))

    def test_the_picker_works_as_printed(self):
        r = self.p.run("local", "today")  # one of the seven, whichever day it is
        self.assertEqual(10, r.returncode, r.stdout + r.stderr)
        said = sorted(r.stdout.splitlines())
        path = said[0].partition(":")[0]
        self.assertIn(path, CODE)
        self.assertEqual([f"{path}:1: A no-meta: its GUID differs on every machine",
                          f"{path}:2: B LOST-ERROR: nobody hears of it"], said)
