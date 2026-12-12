"""tests' versions:report: the journal's verdict at the dev and staging heads, and the red that holds the release
(`versions status` renders it)."""
import json
import os
import subprocess

from echo.testkit import TestCase

LOCAL = {"requires": {"tests": ">=1"}, "configure": {"pr": {"dev": "dev", "staging": "main"}}}


class ReportTests(TestCase):
    def pipeline(self, dev: str = "dev"):
        """main (staging) and dev ahead of it by two first-parent commits (one branch when dev is main)."""
        p = self.project(units=["tests"], local={**LOCAL, "configure": {"pr": {"dev": dev, "staging": "main"}}})
        self.addCleanup(p.close)
        self.commit(p, "echo", 1, {"README": "x\n"})
        if dev != "main":
            p.git("checkout", "-q", "-b", "dev")
            self.commit(p, "#1 Finish: feature B", 2, {"b.txt": "b\n"})
            self.commit(p, "fix: after release", 3, {"fix.txt": "x\n"})
        return p

    def commit(self, p, message: str, day: int, files: dict[str, str]) -> None:
        for name, text in files.items():
            p.write(name, text)
        p.git("add", "-A")
        when = f"2001-01-{day:02d}T00:00:00Z"
        subprocess.run(["git", "-C", str(p.root), "commit", "-q", "-m", message], check=True, capture_output=True,
                       env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})

    def journal(self, p, *records: dict) -> None:
        """What the clone store tests:journal holds: runs.jsonl."""
        path = p.root / ".git/echo/data/tests/journal/runs.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec) + "\n")

    def status(self, p) -> tuple[list[str], dict]:
        text, data = p.run("versions", "status"), p.run("versions", "status", "--json")
        self.assertEqual((text.returncode, data.returncode), (0, 0), text.stderr + data.stderr)
        return text.stdout.splitlines(), json.loads(data.stdout)

    def card(self, data: dict, stage: str, branch: str) -> dict:
        items = data["in_dev"]["items"] if stage == "dev" else data["in_dev"]["staging_report"]["items"]
        return next(i for i in items if i["id"] == "tests" and i["title"].startswith(f"{branch} @"))

    def test_the_dev_state_is_named_and_red_holds(self):
        """Stale: named in the card, no hold. Green: no hold. Red: the hold. Stale never clears, so it never holds."""
        p = self.pipeline()
        main, dev = p.git("rev-parse", "main"), p.git("rev-parse", "dev")
        self.journal(p, {"test": "python:a", "commit": main, "result": "passed"})
        lines, data = self.status(p)
        self.assertEqual(lines[-1], "  -> nothing holds it")  # stale is not a hold
        self.assertIn("    stale: 1 of 1 without proof at this code", lines)  # named in dev's card
        self.assertEqual(self.card(data, "dev", "dev")["state"], "stale")
        self.assertEqual(self.card(data, "staging", "main")["state"], "green")  # its run is on staging's code

        self.journal(p, {"test": "python:a", "commit": dev, "result": "passed"})
        lines, data = self.status(p)
        self.assertEqual(lines[-1], "  -> nothing holds it")
        self.assertIn("    green: 1 test(s) passed at this code", lines)
        self.assertEqual(self.card(data, "dev", "dev")["state"], "green")

        self.journal(p, {"test": "python:b", "commit": dev, "result": "failed"})
        lines, data = self.status(p)
        self.assertEqual(lines[-1], "  -> held: dev red (1 failed)")
        self.assertIn("    red: 1 of 2 failed", lines)
        self.assertEqual(self.card(data, "dev", "dev")["state"], "red")
        self.assertEqual(self.card(data, "staging", "main")["state"], "stale")  # b has no run at staging's code

    def test_over_the_limit_is_red_and_a_skipped_run_is_no_proof(self):
        p = self.pipeline()
        dev = p.git("rev-parse", "dev")
        self.journal(p, {"test": "python:a", "commit": dev, "result": "skipped"},
                     {"test": "python:b", "commit": dev, "result": "too-slow"})
        lines, data = self.status(p)
        self.assertEqual(lines[-1], "  -> held: dev red (1 over the limit)")
        self.assertIn("    red: 1 of 2 over the limit", lines)
        self.assertEqual((self.card(data, "dev", "dev")["state"], self.card(data, "dev", "dev")["detail"]),
                         ("red", "1 of 2 over the limit"))
        self.journal(p, {"test": "python:b", "commit": dev, "result": "passed"})  # only the skip is left
        lines, data = self.status(p)
        self.assertEqual(lines[-1], "  -> nothing holds it")
        self.assertEqual(self.card(data, "dev", "dev")["state"], "stale")  # skipped proves nothing

    def test_a_run_on_another_branch_does_not_clear_devs_red(self):
        p = self.pipeline()
        dev, main = p.git("rev-parse", "dev"), p.git("rev-parse", "main")
        self.journal(p, {"test": "python:a", "commit": dev, "result": "failed"})
        self.assertEqual(self.status(p)[0][-1], "  -> held: dev red (1 failed)")
        self.journal(p, {"test": "python:a", "commit": main, "result": "passed"})  # newer, but another tree
        lines, data = self.status(p)
        self.assertEqual(lines[-1], "  -> held: dev red (1 failed)")  # the run elsewhere proves nothing at dev
        self.assertEqual(self.card(data, "dev", "dev")["state"], "red")

    def test_another_branchs_shorter_test_list_is_not_believed(self):
        p = self.pipeline()
        self.journal(p, {"test": "python:a", "commit": p.git("rev-parse", "dev"), "result": "passed"})
        (p.root / ".git/echo/data/tests/journal/tests.json").write_text(
            json.dumps({"commit": "x" * 40, "code": "not this tree", "tests": ["python:gone"]}), encoding="utf-8")
        _, data = self.status(p)
        self.assertEqual(self.card(data, "dev", "dev")["state"], "green")  # the journal's ids, not the other list

    def test_one_branch_has_nothing_to_release(self):
        """dev and staging are one branch: its head is reported once, and red holds nothing."""
        p = self.pipeline(dev="main")
        p.git("tag", "v1.0.0")
        self.journal(p, {"test": "python:a", "commit": p.git("rev-parse", "HEAD"), "result": "failed"})
        lines, data = self.status(p)
        self.assertEqual(lines[-1], "  -> nothing to release")
        self.assertEqual([i["state"] for i in data["in_dev"]["items"] if i["id"] == "tests"], ["red"])
