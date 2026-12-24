"""agents' core:import: the project's own agent skills into the local unit; a bundle's are not carried."""
import hashlib
import json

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

    def test_what_echo_1_wrote_into_the_agent_files_leaves_them(self):
        p = self.project(units=["agents"], local={"requires": {"agents": ">=1"}})
        line = "The echo index is printed; else run `python _echo/echo.py index`."
        launcher = "python -c \"g=...'_echo'/'echo.py';s.run([sys.executable,str(f[0]),'hook','session'])\""
        mine = {"matcher": "startup", "hooks": [{"type": "command", "command": "my-hook"}]}
        v1hook = {"matcher": "startup|resume|clear|compact", "hooks": [{"type": "command", "command": launcher}]}
        skill = b"---\nname: echo\n---\n"
        p.write("CLAUDE.md", f"# Mine\n\n{line}\n")
        p.write("AGENTS.md", f"{line}\n")
        p.write(".claude/settings.json", json.dumps({"hooks": {"SessionStart": [mine, v1hook]}, "model": "x"}))
        p.write(".codex/hooks.json", json.dumps({"hooks": {"SessionStart": [v1hook]}}))
        (p.root / ".claude/skills/echo").mkdir(parents=True)
        (p.root / ".claude/skills/echo/SKILL.md").write_bytes(skill)
        p.write(".claude/skills/mine/SKILL.md", "---\nname: mine\n---\n")
        v1 = p.echo1({}, installed={"file:claude-skills/echo/SKILL.md": hashlib.sha256(skill).hexdigest()[:16],
                                    "hook:SessionStart 'startup|resume|clear|compact' 'hook session'": "present",
                                    f"link:{line}": "present"})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((p.root / "CLAUDE.md").read_text(encoding="utf-8"), "# Mine\n")
        self.assertFalse((p.root / "AGENTS.md").exists())
        self.assertEqual(json.loads((p.root / ".claude/settings.json").read_text(encoding="utf-8")),
                         {"hooks": {"SessionStart": [mine]}, "model": "x"})
        self.assertEqual(json.loads((p.root / ".codex/hooks.json").read_text(encoding="utf-8")), {})
        self.assertFalse((p.root / ".claude/skills/echo").exists())
        self.assertTrue((p.root / ".claude/skills/mine/SKILL.md").is_file())
        self.assertEqual(p.run("sync").returncode, 0)
        self.assertIn("SessionStart", (p.root / ".codex/hooks.json").read_text(encoding="utf-8"))

    def test_echo_1_agent_files_leave_every_worktree(self):
        """Echo 1 copied its skills into each worktree (its slots): sync there refused them as not echo's."""
        p = self.project(units=["agents"], local={"requires": {"agents": ">=1"}})
        skill = b"---\nname: echo\n---\n"
        p.write(".claude/skills/kept/SKILL.md", "---\nname: kept\n---\n")
        p.git("add", "-f", ".claude/skills/kept/SKILL.md")
        p.git("commit", "-q", "-m", "a tracked copy")
        other = p.root.parent / f"{p.root.name}.slots" / "1"
        p.git("worktree", "add", "-q", "--detach", str(other), "HEAD")
        (other / ".claude/skills/echo").mkdir(parents=True)
        (other / ".claude/skills/echo/SKILL.md").write_bytes(skill)
        kept = (other / ".claude/skills/kept/SKILL.md").read_bytes()
        v1 = p.echo1({}, installed={"file:claude-skills/echo/SKILL.md": hashlib.sha256(skill).hexdigest()[:16],
                                    "file:claude-skills/kept/SKILL.md": hashlib.sha256(kept).hexdigest()[:16]})
        r = p.run("import", str(v1))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse((other / ".claude/skills/echo").exists())
        # git names a worktree by its real path; the temporary directory may be spelled otherwise (a Windows short name)
        self.assertIn(f"{other.resolve()}: .claude/skills/echo: echo 1's copy out", r.stdout)
        self.assertTrue((other / ".claude/skills/kept/SKILL.md").is_file())  # tracked there: follows its commit
