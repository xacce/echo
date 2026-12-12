import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib.install import install
from tests.helpers import git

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
    @classmethod
    def setUpClass(cls):
        """echo installed once: every test copies it (an install per test is ~1.4s of the file's time)."""
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(tmp.cleanup)
        cls.installed = Path(tmp.name).resolve() / "repo"
        cls.installed.mkdir()
        git(cls.installed, "init", "-q", "-b", "main")
        install(SOURCE, cls.installed, ["tasks"])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
            git(self.repo, "config", k, v)
        shutil.copytree(self.installed / "_echo", self.repo / "_echo")
        shutil.copy2(self.installed / ".gitignore", self.repo / ".gitignore")
        self.set_tiers({t: {"agent": "claude", "model": "m-" + t} for t in ("junior", "middle", "senior")})
        self.hook_log = self.tmp / "hooks.jsonl"

    def set_tiers(self, tiers) -> None:
        (self.repo / "_echo/config.json").write_text(json.dumps({"tiers": tiers} if tiers else {}), encoding="utf-8")

    @staticmethod
    def has_model(args) -> bool:
        return bool({"--tier", "--backlog", "backlog"} & set(args)) or any(a.startswith(("agent=", "model=")) for a in args)

    def run_tasks(self, *args, cwd=None, scope=None, check=True, env=None, model=True) -> subprocess.CompletedProcess:
        if args[:1] == ("add",) and model and not self.has_model(args):
            args = (*args, "--tier", "middle")  # most tests are not about the model
        e = {**os.environ, "HOOK_LOG": str(self.hook_log), **(env or {})}
        e.pop("ECHO_ROOT", None)
        e.pop("ECHO_TASK_SCOPE", None)
        if scope is not None:
            e["ECHO_TASK_SCOPE"] = str(scope)
        # the script `run tasks` starts, without the second Python `run` would pay for: this file's ~450 calls
        r = subprocess.run([sys.executable, str((cwd or self.repo) / "_echo/scripts/tasks.py"), *args],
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

    def test_a_trigger_leaves_an_empty_variable_for_what_runs_after_it(self):
        """An agent's session sets GIT_CONFIG_VALUE_0 to the empty string; the trigger putting the environment back
        must keep it for what the same process starts after (Windows drops an empty variable from a refilled
        environment, and git after it dies with `missing config value`)."""
        self.bind("task-moved")
        self.out("add", "A")
        probe = ("import subprocess, sys\n"
                 "sys.path[:0] = [sys.argv[1], sys.argv[1] + '/..']\n"
                 "from tasks_lib import hooks\n"
                 "hooks.fire(__import__('pathlib').Path(sys.argv[2]), 'echo:task-moved', 1)\n"
                 "r = subprocess.run([sys.executable, '-c', 'import os; print(repr(os.environ.get(\"GIT_CONFIG_VALUE_0\")))'],"
                 " capture_output=True, text=True)\n"
                 "print(r.stdout.strip())\n")
        e = {**os.environ, "HOOK_LOG": str(self.hook_log), "GIT_CONFIG_VALUE_0": ""}
        e.pop("ECHO_ROOT", None)
        r = subprocess.run([sys.executable, "-c", probe, str(self.repo / "_echo/scripts"), str(self.repo)],
                           cwd=self.repo, capture_output=True, text=True, encoding="utf-8", env=e)
        self.assertEqual(r.stdout.strip(), "''", r.stderr)

    def test_graph_ready_and_moves(self):
        self.assertEqual(self.out("add", "Form", "--label", "ui", "--body", "Posts to /login."), "1")
        self.out("add", "API", "--field", "agent=codex", "--field", "model=gpt-5", "--field", 'fallback=["claude:opus"]')
        self.out("add", "Login", "--type", "feature", "--dep", "1", "--dep", "2")
        self.out("dep", "1", "2")
        self.assertEqual([t["id"] for t in self.js("list", "--ready")], [])  # drafts
        self.assertEqual(self.js("release", "1"), [2, 1])
        self.assertEqual(self.js("show", "3")["status"], "draft")
        self.assertEqual([t["id"] for t in self.js("list", "--ready")], [2])
        t = self.js("show", "2")
        self.assertEqual(t["fields"], {"agent": "codex", "model": "gpt-5", "fallback": ["claude:opus"]})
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

    def test_a_task_needs_a_tier_or_an_agent_and_model(self):
        r = self.run_tasks("add", "No model", check=False, model=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("--tier junior|middle|senior", r.stderr)
        self.assertEqual(self.js("list"), [])  # nothing was made
        self.assertEqual(self.out("add", "Tiered", "--tier", "senior", model=False), "1")
        self.assertEqual(self.js("show", "1")["fields"], {"tier": "senior"})
        self.assertEqual(self.out("add", "Direct", "--field", "agent=codex", "--field", "model=gpt-5", model=False), "2")
        self.assertEqual(self.out("backlog", "An idea"), "3")  # an item is never run: no model
        self.assertEqual(self.out("add", "Idea", "--backlog", model=False), "4")

    def test_the_agent_and_the_model_come_from_one_place(self):
        for args, why in ((("--field", "agent=codex"), "only an agent"), (("--field", "model=gpt-5"), "only a model"),
                          (("--tier", "senior", "--field", "agent=codex"), "only an agent"),
                          (("--tier", "senior", "--field", "model=gpt-5"), "only a model"),
                          (("--tier", "senior", "--field", "agent=codex", "--field", "model=gpt-5"), "together")):
            r = self.run_tasks("add", "Mixed", *args, check=False, model=False)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn(why, r.stderr)
        self.assertEqual(self.js("list"), [])

    def test_a_fallback_names_its_own_model(self):
        for fb in ('["claude"]', '[{"agent": "claude"}]'):
            r = self.run_tasks("add", "F", "--field", "fallback=" + fb, check=False)
            self.assertEqual(r.returncode, 1, fb)
            self.assertIn("agent:model", r.stderr)
        self.assertEqual(self.out("add", "F", "--field", 'fallback=["claude:sonnet", {"agent": "codex", "model": "x"}]'), "1")

    def test_release_refuses_a_task_without_a_model_and_moves_none(self):
        self.out("add", "Fine")
        self.out("add", "Lost its tier", "--dep", "1")
        self.out("field", "2", "tier", "--remove")  # made before tiers, or the tier was taken away
        r = self.run_tasks("release", "2", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("task #2 cannot be released", r.stderr)
        self.assertEqual([self.js("show", str(i))["status"] for i in (1, 2)], ["draft", "draft"])  # none moved
        self.out("field", "2", "tier", "junior")
        self.assertEqual(self.js("release", "2"), [1, 2])

    def test_release_refuses_a_tier_the_config_does_not_define(self):
        self.out("add", "A")
        self.set_tiers({"junior": {"agent": "claude", "model": "haiku"}})
        r = self.run_tasks("release", "1", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("'middle' is missing", r.stderr)
        self.assertEqual(self.js("show", "1")["status"], "draft")

    def test_a_field_tier_is_one_of_three(self):
        self.out("add", "A")
        r = self.run_tasks("field", "1", "tier", "banana", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("unknown tier", r.stderr)
        self.out("field", "1", "tier", "senior")

    def test_a_type_with_its_own_model_needs_no_tier(self):
        (self.repo / "_echo/scripts/tasks.d/own.json").write_text(json.dumps({"own_model": ["tests"], "types": {}}),
                                                                  encoding="utf-8")
        self.assertEqual(self.out("add", "Tests", "--type", "tests", model=False), "1")
        self.assertEqual(self.js("release", "1"), [1])
        self.assertIn("a task needs a model", self.run_tasks("add", "Plain", check=False, model=False).stderr)

    def test_a_type_s_default_tier_is_given_when_no_model_is_named(self):
        (self.repo / "_echo/scripts/tasks.d/own.json").write_text(
            json.dumps({"default_tier": {"release": "senior"}}), encoding="utf-8")
        self.out("add", "Release", "--type", "release", model=False)
        self.out("add", "Cheap release", "--type", "release", "--tier", "middle", model=False)
        self.out("add", "Direct", "--type", "release", "--field", "agent=codex", "--field", "model=gpt-5", model=False)
        self.assertEqual([self.js("show", str(i))["fields"] for i in (1, 2, 3)],
                         [{"tier": "senior"}, {"tier": "middle"}, {"agent": "codex", "model": "gpt-5"}])
        self.assertIn("a task needs a model", self.run_tasks("add", "Plain", check=False, model=False).stderr)

    def test_tier_missing_gives_a_tier_to_old_tasks_only(self):
        (self.repo / "_echo/scripts/tasks.d/own.json").write_text(json.dumps({"own_model": ["tests"]}), encoding="utf-8")
        self.out("add", "Old", "--tier", "senior")
        self.out("field", "1", "tier", "--remove")  # as if made before tiers
        self.out("add", "Own pair", "--field", "agent=codex", "--field", "model=gpt-5")
        self.out("add", "New", "--tier", "junior")
        self.out("add", "Own model type", "--type", "tests", model=False)
        self.out("backlog", "An idea")
        self.assertEqual(self.js("tier-missing", "middle"), [1])
        self.assertEqual([self.js("show", str(i))["fields"].get("tier") for i in (1, 2, 3, 4, 5)],
                         ["middle", None, "junior", None, None])
        self.assertEqual(self.js("tier-missing", "middle"), [])  # nothing left to give

    def test_tier_missing_lists_the_tasks_with_a_bare_fallback_agent(self):
        self.out("add", "Old", "--tier", "junior")
        self.out("field", "1", "fallback", json.dumps(["codex"]))  # as made before a fallback named its model
        self.out("add", "Fine", "--tier", "junior", "--field", "fallback=" + json.dumps(["codex:gpt-5"]))
        self.out("add", "Dict", "--tier", "junior")
        self.out("field", "3", "fallback", json.dumps([{"agent": "codex"}]))
        text = self.out("tier-missing", "middle")
        self.assertIn("every task has a model already", text)
        self.assertIn("without a model", text)
        self.assertTrue(text.endswith("#1 #3"), text)  # the ones to fix by hand, at once

    def test_a_tier_is_one_of_three_and_the_config_defines_them(self):
        r = self.run_tasks("add", "X", "--tier", "genius", check=False, model=False)
        self.assertEqual(r.returncode, 2)  # not a tier
        self.set_tiers(None)
        r = self.run_tasks("add", "X", "--tier", "middle", check=False, model=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no model tiers", r.stderr)
        self.set_tiers({"junior": {"agent": "claude", "model": "haiku"}})
        r = self.run_tasks("add", "X", "--tier", "junior", check=False, model=False)
        self.assertIn("'middle'", r.stderr)  # the tier that is missing, named
        self.set_tiers({t: {"agent": "claude"} for t in ("junior", "middle", "senior")})
        r = self.run_tasks("add", "X", "--tier", "junior", check=False, model=False)
        self.assertIn("'junior' is missing or has no agent and model", r.stderr)
        self.assertEqual(self.js("list"), [])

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

    def test_scope_reads_the_backlog_its_run_filed(self):
        self.out("add", "earliest")  # 1: a dependency of a dependency
        self.out("add", "work", "--dep", "1")  # 2: the task a run works on
        self.out("add", "owner check", "--dep", "2")  # 3: its check, which waits for it
        self.assertEqual(self.out("add", "made by the dep's dep", scope=1), "4")
        self.assertEqual(self.out("backlog", "a bug seen on the side", scope=2), "5")
        self.assertEqual(self.out("backlog", "an idea from the run", scope=2), "6")
        self.assertEqual(self.out("add", "made by the run", scope=2), "7")
        self.assertEqual([t["id"] for t in self.js("list", "--backlog", scope=3)], [6, 5])
        self.assertEqual(self.js("show", "5", scope=3)["title"], "a bug seen on the side")
        self.assertEqual(self.js("show", "6", scope=3)["title"], "an idea from the run")
        self.assertEqual(self.js("show", "7", scope=3)["title"], "made by the run")  # made by a dependency
        self.assertEqual(self.js("show", "4", scope=3)["title"], "made by the dep's dep")  # two hops deep
        self.assertEqual([t["id"] for t in self.js("list", scope=3)], [1, 2, 3, 4, 5, 6, 7])  # what the run works with
        self.assertEqual(self.out("backlog", "someone else's item"), "8")
        self.assertEqual([t["id"] for t in self.js("list", scope=3)], [1, 2, 3, 4, 5, 6, 7])  # but not the backlog
        self.assertEqual([t["id"] for t in self.js("list", "--backlog", scope=3)], [8, 6, 5])  # asked for, it is there
        self.assertEqual(self.js("show", "8", scope=3)["title"], "someone else's item")

    def test_run_tasks_through_echo(self):
        """The entry a person and the runner use: `echo.py run tasks` (the file otherwise starts the script)."""
        self.out("add", "A")
        r = subprocess.run([sys.executable, str(self.repo / "_echo/echo.py"), "run", "tasks", "show", "1"],
                           cwd=self.repo, capture_output=True, text=True, encoding="utf-8",
                           env={k: v for k, v in os.environ.items() if k not in ("ECHO_ROOT", "ECHO_TASK_SCOPE")})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("#1 [draft] A", r.stdout)

    def test_scope_reads_a_backlog_item_of_no_relation(self):
        self.out("add", "mine")  # 1
        self.assertEqual(self.out("backlog", "nothing to do with me"), "2")
        self.assertEqual([t["id"] for t in self.js("list", "--backlog", scope=1)], [2])
        self.assertEqual(self.js("show", "2", scope=1)["title"], "nothing to do with me")
        self.assertEqual([t["id"] for t in self.js("list", scope=1)], [1])  # a plain list leaves it out

    def test_scope_changes_only_its_own(self):
        self.out("add", "dep")  # 1: what my task waits for
        self.out("add", "mine", "--dep", "1")  # 2: the task I work on
        self.out("backlog", "an item")  # 3
        self.assertEqual(self.out("add", "made by my run", scope=2), "4")
        for args in (("edit", "1", "--title", "x"), ("label", "1", "x"), ("move", "1", "dropped"),
                     ("section", "1", "result", "t"), ("edit", "3", "--title", "x"), ("label", "3", "x"),
                     ("move", "3", "dropped"), ("section", "3", "result", "t"), ("finding", "3", "t")):
            r = self.run_tasks(*args, scope=2, check=False)
            self.assertEqual(r.returncode, 1, args)
            self.assertIn("only it and the tasks you made", r.stderr)
        self.out("label", "2", "x", scope=2)  # my own task still changes
        self.out("label", "4", "x", scope=2)  # and so does what my run made

    def test_scope_hides_the_tasks_of_other_chains(self):
        self.out("add", "mine")  # 1
        self.out("add", "theirs")  # 2
        self.out("add", "theirs too", "--dep", "2")  # 3
        self.assertEqual(self.js("release", "3"), [2, 3])  # another chain, released
        self.assertEqual([t["id"] for t in self.js("list", scope=1)], [1])
        for tid in ("2", "3"):
            self.assertIn(f"no task {tid}", self.run_tasks("show", tid, scope=1, check=False).stderr)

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

    def test_a_running_task_spawns_one_in_its_place(self):
        self.out("add", "API")
        self.out("add", "Merge", "--dep", "1")
        self.out("add", "Land", "--dep", "2")
        self.out("add", "Elsewhere")
        self.out("release", "3")
        self.out("chain", "3", "exclusive", "dev")
        self.assertIn("you work on task 3",
                      self.run_tasks("spawn", "2", "x", "--tier", "junior", scope=3, check=False).stderr)
        self.assertIn("--tier", self.run_tasks("spawn", "2", "x", check=False).stderr)  # a task with no model refused

        r = self.js("spawn", "2", "Resolve", "--tier", "senior", "--body", "what is left", scope=2)  # static: allowed
        self.assertEqual(r, {"id": 5, "status": "open"})
        new = self.js("show", "5")
        self.assertEqual((new["deps"], new["fields"]["tier"]), ([2], "senior"))
        self.assertEqual(self.js("show", "3")["deps"], [5])  # what waited for 2 waits for the new one
        self.out("field", "5", "k", "v", scope=2)  # the spawner's own
        self.assertEqual([e["event"] for e in self.js("log", "2")][-1], "spawned")

        self.out("chain", "3", "suspend")
        self.assertEqual(self.js("spawn", "3", "Tail", "--tier", "junior"), {"id": 6, "status": "open"})
        self.assertEqual([(c["root"], c["mode"], c["suspended"]) for c in self.js("chains")], [(6, "static", True)])
        self.assertEqual(self.js("chain", "6", "exclusive")["keys"], ["dev"])
        self.assertIn("6", [str(t) for t in self.js("show", "1")["suspended"]])

        self.assertEqual(self.js("spawn", "4", "Draft one", "--tier", "junior"), {"id": 7, "status": "draft"})
        self.out("move", "4", "dropped", "--reason", "no")
        self.assertIn("finished task spawns nothing", self.run_tasks("spawn", "4", "x", "--tier", "junior",
                                                                     check=False).stderr)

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

    def sync_type(self):
        """A workflow that gives the type sync its steps (matt-flow does)."""
        (self.repo / "_echo/scripts/tasks.d/sync.json").write_text('{"types": {"sync": "scripts/sync.py"}}',
                                                                   encoding="utf-8")

    def done(self, tid: str) -> None:
        for status in ("work", "done"):
            self.out("move", tid, status)

    def test_a_sync_reads_the_tasks_of_the_chain_it_syncs(self):
        """Its prompt sends it to `tasks show ID` for each task branch it merges: those tasks are in its scope."""
        self.sync_type()
        self.out("add", "API")  # 1
        self.out("add", "Login", "--dep", "1")  # 2
        self.out("add", "other")  # 3
        self.out("release", "2")
        self.out("release", "3")
        self.assertEqual(self.js("chain", "2", "sync")["sync"], 4)
        self.assertEqual([t["id"] for t in self.js("list", scope=4)], [1, 2, 4])
        self.assertEqual(self.js("show", "1", scope=4)["title"], "API")
        self.assertIn("no task 3", self.run_tasks("show", "3", scope=4, check=False).stderr)  # another chain
        self.assertIn("only it and the tasks you made", self.run_tasks("label", "1", "x", scope=4, check=False).stderr)

    def test_sync_needs_a_workflow_with_the_type(self):
        self.out("add", "API")
        self.out("release", "1")
        r = self.run_tasks("chain", "1", "sync", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no workflow gives the task type 'sync'", r.stderr)
        self.assertEqual(self.js("chains")[0]["suspended"], False)
        self.assertEqual(len(self.js("list")), 1)  # no task made

    def test_sync_suspends_the_chain_and_resumes_it_when_synced(self):
        self.sync_type()
        self.out("add", "API")
        self.out("add", "Login", "--dep", "1")
        self.out("release", "2")
        self.assertIn("not from a task run", self.run_tasks("chain", "2", "sync", scope=2, check=False).stderr)
        self.assertEqual(self.js("chain", "1", "sync"), {"root": 2, "sync": 3, "held": False})
        sync = self.js("show", "3")
        self.assertEqual((sync["type"], sync["status"], sync["fields"]["sync_of"], sync["priority"], sync["suspended"]),
                         ("sync", "open", 2, 10, []))  # outside the chain: the runner may take it
        self.assertEqual([t["sync"] for t in self.js("list")][:2], [{"2": 3}, {"2": 3}])
        self.assertIn("[suspended #2 for sync #3]", self.out("list"))
        self.assertIn("suspended: chain #2 for sync #3", self.out("show", "1"))
        self.assertEqual(self.out("chains"), "#2 static, suspended for sync #3: #1 #2")
        self.assertEqual(self.js("chains")[0]["sync"], 3)
        r = self.run_tasks("chain", "2", "sync", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("being synced by task 3", r.stderr)
        self.assertIn("not from a task run", self.run_tasks("chain", "2", "synced", scope=3, check=False).stderr)
        r = self.run_tasks("chain", "2", "synced", check=False)  # its merge may be under way: not yet
        self.assertEqual(r.returncode, 1)
        self.assertIn("being synced by task 3, which is open", r.stderr)
        self.assertEqual(self.js("chains")[0]["sync"], 3)
        self.done("3")
        self.assertEqual(self.out("chain", "2", "synced"), "chain #2: synced, resumed")
        self.assertEqual([t["suspended"] for t in self.js("list")], [[], [], []])
        self.assertIn("not being synced", self.run_tasks("chain", "2", "synced", check=False).stderr)
        self.assertEqual([e["event"] for e in self.js("log", "2")][-4:],
                         ["chain_suspended", "chain_sync", "chain_resumed", "chain_synced"])

    def test_a_chain_suspended_by_hand_stays_suspended_after_its_sync(self):
        self.sync_type()
        self.out("add", "API")
        self.out("release", "1")
        self.out("chain", "1", "suspend")
        self.assertEqual(self.js("chain", "1", "sync")["held"], True)
        self.done("2")
        self.assertEqual(self.out("chain", "1", "synced"), "chain #1: synced, stays suspended (`chain 1 resume` "
                                                           "continues it)")
        self.assertEqual(self.js("chains")[0]["suspended"], True)
        self.out("chain", "1", "resume")
        # changed during the sync: resume lets it go on after it, suspend keeps it out
        self.out("chain", "1", "sync")
        self.assertEqual(self.out("chain", "1", "suspend"),
                         "chain #1: suspended for sync #3; it stays suspended after the sync")
        self.assertEqual(self.out("chain", "1", "resume"), "chain #1: suspended for sync #3; it resumes when the "
                                                           "sync is done")
        self.assertEqual(self.js("chains")[0]["suspended"], True)  # still out until it is synced
        self.done("3")
        self.assertEqual(self.out("chain", "1", "synced"), "chain #1: synced, resumed")

    def test_a_dropped_sync_leaves_the_chain_suspended(self):
        self.sync_type()
        self.out("add", "API")
        self.out("release", "1")
        self.out("chain", "1", "sync")
        self.out("move", "2", "dropped", "--reason", "not now")
        self.assertEqual(self.js("chains")[0], {"root": 1, "mode": "static", "suspended": True, "sync": None,
                                               "tasks": [1]})
        self.assertNotIn("sync", self.out("list").splitlines()[0])
        self.assertEqual(self.js("chain", "1", "sync")["sync"], 3)  # a new sync may start
        self.out("move", "1", "work")
        self.out("move", "1", "done")  # the chain is over: nothing held, nothing to sync
        self.assertEqual(self.js("show", "3")["fields"]["sync_of"], 1)
        self.assertIn("nothing to mark synced", self.run_tasks("chain", "1", "synced", check=False).stderr)
        r = self.run_tasks("chain", "1", "sync", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("chain #1 is finished (its root is done): nothing to sync", r.stderr)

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

    def test_backlog_items_lie_there_until_sorted_out(self):
        self.assertEqual(self.out("backlog", "Runner waits for nothing", "--body", "It idles after a retry."), "1")
        self.assertEqual(self.out("backlog", "add", "close"), "2")  # a title is never taken for a subcommand
        self.assertEqual(self.out("add", "Flaky test", "--backlog"), "3")
        t = self.js("show", "1")
        self.assertEqual((t["status"], t["labels"], t["deps"], t["backlog"]), ("draft", ["backlog"], [], True))
        self.assertEqual(t["sections"][0]["text"], "It idles after a retry.")
        self.out("add", "Not backlog")
        self.assertFalse(self.js("show", "4")["backlog"])
        self.assertEqual([t["id"] for t in self.js("list", "--backlog")], [3, 2, 1])  # newest first
        self.assertEqual(self.out("list", "--backlog", "--text", "idles").count("#"), 1)

        r = self.run_tasks("release", "1", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not runnable as it is", r.stderr)
        self.assertIn("not runnable as it is", self.run_tasks("move", "1", "open", check=False).stderr)
        self.assertEqual(self.js("show", "1")["status"], "draft")
        self.assertEqual(self.js("list", "--ready"), [])

        self.out("add", "Chain end", "--dep", "4")
        self.assertIn("is not a backlog item", self.run_tasks("backlog", "close", "4", "--by", "5", check=False).stderr)
        self.assertIn("no task 9", self.run_tasks("backlog", "close", "1", "--by", "9", check=False).stderr)
        self.assertIn("not a chain", self.run_tasks("backlog", "close", "1", "--by", "2", check=False).stderr)
        self.assertEqual(self.run_tasks("backlog", "close", "1", check=False).returncode, 2)  # --by is required
        self.assertIn("only a backlog item", self.run_tasks("move", "4", "closed", check=False).stderr)
        self.assertEqual(self.out("backlog", "close", "1", "--by", "5"), "#1: closed into chain #5")
        t = self.js("show", "1")
        self.assertEqual((t["status"], t["fields"]), ("closed", {"closed_by": 5}))
        self.assertEqual(self.js("log", "1")[-1]["reason"], "planned in chain #5")  # the link was set before the move
        self.assertIn("not lying there any more", self.run_tasks("backlog", "close", "1", "--by", "5", check=False).stderr)
        self.assertEqual([t["id"] for t in self.js("list", "--backlog")], [3, 2])
        self.assertEqual([t["id"] for t in self.js("list", "--backlog", "--status", "closed")], [1])
        self.assertEqual(self.js("list", "--status", "done"), [])  # a closed item is no done work
        self.assertIn("-> chain #5", self.out("list", "--backlog", "--status", "closed"))

        self.out("move", "5", "dropped")  # the chain it went into is gone: the list says so
        self.assertIn("-> chain #5 (dropped)", self.out("list", "--backlog", "--status", "closed"))
        self.out("backlog", "reopen", "1")
        t = self.js("show", "1")
        self.assertEqual((t["status"], t["fields"]), ("draft", {}))
        self.assertIn("is not a closed backlog item", self.run_tasks("backlog", "reopen", "1", check=False).stderr)
        self.assertIn("is dropped", self.run_tasks("backlog", "close", "1", "--by", "5", check=False).stderr)

        self.out("move", "2", "dropped", "--reason", "not worth it")
        self.assertEqual([t["id"] for t in self.js("list", "--backlog")], [3, 1])

    def test_the_backlog_label_has_one_rule_wherever_it_comes_from(self):
        self.out("add", "A")
        self.out("add", "B", "--dep", "1")
        self.out("add", "C")
        for args in (("add", "x", "--label", "backlog", "--dep", "1"), ("add", "x", "--backlog", "--dep", "1"),
                     ("label", "1", "backlog"), ("label", "2", "backlog")):
            r = self.run_tasks(*args, check=False)
            self.assertEqual(r.returncode, 1, args)
            self.assertRegex(r.stderr, "takes no dependencies|cannot go to the backlog")
        self.assertEqual(self.js("list", "--backlog"), [])  # nothing half made
        self.out("label", "3", "backlog")
        self.assertIn("backlog item", self.run_tasks("dep", "3", "1", check=False).stderr)
        self.assertIn("backlog item", self.run_tasks("dep", "1", "3", check=False).stderr)
        self.assertEqual(self.out("add", "L", "--label", "backlog"), "4")  # the same as `add --backlog`
        self.assertEqual(self.js("show", "4")["labels"], ["backlog"])
        self.assertIn("not runnable as it is", self.run_tasks("release", "4", check=False).stderr)
        self.out("release", "2")
        self.out("move", "1", "work")
        self.assertIn("cannot go to the backlog", self.run_tasks("label", "1", "backlog", check=False).stderr)
        self.out("label", "3", "backlog", "--remove")  # out of the backlog: a task again
        self.assertEqual(self.js("release", "3"), [3])

    def test_closed_holds_only_for_a_proper_item_in_a_proper_chain(self):
        self.out("backlog", "Item")
        self.out("backlog", "Other item")
        self.out("add", "Chain")
        self.out("add", "Dropped chain")
        self.out("move", "4", "dropped")
        self.out("add", "Plain")
        self.out("field", "5", "closed_by", "3")
        self.assertIn("only a backlog item", self.run_tasks("move", "5", "closed", check=False).stderr)
        for chain, why in (("2", "not a chain"), ("4", "is dropped"), ("99", "no task 99")):  # forged by hand
            self.out("field", "1", "closed_by", chain)
            self.assertIn(why, self.run_tasks("move", "1", "closed", check=False).stderr)
            self.assertEqual(self.js("show", "1")["status"], "draft")
        self.out("field", "1", "closed_by", "3")
        self.out("move", "1", "closed")  # a proper chain: the same as `backlog close`

        r = self.run_tasks("label", "1", "backlog", "--remove", check=False)
        self.assertIn("backlog reopen 1", r.stderr)
        self.assertEqual(self.js("show", "1")["labels"], ["backlog"])
        self.out("backlog", "reopen", "1")
        self.out("label", "1", "backlog", "--remove")
        self.assertEqual(self.js("show", "1")["labels"], [])

    def test_a_dynamic_chain_leaves_no_half_made_item(self):
        self.out("add", "API")
        self.out("release", "1", "--dynamic")
        new = self.out("add", "L", "--label", "backlog", scope=1)
        self.assertEqual(self.js("show", new)["status"], "draft")  # it did not join the chain's pool
        self.assertEqual(self.js("show", "1")["dependents"], [])

    def test_adopt_makes_old_labelled_tasks_items(self):
        for title in ("Old open", "Old with dep", "Needed", "Needs it", "Working", "Fine"):
            self.out("add", title)
        c = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")  # what an old project holds: labels from before
        c.executemany("INSERT INTO labels VALUES (?, 'backlog')", [(1,), (2,), (3,), (5,)])
        c.executemany("INSERT INTO deps VALUES (?, ?)", [(2, 6), (4, 3)])
        c.executemany("UPDATE tasks SET status=? WHERE id=?", [("open", 1), ("open", 2), ("work", 5)])
        c.commit()
        c.close()
        self.assertEqual(self.js("list", "--ready"), [])  # not runnable even before adopting
        r = self.js("backlog", "adopt")
        self.assertEqual(r["adopted"], [1, 2])
        self.assertEqual([(k["id"], "depend" in k["why"] or "work" in k["why"]) for k in r["kept"]],
                         [(3, True), (5, True)])
        self.assertEqual([(t["id"], t["status"], t["deps"]) for t in self.js("list", "--backlog")],
                         [(5, "work", []), (3, "draft", []), (2, "draft", []), (1, "draft", [])])
        self.assertEqual(self.js("show", "4")["deps"], [3])  # what depends on an item is left to the person
        self.assertIn("is not done from inside", self.run_tasks("backlog", "adopt", scope=1, check=False).stderr)

    def test_backlog_is_written_from_a_task_run_in_a_static_chain(self):
        self.out("add", "API")
        self.out("release", "1")
        self.assertIn("released as static", self.run_tasks("add", "Sub", scope=1, check=False).stderr)
        self.assertEqual(self.out("backlog", "A bug on the side", scope=1), "2")
        self.out("section", "2", "description", "Seen in the form.", scope=1)
        self.assertEqual([t["id"] for t in self.js("list", "--backlog")], [2])
        self.assertEqual(self.js("show", "2")["status"], "draft")
        self.assertEqual(self.js("show", "1")["dependents"], [])  # the chain is untouched

    def test_a_finished_chain_is_not_held(self):
        self.out("add", "API")
        self.out("release", "1")
        self.out("move", "1", "work")
        self.out("move", "1", "done")
        self.assertEqual(self.js("show", self.out("add", "Next", "--dep", "1"))["status"], "draft")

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

    def test_any_language_on_any_console(self):
        self.out("add", "Задача ë 🤖", env={"PYTHONIOENCODING": ""})
        self.assertIn("Задача ë 🤖", self.out("show", "1", env={"PYTHONIOENCODING": ""}))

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
