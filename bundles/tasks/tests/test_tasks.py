"""tasks: the graph, chains, the backlog, tiers, sync, priority, exclusion keys, its points; the store is the clone's.

Most tests call the commands in this process (`cli.main` on an api of the test project): a project's command
through the client costs a process each, and these tests make hundreds of calls. A few go through the client."""
import io
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace
from unittest import mock

from echo.testkit import TestCase, module

cli = module("tasks.cli")
store_ = module("tasks.store")
SCOPE, RUN = store_.SCOPE_ENV, store_.RUN_ENV

HOOKS = """import json, os
def log(api, payload, point):
    with open(api.project.root / "hooks.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"point": point, **payload, "scope": os.environ.get("ECHO_TASK_SCOPE")}) + "\\n")
def created(api, payload): log(api, payload, "created")
def changed(api, payload): log(api, payload, "changed")
def finding(api, payload): log(api, payload, "finding")
def moved(api, payload): log(api, payload, "moved")
def before(api, payload):
    if (api.project.root / "refuse").exists():
        raise api.Refuse("not now")
    log(api, payload, "before-move")
"""


def has_model(args) -> bool:
    return bool({"--tier", "--backlog", "backlog"} & set(args)) or any(a.startswith(("agent=", "model=")) for a in args)


class Tasks:
    """The tasks commands of one test project, in this process."""

    def __init__(self, case, p):
        self.case, self.p, self.api = case, p, p.api("tasks")

    def run(self, *args, scope=None, check=True, model=True):
        if args[:1] == ("add",) and model and not has_model(args):
            args = (*args, "--tier", "middle")  # most tests are not about the model
        env = {k: v for k, v in os.environ.items() if k not in (SCOPE, RUN)}
        if scope is not None:
            env[SCOPE] = str(scope)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), redirect_stdout(out), redirect_stderr(err):
            try:
                rc = cli.main(self.api, list(args))
            except SystemExit as e:  # argparse
                rc = e.code if isinstance(e.code, int) else 1
        r = SimpleNamespace(returncode=rc, stdout=out.getvalue(), stderr=err.getvalue())
        if check and rc != 0:
            self.case.fail(f"tasks {args}: {r.stdout}{r.stderr}")
        return r

    def out(self, *args, **kw) -> str:
        return self.run(*args, **kw).stdout.strip()

    def js(self, *args, **kw):
        return json.loads(self.out(*args, "--json", **kw))

    def err(self, *args, **kw) -> str:
        r = self.run(*args, check=False, **kw)
        self.case.assertNotEqual(r.returncode, 0, args)
        return r.stderr

    def done(self, tid: str) -> None:
        for status in ("work", "done"):
            self.out("move", tid, status)


def types(*entries) -> dict:
    """The project's local unit contributing task types."""
    return {"requires": {"tasks": ">=1"},
            "contrib": {"tasks:types": [{"id": e["type"], "value": e} for e in entries]}}


class TasksTest(TestCase):
    def tasks(self, **kw) -> Tasks:
        return Tasks(self, self.project(units=["tasks"], **kw))

    def test_graph_ready_and_moves(self):
        t = self.tasks()
        self.assertEqual(t.out("add", "Form", "--label", "ui", "--body", "Posts to /login."), "1")
        t.out("add", "API", "--field", "agent=codex", "--field", "model=gpt-5", "--field", 'fallback=["claude:opus"]')
        t.out("add", "Login", "--type", "feature", "--dep", "1", "--dep", "2")
        t.out("dep", "1", "2")
        self.assertEqual([x["id"] for x in t.js("list", "--ready")], [])  # drafts
        self.assertEqual(t.js("release", "1"), [2, 1])
        self.assertEqual(t.js("show", "3")["status"], "draft")
        self.assertEqual([x["id"] for x in t.js("list", "--ready")], [2])
        s = t.js("show", "2")
        self.assertEqual(s["fields"], {"agent": "codex", "model": "gpt-5", "fallback": ["claude:opus"]})
        self.assertEqual(s["dependents"], [1, 3])
        self.assertEqual(t.js("show", "1")["sections"][0]["text"], "Posts to /login.")
        self.assertIn("cannot move from 'open' to 'done'", t.err("move", "2", "done"))
        t.out("move", "2", "work")
        t.out("move", "2", "done", "--reason", "merged")
        self.assertEqual([x["id"] for x in t.js("list", "--ready")], [1])
        self.assertIn("dependency cycle", t.err("dep", "2", "3"))
        self.assertEqual([e["event"] for e in t.js("log", "2")], ["created", "moved", "moved", "moved"])
        self.assertEqual(set(t.js("show", "2")["times"]), {"draft", "open", "work", "done"})

    def test_a_task_needs_a_tier_or_an_agent_and_model(self):
        t = self.tasks()
        self.assertIn("--tier junior|middle|senior", t.err("add", "No model", model=False))
        self.assertEqual(t.js("list"), [])  # nothing was made
        self.assertEqual(t.out("add", "Tiered", "--tier", "senior", model=False), "1")
        self.assertEqual(t.js("show", "1")["fields"], {"tier": "senior"})
        self.assertEqual(t.out("add", "Direct", "--field", "agent=codex", "--field", "model=gpt-5", model=False), "2")
        self.assertEqual(t.out("backlog", "An idea"), "3")  # an item is never run: no model
        self.assertEqual(t.out("add", "Idea", "--backlog", model=False), "4")

    def test_the_agent_and_the_model_come_from_one_place(self):
        t = self.tasks()
        for args, why in ((("--field", "agent=codex"), "only an agent"), (("--field", "model=gpt-5"), "only a model"),
                          (("--tier", "senior", "--field", "agent=codex"), "only an agent"),
                          (("--tier", "senior", "--field", "model=gpt-5"), "only a model"),
                          (("--tier", "senior", "--field", "agent=codex", "--field", "model=gpt-5"), "together")):
            self.assertIn(why, t.err("add", "Mixed", *args, model=False))
        self.assertEqual(t.js("list"), [])

    def test_a_fallback_names_its_own_model(self):
        t = self.tasks()
        for fb in ('["claude"]', '[{"agent": "claude"}]'):
            self.assertIn("agent:model", t.err("add", "F", "--field", "fallback=" + fb))
        self.assertEqual(t.out("add", "F", "--field", 'fallback=["claude:sonnet", {"agent": "codex", "model": "x"}]'),
                         "1")

    def test_release_refuses_a_task_without_a_model_and_moves_none(self):
        t = self.tasks()
        t.out("add", "Fine")
        t.out("add", "Lost its tier", "--dep", "1")
        t.out("field", "2", "tier", "--remove")  # made before tiers, or the tier was taken away
        self.assertIn("task #2 cannot be released", t.err("release", "2"))
        self.assertEqual([t.js("show", str(i))["status"] for i in (1, 2)], ["draft", "draft"])  # none moved
        t.out("field", "2", "tier", "junior")
        self.assertEqual(t.js("release", "2"), [1, 2])

    def test_a_field_tier_is_one_of_three(self):
        t = self.tasks()
        t.out("add", "A")
        self.assertIn("unknown tier", t.err("field", "1", "tier", "banana"))
        t.out("field", "1", "tier", "senior")
        self.assertEqual(t.run("add", "X", "--tier", "genius", check=False, model=False).returncode, 2)  # argparse

    def test_the_tiers_are_a_setting_the_project_gives(self):
        tiers = {"junior": {"agent": "codex", "model": "mini"}, "middle": {"agent": "claude", "model": "sonnet"},
                 "senior": {"agent": "claude", "model": "opus", "effort": "high"}}
        p = self.project(units=["tasks"], local={"requires": {"tasks": ">=1"}, "configure": {"tasks": {"tiers": tiers}}})
        tiers_ = module("tasks.tiers")
        self.assertEqual(tiers_.resolve(p.api("tasks"), "junior"), {"agent": "codex", "model": "mini"})
        self.assertEqual(tiers_.resolve(p.api("tasks"), "senior")["effort"], "high")
        for bad, why in (({"junior": tiers["junior"]}, "middle"),
                         ({**tiers, "junior": {"agent": "claude"}}, "model")):
            p = self.project(units=["tasks"], local={"requires": {"tasks": ">=1"}, "configure": {"tasks": {"tiers": bad}}})
            r = p.run("tasks", "add", "X", "--tier", "junior")
            self.assertNotEqual(r.returncode, 0, r.stdout)
            self.assertIn(why, r.stderr)

    def test_a_type_with_its_own_model_needs_no_tier(self):
        t = self.tasks(local=types({"type": "tests", "own_model": True}))
        self.assertEqual(t.out("add", "Tests", "--type", "tests", model=False), "1")
        self.assertEqual(t.js("release", "1"), [1])
        self.assertIn("a task needs a model", t.err("add", "Plain", model=False))

    def test_a_type_s_default_tier_is_given_when_no_model_is_named(self):
        t = self.tasks(local=types({"type": "release", "default_tier": "senior"}))
        t.out("add", "Release", "--type", "release", model=False)
        t.out("add", "Cheap release", "--type", "release", "--tier", "middle", model=False)
        t.out("add", "Direct", "--type", "release", "--field", "agent=codex", "--field", "model=gpt-5", model=False)
        self.assertEqual([t.js("show", str(i))["fields"] for i in (1, 2, 3)],
                         [{"tier": "senior"}, {"tier": "middle"}, {"agent": "codex", "model": "gpt-5"}])
        self.assertIn("a task needs a model", t.err("add", "Plain", model=False))

    def test_a_type_belongs_to_one_unit(self):
        t = self.tasks(local=types({"type": "task"}))
        self.assertIn("one unit owns a type", t.err("list"))

    def test_tier_missing_gives_a_tier_to_old_tasks_only(self):
        t = self.tasks(local=types({"type": "tests", "own_model": True}))
        t.out("add", "Old", "--tier", "senior")
        t.out("field", "1", "tier", "--remove")  # as if made before tiers
        t.out("add", "Own pair", "--field", "agent=codex", "--field", "model=gpt-5")
        t.out("add", "New", "--tier", "junior")
        t.out("add", "Own model type", "--type", "tests", model=False)
        t.out("backlog", "An idea")
        self.assertEqual(t.js("tier-missing", "middle"), [1])
        self.assertEqual([t.js("show", str(i))["fields"].get("tier") for i in (1, 2, 3, 4, 5)],
                         ["middle", None, "junior", None, None])
        self.assertEqual(t.js("tier-missing", "middle"), [])  # nothing left to give

    def test_tier_missing_lists_the_tasks_with_a_bare_fallback_agent(self):
        t = self.tasks()
        t.out("add", "Old", "--tier", "junior")
        t.out("field", "1", "fallback", json.dumps(["codex"]))  # as made before a fallback named its model
        t.out("add", "Fine", "--tier", "junior", "--field", "fallback=" + json.dumps(["codex:gpt-5"]))
        t.out("add", "Dict", "--tier", "junior")
        t.out("field", "3", "fallback", json.dumps([{"agent": "codex"}]))
        text = t.out("tier-missing", "middle")
        self.assertIn("every task has a model already", text)
        self.assertIn("without a model", text)
        self.assertTrue(text.endswith("#1 #3"), text)  # the ones to fix by hand, at once

    def test_sections_open_at_a_status(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("section", "1", "wishes", "Try an empty password.", "--opens-at", "done")
        self.assertEqual(t.js("show", "1")["sections"], [])
        self.assertEqual(len(t.js("show", "1", "--all")["sections"]), 1)
        self.assertEqual(t.js("show", "1", "--all", scope=1)["sections"], [])
        t.out("release", "1")
        t.done("1")
        t.out("move", "1", "repeat")
        self.assertEqual(t.js("show", "1", scope=1)["sections"][0]["text"], "Try an empty password.")
        t.out("section", "1", "wishes", "And a long one.", "--append")
        self.assertIn("\n\nAnd a long one.", t.js("show", "1")["sections"][0]["text"])

    def test_scope(self):
        t = self.tasks()
        t.out("add", "base")
        t.out("add", "mine", "--dep", "1")
        t.out("add", "other")
        self.assertEqual([x["id"] for x in t.js("list", scope=2)], [1, 2])
        self.assertIn("no task 3", t.err("show", "3", scope=2))
        self.assertIn("only it and the tasks you made", t.err("label", "1", "x", scope=2))
        t.out("label", "2", "x", scope=2)
        self.assertEqual(t.out("add", "sub", scope=2), "4")
        t.out("field", "4", "k", "v", scope=2)
        self.assertEqual([x["id"] for x in t.js("list", scope=2)], [1, 2, 4])

    def test_scope_reads_the_backlog_its_run_filed(self):
        t = self.tasks()
        t.out("add", "earliest")  # 1: a dependency of a dependency
        t.out("add", "work", "--dep", "1")  # 2: the task a run works on
        t.out("add", "owner check", "--dep", "2")  # 3: its check, which waits for it
        self.assertEqual(t.out("add", "made by the dep's dep", scope=1), "4")
        self.assertEqual(t.out("backlog", "a bug seen on the side", scope=2), "5")
        self.assertEqual(t.out("backlog", "an idea from the run", scope=2), "6")
        self.assertEqual(t.out("add", "made by the run", scope=2), "7")
        self.assertEqual([x["id"] for x in t.js("list", "--backlog", scope=3)], [6, 5])
        self.assertEqual(t.js("show", "5", scope=3)["title"], "a bug seen on the side")
        self.assertEqual(t.js("show", "6", scope=3)["title"], "an idea from the run")
        self.assertEqual(t.js("show", "7", scope=3)["title"], "made by the run")  # made by a dependency
        self.assertEqual(t.js("show", "4", scope=3)["title"], "made by the dep's dep")  # two hops deep
        self.assertEqual([x["id"] for x in t.js("list", scope=3)], [1, 2, 3, 4, 5, 6, 7])  # what the run works with
        self.assertEqual(t.out("backlog", "someone else's item"), "8")
        self.assertEqual([x["id"] for x in t.js("list", scope=3)], [1, 2, 3, 4, 5, 6, 7])  # but not the backlog
        self.assertEqual([x["id"] for x in t.js("list", "--backlog", scope=3)], [8, 6, 5])  # asked for, it is there
        self.assertEqual(t.js("show", "8", scope=3)["title"], "someone else's item")

    def test_scope_reads_a_backlog_item_of_no_relation(self):
        t = self.tasks()
        t.out("add", "mine")  # 1
        self.assertEqual(t.out("backlog", "nothing to do with me"), "2")
        self.assertEqual([x["id"] for x in t.js("list", "--backlog", scope=1)], [2])
        self.assertEqual(t.js("show", "2", scope=1)["title"], "nothing to do with me")
        self.assertEqual([x["id"] for x in t.js("list", scope=1)], [1])  # a plain list leaves it out

    def test_scope_changes_only_its_own(self):
        t = self.tasks()
        t.out("add", "dep")  # 1: what my task waits for
        t.out("add", "mine", "--dep", "1")  # 2: the task I work on
        t.out("backlog", "an item")  # 3
        self.assertEqual(t.out("add", "made by my run", scope=2), "4")
        for args in (("edit", "1", "--title", "x"), ("label", "1", "x"), ("move", "1", "dropped"),
                     ("section", "1", "result", "t"), ("edit", "3", "--title", "x"), ("label", "3", "x"),
                     ("move", "3", "dropped"), ("section", "3", "result", "t"), ("finding", "3", "t")):
            self.assertIn("only it and the tasks you made", t.err(*args, scope=2))
        t.out("label", "2", "x", scope=2)  # my own task still changes
        t.out("label", "4", "x", scope=2)  # and so does what my run made

    def test_scope_hides_the_tasks_of_other_chains(self):
        t = self.tasks()
        t.out("add", "mine")  # 1
        t.out("add", "theirs")  # 2
        t.out("add", "theirs too", "--dep", "2")  # 3
        self.assertEqual(t.js("release", "3"), [2, 3])  # another chain, released
        self.assertEqual([x["id"] for x in t.js("list", scope=1)], [1])
        for tid in ("2", "3"):
            self.assertIn(f"no task {tid}", t.err("show", tid, scope=1))

    def test_static_chain_takes_no_new_tasks(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("add", "Docs")
        self.assertEqual(t.js("release", "2"), [1, 2])
        self.assertEqual(t.out("chain", "2"), "chain #2: static")
        for args, scope in ((("add", "More", "--dep", "1"), None), (("dep", "3", "1"), None),
                            (("dep", "2", "3"), None), (("add", "Sub"), 1)):
            self.assertIn("released as static", t.err(*args, scope=scope))
        self.assertIn('tasks backlog "title"', t.err("add", "Sub", scope=1))
        self.assertEqual(t.out("add", "Unrelated"), "4")
        t.out("finding", "1", "the token is stored in plain text", scope=1)
        self.assertIn("user's call", t.err("chain", "2", "dynamic", scope=2))
        t.out("chain", "2", "dynamic")
        self.assertEqual(t.js("show", t.out("add", "More", "--dep", "1"))["status"], "open")
        self.assertEqual(t.js("show", t.out("add", "Sub", scope=1))["status"], "open")
        t.out("dep", "3", "1")

    def test_a_running_task_spawns_one_in_its_place(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Merge", "--dep", "1")
        t.out("add", "Land", "--dep", "2")
        t.out("add", "Elsewhere")
        t.out("release", "3")
        t.out("chain", "3", "exclusive", "dev")
        self.assertIn("you work on task 3", t.err("spawn", "2", "x", "--tier", "junior", scope=3))
        self.assertIn("--tier", t.err("spawn", "2", "x"))  # a task with no model refused
        r = t.js("spawn", "2", "Resolve", "--tier", "senior", "--body", "what is left", scope=2)  # static: allowed
        self.assertEqual(r, {"id": 5, "status": "open"})
        new = t.js("show", "5")
        self.assertEqual((new["deps"], new["fields"]["tier"]), ([2], "senior"))
        self.assertEqual(t.js("show", "3")["deps"], [5])  # what waited for 2 waits for the new one
        t.out("field", "5", "k", "v", scope=2)  # the spawner's own
        self.assertEqual([e["event"] for e in t.js("log", "2")][-1], "spawned")
        t.out("chain", "3", "suspend")
        self.assertEqual(t.js("spawn", "3", "Tail", "--tier", "junior"), {"id": 6, "status": "open"})
        self.assertEqual([(c["root"], c["mode"], c["suspended"]) for c in t.js("chains")], [(6, "static", True)])
        self.assertEqual(t.js("chain", "6", "exclusive")["keys"], ["dev"])
        self.assertIn("6", [str(x) for x in t.js("show", "1")["suspended"]])
        self.assertEqual(t.js("spawn", "4", "Draft one", "--tier", "junior"), {"id": 7, "status": "draft"})
        t.out("move", "4", "dropped", "--reason", "no")
        self.assertIn("finished task spawns nothing", t.err("spawn", "4", "x", "--tier", "junior"))

    def test_suspend_and_resume_a_chain(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("add", "Docs")
        t.out("release", "2")
        self.assertEqual(t.out("chain", "1", "suspend"), "chain #2: suspended")  # any task of the chain names it
        self.assertEqual(t.out("chain", "2", "suspend"), "chain #2: already suspended")
        self.assertEqual(t.out("chain", "2"), "chain #2: static, suspended")
        self.assertEqual([x["suspended"] for x in t.js("list")], [[2], [2], []])
        self.assertEqual([x["status"] for x in t.js("list")], ["open", "open", "draft"])  # statuses stay
        self.assertIn("[suspended #2]", t.out("list"))
        self.assertIn("suspended: chain #2", t.out("show", "1"))
        self.assertNotIn("suspended", t.out("show", "3"))
        self.assertEqual(t.js("show", "2")["waits_for_suspended"], [2])  # it waits for open task 1, of chain 2
        self.assertNotIn("waits for", t.out("show", "2"))  # but it is held itself: that says it
        self.assertIn("not from a task run", t.err("chain", "2", "resume", scope=2))
        self.assertIn("in no chain going: it was not released", t.err("chain", "3", "suspend"))
        self.assertEqual(t.js("chain", "2", "resume"), {"root": 2, "suspended": False, "changed": True})
        self.assertEqual(t.out("chain", "2", "resume"), "chain #2: already running")
        self.assertEqual([x["suspended"] for x in t.js("list")], [[], [], []])
        self.assertEqual([e["event"] for e in t.js("log", "2")][-2:], ["chain_suspended", "chain_resumed"])

    def test_priority_is_an_integer_field_with_default_zero(self):
        t = self.tasks()
        t.out("add", "Plain")
        t.out("add", "High", "--field", "priority=5")
        self.assertEqual([x["priority"] for x in t.js("list")], [0, 5])
        t.out("field", "1", "priority", "-3")
        self.assertEqual(t.js("show", "1")["priority"], -3)
        self.assertEqual(t.js("show", "1")["fields"]["priority"], -3)
        self.assertIn("p-3", t.out("list").splitlines()[0])
        self.assertIn("p5", t.out("list").splitlines()[1])
        t.out("field", "1", "priority", "--remove")
        self.assertEqual(t.js("show", "1")["priority"], 0)
        self.assertNotIn(" p", t.out("list").splitlines()[0])
        for bad in ("high", "1.5", "true", "[1]", "null", "11", "-11", "1000"):
            self.assertIn("priority must be an integer", t.err("field", "1", "priority", bad))
        self.assertIn("from -10 to 10", t.err("field", "1", "priority", "11"))
        t.out("field", "1", "priority", "10")
        t.out("field", "1", "priority", "-10")
        self.assertIn("priority must be an integer", t.err("add", "Bad", "--field", "priority=often"))
        self.assertEqual(len(t.js("list")), 2)  # the refused add made nothing

    def test_a_priority_field_that_is_no_priority_counts_as_zero_and_is_flagged(self):
        # an old or imported value is not checked on the way in: it stays, counts as 0 and `list` and `show` say so
        t = self.tasks()
        old = t.p.tmp / "old.jsonl"
        old.write_text("\n".join(json.dumps(r) for r in (
            {"id": 1, "title": "Urgent", "fields": {"priority": "high"}},
            {"id": 2, "title": "Wild", "fields": {"priority": 99}},
            {"id": 3, "title": "Fine", "fields": {"priority": 2}})), encoding="utf-8")
        t.out("import", str(old))
        self.assertEqual([x["priority"] for x in t.js("list")], [0, 0, 2])
        lines = t.out("list").splitlines()
        self.assertIn('[priority "high" ignored: counts as 0]', lines[0])
        self.assertIn("[priority 99 ignored: counts as 0]", lines[1])
        self.assertNotIn("ignored", lines[2])
        self.assertIn("priority ignored: priority must be an integer", t.out("show", "1"))
        self.assertNotIn("ignored", t.out("show", "3"))

    def test_release_priority_sets_it_on_the_unfinished_chain(self):
        t = self.tasks()
        t.out("add", "API", "--field", "priority=9")
        t.out("add", "Login", "--dep", "1")
        t.out("add", "Docs")
        self.assertIn("released", t.out("release", "2", "--priority", "2"))
        self.assertEqual([x["priority"] for x in t.js("list")], [2, 2, 0])  # API's own is overwritten
        t.out("add", "Old")
        t.out("release", "4")
        t.done("4")
        t.out("add", "Next", "--dep", "4")  # the chain of Old is finished: it takes the task
        t.out("release", "5", "--priority", "7")
        self.assertEqual([x["priority"] for x in t.js("list")], [2, 2, 0, 0, 7])  # a done task is left alone
        self.assertNotEqual(t.run("release", "5", "--priority", "x", check=False).returncode, 0)
        self.assertEqual(t.js("show", "5")["priority"], 7)
        # all or none: a value that is no priority changes nothing, and nothing is released
        t.out("add", "Draft A")
        t.out("add", "Draft B", "--dep", "6", "--field", "priority=1")
        self.assertIn("from -10 to 10", t.err("release", "7", "--priority", "11"))
        self.assertEqual([t.js("show", x)["status"] for x in ("6", "7")], ["draft", "draft"])
        self.assertEqual([t.js("show", x)["priority"] for x in ("6", "7")], [0, 1])
        # 0 is the default: it removes the field instead of writing it
        t.out("release", "7", "--priority", "0")
        self.assertEqual([t.js("show", x)["priority"] for x in ("6", "7")], [0, 0])
        self.assertNotIn("priority", t.js("show", "7")["fields"])

    def synced(self) -> Tasks:
        """A workflow that gives the type sync its steps (matt-flow does)."""
        return self.tasks(local=types({"type": "sync", "command": "sync", "own_model": True}))

    def test_a_sync_reads_the_tasks_of_the_chain_it_syncs(self):
        """Its prompt sends it to `tasks show ID` for each task branch it merges: those tasks are in its scope."""
        t = self.synced()
        t.out("add", "API")  # 1
        t.out("add", "Login", "--dep", "1")  # 2
        t.out("add", "other")  # 3
        t.out("release", "2")
        t.out("release", "3")
        self.assertEqual(t.js("chain", "2", "sync")["sync"], 4)
        self.assertEqual([x["id"] for x in t.js("list", scope=4)], [1, 2, 4])
        self.assertEqual(t.js("show", "1", scope=4)["title"], "API")
        self.assertIn("no task 3", t.err("show", "3", scope=4))  # another chain
        self.assertIn("only it and the tasks you made", t.err("label", "1", "x", scope=4))

    def test_sync_needs_a_workflow_with_the_type(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("release", "1")
        self.assertIn("no workflow gives the task type 'sync'", t.err("chain", "1", "sync"))
        self.assertEqual(t.js("chains")[0]["suspended"], False)
        self.assertEqual(len(t.js("list")), 1)  # no task made

    def test_sync_suspends_the_chain_and_resumes_it_when_synced(self):
        t = self.synced()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("release", "2")
        self.assertIn("not from a task run", t.err("chain", "2", "sync", scope=2))
        self.assertEqual(t.js("chain", "1", "sync"), {"root": 2, "sync": 3, "held": False})
        sync = t.js("show", "3")
        self.assertEqual((sync["type"], sync["status"], sync["fields"]["sync_of"], sync["priority"], sync["suspended"]),
                         ("sync", "open", 2, 10, []))  # outside the chain: the runner may take it
        self.assertEqual([x["sync"] for x in t.js("list")][:2], [{"2": 3}, {"2": 3}])
        self.assertIn("[suspended #2 for sync #3]", t.out("list"))
        self.assertIn("suspended: chain #2 for sync #3", t.out("show", "1"))
        self.assertEqual(t.out("chains"), "#2 static, suspended for sync #3: #1 #2")
        self.assertEqual(t.js("chains")[0]["sync"], 3)
        self.assertIn("being synced by task 3", t.err("chain", "2", "sync"))
        self.assertIn("not from a task run", t.err("chain", "2", "synced", scope=3))
        self.assertIn("being synced by task 3, which is open", t.err("chain", "2", "synced"))  # merge under way
        self.assertEqual(t.js("chains")[0]["sync"], 3)
        t.done("3")
        self.assertEqual(t.out("chain", "2", "synced"), "chain #2: synced, resumed")
        self.assertEqual([x["suspended"] for x in t.js("list")], [[], [], []])
        self.assertIn("not being synced", t.err("chain", "2", "synced"))
        self.assertEqual([e["event"] for e in t.js("log", "2")][-4:],
                         ["chain_suspended", "chain_sync", "chain_resumed", "chain_synced"])

    def test_a_chain_suspended_by_hand_stays_suspended_after_its_sync(self):
        t = self.synced()
        t.out("add", "API")
        t.out("release", "1")
        t.out("chain", "1", "suspend")
        self.assertEqual(t.js("chain", "1", "sync")["held"], True)
        t.done("2")
        self.assertEqual(t.out("chain", "1", "synced"),
                         "chain #1: synced, stays suspended (`chain 1 resume` continues it)")
        self.assertEqual(t.js("chains")[0]["suspended"], True)
        t.out("chain", "1", "resume")
        # changed during the sync: resume lets it go on after it, suspend keeps it out
        t.out("chain", "1", "sync")
        self.assertEqual(t.out("chain", "1", "suspend"),
                         "chain #1: suspended for sync #3; it stays suspended after the sync")
        self.assertEqual(t.out("chain", "1", "resume"),
                         "chain #1: suspended for sync #3; it resumes when the sync is done")
        self.assertEqual(t.js("chains")[0]["suspended"], True)  # still out until it is synced
        t.done("3")
        self.assertEqual(t.out("chain", "1", "synced"), "chain #1: synced, resumed")

    def test_a_dropped_sync_leaves_the_chain_suspended(self):
        t = self.synced()
        t.out("add", "API")
        t.out("release", "1")
        t.out("chain", "1", "sync")
        t.out("move", "2", "dropped", "--reason", "not now")
        chain = t.js("chains")[0]
        self.assertEqual({k: chain[k] for k in ("root", "mode", "suspended", "sync", "tasks")},
                         {"root": 1, "mode": "static", "suspended": True, "sync": None, "tasks": [1]})
        self.assertNotIn("sync", t.out("list").splitlines()[0])
        self.assertEqual(t.js("chain", "1", "sync")["sync"], 3)  # a new sync may start
        t.done("1")  # the chain is over: nothing held, nothing to sync
        self.assertEqual(t.js("show", "3")["fields"]["sync_of"], 1)
        self.assertIn("nothing to mark synced", t.err("chain", "1", "synced"))
        self.assertIn("chain #1 is finished (its root is done): nothing to sync", t.err("chain", "1", "sync"))

    def test_a_chain_keeps_the_build_it_was_released_on(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("release", "1")
        build = str(t.api.set.path)
        self.assertEqual(t.js("chains")[0]["build"], build)
        st = store_.Store(t.api)
        self.addCleanup(st.close)
        self.assertEqual(st.chain_build(1), build)

    def test_a_chain_moves_to_this_set_on_the_users_word(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("add", "Docs")
        t.out("release", "2")
        st = store_.Store(t.api)
        self.addCleanup(st.close)
        with st.db:
            st.db.execute("UPDATE chains SET build='old-set' WHERE root=2")  # released on a set gone bad
        self.assertEqual(st.chain_build(1), "old-set")
        build = str(t.api.set.path)
        self.assertIn("not from a task run", t.err("chain", "1", "build", scope=1))
        self.assertEqual(t.js("chain", "1", "build"), {"root": 2, "old": "old-set", "build": build})
        self.assertEqual(st.chain_build(1), build)
        self.assertEqual(t.js("chains")[0]["build"], build)
        self.assertEqual(t.js("log", "2")[-1]["event"], "chain_build")
        self.assertIn("in no chain going", t.err("chain", "3", "build"))

    def test_suspend_names_one_chain(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("add", "Admin", "--dep", "1")
        t.out("release", "2", "--dynamic")
        t.out("release", "3", "--dynamic")
        self.assertIn("several chains (#2, #3)", t.err("chain", "1", "suspend"))  # task 1 is in both
        t.out("chain", "3", "suspend")
        self.assertEqual({x["id"]: x["suspended"] for x in t.js("list")}, {1: [3], 2: [], 3: [3]})
        t.done("3")  # a chain that is done is not suspended any more
        self.assertEqual([x["suspended"] for x in t.js("list")], [[], [], []])

    def test_a_finished_chain_cannot_be_suspended(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("release", "2")
        t.out("chain", "2", "suspend")
        t.done("1")
        t.done("2")
        self.assertEqual(t.js("list")[0]["suspended"], [])
        for tid in ("1", "2"):  # the root and a task of it
            for word in ("suspend", "resume"):
                self.assertIn(f"chain #2 is finished (its root is done): nothing to {word}", t.err("chain", tid, word))

    def test_a_task_that_joins_a_suspended_dynamic_chain_is_held(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("release", "2", "--dynamic")
        t.out("chain", "2", "suspend")
        follow = t.out("add", "Follow-up", "--dep", "2")  # added with a dependency on a member
        by_run = t.out("add", "From a run", scope=1)  # made by a run of a member
        later = t.out("add", "After the follow-up", "--dep", follow)  # and what hangs on those
        self.assertEqual({x["id"]: x["suspended"] for x in t.js("list")},
                         {1: [2], 2: [2], int(follow): [2], int(by_run): [2], int(later): [2]})
        self.assertEqual({x["status"] for x in t.js("list") if x["id"] > 2}, {"open"})  # statuses stay
        self.assertEqual(t.js("chains")[0]["tasks"], [1, 2, int(follow), int(by_run), int(later)])
        t.out("chain", "2", "resume")
        self.assertEqual([x["suspended"] for x in t.js("list")], [[]] * 5)
        other = t.out("add", "Other")  # unrelated: not of the chain
        t.out("chain", "2", "suspend")
        self.assertEqual(t.js("show", other)["suspended"], [])
        t.out("dep", other, follow)  # linked to a member: joins
        self.assertEqual(t.js("show", other)["suspended"], [2])

    def test_release_suspended_and_chains_list(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("add", "Docs")
        t.out("release", "3")
        self.assertIn("suspended", t.out("release", "2", "--suspended"))
        self.assertEqual([x["status"] for x in t.js("list")], ["open", "open", "open"])
        self.assertEqual([x["suspended"] for x in t.js("list")], [[2], [2], []])
        self.assertEqual([(c["root"], c["suspended"]) for c in t.js("chains")], [(2, True), (3, False)])
        self.assertEqual([c["root"] for c in t.js("chains", "--suspended")], [2])
        self.assertEqual(t.out("chains", "--suspended"), "#2 static, suspended: #1 #2")
        self.assertIn("user, not from", t.err("chains", scope=1))
        t.out("chain", "2", "resume")
        self.assertEqual(t.out("chains", "--suspended"), "no chains")
        t.done("3")
        self.assertIn("its chain is finished", t.err("release", "3", "--suspended"))  # a finished chain
        t.out("move", "3", "repeat")  # reopened: no suspension comes back
        self.assertEqual(t.out("chains", "--suspended"), "no chains")

    def test_a_task_leaves_a_dynamic_chain_when_its_link_is_removed(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("add", "Login", "--dep", "1")
        t.out("release", "2", "--dynamic")
        t.out("chain", "2", "suspend")

        def held(*ids):
            return [x["id"] for x in t.js("list") if x["suspended"] and x["id"] in ids]
        other = int(t.out("add", "Other"))
        t.out("dep", str(other), "2")
        self.assertEqual(held(other), [other])  # linked by mistake: held
        t.out("dep", str(other), "2", "--remove")
        self.assertEqual(held(other), [])  # unlinked: free again, the chain stays suspended
        mistake = int(t.out("add", "Mistake", "--dep", "2"))
        child = int(t.out("add", "Child", "--dep", str(mistake)))
        self.assertEqual(held(mistake, child), [mistake, child])
        t.out("dep", str(mistake), "2", "--remove")
        self.assertEqual(held(mistake, child), [])  # what joined through it leaves with it
        by_run = int(t.out("add", "From a run", scope=1))
        t.out("dep", str(by_run), "2")
        t.out("dep", str(by_run), "2", "--remove")
        self.assertEqual(held(by_run), [by_run])  # made in a member's run: stays of the chain
        self.assertEqual(held(1, 2), [1, 2])

    def test_a_task_waiting_for_a_suspended_chain_says_so_and_a_reopened_root_is_not_suspended(self):
        t = self.tasks()
        t.out("add", "Shared")
        t.out("add", "Mine", "--dep", "1")
        t.out("add", "Theirs", "--dep", "1")
        t.out("release", "2", "--dynamic")
        t.out("release", "3", "--dynamic")
        t.out("chain", "2", "suspend")
        self.assertEqual(t.js("show", "3")["waits_for_suspended"], [2])  # its dependency 1 is held by chain 2
        self.assertIn("waits for suspended chain #2", t.out("show", "3"))
        self.assertEqual(t.js("show", "1")["waits_for_suspended"], [])
        t.done("2")
        t.out("move", "2", "repeat")  # the root is reopened
        self.assertEqual(t.out("chains", "--suspended"), "no chains")

    def test_backlog_items_lie_there_until_sorted_out(self):
        t = self.tasks()
        self.assertEqual(t.out("backlog", "Runner waits for nothing", "--body", "It idles after a retry."), "1")
        self.assertEqual(t.out("backlog", "add", "close"), "2")  # a title is never taken for a subcommand
        self.assertEqual(t.out("add", "Flaky test", "--backlog"), "3")
        s = t.js("show", "1")
        self.assertEqual((s["status"], s["labels"], s["deps"], s["backlog"]), ("draft", ["backlog"], [], True))
        self.assertEqual(s["sections"][0]["text"], "It idles after a retry.")
        t.out("add", "Not backlog")
        self.assertFalse(t.js("show", "4")["backlog"])
        self.assertEqual([x["id"] for x in t.js("list", "--backlog")], [3, 2, 1])  # newest first
        self.assertEqual(t.out("list", "--backlog", "--text", "idles").count("#"), 1)
        self.assertIn("not runnable as it is", t.err("release", "1"))
        self.assertIn("not runnable as it is", t.err("move", "1", "open"))
        self.assertEqual(t.js("show", "1")["status"], "draft")
        self.assertEqual(t.js("list", "--ready"), [])

        t.out("add", "Chain end", "--dep", "4")
        self.assertIn("is not a backlog item", t.err("backlog", "close", "4", "--by", "5"))
        self.assertIn("no task 9", t.err("backlog", "close", "1", "--by", "9"))
        self.assertIn("not a chain", t.err("backlog", "close", "1", "--by", "2"))
        self.assertEqual(t.run("backlog", "close", "1", check=False).returncode, 2)  # --by is required
        self.assertIn("only a backlog item", t.err("move", "4", "closed"))
        self.assertEqual(t.out("backlog", "close", "1", "--by", "5"), "#1: closed into chain #5")
        s = t.js("show", "1")
        self.assertEqual((s["status"], s["fields"]), ("closed", {"closed_by": 5}))
        self.assertEqual(t.js("log", "1")[-1]["reason"], "planned in chain #5")  # the link was set before the move
        self.assertIn("not lying there any more", t.err("backlog", "close", "1", "--by", "5"))
        self.assertEqual([x["id"] for x in t.js("list", "--backlog")], [3, 2])
        self.assertEqual([x["id"] for x in t.js("list", "--backlog", "--status", "closed")], [1])
        self.assertEqual(t.js("list", "--status", "done"), [])  # a closed item is no done work
        self.assertIn("-> chain #5", t.out("list", "--backlog", "--status", "closed"))

        t.out("move", "5", "dropped")  # the chain it went into is gone: the list says so
        self.assertIn("-> chain #5 (dropped)", t.out("list", "--backlog", "--status", "closed"))
        t.out("backlog", "reopen", "1")
        s = t.js("show", "1")
        self.assertEqual((s["status"], s["fields"]), ("draft", {}))
        self.assertIn("is not a closed backlog item", t.err("backlog", "reopen", "1"))
        self.assertIn("is dropped", t.err("backlog", "close", "1", "--by", "5"))
        t.out("move", "2", "dropped", "--reason", "not worth it")
        self.assertEqual([x["id"] for x in t.js("list", "--backlog")], [3, 1])

    def test_the_backlog_label_has_one_rule_wherever_it_comes_from(self):
        t = self.tasks()
        t.out("add", "A")
        t.out("add", "B", "--dep", "1")
        t.out("add", "C")
        for args in (("add", "x", "--label", "backlog", "--dep", "1"), ("add", "x", "--backlog", "--dep", "1"),
                     ("label", "1", "backlog"), ("label", "2", "backlog")):
            self.assertRegex(t.err(*args), "takes no dependencies|cannot go to the backlog")
        self.assertEqual(t.js("list", "--backlog"), [])  # nothing half made
        t.out("label", "3", "backlog")
        self.assertIn("backlog item", t.err("dep", "3", "1"))
        self.assertIn("backlog item", t.err("dep", "1", "3"))
        self.assertEqual(t.out("add", "L", "--label", "backlog"), "4")  # the same as `add --backlog`
        self.assertEqual(t.js("show", "4")["labels"], ["backlog"])
        self.assertIn("not runnable as it is", t.err("release", "4"))
        t.out("release", "2")
        t.out("move", "1", "work")
        self.assertIn("cannot go to the backlog", t.err("label", "1", "backlog"))
        t.out("label", "3", "backlog", "--remove")  # out of the backlog: a task again
        self.assertEqual(t.js("release", "3"), [3])

    def test_closed_holds_only_for_a_proper_item_in_a_proper_chain(self):
        t = self.tasks()
        t.out("backlog", "Item")
        t.out("backlog", "Other item")
        t.out("add", "Chain")
        t.out("add", "Dropped chain")
        t.out("move", "4", "dropped")
        t.out("add", "Plain")
        t.out("field", "5", "closed_by", "3")
        self.assertIn("only a backlog item", t.err("move", "5", "closed"))
        for chain, why in (("2", "not a chain"), ("4", "is dropped"), ("99", "no task 99")):  # forged by hand
            t.out("field", "1", "closed_by", chain)
            self.assertIn(why, t.err("move", "1", "closed"))
            self.assertEqual(t.js("show", "1")["status"], "draft")
        t.out("field", "1", "closed_by", "3")
        t.out("move", "1", "closed")  # a proper chain: the same as `backlog close`
        self.assertIn("backlog reopen 1", t.err("label", "1", "backlog", "--remove"))
        self.assertEqual(t.js("show", "1")["labels"], ["backlog"])
        t.out("backlog", "reopen", "1")
        t.out("label", "1", "backlog", "--remove")
        self.assertEqual(t.js("show", "1")["labels"], [])

    def test_a_dynamic_chain_leaves_no_half_made_item(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("release", "1", "--dynamic")
        new = t.out("add", "L", "--label", "backlog", scope=1)
        self.assertEqual(t.js("show", new)["status"], "draft")  # it did not join the chain's pool
        self.assertEqual(t.js("show", "1")["dependents"], [])

    def test_adopt_makes_old_labelled_tasks_items(self):
        t = self.tasks()
        for title in ("Old open", "Old with dep", "Needed", "Needs it", "Working", "Fine"):
            t.out("add", title)
        c = sqlite3.connect(t.api.store("tasks").path / "tasks.db")  # what an old project holds: labels from before
        c.executemany("INSERT INTO labels VALUES (?, 'backlog')", [(1,), (2,), (3,), (5,)])
        c.executemany("INSERT INTO deps VALUES (?, ?)", [(2, 6), (4, 3)])
        c.executemany("UPDATE tasks SET status=? WHERE id=?", [("open", 1), ("open", 2), ("work", 5)])
        c.commit()
        c.close()
        self.assertEqual(t.js("list", "--ready"), [])  # not runnable even before adopting
        r = t.js("backlog", "adopt")
        self.assertEqual(r["adopted"], [1, 2])
        self.assertEqual([(k["id"], "depend" in k["why"] or "work" in k["why"]) for k in r["kept"]],
                         [(3, True), (5, True)])
        self.assertEqual([(x["id"], x["status"], x["deps"]) for x in t.js("list", "--backlog")],
                         [(5, "work", []), (3, "draft", []), (2, "draft", []), (1, "draft", [])])
        self.assertEqual(t.js("show", "4")["deps"], [3])  # what depends on an item is left to the person
        self.assertIn("is not done from inside", t.err("backlog", "adopt", scope=1))

    def test_backlog_is_written_from_a_task_run_in_a_static_chain(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("release", "1")
        self.assertIn("released as static", t.err("add", "Sub", scope=1))
        self.assertEqual(t.out("backlog", "A bug on the side", scope=1), "2")
        t.out("section", "2", "description", "Seen in the form.", scope=1)
        self.assertEqual([x["id"] for x in t.js("list", "--backlog")], [2])
        self.assertEqual(t.js("show", "2")["status"], "draft")
        self.assertEqual(t.js("show", "1")["dependents"], [])  # the chain is untouched

    def test_a_finished_chain_is_not_held(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("release", "1")
        t.done("1")
        self.assertEqual(t.js("show", t.out("add", "Next", "--dep", "1"))["status"], "draft")

    def test_points_tell_what_happens_and_before_move_may_refuse(self):
        t = self.tasks(local={"requires": {"tasks": ">=1"}, "contrib": {
            "tasks:created": [{"id": "log-created", "run": "hooks:created"}],
            "tasks:changed": [{"id": "log-changed", "run": "hooks:changed"}],
            "tasks:finding": [{"id": "log-finding", "run": "hooks:finding"}],
            "tasks:before-move": [{"id": "gate", "run": "hooks:before"}],
            "tasks:moved": [{"id": "log-moved", "run": "hooks:moved"}]}},
            files={"_echo/local/src/hooks.py": HOOKS})
        t.out("add", "A")
        t.out("label", "1", "x", scope=1)
        t.out("finding", "1", "the cache is never cleared")
        t.out("move", "1", "open")
        t.p.write("refuse", "")
        err = t.err("move", "1", "work")
        self.assertIn("move refused", err)
        self.assertIn("local:gate: not now", err)
        shown = t.js("show", "1")
        self.assertEqual(shown["status"], "open")
        self.assertEqual(shown["findings"][0]["text"], "the cache is never cleared")
        log = [json.loads(x) for x in (t.p.root / "hooks.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(log, [  # a handler sees every task: the run's scope is lifted
            {"point": "created", "id": 1, "scope": None},
            {"point": "changed", "id": 1, "change": "label", "scope": None},
            {"point": "finding", "id": 1, "finding": 1, "scope": None},
            {"point": "before-move", "id": 1, "from": "draft", "to": "open", "scope": None},
            {"point": "moved", "id": 1, "from": "draft", "to": "open", "scope": None}])

    def test_lifting_the_scope_leaves_an_empty_variable_for_what_runs_after(self):
        """An agent's session sets GIT_CONFIG_VALUE_0 to the empty string; putting the scope back must keep it for
        what the same process starts after (Windows drops an empty variable from a refilled environment, and git
        after it dies with `missing config value`). A process of its own: this one cannot hold an empty variable."""
        import echo
        probe = ("import os, subprocess, sys\n"
                 "sys.path.insert(0, sys.argv[1])\n"
                 "from types import SimpleNamespace as N\n"
                 "from echo.testkit import module\n"
                 "events = module('tasks.events')\n"
                 "store = N(api=N(point=lambda q: N(call=lambda payload: None)))\n"
                 "assert events.fire(store, 'moved', {}) == []\n"
                 "assert os.environ['ECHO_TASK_SCOPE'] == '1'\n"
                 "r = subprocess.run([sys.executable, '-c', 'import os; print(repr(os.environ.get(\"GIT_CONFIG_VALUE_0\")))'],"
                 " capture_output=True, text=True)\n"
                 "print(r.stdout.strip())\n")
        core = os.path.dirname(os.path.dirname(echo.__file__))
        r = subprocess.run([sys.executable, "-c", probe, core], capture_output=True, text=True,
                           env={**os.environ, "GIT_CONFIG_VALUE_0": "", SCOPE: "1"})
        self.assertEqual(r.stdout.strip(), "''", r.stderr)

    def test_units_add_statuses(self):
        t = self.tasks(local={"requires": {"tasks": ">=1"}, "contrib": {"tasks:workflow": [
            {"id": "review", "value": {"statuses": ["check"], "moves": [["work", "check"], ["check", "done"]]}}]}})
        t.out("add", "A")
        for status in ("open", "work", "check", "done"):
            t.out("move", "1", status)
        self.assertIn("check: -> done, dropped", t.out("statuses"))
        self.assertIn("types: task (default", t.out("statuses"))

    def test_status_without_a_runner_says_its_steps_run_by_hand(self):
        t = self.tasks()
        t.out("add", "API")
        t.out("release", "1")
        cards = t.js("status")
        self.assertEqual(len(cards), 1, cards)
        self.assertIn("status is the person's whole picture", t.err("status", scope=1))

    def test_chain_keys_go_only_to_a_task_that_heads_a_chain(self):
        t = self.tasks()
        st = store_.Store(t.api)
        self.addCleanup(st.close)
        x = st.add("X", "task", fields={"tier": "middle"})
        st.add("Root", "task", deps=[x], fields={"tier": "middle"})
        with self.assertRaisesRegex(store_.TaskError, "heads no chain"):
            st.exclusive(x, ["db"])
        with self.assertRaisesRegex(store_.TaskError, "heads no chain"):
            st.exclusive_root(x)  # `chain X exclusive` shows nothing under it either

    def test_the_cli_declares_shows_and_lists_keys(self):
        t = self.tasks()
        a = str(t.js("add", "A", "--field", "exclusive=db")["id"])
        t.out("add", "B", "--dep", a)
        t.out("add", "C", "--field", 'exclusive=["db"]')
        r = t.run("field", "3", "exclusive", "two words", check=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no spaces or commas", r.stdout + r.stderr)
        t.out("release", "2", "--dynamic", "--exclusive", "deploy", "--exclusive", "db")  # takes D below
        t.out("release", "3")
        self.assertIn("chain #2: db, deploy", t.out("chain", "1", "exclusive"))
        t.out("chain", "2", "exclusive", "db", "--remove")
        self.assertEqual(t.js("chain", "2", "exclusive")["keys"], ["deploy"])
        t.out("move", "1", "work")  # started by hand: its keys are held
        listed = t.out("list")
        self.assertIn("[waits for db held by #1]", next(x for x in listed.splitlines() if x.startswith("#3 ")))
        shown = t.out("show", "3")
        self.assertIn("exclusive: db", shown)
        self.assertIn("waits for db held by #1", shown)
        self.assertIn("db: held by #1", t.out("exclusive"))
        t.out("add", "D", "--dep", "1", "--field", "exclusive=db")  # joins chain 2, open
        self.assertIn("db handed over from #1", t.out("show", "4"))  # A started: D holds db after it
        table = t.js("exclusive")
        self.assertEqual(next(k for k in table if k["key"] == "db")["waiting"], [3])
        self.assertNotEqual(t.run("chain", "2", "exclusive", "x", scope=1, check=False).returncode, 0)

    def test_export_import(self):
        t = self.tasks()
        t.out("add", "A", "--label", "x")
        t.out("add", "B", "--dep", "1")
        t.out("finding", "2", "f")
        path = t.p.tmp / "out.jsonl"
        t.out("export", str(path))
        self.assertEqual(t.js("import", str(path)), {"1": 3, "2": 4})
        s = t.js("show", "4")
        self.assertEqual((s["deps"], s["findings"][0]["text"]), ([3], "f"))
        self.assertEqual(t.js("log", "4")[-1]["event"], "imported")


class ThroughTheClientTest(TestCase):
    def test_the_command_path_worktrees_and_any_language(self):
        p = self.project(units=["tasks"])
        r = p.run("tasks", "add", "Задача ë 🤖", "--tier", "middle", env={"PYTHONIOENCODING": ""})
        self.assertEqual(r.stdout.strip(), "1", r.stderr)
        self.assertIn("#1 [draft] Задача ë 🤖", p.run("tasks", "show", "1", env={"PYTHONIOENCODING": ""}).stdout)
        wt = p.tmp / "wt"
        p.git("worktree", "add", "-q", "--detach", str(wt))
        self.assertEqual(p.run("tasks", "add", "B", "--tier", "middle", cwd=wt).stdout.strip(), "2")
        self.assertEqual([x["title"] for x in json.loads(p.run("tasks", "list", "--json").stdout)],
                         ["Задача ë 🤖", "B"])
        self.assertEqual(p.git("status", "--porcelain"), "")  # the store is the clone's, out of git
        self.assertIn("python _echo/client/echo.py tasks", p.run("tasks", "help").stdout)
        r = p.run("tasks", "move", "1", "done")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tasks: ", r.stderr)
