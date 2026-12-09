import json
import unittest

from echo_lib import changes, history
from echo_lib.errors import EchoError
from echo_lib.project import Project, parent
from tests.helpers import make_repo, tags


class AreaTreeTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self)
        self.proj = Project(self.root)

    def add(self, *names):
        for n in names:
            changes.area_add(self.proj, n, "Some area.", events=False)

    @tags("fast")
    def test_child_needs_its_parent(self):
        with self.assertRaises(EchoError) as e:
            self.add("server.net")
        self.assertIn("'server'", str(e.exception))
        self.add("server", "server.net", "server.net.relay")
        areas = self.proj.areas()
        self.assertEqual(areas.children("server"), ["server.net"])
        self.assertEqual(areas.children("server.net"), ["server.net.relay"])
        self.assertEqual(areas.roots(), ["server"])
        self.assertEqual((parent("server.net.relay"), parent("server")), ("server.net", None))

    @tags("fast")
    def test_bad_names(self):
        self.add("a")
        for bad in ("a..b", ".a", "a.", "a.-b", "a.b c"):
            with self.assertRaises(EchoError, msg=bad):
                self.add(bad)
        with self.assertRaises(EchoError):
            changes.tag_add(self.proj, "x.y", "A tag.", events=False)

    @tags("fast")
    def test_remove_takes_the_subtree_deepest_first(self):
        self.add("a", "a.b", "a.b.c", "a2")
        changes.area_remove(self.proj, "a", events=False)
        self.assertEqual(self.proj.areas().active, ["a2"])
        self.assertEqual(self.proj.areas().removed, ["a", "a.b", "a.b.c"])
        events = history.events(self.proj)
        self.assertEqual([e["name"] for e in events if e["event"] == "area_marked_removed"], ["a.b.c", "a.b", "a"])

    @tags("fast")
    def test_orphans_are_roots(self):
        (self.root / "_echo/areas.txt").write_text("x.y Old area.\nz Zed.\n", encoding="utf-8")
        self.assertEqual(self.proj.areas().roots(), ["x.y", "z"])


if __name__ == "__main__":
    unittest.main()
