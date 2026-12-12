"""The owner catalog's record at the work's hand-in (matt-flow); the catalog itself is unit tests' (bundles/tests)."""
import json
import subprocess
import tempfile
import types
import unittest
from pathlib import Path

from tests.test_mattflow import load_flow


def git_status(repo: Path) -> str:
    """The tracked files' changes, staged or not."""
    return subprocess.run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=no"],
                          capture_output=True, text=True).stdout.strip()


class RecordOwnersTests(unittest.TestCase):
    """At hand-in the work's new tests are recorded to it; a failure is a note, never red."""

    def setUp(self):
        self.flow = load_flow()
        self.asked, self.calls = [], []
        self.answer = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.flow.echo = lambda *a, **k: self.asked.append((a, k)) or self.answer
        self.flow.tasks = lambda *a: self.calls.append(a)
        self.flow.has_tests = lambda: True
        self.flow.bundle_version = lambda cwd, name: 18
        self.flow.chain_base = lambda cwd, chain: f"origin/{chain}"
        self.work = {"id": 7, "areas": ["api", "db"], "fields": {"chain": "chain/x"}, "sections": []}

    def record(self):
        self.flow.record_owners(self.work, Path("slot"))

    def test_the_task_its_chain_areas_and_base_go_to_the_record_in_its_slot(self):
        self.record()
        (args, kwargs), = self.asked
        self.assertEqual(args, ("tests", "owners", "record", "--task", "7", "--chain", "chain/x",
                                "--area", "api", "--area", "db"))
        self.assertEqual((kwargs["cwd"], kwargs["check"]), (Path("slot"), False))
        self.assertEqual(kwargs["env"], {"ECHO_PR_BASE": "origin/chain/x"})  # its files: changed since the chain's
        self.assertEqual(self.calls, [])  # nothing to say, nothing moved

    def test_a_failure_is_a_note_and_the_hand_in_goes_on(self):
        self.answer.returncode, self.answer.stderr = 1, "tests: no _echo/tests/owners/base.json: ..."
        self.record()
        (call,) = self.calls
        self.assertEqual(call[:3], ("section", "7", "owners"))
        self.assertIn("not your work to fix", call[3])
        self.assertTrue(call[3].endswith("no _echo/tests/owners/base.json: ..."))

    def test_tests_left_unowned_are_a_note_too(self):
        self.answer.stdout = "owners: 1 new test(s) of #7 in x, committed: fake:n1\nowners: unowned 2 test(s) ...\n"
        self.record()
        (call,) = self.calls
        self.assertEqual(call[:3], ("section", "7", "owners"))
        self.assertTrue(call[3].endswith("\nowners: unowned 2 test(s) ..."))

    def test_the_note_goes_when_a_later_hand_in_records(self):
        self.work["sections"] = [{"name": "owners"}]
        self.record()
        self.assertEqual(self.calls, [("section", "7", "owners", "--remove")])

    def test_without_the_tests_bundle_nothing_is_asked(self):
        self.flow.has_tests = lambda: False
        self.record()
        self.assertEqual((self.asked, self.calls), ([], []))

    def test_an_older_tests_bundle_is_a_precise_note_not_an_argparse_error(self):
        self.flow.bundle_version = lambda cwd, name: 17
        self.record()
        self.assertEqual(self.asked, [])
        (call,) = self.calls
        self.assertEqual(call[:3], ("section", "7", "owners"))
        self.assertIn("the tests bundle here is version 17, `tests owners` came with 18", call[3])

    def test_the_version_is_the_slot_s_installed_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            slot = Path(tmp)
            self.assertIsNone(load_flow().bundle_version(slot, "tests"))  # no record: unknown, not refused
            (slot / "_echo").mkdir()
            (slot / "_echo/bundles.json").write_text(json.dumps({"tests": {"version": "17"}}), encoding="utf-8")
            self.assertEqual(load_flow().bundle_version(slot, "tests"), 17)


class BindTestsTests(unittest.TestCase):
    """A work task the plan gave tests (field `repair_tests`) gets them bound at its start; refused: it does not start."""

    def setUp(self):
        self.flow = load_flow()
        self.asked = []
        self.answer = types.SimpleNamespace(returncode=0, stdout="", stderr="")
        self.flow.echo = lambda *a, **k: self.asked.append((a, k)) or self.answer
        self.work = {"id": 7, "fields": {"chain": "chain/r", "repair_tests": ["fake:b1", "fake:b2"]}}

    def test_the_given_tests_are_bound_in_its_slot(self):
        self.flow.bind_tests(self.work, Path("slot"), "chain/r")
        (args, kwargs), = self.asked
        self.assertEqual(args, ("tests", "owners", "bind", "--task", "7", "--chain", "chain/r",
                                "--id", "fake:b1", "--id", "fake:b2"))
        self.assertEqual(kwargs["cwd"], Path("slot"))

    def test_none_given_nothing_asked_and_a_refusal_stops_the_start(self):
        self.flow.bind_tests({"id": 7, "fields": {}}, Path("slot"), "chain/r")
        self.assertEqual(self.asked, [])
        self.answer.returncode, self.answer.stderr = 1, "tests: no such tests: fake:b2"
        with self.assertRaisesRegex(self.flow.FlowError, "no such tests: fake:b2"):
            self.flow.bind_tests(self.work, Path("slot"), "chain/r")


class FinishWorkOwnersTests(unittest.TestCase):
    """finish_work records the owners after the clean-tree check and before the tests, with a tests task too."""

    def setUp(self):
        self.flow = load_flow()
        self.log, self.clean = [], True
        self.work = {"id": 7, "status": "done", "areas": [], "sections": [],
                     "fields": {"chain": "chain/x", "slot": "slot"}}
        self.flow.tasks = lambda *a: self.work if a[0] == "show" else self.log.append(a)
        self.flow.uncommitted = lambda task, cwd: self.log.append("clean?") or self.clean
        self.flow.record_owners = lambda task, cwd: self.log.append(("owners", cwd))
        self.flow.chain_base = lambda cwd, chain: f"origin/{chain}"
        self.flow.suite = lambda *a, **k: self.log.append("tests") or (0, "")
        self.flow.settled = lambda *a: None
        self.flow.open_pr = lambda *a, **k: self.log.append("pr")

    def finish(self):
        self.flow.finish_work({"task": {"id": 7}})

    def test_after_the_clean_tree_and_before_the_tests(self):
        self.finish()
        self.assertEqual(self.log, ["clean?", ("owners", Path("slot")), "tests", "pr"])

    def test_with_a_tests_task_too(self):
        self.work["fields"]["tests"] = 8  # its tests task runs the tests: the record is still the work's hand-in
        self.finish()
        self.assertEqual(self.log, ["clean?", ("owners", Path("slot"))])

    def test_not_with_a_dirty_tree(self):
        self.clean = False  # the changes go back to the agent first: nothing is recorded or committed
        self.finish()
        self.assertEqual(self.log, ["clean?"])


if __name__ == "__main__":
    unittest.main()
