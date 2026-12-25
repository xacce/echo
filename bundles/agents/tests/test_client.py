"""Machine selection and local calls through the exported client and command. No model access."""
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from unittest import mock

from echo.api import EchoError
from echo.testkit import STAND_COMMANDS, TestCase, module, stand_in

client = module("agents.client")
tools = module("agents.adapters.tools")
selection = module("agents.selection")
history = module("agents.history")
adapters = module("agents.adapters")
transport = module("agents.transport")
broker = module("agents.broker")
registry = module("agents.registry")
channel_module = module("agents.channel")
supervision = module("agents.supervision")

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
    if 'limits_error' in record:
        raise RuntimeError(record['limits_error'])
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
    return data(inst).get('classification', 'other')


def reply(inst, log):
    return Path(log).read_text().strip()


def export(inst, session):
    raise NotImplementedError


def safe_point(inst, session):
    return True


def spend(inst, session, since, until):
    return data(inst).get("spend")
"""


def interrupted(machine, info, source, job):
    """A previous client left its session behind after the source disappeared."""
    inst = {"name": source, "home": str(machine.store.path), "type": "demo", "host": "local", "_handler": None}
    with machine.store.lock():
        machine.save_session(dict(info, call="previous"), inst, "agent-session", {"head": "original"},
                             filters=selection.filters(job), interrupted=True)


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
        self.models = {"base": {"tags": {"high": 2}, "runs_on": {"demo": self.binding}}}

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

    def test_missing_machine_registry_prints_a_usable_example(self):
        result = self.p.run("agents", "call", "--config", "-", input=json.dumps(self.config))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("settings.json", result.stderr)
        self.assertIn("agents.instances", result.stderr)
        self.assertIn("example", result.stderr)
        example, _ = json.JSONDecoder().raw_decode(result.stderr[result.stderr.index("{"):])
        self.settings.write_text(json.dumps(example), encoding="utf-8")
        # Validate the example through the registry without probing a real CLI.
        supplied = registry.Registry(self.p.api("agents"))
        self.assertTrue(list(supplied.candidates({"model_tag": "high"})))

    def test_machine_can_use_default_model_tags_and_empty_models_explain_the_fix(self):
        instance = {"type": "claude", "home": str(self.p.home)}
        self.settings.write_text(json.dumps({"agents": {"instances": {"a": instance}}}), encoding="utf-8")
        defaults = registry.Registry(self.p.api("agents")).models
        self.assertTrue({"high", "medium", "low"} <= {tag for model in defaults.values() for tag in model["tags"]})
        api = self.configure({"work": self.instance("work")}, {})
        with self.assertRaisesRegex(ValueError, "empty agents.models.*example.*runs_on"):
            registry.Registry(api)

    def test_batch_can_share_one_instance_and_keeps_job_order(self):
        api = self.configure({"only": self.instance("a", 1)})
        jobs = [dict(self.config, id=str(i)) for i in range(3)]
        jobs.append(dict(self.config, id="absent", model_tag="absent"))
        results, _ = client.batch(api, jobs, parallel=3)
        self.assertEqual([(r["id"], r["outcome"]) for r in results],
                         [("0", "done"), ("1", "done"), ("2", "done"), ("absent", "no_candidate")])

    def test_batch_retries_a_busy_peer_even_when_another_instance_has_a_reset_time(self):
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        api = self.configure({"available": self.instance("one", 1),
                              "limited": self.instance("two", limits={"remaining": 0, "resets_at": tomorrow})})
        started, sibling_finished = Event(), Event()
        deadlines = []
        call = client.call

        def hold_lease(progress):
            # The first fake CLI is registered and its quotas are committed before
            # the sibling reads them. Keep the lease until that call returns.
            started.set()
            if not sibling_finished.wait(10):
                raise TimeoutError("the sibling never finished admission")

        def overlap(job, *, api):
            if job["message"] == "first":
                return client.invoke(job, api, api.unit.name, progress=hold_lease)
            try:
                self.assertTrue(started.wait(10), "the first CLI never started")
                result = call(job, api=api)
                if result["outcome"] == "no_candidate":
                    deadlines.append(result["free_at"])
                return result
            finally:
                sibling_finished.set()

        jobs = [dict(self.config, id=i, message=name) for i, name in enumerate(("first", "second"))]
        with mock.patch.object(client, "call", overlap):
            results, _ = client.batch(api, jobs, parallel=2)
        self.assertEqual(deadlines, [None])  # the busy peer comes back long before tomorrow
        blocked, = [e for e in client.Machine(api).journal(None, None, 3)
                    if e["event"] == "selection" and not e["chosen"]]
        self.assertEqual({row["instance"]: row["reasons"] for row in blocked["candidates"]},
                         {"available": ["busy"], "limited": ["limit"]})
        self.assertEqual([(r["id"], r["outcome"], r["hops"]) for r in results],
                         [(0, "done", ["available"]), (1, "done", ["available"])])

    def test_tool_reply_and_session_spend_do_not_depend_on_streaming(self):
        self.configure({"only": self.instance("one", 1, spend={"input": 17})})
        job = dict(self.config, job="tool", tools=True)
        for flags in ([], ["--stream"]):
            result = self.p.run("agents", "call", "--config", "-", *flags, input=json.dumps(job))
            self.assertEqual(result.returncode, 0, result.stderr)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            self.assertEqual(len(rows), 1 + len(flags))
            self.assertEqual(rows[-1]["reply"], "native high")
            self.assertEqual(rows[-1]["spend"], {"input": 17})

    def test_hard_filters_order_and_resume(self):
        instances = {"partial": dict(self.instance("a", 1), tags=["local"]),
                     "unknown": dict(self.instance("b"), priority=1),
                     "lower": dict(self.instance("c", 0.2), priority=1),
                     "equal": dict(self.instance("d", 0.7), priority=9),
                     "best": dict(self.instance("e", 0.7), priority=3)}
        other = {"tags": {"high": 1}, "runs_on": {"codex": self.binding}}
        self.models.update(unavailable=other, wrong=dict(self.models["base"], tags={"low": 1}),
                           larger=dict(self.models["base"], tags={"high": 3}))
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
        self.models["large"] = {"tags": {"high": 3}, "runs_on": {"second": self.binding}}
        api = self.configure({"slow": slow, "full": full})
        result = client.call(self.config, api=api)
        self.assertEqual((result["instance"], result["model"]), ("slow", "base"))

    def test_resume_refuses_a_known_account_switch_even_with_a_spare_instance(self):
        primary = self.instance("one", limits={"account": "original", "remaining": 1})
        api = self.configure({"one": primary})
        first = client.call(self.config, api=api)
        self.assertEqual(first["outcome"], "done")
        resume = dict(self.config, session=first["session"])
        self.p.write("one.json", '{"limits":{"account":null}}')
        unavailable = client.call(resume, api=api)
        self.assertEqual(unavailable["outcome"], "no_candidate")
        self.assertNotEqual(unavailable.get("reason"), "session_account_changed")
        self.p.write("one.json", '{"limits":{"account":"original","remaining":1}}')
        restored = client.call(resume, api=api)
        self.assertEqual((restored["outcome"], restored["session"]), ("done", first["session"]))

        self.p.write("one.json", '{"limits":{"account":"replacement","remaining":1}}')
        api = self.configure({"one": primary, "spare": self.instance("spare", 1)})
        refused = client.call(resume, api=api)
        self.assertEqual((refused["outcome"], refused.get("reason"), refused["hops"]),
                         ("no_candidate", "session_account_changed", []))
        self.p.write("one.json", '{"limits":{"account":"original","remaining":1}}')
        restored = client.call(resume, api=api)
        self.assertEqual((restored["outcome"], restored["session"], restored["instance"]),
                         ("done", first["session"], "one"))

    def test_priority_belongs_to_the_tag(self):
        """opus first for high, astra first for review; each takes the other's place while it is limited."""
        self.models = {"opus": {"tags": {"high": 10, "review": 20}, "runs_on": {"demo": self.binding}},
                       "astra": {"tags": {"review": 10, "high": 20}, "runs_on": {"second": self.binding}}}

        def picked(tag, claude, codex):
            api = self.configure({f"claude-{claude}": self.instance(f"claude-{claude}", claude),
                                  f"codex-{codex}": dict(self.instance(f"codex-{codex}", codex), type="second")})
            r = client.call(dict(self.config, model_tag=tag), api=api)
            return r["instance"].partition("-")[0], r["model"]

        self.assertEqual(picked("high", 1, 1), ("claude", "opus"))
        self.assertEqual(picked("review", 1, 1), ("codex", "astra"))
        self.assertEqual(picked("review", 1, 0), ("claude", "opus"))  # astra limited: opus reviews
        self.assertEqual(picked("high", 0, 1), ("codex", "astra"))  # opus limited: astra writes

    def test_listed_tags_rank_alike_and_too_many_tags_are_refused(self):
        self.models["listed"] = {"tags": ["high"], "runs_on": {"demo": self.binding}}
        self.assertEqual(registry.Registry(self.configure({"one": self.instance("one", 1)})).priority("listed", "high"),
                         100)
        self.models["many"] = {"tags": {f"t{i}": i for i in range(33)}, "runs_on": {"demo": self.binding}}
        with self.assertRaisesRegex(Exception, "up to 32 tags"):
            registry.Registry(self.configure({"one": self.instance("one", 1)}))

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

    def test_client_result_carries_short_why_for_busy_limit_and_unmatched_tags(self):
        reset = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(minute=5, second=0, microsecond=0)
        limited_api = self.configure({"one": self.instance("one", limits={"resets_at": reset.isoformat()})})
        limited = client.call(self.config, api=limited_api)
        self.assertEqual((limited["outcome"], limited["free_at"], limited["why"]),
                         ("no_candidate", reset.isoformat(), f"limit until {reset.strftime('%H:%M')}"))
        api = self.configure({"matt-flow": self.instance("matt-flow", 1)})
        job = client.normalize(self.config, self.p.root)
        with ExitStack() as leases:
            channel, answer = self.decide_call(api, job, "holder")
            self.assertEqual(answer["chosen"], ["matt-flow", "base"])
            leases.enter_context(channel.lease(answer["key"]))
            busy = client.call(self.config, api=api)
            self.assertEqual((busy["outcome"], busy["free_at"], busy["why"]),
                             ("no_candidate", None, "busy: matt-flow 1/1 (max_parallel)"))
        unmatched = client.call(dict(self.config, agent_tags=["matt-flow"]), api=api)
        self.assertEqual((unmatched["outcome"], unmatched["free_at"], unmatched["why"]),
                         ("no_candidate", None, "no instance has tags matt-flow"))
        hit = {"kind": "limit", "resets_at": reset.isoformat()}
        limited_api = self.configure({"hit": self.instance("hit", .9, classification=hit)})
        waited = client.call(self.config, api=limited_api)
        self.assertEqual((waited["outcome"], waited["free_at"], waited["why"]),
                         ("limited_wait", reset.isoformat(), f"limit until {reset.strftime('%H:%M')}"))
        both_api = self.configure({"a-busy": self.instance("a-busy", 1),
                                   "b-limit": self.instance("b-limit", limits={"resets_at": reset.isoformat()})})
        job = client.normalize(self.config, self.p.root)
        with ExitStack() as leases:
            channel, answer = self.decide_call(both_api, job, "both-holder")
            self.assertEqual(answer["chosen"], ["a-busy", "base"])
            leases.enter_context(channel.lease(answer["key"]))
            both = client.call(self.config, api=both_api)
            # the busy one may be free any moment: the other's quota date is not the time to ask again
            self.assertEqual((both["outcome"], both["free_at"], both["why"]),
                             ("no_candidate", None, f"limit: b-limit until {reset.strftime('%H:%M')}; "
                                              "busy: a-busy 1/1 (max_parallel)"))

    def test_resume_combines_source_and_alternative_reasons_and_dedupes_models(self):
        reset = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(minute=5, second=0, microsecond=0)
        clock = reset.strftime("%H:%M")
        job = client.normalize(self.config, self.p.root)
        api = self.configure({"a": self.instance("a", .9),
                              "b": self.instance("b", limits={"resets_at": reset.isoformat()})})
        first = client.call(self.config, api=api)
        self.assertEqual((first["outcome"], first["instance"]), ("done", "a"))
        with ExitStack() as leases:
            channel, answer = self.decide_call(api, job, "resume-holder")
            self.assertEqual(answer["chosen"], ["a", "base"])
            leases.enter_context(channel.lease(answer["key"]))
            follow = client.call(dict(self.config, session=first["session"]), api=api)
            self.assertEqual((follow["outcome"], follow["free_at"], follow["why"]),
                             ("no_candidate", None,
                              f"limit: b until {clock}; busy: a 1/1 (max_parallel)"))

        # Both full: neither named reason is lost merely because it has no release time.
        api = self.configure({"c": self.instance("c", .9), "d": self.instance("d", .8)})
        first = client.call(self.config, api=api)
        with ExitStack() as leases:
            for name in ("holder-c", "holder-d"):
                channel, answer = self.decide_call(api, job, name)
                self.assertEqual(answer["chosen"][0], name[-1])
                leases.enter_context(channel.lease(answer["key"]))
            follow = client.call(dict(self.config, session=first["session"]), api=api)
            self.assertEqual((follow["outcome"], follow["free_at"], follow["why"]),
                             ("no_candidate", None,
                              "busy: c 1/1 (max_parallel), d 1/1 (max_parallel)"))

        # Two matching models on one full instance are one named reason, not two.
        models = {**self.models, "other": {"tags": {"high": 1}, "runs_on": {"demo": self.binding}}}
        api = self.configure({"m": self.instance("m", 1)}, models)
        with ExitStack() as leases:
            channel, answer = self.decide_call(api, job, "model-holder")
            self.assertEqual(answer["chosen"][0], "m")
            leases.enter_context(channel.lease(answer["key"]))
            busy = client.call(self.config, api=api)
            self.assertEqual((busy["outcome"], busy["why"]),
                             ("no_candidate", "busy: m 1/1 (max_parallel)"))
        fact = {"name": "m", "reasons": ["limit"], "problem": None, "busy": None, "reserved_at": None}
        times = [datetime(2030, 1, 1, 14, 5, tzinfo=timezone.utc),
                 datetime(2030, 1, 1, 14, 5, tzinfo=timezone.utc),
                 datetime(2030, 1, 1, 15, 0, tzinfo=timezone.utc)]
        self.assertEqual(selection.explain([{**fact, "limit_at": at} for at in times]),
                         "limit until 14:05, 15:00")

    def test_resume_pinned_session_and_limit_exit_keep_only_their_own_named_reasons(self):
        reset = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(minute=5, second=0, microsecond=0)
        later = reset + timedelta(hours=1)
        clock, later_clock = reset.strftime("%H:%M"), later.strftime("%H:%M")
        job = client.normalize(self.config, self.p.root)

        # Both limited: each limit keeps its instance name and its own reset.
        api = self.configure({"e": self.instance("e", limits={"resets_at": reset.isoformat()}),
                              "f": self.instance("f", limits={"resets_at": later.isoformat()})})
        both = client.call(self.config, api=api)
        self.assertEqual((both["outcome"], both["free_at"], both["why"]),
                         ("no_candidate", reset.isoformat(), f"limit: e until {clock}, f until {later_clock}"))

        # A hits its limit: the exit names only A, the reservation names B once, with no stale probe.
        hit = {"kind": "limit", "resets_at": reset.isoformat()}
        api = self.configure({"g": self.instance("g", .9, classification=hit),
                              "h": self.instance("h", limits={"resets_at": later.isoformat()})})
        waited = client.call(self.config, api=api)
        self.assertEqual((waited["outcome"], waited["free_at"], waited["why"]),
                         ("limited_wait", reset.isoformat(), f"limit: g until {clock}, h until {later_clock}"))

        # A session pinned to i cannot move to j just because only j has the new tag.
        api = self.configure({"i": self.instance("i", .9),
                              "j": dict(self.instance("j", 1), tags=["matt-flow"])})
        first = client.call(dict(self.config, agent_tags=["local", "work"]), api=api)
        self.assertEqual((first["outcome"], first["instance"]), ("done", "i"))
        moved = client.call(dict(self.config, session=first["session"], agent_tags=["matt-flow"]), api=api)
        self.assertEqual((moved["outcome"], moved["free_at"], moved["why"]),
                         ("no_candidate", None, "session instance i does not match tags matt-flow"))

    def test_wait_keeps_unconfirmed_rejected_network_and_modelless_reasons(self):
        reset = datetime(2030, 1, 1, 14, 5, tzinfo=timezone.utc)
        later = datetime(2030, 1, 1, 15, 0, tzinfo=timezone.utc)

        def invocation():
            return client.Invocation(mock.Mock(deadline=None), {}, None, {}, None)

        inv = invocation()
        inv.set_source({"why_reasons": [{"instance": "a", "reason": "limit", "until": reset.isoformat()}]})
        inv.wait_until = reset.isoformat()
        inv.add_source({"why_reasons": [{"instance": "b", "reason": "limit", "until": later.isoformat()}]})
        inv.earliest_wait(later.isoformat())
        self.assertEqual(inv.wait_until, reset.isoformat())
        self.assertEqual(inv.wait_why(), "limit: a until 14:05, b until 15:00")

        inv = invocation()
        inv.set_source({"why_reasons": [{"instance": "a", "reason": "busy", "text": "a 1/1 (max_parallel)"}]})
        inv.skipped.add("b")
        inv.add_rejected("b", {"why_reasons": [{"instance": "b", "reason": "limit", "until": later.isoformat()}]})
        inv.wait_until = later.isoformat()
        inv.set_alternatives({"why": "", "why_reasons": []})
        self.assertEqual(inv.wait_why(), "limit: b until 15:00; busy: a 1/1 (max_parallel)")

        inv = invocation()
        inv.set_alternatives({"why_reasons": [{"instance": "b", "reason": "limit", "until": later.isoformat()}]})
        inv.network_until = {"a": reset.isoformat()}
        self.assertEqual(inv.wait_why(), "limit: b until 15:00; network: a until 14:05")
        inv.network_until = {"a": "2000-01-01T00:00:00Z"}
        self.assertEqual(inv.wait_why(), "limit until 15:00")
        self.assertEqual(inv.network_until, {})

        command = stand_in(self.p, "plainmatch", "print('plain')")
        api = self.configure({"plain": {"type": "script", "command": command, "home": str(self.p.home),
                                        "tags": ["local", "work"]}},
                             {"tagged": {"tags": {"high": 1}, "runs_on": {"script": {"model": "x"}}}})
        none = client.call(self.config, api=api)
        self.assertEqual((none["outcome"], none["free_at"], none["why"]),
                         ("no_candidate", None, "no instance runs model tag high"))
        first = client.call(dict(self.config, model_tag=None), api=api)
        self.assertEqual((first["outcome"], first["instance"]), ("done", "plain"))
        pinned = client.call(dict(self.config, session=first["session"]), api=api)
        self.assertEqual((pinned["outcome"], pinned["free_at"], pinned["why"]),
                         ("no_candidate", None, "session instance plain has no model with tag high"))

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

    def test_settings_alone_enforce_registry_bounds_before_loading_adapters(self):
        inst = self.instance("one")
        for field, change in [("tags", {"tags": ["x"] * 33}), ("handoff_at", {"handoff_at": 2})]:
            with self.subTest(field=field), self.assertRaisesRegex(EchoError, r"instances\.one\." + field):
                _ = self.configure({"one": {**inst, **change}}).settings
        with self.assertRaisesRegex(EchoError, r"models\.bad\.runs_on"):
            _ = self.configure({"one": inst}, {"bad": {"runs_on": {}}}).settings

    def test_project_call_keeps_owner_authorization_in_the_parent(self):
        parent = {"ECHO_OWNER": "1", "ECHO_HOME": str(self.p.home), "PYTHONIOENCODING": "ascii"}
        original = dict(parent)
        with mock.patch.object(Path, "cwd", return_value=self.p.root), mock.patch.object(os, "environ", parent), \
                mock.patch.object(subprocess, "run", return_value=mock.Mock(stdout='{"outcome":"done"}')) as run:
            self.assertEqual(client.call(self.config)["outcome"], "done")
        run.assert_called_once()
        child = run.call_args.kwargs["env"]
        self.assertNotIn("ECHO_OWNER", child)
        self.assertEqual(child["ECHO_HOME"], original["ECHO_HOME"])
        self.assertEqual(child["PYTHONIOENCODING"], "utf-8")
        self.assertEqual(parent, original)

    def test_owner_and_first_worktree_snapshot_survive_resume(self):
        agents = self.configure({"one": self.instance("one")})
        local = self.p.api("local")
        config = dict(self.config, task=None)
        original = self.p.git("rev-parse", "HEAD")
        self.p.write("user-file", "already here")
        r = client.call(config, api=local)
        follow = dict(config, session=r["session"])
        with self.assertRaisesRegex(ValueError, "unit"):
            client.call(follow, api=agents)
        refused = self.p.run("agents", "call", "--config", "-", input=json.dumps(follow))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("unit", refused.stderr)
        self.p.git("add", "user-file")
        self.p.git("commit", "-qm", "later change")
        self.p.write("later", "new")
        self.assertEqual(client.call(follow, api=local)["outcome"], "done")
        store = agents.store("calls")
        saved = json.loads((store.path / "sessions" / (r["session"] + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(saved["unit"], "local")
        self.assertEqual(saved["baseline"]["head"], original)
        self.assertIn("user-file", saved["baseline"]["status"])
        self.assertNotIn("later", saved["baseline"]["status"])
        outside = client.call(dict(config, cwd=str(self.p.tmp)), api=local)
        record = store.path / "sessions" / (outside["session"] + ".json")
        self.assertEqual(json.loads(record.read_text())["baseline"], {"head": None, "status": None, "root": None})

    def test_session_rejections_end_the_journal_and_home_changes_drop_the_old_quota(self):
        api = self.configure({"one": self.instance("first", .6)})
        first = client.call(self.config, api=api)
        machine = client.Machine(api)
        with machine.store.lock():
            state = machine.read()
            state["limits"]["one"].update(remaining=0, exhausted=True)
            machine.save(state)
        api = self.configure({"one": self.instance("second", .8)})
        for sid in ("0" * 32, first["session"]):
            with self.assertRaises(ValueError):
                client.call(dict(self.config, session=sid), api=api)
            last = self.events()[-1]
            self.assertEqual(last["event"], "result")
            self.assertEqual(last["result"]["stage"], "session")
            self.assertIn("session", last["result"]["reason"])
        self.assertEqual(client.call(self.config, api=api)["outcome"], "done")

    def test_project_task_journal_includes_only_its_expired_reservations(self):
        api = self.configure({"one": self.instance("one")})
        other = self.project(units=["agents"])
        machine = client.Machine(api)
        with machine.store.lock():
            state = machine.read()
            for name, project in [("here", api.project.common_dir), ("other", other.api("agents").project.common_dir)]:
                state["reservations"][name] = {"project": str(project), "task": 7,
                                              "expires_at": "2000-01-01T00:00:00Z"}
            machine.save(state)
        self.assertEqual(client.call(self.config, api=api)["outcome"], "done")
        self.assertEqual([e["instance"] for e in self.events(10) if e["event"] == "reservation_expired"], ["here"])
        proc = other.run("agents", "journal", "--task", "7", env={"ECHO_HOME": str(self.p.home)})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([json.loads(line)["instance"] for line in proc.stdout.splitlines()], ["other"])

    def limited_pair(self):
        now = datetime.now(timezone.utc)
        soon = (now + timedelta(minutes=1)).isoformat()
        later = (now + timedelta(hours=1)).isoformat()
        hit = {"kind": "limit", "resets_at": later}
        api = self.configure({"a": self.instance("a", .9, classification=hit),
                              "b": self.instance("b", limits={"resets_at": soon}),
                              "c": dict(self.instance("c", 1), tags=["elsewhere"])})
        first = client.call(self.config, api=api)
        self.assertEqual((first["outcome"], first["free_at"]), ("limited_wait", soon))
        self.assertEqual(client.call(self.config, api=api)["free_at"], soon)
        return api, first["session"], soon, later

    def test_limited_wait_and_resume_use_the_earliest_eligible_reset(self):
        api, sid, soon, _ = self.limited_pair()
        follow = client.call(dict(self.config, session=sid), api=api)
        self.assertEqual((follow["outcome"], follow["free_at"]), ("no_candidate", soon))

    def test_limited_wait_uses_the_earliest_eligible_reset_but_resume_is_pinned(self):
        api, sid, _, later = self.limited_pair()
        # Native admission is pinned to the owner even when b resets sooner.
        info = {"call": "resume", "task": 7, "unit": None, "session": sid, "project": str(api.project.common_dir)}
        channel = client.Channel(api, info)
        session = channel.send("session")["session"]
        job = client.normalize(dict(self.config, session=sid, log=self.p.root / "resume.log"), self.p.root)
        _, answer = client.decide(channel, job, session=session)
        self.assertEqual(session["instance"], "a")
        self.assertIsNone(answer["chosen"])
        self.assertEqual(answer["free_at"], later)

        # Without an eligible handoff target the client must wait for that owner.
        instances = json.loads(self.settings.read_text(encoding="utf-8"))["agents"]["instances"]
        instances["b"]["tags"] = ["elsewhere"]
        follow = client.call(dict(self.config, session=sid), api=self.configure(instances))
        self.assertEqual((follow["outcome"], follow["free_at"]), ("no_candidate", later))

    def test_exhaustion_without_reset_is_distinct_from_threshold_and_freshness(self):
        api = self.configure({"one": dict(self.instance("one", .5, classification="limit"), handoff_at=0)})
        first = client.call(self.config, api=api)
        self.assertEqual(first["outcome"], "limited_wait")
        record = client.Machine(api).read()["limits"]["one"]
        self.assertIsNone(record["resets_at"])
        self.assertEqual(selection.timestamp(first["free_at"]) - selection.timestamp(record["checked_at"]),
                         timedelta(seconds=900))
        refused = client.call(self.config, api=api)
        self.assertEqual((refused["outcome"], refused["free_at"]), ("no_candidate", first["free_at"]))

    def test_threshold_change_reinterprets_windows_and_future_reset_does_not_skip_poll(self):
        inst = dict(self.instance("one"), handoff_at=.5)
        now = selection.now()
        reset = now + timedelta(hours=6)
        snapshot = selection.snapshot({"remaining": .3, "windows": [[.3, reset.timestamp()]],
                                       "resets_at": reset.isoformat()}, now, inst)
        self.assertTrue(selection.stale(snapshot, now + timedelta(hours=2), 300))
        self.assertEqual(selection.effective(snapshot, inst, now)["resets_at"], reset.isoformat())
        self.assertIsNone(selection.effective(snapshot, dict(inst, handoff_at=.1), now)["resets_at"])

    def test_log_cannot_alias_input(self):
        alias = self.p.root / "alias"
        os.link(self.prompt, alias)
        api = self.configure({"one": self.instance("one")})
        with self.assertRaisesRegex(ValueError, "log"):
            client.call(dict(self.config, log=str(alias)), api=api)
        self.assertEqual(Path(self.prompt).read_text(), "private prompt")

    def test_log_cannot_overwrite_machine_files_or_a_hardlink_to_them(self):
        api = self.configure({"one": self.instance("one")})
        first = client.call(self.config, api=api)
        root = api.store("calls").path
        files = [root / "state.json", root / "journal.jsonl", root / "sessions" / (first["session"] + ".json")]
        before = [p.read_bytes() for p in files]
        alias = self.p.root / "hardlink"
        os.link(files[0], alias)
        for log in [*files, alias]:
            with self.subTest(log=log), self.assertRaisesRegex(ValueError, "log"):
                client.call(dict(self.config, log=str(log)), api=api)
        self.assertEqual([p.read_bytes() for p in files], before)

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
            self.assertEqual(r["stage"], "start")
            self.assertEqual(r["reason"], "agent start failed")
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

    def test_replacing_script_command_does_not_send_a_session_to_the_new_handler(self):
        old = stand_in(self.p, "old", "print('old')")
        new = stand_in(self.p, "new", "from pathlib import Path\nPath('misdirected').touch()")
        instance = {"type": "script", "command": old, "home": str(self.p.home)}
        job = {"prompt_file": self.prompt, "task": 7, "tools": False}
        first = client.call(job, api=self.configure({"one": instance}, {}))
        self.assertEqual(first["reply"], "old")
        api = self.configure({"one": dict(instance, command=new)}, {})
        with self.assertRaisesRegex(ValueError, "session handler"):
            client.call(dict(job, session=first["session"], message="secret message"), api=api)
        self.assertFalse((self.p.root / "misdirected").exists())
        self.assertNotIn("secret message", json.dumps(self.events()))
        self.assertIn("handler", self.events()[-1]["result"]["reason"])

    def test_external_adapter_path_and_optional_binding_must_both_match(self):
        code = CUSTOM + """
def session_binding(inst):
    return inst["command"]


def resume(inst, model, session, message):
    Path(inst["home"]).with_suffix(".received").touch()
    return start(inst, model, inst["_call"])
"""
        first_path = self.p.write("first.py", code)
        second_path = self.p.write("second.py", code)
        instance = dict(self.instance("identity"), adapter=str(first_path), command="first")
        first = client.call(self.config, api=self.configure({"one": instance}))
        self.assertEqual(first["outcome"], "done")
        follow = dict(self.config, session=first["session"])
        marker = self.p.root / "identity.received"
        for change in ({"adapter": str(second_path)}, {"command": "second"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "session handler"):
                client.call(follow, api=self.configure({"one": {**instance, **change}}))
            self.assertFalse(marker.exists())
        alias = self.p.root / "_echo" / ".." / first_path.name
        same = self.configure({"one": dict(instance, adapter=str(alias))})
        self.assertEqual(client.call(follow, api=same)["outcome"], "done")
        self.assertTrue(marker.exists())

    def test_modelless_adapter_receives_original_baseline_and_can_journal_metadata(self):
        code = CUSTOM + """
modelless = True


def start(inst, model, call):
    inst["_event"]("agent_baseline", head=inst["_baseline"]["head"])
    with open(call["log"], "w") as stream:
        return subprocess.Popen([sys.executable, "-c", "print('ok')"], stdout=stream), "agent-session"
"""
        path = self.p.write("plain.py", code)
        api = self.configure({"one": dict(self.instance("custom"), adapter=str(path))}, {})
        head = self.p.git("rev-parse", "HEAD")
        job = {"prompt_file": self.prompt, "task": 7, "tools": False}
        first = client.call(job, api=api)
        self.assertEqual(first["outcome"], "done")
        self.p.git("commit", "--allow-empty", "-qm", "later")
        again = client.call(dict(job, session=first["session"]), api=api)
        self.assertEqual(again["outcome"], "done")
        events = [e for e in self.events(2) if e["event"] == "agent_baseline"]
        self.assertEqual([(e["session"], e["head"]) for e in events], [(first["session"], head)] * 2)

    def test_script_selects_the_caller_only_outside_git_and_refuses_a_foreign_clone(self):
        command = stand_in(self.p, "where", "print('ran')")
        api = self.configure({"one": {"type": "script", "command": command, "home": str(self.p.home)}}, {})
        job = {"prompt_file": self.prompt, "task": 7, "tools": False, "cwd": str(self.p.tmp)}
        self.assertEqual(client.call(job, api=api)["reply"], "ran")
        event = next(e for e in self.events() if e["event"] == "worktree")
        self.assertEqual((Path(event["root"]), event["in_git"]), (self.p.root, False))
        other = self.project(units=["agents"])
        result = client.call(dict(job, cwd=str(other.root)), api=api)
        self.assertEqual((result["outcome"], result["error"], result["hops"]), ("failed", "EchoError", []))
        event = next(e for e in self.events() if e["event"] == "worktree")
        self.assertEqual((Path(event["root"]).resolve(), event["in_git"]), (other.root.resolve(), True))
        self.assertIn("worktree of the calling clone", result["reason"])
        self.assertEqual(self.events()[-1]["result"]["reason"], result["reason"])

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

    def test_lost_reply_and_delayed_delivery_do_not_admit_twice(self):
        api = self.configure({"one": self.instance("one", .8)})
        machine = client.Machine(api)
        requests = []
        machine.poller = broker.Poller(api, machine, Event())

        def disconnected(root, request):
            if request["op"] != "admit":
                return machine.dispatch(request)
            self.assertNotIn("secret", json.dumps(request))
            requests.append(request)
            if len(requests) == 1:
                machine.decide(request, broker=123)
            else:
                self.assertIn("error", machine.decide(requests[0]))
            raise transport.Unavailable("connection lost")

        with mock.patch.object(transport, "discover", return_value={"version": 2}), \
                mock.patch.object(transport, "exchange", side_effect=disconnected):
            for _ in range(2):
                self.assertEqual(client.call(self.config, api=api)["outcome"], "done")
        events = self.events(2)
        self.assertEqual([e["broker"] for e in events if e["event"] == "selection"], [123, None])
        self.assertEqual(sum(e["event"] == "start" for e in events), 2)
        self.assertFalse(machine.read()["active"])
        expired = selection.now() + timedelta(minutes=2)
        with machine.store.lock():
            state = machine.read()
            machine.prune(state, expired)
            self.assertFalse(state["pending"])

    @contextmanager
    def admitted(self, api, prepared, info, log, *, reservation=None):
        channel = client.Channel(api, info)
        answer = channel.decide("admit", prepared, dict(self.config, log=log), reservation=reservation)
        if not answer["chosen"]:
            yield None, channel, None
            return
        with channel.lease(answer["key"]):
            yield tuple(answer["chosen"]), channel, answer["key"]

    def decide_call(self, api, job, name):
        info = {"call": name, "session": name, "task": 7, "unit": None,
                "project": str(api.project.common_dir)}
        channel = client.Channel(api, info)
        log = str(self.p.root / (name + ".log"))
        channel.event("call", config={"log": log})
        _, answer = client.decide(channel, dict(job, log=log))
        return channel, answer

    def test_dead_socket_with_live_pid_cannot_discard_offline_preparation(self):
        api = self.configure({"one": self.instance("one", .8)})
        pid = os.getpid()
        with socket.socket() as closed:
            closed.bind((transport.LOCAL, 0))  # Bound, never listening.
            for version in (2, 99):
                address = {"pid": pid, "birth": client.process.birth(pid), "version": version,
                           "secret": "00" * 32, "port": closed.getsockname()[1]}
                # The discovery interval elapses while local health runs.
                decide = client.Channel.decide

                def after_interval(channel, *args, **kwargs):
                    channel.discover_after = 0
                    return decide(channel, *args, **kwargs)

                with self.subTest(version=version), mock.patch.object(transport, "discover", return_value=address), \
                        mock.patch.object(client.Channel, "decide", after_interval):
                    result = client.call(self.config, api=api)
                    self.assertEqual((result["instance"], result["outcome"]), ("one", "done"))
                    events = client.Machine(api).journal(None, None, 1)
                    self.assertNotIn("prepare_retry", [e["event"] for e in events])
                    self.assertIn("broker_unavailable", [e["event"] for e in events])

    def test_resume_on_source_invalidates_old_reservation_and_its_receipt(self):
        # No live successor until the explicit reservation below.
        api = self.configure({"x": self.instance("x", .9, classification="network"),
                              "y": self.instance("y", .6, healthy=False)})
        first = client.call(self.config, api=api)
        sid = first["session"]
        self.p.write("y.json", json.dumps({"limits": {"remaining": .6}}))
        info = {"call": "takeover", "session": sid, "project": str(api.project.common_dir), "task": 7, "unit": None}
        job = dict(client.normalize(self.config, self.p.root), log=str(self.p.root / "agent.log"))
        channel = client.Channel(api, info)
        machine = channel.local
        with mock.patch.object(machine, "dispatch", wraps=machine.dispatch) as dispatch:
            grant = client.decide(channel, job, source="x")[1]["reservation"]
            request = dispatch.call_args.args[0]
        self.assertEqual(grant["source_call"], machine.session(sid, {})["call"])
        self.assertEqual(grant["instance"], "y")
        self.p.write("x.json", json.dumps({"limits": {"remaining": .9}}))
        resumed = client.call(dict(self.config, session=sid), api=api)
        self.assertEqual((resumed["instance"], resumed["outcome"]), ("x", "done"))
        current = machine.session(sid, {})
        self.assertNotEqual(current["call"], grant["source_call"])
        self.assertFalse(current["interrupted"])
        self.assertFalse(machine.snapshot()["reservations"])
        self.assertIn("superseded", machine.dispatch(request)["error"])
        with self.assertRaisesRegex(ValueError, "reservation"):
            client.decide(channel, job, reservation=grant["token"])
        self.assertEqual(machine.session(sid, {}), current)

    def test_interrupted_publication_replays_one_grant_and_one_start_and_exit(self):
        api = self.configure({"y": self.instance("y", .6)})
        info = {"call": "next", "session": "sid", "project": str(api.project.common_dir), "task": 7, "unit": None}
        job = dict(client.normalize(self.config, self.p.root), log=str(self.p.root / "agent.log"))
        channel = client.Channel(api, info)
        machine = channel.local
        interrupted(machine, info, "x", job)
        channel.event("call", config={"log": job["log"]})
        with mock.patch.object(machine, "dispatch", wraps=machine.dispatch) as dispatch, \
                mock.patch.object(machine, "publish", side_effect=OSError("lost writer")), \
                self.assertRaisesRegex(OSError, "lost writer"):
            client.decide(channel, job, source="x")
        committed = machine.snapshot()["reservations"]["y"]
        successor = client.Machine(api)
        replay = successor.dispatch(dispatch.call_args.args[0])
        self.assertEqual(replay["reservation"], committed)
        _, admitted = client.decide(channel, job, reservation=committed["token"])
        with channel.lease(admitted["key"]):
            for op in ("start", "exit"):
                request = {"op": op, "info": info, "key": admitted["key"], "contract": registry.CONTRACT,
                           "native": "new-session",
                           "baseline": {}, "code": 0}
                write = machine.store.write

                def die_before_ack(path, data):
                    if path == "state.json" and "outbox" not in json.loads(data):
                        raise OSError("lost after append")
                    return write(path, data)

                with mock.patch.object(machine.store, "write", side_effect=die_before_ack), \
                        self.assertRaisesRegex(OSError, "lost after append"):
                    machine.dispatch(request)
                successor.dispatch(request)
        raw = [json.loads(line) for line in (machine.store.path / "journal.jsonl").read_bytes().splitlines()]
        self.assertEqual([r["token"] for r in raw if r["event"] == "reserved"], [committed["token"]])
        self.assertEqual([r["event"] for r in raw if r["event"] in ("start", "exit")], ["start", "exit"])
        self.assertEqual(len({r["event_id"] for r in raw}), len(raw))
        self.assertEqual(machine.session("sid", {})["native"], "new-session")
        self.assertNotIn("outbox", machine.snapshot())

    def test_repeated_delivery_of_call_and_result_preserves_intervening_events(self):
        api = self.configure({"one": self.instance("one", .8)})
        machine = client.Machine(api)
        info = {"call": "call", "session": "sid", "project": str(api.project.common_dir), "task": 7, "unit": None}

        def lost(address, request):
            machine.dispatch(request)
            if request["event"] == "call":
                with machine.store.lock():
                    machine.event("selection", **info, chosen=["one", "base"])
            raise transport.Unavailable("reply lost after append")

        with mock.patch.object(transport, "discover", return_value={"version": 2}), \
                mock.patch.object(transport, "exchange", side_effect=lost) as send:
            client.Channel(api, info).event("call", config={"log": str(self.p.root / "agent.log")})
            client.Channel(api, info).event("result", result={"code": 0})
        self.assertEqual(send.call_count, 2)
        events = [row for row in machine.journal(info["project"], 7, 1) if row["event"] != "broker_unavailable"]
        self.assertEqual([e["event"] for e in events], ["call", "selection", "result"])
        self.assertNotEqual(events[0]["event_id"], events[-1]["event_id"])

    def test_only_interrupted_sessions_can_reserve_with_original_filters(self):
        api = self.configure({"x": self.instance("x", .9), "y": self.instance("y", .6)})
        result = client.call(self.config, api=api)
        machine = client.Machine(api)
        project = str(api.project.common_dir)
        owner = {"project": project, "task": 7, "unit": None}
        saved = machine.session(result["session"], owner)
        self.assertEqual((saved["instance"], saved["native"], saved["interrupted"]), ("x", "agent-session", False))
        info = dict(owner, session=result["session"], call="next")
        job = client.normalize(self.config, self.p.root)
        with self.assertRaisesRegex(ValueError, "interrupted"):
            client.reserve(api, job, info, "x")
        self.p.write("x.json", json.dumps({"classification": "limit"}))
        self.p.write("y.json", json.dumps({"healthy": False}))
        limited = client.call(dict(job, session=result["session"]), api=api)
        self.assertEqual(limited["outcome"], "limited_wait")
        self.p.write("y.json", json.dumps({"limits": {"remaining": .6}}))
        for changed, source in [(dict(job, tools=True), "x"), (dict(job, agent_tags=[]), "x"), (job, "y")]:
            with self.assertRaisesRegex(ValueError, "original filters"):
                client.reserve(api, changed, info, source)
        grant = client.reserve(api, dict(job, agent_tags=["work", "local", "work"]), info, "x")["reservation"]
        self.assertEqual((grant["instance"], grant["filters"]), ("y", selection.filters(job)))

    def test_live_handoff_survives_the_source_exit_in_its_original_call(self):
        api = self.configure({"x": self.instance("x", .9), "y": self.instance("y", .6)})
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(api.project.common_dir)}
        job = dict(client.normalize(self.config, self.p.root), log=str(self.p.root / "agent.log"))
        channel = client.Channel(api, info)
        _, admitted = client.decide(channel, job)
        with channel.lease(admitted["key"]):
            key = admitted["key"]
            channel.send("start", key=key, native="early", baseline={"head": "original"})
            machine = channel.local
            with machine.store.lock():
                state = machine.load()
                state["limits"]["x"]["remaining"] = .01
                machine.save(state)
            grant = client.handoff(channel, job, key, "x")["reservation"]
            channel.send("exit", key=key, code=0, native="final", baseline={})
            channel.send("finish", key=key, kind="other", observed=None, success=True)
        self.assertEqual(machine.session("a", {})["native"], "final")
        _, admitted = client.decide(channel, job, reservation=grant["token"])
        with channel.lease(admitted["key"]):
            self.assertEqual(admitted["chosen"], ["y", "base"])

    def test_handoff_claim_keeps_filters_even_when_the_same_model_has_both_tags(self):
        instances = {"x": self.instance("x", .9), "y": self.instance("y", .6)}
        self.models["base"]["tags"]["low"] = 2
        api = self.configure(instances)
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(api.project.common_dir)}
        job = client.normalize(self.config, self.p.root)
        job["log"] = str(self.p.root / "agent.log")
        channel = client.Channel(api, info)
        _, admitted = client.decide(channel, job)
        with channel.lease(admitted["key"]):
            channel.send("finish", key=admitted["key"], kind="limit", observed={"remaining": 0}, success=False)
            grant = client.handoff(channel, job, admitted["key"], "x")["reservation"]
        self.assertEqual(grant["filters"], selection.filters(job))
        for change in ({"tools": True}, {"agent_tags": []}, {"model_tag": "low"}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "reservation"):
                client.decide(channel, dict(job, **change), reservation=grant["token"])
        instances["y"]["tags"].remove("work")
        channel = client.Channel(self.configure(instances), info)
        for claim in (job, dict(job, tools=True, model_tag="low", agent_tags=[])):
            with self.assertRaisesRegex(ValueError, "reservation"):
                client.decide(channel, claim, reservation=grant["token"])
        self.assertEqual(channel.snapshot()["reservations"]["y"], grant)

    def test_reservation_expiry_release_and_atomic_claim_without_broker(self):
        api = self.configure({"source": self.instance("a", 1), "target": self.instance("b", .8),
                              "wrong": dict(self.instance("c", 1), tags=["other"])})
        machine = client.Machine(api)
        job = client.normalize(self.config, self.p.root)
        job["log"] = str(self.p.root / "agent.log")
        info = {"call": "call", "session": "session", "task": 7, "unit": None, "project": str(api.project.common_dir)}
        interrupted(machine, info, "source", job)
        first = client.reserve(api, job, info, "source")["reservation"]
        self.assertEqual(first["instance"], "target")
        self.assertFalse(machine.release(dict(info, project="elsewhere"), first["token"]))
        self.assertTrue(machine.release(info, first["token"]))
        second = client.reserve(api, job, info, "source")["reservation"]
        self.assertFalse(machine.release(info, first["token"]))
        previous = machine.read()
        prepared = client.prepare(api, client.Registry(api), job, previous)
        with mock.patch.object(selection, "now", return_value=selection.timestamp(second["expires_at"])):
            with self.assertRaisesRegex(ValueError, "expired"):
                with self.admitted(api, prepared, info, job["log"], reservation=second["token"]):
                    self.fail("expired reservation admitted")
        third = client.reserve(api, job, info, "source")["reservation"]
        with self.admitted(api, prepared, info, job["log"], reservation=third["token"]) as (pair, _, key):
            self.assertEqual(pair, ("target", "base"))
            state = machine.read()
            self.assertNotIn("target", state["reservations"])
            self.assertEqual(state["active"][key]["session"], info["session"])

    def test_clock_rollback_cannot_extend_a_reservation_across_broker_replacement(self):
        api = self.configure({"y": self.instance("y", .9)})
        job = dict(client.normalize(self.config, self.p.root), log=str(self.p.root / "agent.log"))
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(api.project.common_dir)}
        channel = client.Channel(api, info)
        interrupted(channel.local, info, "x", job)
        with mock.patch.object(channel.local, "dispatch", wraps=channel.local.dispatch) as dispatch:
            grant = client.decide(channel, job, source="x")[1]["reservation"]
            request = dispatch.call_args.args[0]
        earlier = selection.now() - timedelta(hours=1)
        with mock.patch.object(selection, "now", return_value=earlier):
            replacement = client.Channel(api, info)
            self.assertIn("expired", replacement.local.dispatch(request)["error"])
            with self.assertRaisesRegex(ValueError, "reservation"):
                client.decide(replacement, job, reservation=grant["token"])
            other = dict(info, session="b", task=8, call="b")
            interrupted(replacement.local, other, "x", job)
            fresh = client.reserve(api, job, other, "x")["reservation"]
            self.assertNotEqual(fresh["token"], grant["token"])
            self.assertTrue(replacement.local.release(other, fresh["token"]))

    def test_lost_and_late_reservation_replies_cannot_confirm_a_reassigned_target(self):
        api = self.configure({"y": self.instance("y", .8)})
        machine = client.Machine(api)
        machine.poller = broker.Poller(api, machine, Event())
        job = client.normalize(self.config, self.p.root)
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(api.project.common_dir)}
        rival = client.Channel(api, dict(info, task=8, call="b", session="b"))
        for owner in (info, rival.info):
            interrupted(machine, owner, "x", job)
        for lost in (True, False):
            with self.subTest(lost=lost), mock.patch.object(selection, "now", return_value=datetime.now(timezone.utc)) as clock:
                # The actual lease is shorter than the request's retry window.
                config = json.loads(self.settings.read_text(encoding="utf-8"))
                config["agents"]["reserve_seconds"] = 1
                self.settings.write_text(json.dumps(config), encoding="utf-8")
                grants = []

                def delayed(address, request):
                    reply = machine.decide(request, broker=123)
                    altered = dict(request, filters=dict(request["filters"], tools=True))
                    self.assertIn("id reused", machine.decide(altered)["error"])
                    grants.append(reply["reservation"])
                    clock.return_value += timedelta(seconds=3)
                    grants.append(client.decide(rival, job, source="x")[1]["reservation"])
                    if lost:
                        raise transport.Unavailable("reply lost")
                    return reply

                addresses = iter([{"version": 2}])
                with mock.patch.object(transport, "discover", side_effect=lambda root: next(addresses, None)), \
                        mock.patch.object(transport, "exchange", side_effect=delayed), \
                        self.assertRaisesRegex(ValueError, "expired"):
                    client.reserve(api, job, info, "x")
                self.assertNotEqual(grants[0]["token"], grants[1]["token"])
                self.assertEqual(machine.snapshot()["reservations"]["y"], grants[1])
                self.assertTrue(rival.send("release", token=grants[1]["token"])["released"])

    def test_reservation_requires_the_exact_owner_token_account_and_model(self):
        models = dict(self.models, other={"tags": ["low"], "runs_on": {"demo": {"model": "other"}}})
        api = self.configure({"y": self.instance("y", .8)}, models)
        job = client.normalize(self.config, self.p.root)
        job["log"] = str(self.p.root / "agent.log")
        info = {"call": "a", "session": "a", "project": str(api.project.common_dir), "task": 7, "unit": None}
        channel = client.Channel(api, info)
        interrupted(client.Machine(api), info, "x", job)
        grant = client.reserve(api, job, info, "x")["reservation"]
        token = grant["token"]
        for tag in ("high", "low"):
            _, refused = client.decide(channel, dict(job, model_tag=tag))
            self.assertIsNone(refused["chosen"])
            self.assertEqual(refused["free_at"], grant["expires_at"])
        for who, tag, claim in [(info, "low", token), (info, "high", "forged"),
                                (dict(info, project="another"), "high", token)]:
            with self.subTest(who=who, tag=tag, token=claim), self.assertRaisesRegex(ValueError, "reservation"):
                client.decide(client.Channel(api, who), dict(job, model_tag=tag), reservation=claim)
        self.assertEqual(channel.snapshot()["reservations"]["y"], grant)
        _, admitted = client.decide(channel, job, reservation=token)
        with channel.lease(admitted["key"]):
            self.assertEqual(admitted["chosen"], ["y", "base"])
        with self.assertRaisesRegex(ValueError, "reservation"):
            client.decide(channel, job, reservation=token)

        second = client.reserve(api, job, info, "x")["reservation"]
        self.p.write("y.json", json.dumps({"limits": {"remaining": .9, "account": "replacement"}}))
        with mock.patch.object(selection, "now", return_value=selection.now() + timedelta(seconds=301)), \
                self.assertRaisesRegex(ValueError, "reservation"):
            client.decide(channel, job, reservation=second["token"])
        self.assertEqual(channel.snapshot()["reservations"]["y"], second)

    def test_local_admission_reprepares_when_capacity_changes_during_health(self):
        entry = dict(self.instance("x", .8), max_parallel=2)
        api = self.configure({"x": entry})
        job = client.normalize(self.config, self.p.root)
        info = {"project": str(api.project.common_dir), "task": 8, "call": "a", "session": "a"}
        prepared = client.prepare(api, client.Registry(api), job, client.Machine(api).snapshot())
        prepare = client.prepare

        def change_capacity(*args, **kwargs):
            result = prepare(*args, **kwargs)
            if entry["max_parallel"] == 2:
                entry["max_parallel"] = 1
                self.configure({"x": entry})
            return result

        with self.admitted(api, prepared, info, "a"), mock.patch.object(client, "prepare", side_effect=change_capacity):
            self.assertEqual(client.call(self.config, api=api)["outcome"], "no_candidate")
        self.assertIn("prepare_retry", [e["event"] for e in self.events()])

    def test_format_upgrade_preserves_sessions_and_fences_old_writers(self):
        api = self.configure({"one": self.instance("one", .9)})
        store = api.store("calls")
        store.write(".format", '{"format":1}')
        store.write("state.json", '{"active":{"old":{}}}')
        store.write("sessions/example.json", '{"native":"old-session"}')
        sid = "1" * 32
        inst = client.Registry(api).instances["one"]
        base = {"root": str(self.p.root), "head": self.p.git("rev-parse", "HEAD"), "status": "original"}
        session = {"project": str(api.project.common_dir), "unit": None, "task": 7, "call": "old", "session": sid,
                   "instance": "one", "type": inst["type"], "home": inst["home"], "native": "agent-session",
                   "account": None, "handler": adapters.session_binding(adapters.load(inst), inst), "baseline": base}
        store.write(f"sessions/{sid}.json", json.dumps(session))
        with self.assertRaisesRegex(EchoError, "recover.*old set.*expire.*stop.*upgrade.*--stopped"):
            client.Machine(self.p.api("agents"))
        refused = self.p.run("agents", "upgrade", "--stopped")
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(json.loads((store.path / ".format").read_bytes())["format"], 1)
        store.write("state.json", '{"active":{}}')
        upgraded = self.p.run("agents", "upgrade", "--stopped")
        self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
        self.assertEqual(client.Machine(api).session("example", {})["native"], "old-session")
        self.p.git("commit", "--allow-empty", "-qm", "later")
        resumed = client.call(dict(self.config, session=sid), api=api)
        self.assertEqual((resumed["outcome"], resumed["session"]), ("done", sid))
        self.assertEqual(client.Machine(api).session(sid, {})["baseline"], base)
        saved = client.Machine(api).session(sid, {})
        self.assertEqual(saved["host"], "local")
        self.assertEqual(saved["native"], "agent-session")
        self.assertEqual(json.loads((store.path / ".format").read_bytes())["format"], 3)
        for version in (1, 2):
            legacy = type(store)("agents", "calls", {"format": version}, store.path)
            with self.assertRaisesRegex(EchoError, "newer"):
                legacy.open()

    def test_format_two_upgrade_refuses_outstanding_publication_and_keeps_quota(self):
        api = self.configure({"one": self.instance("one", .9)})
        store = api.store("calls")
        store.write(".format", '{"format":2}')
        state = {"outbox": {"events": [{}]}, "limits": {"one": {"remaining": .4}}}
        store.write("state.json", json.dumps(state))
        blocked = self.p.run("agents", "upgrade", "--stopped")
        self.assertNotEqual(blocked.returncode, 0)
        self.assertEqual(json.loads((store.path / ".format").read_bytes())["format"], 2)
        del state["outbox"]
        store.write("state.json", json.dumps(state))
        for _ in range(2):
            upgraded = self.p.run("agents", "upgrade", "--stopped")
            self.assertEqual(upgraded.returncode, 0, upgraded.stderr)
        self.assertEqual(client.Machine(api).snapshot()["limits"], state["limits"])
        with self.assertRaisesRegex(EchoError, "newer"):
            type(store)("agents", "calls", {"format": 2}, store.path).open()

    def test_native_session_replacement_keeps_the_first_baseline_and_one_hop(self):
        api = self.configure({"a": self.instance("a", .9), "b": self.instance("b", .5)})
        first = client.call(self.config, api=api)
        machine = client.Machine(api)
        owner = {"project": str(api.project.common_dir), "task": 7, "unit": None}
        info = dict(owner, session=first["session"], call="next")
        target = client.Registry(api).instances["b"]
        target["_handler"] = adapters.session_binding(adapters.load(target), target)
        with machine.store.lock():
            old = machine.session(first["session"], owner)
            for native in ("initial", "confirmed"):
                machine.save_session(info, target, native, {"head": "later"})
            current = machine.session(first["session"], owner)
        self.assertEqual(current["baseline"], old["baseline"])
        self.assertEqual((current["instance"], current["native"]), ("b", "confirmed"))
        self.assertEqual([(h["from"], h["to"], h["native"]) for h in current["history"]],
                         [("a", "b", "agent-session")])

    def test_limit_survives_either_exit_order_on_two_parallel_places(self):
        for order in [("limit", "other"), ("other", "limit")]:
            with self.subTest(order=order):
                api = self.configure({"one": dict(self.instance(order[0], .8), max_parallel=2, handoff_at=0)})
                machine = client.Machine(api)
                registry = client.Registry(api)
                pairs = [("one", "base")]
                choice = selection.Selection(registry, pairs, {"one": ""})
                with machine.store.lock():
                    previous = machine.read()
                updates = {"one": selection.snapshot({"remaining": .8}, selection.now(), registry.instances["one"])}
                first = {"project": str(api.project.common_dir), "task": 7, "call": "a", "session": "a"}
                second = dict(first, task=8, call="b", session="b")
                prepared = client.polling.Prepared(choice, previous, updates)
                with self.admitted(api, prepared, first, "a") as a, self.admitted(api, prepared, second, "b") as b:
                    for (_, channel, key), kind in zip((a, b), order):
                        observed = {"remaining": 0 if kind == "limit" else .7}
                        channel.send("finish", key=key, kind=kind, observed=observed, success=False)
                self.assertEqual(client.call(self.config, api=api)["outcome"], "no_candidate")

    def test_only_one_trial_can_enter_after_an_unknown_reset(self):
        api = self.configure({"one": dict(self.instance("one"), max_parallel=2)})
        registry = client.Registry(api)
        machine = client.Machine(api)
        inst = registry.instances["one"]
        choice = selection.Selection(registry, [("one", "base")], {"one": ""})
        now = selection.now()
        record = selection.snapshot({"remaining": 0}, now, inst)
        record.update(exhausted=True, retry_at=now.isoformat())
        with machine.store.lock():
            previous = machine.read()
            previous["limits"]["one"] = record
            machine.save(previous)
        first = {"project": str(api.project.common_dir), "task": 7, "call": "a", "session": "a"}
        second = dict(first, call="b", session="b")
        prepared = client.polling.Prepared(choice, previous, {})
        with self.admitted(api, prepared, first, "a") as a:
            self.assertEqual(a[0], ("one", "base"))
            with self.admitted(api, prepared, second, "b") as b:
                self.assertIsNone(b[0])
            a[1].send("finish", key=a[2], kind="other", observed=None, success=True)
        self.assertEqual(client.call(self.config, api=api)["outcome"], "done")

    def test_late_exit_cannot_charge_the_replacement_account(self):
        api = self.configure({"one": self.instance("home")})
        machine = client.Machine(api)
        registry = client.Registry(api)
        inst = registry.instances["one"]
        inst["_account"] = "previous"
        pairs = [("one", "base")]
        choice = selection.Selection(registry, pairs, {"one": ""})
        info = {"project": str(api.project.common_dir), "task": 7, "call": "a", "session": "a"}
        updates = {"one": selection.snapshot({"remaining": .8}, selection.now(), inst)}
        prepared = client.polling.Prepared(choice, machine.read(), updates)
        with self.admitted(api, prepared, info, "a") as (_, channel, key):
            replacement = selection.snapshot({"remaining": .6}, selection.now(), dict(inst, _account="new"))
            with machine.store.lock():
                state = machine.read()
                state["limits"]["one"] = replacement
                machine.save(state)
            channel.send("finish", key=key, kind="limit", observed={"remaining": 0}, success=False)
        with machine.store.lock():
            self.assertEqual(machine.read()["limits"]["one"], replacement)

    def test_a_slow_custom_check_given_up_on_is_stopped_with_its_children(self):
        # A custom check runs in an isolated child: health under a caller's deadline, limits with no broker.
        for stage, limit in (("health", {"timeout": 30}), ("limits", {})):
            with self.subTest(stage=stage):
                marker = self.p.tmp / (stage + ".hung")
                adapter = self.p.write(stage + ".py", CUSTOM + f"""
import os, subprocess, sys
checked = {stage}

def {stage}(inst):
    marker = Path({str(marker)!r})
    if inst["name"] == "one":
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        marker.with_suffix(".tmp").write_text(json.dumps([os.getpid(), child.pid]))
        marker.with_suffix(".tmp").replace(marker)
        time.sleep(60)
    end = time.monotonic() + 20
    while not marker.exists() and time.monotonic() < end:
        time.sleep(.025)
    return checked(inst)
""")
                api = self.configure({name: dict(self.instance(name), adapter=str(adapter), priority=rank)
                                      for rank, name in enumerate(("one", "two"))})
                with mock.patch.object(client.polling, "PATIENCE_SECONDS", .1):
                    result = client.call(dict(self.config, **limit), api=api)
                self.assertEqual((result["outcome"], result["instance"]), ("done", "two"), result)
                pids = json.loads(marker.read_text())
                end = time.monotonic() + 5
                while any(map(client.process.birth, pids)) and time.monotonic() < end:
                    time.sleep(.025)
                self.assertEqual([bool(client.process.birth(pid)) for pid in pids], [False, False])

    def test_timeout_stops_a_custom_agents_child_in_a_shared_process_group(self):
        worker = self.p.write("worker.py", """import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
Path("child.pid").write_text(str(child.pid))
time.sleep(20)
""")
        code = CUSTOM + """
def start(inst, model, call):
    child = subprocess.Popen([sys.executable, "worker.py"], cwd=call["cwd"])
    return child, "worker"
"""
        adapter = self.p.write("tree.py", code)
        api = self.configure({"one": dict(self.instance("one"), adapter=str(adapter))})
        result = client.call(dict(self.config, timeout=2), api=api)
        self.assertEqual(result["code"], 124)
        pid = int(worker.with_name("child.pid").read_text())
        deadline = time.monotonic() + 3
        while client.process.birth(pid) is not None and time.monotonic() < deadline:
            time.sleep(.025)
        self.assertIsNone(client.process.birth(pid))

    def test_lost_client_does_not_release_a_live_cli_or_its_log(self):
        cmd = stand_in(self.p, "hold", """from pathlib import Path
import time
Path('running').touch()
while not Path('release').exists():
    time.sleep(.025)
Path('ended').touch()
""")
        one = {"type": "script", "command": cmd, "home": str(self.p.home), "tags": ["first"], "max_parallel": 1}
        api = self.configure({"one": one, "two": dict(one, tags=["second"])}, {})
        config = {"prompt_file": self.prompt, "log": str(self.p.root / "shared.log"), "agent_tags": ["first"],
                  "timeout": 12}
        path = self.p.write("call.json", json.dumps(config))
        proc = subprocess.Popen(api.command("agents", "call", ["--config", str(path)]), cwd=self.p.root,
                                env=api.env(), stdout=subprocess.DEVNULL)
        try:
            end = time.monotonic() + 8
            while not (self.p.root / "running").exists() and proc.poll() is None and time.monotonic() < end:
                time.sleep(.025)
            self.assertTrue((self.p.root / "running").exists())
            proc.kill()
            proc.wait(timeout=5)
            self.assertEqual(client.call(config, api=api)["outcome"], "no_candidate")
            with self.assertRaisesRegex(ValueError, "log"):
                client.call(dict(config, agent_tags=["second"]), api=api)
            events = client.Machine(api).journal(None, None, 1)
            refusal, = [e for e in events if e["event"] == "selection"]
            self.assertIsNone(refusal["chosen"])
            self.assertEqual(refusal["reason"], events[-1]["result"]["reason"])
            candidate, = refusal["candidates"]
            self.assertEqual((candidate["instance"], candidate["reasons"]), ("two", ["log"]))
        finally:
            self.p.write("release", "")
            proc.wait(timeout=5)
        end = time.monotonic() + 8
        while time.monotonic() < end:
            status = self.p.run("agents", "status")
            self.assertEqual(status.returncode, 0, status.stderr)
            if not json.loads(status.stdout)["one"]["active"]:
                break
            time.sleep(.05)
        self.assertTrue((self.p.root / "ended").exists())
        self.assertFalse(json.loads(status.stdout)["one"]["active"])

    def test_recovery_rechecks_a_renewal_or_late_pid_during_confirmation(self):
        api = self.configure({"one": self.instance("one", .8)})
        machine = client.Machine(api)
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(api.project.common_dir)}
        job = dict(client.normalize(self.config, self.p.root), log=str(self.p.root / "agent.log"))
        channel = client.Channel(api, info)
        _, admitted = client.decide(channel, job)
        key = admitted["key"]
        channel.send("launching", key=key)
        with machine.store.lock():
            state = machine.read()
            item = state["active"][key]
            item["lease_until"] = "2001-01-01T00:00:00Z"
            machine.prune(state, selection.now())
            self.assertTrue(item["unconfirmed"])
            machine.save(state)
        with self.assertRaisesRegex(ValueError, "no unconfirmed"):
            machine.recover("a", lambda lines: self.fail("live client"))
        channel.send("renew", key=key)
        self.assertNotIn("unconfirmed", machine.snapshot()["active"][key])

        def resumed(lines):
            channel.send("renew", key=key)
            return True

        def started(lines):
            pid = os.getpid()
            channel.send("started", key=key, pid=pid, birth=client.process.birth(pid), pgid=None)
            return True

        for confirm in (resumed, started):
            with machine.store.lock():
                state = machine.read()
                state["active"][key].pop("client", None)
                machine.save(state)
            with self.assertRaisesRegex(ValueError, "changed during recovery"):
                machine.recover("a", confirm)
            self.assertNotIn("unconfirmed", machine.snapshot()["active"][key])
        with self.assertRaisesRegex(ValueError, "no unconfirmed"):
            machine.recover("a", lambda lines: True)
        self.assertTrue(client.process.running(machine.snapshot()["active"][key]))
        self.assertEqual(client.call(self.config, api=api)["outcome"], "no_candidate")

    def test_owner_can_recover_only_an_unconfirmed_launch_after_client_death(self):
        code = CUSTOM + """
def start(inst, model, call):
    import os
    os._exit(43)
"""
        adapter = self.p.write("lost.py", code)
        api = self.configure({"one": dict(self.instance("one"), adapter=str(adapter))})
        proc = self.p.run("agents", "call", "--config", "-", input=json.dumps(self.config))
        self.assertEqual(proc.returncode, 43)
        machine = client.Machine(api)
        active, = machine.read()["active"].values()
        self.assertTrue(active["launching"])
        self.assertEqual(client.call(self.config, api=api)["outcome"], "no_candidate")
        with self.assertRaisesRegex(ValueError, "declined"):
            machine.recover(active["call"], lambda lines: False)
        self.assertTrue(machine.read()["active"])
        machine.recover(active["call"], lambda lines: True)
        self.assertFalse(machine.read()["active"])
        self.assertEqual([e["call"] for e in self.events(2) if e["event"] == "recovered"], [active["call"]])
        with self.assertRaisesRegex(ValueError, "no unconfirmed"):
            machine.recover(active["call"], lambda lines: True)

    def test_wrapper_exit_does_not_release_a_live_descendant(self):
        self.p.write("descendant.py", """import time
from pathlib import Path
Path('running').touch()
while not Path('release').exists():
    time.sleep(.025)
""")
        command = stand_in(self.p, "wrapper", """import os, subprocess, sys
from pathlib import Path
Path('wrapper.pid').write_text(str(os.getpid()))
subprocess.Popen([sys.executable, 'descendant.py'], stdin=subprocess.DEVNULL,
                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
""")
        api = self.configure({"one": {"type": "script", "command": command, "home": str(self.p.home),
                                      "max_parallel": 1}}, {})
        job = {"prompt_file": self.prompt, "timeout": 12}
        proc = subprocess.Popen(api.command("agents", "call", ["--config", str(self.p.write("job", json.dumps(job)))]),
                                cwd=self.p.root, env=api.env(), stdout=subprocess.DEVNULL)
        try:
            end = time.monotonic() + 8
            while not (self.p.root / "running").exists() and proc.poll() is None and time.monotonic() < end:
                time.sleep(.025)
            self.assertTrue((self.p.root / "running").exists())
            wrapper = int((self.p.root / "wrapper.pid").read_text())
            while client.process.birth(wrapper) is not None and time.monotonic() < end:
                time.sleep(.025)
            self.assertIsNone(client.process.birth(wrapper))
            proc.kill()
            proc.wait(timeout=5)
            self.assertEqual(client.call(job, api=api)["outcome"], "no_candidate")
        finally:
            self.p.write("release", "")
            proc.wait(timeout=5)
        end = time.monotonic() + 5
        machine = client.Machine(api)
        while time.monotonic() < end:
            with machine.store.lock():
                state = machine.read()
                machine.prune(state, selection.now())
                machine.save(state)
            if not state["active"]:
                break
            time.sleep(.05)
        self.assertFalse(state["active"])

    def test_two_clients_cannot_take_the_last_place(self):
        cmd = stand_in(self.p, "hold", """from pathlib import Path
import time
Path('running').touch()
while not Path('release').exists():
    time.sleep(.025)
""")
        api = self.configure({"one": {"type": "script", "command": cmd, "home": str(self.p.home),
                                      "max_parallel": 1}}, {})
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

    def test_script_without_max_parallel_runs_two_calls_at_once(self):
        cmd = stand_in(self.p, "both", """from pathlib import Path
import sys, time
name = sys.stdin.read().strip()
Path("seen-" + name).touch()
end = time.monotonic() + 30  # serialized calls never meet; this outlasts two CLI start-ups under load
while not (Path("seen-a").exists() and Path("seen-b").exists()):
    if time.monotonic() >= end:
        sys.exit(1)
    time.sleep(.025)
print("ran-" + name)
""")
        api = self.configure({"one": {"type": "script", "command": cmd, "home": str(self.p.home)}}, {})
        configs = {name: self.p.write("call-" + name + ".json", json.dumps(
            {"prompt_file": str(self.p.write("prompt-" + name, name)), "task": 7, "timeout": 45}))
            for name in ("a", "b")}
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = {name: pool.submit(self.p.run, "agents", "call", "--config", str(path))
                     for name, path in configs.items()}
            results = {name: future.result() for name, future in calls.items()}
        for name in ("a", "b"):
            proc = results[name]
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            result = json.loads(proc.stdout)
            self.assertEqual((result["outcome"], result["reply"]), ("done", "ran-" + name))

    def test_instance_types_default_parallel_limits(self):
        command = stand_in(self.p, "defaults", "print('defaults')")
        api = self.configure({"script": {"type": "script", "command": command, "home": str(self.p.home)},
                              "capped": {"type": "script", "command": command, "home": str(self.p.home),
                                         "max_parallel": 2},
                              "model": self.instance("model")})
        status = self.p.run("agents", "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        rows = json.loads(status.stdout)
        self.assertEqual({name: row["max_parallel"] for name, row in rows.items()},
                         {"script": None, "capped": 2, "model": 1})

    def test_script_without_max_parallel_admits_many_calls_at_once(self):
        command = stand_in(self.p, "many", "print('many')")
        api = self.configure({"one": {"type": "script", "command": command, "home": str(self.p.home)}}, {})
        job = client.normalize({"prompt_file": self.prompt, "task": 7, "tools": False}, self.p.root)
        with ExitStack() as leases:
            for index in range(5):
                channel, answer = self.decide_call(api, job, "call" + str(index))
                self.assertEqual(answer["chosen"], ["one", None])
                leases.enter_context(channel.lease(answer["key"]))

    def test_script_max_parallel_two_makes_the_third_call_busy(self):
        command = stand_in(self.p, "capped", "print('capped')")
        api = self.configure({"one": {"type": "script", "command": command, "home": str(self.p.home),
                                      "max_parallel": 2}}, {})
        job = client.normalize({"prompt_file": self.prompt, "task": 7, "tools": False}, self.p.root)
        with ExitStack() as leases:
            for index in range(2):
                channel, answer = self.decide_call(api, job, "call" + str(index))
                self.assertEqual(answer["chosen"], ["one", None])
                leases.enter_context(channel.lease(answer["key"]))
            channel, answer = self.decide_call(api, job, "third")
            self.assertIsNone(answer["chosen"])
            self.assertIsNone(answer["free_at"])
        event = next(e for e in self.events(1) if e["event"] == "selection")
        self.assertEqual([row["reasons"] for row in event["candidates"]], [["busy"]])

    def test_model_instance_without_max_parallel_still_admits_one(self):
        api = self.configure({"one": self.instance("one", .8)})
        job = client.normalize(self.config, self.p.root)
        with ExitStack() as leases:
            channel, answer = self.decide_call(api, job, "first")
            self.assertEqual(answer["chosen"], ["one", "base"])
            leases.enter_context(channel.lease(answer["key"]))
            channel, answer = self.decide_call(api, job, "second")
            self.assertIsNone(answer["chosen"])
            self.assertIsNone(answer["free_at"])
        event = next(e for e in self.events(1) if e["event"] == "selection")
        self.assertEqual([row["reasons"] for row in event["candidates"]], [["busy"]])


HANDOFF = CUSTOM + r'''
def log_event(inst, *args):
    with (Path(inst["home"]).parent / "trace").open("a") as out:
        print(json.dumps([inst["name"], *args]), file=out)


def launch(inst, mode, native, message):
    call = inst["_call"]
    log_event(inst, mode, native, message)
    if data(inst).get("broken"):
        raise OSError("private failure")
    with open(call["log"], "w") as stream:
        return subprocess.Popen([sys.executable, "worker.py", inst["name"], mode],
                                cwd=call["cwd"], stdout=stream), native


def start(inst, model, call):
    return launch(inst, "start", inst["name"] + "-id", Path(call["prompt_file"]).read_text() + call["message"])


def resume(inst, model, session, message):
    if message.startswith("Handoff confirmed"):
        if inst["_call"]["tools"]:
            partial = data(inst).get("ignore") or data(inst).get("note_limit")
            Path(message.split("file: ")[1].splitlines()[0]).write_text("partial note" if partial else "private progress")
        else:
            marker = next(line for line in message.splitlines() if line.startswith("HANDOFF-"))
            Path(inst["home"]).with_suffix(".marker").write_text(marker)
        return launch(inst, "note", session, message)
    if data(inst).get("reject"):
        raise ValueError("native session refused")
    return launch(inst, "resume", session, message)


def observed_limits(inst, log):
    if data(inst).get("live"):
        return {"remaining": .02}


def classify(inst, log, code):
    options = data(inst)
    if options.get("note_limit") and Path(log).read_text().strip() == "note":
        return "limit"
    return options.get("classification", "other")


def safe_point(inst, session):
    marker = Path(inst["home"]).with_suffix(".busy")
    if marker.exists():
        log_event(inst, "busy")
        marker.unlink()
        return False
    log_event(inst, "safe")
    return True


def export(inst, session):
    log_event(inst, "export", session)
    path = Path(inst["home"]).with_suffix(".jsonl")
    path.write_text('{"role":"user","text":"old task","reasoning":"hidden"}\n'
                    '{"role":"tool_result","id":"a","output":"123456789"}\n')
    return path


def import_(inst, history):
    turns = [json.loads(line) for line in Path(history).read_text().splitlines()]
    log_event(inst, "import", turns)
    options = data(inst)
    if options.get("disappear"):
        Path(inst["home"]).write_text('{"healthy":false}')
    if options.get("lost_quota"):
        Path(inst["home"]).write_text('{"limits":{"remaining":0}}')
    if options.get("clean"):
        raise NotImplementedError()
    return inst["name"] + "-import"
'''

WORKER = """
import json, sys, time
from pathlib import Path
name, mode = sys.argv[1:]
config = json.loads(Path(name + ".json").read_text())
if mode == "note" and Path(name + ".marker").exists():
    print(Path(name + ".marker").read_text())
print(mode, flush=True)
if mode == "start" and name == "x":
    Path("tracked").write_text("work in progress")
    if config.get("live"):
        while not Path("stop").exists():
            time.sleep(.025)
if mode == "note" and config.get("ignore"):
    time.sleep(30)
if mode == "note" and config.get("note_linger"):
    Path(name + ".slow_probe").touch()
    time.sleep(30)
if mode == "resume" and config.get("slow_refusal"):
    time.sleep(1)
    sys.exit(1)
if mode == "start" and config.get("start_failure"):
    sys.exit(1)
"""

# a call cut while a hook hangs (60 s): it outlasts the worker run and the hook's spawn before the hang on a loaded
# machine (10 s ran out before the export hook started), under the workers' 30 s hangs and half the hooks' 60 s
HANG_DEADLINE = 25
# a whole call's safety net (several hops, each a few process spawns; 14 s ran out under a full suite's load), under
# the workers' 30 s hangs: a linger or note bound that breaks still fails the call instead of waiting the hang out
CALL_DEADLINE = 25


class Handoffs(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["agents"], files={"tracked": "baseline"})
        self.p.write("worker.py", WORKER)
        self.job = {"task": 7, "tools": True, "message": "initial input", "agent_tags": ["local", "work"],
                    "model_tag": "high", "prompt_file": str(self.p.write("task", "private prompt")), "timeout": CALL_DEADLINE}

    def configure(self, entries, extra="", **settings):
        adapter = self.p.write("agent.py", HANDOFF + extra)
        agents = {}
        for i, (name, options) in enumerate(entries.items()):
            home = self.p.write(name + ".json", json.dumps({"limits": {"remaining": .9 - .1 * i}, **options}))
            agents[name] = {"type": name, "home": str(home), "adapter": str(adapter),
                            "tags": ["local", "work"] if name != "wrong" else ["local"]}
        models = {"m": {"tags": ["high"], "runs_on": {name: {"model": "fake"} for name in agents}}}
        config = {"instances": agents, "models": models, "output_chars": 4, **settings}
        (self.p.home / "settings.json").write_text(json.dumps({"agents": config}), encoding="utf-8")
        self.api = self.p.api("agents")
        self.machine = client.Machine(self.api)

    def invoke(self, **fields):
        result = client.call(dict(self.job, **fields), api=self.api)
        self.events = self.machine.journal(str(self.api.project.common_dir), 7, 1)
        trace = self.p.root / "trace"
        if not trace.is_file():
            # A failure before the first launch must not become a missing-file error.
            status = {k: result.get(k) for k in ("outcome", "stage", "error", "reason", "code")}
            reasons = [(c["instance"], c["reasons"], c.get("detail"))
                       for e in self.events for c in e.get("candidates", [])]
            self.fail(f"No adapter trace. Call returned {status}, candidate reasons {reasons}")
        self.rows = [json.loads(line) for line in trace.read_text().splitlines()]
        if result["outcome"] == "done":
            # The last export is the durable checkpoint, separate from the transfer.
            saved = self.machine.session(result["session"], {})
            self.assertEqual(self.rows.pop(), [result["instance"], "export", saved["native"]])
            self.assertTrue(Path(saved["archive"]["latest"]).is_file())
        self.assertNotIn("private", json.dumps(self.events))
        self.assertNotIn("initial input", json.dumps(self.events))
        state = self.machine.snapshot()
        self.assertFalse(state["active"])
        self.assertFalse(state["reservations"])
        return result

    def test_tool_starts_during_reservation_check_and_cannot_start_during_stop(self):
        self.configure({"x": {"live": True}, "y": {}})
        self.p.write("worker.py", WORKER.replace("time.sleep(.025)", """
            if Path("begin").exists():
                Path("x.busy").touch()
                Path("begin").unlink()
            if Path("race").exists():
                Path("started_during_stop").touch()
            time.sleep(.025)"""))
        send = client.Channel.send
        checks = []

        def intercept(channel, op, **fields):
            if op == "note_check":
                checks.append(op)
                if len(checks) == 1:
                    self.p.write("begin", "")
                    end = time.monotonic() + 3
                    while not (self.p.root / "x.busy").exists() and time.monotonic() < end:
                        time.sleep(.01)
                if len(checks) == 3:
                    self.p.write("race", "")
                    time.sleep(.15)
            return send(channel, op, **fields)

        with mock.patch.object(client.Channel, "send", intercept):
            result = self.invoke()
        self.assertEqual(result["outcome"], "done")
        self.assertEqual(len(checks), 3)
        self.assertEqual([r[1] for r in self.rows[1:4]], ["busy", "safe", "note"])
        self.assertFalse((self.p.root / "started_during_stop").exists())

    def test_reservation_expires_after_stop_before_note_resume(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def classify(inst, log, code):
    if inst["name"] == "x":
        Path(inst["home"]).with_name("advance").touch()
    return "other"


export_session = export
def export(inst, session):
    if inst["name"] == "x":
        log_event(inst, "export_context", inst["_call"]["log"], inst["_call"]["message"])
    return export_session(inst, session)
""", reserve_seconds=30)
        now = selection.now

        def clock():
            return now() + timedelta(seconds=40) if (self.p.root / "advance").exists() else now()

        with mock.patch.object(selection, "now", side_effect=clock):
            result = self.invoke()
        self.assertEqual(result["outcome"], "done")
        self.assertEqual(result["hops"], ["x", "y"])
        self.assertNotIn("note", [r[1] for r in self.rows])
        self.assertIn("interrupted", self.rows[-1][-1])
        events = [e["event"] for e in self.events]
        self.assertNotIn("restart", events)
        self.assertNotIn("note_requested", events)
        started, = [e for e in self.events if e["event"] == "start" and e["instance"] == "x"]
        self.assertIn(["x", "export_context", started["log"], self.job["message"]], self.rows)
        first, second = [e["token"] for e in self.events if e["event"] == "reserved"]
        self.assertNotEqual(first, second)
        self.assertEqual([e["token"] for e in self.events if e["event"] == "reservation_expired"], [first])
        self.assertEqual([e["token"] for e in self.events if e["event"] == "reservation_consumed"], [second])

    def test_no_tools_requests_only_a_reply_and_supplies_inline_history(self):
        self.configure({"x": {"live": True}, "y": {"clean": True}})
        result = self.invoke(tools=False)
        self.assertEqual(result["outcome"], "done")
        note, = [r[-1] for r in self.rows if r[1] == "note"]
        self.assertIn("as your only reply", note)
        self.assertNotIn("file", note)
        self.assertIn("old task", self.rows[-1][-1])
        self.assertIn("handoff note:\nnote", self.rows[-1][-1])
        self.assertNotIn("interrupted", self.rows[-1][-1])

    def test_custom_adapter_final_event_is_stopped_within_isolation(self):
        self.configure({"x": {}}, extra="""
def final_event(inst, log):
    import os
    log_event(inst, "final_event", os.getpid())
    return Path(log).read_text().strip().startswith("start")
""")
        self.p.write("worker.py", "import time\nprint('start', flush=True)\ntime.sleep(30)\n")
        with mock.patch.object(supervision, "LINGER_SECONDS", .2):
            result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"], result["code"]), ("done", ["x"], 0))
        probes = [row[2] for row in self.rows if row[1] == "final_event"]
        self.assertTrue(probes)
        self.assertNotIn(os.getpid(), probes)
        self.assertIn("lingered_after_answer", [e["event"] for e in self.events])

    def test_completed_note_resume_lingers_and_is_stopped_after_grace(self):
        self.configure({"x": {"live": True, "note_linger": True}, "y": {}}, extra="""
def final_event(inst, log):
    return Path(log).read_text().strip().endswith("note")
""", note_seconds=10)  # headroom for the hook host's and the worker's spawns: the answer, not the budget, ends it
        with mock.patch.object(supervision, "LINGER_SECONDS", .2):
            result = self.invoke(timeout=None)
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertIn("private progress", self.rows[-1][-1])
        events = [e["event"] for e in self.events]
        self.assertIn("lingered_after_answer", events)
        self.assertNotIn("note_timeout", events)

    def test_note_deadline_earlier_than_grace_still_times_out(self):
        self.configure({"x": {"live": True, "note_linger": True}, "y": {}}, extra="""
def final_event(inst, log):
    return Path(log).read_text().strip().endswith("note")
""", note_seconds=1)
        with mock.patch.object(supervision, "LINGER_SECONDS", 5):
            result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        events = [e["event"] for e in self.events]
        self.assertIn("note_timeout", events)
        self.assertNotIn("lingered_after_answer", events)
        note, = [e for e in self.events if e["event"] == "note_finished"]
        self.assertFalse(note["written"])

    def test_completed_live_notification_lingering_is_stopped_after_grace(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def final_event(inst, log):
    return "answer" in Path(log).read_text()


def notify(inst, session, command):
    with Path(inst["_call"]["log"]).open("a") as out:
        out.write("answer\\n")
""", note_seconds=10)
        with mock.patch.object(supervision, "LINGER_SECONDS", .2):
            result = self.invoke(timeout=None)
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x"]))
        events = [e["event"] for e in self.events]
        self.assertIn("lingered_after_answer", events)
        self.assertNotIn("note_timeout", events)

    def test_a_stop_that_outlasts_the_note_budget_keeps_the_answer(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def final_event(inst, log):
    return "answer" in Path(log).read_text()


def notify(inst, session, command):
    with Path(inst["_call"]["log"]).open("a") as out:
        out.write("answer\\n")
""", note_seconds=30)
        event = supervision.Supervisor.event

        def stopped_late(supervisor, name, **fields):
            if name == "lingered_after_answer":  # written right after the stop: it took the rest of the budget
                supervisor.note.deadline = time.monotonic()
            event(supervisor, name, **fields)

        with mock.patch.object(supervision, "LINGER_SECONDS", .2), \
                mock.patch.object(supervision.Supervisor, "event", stopped_late):
            result = self.invoke(timeout=None)
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x"]))
        events = [e["event"] for e in self.events]
        self.assertIn("lingered_after_answer", events)
        self.assertNotIn("note_failed", events)

    def test_final_answer_during_reservation_releases_the_grant(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def final_event(inst, log):
    return "answer" in Path(log).read_text()
""")
        self.p.write("worker.py", """
from pathlib import Path
import time
print("start", flush=True)
while not Path("reserve_started").exists():
    time.sleep(.01)
print("answer", flush=True)
Path("answer_written").touch()
time.sleep(30)
""")
        original = client.Invocation.reserve
        reserve_started, answered = self.p.root / "reserve_started", self.p.root / "answer_written"

        def slow_reserve(invocation, source, key):
            reserve_started.touch()
            end = time.monotonic() + 5
            while not answered.exists() and time.monotonic() < end:
                time.sleep(.01)
            return original(invocation, source, key)

        with mock.patch.object(client.Invocation, "reserve", slow_reserve), \
                mock.patch.object(supervision, "LINGER_SECONDS", .2):
            result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"], result["code"]), ("done", ["x"], 0))
        events = [e["event"] for e in self.events]
        self.assertLess(events.index("reservation_released"), events.index("lingered_after_answer"))
        self.assertNotIn("note_requested", events)
        self.assertFalse(any(row[0] == "y" for row in self.rows))

    def test_answer_timer_is_not_lost_to_a_probe_at_the_grace_boundary(self):
        self.configure({"x": {}}, extra="""
def final_event(inst, log):
    marker = Path(inst["home"]).with_suffix(".final_calls")
    calls = marker.read_text() if marker.exists() else ""
    marker.write_text(calls + "x")
    if calls:
        time.sleep(.4)
    return "answer" in Path(log).read_text()
""", active_poll_seconds=1)
        self.p.write("worker.py", """
import time
print("answer", flush=True)
time.sleep(30)
""")
        with mock.patch.object(supervision, "LINGER_SECONDS", 1):
            result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"], result["code"]), ("done", ["x"], 0))
        self.assertEqual(len((self.p.root / "x.final_calls").read_text()), 2)
        self.assertIn("lingered_after_answer", [e["event"] for e in self.events])

    def test_note_inspection_is_bounded_by_the_early_note_deadline(self):
        self.configure({"x": {"live": True, "note_linger": True}, "y": {}}, extra="""
def final_event(inst, log):
    marker = Path(inst["home"]).with_suffix(".slow_probe")
    if marker.exists():
        marker.unlink()
        time.sleep(5)
    return False
""", note_seconds=2)
        with mock.patch.object(supervision, "LINGER_SECONDS", 5):
            result = self.invoke(timeout=None)
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        note_start = [e for e in self.events if e["event"] == "start" and e["instance"] == "x"][-1]
        timeout = next(e for e in self.events if e["event"] == "note_timeout")
        elapsed = (datetime.fromisoformat(timeout["at"]) - datetime.fromisoformat(note_start["at"])).total_seconds()
        self.assertLess(elapsed, 3)
        events = [e["event"] for e in self.events]
        self.assertIn("note_timeout", events)
        self.assertIn("observation_failed", events)
        self.assertNotIn("lingered_after_answer", events)

    def test_one_off_snapshot_error_does_not_stop_the_running_cli(self):
        self.configure({"x": {}}, active_poll_seconds=1)
        self.p.write("worker.py", """
from pathlib import Path
import time
Path("raise_snapshot").touch()
time.sleep(1.6)
Path("tracked").write_text("finished")
""")
        original = client.Channel.snapshot

        def flaky(channel):
            marker = self.p.root / "raise_snapshot"
            if marker.exists():
                marker.unlink()
                raise OSError("one-off")
            return original(channel)

        with mock.patch.object(client.Channel, "snapshot", flaky):
            result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x"]))
        self.assertEqual((self.p.root / "tracked").read_text(), "finished")
        failures = [e for e in self.events if e["event"] == "observation_failed"]
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]["reason"], "OSError")

    @__import__("unittest").skipUnless(os.name != "nt", "POSIX process groups")
    def test_custom_popen_start_new_session_group_is_stopped_after_leader_exit(self):
        self.configure({"x": {}}, extra="""
import subprocess, sys
def start(inst, model, call):
    with open(call["log"], "w") as out:
        proc = subprocess.Popen([sys.executable, "orphan.py"], cwd=call["cwd"], stdout=out,
                                start_new_session=True)
    return proc, "orphan-id"


def resume(inst, model, session, message):
    return start(inst, model, inst["_call"])


def final_event(inst, log):
    return "answer" in Path(log).read_text()
""")
        self.p.write("orphan.py", """
import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path("child.pid").write_text(str(child.pid))
time.sleep(.1)
print("answer", flush=True)
""")
        with mock.patch.object(supervision, "LINGER_SECONDS", .2):
            result = self.invoke(timeout=None)
        self.assertEqual((result["outcome"], result["hops"], result["code"]), ("done", ["x"], 0))
        self.assertIn("lingered_after_answer", [e["event"] for e in self.events])
        pid = int((self.p.root / "child.pid").read_text())
        end = time.monotonic() + 3
        while client.process.birth(pid) is not None and time.monotonic() < end:
            time.sleep(.025)
        self.assertIsNone(client.process.birth(pid))

    @__import__("unittest").skipUnless(os.name != "nt", "POSIX process groups")
    def test_failing_wrapper_with_lingering_child_keeps_failure_status(self):
        self.configure({"x": {}}, extra="""
import subprocess, sys
def start(inst, model, call):
    with open(call["log"], "w") as out:
        proc = subprocess.Popen([sys.executable, "orphan.py"], cwd=call["cwd"], stdout=out,
                                start_new_session=True)
    return proc, "orphan-id"


def resume(inst, model, session, message):
    return start(inst, model, inst["_call"])


def final_event(inst, log):
    return "answer" in Path(log).read_text()
""")
        self.p.write("orphan.py", """
import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path("child.pid").write_text(str(child.pid))
time.sleep(.1)
print("answer", flush=True)
sys.exit(1)
""")
        with mock.patch.object(supervision, "LINGER_SECONDS", .2):
            result = self.invoke(timeout=None)
        self.assertEqual((result["outcome"], result["code"]), ("failed", 1))
        self.assertIn("lingered_after_answer", [e["event"] for e in self.events])
        pid = int((self.p.root / "child.pid").read_text())
        end = time.monotonic() + 3
        while client.process.birth(pid) is not None and time.monotonic() < end:
            time.sleep(.025)
        self.assertIsNone(client.process.birth(pid))

    @__import__("unittest").skipUnless(os.name != "nt", "POSIX process groups")
    def test_dead_leader_tool_after_note_timeout_is_not_forced_before_it_finishes(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def final_event(inst, log):
    return False


def safe_point(inst, session):
    return not Path(inst["home"]).with_name("tool_writing").exists()
""", note_seconds=1)
        self.p.write("worker.py", """
import json, subprocess, sys, time
from pathlib import Path
name, mode = sys.argv[1:]
config = json.loads(Path(name + ".json").read_text())
if mode == "note":
    Path("tool_writing").touch()
    subprocess.Popen([sys.executable, "tool.py"])
    time.sleep(.1)
    sys.exit(0)
print(mode, flush=True)
if mode == "start" and name == "x" and config.get("live"):
    while not Path("stop").exists():
        time.sleep(.025)
""")
        self.p.write("tool.py", """
import time
from pathlib import Path
time.sleep(2)
Path("tracked").write_text("tool finished")
Path("tool_writing").unlink()
""")
        result = self.invoke(timeout=None)
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertEqual((self.p.root / "tracked").read_text(), "tool finished")
        self.assertIn("note_timeout", [e["event"] for e in self.events])

    def test_slow_resume_refusal_then_failed_clean_start_preserves_source_for_z(self):
        self.configure({"x": {"live": True}, "y": {"slow_refusal": True, "start_failure": True}, "z": {}})
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "z"]))
        self.assertEqual([r[1] for r in self.rows if r[0] == "y"],
                         ["import", "resume", "export", "start", "export"])
        self.assertIn("private progress", self.rows[-1][-1])
        saved = self.machine.session(result["session"], {})
        self.assertEqual([(h["from"], h["to"]) for h in saved["history"]], [("x", "z")])

    def test_zero_exit_with_wrong_id_or_no_acknowledgment_does_not_commit_import(self):
        self.configure({"x": {"classification": "limit"}, "y": {"start_failure": True}, "z": {}}, extra="""
def resume(inst, model, session, message):
    return launch(inst, "resume", "wrong" if inst["name"] == "y" else session, message)


def opened(inst, session, log):
    # Confirm the mismatched id, but neither a failed clean start on Y
    # nor the zero-exit resume without evidence on Z.
    return session in {"x-id", "wrong", "z-id"}
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "z"]))
        self.assertEqual([r[0] for r in self.rows if r[1] == "start"], ["x", "y", "z"])
        self.assertEqual([e["instance"] for e in self.events if e["event"] == "unconfirmed_session"], ["y", "z"])
        saved = self.machine.session(result["session"], {})
        self.assertEqual(saved["native"], "z-id")
        self.assertEqual([(h["from"], h["to"]) for h in saved["history"]], [("x", "z")])

    def test_rebound_source_uses_last_checkpoint_and_never_reads_new_home(self):
        self.configure({"x": {}, "y": {}})
        first = self.invoke(tools=False)
        settings = self.p.home / "settings.json"
        doc = json.loads(settings.read_text())
        doc["agents"]["instances"]["x"]["home"] = str(self.p.write("other.json", "{}"))
        settings.write_text(json.dumps(doc))
        self.api = self.p.api("agents")
        result = self.invoke(session=first["session"], tools=False, message="next question")
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["y"]))
        self.assertEqual([r[0] for r in self.rows if r[1] == "export"], ["x"])
        self.assertEqual(self.rows[-1][:2], ["y", "start"])
        for text in ("old task", "private prompt", "initial input", "next question", "git status"):
            self.assertIn(text, self.rows[-1][-1])
        self.assertIn("history_unavailable", [e["event"] for e in self.events])

    def test_recipient_account_change_before_import_never_exposes_history(self):
        self.configure({"x": {"classification": "limit"}, "y": {"limits": {"remaining": .8, "account": "old"}},
                        "z": {}}, extra="""
real_export = export
def export(inst, session):
    if inst["name"] == "x":
        Path(inst["home"]).with_name("y.json").write_text('{"limits":{"remaining":1,"account":"new"}}')
    return real_export(inst, session)
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "z"]))
        self.assertEqual([r[0] for r in self.rows if r[1] == "import"], ["z"])
        self.assertEqual([e["instance"] for e in self.events if e["event"] == "reserved"], ["y", "z"])

    def test_launch_reports_native_id_and_events_without_session_marker_files(self):
        self.configure({"x": {}}, extra="""
import os
original = start
def start(inst, model, call):
    # Neither a diagnostic written directly to the descriptor nor an event
    # larger than a pipe buffer may corrupt or stall the launch response.
    os.write(1, b'private diagnostic\\n')
    print("private warning", file=sys.stderr, flush=True)
    root = inst["_api"].store("logs").path / "sessions"
    markers = [p.suffix for p in root.glob("*/*") if p.suffix in (".host", ".ready", ".tmp")]
    inst["_event"]("starting_cli", markers=markers, detail="a" * 70000)
    return original(inst, model, call)
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x"]), result)
        self.assertEqual([row[:3] for row in self.rows], [["x", "start", "x-id"]])
        report, = [e for e in self.events if e["event"] == "starting_cli"]
        self.assertEqual(report["markers"], [])
        self.assertEqual(report["detail"], "a" * 70000)
        started, = [e for e in self.events if e["event"] == "start"]
        self.assertEqual(started["native"], "x-id")

    def test_confirmed_progress_on_y_allows_recovered_x_to_take_over_once(self):
        self.configure({"x": {"classification": "limit"}, "y": {"classification": "limit", "clean": True}}, extra="""
real_export = export
def export(inst, session):
    path = real_export(inst, session)
    if inst["name"] == "y":
        path.write_text(json.dumps({"role": "assistant", "text": "Y changed the file"}))
    elif session == "x-import":
        return path.with_name("received.jsonl")
    return path


real_import = import_
def import_(inst, history):
    if inst["name"] == "x":
        Path(inst["home"]).with_name("received.jsonl").write_text(Path(history).read_text())
    return real_import(inst, history)


def opened(inst, session, log):
    if inst["name"] == "y":
        root = Path(inst["home"]).parent
        (root / "x.json").write_text('{"limits":{"remaining":1}}')
        (root / "ack").touch()
    return True
""")
        self.p.write("worker.py", WORKER + """
if name == "y":
    while not Path("ack").exists():
        time.sleep(.025)
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "x"]), result)
        self.assertEqual([(e["instance"], e["native"]) for e in self.events if e["event"] == "start"],
                         [("x", "x-id"), ("y", "y-id"), ("x", "x-import")])
        saved = self.machine.session(result["session"], {})
        self.assertEqual([r["text"] for r in history.read(saved["archive"]["latest"]) if "text" in r],
                         ["old task", "Y changed the file"])
        self.assertIsNone(saved["archive"]["prefix"])
        self.assertEqual([h["to"] for h in saved["history"]], ["y", "x"])

    def test_clean_prefix_survives_next_call_and_failed_export_forces_clean_recovery(self):
        self.configure({"x": {"classification": "limit"}, "y": {"clean": True}, "z": {}}, extra="""
real_export = export
def export(inst, session):
    if data(inst).get("lost"):
        raise OSError()
    path = real_export(inst, session)
    if inst["name"] == "y":
        path.write_text(json.dumps({"role": "assistant", "text": "Y saved progress"}))
    return path
""")
        first = self.invoke(tools=False)
        self.assertEqual(first["hops"], ["x", "y"])
        self.p.write("y.json", '{"classification":"limit","lost":true,"limits":{"remaining":0.8}}')
        result = self.invoke(session=first["session"], tools=False, message="follow up")
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["y", "z"]))
        self.assertEqual([row[1] for row in self.rows if row[0] == "z"], ["start"])
        message = self.rows[-1][-1]
        for text in ("old task", "Y saved progress", "follow up", "+work in progress"):
            self.assertEqual(message.count(text), 1)
        self.assertFalse(self.machine.session(first["session"], {})["archive"]["complete"])

    def test_session_binding_during_reservation_shares_the_live_source_deadline(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
import os
def session_binding(inst):
    assert "_call" not in inst
    root = Path(inst["home"]).parent
    if inst["name"] == "y" and (root / "source.pid").exists():
        (root / "binding.pid").write_text(str(os.getpid()))
        time.sleep(20)
        (root / "escaped").touch()
    return inst["name"]
""")
        self.p.write("worker.py", "import os\nfrom pathlib import Path\n"
                     'Path("source.pid").write_text(str(os.getpid()))\n' + WORKER)
        result = self.invoke(timeout=4)
        self.assertEqual((result["code"], result["outcome"]), (client.process.TIMEOUT_CODE, "failed"))
        self.assertFalse((self.p.root / "escaped").exists())
        for path in ("binding.pid", "source.pid"):
            self.assertIsNone(client.process.birth(int((self.p.root / path).read_text())))

    def test_blocking_health_during_reservation_does_not_leave_the_source_running(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
import os
def health(inst):
    root = Path(inst["home"]).parent
    if inst["name"] == "y" and (root / "source.pid").exists():
        (root / "health.pid").write_text(str(os.getpid()))
        time.sleep(60)
    return True
""")
        self.p.write("worker.py", "import os\nfrom pathlib import Path\n"
                     'Path("source.pid").write_text(str(os.getpid()))\n' + WORKER)
        result = self.invoke(timeout=HANG_DEADLINE)
        self.assertEqual((result["code"], result["outcome"]), (client.process.TIMEOUT_CODE, "failed"))
        for path in ("health.pid", "source.pid"):
            self.assertIsNone(client.process.birth(int((self.p.root / path).read_text())))

    def test_adapter_hanging_between_spawn_and_return_cannot_escape_the_call(self):
        self.configure({"x": {}}, extra="""
original = start
def start(inst, model, call):
    proc, session = original(inst, model, call)
    Path(inst["home"]).with_suffix(".pid").write_text(str(proc.pid))
    time.sleep(60)
    return proc, session
""")
        self.p.write("worker.py", "import time\ntime.sleep(60)\n")
        result = self.invoke(timeout=3)
        self.assertEqual(result["code"], client.process.TIMEOUT_CODE)
        self.assertIsNone(client.process.birth(int((self.p.root / "x.pid").read_text())))

    def test_blocking_notify_is_bounded_by_the_note_budget(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def notify(inst, session, command):
    Path(command.split("file: ")[1].splitlines()[0]).write_text("partial note")
    Path(inst["home"]).with_suffix(".pid").write_text(str(__import__("os").getpid()))
    time.sleep(60)
""", note_seconds=2)
        result = self.invoke(timeout=30)  # under the hang (60 s), over both hops: the note budget must cut it
        self.assertEqual((result["outcome"], result["instance"]), ("done", "y"))
        self.assertIn("interrupted", self.rows[-1][-1])
        self.assertIsNone(client.process.birth(int((self.p.root / "x.pid").read_text())))
        self.assert_partial_note_discarded()
        self.assertIn(["x", "safe"], self.rows)

    def test_blocking_export_expires_the_call_and_releases_the_reservation(self):
        self.configure({"x": {"classification": "limit"}, "y": {}}, extra="""
def export(inst, session):
    Path(inst["home"]).with_suffix(".pid").write_text(str(__import__("os").getpid()))
    time.sleep(60)
""")
        result = self.invoke(timeout=HANG_DEADLINE)
        self.assertEqual((result["outcome"], result["code"]), ("failed", client.process.TIMEOUT_CODE))
        self.assertNotIn("free_at", result)
        self.assertIsNone(client.process.birth(int((self.p.root / "x.pid").read_text())))
        self.assertEqual([r[0] for r in self.rows], ["x"])

    def test_blocking_import_on_resume_obeys_the_original_call_deadline(self):
        self.configure({"x": {}, "y": {}}, extra="""
def import_(inst, history):
    Path(inst["home"]).with_suffix(".pid").write_text(str(__import__("os").getpid()))
    time.sleep(60)
""", poll_seconds=1)
        first = self.invoke()
        self.p.write("x.json", '{"limits":{"remaining":0}}')
        with mock.patch.object(selection, "now", return_value=selection.now() + timedelta(seconds=2)):
            result = self.invoke(session=first["session"], timeout=HANG_DEADLINE)
        self.assertEqual((result["outcome"], result["code"]), ("failed", client.process.TIMEOUT_CODE))
        self.assertIsNone(client.process.birth(int((self.p.root / "y.pid").read_text())))
        self.assertEqual(self.machine.session(first["session"], {})["instance"], "x")
        self.assertNotIn("free_at", result)

    def test_note_deadline_stops_a_stuck_resume_before_launch_without_a_call_timeout(self):
        self.check_stuck_note_launch(None)

    def test_note_deadline_precedes_a_long_call_timeout_during_resume(self):
        self.check_stuck_note_launch(30)

    def check_stuck_note_launch(self, timeout):
        self.configure({"x": {"live": True}, "y": {}}, note_seconds=2, extra="""
import os
original = resume
def resume(inst, model, session, message):
    if inst["name"] == "x":
        root = Path(inst["home"]).parent
        (root / "host.pid").write_text(str(os.getpid()))
        Path(message.split("file: ")[1].splitlines()[0]).write_text("partial note")
        time.sleep(15)
        (root / "late").touch()
    return original(inst, model, session, message)
""")
        result = self.invoke(timeout=timeout)
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertFalse((self.p.root / "late").exists())
        self.assertIsNone(client.process.birth(int((self.p.root / "host.pid").read_text())))
        self.assertEqual([e["instance"] for e in self.events if e["event"] == "start"], ["x", "y"])
        self.assertIn("interrupted", self.rows[-1][-1])
        self.assertIn("note_timeout", [e["event"] for e in self.events])
        self.assert_partial_note_discarded()

    def test_resume_hung_after_spawn_waits_for_the_running_tool(self):
        self.configure({"x": {"live": True, "note_limit": True}, "y": {}}, note_seconds=2, extra="""
original = resume
def resume(inst, model, session, message):
    child = original(inst, model, session, message)
    if inst["name"] == "x":
        time.sleep(20)
    return child


def safe_point(inst, session):
    root = Path(inst["home"]).parent
    if (root / "editing").exists():
        (root / "observed_busy").touch()
        return False
    return True
""")
        self.p.write("worker.py", WORKER + """
if mode == "note":
    Path("editing").touch()
    with Path("tracked").open("w") as out:
        out.write("start")
        out.flush()
        while not Path("observed_busy").exists():
            time.sleep(.025)
        out.write(" finish")
    Path("editing").unlink()
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertIn("note_timeout", [e["event"] for e in self.events])
        self.assertEqual((self.p.root / "tracked").read_text(), "start finish")
        self.assert_partial_note_discarded()

    def test_note_resume_finishes_a_busy_tool_even_after_the_note_deadline(self):
        self.configure({"x": {"live": True, "note_limit": True}, "y": {}}, note_seconds=2, extra="""
real_safe = safe_point
def safe_point(inst, session):
    root = Path(inst["home"]).parent
    if (root / "editing").exists() and not (root / "saved").exists():
        (root / "observed_busy").touch()
        return False
    return real_safe(inst, session)
""")
        self.p.write("worker.py", WORKER + """
if mode == "note":
    Path("editing").touch()
    with Path("tracked").open("w") as out:
        out.write("start")
        out.flush()
        while not Path("observed_busy").exists():
            time.sleep(.025)
        out.write(" finish")
    Path("saved").touch()
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertEqual((self.p.root / "tracked").read_text(), "start finish")
        self.assertIn("interrupted", self.rows[-1][-1])
        self.assertIn("note_timeout", [e["event"] for e in self.events])
        self.assert_partial_note_discarded()

    def test_unmarked_answer_to_live_notification_is_the_original_result(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def notify(inst, session, command):
    log_event(inst, "notify", command)
    Path(inst["home"]).with_name("stop").touch()
""")
        result = self.invoke(tools=False)
        self.assertEqual((result["outcome"], result["reply"], result["hops"]), ("done", "start", ["x"]))
        self.assertIn("HANDOFF-", self.rows[-1][-1])
        self.assertIn("note_unacknowledged", [e["event"] for e in self.events])
        self.assertFalse(any(row[0] == "y" for row in self.rows))

    def test_transient_opened_error_does_not_cut_a_tool_write_or_hide_final_progress(self):
        self.configure({"x": {"classification": "limit"}, "y": {"classification": "limit"}, "z": {}}, extra="""
def opened(inst, session, log):
    if inst["name"] == "y":
        root = Path(inst["home"]).parent
        if not (root / "observed").exists():
            (root / "observed").touch()
            raise OSError("transient read failure")
        return (root / "saved").exists()
    return True


original = export
def export(inst, session):
    path = original(inst, session)
    if inst["name"] == "y":
        with path.open("a") as out:
            print(json.dumps({"role": "assistant", "text": path.with_name("tracked").read_text()}), file=out)
    return path
""")
        self.p.write("worker.py", WORKER + """
if name == "y":
    Path("x.json").write_text('{"limits":{"remaining":0}}')
    with Path("tracked").open("w") as out:
        out.write("start")
        out.flush()
        while not Path("observed").exists():
            time.sleep(.025)
        out.write(" finish")
    Path("saved").touch()
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "z"]))
        self.assertEqual([e["instance"] for e in self.events if e["event"] == "observation_failed"], ["y"])
        self.assertEqual(self.rows[-2][:2], ["z", "import"])
        self.assertEqual(self.rows[-2][-1][-1]["text"], "start finish")

    def test_fast_opened_limit_exports_the_recipient_work_to_the_next_agent(self):
        self.check_opened_failure("limit", False)

    def test_polled_opened_limit_exports_the_same_recipient_work(self):
        self.check_opened_failure("limit", True)

    def test_fast_opened_network_exports_the_recipient_work_to_the_next_agent(self):
        self.check_opened_failure("network", False)

    def test_polled_opened_network_exports_the_same_recipient_work(self):
        self.check_opened_failure("network", True)

    def check_opened_failure(self, failure, wait_for_poll):
        reset = selection.retry_time(selection.now(), 3600)
        self.configure({"x": {"classification": {"kind": "limit", "resets_at": reset}},
                        "y": {"classification": failure, "pause": wait_for_poll}, "z": {}}, network_retries=0,
                       extra="""
def opened(inst, session, log):
    if inst["name"] != "y":
        return True
    if "processed" in Path(log).read_text():
        Path(inst["home"]).with_name("observed").touch()
        return session == "y-import"
    return False


original = export
def export(inst, session):
    path = original(inst, session)
    if inst["name"] == "y":
        with path.open("a") as out:
            print(json.dumps({"role":"assistant","text":"processed by Y"}), file=out)
    return path
""")
        self.p.write("worker.py", WORKER + """
if name == "y":
    print("processed", flush=True)
    if config["pause"]:
        while not Path("observed").exists():
            time.sleep(.025)
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "z"]))
        self.assertEqual([r[0] for r in self.rows if r[1] == "export"], ["x", "y"])
        self.assertEqual(self.rows[-2][:2], ["z", "import"])
        self.assertEqual(self.rows[-2][2][-1]["text"], "processed by Y")
        self.assertEqual([h["to"] for h in self.machine.session(result["session"], {})["history"]], ["y", "z"])

    def test_minimal_recipient_with_visible_work_is_watched_before_exit(self):
        reset = selection.retry_time(selection.now(), 3600)
        self.configure({"x": {"classification": {"kind": "limit", "resets_at": reset}},
                        "y": {"live": True}, "z": {}}, extra="""
original = export
def export(inst, session):
    path = original(inst, session)
    if inst["name"] == "y":
        with path.open("a") as out:
            print(json.dumps({"role":"assistant","text":"new work"}), file=out)
    return path


del observed_limits
def limits(inst):
    if inst["name"] == "y" and Path(inst["home"]).with_name("working").exists():
        return {"remaining": .01}
    return data(inst)["limits"]
""", active_poll_seconds=1)
        self.p.write("worker.py", WORKER + """
if name == "y" and mode == "resume":
    Path("working").touch()
    time.sleep(30)
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "z"]))
        self.assertEqual([row[0] for row in self.rows if row[1] == "note"], ["y"])
        self.assertIn("private progress", self.rows[-1][-1])

    def test_two_network_failures_exhaust_one_round_even_with_no_timeout(self):
        self.configure({"x": {"classification": "network"}, "y": {"classification": "network"}},
                       network_retries=1, extra="""
def opened(inst, session, log):
    return True


original = launch
def launch(inst, mode, native, message):
    trace = Path(inst["home"]).with_name("trace")
    if trace.exists() and len(trace.read_text().splitlines()) > 10:
        raise RuntimeError("unbounded retries")
    return original(inst, mode, native, message)
""")
        result = self.invoke(timeout=None)
        self.assertEqual((result["outcome"], result["hops"]), ("limited_wait", ["x", "y"]))
        self.assertGreater(selection.timestamp(result["free_at"]), selection.now())
        self.assertEqual([e["instance"] for e in self.events if e["event"] == "classification"], ["x", "x", "y", "y"])
        self.assertEqual((result["reason"], result["network_retries"]), ("network", 2))

    def test_network_source_becomes_eligible_after_real_progress_on_y(self):
        self.configure({"x": {"classification": "network"}, "y": {"classification": "limit"}},
                       network_retries=0, extra="""
def opened(inst, session, log):
    return True


original = export
def export(inst, session):
    path = original(inst, session)
    if inst["name"] == "y":
        Path(inst["home"]).with_name("x.json").write_text('{"limits":{"remaining":1}}')
        with path.open("a") as out:
            print(json.dumps({"role":"assistant","text":"completed a step"}), file=out)
    return path
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "x"]))
        self.assertEqual(self.rows[-2][2][-1]["text"], "completed a step")

    def test_partial_history_keeps_checkpoint_and_new_turns_but_requires_clean_start(self):
        self.configure({"x": {}, "y": {}}, extra=r"""
original = export
def export(inst, session):
    path = original(inst, session)
    if data(inst).get("corrupt"):
        path.write_text('{broken\n{"role":"assistant","text":"new valid answer"}\n'
                        '{"role":"reasoning","text":"hidden"}\n{"role":"user"')
    return path
""")
        first = self.invoke(tools=False)
        self.p.write("x.json", '{"classification":"limit","corrupt":true,"limits":{"remaining":0.8}}')
        result = self.invoke(session=first["session"], tools=False, message="follow up")
        self.assertEqual(result["outcome"], "done")
        self.assertEqual(self.rows[-1][:2], ["y", "start"])
        self.assertNotIn("import", [row[1] for row in self.rows])
        for text in ("old task", "new valid answer", "private prompt", "initial input", "+work in progress"):
            self.assertIn(text, self.rows[-1][-1])
        self.assertNotIn("hidden", self.rows[-1][-1])
        exported = next(e for e in self.events if e["event"] == "export")
        self.assertFalse(exported["complete"])
        self.assertGreaterEqual(exported["skipped"], 2)

    def test_failed_publication_reselects_with_the_original_packet_and_no_stale_lease(self):
        self.configure({"x": {"classification": "limit"}, "y": {}, "z": {}}, extra="""
real_import = import_
def import_(inst, history):
    if inst["name"] == "y":
        inst["_publication"] = "../outside"
        Path(inst["_stage_dir"]).joinpath("native.jsonl").write_text("private")
    return real_import(inst, history)
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "z"]))
        self.assertFalse((self.p.root / "outside").exists())
        self.assertEqual([r[0] for r in self.rows if r[1] == "import"], ["y", "z"])
        self.assertEqual([e["instance"] for e in self.events if e["event"] == "target_lost"], ["y"])
        self.assertEqual([h["to"] for h in self.machine.session(result["session"], {})["history"]], ["z"])

    def test_limit_with_no_eligible_target_never_requests_a_note_and_resumes_after_reset(self):
        reset = (selection.now() + timedelta(hours=1)).isoformat()
        self.configure({"x": {"classification": {"kind": "limit", "resets_at": reset}}, "wrong": {}})
        first = self.invoke()
        self.assertEqual((first["outcome"], first["free_at"], first["hops"]), ("limited_wait", reset, ["x"]))
        self.assertEqual([r[1] for r in self.rows], ["start", "export"])
        self.assertFalse(self.machine.session(first["session"], {}).get("transfer"))
        self.assertNotIn("note_requested", [e["event"] for e in self.events])
        self.p.write("x.json", '{"limits":{"remaining":1}}')
        with mock.patch.object(selection, "now", return_value=selection.now() + timedelta(hours=2)):
            again = self.invoke(session=first["session"], message="continue")
        self.assertEqual((again["outcome"], again["session"]), ("done", first["session"]))
        self.assertEqual(self.rows[-1], ["x", "resume", "x-id", "continue"])

    def test_lone_live_agent_can_finish_below_threshold_without_a_note(self):
        self.configure({"x": {"live": True}})
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(client.call, self.job, api=self.api)
            try:
                end = time.monotonic() + 8
                while time.monotonic() < end:
                    events = self.machine.journal(None, None, 1)
                    if sum(e["event"] == "selection" for e in events) >= 2:
                        break
                    time.sleep(.05)
                else:
                    self.fail("no search for a successor at the threshold")
                self.assertFalse(call.done())
            finally:
                self.p.write("stop", "")
            result = call.result()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x"]))
        self.assertNotIn("note_requested", [e["event"] for e in self.machine.journal(None, None, 1)])

    def test_limit_before_reservation_transfers_history_without_restarting_source(self):
        self.configure({"x": {"classification": "limit"}, "y": {}})
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertEqual([r[1] for r in self.rows], ["start", "export", "import", "resume"])
        self.assertIn("interrupted", self.rows[-1][-1])
        events = [e["event"] for e in self.events]
        self.assertLess(events.index("classification"), events.index("reserved"))
        self.assertNotIn("note_requested", events)

    def test_source_hits_limit_after_reservation_while_a_tool_is_running(self):
        self.configure({"x": {"live": True, "classification": "limit"}, "y": {}}, extra="""
def safe_point(inst, session):
    log_event(inst, "tool_running")
    Path(inst["home"]).with_name("stop").touch()
    return False
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertIn("tool_running", [r[1] for r in self.rows])
        events = [e["event"] for e in self.events]
        self.assertLess(events.index("reserved"), events.index("exit"))
        self.assertEqual(events.count("reserved"), 1)
        self.assertNotIn("note_requested", events)
        self.assertEqual(next(e["kind"] for e in self.events if e["event"] == "classification"), "limit")
        self.assertIn("interrupted", self.rows[-1][-1])

    def test_live_reservation_precedes_safe_stop_and_note_only_resume(self):
        self.configure({"x": {"live": True}, "wrong": {}, "y": {}})
        self.p.write("x.busy", "")
        result = self.invoke()
        self.assertEqual((result["hops"], result["outcome"]), (["x", "y"], "done"))
        self.assertEqual([r[1] for r in self.rows], ["start", "busy", "safe", "note", "export", "import", "resume"])
        self.assertNotIn("initial input", self.rows[3][-1])
        self.assertEqual(self.rows[3][2], "x-id")
        self.assertEqual(self.rows[-1][2], "y-import")
        self.assertIn("private progress", self.rows[-1][-1])
        turns = self.rows[-2][2]
        self.assertEqual([t["role"] for t in turns], ["user", "tool_result", "note"])
        self.assertEqual((turns[1]["output"], turns[1]["cut"]), ("1234", True))
        events = [e["event"] for e in self.events]
        self.assertLess(events.index("reserved"), events.index("note_requested"))
        self.assertLess(events.index("note_requested"), events.index("reservation_consumed"))
        saved = self.machine.session(result["session"], {})
        self.assertEqual([(h["from"], h["to"]) for h in saved["history"]], [("x", "y")])
        self.assertEqual(saved["native"], "y-import")
        self.assertEqual(Path(result["log"]).read_text().strip(), "resume")

    def test_stream_keeps_one_echo_session_and_reports_spend_and_reply_across_hops(self):
        self.configure({"x": {"classification": "limit", "spend": {"input": 5, "cost": None}},
                        "y": {"spend": {"input": 7, "cost": .25}}})
        job = dict(self.job, job="tool", tools=True)
        response = self.p.run("agents", "call", "--stream", "--config", "-", input=json.dumps(job))
        self.assertEqual(response.returncode, 0, response.stderr)
        first, second, result = [json.loads(line) for line in response.stdout.splitlines()]
        self.assertEqual([first["instance"], second["instance"]], ["x", "y"])
        self.assertEqual([first["session"], second["session"]], [result["session"]] * 2)
        self.assertEqual(result["hops"], ["x", "y"])
        self.assertNotEqual(first["log"], second["log"])
        self.assertEqual((result["log"], result["reply"]), (second["log"], "resume"))
        self.assertEqual(result["spend"], {"input": 12, "cost": .25})

    def test_clean_recovery_shows_a_preexisting_edit_reverted_by_x(self):
        self.configure({"x": {"classification": "limit"}, "y": {"clean": True}})
        self.p.write("tracked", "preexisting")
        self.p.write("worker.py", WORKER.replace("work in progress", "baseline"))
        result = self.invoke()
        self.assertEqual(result["outcome"], "done")
        initial, current = self.rows[-1][-1].split("Git diff from initial HEAD:")
        self.assertIn("+preexisting", initial)
        self.assertIn("-baseline", initial)
        self.assertEqual(current.strip(), "(no tracked changes)")

    def test_clean_recovery_does_not_apply_the_old_head_to_another_worktree(self):
        self.configure({"x": {}, "y": {"clean": True}})
        first = self.invoke()
        other = self.p.tmp / "other-tree"
        self.p.git("init", str(other))
        (other / "worker.py").write_text(WORKER)
        for name in ("x", "y"):
            (other / (name + ".json")).write_text("{}")
        self.p.write("x.json", '{"classification":"limit","limits":{"remaining":0.9}}')
        result = self.invoke(session=first["session"], cwd=str(other))
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertIn("Different working copy", self.rows[-1][-1])
        self.assertNotIn("Git diff from initial HEAD", self.rows[-1][-1])
        self.assertIn("worktree_changed", [e["event"] for e in self.events])

    def test_live_notify_and_failed_import_recover_original_input_history_and_diff(self):
        self.configure({"x": {"live": True}, "y": {"reject": True}}, extra="""
def notify(inst, session, text):
    log_event(inst, "notify", session)
    Path(text.split("file: ")[1].splitlines()[0]).write_text("private progress")
    (Path(inst["home"]).parent / "stop").touch()
""")
        result = self.invoke()
        self.assertEqual((result["hops"], result["outcome"]), (["x", "y"], "done"))
        self.assertEqual([r[1] for r in self.rows], ["start", "notify", "export", "import", "start"])
        message = self.rows[-1][-1]
        for text in ("private progress", "private prompt", "initial input", "+work in progress", "git status"):
            self.assertIn(text, message)
        saved = next(e["path"] for e in self.events if e["event"] == "export")
        self.assertIn(saved, message)
        self.assertNotIn("hidden", Path(saved).read_text())

    def test_network_retries_then_proceeds_without_a_note_across_a_second_limit(self):
        self.configure({"x": {"classification": "network"}, "y": {"classification": "limit"},
                        "z": {"clean": True}}, network_retries=2, extra="""
def health(inst):
    print("private probe warning", file=sys.stderr, flush=True)
    return data(inst).get("healthy", True)


def opened(inst, session, log):
    print("private hook warning", file=sys.stderr, flush=True)
    return inst["name"] != "y" and Path(log).read_text().strip() in ("start", "resume")
""")
        result = self.invoke(tools=False)
        self.assertEqual(result["outcome"], "done", result)
        self.assertEqual((result["hops"], result["reply"]), (["x", "y", "z"], "start"))
        self.assertEqual(result["network_retries"], 2)
        self.assertNotIn("reason", result)
        self.assertEqual([r[1] for r in self.rows[:3]], ["start", "resume", "resume"])
        launches = [row[:3] for row in self.rows if row[1] in ("start", "resume")]
        self.assertEqual(launches, [["x", "start", "x-id"], ["x", "resume", "x-id"], ["x", "resume", "x-id"],
                                    ["y", "resume", "y-import"], ["z", "start", "z-id"]])
        self.assertEqual([e["reason"] for e in self.events if e["event"] == "restart"], ["network", "network"])
        for retry in self.rows[1:3]:
            self.assertIn("continue the accepted request", retry[-1])
            self.assertNotIn("initial input", retry[-1])
        self.assertEqual([e["kind"] for e in self.events if e["event"] == "classification"],
                         ["network", "network", "network", "limit", "other"])
        self.assertFalse(any(r[1] == "note" for r in self.rows))
        self.assertFalse(any(e["event"] == "note_requested" for e in self.events))
        self.assertIn("old task", self.rows[-1][-1])
        self.assertIn("interrupted", self.rows[-1][-1])
        self.assertIn("initial input", self.rows[-1][-1])

    def assert_partial_note_discarded(self):
        note, = [e for e in self.events if e["event"] == "note_finished"]
        self.assertFalse(note["written"])
        self.assertNotIn("partial note", json.dumps(self.rows))
        for event in self.events:
            if event["event"] == "export":
                self.assertNotIn("partial note", Path(event["path"]).read_text())
            if event["event"] == "note_requested":
                self.assertFalse(Path(event["path"]).exists())

    def test_ignored_note_times_out_and_target_recovers(self):
        self.configure({"x": {"live": True, "ignore": True}, "y": {}}, note_seconds=1)
        result = self.invoke()
        self.assertEqual((result["outcome"], result["instance"]), ("done", "y"))
        self.assertIn("interrupted", self.rows[-1][-1])
        self.assertIn("note_timeout", [e["event"] for e in self.events])
        self.assert_partial_note_discarded()

    def test_limit_during_note_recovers_on_target(self):
        self.configure({"x": {"live": True, "note_limit": True}, "y": {}})
        result = self.invoke()
        self.assertEqual((result["outcome"], result["instance"]), ("done", "y"))
        self.assertIn("interrupted", self.rows[-1][-1])
        self.assertTrue(self.machine.snapshot()["limits"]["x"]["exhausted"])
        self.assert_partial_note_discarded()

    def test_target_disappears_or_cannot_launch_and_selection_reuses_the_note(self):
        self.configure({"x": {"live": True}, "y": {"disappear": True},
                        "z": {"broken": True}, "last": {}})
        # Two extra isolated import and revalidation rounds before the successful handoff.
        result = self.invoke(timeout=2 * CALL_DEADLINE)
        self.assertEqual((result["outcome"], result["instance"]), ("done", "last"))
        self.assertEqual([r[0] for r in self.rows if r[1] == "resume"], ["z", "last"])
        self.assertEqual(sum(r[1] == "note" for r in self.rows), 1)
        self.assertIn("private progress", self.rows[-1][-1])
        self.assertEqual([e["instance"] for e in self.events if e["event"] == "reserved"], ["y", "z", "last"])
        self.assertEqual(self.machine.session(result["session"], {})["history"][0]["to"], "last")

    def test_loss_of_quota_during_import_preserves_note_across_a_wait(self):
        self.configure({"x": {"live": True}, "y": {"lost_quota": True}}, poll_seconds=1)
        first = self.invoke()
        self.assertEqual((first["outcome"], first["hops"]), ("limited_wait", ["x"]))
        saved = self.machine.session(first["session"], {})
        self.assertEqual(saved["instance"], "x")
        self.assertEqual(Path(saved["transfer"]["note"]).read_text(), "private progress")
        self.assertEqual(self.machine.snapshot()["limits"]["y"]["remaining"], 0)
        polls = self.p.root / "y.poll"
        previous = polls.read_text().splitlines()
        self.p.write("y.json", '{"limits":{"remaining":1}}')
        with mock.patch.object(selection, "now", return_value=selection.now() + timedelta(seconds=2)):
            self.p.write("x.json", '{"limits":{"remaining":0}}')
            result = self.invoke(session=first["session"], message="next request")
        self.assertEqual((result["outcome"], result["session"], result["hops"]), ("done", first["session"], ["y"]))
        self.assertIn("private progress", self.rows[-1][-1])
        self.assertIn("next request", self.rows[-1][-1])
        self.assertGreater(len(polls.read_text().splitlines()), len(previous))
        self.assertEqual(sum(r[1] == "note" for r in self.rows), 1)

    def test_same_type_migration_keeps_the_native_session_and_skips_import(self):
        self.configure({"x": {"classification": "limit"}, "y": {}}, extra="""
def migrate(source, target, session):
    log_event(target, "migrate", source["name"], session)
    return "copied-session"
""")
        settings = self.p.home / "settings.json"
        doc = json.loads(settings.read_text())
        doc["agents"]["instances"]["y"]["type"] = "x"
        del doc["agents"]["models"]["m"]["runs_on"]["y"]
        settings.write_text(json.dumps(doc))
        self.api = self.p.api("agents")
        result = self.invoke()
        self.assertEqual(result["outcome"], "done")
        self.assertEqual(self.rows[-2], ["y", "migrate", "x", "x-id"])
        self.assertEqual(self.rows[-1][1:3], ["resume", "copied-session"])
        self.assertNotIn("import", [row[1] for row in self.rows])

    def test_offline_active_poll_reserves_before_interrupting_a_live_source(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def limits(inst):
    if inst["name"] == "x" and Path(inst["home"]).with_name("tracked").read_text() != "baseline":
        return {"remaining": .01}
    return data(inst)["limits"]


def observed_limits(inst, log):
    return None
""", active_poll_seconds=1)
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertIn("private progress", self.rows[-1][-1])

    def test_source_can_no_longer_export_after_writing_its_note(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
real_export = export
def export(inst, session):
    if inst["name"] == "x":
        raise RuntimeError("private quota error")
    return real_export(inst, session)
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        self.assertEqual(self.rows[-1][:2], ["y", "start"])
        for text in ("private progress", "private prompt", "initial input", "+work in progress"):
            self.assertIn(text, self.rows[-1][-1])
        self.assertIn("export_failed", [e["event"] for e in self.events])
        self.assertNotIn("import", [r[1] for r in self.rows])

    def test_recipient_loses_quota_during_export_and_reselection_respects_both_tags(self):
        self.configure({"x": {"live": True}, "wrong": {}, "low": {}, "y": {}, "z": {}}, extra="""
original_export = export
def export(inst, session):
    Path(inst["home"]).with_name("y.json").write_text('{"limits":{"remaining":0}}')
    return original_export(inst, session)
""")
        settings = self.p.home / "settings.json"
        doc = json.loads(settings.read_text())
        models = doc["agents"]["models"]
        models["small"] = {"tags": {"low": 1}, "runs_on": {"low": models["m"]["runs_on"].pop("low")}}
        settings.write_text(json.dumps(doc))
        self.api = self.p.api("agents")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"], result["model"]), ("done", ["x", "z"], "m"))
        self.assertEqual([e["instance"] for e in self.events if e["event"] == "reserved"], ["y", "z"])
        for event in self.events:
            if event["event"] == "selection":
                for row in event["candidates"]:
                    self.assertIn(row["instance"], ("x", "y", "z"))
                    self.assertEqual(row["model"], "m")
        self.assertEqual([r[0] for r in self.rows if r[1] in ("start", "resume")], ["x", "z"])
        self.assertEqual([r[0] for r in self.rows if r[1] == "import"], ["z"])
        self.assertEqual(sum(r[1] == "note" for r in self.rows), 1)
        self.assertIn("private progress", self.rows[-1][-1])

    def test_init_then_limit_without_the_command_preserves_the_pending_note(self):
        self.check_init_then_limit(False)

    def test_short_first_export_after_init_recovers_the_full_packet_with_a_clean_start(self):
        self.check_init_then_limit(True)

    def check_init_then_limit(self, truncate):
        self.configure({"x": {"live": True}, "y": {"classification": "limit", "truncate": truncate},
                        "z": {}}, extra="""
def opened(inst, session, log):
    if inst["name"] == "y":
        Path(inst["home"]).with_name("x.json").write_text('{"limits":{"remaining":0}}')
    return True


original = export
def export(inst, session):
    path = original(inst, session)
    if data(inst).get("truncate"):
        path.write_text(path.read_text().splitlines()[0])
    return path
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "z"]))
        self.assertEqual(sum(r[1] == "note" for r in self.rows), 1)
        self.assertIn("private progress", self.rows[-1][-1])
        exported, = [e for e in self.events if e["event"] == "export" and e["instance"] == "y"]
        self.assertEqual(exported["complete"], not truncate)
        self.assertTrue(exported["note"])
        turns = list(history.read(exported["path"]))
        self.assertEqual([r["role"] for r in turns], ["user", "tool_result", "note"])
        self.assertEqual(turns[-1]["text"], "private progress")
        if truncate:
            self.assertEqual([r[1] for r in self.rows if r[0] == "z"], ["start"])
            for text in ("initial input", "+work in progress", exported["path"]):
                self.assertIn(text, self.rows[-1][-1])
        else:
            self.assertEqual(self.rows[-2], ["z", "import", turns])
            self.assertEqual(self.rows[-1][:3], ["z", "resume", "z-import"])
        saved = self.machine.session(result["session"], {})
        self.assertEqual([h["to"] for h in saved["history"]], ["y", "z"])

    def test_persisted_user_command_acknowledges_delivery_of_the_note(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
real_resume = resume
def resume(inst, model, session, message):
    if inst["name"] == "y":
        Path(inst["home"]).with_suffix(".command").write_text(message)
    return real_resume(inst, model, session, message)


real_export = export
def export(inst, session):
    path = real_export(inst, session)
    if inst["name"] == "y":
        with path.open("a") as out:
            print(json.dumps({"role": "user", "text": path.with_suffix(".command").read_text()}), file=out)
    return path
""")
        result = self.invoke()
        self.assertEqual(result["outcome"], "done")
        archive = self.machine.session(result["session"], {})["archive"]
        self.assertIsNone(archive["pending_note"])
        self.assertEqual(Path(archive["latest"]).read_text().count("private progress"), 1)

    def test_recipient_hits_limit_at_start_and_next_recipient_gets_the_same_note(self):
        self.configure({"x": {"live": True}, "y": {"classification": "limit"}, "z": {}}, extra="""
def opened(inst, session, log):
    return inst["name"] != "y"
""")
        result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y", "z"]))
        self.assertEqual([r[0] for r in self.rows if r[1] == "export"], ["x"])
        self.assertEqual([r[0] for r in self.rows if r[1] == "resume"], ["y", "z"])
        self.assertEqual(sum(r[1] == "note" for r in self.rows), 1)
        self.assertIn("private progress", self.rows[-1][-1])
        self.assertTrue(self.machine.snapshot()["limits"]["y"]["exhausted"])
        session = self.machine.session(result["session"], {})
        self.assertEqual([(h["from"], h["to"]) for h in session["history"]], [("x", "z")])

    def test_exactly_one_active_owner_through_note_export_import_and_start(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
def pause(inst, stage):
    root = Path(inst["home"]).parent
    (root / stage).touch()
    deadline = time.monotonic() + 10
    while not (root / (stage + ".go")).exists():
        if time.monotonic() > deadline:
            raise TimeoutError(stage)
        time.sleep(.025)


real_resume, real_export, real_import = resume, export, import_


def safe_point(inst, session):
    pause(inst, "reserved")
    return True


def resume(inst, model, session, message):
    pause(inst, "note" if inst["name"] == "x" else "starting")
    return real_resume(inst, model, session, message)


def export(inst, session):
    pause(inst, "exporting")
    return real_export(inst, session)


def import_(inst, history):
    pause(inst, "importing")
    return real_import(inst, history)
""")
        self.p.write("worker.py", WORKER + """
if name == "y":
    Path("running").touch()
    while not Path("running.go").exists():
        time.sleep(.025)
""")
        stages = ["reserved", "note", "exporting", "importing", "starting", "running"]
        sid = None
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(client.call, dict(self.job, timeout=30), api=self.api)
            try:
                for stage in stages:
                    deadline = time.monotonic() + 8
                    while not (self.p.root / stage).exists():
                        if call.done() or time.monotonic() >= deadline:
                            self.fail(f"handoff did not reach {stage}")
                        time.sleep(.025)
                    state = self.machine.snapshot()
                    owner, = state["active"].values()
                    sid = sid or owner["session"]
                    self.assertEqual(owner["session"], sid)
                    pending = stage not in ("starting", "running")
                    self.assertEqual(owner["instance"], "x" if pending else "y", stage)
                    self.assertEqual(list(state["reservations"]), ["y"] if pending else [], stage)
                    if pending:
                        self.assertEqual(state["reservations"]["y"]["session"], sid)
                        self.assertEqual(self.machine.session(sid, {})["instance"], "x")
                    if stage in ("exporting", "running"):
                        rival = client.call(dict(self.job, session=sid, message="concurrent resume"), api=self.api)
                        self.assertEqual((rival["outcome"], rival["hops"]), ("no_candidate", []))
                        self.assertEqual(list(self.machine.snapshot()["active"]), list(state["active"]))
                    (self.p.root / (stage + ".go")).touch()
            finally:
                for stage in stages:
                    (self.p.root / (stage + ".go")).touch()
                (self.p.root / "stop").touch()
            result = call.result()
        self.assertEqual((result["outcome"], result["session"], result["hops"]), ("done", sid, ["x", "y"]))
        self.assertEqual(self.machine.session(sid, {})["instance"], "y")
        self.assertFalse(self.machine.snapshot()["active"])
        self.assertFalse(self.machine.snapshot()["reservations"])

    def test_clock_rollback_during_import_requires_fresh_authority_without_a_second_note(self):
        self.configure({"x": {"live": True}, "y": {}}, extra="""
real_import = import_
def import_(inst, history):
    Path(inst["home"]).with_name("rollback").touch()
    return real_import(inst, history)
""")
        marker = self.p.root / "rollback"
        now = selection.now

        def clock():
            return now() - timedelta(hours=1) if marker.exists() else now()

        with mock.patch.object(selection, "now", side_effect=clock):
            result = self.invoke()
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["x", "y"]))
        first, second = [e for e in self.events if e["event"] == "reserved"]
        self.assertNotEqual(first["token"], second["token"])
        self.assertLess(selection.timestamp(second["at"]), selection.timestamp(first["at"]))
        self.assertEqual([e["token"] for e in self.events if e["event"] == "reservation_expired"], [first["token"]])
        self.assertEqual([e["event"] for e in self.events if e["event"] in
                          ("reserved", "recipient_checked", "transferred", "reservation_expired", "reservation_consumed")],
                         ["reserved", "recipient_checked", "transferred", "reservation_expired",
                          "reserved", "recipient_checked", "transferred", "reservation_consumed"])
        first_import, second_import = [r for r in self.rows if r[1] == "import"]
        self.assertEqual(first_import, second_import)
        self.assertEqual(sum(r[1] == "note" for r in self.rows), 1)
        self.assertEqual(sum(r[1] == "resume" for r in self.rows), 1)
        self.assertIn("private progress", self.rows[-1][-1])

    def test_expired_reservation_during_export_cannot_authorize_launch(self):
        self.configure({"x": {"live": True}, "y": {}, "z": {}}, extra="""
real_export = export
def export(inst, session):
    path = real_export(inst, session)
    Path(inst["home"]).with_name("exported").touch()
    return path
""", reserve_seconds=30)
        now = selection.now

        def clock():
            return now() + timedelta(seconds=40) if (self.p.root / "exported").exists() else now()

        with mock.patch.object(selection, "now", side_effect=clock):
            result = self.invoke()
        self.assertEqual(result["outcome"], "done")
        self.assertEqual(sum(r[1] == "note" for r in self.rows), 1)
        self.assertIn("private progress", self.rows[-1][-1])
        self.assertIn("reservation_expired", [e["event"] for e in self.events])
        first, second = [e for e in self.events if e["event"] == "reserved"]
        self.assertNotEqual(first["token"], second["token"])
        self.assertEqual([e["token"] for e in self.events if e["event"] == "reservation_expired"], [first["token"]])
        self.assertEqual(sum(r[1] == "import" for r in self.rows), 1)


class Broker(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        self.p = self.project(units=["runner"])
        self.api = self.p.api("agents")
        self.machine = client.Machine(self.api)
        self.job = {"task": 7, "model_tag": "high", "prompt_file": str(self.p.write("prompt", "private text")),
                    "agent_tags": ["work"], "timeout": 25}
        self.gate = self.p.root / "release"
        worker = self.p.write("worker.py", """
import os, time
from pathlib import Path
Path('running').write_text(str(os.getppid()))
while not Path('release').exists():
    time.sleep(.025)
print('done')
""")
        adapter = self.p.write("adapter.py", CUSTOM + f"""
initial_limits = limits
def limits(inst):
    initial = initial_limits(inst)
    try:
        return json.loads(Path(inst["home"]).with_suffix(".quota").read_bytes())
    except FileNotFoundError:
        return initial


def safe_point(inst, session):
    return False  # The worker is waiting for its tool.

def start(inst, model, call):
    with open(call["log"], "w") as stream:
        return subprocess.Popen([sys.executable, {str(worker)!r}], cwd=call["cwd"], stdout=stream), 'agent-session'
""")
        instances = {}
        for name, remaining in (("x", .9), ("y", .6), ("elsewhere", 1)):
            path = self.p.write(name + ".json", json.dumps({"limits": {"remaining": remaining}}))
            instances[name] = {"type": "demo", "home": str(path), "adapter": str(adapter), "tags": ["work"]}
        instances["elsewhere"]["host"] = "remote"
        models = {"m": {"tags": ["high"], "runs_on": {"demo": {"model": "native"}}}}
        self.settings = {"instances": instances, "models": models, "poll_seconds": 300, "active_poll_seconds": 1}
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")

    def service(self, project):
        api = project.api("runner")
        proc = subprocess.Popen(api.command("runner", "broker"), cwd=project.root,
                                env={**api.env(), "ECHO_HOME": str(self.p.home)})
        # Test crashes kill just the leader. At teardown also reap any probes
        # still using either temporary checkout before testkit removes them.
        self.addCleanup(client.process.stop, proc)
        return proc

    def stop(self, proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)

    def until(self, condition):
        end = time.monotonic() + 10
        while not condition():
            if time.monotonic() > end:
                self.fail(f"condition not met, machine state {self.state()}")
            time.sleep(.05)

    def state(self):
        with self.machine.store.lock(shared=True):
            return self.machine.read()

    def holder(self):
        try:
            return (transport.exchange(self.machine.store.path, {"op": "ping"}) or {}).get("pid")
        except transport.Unavailable:
            return None

    def quota(self, name, remaining, **fields):
        # Only limits sees the change. Never replace the adapter configuration
        # while health or classification is reading it in a different process.
        from echo.stores import write_atomic
        limits = {"remaining": remaining, **fields}
        write_atomic(self.p.root / (name + ".quota"), json.dumps(limits).encode())

    def running_source(self, call):
        # A CLI can signal readiness before its adapter returns the native ID.
        # Change the quota only after the broker has committed that same start.
        def registered():
            return (self.p.root / "running").exists() and any(
                item.get("native") for item in self.state()["active"].values())

        self.until(lambda: call.done() or registered())
        if call.done():
            self.fail(f"client exited before the quota change: {call.result()}")
        source, = self.state()["active"].values()
        self.assertEqual((source["instance"], source["native"]), ("x", "agent-session"))
        self.assertTrue(client.process.running(source))
        return source

    def test_new_leader_completes_the_reserved_handoff_during_a_live_note(self):
        # The worker acknowledges receipt and only completes the note after
        # takeover. A return from notify alone cannot prove the CLI saw it.
        self.p.write("worker.py", """
import time
from pathlib import Path
if not Path("release").exists():
    Path("running").touch()
    while not Path("instruction").exists():
        time.sleep(.025)
    command = Path("instruction").read_text(encoding="utf-8")
    note = Path(command.split("file: ")[1].splitlines()[0])
    note.write_text("finish", encoding="utf-8")
    Path("x.notified").touch()
    while not Path("release").exists():
        time.sleep(.025)
    note.write_text("finish the edit", encoding="utf-8")
print("done")
""")
        adapter = Path(self.settings["instances"]["x"]["adapter"])
        with adapter.open("a") as out:
            out.write("""
def notify(inst, session, command):
    root = Path(inst["home"]).parent
    temp = root / "pending"
    temp.write_text(command, encoding="utf-8")
    temp.replace(root / "instruction")


launch = start
def start(inst, model, call):
    if inst["name"] == "y":
        Path(inst["home"]).with_suffix(".received").write_text(call["message"], encoding="utf-8")
    return launch(inst, model, call)
""")
        other = self.project(units=["runner"])
        first = self.service(self.p)
        self.until(lambda: self.holder() == first.pid and len(self.state()["limits"]) == 2)
        second = self.service(other)
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(client.call, self.job, api=self.api)
            try:
                registered = self.running_source(call)
                self.quota("x", .01)
                self.until(lambda: (self.p.root / "x.notified").exists() or call.done())
                if call.done():
                    self.fail(f"client exited before delivery: {call.result()}")
                source, = self.state()["active"].values()
                self.assertEqual(source["instance"], "x")
                self.assertEqual(source["session"], registered["session"])
                self.assertEqual(Path(source["note"]).read_text(), "finish")
                target = self.state()["reservations"]["y"]
                self.stop(first)
                self.until(lambda: self.holder() == second.pid)
                self.assertEqual(self.state()["reservations"]["y"], target)
                self.assertFalse((self.p.root / "y.received").exists())
            finally:
                self.gate.touch()
            result = call.result()
        self.assertEqual((result["hops"], result["outcome"]), (["x", "y"], "done"))
        self.assertEqual(result["session"], target["session"])
        self.assertIn("finish the edit", (self.p.root / "y.received").read_text(encoding="utf-8"))
        events = self.machine.journal(str(self.api.project.common_dir), 7, 1)
        self.assertEqual([e["token"] for e in events if e["event"] == "reserved"], [target["token"]])
        self.assertEqual([e["broker"] for e in events if e["event"] == "selection" and e["chosen"] == ["y", "m"]],
                         [first.pid, second.pid])
        self.assertFalse(self.state()["active"])
        self.assertFalse(self.state()["reservations"])

    def test_takeover_keeps_the_child_quota_reservation_and_session(self):
        peer = self.project(units=["runner"])
        first = self.service(self.p)
        self.until(lambda: self.holder() == first.pid and len(self.state()["limits"]) == 2)
        second = self.service(peer)
        original = self.p.git("rev-parse", "HEAD")
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(client.call, self.job, api=self.api)
            try:
                self.until(lambda: (self.p.root / "running").exists() and len(self.state()["active"]) == 1)
                (key, active), = self.state()["active"].items()
                info = {k: active[k] for k in ("project", "task", "unit", "call", "session")}
                self.assertEqual(active["instance"], "x")
                job = client.normalize(self.job, self.p.root)
                with self.assertRaisesRegex(ValueError, "live session"):
                    client.reserve(self.api, job, info, "x")
                self.quota("x", .01)
                self.until(lambda: self.state()["limits"]["x"]["remaining"] == .01)
                self.until(lambda: "y" in self.state()["reservations"])
                target = self.state()["reservations"]["y"]
                self.assertEqual(target["instance"], "y")
                self.quota("x", .9)
                self.assertIsNone(second.poll())
                self.assertEqual(self.holder(), first.pid)
                with self.assertRaises(self.api.Busy), self.machine.store.lock(key="broker", wait=0):
                    self.fail("the serving broker must hold the machine lock")
                owner = {k: info[k] for k in ("project", "task", "unit")}
                self.until(lambda: (self.machine.store.path / "sessions" / (info["session"] + ".json")).exists())
                with self.machine.store.lock(shared=True):
                    before = self.machine.session(info["session"], owner)
                self.stop(first)
                self.until(lambda: self.holder() == second.pid)
                self.assertFalse(call.done())
                # The adapter host is a child of this client, never of the broker.
                lease = self.state()["active"][key]
                self.assertEqual(lease["client"]["pid"], os.getpid())
                self.assertEqual(lease["pid"], active["pid"])
                self.assertTrue(client.process.running(lease))
                parent = int((self.p.root / "running").read_text())
                if os.name == "nt":
                    freeze = module("agents.freeze")
                    self.assertIn(lease["pid"], freeze.windows_children(os.getpid()))
                    self.assertIn(parent, freeze.windows_children(lease["pid"]))
                else:
                    self.assertEqual(os.getpgid(parent), lease["pid"])
                self.assertEqual(self.state()["reservations"]["y"], target)
                self.until(lambda: self.state()["limits"]["x"]["remaining"] == .9)
                with self.machine.store.lock(shared=True):
                    self.assertEqual(self.machine.session(info["session"], owner), before)
                other = peer.run("agents", "call", "--config", "-", input=json.dumps(self.job),
                                 env={"ECHO_HOME": str(self.p.home)})
                blocked = json.loads(other.stdout)
                # x is only busy: it may be free before y's reservation ends
                self.assertEqual((blocked["outcome"], blocked["free_at"]), ("no_candidate", None))
                decision, = [e for e in self.machine.journal(None, None, 1) if e["event"] == "selection"]
                self.assertEqual(decision["task"], info["task"])
                self.assertNotEqual(decision["project"], info["project"])
                self.assertEqual(next(c["reasons"] for c in decision["candidates"] if c["instance"] == "y"),
                                 ["reserved"])
                self.assertTrue(self.machine.release(info, target["token"]))
            finally:
                self.gate.touch()
            result = call.result()
        self.assertEqual((result["outcome"], result["session"]), ("done", info["session"]))
        self.assertFalse(self.state()["active"])
        follow = dict(self.job, session=result["session"])
        denied = peer.run("agents", "call", "--config", "-", input=json.dumps(follow),
                          env={"ECHO_HOME": str(self.p.home)})
        self.assertIn("different project", denied.stderr)
        self.p.git("commit", "--allow-empty", "-qm", "later")
        self.assertEqual(client.call(follow, api=self.api)["session"], result["session"])
        saved = self.machine.session(info["session"], {"project": info["project"], "task": 7})
        self.assertEqual((saved["baseline"]["head"], saved["native"]), (original, "agent-session"))
        decisions = [r for r in self.machine.journal(None, None, 10) if r["event"] == "selection"]
        self.assertEqual([r["broker"] for r in decisions], [first.pid, first.pid, second.pid, second.pid])

    def test_renew_in_election_gap_then_handoff_on_replacement_with_same_lease(self):
        other = self.project(units=["runner"])
        first = self.service(self.p)
        self.until(lambda: self.holder() == first.pid and len(self.state()["limits"]) == 2)
        job = dict(client.normalize(self.job, self.p.root), log=str(self.p.root / "agent.log"))
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(self.api.project.common_dir)}
        channel = client.Channel(self.api, info)
        channel.event("call", config={"log": job["log"]})
        _, admitted = client.decide(channel, job)
        key = admitted["key"]
        with channel.lease(key):
            self.stop(first)
            channel.send("renew", key=key)
            self.assertIsNotNone(channel.local)
            channel.send("finish", key=key, kind="limit", observed={"remaining": 0}, success=False)
            second = self.service(other)
            self.until(lambda: self.holder() == second.pid and time.monotonic() >= channel.discover_after)
            grant = client.handoff(channel, job, key, "x")["reservation"]
            self.assertEqual(grant["instance"], "y")
            self.assertIsNone(channel.local)
            self.assertTrue(channel.send("release", token=grant["token"])["released"])
        decisions = [e["broker"] for e in self.machine.journal(None, None, 1) if e["event"] == "selection"]
        self.assertEqual(decisions, [first.pid, second.pid])
        self.assertFalse(self.state()["active"])

    def test_broker_appearing_during_local_preparation_discards_failed_local_poll(self):
        job = dict(client.normalize(self.job, self.p.root), log=str(self.p.root / "agent.log"))
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(self.api.project.common_dir)}
        channel = client.Channel(self.api, info)
        registry = client.Registry(self.api)
        self.p.write("x.json", json.dumps({"limits_error": "offline failure"}))
        stale = client.prepare(self.api, registry, job, channel.snapshot())
        self.assertIn("limits failed", stale.choice.candidates["x", "m"].problem)
        self.p.write("x.json", json.dumps({"limits": {"remaining": .9}}))
        first = self.service(self.p)
        self.until(lambda: self.holder() == first.pid and len(self.state()["limits"]) == 2
                   and time.monotonic() >= channel.discover_after)
        self.assertTrue(channel.decide("admit", stale, job)["retry"])
        self.assertFalse(self.state()["active"])
        _, admitted = client.decide(channel, job)
        with channel.lease(admitted["key"]):
            self.assertEqual(admitted["chosen"], ["x", "m"])
            self.assertIsNone(channel.local)

    def test_new_leader_schedules_from_original_measurement_for_active_and_idle_instances(self):
        self.settings["active_poll_seconds"] = 60
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        leader = broker.Poller(self.api, self.machine, Event())
        registry = leader.registry()
        when = selection.now()
        state = self.state()
        state["active"]["lease"] = {"instance": "x"}
        for name, age in (("x", 59), ("y", 299)):
            measured = when - timedelta(seconds=age)
            state["limits"][name] = selection.snapshot({"remaining": .8}, measured, registry.instances[name])
        with mock.patch.object(leader, "schedule") as schedule:
            leader.schedule_due(registry, state, when)
            schedule.assert_not_called()
            leader.schedule_due(registry, state, when + timedelta(seconds=1))
            self.assertCountEqual([c.args[1:] for c in schedule.call_args_list], [("x", 60), ("y", 300)])

    def test_status_explains_unavailable_provider_quota_without_compatible_models(self):
        adapter = self.p.write("provider.py", CUSTOM + """
def model_account(inst, model):
    return {"provider": "demo", "id": "account"}, ""
""")
        self.settings["instances"]["provider"] = {"type": "provider", "adapter": str(adapter),
                                                  "home": str(self.p.root / "x.json")}
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        status = self.p.run("agents", "status")
        self.assertEqual(status.returncode, 0, status.stderr)
        rows = json.loads(status.stdout)
        self.assertIn("without a compatible model", rows["provider"]["quota_problem"])
        self.assertIsNone(rows["x"]["quota_problem"])

    def test_broker_confirms_limits_only_identity_for_export_on_redirect(self):
        self.p.write("x.json", json.dumps({"limits": {"remaining": .9, "account": "source"}}))
        adapter = Path(self.settings["instances"]["x"]["adapter"])
        with adapter.open("a") as out:
            out.write("""
def export(inst, session):
    path = Path(inst["_history_dir"]) / "account.jsonl"
    path.write_text(json.dumps({"role":"user","text":inst["_account"] or "unknown"}))
    if inst["name"] == "x":
        with Path(inst["home"]).with_suffix(".exports").open("a") as out:
            print(session, inst["_account"], file=out)
    return path


def import_(inst, path):
    Path(inst["home"]).with_suffix(".received").write_text(Path(path).read_text())
    return "agent-session"
""")
        self.gate.touch()
        service = self.service(self.p)
        self.until(lambda: self.holder() == service.pid and len(self.state()["limits"]) == 2)
        first = client.call(self.job, api=self.api)
        self.assertEqual((first["outcome"], first["instance"]), ("done", "x"), first)
        # Change only the limits hook's answer. The cached quota remains
        # usable until the broker revalidates the account for this resume.
        cache = self.state()
        self.assertFalse(cache["active"])
        self.assertEqual(cache["limits"]["x"]["remaining"], .9)
        self.quota("x", 0, account="source")
        result = client.call(dict(self.job, session=first["session"]), api=self.api)
        self.assertEqual((result["outcome"], result["hops"]), ("done", ["y"]), result)
        self.assertEqual(result["session"], first["session"])
        events = self.machine.journal(str(self.api.project.common_dir), 7, 1)
        refused = next(e for e in events if e["event"] == "selection")
        self.assertEqual((refused["broker"], refused["chosen"]), (service.pid, None))
        source, = refused["candidates"]
        self.assertEqual((source["instance"], source["remaining"], source["account"]), ("x", 0, "source"))
        self.assertEqual(source["reasons"], ["limit"])
        # Both the original checkpoint and the export after redirection
        # must carry the broker-confirmed account.
        self.assertEqual((self.p.root / "x.exports").read_text().splitlines(), ["agent-session source"] * 2)
        self.assertEqual(json.loads((self.p.root / "y.received").read_text())["text"], "source")

    def test_identity_checks_during_an_active_poll_share_only_the_next_measurement(self):
        adapter = Path(self.settings["instances"]["x"]["adapter"])
        with adapter.open("a") as out:
            out.write("""
read_limits = limits
def limits(inst):
    value = read_limits(inst)
    home = Path(inst["home"])
    home.with_suffix(".sampled").touch()
    while not home.with_name("release").exists():
        time.sleep(.025)
    return value
""")
        leader = broker.Poller(self.api, self.machine, Event())
        current = leader.registry()
        self.quota("x", .9, account="source")
        active = leader.schedule(current, "x", current.active_poll_seconds)
        try:
            self.until(lambda: (self.p.root / "x.sampled").exists())
            self.quota("x", 0, account="replacement")
            check = leader.schedule(current, "x", 0)
            second = leader.schedule(current, "x", 0)
            shared = leader.schedule(current, "x", current.active_poll_seconds)
        finally:
            self.gate.touch()
            active.result(timeout=10)
        self.assertEqual(check.result(timeout=10), {})
        self.assertIs(shared, active)
        self.assertIsNot(check, active)
        self.assertIs(second, check)
        record = self.state()["limits"]["x"]
        self.assertEqual((record["remaining"], record["account"]), (0, "replacement"))
        self.assertEqual((self.p.root / "x.poll").read_text().splitlines(), ["poll", "poll"])

    def test_silent_broker_cannot_extend_the_decision_past_the_call_budget(self):
        secret = "1" * 64
        received = Event()
        release = Event()

        def hang(listener):
            conn, _ = listener.accept()
            with conn, conn.makefile("rwb") as stream:
                hello = transport.read(stream)
                transport.send(stream, nonce="2" * 64, contract=registry.CONTRACT,
                               proof=transport.proof(secret, "server", hello["nonce"]))
                self.assertEqual(transport.read(stream)["request"]["op"], "admit")
                received.set()
                release.wait(5)

        with socket.socket() as listener, ThreadPoolExecutor(max_workers=1) as pool:
            listener.bind((transport.LOCAL, 0))
            listener.listen()
            listener.settimeout(4)
            server = pool.submit(hang, listener)
            address = {"port": listener.getsockname()[1], "version": 2, "secret": secret,
                       "pid": os.getpid(), "birth": client.process.birth(os.getpid())}
            start = time.monotonic()
            try:
                with self.assertRaises(transport.Unavailable):
                    transport.exchange(address, {"op": "admit", "deadline": start + .5})
                self.assertTrue(received.is_set())
                self.assertLess(time.monotonic() - start, 2)
            finally:
                release.set()
                server.result()

    def test_v2_wire_client_receives_authenticated_refusal_without_local_fallback(self):
        service = self.service(self.p)
        self.until(lambda: self.holder() == service.pid and len(self.state()["limits"]) == 2)
        address = transport.discover(self.machine.store.path)
        secret = address["secret"]
        nonce = "1" * 64
        # The old framing omitted contract in both the hello and lifecycle message.
        # An EOF or invalid envelope here would tell that client to write locally.
        request = {"op": "event", "id": "legacy", "event": "old_client", "info": {}, "fields": {},
                   "until": selection.retry_time(selection.now(), 60)}
        with socket.create_connection((transport.LOCAL, address["port"]), timeout=3) as sock, sock.makefile("rwb") as stream:
            transport.send(stream, version=2, nonce=nonce)
            hello = transport.read(stream)
            self.assertEqual(hello["proof"], transport.proof(secret, "server", nonce))
            transport.send(stream, proof=transport.proof(secret, "client", hello["nonce"]), request=request)
            answer = transport.read(stream)["answer"]
        self.assertIn("incompatible", answer["error"])
        self.assertNotIn("event:legacy", self.state()["pending"])
        self.assertFalse(self.state()["active"])

    def test_incompatible_leader_never_receives_provisional_lifecycle_messages(self):
        proc = self.service(self.p)
        self.until(lambda: self.holder() == proc.pid and len(self.state()["limits"]) == 2)
        info = {"call": "a", "task": 7, "unit": None, "session": "sid", "project": str(self.api.project.common_dir)}
        channel = client.Channel(self.api, info)
        job = dict(client.normalize(self.job, self.p.root), log=str(self.p.root / "agent.log"))
        _, admitted = client.decide(channel, job)
        key = admitted["key"]
        with channel.lease(key):
            with mock.patch.object(transport, "CONTRACT", 2), mock.patch.object(transport, "send", wraps=transport.send) as sent:
                with self.assertRaises(transport.Incompatible):
                    client.Channel(self.api, info).send("session")
                channel.send("start", key=key, native="provisional", provisional=True, baseline={})
                self.assertTrue(channel.incompatible)
                self.assertFalse(channel.send("watch", key=key)["due"])
                self.assertFalse(any("request" in c.kwargs for c in sent.call_args_list))
                self.assertIsNone(self.machine.session("sid", {}, required=False))
        self.assertFalse(self.state()["active"])

    def test_registry_documentation_is_not_policy_and_contract_mismatch_is_explicit(self):
        schema = registry.schema_of(self.api)
        schema["properties"]["poll_seconds"]["description"] = "Another set documents this field differently"
        proc = self.service(self.p)
        self.until(lambda: self.holder() == proc.pid and len(self.state()["limits"]) == 2)
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(self.api.project.common_dir)}
        channel = client.Channel(self.api, info)
        job = dict(client.normalize(self.job, self.p.root), log=str(self.p.root / "agent.log"))
        with mock.patch.object(registry, "schema_of", return_value=schema):
            _, admitted = client.decide(channel, job)
            with channel.lease(admitted["key"]):
                self.assertEqual(admitted["chosen"], ["x", "m"])
        with mock.patch.object(channel_module, "CONTRACT", 99), \
                self.assertRaisesRegex(ValueError, "client 99, broker 3"):
            client.decide(channel, job)
        prepared = client.prepare(self.api, client.Registry(self.api), job, channel.snapshot())
        prepared.registry.version = "different-defaults"
        with self.assertRaisesRegex(ValueError, "incompatible agents defaults"):
            channel.decide("admit", prepared, job)
        self.assertIsNone(channel.local)

    def test_absent_provider_uses_normal_inventory_interval_without_failed_probe_loop(self):
        adapter = self.p.write("partial.py", CUSTOM + """
def model_account(inst, model):
    if model["model"] == "missing":
        return None, "model provider unavailable"
    return {"provider": "connected", "id": "a"}, ""
""")
        self.settings["instances"] = {"x": dict(self.settings["instances"]["x"], adapter=str(adapter))}
        self.settings["models"]["other"] = {"tags": ["high"], "runs_on": {"demo": {"model": "missing"}}}
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        leader = broker.Poller(self.api, self.machine, Event())
        current = leader.registry()
        self.assertEqual(leader.schedule(current, "x", 300).result(timeout=10), {})
        state = self.state()
        self.assertEqual(state["providers"]["x"]["connected"]["remaining"], .9)
        self.assertEqual((self.p.root / "x.poll").read_text().splitlines(), ["poll"])
        self.assertFalse(leader.failures)
        with mock.patch.object(leader, "schedule") as schedule:
            when = selection.now()
            for seconds in (6, 60, 200):
                leader.schedule_due(current, state, when + timedelta(seconds=seconds))
            schedule.assert_not_called()
            leader.schedule_due(current, state, when + timedelta(seconds=301))
            schedule.assert_called_once_with(current, "x", 300)

    def hang_first_probe(self):
        adapter = self.p.write("hung.py", CUSTOM + """
def limits(inst):
    import os
    from echo_ext.agents import process
    pid = os.getpid()
    with inst["_api"].store("logs").lock(key="hung-probe", wait=0) as store:
        store.write("hung-probe.json", json.dumps({"pid": pid, "birth": process.birth(pid)}))
        while True:
            time.sleep(1)
""")
        self.probe_store = self.api.store("logs")
        self.probe_marker = self.probe_store.path / "hung-probe.json"
        self.settings["instances"]["x"]["adapter"] = str(adapter)
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")

    def assert_probe_stopped(self, probe):
        # A later CLI can already have reused the PID. Check the original
        # process and independently require the OS to have released its lock.
        self.assertGreater(probe["pid"], 0)
        self.assertIsNotNone(probe["birth"])
        self.assertFalse(client.process.running(probe), probe)
        with self.probe_store.lock(key="hung-probe", wait=0):
            self.assertEqual(json.loads(self.probe_marker.read_bytes()), probe)

    def test_probe_deadline_covers_descendants_after_the_adapter_returns(self):
        self.p.write("descendant.py", """
import time
from pathlib import Path
end = time.monotonic() + 15
while not Path("release").exists() and time.monotonic() < end:
    time.sleep(.05)
Path("escaped").touch()
""")
        wrapper = self.p.write("probe.py", """
import subprocess, sys
from pathlib import Path
worker = subprocess.Popen([sys.executable, "descendant.py"])
Path("descendant.pid").write_text(str(worker.pid))
print("{}")
""")
        try:
            with self.assertRaises(TimeoutError):
                client.process.guarded_json(self.api, [sys.executable, str(wrapper)], {}, 2, None)
            pid = int((self.p.root / "descendant.pid").read_text())
            self.until(lambda: client.process.birth(pid) is None)
            self.assertFalse((self.p.root / "escaped").exists())
        finally:
            self.gate.touch()

    def test_dead_leader_loses_its_hung_probe_but_the_client_keeps_its_agent(self):
        self.hang_first_probe()
        self.settings["instances"]["y"]["tags"].append("only-y")
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        first = self.service(self.p)
        self.until(lambda: self.probe_marker.exists() and "y" in self.state()["limits"])
        probe = json.loads(self.probe_marker.read_bytes())
        self.assertTrue(client.process.running(probe), probe)
        with self.assertRaises(self.api.Busy), self.probe_store.lock(key="hung-probe", wait=0):
            self.fail("the live probe must hold its lock")
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(client.call, dict(self.job, agent_tags=["only-y"]), api=self.api)
            try:
                self.until(lambda: (self.p.root / "running").exists()
                           and any(client.process.running(a) for a in self.state()["active"].values()))
                self.stop(first)
                self.until(lambda: not client.process.running(probe))
                self.assert_probe_stopped(probe)
                self.assertFalse(call.done())
                agent, = self.state()["active"].values()
                self.assertEqual(agent["instance"], "y")
                self.assertTrue(client.process.running(agent))
            finally:
                self.gate.touch()
            self.assertEqual(call.result()["outcome"], "done")

    def test_offline_hung_probe_is_stopped_and_other_probe_has_the_call_context(self):
        self.hang_first_probe()
        original = Path(self.settings["instances"]["y"]["adapter"]).read_text()
        adapter = self.p.write("context.py", original + """
def limits(inst):
    job = inst["_call"]
    assert job["env"]["PROBE_INPUT"] == "private context" and job["task"] == 7
    return {"remaining": .76}
""")
        self.settings["instances"]["y"]["adapter"] = str(adapter)
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        self.gate.touch()
        with mock.patch.object(client.polling, "PROBE_TIMEOUT", 4):
            answer = client.call(dict(self.job, env={"PROBE_INPUT": "private context"}), api=self.api)
        self.assertEqual((answer["instance"], answer["outcome"]), ("y", "done"))
        self.assertEqual(self.state()["limits"]["y"]["remaining"], .76)
        self.assert_probe_stopped(json.loads(self.probe_marker.read_bytes()))
        journal = self.machine.journal(None, None, 1)
        self.assertNotIn("private context", json.dumps(journal))
        decision, = [e for e in journal if e["event"] == "selection"]
        self.assertIsNone(decision["broker"])
        x, = [r for r in decision["candidates"] if r["instance"] == "x"]
        self.assertIn("TimeoutError", x["detail"])

    def test_hung_limits_process_is_stopped_and_healthy_candidate_can_start(self):
        self.hang_first_probe()
        self.gate.touch()
        poller = self.machine.poller = broker.Poller(self.api, self.machine, Event())
        chosen = []

        def exchange(address, request):
            reply = self.machine.dispatch(request, broker=123)
            if request["op"] == "admit":
                chosen.append(reply["chosen"])
            return reply

        with mock.patch.object(transport, "discover", return_value={"version": 2}), \
                mock.patch.object(transport, "exchange", side_effect=exchange), \
                mock.patch.object(client.polling, "PROBE_TIMEOUT", 4):
            answer = client.call(self.job, api=self.api)
            # The decision need not wait for the hung probe. The probe still ends at its own bound.
            self.until(lambda: not poller.flights)
        self.assertEqual(chosen, [["y", "m"]])
        self.assertEqual((answer["instance"], answer["outcome"]), ("y", "done"))
        self.assert_probe_stopped(json.loads(self.probe_marker.read_bytes()))

        def failures():
            return [e for e in self.machine.journal(None, None, 10) if e["event"] == "poll_failed"]

        self.until(failures)  # recorded just after the flight ends
        failure, = failures()
        self.assertEqual(failure["instance"], "x")
        self.assertIn("TimeoutError", failure["reason"])
        selection_event, = [e for e in self.machine.journal(None, None, 1) if e["event"] == "selection"]
        self.assertEqual(selection_event["broker"], 123)
        x, = [r for r in selection_event["candidates"] if r["instance"] == "x"]
        # Refused as still running, or with the probe's own failure when that came first.
        self.assertRegex(x["detail"], "quota probe timed out|TimeoutError")

    def test_a_slow_poll_does_not_hold_back_a_ready_instance_and_publishes_later(self):
        adapter = self.p.write("slow.py", CUSTOM + """
def limits(inst):
    release = Path(inst["home"]).with_suffix(".release")
    end = time.monotonic() + 20
    while not release.exists() and time.monotonic() < end:
        time.sleep(.05)
    return {"remaining": .5}
""")
        self.settings["instances"]["x"]["adapter"] = str(adapter)
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        poller = self.machine.poller = broker.Poller(self.api, self.machine, Event())
        waiting = []
        self.gate.touch()  # the agent may answer as soon as it starts

        def exchange(address, request):
            if request["op"] != "admit":
                return self.machine.dispatch(request, broker=123)
            # Only the broker is short of patience: the client's own check before it must offer both instances.
            with mock.patch.object(client.polling, "PATIENCE_SECONDS", .5):
                reply = self.machine.dispatch(request, broker=123)
            waiting.append((reply["chosen"], bool(poller.flights)))
            (self.p.root / "x.release").touch()
            return reply

        with mock.patch.object(transport, "discover", return_value={"version": 2}), \
                mock.patch.object(transport, "exchange", side_effect=exchange):
            answer = client.call(self.job, api=self.api)
        self.assertEqual(waiting, [(["y", "m"], True)])
        self.assertEqual((answer["instance"], answer["outcome"]), ("y", "done"))
        self.until(lambda: self.state()["limits"].get("x", {}).get("remaining") == .5)

    def test_active_polling_is_faster_and_remote_instances_are_never_probed(self):
        adapter = Path(self.settings["instances"]["x"]["adapter"])
        with adapter.open("a") as out:
            out.write("""
def session_binding(inst):
    Path(inst["home"]).with_suffix(".binding").touch()
    return inst["name"]
""")
        proc = self.service(self.p)
        self.until(lambda: self.holder() == proc.pid and len(self.state()["limits"]) == 2)
        with ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(client.call, self.job, api=self.api)
            try:
                self.running_source(call)
                self.quota("x", .04)
                self.until(lambda: self.state()["limits"]["x"]["remaining"] == .04)
                self.assertGreaterEqual(len((self.p.root / "x.poll").read_text().splitlines()), 2)
                self.assertEqual((self.p.root / "y.poll").read_text().splitlines(), ["poll"])
                self.assertFalse((self.p.root / "elsewhere.poll").exists())
            finally:
                self.gate.touch()
            self.assertEqual(call.result()["outcome"], "done")
        self.assertEqual(client.call(self.job, api=self.api)["instance"], "y")
        decision, = [e for e in self.machine.journal(None, None, 1) if e["event"] == "selection"]
        self.assertEqual(decision["broker"], proc.pid)
        x, = [c for c in decision["candidates"] if c["instance"] == "x"]
        self.assertEqual((x["remaining"], x["reasons"]), (.04, ["limit"]))
        remote, = [c for c in decision["candidates"] if c["instance"] == "elsewhere"]
        self.assertEqual(remote["detail"], "remote host unavailable")
        self.stop(proc)
        result = client.call(self.job, api=self.api)
        self.assertEqual((result["instance"], result["outcome"]), ("y", "done"))
        self.assertIn("broker_unavailable", [e["event"] for e in self.machine.journal(None, None, 1)])
        self.assertTrue((self.p.root / "x.binding").exists())
        self.assertFalse((self.p.root / "elsewhere.binding").exists())
        self.assertFalse((self.p.root / "elsewhere.poll").exists())

    def test_service_reloads_the_registry_and_expires_an_idle_reservation(self):
        self.settings["reserve_seconds"] = 1
        self.settings["instances"]["y"]["tags"].append("only-y")
        path = self.p.home / "settings.json"
        path.write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        proc = self.service(self.p)
        self.until(lambda: self.holder() == proc.pid and len(self.state()["limits"]) == 2)
        info = {"call": "call", "session": "session", "task": 7, "unit": None,
                "project": str(self.api.project.common_dir)}
        job = client.normalize(self.job, self.p.root)
        interrupted(self.machine, info, "x", job)
        reservation = client.reserve(self.api, job, info, "x")["reservation"]
        self.assertEqual(reservation["instance"], "y")
        self.settings["instances"]["elsewhere"]["host"] = "local"
        path.write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        self.until(lambda: "elsewhere" in self.state()["limits"] and not self.state()["reservations"])
        self.assertEqual(self.holder(), proc.pid)
        expired = [e for e in self.machine.journal(info["project"], 7, 5) if e["event"] == "reservation_expired"]
        self.assertEqual([e["token"] for e in expired], [reservation["token"]])
        self.gate.touch()
        next_job = dict(self.job, task=8, agent_tags=["only-y"])
        result = client.call(next_job, api=self.p.api("agents"))
        self.assertEqual((result["instance"], result["outcome"]), ("y", "done"))

    def test_socket_client_never_opens_broker_state_and_can_request_handoff(self):
        proc = self.service(self.p)
        self.until(lambda: self.holder() == proc.pid and len(self.state()["limits"]) == 2)
        self.gate.touch()
        store = self.api.store

        def client_store(name):
            self.assertNotEqual(name, "calls")
            return store(name)

        with mock.patch.object(self.api, "store", side_effect=client_store):
            first = client.call(self.job, api=self.api)
            self.assertEqual(first["outcome"], "done")
            resumed = client.call(dict(self.job, session=first["session"]), api=self.api)
            self.assertEqual((resumed["outcome"], resumed["session"]), ("done", first["session"]))
            job = client.normalize(self.job, self.p.root)
            job["log"] = str(self.p.root / "agent.log")
            info = {"call": "call", "session": "live", "task": 7, "unit": None,
                    "project": str(self.api.project.common_dir)}
            channel = client.Channel(self.api, info)
            _, answer = client.decide(channel, job)
            key = answer["key"]
            with channel.lease(key):
                channel.send("renew", key=key)
                self.assertIsNone(client.handoff(channel, job, key, "x")["chosen"])
                with self.assertRaisesRegex(ValueError, "original filters"):
                    client.handoff(channel, dict(job, agent_tags=[]), key, "x")
                channel.send("finish", key=key, kind="limit", observed={"remaining": 0}, success=False)
                target = client.handoff(channel, job, key, "x")["reservation"]
                self.assertEqual(target["instance"], "y")
                self.assertTrue(channel.send("release", token=target["token"])["released"])
            self.assertIsNone(channel.local)
        self.assertFalse(self.state()["active"])
        self.assertFalse(self.state()["reservations"])

    def test_parallel_clients_share_one_refresh_of_a_stale_quota(self):
        from threading import Barrier
        self.settings["instances"]["x"]["max_parallel"] = 2
        # Count only the refresh needed for admission. A separate test checks
        # the periodic active poll, which can run while the CLI is finishing.
        self.settings["active_poll_seconds"] = self.settings["poll_seconds"]
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        proc = self.service(self.p)
        self.until(lambda: self.holder() == proc.pid and len(self.state()["limits"]) == 2)
        self.gate.touch()

        def expire():
            # Invalidate only once both clients are ready to send. Otherwise
            # maintenance can finish the refresh during client preparation.
            with self.machine.store.lock():
                state = self.machine.read()
                self.assertEqual(state["limits"]["x"]["remaining"], .9)
                self.quota("x", .8)
                state["limits"]["x"]["checked_at"] = "2001-01-01T00:00:00Z"
                self.machine.save(state)

        barrier = Barrier(2, action=expire, timeout=10)
        exchange = transport.exchange

        def together(address, request):
            if request["op"] == "admit":
                barrier.wait()
            return exchange(address, request)

        with mock.patch.object(transport, "exchange", side_effect=together), ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(client.call, dict(self.job, task=i), api=self.api) for i in (1, 2)]
            results = [f.result() for f in calls]
        self.assertEqual([(r["outcome"], r["instance"]) for r in results], [("done", "x")] * 2)
        for task in (1, 2):
            events = self.machine.journal(str(self.api.project.common_dir), task, 1)
            decision, = [e for e in events if e["event"] == "selection"]
            self.assertEqual(decision["broker"], proc.pid)
            x, = [row for row in decision["candidates"] if row["instance"] == "x"]
            self.assertEqual(x["remaining"], .8)
        self.assertEqual((self.p.root / "x.poll").read_text().splitlines(), ["poll", "poll"])
        self.assertEqual((self.p.root / "y.poll").read_text().splitlines(), ["poll"])

    def test_broker_rejects_stale_policy_and_checks_a_live_source_threshold(self):
        self.settings["instances"]["x"]["max_parallel"] = 2
        path = self.p.home / "settings.json"
        path.write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        proc = self.service(self.p)
        self.until(lambda: self.holder() == proc.pid and len(self.state()["limits"]) == 2)
        job = client.normalize(self.job, self.p.root)
        job["log"] = str(self.p.root / "active.log")
        info = {"call": "a", "task": 7, "unit": None, "session": "a", "project": str(self.api.project.common_dir)}
        channel = client.Channel(self.api, info)
        _, admitted = client.decide(channel, job)
        with channel.lease(admitted["key"]):
            other = client.Channel(self.api, dict(info, task=8, call="b", session="b"))
            fresh = dict(job, log=str(self.p.root / "other.log"))
            old = client.prepare(self.api, client.Registry(self.api), fresh, other.snapshot())
            self.settings["instances"]["x"]["max_parallel"] = 1
            path.write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
            self.assertTrue(other.decide("admit", old, fresh)["retry"])
            _, new = client.decide(other, fresh)
            with other.lease(new["key"]):
                self.assertEqual(new["chosen"], ["y", "m"])
            self.quota("x", .01)
            self.until(lambda: self.state()["limits"]["x"]["remaining"] == .01)
            grant = client.handoff(channel, job, admitted["key"], "x")["reservation"]
            self.assertEqual(grant["instance"], "y")
            self.assertTrue(channel.send("release", token=grant["token"])["released"])

    def test_limits_exception_is_isolated_and_the_same_broker_polls_again(self):
        self.settings["poll_seconds"] = 1
        (self.p.home / "settings.json").write_text(json.dumps({"agents": self.settings}), encoding="utf-8")
        self.p.write("x.json", json.dumps({"limits_error": "private adapter detail"}))
        self.gate.touch()
        proc = self.service(self.p)

        def failures():
            return [e for e in self.machine.journal(None, None, 10)
                    if e["event"] == "poll_failed" and e["instance"] == "x"]

        self.until(lambda: failures() and "y" in self.state()["limits"])
        self.assertIn("RuntimeError", failures()[0]["reason"])
        self.assertNotIn("x", self.state()["limits"])
        first = client.call(self.job, api=self.api)
        self.assertEqual((first["outcome"], first["instance"]), ("done", "y"))
        self.p.write("x.json", json.dumps({"limits": {"remaining": .95}}))
        self.until(lambda: self.state()["limits"].get("x", {}).get("remaining") == .95)
        second = client.call(self.job, api=self.api)
        self.assertEqual((second["outcome"], second["instance"]), ("done", "x"))
        events = self.machine.journal(None, None, 10)
        self.assertEqual([e["broker"] for e in events if e["event"] == "selection"], [proc.pid, proc.pid])
        self.assertNotIn("private adapter detail", json.dumps(events))


FAKE = r"""
import json, os, subprocess, sys, time
from pathlib import Path

kind, *args = sys.argv[1:]
home = Path(os.environ[{"codex": "CODEX_HOME", "opencode": "XDG_DATA_HOME", "claude": "CLAUDE_CONFIG_DIR"}[kind]])
# The registry resolves the home, including Windows short names in the temporary root.
assert home == (Path(__file__).parent.parent / ("account-" + kind)).resolve()
if os.environ.get("CHECK_ACCOUNT"):
    for key in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN"):
        assert key not in os.environ
native = Path(__file__).with_name(kind + ".session")


def check_session(initial_flag, resume_flag):
    if native.exists():
        assert args[args.index(resume_flag) + 1] == native.read_text()
    else:
        native.write_text(args[args.index(initial_flag) + 1])


def emit(**event):
    if "type" in event and (pidfile := os.environ.pop("FAKE_CLI_PIDFILE", None)):
        Path(pidfile).write_text(str(os.getpid()))
    print(json.dumps(event), flush=True)


def after_answer():
    if orphan := os.environ.get("FAKE_CLI_ORPHAN"):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        Path(orphan).write_text(str(child.pid))
        return
    if delay := os.environ.get("FAKE_CLI_LINGER"):
        time.sleep(float(delay))

if args[0] in ("auth", "login", "models"):
    time.sleep(float(os.environ.get("FAKE_SLOW_" + kind.upper(), 0)))
    if os.environ.get("FAKE_HANG") in (kind, args[0]):
        # A .cmd or shell shim leaves the real CLI as a descendant which holds the output open.
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        Path(__file__).with_name("hung.pid").write_text(str(child.pid))
        time.sleep(60)

if args[0] == "auth":
    if kind == "claude":
        print(os.environ.get("FAKE_AUTH") or json.dumps({"loggedIn": True, "email": "a@example.org"}))
    else:
        assert "--standalone" in args
        accounts = [{"id": "test", "connections": [{"type": "credential", "label": "work", "id": "a"}]}]
        print(os.environ.get("FAKE_CONNECTIONS") or json.dumps(accounts))
elif args[0] == "models":
    print(os.environ.get("FAKE_MODELS", ""))
elif args[0] == "login":
    assert args[1] == "status"
elif args[0] == "app-server":
    for line in sys.stdin:
        request = json.loads(line)
        if "id" not in request:
            continue
        mode = os.environ.get("FAKE_SERVER")
        if request["method"] == "account/read":
            if mode == "closed":
                sys.exit(1)
            if mode == "unsupported":
                emit(id=request["id"], error={"code": -32601})
                continue
        email = "next@example.org" if mode == "changed" else "b@example.org"
        replies = {"initialize": {}, "account/read": {"account": {"email": email}},
                   "account/rateLimits/read": {"rateLimits": {
                       "primary": {"usedPercent": 12, "resetsAt": int(time.time()) + 3600},
                       "secondary": {"usedPercent": 72, "resetsAt": int(time.time()) + 7200}}}}
        emit(id=request["id"], result=replies[request["method"]])
elif kind == "claude" and os.environ.get("FAKE_CONNECT"):
    mode = os.environ["FAKE_CONNECT"]
    attempts = Path(__file__).with_name("attempts.jsonl")
    number = len(attempts.read_text().splitlines()) if attempts.exists() else 0
    flag = "--resume" if "--resume" in args else "--session-id"
    sid = args[args.index(flag) + 1]
    with attempts.open("a") as out:
        print(json.dumps([flag, sid, sys.stdin.read()]), file=out)
    if not number:
        if mode != "before":
            emit(type="system", subtype="init", session_id=sid)
            emit(type="assistant", message={"content":[{"type":"text","text":"edited"}]})
        emit(type="result", is_error=True, result="connection reset by peer")
        sys.exit(1)
    if mode == "refused" and number == 1:
        emit(type="result", is_error=True, result="invalid session")
        sys.exit(1)
    emit(type="system", subtype="init", session_id=sid)
    emit(type="result", result="completed")
elif os.environ.get("FAKE_CLI_ERROR"):
    print(os.environ["FAKE_CLI_ERROR"])
    sys.exit(1)
elif os.environ.get("FAKE_CLI_EVENT"):
    print(os.environ["FAKE_CLI_EVENT"], flush=True)
    after_answer()
elif kind == "claude":
    check_session("--session-id", "--resume")
    if "--tools" in args:
        assert args[args.index("--tools") + 1] == ""
    else:
        assert "--dangerously-skip-permissions" in args
    assert "stream-json" in args
    denied = args[args.index("--disallowedTools") + 1:]
    assert denied == ["ScheduleWakeup", "CronCreate", "CronDelete", "Monitor", "RemoteTrigger"], denied
    emit(type="rate_limit_event", rate_limit_info={"status": "allowed", "utilization": .4,
                                                 "resetsAt": int(time.time()) + 1800})
    emit(type="result", result=sys.stdin.read().strip())
    after_answer()
elif kind == "codex":
    assert "--json" in args and "native" in args
    tools = "--dangerously-bypass-approvals-and-sandbox" in args
    if not tools:
        assert args[args.index("-s") + 1] == "read-only" and "--ignore-user-config" in args
        assert args[args.index("shell_tool") - 1] == "--disable" and 'web_search="disabled"' in args
    with Path(__file__).with_name("codex.modes").open("a") as out:
        print("tools" if tools else "read-only", file=out)
    if native.exists():
        assert args[args.index("resume") + 1] == native.read_text()
    else:
        native.write_text("server-thread")
    emit(type="thread.started", thread_id="server-thread")
    emit(type="item.completed", item={"type": "agent_message", "text": sys.stdin.read().strip()})
    emit(type="turn.completed")
    after_answer()
else:
    check_session("--session", "--session")
    assert "--standalone" in args and args[args.index("-m") + 1] in ("native#high", "test/native#high", "go/native#high",
                                                                        "opencode-go/native#high")
    assert "--auto" in args and args[args.index("--format") + 1] == "json"
    agent = args[args.index("--agent") + 1] if "--agent" in args else ""
    if agent:
        assert json.loads(os.environ["OPENCODE_CONFIG_CONTENT"])["agent"][agent]["permission"] == {"*": "deny"}
    with Path(__file__).with_name("opencode.agents").open("a") as out:
        print(agent or "-", file=out)
    emit(type="text", part={"text": Path(args[args.index("-f") + 1]).read_text()})
    emit(type="step_finish", part={"reason": "stop"})
    after_answer()
"""


class SafePoints(TestCase):
    tags = ("cpu-low", "disk-low")

    def test_interleaved_tools_and_incomplete_transcript(self):
        project = self.project(units=["agents"])
        inst = {"home": str(project.root)}
        for adapter, name in [(adapters.claude, "projects/test/sid.jsonl"),
                              (adapters.codex, "sessions/2026/01/01/rollout-test-sid.jsonl")]:
            with self.subTest(adapter=adapter.__name__):
                def event(key, opened, text=""):
                    if adapter is adapters.claude:
                        part = {"type": "tool_use", "id": key} if opened else {
                            "type": "tool_result", "tool_use_id": key, "content": text}
                        return json.dumps({"type": "assistant" if opened else "user", "message": {"content": [part]}})
                    return json.dumps({"type": "response_item", "payload": {
                        "type": "function_call" if opened else "function_call_output", "call_id": key, "output": text}})

                rows = [event("first", True), event("second", True), event("second", False, "x" * 300000)]
                project.write(name, "\n".join(rows))
                self.assertFalse(adapter.safe_point(inst, "sid"))
                rows.append(event("first", False))
                project.write(name, "\n".join(rows))
                self.assertTrue(adapter.safe_point(inst, "sid"))
                project.write(name, "\n".join(rows + ['{"type":']))
                self.assertFalse(adapter.safe_point(inst, "sid"))

    def test_absent_opencode_session_is_not_safe(self):
        project = self.project(units=["agents"])
        inst = {"home": str(project.root)}
        db = project.root / "opencode/opencode.db"
        db.parent.mkdir()
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE session_part(session_id, type, data)")
        conn.execute("INSERT INTO session_part VALUES('known', 'text', '{}')")
        conn.commit()
        self.assertFalse(adapters.opencode.safe_point(inst, "unknown"))
        self.assertTrue(adapters.opencode.safe_point(inst, "known"))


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
        patch = mock.patch.object(tools, "find_exe", side_effect=self.executables.__getitem__)
        patch.start()
        self.addCleanup(patch.stop)

    def answer(self, result):
        if not self.job["tools"]:
            return result["reply"]
        return adapters.BUILTINS[result["instance"]].reply({}, result["log"])

    def account(self, kind, target="native", max_parallel=1):
        self.job["tools"] = kind != "claude"
        inst = {"type": kind, "home": str(self.p.tmp / ("account-" + kind)), "max_parallel": max_parallel}
        model = {"tags": ["high"], "runs_on": {kind: {"model": target, "effort": "high"}}}
        config = {"agents": {"instances": {kind: inst}, "models": {"m": model}}}
        (self.p.home / "settings.json").write_text(json.dumps(config), encoding="utf-8")
        return self.p.api("agents")

    @contextmanager
    def during_start(self, api, kind, job):
        """Hold the first client just after admission while another checks the same machine."""
        entered, release = Event(), Event()
        adapter = adapters.BUILTINS[kind]
        start = adapter.start

        def pause(*args):
            if not entered.is_set():
                entered.set()
                if not release.wait(10):
                    raise TimeoutError("second client never finished")
            return start(*args)

        with mock.patch.object(adapter, "start", pause), ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(client.call, job, api=api)
            try:
                self.assertTrue(entered.wait(10))
                yield first
            finally:
                release.set()

    def test_orphan_results_cannot_complete_later_calls_and_reused_ids_get_new_pairs(self):
        def call(key):
            return history.tool(key, "Bash", "pwd")

        def output(key):
            return {"role": "tool_result", "id": key, "output": key}

        rows = [output("late"), call("late"), call("same"), output("same"), call("same"), output("same")]
        path = history.write(self.p.root / "ordered.jsonl", rows, 100)
        interrupted, first, one, second, two = history.native_rows(path)
        self.assertEqual(interrupted["role"], "assistant")
        self.assertIn("Interrupted tool call", interrupted["text"])
        self.assertEqual([first["id"], second["id"]], [one["id"], two["id"]])
        self.assertNotEqual(first["id"], second["id"])

    def test_claude_refuses_interleaved_results_before_publishing_a_native_session(self):
        rows = [{"role": "user", "text": "read three files"}]
        for op, key in [("call", "a"), ("call", "b"), ("result", "a"),
                        ("call", "c"), ("result", "b"), ("result", "c")]:
            if op == "call":
                rows.append({"role": "tool_call", "id": key, "tool": "Read", "input": "{}"})
            else:
                rows.append({"role": "tool_result", "id": key, "output": key})
        path = self.p.write("interleaved.jsonl", "".join(json.dumps(row) + "\n" for row in rows))
        stage = self.p.tmp / "stage"
        inst = {"home": str(self.p.root), "_call": {"cwd": str(self.p.root)}, "_stage_dir": str(stage)}
        with self.assertRaisesRegex(ValueError, "immediately follow"):
            adapters.claude.import_(inst, path)
        self.assertFalse((stage / "native.jsonl").exists())
        self.assertFalse((self.p.root / inst["_publication"]).exists())

    def test_parallel_native_tool_transcripts_keep_both_results_and_truncation(self):
        # Independent excerpts in CLI record layouts, including reversed completion order.
        claude = """{"type":"user","message":{"role":"user","content":"read two files"}}
{"type":"assistant","message":{"role":"assistant","content":[{"type":"tool_use","id":"a","name":"Read","input":{"file_path":"a"}},{"type":"tool_use","id":"b","name":"Read","input":{"file_path":"b"}}]}}
{broken
{"type":"user","message":{"role":"user","content":[{"type":"tool_result","tool_use_id":"b","content":"OUTPUT_B_more"},{"type":"tool_result","tool_use_id":"a","content":[{"type":"text","text":"OUTPUT_A_more"}]}]}}
"""
        codex = """{"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"read two files"}]}}
{"type":"response_item","payload":{"type":"function_call","name":"read_file","arguments":"{}","call_id":"a"}}
{"type":"response_item","payload":{"type":"function_call","name":"read_file","arguments":"{}","call_id":"b"}}
{broken
{"type":"response_item","payload":{"type":"function_call_output","call_id":"b","output":"OUTPUT_B_more"}}
{"type":"response_item","payload":{"type":"function_call_output","call_id":"a","output":"OUTPUT_A_more"}}
"""
        for source, target, name, data in [
            (adapters.claude, adapters.codex, "projects/test/sid.jsonl", claude),
            (adapters.codex, adapters.claude, "sessions/2026/12/14/rollout-test-sid.jsonl", codex),
        ]:
            with self.subTest(source=source.__name__):
                self.p.write(name, data)
                invalid = mock.Mock()
                inst = {"home": str(self.p.root), "_call": {"cwd": str(self.p.root)},
                        "_output_chars": 8, "_invalid": invalid}
                path = source.export(inst, "sid")
                invalid.assert_called_once_with()
                stage = self.p.tmp / source.__name__
                dest = dict(inst, _output_chars=100, _stage_dir=str(stage))
                native = target.import_(dest, path)
                expected = self.p.root / dest["_publication"]
                self.assertFalse(expected.exists())
                records = list(history.read(stage / "native.jsonl"))
                if target is adapters.claude:
                    self.assertEqual([r["type"] for r in records], ["user", "assistant", "user"])
                    self.assertEqual([len(r["message"]["content"]) for r in records], [1, 2, 2])
                    self.assertEqual([block["id"] for block in records[1]["message"]["content"]], ["a", "b"])
                    self.assertEqual([block["tool_use_id"] for block in records[2]["message"]["content"]], ["b", "a"])
                expected.parent.mkdir(parents=True, exist_ok=True)
                (stage / "native.jsonl").replace(expected)
                self.assertTrue(target.safe_point(dest, native))
                turns = list(history.read(target.export(dest, native)))
                self.assertEqual([r["id"] for r in turns[1:]], ["a", "b", "b", "a"])
                self.assertEqual([(r["output"], r["cut"]) for r in turns[-2:]],
                                 [("OUTPUT_B", True), ("OUTPUT_A", True)])

    def test_opencode_skips_one_corrupt_part_without_losing_the_next_message(self):
        db = self.p.root / "opencode/opencode.db"
        db.parent.mkdir()
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("CREATE TABLE session_message(session_id, id, type)")
        conn.execute("CREATE TABLE session_part(session_id, message_id, id, type, data, time_created)")
        conn.execute("INSERT INTO session_message VALUES('s', 'm', 'assistant')")
        conn.executemany("INSERT INTO session_part VALUES('s', 'm', ?, 'text', ?, 1000)",
                         enumerate(['{"text":"before"}', '{bad', '{"text":"after"}']))
        conn.commit()
        invalid = mock.Mock()
        path = adapters.opencode.export({"home": str(self.p.root), "_invalid": invalid}, "s")
        self.assertEqual([turn["text"] for turn in history.read(path)], ["before", "after"])
        invalid.assert_called_once_with()

    def test_native_history_round_trip_retains_visible_turns_only(self):
        for kind, other in [("claude", "codex"), ("codex", "claude")]:
            with self.subTest(kind=kind):
                source = adapters.BUILTINS[kind]
                target = adapters.BUILTINS[other]
                inst = {"home": str(self.p.tmp / kind), "_call": {"cwd": str(self.p.root)},
                        "_history_dir": self.p.tmp, "_output_chars": 4}
                rows = [{"role": "user", "text": "first"}, {"role": "assistant", "text": "second"},
                        {"role": "tool_call", "id": "c1", "kind": "shell", "tool": "Bash", "input": "pwd"},
                        {"role": "tool_result", "id": "c1", "output": "abcdef"}]
                path = self.p.write("history", "".join(json.dumps(row) + "\n" for row in rows))
                native = source.import_(inst, path)
                transcript = next(Path(inst["home"]).rglob(f"*{native}.jsonl"))
                with transcript.open("a") as out:
                    print(json.dumps({"type": "response_item", "payload": {"type": "reasoning", "text": "hidden"}}), file=out)
                    print(json.dumps({"type": "assistant", "message": {"content": [
                        {"type": "thinking", "thinking": "hidden"}]}}), file=out)
                    print("{truncated", file=out)
                exported = Path(source.export(inst, native))
                self.assertNotIn("hidden", exported.read_text())
                turns = [json.loads(line) for line in exported.read_text().splitlines()]
                self.assertEqual([r["role"] for r in turns], [r["role"] for r in rows])
                self.assertEqual(turns[-1], {"role": "tool_result", "id": "c1", "output": "abcd", "cut": True})
                dest = dict(inst, home=str(self.p.tmp / other))
                imported = target.import_(dest, exported)
                self.assertTrue(target.safe_point(dest, imported))
                self.assertIn("second", Path(target.export(dest, imported)).read_text())

    def test_claude_disallows_tools_that_defer_work(self):
        api = self.account("claude")
        for tools in (False, True):
            with self.subTest(tools=tools):
                (self.p.root / "claude.session").unlink(missing_ok=True)
                result = client.call(dict(self.job, tools=tools), api=api)
                self.assertEqual(result["outcome"], "done", result)
                self.assertEqual(result.get("reply"), "private prompt")

    def test_every_cli_is_stopped_after_its_answer_lingers(self):
        with mock.patch.object(supervision, "LINGER_SECONDS", .2):
            for kind in ("claude", "codex", "opencode"):
                with self.subTest(kind=kind):
                    api = self.account(kind)
                    pidfile = self.p.root / (kind + ".pid")
                    env = {"FAKE_CLI_LINGER": "30", "FAKE_CLI_PIDFILE": str(pidfile)}
                    started = time.monotonic()
                    result = client.call(dict(self.job, env=env), api=api)
                    self.assertLess(time.monotonic() - started, 8)
                    pid = int(pidfile.read_text())
                    while client.process.birth(pid) is not None and time.monotonic() - started < 8:
                        time.sleep(.025)
                    self.assertIsNone(client.process.birth(pid))
                    self.assertEqual((result["outcome"], result["code"]), ("done", 0), result)
                    self.assertEqual(self.answer(result), "private prompt")
                    events = client.Machine(api).journal(None, None, 1)
                    self.assertEqual([e["instance"] for e in events
                                      if e["event"] == "lingered_after_answer"], [kind])

    def test_cli_that_exits_after_its_final_event_is_not_stopped(self):
        with mock.patch.object(supervision, "LINGER_SECONDS", 2):
            for kind in ("claude", "codex", "opencode"):
                with self.subTest(kind=kind):
                    api = self.account(kind)
                    result = client.call(dict(self.job, env={"FAKE_CLI_LINGER": ".7"}), api=api)
                    self.assertEqual((result["outcome"], self.answer(result)), ("done", "private prompt"))
                    events = client.Machine(api).journal(None, None, 1)
                    self.assertNotIn("lingered_after_answer", [e["event"] for e in events])

    @__import__("unittest").skipUnless(os.name != "nt", "POSIX process groups")
    def test_exited_wrapper_lingering_child_is_stopped_after_grace(self):
        api = self.account("claude")
        pidfile = self.p.root / "orphan.pid"
        with mock.patch.object(supervision, "LINGER_SECONDS", .2):
            started = time.monotonic()
            result = client.call(dict(self.job, env={"FAKE_CLI_ORPHAN": str(pidfile)}), api=api)
            self.assertLess(time.monotonic() - started, 8)
        self.assertEqual((result["outcome"], result["code"], result["reply"]),
                         ("done", 0, "private prompt"), result)
        pid = int(pidfile.read_text())
        end = time.monotonic() + 3
        while client.process.birth(pid) is not None and time.monotonic() < end:
            time.sleep(.025)
        self.assertIsNone(client.process.birth(pid))
        events = client.Machine(api).journal(None, None, 1)
        self.assertIn("lingered_after_answer", [e["event"] for e in events])

    def test_final_error_event_that_lingers_still_classifies_as_failed(self):
        api = self.account("claude")
        event = json.dumps({"type": "result", "is_error": True, "result": "invalid argument"})
        plain = client.call(dict(self.job, env={"FAKE_CLI_EVENT": event}), api=api)
        with mock.patch.object(supervision, "LINGER_SECONDS", .2):
            lingering = client.call(dict(self.job, env={"FAKE_CLI_EVENT": event, "FAKE_CLI_LINGER": "30"}),
                                    api=api)
        self.assertEqual((lingering["outcome"], lingering["code"]), (plain["outcome"], plain["code"]))
        self.assertEqual((lingering["outcome"], lingering["code"]), ("failed", 1))
        events = client.Machine(api).journal(None, None, 1)
        self.assertIn("lingered_after_answer", [e["event"] for e in events])

    def test_claude_requires_explicit_login_but_email_is_optional(self):
        api = self.account("claude")
        for auth in ({}, {"loggedIn": False}, {"loggedIn": "true"}, {"loggedIn": True, "authMethod": "none"}):
            result = client.call(dict(self.job, env={"FAKE_AUTH": json.dumps(auth)}), api=api)
            self.assertEqual((result["outcome"], result["hops"]), ("no_candidate", []))
            events = client.Machine(api).journal(None, None, 1)
            row, = next(e["candidates"] for e in events if e["event"] == "selection")
            self.assertEqual(row["reasons"], ["health"])
            self.assertIn("login", row["detail"])
        job = dict(self.job, env={"FAKE_AUTH": json.dumps({"loggedIn": True})})
        self.assertEqual(client.call(job, api=api)["outcome"], "done")
        self.assertIsNone(client.Machine(api).read()["limits"]["claude"]["account"])

    def test_successful_low_window_without_reset_allows_one_trial_and_rearms(self):
        api = self.account("claude", max_parallel=2)
        low = {"type": "rate_limit_event", "rate_limit_info": {"status": "allowed", "utilization": .95}}
        event = json.dumps(low) + '\n{"type":"result","result":"ok"}'
        job = dict(self.job, env={"FAKE_CLI_EVENT": event})
        now = selection.now()
        interval = timedelta(seconds=900)
        with mock.patch.object(selection, "now", return_value=now):
            self.assertEqual(client.call(job, api=api)["outcome"], "done")
        with mock.patch.object(selection, "now", return_value=now + timedelta(minutes=6)):
            wait = client.call(job, api=api)
            self.assertEqual((wait["outcome"], wait["free_at"]), ("no_candidate", (now + interval).isoformat()))
        with mock.patch.object(selection, "now", return_value=now + interval):
            with self.during_start(api, "claude", job) as trial:
                self.assertEqual(client.call(job, api=api)["outcome"], "no_candidate")
            self.assertEqual(trial.result()["outcome"], "done")
            wait = client.call(job, api=api)
            self.assertEqual((wait["outcome"], wait["free_at"]), ("no_candidate", (now + 2 * interval).isoformat()))
        with mock.patch.object(selection, "now", return_value=now + 2 * interval):
            self.assertEqual(client.call(self.job, api=api)["outcome"], "done")

    def test_returning_to_a_blocked_account_keeps_its_reset_and_isolates_a_late_exit(self):
        connections = [{"id": "test", "connections": [{"id": "b"}]}]
        for kind, other in [("claude", {"FAKE_AUTH": json.dumps({"loggedIn": True, "email": "b@example.org"})}),
                            ("opencode", {"FAKE_CONNECTIONS": json.dumps(connections)})]:
            with self.subTest(kind=kind):
                api = self.account(kind, max_parallel=2)
                hit = self.failure(api, kind, "Usage limit reached, try again in 1 hour", "limit")
                job = dict(self.job, env={**other, "FAKE_CLI_ERROR": "Usage limit reached, try again in 2 hours"})
                with self.during_start(api, kind, job) as late:
                    wait = client.call(self.job, api=api)
                    self.assertEqual((wait["outcome"], wait["free_at"]), ("no_candidate", hit["free_at"]))
                second = late.result()
                self.assertEqual(second["outcome"], "limited_wait")
                self.assertGreater(selection.timestamp(second["free_at"]), selection.timestamp(hit["free_at"]))
                self.assertEqual(client.call(self.job, api=api)["free_at"], hit["free_at"])
                self.assertEqual(client.call(job, api=api)["free_at"], second["free_at"])

    def test_native_sessions_answers_and_limits(self):
        for kind, account, remaining in [("claude", "a@example.org", .6), ("codex", "b@example.org", .28),
                                         ("opencode", {"provider": "test", "id": "a"}, None)]:
            with self.subTest(kind=kind):
                api = self.account(kind)
                r = client.call(self.job, api=api)
                self.assertEqual(r["outcome"], "done", r)
                self.assertEqual(self.answer(r), "private prompt")
                self.assertTrue(r["session"])
                again = client.call({"model_tag": "high", "tools": self.job["tools"], "session": r["session"],
                                     "message": "continue"}, api=api)
                self.assertEqual((again["outcome"], again["instance"], again["session"]), ("done", kind, r["session"]))
                self.assertEqual(self.answer(again), "continue")
                status = self.p.run("agents", "status")
                self.assertEqual(status.returncode, 0, status.stderr)
                state = json.loads(status.stdout)[kind]
                snapshot = state["provider_limits"]["test"] if kind == "opencode" else state["limits"]
                self.assertEqual((snapshot["remaining"], snapshot["account"]), (remaining, account))
                self.assertIsNone(snapshot["resets_at"])

    def failure(self, api, kind, error, expected):
        result = client.call(dict(self.job, env={"FAKE_CLI_ERROR": error}), api=api)
        self.assertEqual((result["code"], result["instance"]), (1, kind))
        journal = self.p.run("agents", "journal", "--last", "1")
        self.assertEqual(journal.returncode, 0, journal.stderr)
        events = [json.loads(line) for line in journal.stdout.splitlines()]
        attempts = 1 + api.settings["network_retries"] if expected == "network" else 1
        self.assertEqual([e["kind"] for e in events if e["event"] == "classification"], [expected] * attempts)
        return result

    def test_auth_overrides_from_both_parent_and_call_are_removed(self):
        api = self.account("claude")
        env = {"CHECK_ACCOUNT": "1", "CLAUDE_CONFIG_DIR": "wrong", "CLAUDE_CODE_OAUTH_TOKEN": "from-call"}
        # Clearing and restoring os.environ loses empty Git config values on Windows.
        parent = {**api.env(), "ANTHROPIC_API_KEY": "from-parent", "CLAUDE_CONFIG_DIR": "wrong"}
        with mock.patch.object(api, "env", return_value=parent):
            result = client.call(dict(self.job, env=env), api=api)
        self.assertEqual(result["outcome"], "done")

    def test_opencode_checks_the_specific_provider_and_preserves_input(self):
        wrong = self.account("opencode", "missing/native")
        self.assertEqual(client.call(self.job, api=wrong)["outcome"], "no_candidate")
        api = self.account("opencode", "test/native")
        path = self.p.write("job.task.md", "original")
        log = self.p.root / "job.log"
        result = client.call(dict(self.job, prompt_file=str(path), log=str(log), message="extra"), api=api)
        self.assertEqual(result["outcome"], "done")
        self.assertIn("extra", self.answer(result))
        self.assertEqual(path.read_text(), "original")
        self.assertEqual(list(self.p.root.glob("echo-*.task.md")), [])
        journal = self.p.run("agents", "journal", "--last", "1")
        start = next(e for e in map(json.loads, journal.stdout.splitlines()) if e["event"] == "start")
        self.assertEqual(start["account"], {"provider": "test", "id": "a"})

    def test_terminal_errors_override_answer_and_tool_text(self):
        for kind in ("claude", "codex", "opencode"):
            api = self.account(kind)
            history = '{"type":"text","part":{"text":"check quota"}}\n{"type":"tool","text":"429"}'
            self.failure(api, kind, history + "\nconnection reset by peer", "network")
            failure = json.dumps({"type": "error", "message": "invalid argument"})
            result = client.call(dict(self.job, env={"FAKE_CLI_EVENT": failure}), api=api)
            self.assertEqual(result["outcome"], "failed")
            self.assertNotEqual(result["code"], 0)

    def test_claude_rejection_carries_its_own_reset_even_on_zero_exit(self):
        reset = int(time.time()) + 3600
        event = json.dumps({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": reset}})
        result = client.call(dict(self.job, env={"FAKE_CLI_EVENT": event}), api=self.account("claude"))
        expected = datetime.fromtimestamp(reset, timezone.utc).isoformat()
        self.assertEqual((result["outcome"], result["free_at"]), ("limited_wait", expected))
        classification = adapters.claude.classify({}, result["log"], 0)
        self.assertEqual(classification, {"kind": "limit", "resets_at": expected})

    def connect(self, mode, message=""):
        api = self.account("claude")
        result = client.call(dict(self.job, message=message, env={"FAKE_CONNECT": mode}), api=api)
        self.assertEqual((result["outcome"], result["reply"]), ("done", "completed"))
        return [json.loads(line) for line in (self.p.root / "attempts.jsonl").read_text().splitlines()]

    def test_network_before_acceptance_repeats_prompt_file_as_a_fresh_start(self):
        first, second = self.connect("before")
        self.assertEqual((first[0], second[0]), ("--session-id", "--session-id"))
        self.assertNotEqual(first[1], second[1])
        self.assertEqual(first[2].strip(), "private prompt")
        self.assertEqual(second[2], first[2])

    def test_network_after_acceptance_resumes_without_replaying_the_request(self):
        first, second = self.connect("after", "apply this edit once")
        self.assertIn("apply this edit once", first[2])
        self.assertEqual(second[:2], ["--resume", first[1]])
        self.assertIn("continue the accepted request", second[2])
        self.assertNotIn("apply this edit once", second[2])

    def test_rejected_network_continuation_recovers_the_original_input_and_diff(self):
        first, second, third = self.connect("refused", "initial request")
        self.assertEqual(second[:2], ["--resume", first[1]])
        self.assertEqual(third[0], "--session-id")
        self.assertNotEqual(third[1], first[1])
        for text in ("private prompt", "initial request", "git status", "interrupted"):
            self.assertIn(text, third[2])

    def test_network_and_other_errors_do_not_block_the_account(self):
        for kind in ("claude", "codex", "opencode"):
            api = self.account(kind)
            for expected, error in [("network", "connection reset by peer"), ("other", "invalid argument")]:
                with self.subTest(kind=kind, failure=expected):
                    result = self.failure(api, kind, error, expected)
                    if expected == "network":
                        self.assertEqual(result["outcome"], "limited_wait")
                        self.assertGreater(selection.timestamp(result["free_at"]), selection.now())
                    else:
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

    def test_codex_without_tools_runs_where_no_tool_can_act(self):
        # 2026-12-21: codex refused every call without tools; its model keeps a fixed tool set, so the call runs
        # read-only, without the user's config and with the code-running features off.
        api = self.account("codex")
        first = client.call(dict(self.job, tools=False), api=api)
        self.assertEqual(first["outcome"], "done")
        again = client.call(dict(self.job, tools=False, session=first["session"], message="follow up"), api=api)
        self.assertEqual(again["outcome"], "done")
        self.assertIn("follow up", again["reply"])
        fake = Path(self.executables["codex"])
        fake.with_name("codex.session").unlink()  # the fake takes a known session as a resume
        self.assertEqual(client.call(self.job, api=api)["outcome"], "done")
        self.assertEqual(fake.with_name("codex.modes").read_text().split(), ["read-only", "read-only", "tools"])

    def test_opencode_without_tools_runs_as_an_agent_with_every_permission_denied(self):
        # 2026-12-21: opencode refused every call without tools, so text tasks never reached a model it serves.
        api = self.account("opencode")
        first = client.call(dict(self.job, tools=False), api=api)
        self.assertEqual(first["outcome"], "done")
        again = client.call(dict(self.job, tools=False, session=first["session"], message="follow up"), api=api)
        self.assertEqual(again["outcome"], "done")
        self.assertIn("follow up", again["reply"])
        fake = Path(self.executables["opencode"])
        fake.with_name("opencode.session").unlink()  # the fake takes a known session as a resume
        self.assertEqual(client.call(self.job, api=api)["outcome"], "done")
        agents = fake.with_name("opencode.agents").read_text().split()
        self.assertEqual(agents, [adapters.opencode.NO_TOOLS_AGENT] * 2 + ["-"])

    def test_zero_exit_needs_complete_protocol_even_for_an_empty_answer(self):
        for kind, incomplete in [("claude", '{"type":"result"}'), ("codex", '{"type":"turn.completed"}'),
                                 ("opencode", '{"type":"step_finish","part":{"reason":"tool-calls"}}')]:
            api = self.account(kind)
            for log in [" ", '{"type":', incomplete]:
                with self.subTest(kind=kind, log=log):
                    result = client.call(dict(self.job, env={"FAKE_CLI_EVENT": log}), api=api)
                    self.assertEqual((result["outcome"], result["code"]), ("failed", 1))
            event = '{"type":"error","message":"Usage limit reached"}\nordinary warning'
            self.assertEqual(self.failure(api, kind, event, "limit")["outcome"], "limited_wait")

    def test_empty_claude_answer_is_a_result(self):
        api = self.account("claude")
        event = '{"type":"result","result":""}'
        result = client.call(dict(self.job, env={"FAKE_CLI_EVENT": event}), api=api)
        self.assertEqual((result["outcome"], result["reply"]), ("done", ""))

    def test_codex_cannot_reuse_or_forget_an_identity_on_failed_app_server_reads(self):
        api = self.account("codex")
        first = client.call(self.job, api=api)
        self.assertEqual(first["outcome"], "done")
        machine = client.Machine(api)
        follow = dict(self.job, session=first["session"])
        for mode in ("closed", "unsupported", "changed"):
            r = client.call(dict(follow, env={"FAKE_SERVER": mode}), api=api)
            self.assertEqual(r["outcome"], "no_candidate")
            events = machine.journal(None, None, 1)
            row, = next(e["candidates"] for e in events if e["event"] == "selection")
            self.assertEqual(row["reasons"], ["health"])
            self.assertTrue(row["detail"])
        self.failure(api, "codex", "Usage limit reached, try again in 1 hour", "limit")
        previous = machine.read()["limits"]["codex"]
        self.assertTrue(previous["exhausted"])
        with mock.patch.object(selection, "now", return_value=selection.now() + timedelta(minutes=10)):
            failed = client.call(dict(follow, env={"FAKE_SERVER": "closed"}), api=api)
        self.assertEqual(failed["outcome"], "no_candidate")
        self.assertEqual(machine.read()["limits"]["codex"], previous)
        self.assertEqual(client.call(follow, api=api)["free_at"], previous["resets_at"])

    def test_explicitly_unsupported_codex_identity_allows_an_unidentified_new_account(self):
        api = self.account("codex")
        result = client.call(dict(self.job, env={"FAKE_SERVER": "unsupported"}), api=api)
        self.assertEqual(result["outcome"], "done")
        self.assertIsNone(client.Machine(api).read()["limits"]["codex"]["account"])

    def test_another_provider_does_not_prove_a_login_change_on_the_session_provider(self):
        api = self.account("opencode", "test/native")
        first = client.call(self.job, api=api)
        self.assertEqual(first["outcome"], "done", first)
        settings = self.p.home / "settings.json"
        config = json.loads(settings.read_text(encoding="utf-8"))
        config["agents"]["models"]["other"] = {
            "tags": ["high"], "runs_on": {"opencode": {"model": "other/native", "effort": "high"}}}
        settings.write_text(json.dumps(config), encoding="utf-8")
        for connections, changed in (([], False), ([{"id": "replacement"}], True)):
            providers = [{"id": "test", "connections": connections}, {"id": "other", "connections": [{"id": "b"}]}]
            job = dict(self.job, session=first["session"], env={"FAKE_CONNECTIONS": json.dumps(providers)})
            result = client.call(job, api=api)
            self.assertEqual(result["outcome"], "no_candidate")
            self.assertEqual(result.get("reason") == "session_account_changed", changed)

    def test_opencode_session_and_limit_belong_only_to_the_model_connection(self):
        api = self.account("opencode", "test/native")
        first = client.call(self.job, api=api)
        self.assertEqual(first["outcome"], "done")

        def follow(connections):
            providers = [{"id": "test", "connections": connections}, {"id": "other", "connections": [{"id": "b"}]}]
            env = {"FAKE_CONNECTIONS": json.dumps(providers)}
            return client.call(dict(self.job, session=first["session"], env=env), api=api)

        self.assertEqual(follow([{"id": "a", "label": "renamed"}])["outcome"], "done")
        for connections in [[{"id": "new"}], [{"id": "a"}, {"id": "new"}], [{}]]:
            self.assertEqual(follow(connections)["outcome"], "no_candidate")
        hit = self.failure(api, "opencode", "Usage limit reached, try again in 1 hour", "limit")
        machine = client.Machine(api)
        previous = machine.read()["providers"]["opencode"]["test"]
        missing = json.dumps([{"id": "test", "connections": [{}]}])
        request = dict(self.job, env={"FAKE_CONNECTIONS": missing})
        self.assertEqual(client.call(request, api=api)["outcome"], "no_candidate")
        self.assertEqual(machine.read()["providers"]["opencode"]["test"], previous)
        wait = follow([{"id": "a"}])
        self.assertEqual((wait["outcome"], wait["free_at"]), ("no_candidate", hit["free_at"]))

    def test_opencode_model_of_another_provider_runs_on_the_one_connection_that_opencode_lists_it_for(self):
        api = self.account("opencode", "go/native")
        self.assertEqual(client.call(self.job, api=api)["outcome"], "no_candidate")
        listed = dict(self.job, env={"FAKE_MODELS": "test/other\ngo/native"})
        done = client.call(listed, api=api)
        self.assertEqual(done["outcome"], "done", done)
        two = json.dumps([{"id": "test", "connections": [{"id": "a"}]}, {"id": "other", "connections": [{"id": "b"}]}])
        both = dict(self.job, env={"FAKE_MODELS": "go/native", "FAKE_CONNECTIONS": two})
        self.assertEqual(client.call(both, api=api)["outcome"], "no_candidate")

    def test_opencode_go_runs_on_the_opencode_connection_beside_another_provider(self):
        # 2026-12-24: OpenRouter added next to the OpenCode account made every opencode-go call ambiguous.
        api = self.account("opencode", "opencode-go/native")
        both = json.dumps([{"id": "opencode", "connections": [{"id": "a"}]},
                           {"id": "openrouter", "connections": [{"id": "b"}]}])
        done = client.call(dict(self.job, env={"FAKE_CONNECTIONS": both}), api=api)
        self.assertEqual(done["outcome"], "done", done)
        self.assertEqual(list(client.Machine(api).read()["providers"]["opencode"]), ["opencode"])
        other = json.dumps([{"id": "openrouter", "connections": [{"id": "b"}]}])
        lone = client.call(dict(self.job, env={"FAKE_CONNECTIONS": other}), api=api)
        self.assertEqual(lone["outcome"], "no_candidate")

    def test_reactive_accounts_retry_once_after_each_refusal_then_recover(self):
        for kind in ("claude", "opencode"):
            api = self.account(kind)
            first = self.failure(api, kind, "Usage limit reached", "limit")
            wait = client.call(self.job, api=api)
            self.assertEqual((wait["outcome"], wait["free_at"]), ("no_candidate", first["free_at"]))
            retry = selection.timestamp(first["free_at"])
            with mock.patch.object(selection, "now", return_value=retry):
                second = self.failure(api, kind, "Usage limit reached", "limit")
                self.assertEqual(selection.timestamp(second["free_at"]), retry + timedelta(seconds=900))
                self.assertEqual(client.call(self.job, api=api)["outcome"], "no_candidate")
            with mock.patch.object(selection, "now", return_value=selection.timestamp(second["free_at"])):
                self.assertEqual(client.call(self.job, api=api)["outcome"], "done")
                state = client.Machine(api).read()
                record = state["limits"][kind] if kind == "claude" else state["providers"][kind]["test"]
                self.assertFalse(record.get("exhausted"))
                self.assertNotIn("retry_at", record)


class SlowCLI(TestCase):
    """2026-12-24: `opencode auth list` took 11.5 s on Windows, so every OpenCode instance was refused."""
    tags = ("cpu-low", "disk-low")
    setUp = FakeCLI.setUp
    account = FakeCLI.account

    def both(self):
        """An OpenCode instance preferred over a Claude one."""
        self.job["tools"] = True
        instances = {kind: {"type": kind, "home": str(self.p.tmp / ("account-" + kind)), "priority": rank,
                            "tags": [kind]}
                     for rank, kind in enumerate(("opencode", "claude"))}
        model = {"tags": ["high"], "runs_on": {kind: {"model": "native", "effort": "high"} for kind in instances}}
        config = {"agents": {"instances": instances, "models": {"m": model}}}
        (self.p.home / "settings.json").write_text(json.dumps(config), encoding="utf-8")
        return self.p.api("agents")

    def assert_hung_cli_stopped(self):
        pid = int(Path(self.executables["opencode"]).with_name("hung.pid").read_text())
        end = time.monotonic() + 5
        while client.process.birth(pid) and time.monotonic() < end:
            time.sleep(.05)
        self.assertFalse(client.process.birth(pid))

    def timed(self, job, api):
        began = time.monotonic()
        result = client.call(job, api=api)
        return result, time.monotonic() - began

    def test_a_check_which_answers_after_more_than_the_old_ten_seconds_is_healthy(self):
        api = self.account("opencode")
        budget = adapters.common.budget
        # Every time limit of a check at a tenth: the old 10 s is 1 s here, and this CLI takes 1.5 s.
        with mock.patch.object(adapters.common, "budget", lambda inst, limit: budget(inst, limit / 10)):
            result = client.call(dict(self.job, env={"FAKE_SLOW_OPENCODE": "1.5"}), api=api)
        self.assertEqual((result["outcome"], result["instance"]), ("done", "opencode"), result)

    def test_a_hung_cli_is_refused_and_its_whole_tree_stopped(self):
        api = self.account("opencode")
        with mock.patch.object(adapters.common, "CLI_SECONDS", 2):
            result, took = self.timed(dict(self.job, env={"FAKE_HANG": "opencode"}), api)
        self.assertEqual(result["outcome"], "no_candidate", result)
        self.assertIn("health: opencode", result["why"])
        self.assertLess(took, 8)
        self.assert_hung_cli_stopped()

    def test_a_hung_model_list_refuses_the_instance_and_does_not_fail_the_call(self):
        api = self.account("opencode", "go/native")
        with mock.patch.object(adapters.common, "CLI_SECONDS", 2):
            result = client.call(dict(self.job, env={"FAKE_HANG": "models"}), api=api)
        self.assertEqual(result["outcome"], "no_candidate", result)
        self.assertIn("health: opencode", result["why"])

    def test_a_hung_instance_does_not_delay_a_ready_one(self):
        api = self.both()
        with mock.patch.object(client.polling, "PATIENCE_SECONDS", 1.5):
            result, took = self.timed(dict(self.job, env={"FAKE_HANG": "opencode"}), api)
        self.assertEqual((result["outcome"], result["instance"]), ("done", "claude"), result)
        self.assertLess(took, 12)
        self.assert_hung_cli_stopped()

    def test_a_short_caller_deadline_ends_the_check_of_a_hung_cli(self):
        api = self.account("opencode")
        began = time.monotonic()
        result = client.call(dict(self.job, timeout=2, env={"FAKE_HANG": "opencode"}), api=api)
        self.assertEqual((result["outcome"], result["reason"]), ("failed", "call deadline exceeded"), result)
        self.assertLess(time.monotonic() - began, 8)
        self.assert_hung_cli_stopped()

    def test_a_hung_instance_leaves_a_short_deadline_to_the_ready_one(self):
        api = self.both()
        with mock.patch.object(client.polling, "PATIENCE_SECONDS", 60):
            result = client.call(dict(self.job, timeout=6, env={"FAKE_HANG": "opencode"}), api=api)
        self.assertEqual((result["outcome"], result["instance"]), ("done", "claude"), result)
        self.assert_hung_cli_stopped()

    def test_a_slow_instance_is_awaited_when_the_ready_one_is_limited(self):
        api = self.both()
        hit = client.call(dict(self.job, agent_tags=["claude"], env={"FAKE_CLI_ERROR": "Usage limit reached"}),
                          api=api)
        self.assertEqual(hit["instance"], "claude", hit)
        with mock.patch.object(client.polling, "PATIENCE_SECONDS", .5):
            result = client.call(dict(self.job, env={"FAKE_SLOW_OPENCODE": "1.5"}), api=api)
        self.assertEqual((result["outcome"], result["instance"]), ("done", "opencode"), result)
