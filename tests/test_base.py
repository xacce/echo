import os
import time
import unittest

from catalog_lib.base import build, is_stale, prompt
from echo_lib.errors import EchoError
from echo_lib.project import Project
from tests.helpers import make_repo, tags, write_md


class BaseTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server", "client"], tags=["tests", "dots", "!old"])
        self.proj = Project(self.root)

    @tags("fast")
    def test_prompt_order_and_filter(self):
        write_md(self.root, "a.md", "server\nRelay.\n## tests\nT1\n## dots\nD1\n")
        out = prompt(self.proj, ["server"], ["dots", "tests"])
        self.assertEqual(out, "# area: server\nRelay.\n\n## tag: dots\nD1\n\n## tag: tests\nT1\n")

    @tags("fast")
    def test_prompt_area_without_md(self):
        self.assertEqual(prompt(self.proj, ["client"], ["tests"]), "# area: client\n")

    @tags("fast")
    def test_prompt_unknown_tag(self):
        with self.assertRaises(EchoError):
            prompt(self.proj, ["server"], ["old"])

    @tags("fast")
    def test_prompt_unknown_area(self):
        with self.assertRaises(EchoError):
            prompt(self.proj, ["nope"], [])

    @tags("fast")
    def test_prompt_rebuilds_after_manual_edit(self):
        p = write_md(self.root, "a.md", "server\nA\n")
        prompt(self.proj, ["server"], [])
        self.assertFalse(is_stale(self.proj))
        write_md(self.root, "a.md", "server\nB\n")
        future = time.time() + 5
        os.utime(p, (future, future))
        self.assertTrue(is_stale(self.proj))
        self.assertIn("B", prompt(self.proj, ["server"], []))

    @tags("fast")
    def test_build_invalid_keeps_old_base(self):
        write_md(self.root, "a.md", "server\nA\n")
        build(self.proj)
        before = self.proj.base_path.read_text(encoding="utf-8")
        write_md(self.root, "a.md", "server\nпривет\n")
        with self.assertRaises(EchoError):
            build(self.proj)
        self.assertEqual(self.proj.base_path.read_text(encoding="utf-8"), before)


if __name__ == "__main__":
    unittest.main()
