"""The bundle's validator in gates run, with a local script for a model."""
import json
from pathlib import Path

from echo import build
from echo.testkit import STAND_COMMANDS, STAND_PY, TestCase, stand_registry

UNIT = Path(__file__).resolve().parents[1]
PROFILE = UNIT.parent / "analysis" / "analysis-profiles"
CODE = "int Parse(string s)\n{\n    if (s == null) return -1;\n    if (s.Length == 0) return -1;\n    return 1;\n}\n"
# Answers only when the prompt it was given holds `EXPECT`.
AGENT = r'''
import json, os, re, sys
from pathlib import Path

text = sys.stdin.read()
assert os.environ["EXPECT"] in text
out = Path(re.search(r"^OUT: (.+)$", text, re.M)[1].strip())
own = re.findall(r"^- (.+)$", text.split("OWN:")[-1].split("OUT: ")[0], re.M)
records = [dict(type="problem", grade="B", kind="AMBIGUOUS-FAILURE", source="external input", path=path, line=1,
                check="int Parse(string s)", returns=[3, 4], reachable="Parse", why="two causes, one value")
           for path in own]
records.append(dict(type="summary", candidates=len(records), problems=len(records), keep=0, normal=0, findings=0))
out.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
'''


class DefensiveChecks(TestCase):
    tags = ("cpu-low", "disk-low")

    def test_the_passport_and_prompt_are_those_of_the_analysis_profile(self):
        for name in ("defensive-checks.json", "defensive-checks.md"):
            self.assertEqual(build.content(PROFILE / name), build.content(UNIT / "llm-gates" / name), name)

    def check(self, expect, files=None, **local):
        p = self.project(units=["defensive-checks"], local={
            "requires": {"defensive-checks": ">=1"}, "commands": STAND_COMMANDS,
            "configure": {"llm-gates": {"models": [{"model_tag": "review"}], "retries": 0}}, **local},
            files={"src/a.cs": CODE, "_echo/local/src/stand.py": STAND_PY, "_echo/local/stand/review.py": AGENT,
                   **(files or {})})
        stand_registry(p, {"review": "local stand review"})
        out = p.tmp / "reports"
        r = p.run("gates", "run", "src", "--out", str(out), env={"EXPECT": expect})
        self.assertEqual(10, r.returncode, r.stdout + r.stderr)
        doc = json.loads((out / "report.json").read_text(encoding="utf-8"))
        self.assertEqual((["defensive-checks"], []), (doc["validators"], doc["unchecked"]))
        self.assertEqual([("src/a.cs", 1, "B", "AMBIGUOUS-FAILURE")],
                         [(v["path"], v["line"], v["grade"], v["kind"]) for v in doc["violations"]])

    def test_requiring_the_bundle_is_enough_to_run_it(self):
        self.check("# Task: audit defensive checks that hide failures")

    def test_an_override_of_the_analysis_file_moves_with_its_base(self):
        ident = "defensive-checks:llm-gates/defensive-checks.md"
        self.check("# The project's prompt",
                   files={"_echo/local/overrides/prompt.md": "# The project's prompt\n"},
                   override={ident: {"file": "overrides/prompt.md",
                                     "base": build.sha(build.content(PROFILE / "defensive-checks.md"))}})
