"""tasks: the graph, chains, the backlog, tag defaults, sync, priority, exclusion keys, its points; the store is the clone's.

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
SCOPE, RUN, BRANCH = store_.SCOPE_ENV, store_.RUN_ENV, store_.BRANCH_ENV

HOOKS = """import json, os
def log(api, payload, point):
    with open(api.project.root / "hooks.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"point": point, **payload, "scope": os.environ.get("ECHO_TASK_SCOPE")}) + "\\n")
def created(api, payload): log(api, payload, "created")
def changed(api, payload): log(api, payload, "changed")
def finding(api, payload): log(api, payload, "finding")
def moved(api, payload): log(api, payload, "moved")
def handed_in(api, payload): log(api, payload, "handed-in")
def before(api, payload):
    if (api.project.root / "refuse").exists():
        raise api.Refuse("not now")
    log(api, payload, "before-move")
"""


def has_model(args) -> bool:
    return bool({"--model-tag", "--agent-tag", "--backlog", "backlog"} & set(args)) or any(a.startswith(("agent_tags=", "model_tag=")) for a in args)


class Tasks:
    """The tasks commands of one test project, in this process."""

    def __init__(self, case, p):
        self.case, self.p, self.api = case, p, p.api("tasks")

    def run(self, *args, scope=None, run=None, branch=None, check=True, model=True):
        if args[:1] == ("add",) and model and not has_model(args):
            args = (*args, "--model-tag", "medium")  # most tests are not about the model
        env = {k: v for k, v in os.environ.items() if k not in (SCOPE, RUN, BRANCH)}
        if scope is not None:
            env[SCOPE] = str(scope)
        if run is not None:
            env[RUN] = str(run)
        if branch is not None:
            env[BRANCH] = branch
        out, err = io.StringIO(), io.StringIO()
        # Replacing the mapping avoids rewriting unrelated environment entries.
        # On Windows repopulating os.environ loses empty Git configuration values.
        with mock.patch.object(os, "environ", env), redirect_stdout(out), redirect_stderr(err):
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

    def open_run(self, tid: int, cwd: str | None = None) -> int:
        """A run of the task, as the runner leaves one open on it when it starts it (started in `cwd`)."""
        con = sqlite3.connect(self.p.api("tasks").store("tasks").path / "tasks.db")
        try:
            with con:
                return con.execute("INSERT INTO runs (task, backend, model, session, cwd, started, state) VALUES "
                                   "(?, 'script', 'medium', 'ses_work', ?, '2026-01-01T00:00:00+00:00', 'running')",
                                   (tid, cwd)).lastrowid
        finally:
            con.close()


def types(*entries) -> dict:
    """The project's local unit contributing task types."""
    return {"requires": {"tasks": ">=1"},
            "contrib": {"tasks:types": [{"id": e["type"], "value": e} for e in entries]}}


class TasksTest(TestCase):
    tags = ("cpu-low", "disk-low")

    def tasks(self, **kw) -> Tasks:
        return Tasks(self, self.project(units=["tasks"], **kw))

    def test_graph_ready_and_moves(self):
        t = self.tasks()
        self.assertEqual(t.out("add", "Form", "--label", "ui", "--body", "Posts to /login."), "1")
        t.out("add", "API", "--agent-tag", "local", "--agent-tag", "work", "--model-tag", "custom")
        t.out("add", "Login", "--type", "feature", "--dep", "1", "--dep", "2")
        t.out("dep", "1", "2")
        self.assertEqual([x["id"] for x in t.js("list", "--ready")], [])  # drafts
        self.assertEqual(t.js("release", "1"), [2, 1])
        self.assertEqual(t.js("show", "3")["status"], "draft")
        self.assertEqual([x["id"] for x in t.js("list", "--ready")], [2])
        s = t.js("show", "2")
        self.assertEqual(s["fields"], {"agent_tags": ["local", "work"], "model_tag": "custom"})
        self.assertEqual(s["dependents"], [1, 3])
        self.assertEqual(t.js("show", "1")["sections"][0]["text"], "Posts to /login.")
        self.assertIn("cannot move from 'open' to 'done'", t.err("move", "2", "done"))
        t.out("move", "2", "work")
        t.out("move", "2", "done", "--reason", "merged")
        self.assertEqual([x["id"] for x in t.js("list", "--ready")], [1])
        self.assertIn("dependency cycle", t.err("dep", "2", "3"))
        self.assertEqual([e["event"] for e in t.js("log", "2")], ["created", "moved", "moved", "moved"])
        self.assertEqual(set(t.js("show", "2")["times"]), {"draft", "open", "work", "done"})

    def test_a_reader_never_sees_a_database_half_made(self):
        """A reader beside the first writer (a status, the runner's live picture) finds no store or a whole one."""
        api, seen, busy = self.tasks().api, [], []
        real = sqlite3.connect

        def read(statement):
            if busy:
                return  # a statement of the reader's own
            busy.append(statement)
            try:
                with store_.Store(api, readonly=True) as reader:
                    seen.append((reader.exists, reader.find() if reader.exists else None))
            except Exception as e:  # sqlite drops what a trace raises
                seen.append((statement[:60], repr(e)))
            finally:
                busy.clear()

        def connect(*args, **kwargs):
            db = real(*args, **kwargs)
            if not kwargs.get("uri"):
                read("connected")  # the file may lie there, nothing in it
                db.set_trace_callback(read)
            return db
        with mock.patch.object(store_.sqlite3, "connect", connect):
            made = store_.Store(api)
        self.addCleanup(made.close)
        made.db.set_trace_callback(None)
        read("made")
        self.assertEqual([], [x for x in seen if x not in ((False, None), (True, []))])
        self.assertEqual(((False, None), (True, [])), (seen[0], seen[-1]))

        # A file with nothing in it, as a writer stopped at once leaves it, is no store; the next writer makes it.
        made.close()
        for f in made.path.parent.glob("tasks.db*"):
            f.unlink()
        made.path.touch()
        with store_.Store(api, readonly=True) as reader:
            self.assertFalse(reader.exists)
        with store_.Store(api) as writer:
            self.assertEqual(1, writer.add("First", "task"))

    def test_add_with_a_key_makes_one_task_however_often_and_however_close_it_is_asked(self):
        """A caller retrying after a stop (or whose first `tasks add` outlived it) gets the task made with its key."""
        t = self.tasks()
        ask = ("add", "Repair", "--key", "sweep-1-ab", "--field", "x=1", "--body", "first")
        self.assertEqual(t.js(*ask), {"id": 1, "new": True})
        self.assertEqual(t.js(*ask), {"id": 1, "new": False})
        self.assertEqual(t.out(*ask), "1")
        one = t.js("show", "1")
        self.assertEqual((one["title"], one["fields"]["x"]), ("Repair", 1))
        self.assertEqual(next(x["text"] for x in one["sections"] if x["name"] == "description"), "first")
        self.assertEqual([e["event"] for e in t.js("log", "1")], ["created", "section_set"])  # one add: written once
        self.assertEqual(t.js("add", "Other", "--key", "sweep-2"), {"id": 2, "new": True})
        self.assertEqual(t.js("add", "Plain"), {"id": 3})  # no key: the answer as ever
        self.assertIn("an add key is", t.err("add", "Bad", "--key", "a b"))
        st = store_.Store(t.api)
        self.addCleanup(st.close)
        real, asked = st.key_record, []

        def late(key):  # its check ran before the first one committed
            asked.append(key)
            return None if len(asked) == 1 else real(key)
        with mock.patch.object(st, "key_record", side_effect=late):
            with self.assertRaises(store_.KeyTaken) as caught:
                st.add("Repair", fields=one["fields"], key="sweep-1-ab", description="first")
        self.assertEqual(caught.exception.tid, 1)
        self.assertEqual(sorted(x["id"] for x in t.js("list")), [1, 2, 3])  # the late insert left nothing

    def test_an_add_key_answers_only_the_task_made_with_it_and_release_with_it_only_that_one_unchanged(self):
        """A key is no secret (the sweep prints its token): it never adopts nor releases another draft."""
        t = self.tasks()
        self.assertEqual(t.js("add", "Repair", "--key", "k1", "--field", "x=1", "--body", "b"), {"id": 1, "new": True})
        for other in (("--field", "x=2", "--body", "b"), ("--field", "x=1")):  # another field, no description
            self.assertIn("the add key k1 is task 1, made as another task", t.err("add", "Repair", "--key", "k1", *other))
        self.assertEqual(t.js("add", "Other"), {"id": 2})
        self.assertIn("task 2 is not the one made with the add key k1", t.err("release", "2", "--key", "k1"))
        t.out("field", "1", "x", "3")  # changed after it was made
        self.assertIn("task 1 changed since it was made with the add key k1", t.err("release", "1", "--key", "k1"))
        self.assertEqual([t.js("show", n)["status"] for n in ("1", "2")], ["draft", "draft"])
        t.out("field", "1", "x", "1")  # as it was made
        self.assertEqual(t.js("release", "1", "--key", "k1"), [1])
        self.assertEqual(t.js("show", "1")["status"], "open")
        self.assertEqual(sorted(x["id"] for x in t.js("list")), [1, 2])

    def test_a_release_writes_all_in_one_transaction_or_nothing_and_drafts_changed_meanwhile_release_none(self):
        """The checks, the priority, the chain and the moves commit together: a stop inside leaves the drafts as they
        were (never open without their chain); a writer that changes the drafts after the vetoes were asked (a new
        draft dependency, a keyed draft edited) makes the release refuse, nothing opened."""
        t = self.tasks()
        t.out("add", "API")  # 1
        self.assertEqual(t.js("add", "Repair", "--dep", "1", "--key", "k1", "--field", "x=1"), {"id": 2, "new": True})
        real = store_.Store._moved

        def stopped(st, tid, *rest):  # the runner killed the maker between the first move and the second
            if tid == 2:
                raise KeyboardInterrupt
            real(st, tid, *rest)
        with mock.patch.object(store_.Store, "_moved", stopped), self.assertRaises(KeyboardInterrupt):
            t.run("release", "2", "--key", "k1", "--priority", "3", "--exclusive", "db")
        self.assertEqual([(t.js("show", n)["status"], t.js("show", n)["priority"]) for n in ("1", "2")],
                         [("draft", 0), ("draft", 0)])
        self.assertEqual((t.js("chains"), t.js("chain", "2", "exclusive")["keys"]), ([], []))
        other = store_.Store(t.api)  # another process's connection
        self.addCleanup(other.close)
        veto = cli.check_move

        def meanwhile(change):
            def asked(st, tid, old, new):
                if tid == 1:  # after the plan, before the transaction
                    change()
                return veto(st, tid, old, new)
            return mock.patch.object(cli, "check_move", asked)
        with meanwhile(lambda: other.field(2, "x", 2)):
            self.assertIn("task 2 changed since it was made with the add key k1", t.err("release", "2", "--key", "k1"))
        other.field(2, "x", 1)

        def new_dependency():
            other.add("Schema", fields={"model_tag": "medium"})  # 3
            other.dep(1, 3, True)
        with meanwhile(new_dependency):
            self.assertIn("its drafts changed while it was released (checked: #1 #2; now: #3 #1 #2)",
                          t.err("release", "2"))
        self.assertEqual([t.js("show", n)["status"] for n in ("1", "2", "3")], ["draft"] * 3)
        self.assertEqual(t.js("chains"), [])
        self.assertEqual(t.js("release", "2", "--key", "k1", "--priority", "3"), [3, 1, 2])
        self.assertEqual([(t.js("show", n)["status"], t.js("show", n)["priority"]) for n in ("1", "2", "3")],
                         [("open", 3)] * 3)
        self.assertEqual([c["root"] for c in t.js("chains")], [2])

    def test_a_keyed_add_into_a_dynamic_chain_opens_its_draft_once_whoever_gets_there_first(self):
        """A fresh add and a retried one (its maker stopped before the draft joined) take the same step; a draft
        another caller opened meanwhile is left as it is, no error and no second move."""
        t = self.tasks()
        t.out("add", "API")  # 1
        t.out("release", "1", "--dynamic")
        self.assertEqual(t.js("add", "B", "--dep", "1", "--key", "j1"), {"id": 2, "new": True})
        st = store_.Store(t.api)
        self.addCleanup(st.close)
        for key in ("j2", "j3"):  # a maker stopped between its add and the join: drafts 3 and 4
            st.add("C", deps=[1], fields={"model_tag": "medium", "agent_tags": []}, key=key)  # as `add` makes it
        self.assertEqual(t.js("add", "C", "--dep", "1", "--key", "j2"), {"id": 3, "new": False})
        veto = cli.check_move

        def raced(store, tid, old, new):  # another retry of j3 opens it while this one asks before-move
            st.move_from(tid, old, new, "joined the dynamic chain 1")
            return veto(store, tid, old, new)
        with mock.patch.object(cli, "check_move", raced):
            self.assertEqual(t.js("add", "C", "--dep", "1", "--key", "j3"), {"id": 4, "new": False})
        for n in ("2", "3", "4"):
            self.assertEqual(t.js("show", n)["status"], "open")
            self.assertEqual([e["event"] for e in t.js("log", n)].count("moved"), 1, n)

    def test_a_body_file_holding_a_dash_is_literal_and_a_missing_file_spawns_nothing(self):
        t = self.tasks()
        dash = t.p.write("dash.txt", "-")
        t.out("add", "Parent", "--body-file", str(dash))
        self.assertEqual(next(x["text"] for x in t.js("show", "1")["sections"] if x["name"] == "description"), "-")
        t.out("spawn", "1", "Child", "--model-tag", "medium", "--body-file", str(dash))
        self.assertEqual(next(x["text"] for x in t.js("show", "2")["sections"] if x["name"] == "description"), "-")
        missing = t.p.root / "missing.txt"
        self.assertIn("--body-file", t.err("spawn", "1", "Broken", "--model-tag", "medium", "--body-file", str(missing)))
        self.assertEqual([x["id"] for x in t.js("list")], [1, 2])  # no draft left from the failed spawn

    def test_bulk_body_field_and_section_travel_in_files(self):
        t = self.tasks()
        body, field, other, section = (t.p.write(n, text) for n, text in (
            ("body.txt", "a long description"), ("ids.json", json.dumps(["fake:a", "fake:b"])),
            ("other.json", json.dumps({"x": 1})), ("section.txt", "the long result")))
        tid = t.out("add", "Bulk", "--body-file", str(body), "--field-file", f"repair_tests={field}")
        t.out("field", tid, "other", "--from-file", str(other))
        t.out("section", tid, "result", "--from-file", str(section))
        got = t.js("show", tid)
        self.assertEqual(got["fields"]["repair_tests"], ["fake:a", "fake:b"])
        self.assertEqual(got["fields"]["other"], {"x": 1})
        sections = {s["name"]: s["text"] for s in got["sections"]}
        self.assertEqual((sections["description"], sections["result"]), ("a long description", "the long result"))

    def test_a_task_needs_tags_and_backlog_does_not(self):
        t = self.tasks()
        self.assertIn("--model-tag", t.err("add", "No model", model=False))
        self.assertEqual(t.js("list"), [])
        self.assertEqual(t.out("add", "Tagged", "--model-tag", "high"), "1")
        self.assertEqual(t.js("show", "1")["fields"], {"agent_tags": [], "model_tag": "high"})
        self.assertEqual(t.out("add", "Command", "--agent-tag", "unit"), "2")
        self.assertEqual(t.out("backlog", "An idea"), "3")
        self.assertEqual(t.out("add", "Idea", "--backlog", model=False), "4")

    def test_release_refuses_a_task_without_a_model_and_moves_none(self):
        t = self.tasks()
        t.out("add", "Fine")
        t.out("add", "Lost its tag", "--dep", "1")
        t.out("field", "2", "model_tag", "--remove")
        self.assertIn("task #2 cannot be released", t.err("release", "2"))
        self.assertEqual([t.js("show", str(i))["status"] for i in (1, 2)], ["draft", "draft"])  # none moved
        t.out("field", "2", "model_tag", "low")
        self.assertEqual(t.js("release", "2"), [1, 2])

    def test_old_fields_and_commands_are_refused(self):
        t = self.tasks()
        t.out("add", "A")
        for key in ("tier", "agent", "model", "fallback", "effort"):
            self.assertIn("removed", t.err("add", "B", "--field", key + "=old"))
            self.assertIn("removed", t.err("field", "1", key, "old"))
        self.assertNotEqual(t.run("add", "B", "--tier", "middle", check=False).returncode, 0)
        self.assertNotEqual(t.run("tier-missing", "middle", check=False).returncode, 0)

    def test_tags_are_validated_for_creation_and_changes(self):
        t = self.tasks()
        t.out("add", "A")
        for key, value in (("agent_tags", "work"), ("agent_tags", '[""]'), ("model_tag", "[]"),
                           ("model_tag", "  "), ("agent_tags", json.dumps(["local"] * 33))):
            self.assertIn(key, t.err("add", "B", "--field", f"{key}={value}"))
            self.assertIn(key, t.err("field", "1", key, value))

    def test_type_defaults_project_defaults_and_explicit_tags(self):
        local = types({"type": "release", "agent_tags": ["local"], "model_tag": "high"},
                      {"type": "tests", "agent_tags": ["run-tests"]})
        local["configure"] = {"tasks": {"type_tags": {"release": {"model_tag": "review"}}}}
        t = self.tasks(local=local)
        t.out("add", "Release", "--type", "release", model=False)
        t.out("add", "Cheap release", "--type", "release", "--model-tag", "medium")
        t.out("add", "Tests", "--type", "tests", model=False)
        t.out("spawn", "1", "Other", "--type", "release", "--agent-tag", "other")
        self.assertEqual([t.js("show", str(i))["fields"] for i in range(1, 5)],
                         [{"agent_tags": ["local"], "model_tag": "review"},
                          {"agent_tags": ["local"], "model_tag": "medium"},
                          {"agent_tags": ["run-tests"]},
                          {"agent_tags": ["other"], "model_tag": "review"}])

    def test_a_type_belongs_to_one_unit(self):
        t = self.tasks(local=types({"type": "task"}))
        self.assertIn("one unit owns a type", t.err("list"))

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
        self.assertIn("you work on task 3", t.err("spawn", "2", "x", "--model-tag", "low", scope=3))
        self.assertIn("--model-tag", t.err("spawn", "2", "x"))  # a task with no model refused
        r = t.js("spawn", "2", "Resolve", "--model-tag", "high", "--body", "what is left", scope=2)  # static: allowed
        self.assertEqual(r, {"id": 5, "status": "open"})
        new = t.js("show", "5")
        self.assertEqual((new["deps"], new["fields"]["model_tag"]), ([2], "high"))
        self.assertEqual(t.js("show", "3")["deps"], [5])  # what waited for 2 waits for the new one
        t.out("field", "5", "k", "v", scope=2)  # the spawner's own
        self.assertEqual([e["event"] for e in t.js("log", "2")][-1], "spawned")
        t.out("chain", "3", "suspend")
        self.assertEqual(t.js("spawn", "3", "Tail", "--model-tag", "low"), {"id": 6, "status": "open"})
        self.assertEqual([(c["root"], c["mode"], c["suspended"]) for c in t.js("chains")], [(6, "static", True)])
        self.assertEqual(t.js("chain", "6", "exclusive")["keys"], ["dev"])
        self.assertIn("6", [str(x) for x in t.js("show", "1")["suspended"]])
        self.assertEqual(t.js("spawn", "4", "Draft one", "--model-tag", "low"), {"id": 7, "status": "draft"})
        t.out("move", "4", "dropped", "--reason", "no")
        self.assertIn("finished task spawns nothing", t.err("spawn", "4", "x", "--model-tag", "low"))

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
        return self.tasks(local=types({"type": "sync", "command": "sync", "agent_tags": ["sync"]}))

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
        # Keep a runner's connection across the commands. Each command still
        # commits independently, without tearing down the WAL between moves.
        runner = store_.Store(t.api, scoped=False)
        self.addCleanup(runner.close)
        t.out("add", "API")
        t.out("release", "1")
        t.out("chain", "1", "suspend")
        self.assertEqual(t.js("chain", "1", "sync")["held"], True)
        t.done("2")
        self.assertEqual(t.out("chain", "1", "synced"),
                         "chain #1: synced, stays suspended (`chain 1 resume` continues it)")
        self.assertEqual(t.js("chains")[0]["suspended"], True)
        self.assertIn(1, runner.suspended())
        t.out("chain", "1", "resume")
        # changed during the sync: resume lets it go on after it, suspend keeps it out
        t.out("chain", "1", "sync")
        self.assertEqual(t.out("chain", "1", "suspend"),
                         "chain #1: suspended for sync #3; it stays suspended after the sync")
        self.assertEqual(t.out("chain", "1", "resume"),
                         "chain #1: suspended for sync #3; it resumes when the sync is done")
        self.assertEqual(t.js("chains")[0]["suspended"], True)  # still out until it is synced
        self.assertEqual(runner.syncs(), {1: 3})
        t.done("3")
        self.assertEqual(t.out("chain", "1", "synced"), "chain #1: synced, resumed")
        self.assertNotIn(1, runner.suspended())
        self.assertEqual(runner.syncs(), {})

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

    def test_a_hand_in_tells_the_work_context_of_the_task_and_its_chains(self):
        """`tasks:handed-in`: the task's id, type, status, areas, the roots of the chains going that hold it (the one
        it heads and every one that holds it), the branches its `chain:<name>` labels name, the folder its run started
        in, the branch a workflow's prepare env named, and the hand-in."""
        t = self.tasks(local={"requires": {"tasks": ">=1"},
                              "contrib": {"tasks:types": [{"id": "work", "value": {"type": "work", "hand_in": True}}],
                                          "tasks:handed-in": [{"id": "log-hand-in", "run": "hooks:handed_in"}]}},
                       files={"_echo/local/src/hooks.py": HOOKS})
        t.out("add", "Work", "--type", "work", "--area", "api", "--label", "chain:login")
        t.out("add", "Land it", "--type", "work", "--dep", "1")
        t.out("release", "2")
        t.out("move", "1", "work")
        run = t.open_run(1, cwd=str(t.p.root))
        t.out("move", "1", "done", scope=1, run=run, branch="task/1")
        log = [json.loads(x) for x in (t.p.root / "hooks.jsonl").read_text(encoding="utf-8").splitlines()]
        (said,) = [e for e in log if e["point"] == "handed-in"]  # the move waits in work: no `moved` yet
        self.assertEqual({k: said[k] for k in ("id", "type", "status", "areas", "roots", "chain_branches", "folder",
                                               "branch", "scope")},
                         {"id": 1, "type": "work", "status": "work", "areas": ["api"], "roots": [2],
                          "chain_branches": ["chain/login"], "folder": str(t.p.root), "branch": "task/1", "scope": None})
        self.assertEqual(said["handed_in"]["run"], run)
        self.assertEqual(t.out("release", "1"), "nothing to release")  # it also heads a chain of its own
        with store_.Store(t.api, scoped=False) as store:
            self.assertEqual(store.work_context(1)["roots"], [1, 2])  # its own and the one that holds it
            self.assertEqual(store.work_context(1)["chain_branches"], ["chain/login"])
        for status in ("work", "done"):  # its head chain goes on; the closed one's root stays in the context
            t.out("move", "2", status)
        with store_.Store(t.api, scoped=False) as store:
            self.assertEqual(store.work_context(1)["roots"], [1, 2])
            self.assertEqual(store.chain_roots(1), [1])  # the chains going

    def test_a_failing_handed_in_handler_is_a_warning_and_the_hand_in_stands(self):
        """A handler of `tasks:handed-in` that fails is reported as a warning (the ones before it ran); the task is
        handed in all the same."""
        failing = HOOKS + "\ndef boom(api, payload): raise RuntimeError('boom')\n"
        t = self.tasks(local={"requires": {"tasks": ">=1"},
                              "contrib": {"tasks:types": [{"id": "work", "value": {"type": "work", "hand_in": True}}],
                                          "tasks:handed-in": [{"id": "log-hand-in", "run": "hooks:handed_in"},
                                                              {"id": "z-boom", "run": "hooks:boom"}]}},
                       files={"_echo/local/src/hooks.py": failing})
        t.out("add", "Work", "--type", "work")
        t.out("release", "1")
        t.out("move", "1", "work")
        run = t.open_run(1)
        r = t.run("move", "1", "done", scope=1, run=run)
        self.assertIn("warning: tasks:handed-in: boom", r.stderr)
        self.assertIn("handed in", r.stdout)
        shown = t.js("show", "1")
        self.assertEqual((shown["status"], shown["handed_in"]["run"]), ("work", run))
        log = [json.loads(x) for x in (t.p.root / "hooks.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([e["point"] for e in log if e["point"] == "handed-in"], ["handed-in"])  # it ran first

    def test_a_broken_field_breaks_neither_the_hand_in_nor_its_context(self):
        """A field whose value is not JSON (a hand edit of the store): the context reads no field, so the hand-in
        still tells the point and the move stands."""
        t = self.tasks(local={"requires": {"tasks": ">=1"},
                              "contrib": {"tasks:types": [{"id": "work", "value": {"type": "work", "hand_in": True}}],
                                          "tasks:handed-in": [{"id": "log-hand-in", "run": "hooks:handed_in"}]}},
                       files={"_echo/local/src/hooks.py": HOOKS})
        t.out("add", "Work", "--type", "work", "--area", "api")
        t.out("release", "1")
        t.out("move", "1", "work")
        con = sqlite3.connect(t.p.api("tasks").store("tasks").path / "tasks.db")
        try:
            with con:
                con.execute("UPDATE fields SET value='not json' WHERE task=1 AND key='model_tag'")
        finally:
            con.close()
        run = t.open_run(1)
        r = t.run("move", "1", "done", scope=1, run=run)
        self.assertEqual(r.stderr, "")
        self.assertIn("handed in", r.stdout)
        log = [json.loads(x) for x in (t.p.root / "hooks.jsonl").read_text(encoding="utf-8").splitlines()]
        (said,) = [e for e in log if e["point"] == "handed-in"]
        self.assertEqual((said["id"], said["areas"], said["roots"], said["handed_in"]["run"]),
                         (1, ["api"], [1], run))
        with store_.Store(t.api, scoped=False) as store:
            self.assertEqual(store.handed_in(1)["run"], run)
            self.assertEqual(store.db.execute("SELECT status FROM tasks WHERE id=1").fetchone()[0], "work")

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
        x = st.add("X", "task", fields={"model_tag": "medium"})
        st.add("Root", "task", deps=[x], fields={"model_tag": "medium"})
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
        r = p.run("tasks", "add", "Задача ë 🤖", "--model-tag", "medium", env={"PYTHONIOENCODING": ""})
        self.assertEqual(r.stdout.strip(), "1", r.stderr)
        self.assertIn("#1 [draft] Задача ë 🤖", p.run("tasks", "show", "1", env={"PYTHONIOENCODING": ""}).stdout)
        wt = p.tmp / "wt"
        p.git("worktree", "add", "-q", "--detach", str(wt))
        self.assertEqual(p.run("tasks", "add", "B", "--model-tag", "medium", cwd=wt).stdout.strip(), "2")
        self.assertEqual([x["title"] for x in json.loads(p.run("tasks", "list", "--json").stdout)],
                         ["Задача ë 🤖", "B"])
        self.assertEqual(p.git("status", "--porcelain"), "")  # the store is the clone's, out of git
        self.assertIn("python _echo/client/echo.py tasks", p.run("tasks", "help").stdout)
        r = p.run("tasks", "move", "1", "done")
        self.assertEqual(r.returncode, 1)
        self.assertIn("tasks: ", r.stderr)
