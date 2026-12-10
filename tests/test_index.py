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
        self.assertEqual((self.root / "_echo/tags/code.json").read_text(encoding="utf-8"),
                         '{"description": "Writes code."}\n')
        tag_remove(self.proj, "code")
        self.assertEqual((self.root / "_echo/tags/code.json").read_text(encoding="utf-8"), '{"removed": true}\n')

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

    def test_index_is_printed_and_linked(self):
        install_catalog(self.root)
        tag_add(self.proj, "code", "Task writes code.")
        area_add(self.proj, "server", "Relay server.")
        self.assertFalse((self.root / "_echo/index.md").exists())  # printed, never a file to conflict over
        text = index.render(self.proj)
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
        (self.root / "AGENTS.md").write_text("no link\n", encoding="utf-8")
        (self.root / "_echo/tags/perf.json").write_text("{}\n", encoding="utf-8")
        (self.root / "CLAUDE.md").write_text(index.LINK + "\n", encoding="utf-8")
        errs = index.problems(self.proj)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("AGENTS.md: no link", errs[0])
        self.assertEqual(dictionary.problems(self.proj), ["tag 'perf' has no description: "
                                                          "run `python _echo/echo.py tag describe perf \"...\"`"])
        local.ensure_links(self.proj, [index.LINK])
        self.assertEqual(index.problems(self.proj), [])


class AnyAreaTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server"], tags=["code", "tests"])
        self.proj = Project(self.root)

    def test_tag_text_without_area(self):
        set_text(self.proj, "*", "code", "Work in a slot.")
        self.assertEqual((self.root / "_echo/knowledge/_all/code.md").read_text(encoding="utf-8"),
                         "*\n\n## code\nWork in a slot.\n")
        self.assertEqual(base.prompt(self.proj, [], ["code"]), "# any area\n\n## tag: code\nWork in a slot.\n")
        set_text(self.proj, "server", "tests", "Use EditMode.")
        self.assertEqual(base.prompt(self.proj, ["server"], ["code", "tests"]),
                         "# any area\n\n## tag: code\nWork in a slot.\n\n# area: server\n\n## tag: tests\nUse EditMode.\n")
        s = stats(self.proj)
        self.assertEqual([(x["area"], x["tag"], x["hits"]) for x in s["sections"]], [("server", "tests", 1), ("*", "code", 2)])
        self.assertEqual(s["missing"], [])

    def test_any_area_common_text_goes_to_every_prompt(self):
        set_text(self.proj, "*", None, "Rule for every task.")
        self.assertEqual((self.root / "_echo/knowledge/_all/_common.md").read_text(encoding="utf-8"),
                         "*\n\nRule for every task.\n")
        self.assertEqual(base.prompt(self.proj, [], ["tests"]), "# any area\nRule for every task.\n")
        self.assertEqual(base.prompt(self.proj, ["server"], []),
                         "# any area\nRule for every task.\n\n# area: server\n")
        set_text(self.proj, "*", "code", "Work in a slot.")
        self.assertEqual(base.prompt(self.proj, ["server"], ["code"]),
                         "# any area\nRule for every task.\n\n## tag: code\nWork in a slot.\n\n# area: server\n")
        s = stats(self.proj)
        self.assertEqual([(x["area"], x["tag"], x["hits"]) for x in s["sections"]],
                         [("*", "code", 1), ("*", None, 3)])

    def test_any_area_rules(self):
        with self.assertRaises(EchoError):
            base.prompt(self.proj, [], [])
        with self.assertRaises(EchoError):
            base.prompt(self.proj, ["*"], ["code"])


if __name__ == "__main__":
    unittest.main()
