import importlib.util
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from catalog_lib import index
from echo_lib import bundles, local
from echo_lib.errors import EchoError
from echo_lib.install import install
from echo_lib.project import Project
from tests.helpers import git, make_git_dir

SOURCE = Path(__file__).resolve().parent.parent
SESSION = "python _echo/echo.py hook session"
PROMPT = "python _echo/echo.py hook prompt"
MINE = {"permissions": {"allow": ["Bash(ls)"]},
        "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "echo mine"}]}]}}


def read(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def commands(data: dict, event: str) -> list[str]:
    return [h["command"] for g in data.get("hooks", {}).get(event, []) for h in g["hooks"]]


def echo(root: Path, *args: str, job: str | None = None, stdin: dict | None = None) -> str:
    env = {k: v for k, v in os.environ.items() if k != "ECHO_AGENT_JOB"} | ({"ECHO_AGENT_JOB": job} if job else {})
    r = subprocess.run([sys.executable, str(root / "_echo/echo.py"), *args], cwd=root, capture_output=True,
                       text=True, encoding="utf-8", env=env, input=json.dumps(stdin or {}))
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


class HookPlacementTests(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        (self.root / ".claude").mkdir()
        (self.root / ".claude/settings.json").write_text(json.dumps(MINE, indent=2), encoding="utf-8")
        install(SOURCE, self.root, ["catalog"])
        self.proj = Project(self.root)

    def test_install_adds_echo_hooks_next_to_the_users(self):
        claude = read(self.root / ".claude/settings.json")
        self.assertEqual(claude["permissions"], MINE["permissions"])
        self.assertEqual(commands(claude, "SessionStart"), ["echo mine", SESSION])
        self.assertEqual(claude["hooks"]["SessionStart"][1]["matcher"], "startup|resume|clear|compact")
        self.assertEqual(commands(claude, "UserPromptSubmit"), [PROMPT])
        self.assertNotIn("matcher", claude["hooks"]["UserPromptSubmit"][0])
        codex = read(self.root / ".codex/hooks.json")
        self.assertEqual((commands(codex, "SessionStart"), commands(codex, "UserPromptSubmit")), ([SESSION], [PROMPT]))
        self.assertEqual(bundles.upgrade(self.proj, SOURCE / "bundles"), ["everything is up to date"])
        bundles.upgrade(self.proj, SOURCE / "bundles", ["catalog"])
        local.ensure_hooks(self.proj)
        for name in local.HOOK_FILES:  # one copy each, however often echo places them
            data = read(self.root / name)
            self.assertEqual(commands(data, "SessionStart").count(SESSION), 1, name)
            self.assertEqual(commands(data, "UserPromptSubmit"), [PROMPT], name)
        self.assertEqual(commands(read(self.root / ".claude/settings.json"), "SessionStart"), ["echo mine", SESSION])

    def test_upgrade_puts_back_a_hook_the_file_lost_and_remove_takes_only_ours(self):
        (self.root / ".codex/hooks.json").unlink()
        rec = bundles.load_record(self.proj)
        rec["catalog"]["version"] = "0"
        (self.proj.bundles_path).write_text(json.dumps(rec), encoding="utf-8")
        with self.assertRaises(bundles.BundleConflict) as cm:  # the project took echo's hook out: the user decides
            bundles.upgrade(self.proj, SOURCE / "bundles")
        self.assertIn("hook:SessionStart", str(cm.exception))
        bundles.upgrade(self.proj, SOURCE / "bundles", mode="take")
        self.assertEqual(commands(read(self.root / ".codex/hooks.json"), "SessionStart"), [SESSION])

        mine = read(self.root / ".claude/settings.json")
        mine["hooks"]["UserPromptSubmit"].append({"hooks": [{"type": "command", "command": "echo also mine"}]})
        (self.root / ".claude/settings.json").write_text(json.dumps(mine), encoding="utf-8")
        bundles.remove(self.proj, "catalog")
        claude = read(self.root / ".claude/settings.json")
        self.assertEqual(claude["permissions"], MINE["permissions"])
        self.assertEqual(claude["hooks"], {**MINE["hooks"], "UserPromptSubmit": [
            {"hooks": [{"type": "command", "command": "echo also mine"}]}]})
        self.assertFalse((self.root / ".codex").exists())  # echo made it for its hooks only

    def test_broken_settings_are_not_overwritten(self):
        (self.root / ".claude/settings.json").write_text("{ not json", encoding="utf-8")
        with self.assertRaises(EchoError) as cm:
            local.ensure_hooks(self.proj)
        self.assertIn("settings.json", str(cm.exception))
        self.assertEqual((self.root / ".claude/settings.json").read_text(encoding="utf-8"), "{ not json")

    def test_hook_command_prints_by_job(self):
        for source in ("startup", "resume", "clear", "compact"):  # what the agent sends on stdin
            self.assertEqual(echo(self.root, "hook", "session", stdin={"hook_event_name": "SessionStart",
                                                                       "source": source}), index.render(self.proj))
        self.assertEqual(echo(self.root, "hook", "session", job="task"), index.render(self.proj))
        line = echo(self.root, "hook", "prompt", stdin={"hook_event_name": "UserPromptSubmit", "prompt": "fix x"})
        self.assertEqual(line, index.PROMPT_LINE)
        self.assertEqual(len(line.splitlines()), 1)
        self.assertEqual(echo(self.root, "hook", "session", job="tool"), "")
        self.assertEqual(echo(self.root, "hook", "prompt", job="tool"), "")

    def test_validate_rejects_a_bad_hook(self):
        b = bundles.catalog(SOURCE / "bundles")["catalog"]
        b.hooks = [["SessionStart", "x"], ["", "", "cmd"]]
        with mock.patch.object(bundles, "catalog", return_value={"catalog": b}):
            errs = bundles.validate(SOURCE / "bundles")
        self.assertEqual(sum("expected [EVENT, MATCHER, COMMAND]" in e for e in errs), 2, errs)


class PrivateHookTests(unittest.TestCase):
    def test_private_hooks_stay_out_of_git_and_unshare_takes_the_shared_ones(self):
        root = make_git_dir(self)
        install(SOURCE, root, ["catalog"])
        git(root, "add", "-A")
        git(root, "commit", "-q", "--no-verify", "-m", "shared echo")
        out = install(SOURCE, root, private=True)
        self.assertIn("removed the echo hook from .claude/settings.json", out)
        self.assertIn("removed the echo hook from .codex/hooks.json", out)
        self.assertFalse((root / ".claude/settings.json").exists())
        self.assertEqual(commands(read(root / ".claude/settings.local.json"), "SessionStart"), [SESSION])
        self.assertEqual(commands(read(root / ".codex/hooks.json"), "SessionStart"), [SESSION])
        status = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertIn("D  .codex/hooks.json", status)  # the shared file goes; the local one is ignored
        self.assertIn("D  .claude/settings.json", status)
        self.assertNotIn("settings.local.json", status)

    def test_private_mode_leaves_a_tracked_codex_file_alone(self):
        root = make_git_dir(self)
        (root / ".codex").mkdir()
        (root / ".codex/hooks.json").write_text('{"hooks": {}}\n', encoding="utf-8")
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "team codex")
        install(SOURCE, root, ["catalog"], private=True)
        self.assertEqual((root / ".codex/hooks.json").read_text(encoding="utf-8"), '{"hooks": {}}\n')
        self.assertEqual(commands(read(root / ".claude/settings.local.json"), "UserPromptSubmit"), [PROMPT])
        self.assertEqual(bundles.upgrade(Project(root), SOURCE / "bundles"), ["everything is up to date"])


class AgentJobTests(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        install(SOURCE, self.root, ["catalog", "agents"])
        spec = importlib.util.spec_from_file_location(f"agents_{id(self)}", self.root / "_echo/scripts/agents.py")
        self.agents = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.agents)
        self.prompt = self.root / "p.md"
        self.prompt.write_text("PROMPT", encoding="utf-8")

    def job(self, **kw) -> dict:
        return {"backend": "claude", "model": "m", "prompt_file": str(self.prompt), "cwd": str(self.root), **kw}

    def test_job_kind(self):
        a = self.agents
        self.assertEqual(a.job_kind(self.job()), "tool")
        self.assertEqual(a.job_kind(self.job(job="task")), "task")
        self.assertEqual(a.job_kind(self.job(job="task", tools=False)), "tool")
        with self.assertRaises(ValueError):
            a.job_kind(self.job(job="chat"))

    def test_agent_gets_its_job_in_the_environment(self):
        agent = self.root / "agent.py"
        agent.write_text("import os, sys\nsys.stdin.read()\nprint(os.environ['ECHO_AGENT_JOB'])\n", encoding="utf-8")
        for kind, want in ((None, "tool"), ("task", "task")):
            log = self.root / f"{kind}.log"
            job = self.job(backend="script", model=str(agent), log=str(log), env={"ECHO_AGENT_JOB": "wrong"},
                           **({"job": kind} if kind else {}))
            self.assertEqual(self.agents.call(job)["code"], 0)
            self.assertEqual(log.read_text(encoding="utf-8").strip(), want)

    def test_codex_task_trusts_the_project_hooks(self):
        argv, stdin = self.agents.command(self.job(backend="codex", job="task"))
        self.assertIn("--dangerously-bypass-hook-trust", argv)
        self.assertEqual(stdin, "PROMPT\n")  # codex has a hook: the index comes from it, not twice
        argv, _ = self.agents.command(self.job(backend="codex"))
        self.assertNotIn("--dangerously-bypass-hook-trust", argv)

    def test_opencode_task_gets_the_index_on_top(self):
        argv, _ = self.agents.command(self.job(backend="opencode", job="task", log=str(self.root / "1.log")))
        text = Path(argv[argv.index("-f") + 1]).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# echo: project knowledge"), text[:80])
        self.assertIn("PROMPT", text)
        argv, _ = self.agents.command(self.job(backend="opencode", log=str(self.root / "2.log")))
        self.assertEqual(argv[argv.index("-f") + 1], str(self.prompt))
        _, stdin = self.agents.command(self.job(job="task"))  # claude: its own hook brings the index
        self.assertEqual(stdin, "PROMPT\n")
