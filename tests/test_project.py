import unittest

from echo_lib.errors import EchoError, check_name, has_cyrillic
from echo_lib.gitinfo import head_sha, verify_sha
from echo_lib.project import Dictionary, Project
from tests.helpers import make_git_dir, make_repo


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

    def test_branches_default_to_the_main_branch(self):
        from echo_lib import gitinfo
        p = Project(self.root)
        main = gitinfo.main_branch(self.root)
        self.assertEqual((p.branch("dev"), p.branch("staging")), (main, main))
        p.save_config({"branches": {"dev": "develop"}})
        self.assertEqual((p.branch("dev"), p.branch("staging")), ("develop", main))
        p.save_config({"branches": {"dev": "develop", "staging": "release/next"}})
        self.assertEqual(p.branch("staging"), "release/next")
        p.save_config({"branches": {"dev": "release/dev"}})  # a slash is a branch name too
        self.assertEqual(p.branch("dev"), "release/dev")

    def test_a_role_this_core_does_not_know_is_left_alone(self):
        p = Project(self.root)
        p.save_config({"branches": {"dev": "develop", "future": "x"}})
        self.assertEqual(p.branch("dev"), "develop")

    def test_bad_branches_setting_fails(self):
        p = Project(self.root)
        for bad in ("dev", {"dev": ""}, {"dev": 3}, {"dev": None}, {"dev": " dev"}, {"dev": "-x"},
                    {"dev": "a b"}, {"dev": "origin/dev"}, {"dev": "refs/heads/dev"}, {"dev": "@{-1}"},
                    {"dev": "a..b"}):
            p.save_config({"branches": bad})
            with self.assertRaisesRegex(EchoError, "branches", msg=repr(bad)):
                p.branch("dev")

    def test_a_known_role_is_checked_even_when_another_is_read(self):
        p = Project(self.root)
        p.save_config({"branches": {"dev": "develop", "staging": "-x"}})
        with self.assertRaisesRegex(EchoError, r"branches\.staging"):
            p.branch("dev")

    def test_fetch_branch_tells_a_missing_branch_from_an_unreachable_origin(self):
        from echo_lib import gitinfo
        from tests.helpers import git as git_cmd
        root = make_git_dir(self)
        git_cmd(root, "remote", "add", "origin", str(root / "nowhere.git"))
        with self.assertRaisesRegex(EchoError, "cannot read origin"):
            gitinfo.fetch_branch(root, "dev")


if __name__ == "__main__":
    unittest.main()
