"""agents: the CLI each backend gets, sessions, spend, usage limits, the job's environment, the task context."""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from echo.host import remove_tree
from echo.testkit import TestCase, module

agents = module("agents.run")

# A stand-in agent (backend script): commands of the project's own unit.
STAND = {"requires": {"agents": ">=1"}, "commands": {"job": "stand:job", "echo": "stand:echo"}}
STAND_PY = """import os, sys


def job(api, argv):
    sys.stdin.read()
    print(os.environ["ECHO_AGENT_JOB"], os.environ["ECHO_BUILD"], os.getcwd(), *argv)


def echo(api, argv):
    print("got", sys.stdin.read().strip())
"""

CONTEXT = {"name": "ctx", "description": "gives the agent context.", "api": 1, "requires": {"agents": ">=1"},
           "contrib": {"agents:context": [{"id": "ctx", "run": "ctx:give"}]}}


class Tmp(TestCase):
    def tmpdir(self) -> Path:
        d = Path(tempfile.mkdtemp(prefix="echo-agents-"))
        self.addCleanup(remove_tree, d)
        return d


class AgentsTest(Tmp):
    def test_commands(self):
        p = self.tmpdir() / "p.md"
        p.write_text("PROMPT", encoding="utf-8")
        argv, stdin = agents.command({"backend": "claude", "model": "haiku", "effort": "low", "prompt_file": p,
                                      "message": "MSG"})
        self.assertEqual(["claude", "-p", "--model", "haiku", "--dangerously-skip-permissions", "--effort", "low"],
                         argv)
        self.assertIn("PROMPT", stdin)
        self.assertIn("MSG", stdin)
        argv, stdin = agents.command({"backend": "opencode", "model": "x/y", "effort": "high", "prompt_file": p,
                                      "message": "MSG"})
        self.assertEqual(["opencode", "run", "--standalone", "-m", "x/y#high", "--auto", "-f"], argv[:7])
        self.assertIsNone(stdin)
        task = Path(argv[7]).read_text(encoding="utf-8")
        self.assertIn("PROMPT", task)
        self.assertIn("MSG", task)
        self.assertNotIn("\n", argv[8])
        argv, _ = agents.command({"backend": "codex", "model": "gpt", "effort": "high", "prompt_file": p})
        self.assertEqual("-", argv[-1])
        self.assertIn("model_reasoning_effort=high", argv)
        self.assertEqual(["-m", "gpt"], argv[argv.index("-m"):argv.index("-m") + 2])
        argv, _ = agents.command({"backend": "codex", "model": "ollama/qwen3", "prompt_file": p})
        self.assertEqual(["--oss", "--local-provider", "ollama", "-m", "qwen3"], argv[2:7])  # a local model
        argv, _ = agents.command({"backend": "claude", "model": "haiku", "prompt_file": p, "tools": False})
        self.assertEqual(["--tools", ""], argv[4:6])
        self.assertNotIn("--dangerously-skip-permissions", argv)
        argv, _ = agents.command({"backend": "codex", "model": "gpt", "prompt_file": p, "tools": False})
        self.assertIn("read-only", argv)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)
        argv, _ = agents.command({"backend": "opencode", "model": "x/y", "prompt_file": p, "tools": False})
        self.assertEqual(["--format", "json", "-f"], argv[6:9])  # a plain answer: its text parts, not the terminal's
        argv, _ = agents.command({"backend": "opencode", "model": "x/y", "prompt_file": p})
        self.assertNotIn("--format", argv)  # a task session keeps its readable chat log

    def test_reply_is_the_answer_only(self):
        # 2026-12-11: the findings filter got opencode's banner ("> build · model") as its answer when it said nothing
        log = self.tmpdir() / "out.log"
        event = lambda kind, **part: json.dumps({"type": kind, "part": {"type": kind, **part}})
        banner = ["\x1b[0m", "> build \u00b7 deepseek"]
        log.write_text("\n".join(banner + [event("step_start"), event("text", text="- keep this"),
                                            event("text", text="\n- and this"), event("step_finish", reason="stop")]),
                       encoding="utf-8")
        self.assertEqual(agents.reply({"backend": "opencode", "log": log}), "- keep this\n- and this")
        log.write_text("\n".join(banner + [event("step_finish", reason="stop")]), encoding="utf-8")
        self.assertEqual(agents.reply({"backend": "opencode", "log": log}), "")  # said nothing: no answer
        log.write_text("\n  the answer\n\n", encoding="utf-8")
        self.assertEqual(agents.reply({"backend": "claude", "log": log}), "the answer")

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
        got = agents.spend("claude", "s", chat, "2026-12-11T09:00:00+00:00")
        self.assertEqual(got, {"input": 4, "output": 20, "reasoning": 8, "cache_read": 200, "cache_write": 100,
                               "messages": 2, "cost": None})
        self.assertIsNone(agents.spend("script", "s", chat, "2026-12-11T09:00:00+00:00"))
        self.assertIsNone(agents.spend("claude", "s", chat.parent / "none.jsonl", "2026-12-11T09:00:00+00:00"))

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
        got = agents.spend("codex", "s", chat, "2026-12-11T09:00:00+00:00")
        self.assertEqual(got, {"input": 80, "output": 20, "reasoning": 6, "cache_read": 120, "cache_write": 10,
                               "messages": 2, "cost": None})

    def test_spend_of_an_opencode_run_reads_its_database(self):
        import sqlite3
        d = self.tmpdir()
        (d / "opencode").mkdir()
        old = os.environ.get("XDG_DATA_HOME")
        os.environ["XDG_DATA_HOME"] = str(d)
        self.addCleanup(lambda: os.environ.pop("XDG_DATA_HOME") if old is None else
                        os.environ.__setitem__("XDG_DATA_HOME", old))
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
        got = agents.spend("opencode", "ses_1", None, "2026-12-11T09:00:00+00:00")
        self.assertEqual(got, {"input": 7, "output": 3, "reasoning": 1, "cache_read": 9, "cache_write": 2,
                               "messages": 1, "cost": 0.25})

    def test_a_session_is_resumable_only_where_its_backend_still_holds_it(self):
        import sqlite3
        d = self.tmpdir()
        old = os.environ.get("XDG_DATA_HOME")
        os.environ["XDG_DATA_HOME"] = str(d)
        self.addCleanup(lambda: os.environ.pop("XDG_DATA_HOME") if old is None else
                        os.environ.__setitem__("XDG_DATA_HOME", old))
        self.assertFalse(agents.resumable("opencode", "ses_1", None))  # no database: another machine
        (d / "opencode").mkdir()
        c = sqlite3.connect(d / "opencode" / "opencode.db")
        with c:
            c.execute("CREATE TABLE session_message (id TEXT, session_id TEXT, type TEXT, time_created INTEGER, "
                      "data TEXT)")
            c.execute("INSERT INTO session_message VALUES ('a', 'ses_1', 'user', 1, '{}')")
        c.close()
        self.assertTrue(agents.resumable("opencode", "ses_1", None))
        self.assertFalse(agents.resumable("opencode", "ses_gone", None))  # opencode would start it empty
        chat = d / "chat.jsonl"
        self.assertFalse(agents.resumable("claude", "s", str(chat)))  # its transcript is gone
        chat.write_text("{}\n", encoding="utf-8")
        self.assertTrue(agents.resumable("claude", "s", str(chat)))
        self.assertFalse(agents.resumable("claude", None, str(chat)))

    def test_sessions_of_codex_and_opencode(self):
        d = self.tmpdir()
        p = d / "p.md"
        p.write_text("PROMPT", encoding="utf-8")
        argv, stdin = agents.command({"backend": "codex", "model": "gpt", "prompt_file": p, "resume": "abc",
                                      "message": "MSG"})
        self.assertEqual(["codex", "exec", "resume", "abc", "-m", "gpt"], argv[:6])
        self.assertEqual("MSG\n", stdin)
        sid = agents.new_session("opencode")
        self.assertTrue(sid.startswith("ses_"))
        self.assertIsNone(agents.new_session("codex"))
        argv, _ = agents.command({"backend": "opencode", "model": "x/y", "prompt_file": p, "session": sid,
                                  "log": str(d / "1.log")})
        self.assertEqual(["--session", sid], argv[6:8])
        argv, _ = agents.command({"backend": "opencode", "model": "x/y", "prompt_file": p, "resume": sid,
                                  "message": "MSG", "log": str(d / "2.log")})
        self.assertEqual("MSG\n", Path(argv[argv.index("-f") + 1]).read_text(encoding="utf-8"))

        uid = "01a25768-cb8a-71e3-93d4-97e03d98d6e1"
        log = d / "3.log"
        log.write_text(f"OpenAI Codex\n--------\nworkdir: x\nsession id: {uid}\n--------\n", encoding="utf-8")
        job = {"backend": "codex", "log": str(log)}
        self.assertEqual(uid, agents.session_of(job))
        home = d / "codex"
        rollout = home / "sessions" / "2026" / "12" / "08" / f"rollout-2026-12-08T23-46-55-{uid}.jsonl"
        rollout.parent.mkdir(parents=True)
        call = {"type": "response_item", "timestamp": "2026-12-08T20:00:00Z",
                "payload": {"type": "function_call", "call_id": "c1", "name": "shell"}}
        rollout.write_text(json.dumps(call) + "\n", encoding="utf-8")
        os.environ["CODEX_HOME"] = str(home)
        self.addCleanup(os.environ.pop, "CODEX_HOME")
        self.assertEqual(rollout, agents.chat_file(job))
        self.assertEqual("2026-12-08T20:00:00Z", agents.running_command(rollout, "codex", uid))
        done = {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1"}}
        with open(rollout, "a", encoding="utf-8") as f:
            f.write(json.dumps(done) + "\n")
        self.assertIsNone(agents.running_command(rollout, "codex", uid))

    def test_missing_cli(self):
        d = self.tmpdir()
        (d / "p.md").write_text("P", encoding="utf-8")
        api = self.project(units=["agents"]).api("agents")
        old = os.environ["PATH"]
        os.environ["PATH"] = str(d)
        self.addCleanup(lambda: os.environ.__setitem__("PATH", old))
        r = agents.call(api, {"id": "j", "backend": "claude", "model": "m", "prompt_file": d / "p.md",
                         "log": d / "l.log"})
        self.assertEqual(agents.MISSING_CODE, r["code"])
        self.assertIn("command not found", (d / "l.log").read_text(encoding="utf-8"))


class TimeoutTest(Tmp):
    def test_no_timeout_by_default(self):
        self.assertIsNone(agents.timeout_of({}))
        self.assertIsNone(agents.timeout_of({"timeout": None}))
        self.assertEqual(7200, agents.timeout_of({"timeout": 7200}))


class NetworkErrorTest(Tmp):
    def test_network_errors(self):
        for text in ("Error: read ECONNRESET\n", "API Error: 503 Service Unavailable", "socket hang up",
                     "Request timed out.", "overloaded_error"):
            self.assertTrue(agents.network_error(text), text)
        for text in ("Error: something broke\n", "tests failed: 3", ""):
            self.assertFalse(agents.network_error(text), text)


class UsageLimitTest(Tmp):
    NOW = datetime(2026, 12, 9, 10, 23, tzinfo=timezone.utc)

    def limit(self, text):
        return agents.usage_limit(text, 15, self.NOW)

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
        return self.project(units=["agents"], extra=extra, local=STAND,
                            files={"_echo/local/src/stand.py": STAND_PY}).api("agents")

    def job(self, **kw) -> dict:
        return {"backend": "claude", "model": "m", "prompt_file": str(self.prompt), "cwd": str(self.d), **kw}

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
                mock.patch.object(agents.shutil, "which", return_value=None), \
                mock.patch.object(agents, "appx_roots", return_value=[self.d / "pkg"]):
            self.assertEqual(agents.find_exe("codex"), str(new))
            os.utime(old, (3_000_000, 3_000_000))
            self.assertEqual(agents.find_exe("codex"), str(old))
        self.assertIsInstance(agents.appx_roots("No.Such.Package"), list)

    def test_job_kind(self):
        self.assertEqual(agents.job_kind(self.job()), "tool")
        self.assertEqual(agents.job_kind(self.job(job="task")), "task")
        self.assertEqual(agents.job_kind(self.job(job="task", tools=False)), "tool")
        with self.assertRaises(ValueError):
            agents.job_kind(self.job(job="chat"))

    def test_the_agent_gets_its_job_and_stays_on_the_caller_s_set(self):
        api = self.api()
        for kind, want in ((None, "tool"), ("task", "task")):
            log = self.d / f"{kind}.log"
            job = self.job(backend="script", model="local job A1", log=str(log),
                           env={"ECHO_AGENT_JOB": "wrong", "ECHO_BUILD": "elsewhere"}, **({"job": kind} if kind else {}))
            self.assertEqual(agents.call(api, job)["code"], 0, log.read_text(encoding="utf-8"))
            self.assertEqual(log.read_text(encoding="utf-8").split(), [want, str(api.set.path), str(self.d), "A1"])

    def test_a_script_agent_is_a_unit_command_for_the_worktree_of_its_folder(self):
        api = self.api()
        root = api.project.root
        slot = root.parent / "slot"
        api.git("worktree", "add", "-q", "--detach", str(slot))
        sub = slot / "deep"
        sub.mkdir()
        argv, _ = agents.command(self.job(backend="script", model="local job", cwd=str(sub)), api=api)
        self.assertEqual(Path(argv[argv.index("echo.boot") + 1]).resolve(), slot.resolve())  # the slot's worktree
        argv, _ = agents.command(self.job(backend="script", model="local job"), api=api)  # a folder of no clone
        self.assertEqual(Path(argv[argv.index("echo.boot") + 1]).resolve(), root.resolve())
        with self.assertRaisesRegex(ValueError, "<unit> <command>"):
            agents.command(self.job(backend="script", model="agent.py"), api=api)

    def test_codex_and_opencode_tasks_get_the_context_on_top(self):
        api = self.api("def give(api, payload):\n    return '# context of ' + payload['root']\n")
        head, why = agents.prompt_index(api, self.job(backend="codex", job="task"))
        self.assertEqual((head, why), (f"# context of {self.d}", ""))
        argv, stdin = agents.command(self.job(backend="codex", job="task"), head)
        self.assertTrue(stdin.startswith("# context of"), stdin[:80])
        self.assertTrue(stdin.endswith("PROMPT\n"))
        self.assertEqual(agents.prompt_index(api, self.job(backend="codex")), ("", ""))  # a helper call
        self.assertEqual(agents.prompt_index(api, self.job(job="task")), ("", ""))  # claude: its own hook
        argv, _ = agents.command(self.job(backend="opencode", job="task", log=str(self.d / "1.log")), head)
        text = Path(argv[argv.index("-f") + 1]).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# context of"), text[:80])
        self.assertIn("PROMPT", text)
        argv, _ = agents.command(self.job(backend="opencode", log=str(self.d / "2.log")))
        self.assertEqual(argv[argv.index("-f") + 1], str(self.prompt))

    def test_no_contribution_no_context_and_a_failing_one_is_said_in_the_log(self):
        self.assertEqual(agents.prompt_index(self.api(), self.job(backend="codex", job="task")), ("", ""))
        api = self.api("def give(api, payload):\n    raise api.EchoError('catalog broke')\n")
        log = self.d / "fail.log"
        with mock.patch.object(agents, "find_exe", return_value=None):
            agents.call(api, self.job(backend="codex", job="task", log=str(log)))
        self.assertIn("[agents] the project's context is not in the prompt: catalog broke",
                      log.read_text(encoding="utf-8"))

    def test_the_call_command(self):
        p = self.project(units=["agents"], local=STAND, files={"_echo/local/src/stand.py": STAND_PY})
        p.write("p.md", "hello")
        r = p.run("agents", "call", "--backend", "script", "--model", "local echo", "--prompt-file", "p.md",
                  "--log", str(p.root / "a.log"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["code"], 0)
        self.assertEqual((p.root / "a.log").read_text(encoding="utf-8").strip(), "got hello")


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
        self.assertTrue((p.root / ".claude/skills/hello/SKILL.md").is_file())
        self.assertFalse((p.root / ".codex").exists())  # no Codex folder in the project: none made
        self.assertEqual(p.git("status", "--porcelain").strip(), "M CLAUDE.md")
        (p.root / ".codex").mkdir()
        self.assertEqual(p.run("sync").returncode, 0)
        self.assertIn("SessionStart", (p.root / ".codex/hooks.json").read_text(encoding="utf-8"))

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
