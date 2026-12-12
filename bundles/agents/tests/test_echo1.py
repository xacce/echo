"""agents' core:import: the project's own agent skills into the local unit; a bundle's are not carried."""
import hashlib

from echo.testkit import TestCase


class Echo1Test(TestCase):
    def test_own_skills_come_over_and_installed_ones_stay(self):
        p = self.project(units=["agents"], local={"requires": {"agents": ">=1"}})
        theirs = b"---\nname: theirs\n---\n"
        v1 = p.echo1({"claude-skills/mine/SKILL.md": "---\nname: mine\n---\nbody\n",
                      "claude-skills/mine/ref.md": "more\n", "claude-skills/theirs/SKILL.md": theirs},
                     installed={"file:claude-skills/theirs/SKILL.md": hashlib.sha256(theirs).hexdigest()[:16]})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        skills = p.root / "_echo" / "local" / "skills"
        self.assertEqual(sorted(x.name for x in skills.iterdir()), ["mine"])
        self.assertEqual((skills / "mine" / "ref.md").read_text(encoding="utf-8"), "more\n")
        self.assertNotIn("not carried", r.stdout)
