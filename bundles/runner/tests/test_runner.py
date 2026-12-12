"""runner: the loop through its commands, with a stand-in agent and the project's own task types; the parts of the
loop called in this process (the agent chain, the pick, the TTL check, a survivor's kill)."""
import io
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

from echo.testkit import TestCase, module
from fixture import (BAD_TYPE, CHECK_TYPE, FAILING_TYPE, FULL_TYPE, GATED_TYPE, PLAIN_TYPE, RUN_SECONDS,
                     WISHES_TYPE, RunnerProject, unit_dir)

loop = module("runner.loop")
procs = module("runner.procs")
store_ = module("tasks.store")


class RunnerTests(RunnerProject, TestCase):
    def runner(self, **cfg):
        """The runner's loop in this process, on the project's store."""
        api = self.p.api("runner")
        store = store_.Store(api, scoped=False)
        self.addCleanup(store.close)
        return loop.Runner(api, store, {**api.settings, **cfg}, out=io.StringIO())

    def test_spend_per_run_round_task_model_and_chain(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.add("C")
        self.tasks("release", "2")
        self.tasks("release", "3")
        self.run_once()
        self.assertIn("no spend recorded", self.echo("runner", "spend").stdout)  # the script backend tells none
        spent = lambda n, cost=None: json.dumps({"input": n, "output": 1, "reasoning": 0, "cache_read": 2,  # noqa: E731
                                                 "cache_write": 0, "messages": 1, "cost": cost})
        self.sql("UPDATE runs SET backend='claude', model='opus', spend=? WHERE task=1", (spent(10),))
        self.sql("UPDATE runs SET backend='opencode', model='flash', spend=? WHERE task=2", (spent(5, 0.5),))
        self.sql("UPDATE runs SET spend=? WHERE task=3", (json.dumps({"error": "boom"}),))
        self.sql("INSERT INTO runs (task, backend, model, started, state, spend) VALUES (1, 'claude', 'opus', "
                 "'2026-12-11T09:00:00+00:00', 'ended', ?)", (spent(20),))
        got = json.loads(self.echo("runner", "spend", "2", "--json").stdout)  # chain 2: tasks 1 and 2
        self.assertEqual([(r["task"], r["round"]) for r in got["runs"]], [(1, 1), (2, 1), (1, 2)])
        self.assertEqual((got["tasks"]["1"]["input"], got["tasks"]["1"]["runs"], got["tasks"]["1"]["cost"]),
                         (30, 2, None))
        self.assertEqual((got["models"]["flash"]["cost"], got["total"]["input"], got["total"]["cache_read"]),
                         (0.5, 35, 6))
        self.assertEqual([r["task"] for r in json.loads(self.echo("runner", "spend", "1", "--json").stdout)["runs"]],
                         [1, 1])  # not a chain's root: the task alone
        text = self.echo("runner", "spend").stdout
        self.assertIn("#3 round 1 run", text)
        self.assertIn("boom", text)
        self.assertIn("all: in 35 out 3 reasoning 0 cache read 6 write 0 $0.5000 (3 runs)", text)

    def test_runs_the_graph_in_order_on_the_chains_set(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.add("C")
        self.run_once()
        self.assertEqual(self.calls(), [])  # drafts are not in the pool
        self.assertIn("#1 #2", self.tasks("release", "2"))
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [1, 2])
        listed = json.loads(self.tasks("list", "--json"))
        self.assertEqual([t["status"] for t in listed], ["done", "done", "draft"])
        self.assertIn("You work on task #1", self.calls()[0]["prompt"])
        self.assertEqual(self.calls()[0]["job"], "task")  # the agent's hooks give a task session echo's index
        t = listed[0]
        self.assertEqual(t["fields"]["session"], self.calls()[0]["session"])
        self.assertEqual(t["sections"][0]["text"], "done by the fake agent")
        self.assertEqual(self.events(1), ["took", "started", "ended"])
        self.assertFalse(self.status()["alive"])
        builds = {r[0] for r in self.sql("SELECT build FROM runs")}
        self.assertEqual(len(builds), 1)  # the chain's set: the run, its agent and every child on it
        self.assertEqual({c["build"] for c in self.calls()}, builds)

    def test_a_tier_gives_the_agent_and_model(self):
        self.configure(tiers={"junior": {"agent": "script", "model": str(self.agent)},
                              "middle": {"agent": "script", "model": str(self.tmp / "fail.py")},
                              "senior": {"agent": "script", "model": str(self.agent)}})
        self.add("Easy", "--tier", "junior")
        self.add("Medium", "--tier", "middle", "--field", f'fallback=["script:{self.agent.as_posix()}"]')
        self.tasks("release", "2")
        self.tasks("release", "1")
        log = self.run_once()
        self.assertEqual({c["task"]: c["mode"] for c in self.calls()}, {1: "ok", 2: "ok"})  # 2 failed, then fell back
        self.assertIn("fail.py", log.split("#2", 1)[1])  # the middle tier's model started task 2
        self.assertEqual([self.task(t)["status"] for t in (1, 2)], ["done", "done"])

    def test_a_task_s_own_pair_is_used_not_the_tier(self):
        self.configure(tiers={t: {"agent": "script", "model": str(self.tmp / "fail.py")}
                              for t in ("junior", "middle", "senior")})
        self.add("A", "--field", "agent=script", "--field", f"model={self.agent}")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual([c["mode"] for c in self.calls()], ["ok"])

    def test_a_type_s_agent_beats_the_tier_and_a_tier_gives_its_effort(self):
        self.configure(tiers={t: {"agent": "script", "model": str(self.agent)} | ({"effort": "low"} if t == "middle"
                                                                                  else {})
                              for t in ("junior", "middle", "senior")},
                       type_agents={"owner-check": {"agent": "codex", "model": "gpt-6.2-astra", "effort": "medium"},
                                    "tests": "senior"})
        api = self.p.api("runner")
        chain = lambda ttype, chosen=None, **f: loop.agent_chain(api, {"id": 1, "type": ttype, "fields": f},  # noqa
                                                                 chosen or {})[0]
        astra = {"backend": "codex", "model": "gpt-6.2-astra", "effort": "medium"}
        self.assertEqual(chain("owner-check", tier="middle"), astra)  # the type's agent, over the task's tier
        self.assertEqual(chain("owner-check", tier="middle", effort="high")["effort"], "high")  # the task's effort first
        self.assertEqual(chain("tests", tier="junior"), {"backend": "script", "model": str(self.agent), "effort": None})
        self.assertEqual(chain("work", tier="middle")["effort"], "low")  # the tier's effort
        self.assertEqual(chain("owner-check", agent="claude", model="opus")["backend"], "claude")  # the task's own pair
        self.assertEqual(chain("owner-check", {"agent": "script", "model": "m"})["model"], "m")  # prepare's
        self.assertEqual(chain("owner-check"), astra)  # no tier needed: the type gives the agent
        with self.assertRaisesRegex(store_.TaskError, "it has no tier and no agent and model"):
            chain("work")
        self.configure(type_agents={"owner-check": "chief"})  # neither a tier nor an agent: the settings refuse it
        with self.assertRaisesRegex(api.EchoError, "type_agents"):
            loop.agent_chain(self.p.api("runner"), {"id": 1, "type": "owner-check", "fields": {"tier": "middle"}}, {})

    def test_tiers_the_settings_refuse_start_nothing_until_fixed(self):
        self.add("A")
        self.tasks("release", "1")
        self.configure(tiers={"junior": {"agent": "script", "model": str(self.agent)},
                              "middle": {"agent": "script", "model": str(self.agent)}, "senior": {}})
        r = self.echo("runner", "start", "--once", check=False)  # the senior tier lost its pair: no start
        self.assertEqual((r.returncode, self.task(1)["status"]), (1, "open"))
        self.assertIn("senior", r.stderr)
        self.configure(tiers={"junior": {"agent": "script", "model": str(self.agent)}})
        r = self.echo("runner", "start", "--once", check=False)
        self.assertEqual(r.returncode, 1)
        self.assertIn("middle", r.stderr)
        self.configure()  # fixed: the same task runs, nobody had to move it back
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")

    def test_a_task_without_a_model_waits_open_with_a_problem_until_it_has_one(self):
        self.add("A")
        self.tasks("release", "1")
        self.tasks("field", "1", "tier", "--remove")  # the tier taken away after the release
        log = self.run_once()
        self.assertEqual((self.calls(), self.task(1)["status"]), ([], "open"))  # waiting, not blocked
        self.assertIn("waiting #1", log)
        texts = [x["text"] for x in self.problems()]
        self.assertEqual(len(texts), 1)
        self.assertIn("task #1: it has no tier and no agent and model", texts[0])
        self.run_once()  # a restart: the same problem is not added again
        self.assertEqual(len(self.problems()), 1)
        self.tasks("field", "1", "tier", "junior")
        self.run_once()
        self.assertEqual((len(self.calls()), self.task(1)["status"]), (1, "done"))
        self.assertEqual(self.problems(), [])  # closed with the fix

    def test_an_agent_alone_is_no_model(self):
        self.add("A")
        self.tasks("release", "1")
        self.tasks("field", "1", "tier", "--remove")
        self.tasks("field", "1", "agent", "script")
        self.run_once()
        self.assertEqual((self.calls(), self.task(1)["status"]), ([], "open"))
        self.assertIn("names only an agent", self.problems()[0]["text"])

    def test_the_runner_leaves_a_backlog_item_alone(self):
        self.add("Old backlog item", "--label", "backlog")
        self.add("Real")
        self.sql("UPDATE tasks SET status='open' WHERE id=1")  # made open before the backlog existed
        self.tasks("release", "2")
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [2])
        self.assertEqual(self.task(1)["status"], "open")

    def test_fallback_agent(self):
        self.add("A", "--field", f"model={self.tmp / 'fail.py'}",
                 "--field", f'fallback=["script:{self.agent.as_posix()}"]')
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual([c["mode"] for c in self.calls()], ["fail", "ok"])
        self.assertEqual(self.task(1)["status"], "done")
        self.assertIn("fallback", self.events(1))

    def test_no_agent_left_blocks(self):
        self.add("A", "--field", f"model={self.tmp / 'fail.py'}")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_usage_limit_waits_for_the_reset(self):
        self.add("A", "--field", "mode=limit")
        self.tasks("release", "1")
        began = time.time()
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")
        self.assertGreaterEqual(time.time() - began, 2)  # nothing started on the backend before its reset
        self.assertEqual(len(self.calls()), 2)
        self.assertIn("limited", self.events(1))
        self.assertNotIn("blocked", self.events(1))
        first, second = self.calls()
        self.assertEqual(first["session"], second["resume"])
        self.assertIn("usage limit, which has reset now", second["prompt"])
        self.assertEqual([r[0] for r in self.sql("SELECT state FROM runs ORDER BY id")], ["limited", "ended"])

    def test_network_error_retries_the_same_agent(self):
        self.add("A", "--field", "mode=net", "--field", f'fallback=["script:{(self.tmp / "fail.py").as_posix()}"]')
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual([c["mode"] for c in self.calls()], ["net", "net"])
        self.assertIn("retry", self.events(1))
        self.assertNotIn("fallback", self.events(1))

    def test_network_error_retries_then_falls_back(self):
        self.add("A", "--field", "mode=net-always", "--field", f"fallback=[\"script:{self.agent.as_posix()}\"]")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(len(self.calls()), 5)  # the first run, 3 retries, then the fallback (also net-always)
        self.assertEqual(self.task(1)["status"], "blocked")
        self.assertIn("fallback", self.events(1))

    def test_usage_limit_shows_in_status(self):
        self.configure(limit_minutes=1)
        (self.tmp / "limit.py").write_text("print(\"You've hit your session limit\")\nraise SystemExit(1)\n",
                                           encoding="utf-8")
        self.add("A", "--field", f"model={self.tmp / 'limit.py'}")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: "limited" in self.events_now(1), "the limit")
        self.assertEqual(list(self.status()["limits"]), ["script"])
        self.assertIn("script: usage limit until", self.echo("runner", "status").stdout)
        self.assertEqual(self.task(1)["status"], "work")
        self.stop(p)

    def test_unfinished_three_times_blocks(self):
        self.add("A", "--field", "mode=lazy")
        self.tasks("release", "1")
        self.run_once()
        calls = self.calls()
        self.assertEqual(len(calls), 3)
        self.assertEqual({c["resume"] for c in calls[1:]}, {calls[0]["session"]})
        self.assertIn("still in work", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_stuck_continues_then_blocks(self):
        self.configure(stuck_minutes=0.03)
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        self.run_once()
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["resume"], calls[0]["session"])
        self.assertIn("Nothing happened in your session", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "blocked")
        self.assertEqual(self.events(1).count("stuck"), 2)

    def test_cancel_stops_the_agent(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        st = self.status()
        self.assertTrue(st["alive"])
        self.assertEqual([(r["task"], r["backend"]) for r in st["runs"]], [(1, "script")])
        self.assertIn("already running", self.echo("runner", "start", check=False).stderr)
        self.tasks("move", "1", "dropped")
        self.wait(lambda: "cancelled" in self.events_now(1), "the cancel")
        self.stop(p)
        self.assertEqual(self.task(1)["status"], "dropped")

    def test_restart_continues_the_session(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        self.stop(p)
        self.tasks("field", "1", "mode", "ok")
        self.run_once()
        calls = self.calls()
        self.assertEqual(calls[1]["resume"], calls[0]["session"])
        self.assertIn("previous run stopped unfinished", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "done")

    def test_a_queued_session_gets_the_notes_set_after_its_run(self):
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        self.stop(p)
        self.tasks("field", "1", "mode", "ok")
        self.tasks("section", "1", "dev merged", "Sync #9 merged dev into your branch.")  # its message predates it
        self.run_once()
        prompt = self.calls()[1]["prompt"]
        self.assertIn("previous run stopped unfinished", prompt)
        self.assertIn("## dev merged\nSync #9 merged dev into your branch.", prompt)

    def test_type_step_repeats_the_task_it_checks(self):
        self.type_script("check", CHECK_TYPE)
        self.add("Work")
        self.add("Check", "--type", "check", "--dep", "1")
        self.tasks("release", "2")
        self.run_once()
        calls = self.calls()
        self.assertEqual([c["task"] for c in calls], [1, 2, 1, 2])
        self.assertEqual(calls[1]["prompt"].strip(), "Look at task 1.")
        self.assertEqual(calls[2]["resume"], calls[0]["session"])
        self.assertIn("Rename the handler.", calls[2]["prompt"])
        self.assertEqual([self.task(t)["status"] for t in (1, 2)], ["done", "done"])
        self.assertEqual(self.task(2)["fields"]["rounds"], 2)

    def test_finish_runs_in_the_background(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.add("B", "--type", "slow")
        self.add("After A", "--dep", "1")
        self.tasks("release", "3")
        self.tasks("release", "2")
        p = self.bg("--once")
        self.wait(lambda: len(self.holding()) == 2, "two finishes running at once")
        self.assertEqual({h["task"] for h in self.holding()}, {1, 2})
        self.assert_beats()
        self.assertEqual(sorted(f["task"] for f in self.status()["finishing"]), [1, 2])
        self.add("Meanwhile")
        self.tasks("release", "4")
        self.wait(lambda: self.task(4)["status"] == "done", "a task to run while the finishes wait")
        self.assertNotIn(3, [c["task"] for c in self.calls()])  # its dependency's finish still runs
        self.assertIsNone(p.poll())  # --once waits for the finishes
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3, 4)], ["done"] * 4)
        self.assertEqual([self.task(t)["fields"]["finished"] for t in (1, 2)], [1, 1])
        self.assertEqual(self.status()["finishing"], [])
        calls = [c["task"] for c in self.calls()]
        self.assertGreater(calls.index(3), calls.index(4))

    def pick_counts(self, ready: list[dict], draws: int) -> dict:
        """`pick_ready` called `draws` times on `ready` with a seeded generator: {id: how often it was picked}."""
        rng, count = random.Random(7), {}
        for _ in range(draws):
            t = loop.pick_ready(ready, rng)["id"]
            count[t] = count.get(t, 0) + 1
        return count

    def test_a_higher_priority_is_picked_more_often_and_none_is_left_out(self):
        count = self.pick_counts([{"id": i, "fields": {"priority": p}} for i, p in enumerate((0, 4, -4, 10))], 20000)
        self.assertTrue(all(count.get(i, 0) > 0 for i in range(4)), count)  # nothing starves, -4 included
        self.assertGreater(count[1], 3 * count[0])  # 1.5 ** 4 = 5 times the default's weight
        self.assertGreater(count[0], 3 * count[2])  # and the default 5 times a -4
        self.assertAlmostEqual(count[3] / count[1], 1.5 ** 6, delta=1.5 ** 6 / 4)
        self.assertGreater(count[3], count[0] + count[1] + count[2])  # the highest is taken first in most picks

    def test_a_priority_does_not_fade_in_a_long_queue(self):
        # one p3 task among 30 p0 tasks: the level weighs 1.5 ** 3 against 1, whatever the number of tasks in it
        count = self.pick_counts([{"id": i, "fields": {"priority": 3 if i == 0 else 0}} for i in range(31)], 4000)
        self.assertAlmostEqual(count[0] / 4000, 3.375 / 4.375, delta=0.04)  # 77%, not 3.375 / 33.375 = 10%
        self.assertEqual(max(i for i in count), 1)  # of the p0 level the lowest id goes: 1; no other

    def test_equal_priorities_go_lowest_id_first(self):
        for fields in ({}, {"priority": 3}, {"priority": "high"}, {"priority": 11}):  # all equal to each other
            count = self.pick_counts([{"id": i, "fields": fields} for i in (4, 7, 9)], 200)
            self.assertEqual(count, {4: 200}, fields)

    def test_the_runner_takes_its_places_by_the_pick(self):
        # one place, two ready tasks (p0, p5), a held p10 task and a p10 task whose dependency is not done
        self.add("Plain")
        self.add("High", "--field", "priority=5")
        self.add("Held", "--field", "priority=10")
        self.add("Dep")
        self.add("Waits", "--field", "priority=10", "--dep", "4")
        for tid in "1235":
            self.tasks("release", tid)
        self.tasks("move", "4", "work")  # taken by someone: Waits has to wait for it
        self.tasks("chain", "3", "suspend")
        taken = []

        class Probe(loop.Runner):
            def launch(self, tid, message="", resume=False):
                taken.append(tid)
                return True

        api = self.p.api("runner")
        store = store_.Store(api, scoped=False)
        self.addCleanup(store.close)
        store.claim = lambda tid: True  # nothing changes: the same tasks are ready at every call
        r = Probe(api, store, {**api.settings, "threads": 1}, out=io.StringIO(), rng=random.Random(11))
        for _ in range(600):
            r.take()
        self.assertEqual(len(taken), 600)  # one place, one launch per call
        self.assertEqual(set(taken), {1, 2})  # not the held task, not the one waiting for its dependency
        self.assertGreater(taken.count(2), 3 * taken.count(1))  # 1.5 ** 5 = 7.6 times the weight; and 1 is still taken
        self.assertGreater(taken.count(1), 0)

    def test_suspended_chain_starts_nothing(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.add("C")
        self.tasks("release", "2")
        self.tasks("release", "3")
        self.tasks("chain", "1", "suspend")
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [3])
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3)], ["open", "open", "done"])
        self.assertEqual(self.status()["suspended"], {"2": [1, 2]})
        self.assertIn("chain #2 suspended", self.echo("runner", "status").stdout)
        self.tasks("chain", "2", "resume")
        self.run_once()
        self.assertEqual([c["task"] for c in self.calls()], [3, 1, 2])
        self.assertEqual([self.task(t)["status"] for t in (1, 2, 3)], ["done"] * 3)

    def test_running_task_finishes_its_step_then_the_chain_waits(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.add("B", "--dep", "1")
        self.tasks("release", "2")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish of A to start")
        self.tasks("chain", "2", "suspend")
        self.gate.touch()
        self.wait(lambda: self.task(1)["fields"].get("finished") == 1 and not self.status()["finishing"],
                  "A's finish to end")
        time.sleep(1)  # five polls: B would be taken within one
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.assertEqual(self.task(2)["status"], "open")
        self.tasks("chain", "2", "resume")
        self.wait(lambda: self.task(2)["status"] == "done", "B to run after the resume")
        self.stop(p)

    def test_reminder_of_a_suspended_chain_waits_for_the_resume_even_after_a_restart(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "mode=lazy")  # its agent ends without moving the task
        self.tasks("release", "1")
        p = self.bg("--once")
        self.wait(lambda: self.holding(), "the finish to start")
        self.tasks("chain", "1", "suspend")
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)  # --once does not wait for a session that waits for the resume
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.task(1)["status"], "work")
        self.bg("--once").wait(timeout=RUN_SECONDS)  # a new runner: still suspended, nothing starts
        self.assertEqual(len(self.calls()), 1)
        self.tasks("chain", "1", "resume")
        self.bg("--once").wait(timeout=RUN_SECONDS)
        self.assertEqual(len(self.calls()), 3)  # reminded twice more, then three in a row
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_restart_reminds_a_task_whose_session_ended_unfinished(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "mode=lazy")  # its agent ends without moving the task
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        self.echo("runner", "stop")  # the reminder would be made after the loop ended: it is lost with the runner
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.task(1)["status"], "work")
        self.bg("--once").wait(timeout=RUN_SECONDS)  # the new runner reminds it, as it would without the restart
        self.assertEqual(len(self.calls()), 3)  # the three unfinished sessions in a row are counted across it
        self.assertEqual(self.task(1)["status"], "blocked")

    def test_long_prepare_keeps_the_heartbeat(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "hold=prepare")
        self.tasks("release", "1")
        p = self.bg("--once")
        self.wait(lambda: self.holding(), "the prepare to hold")
        self.assert_beats()
        self.assertIn("already running", self.echo("runner", "start", check=False).stderr)
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual(self.task(1)["status"], "done")

    def test_stop_waits_for_the_finish(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        self.echo("runner", "stop")
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(self.status()["finishing"], [])
        self.assertIn("ended", self.events(1))

    def test_finish_cut_by_a_dead_runner_runs_again(self):
        self.slow_type()
        self.add("A", "--type", "slow")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish to start")
        for pid in (self.status()["pid"], self.holding()[0]["pid"]):  # the runner and its finish
            subprocess.run(["taskkill", "/F", "/PID", str(pid)] if os.name == "nt" else ["kill", "-9", str(pid)],
                           capture_output=True)
        p.wait(timeout=RUN_SECONDS)
        self.sql("UPDATE runner SET heartbeat='2000-01-01T00:00:00+00:00'")  # a minute has passed: its place is free
        self.gate.touch()
        r = self.echo("runner", "start", "--once", timeout=RUN_SECONDS)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("recover-finish", self.events(1))
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(len(self.calls()), 1)  # the session is not run again
        self.assertEqual(self.status()["finishing"], [])

    def test_prepare_failure_of_the_project_s_own_type_blocks_with_no_echo_problem(self):
        self.type_script("bad", BAD_TYPE)
        self.add("A", "--type", "bad")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.task(1)["status"], "blocked")
        self.assertEqual(self.problems(), [])  # the project's own type

    def test_a_failed_step_of_a_unit_s_task_type_is_echos_problem(self):
        fake = unit_dir(self.tmp / "units", {
            "name": "fake", "description": "a unit with a task type.", "api": 1, "requires": {"tasks": ">=1"},
            "commands": {"step": "bad:step"},
            "contrib": {"tasks:types": [{"id": "bad", "value": {"type": "bad", "command": "step"}}]}},
            {"src/bad.py": "import sys\n\n\ndef step(api, argv):\n    sys.stdin.read()\n    print('boom')\n"
                           "    return 1\n"})
        self.make(extra=[fake])
        self.add("A", "--type", "bad")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")
        got = self.problems("--echo")
        self.assertEqual([(x["source"], x["task"]) for x in got], [("runner", 1)])
        self.assertIn("prepare step fake:step failed (boom): boom", got[0]["text"])  # the first line shows
        self.assertEqual(got[0]["kind"], "step-failed:prepare:fake:step")

    def test_a_prepare_that_answers_block_blocks_the_task_with_no_echo_problem(self):
        fake = unit_dir(self.tmp / "units", {
            "name": "fake", "description": "a unit with a task type.", "api": 1, "requires": {"tasks": ">=1"},
            "commands": {"step": "gone:step"},
            "contrib": {"tasks:types": [{"id": "gone", "value": {"type": "gone", "command": "step"}}]}},
            {"src/gone.py": "import json, sys\n\n\ndef step(api, argv):\n    sys.stdin.read()\n"
                            "    print(json.dumps({'block': 'its checkout is gone: requeue it'}))\n    return 0\n"})
        self.make(extra=[fake])
        self.add("A", "--type", "gone")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.task(1)["status"], "blocked")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertEqual(next(e["reason"] for e in log if e["event"] == "blocked"), "its checkout is gone: requeue it")
        self.assertEqual(self.problems("--echo"), [])  # the task's matter, not echo's failure

    def test_resume_past_the_cache_ttl_is_a_problem(self):
        self.add("A", "--field", "ttl=1m")
        chat = self.tmp / "chat.jsonl"
        chat.write_text("{}\n", encoding="utf-8")
        os.utime(chat, (time.time() - 120, time.time() - 120))
        r = self.runner()
        t = r.store.get(1)
        self.assertEqual((loop.ttl_of(t, {}, r.cfg), loop.ttl_of(t, {"ttl": "5m"}, r.cfg), loop.seconds("1h"),
                          loop.seconds("90s")), ("1m", "5m", 3600, 90))
        last = {"backend": "claude", "chat": str(chat), "log": None}
        r.check_ttl(t, {"ttl": "1h"}, last)  # within its TTL
        r.check_ttl(t, {}, last)  # 2 min after, TTL 1 min
        r.check_ttl(t, {}, {**last, "backend": "script"})  # no cache: no problem
        got = self.problems()
        self.assertEqual([(x["source"], x["task"], x["echo"], x["kind"]) for x in got],
                         [("runner", 1, 1, "ttl-missed")])  # echo's own, and named: one report title for all
        self.assertIn("past its cache TTL 1m", got[0]["text"])
        self.assertIn("ttl-missed", self.events(1))

    def test_live_gives_runs_waits_and_limits_and_a_slot_note(self):
        self.add("A")
        self.add("B", "--dep", "1")
        self.tasks("release", "2")
        self.tasks("chain", "2", "suspend")
        api = self.p.api("runner")
        live = module("runner.live")
        self.assertEqual(live.snapshot(api, {"ids": [1]})["alive"], False)
        self.assertEqual(live.slot_note(api, {"slot": 1, "task": "t1", "branch": "b"}), "held by suspended chain #2")
        self.assertIsNone(live.slot_note(api, {"slot": 1, "task": "release", "branch": "b"}))
        self.tasks("chain", "2", "resume")
        self.assertIsNone(live.slot_note(api, {"slot": 1, "task": "1", "branch": "b"}))


class HandInTests(RunnerProject, TestCase):
    """Done only after the finish of a hand-in; a stop never loses one; survivors of a run are killed."""

    def test_a_hand_in_stays_in_work_until_its_finish_passes(self):
        self.slow_type(hand_in=True)
        self.add("A", "--type", "slow")
        self.add("After A", "--dep", "1")
        self.tasks("release", "2")
        p = self.bg("--once")
        self.wait(lambda: self.holding(), "the finish to start")
        a = self.task(1)
        self.assertEqual(a["status"], "work")
        self.assertEqual(a["handed_in"]["run"], self.status()["finishing"][0]["run"])
        self.assertIn("handed in: run", self.tasks("show", "1"))
        self.assertIn("[handed in]", self.tasks("list"))
        self.assertEqual([c["task"] for c in self.calls()], [1])  # its dependent waits for the finish to pass
        self.gate.touch()
        p.wait(timeout=RUN_SECONDS)
        self.assertEqual([self.task(t)["status"] for t in (1, 2)], ["done", "done"])
        self.assertIsNone(self.task(1)["handed_in"])
        events = self.events(1)
        self.assertLess(events.index("handed-in"), events.index("finishing"))
        self.assertLess(events.index("finishing"), events.index("done"))
        self.assertIn("handed_in", [e["event"] for e in json.loads(self.tasks("log", "1", "--json"))])

    def test_a_section_opening_at_done_opens_at_the_hand_in(self):
        """A workflow's wishes: opened at done, the finish sends the handed-in task back to read them."""
        self.type_script("wishes", WISHES_TYPE, hand_in=True)
        self.add("A", "--type", "wishes")
        self.tasks("section", "1", "test wishes", "Cover the empty list.", "--opens-at", "done")
        self.tasks("release", "1")
        self.run_once()
        calls = self.calls()
        self.assertEqual(len(calls), 2)
        self.assertNotIn("Cover the empty list.", calls[0]["prompt"])
        self.assertIn("## test wishes\nCover the empty list.", calls[1]["prompt"])
        self.assertEqual(self.task(1)["status"], "done")

    def test_a_repeat_whose_session_is_gone_starts_fresh_with_the_whole_input(self):
        """Its session is no more where its backend keeps it (another machine): the task starts a fresh session, and
        prepare gives its whole input."""
        self.type_script("full", FULL_TYPE)
        self.add("A", "--type", "full")
        self.tasks("release", "1")
        self.run_once()
        (chat,) = self.sql("SELECT chat FROM runs WHERE task=1")[0]
        Path(chat).unlink()  # script's chat is its log: gone as a session of another machine
        self.tasks("section", "1", "notes", "Rename the handler.")
        self.tasks("move", "1", "repeat")
        self.run_once()
        first, again = self.calls()
        self.assertEqual(again["resume"], "")
        self.assertNotEqual(again["session"], first["session"])
        self.assertIn("THE WHOLE INPUT", again["prompt"])
        self.assertIn("Rename the handler.", again["prompt"])  # the note it came back for, before the input

    def test_a_failed_finish_of_a_hand_in_blocks_it_never_done(self):
        self.type_script("failing", FAILING_TYPE, hand_in=True)
        self.add("A", "--type", "failing")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertIn("handed in, but its finish failed: the finish broke",
                      next(e["reason"] for e in log if e["event"] == "blocked"))
        self.assertNotIn("done", self.events(1))
        got = self.problems()
        self.assertEqual([(x["source"], x["task"], x["echo"]) for x in got], [("runner", 1, 0)])  # the project's type
        self.assertIn("task #1 was handed in, but its finish failed; it is blocked: the finish broke", got[0]["text"])

    def test_a_type_without_hand_in_keeps_the_old_order(self):
        """Its finish runs on a task at done: a finish gated on done still does its work."""
        self.type_script("gated", GATED_TYPE)
        self.add("A", "--type", "gated")
        self.tasks("release", "1")
        self.run_once()
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertNotIn("handed-in", self.events(1))
        self.assertNotIn("handed_in", [e["event"] for e in json.loads(self.tasks("log", "1", "--json"))])

    def test_a_lingering_agent_is_stopped_after_its_hand_in_and_the_finish_runs(self):
        self.configure(handin_seconds=0.3)
        self.type_script("plain", PLAIN_TYPE, hand_in=True)
        self.add("A", "--type", "plain", "--field", "mode=linger")
        self.tasks("release", "1")
        self.run_once()  # its agent would sleep 10 minutes
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual([e for e in self.events(1) if e in ("handed-in", "agent-failed", "done")],
                         ["handed-in", "done"])

    def test_a_hand_in_cut_by_a_stop_finishes_on_the_next_start(self):
        self.slow_type(hand_in=True)
        self.gate.touch()
        self.add("A", "--type", "slow", "--field", "mode=linger")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.task(1)["handed_in"], "the hand-in")
        self.stop(p)  # its agent lingers: killed, its run interrupted before any finish
        self.assertEqual(self.task(1)["status"], "work")
        self.assertNotIn("finishing", self.events(1))
        self.bg("--once").wait(timeout=RUN_SECONDS)
        self.assertIn("recover-handin", self.events(1))
        self.assertEqual(self.task(1)["status"], "done")
        self.assertEqual(self.task(1)["fields"]["finished"], 1)
        self.assertEqual(len(self.calls()), 1)  # no session again: the work was handed in

    def open_run(self, tid: int, session: str, model: str = "m") -> int:
        """A run left open by a runner that died."""
        self.echo("runner", "status")
        self.sql("INSERT INTO runs (task, backend, model, session, started, state) VALUES "
                 "(?, 'script', ?, ?, '2026-01-01T00:00:00+00:00', 'running')", (tid, model, session))
        return self.sql("SELECT MAX(id) FROM runs")[0][0]

    def test_a_move_after_its_runner_died_is_a_hand_in_finished_on_the_next_start(self):
        self.type_script("plain", PLAIN_TYPE, hand_in=True)
        self.add("A", "--type", "plain")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        rid = self.open_run(1, "ses_echo" + os.urandom(8).hex())
        r = self.echo("tasks", "move", "1", "done", env={"ECHO_TASK_SCOPE": "1", "ECHO_TASK_RUN": str(rid)})
        self.assertIn("handed in", r.stdout)
        self.assertEqual(self.task(1)["status"], "work")
        self.assertEqual(self.task(1)["handed_in"]["run"], rid)
        self.run_once()
        self.assertIn("recover-handin", self.events(1))
        self.assertEqual(self.task(1)["status"], "done")
        self.assertIsNone(self.task(1)["handed_in"])
        self.assertEqual(self.calls(), [])  # no session again: the work was handed in

    def test_a_hand_in_whose_runs_were_pruned_is_blocked_on_start(self):
        self.add("A")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        self.echo("runner", "status")
        self.sql("INSERT INTO handins VALUES (1, 41, '2026-01-01T00:00:00+00:00')")  # its run is gone (log_days)
        self.run_once()
        self.assertEqual(self.task(1)["status"], "blocked")
        log = json.loads(self.echo("runner", "log", "--task", "1", "--json").stdout)
        self.assertIn("its run 41 is gone", next(e["reason"] for e in log if e["event"] == "blocked"))
        self.assertEqual(self.calls(), [])

    def test_stop_kills_an_agent_process_that_left_its_tree_by_its_session(self):
        self.add("A", "--field", "mode=orphan")
        self.tasks("release", "1")
        p = self.bg()
        mark = Path(str(self.agent_log) + ".orphan")
        self.wait(mark.exists, "the agent's process outside its tree")
        orphan = int(mark.read_text())
        self.addCleanup(lambda: self.alive(orphan) and os.kill(orphan, 9))
        self.assertTrue(self.alive(orphan))
        self.stop(p)
        self.wait(lambda: not self.alive(orphan), "the process of the session to be killed", seconds=10)

    def test_the_agent_of_a_stopped_run_changes_nothing(self):
        """`runner stop` interrupted a run; its agent survived and tries to move the task to done."""
        self.add("A", "--field", "mode=silent")
        self.tasks("release", "1")
        p = self.bg()
        self.wait(lambda: self.calls(), "the agent to start")
        rid = self.status()["runs"][0]["run"]
        self.stop(p)
        self.assertIn("interrupted", self.events(1))
        for args in (("move", "1", "done"), ("section", "1", "result", "late"), ("backlog", "late idea")):
            r = self.echo("tasks", *args, check=False, env={"ECHO_TASK_SCOPE": "1", "ECHO_TASK_RUN": str(rid)})
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn(f"run {rid} of task 1 is over", r.stderr)
        self.assertEqual(self.task(1)["status"], "work")
        self.assertIsNone(self.task(1)["handed_in"])
        self.tasks("move", "1", "done")  # a person, no run: moved as asked
        self.assertEqual(self.task(1)["status"], "done")

    def test_a_start_kills_a_survivor_of_a_dead_runners_run_by_its_session(self):
        """A dead runner's open run: its survivor dies, though the lookup is slow and the task resumes its session at
        once; the resumed agent's process of the session lives, and so does a process that only names the session's
        transcript."""
        self.add("A", "--field", "mode=resumed")
        self.tasks("release", "1")
        self.tasks("move", "1", "work")
        session = "ses_echo" + os.urandom(8).hex()
        survivor = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "--session", session])
        reader = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                                   str(self.tmp / ".claude/projects/p" / f"{session}.jsonl")])
        for proc in (survivor, reader):
            self.addCleanup(lambda p=proc: p.poll() is None and p.kill())
        self.open_run(1, session, model=str(self.agent))
        real = procs.of_session
        procs.of_session = lambda s: (time.sleep(1.5), real(s))[1]  # slower than the resume
        self.addCleanup(setattr, procs, "of_session", real)
        os.environ.update(AGENT_LOG=str(self.agent_log))
        self.addCleanup(os.environ.pop, "AGENT_LOG", None)
        api = self.p.api("runner")
        store = store_.Store(api, scoped=False)
        self.addCleanup(store.close)
        self.assertEqual(loop.Runner(api, store, {**api.settings, "poll_seconds": 0.2}, out=io.StringIO())
                         .run(once=True), 0)
        mark = Path(str(self.agent_log) + ".orphan")
        resumed = int(mark.read_text())
        self.addCleanup(lambda: self.alive(resumed) and os.kill(resumed, 9))
        self.assertEqual([c["resume"] for c in self.calls()], [session])
        self.assertEqual(self.task(1)["status"], "done")
        survivor.wait(timeout=30)
        self.assertTrue(self.alive(resumed))
        self.assertIsNone(reader.poll())


class ExclusionProcessTests(RunnerProject, TestCase):
    def test_a_task_waits_for_a_key_held_until_the_holder_s_finish_ends(self):
        self.slow_type()
        self.add("A", "--type", "slow", "--field", "exclusive=db")
        self.add("B", "--field", "exclusive=db")
        self.tasks("release", "1")
        self.tasks("release", "2")
        p = self.bg()
        self.wait(lambda: self.holding(), "the finish of A to start")
        self.assertEqual(self.task(1)["status"], "done")  # done by its agent; its finish still runs
        self.wait(lambda: "excluded" in self.events_now(2), "B to be held back")
        self.assertIn("waits for db held by #1", self.tasks("show", "2"))
        self.assertEqual(self.status()["exclusive"][0]["waiting"], [2])
        self.assertEqual([c["task"] for c in self.calls()], [1])
        self.gate.touch()
        self.wait(lambda: self.task(2)["status"] == "done", "B to run once A's finish ended")
        self.assertEqual([c["task"] for c in self.calls()], [1, 2])
        self.stop(p)


class ServicesTests(RunnerProject, TestCase):
    """runner:services: the runner starts a unit's long process, starts it again a minute after it ended, stops it."""

    def test_started_restarted_after_a_minute_and_stopped(self):
        self.services = {"long": {"command": "svc", "args": ["wait"]}, "short": {"command": "svc", "args": ["go"]}}
        self.write_local()
        services = module("runner.services")
        logs = self.tmp / "logs"
        logs.mkdir()
        events = []
        s = services.Services(self.p.api("runner"), logs, lambda kind, **f: events.append((kind, f.get("name"))))
        s.check()
        self.assertEqual(sorted(events), [("service-started", "local:long"), ("service-started", "local:short")])
        s.items["local:short"].proc.wait(RUN_SECONDS)
        events.clear()
        s.check()
        self.assertEqual(events, [("service-ended", "local:short")])  # not again within a minute
        s.items["local:short"].began -= services.RESTART_SECONDS
        s.check()
        self.assertEqual(events[-1], ("service-started", "local:short"))
        s.items["local:short"].proc.wait(RUN_SECONDS)
        s.stop()
        self.assertIsNone(s.items["local:long"].proc)
        self.assertIn(("service-stopped", "local:long"), events)
        self.assertEqual((logs / "service-local-short.log").read_text(encoding="utf-8"), "up go\nup go\n")
