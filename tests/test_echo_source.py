import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from echo_lib import source
from echo_lib.errors import EchoError
from echo_lib.install import install
from tests.helpers import git

SOURCE = Path(__file__).resolve().parent.parent
NL = chr(10)
CHECK = SOURCE / "_echo/checks/echo_source.py"
RULE = "echo failure (a skill, script, default or rule of echo failed)"
KNOWLEDGE = "_echo/knowledge"


def env_of(root: Path) -> dict:
    """ECHO_ROOT of the running echo (the tests run under it) must not leak into the repo under test."""
    return {**os.environ, "ECHO_ROOT": str(root)}


def echo(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "_echo/echo.py"), "--root", str(root), *args],
                          capture_output=True, text=True, encoding="utf-8", env=env_of(root))


def out(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def init_repo(root: Path) -> None:
    root.mkdir(parents=True)
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@t")
    git(root, "config", "user.name", "t")
    git(root, "config", "core.autocrlf", "false")
    (root / "README").write_text("x\n", encoding="utf-8")
    git(root, "add", "README")
    git(root, "commit", "-q", "-m", "init")


def build_source(root: Path) -> None:
    """A repo that looks like echo's source: echo.py, bundles/ and the check, with echo installed into it."""
    init_repo(root)
    for name in ("echo.py", "VERSION"):
        shutil.copy(SOURCE / name, root / name)
    shutil.copytree(SOURCE / "echo_lib", root / "echo_lib", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("core", "catalog"):  # all that the tests need; the other bundles only slow the install down
        shutil.copytree(SOURCE / "bundles" / name, root / "bundles" / name, ignore=shutil.ignore_patterns("__pycache__"))
    install(root, root, ["core", "catalog"])
    (root / "_echo/checks").mkdir(exist_ok=True)
    shutil.copy(CHECK, root / "_echo/checks/echo_source.py")
    git(root, "add", "-A")
    git(root, "commit", "-q", "--no-verify", "-m", "echo source")


def build_consumer(root: Path) -> None:
    init_repo(root)
    install(SOURCE, root, ["core", "catalog"])


class FromTemplate:
    """The repo is built once per test class and copied for every test: no test works on the template."""
    build = staticmethod(build_source)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.template_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.template = Path(cls.template_dir.name).resolve() / "repo"
        cls.build(cls.template)

    @classmethod
    def tearDownClass(cls):
        cls.template_dir.cleanup()
        super().tearDownClass()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "repo"
        shutil.copytree(self.template, self.root)


class SourceRepoTests(FromTemplate, unittest.TestCase):
    def knowledge(self, *tags: str) -> str:
        r = echo(self.root, "prompt", "--no-count", *[a for t in tags for a in ("--tag", t)])
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_is_source_needs_echo_py_bundles_and_the_check(self):
        self.assertTrue(source.is_source(self.root))
        (self.root / "_echo/checks/echo_source.py").unlink()
        self.assertFalse(source.is_source(self.root))

    def test_set_is_refused_without_local_with_a_pointer_to_bundles(self):
        r = echo(self.root, "set", "*", "--tag", "code", "Always rebase.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("bundles/", r.stderr)
        self.assertIn("--local", r.stderr)
        self.assertFalse((self.root / "_echo/knowledge/_all/code.md").exists())

    def test_local_set_is_marked_in_the_file_and_not_in_what_agents_read(self):
        r = echo(self.root, "set", "*", "--tag", "code", "--local", f"Slots live in C:/Projects.{NL}And more.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.root / "_echo/knowledge/_all/code.md").read_text(encoding="utf-8"),
                         f"*{NL}{NL}## code{NL}{source.LOCAL} Slots live in C:/Projects.{NL}{source.LOCAL} And more.{NL}")
        served = self.knowledge("code")
        self.assertIn(f"Slots live in C:/Projects.{NL}And more.", served)
        self.assertNotIn(source.LOCAL, served)

    def test_a_local_text_keeps_its_indentation_and_the_mark_is_not_counted_in_the_line_width(self):
        long = "x" * 495  # 495 + the mark is over the width of 500 that the unmarked text is within
        r = echo(self.root, "set", "*", "--tag", "code", "--local", f"List:{NL}  - nested{NL}{long}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(echo(self.root, "validate").returncode, 0, echo(self.root, "validate").stdout)
        self.assertIn(f"List:{NL}  - nested{NL}{long}", self.knowledge("code"))

    def test_a_hint_is_a_proposal_and_is_not_refused(self):
        r = echo(self.root, "hint", "add", "--tag", "code", "Always rebase.")
        self.assertEqual(r.returncode, 0, r.stderr)
        hint = json.loads(next((self.root / "_echo/hints").glob("*.json")).read_text(encoding="utf-8"))
        self.assertEqual(hint["text"], "Always rebase.")

    def test_the_rule_reaches_every_task_once(self):
        for tags in (["code"], ["feature"], ["code", "feature"]):
            self.assertEqual(self.knowledge(*tags).count(RULE), 1, tags)


class OutsideSourceTests(FromTemplate, unittest.TestCase):
    build = staticmethod(build_consumer)

    def test_set_and_hint_add_work_as_before(self):
        self.assertFalse(source.is_source(self.root))
        for extra in ([], ["--local"]):
            r = echo(self.root, "set", "*", "--tag", "code", *extra, "Always rebase.")
            self.assertEqual(r.returncode, 0, r.stderr)
            r = echo(self.root, "hint", "add", "--tag", "code", "Always rebase.")
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(source.LOCAL, (self.root / "_echo/knowledge/_all/code.md").read_text(encoding="utf-8"))

    def test_the_text_is_served_as_it_was_written(self):
        echo(self.root, "set", "*", "--tag", "code", f"{source.LOCAL} Mine.")
        r = echo(self.root, "prompt", "--no-count", "--tag", "code")
        self.assertIn(f"{source.LOCAL} Mine.", r.stdout)

    def test_a_consumer_has_the_rule_and_not_the_check(self):
        self.assertFalse((self.root / "_echo/checks/echo_source.py").exists())
        for tag in ("code", "feature"):
            r = echo(self.root, "prompt", "--no-count", "--tag", tag)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.count(RULE), 1)
        self.assertEqual(echo(self.root, "validate").returncode, 0)


class SourceModuleTests(unittest.TestCase):
    def test_mark_and_unmark(self):
        self.assertEqual(source.mark_local(f"a{NL}{NL}b "), f"{source.LOCAL} a{NL}{NL}{source.LOCAL} b")
        self.assertEqual(source.mark_local(f"a{NL}  - b"), f"{source.LOCAL} a{NL}{source.LOCAL}   - b")  # indentation stays
        self.assertEqual(source.unmark(f"{source.LOCAL} a{NL}{source.LOCAL}   - b"), f"a{NL}  - b")
        self.assertEqual(source.mark_local(f"{source.LOCAL} a{NL}b"), f"{source.LOCAL} a{NL}{source.LOCAL} b")
        self.assertEqual(source.unmark(f"{source.LOCAL} a{NL}b{NL}{source.LOCAL}  c"), f"a{NL}b{NL} c")

    def test_text_for(self):
        with self.assertRaises(EchoError):
            source.text_for(SOURCE, "a", False)
        self.assertEqual(source.text_for(SOURCE, "a", True), f"{source.LOCAL} a")
        self.assertEqual(source.text_for(SOURCE / "tests", "a", False), "a")  # not echo's source


class CommitCheckTests(FromTemplate, unittest.TestCase):
    def check(self) -> tuple[int, str]:
        r = subprocess.run([sys.executable, "_echo/checks/echo_source.py"], cwd=self.root, capture_output=True,
                           text=True, encoding="utf-8", env=env_of(self.root))
        return r.returncode, r.stdout

    def put(self, text: str, name: str = "_echo/knowledge/_all/code.md") -> None:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        git(self.root, "add", name)

    def commit(self, text: str, name: str = "_echo/knowledge/_all/code.md") -> None:
        self.put(text, name)
        git(self.root, "commit", "-q", "--no-verify", "-m", "knowledge")

    def refused(self, *names: str) -> str:
        rc, text = self.check()
        self.assertEqual(rc, 1, text)
        self.assertIn("bundles/", text)
        for n in names:
            self.assertIn(n, text)
        return text

    def test_clean_repo_passes(self):
        self.assertEqual(self.check(), (0, ""))

    def test_added_unmarked_text_is_refused(self):
        self.put(f"*{NL}{NL}## code{NL}Always rebase.{NL}")
        self.refused(f"{KNOWLEDGE}/_all/code.md: 1 unmarked line(s), e.g. Always rebase.")

    def test_marked_text_passes_whatever_its_lines(self):
        self.put(f"*{NL}{NL}## code{NL}{source.LOCAL} Always rebase.{NL}{source.LOCAL} And more.{NL}")
        self.assertEqual(self.check(), (0, ""))

    def test_an_unmarked_line_in_a_local_section_is_refused(self):
        self.commit(f"*{NL}{NL}## code{NL}{source.LOCAL} One.{NL}")
        self.put(f"*{NL}{NL}## code{NL}{source.LOCAL} One.{NL}Two, unmarked.{NL}")
        self.refused("Two, unmarked.")

    def test_one_mark_does_not_cover_the_lines_after_it(self):
        self.put(f"*{NL}{NL}## code{NL}{source.LOCAL} One.{NL}Two, unmarked.{NL}{source.LOCAL} Three.{NL}")
        text = self.refused("1 unmarked line(s), e.g. Two, unmarked.")
        self.assertNotIn("One.", text)

    def test_a_file_name_with_a_space_hides_nothing(self):
        name = "_echo/knowledge/_all/my rules.md"
        self.put(f"*{NL}{NL}## code{NL}Unmarked rule.{NL}", name)
        self.refused("my rules.md", "Unmarked rule.")
        self.put(f"*{NL}{NL}## code{NL}{source.LOCAL} Marked rule.{NL}", name)
        self.assertEqual(self.check(), (0, ""))

    def test_the_common_text_is_judged_too(self):
        self.put(f"*{NL}{NL}Common, unmarked.{NL}")
        self.refused("Common, unmarked.")

    def test_a_rename_with_an_unmarked_line_is_refused(self):
        self.commit(f"*{NL}{NL}## code{NL}{source.LOCAL} One.{NL}", "_echo/knowledge/_all/design.md")
        git(self.root, "mv", "_echo/knowledge/_all/design.md", "_echo/knowledge/_all/design2.md")
        self.assertEqual(self.check(), (0, ""))  # the rename alone adds only marked text
        self.put(f"*{NL}{NL}## code{NL}{source.LOCAL} One.{NL}Two, unmarked.{NL}", "_echo/knowledge/_all/design2.md")
        self.refused("design2.md", "Two, unmarked.")

    def test_removing_text_passes(self):
        self.commit(f"*{NL}{NL}## code{NL}Always rebase.{NL}")
        self.put(f"*{NL}{NL}## code{NL}")
        self.assertEqual(self.check(), (0, ""))

    def test_moving_unmarked_text_adds_it(self):
        self.commit(f"*{NL}{NL}## code{NL}Always rebase.{NL}")
        self.put(f"*{NL}{NL}## code{NL}Always rebase.{NL}", "_echo/knowledge/_all/moved.md")
        self.refused("moved.md")

    def test_a_merge_is_judged_by_what_is_new_against_both_parents(self):
        main = out(self.root, "branch", "--show-current")
        git(self.root, "checkout", "-q", "-b", "side")
        self.commit(f"*{NL}{NL}## code{NL}From the side branch.{NL}", "_echo/knowledge/_all/side.md")
        git(self.root, "checkout", "-q", main)
        (self.root / "other.txt").write_text("x\n", encoding="utf-8")
        git(self.root, "add", "other.txt")
        git(self.root, "commit", "-q", "--no-verify", "-m", "other")
        git(self.root, "merge", "-q", "--no-commit", "--no-ff", "side")
        self.assertEqual(self.check(), (0, ""))
        self.put(f"*{NL}{NL}## code{NL}New in the merge.{NL}", "_echo/knowledge/_all/merged.md")
        text = self.refused("merged.md")
        self.assertNotIn("side.md", text)

    def deliver(self, line: str) -> None:
        """The catalog bundle's own knowledge file gets a line; the source is installed and upgraded."""
        rel = "knowledge/echo-failure.md"
        path = self.root / "bundles/catalog/files" / rel
        path.write_text(path.read_text(encoding="utf-8") + line + NL, encoding="utf-8", newline=NL)
        meta = self.root / "bundles/catalog/bundle.json"
        data = json.loads(meta.read_text(encoding="utf-8"))
        data["version"] = str(int(data["version"]) + 1)
        meta.write_text(json.dumps(data, indent=1) + NL, encoding="utf-8", newline=NL)
        subprocess.run([sys.executable, "echo.py", "install", "."], cwd=self.root, check=True, capture_output=True,
                       env=env_of(self.root))
        r = echo(self.root, "bundle", "upgrade")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(line, (self.root / "_echo" / rel).read_text(encoding="utf-8"))

    def test_text_a_bundle_delivers_passes(self):
        self.deliver("Extra rule.")
        git(self.root, "add", "-A")
        self.assertEqual(self.check(), (0, ""))

    def test_hand_edited_bundle_text_is_refused(self):
        rel = "_echo/knowledge/echo-failure.md"
        text = (self.root / rel).read_text(encoding="utf-8")
        self.put(text + f"Extra rule.{NL}", rel)
        self.refused("echo-failure.md", "Extra rule.")

    def test_the_staged_text_is_judged_not_the_working_tree(self):
        rel = "_echo/knowledge/echo-failure.md"
        text = (self.root / rel).read_text(encoding="utf-8")
        self.put(text + f"Extra rule.{NL}", rel)
        (self.root / rel).write_text(text, encoding="utf-8", newline=NL)  # the working tree is the delivered text again
        self.refused("Extra rule.")

    def test_text_changed_by_hand_after_a_delivery_is_refused(self):
        self.deliver("Extra rule.")
        git(self.root, "add", "-A")
        self.assertEqual(self.check(), (0, ""))
        git(self.root, "commit", "-q", "--no-verify", "-m", "delivered")
        rel = "_echo/knowledge/echo-failure.md"
        self.put((self.root / rel).read_text(encoding="utf-8").replace("Extra rule.", "Another rule."), rel)
        self.refused("Another rule.")
