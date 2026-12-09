import unittest

from catalog_lib.knowledge import parse_md, render_md
from echo_lib.project import Project
from catalog_lib.validate import validate
from tests.helpers import make_repo, tags, write_md


class ValidateTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server"], tags=["tests", "dots", "!old"])
        self.proj = Project(self.root)

    @tags("fast")
    def test_parse_common_and_tags(self):
        p = write_md(self.root, "a.md", "# server\nRelay server.\n## tests\nUse EditMode.\n### dots\nNo structural changes.\n")
        kf = parse_md(p)
        self.assertEqual((kf.area, kf.common), ("server", "Relay server."))
        self.assertEqual([(s.tag, s.text) for s in kf.sections],
                         [("tests", "Use EditMode."), ("dots", "No structural changes.")])

    @tags("fast")
    def test_parse_crlf_bom(self):
        p = self.proj.knowledge_dir / "a.md"
        p.write_bytes("﻿server\r\nX\r\n## tests\r\nY\r\n".encode("utf-8"))
        kf = parse_md(p)
        self.assertEqual((kf.area, kf.common, kf.sections[0].tag, kf.sections[0].text), ("server", "X", "tests", "Y"))

    @tags("fast")
    def test_render_roundtrip(self):
        p = write_md(self.root, "a.md", "server\nC\n## tests\nT\n")
        self.assertEqual(render_md(parse_md(p)), "server\n\nC\n\n## tests\nT\n")

    @tags("fast")
    def test_empty_body_is_valid(self):
        write_md(self.root, "a.md", "server\n")
        self.assertEqual(validate(self.proj), [])

    @tags("fast")
    def test_errors(self):
        write_md(self.root, "a.md", "server\n## tests\nok\n## tests\nagain\n## nope\nx\n## old\ny\nпривет\n")
        errs = "\n".join(validate(self.proj))
        for frag in ["a.md:4", "a.md:6", "a.md:8", "a.md:10"]:
            self.assertIn(frag, errs)

    @tags("fast")
    def test_unknown_area(self):
        write_md(self.root, "a.md", "client\n")
        self.assertIn("a.md:1", validate(self.proj)[0])

    @tags("fast")
    def test_limits_merged_across_files(self):
        common, tag = "".join(f"c{i}\n" for i in range(60)), "".join(f"t{i}\n" for i in range(60))
        write_md(self.root, "a.md", "server\n" + common + "## tests\n" + tag)
        write_md(self.root, "b.md", "server\n" + common + "## tests\n" + tag + "x" * 501 + "\n")
        errs = "\n".join(validate(self.proj))
        self.assertIn("241 lines > 200", errs)
        self.assertIn("b.md:123: 501 chars > 500", errs)

    @tags("fast")
    def test_limits_exact_ok(self):
        write_md(self.root, "a.md", "server\n" + "c\n" * 100 + "## tests\n" + "t\n" * 99 + "t" * 500 + "\n")
        self.assertEqual(validate(self.proj), [])


if __name__ == "__main__":
    unittest.main()
