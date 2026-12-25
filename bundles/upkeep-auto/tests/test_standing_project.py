"""A project that stands on the last release (v3.3.2), with its own analysis profile and
settings, the limits, tasks, pull requests, matt-flow and the test sweep, moves to this set by echo-install use with
no edit: what it asks echo is answered as before, its chain and its sweep go on, and nothing of upkeep comes along."""
import json
import re
import shutil
import time
from pathlib import Path
from unittest.mock import patch

from echo import install, sets, testkit, trees
from echo.testkit import cleanup_temp_root, environ, module, temp_root
from running_project import ADAPTER, Running

REPO = Path(__file__).resolve().parents[3]
LAST = "v3.3.2"
UNITS = ["analysis", "base", "file-limits", "rust-limits", "dotnet-limits", "unity-limits", "tasks", "pr", "matt-flow",
         "tests-repair", "runner", "tests", "slots"]
UPKEEP = {"upkeep", "upkeep-tasks", "upkeep-auto", "llm-gates", "defensive-checks"}
RUN_TIME = re.compile(r"\d{8}-\d{6}(-\d+)?")  # in the name of an analysis run's folder

CODE = "int Parse(string s)\n{\n    if (s == null) return 0;\n    return 1;\n}\n"
DROPS = CODE.replace("return 0;", "return -1;")
# Every file alone is inside the file limit but big.cs; every pair is over its crate's, project's or assembly's.
MANIFESTS = {"crate/Cargo.toml": "[package]\n", "app/App.csproj": "<Project/>\n",
             "Game/Assets/Core/Core.asmdef": '{"name": "Game.Core"}\n'}
GROWN = {"big.cs": 12, "crate/src/a.rs": 8, "crate/src/b.rs": 8, "app/A.cs": 8, "app/B.cs": 8,
         "Game/Assets/Core/A.cs": 8, "Game/Assets/Core/B.cs": 8}

# The model of the analysis: every `return -1` of the files it is given.
REVIEWER = r'''
import json, re, sys
text = sys.stdin.read()
out = re.search(r"^OUT: (.+)$", text, re.M)[1].strip()
found = []
for path in re.findall(r"^- (.+)$", text.split("OWN:")[-1].split("OUT: ")[0], re.M):
    for n, line in enumerate(open(path, encoding="utf-8").read().split("\n"), 1):
        if "return -1" in line:
            found.append(dict(type="problem", grade="A", kind="SILENT-RETURN", path=path, line=n, check=line.strip(),
                              source="external input", reachable="Parse", why="null looks like a number"))
found.append(dict(type="summary", candidates=len(found), problems=len(found), keep=0, normal=0, findings=0))
open(out, "w", encoding="utf-8").write("".join(json.dumps(r) + "\n" for r in found))
'''

# The agent of a matt-flow chain.
AGENT = r'''
import json, os, subprocess, sys
from pathlib import Path


def echo(*args):
    return subprocess.check_output([sys.executable, "_echo/client/echo.py", *args], encoding="utf-8")


tid = os.environ["ECHO_TASK_SCOPE"]
task = json.loads(echo("tasks", "show", tid, "--json"))
if task["type"] == "work":
    Path("src/" + task["title"] + ".cs").write_text("int Made;\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], check=True)
    subprocess.run(["git", "commit", "-qm", task["title"]], check=True)
    echo("tasks", "section", tid, "result", "Made")
elif task["type"] == "owner-check":
    echo("tasks", "section", tid, "opinion", "OK")
else:
    assert task["type"] == "chain-end", task["type"]
echo("tasks", "move", tid, "done")
'''


class StandingProject(Running):
    tags = ("cpu-mid", "disk-mid")

    @classmethod
    def setUpClass(cls):
        tmp = temp_root()
        cls.addClassCleanup(cleanup_temp_root, tmp)
        cls.tree = trees.archive(REPO, LAST, tmp / "old")
        store = tmp / "store"
        units = trees.discover(cls.tree)
        needed = {n: units[n] for n in sets.closure(units, UNITS)}
        # Windows can briefly lock a newly written artifact during the atomic rename.
        for attempt in range(3):
            try:
                trees.build_units(needed, units, store, "release:" + LAST[1:])
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.1)
        cls.old = sets.document(list(needed.values())), store

    def start(self, **local):
        """The project on the last release, on its dev branch."""
        profile = self.tree / "bundles/analysis/analysis-profiles/defensive-checks.json"
        self.p = p = self.project(under=self.old, local={
            "requires": dict.fromkeys(UNITS, ">=1"),
            "commands": {**testkit.STAND_COMMANDS, "fake": "adapter:fake"},
            "contrib": {"tests:adapters": [{"id": "fake", "value": {"name": "fake", "command": "fake"}}]},
            "configure": {
                "analysis": {"models": [{"model_tag": "reviewer"}], "parallel": 1, "retries": 0, "max_lines": 100,
                             "analyses": [{"name": "custom", "profile": "mine", "paths": ["src"], "block": ["A"],
                                           "exclude": ["src/gen"], "notes": "own notes"}]},
                "file-limits": {"max_lines": 10, "extensions": [".cs", ".rs"]}, "rust-limits": {"max_lines": 15},
                "dotnet-limits": {"max_lines": 15}, "unity-limits": {"max_lines": 15},
                "slots": {"count": 2, "tags": {"Work": [1], "ARC": [2]}},
                "tests-repair": {"sweep": True, "sweep_pause": 0, "sweep_per_day": 0},
                "pr": {"dev": "develop", "gh_user": "owner"}, "runner": {"poll_seconds": 0.05}},
            **local},
            files={"_echo/local/src/adapter.py": ADAPTER, "all.fake": "one\ntwo\n", "src/a.cs": CODE,
                   "src/gen/g.cs": DROPS, "_echo/local/analysis-profiles/mine.md": "# Project review",
                   "_echo/local/analysis-profiles/mine.json": profile.read_text(encoding="utf-8"),
                   **MANIFESTS, **dict.fromkeys(GROWN, "x\n")})
        agent, reviewer = testkit.stand_in(p, "agent", AGENT), testkit.stand_in(p, "reviewer", REVIEWER)
        testkit.stand_registry(p, {**dict.fromkeys(["low", "medium", "high", "review", "text"], agent),
                                   "reviewer": reviewer}, ["matt-flow", "tests-repair"], in_process=True)
        p.git("add", "-A")
        p.git("commit", "-qm", "stand")
        p.git("switch", "-qc", "develop")
        r = p.run("tests", "owners", "base")  # a project of some chains has it: its first one made it
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        if p.git("status", "--porcelain"):
            p.git("add", "-A")
            p.git("commit", "-qm", "owners")
        self.origin("tests-repair")

    def upgrade(self):
        """echo-install use of a release with every unit of this set, and its commit. The artifacts are supplied
        locally in place of a download."""
        p, current = self.p, self.project()
        p.git("pull", "-q", "--ff-only", "origin", "develop")
        shutil.copytree(current.home / "store", p.home / "store", dirs_exist_ok=True)
        installer = install.Installer(p.home, confirm=lambda lines: True)
        offered = json.loads(current.set_path.read_text(encoding="utf-8"))
        self.assertLessEqual(UPKEEP, set(offered["units"]))
        with patch.object(installer, "resolve", return_value=offered):
            installer.use(p.root, {"release": "0.0.0"})
        p.set_path = installer.store / "sets" / (sets.set_hash(trees.read_pin(p.root)) + ".json")
        hooks = environ({"ECHO_HOME": str(p.home)})  # the git hooks installed by use
        hooks.__enter__()
        self.addCleanup(hooks.__exit__, None, None, None)
        p.git("add", "-A")
        p.git("commit", "-q", "-m", "upgrade")
        p.git("push", "-q", "origin", "develop")

    def ask(self, *argv, code=0, input="") -> tuple[int, str, str]:
        """What a person or a git hook gets: exit code, stdout, stderr."""
        r = self.p.run(*argv, env=self.env, input=input)
        self.assertEqual(code, r.returncode, (argv, r.stdout, r.stderr))
        return r.returncode, RUN_TIME.sub("TIME", r.stdout), RUN_TIME.sub("TIME", r.stderr)

    def as_before(self, answer, **local):
        """ANSWER() is the same on the last release and after the move."""
        self.start(**local)
        before = answer()
        self.upgrade()
        self.maxDiff = None
        self.assertEqual(before, answer())

    def clean_and_grown(self, *argv) -> list:
        """The answer on the project as it is, and with files over every one of its limits staged."""
        clean = self.ask(*argv)
        for path, lines in GROWN.items():
            self.p.write(path, "x\n" * lines)
        self.p.git("add", *GROWN)
        grown = self.ask(*argv, code=2)
        self.p.git("reset", "-q", "--hard")
        return [clean, grown]

    def pull_request(self, code, *versions) -> list:
        """The answers of `pr open` on a branch that commits these versions of src/a.cs one after another; CODE: the
        exit code of the first, the others pass."""
        p, seen = self.p, []
        Path(self.env["PRS"]).unlink(missing_ok=True)
        p.git("switch", "-qc", "task/x")
        for text in versions:
            p.write("src/a.cs", text)
            p.git("commit", "-qam", "change")
            seen.append(self.ask("pr", "open", "--title", "t", code=0 if seen else code))
        p.git("switch", "-q", "develop")
        p.git("branch", "-qD", "task/x")
        p.git("push", "-q", "origin", "--delete", "task/x")
        return seen

    def test_the_move_edits_nothing_of_the_projects_own(self):
        self.start()
        self.upgrade()
        self.assertEqual("", self.p.git("diff", "--name-only", "HEAD~1", "--", "_echo/local", "src"))
        self.assertNotEqual("", self.p.git("diff", "--name-only", "HEAD~1"))

    def test_nothing_of_upkeep_comes_along(self):
        self.start()
        before = set(trees.read_pin(self.p.root)["units"])
        self.upgrade()
        self.assertEqual(before | {"gates", "script-gates"}, set(trees.read_pin(self.p.root)["units"]))
        for argv in (["explain", "tasks:types"], ["explain", "runner:services"], ["check"]):
            self.assertNotIn("upkeep", self.call(*argv))

    def test_a_type_of_the_projects_own_named_critic_stays_its_own(self):
        """matt-flow's plan critic is new since the last release; its type takes no name a project may have given."""
        self.start(contrib={
            "tests:adapters": [{"id": "fake", "value": {"name": "fake", "command": "fake"}}],
            "tasks:types": [{"id": "critic", "value": {"type": "critic", "command": "fake", "model_tag": "low"}}]})
        self.call("tasks", "add", "Before", "--type", "critic")

        def asked():
            self.call("tasks", "show", "1")
            self.call("tasks", "status")
            return [{k: v for k, v in t.items() if k != "times"} for t in json.loads(self.call("tasks", "list", "--json"))]
        before = asked()
        self.upgrade()
        self.assertEqual(before, asked())
        self.call("tasks", "add", "After", "--type", "critic")
        self.assertEqual([("Before", "critic"), ("After", "critic")], [(t["title"], t["type"]) for t in self.tasks()])
        self.call("tasks", "move", "1", "dropped")
        self.assertIn("critic", self.plan("first", critic=True)[0])  # matt-flow's own beside it

    def test_check_answers_as_before(self):
        self.as_before(lambda: self.clean_and_grown("check"))

    def test_the_commit_hook_answers_as_before(self):
        self.as_before(lambda: self.clean_and_grown("git-hook", "pre-commit"))

    def test_the_session_hook_answers_as_before(self):
        def session():
            answer = self.ask("agents", "session", input='{"source": "startup"}')
            self.assertIn("catalog prompt", answer[1])
            return answer
        self.as_before(session)

    def test_an_analysis_run_answers_as_before(self):
        def run():
            answer = self.ask("analysis", "run", "--out", str(self.p.tmp / "out"))
            shutil.rmtree(self.p.tmp / "out")
            return answer
        self.as_before(run)

    def test_the_analysis_gate_answers_as_before(self):
        def gate():
            stopped, passed = self.pull_request(1, DROPS, CODE.replace("return 1;", "return 2;"))
            self.assertIn("src/a.cs:3: A SILENT-RETURN", stopped[2])
            return stopped, passed
        self.as_before(gate)

    def test_a_disabled_analysis_gate_stays_disabled(self):
        self.as_before(lambda: self.pull_request(0, DROPS), disable=["analysis:gate"])

    def plan(self, name, **more) -> tuple[dict, list[dict]]:
        """A planned chain: what the plan answers and the drafts it made."""
        known = {t["id"] for t in self.tasks()}
        plan = self.p.tmp / "plan.json"
        plan.write_text(json.dumps({"name": name, "unit": "u", **more, "tasks": [
            {"key": "a", "title": name, "model_tag": "medium", "body": "Make it."}]}), encoding="utf-8")
        said = json.loads(self.call("matt-flow", "plan", str(plan)))
        return said, [t for t in self.tasks() if t["id"] not in known]

    def release(self, said):
        """The command the plan names, as the person who reads it runs it."""
        self.call(*said["release"].split("echo.py ")[1].split())

    def of(self, chain) -> list[dict]:
        return [t for t in self.tasks() if f"chain:{chain}" in t["labels"]]

    def said(self) -> str:
        return super().said() + "\n--- sweep\n" + self.p.run("tests-repair", "sweep", "--json", env=self.env).stdout

    def swept(self) -> int:
        """The number of the last finished sweep."""
        return (module("tests-repair.sweep").read(self.api).get("last") or {"id": 0})["id"]

    def sweep(self) -> dict:
        """What the sweep answers, but for the state of ARC's request: ARC goes on without the runner."""
        said = json.loads(self.call("tests-repair", "sweep", "--json"))
        return {k: said[k] for k in ("on", "current", "blocked", "last", "next")}

    def test_a_chain_is_planned_as_before(self):
        self.start()
        first = self.plan("first")
        self.upgrade()
        self.maxDiff = None
        self.assertEqual(plain(first, "first"), plain(self.plan("second"), "second"))

    def test_a_chain_released_before_the_move_lands_after_it(self):
        self.start()
        self.release(self.plan("first")[0])
        self.runner()
        self.until("landed chain", lambda: self.of("first")[-1]["status"] == "done")
        self.stop_runner()
        self.release(self.plan("second")[0])
        before = self.tasks()
        self.upgrade()
        self.assertEqual(before, self.tasks())

        self.runner()
        # As with every release that raises a unit's api: a chain released before it waits for the command named here.
        named = self.until("held chain", lambda: re.search(r"waiting #\d+ why=.*echo\.py (tasks chain \d+ build)",
                                                           super(StandingProject, self).said()))
        self.call(*named[1].split())
        self.until("landed chain", lambda: self.of("second")[-1]["status"] == "done")
        self.stop_runner()
        first, second = self.of("first"), self.of("second")
        self.assertEqual({"done"}, {t["status"] for t in first + second})
        self.assertEqual([sorted(t["fields"]) for t in first], [sorted(t["fields"]) for t in second])
        for name in ("first", "second"):
            self.assertEqual("int Made;", self.show("develop", f"src/{name}.cs").strip())

    def test_a_sweep_stopped_half_way_ends_after_the_move(self):
        self.start()
        self.call("slots", "init")  # ARC takes prepared slots only
        self.runner()
        self.until("sweep", lambda: module("tests-repair.sweep").read(self.api).get("current"))
        self.stop_runner()
        sweep, swept = self.sweep(), self.swept()
        self.assertIs(True, sweep["on"])
        self.assertTrue(sweep["current"], sweep)
        self.upgrade()
        self.assertEqual(sweep, self.sweep())

        self.runner()
        self.until("the end of the sweep", lambda: self.swept() > swept)
        self.stop_runner()
        self.assertEqual({"fake:one": "passed", "fake:two": "passed"}, self.sweep()["last"]["results"])


def plain(planned, name):
    """A planned chain without what differs between two of one content: its name, the tasks' numbers and the time."""
    said, tasks = planned
    first = tasks[0]["id"]

    def of(value):
        if isinstance(value, dict):
            return {k: of(v) for k, v in value.items() if k not in ("created", "updated")}
        if isinstance(value, list):
            return [of(v) for v in value]
        if isinstance(value, int) and not isinstance(value, bool) and value >= first:
            return f"#{value - first}"
        return re.sub(r"(?<=#)\d+|(?<=release )\d+", lambda m: f"+{int(m[0]) - first}", value.replace(name, "NAME")) \
            if isinstance(value, str) else value
    return of(said), of(tasks)
