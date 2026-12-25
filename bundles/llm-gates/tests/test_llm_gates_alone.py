"""llm-gates as all a project takes of echo: only the agents come with it, and a prompt checks a repository as it is,
with .rift files, Tests folders, assets with no .meta, spaces and Cyrillic in the paths. No model is called."""
import json

from echo.testkit import STAND_COMMANDS, TestCase, stand_in, stand_registry

DIR = "_echo/local/llm-gates/"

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

    def start(self, **files):
        self.p = p = self.project(units=["llm-gates"], local={
            "requires": {"llm-gates": ">=1"}, "commands": STAND_COMMANDS,
            "configure": {"llm-gates": {"models": [{"model_tag": "review"}], "retries": 0}}}, files={
            DIR + "drops.md": "Find the values that are dropped.",
            DIR + "drops.json": json.dumps({"kinds": ["DROP"], "grades": ["A"], "sources": ["input"],
                                            "extensions": [".rift", ".cs", ".mat"], "exclude": []}), **files})
        stand_registry(p, {"review": stand_in(p, "review", AGENT)})

    def found(self, *argv) -> list[tuple]:
        """What `gates run` finds: (validator, path, line), and every file was checked."""
        out = self.p.tmp / "out"
        r = self.p.run("gates", "run", *argv, "--out", str(out))
        self.assertEqual(10, r.returncode, r.stdout + r.stderr)
        doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([], doc["unchecked"])
        return sorted((v["validator"], v["path"], v["line"]) for v in doc["violations"])

    def test_only_the_agents_come_along(self):
        self.start()
        units = json.loads(self.p.set_path.read_text(encoding="utf-8"))["units"]
        self.assertCountEqual(["gates", "llm-gates", "agents"], units)
        r = self.p.run("check")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)

    def test_a_rift_file_is_checked(self):
        self.start(**{"Assets/Login.rift": "keep\nDROP a\nDROP b\n"})
        self.assertEqual([("drops", "Assets/Login.rift", 2), ("drops", "Assets/Login.rift", 3)], self.found("--all"))
        self.assertEqual([("drops", "Assets/Login.rift", 3)], self.found("Assets/Login.rift:3-3"))

    def test_a_tests_folder_is_checked(self):
        self.start(**{"Assets/Tests/Login.cs": "DROP\n"})
        self.assertEqual([("drops", "Assets/Tests/Login.cs", 1)], self.found("--all"))

    def test_an_asset_without_meta_is_checked(self):
        self.start(**{"Assets/Floor.mat": "%YAML\nDROP\n"})
        self.assertEqual([("drops", "Assets/Floor.mat", 2)], self.found("--all"))

    def test_a_path_with_spaces_and_cyrillic_is_checked(self):
        path = "Assets/Сцена один/Логика входа.cs"
        self.start(**{path: "keep\nDROP a\nDROP b\n"})
        self.assertEqual([("drops", path, 2), ("drops", path, 3)], self.found("--all"))
        self.assertEqual([("drops", path, 3)], self.found(path + ":3-3"))
