"""Exercise the installed kind through gates run, with only a local script for a model."""
import json
from pathlib import Path

from echo.testkit import STAND_COMMANDS, STAND_PY, TestCase, stand_registry

PROFILE = {"grades": ["A", "B"], "kinds": ["DROP", "HIDE"], "sources": ["input"]}
FILE = "src/два слова.cs"
AGENT = r'''
import json, re, sys
from pathlib import Path

text = sys.stdin.read()
assert "Review the input." in text
out = Path(re.search(r"^OUT: (.+)$", text, re.M)[1].strip())
own = re.findall(r"^- (.+)$", text.split("OWN:")[-1].split("OUT: ")[0], re.M)
lines = json.loads(re.search(r"^LINES: (.+)$", text, re.M)[1])
assert sorted(lines) == sorted(own)
records = []
for path in own:
    source = Path(path).read_text(encoding="utf-8").splitlines()
    for first, last in lines[path]:
        for n in range(first, last + 1):
            records.append(dict(type="problem", grade="A", kind="DROP", source="input", path=path,
                                line=n, check=source[n-1], reachable="parse", why="value lost"))
records.append(dict(type="summary", candidates=len(records), problems=len(records), keep=0, normal=0, findings=0))
out.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
'''


class PromptGates(TestCase):
    tags = ("cpu-low", "disk-low")

    def start(self, profile=PROFILE, files=None, **settings):
        cfg = {"models": [{"model_tag": "review"}], "retries": 0, **settings}
        self.p = self.project(units=["llm-gates"], local={
            "requires": {"llm-gates": ">=1"}, "configure": {"llm-gates": cfg}, "commands": STAND_COMMANDS},
            files={"_echo/local/src/stand.py": STAND_PY, "_echo/local/stand/review.py": AGENT,
                   "_echo/local/llm-gates/check.md": "Review the input.",
                   "_echo/local/llm-gates/check.json": json.dumps(profile),
                   FILE: "one\ntwo\nthree\nfour\nfive\nsix\n", **(files or {})})
        stand_registry(self.p, {"review": "local stand review"})
        self.out = self.p.tmp / "reports"

    def gates(self, *args, code=10, **env):
        r = self.p.run("gates", "run", *args, "--out", str(self.out), env=env)
        doc = json.loads((self.out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual(code, r.returncode, (doc, r.stdout, r.stderr))
        self.assertEqual(code, doc["exit"])
        return doc

    def test_ranges_are_sized_by_asked_lines(self):
        self.start(max_lines=2)
        doc = self.gates(FILE + ":1-1,4-6")
        self.assertEqual(["check"], doc["validators"])
        self.assertEqual([1, 4, 5, 6], [v["line"] for v in doc["violations"]])
        self.assertEqual(2, len(list(self.out.rglob("*.jsonl"))))
