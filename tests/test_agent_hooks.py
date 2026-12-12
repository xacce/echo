import importlib.util
import json
import os
import shlex
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from catalog_lib import index
from echo_lib import bundles, local, triggers, versions
from echo_lib.errors import EchoError
from echo_lib.install import install
from echo_lib.project import Project
from tests.helpers import git, make_git_dir, tags

SOURCE = Path(__file__).resolve().parent.parent
SESSION = local.hook_command("hook session")
MINE = {"permissions": {"allow": ["Bash(ls)"]},
        "hooks": {"SessionStart": [{"matcher": "startup", "hooks": [{"type": "command", "command": "echo mine"}]}]}}


def see_bundles(case: unittest.TestCase, proj: Project) -> None:
    """The bundle state is seen, as after the first echo command: the agent's hook starts no detached
    `trigger check`, which would outlive the test and hold its folder."""
    case.assertEqual(triggers.fire_if_bundles_changed(proj), [])


def read(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8-sig"))


def commands(data: dict, event: str) -> list[str]:
    return [h["command"] for g in data.get("hooks", {}).get(event, []) for h in g["hooks"]]


def env_for(job: str | None = None, **extra: str) -> dict:
    drop = ("ECHO_AGENT_JOB", "ECHO_AGENT_INDEX", "CLAUDE_PROJECT_DIR")
    return {k: v for k, v in os.environ.items() if k not in drop} | ({"ECHO_AGENT_JOB": job} if job else {}) | extra


def shell(command: str, cwd: Path, stdin: dict | None = None, **env: str) -> subprocess.CompletedProcess:
    """The hook as the agent runs it: through the shell, in `cwd`."""
    return subprocess.run(command, shell=True, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          env=env_for(**env), input=json.dumps(stdin or {}))


def echo(root: Path, *args: str, job: str | None = None, stdin: dict | None = None, **extra: str) -> str:
    r = subprocess.run([sys.executable, str(root / "_echo/echo.py"), *args], cwd=root, capture_output=True,
                       text=True, encoding="utf-8", env=env_for(job, **extra), input=json.dumps(stdin or {}))
    assert r.returncode == 0, r.stdout + r.stderr
    return r.stdout


class HookPlacementTests(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        (self.root / ".claude").mkdir()
        (self.root / ".codex").mkdir()
        (self.root / ".claude/settings.json").write_text(json.dumps(MINE, indent=2), encoding="utf-8")
        install(SOURCE, self.root, ["catalog"])
        self.proj = Project(self.root)

    def test_install_adds_echo_hooks_next_to_the_users(self):
        claude = read(self.root / ".claude/settings.json")
        self.assertEqual(claude["permissions"], MINE["permissions"])
        self.assertEqual(commands(claude, "SessionStart"), ["echo mine", SESSION])
        self.assertEqual(claude["hooks"]["SessionStart"][1]["matcher"], "startup|resume|clear|compact")
        self.assertNotIn("UserPromptSubmit", claude["hooks"])  # the per-prompt hook is gone for good
        codex = read(self.root / ".codex/hooks.json")
        self.assertEqual(commands(codex, "SessionStart"), [SESSION])
        self.assertNotIn("UserPromptSubmit", codex["hooks"])
        self.assertEqual(bundles.upgrade(self.proj, SOURCE / "bundles"), ["everything is up to date"])
        bundles.upgrade(self.proj, SOURCE / "bundles", ["catalog"])
        local.ensure_hooks(self.proj)
        for name in local.HOOK_FILES:  # one copy each, however often echo places them
            data = read(self.root / name)
            self.assertEqual(commands(data, "SessionStart").count(SESSION), 1, name)
            self.assertNotIn("UserPromptSubmit", data.get("hooks", {}), name)
        self.assertEqual(commands(read(self.root / ".claude/settings.json"), "SessionStart"), ["echo mine", SESSION])

    @tags("disk-mid")
    def test_upgrade_removes_the_prompt_hook_and_keeps_session_and_foreign(self):
        # a project still on the old catalog: echo's SessionStart and UserPromptSubmit hooks, plus the project's own.
        prompt = local.hook_command("hook prompt")
        for name in local.HOOK_FILES:
            data = read(self.root / name)
            data["hooks"]["UserPromptSubmit"] = [
                {"hooks": [{"type": "command", "command": prompt}]},          # echo's per-prompt hook
                {"hooks": [{"type": "command", "command": "echo my prompt"}]},  # the project's own, same event
            ]
            data["hooks"]["PreToolUse"] = [{"hooks": [{"type": "command", "command": "echo foreign"}]}]
            # a Windows team's file: BOM and CRLF, kept through the upgrade
            raw = b"\xef\xbb\xbf" + json.dumps(data, indent=2).replace("\n", "\r\n").encode("utf-8")
            (self.root / name).write_bytes(raw)
        rec = bundles.load_record(self.proj)
        rec["catalog"]["version"] = "8"
        rec["catalog"]["items"][f"hook:{shlex.join(['UserPromptSubmit', '', 'hook prompt'])}"] = "present"
        (self.proj.bundles_path).write_text(json.dumps(rec), encoding="utf-8")

        out = bundles.upgrade(self.proj, SOURCE / "bundles")
        self.assertIn("upgraded catalog 8 -> " + json.loads((SOURCE / "bundles/catalog/bundle.json").read_text(encoding="utf-8"))["version"], out)
        for name in local.HOOK_FILES:
            raw = (self.root / name).read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), name)  # BOM kept
            self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"), name)  # CRLF kept
            data = read(self.root / name)
            # echo's per-prompt hook is gone; the project's own UserPromptSubmit hook stays
            self.assertEqual(commands(data, "UserPromptSubmit"), ["echo my prompt"], name)
            self.assertIn(SESSION, commands(data, "SessionStart"), name)  # the session hook stays
            self.assertEqual(commands(data, "PreToolUse"), ["echo foreign"], name)  # the project's hook stays
        # the user's own SessionStart hook sits next to echo's, untouched
        self.assertEqual(commands(read(self.root / ".claude/settings.json"), "SessionStart"), ["echo mine", SESSION])

    def test_the_migration_note_says_bundle_upgrade(self):
        note = SOURCE / "migrations" / "unreleased" / "task-4.md"
        bump, errs = versions.check_migration(note)
        self.assertEqual(errs, [])
        self.assertEqual(bump, "patch")
        self.assertIn("python _echo/echo.py bundle upgrade", note.read_text(encoding="utf-8"))

    def test_a_matcher_the_project_changed_is_still_echos_hook(self):
        p = self.root / ".claude/settings.json"
        data = read(p)
        data["hooks"]["SessionStart"][1]["matcher"] = "startup|compact"
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        local.ensure_hooks(self.proj)
        bundles.upgrade(self.proj, SOURCE / "bundles", ["catalog"], mode="take")
        self.assertEqual(commands(read(p), "SessionStart"), ["echo mine", SESSION])
        self.assertEqual(read(p)["hooks"]["SessionStart"][1]["matcher"], "startup|compact")
        bundles.remove(self.proj, "catalog")
        self.assertEqual(commands(read(p), "SessionStart"), ["echo mine"])

    def test_upgrade_puts_back_a_hook_the_file_lost_and_remove_takes_only_ours(self):
        (self.root / ".claude/settings.json").write_text(json.dumps(MINE, indent=2), encoding="utf-8")
        rec = bundles.load_record(self.proj)
        rec["catalog"]["version"] = "0"
        (self.proj.bundles_path).write_text(json.dumps(rec), encoding="utf-8")
        with self.assertRaises(bundles.BundleConflict) as cm:  # the project took echo's hook out: the user decides
            bundles.upgrade(self.proj, SOURCE / "bundles")
        self.assertIn("hook:SessionStart", str(cm.exception))
        bundles.upgrade(self.proj, SOURCE / "bundles", mode="take")
        self.assertEqual(commands(read(self.root / ".claude/settings.json"), "SessionStart"), ["echo mine", SESSION])

        mine = read(self.root / ".claude/settings.json")
        mine["hooks"]["PreToolUse"] = [{"hooks": [{"type": "command", "command": "echo also mine"}]}]
        (self.root / ".claude/settings.json").write_text(json.dumps(mine), encoding="utf-8")
        bundles.remove(self.proj, "catalog")
        claude = read(self.root / ".claude/settings.json")
        self.assertEqual(claude["permissions"], MINE["permissions"])
        self.assertEqual(claude["hooks"], {**MINE["hooks"], "PreToolUse": [
            {"hooks": [{"type": "command", "command": "echo also mine"}]}]})
        self.assertFalse((self.root / ".codex/hooks.json").exists())  # held only echo's hooks
        self.assertTrue((self.root / ".codex").is_dir())  # the project's: Codex is still used here

    def test_the_files_keep_their_indent_and_bom(self):
        p = self.root / ".claude/settings.json"
        raw = b"\xef\xbb\xbf" + json.dumps(MINE, indent=4).encode("utf-8")
        p.write_bytes(raw)
        local.ensure_hooks(self.proj)
        out = p.read_bytes()
        self.assertTrue(out.startswith(b"\xef\xbb\xbf{\n    \"permissions\""), out[:40])
        self.assertEqual(commands(read(p), "SessionStart"), ["echo mine", SESSION])
        p.write_text(json.dumps(MINE, indent="\t"), encoding="utf-8")
        local.ensure_hooks(self.proj)
        self.assertTrue(p.read_text(encoding="utf-8").startswith("{\n\t\"permissions\""))
        p.write_bytes(json.dumps(MINE, indent=4).replace("\n", "\r\n").encode("utf-8"))  # a Windows team's file
        local.ensure_hooks(self.proj)
        out = p.read_bytes()
        self.assertTrue(out.startswith(b"{\r\n    \"permissions\""), out[:40])
        self.assertEqual(out.count(b"\n"), out.count(b"\r\n"))
        self.assertEqual(commands(read(p), "SessionStart"), ["echo mine", SESSION])

    def test_broken_settings_are_not_overwritten(self):
        p = self.root / ".claude/settings.json"
        p.write_text("{ not json", encoding="utf-8")
        with self.assertRaises(EchoError) as cm:
            local.ensure_hooks(self.proj)
        self.assertIn("settings.json", str(cm.exception))
        rec = self.proj.bundles_path.read_bytes()
        with self.assertRaises(EchoError) as cm:  # a bundle operation stops before it changes anything
            bundles.remove(self.proj, "catalog")
        self.assertIn("nothing was changed", str(cm.exception))
        self.assertEqual(self.proj.bundles_path.read_bytes(), rec)
        notes = local.place(self.proj)  # a checkout: the file is skipped, said, not fatal
        self.assertTrue(any(n.startswith("skipped .claude/settings.json") for n in notes), notes)
        self.assertEqual(p.read_text(encoding="utf-8"), "{ not json")

    def test_hook_command_prints_by_job(self):
        see_bundles(self, self.proj)
        for source in ("startup", "resume", "clear", "compact"):  # what the agent sends on stdin
            self.assertEqual(echo(self.root, "hook", "session", stdin={"hook_event_name": "SessionStart",
                                                                       "source": source}), index.render(self.proj))
        self.assertEqual(echo(self.root, "hook", "session", job="task"), index.render(self.proj))
        # the runner resumes a task session for each repeat message: its transcript has the index already
        self.assertEqual(echo(self.root, "hook", "session", job="task", stdin={"source": "resume"}), "")
        self.assertEqual(echo(self.root, "hook", "session", job="task", stdin={"source": "compact"}),
                         index.render(self.proj))
        self.assertEqual(echo(self.root, "hook", "session", job="tool"), "")
        # an old stub still calling `hook prompt` prints nothing and never blocks the prompt
        self.assertEqual(echo(self.root, "hook", "prompt", stdin={"prompt": "fix the login page please"}), "")
        # the first prompt of a codex/opencode task carries the index: not again on its start, but after a compaction
        given = {"ECHO_AGENT_INDEX": "prompt"}
        self.assertEqual(echo(self.root, "hook", "session", job="task", stdin={"source": "startup"}, **given), "")
        self.assertEqual(echo(self.root, "hook", "session", job="task", stdin={"source": "compact"}, **given),
                         index.render(self.proj))

    def test_the_hook_runs_from_any_folder_and_never_fails(self):
        see_bundles(self, self.proj)
        sub = self.root / "a/b"
        sub.mkdir(parents=True)
        r = shell(SESSION, sub, {"source": "startup"})
        self.assertEqual((r.returncode, r.stdout), (0, index.render(self.proj)), r.stderr)
        elsewhere = make_git_dir(self)  # Claude Code says where the project is, wherever the hook runs
        r = shell(SESSION, elsewhere, {"source": "startup"}, CLAUDE_PROJECT_DIR=str(self.root))
        self.assertEqual((r.returncode, r.stdout), (0, index.render(self.proj)), r.stderr)
        r = shell(SESSION, elsewhere, {"source": "startup"})  # no echo.py there: silent, exit 0
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        (self.root / "_echo/scripts/catalog.py").write_text("raise SystemExit(2)\n", encoding="utf-8")
        r = shell(SESSION, sub, {"source": "startup"})
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)

    def test_validate_rejects_a_bad_hook(self):
        b = bundles.catalog(SOURCE / "bundles")["catalog"]
        b.hooks = [["SessionStart", "x"], ["", "", "hook session"], ["SessionStart", "", "python x.py"]]
        with mock.patch.object(bundles, "catalog", return_value={"catalog": b}):
            errs = bundles.validate(SOURCE / "bundles")
        self.assertEqual(sum("expected [EVENT, MATCHER, ARGS]" in e for e in errs), 3, errs)


class CodexFileTests(unittest.TestCase):
    def test_no_codex_folder_no_codex_hooks_and_install_says_so(self):
        root = make_git_dir(self)
        out = install(SOURCE, root, ["catalog"])
        self.assertIn("no agent hook in .codex/hooks.json: no .codex/ in the project", out)
        self.assertFalse((root / ".codex").exists())
        self.assertEqual(commands(read(root / ".claude/settings.json"), "SessionStart"), [SESSION])


class PrivateHookTests(unittest.TestCase):
    def test_private_hooks_stay_out_of_git_and_unshare_takes_the_shared_ones(self):
        root = make_git_dir(self)
        (root / ".codex").mkdir()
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
        out = install(SOURCE, root, ["catalog"], private=True)
        self.assertIn("no agent hook in .codex/hooks.json: the team tracks it (private mode)", out)
        self.assertEqual((root / ".codex/hooks.json").read_text(encoding="utf-8"), '{"hooks": {}}\n')
        self.assertEqual(commands(read(root / ".claude/settings.local.json"), "SessionStart"), [SESSION])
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

    @unittest.skipUnless(os.name == "nt", "the codex app's places are Windows ones")
    def test_codex_is_the_newest_of_its_copies_the_store_app_s_too(self):
        local = self.root / "local"
        old = local / "OpenAI/Codex/bin/abc/codex.exe"
        new = self.root / "pkg/app/resources/codex.exe"
        for p, t in ((old, 1_000_000), (new, 2_000_000)):
            p.parent.mkdir(parents=True)
            p.write_text("", encoding="utf-8")
            os.utime(p, (t, t))
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}), \
                mock.patch.object(self.agents.shutil, "which", return_value=None), \
                mock.patch.object(self.agents, "appx_roots", return_value=[self.root / "pkg"]):
            self.assertEqual(self.agents.find_exe("codex"), str(new))
            os.utime(old, (3_000_000, 3_000_000))
            self.assertEqual(self.agents.find_exe("codex"), str(old))
        self.assertIsInstance(self.agents.appx_roots("No.Such.Package"), list)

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

    def test_codex_and_opencode_tasks_get_the_index_on_top(self):
        see_bundles(self, Project(self.root))
        argv, stdin = self.agents.command(self.job(backend="codex", job="task"))
        self.assertTrue(stdin.startswith("# echo: project knowledge"), stdin[:80])
        self.assertTrue(stdin.endswith("PROMPT\n"))
        self.assertNotIn("--dangerously-bypass-hook-trust", argv)  # the project's hooks are the person's to trust
        _, stdin = self.agents.command(self.job(backend="codex"))  # a helper call: no index
        self.assertEqual(stdin, "PROMPT\n")
        argv, _ = self.agents.command(self.job(backend="opencode", job="task", log=str(self.root / "1.log")))
        text = Path(argv[argv.index("-f") + 1]).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# echo: project knowledge"), text[:80])
        self.assertIn("PROMPT", text)
        argv, _ = self.agents.command(self.job(backend="opencode", log=str(self.root / "2.log")))
        self.assertEqual(argv[argv.index("-f") + 1], str(self.prompt))
        _, stdin = self.agents.command(self.job(job="task"))  # claude: its own hook brings the index
        self.assertEqual(stdin, "PROMPT\n")

    def test_a_codex_task_says_its_prompt_has_the_index(self):
        see_bundles(self, Project(self.root))
        agent = self.root / "agent.py"
        agent.write_text("import os, sys\nprint(sys.stdin.readline().strip())\nprint(os.environ.get('ECHO_AGENT_INDEX'))\n",
                         encoding="utf-8")
        real = self.agents.command

        def as_script(job, head=None):  # codex's prompt, run by a fake codex
            return [sys.executable, str(agent)], real(job, head)[1]

        log = self.root / "codex.log"
        with mock.patch.object(self.agents, "command", as_script), \
                mock.patch.object(self.agents, "find_exe", return_value=sys.executable):
            self.assertEqual(self.agents.call(self.job(backend="codex", job="task", log=str(log)))["code"], 0)
        self.assertEqual(log.read_text(encoding="utf-8").split(), ["#", "echo:", "project", "knowledge", "prompt"])

    def test_an_index_that_cannot_be_made_is_said_in_the_log(self):
        see_bundles(self, Project(self.root))
        (self.root / "_echo/scripts/catalog.py").write_text("raise SystemExit('catalog broke')\n", encoding="utf-8")
        log = self.root / "fail.log"
        with mock.patch.object(self.agents, "find_exe", return_value=None):
            self.agents.call(self.job(backend="codex", job="task", log=str(log)))
        text = log.read_text(encoding="utf-8")
        self.assertIn("[agents] echo's index is not in the prompt: catalog broke", text)
