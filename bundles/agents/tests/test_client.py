"""Machine selection and local calls through the exported client and command. No model access."""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from echo.api import EchoError
from echo.testkit import STAND_COMMANDS, TestCase, module, stand_in

client = module("agents.client")
run = module("agents.run")

CUSTOM = """
import json
import subprocess
import sys
import time
from pathlib import Path


def data(inst):
    return json.loads(Path(inst['home']).read_text())


def health(inst):
    return data(inst).get('healthy', True)


def limits(inst):
    f = Path(inst['home']).with_suffix('.poll')
    with f.open('a') as out:
        print('poll', file=out)
    record = data(inst)
    if 'peer' in record:
        # Both processes have read their initial snapshot before either can write.
        deadline = time.monotonic() + 10
        while not f.with_name(record['peer'] + '.poll').exists():
            if time.monotonic() >= deadline:
                raise TimeoutError('peer did not reach the poll')
            time.sleep(.025)
    return record.get('limits')


def start(inst, model, call):
    if data(inst).get('broken'):
        raise RuntimeError(call['message'])
    with open(call['log'], 'w') as stream:
        return subprocess.Popen([sys.executable, '-c', 'import sys; print(*sys.argv[1:])',
                                 model['model'], model['effort']], stdout=stream), 'agent-session'


def resume(inst, model, session, message):
    assert session == 'agent-session'
    return start(inst, model, inst['_call'])


def classify(inst, log, code):
    return 'other'


def reply(inst, log):
    return Path(log).read_text().strip()


def export(inst, session):
    raise NotImplementedError


def safe_point(inst, session):
    return True


def spend(inst, session, since, until):
    return None
"""


class Calls(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["agents"], local={"requires": {"agents": ">=2"}, "commands": STAND_COMMANDS})
        self.prompt = str(self.p.write("prompt", "private prompt"))
        self.config = {"prompt_file": self.prompt, "tools": False, "task": 7, "message": "secret message",
                       "env": {"PASSWORD": "secret value"}, "agent_tags": ["local", "work"], "model_tag": "high"}
        self.settings = self.p.home / "settings.json"
        self.path = str(self.p.write("adapter.py", CUSTOM))
        self.binding = {"model": "native", "effort": "high"}
        self.models = {"base": {"tags": ["high"], "priority": 2, "runs_on": {"demo": self.binding}}}

    def instance(self, name, remaining=None, **options):
        record = {"limits": {"remaining": remaining, "source": "fake"}, **options}
        home = self.p.write(name + ".json", json.dumps(record))
        return {"type": "demo", "adapter": self.path, "home": str(home), "tags": ["local", "work"]}

    def configure(self, instances, models=None):
        data = {"instances": instances, "models": self.models if models is None else models}
        self.settings.write_text(json.dumps({"agents": data}), encoding="utf-8")
        return self.p.api("agents")

    def events(self, count=1):
        r = self.p.run("agents", "journal", "--task", "7", "--last", str(count))
        self.assertEqual(r.returncode, 0, r.stderr)
        return [json.loads(line) for line in r.stdout.splitlines()]

    def test_hard_filters_order_and_resume(self):
        instances = {"partial": dict(self.instance("a", 1), tags=["local"]),
                     "unknown": dict(self.instance("b"), priority=1),
                     "lower": dict(self.instance("c", 0.2), priority=1),
                     "equal": dict(self.instance("d", 0.7), priority=9),
                     "best": dict(self.instance("e", 0.7), priority=3)}
        other = {"tags": ["high"], "priority": 1, "runs_on": {"codex": self.binding}}
        self.models.update(unavailable=other, wrong=dict(self.models["base"], tags=["low"], priority=1),
                           larger=dict(self.models["base"], priority=3))
        api = self.configure(instances)
        r = client.call(self.config, api=api)
        self.assertEqual((r["instance"], r["model"], r["hops"], r["reply"]), ("best", "base", ["best"], "native high"))
        rows = next(e["candidates"] for e in self.events() if e["event"] == "selection")
        self.assertEqual({(row["instance"], row["model"]) for row in rows},
                         {(n, m) for n in ("unknown", "lower", "equal", "best") for m in ("base", "larger")})
        self.assertNotEqual(r["session"], "agent-session")
        instances["lower"]["priority"] = 0
        instances["equal"]["priority"] = 0
        api = self.configure(instances)
        again = client.call(dict(self.config, session=r["session"]), api=api)
        self.assertEqual((again["outcome"], again["instance"], again["session"]), ("done", "best", r["session"]))
        self.assertEqual((self.p.root / "e.poll").read_text().splitlines(), ["poll"])
        refused = client.call(dict(self.config, session=r["session"], agent_tags=["other"]), api=api)
        self.assertEqual(refused["outcome"], "no_candidate")

    def test_model_priority_precedes_capacity_and_threshold_includes_equality(self):
        slow = self.instance("slow", 0.1)
        full = dict(self.instance("full", 1), type="second")
        self.models["large"] = {"tags": ["high"], "priority": 3, "runs_on": {"second": self.binding}}
        api = self.configure({"slow": slow, "full": full})
        result = client.call(self.config, api=api)
        self.assertEqual((result["instance"], result["model"]), ("slow", "base"))

    def test_expired_reset_and_clock_rollback_force_a_fresh_poll(self):
        api = self.configure({"one": self.instance("one", 0.5)})
        machine = client.Machine(api)
        now = datetime.now(timezone.utc)
        for checked, reset in [(now, (now - timedelta(seconds=1)).isoformat()), (now + timedelta(hours=1), None)]:
            with machine.store.lock():
                state = machine.read()
                state["limits"]["one"] = {"remaining": 0, "checked_at": checked.isoformat(), "resets_at": reset}
                machine.save(state)
            self.assertEqual(client.call(self.config, api=api)["outcome"], "done")
        self.assertEqual((self.p.root / "one.poll").read_text().splitlines(), ["poll", "poll"])

    def test_health_threshold_reservation_and_first_release(self):
        future = datetime.now(timezone.utc) + timedelta(hours=2)
        first = (future - timedelta(hours=1)).isoformat()
        api = self.configure({"dead": self.instance("dead", healthy=False),
                              "low": self.instance("low", 0.09),
                              "wait": self.instance("wait", limits={"resets_at": first}),
                              "taken": self.instance("taken", 1)})
        machine = client.Machine(api)
        with machine.store.lock():
            state = machine.read()
            state["reservations"]["taken"] = {"project": "another", "task": 7, "expires_at": future.isoformat()}
            machine.save(state)
        r = client.call(self.config, api=api)
        self.assertEqual((r["outcome"], r["free_at"], r["hops"]), ("no_candidate", first, []))
        rows = next(e["candidates"] for e in self.events() if e["event"] == "selection")
        self.assertEqual({e["instance"]: e["reasons"] for e in rows},
                         {"dead": ["health"], "low": ["limit"], "wait": ["limit"], "taken": ["reserved"]})

    def test_settings_errors_name_the_broken_field(self):
        ok = self.instance("one")
        broken = str(self.p.write("missing.py", "def health(inst): return True"))
        too_many = [f"tag-{i}" for i in range(33)]
        for change, why in [({"tags": too_many}, r"instances\.one\.tags.*32"),
                            ({"max_parallel": 0}, r"instances\.one\.max_parallel"),
                            ({"adapter": broken}, r"instances\.one\.adapter.*limits"),
                            ({"handoff_at": 1.1}, r"instances\.one\.handoff_at"),
                            ({"type": "codex"}, r"instances\.one\.adapter")]:
            with self.subTest(change=change), self.assertRaisesRegex((ValueError, EchoError), why):
                client.call(self.config, api=self.configure({"one": {**ok, **change}}))
        for kind in ("typo", "demo"):
            missing = {"type": kind, "home": ok["home"]}
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, rf"instances\.two.*{kind}.*adapter"):
                client.call(self.config, api=self.configure({"one": ok, "two": missing}))
        for model, why in [({}, "runs_on"), ({"runs_on": {}}, "runs_on"),
                           ({"runs_on": {"missing": self.binding}}, r"runs_on\.missing"),
                           ({"tags": too_many, "runs_on": {"demo": self.binding}}, "tags.*32")]:
            with self.subTest(model=model), self.assertRaisesRegex((ValueError, EchoError), r"models\.bad.*" + why):
                client.call(self.config, api=self.configure({"one": ok}, {"bad": model}))

    def test_exactly_32_tags_are_usable_on_both_registries(self):
        tags = [f"tag-{i}" for i in range(32)]
        api = self.configure({"one": dict(self.instance("one", .5), tags=tags)},
                             {"base": dict(self.models["base"], tags=tags)})
        result = client.call(dict(self.config, agent_tags=tags, model_tag=tags[-1]), api=api)
        self.assertEqual((result["outcome"], result["instance"], result["model"]), ("done", "one", "base"))

    def test_throwing_adapter_releases_capacity_and_redacts_the_journal(self):
        api = self.configure({"one": self.instance("broken", broken=True)})
        for _ in range(2):
            r = client.call(self.config, api=api)
            self.assertEqual((r["outcome"], r["error"]), ("failed", "RuntimeError"))
        self.assertNotIn("secret", json.dumps(self.events()))

    def test_script_command_has_no_model_or_quota_and_resumes(self):
        cmd = stand_in(self.p, "plain", "import sys, os\nprint(os.environ['ECHO_AGENT_RESUME'], sys.stdin.read())")
        self.configure({"plain": {"type": "script", "command": cmd, "home": str(self.p.home),
                                  "tags": ["local", "work"]}}, {})
        job = self.config.copy()
        del job["model_tag"]
        for turn in range(2):
            path = self.p.write("call.json", json.dumps(job))
            proc = self.p.run("agents", "call", "--config", str(path))
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            r = json.loads(proc.stdout)
            self.assertEqual((r["instance"], r["model"], r["outcome"]), ("plain", None, "done"))
            self.assertIn("secret message", r["reply"])
            if turn == 0:
                job["session"] = r["session"]
                self.assertIn("private prompt", r["reply"])
            else:
                self.assertEqual(job["session"], r["session"])
                self.assertNotIn("private prompt", r["reply"])
            journal = json.dumps(self.events())
            self.assertNotIn("secret", journal)
            self.assertNotIn("private prompt", journal)

    def test_parallel_clients_keep_both_limit_snapshots_and_journal_entries(self):
        self.configure({"a": dict(self.instance("a", .3, peer="b"), tags=["a"]),
                        "b": dict(self.instance("b", .8, peer="a"), tags=["b"])})
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = {}
            for name in ("a", "b"):
                config = dict(self.config, agent_tags=[name])
                path = self.p.write(name + "-call.json", json.dumps(config))
                calls[name] = pool.submit(self.p.run, "agents", "call", "--config", str(path))
            for name, future in calls.items():
                proc = future.result()
                self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
                self.assertEqual(json.loads(proc.stdout)["instance"], name)
        status = self.p.run("agents", "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        state = json.loads(status.stdout)
        self.assertEqual({k: (v["limits"]["remaining"], v["active"]) for k, v in state.items()},
                         {"a": (.3, []), "b": (.8, [])})
        events = self.events(2)
        ids = {e["call"] for e in events if e["event"] == "call"}
        self.assertEqual(len(ids), 2)
        for key in ids:
            log = [e for e in events if e["call"] == key]
            name, = next(e["config"]["agent_tags"] for e in log if e["event"] == "call")
            self.assertEqual([e["instance"] for e in log if e["event"] == "start"], [name])
            self.assertEqual([e["result"]["instance"] for e in log if e["event"] == "result"], [name])

    def test_two_clients_cannot_take_the_last_place(self):
        cmd = stand_in(self.p, "hold", """from pathlib import Path
import time
Path('running').touch()
while not Path('release').exists():
    time.sleep(.025)
""")
        api = self.configure({"one": {"type": "script", "command": cmd, "home": str(self.p.home)}}, {})
        config = {"prompt_file": self.prompt, "timeout": 15, "task": 7}
        path = self.p.write("call.json", json.dumps(config))
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.p.run, "agents", "call", "--config", str(path))
            try:
                end = time.monotonic() + 10
                while not (self.p.root / "running").exists() and time.monotonic() < end and not first.done():
                    time.sleep(.025)
                self.assertTrue((self.p.root / "running").exists())
                self.assertEqual(client.call(config, api=api)["outcome"], "no_candidate")
                rows = next(e["candidates"] for e in self.events() if e["event"] == "selection")
                self.assertEqual(rows[0]["reasons"], ["busy"])
            finally:
                self.p.write("release", "")
            self.assertEqual(first.result().returncode, 0)


FAKE = r"""
import json, os, sys, time
from pathlib import Path

kind, *args = sys.argv[1:]
home = Path(os.environ[{"codex": "CODEX_HOME", "opencode": "XDG_DATA_HOME", "claude": "CLAUDE_CONFIG_DIR"}[kind]])
assert home == Path(__file__).parent.parent / ("account-" + kind)
native = Path(__file__).with_name(kind + ".session")


def check_session(initial_flag, resume_flag):
    if native.exists():
        assert args[args.index(resume_flag) + 1] == native.read_text()
    else:
        native.write_text(args[args.index(initial_flag) + 1])


def emit(**event):
    print(json.dumps(event), flush=True)

if args[0] == "auth":
    if kind == "claude":
        emit(loggedIn=True, email="a@example.org")
    else:
        assert "--standalone" in args
        print(json.dumps([{"id": "test", "connections": [{"type": "credential", "label": "work"}]}]))
elif args[0] == "login":
    assert args[1] == "status"
elif args[0] == "app-server":
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        replies = {"initialize": {}, "account/read": {"account": {"email": "b@example.org"}},
                   "account/rateLimits/read": {"rateLimits": {
                       "primary": {"usedPercent": 12, "resetsAt": int(time.time()) + 3600},
                       "secondary": {"usedPercent": 72, "resetsAt": int(time.time()) + 7200}}}}
        emit(id=request["id"], result=replies[request["method"]])
elif os.environ.get("FAKE_CLI_ERROR"):
    print(os.environ["FAKE_CLI_ERROR"])
    sys.exit(1)
elif kind == "claude":
    check_session("--session-id", "--resume")
    assert "--tools" in args and "stream-json" in args
    emit(type="rate_limit_event", rate_limit_info={"status": "allowed", "utilization": .4,
                                                 "resetsAt": int(time.time()) + 1800})
    emit(type="result", result=sys.stdin.read().strip())
elif kind == "codex":
    assert "--json" in args and "native" in args
    if native.exists():
        assert args[args.index("resume") + 1] == native.read_text()
    else:
        native.write_text("server-thread")
    emit(type="thread.started", thread_id="server-thread")
    emit(type="item.completed", item={"type": "agent_message", "text": sys.stdin.read().strip()})
else:
    check_session("--session", "--session")
    assert "--standalone" in args and "native#high" in args and "--auto" not in args
    emit(type="text", part={"text": Path(args[args.index("-f") + 1]).read_text()})
"""


class FakeCLI(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["agents"])
        self.job = {"prompt_file": str(self.p.write("p", "private prompt")), "tools": False, "model_tag": "high"}
        fake = self.p.write("fake.py", FAKE)
        self.executables = {}
        for kind in ("claude", "codex", "opencode"):
            if os.name == "nt":
                path = self.p.write(kind + ".cmd", f'@"{sys.executable}" "{fake}" {kind} %*\n')
            else:
                path = self.p.write(kind, f'#!/bin/sh\nexec "{sys.executable}" "{fake}" {kind} "$@"\n')
                path.chmod(0o755)
            self.executables[kind] = str(path)
        patch = mock.patch.object(run, "find_exe", side_effect=self.executables.__getitem__)
        patch.start()
        self.addCleanup(patch.stop)

    def account(self, kind):
        inst = {"type": kind, "home": str(self.p.tmp / ("account-" + kind))}
        model = {"tags": ["high"], "runs_on": {kind: {"model": "native", "effort": "high"}}}
        config = {"agents": {"instances": {kind: inst}, "models": {"m": model}}}
        (self.p.home / "settings.json").write_text(json.dumps(config), encoding="utf-8")
        return self.p.api("agents")

    def test_native_sessions_answers_and_limits(self):
        for kind, account, remaining in [("claude", "a@example.org", .6), ("codex", "b@example.org", .28),
                                         ("opencode", [{"provider": "test", "label": "work"}], None)]:
            with self.subTest(kind=kind):
                api = self.account(kind)
                r = client.call(self.job, api=api)
                self.assertEqual(r["outcome"], "done", r)
                self.assertEqual(r["reply"], "private prompt")
                self.assertTrue(r["session"])
                again = client.call({"model_tag": "high", "tools": False, "session": r["session"],
                                     "message": "continue"}, api=api)
                self.assertEqual((again["outcome"], again["instance"], again["session"]), ("done", kind, r["session"]))
                self.assertEqual(again["reply"], "continue")
                status = self.p.run("agents", "status")
                self.assertEqual(status.returncode, 0, status.stderr)
                snapshot = json.loads(status.stdout)[kind]["limits"]
                self.assertEqual((snapshot["remaining"], snapshot["account"]), (remaining, account))
                self.assertIsNone(snapshot["resets_at"])

    def failure(self, api, kind, error, expected):
        result = client.call(dict(self.job, env={"FAKE_CLI_ERROR": error}), api=api)
        self.assertEqual((result["code"], result["instance"]), (1, kind))
        journal = self.p.run("agents", "journal", "--last", "1")
        self.assertEqual(journal.returncode, 0, journal.stderr)
        events = [json.loads(line) for line in journal.stdout.splitlines()]
        self.assertEqual([e["kind"] for e in events if e["event"] == "classification"], [expected])
        return result

    def test_network_and_other_errors_do_not_block_the_account(self):
        for kind in ("claude", "codex", "opencode"):
            api = self.account(kind)
            for expected, error in [("network", "connection reset by peer"), ("other", "invalid argument")]:
                with self.subTest(kind=kind, failure=expected):
                    result = self.failure(api, kind, error, expected)
                    self.assertEqual(result["outcome"], "failed")
                    self.assertNotIn("free_at", result)
            self.assertEqual(client.call(self.job, api=api)["outcome"], "done")

    def test_reactive_limit_blocks_another_call_until_reset(self):
        for kind in ("claude", "codex", "opencode"):
            with self.subTest(kind=kind):
                api = self.account(kind)
                stopped = self.failure(api, kind, "Usage limit reached, try again in 1 hour", "limit")
                self.assertEqual(stopped["outcome"], "limited_wait")
                self.assertGreater(datetime.fromisoformat(stopped["free_at"]), datetime.now(timezone.utc))
                wait = client.call(self.job, api=api)
                self.assertEqual((wait["outcome"], wait["free_at"]), ("no_candidate", stopped["free_at"]))
