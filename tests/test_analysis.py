import json
import os
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tests.helpers import git, make_git_dir

BUNDLES = Path(__file__).resolve().parents[1] / "bundles"
ECHO_LIB = Path(__file__).resolve().parents[1] / "echo_lib"
SCRIPTS = BUNDLES / "agentic-code-analysis" / "files" / "scripts"
sys.path.insert(0, str(BUNDLES / "agents" / "files" / "scripts"))
sys.path.insert(0, str(SCRIPTS))
import agents  # noqa: E402
import analysis  # noqa: E402

SCHEMA = json.loads((SCRIPTS / "analysis_profiles" / "defensive-checks.json").read_text(encoding="utf-8"))
CODE = "int Parse(string s)\n{\n    if (s == null) return -1;\n    if (s.Length == 0) return -1;\n    return 1;\n}\n"

# Fake agent CLI: finds OUT in its input, reports every line containing `return -1` as a problem.
FAKE_AGENT = r"""import json, re, sys
import os
text = sys.stdin.read()
if os.environ.get("FAKE_HANG"):
    open(os.environ["FAKE_HANG"], "a").write("x")
    import time; time.sleep(60)
flaky = os.environ.get("FAKE_FLAKY")
if flaky and not os.path.exists(flaky):
    open(flaky, "w").close()
    print("wrong format")
    out = re.search(r"^OUT: (.+)$", text, re.M)[1].strip()
    open(out, "w").write('{"type": "problem", "class": "X"}')
    sys.exit(0)
out = re.search(r"^OUT: (.+)$", text, re.M)[1].strip()
own = re.findall(r"^- (.+)$", text.split("OWN:")[-1].split("OUT: ")[0], re.M)
with open(out, "w", encoding="utf-8") as h:
    n = 0
    for rel in own:
        for i, line in enumerate(open(rel, encoding="utf-8").read().split("\n"), 1):
            if "return -1" in line:
                n += 1
                h.write(json.dumps({"type": "problem", "grade": "A", "kind": "SILENT-RETURN", "path": rel,
                    "line": i, "check": line.strip(), "source": "external input", "reachable": "Parse",
                    "why": "the caller cannot tell an empty string from null"}) + "\n")
    h.write(json.dumps({"type": "summary", "candidates": n, "problems": n, "keep": 0, "normal": 0,
                        "findings": 0}) + "\n")
"""


def fake_cli(case, name="claude") -> Path:
    d = make_git_dir(case, commit=False)
    (d / "fake.py").write_text(FAKE_AGENT, encoding="utf-8")
    if os.name == "nt":
        (d / f"{name}.bat").write_text(f'@"{sys.executable}" "{d / "fake.py"}" %*\n', encoding="utf-8")
    else:
        p = d / name
        p.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{d / "fake.py"}" "$@"\n', encoding="utf-8")
        p.chmod(0o755)
    old = os.environ["PATH"]
    os.environ["PATH"] = str(d) + os.pathsep + old
    case.addCleanup(lambda: os.environ.__setitem__("PATH", old))
    return d


def problem(**kw):
    r = {"type": "problem", "grade": "A", "kind": "SILENT-RETURN", "path": "src/a.cs", "line": 3,
         "check": "if (s == null) return -1;", "source": "external input", "reachable": "Parse",
         "why": "null and other failures look the same"}
    r.update(kw)
    return r


SUMMARY = {"type": "summary", "candidates": 1, "problems": 1, "keep": 0, "normal": 0, "findings": 0}


def jsonl(*recs) -> str:
    return "".join(json.dumps(r) + "\n" for r in recs)


class MergeTest(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self, commit=False)
        (self.root / "src").mkdir()
        (self.root / "src" / "a.cs").write_text(CODE, encoding="utf-8")

    def merge(self, *recs):
        inp = self.root / "u@m.jsonl"
        inp.write_text(jsonl(*recs, SUMMARY), encoding="utf-8")
        return analysis.merge(self.root, SCHEMA, [inp])

    def test_valid_problem_is_kept(self):
        m = self.merge(problem())
        self.assertEqual(([], []), (m["rejected"], m["errors"]))
        self.assertEqual(1, len(m["problems"]))

    def test_invalid_records_are_rejected(self):
        cases = {"recommendation": problem(why="you should throw here"),
                 "check text not found": problem(check="if (x) throw;"),
                 "extra fields": problem(fix="throw"),
                 "bad kind": problem(kind="STYLE"),
                 "requires returns": problem(kind="AMBIGUOUS-FAILURE"),
                 "at least 2": problem(kind="AMBIGUOUS-FAILURE", returns=[3]),
                 "missing fields": problem(why="")}
        for err, rec in cases.items():
            with self.subTest(err):
                m = self.merge(rec)
                self.assertEqual([], m["problems"])
                self.assertIn(err, m["rejected"][0][2])

    def test_not_json_and_missing_summary(self):
        inp = self.root / "u@m.jsonl"
        inp.write_text("garbage\n", encoding="utf-8")
        m = analysis.merge(self.root, SCHEMA, [inp, self.root / "none.jsonl"])
        self.assertEqual("not JSON", m["rejected"][0][2])
        self.assertEqual(["u@m: no summary record", "none: no output file"], m["errors"])

    def test_ambiguous_failure_with_returns(self):
        m = self.merge(problem(kind="AMBIGUOUS-FAILURE", line=1, check="int Parse(string s)", returns=[3, 4]))
        self.assertEqual(1, len(m["problems"]), m["rejected"])

    def test_models_unite_and_higher_grade_wins(self):
        a, b = self.root / "u@a.jsonl", self.root / "u@b.jsonl"
        a.write_text(jsonl(problem(grade="C", kind="DEFAULT-VALUE"), SUMMARY), encoding="utf-8")
        b.write_text(jsonl(problem(), problem(line=4, check="if (s.Length == 0)"), SUMMARY), encoding="utf-8")
        m = analysis.merge(self.root, SCHEMA, [a, b])
        self.assertEqual([("A", 3), ("A", 4)], [(p["grade"], p["line"]) for p in m["problems"]])

    def test_path_outside_own_is_rejected(self):
        inp = self.root / "u@m.jsonl"
        inp.write_text(jsonl(problem(), SUMMARY), encoding="utf-8")
        m = analysis.merge(self.root, SCHEMA, [inp], {"u@m": {"src/b.cs"}})
        self.assertIn("not in OWN", m["rejected"][0][2])


class ProfileTest(unittest.TestCase):
    def test_every_kind_has_guidance(self):
        self.assertEqual(set(SCHEMA["guidance"]), set(SCHEMA["kinds"]) | {"_"})


class SplitTest(unittest.TestCase):
    def test_module_chunk_and_pack(self):
        root = make_git_dir(self, commit=False)
        for d in ("big", "small1", "small2"):
            (root / d).mkdir()
            (root / d / "package.json").write_text("{}", encoding="utf-8")
        for i in range(3):
            (root / "big" / f"f{i}.js").write_text("x\n" * 59, encoding="utf-8")
        (root / "small1" / "a.js").write_text("x\n" * 9, encoding="utf-8")
        (root / "small2" / "b.js").write_text("x\n" * 9, encoding="utf-8")
        (root / "small2" / "b.test.js").write_text("x\n", encoding="utf-8")
        files = analysis.select(root, ["big", "small1", "small2"])
        self.assertNotIn("small2/b.test.js", files)
        units = analysis.split(root, files, 130)
        self.assertEqual([2, 3], sorted(len(u["files"]) for u in units))
        self.assertTrue(all(u["lines"] <= 130 for u in units))


class AgentsTest(unittest.TestCase):
    def test_commands(self):
        p = make_git_dir(self, commit=False) / "p.md"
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
        log = make_git_dir(self, commit=False) / "out.log"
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
        chat = make_git_dir(self, commit=False) / "s.jsonl"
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
        chat = make_git_dir(self, commit=False) / "rollout.jsonl"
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
        d = make_git_dir(self, commit=False)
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
        d = make_git_dir(self, commit=False)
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
        d = make_git_dir(self, commit=False)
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
        d = make_git_dir(self, commit=False)
        (d / "p.md").write_text("P", encoding="utf-8")
        old = os.environ["PATH"]
        os.environ["PATH"] = str(d)
        self.addCleanup(lambda: os.environ.__setitem__("PATH", old))
        r = agents.call({"id": "j", "backend": "claude", "model": "m", "prompt_file": d / "p.md",
                         "log": d / "l.log"})
        self.assertEqual(agents.MISSING_CODE, r["code"])
        self.assertIn("command not found", (d / "l.log").read_text(encoding="utf-8"))


class TimeoutTest(unittest.TestCase):
    def test_no_timeout_by_default(self):
        self.assertIsNone(agents.timeout_of({}))
        self.assertIsNone(agents.timeout_of({"timeout": None}))
        self.assertEqual(7200, agents.timeout_of({"timeout": 7200}))

    def test_config_takes_any_timeout(self):
        root = make_git_dir(self, commit=False)
        (root / "_echo").mkdir()
        (root / "_echo" / "analysis.json").write_text(json.dumps(
            {"timeout": 36000, "analyses": [{"profile": "defensive-checks", "paths": ["src"]}]}), encoding="utf-8")
        self.assertEqual(36000, analysis.load_config(root)["timeout"])


class NetworkErrorTest(unittest.TestCase):
    def test_network_errors(self):
        for text in ("Error: read ECONNRESET\n", "API Error: 503 Service Unavailable", "socket hang up",
                     "Request timed out.", "overloaded_error"):
            self.assertTrue(agents.network_error(text), text)
        for text in ("Error: something broke\n", "tests failed: 3", ""):
            self.assertFalse(agents.network_error(text), text)


class UsageLimitTest(unittest.TestCase):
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


class GateTest(unittest.TestCase):
    def setUp(self):
        self.root = make_git_dir(self)
        git(self.root, "branch", "-M", "main")
        echo = self.root / "_echo"
        shutil.copytree(SCRIPTS, echo / "scripts")
        # the check takes the worktree from its cwd through echo_lib.gitinfo, as `install` delivers it
        shutil.copytree(ECHO_LIB, echo / "echo_lib", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(BUNDLES / "agents" / "files" / "scripts" / "agents.py", echo / "scripts")
        (echo / "checks").mkdir()
        shutil.copy(BUNDLES / "analysis-gate" / "files" / "checks" / "analysis_gate.py", echo / "checks")
        (echo / "analysis.json").write_text(json.dumps(
            {"models": [{"backend": "claude", "model": "haiku"}], "timeout": 60,
             "analyses": [{"profile": "defensive-checks", "paths": ["src"], "block": ["A"]}]}), encoding="utf-8")
        (self.root / "src").mkdir()
        (self.root / "src" / "a.cs").write_text(CODE, encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "base")
        git(self.root, "checkout", "-q", "-b", "task/x")
        fake_cli(self)

    def gate(self):
        env = {**os.environ, "ECHO_ROOT": str(self.root), "ECHO_PR_BASE": "main"}
        return subprocess.run([sys.executable, str(self.root / "_echo" / "checks" / "analysis_gate.py")],
                              cwd=self.root, env=env, capture_output=True, text=True)

    def test_the_gate_judges_the_worktree_not_echo_root(self):
        other = make_git_dir(self)  # the main checkout: no _echo/analysis.json, nothing to analyze
        self.commit(CODE.replace("return 1;", "return 2;"))  # clean changed lines: the worktree passes
        env = {**os.environ, "ECHO_ROOT": str(other), "ECHO_PR_BASE": "main"}
        r = subprocess.run([sys.executable, str(self.root / "_echo" / "checks" / "analysis_gate.py")],
                           cwd=self.root, env=env, capture_output=True, text=True)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)

    def test_the_analysis_script_with_an_older_core_says_how_to_update_it(self):
        git_info = self.root / "_echo/echo_lib/gitinfo.py"
        git_info.write_text(git_info.read_text(encoding="utf-8").replace("def worktree(", "def was_worktree("),
                            encoding="utf-8")
        r = subprocess.run([sys.executable, str(self.root / "_echo/scripts/analysis.py"), "profiles"], cwd=self.root,
                           capture_output=True, text=True)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("python echo.py install <project>", r.stderr)
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def test_a_bundle_with_an_older_core_says_how_to_update_it(self):
        git_info = self.root / "_echo/echo_lib/gitinfo.py"
        git_info.write_text(git_info.read_text(encoding="utf-8").replace("def worktree(", "def was_worktree("),
                            encoding="utf-8")
        r = subprocess.run([sys.executable, str(self.root / "_echo/checks/analysis_gate.py")], cwd=self.root,
                           env={**os.environ, "ECHO_ROOT": str(self.root)}, capture_output=True, text=True)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("python echo.py install <project>", r.stdout)
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def commit(self, text):
        (self.root / "src" / "a.cs").write_text(text, encoding="utf-8")
        git(self.root, "commit", "-q", "-am", "change")

    def test_blocks_problem_on_changed_line_only(self):
        self.commit(CODE.replace("return 1;", "if (s == \"x\") return -1;\n    return 1;"))
        r = self.gate()
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("src/a.cs:5: A SILENT-RETURN:", r.stdout)
        self.assertNotIn("src/a.cs:3:", r.stdout)
        self.assertIn("full report", r.stdout)
        self.assertIn("Each line is a symptom", r.stdout)
        self.assertEqual(r.stdout.count("SILENT-RETURN: The caller cannot tell"), 1)
        self.assertNotIn("DUPLICATE:", r.stdout)  # guidance only for the kinds found

    def test_passes_when_changed_lines_are_clean(self):
        self.commit(CODE.replace("return 1;", "return 2;"))
        r = self.gate()
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)

    def test_broken_output_runs_again(self):
        self.commit(CODE.replace("return 1;", "if (s == \"x\") return -1;\n    return 1;"))
        flag = self.root.parent / (self.root.name + ".flaky")
        os.environ["FAKE_FLAKY"] = str(flag)
        self.addCleanup(os.environ.pop, "FAKE_FLAKY")
        r = self.gate()
        self.assertTrue(flag.exists())
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("src/a.cs:5: A SILENT-RETURN:", r.stdout)
        self.assertNotIn("not trusted", r.stdout)

    def test_timeout_blocks_and_is_not_run_again(self):
        self.commit(CODE.replace("return 1;", "return 2;"))
        cfg = self.root / "_echo" / "analysis.json"
        cfg.write_text(cfg.read_text(encoding="utf-8").replace('"timeout": 60', '"timeout": 2'), encoding="utf-8")
        starts = self.root.parent / (self.root.name + ".hang")
        os.environ["FAKE_HANG"] = str(starts)
        self.addCleanup(os.environ.pop, "FAKE_HANG")
        r = self.gate()
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("run not trusted", r.stdout)
        self.assertIn("timed out", r.stdout)
        self.assertEqual("x", starts.read_text())

    def test_no_config_fails_loud(self):
        (self.root / "_echo" / "analysis.json").unlink()
        r = self.gate()
        self.assertEqual(1, r.returncode)
        self.assertIn("no _echo/analysis.json", r.stdout)


if __name__ == "__main__":
    unittest.main()
