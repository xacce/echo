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
        self.assertIn('run tasks backlog "title"', self.run_tasks("add", "Sub", scope=1, check=False).stderr)
        self.assertEqual(self.out("add", "Unrelated"), "4")
        self.out("finding", "1", "the token is stored in plain text", scope=1)
        self.assertIn("user's call", self.run_tasks("chain", "2", "dynamic", scope=2, check=False).stderr)

        self.out("chain", "2", "dynamic")
        self.assertEqual(self.js("show", self.out("add", "More", "--dep", "1"))["status"], "open")
        self.assertEqual(self.js("show", self.out("add", "Sub", scope=1))["status"], "open")
        self.out("dep", "3", "1")

    @tags("slow")
    def test_backlog_items_lie_there_until_sorted_out(self):
        self.assertEqual(self.out("backlog", "Runner waits for nothing", "--body", "It idles after a retry."), "1")
        self.assertEqual(self.out("add", "Flaky test", "--backlog"), "2")
        t = self.js("show", "1")
        self.assertEqual((t["status"], t["labels"], t["deps"]), ("draft", ["backlog"], []))
        self.assertEqual(t["sections"][0]["text"], "It idles after a retry.")
        self.out("add", "Not backlog")
        self.assertEqual([t["id"] for t in self.js("list", "--backlog")], [2, 1])  # newest first
        self.assertEqual(self.out("list", "--backlog", "--text", "idles").count("#"), 1)

        self.assertIn("takes no dependencies", self.run_tasks("add", "x", "--backlog", "--dep", "3", check=False).stderr)
        for args in (("dep", "1", "3"), ("dep", "3", "1")):
            self.assertIn("backlog item", self.run_tasks(*args, check=False).stderr)
        r = self.run_tasks("release", "1", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not runnable as it is", r.stderr)
        self.assertIn("not runnable as it is", self.run_tasks("move", "1", "open", check=False).stderr)
        self.assertEqual(self.js("show", "1")["status"], "draft")

        self.assertIn("is not a backlog item", self.run_tasks("backlog", "close", "3", "--by", "1", check=False).stderr)
        self.assertIn("no task 9", self.run_tasks("backlog", "close", "1", "--by", "9", check=False).stderr)
        self.assertIn("--by", self.run_tasks("backlog", "close", "1", check=False).stderr)
        self.out("add", "Chain end", "--dep", "3")
        self.assertEqual(self.out("backlog", "close", "1", "--by", "4"), "#1: closed into chain #4")
        t = self.js("show", "1")
        self.assertEqual((t["status"], t["fields"]), ("done", {"closed_by": 4}))
        self.assertIn("planned in chain #4", self.js("log", "1")[-2]["reason"])
        self.assertIn("already done", self.run_tasks("backlog", "close", "1", "--by", "4", check=False).stderr)
        self.assertEqual([t["id"] for t in self.js("list", "--backlog")], [2])
        self.assertEqual([t["id"] for t in self.js("list", "--backlog", "--status", "done")], [1])
        self.assertIn("-> chain #4", self.out("list", "--backlog", "--status", "done"))

        self.out("move", "2", "dropped", "--reason", "not worth it")
        self.assertEqual(self.out("list", "--backlog"), "no tasks")

    @tags("medium")
    def test_a_task_labelled_backlog_before_is_an_item(self):
        self.out("add", "Runner waits", "--label", "backlog")
        self.assertEqual([t["id"] for t in self.js("list", "--backlog")], [1])
        self.assertIn("not runnable as it is", self.run_tasks("release", "1", check=False).stderr)
        self.out("label", "1", "backlog", "--remove")  # taken out of the backlog: a task again
        self.assertEqual(self.js("release", "1"), [1])

    @tags("slow")
    def test_backlog_is_written_from_a_task_run_in_a_static_chain(self):
        self.out("add", "API")
        self.out("release", "1")
        self.assertIn("released as static", self.run_tasks("add", "Sub", scope=1, check=False).stderr)
        self.assertEqual(self.out("backlog", "A bug on the side", scope=1), "2")
        self.out("section", "2", "description", "Seen in the form.", scope=1)
        self.assertEqual([t["id"] for t in self.js("list", "--backlog")], [2])
        self.assertEqual(self.js("show", "2")["status"], "draft")
        self.assertEqual(self.js("show", "1")["dependents"], [])  # the chain is untouched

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
        self.assertEqual(self.js("show", "1")["status"], "open")
        self.assertEqual(self.hooks(), [
            {"ECHO_TRIGGER": "echo:task-created", "ECHO_TASK_ID": "1"},
            {"ECHO_TRIGGER": "echo:task-changed", "ECHO_TASK_ID": "1", "ECHO_TASK_CHANGE": "label"},
            {"ECHO_TRIGGER": "echo:finding-added", "ECHO_TASK_ID": "1", "ECHO_FINDING_ID": "1"},
            {"ECHO_TRIGGER": "echo:task-pre-move", "ECHO_TASK_ID": "1", "ECHO_TASK_FROM": "draft", "ECHO_TASK_TO": "open"},
            {"ECHO_TRIGGER": "echo:task-moved", "ECHO_TASK_ID": "1", "ECHO_TASK_FROM": "draft", "ECHO_TASK_TO": "open"},
        ])
        self.assertEqual(self.js("show", "1")["findings"][0]["text"], "the cache is never cleared")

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
