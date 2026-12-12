"""The tasks bundle's `echo:status` reporter: one card per unit in work (a chain in flight, or a task outside any
chain): its name and title, done/total, the step now, what runs, what waits and why, its PR link; the whole merge
into dev under stage `dev`; a release under `staging`; a finished chain absent. One installed fixture project per
class, copied per test."""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from echo_lib import versions
from echo_lib.install import install
from tests.helpers import copy_of, git, template_of

SOURCE = Path(__file__).resolve().parent.parent
TITLES = ("Write the thing", "Check the thing", "Test the thing", "Finish: alpha",
          "Merge into dev: alpha", "Tests after the merge: alpha", "Land: alpha")
STEPS = ("work", "owner check", "tests", "hand-in", "merge", "tests", "merge")
ROOT_TITLE = TITLES[6]
CARD_TITLE = f"alpha · {ROOT_TITLE}"


def configure(root: Path) -> None:
    for k, v in (("user.email", "t@t"), ("user.name", "t"), ("core.autocrlf", "false")):
        git(root, "config", k, v)


def out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def commit(root: Path, message: str, files: dict[str, str]) -> None:
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


def echo_env(root: Path, extra: dict, *args: str) -> subprocess.CompletedProcess:
    outer = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}
    outer.update(extra)
    return subprocess.run([sys.executable, str(root / "_echo/echo.py"), "--root", str(root), *args],
                          capture_output=True, text=True, encoding="utf-8", env=outer)


def echo(root: Path, *args: str) -> subprocess.CompletedProcess:
    return echo_env(root, {}, *args)


def db(root: Path, query: str, args=()) -> list[tuple]:
    conn = sqlite3.connect(root / "_echo/tasks/tasks.db", timeout=20)
    try:
        with conn:
            return conn.execute(query, args).fetchall()
    finally:
        conn.close()


def tasks(root: Path) -> list[dict]:
    r = echo(root, "run", "tasks", "list", "--json")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def by_title(root: Path) -> dict[str, int]:
    """One read for every title: the fixture's five `list` calls per setUp became one."""
    return {t["title"]: t["id"] for t in tasks(root)}


def make(root: Path, title: str, type_: str, chain: str | None, *extra: str) -> int:
    args = ["run", "tasks", "add", title, "--type", type_]
    if chain:
        args += ["--label", f"chain:{chain}", "--field", f"chain=chain/{chain}"]
    r = echo(root, *args, "--tier", "middle", *extra)
    assert r.returncode == 0, r.stderr
    return int(r.stdout.strip())


def move(root: Path, task: int, to: str, reason: str = "") -> None:
    r = echo(root, "run", "tasks", "move", str(task), to, *(["--reason", reason] if reason else []))
    assert r.returncode == 0, r.stderr


def field(root: Path, task: int, key: str, value: str | None) -> None:
    r = echo(root, "run", "tasks", "field", str(task), key, *([value] if value is not None else ["--remove"]))
    assert r.returncode == 0, r.stderr


def runner(root: Path, alive: bool = True) -> None:
    """The runner's row: alive now, or gone (its heartbeat whatever it was), started after every event so far."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db(root, "INSERT OR REPLACE INTO runner (id, pid, host, started, heartbeat, threads, stop, events) "
             "VALUES (1,?,?,?,?,?,0,(SELECT COALESCE(MAX(id), 0) FROM runner_events))",
       (4321 if alive else None, "t", now, now, 8))


def add_run(root: Path, task: int, minutes: int = 12, backend: str = "claude", model: str = "sonnet") -> None:
    started = (datetime.now(timezone.utc) - timedelta(seconds=minutes * 60 + 30)).isoformat(timespec="seconds")
    db(root, "INSERT INTO runs (task, backend, model, started, state) VALUES (?,?,?,?,'running')",
       (task, backend, model, started))


def waiting(root: Path, task: int, why: str, when: str | None = None) -> None:
    at = when or datetime.now(timezone.utc).isoformat(timespec="seconds")
    db(root, "INSERT INTO runner_events (time, task, event, data) VALUES (?,?, 'waiting', ?)",
       (at, task, json.dumps({"why": why})))


def limit(root: Path, backend: str, until: str) -> None:
    db(root, "INSERT OR REPLACE INTO limits (backend, until) VALUES (?,?)", (backend, until))


def status(root: Path, *args: str) -> tuple[list[str], dict]:
    """The text (core renders it from the JSON) and the JSON."""
    text, data = echo(root, "status", *args), echo(root, "status", "--json")
    assert (text.returncode, data.returncode) == (0, 0), text.stderr + data.stderr
    return text.stdout.splitlines(), json.loads(data.stdout)


@contextmanager
def tasks_source():
    """The tasks bundle's sources on the path, before importing them (a fresh interpreter needs this first). A
    `tasks_lib` another test loaded from an installed copy is dropped first and after, so the import always takes
    the code under test, never a stale package that may lack a module (a slot's older copy, a fixture's install)."""
    path = str(SOURCE / "bundles/tasks/files/scripts")

    def purge() -> None:
        for name in [n for n in sys.modules if n == "tasks_lib" or n.startswith("tasks_lib.")]:
            del sys.modules[name]

    purge()
    sys.path.insert(0, path)
    try:
        yield
    finally:
        sys.path.remove(path)
        purge()


def config() -> dict:
    return {"branches": {"dev": "dev", "staging": "main"},
            "tiers": {t: {"agent": "fake", "model": t} for t in ("junior", "middle", "senior")}}


def build(case: unittest.TestCase) -> Path:
    """echo, the runner (the tasks bundle comes with it) and one released chain in today's shape: work -> owner
    check -> tests -> hand-in -> merge-dev -> post-merge-tests -> land, each open, plus the runner's tables."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    git(root, "init", "-q", "-b", "main")
    configure(root)
    install(SOURCE, root, ["runner"])
    (root / "_echo/scripts/tasks.d/status-fixture.json").write_text(json.dumps({
        "status_steps": {"work": "work", "tests": "tests", "tests-slow": "tests", "owner-check": "owner check",
                         "chain-end": "hand-in", "merge-dev": "merge", "post-merge-tests": "tests", "land": "merge",
                         "release": "release", "sync": "sync"},
        "status_stages": {"merge-dev": "dev", "post-merge-tests": "dev", "land": "dev", "release": "staging"},
        "status_cards": {"release": "matt-flow"},
        "status_work_fields": ["work"], "status_merge_fields": ["merge"],
        "status_roles": {"chain-end": "pr-into-dev", "merge-dev": "merge"}}),
        encoding="utf-8")  # the workflow's own metadata (matt-flow's)
    (root / "_echo/config.json").write_text(json.dumps(config()), encoding="utf-8")
    commit(root, "echo", {"README": "x\n"})
    git(root, "branch", "dev")
    assert not tasks(root)
    w = make(root, TITLES[0], "work", "alpha")
    c = make(root, TITLES[1], "owner-check", "alpha", "--dep", str(w), "--field", f"work={w}")
    t = make(root, TITLES[2], "tests", "alpha", "--dep", str(c), "--field", f"work={w}", "--field", f"check={c}")
    e = make(root, TITLES[3], "chain-end", "alpha", "--dep", str(t))
    m = make(root, TITLES[4], "merge-dev", "alpha", "--dep", str(e))
    p = make(root, TITLES[5], "post-merge-tests", "alpha", "--dep", str(m), "--field", f"merge={m}")
    l = make(root, TITLES[6], "land", "alpha", "--dep", str(p), "--field", f"merge={m}")
    field(root, m, "post_merge", str(p))
    field(root, m, "land", str(l))
    released = echo(root, "run", "tasks", "release", str(l))
    assert released.returncode == 0, released.stderr
    echo(root, "run", "runner", "status", "--json")  # the runner's tables, without a runner
    runner(root)
    commit(root, "chain", {"note.txt": "chain\n"})
    return root


class ChainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = template_of(cls, build)

    def setUp(self):
        self.repo = copy_of(self, self.template)
        runner(self.repo)  # the heartbeat is fresh, however long the class took
        ids = by_title(self.repo)
        self.w, self.c, self.t, self.e, self.m, self.p, self.l = (ids[x] for x in TITLES)

    def cards(self, data: dict) -> list[dict]:
        return data["in_work"]["items"] + data["in_dev"]["items"] + data["in_dev"]["staging_report"]["items"]

    def card(self, data: dict) -> dict:
        return next(i for i in self.cards(data) if i["id"] == f"#{self.l}")

    def test_every_step_is_named_with_its_counts(self):
        for done, (task, word) in enumerate(zip((self.w, self.c, self.t, self.e, self.m, self.p, self.l), STEPS)):
            lines, data = status(self.repo)
            item = self.card(data)
            self.assertEqual((item["state"], item["progress"]["done"], item["progress"]["total"]),
                             (word, done, 7))
            self.assertIn(f"    {word}: ", "\n".join(lines))
            move(self.repo, task, "work")
            move(self.repo, task, "done")

    def test_a_card_is_the_chain_not_its_tasks(self):
        lines, data = status(self.repo)
        self.assertEqual(len(data["in_work"]["items"]), 1)
        item = data["in_work"]["items"][0]
        self.assertEqual((item["id"], item["title"], item["branch"], item["state"], item["progress"]),
                         (f"#{self.l}", CARD_TITLE, "chain/alpha", "work", {"done": 0, "total": 7}))
        self.assertTrue(item["detail"].startswith("ждёт: the runner has not taken it yet"), item["detail"])
        self.assertIn(f"  #{self.l} {CARD_TITLE} [----------] 0/7", lines)
        self.assertIn("    work: ждёт: the runner has not taken it yet", lines)
        self.assertIn("  -> nothing holds them", lines)  # nothing keeps the runner from taking it
        for t in (self.w, self.c, self.t, self.e, self.m, self.p):
            self.assertNotIn(f"#{t} ", "\n".join(lines))  # no list of the chain's tasks

    def test_a_running_step_shows_agent_model_and_minutes(self):
        add_run(self.repo, self.w, minutes=12, backend="claude", model="sonnet")
        lines, data = status(self.repo)
        item = self.card(data)
        self.assertEqual(item["state"], "work")
        self.assertRegex(item["detail"], rf"^#{self.w} идёт · claude sonnet, 12m$")
        self.assertIn(f"    work: #{self.w} идёт · claude sonnet, 12m", lines)

    def test_a_finish_shows_what_is_busy_not_a_done_run(self):
        add_run(self.repo, self.t)
        db(self.repo, "UPDATE runs SET ended=?, state='ended', finish='running', finish_started=?",
           (datetime.now(timezone.utc).isoformat(timespec="seconds"),) * 2)
        _, data = status(self.repo)
        self.assertEqual(self.card(data)["state"], "tests")
        self.assertIn(f"#{self.t} идёт · claude sonnet", self.card(data)["detail"])

    def test_a_prepare_wait_shows_its_own_text(self):
        waiting(self.repo, self.w, "no free slot: all 9 are taken")
        _, data = status(self.repo)
        self.assertEqual(self.card(data)["detail"], f"#{self.w} ждёт: no free slot: all 9 are taken")

    def test_a_usage_limit_is_the_reason_and_the_hold(self):
        until = "2999-01-01T00:00:00+00:00"
        limit(self.repo, "claude", until)
        waiting(self.repo, self.w, f"claude: usage limit until {until}")
        lines, data = status(self.repo)
        self.assertEqual(self.card(data)["detail"], f"#{self.w} ждёт: claude: usage limit until {until}")
        self.assertIn(f"  -> held: #{self.w} waits: claude: usage limit until {until}", lines)

    def test_a_limit_belongs_to_its_own_backend(self):
        until = "2999-01-01T00:00:00+00:00"
        waiting(self.repo, self.w, f"claude: usage limit until {until}")
        limit(self.repo, "codex", until)  # another backend, the same reset time: not claude's
        self.assertNotIn("usage limit", "\n".join(status(self.repo)[0]))
        limit(self.repo, "claude", until)
        self.assertIn(f"#{self.w} ждёт: claude: usage limit until {until}", self.card(status(self.repo)[1])["detail"])

    def test_an_extended_limit_keeps_the_wait(self):
        waiting(self.repo, self.w, "claude: usage limit until 2030-01-01T00:00:00+00:00")
        limit(self.repo, "claude", "2999-01-01T00:00:00+00:00")  # extended since the event: still limited
        self.assertIn("usage limit", self.card(status(self.repo)[1])["detail"])

    def test_a_prepare_wait_is_in_the_hold_too(self):
        waiting(self.repo, self.w, "all slots are taken")
        lines, _ = status(self.repo)
        self.assertIn(f"  -> held: #{self.w} waits: all slots are taken", lines)  # not "nothing holds them"

    def test_two_parallel_steps_each_show_their_own_wait(self):
        """A unit with two eligible branches, both waiting: both named, each with its own reason, both in the hold."""
        a = make(self.repo, "Branch a", "work", "beta")
        b = make(self.repo, "Branch b", "work", "beta")
        end = make(self.repo, "Finish: beta", "chain-end", "beta", "--dep", str(a), "--dep", str(b))
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(end)).returncode, 0)
        waiting(self.repo, a, "all slots are taken")
        waiting(self.repo, b, "a higher-priority task goes first")
        lines, data = status(self.repo)
        item = next(i for i in data["in_work"]["items"] if i["id"] == f"#{end}")
        self.assertIn(f"#{a} ждёт: all slots are taken", item["detail"])
        self.assertIn(f"#{b} ждёт: a higher-priority task goes first", item["detail"])
        text = "\n".join(lines)
        self.assertIn(f"#{a} waits: all slots are taken", text)
        self.assertIn(f"#{b} waits: a higher-priority task goes first", text)

    def test_a_blocked_step_and_the_chain_that_holds_it(self):
        move(self.repo, self.t, "blocked", "tests red on dev")
        lines, data = status(self.repo)
        item = self.card(data)
        self.assertEqual((item["state"], item["detail"]), ("tests", f"#{self.t} blocked: tests red on dev"))
        self.assertIn(f"    tests: #{self.t} blocked: tests red on dev", lines)
        self.assertIn(f"  -> held: #{self.t} blocked", lines)

    def test_a_suspended_chain_says_so(self):
        r = echo(self.repo, "run", "tasks", "chain", str(self.l), "suspend")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines, data = status(self.repo)
        self.assertEqual(self.card(data)["detail"], "ждёт: chain suspended")
        self.assertIn("  -> held: chain alpha suspended", lines)
        echo(self.repo, "run", "tasks", "chain", str(self.l), "resume")
        self.assertNotIn("suspended", "\n".join(status(self.repo)[0]))

    def test_a_suspended_chain_wins_over_a_previous_wait(self):
        waiting(self.repo, self.w, "all slots are taken")
        r = echo(self.repo, "run", "tasks", "chain", str(self.l), "suspend")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines, data = status(self.repo)
        self.assertEqual(self.card(data)["detail"], "ждёт: chain suspended")  # the suspension is the fact now
        self.assertNotIn("all slots are taken", "\n".join(lines))  # not an old event beside it
        echo(self.repo, "run", "tasks", "chain", str(self.l), "resume")  # the event is still in the table
        self.assertIn(f"#{self.w} ждёт: all slots are taken", self.card(status(self.repo)[1])["detail"])

    def test_a_pending_session_keeps_its_wait_beside_a_running_sibling(self):
        a = make(self.repo, "Branch a", "work", "beta")
        b = make(self.repo, "Branch b", "work", "beta")
        end = make(self.repo, "Finish: beta", "chain-end", "beta", "--dep", str(a), "--dep", str(b))
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(end)).returncode, 0)
        add_run(self.repo, a)  # one branch runs
        move(self.repo, b, "work")  # the other is a continuation waiting for a slot: still `work`
        waiting(self.repo, b, "all slots are taken")
        item = next(i for i in self.cards(status(self.repo)[1]) if i["id"] == f"#{end}")
        self.assertIn(f"#{a} идёт", item["detail"])
        self.assertIn(f"#{b} ждёт: all slots are taken", item["detail"])

    def test_a_chain_suspended_for_a_sync_says_which(self):
        tasks_d = self.repo / "_echo/scripts/tasks.d/sync.json"
        tasks_d.write_text(json.dumps({"types": {"sync": "scripts/none.py"},
                                       "default_tier": {"sync": "middle"}}), encoding="utf-8")
        r = echo(self.repo, "run", "tasks", "chain", str(self.l), "sync", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        sync = json.loads(r.stdout)["sync"]
        lines, data = status(self.repo)
        item = self.card(data)
        self.assertEqual(item["detail"], f"ждёт: chain suspended for sync #{sync}")
        self.assertIn(f"  -> held: chain alpha suspended for sync #{sync}", lines)
        sync_item = next(i for i in data["in_work"]["items"] if i["id"] == f"#{sync}")
        self.assertEqual(sync_item["state"], "sync")

    def test_a_dropped_dependency_is_a_hard_stop_with_a_hold(self):
        move(self.repo, self.w, "work")
        move(self.repo, self.w, "done")
        move(self.repo, self.c, "dropped")  # the tests task's only dependency is gone: the unit cannot go on
        lines, data = status(self.repo)
        item = self.card(data)
        self.assertEqual((item["state"], item["detail"]),
                         ("tests", f"ждёт: dep #{self.c} dropped: the unit cannot go on"))
        self.assertIn(f"    tests: ждёт: dep #{self.c} dropped: the unit cannot go on", lines)
        self.assertIn(f"  -> held: #{self.t} waits on dropped dep #{self.c}: the unit cannot go on", lines)
        self.assertNotIn("deps not done", "\n".join(lines))

    def test_a_merely_open_dependency_is_still_deps_not_done(self):
        """The card's primary is always the closest runnable task, so `_why` is asked directly here: its open-dep
        branch is what a merely open or blocked dependency hits when nothing else can be chosen."""
        with tasks_source():
            from tasks_lib.status import _View, _why
            from tasks_lib.store import Store as TaskStore
            store = TaskStore(self.repo)
            try:
                task = store.briefs([self.c])[0]
                view = _View(store, {"alive": True, "runs": {}, "waiting": {}}, store.suspended(), store.syncs(),
                             None, [task])
                self.assertEqual(_why(view, task), f"deps not done: #{self.w}")  # #w is open, not dropped
            finally:
                store.db.close()

    def test_a_dropped_task_counts_in_neither(self):
        move(self.repo, self.c, "dropped")
        _, data = status(self.repo)
        self.assertEqual(self.card(data)["progress"], {"done": 0, "total": 6})

    def test_a_finished_chain_is_not_reported(self):
        for task in (self.w, self.c, self.t, self.e, self.m, self.p, self.l):
            move(self.repo, task, "work")
            move(self.repo, task, "done")
        lines, data = status(self.repo)
        self.assertEqual((data["in_work"]["items"], data["in_work"]["summary"]), ([], "none"))
        self.assertIn("in work: none -> nothing in work", lines)
        self.assertNotIn(f"#{self.l} ", "\n".join(lines))

    def test_the_whole_merge_into_dev_is_under_dev(self):
        for task in (self.w, self.c, self.t, self.e):
            move(self.repo, task, "work")
            move(self.repo, task, "done")
        lines, data = status(self.repo)
        self.assertEqual(data["in_work"]["items"], [])
        item = self.card(data)
        self.assertEqual((item["id"], item["title"], item["state"], item["progress"]),
                         (f"#{self.l}", CARD_TITLE, "merge", {"done": 4, "total": 7}))
        self.assertIn(f"  #{self.l} {CARD_TITLE} [######----] 4/7", lines)
        self.assertIn("    merge: ждёт: the runner has not taken it yet", lines)
        add_run(self.repo, self.m)
        _, data = status(self.repo)
        self.assertEqual(data["in_work"]["items"], [])
        self.assertIn(f"#{self.m} идёт · claude sonnet, 12m", self.card(data)["detail"])

    def test_the_tests_after_the_merge_and_land_are_under_dev_and_retry(self):
        for task in (self.w, self.c, self.t, self.e, self.m):
            move(self.repo, task, "work")
            move(self.repo, task, "done")
        _, data = status(self.repo)
        self.assertEqual(data["in_work"]["items"], [])
        item = self.card(data)
        self.assertEqual((item["state"], item["progress"]), ("tests", {"done": 5, "total": 7}))
        add_run(self.repo, self.p)
        self.assertIn(f"#{self.p} идёт · claude sonnet, 12m", self.card(status(self.repo)[1])["detail"])
        db(self.repo, "UPDATE runs SET ended=?, state='ended' WHERE task=?",
           (datetime.now(timezone.utc).isoformat(timespec="seconds"), self.p))
        move(self.repo, self.p, "work")
        move(self.repo, self.p, "done")
        item = self.card(status(self.repo)[1])
        self.assertEqual((item["state"], item["progress"]), ("merge", {"done": 6, "total": 7}))
        move(self.repo, self.l, "blocked", "dev is red")
        item = self.card(status(self.repo)[1])
        self.assertEqual((item["state"], item["detail"]), ("merge", f"#{self.l} blocked: dev is red"))
        move(self.repo, self.l, "repeat")  # retried: the runner continues it in place
        item = self.card(status(self.repo)[1])
        self.assertEqual((item["state"], item["detail"]), ("merge", "ждёт: waits for the runner to continue it"))
        add_run(self.repo, self.l)
        self.assertIn(f"#{self.l} идёт · claude sonnet", self.card(status(self.repo)[1])["detail"])

    def test_a_task_outside_any_chain_is_the_same_card(self):
        lone = make(self.repo, "Lone fix", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(lone)).returncode, 0)
        move(self.repo, lone, "blocked", "needs a decision")
        _, data = status(self.repo)
        item = next(i for i in data["in_work"]["items"] if i["id"] == f"#{lone}")
        self.assertEqual((item["title"], item["progress"], item["state"], item["detail"]),
                         ("Lone fix", {"done": 0, "total": 1}, "work", f"#{lone} blocked: needs a decision"))
        self.assertIsNone(item.get("branch"))

    def test_a_lone_task_with_a_chain_field_keeps_its_own_title(self):
        lone = make(self.repo, "Not released yet", "work", "other")  # a chain field, but no chain in flight
        move(self.repo, lone, "open")
        _, data = status(self.repo)
        item = next(i for i in data["in_work"]["items"] if i["id"] == f"#{lone}")
        self.assertEqual((item["title"], item["state"]), ("Not released yet", "work"))

    def test_the_pr_link_is_the_units_and_shows_with_v(self):
        url = "https://example.test/pr/7"
        field(self.repo, self.e, "pr", url)  # the chain-end's PR into dev
        plain, data = status(self.repo)
        self.assertEqual(self.card(data)["link"], url)
        self.assertNotIn(url, "\n".join(plain))
        self.assertIn(url, "\n".join(status(self.repo, "-v")[0]))

    def test_the_pr_link_precedence_is_step_then_work_then_chain_end_then_root(self):
        def link() -> str | None:
            return self.card(status(self.repo)[1]).get("link")

        field(self.repo, self.c, "pr", "https://example.test/owner-check")  # another task's PR is not the unit's
        self.assertIsNone(link())
        field(self.repo, self.e, "pr", "https://example.test/chain-end")  # the PR into dev
        self.assertEqual(link(), "https://example.test/chain-end")
        field(self.repo, self.w, "pr", "https://example.test/step")  # the step's own wins
        self.assertEqual(link(), "https://example.test/step")
        field(self.repo, self.w, "pr", None)
        field(self.repo, self.e, "pr", None)
        field(self.repo, self.l, "pr", "https://example.test/root")  # the root's, when neither is there
        self.assertEqual(link(), "https://example.test/root")

    def test_the_owner_checks_link_is_the_work_it_reviews(self):
        # the step is the owner check, its explicit work is #w: its PR is the unit's
        move(self.repo, self.w, "work")
        move(self.repo, self.w, "done")
        field(self.repo, self.w, "pr", "https://example.test/work")
        field(self.repo, self.e, "pr", "https://example.test/chain-end")
        item = self.card(status(self.repo)[1])
        self.assertEqual((item["state"], item["link"]), ("owner check", "https://example.test/work"))

    def test_a_chain_end_from_another_chain_is_not_the_units(self):
        # a lower-id member (an ancestor) made a chain-end with a PR: the unit's own chain-end still gives the link
        r = echo(self.repo, "run", "tasks", "edit", str(self.w), "--type", "chain-end")
        self.assertEqual(r.returncode, 0, r.stderr)
        field(self.repo, self.c, "work", None)  # no work reference: only the chain-end's own PR is left
        field(self.repo, self.w, "pr", "https://example.test/another-chain")
        field(self.repo, self.e, "pr", "https://example.test/the-unit")
        move(self.repo, self.w, "work")
        move(self.repo, self.w, "done")
        self.assertEqual(self.card(status(self.repo)[1])["link"], "https://example.test/the-unit")

    def test_a_workflows_role_finds_the_chain_end_after_a_rename(self):
        (self.repo / "_echo/scripts/tasks.d/zz-roles.json").write_text(
            json.dumps({"status_roles": {"gate": "pr-into-dev"}}), encoding="utf-8")
        r = echo(self.repo, "run", "tasks", "edit", str(self.e), "--type", "gate")
        self.assertEqual(r.returncode, 0, r.stderr)
        field(self.repo, self.e, "pr", "https://example.test/the-unit")
        self.assertEqual(self.card(status(self.repo)[1])["link"], "https://example.test/the-unit")

    def test_the_name_comes_from_the_root_not_a_members_chain(self):
        field(self.repo, self.w, "chain", "chain/other")  # a member that came in from another chain
        item = self.card(status(self.repo)[1])
        self.assertEqual((item["title"], item["branch"]), (CARD_TITLE, "chain/alpha"))

    def test_an_invalid_branch_field_falls_back_to_the_title(self):
        field(self.repo, self.l, "chain", "123")
        field(self.repo, self.m, "chain", "123")
        lone = make(self.repo, "A healthy unit", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(lone)).returncode, 0)
        _, data = status(self.repo)  # the whole report survives one bad field
        item = self.card(data)
        self.assertEqual((item["title"], item.get("branch")), (ROOT_TITLE, None))
        self.assertIn(f"#{lone}", [i["id"] for i in data["in_work"]["items"]])

    def test_a_wait_for_an_exclusion_key_names_it_and_its_release(self):
        for task in (self.w, self.c, self.t, self.e):
            move(self.repo, task, "work")
            move(self.repo, task, "done")
        holder = make(self.repo, "Another merge", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(holder)).returncode, 0)
        field(self.repo, holder, "exclusive", "dev")
        add_run(self.repo, holder)  # it holds the key now
        field(self.repo, self.m, "exclusive", "dev")
        item = self.card(status(self.repo)[1])
        self.assertEqual((item["state"], item["detail"]), ("merge", f"#{self.m} ждёт: dev held by #{holder}"))
        move(self.repo, holder, "work")
        move(self.repo, holder, "done")  # its run ended and it left the key
        db(self.repo, "UPDATE runs SET ended=? WHERE task=?",
           (datetime.now(timezone.utc).isoformat(timespec="seconds"), holder))
        item = self.card(status(self.repo)[1])
        self.assertEqual(item["detail"], "ждёт: the runner has not taken it yet")

    def test_a_key_held_by_a_blocked_task_is_named(self):
        for task in (self.w, self.c, self.t, self.e):
            move(self.repo, task, "work")
            move(self.repo, task, "done")
        holder = make(self.repo, "A blocked holder", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(holder)).returncode, 0)
        field(self.repo, holder, "exclusive", "dev")
        add_run(self.repo, holder)  # started: a blocked task keeps its keys
        move(self.repo, holder, "blocked", "waiting for a person")
        field(self.repo, self.m, "exclusive", "dev")
        item = self.card(status(self.repo)[1])
        self.assertEqual((item["state"], item["detail"]), ("merge", f"#{self.m} ждёт: dev held by #{holder}"))

    def test_a_fast_restart_does_not_revive_the_previous_wait(self):
        waiting(self.repo, self.w, "all slots are taken")  # the previous runner's event, in the same second
        runner(self.repo)  # restarted now: the event id boundary is taken from this moment
        self.assertEqual(self.card(status(self.repo)[1])["detail"], "ждёт: the runner has not taken it yet")
        waiting(self.repo, self.w, "a fresh wait")  # after the restart: this one is current
        self.assertEqual(self.card(status(self.repo)[1])["detail"], f"#{self.w} ждёт: a fresh wait")

    def test_stale_waits_are_not_current_ones(self):
        # an old runner generation, an expired limit, a started task and a dropped one keep their old events: none
        # of them is a wait now
        old = make(self.repo, "Old generation", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(old)).returncode, 0)
        waiting(self.repo, old, "all slots are taken")  # the previous runner's event
        runner(self.repo)  # restarted after it: the event id boundary leaves it behind
        waiting(self.repo, self.w, "claude: usage limit until 2000-01-01T00:00:00+00:00")  # reset since
        limit(self.repo, "claude", "2000-01-01T00:00:00+00:00")
        started = make(self.repo, "Started", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(started)).returncode, 0)
        add_run(self.repo, started)  # it runs: its old wait is not a wait
        waiting(self.repo, started, "all slots are taken")
        dropped = make(self.repo, "Dropped", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(dropped)).returncode, 0)
        waiting(self.repo, dropped, "the dropped one's old wait")
        move(self.repo, dropped, "dropped")
        lines, data = status(self.repo)
        text = "\n".join(lines)
        self.assertNotIn("all slots are taken", text)
        self.assertNotIn("usage limit", text)
        self.assertNotIn("the dropped one's old wait", text)
        started_item = next(i for i in self.cards(data) if i["id"] == f"#{started}")
        self.assertIn(f"#{started} идёт", started_item["detail"])

    def test_the_run_scope_is_ignored_by_the_dashboard(self):
        lone = make(self.repo, "Lone scope", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(lone)).returncode, 0)
        r = echo_env(self.repo, {"ECHO_TASK_SCOPE": str(self.w)}, "status", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        ids = {i["id"] for i in json.loads(r.stdout)["in_work"]["items"]}
        self.assertEqual(ids, {f"#{self.l}", f"#{lone}"})  # the whole picture, not the scope's task

    def test_a_direct_status_from_a_task_run_is_refused(self):
        r = echo_env(self.repo, {"ECHO_TASK_SCOPE": str(self.w)}, "run", "tasks", "status")
        self.assertEqual(r.returncode, 1)
        self.assertIn("person's whole picture", r.stderr)
        direct = echo(self.repo, "run", "tasks", "status")  # no scope: the same read-only view as the dashboard
        self.assertEqual(direct.returncode, 0, direct.stderr)
        stages = {rep["stage"]: rep for rep in json.loads(direct.stdout)}
        self.assertEqual([i["id"] for i in stages["work"]["items"]], [f"#{self.l}"])

    def test_a_plain_task_reads_work_and_a_slow_tests_task_reads_tests(self):
        plain = make(self.repo, "Plain task", "task", None)
        slow = make(self.repo, "Slow tests", "tests-slow", None)
        for task in (plain, slow):
            self.assertEqual(echo(self.repo, "run", "tasks", "release", str(task)).returncode, 0)
        data = status(self.repo)[1]
        by_id = {i["id"]: i for i in data["in_work"]["items"]}
        self.assertEqual(by_id[f"#{plain}"]["state"], "work")  # the default type is a work step
        self.assertEqual(by_id[f"#{slow}"]["state"], "tests")

    def test_the_newest_of_two_runs_is_shown(self):
        add_run(self.repo, self.w, minutes=30)
        add_run(self.repo, self.w, minutes=2)
        detail = self.card(status(self.repo)[1])["detail"]
        self.assertRegex(detail, rf"^#{self.w} идёт · claude sonnet, 2m$")

    def test_an_old_runs_table_loses_the_runs_not_the_liveness(self):
        db(self.repo, "DROP TABLE runs")
        db(self.repo, "CREATE TABLE runs (id INTEGER PRIMARY KEY, task INTEGER NOT NULL, backend TEXT, model TEXT, "
                      "session TEXT, chat TEXT, log TEXT, cwd TEXT, pid INTEGER, started TEXT NOT NULL, ended TEXT, "
                      "code INTEGER, state TEXT NOT NULL, note TEXT)")
        lines, data = status(self.repo)  # no finish/finish_started: the view is empty, the cards stay
        self.assertEqual(len(data["in_work"]["items"]), 1)
        self.assertEqual(self.card(data)["detail"],
                         "ждёт: the runner runs, but its runs cannot be read: upgrade the runner bundle")
        self.assertIn("  -> held: the runner runs, but its runs cannot be read: upgrade the runner bundle", lines)

    def test_a_stopped_runner_with_an_old_schema_is_stopped(self):
        runner(self.repo, alive=False)
        db(self.repo, "DROP TABLE runs")
        db(self.repo, "CREATE TABLE runs (id INTEGER PRIMARY KEY, task INTEGER NOT NULL, backend TEXT, model TEXT, "
                      "session TEXT, chat TEXT, log TEXT, cwd TEXT, pid INTEGER, started TEXT NOT NULL, ended TEXT, "
                      "code INTEGER, state TEXT NOT NULL, note TEXT)")
        lines, data = status(self.repo)
        # a stopped runner is never described as one whose runs are merely unavailable
        self.assertEqual(self.card(data)["detail"], "ждёт: the runner is not running")
        self.assertIn("  -> held: the runner is not running", lines)

    def test_a_bad_waiting_event_is_skipped_and_the_good_one_shows(self):
        db(self.repo, "INSERT INTO runner_events (time, task, event, data) VALUES (?,?, 'waiting', 'null')",
           (datetime.now(timezone.utc).isoformat(timespec="seconds"), self.w))
        db(self.repo, "INSERT INTO runner_events (time, task, event, data) VALUES (?,?, 'waiting', 'not json')",
           (datetime.now(timezone.utc).isoformat(timespec="seconds"), self.w))
        good = make(self.repo, "A current wait", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(good)).returncode, 0)
        waiting(self.repo, good, "the owner check is next")
        _, data = status(self.repo)  # no crash; the good event is still a reason
        item = next(i for i in self.cards(data) if i["id"] == f"#{good}")
        self.assertEqual(item["detail"], f"#{good} ждёт: the owner check is next")

    def test_a_pre_sync_schema_still_reports(self):
        for table in ("syncs", "suspended", "joined", "chain_keys"):
            db(self.repo, f"DROP TABLE {table}")
        _, data = status(self.repo)  # the first status after an upgrade, before any writable command
        self.assertEqual(self.card(data)["id"], f"#{self.l}")

    def test_a_dead_runner_is_the_hold(self):
        runner(self.repo, alive=False)
        lines, data = status(self.repo)
        self.assertEqual(self.card(data)["detail"], "ждёт: the runner is not running")
        self.assertIn("  -> held: the runner is not running", lines)


class ScopeAndHistoryTests(unittest.TestCase):
    """The parts that read the store directly: SQL volume and the read transaction."""

    @classmethod
    def setUpClass(cls):
        cls.template = template_of(cls, build)

    def test_an_empty_report_does_not_walk_the_history(self):
        repo = copy_of(self, self.template)
        runner(repo)
        db(repo, "UPDATE tasks SET status='done'")  # the fixture's chain is over: nothing is in work
        conn = sqlite3.connect(repo / "_echo/tasks/tasks.db", timeout=20)
        try:
            with conn:
                conn.executemany("INSERT INTO tasks (id, type, title, status, created, updated) "
                                 "VALUES (?, 'task', ?, 'done', '2001-01-01', '2001-01-01')",
                                 [(1000 + i, f"old {i}") for i in range(300)])  # 300 finished tasks more
        finally:
            conn.close()
        with tasks_source():
            from tasks_lib.status import report
            from tasks_lib.store import Store as TaskStore
            store = TaskStore(repo, scoped=False)
            try:
                count = 0

                def traced(sql: str) -> None:
                    nonlocal count
                    count += 1

                store.db.set_trace_callback(traced)
                report(store, live={"alive": True, "runs": {}, "waiting": {}, "limits": {}})
                store.db.set_trace_callback(None)
                self.assertLess(count, 60, f"{count} statements for an empty view")
                self.assertFalse(store.db.in_transaction)
            finally:
                store.db.close()

    def test_a_low_variable_limit_does_not_lose_runs(self):
        repo = copy_of(self, self.template)
        runner(repo)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn = sqlite3.connect(repo / "_echo/tasks/tasks.db", timeout=20)
        ids = set()
        try:
            with conn:
                for i in range(120):
                    tid = 2000 + i
                    ids.add(tid)
                    conn.execute("INSERT INTO tasks (id, type, title, status, created, updated) "
                                 "VALUES (?, 'work', ?, 'open', ?, ?)", (tid, f"unit {i}", now, now))
                    conn.execute("INSERT INTO runs (task, backend, model, started, state) "
                                 "VALUES (?, 'claude', 'sonnet', ?, 'running')", (tid, now))
            conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 50)
            sys.path.insert(0, str(repo / "_echo/scripts"))
            try:
                from runner_lib.live import snapshot
            finally:  # the module stays; the path entry does not
                sys.path.remove(str(repo / "_echo/scripts"))
            data = snapshot(conn, ids)
            self.assertEqual(len(data["runs"]), len(ids), "a slice over the limit lost runs")
        finally:
            conn.close()

    def test_an_active_view_batches_its_reads(self):
        repo = copy_of(self, self.template)
        runner(repo)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conn = sqlite3.connect(repo / "_echo/tasks/tasks.db", timeout=20)
        try:
            with conn:
                conn.executemany("INSERT INTO tasks (id, type, title, status, created, updated) "
                                 "VALUES (?, 'work', ?, 'open', ?, ?)",
                                 [(2000 + i, f"open {i}", now, now) for i in range(300)])
        finally:
            conn.close()
        with tasks_source():
            from tasks_lib.status import report
            from tasks_lib.store import Store as TaskStore
            store = TaskStore(repo, scoped=False)
            try:
                count = 0

                def traced(sql: str) -> None:
                    nonlocal count
                    count += 1

                store.db.set_trace_callback(traced)
                reports = report(store, live={"alive": True, "runs": {}, "waiting": {}, "limits": {}})
                store.db.set_trace_callback(None)
                units = sum(len(r["items"]) for r in reports)
                self.assertGreaterEqual(units, 300)  # 300 open tasks: one card each
                self.assertLess(count, 40, f"{count} statements for 300 open units")
            finally:
                store.db.close()

    def test_a_broken_read_fails_closed_and_an_absent_legacy_table_does_not(self):
        repo = copy_of(self, self.template)
        db(repo, "DROP TABLE syncs")  # a table this old database never had
        with tasks_source():
            from tasks_lib.store import Store as TaskStore
            read_only = TaskStore(repo, readonly=True)
            try:
                self.assertEqual(read_only.syncs(), {})  # the read-only view reads it as empty
            finally:
                read_only.db.close()
            writable = TaskStore(repo)  # its schema makes the table: an old database is upgraded on open
            try:
                self.assertEqual(writable.syncs(), {})
            finally:
                writable.db.close()
        db(repo, "DROP TABLE syncs")
        db(repo, "CREATE TABLE syncs (root INTEGER)")  # it exists, but not as this code reads it
        with tasks_source():
            from tasks_lib.store import Store as TaskStore
            read_only, writable = TaskStore(repo, readonly=True), TaskStore(repo)
            try:
                for store in (read_only, writable):
                    with self.assertRaises(sqlite3.OperationalError):
                        store.syncs()  # a broken read is a fault even in the read-only view
            finally:
                read_only.db.close()
                writable.db.close()

    def test_an_absent_chains_table_reads_tasks_as_standalone(self):
        repo = copy_of(self, self.template)
        db(repo, "DROP TABLE chains")
        _, data = status(repo)  # no chains table: every open task is its own unit
        self.assertIn(f"#{by_title(repo)[TITLES[0]]}", [i["id"] for i in data["in_work"]["items"]])

    def test_a_workflow_overrides_the_tasks_defaults(self):
        with tasks_source():
            from tasks_lib.store import Workflow
            tmp = Path(tempfile.mkdtemp())
            self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
            (tmp / "tasks.json").write_text(json.dumps({
                "statuses": ["draft", "open"], "status_steps": {"task": "work", "merge-dev": "merge"},
                "status_stages": {"release": "staging"}, "status_work_fields": ["work"]}), encoding="utf-8")
            (tmp / "a-workflow.json").write_text(json.dumps({
                "status_steps": {"merge-dev": "into dev"}, "status_stages": {"release": "dev"},
                "status_work_fields": ["about"]}), encoding="utf-8")
            wf = Workflow(sorted(tmp.glob("*.json")))
            self.assertEqual(wf.status_steps["merge-dev"], "into dev")  # the workflow's word, not tasks'
            self.assertEqual(wf.status_stages["release"], "dev")  # the workflow's stage, not tasks'
            self.assertEqual(wf.status_work_fields, ["about", "work"])  # the workflow's field is tried first

    def test_a_stale_tasks_lib_is_replaced_by_the_source(self):
        installed = str(self.template / "_echo/scripts")
        sys.path.insert(0, installed)
        try:
            import tasks_lib.store  # noqa: F401  a fixture's installed copy, as another test leaves it
        finally:
            sys.path.remove(installed)
        with tasks_source():
            from tasks_lib import status
            self.assertTrue(Path(status.__file__).is_relative_to(SOURCE))  # the source, not the stale package


class CombinedWorkflowTests(unittest.TestCase):
    """matt-flow and the runner installed: the workflow's card, this view's holds for the delegated unit."""

    @classmethod
    def setUpClass(cls):
        cls.template = template_of(cls, combined)

    def test_a_delegated_release_keeps_its_key_wait_as_the_stage_hold(self):
        repo = copy_of(self, self.template)
        ids = by_title(repo)
        rel, holder = ids["Release"], ids["Holder"]
        lines, data = status(repo)
        self.assertEqual([i["id"] for i in data["in_dev"]["staging_report"]["items"] if i["id"] == f"#{rel}"],
                         [f"#{rel}"])  # matt-flow's card, once
        self.assertNotIn(f"#{rel}", [i["id"] for i in data["in_work"]["items"]])
        self.assertIn(f"#{rel} waits: dev held by #{holder}", "\n".join(lines))  # tasks' hold, kept


def combined(case: unittest.TestCase) -> Path:
    """matt-flow and the runner, a release and a running holder of the `dev` key it needs."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    git(root, "init", "-q", "-b", "main")
    configure(root)
    install(SOURCE, root, ["matt-flow", "runner"])
    (root / "_echo/config.json").write_text(json.dumps(config()), encoding="utf-8")
    commit(root, "echo", {"README": "x\n"})
    git(root, "branch", "dev")
    echo(root, "run", "runner", "status", "--json")  # the runner's tables
    runner(root)
    rel = make(root, "Release", "release", None)
    holder = make(root, "Holder", "work", None)
    self_release = echo(root, "run", "tasks", "release", str(holder))
    assert self_release.returncode == 0, self_release.stderr
    field(root, holder, "exclusive", "dev")
    add_run(root, holder)  # it holds the key
    released = echo(root, "run", "tasks", "release", str(rel))
    assert released.returncode == 0, released.stderr
    return root


class NoRunnerTests(unittest.TestCase):
    def project(self) -> Path:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        git(root, "init", "-q", "-b", "main")
        configure(root)
        install(SOURCE, root, ["tasks"])  # the tasks bundle alone: no runner_lib
        (root / "_echo/scripts/tasks.d/status-fixture.json").write_text(
            json.dumps({"status_steps": {"release": "release"}, "status_stages": {"release": "staging"},
                        "status_cards": {"release": "matt-flow"}}), encoding="utf-8")  # a workflow's mapping
        (root / "_echo/config.json").write_text(json.dumps(config()), encoding="utf-8")
        commit(root, "echo", {"README": "x\n"})
        return root

    def test_without_the_runner_bundle_the_steps_run_by_hand(self):
        root = self.project()
        task = make(root, "Do it", "work", None)
        self.assertEqual(echo(root, "run", "tasks", "release", str(task)).returncode, 0)
        lines, data = status(root)
        self.assertEqual(data["in_work"]["items"][0]["detail"], "ждёт: no runner: its step runs by hand")
        self.assertIn("  -> held: no runner: its step runs by hand", lines)

    def test_a_too_old_runner_bundle_is_named_with_its_fix(self):
        root = self.project()
        record = json.loads((root / "_echo/bundles.json").read_text(encoding="utf-8"))
        record["runner"] = {"version": "18", "includes": [], "items": {}}  # installed, but no runner_lib/live.py
        (root / "_echo/bundles.json").write_text(json.dumps(record), encoding="utf-8")
        task = make(root, "Do it", "work", None)
        self.assertEqual(echo(root, "run", "tasks", "release", str(task)).returncode, 0)
        _, data = status(root)
        detail = data["in_work"]["items"][0]["detail"]
        self.assertIn("the runner bundle is too old to show its runs", detail)
        self.assertIn("bundle upgrade runner", detail)

    def test_a_release_is_a_staging_card_when_no_workflow_owns_it(self):
        root = self.project()
        rel = make(root, "Release", "release", None)
        self.assertEqual(echo(root, "run", "tasks", "release", str(rel)).returncode, 0)
        _, data = status(root)
        staging = data["in_dev"]["staging_report"]["items"]
        self.assertEqual([i["id"] for i in staging], [f"#{rel}"])
        self.assertEqual(data["in_work"]["items"], [])

    def test_a_workflow_without_its_reporter_does_not_swallow_the_release(self):
        root = self.project()
        record = json.loads((root / "_echo/bundles.json").read_text(encoding="utf-8"))
        record["matt-flow"] = {"version": "1", "includes": [], "items": {}}  # installed, no echo:status binding
        (root / "_echo/bundles.json").write_text(json.dumps(record), encoding="utf-8")
        rel = make(root, "Release", "release", None)
        self.assertEqual(echo(root, "run", "tasks", "release", str(rel)).returncode, 0)
        _, data = status(root)
        self.assertEqual([i["id"] for i in data["in_dev"]["staging_report"]["items"]], [f"#{rel}"])


class NoDbTests(unittest.TestCase):
    def test_a_project_that_never_ran_a_task_reports_nothing_and_creates_no_db(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        git(root, "init", "-q", "-b", "main")
        configure(root)
        install(SOURCE, root, ["runner"])
        (root / "_echo/config.json").write_text(json.dumps(config()), encoding="utf-8")
        commit(root, "echo", {"README": "x\n"})
        git(root, "branch", "dev")
        r = echo(root, "run", "tasks", "status")
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr), (0, "[]", ""))
        lines, data = status(root)
        self.assertEqual((data["in_work"]["items"], data["in_work"]["summary"]), ([], "none"))
        self.assertFalse((root / "_echo/tasks/tasks.db").exists())  # the reporter opened nothing


class MigrationNoteTests(unittest.TestCase):
    def test_the_status_chains_migration_note(self):
        note = SOURCE / "migrations/unreleased/task-102.md"
        self.assertEqual(versions.check_migration(note), ("minor", []))
        text = note.read_text(encoding="utf-8")
        self.assertIn("echo:status", text)
        self.assertIn("tasks", text)
        self.assertIn("runner", text)
        self.assertIn("read only", text)
        self.assertIn("staging", text)
        self.assertTrue(re.search(r"^Nothing to do", text, re.M), text)


if __name__ == "__main__":
    unittest.main()
