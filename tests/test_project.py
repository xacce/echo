import unittest

from echo_lib.errors import EchoError, check_name, has_cyrillic
from echo_lib.gitinfo import head_sha, verify_sha
from echo_lib.project import Dictionary, Project
from tests.helpers import make_git_dir, make_repo


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.p = Project(self.root).areas_path

    def test_dictionary_add_remove_roundtrip(self):
        d = Dictionary(self.p)
        d.add("server")
        d.add("tests")
        d.mark_removed("tests")
        d.save()
        d2 = Dictionary(self.p)
        self.assertEqual(d2.active, ["server"])
        self.assertEqual(d2.removed, ["tests"])
        self.assertEqual(self.p.read_text(encoding="utf-8").splitlines(), ["server", "!tests"])
        d2.add("tests")
        self.assertTrue(d2.is_active("tests"))
        self.assertEqual(d2.removed, [])

    def test_dictionary_cyrillic_line_fails(self):
        self.p.write_text("server\nтест\n", encoding="utf-8")
        with self.assertRaisesRegex(EchoError, r"areas\.txt:2"):
            Dictionary(self.p)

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
