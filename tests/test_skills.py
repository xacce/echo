import unittest
from pathlib import Path

from catalog_lib import skills
from catalog_lib.base import build, prompt
from echo_lib.errors import EchoError
from catalog_lib.migrate import catalog_problems
from echo_lib.project import Project
from tests.helpers import make_repo, tags, write_md


def make_skill(root: Path, name: str, description: str = "Does things.", body: str = "Steps.\n") -> Path:
    d = root / "src" / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n{body}", encoding="utf-8")
    return d


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.root = make_repo(self, areas=["server"], tags=["code", "merge"])
        self.proj = Project(self.root)
        write_md(self.root, "server.md", "server\nServer code.\n\n## code\nShort rule.\n")
        build(self.proj)

    @tags("fast")
    def test_add_bind_and_prompt(self):
        long_body = "x" * 5000 + "\n"  # no size limit for skills
        self.assertEqual(skills.add(self.proj, make_skill(self.root, "tdd", body=long_body)), "tdd")
        skills.add(self.proj, make_skill(self.root, "review", "Reviews a diff."))
        self.assertTrue(skills.bind(self.proj, skills.Binding("tdd", "*", "code")))
        self.assertFalse(skills.bind(self.proj, skills.Binding("tdd", "*", "code")))
        skills.bind(self.proj, skills.Binding("review", "server", "merge"))
        out = prompt(self.proj, ["server"], ["code"])
        self.assertIn("Short rule.", out)
        self.assertIn("# skills\n", out)
        self.assertIn("- `_echo/skills/tdd/SKILL.md`: Does things.", out)
        self.assertNotIn("review", out)
        self.assertIn("review", prompt(self.proj, ["server"], ["merge"]))
        self.assertNotIn("review", prompt(self.proj, [], ["merge"]))
        self.assertEqual(skills.validate(self.proj), [])

    @tags("fast")
    def test_bind_errors(self):
        skills.add(self.proj, make_skill(self.root, "tdd"))
        for bd, part in ((skills.Binding("tdd"), "bind it to an area, a tag or both"),
                         (skills.Binding("nope", "*", "code"), "no _echo/skills/nope/SKILL.md"),
                         (skills.Binding("tdd", "*", "nope"), "unknown tag 'nope'"),
                         (skills.Binding("tdd", "nope", "code"), "unknown area 'nope'")):
            with self.assertRaises(EchoError) as cm:
                skills.bind(self.proj, bd)
            self.assertIn(part, str(cm.exception))

    @tags("fast")
    def test_add_needs_description(self):
        with self.assertRaises(EchoError):
            skills.add(self.proj, make_skill(self.root, "bare", description=""))
        self.assertEqual(skills.names(self.proj), [])

    @tags("fast")
    def test_remove_drops_bindings_and_core_check_sees_broken_ones(self):
        skills.add(self.proj, make_skill(self.root, "tdd"))
        skills.bind(self.proj, skills.Binding("tdd", "*", "code"))
        (self.root / "_echo/skills.txt").write_text("tdd * code\nghost * code\n", encoding="utf-8")
        self.assertIn("skill ghost: no _echo/skills/ghost/SKILL.md", catalog_problems(self.proj))
        skills.remove(self.proj, "tdd")
        self.assertEqual(skills.load(self.proj), [skills.Binding("ghost", "*", "code")])
        self.assertFalse((self.root / "_echo/skills/tdd").exists())


if __name__ == "__main__":
    unittest.main()
