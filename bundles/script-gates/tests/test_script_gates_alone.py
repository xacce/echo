"""script-gates as all a project takes of echo: nothing else is in its set, and it checks a repository as it is, with
.rift files, Tests folders, assets with no .meta, spaces and Cyrillic in the paths."""
import json

from echo.testkit import TestCase

DIR = "_echo/local/script-validators/"
RIFT, TEST = "Assets/Сцена один/Логика входа.rift", "Assets/Tests/Проверка входа.cs"
ASSET = "Assets/Материал пола.mat"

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

    def test_only_the_gates_are_installed_and_a_real_repository_is_checked(self):
        passport = {"kinds": ["word"], "grades": ["A"], "description": "No BAD word", "extensions": [".rift", ".cs"]}
        meta = {"kinds": ["no-meta"], "grades": ["B"], "description": "A .meta beside an asset", "extensions": [".mat"]}
        p = self.project(units=["script-gates"], local={"requires": {"script-gates": ">=1"}}, files={
            DIR + "words.json": json.dumps(passport), DIR + "words.py": WORDS,
            DIR + "meta.json": json.dumps(meta), DIR + "meta.py": META,
            RIFT: "ok\nBAD\nBAD\n", TEST: "BAD\n", ASSET: "%YAML\n", "Assets/Стена.mat": "%YAML\n",
            "Assets/Стена.mat.meta": "guid: 1\n"})
        units = json.loads(p.set_path.read_text(encoding="utf-8"))["units"]
        self.assertCountEqual(["gates", "script-gates"], units)
        r = p.run("check")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)

        def found(*argv):
            out = p.tmp / "out"
            r = p.run("gates", "run", *argv, "--out", str(out))
            self.assertEqual(10, r.returncode, r.stdout + r.stderr)
            doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual([], doc["unchecked"])
            return {(v["validator"], v["path"], v["line"]) for v in doc["violations"]}

        self.assertEqual({("words", RIFT, 2), ("words", RIFT, 3), ("words", TEST, 1), ("meta", ASSET, None)},
                         found("--all"))
        self.assertEqual({("words", RIFT, 3)}, found(RIFT + ":3-3"))
