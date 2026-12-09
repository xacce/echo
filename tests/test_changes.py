import json
import unittest

from catalog_lib.base import prompt
from catalog_lib.changes import area_add, area_remove, new_file, set_text, tag_add, tag_remove, unset_text
from echo_lib import history
from echo_lib.errors import EchoError
from echo_lib.project import Project
from catalog_lib.validate import validate
from tests.helpers import make_repo, tags, write_md


class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server", "client"], tags=["tests", "dots"])
        self.proj = Project(self.root)

    def events(self):
        return history.events(self.proj)

    def snapshot(self):
        return {p.name: p.read_text(encoding="utf-8") for p in self.proj.knowledge_dir.rglob("*.md")}

    @tags("fast")
    def test_set_replaces_in_its_file_only_and_logs_old(self):
        write_md(self.root, "a.md", "server\n## tests\nA\n")
        write_md(self.root, "server.md", "server\n## tests\nB\n")
        set_text(self.proj, "server", "tests", "C", ref="r1")
        self.assertEqual(prompt(self.proj, ["server"], ["tests"]), "# area: server\n\n## tag: tests\nA\n\nC\n")
        ev = self.events()[-1]
        self.assertEqual((ev["event"], ev["old"], ev["new"], ev["ref"], ev["path"]),
                         ("set", "B", "C", "r1", "_echo/knowledge/server/tests.md"))
        self.assertFalse((self.proj.knowledge_dir / "server.md").exists())  # the section left the area's old file
        self.assertEqual(len(ev["sha"]), 40)

    @tags("fast")
    def test_set_any_area_keeps_other_files(self):
        bundle = write_md(self.root, "bundle.md", "*\n\n## tests\n" + "B" * 400 + "\n")
        set_text(self.proj, "*", "tests", "P" * 400)
        self.assertIn("B" * 400, bundle.read_text(encoding="utf-8"))  # texts of * from other files stay
        self.assertEqual(prompt(self.proj, [], ["tests"]), f"# any area\n\n## tag: tests\n{'P' * 400}\n\n{'B' * 400}\n")
        self.assertEqual(self.events()[-1]["old"], "")
        unset_text(self.proj, "*", "tests")
        self.assertIn("B" * 400, bundle.read_text(encoding="utf-8"))
        self.assertEqual(validate(self.proj), [])

    @tags("fast")
    def test_set_over_limit_changes_nothing(self):
        write_md(self.root, "a.md", "server\n## tests\nA\n")
        before, hist = self.snapshot(), len(self.events())
        for bad in ["t" * 501, "t\n" * 201, "кириллица"]:
            with self.assertRaises(EchoError):
                set_text(self.proj, "server", "tests", bad)
        with self.assertRaises(EchoError):
            set_text(self.proj, "server", None, "c\n" * 201)
        with self.assertRaises(EchoError):
            set_text(self.proj, "server", "nope", "x")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.events()), hist)

    @tags("fast")
    def test_set_primary_file_of_other_area_fails(self):
        write_md(self.root, "server.md", "client\nCLIENT COMMON\n")
        before, hist = self.snapshot(), len(self.events())
        for tag in (None, "tests"):
            with self.assertRaises(EchoError):
                set_text(self.proj, "server", tag, "x", file="server.md")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.events()), hist)

    @tags("fast")
    def test_set_header_like_text_fails(self):
        write_md(self.root, "a.md", "server\n## tests\nA\n")
        before, hist = self.snapshot(), len(self.events())
        for tag, text in [("tests", "a\n## dots\nb"), ("tests", "a\n## zzz\nb"), (None, "x\n# tests\ny")]:
            with self.assertRaises(EchoError):
                set_text(self.proj, "server", tag, text)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.events()), hist)

    @tags("fast")
    def test_set_common(self):
        set_text(self.proj, "server", None, "Relay.")
        self.assertTrue(prompt(self.proj, ["server"], []).startswith("# area: server\nRelay."))

    @tags("fast")
    def test_set_rebuilds_base(self):
        set_text(self.proj, "server", "tests", "X")
        self.assertIn("X", self.proj.base_path.read_text(encoding="utf-8"))

    @tags("fast")
    def test_unset(self):
        write_md(self.root, "server.md", "server\n## tests\nA\n## dots\nD\n")
        unset_text(self.proj, "server", "tests", ref="r2")
        self.assertEqual(prompt(self.proj, ["server"], ["tests", "dots"]), "# area: server\n\n## tag: dots\nD\n")
        ev = self.events()[-1]
        self.assertEqual((ev["event"], ev["old"], ev["ref"]), ("unset", "A", "r2"))
        with self.assertRaises(EchoError):
            unset_text(self.proj, "server", "tests")

    @tags("fast")
    def test_area_remove_logs_content_and_deletes_files(self):
        write_md(self.root, "a.md", "server\nX\n")
        area_remove(self.proj, "server")
        self.assertFalse((self.proj.knowledge_dir / "a.md").exists())
        self.assertIn("server", self.proj.areas().removed)
        ev = [e for e in self.events() if e["event"] == "area_removed"][0]
        self.assertEqual(ev["content"], "server\nX\n")
        with self.assertRaises(EchoError):
            prompt(self.proj, ["server"], [])

    @tags("fast")
    def test_tag_remove_strips_sections_everywhere(self):
        write_md(self.root, "a.md", "server\n## tests\nA\n## dots\nD\n")
        write_md(self.root, "c.md", "client\n## tests\nB\n")
        tag_remove(self.proj, "tests")
        self.assertEqual(validate(self.proj), [])
        self.assertNotIn("tests", (self.proj.knowledge_dir / "a.md").read_text(encoding="utf-8"))
        removed = [e for e in self.events() if e["event"] == "tag_removed"]
        self.assertEqual(sorted(e["text"] for e in removed), ["A", "B"])

    @tags("fast")
    def test_area_and_tag_add(self):
        area_add(self.proj, "editor", "Editor tools.", ref="q1")
        tag_add(self.proj, "perf", "Performance work.")
        self.assertTrue(self.proj.areas().is_active("editor"))
        self.assertTrue(self.proj.tags().is_active("perf"))
        self.assertEqual([e["event"] for e in self.events()], ["area_added", "tag_added"])
        with self.assertRaises(EchoError):
            area_add(self.proj, "редактор", "x")
        with self.assertRaises(EchoError):
            area_add(self.proj, "editor", "x")

    @tags("fast")
    def test_new_file_exists_fails(self):
        [p] = new_file(self.proj, "server", ["tests"])
        self.assertEqual(p, self.proj.knowledge_dir / "server" / "tests.md")
        self.assertEqual(p.read_text(encoding="utf-8"), "server\n\n## tests\n")
        with self.assertRaises(EchoError):
            new_file(self.proj, "server", ["tests"])
        [c] = new_file(self.proj, "server", [])
        self.assertEqual(c, self.proj.knowledge_dir / "server" / "_common.md")
        [f] = new_file(self.proj, "server", ["tests", "dots"], file="all.md")
        self.assertEqual(f.read_text(encoding="utf-8"), "server\n\n## tests\n\n## dots\n")
        with self.assertRaises(EchoError):
            new_file(self.proj, "client", ["nope"])


if __name__ == "__main__":
    unittest.main()
