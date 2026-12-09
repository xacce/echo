import unittest

from echo_lib.errors import EchoError, check_name, has_cyrillic
from echo_lib import gitinfo
from echo_lib.gitinfo import head_sha, verify_sha
from echo_lib.project import Dictionary, Project
from tests.helpers import make_git_dir, make_repo, tags


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.p = Project(self.root).areas_path
        self.d = Project(self.root).areas_dir

    @tags("fast")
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

    @tags("fast")
    def test_dictionary_cyrillic_line_fails(self):
        self.p.write_text("server\nтест\n", encoding="utf-8")
        with self.assertRaisesRegex(EchoError, r"areas\.txt:2"):
            Dictionary(self.d, self.p)
        self.p.unlink()
        self.d.mkdir(exist_ok=True)
        (self.d / "x.json").write_text('{"description": "тест"}', encoding="utf-8")
        with self.assertRaisesRegex(EchoError, r"x\.json"):
            Dictionary(self.d, self.p)

    @tags("fast")
    def test_branches_default_to_the_main_branch(self):
        p = Project(self.root)
        main = gitinfo.main_branch(self.root)
        self.assertEqual((p.branch("dev"), p.branch("staging")), (main, main))
        p.save_config({"branches": {"dev": "develop"}})
        self.assertEqual((p.branch("dev"), p.branch("staging")), ("develop", main))
        p.save_config({"branches": {"dev": "develop", "staging": "release/next"}})
        self.assertEqual(p.branch("staging"), "release/next")

    @tags("fast")
    def test_bad_branches_setting_fails(self):
        p = Project(self.root)
        for bad in ("dev", {"stagin": "x"}, {"dev": ""}, {"dev": 3}, {"dev": None}, {"dev": " dev"}, {"dev": "-x"},
                    {"dev": "a b"}, {"dev": "origin/dev"}, {"dev": "refs/heads/dev"}, {"dev": "@{-1}"},
                    {"dev": "a..b"}):
            p.save_config({"branches": bad})
            with self.assertRaisesRegex(EchoError, "branches", msg=repr(bad)):
                p.branch("dev")

    @tags("fast")
    def test_check_name(self):
        check_name("NetCore.Server", "area")
        for bad in ["", "-x", "a b", "тег"]:
            with self.assertRaises(EchoError):
                check_name(bad, "tag")
        self.assertTrue(has_cyrillic("aб"))
        self.assertFalse(has_cyrillic("ab"))

    @tags("fast")
    def test_head_sha_and_verify(self):
        sha = head_sha(self.root)
        self.assertEqual(len(sha), 40)
        self.assertEqual(verify_sha(self.root, sha[:8]), sha)
        with self.assertRaises(EchoError):
            verify_sha(self.root, "deadbeef")

    @tags("fast")
    def test_head_sha_no_commit(self):
        with self.assertRaises(EchoError):
            head_sha(make_git_dir(self, commit=False))


if __name__ == "__main__":
    unittest.main()
