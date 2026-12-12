"""problems: records in the clone's store, shared by worktrees; the agent's rule; send only on the owner's word."""
import json
import os

from echo.testkit import TestCase, module

problems = module("problems.problems")


class ProblemsTest(TestCase):
    def test_add_list_close_across_worktrees(self):
        p = self.project(units=["problems"])
        r = p.run("problems", "add", "runner died", "--source", "runner", "--task", "7", "--echo", "--json")
        self.assertEqual(json.loads(r.stdout), {"id": 1}, r.stderr)
        self.assertFalse((p.root / "_echo" / "data").exists())  # not in git
        wt = p.tmp / "wt"
        p.git("worktree", "add", "-q", str(wt))
        r = p.run("problems", "list", "--json", cwd=wt)
        rows = json.loads(r.stdout)
        self.assertEqual([(x["id"], x["source"], x["task"], x["echo"]) for x in rows], [(1, "runner", 7, 1)], r.stderr)
        self.assertIn("1 closed", p.run("problems", "close", "1").stdout)
        self.assertEqual(json.loads(p.run("problems", "list", "--json").stdout), [])
        self.assertEqual(len(json.loads(p.run("problems", "list", "--all", "--json").stdout)), 1)

    def test_the_agent_gets_the_rule(self):
        p = self.project(units=["problems"])
        r = p.run("agents", "session", input='{"source": "startup"}', env={"ECHO_AGENT_JOB": ""})
        self.assertIn("problems add", r.stdout, r.stderr)

    def test_send_previews_redacted_and_needs_the_owner(self):
        p = self.project(units=["problems"])
        api = p.api("problems")
        problems.add(api, f"failed in {p.root} with token=abc123", "runner", echo=True, kind="ttl-missed")
        problems.add(api, "the project's own", "tests")
        n, text = problems.send(api, "o/r")
        self.assertEqual(n, 0)
        self.assertIn("#1: echo failure [runner]: ttl-missed", text)
        self.assertIn("<project>", text)
        self.assertIn("token=<redacted>", text)
        self.assertNotIn("the project's own", text)
        self.assertIn("echo: release:0.0.0", text)
        self.assertEqual(problems.send(api, "o/r", [2])[0], -1)  # not an echo problem
        r = p.run("problems", "send", "--yes", "1", env={"ECHO_OWNER": ""}, input="")
        self.assertIn("refused, nothing sent", r.stdout)
        self.assertIsNone(problems.items(api)[1]["sent"])
