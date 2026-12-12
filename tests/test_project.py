import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from echo_lib.errors import EchoError, check_name, has_cyrillic
from echo_lib import gitinfo
from echo_lib.gitinfo import head_sha, project_root, verify_sha, worktree
from echo_lib.project import Dictionary, Project
from tests.helpers import make_git_dir, make_repo, tags


@tags("disk-low")
class WorktreeTests(unittest.TestCase):
    """`gitinfo.worktree`: the checkout a command runs in, never the runner's ECHO_ROOT of the main checkout."""

    def test_the_toplevel_of_the_start_even_under_another_echo_root(self):
        root = make_git_dir(self, commit=False)  # a toplevel needs no commit
        sub = root / "src"
        sub.mkdir()
        other = tempfile.TemporaryDirectory()  # the foreign ECHO_ROOT: no repo, and never read
        self.addCleanup(other.cleanup)
        with mock.patch.dict(os.environ, {"ECHO_ROOT": other.name}):
            self.assertTrue(worktree(sub).samefile(root))  # git prints the long path, the temp dir may be short

    def test_the_cwd_by_default(self):
        root = make_git_dir(self, commit=False)
        sub = root / "src"
        sub.mkdir()
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(sub)
        with mock.patch.dict(os.environ, {"ECHO_ROOT": "elsewhere"}):
            self.assertTrue(worktree().samefile(root))

    def test_a_directory_outside_git_is_itself(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outside = Path(tmp.name)
        self.assertEqual(worktree(outside), outside)

    def test_project_root_is_the_dispatchers_directory(self):
        """The catalog's project, handed over as ECHO_PROJECT (a nested --root inside another repository)."""
        root = make_git_dir(self, commit=False)
        child = root / "child"
        (child / "_echo").mkdir(parents=True)
        (child / "_echo/echo.py").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"ECHO_PROJECT": str(child)}):
            self.assertTrue(project_root(child).samefile(child))

    def test_project_root_takes_an_echo_cwd_without_the_handoff(self):
        """An older echo.py passes no ECHO_PROJECT but still starts the script in the project it serves."""
        root = make_git_dir(self, commit=False)
        child = root / "child"
        (child / "_echo").mkdir(parents=True)
        (child / "_echo/echo.py").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"ECHO_PROJECT": ""}):
            self.assertTrue(project_root(child).samefile(child))  # not the parent repository

    def test_project_root_ignores_a_stale_handoff(self):
        root = make_git_dir(self, commit=False)
        child = root / "child"
        (child / "_echo").mkdir(parents=True)
        (child / "_echo/echo.py").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"ECHO_PROJECT": str(root)}):  # another process's project
            self.assertTrue(project_root(child).samefile(child))

    def test_project_root_of_a_subdirectory_is_the_toplevel(self):
        root = make_git_dir(self, commit=False)
        sub = root / "src"
        sub.mkdir()
        with mock.patch.dict(os.environ, {"ECHO_PROJECT": ""}):
            self.assertTrue(project_root(sub).samefile(root))


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.p = Project(self.root).areas_path
        self.d = Project(self.root).areas_dir

    def test_dictionary_add_remove_roundtrip(self):
        self.p.write_text("zeta Old one\n!gone\n", encoding="utf-8")
        d = Dictionary(self.d, self.p)
        d.add("server")
        d.add("tests")
        d.mark_removed("tests")
        d.save()
        self.assertFalse(self.p.exists())  # the old file is folded into one file per name
        d2 = Dictionary(self.d, self.p)
        self.assertEqual(d2.active, ["server", "zeta"])
        self.assertEqual(d2.removed, ["gone", "tests"])
        self.assertEqual(d2.description("zeta"), "Old one")
        self.assertEqual((self.d / "tests.json").read_text(encoding="utf-8"), '{"removed": true}\n')
        d2.add("tests")
        self.assertTrue(d2.is_active("tests"))
        self.assertEqual(d2.removed, ["gone"])

    def test_dictionary_cyrillic_line_fails(self):
        self.p.write_text("server\nтест\n", encoding="utf-8")
        with self.assertRaisesRegex(EchoError, r"areas\.txt:2"):
            Dictionary(self.d, self.p)
        self.p.unlink()
        self.d.mkdir(exist_ok=True)
        (self.d / "x.json").write_text('{"description": "тест"}', encoding="utf-8")
        with self.assertRaisesRegex(EchoError, r"x\.json"):
            Dictionary(self.d, self.p)

    def test_branches_default_to_the_main_branch(self):
        p = Project(self.root)
        main = gitinfo.main_branch(self.root)
        self.assertEqual((p.branch("dev"), p.branch("staging")), (main, main))
        p.save_config({"branches": {"dev": "develop"}})
        self.assertEqual((p.branch("dev"), p.branch("staging")), ("develop", main))
        p.save_config({"branches": {"dev": "develop", "staging": "release/next"}})
        self.assertEqual(p.branch("staging"), "release/next")

    def test_bad_branches_setting_fails(self):
        p = Project(self.root)
        for bad in ("dev", {"stagin": "x"}, {"dev": ""}, {"dev": 3}, {"dev": None}, {"dev": " dev"}, {"dev": "-x"},
                    {"dev": "a b"}, {"dev": "origin/dev"}, {"dev": "refs/heads/dev"}, {"dev": "@{-1}"},
                    {"dev": "a..b"}):
            p.save_config({"branches": bad})
            with self.assertRaisesRegex(EchoError, "branches", msg=repr(bad)):
                p.branch("dev")

    def test_check_name(self):
        check_name("NetCore.Server", "area")
        for bad in ["", "-x", "a b", "тег"]:
            with self.assertRaises(EchoError):
                check_name(bad, "tag")
        self.assertTrue(has_cyrillic("aб"))
        self.assertFalse(has_cyrillic("ab"))

    def test_head_sha_and_verify(self):
        sha = head_sha(self.root)
        self.assertEqual(len(sha), 40)
        self.assertEqual(verify_sha(self.root, sha[:8]), sha)
        with self.assertRaises(EchoError):
            verify_sha(self.root, "deadbeef")

    def test_head_sha_no_commit(self):
        with self.assertRaises(EchoError):
            head_sha(make_git_dir(self, commit=False))


if __name__ == "__main__":
    unittest.main()
