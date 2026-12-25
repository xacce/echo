"""llm-gates as all a project takes of echo: only the agents come with it, and a prompt checks a repository as it is,
with .rift files, Tests folders, assets with no .meta, spaces and Cyrillic in the paths. No model is called."""
import json

from echo.testkit import STAND_COMMANDS, TestCase, stand_in, stand_registry

DIR = "_echo/local/llm-gates/"
RIFT, TEST = "Assets/Сцена один/Логика входа.rift", "Assets/Tests/Проверка входа.rift"

# Every line with DROP among those it is asked about.
AGENT = r'''
import json, re, sys
from pathlib import Path
text = sys.stdin.read()
found = []
for path, ranges in json.loads(re.search(r"^LINES: (.+)$", text, re.M)[1]).items():
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    for first, last in ranges:
        for n in range(first, last + 1):
            if "DROP" in lines[n - 1]:
                found.append(dict(type="problem", grade="A", kind="DROP", source="input", path=path, line=n,
                                  check=lines[n - 1], reachable="always", why="the value is lost"))
found.append(dict(type="summary", candidates=len(found), problems=len(found), keep=0, normal=0, findings=0))
out = Path(re.search(r"^OUT: (.+)$", text, re.M)[1].strip())
out.write_text("".join(json.dumps(r) + "\n" for r in found), encoding="utf-8")
'''


class AloneTest(TestCase):
    tags = ("cpu-low", "disk-low")

    def test_only_the_agents_come_along_and_a_real_repository_is_checked(self):
        p = self.project(units=["llm-gates"], local={
            "requires": {"llm-gates": ">=1"}, "commands": STAND_COMMANDS,
            "configure": {"llm-gates": {"models": [{"model_tag": "review"}], "retries": 0}}}, files={
            DIR + "drops.md": "Find the values that are dropped.",
            DIR + "drops.json": json.dumps({"kinds": ["DROP"], "grades": ["A"], "sources": ["input"],
                                            "extensions": [".rift"], "exclude": []}),
            RIFT: "keep\nDROP a\nDROP b\n", TEST: "DROP c\n", "Assets/Материал пола.mat": "DROP\n"})
        units = json.loads(p.set_path.read_text(encoding="utf-8"))["units"]
        self.assertCountEqual(["gates", "llm-gates", "agents"], units)
        stand_registry(p, {"review": stand_in(p, "review", AGENT)})
        r = p.run("check")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)

        def found(*argv):
            out = p.tmp / "out"
            r = p.run("gates", "run", *argv, "--out", str(out))
            self.assertEqual(10, r.returncode, r.stdout + r.stderr)
            doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual([], doc["unchecked"])
            return {(v["validator"], v["path"], v["line"]) for v in doc["violations"]}

        self.assertEqual({("drops", RIFT, 2), ("drops", RIFT, 3), ("drops", TEST, 1)}, found("--all"))
        self.assertEqual({("drops", RIFT, 3)}, found(RIFT + ":3-3"))
