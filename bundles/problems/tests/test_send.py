"""problems send: one report per problem on echo's repository through gh, only the ids the owner read, the same
failure of every consumer in one issue, nothing of the owner's (paths, secrets) in it, a failed send kept."""
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

from echo.testkit import TestCase, environ, module

problems = module("problems.problems")

FAKE_GH = r"""import json, os, sys
args = sys.argv[1:]
state = os.environ["FAKE_GH_STATE"]
doc = json.load(open(state, encoding="utf-8"))
doc["calls"].append(args)
out, code, err = "", 0, ""
if os.environ.get("FAKE_GH_FAIL"):
    code, err = 1, os.environ["FAKE_GH_FAIL"]
elif args[:2] == ["issue", "list"]:
    out = json.dumps([{"title": t, "url": f"https://github.com/o/echo/issues/{i + 50}"}
                      for i, t in enumerate(doc["titles"])])
elif args[:2] == ["issue", "create"]:
    if os.environ.get("FAKE_GH_NO_LABEL") and "--label" in args:
        code, err = 1, "could not add label: 'from-consumer' not found"
    else:
        doc["titles"].append(args[args.index("--title") + 1])
        out = f"https://github.com/o/echo/issues/{len(doc['calls'])}"
json.dump(doc, open(state, "w", encoding="utf-8"))
sys.stdout.write(out)
sys.stderr.write(err)
sys.exit(code)
"""


class SendTest(TestCase):
    def setUp(self):
        self.p = self.project(units=["problems"])
        self.api = self.p.api("problems")
        script = self.p.tmp / "gh.py"
        script.write_text(FAKE_GH, encoding="utf-8")
        self.state = self.p.tmp / "gh.json"
        self.enterContext(environ({"ECHO_GH": str(script), "FAKE_GH_STATE": str(self.state),
                                   "FAKE_GH_NO_LABEL": None, "FAKE_GH_FAIL": None}))
        self.gh(issues=[])

    def gh(self, issues=None, **env):
        """Resets the fake gh: the open issues' titles; env: FAKE_GH_NO_LABEL / FAKE_GH_FAIL for what follows."""
        if issues is not None:
            self.state.write_text(json.dumps({"titles": list(issues), "calls": []}), encoding="utf-8")
        for k in ("FAKE_GH_NO_LABEL", "FAKE_GH_FAIL"):
            os.environ.pop(k, None)
        os.environ.update(env)

    def calls(self) -> list[list[str]]:
        return json.loads(self.state.read_text(encoding="utf-8"))["calls"]

    def add(self, text, source="runner", **kw) -> int:
        return problems.add(self.api, text, source, echo=kw.pop("echo", True), **kw)

    def test_the_preview_calls_nothing_and_names_the_ids_to_send(self):
        self.add("not ours", source="x", echo=False)
        a, b = self.add("step failed", source="matt-flow"), self.add("skill skipped", source="skill")
        n, text = problems.send(self.api, "o/echo")
        self.assertEqual(n, 0)
        self.assertIn("step failed", text)
        self.assertIn("skill skipped", text)
        self.assertNotIn("not ours", text)
        self.assertIn(f"send --yes {a},{b}", text)
        self.assertEqual(problems.send(self.api, "o/echo", [])[0], -1)  # a bare --yes names nothing
        self.assertEqual(self.calls(), [])
        bare = self.p.run("problems", "send", "--yes", env={"ECHO_OWNER": "1"})
        self.assertNotEqual(bare.returncode, 0)
        self.assertEqual(len(problems.unsent(self.api)), 2)

    def test_one_report_per_problem_never_sent_twice(self):
        self.add("not ours", source="x", echo=False)
        a = self.add("step failed", source="matt-flow", task=42)
        b = self.add("skill skipped", source="skill")
        self.assertEqual(problems.send(self.api, "o/echo", [a, b])[0], 2)
        creates = [c for c in self.calls() if c[:2] == ["issue", "create"]]
        self.assertEqual([c[2:4] for c in creates], [["--repo", "o/echo"]] * 2)
        self.assertEqual([c[c.index("--label") + 1] for c in creates], ["from-consumer"] * 2)
        first, second = (c[c.index("--body") + 1] for c in creates)
        self.assertIn("step failed", first)
        self.assertNotIn("skill skipped", first)
        self.assertIn("skill skipped", second)
        name = problems.main_checkout(self.api).name
        for body in (first, second):
            self.assertIn("project: " + name, body)
            self.assertIn("echo: release:0.0.0", body)
            self.assertIn("problems ", body)  # the units with their hashes
            self.assertIn("python: " + sys.version.split()[0], body)
        self.assertIn("task: #42", first)
        self.assertNotIn("task:", second)
        self.assertIn(f"problem: {name}#{a}", first)
        before = len(self.calls())
        self.assertEqual(problems.send(self.api, "o/echo"), (0, "no echo problems to send"))
        self.assertEqual(problems.send(self.api, "o/echo", [a])[0], -1)  # sent already
        self.assertEqual(len(self.calls()), before)

    def test_only_the_ids_the_owner_read_go_out(self):
        a = self.add("first")
        problems.send(self.api, "o/echo")  # the owner reads this preview
        late = self.add("recorded after the preview")
        self.assertEqual(problems.send(self.api, "o/echo", [a])[0], 1)
        self.assertEqual([r["id"] for r in problems.unsent(self.api)], [late])
        self.assertNotIn("after the preview", json.dumps(self.calls()))
        before = len(self.calls())
        n, text = problems.send(self.api, "o/echo", [late, 999])  # one id never previewed: nothing goes
        self.assertEqual(n, -1)
        self.assertIn("#999", text)
        self.assertEqual(len(self.calls()), before)

    def test_the_same_failure_of_two_tasks_is_one_issue_with_a_comment(self):
        a = self.add("task #120 resumed 47 min after its session went quiet", task=120, kind="ttl-missed")
        b = self.add("task #131 resumed 12 min after its session went quiet", task=131, kind="ttl-missed")
        rows = {r["id"]: r for r in problems.items(self.api)}
        self.assertEqual(problems.issue(self.api, rows[a])[0], "echo failure [runner]: ttl-missed")
        self.assertEqual(problems.issue(self.api, rows[b])[0], problems.issue(self.api, rows[a])[0])
        self.assertEqual(problems.send(self.api, "o/echo", [a])[0], 1)
        self.assertEqual(problems.send(self.api, "o/echo", [b])[0], 1)
        self.assertEqual([c[:2] for c in self.calls()], [["issue", "list"], ["issue", "create"],
                                                         ["issue", "list"], ["issue", "comment"]])
        self.assertIn("task #131", self.calls()[-1][self.calls()[-1].index("--body") + 1])
        c = self.add("by an agent: the pipeline lost a step", source="agent")
        row = next(r for r in problems.items(self.api) if r["id"] == c)
        self.assertEqual(problems.issue(self.api, row)[0], "echo failure [agent]: by an agent: the pipeline lost a step")

    def test_two_sends_at_once_open_one_issue(self):
        a = self.add("raced")
        real, second = problems.gh, []

        def gh(api, args):
            if args[:2] == ["issue", "list"] and not second:  # meanwhile another send runs
                second.append(problems.send(self.api, "o/echo", [a]))
            return real(api, args)
        with mock.patch.object(problems, "gh", side_effect=gh):
            self.assertEqual(problems.send(self.api, "o/echo", [a])[0], 1)
        self.assertEqual(second[0][0], -1)  # it found the problem taken: refused, no gh call of its own
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["issue", "create"]]), 1)

    def test_yes_is_the_owners_a_terminal_or_the_agent_told_to_send(self):
        refused = self.p.run("problems", "send", "--yes", "999", env={"ECHO_OWNER": ""}, input="")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("the owner's", refused.stdout)
        self.assertNotIn("not among", refused.stdout)
        told = self.p.run("problems", "send", "--yes", "999", env={"ECHO_OWNER": "1"}, input="")
        self.assertEqual(told.returncode, 1)
        self.assertIn("not among the unsent", told.stdout)

    def test_a_problem_closed_before_sending_is_not_sent(self):
        a = self.add("closed first")
        problems.close(self.api, [a])
        self.assertEqual(problems.send(self.api, "o/echo"), (0, "no echo problems to send"))
        self.assertEqual(problems.send(self.api, "o/echo", [a])[0], -1)

    def test_a_known_issue_gets_a_comment_and_a_missing_label_is_left_out(self):
        a = self.add("same failure")
        title = problems.issue(self.api, problems.items(self.api)[0])[0]
        self.gh(issues=["other", title])
        self.assertEqual(problems.send(self.api, "o/echo", [a])[0], 1)
        self.assertEqual([c[:2] for c in self.calls()], [["issue", "list"], ["issue", "comment"]])
        self.assertIn("issues/51", self.calls()[1][2])
        b = self.add("a new failure")
        self.gh(issues=[], FAKE_GH_NO_LABEL="1")
        self.assertEqual(problems.send(self.api, "o/echo", [b])[0], 1)
        creates = [c for c in self.calls() if c[:2] == ["issue", "create"]]
        self.assertEqual(["--label" in c for c in creates], [True, False])

    def test_a_report_carries_no_paths_of_the_owner_and_no_secrets(self):
        token = "ghp_" + "a1B2c3D4e5" * 4
        text = (f"failed in {self.p.root / 'x.py'} for {Path.home() / 'secret-dir' / 'a.txt'} "
                f"with {token} and password=hunter2 and Authorization: Bearer abcdefghijklmnop1234")
        gitbash = ""
        if Path.home().drive:  # Git Bash writes C:/Users/x as /c/Users/x
            gitbash = "/" + Path.home().drive[0].lower() + Path.home().as_posix()[2:]
            text += f" and {gitbash}/notes.txt"
        text += " token_limit: 5000"  # an ordinary word that looks like a secret's name is redacted too: accepted
        self.add(text, source=f"run in {Path.home()}")
        title, body = problems.issue(self.api, problems.items(self.api)[0])
        for leaked in (str(self.p.root), Path.home().as_posix(), str(Path.home()), gitbash, token, "hunter2",
                       "abcdefghijklmnop1234", "5000"):
            if leaked:
                self.assertNotIn(leaked, body + title)
        self.assertIn("<project>", body)
        self.assertIn("~", body)

    def test_the_repository_is_the_projects_to_choose(self):
        self.add("x")
        r = self.p.run("problems", "send")
        self.assertIn("on xacce/echo", r.stdout, r.stderr)
        self.assertIn("on other/echo", self.p.run("problems", "send", "--repo", "other/echo").stdout)
        p = self.project(units=["problems"], local={"requires": {"problems": ">=1"},
                                                    "configure": {"problems": {"echo_repo": "me/echo-fork"}}})
        problems.add(p.api("problems"), "x", "runner", echo=True)
        self.assertIn("on me/echo-fork", p.run("problems", "send").stdout)

    def test_a_failed_send_keeps_the_records_to_send_again(self):
        a = self.add("again")
        self.gh(FAKE_GH_FAIL="no auth")
        n, text = problems.send(self.api, "o/echo", [a])
        self.assertEqual(n, -1)
        self.assertIn("no auth", text)
        self.assertEqual([r["text"] for r in problems.unsent(self.api)], ["again"])

    def test_send_without_gh_says_so_and_keeps_the_records(self):
        a = self.add("again")
        with mock.patch.object(problems.subprocess, "run", side_effect=FileNotFoundError("gh")):
            n, text = problems.send(self.api, "o/echo", [a])
        self.assertEqual(n, -1)
        self.assertIn("not installed", text)
        self.assertEqual([r["text"] for r in problems.unsent(self.api)], ["again"])
