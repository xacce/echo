"""agents: the CLI each backend gets, sessions, spend, usage limits, the job's environment, the task context."""
import ast
import hashlib
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from echo.testkit import TestCase, module

client = module("agents.client")
tools = module("agents.adapters.tools")
adapters = module("agents.adapters")
session = module("agents.session")

# A stand-in agent (backend script): commands of the project's own unit.
STAND = {"requires": {"agents": ">=1"}, "commands": {"job": "stand:job", "echo": "stand:echo"}}
STAND_PY = """import json, os, sys


def job(api, argv):
    sys.stdin.read()
    print(json.dumps([os.environ["ECHO_AGENT_JOB"], os.environ["ECHO_BUILD"], os.getcwd(), *argv]))


def echo(api, argv):
    print("got", sys.stdin.read().strip())
"""

CONTEXT = {"name": "ctx", "description": "gives the agent context.", "api": 1, "requires": {"agents": ">=1"},
           "contrib": {"agents:context": [{"id": "ctx", "run": "ctx:give"}]}}


class Tmp(TestCase):
    def tmpdir(self) -> Path:
        return self.temp_root()


class AgentsTest(Tmp):
    tags = ("cpu-low", "disk-low")

    def test_no_unit_imports_the_removed_agent_runner(self):
        old = "echo_ext.agents.run"
        self.assertIsNone(importlib.util.find_spec(old))
        api = self.project().api("agents")
        manifest = json.loads(api.unit.resource("unit.json").read_text(encoding="utf-8"))
        self.assertNotIn("run", manifest["exports"]["modules"])
        # Inspect the shipped code, including imports inside rarely used commands.
        for unit in api.units():
            root = unit.path / "py"
            for path in root.rglob("*.py"):
                package = ".".join(path.parent.relative_to(root).parts)
                for node in ast.walk(ast.parse(path.read_bytes(), str(path))):
                    if isinstance(node, ast.Import):
                        names = [entry.name for entry in node.names]
                    elif isinstance(node, ast.ImportFrom):
                        base = importlib.util.resolve_name("." * node.level + (node.module or ""), package)
                        names = [base, *(base + "." + entry.name for entry in node.names)]
                    else:
                        continue
                    for name in names:
                        self.assertFalse(name == old or name.startswith(old + "."), f"{path}:{node.lineno}")

    def test_reply_is_the_answer_only(self):
        # 2026-12-11: the findings filter got opencode's banner ("> build · model") as its answer when it said nothing
        log = self.tmpdir() / "out.log"
        event = lambda kind, **part: json.dumps({"type": kind, "part": {"type": kind, **part}})
        banner = ["\x1b[0m", "> build \u00b7 deepseek"]
        log.write_text("\n".join(banner + [event("step_start"), event("text", text="- keep this"),
                                            event("text", text="\n- and this"), event("step_finish", reason="stop")]),
                       encoding="utf-8")
        self.assertEqual(adapters.opencode.reply({}, log), "- keep this\n- and this")
        log.write_text("\n".join(banner + [event("step_finish", reason="stop")]), encoding="utf-8")
        self.assertEqual(adapters.opencode.reply({}, log), "")  # said nothing: no answer
        log.write_text(json.dumps({"type": "result", "result": "the answer"}), encoding="utf-8")
        self.assertEqual(adapters.claude.reply({}, log), "the answer")

    def test_final_event_is_each_cli_s_terminal_result(self):
        log = self.tmpdir() / "out.log"
        cases = [
            (adapters.claude, {"type": "assistant"}, {"type": "result", "result": "ok"}),
            (adapters.codex, {"type": "thread.started", "thread_id": "t"}, {"type": "turn.completed"}),
            (adapters.opencode, {"type": "step_finish", "part": {"reason": "tool-calls"}},
             {"type": "step_finish", "part": {"reason": "stop"}}),
        ]
        for adapter, earlier, final in cases:
            with self.subTest(adapter=adapter.__name__):
                log.write_text(json.dumps(earlier), encoding="utf-8")
                self.assertFalse(adapter.final_event({}, log))
                log.write_text("\n".join((json.dumps(earlier), json.dumps(final))), encoding="utf-8")
                self.assertTrue(adapter.final_event({}, log))
        self.assertFalse(hasattr(adapters.script, "final_event"))

    def test_claude_start_disallows_tools_that_defer_work(self):
        prompt = self.tmpdir() / "prompt"
        prompt.write_text("PROMPT", encoding="utf-8")
        for tools in (False, True):
            seen = []

            def launch(inst, call, env, argv, stdin, native, resume):
                seen.extend(argv)
                return mock.Mock(), native

            with self.subTest(tools=tools), mock.patch.object(adapters.claude, "launch", side_effect=launch):
                adapters.claude.start({"home": str(self.tmpdir())}, {"model": "claude-test"},
                                      {"tools": tools, "log": str(self.tmpdir() / "log"),
                                       "prompt_file": str(prompt)})
            denied = seen[seen.index("--disallowedTools") + 1:]
            self.assertEqual(denied, ["ScheduleWakeup", "CronCreate", "CronDelete", "Monitor", "RemoteTrigger"])

    def test_spend_of_a_claude_run_counts_each_message_once_within_the_run(self):
        chat = self.tmpdir() / "s.jsonl"
        usage = {"input_tokens": 2, "output_tokens": 10, "cache_read_input_tokens": 100,
                 "cache_creation_input_tokens": 50, "output_tokens_details": {"thinking_tokens": 4}}
        line = lambda mid, t: json.dumps({"type": "assistant", "timestamp": t,
                                          "message": {"id": mid, "usage": usage}})
        chat.write_text("\n".join([line("m0", "2026-12-11T08:00:00.000Z"),  # an earlier run of the session
                                   json.dumps({"type": "user", "timestamp": "2026-12-11T09:00:01Z"}),
                                   line("m1", "2026-12-11T09:00:02.000Z"), line("m1", "2026-12-11T09:00:03.000Z"),
                                   line("m2", "2026-12-11T09:00:04.000Z"), "not json"]), encoding="utf-8")
        got = adapters.claude.read_spend(chat, "2026-12-11T09:00:00+00:00", None)
        self.assertEqual(got, {"input": 4, "output": 20, "reasoning": 8, "cache_read": 200, "cache_write": 100,
                               "messages": 2, "cost": None})
        self.assertIsNone(adapters.script.spend({}, "s", None, None))
        self.assertIsNone(adapters.claude.spend({"home": str(chat.parent)}, "s", None, None))

    def test_spend_of_a_codex_run_sums_its_turns_within_the_run(self):
        chat = self.tmpdir() / "rollout.jsonl"
        usage = {"input_tokens": 100, "cached_input_tokens": 60, "cache_write_input_tokens": 5, "output_tokens": 10,
                 "reasoning_output_tokens": 3}
        turn = lambda t: json.dumps({"timestamp": t, "type": "event_msg", "payload": {
            "type": "token_count", "info": {"total_token_usage": usage, "last_token_usage": usage}}})
        chat.write_text("\n".join([turn("2026-12-11T08:00:00.000Z"),  # an earlier run of the session
                                   json.dumps({"timestamp": "2026-12-11T09:00:01Z", "type": "event_msg",
                                               "payload": {"type": "token_count", "info": None}}),
                                   turn("2026-12-11T09:00:02.000Z"), turn("2026-12-11T09:00:03.000Z"), "not json"]),
                        encoding="utf-8")
        got = adapters.codex.read_spend(chat, "2026-12-11T09:00:00+00:00", None)
        self.assertEqual(got, {"input": 80, "output": 20, "reasoning": 6, "cache_read": 120, "cache_write": 10,
                               "messages": 2, "cost": None})

    def test_spend_of_an_opencode_run_reads_its_database(self):
        import sqlite3
        d = self.tmpdir()
        (d / "opencode").mkdir()
        c = sqlite3.connect(d / "opencode" / "opencode.db")
        with c:
            c.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, time_created INTEGER, "
                      "data TEXT)")
            at = int(datetime(2026, 12, 11, 9, 0, 5, tzinfo=timezone.utc).timestamp() * 1000)
            data = json.dumps({"cost": 0.25, "tokens": {"input": 7, "output": 3, "reasoning": 1,
                                                       "cache": {"read": 9, "write": 2}}})
            c.executemany("INSERT INTO session_message VALUES (?,?,?,?,?)",
                          [("a", "ses_1", "assistant", at, data), ("b", "ses_1", "user", at, "{}"),
                           ("c", "ses_2", "assistant", at, data), ("d", "ses_1", "assistant", at - 3600_000, data)])
        c.close()
        got = adapters.opencode.spend({"home": str(d)}, "ses_1", "2026-12-11T09:00:00+00:00", None)
        self.assertEqual(got, {"input": 7, "output": 3, "reasoning": 1, "cache_read": 9, "cache_write": 2,
                               "messages": 1, "cost": 0.25})

    def test_no_timeout_by_default(self):
        d = self.tmpdir()
        p = d / "prompt"
        p.touch()
        self.assertIsNone(client.normalize({"prompt_file": p}, d).get("timeout"))
        self.assertEqual(client.normalize({"prompt_file": p, "timeout": 7200}, d)["timeout"], 7200)


class NetworkErrorTest(Tmp):
    def test_network_errors(self):
        for text in ("Error: read ECONNRESET\n", "API Error: 503 Service Unavailable", "socket hang up",
                     "Request timed out.", "overloaded_error"):
            self.assertTrue(tools.network_error(text), text)
        for text in ("Error: something broke\n", "tests failed: 3", ""):
            self.assertFalse(tools.network_error(text), text)


class UsageLimitTest(Tmp):
    NOW = datetime(2026, 12, 9, 10, 23, tzinfo=timezone.utc)

    def limit(self, text):
        return tools.usage_limit(text, 15, self.NOW)

    def test_no_limit(self):
        self.assertIsNone(self.limit("Error: something broke\n"))

    def test_claude_reset_time(self):
        # Without a tz database (Windows, no tzdata) the zone in brackets falls back to the machine's own.
        at = self.limit("You've hit your session limit · resets 2:40pm (Europe/Moscow)\n")
        self.assertEqual(40, at.minute)
        self.assertTrue(self.NOW < at < self.NOW + timedelta(days=1))
        at = self.limit("You've hit your weekly limit · resets Dec 12, 9am (Europe/Moscow)")
        self.assertEqual(0, at.minute)
        self.assertTrue(datetime(2026, 12, 11, 12, tzinfo=timezone.utc) < at < datetime(2026, 12, 13, tzinfo=timezone.utc))

    def test_reset_already_passed_today_is_tomorrow(self):
        at = self.limit("usage limit reached, resets 1:05am")
        self.assertEqual(5, at.minute)
        self.assertTrue(self.NOW < at < self.NOW + timedelta(days=1))

    def test_epoch(self):
        self.assertEqual(datetime.fromtimestamp(1765280000, timezone.utc),
                         self.limit("Claude AI usage limit reached|1765280000"))

    def test_codex_try_again_in(self):
        self.assertEqual(self.NOW + timedelta(hours=1, minutes=5),
                         self.limit("You've hit your usage limit. Upgrade or try again in 1 hour 5 minutes."))

    def test_unknown_reset_pauses(self):
        self.assertEqual(self.NOW + timedelta(minutes=15), self.limit("429 Too Many Requests: rate limit exceeded"))


class AgentJobTests(Tmp):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.d = self.tmpdir()
        self.prompt = self.d / "p.md"
        self.prompt.write_text("PROMPT", encoding="utf-8")

    def ctx_unit(self, body: str) -> Path:
        u = self.d / "units" / "ctx"
        (u / "src").mkdir(parents=True)
        (u / "unit.json").write_text(json.dumps(CONTEXT), encoding="utf-8")
        (u / "src" / "ctx.py").write_text(body, encoding="utf-8")
        return u

    def api(self, ctx: str | None = None):
        extra = [self.ctx_unit(ctx)] if ctx else []
        p = self.project(units=["agents"], extra=extra, local=STAND, files={"_echo/local/src/stand.py": STAND_PY})
        config = {"agents": {"instances": {"job": {"type": "script", "home": str(p.home),
                                                   "command": "local job A1", "tags": ["job"]}}}}
        (p.home / "settings.json").write_text(json.dumps(config), encoding="utf-8")
        return p.api("agents")

    def job(self, **kw) -> dict:
        return {"agent_tags": ["job"], "prompt_file": str(self.prompt), "cwd": str(self.d), **kw}

    @__import__("unittest").skipUnless(os.name == "nt", "the codex app's places are Windows ones")
    def test_codex_is_the_newest_of_its_copies_the_store_app_s_too(self):
        local = self.d / "local"
        old = local / "OpenAI/Codex/bin/abc/codex.exe"
        new = self.d / "pkg/app/resources/codex.exe"
        for p, t in ((old, 1_000_000), (new, 2_000_000)):
            p.parent.mkdir(parents=True)
            p.write_text("", encoding="utf-8")
            os.utime(p, (t, t))
        with mock.patch.object(os, "environ", {**os.environ, "LOCALAPPDATA": str(local)}), \
                mock.patch.object(tools.shutil, "which", return_value=None), \
                mock.patch.object(tools, "appx_roots", return_value=[self.d / "pkg"]):
            self.assertEqual(tools.find_exe("codex", tools.appx_roots), str(new))
            os.utime(old, (3_000_000, 3_000_000))
            self.assertEqual(tools.find_exe("codex", tools.appx_roots), str(old))
        self.assertIsInstance(tools.appx_roots("No.Such.Package"), list)

    def test_job_kind(self):
        self.assertEqual(client.process.job_kind(self.job()), "tool")
        self.assertEqual(client.process.job_kind(self.job(job="task")), "task")
        self.assertEqual(client.process.job_kind(self.job(job="task", tools=False)), "tool")
        with self.assertRaises(ValueError):
            client.process.job_kind(self.job(job="chat"))

    def test_the_agent_gets_its_job_and_stays_on_the_caller_s_set(self):
        api = self.api()
        cwd = self.d / "job folder"
        cwd.mkdir()
        for kind, want in ((None, "tool"), ("task", "task")):
            log = self.d / f"{kind}.log"
            job = self.job(log=str(log), cwd=str(cwd),
                           env={"ECHO_AGENT_JOB": "wrong", "ECHO_BUILD": "elsewhere"}, **({"job": kind} if kind else {}))
            result = client.call(job, api=api)
            output = log.read_text(encoding="utf-8")
            self.assertEqual(result["code"], 0, output)
            self.assertEqual(json.loads(output), [want, str(api.set.path), str(cwd.resolve()), "A1"])

    def test_task_prompt_has_context_and_helpers_do_not(self):
        api = self.api("def give(api, payload):\n    return '# context of ' + payload['root']\n")
        inst = {"_api": api}
        for kind in ("task", "tool"):
            text = adapters.common.prompt(inst, self.job(job=kind), None, include_context=True)
            self.assertEqual("# context of" in text, kind == "task")
            self.assertIn("PROMPT", text)

    def test_claude_puts_context_in_the_first_task_prompt_only_when_agent_files_are_disabled(self):
        ctx = self.ctx_unit("def give(api, payload):\n    return '# context'\n")
        for disabled in (False, True):
            local = {"requires": {"agents": ">=1"}}
            if disabled:
                local["disable"] = ["agents:agent-files"]
            p = self.project(units=["agents"], local=local, extra=[ctx])
            api = p.api("agents")
            for kind, resume in (("task", None), ("tool", None), ("task", "existing")):
                call = self.job(job=kind, tools=True, cwd=str(p.root), log=str(p.root / "job.log"))
                if resume:
                    call["message"] = "continue"
                inst = {"home": str(p.home), "_api": api, "_call": call}
                with self.subTest(disabled=disabled, kind=kind, resume=resume), \
                        mock.patch.object(tools, "find_exe", return_value="claude"), \
                        mock.patch.object(adapters.common.process, "spawn") as spawn:
                    adapters.claude.start(inst, {"model": "claude-test"}, call, resume)
                    env, text = spawn.call_args.args[3:5]
                    expected = "continue\n" if resume else "PROMPT\n"
                    if disabled and kind == "task" and not resume:
                        self.assertEqual(text, "# context\n\n---\n\n" + expected)
                        self.assertEqual(env["ECHO_AGENT_INDEX"], "prompt")
                    else:
                        self.assertEqual(text, expected)
                        self.assertNotIn("ECHO_AGENT_INDEX", env)

    def test_context_failure_is_reported_without_losing_the_prompt(self):
        api = self.api("def give(api, payload):\n    raise api.EchoError('catalog broke')\n")
        inst = {"_api": api}
        text = adapters.common.prompt(inst, self.job(job="task"), None, include_context=True)
        self.assertIn("PROMPT", text)
        self.assertIn("context unavailable", inst["_warning"])

    def test_batch_preserves_ids_and_uses_the_machine_registry(self):
        api = self.api()
        jobs = [self.job(id="one"), self.job(id="two", agent_tags=["missing"])]
        results, left = client.batch(api, jobs, 2)
        self.assertEqual([(r["id"], r["outcome"]) for r in results], [("one", "done"), ("two", "no_candidate")])
        self.assertEqual(left, [])

    def test_only_the_config_call_interface_is_available(self):
        p = self.project(units=["agents"], local=STAND, files={"_echo/local/src/stand.py": STAND_PY})
        p.write("p.md", "hello")
        r = p.run("agents", "call", "--backend", "script", "--model", "local echo", "--prompt-file", "p.md")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--config", r.stderr)


class SessionTests(Tmp):
    def ctx_project(self, **kw):
        d = self.tmpdir() / "ctx"
        (d / "src").mkdir(parents=True)
        (d / "skills" / "hello").mkdir(parents=True)
        (d / "unit.json").write_text(json.dumps({**CONTEXT, "contrib": {"agents:context": [
            {"id": "one", "run": "ctx:one"}, {"id": "two", "run": "ctx:two"}]}}), encoding="utf-8")
        (d / "src" / "ctx.py").write_text("def one(api, p):\n    return 'ONE'\ndef two(api, p):\n    return ''\n",
                                          encoding="utf-8")
        (d / "skills" / "hello" / "SKILL.md").write_text("---\ndescription: hi\n---\n", encoding="utf-8")
        return self.project(units=["agents"], extra=[d], **kw)

    def test_the_session_hook_prints_the_context_unless_the_session_has_it(self):
        p = self.ctx_project()
        cases = [({}, "startup", "ONE"), ({"ECHO_AGENT_JOB": "tool"}, "startup", ""),
                 ({"ECHO_AGENT_INDEX": "prompt"}, "startup", ""), ({"ECHO_AGENT_INDEX": "prompt"}, "compact", "ONE"),
                 ({"ECHO_AGENT_JOB": "task"}, "resume", ""), ({"ECHO_AGENT_JOB": "task"}, "clear", "ONE")]
        for env, source, want in cases:
            r = p.run("agents", "session", input=json.dumps({"source": source}), env=env)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, want), (env, source, r.stderr))

    def test_sync_writes_the_line_the_hook_and_the_skills(self):
        p = self.ctx_project(files={"CLAUDE.md": "team\n"})
        r = p.run("sync")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("agents session", (p.root / "CLAUDE.md").read_text(encoding="utf-8"))
        self.assertIn("agents session", (p.root / "AGENTS.md").read_text(encoding="utf-8"))
        hooks = json.loads((p.root / ".claude/settings.local.json").read_text(encoding="utf-8"))["hooks"]
        self.assertEqual(hooks["SessionStart"][0]["matcher"], "startup|resume|clear|compact")
        launcher = "python" if sys.platform.startswith("win") else "python3"
        self.assertTrue(hooks["SessionStart"][0]["hooks"][0]["command"].startswith(f'{launcher} -c "'))
        self.assertTrue((p.root / ".claude/skills/hello/SKILL.md").is_file())
        self.assertFalse((p.root / ".codex").exists())  # no Codex folder in the project: none made
        self.assertEqual(p.git("status", "--porcelain").strip(), "M CLAUDE.md")
        (p.root / ".codex").mkdir()
        self.assertEqual(p.run("sync").returncode, 0)
        self.assertIn("SessionStart", (p.root / ".codex/hooks.json").read_text(encoding="utf-8"))

    def test_sync_uses_the_platforms_python_launcher_in_the_hook(self):
        p = self.ctx_project()
        api = p.api("agents")
        for platform, launcher in (("win32", "python"), ("linux", "python3")):
            with self.subTest(platform=platform), mock.patch("sys.platform", platform):
                got = session.sync(api, {})
            fragment = next(f for f in got["fragments"] if f["path"] == ".claude/settings.local.json")
            command = fragment["value"][0]["hooks"][0]["command"]
            self.assertTrue(command.startswith(f'{launcher} -c "'), command)

    def test_the_session_hook_launcher_falls_back_on_a_pinned_core_without_the_api_method(self):
        class OldApi:
            pass

        for platform, launcher in (("win32", "python"), ("linux", "python3")):
            with self.subTest(platform=platform), mock.patch("sys.platform", platform):
                self.assertEqual(session.python_launcher(OldApi()), launcher)

        class NewApi:
            def python_launcher(self):
                return "from-core"

        self.assertEqual(session.python_launcher(NewApi()), "from-core")

    def test_a_fresh_worktree_syncs_the_ignored_codex_hook_and_stays_clean(self):
        p = self.ctx_project(files={".codex/.gitignore": "/hooks.json\n"})
        for _ in range(2):  # a fresh checkout, then a previously synced worktree
            r = p.run("sync")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(p.git("status", "--porcelain").strip(), "")
        doc = json.loads((p.root / ".codex/hooks.json").read_text(encoding="utf-8"))
        launcher = "python" if sys.platform.startswith("win") else "python3"
        self.assertTrue(doc["hooks"]["SessionStart"][0]["hooks"][0]["command"].startswith(f'{launcher} -c "'))

    def test_a_tracked_old_codex_hook_in_an_unregistered_checkout_syncs_after_removing_the_old_entry(self):
        old = "python3" if sys.platform.startswith("win") else "python"
        group = [{"matcher": session.MATCHER, "hooks": [{"type": "command", "command": session.hook(old)}]}]
        other = [{"type": "command", "command": "my-hook"}]
        old_doc = {"hooks": {"SessionStart": group, "PreToolUse": other}, "user": {"keep": True}}
        p = self.ctx_project(files={".codex/hooks.json": json.dumps(old_doc, indent=2) + "\n"})
        p.git("rm", "--cached", "-q", ".codex/hooks.json")
        p.write(".codex/.gitignore", "/hooks.json\n")
        p.git("add", ".codex/.gitignore")
        p.git("commit", "-q", "-m", "untrack echo's generated codex hook")
        hook = p.root / ".codex/hooks.json"
        doc = json.loads(hook.read_text(encoding="utf-8"))
        del doc["hooks"]["SessionStart"]  # remove only echo's old generated entry; keep user settings
        hook.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8", newline="\n")
        r = p.run("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = json.loads(hook.read_text(encoding="utf-8"))
        self.assertEqual(doc["user"], {"keep": True})
        self.assertEqual(doc["hooks"]["PreToolUse"], other)
        launcher = "python" if sys.platform.startswith("win") else "python3"
        self.assertTrue(doc["hooks"]["SessionStart"][0]["hooks"][0]["command"].startswith(f'{launcher} -c "'))
        self.assertEqual(p.git("status", "--porcelain").strip(), "")

    def test_a_tracked_old_codex_hook_goes_untracked_and_sync_keeps_user_settings(self):
        old = "python3" if sys.platform.startswith("win") else "python"
        group = [{"matcher": session.MATCHER, "hooks": [{"type": "command", "command": session.hook(old)}]}]
        old_doc = {"hooks": {"SessionStart": group}, "user": {"keep": True}}
        p = self.ctx_project(files={".codex/hooks.json": json.dumps(old_doc, indent=2) + "\n"})
        key = '["hooks", "SessionStart"]'
        digest = hashlib.sha256(json.dumps(group, sort_keys=True).encode("utf-8")).hexdigest()
        reg = p.root / ".git" / "echo" / "sync.json"
        reg.parent.mkdir(parents=True, exist_ok=True)
        reg.write_text(json.dumps({".codex/hooks.json": {"fragments": {key: digest}}}), encoding="utf-8")
        p.git("rm", "--cached", "-q", ".codex/hooks.json")
        p.write(".codex/.gitignore", "/hooks.json\n")
        p.git("add", ".codex/.gitignore")
        p.git("commit", "-q", "-m", "untrack echo's generated codex hook")
        self.assertEqual(p.git("status", "--porcelain").strip(), "")
        r = p.run("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        doc = json.loads((p.root / ".codex/hooks.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["user"], {"keep": True})
        launcher = "python" if sys.platform.startswith("win") else "python3"
        self.assertTrue(doc["hooks"]["SessionStart"][0]["hooks"][0]["command"].startswith(f'{launcher} -c "'))
        self.assertEqual(p.git("status", "--porcelain").strip(), "")

    def test_the_hook_runs_the_session_from_a_subfolder_and_never_fails(self):
        import subprocess
        p = self.ctx_project()
        self.assertEqual(p.run("sync").returncode, 0)
        command = json.loads((p.root / ".claude/settings.local.json").read_text(encoding="utf-8"))[
            "hooks"]["SessionStart"][0]["hooks"][0]["command"]
        sub = p.root / "deep" / "er"
        sub.mkdir(parents=True)
        r = subprocess.run(command, shell=True, cwd=sub, input='{"source": "startup"}', capture_output=True,
                           text=True, encoding="utf-8", env=p.env())
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ONE"), r.stderr)
        r = subprocess.run(command, shell=True, cwd=self.tmpdir(), capture_output=True, text=True, env=p.env())
        self.assertEqual((r.returncode, r.stdout), (0, ""))
