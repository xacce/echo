"""problems as the v1 runner's tests had them: records, the echo mark, `send` (the owner's word, one issue per
failure, no paths or secrets). Their v1 fixture installed the runner; the problems unit's own tests cover add, list,
close and send's preview: the rest is ported with the problems unit's send."""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from echo_lib.install import install
from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent


class ProblemsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):  # the install is the same for every test: made once, copied into each test's folder
        cls.template = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.template.cleanup)
        repo = Path(cls.template.name).resolve() / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        install(SOURCE, repo, ["problems"])
        cls.installed = repo

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        shutil.copytree(self.installed, self.repo)

    def env(self) -> dict:
        return {k: v for k, v in os.environ.items() if not k.startswith("ECHO_")}

    def echo(self, *args, check=True) -> subprocess.CompletedProcess:
        r = subprocess.run([sys.executable, "_echo/echo.py", "run", *args], cwd=self.repo, capture_output=True,
                           text=True, encoding="utf-8", env=self.env(), timeout=120)
        if check and r.returncode != 0:
            self.fail(f"{args}: {r.stdout}{r.stderr}")
        return r

    def test_problems_add_list_close(self):
        self.echo("problems", "add", "first", "--source", "me")
        self.echo("problems", "add", "second", "--task", "3")
        got = json.loads(self.echo("problems", "list", "--json").stdout)
        self.assertEqual([(x["text"], x["source"], x["task"]) for x in got], [("second", "cli", 3), ("first", "me", None)])
        self.echo("problems", "close", str(got[1]["id"]))
        self.assertEqual([x["text"] for x in json.loads(self.echo("problems", "list", "--json").stdout)], ["second"])
        self.assertEqual(len(json.loads(self.echo("problems", "list", "--all", "--json").stdout)), 2)
        self.echo("problems", "close", "--all")
        self.assertEqual(json.loads(self.echo("problems", "list", "--json").stdout), [])
        self.assertEqual((self.repo / "_echo/problems/.gitignore").read_text(encoding="utf-8"), "*\n")

    def test_echo_problems_are_marked_and_sent_only_on_the_owners_word(self):
        self.echo("problems", "add", "ours", "--source", "me")
        self.echo("problems", "add", "runner lost a task", "--source", "runner", "--echo")
        got = json.loads(self.echo("problems", "list", "--echo", "--json").stdout)
        self.assertEqual([(x["text"], x["echo"], x["sent"]) for x in got], [("runner lost a task", 1, None)])
        self.assertEqual([x["echo"] for x in json.loads(self.echo("problems", "list", "--json").stdout)], [1, 0])
        self.assertIn(" echo ", self.echo("problems", "list", "--echo").stdout)
        shown = self.echo("problems", "send").stdout  # no --yes: only shows, gh is not run
        self.assertIn("runner lost a task", shown)
        self.assertNotIn("ours", shown)
        self.assertIn("Nothing sent", shown)
        self.assertIsNone(json.loads(self.echo("problems", "list", "--echo", "--json").stdout)[0]["sent"])

    def _problems_module(self):
        sys.path.insert(0, str(self.repo / "_echo/scripts"))
        self.addCleanup(sys.path.remove, str(self.repo / "_echo/scripts"))
        sys.modules.pop("problems", None)
        self.addCleanup(sys.modules.pop, "problems", None)
        import problems
        return problems

    def _fake_gh(self, problems, issues=(), no_label=False, outcome=None, on_list=None):
        """Only `gh` is faked (the db is found with a real git call). issues: titles of open issues in the
        repository (an issue created later joins them); no_label: it has no such label; outcome: a result for every
        call, or an exception to raise; on_list: called when gh is asked for the open issues."""
        real, calls, titles = subprocess.run, [], list(issues)

        def done(out="", code=0, err=""):
            return subprocess.CompletedProcess([], code, stdout=out, stderr=err)

        def run(cmd, *a, **k):
            if cmd[0] != "gh":
                return real(cmd, *a, **k)
            calls.append(cmd)
            if isinstance(outcome, Exception):
                raise outcome
            if outcome is not None:
                return outcome
            if cmd[1:3] == ["issue", "list"]:
                if on_list:
                    on_list()
                return done(json.dumps([{"title": t, "url": f"https://github.com/o/echo/issues/{i + 50}"}
                                        for i, t in enumerate(titles)]))
            if cmd[1:3] == ["issue", "create"]:
                if no_label and "--label" in cmd:
                    return done(code=1, err="could not add label: 'from-consumer' not found")
                titles.append(cmd[cmd.index("--title") + 1])
                return done(f"https://github.com/o/echo/issues/{len(calls)}")
            return done()
        self.enterContext(mock.patch.object(problems.subprocess, "run", side_effect=run))
        return calls

    def test_send_preview_calls_nothing_and_names_the_ids_to_send(self):
        problems = self._problems_module()
        problems.add("not ours", source="x", root=self.repo)
        a = problems.add("step failed", source="matt-flow", root=self.repo, echo=True)
        b = problems.add("skill skipped", source="skill", root=self.repo, echo=True)
        calls = self._fake_gh(problems)
        n, text = problems.send("o/echo", root=self.repo)
        self.assertEqual((n, calls), (0, []))
        self.assertIn("step failed", text)
        self.assertIn("skill skipped", text)
        self.assertNotIn("not ours", text)
        self.assertIn(f"send --yes {a},{b}", text)
        self.assertEqual(problems.send(yes=[], root=self.repo)[0], -1)  # a bare --yes names nothing
        self.assertEqual(calls, [])
        bare = self.echo("problems", "send", "--yes", check=False)  # the CLI wants the ids too
        self.assertNotEqual(bare.returncode, 0)
        self.assertEqual(len(problems.unsent(self.repo)), 2)

    def test_send_opens_one_report_per_problem_and_never_sends_one_twice(self):
        problems = self._problems_module()
        (self.repo / "_echo/VERSION").write_text("9.8.7", encoding="utf-8")
        problems.add("not ours", source="x", root=self.repo)
        a = problems.add("step failed", source="matt-flow", task=42, root=self.repo, echo=True)
        b = problems.add("skill skipped", source="skill", root=self.repo, echo=True)
        calls = self._fake_gh(problems)
        n, text = problems.send("o/echo", yes=[a, b], root=self.repo)
        self.assertEqual(n, 2)
        creates = [c for c in calls if c[1:3] == ["issue", "create"]]
        self.assertEqual([c[3:5] for c in creates], [["--repo", "o/echo"]] * 2)
        self.assertEqual([c[c.index("--label") + 1] for c in creates], ["from-consumer"] * 2)
        first, second = creates[0][creates[0].index("--body") + 1], creates[1][creates[1].index("--body") + 1]
        self.assertIn("step failed", first)
        self.assertNotIn("skill skipped", first)
        self.assertIn("skill skipped", second)
        for body in (first, second):
            self.assertIn("project: " + self.repo.name, body)
            self.assertIn("echo: 9.8.7", body)
            self.assertIn("bundles: ", body)
            self.assertIn("runner ", body)  # the installed bundles with their versions
            self.assertIn("python: " + sys.version.split()[0], body)
            self.assertNotIn("not ours", body)
        self.assertIn("task: #42", first)
        self.assertNotIn("task:", second)
        self.assertIn(f"problem: {self.repo.name}#{a}", first)  # a retry after a crash finds the issue by it
        before = len(calls)
        self.assertEqual(problems.send("o/echo", root=self.repo), (0, "no echo problems to send"))
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], -1)  # sent already
        self.assertEqual(len(calls), before)
        self.assertTrue(all(r["sent"] for r in problems.items(True, self.repo, echo=True)))

    def test_send_goes_out_only_for_the_ids_the_owner_read(self):
        problems = self._problems_module()
        a = problems.add("first", source="x", root=self.repo, echo=True)
        calls = self._fake_gh(problems)
        problems.send("o/echo", root=self.repo)  # the owner reads this preview
        late = problems.add("recorded after the preview", source="x", root=self.repo, echo=True)
        n, text = problems.send("o/echo", yes=[a], root=self.repo)
        self.assertEqual(n, 1)
        self.assertEqual([r["id"] for r in problems.unsent(self.repo)], [late])
        self.assertNotIn("after the preview", " ".join(" ".join(c) for c in calls))
        before = len(calls)
        n, text = problems.send("o/echo", yes=[late, 999], root=self.repo)  # one id never previewed: nothing goes
        self.assertEqual(n, -1)
        self.assertIn("#999", text)
        self.assertEqual(len(calls), before)
        self.assertEqual([r["id"] for r in problems.unsent(self.repo)], [late])

    def test_the_same_failure_of_two_tasks_is_one_issue_with_a_comment_on_it(self):
        problems = self._problems_module()
        a = problems.add("task #120 (work) resumed 47 min after its session went quiet, past its cache TTL 5m",
                         source="runner", task=120, root=self.repo, echo=True, kind="ttl-missed")
        b = problems.add("task #131 (work) resumed 12 min after its session went quiet, past its cache TTL 5m",
                         source="runner", task=131, root=self.repo, echo=True, kind="ttl-missed")
        rows = {r["id"]: r for r in problems.items(True, self.repo)}
        self.assertEqual(problems.issue(rows[a], self.repo)[0], problems.issue(rows[b], self.repo)[0])
        self.assertEqual(problems.issue(rows[a], self.repo)[0], "echo failure [runner]: ttl-missed")
        self.assertIn("task #131", problems.issue(rows[b], self.repo)[1])  # what varies is in the body
        calls = self._fake_gh(problems)
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], 1)  # one consumer's report
        self.assertEqual(problems.send("o/echo", yes=[b], root=self.repo)[0], 1)  # another's: a comment on it
        self.assertEqual([c[1:3] for c in calls], [["issue", "list"], ["issue", "create"],
                                                   ["issue", "list"], ["issue", "comment"]])
        self.assertIn("task #131", calls[-1][calls[-1].index("--body") + 1])
        # without a kind the title is the text's first line, as before
        c = problems.add("by an agent: the pipeline lost a step", source="agent", root=self.repo, echo=True)
        self.assertEqual(problems.issue(problems.items(True, self.repo)[0], self.repo)[0],
                         "echo failure [agent]: by an agent: the pipeline lost a step")

    def test_two_sends_at_once_open_one_issue(self):
        problems = self._problems_module()
        a = problems.add("raced", source="x", root=self.repo, echo=True)
        second = []
        calls = self._fake_gh(problems, on_list=lambda: second.append(problems.send("o/echo", yes=[a],
                                                                                    root=self.repo)))
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], 1)  # asks gh; meanwhile the other runs
        self.assertEqual([s[0] for s in second], [-1])  # it finds the problem taken: refused, no gh call of its own
        self.assertEqual(len([c for c in calls if c[1:3] == ["issue", "create"]]), 1)

    def test_yes_is_the_owners_a_terminal_or_the_agent_told_to_send(self):
        run = lambda env: subprocess.run([sys.executable, "_echo/echo.py", "run", "problems", "send", "--yes", "999"],
                                         cwd=self.repo, capture_output=True, text=True, encoding="utf-8",
                                         stdin=subprocess.DEVNULL, env=env, timeout=120)
        refused = run(self.env())
        self.assertEqual(refused.returncode, 1)
        self.assertIn("the owner's", refused.stdout)
        self.assertNotIn("not among", refused.stdout)  # it stopped before looking at the ids
        told = run({**self.env(), "ECHO_OWNER": "1"})  # told by the owner: on to the ids, 999 is none
        self.assertEqual(told.returncode, 1)
        self.assertIn("not among the unsent", told.stdout)

    def test_a_problem_closed_before_sending_is_not_sent(self):
        problems = self._problems_module()
        a = problems.add("closed first", source="x", root=self.repo, echo=True)
        problems.close([a], self.repo)
        self.assertEqual(problems.send("o/echo", root=self.repo), (0, "no echo problems to send"))
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], -1)

    def test_a_known_issue_gets_a_comment_and_a_missing_label_is_left_out(self):
        problems = self._problems_module()
        a = problems.add("same failure", source="runner", root=self.repo, echo=True)
        title = problems.issue(problems.items(True, self.repo)[0], self.repo)[0]
        calls = self._fake_gh(problems, issues=["other", title])
        self.assertEqual(problems.send("o/echo", yes=[a], root=self.repo)[0], 1)
        self.assertEqual([c[1:3] for c in calls], [["issue", "list"], ["issue", "comment"]])
        self.assertIn("issues/51", calls[1][3])
        b = problems.add("a new failure", source="runner", root=self.repo, echo=True)
        calls = self._fake_gh(problems, no_label=True)
        self.assertEqual(problems.send("o/echo", yes=[b], root=self.repo)[0], 1)
        creates = [c for c in calls if c[1:3] == ["issue", "create"]]
        self.assertEqual(["--label" in c for c in creates], [True, False])

    def test_a_report_carries_no_paths_of_the_owner_and_no_secrets(self):
        problems = self._problems_module()
        token = "ghp_" + "a1B2c3D4e5" * 4
        text = (f"failed in {self.repo / 'x.py'} for {Path.home() / 'secret-dir' / 'a.txt'} "
                f"with {token} and password=hunter2 and Authorization: Bearer abcdefghijklmnop1234")
        gitbash = ""
        if Path.home().drive:  # Git Bash writes C:/Users/x as /c/Users/x
            gitbash = "/" + Path.home().drive[0].lower() + Path.home().as_posix()[2:]
            text += f" and {gitbash}/notes.txt"
        text += " token_limit: 5000"  # an ordinary word that looks like a secret's name is redacted too: accepted
        a = problems.add(text, source=f"run in {Path.home()}", root=self.repo, echo=True)
        title, body = problems.issue(problems.items(True, self.repo)[0], self.repo)
        for leaked in (str(self.repo), Path.home().as_posix(), str(Path.home()), gitbash, token, "hunter2",
                       "abcdefghijklmnop1234", "5000"):
            if leaked:
                self.assertNotIn(leaked, body + title)
        self.assertIn("<project>", body)
        self.assertIn("~", body)

    def test_the_repository_is_the_projects_to_choose(self):
        problems = self._problems_module()
        problems.add("x", source="runner", root=self.repo, echo=True)
        self.assertIn("on xacce/echo", problems.send(root=self.repo)[1])
        (self.repo / "_echo/config.json").write_text(json.dumps({"problems": {"echo_repo": "me/echo-fork"}}),
                                                     encoding="utf-8")
        self.assertIn("on me/echo-fork", problems.send(root=self.repo)[1])
        self.assertIn("on other/echo", problems.send("other/echo", root=self.repo)[1])

    def test_a_failed_send_keeps_the_records_to_send_again(self):
        problems = self._problems_module()
        a = problems.add("again", source="x", root=self.repo, echo=True)
        self._fake_gh(problems, outcome=subprocess.CompletedProcess([], 1, stdout="", stderr="no auth"))
        n, text = problems.send("o/echo", yes=[a], root=self.repo)
        self.assertEqual(n, -1)
        self.assertIn("no auth", text)
        self.assertEqual([r["text"] for r in problems.unsent(self.repo)], ["again"])

    def test_send_without_gh_says_so_and_keeps_the_records(self):
        problems = self._problems_module()
        a = problems.add("again", source="x", root=self.repo, echo=True)
        calls = self._fake_gh(problems, outcome=FileNotFoundError("gh"))
        n, text = problems.send("o/echo", yes=[a], root=self.repo)
        self.assertEqual((n, len(calls)), (-1, 1))
        self.assertIn("not installed", text)
        self.assertEqual([r["text"] for r in problems.unsent(self.repo)], ["again"])

    def test_a_problems_db_from_before_the_echo_mark_gets_its_columns(self):
        d = self.repo / "_echo/problems"
        d.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(d / "problems.db") as c:
            c.execute("CREATE TABLE problems (id INTEGER PRIMARY KEY, time TEXT NOT NULL, source TEXT NOT NULL, "
                      "task INTEGER, text TEXT NOT NULL, closed TEXT)")
            c.execute("INSERT INTO problems (time, source, text) VALUES ('t', 's', 'old')")
        got = json.loads(self.echo("problems", "list", "--json").stdout)
        self.assertEqual([(x["text"], x["echo"], x["sent"]) for x in got], [("old", 0, None)])

