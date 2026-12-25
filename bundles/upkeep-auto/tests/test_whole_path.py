"""Everything of the gates and upkeep installed on one real project: the running runner calls upkeep by itself, both
kinds of gate find, stand-in agents repair and the chains land in dev, once. A release goes through the same runner
beside an upkeep chain that is still open. No model is called."""
import io
import json

from echo import testkit
from echo.testkit import TestCase, module
from running_project import ADAPTER, Running

SCRIPTS, PROMPTS = "_echo/local/script-validators/", "_echo/local/llm-gates/"
TEXT, CODE = "docs/пример file.txt", "src/два слова.cs"

# A script validator: no BAD word.
WORDS = r'''
import json, sys
from pathlib import Path
for e in json.load(sys.stdin)["entries"]:
    lines = Path(e["path"]).read_text(encoding="utf-8").splitlines()
    for a, b in e["ranges"] or [[1, len(lines)]]:
        for n in range(a, min(b, len(lines)) + 1):
            if "BAD" in lines[n - 1]:
                print(json.dumps(dict(path=e["path"], line=n, kind="word", grade="A", why="a BAD word")))
'''

# The model of the prompt validator: no value is dropped.
REVIEWER = r'''
import json, re, sys
from pathlib import Path
text = sys.stdin.read()
out = Path(re.search(r"^OUT: (.+)$", text, re.M)[1].strip())
found = []
for path, ranges in json.loads(re.search(r"^LINES: (.+)$", text, re.M)[1]).items():
    lines = Path(path).read_text(encoding="utf-8").splitlines()
    for a, b in ranges:
        for n in range(a, min(b, len(lines)) + 1):
            if "DROP" in lines[n - 1]:
                found.append(dict(type="problem", grade="A", kind="DROP", source="input", path=path, line=n,
                                  check=lines[n - 1], reachable="always", why="the value is lost"))
found.append(dict(type="summary", candidates=len(found), problems=len(found), keep=0, normal=0, findings=0))
out.write_text("".join(json.dumps(r) + "\n" for r in found), encoding="utf-8")
'''

# Every other agent. With HOLD in its environment a repair stays unfinished until the task HOLD names is done.
AGENT = r'''
import json, os, subprocess, sys, time
from pathlib import Path


def echo(*args):
    return subprocess.check_output([sys.executable, "_echo/client/echo.py", *args], encoding="utf-8")


tid = os.environ["ECHO_TASK_SCOPE"]
kind = json.loads(echo("tasks", "show", tid, "--json"))["type"]
if kind == "upkeep-fix":
    hold = os.environ.get("HOLD")
    if hold:
        Path(os.environ["HELD"]).touch()
        deadline = time.monotonic() + 200
        while not Path(hold).exists():
            assert time.monotonic() < deadline, "the release did not end beside the open repair"
            time.sleep(0.1)
    for path in subprocess.check_output(["git", "ls-files", "-z", "docs", "src"]).decode().split("\0")[:-1]:
        text = Path(path).read_text(encoding="utf-8")
        Path(path).write_text(text.replace("BAD", "good").replace("DROP", "keep"), encoding="utf-8")
    subprocess.run(["git", "commit", "-qam", "repair"], check=True)
    echo("tasks", "section", tid, "result", "Repaired")
    echo("upkeep-tasks", "check", tid)
elif kind == "owner-check":
    echo("tasks", "section", tid, "opinion", "OK")
elif kind == "release":
    # Echo's data in git (the tests unit's owners) belongs to the work, as an agent is told when it hands in without.
    subprocess.run(["git", "add", "-A"], check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode:
        subprocess.run(["git", "commit", "-qm", "echo data"], check=True)
    echo("tasks", "section", tid, "result", "Nothing to change")
else:
    assert kind == "chain-end", kind
echo("tasks", "move", tid, "done")
'''


class WholePath(Running):
    tags = ("cpu-mid", "disk-mid")

    def start(self, files, **auto):
        units = ["upkeep-auto", "upkeep", "upkeep-tasks", "script-gates", "llm-gates", "defensive-checks",
                 "file-limits", "runner", "matt-flow", "tests", "versions", "pr", "slots", "tasks"]
        self.p = p = self.project(units=units, local={
            "requires": dict.fromkeys(units, ">=1"),
            "commands": {**testkit.STAND_COMMANDS, "fake": "adapter:fake"},
            "contrib": {"tests:adapters": [{"id": "fake", "value": {"name": "fake", "command": "fake"}}]},
            "configure": {"upkeep-auto": auto, "upkeep": {"validators": ["words", "review"]},
                          "llm-gates": {"models": [{"model_tag": "reviewer"}], "retries": 0,
                                        "validators": {"review": {"paths": ["src"]}}},
                          "slots": {"count": 3, "tags": {"Work": [1], "Upkeep": [2, 3]}},
                          "versions": {"scheme": "counter"}, "runner": {"poll_seconds": 0.05},
                          "pr": {"dev": "develop", "staging": "main", "gh_user": "owner"}}},
            files={"_echo/local/src/adapter.py": ADAPTER, "all.fake": "one\ntwo\n",
                   SCRIPTS + "words.py": WORDS,
                   SCRIPTS + "words.json": json.dumps({"extensions": [".txt"], "description": "No BAD word",
                                                      "kinds": ["word"], "grades": ["A"]}),
                   PROMPTS + "review.md": "Find the values that are dropped.",
                   PROMPTS + "review.json": json.dumps({"kinds": ["DROP"], "grades": ["A"], "sources": ["input"]}),
                   **files})
        agent, reviewer = testkit.stand_in(p, "agent", AGENT), testkit.stand_in(p, "reviewer", REVIEWER)
        testkit.stand_registry(p, {**dict.fromkeys(["medium", "review", "high", "text"], agent),
                                   "reviewer": reviewer}, ["upkeep-tasks", "matt-flow"], in_process=True)
        p.git("add", "-A")
        p.git("commit", "-qm", "stand")
        p.git("switch", "-qc", "develop")
        self.origin("upkeep-auto")

    def land(self):
        """The runner runs until what a script and a prompt find is landed, a chain each. It goes on."""
        self.start({TEXT: "one\nBAD\nthree\n", CODE: "keep(a);\nDROP(b);\n"}, enabled=True, interval=1, per_day=0)
        self.runner()
        self.until("two landed chains", lambda: [t["status"] for t in self.tasks("land")] == ["done", "done"])

    def test_the_runner_finds_repairs_and_lands_in_dev(self):
        self.land()
        self.stop_runner()
        self.assertEqual("one\ngood\nthree", self.show("develop", TEXT).strip())
        self.assertEqual("keep(a);\nkeep(b);", self.show("develop", CODE).strip())
        self.assertEqual({"done"}, {t["status"] for t in self.tasks()})
        found = [json.loads(self.call("upkeep-tasks", "result", str(t["id"]))) for t in self.tasks("upkeep-scan")]
        fixed = [(f["validator"], f["path"], f["line"]) for scan in found for f in scan.get("fixed", [])]
        self.assertCountEqual([("words", TEXT, 2), ("review", CODE, 2)], fixed)

    def test_the_next_run_does_not_take_the_same_code_again(self):
        self.land()
        landed, started = [t["id"] for t in self.tasks()], len(self.calls())
        self.until("next calls of upkeep", lambda: len(self.calls()) > started + 1)  # one began after the landing
        self.stop_runner()
        self.assertEqual(2, len(self.tasks("upkeep-fix")))
        self.assertEqual(landed, [t["id"] for t in self.tasks()])
        preview = json.loads(self.call("upkeep", "run", "--dry-run"))
        self.assertEqual([], preview["picks"])
        self.assertEqual([], preview["review"])
        self.assertEqual(landed, [t["id"] for t in self.tasks()])

    def test_a_release_starts_and_ends_beside_an_open_upkeep_chain(self):
        self.start({TEXT: "one\nBAD\n", CODE: "keep(a);\n"}, enabled=True)
        held, released = self.p.tmp / "held", self.p.tmp / "released"
        self.env.update(HELD=str(held), HOLD=str(released))
        self.runner()
        self.until("repair at work", held.exists)
        tid = json.loads(self.call("tasks", "add", "Release", "--type", "release", "--json"))["id"]
        self.call("tasks", "release", str(tid))
        release, = self.until("release", lambda: [t for t in self.tasks("release") if t["status"] == "done"])
        self.assertIs(True, release["fields"].get("released"), release)
        self.assertEqual("v1", release["fields"]["version"])
        self.assertEqual(["work"], [t["status"] for t in self.tasks("upkeep-fix")])
        self.assertEqual(["open"], [t["status"] for t in self.tasks("land")])
        self.assertEqual("one\nBAD", self.show("main", TEXT).strip())  # it took dev as it was

        released.touch()
        self.until("landed chain", lambda: [t["status"] for t in self.tasks("land")] == ["done"])
        self.stop_runner()
        self.assertEqual({"done"}, {t["status"] for t in self.tasks()})
        self.assertEqual("one\ngood", self.show("develop", TEXT).strip())
        self.assertEqual("one\nBAD", self.show("main", TEXT).strip())  # for the next version

    def calls(self) -> list[str]:
        """The calls of upkeep in the service's log."""
        log, = self.p.root.rglob("service-upkeep-auto-serve.log")
        return [line for line in log.read_text(encoding="utf-8").splitlines() if line.endswith(": upkeep run")]


class ReleaseWaits(TestCase):
    """The key `dev`, as the runner's take() keeps it: what an upkeep chain costs a release beside an ordinary one.
    The runner's Probe launches nothing."""
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        class Probe(module("runner.loop").Runner):
            def launch(self, tid, message="", resume=False):
                rid = self.runs.add_run(tid, backend="script", model="local stand agent", cwd=str(self.root))
                self.store.mark_started(tid, rid)
                self.taken.append(tid)
                return True

        p = self.project(units=["upkeep-auto"], local={
            "requires": dict.fromkeys(["upkeep-auto", "upkeep-tasks", "matt-flow", "runner"], ">=1")})
        api = p.api("runner")
        self.upkeep, self.flow = module("upkeep-tasks.upkeep"), module("upkeep-tasks.upkeep").flow
        self.flow.bind(p.api("upkeep-tasks").of("matt-flow"))
        self.store = module("tasks.store").Store(api, scoped=False)
        self.addCleanup(self.store.close)
        self.runner = Probe(api, self.store, dict(api.settings), out=io.StringIO())
        self.runner.taken = []

    def release(self, tid) -> int:
        for t in self.store.release_order(tid):
            self.store.move(t, "open")
        self.store.released(tid, "static")
        return tid

    def upkeep_chain(self) -> int:
        """The repair chain of a scan, as upkeep-tasks makes it: its land task."""
        scan = self.store.add("Check upkeep entries", "upkeep-scan", fields={"token": "0123456789ab"})
        self.upkeep.make_plan(self.flow.tasks("show", str(scan)), {"violations": [{"path": "a", "line": 1}]}, "HEAD")
        self.store.move(scan, "dropped", reason="only its chain is played here")
        return self.release(self.store.get(scan)["fields"]["plan"]["land"])

    def ordinary_chain(self) -> int:
        plan = self.flow.temp_text(json.dumps({"name": "ordinary", "title": "Ordinary", "unit": "a unit", "tasks": [
            {"key": "one", "title": "One", "body": "do it", "model_tag": "medium"}]}))
        self.addCleanup(plan.unlink)
        return self.release(self.flow.plan(plan)["land"])

    def take(self) -> list[int]:
        before = len(self.runner.taken)
        self.runner.take()
        return self.runner.taken[before:]

    def types(self, tids) -> list[str]:
        return [self.store.get(t)["type"] for t in tids]

    def done(self, tid):
        run, = [r for r in self.runner.runs.open_runs() if r["task"] == tid]
        self.runner.runs.end_run(run["id"], "ended", 0)
        self.store.move(tid, "done")

    def up_to_the_merge(self, land):
        """Plays the chain until only its merge step is ready."""
        merge = self.store.get(land)["fields"]["merge"]
        while any(self.store.get(d)["status"] != "done" for d in self.store.get(merge)["deps"]):
            for tid in self.take():
                self.done(tid)

    def held(self, chain) -> list[str]:
        """The steps of the chain that a release added during its merge waits for."""
        self.up_to_the_merge(chain())
        merge, = self.take()
        release = self.release(self.store.add("Release", "release"))
        steps, taken = [], [merge]
        while taken != [release]:
            step, = taken
            steps += self.types(taken)
            self.assertEqual([], self.take())
            self.assertIn(f"waits for dev held by #{step}", self.store.exclusion().waits(release)["text"])
            self.done(step)
            taken = self.take()
        self.done(release)
        return steps

    def test_a_started_merge_holds_a_release_as_long_as_any_chains(self):
        steps = self.held(self.ordinary_chain)
        self.assertEqual(["merge-dev", "post-merge-tests", "land"], steps)
        self.assertEqual(steps, self.held(self.upkeep_chain))

    def test_a_release_goes_before_an_upkeep_merge_not_started(self):
        self.up_to_the_merge(self.upkeep_chain())
        release = self.release(self.store.add("Release", "release"))
        self.assertEqual([release], self.take())
        self.done(release)
        self.assertEqual(["merge-dev"], self.types(self.take()))


if __name__ == "__main__":
    import unittest
    unittest.main()
