import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git, tags

SOURCE = Path(__file__).resolve().parent.parent

HOOK_LOG = """import json, os, sys
if os.environ.get("HOOK_REFUSE") and os.environ["ECHO_TRIGGER"] == "echo:task-pre-move":
    print("not now"); sys.exit(1)
keys = ("ECHO_TRIGGER", "ECHO_TASK_ID", "ECHO_TASK_FROM", "ECHO_TASK_TO", "ECHO_TASK_CHANGE", "ECHO_FINDING_ID",
        "ECHO_TASK_SCOPE")
with open(os.environ["HOOK_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({k: os.environ[k] for k in keys if k in os.environ}) + "\\n")
"""


class TaskTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(self.repo, "config", k, v)
        install(SOURCE, self.repo, ["tasks"])
        self.hook_log = self.tmp / "hooks.jsonl"

    def run_tasks(self, *args, cwd=None, scope=None, check=True, env=None) -> subprocess.CompletedProcess:
        e = {**os.environ, "HOOK_LOG": str(self.hook_log), **(env or {})}
        e.pop("ECHO_ROOT", None)
        e.pop("ECHO_TASK_SCOPE", None)
        if scope is not None:
            e["ECHO_TASK_SCOPE"] = str(scope)
        r = subprocess.run([sys.executable, str((cwd or self.repo) / "_echo/echo.py"), "run", "tasks", *args],
                           cwd=cwd or self.repo, capture_output=True, text=True, encoding="utf-8", env=e)
        if check and r.returncode != 0:
            self.fail(f"tasks {args}: {r.stdout}{r.stderr}")
        return r

    def out(self, *args, **kw) -> str:
        return self.run_tasks(*args, **kw).stdout.strip()

    def js(self, *args, **kw):
        return json.loads(self.out(*args, "--json", **kw))

    def hooks(self) -> list[dict]:
        if not self.hook_log.exists():
            return []
        return [json.loads(x) for x in self.hook_log.read_text(encoding="utf-8").splitlines()]

    def bind(self, *events: str) -> None:
        (self.repo / "_echo/scripts/hook_log.py").write_text(HOOK_LOG, encoding="utf-8")
        for ev in events:
            subprocess.run([sys.executable, "_echo/echo.py", "trigger", "add", f"echo:{ev}", "scripts/hook_log.py"],
                           cwd=self.repo, check=True, capture_output=True)

    @tags("slow")
    def test_graph_ready_and_moves(self):
        self.assertEqual(self.out("add", "Form", "--label", "ui", "--body", "Posts to /login."), "1")
        self.out("add", "API", "--field", "agent=codex", "--field", 'fallback=["claude"]')
        self.out("add", "Login", "--type", "feature", "--dep", "1", "--dep", "2")
        self.out("dep", "1", "2")
        self.assertEqual([t["id"] for t in self.js("list", "--ready")], [])  # drafts
        self.assertEqual(self.js("release", "1"), [2, 1])
        self.assertEqual(self.js("show", "3")["status"], "draft")
        self.assertEqual([t["id"] for t in self.js("list", "--ready")], [2])
        t = self.js("show", "2")
        self.assertEqual(t["fields"], {"agent": "codex", "fallback": ["claude"]})
        self.assertEqual(t["dependents"], [1, 3])
        self.assertEqual(self.js("show", "1")["sections"][0]["text"], "Posts to /login.")

        r = self.run_tasks("move", "2", "done", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("cannot move from 'open' to 'done'", r.stderr)
        self.out("move", "2", "work")
        self.out("move", "2", "done", "--reason", "merged")
        self.assertEqual([t["id"] for t in self.js("list", "--ready")], [1])
        self.assertIn("dependency cycle", self.run_tasks("dep", "2", "3", check=False).stderr)
        self.assertEqual([e["event"] for e in self.js("log", "2")], ["created", "moved", "moved", "moved"])
        self.assertEqual(set(self.js("show", "2")["times"]), {"draft", "open", "work", "done"})

    @tags("slow")
    def test_sections_open_at_a_status(self):
        self.out("add", "API")
        self.out("section", "1", "wishes", "Try an empty password.", "--opens-at", "done")
        self.assertEqual(self.js("show", "1")["sections"], [])
        self.assertEqual(len(self.js("show", "1", "--all")["sections"]), 1)
        self.assertEqual(self.js("show", "1", "--all", scope=1)["sections"], [])
        self.out("release", "1")
        self.out("move", "1", "work")
        self.out("move", "1", "done")
        self.out("move", "1", "repeat")
        self.assertEqual(self.js("show", "1", scope=1)["sections"][0]["text"], "Try an empty password.")
        self.out("section", "1", "wishes", "And a long one.", "--append")
        self.assertIn("\n\nAnd a long one.", self.js("show", "1")["sections"][0]["text"])

    @tags("slow")
    def test_scope(self):
        self.out("add", "base")
        self.out("add", "mine", "--dep", "1")
        self.out("add", "other")
        self.assertEqual([t["id"] for t in self.js("list", scope=2)], [1, 2])
        self.assertIn("no task 3", self.run_tasks("show", "3", scope=2, check=False).stderr)
        self.assertIn("only it and the tasks you made", self.run_tasks("label", "1", "x", scope=2, check=False).stderr)
        self.out("label", "2", "x", scope=2)
        self.assertEqual(self.out("add", "sub", scope=2), "4")
        self.out("field", "4", "k", "v", scope=2)
        self.assertEqual([t["id"] for t in self.js("list", scope=2)], [1, 2, 4])

    @tags("slow")
    def test_static_chain_takes_no_new_tasks(self):
        self.out("add", "API")
        self.out("add", "Login", "--dep", "1")
        self.out("add", "Docs")
        self.assertEqual(self.js("release", "2"), [1, 2])
        self.assertEqual(self.out("chain", "2"), "chain #2: static")
        for args, scope in ((("add", "More", "--dep", "1"), None), (("dep", "3", "1"), None),
                            (("dep", "2", "3"), None), (("add", "Sub"), 1)):
            r = self.run_tasks(*args, scope=scope, check=False)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("released as static", r.stderr)
        self.assertIn('run tasks finding 1 "..."', self.run_tasks("add", "Sub", scope=1, check=False).stderr)
        self.assertEqual(self.out("add", "Unrelated"), "4")
        self.out("finding", "1", "the token is stored in plain text", scope=1)
        self.assertIn("user's call", self.run_tasks("chain", "2", "dynamic", scope=2, check=False).stderr)

        self.out("chain", "2", "dynamic")
        self.assertEqual(self.js("show", self.out("add", "More", "--dep", "1"))["status"], "open")
        self.assertEqual(self.js("show", self.out("add", "Sub", scope=1))["status"], "open")
        self.out("dep", "3", "1")

    @tags("slow")
    def test_suspend_and_resume_a_chain(self):
        self.out("add", "API")
        self.out("add", "Login", "--dep", "1")
        self.out("add", "Docs")
        self.out("release", "2")
        self.assertEqual(self.out("chain", "1", "suspend"), "chain #2: suspended")  # any task of the chain names it
        self.assertEqual(self.out("chain", "2", "suspend"), "chain #2: already suspended")
        self.assertEqual(self.out("chain", "2"), "chain #2: static, suspended")
        self.assertEqual([t["suspended"] for t in self.js("list")], [[2], [2], []])
        self.assertEqual([t["status"] for t in self.js("list")], ["open", "open", "draft"])  # statuses stay
        self.assertIn("[suspended #2]", self.out("list"))
        self.assertIn("suspended: chain #2", self.out("show", "1"))
        self.assertNotIn("suspended", self.out("show", "3"))
        self.assertEqual(self.js("show", "2")["waits_for_suspended"], [2])  # it waits for open task 1, of chain 2
        self.assertNotIn("waits for", self.out("show", "2"))  # but it is held itself: that says it
        self.assertIn("not from a task run", self.run_tasks("chain", "2", "resume", scope=2, check=False).stderr)
        self.assertIn("in no chain going: it was not released", self.run_tasks("chain", "3", "suspend", check=False).stderr)
        self.assertEqual(self.js("chain", "2", "resume"), {"root": 2, "suspended": False, "changed": True})
        self.assertEqual(self.out("chain", "2", "resume"), "chain #2: already running")
        self.assertEqual([t["suspended"] for t in self.js("list")], [[], [], []])
        self.assertEqual([e["event"] for e in self.js("log", "2")][-2:], ["chain_suspended", "chain_resumed"])

    @tags("slow")
    def test_priority_is_an_integer_field_with_default_zero(self):
        self.out("add", "Plain")
        self.out("add", "High", "--field", "priority=5")
        self.assertEqual([t["priority"] for t in self.js("list")], [0, 5])
        self.out("field", "1", "priority", "-3")
        self.assertEqual(self.js("show", "1")["priority"], -3)
        self.assertEqual(self.js("show", "1")["fields"]["priority"], -3)
        self.assertIn("p-3", self.out("list").splitlines()[0])
        self.assertIn("p5", self.out("list").splitlines()[1])
        self.out("field", "1", "priority", "--remove")
        self.assertEqual(self.js("show", "1")["priority"], 0)
        self.assertNotIn(" p", self.out("list").splitlines()[0])
        for bad in ("high", "1.5", "true", "[1]", "null", "11", "-11", "1000"):
            r = self.run_tasks("field", "1", "priority", bad, check=False)
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn("priority must be an integer", r.stderr)
        self.assertIn("from -10 to 10", self.run_tasks("field", "1", "priority", "11", check=False).stderr)
        self.out("field", "1", "priority", "10")
        self.out("field", "1", "priority", "-10")
        self.assertIn("priority must be an integer",
                      self.run_tasks("add", "Bad", "--field", "priority=often", check=False).stderr)
        self.assertEqual(len(self.js("list")), 2)  # the refused add made nothing

    @tags("slow")
    def test_a_priority_field_that_is_no_priority_counts_as_zero_and_is_flagged(self):
        # an old or imported value is not checked on the way in: it stays, counts as 0 and `list` and `show` say so
        old = self.repo / "old.jsonl"
        old.write_text("\n".join(json.dumps(r) for r in (
            {"id": 1, "title": "Urgent", "fields": {"priority": "high"}},
            {"id": 2, "title": "Wild", "fields": {"priority": 99}},
            {"id": 3, "title": "Fine", "fields": {"priority": 2}})), encoding="utf-8")
        self.out("import", str(old))
        self.assertEqual([t["priority"] for t in self.js("list")], [0, 0, 2])
        lines = self.out("list").splitlines()
        self.assertIn('[priority "high" ignored: counts as 0]', lines[0])
        self.assertIn("[priority 99 ignored: counts as 0]", lines[1])
        self.assertNotIn("ignored", lines[2])
        self.assertIn("priority ignored: priority must be an integer", self.out("show", "1"))
        self.assertNotIn("ignored", self.out("show", "3"))

    @tags("slow")
    def test_release_priority_sets_it_on_the_unfinished_chain(self):
        self.out("add", "API", "--field", "priority=9")
        self.out("add", "Login", "--dep", "1")
        self.out("add", "Docs")
        self.assertIn("released", self.out("release", "2", "--priority", "2"))
        self.assertEqual([t["priority"] for t in self.js("list")], [2, 2, 0])  # API's own is overwritten, Docs is no part
        self.out("add", "Old")
        self.out("release", "4")
        self.out("move", "4", "work")
        self.out("move", "4", "done")
        self.out("add", "Next", "--dep", "4")  # the chain of Old is finished: it takes the task
        self.out("release", "5", "--priority", "7")
        self.assertEqual([t["priority"] for t in self.js("list")], [2, 2, 0, 0, 7])  # a done task is left alone
        self.assertNotEqual(self.run_tasks("release", "5", "--priority", "x", check=False).returncode, 0)
        self.assertEqual(self.js("show", "5")["priority"], 7)
        # all or none: a value that is no priority changes nothing, and nothing is released
        self.out("add", "Draft A")
        self.out("add", "Draft B", "--dep", "6", "--field", "priority=1")
        self.assertIn("from -10 to 10", self.run_tasks("release", "7", "--priority", "11", check=False).stderr)
        self.assertEqual([self.js("show", t)["status"] for t in ("6", "7")], ["draft", "draft"])
        self.assertEqual([self.js("show", t)["priority"] for t in ("6", "7")], [0, 1])
        # 0 is the default: it removes the field instead of writing it
        self.out("release", "7", "--priority", "0")
        self.assertEqual([self.js("show", t)["priority"] for t in ("6", "7")], [0, 0])
        self.assertNotIn("priority", self.js("show", "7")["fields"])

    @tags("slow")
    def test_suspend_names_one_chain(self):
        self.out("add", "API")
        self.out("add", "Login", "--dep", "1")
        self.out("add", "Admin", "--dep", "1")
        self.out("release", "2", "--dynamic")
        self.out("release", "3", "--dynamic")
        r = self.run_tasks("chain", "1", "suspend", check=False)  # task 1 is in both
        self.assertEqual(r.returncode, 1)
        self.assertIn("several chains (#2, #3)", r.stderr)
        self.out("chain", "3", "suspend")
        self.assertEqual({t["id"]: t["suspended"] for t in self.js("list")}, {1: [3], 2: [], 3: [3]})
        self.out("move", "3", "work")
        self.out("move", "3", "done")  # a chain that is done is not suspended any more
        self.assertEqual([t["suspended"] for t in self.js("list")], [[], [], []])

    @tags("slow")
    def test_a_finished_chain_cannot_be_suspended(self):
        self.out("add", "API")
        self.out("add", "Login", "--dep", "1")
        self.out("release", "2")
        self.out("chain", "2", "suspend")
        for tid, status in (("1", "work"), ("1", "done"), ("2", "work"), ("2", "done")):
            self.out("move", tid, status)
        self.assertEqual(self.js("list")[0]["suspended"], [])
        for tid in ("1", "2"):  # the root and a task of it
            for word in ("suspend", "resume"):
                r = self.run_tasks("chain", tid, word, check=False)
                self.assertEqual(r.returncode, 1)
                self.assertIn(f"chain #2 is finished (its root is done): nothing to {word}", r.stderr)

    @tags("slow")
    def test_a_task_that_joins_a_suspended_dynamic_chain_is_held(self):
        self.out("add", "API")
        self.out("add", "Login", "--dep", "1")
        self.out("release", "2", "--dynamic")
        self.out("chain", "2", "suspend")
        follow = self.out("add", "Follow-up", "--dep", "2")  # added with a dependency on a member
        by_run = self.out("add", "From a run", scope=1)  # made by a run of a member
        later = self.out("add", "After the follow-up", "--dep", follow)  # and what hangs on those
        self.assertEqual({t["id"]: t["suspended"] for t in self.js("list")},
                         {1: [2], 2: [2], int(follow): [2], int(by_run): [2], int(later): [2]})
        self.assertEqual({t["status"] for t in self.js("list") if t["id"] > 2}, {"open"})  # statuses stay
        self.assertEqual(self.js("chains")[0]["tasks"], [1, 2, int(follow), int(by_run), int(later)])
        self.out("chain", "2", "resume")
        self.assertEqual([t["suspended"] for t in self.js("list")], [[]] * 5)
        other = self.out("add", "Other")  # unrelated: not of the chain
        self.out("chain", "2", "suspend")
        self.assertEqual(self.js("show", other)["suspended"], [])
        self.out("dep", other, follow)  # linked to a member: joins
        self.assertEqual(self.js("show", other)["suspended"], [2])

    @tags("slow")
    def test_release_suspended_and_chains_list(self):
        self.out("add", "API")
        self.out("add", "Login", "--dep", "1")
        self.out("add", "Docs")
        self.out("release", "3")
        self.assertIn("suspended", self.out("release", "2", "--suspended"))
        self.assertEqual([t["status"] for t in self.js("list")], ["open", "open", "open"])
        self.assertEqual([t["suspended"] for t in self.js("list")], [[2], [2], []])
        self.assertEqual([(c["root"], c["suspended"]) for c in self.js("chains")], [(2, True), (3, False)])
        self.assertEqual([c["root"] for c in self.js("chains", "--suspended")], [2])
        self.assertEqual(self.out("chains", "--suspended"), "#2 static, suspended: #1 #2")
        self.assertIn("user, not from", self.run_tasks("chains", scope=1, check=False).stderr)
        self.out("chain", "2", "resume")
        self.assertEqual(self.out("chains", "--suspended"), "no chains")
        for status in ("work", "done"):
            self.out("move", "3", status)
        r = self.run_tasks("release", "3", "--suspended", check=False)  # a finished chain is not suspended
        self.assertEqual(r.returncode, 1)
        self.assertIn("its chain is finished", r.stderr)
        self.out("move", "3", "repeat")  # reopened: no suspension comes back
        self.assertEqual(self.out("chains", "--suspended"), "no chains")

    @tags("slow")
    def test_a_task_leaves_a_dynamic_chain_when_its_link_is_removed(self):
        self.out("add", "API")
        self.out("add", "Login", "--dep", "1")
        self.out("release", "2", "--dynamic")
        self.out("chain", "2", "suspend")
        held = lambda *ids: [t["id"] for t in self.js("list") if t["suspended"] and t["id"] in ids]  # noqa: E731
        other = int(self.out("add", "Other"))
        self.out("dep", str(other), "2")
        self.assertEqual(held(other), [other])  # linked by mistake: held
        self.out("dep", str(other), "2", "--remove")
        self.assertEqual(held(other), [])  # unlinked: free again, the chain stays suspended
        mistake = int(self.out("add", "Mistake", "--dep", "2"))
        child = int(self.out("add", "Child", "--dep", str(mistake)))
        self.assertEqual(held(mistake, child), [mistake, child])
        self.out("dep", str(mistake), "2", "--remove")
        self.assertEqual(held(mistake, child), [])  # what joined through it leaves with it
        by_run = int(self.out("add", "From a run", scope=1))
        self.out("dep", str(by_run), "2")
        self.out("dep", str(by_run), "2", "--remove")
        self.assertEqual(held(by_run), [by_run])  # made in a member's run: stays of the chain
        self.assertEqual(held(1, 2), [1, 2])

    @tags("slow")
    def test_a_task_waiting_for_a_suspended_chain_says_so_and_a_reopened_root_is_not_suspended(self):
        self.out("add", "Shared")
        self.out("add", "Mine", "--dep", "1")
        self.out("add", "Theirs", "--dep", "1")
        self.out("release", "2", "--dynamic")
        self.out("release", "3", "--dynamic")
        self.out("chain", "2", "suspend")
        self.assertEqual(self.js("show", "3")["waits_for_suspended"], [2])  # its dependency 1 is held by chain 2
        self.assertIn("waits for suspended chain #2", self.out("show", "3"))
        self.assertEqual(self.js("show", "1")["waits_for_suspended"], [])
        for status in ("work", "done"):
            self.out("move", "2", status)
        self.out("move", "2", "repeat")  # the root is reopened
        self.assertEqual(self.out("chains", "--suspended"), "no chains")

    @tags("medium")
    def test_a_finished_chain_is_not_held(self):
        self.out("add", "API")
        self.out("release", "1")
        self.out("move", "1", "work")
        self.out("move", "1", "done")
        self.assertEqual(self.js("show", self.out("add", "Next", "--dep", "1"))["status"], "draft")

    @tags("medium")
    def test_triggers(self):
        self.bind("task-created", "task-changed", "finding-added", "task-pre-move", "task-moved")
        self.out("add", "A")
        self.out("label", "1", "x", scope=1)
        self.out("finding", "1", "the cache is never cleared")
        self.out("move", "1", "open")
        r = self.run_tasks("move", "1", "work", env={"HOOK_REFUSE": "1"}, check=False)
        self.assertIn("move refused", r.stderr)
        self.assertIn("not now", r.stderr)
        shown = self.js("show", "1")  # one call for the status after the refusal and the finding
        self.assertEqual(shown["status"], "open")
        self.assertEqual(self.hooks(), [
            {"ECHO_TRIGGER": "echo:task-created", "ECHO_TASK_ID": "1"},
            {"ECHO_TRIGGER": "echo:task-changed", "ECHO_TASK_ID": "1", "ECHO_TASK_CHANGE": "label"},
            {"ECHO_TRIGGER": "echo:finding-added", "ECHO_TASK_ID": "1", "ECHO_FINDING_ID": "1"},
            {"ECHO_TRIGGER": "echo:task-pre-move", "ECHO_TASK_ID": "1", "ECHO_TASK_FROM": "draft", "ECHO_TASK_TO": "open"},
            {"ECHO_TRIGGER": "echo:task-moved", "ECHO_TASK_ID": "1", "ECHO_TASK_FROM": "draft", "ECHO_TASK_TO": "open"},
        ])
        self.assertEqual(shown["findings"][0]["text"], "the cache is never cleared")

    @tags("medium")
    def test_bundle_statuses(self):
        (self.repo / "_echo/scripts/tasks.d/review.json").write_text(
            json.dumps({"statuses": ["check"], "moves": [["work", "check"], ["check", "done"]]}), encoding="utf-8")
        self.out("add", "A")
        self.out("move", "1", "open")
        self.out("move", "1", "work")
        self.out("move", "1", "check")
        self.out("move", "1", "done")
        self.assertIn("check: -> done, dropped", self.out("statuses"))
        self.assertIn("types: task (default", self.out("statuses"))

    @tags("very-slow")
    def test_worktree_uses_the_main_database(self):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "echo")
        self.out("add", "A")
        wt = self.tmp / "wt"
        git(self.repo, "worktree", "add", "-q", "--detach", str(wt))
        self.assertEqual(self.out("add", "B", cwd=wt), "2")
        self.assertEqual([t["title"] for t in self.js("list")], ["A", "B"])
        self.assertFalse((wt / "_echo/tasks").exists())
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=self.repo, capture_output=True,
                                        text=True).stdout, "")

    @tags("medium")
    def test_any_language_on_any_console(self):
        self.out("add", "Задача ë 🤖", env={"PYTHONIOENCODING": ""})
        self.assertIn("Задача ë 🤖", self.out("show", "1", env={"PYTHONIOENCODING": ""}))

    @tags("medium")
    def test_export_import(self):
        self.out("add", "A", "--label", "x")
        self.out("add", "B", "--dep", "1")
        self.out("finding", "2", "f")
        path = self.tmp / "out.jsonl"
        self.out("export", str(path))
        self.assertEqual(self.js("import", str(path)), {"1": 3, "2": 4})
        t = self.js("show", "4")
        self.assertEqual((t["deps"], t["findings"][0]["text"]), ([3], "f"))
        self.assertEqual(self.js("log", "4")[-1]["event"], "imported")


if __name__ == "__main__":
    unittest.main()
