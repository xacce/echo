"""script-gates as all a project takes of echo: nothing else is in its set, and it checks a repository as it is, with
.rift files, Tests folders, assets with no .meta, spaces and Cyrillic in the paths."""
import json

from echo.testkit import TestCase

DIR = "_echo/local/script-validators/"

WORDS = '''
import json, sys
from pathlib import Path
for e in json.load(sys.stdin)["entries"]:
    lines = Path(e["path"]).read_text(encoding="utf-8").splitlines()
    for first, last in e["ranges"] or [[1, len(lines)]]:
        for n in range(first, last + 1):
            if "BAD" in lines[n - 1]:
                print(json.dumps(dict(path=e["path"], line=n, kind="word", grade="A", why="a BAD word")))
'''
META = '''
import json, sys
given = json.load(sys.stdin)
for e in given["entries"]:
    if e["path"] + ".meta" not in given["all_files"]:
        print(json.dumps(dict(path=e["path"], kind="no-meta", grade="B", why="no .meta beside it")))
'''


class AloneTest(TestCase):
    tags = ("cpu-low", "disk-low")

    def start(self, **files):
        words = {"kinds": ["word"], "grades": ["A"], "description": "No BAD word", "extensions": [".rift", ".cs"]}
        meta = {"kinds": ["no-meta"], "grades": ["B"], "description": "A .meta beside an asset", "extensions": [".mat"]}
        self.p = self.project(units=["script-gates"], local={"requires": {"script-gates": ">=1"}}, files={
            DIR + "words.json": json.dumps(words), DIR + "words.py": WORDS,
            DIR + "meta.json": json.dumps(meta), DIR + "meta.py": META, **files})

    def found(self, *argv) -> list[tuple]:
        """What `gates run` finds: (validator, path, line), and every file was checked."""
        out = self.p.tmp / "out"
        r = self.p.run("gates", "run", *argv, "--out", str(out))
        self.assertEqual(10, r.returncode, r.stdout + r.stderr)
        doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual([], doc["unchecked"])
        return sorted((v["validator"], v["path"], v["line"]) for v in doc["violations"])

    def test_only_the_gates_are_installed(self):
        self.start()
        units = json.loads(self.p.set_path.read_text(encoding="utf-8"))["units"]
        self.assertCountEqual(["gates", "script-gates"], units)
        r = self.p.run("check")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)

    def test_a_rift_file_is_checked(self):
        self.start(**{"Assets/Login.rift": "ok\nBAD\nBAD\n"})
        self.assertEqual([("words", "Assets/Login.rift", 2), ("words", "Assets/Login.rift", 3)], self.found("--all"))
        self.assertEqual([("words", "Assets/Login.rift", 3)], self.found("Assets/Login.rift:3-3"))

    def test_a_tests_folder_is_checked(self):
        self.start(**{"Assets/Tests/Login.cs": "BAD\n"})
        self.assertEqual([("words", "Assets/Tests/Login.cs", 1)], self.found("--all"))

    def test_an_asset_without_meta_is_found(self):
        self.start(**{"Assets/Floor.mat": "%YAML\n", "Assets/Wall.mat": "%YAML\n", "Assets/Wall.mat.meta": "guid: 1\n"})
        self.assertEqual([("meta", "Assets/Floor.mat", None)], self.found("--all"))

    def test_a_path_with_spaces_and_cyrillic_is_checked(self):
        path = "Assets/Сцена один/Логика входа.cs"
        self.start(**{path: "ok\nBAD\nBAD\n"})
        self.assertEqual([("words", path, 2), ("words", path, 3)], self.found("--all"))
        self.assertEqual([("words", path, 3)], self.found(path + ":3-3"))
