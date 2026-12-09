import json
import unittest

from catalog_lib import changes, index, limits
from catalog_lib.base import prompt
from catalog_lib.migrate import report
from catalog_lib.validate import validate
from echo_lib.errors import EchoError
from echo_lib.project import Project
from tests.helpers import make_repo, tags, write_md


def lines(n: int, word: str = "x") -> str:
    return "\n".join(f"{word} {i}" for i in range(n))


class LimitTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server"], tags=["code", "tests"])
        self.proj = Project(self.root)

    @tags("fast")
    def test_200_served_lines(self):
        changes.set_text(self.proj, "server", "code", lines(200))
        with self.assertRaises(EchoError) as e:
            changes.set_text(self.proj, "server", "tests", lines(201))
        self.assertIn("needs the user's decision", str(e.exception))

    @tags("fast")
    def test_common_and_tag_share_the_budget(self):
        changes.set_text(self.proj, "server", None, lines(150))
        changes.set_text(self.proj, "server", "code", lines(50))
        with self.assertRaises(EchoError) as e:
            changes.set_text(self.proj, "server", "tests", lines(60))
        self.assertIn("server", str(e.exception))
        self.assertIn("tests", str(e.exception))

    @tags("fast")
    def test_blank_lines_do_not_count_long_lines_do(self):
        changes.set_text(self.proj, "server", "code", "\n\n".join(lines(200).split("\n")))
        with self.assertRaises(EchoError):
            changes.set_text(self.proj, "server", "tests", "y" * (limits.WIDTH + 1))
        changes.set_text(self.proj, "server", "tests", "y" * limits.WIDTH)

    @tags("fast")
    def test_hand_edit_over_the_limit_fails_validate(self):
        write_md(self.root, "a.md", "server\n## code\n" + lines(120) + "\n")
        write_md(self.root, "b.md", "server\n## code\n" + lines(120) + "\n")
        errs = validate(self.proj)
        self.assertEqual(len(errs), 1, errs)
        self.assertIn("240 lines > 200", errs[0])


class AuthorTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server"], tags=["code"])
        self.proj = Project(self.root)

    @tags("fast")
    def test_files_of_one_area_are_served_together(self):
        changes.set_text(self.proj, "server", "code", "Project rule.")
        changes.set_text(self.proj, "server", "code", "Team rule.", file="team.md")
        self.assertEqual(prompt(self.proj, ["server"], ["code"], count=False),
                         "# area: server\n\n## tag: code\nProject rule.\n\nTeam rule.\n")
        changes.set_text(self.proj, "server", "code", "New rule.")
        self.assertIn("Team rule.", (self.root / "_echo/knowledge/team.md").read_text(encoding="utf-8"))
        changes.unset_text(self.proj, "server", "code", file="team.md")
        self.assertEqual(prompt(self.proj, ["server"], ["code"], count=False),
                         "# area: server\n\n## tag: code\nNew rule.\n")

    @tags("fast")
    def test_set_leaves_bundle_files_alone(self):
        bundle = write_md(self.root, "tests.md", "server\n## code\nBundle rule.\n")
        (self.root / "_echo/bundles.json").write_text(
            json.dumps({"tests": {"version": "1", "includes": [], "items": {"file:knowledge/tests.md": "x"}}}),
            encoding="utf-8")
        changes.set_text(self.proj, "server", "code", "Project rule.")
        self.assertEqual(bundle.read_text(encoding="utf-8"), "server\n## code\nBundle rule.\n")
        self.assertIn("Bundle rule.", prompt(self.proj, ["server"], ["code"], count=False))
        with self.assertRaises(EchoError):
            changes.set_text(self.proj, "server", "code", "Mine.", file="tests.md")
        with self.assertRaises(EchoError):
            changes.unset_text(self.proj, "server", "code", file="tests.md")

    @tags("fast")
    def test_file_of_another_area_is_refused(self):
        changes.set_text(self.proj, "server", "code", "Rule.")
        (self.root / "_echo/areas.txt").write_text("server S.\nclient C.\n", encoding="utf-8")
        with self.assertRaises(EchoError):
            changes.set_text(self.proj, "client", "code", "Rule.", file="server/code.md")


class WalkDownTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, tags=["code"])
        self.proj = Project(self.root)
        for name, desc in (("server", "Server."), ("server.net", "Net."), ("server.db", "Database."),
                           ("server.net.relay", "Relay.")):
            changes.area_add(self.proj, name, desc)

    @tags("fast")
    def test_index_lists_roots(self):
        text = index.render(self.proj)
        self.assertIn("- `server`: Server.\n", text)
        self.assertNotIn("server.net", text)
        self.assertIn("children", text)

    @tags("fast")
    def test_prompt_lists_children(self):
        changes.set_text(self.proj, "server", "code", "Server rule.")
        self.assertEqual(prompt(self.proj, ["server"], ["code"], count=False),
                         "# area: server\n\n## tag: code\nServer rule.\n\nchildren:\n"
                         "- `server.db`: Database.\n- `server.net`: Net.\n")  # by name: no file holds an order
        self.assertEqual(prompt(self.proj, ["server.net.relay"], ["code"], count=False), "# area: server.net.relay\n")

    @tags("medium")
    def test_remove_drops_the_knowledge_of_the_subtree(self):
        changes.set_text(self.proj, "server.net.relay", "code", "Relay rule.")
        changes.area_remove(self.proj, "server")
        self.assertEqual(list((self.root / "_echo/knowledge").rglob("*")), [])
        self.assertEqual(self.proj.areas().active, [])

    @tags("fast")
    def test_remove_drops_the_knowledge_of_every_level(self):
        changes.set_text(self.proj, "server", "code", "Server rule.")
        changes.set_text(self.proj, "server.net", "code", "Net rule.")
        changes.set_text(self.proj, "server.db", "code", "Db rule.")
        changes.area_remove(self.proj, "server.net")
        knowledge = self.root / "_echo/knowledge"
        self.assertEqual(sorted(p.relative_to(knowledge).as_posix() for p in knowledge.rglob("*.md")),
                         ["server.db/code.md", "server/code.md"])
        changes.area_remove(self.proj, "server")
        self.assertEqual(list(knowledge.rglob("*")), [])

    @tags("fast")
    def test_orphan_is_a_root_and_migrate_lists_it(self):
        (self.root / "_echo/areas.txt").write_text("legacy.part Old area.\n", encoding="utf-8")

        self.assertIn("- `legacy.part`: Old area.\n", index.render(self.proj))
        self.assertTrue(any("legacy.part" in p and "'legacy'" in p for p in report(self.proj)))


if __name__ == "__main__":
    unittest.main()
