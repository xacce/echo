"""The tasks bundle's `echo:status` reporter: one card per unit in work (a chain in flight, or a task outside any
chain): its name, done/total, the step now, what runs, what waits and why, its PR link; a merge into dev under stage
`dev`; a finished chain absent. One installed fixture project per class, copied per test."""
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from echo_lib import versions
from echo_lib.install import install
from tests.helpers import copy_of, git, template_of

SOURCE = Path(__file__).resolve().parent.parent
TITLES = ("Write the thing", "Test the thing", "Check the thing", "Finish: alpha", "Merge into dev: alpha")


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


def echo(root: Path, *args: str) -> subprocess.CompletedProcess:
    outer = {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}
    return subprocess.run([sys.executable, str(root / "_echo/echo.py"), "--root", str(root), *args],
                          capture_output=True, text=True, encoding="utf-8", env=outer)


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


def tid(root: Path, title: str) -> int:
    return next(t["id"] for t in tasks(root) if t["title"] == title)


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


def runner(root: Path, alive: bool = True) -> None:
    """The runner's row: alive now, or gone (its heartbeat whatever it was)."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db(root, "INSERT OR REPLACE INTO runner (id, pid, host, started, heartbeat, threads, stop) VALUES (1,?,?,?,?,?,0)",
       (4321 if alive else None, "t", now, now, 8))


def add_run(root: Path, task: int, minutes: int = 12, backend: str = "claude", model: str = "sonnet") -> None:
    started = (datetime.now(timezone.utc) - timedelta(seconds=minutes * 60 + 30)).isoformat(timespec="seconds")
    db(root, "INSERT INTO runs (task, backend, model, started, state) VALUES (?,?,?,?,'running')",
       (task, backend, model, started))


def waiting(root: Path, task: int, why: str) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db(root, "INSERT INTO runner_events (time, task, event, data) VALUES (?,?, 'waiting', ?)",
       (now, task, json.dumps({"why": why})))


def status(root: Path, *args: str) -> tuple[list[str], dict]:
    """The text (core renders it from the JSON) and the JSON."""
    text, data = echo(root, "status", *args), echo(root, "status", "--json")
    assert (text.returncode, data.returncode) == (0, 0), text.stderr + data.stderr
    return text.stdout.splitlines(), json.loads(data.stdout)


def config() -> dict:
    return {"branches": {"dev": "dev", "staging": "main"},
            "tiers": {t: {"agent": "fake", "model": t} for t in ("junior", "middle", "senior")}}


def build(case: unittest.TestCase) -> Path:
    """A project with echo, the runner (the tasks bundle comes with it) and one released chain: work -> tests ->
    owner check -> hand-in -> merge, each open, plus the runner's tables."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    case.addCleanup(tmp.cleanup)
    root = Path(tmp.name)
    git(root, "init", "-q", "-b", "main")
    configure(root)
    install(SOURCE, root, ["runner"])
    (root / "_echo/config.json").write_text(json.dumps(config()), encoding="utf-8")
    commit(root, "echo", {"README": "x\n"})
    git(root, "branch", "dev")
    before = {t["title"] for t in tasks(root)}
    w = make(root, TITLES[0], "work", "alpha")
    t = make(root, TITLES[1], "tests", "alpha", "--dep", str(w))
    c = make(root, TITLES[2], "owner-check", "alpha", "--dep", str(t))
    e = make(root, TITLES[3], "chain-end", "alpha", "--dep", str(c))
    m = make(root, TITLES[4], "merge-dev", "alpha", "--dep", str(e))
    assert not before
    released = echo(root, "run", "tasks", "release", str(m))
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
        self.w, self.t, self.c, self.e, self.m = (tid(self.repo, x) for x in TITLES)

    def step(self, data: dict) -> dict:
        return (data["in_work"]["items"] or data["in_dev"]["items"])[0]

    def test_every_step_is_named_with_its_counts(self):
        for done, (task, word) in enumerate(zip((self.w, self.t, self.c, self.e, self.m),
                                                ("work", "tests", "owner check", "hand-in", "merge"))):
            lines, data = status(self.repo)
            item = self.step(data)
            self.assertEqual((item["state"], item["progress"]["done"], item["progress"]["total"]),
                             (word, done, 5))
            self.assertIn(f"    {word}: ", "\n".join(lines))
            move(self.repo, task, "work")
            move(self.repo, task, "done")

    def test_a_card_is_the_chain_not_its_tasks(self):
        lines, data = status(self.repo)
        self.assertEqual(len(data["in_work"]["items"]), 1)
        item = data["in_work"]["items"][0]
        self.assertEqual((item["id"], item["title"], item["branch"], item["state"], item["progress"]),
                         (f"#{self.m}", "alpha", "chain/alpha", "work", {"done": 0, "total": 5}))
        self.assertTrue(item["detail"].startswith("ждёт: the runner has not taken it yet"), item["detail"])
        self.assertIn(f"  #{self.m} alpha [----------] 0/5", lines)
        self.assertIn("    work: ждёт: the runner has not taken it yet", lines)
        self.assertIn("  -> nothing holds them", lines)  # nothing keeps the runner from taking it
        for t in (self.w, self.t, self.c, self.e):
            self.assertNotIn(f"#{t} ", "\n".join(lines))  # no list of the chain's tasks

    def test_a_running_step_shows_agent_model_and_minutes(self):
        add_run(self.repo, self.w, minutes=12, backend="claude", model="sonnet")
        lines, data = status(self.repo)
        item = self.step(data)
        self.assertEqual(item["state"], "work")
        self.assertRegex(item["detail"], rf"^#{self.w} идёт · claude sonnet, 12m$")
        self.assertIn(f"    work: #{self.w} идёт · claude sonnet, 12m", lines)

    def test_a_finish_shows_what_is_busy_not_a_done_run(self):
        add_run(self.repo, self.t)
        db(self.repo, "UPDATE runs SET ended=?, state='ended', finish='running', finish_started=?",
           (datetime.now(timezone.utc).isoformat(timespec="seconds"),) * 2)
        _, data = status(self.repo)
        self.assertEqual(self.step(data)["state"], "tests")
        self.assertIn(f"#{self.t} идёт · claude sonnet", self.step(data)["detail"])

    def test_a_prepare_wait_shows_its_own_text(self):
        waiting(self.repo, self.w, "no free slot: all 9 are taken")
        _, data = status(self.repo)
        self.assertEqual(self.step(data)["detail"], "ждёт: no free slot: all 9 are taken")

    def test_a_usage_limit_is_the_reason_and_the_hold(self):
        until = "2999-01-01T00:00:00+00:00"
        waiting(self.repo, self.w, f"claude: usage limit until {until}")
        db(self.repo, "INSERT OR REPLACE INTO limits (backend, until, note) VALUES ('claude', ?, '')", (until,))
        lines, data = status(self.repo)
        self.assertEqual(self.step(data)["detail"], f"ждёт: claude: usage limit until {until}")
        self.assertIn(f"  -> held: claude usage limit until {until}", lines)

    def test_a_blocked_step_and_the_chain_that_holds_it(self):
        move(self.repo, self.t, "blocked", "tests red on dev")
        lines, data = status(self.repo)
        item = self.step(data)
        self.assertEqual((item["state"], item["detail"]), ("tests", f"#{self.t} blocked: tests red on dev"))
        self.assertIn(f"    tests: #{self.t} blocked: tests red on dev", lines)
        self.assertIn(f"  -> held: #{self.t} blocked", lines)

    def test_a_suspended_chain_says_so(self):
        r = echo(self.repo, "run", "tasks", "chain", str(self.m), "suspend")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines, data = status(self.repo)
        self.assertEqual(self.step(data)["detail"], "ждёт: chain suspended")
        self.assertIn("  -> held: chain alpha suspended", lines)
        echo(self.repo, "run", "tasks", "chain", str(self.m), "resume")
        self.assertNotIn("suspended", "\n".join(status(self.repo)[0]))

    def test_dependencies_not_done_are_named(self):
        move(self.repo, self.w, "work")
        move(self.repo, self.w, "done")
        move(self.repo, self.t, "dropped")  # the owner check's only dependency is gone, so nothing is ready
        _, data = status(self.repo)
        item = self.step(data)
        self.assertEqual((item["state"], item["detail"]), ("owner check", f"ждёт: deps not done: #{self.t}"))

    def test_a_finished_chain_is_not_reported(self):
        for task in (self.w, self.t, self.c, self.e, self.m):
            move(self.repo, task, "work")
            move(self.repo, task, "done")
        lines, data = status(self.repo)
        self.assertEqual((data["in_work"]["items"], data["in_work"]["summary"]), ([], "none"))
        self.assertIn("in work: none -> nothing in work", lines)
        self.assertNotIn(f"#{self.m} ", "\n".join(lines))

    def test_a_merge_into_dev_is_reported_under_dev(self):
        for task in (self.w, self.t, self.c, self.e):
            move(self.repo, task, "work")
            move(self.repo, task, "done")
        lines, data = status(self.repo)
        self.assertEqual(data["in_work"]["items"], [])
        self.assertEqual(len(data["in_dev"]["items"]), 1)
        item = data["in_dev"]["items"][0]
        self.assertEqual((item["id"], item["title"], item["state"], item["progress"]),
                         (f"#{self.m}", "alpha", "merge", {"done": 4, "total": 5}))
        self.assertIn(f"  #{self.m} alpha [########--] 4/5", lines)
        self.assertIn("    merge: ждёт: the runner has not taken it yet", lines)
        add_run(self.repo, self.m)
        _, data = status(self.repo)
        self.assertEqual(data["in_work"]["items"], [])
        self.assertIn(f"#{self.m} идёт · claude sonnet, 12m", data["in_dev"]["items"][0]["detail"])

    def test_a_task_outside_any_chain_is_the_same_card(self):
        lone = make(self.repo, "Lone fix", "work", None)
        self.assertEqual(echo(self.repo, "run", "tasks", "release", str(lone)).returncode, 0)
        move(self.repo, lone, "blocked", "needs a decision")
        _, data = status(self.repo)
        item = next(i for i in data["in_work"]["items"] if i["id"] == f"#{lone}")
        self.assertEqual((item["title"], item["progress"], item["state"], item["detail"]),
                         ("Lone fix", {"done": 0, "total": 1}, "work", f"#{lone} blocked: needs a decision"))

    def test_the_pr_link_is_the_units_and_shows_with_v(self):
        url = "https://example.test/pr/7"
        r = echo(self.repo, "run", "tasks", "field", str(self.e), "pr", url)
        self.assertEqual(r.returncode, 0, r.stderr)
        plain, data = status(self.repo)
        self.assertEqual(data["in_work"]["items"][0]["link"], url)
        self.assertNotIn(url, "\n".join(plain))
        self.assertIn(url, "\n".join(status(self.repo, "-v")[0]))

    def test_a_dead_runner_is_the_hold(self):
        runner(self.repo, alive=False)
        lines, data = status(self.repo)
        self.assertEqual(self.step(data)["detail"], "ждёт: the runner is not running")
        self.assertIn("  -> held: the runner is not running", lines)


class NoRunnerTests(unittest.TestCase):
    def test_without_the_runner_bundle_the_steps_run_by_hand(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        git(root, "init", "-q", "-b", "main")
        configure(root)
        install(SOURCE, root, ["tasks"])  # the tasks bundle alone: no runner_lib
        (root / "_echo/config.json").write_text(json.dumps(config()), encoding="utf-8")
        commit(root, "echo", {"README": "x\n"})
        task = make(root, "Do it", "work", None)
        self.assertEqual(echo(root, "run", "tasks", "release", str(task)).returncode, 0)
        lines, data = status(root)
        self.assertEqual(data["in_work"]["items"][0]["detail"], "ждёт: no runner: its step runs by hand")
        self.assertIn("  -> held: no runner: steps run by hand", lines)


class MigrationNoteTests(unittest.TestCase):
    def test_the_status_chains_migration_note(self):
        note = SOURCE / "migrations/unreleased/task-102.md"
        self.assertEqual(versions.check_migration(note), ("minor", []))
        text = note.read_text(encoding="utf-8")
        self.assertIn("echo:status", text)
        self.assertIn("tasks", text)
        self.assertIn("runner", text)
        self.assertTrue(re.search(r"^Nothing to do", text, re.M), text)


if __name__ == "__main__":
    unittest.main()
