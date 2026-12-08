import unittest

from catalog_lib import base, index
from catalog_lib.changes import area_add, describe, set_text, tag_add, tag_remove
from echo_lib import changes as dictionary, local
from echo_lib.errors import EchoError
from echo_lib.project import Project
from catalog_lib.stats import stats
from tests.helpers import install_catalog, make_repo, write_md


class DescriptionTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.proj = Project(self.root)

    def test_description_roundtrip_and_describe(self):
        tag_add(self.proj, "code", "Task writes   or changes code.")
        self.assertEqual(self.proj.tags().description("code"), "Task writes or changes code.")
        describe(self.proj, "tag", "code", "Writes code.")
        self.assertEqual((self.root / "_echo/tags.txt").read_text(encoding="utf-8"), "code Writes code.\n")
        tag_remove(self.proj, "code")
        self.assertEqual((self.root / "_echo/tags.txt").read_text(encoding="utf-8"), "!code\n")

    def test_description_rules(self):
        for bad in ("", "   ", "x" * 51, "описание"):
            with self.assertRaises(EchoError, msg=bad):
                tag_add(self.proj, "code", bad)
        tag_add(self.proj, "code", "x" * 50)
        with self.assertRaises(EchoError):
            describe(self.proj, "area", "nope", "Something.")

    def test_old_dictionary_without_descriptions_still_loads(self):
        (self.root / "_echo/tags.txt").write_text("code\n!old\n", encoding="utf-8")
        tags = self.proj.tags()
        self.assertEqual((tags.active, tags.removed, tags.description("code")), (["code"], ["old"], ""))


class IndexTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.proj = Project(self.root)

    def test_dictionary_changes_write_index_and_links(self):
        install_catalog(self.root)
        tag_add(self.proj, "code", "Task writes code.")
        area_add(self.proj, "server", "Relay server.")
        text = (self.root / "_echo/index.md").read_text(encoding="utf-8")
        self.assertIn("## Tags\n\n- `code`: Task writes code.\n", text)
        self.assertIn("## Areas\n\n- `server`: Relay server.\n", text)
        for name in local.AGENT_FILES:
            self.assertEqual((self.root / name).read_text(encoding="utf-8"), index.LINK + "\n")
        self.assertEqual(index.problems(self.proj), [])

    def test_links_appended_once_keeping_content(self):
        (self.root / "CLAUDE.md").write_bytes(b"# Rules\r\nBe nice.")
        local.ensure_links(self.proj, [index.LINK])
        local.ensure_links(self.proj, [index.LINK])
        self.assertEqual((self.root / "CLAUDE.md").read_bytes(), b"# Rules\r\nBe nice.\n\n" + index.LINK.encode() + b"\n")

    def test_problems(self):
        tag_add(self.proj, "code", "Task writes code.")
        (self.root / "_echo/index.md").write_text("edited by hand\n", encoding="utf-8")
        (self.root / "AGENTS.md").write_text("no link\n", encoding="utf-8")
        with (self.root / "_echo/tags.txt").open("a", encoding="utf-8") as f:
            f.write("perf\n")
        (self.root / "CLAUDE.md").write_text(index.LINK + "\n", encoding="utf-8")
        errs = index.problems(self.proj)
        self.assertEqual(len(errs), 2, errs)
        self.assertIn("_echo/index.md is out of date", errs[0])
        self.assertIn("AGENTS.md: no link", errs[1])
        self.assertEqual(dictionary.problems(self.proj), ["tag 'perf' has no description: "
                                                          "run `python _echo/echo.py tag describe perf \"...\"`"])
        index.write(self.proj)
        self.assertEqual(len(index.problems(self.proj)), 1)


class AnyAreaTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server"], tags=["code", "tests"])
        self.proj = Project(self.root)

    def test_tag_text_without_area(self):
        set_text(self.proj, "*", "code", "Work in a slot.")
        self.assertEqual((self.root / "_echo/knowledge/_all.md").read_text(encoding="utf-8"), "*\n\n## code\nWork in a slot.\n")
        self.assertEqual(base.prompt(self.proj, [], ["code"]), "# any area\n\n## tag: code\nWork in a slot.\n")
        set_text(self.proj, "server", "tests", "Use EditMode.")
        self.assertEqual(base.prompt(self.proj, ["server"], ["code", "tests"]),
                         "# any area\n\n## tag: code\nWork in a slot.\n\n# area: server\n\n## tag: tests\nUse EditMode.\n")
        s = stats(self.proj)
        self.assertEqual([(x["area"], x["tag"], x["hits"]) for x in s["sections"]], [("server", "tests", 1), ("*", "code", 2)])
        self.assertEqual(s["missing"], [])

    def test_any_area_rules(self):
        with self.assertRaises(EchoError):
            set_text(self.proj, "*", None, "common text")
        with self.assertRaises(EchoError):
            base.prompt(self.proj, [], [])
        with self.assertRaises(EchoError):
            base.prompt(self.proj, ["*"], ["code"])
        write_md(self.root, "x.md", "*\ncommon\n")
        with self.assertRaises(EchoError):
            base.build(self.proj)


if __name__ == "__main__":
    unittest.main()
