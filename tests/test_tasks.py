import json
import os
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
        self.assertEqual(self.out("add", "Idea with a tier", "--backlog", "--tier", "middle", model=False), "5")
        self.assertEqual(self.js("show", "5")["fields"], {})  # the tier is dropped for an item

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

    def test_an_own_model_type_still_names_its_fallback_models(self):
        (self.repo / "_echo/scripts/tasks.d/own.json").write_text(json.dumps({"own_model": ["tests"]}), encoding="utf-8")
        r = self.run_tasks("add", "Tests", "--type", "tests", "--field", 'fallback=["claude"]', check=False,
                           model=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("agent:model", r.stderr)  # a bare fallback fails the launch otherwise
        self.assertEqual(self.js("list"), [])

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
        self.out("add", "Fine", "--tier", "junior", "--field", "fallback=" + json.dumps(["codex:gpt-5"]))
        self.out("add", "Dict", "--tier", "junior")
        db = sqlite3.connect(self.repo / "_echo/tasks/tasks.db")  # as made before a fallback named its model
        with db:
            db.execute("INSERT OR REPLACE INTO fields VALUES (1, 'fallback', ?)", (json.dumps(["codex"]),))
            db.execute("INSERT OR REPLACE INTO fields VALUES (3, 'fallback', ?)",
                       (json.dumps([{"agent": "codex", "effort": "high"}]),))
        db.close()
        text = self.out("tier-missing", "middle")
        self.assertIn("every task has a model already", text)
        self.assertIn("fallbacks rewritten with their model: #1 #3", text)  # as they would have inherited it
        self.assertNotIn("needs a person", text)
        self.assertEqual(self.js("show", "1")["fields"]["fallback"], ["codex:m-junior"])
        self.assertEqual(self.js("show", "3")["fields"]["fallback"],
                         [{"agent": "codex", "model": "m-junior", "effort": "high"}])  # the effort stays
        self.assertEqual(self.js("show", "2")["fields"]["fallback"], ["codex:gpt-5"])  # already its own: untouched

    def test_tier_missing_lists_what_still_needs_a_person(self):
        self.out("add", "A")
        self.out("field", "1", "tier", "--remove")  # as if made before tiers
        self.out("field", "1", "agent", "codex")  # a lone agent: no tier is given, a person fixes it
        self.out("add", "B")
        self.out("field", "2", "tier", "--remove")
        self.out("field", "2", "model", "gpt-5")  # a lone model
        text = self.out("tier-missing", "middle")
        self.assertIn("needs a person", text)
        self.assertIn("#1: a task names only an agent", text)
        self.assertIn("#2: a task names only a model", text)  # the same check release uses, so this is its list

    def test_release_refuses_a_config_without_tiers_even_for_a_direct_pair(self):
        self.set_tiers(None)
        self.out("add", "Direct", "--field", "agent=codex", "--field", "model=gpt-5")
        r = self.run_tasks("release", "1", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no model tiers", r.stderr)  # the runner would not start: refuse here, not there
        self.assertEqual(self.js("show", "1")["status"], "draft")

    def test_a_field_fallback_is_checked_like_add(self):
        self.out("add", "A")
        for fb in ('["claude"]', '[{"agent": "claude"}]', '[{"model": "x"}]'):
            r = self.run_tasks("field", "1", "fallback", fb, check=False)
            self.assertEqual(r.returncode, 1, fb)
            self.assertIn("agent:model", r.stderr)
        self.out("field", "1", "fallback", '["claude:sonnet"]')
        self.assertEqual(self.js("show", "1")["fields"]["fallback"], ["claude:sonnet"])

    def test_the_suggested_block_keeps_junior_cheap(self):
        (self.repo / "_echo/config.json").write_text(
            json.dumps({"runner": {"agent": "claude", "model": "opus"}}), encoding="utf-8")
        r = self.run_tasks("add", "X", "--tier", "middle", check=False, model=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn('"junior": {"agent": "claude", "model": "haiku"}', r.stderr)  # findings and compress stay cheap
        self.assertIn('"middle": {"agent": "claude", "model": "opus"}', r.stderr)  # the old pair: middle and senior
        self.assertIn('"senior": {"agent": "claude", "model": "opus"}', r.stderr)
        self.assertIn("keep it cheap", r.stderr)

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
        self.assertEqual(self.js("show", "1")["status"], "open")
        self.assertEqual(self.hooks(), [
            {"ECHO_TRIGGER": "echo:task-created", "ECHO_TASK_ID": "1"},
            {"ECHO_TRIGGER": "echo:task-changed", "ECHO_TASK_ID": "1", "ECHO_TASK_CHANGE": "label"},
            {"ECHO_TRIGGER": "echo:finding-added", "ECHO_TASK_ID": "1", "ECHO_FINDING_ID": "1"},
            {"ECHO_TRIGGER": "echo:task-pre-move", "ECHO_TASK_ID": "1", "ECHO_TASK_FROM": "draft", "ECHO_TASK_TO": "open"},
            {"ECHO_TRIGGER": "echo:task-moved", "ECHO_TASK_ID": "1", "ECHO_TASK_FROM": "draft", "ECHO_TASK_TO": "open"},
        ])
        self.assertEqual(self.js("show", "1")["findings"][0]["text"], "the cache is never cleared")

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
