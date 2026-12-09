import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

from echo_lib import bundles, source
from echo_lib.errors import EchoError
from echo_lib.install import install
from echo_lib.project import Project
from tests.helpers import git, make_git_dir, tags

SOURCE = Path(__file__).resolve().parent.parent
NL = chr(10)
CHECK = SOURCE / "_echo/checks/echo_source.py"


def env_of(root: Path) -> dict:
    """ECHO_ROOT of the running echo (the tests run under it) must not leak into the repo under test."""
    return {**os.environ, "ECHO_ROOT": str(root)}


def echo(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(root / "_echo/echo.py"), "--root", str(root), *args],
                          capture_output=True, text=True, encoding="utf-8", env=env_of(root))


def make_source(case: unittest.TestCase) -> Path:
    """A repo that looks like echo's source: echo.py, bundles/ and the check, with echo installed into it."""
    root = make_git_dir(case)
    for name in ("echo.py", "VERSION"):
        shutil.copy(SOURCE / name, root / name)
    shutil.copytree(SOURCE / "echo_lib", root / "echo_lib", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("core", "catalog"):  # all that the tests need; the other bundles only slow the install down
        shutil.copytree(SOURCE / "bundles" / name, root / "bundles" / name, ignore=shutil.ignore_patterns("__pycache__"))
    install(root, root, ["core"])
    (root / "_echo/checks").mkdir(exist_ok=True)
    shutil.copy(CHECK, root / "_echo/checks/echo_source.py")
    git(root, "add", "-A")
    git(root, "commit", "-q", "--no-verify", "-m", "echo source")
    return root


class SourceRepoTests(unittest.TestCase):
    def setUp(self):
        self.root = make_source(self)

    def knowledge(self, tag="code") -> str:
        r = echo(self.root, "prompt", "--no-count", "--tag", tag)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    @tags("medium")
    def test_is_source_needs_echo_py_bundles_and_the_check(self):
        self.assertTrue(source.is_source(self.root))
        (self.root / "_echo/checks/echo_source.py").unlink()
        self.assertFalse(source.is_source(self.root))

    @tags("medium")
    def test_set_and_hint_add_refuse_without_local(self):
        r = echo(self.root, "set", "*", "--tag", "code", "Always rebase.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("bundles/", r.stderr)
        self.assertIn("--local", r.stderr)
        r = echo(self.root, "hint", "add", "--tag", "code", "Always rebase.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("bundles/", r.stderr)
        self.assertEqual(list((self.root / "_echo/hints").glob("*.json")), [])

    @tags("medium")
    def test_local_set_and_hint_are_marked(self):
        r = echo(self.root, "set", "*", "--tag", "code", "--local", "Slots live in C:/Projects.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"{source.LOCAL} Slots live in C:/Projects.", self.knowledge())
        r = echo(self.root, "hint", "add", "--tag", "code", "--local", "Slots live elsewhere.")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"{source.LOCAL} Slots live elsewhere.", (next((self.root / "_echo/hints").glob("*.json"))).read_text(encoding="utf-8"))

    @tags("medium")
    def test_the_core_bundle_knowledge_reaches_every_consumer(self):
        for tag in ("code", "design", "feature"):
            self.assertIn("An echo failure is a defect of echo for every consumer", self.knowledge(tag=tag))


class OutsideSourceTests(unittest.TestCase):
    @tags("medium")
    def test_set_and_hint_add_work_as_before(self):
        root = make_git_dir(self)
        install(SOURCE, root, ["core"])
        self.assertFalse(source.is_source(root))
        for extra in ([], ["--local"]):
            r = echo(root, "set", "*", "--tag", "code", *extra, "Always rebase.")
            self.assertEqual(r.returncode, 0, r.stderr)
            r = echo(root, "hint", "add", "--tag", "code", *extra, "Always rebase.")
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(source.LOCAL, (root / "_echo/knowledge/_all/code.md").read_text(encoding="utf-8"))

    @tags("medium")
    def test_a_consumer_has_the_rule_and_not_the_check(self):
        root = make_git_dir(self)
        install(SOURCE, root, ["core"])
        self.assertFalse((root / "_echo/checks/echo_source.py").exists())
        r = echo(root, "prompt", "--no-count", "--tag", "code")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("An echo failure is a defect of echo for every consumer", r.stdout)

    @tags("fast")
    def test_text_for(self):
        self.assertEqual(source.mark_local(f"{source.LOCAL} a"), f"{source.LOCAL} a")
        self.assertEqual(source.mark_local(" a "), f"{source.LOCAL} a")
        with self.assertRaises(EchoError):
            source.text_for(SOURCE, "a", False)
        self.assertEqual(source.text_for(SOURCE, "a", True), f"{source.LOCAL} a")


class CommitCheckTests(unittest.TestCase):
    def setUp(self):
        self.root = make_source(self)

    def check(self) -> tuple[int, str]:
        r = subprocess.run([sys.executable, "_echo/checks/echo_source.py"], cwd=self.root, capture_output=True,
                           text=True, encoding="utf-8", env=env_of(self.root))
        return r.returncode, r.stdout

    def put(self, text: str, name: str = "_echo/knowledge/_all/code.md") -> None:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
        git(self.root, "add", name)

    def edit(self, path: Path, old: str, new: str) -> None:
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8", newline=NL)

    @tags("medium")
    def test_clean_repo_passes(self):
        self.assertEqual(self.check(), (0, ""))

    @tags("medium")
    def test_added_unmarked_text_is_refused(self):
        self.put("*\n\n## code\nAlways rebase.\n")
        rc, out = self.check()
        self.assertEqual(rc, 1)
        self.assertIn("_echo/knowledge/_all/code.md: section code", out)
        self.assertIn("bundles/", out)

    @tags("medium")
    def test_marked_text_passes(self):
        self.put(f"*\n\n## code\n{source.LOCAL} Always rebase.\nAnd more.\n")
        self.assertEqual(self.check(), (0, ""))

    @tags("medium")
    def test_removing_text_and_moving_it_pass(self):
        self.put("*\n\n## code\nAlways rebase.\n")
        git(self.root, "commit", "-q", "--no-verify", "-m", "old")
        self.put("*\n\n## code\n")
        self.assertEqual(self.check(), (0, ""))
        self.put("*\n\n## code\nAlways rebase.\n")
        self.put("*\n\n## code\nAlways rebase.\n", "_echo/knowledge/_all/moved.md")
        self.assertEqual(self.check(), (0, ""))

    @tags("medium")
    def test_text_a_bundle_delivers_passes(self):
        rel = "knowledge/echo-failure.md"
        self.edit(self.root / "bundles/core/files" / rel, "## design", "## design" + NL + "Extra rule.")
        self.edit(self.root / "bundles/core/bundle.json", '"version": "4"', '"version": "5"')
        subprocess.run([sys.executable, "echo.py", "install", "."], cwd=self.root, check=True, capture_output=True,
                       env=env_of(self.root))
        r = echo(self.root, "bundle", "upgrade")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Extra rule.", (self.root / "_echo" / rel).read_text(encoding="utf-8"))
        git(self.root, "add", "-A")
        self.assertEqual(self.check(), (0, ""))

    @tags("medium")
    def test_hand_edited_bundle_text_is_refused(self):
        rel = "_echo/knowledge/echo-failure.md"
        text = (self.root / rel).read_text(encoding="utf-8")
        self.put(text.replace("## design", "## design" + NL + "Extra rule."), rel)
        rc, out = self.check()
        self.assertEqual(rc, 1)
        self.assertIn("echo-failure.md", out)
