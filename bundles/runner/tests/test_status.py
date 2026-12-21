"""`tasks status` with the runner as the provider of `tasks:live`: one card per unit in work (a chain in flight, or a
task outside any chain), what runs, what waits and why, what holds a stage. The workflow is the project's own: its
types say their step, stage and role, its `tasks:workflow` the fields naming a work and a merge."""
import json
from datetime import datetime, timedelta, timezone

from echo.testkit import TestCase, module
from fixture import RunnerProject

store_ = module("tasks.store")
status_ = module("tasks.status")

TITLES = ("Write the thing", "Check the thing", "Test the thing", "Finish: alpha",
          "Merge into dev: alpha", "Tests after the merge: alpha", "Land: alpha")
TYPES = ("work", "owner-check", "tests", "chain-end", "merge-dev", "post-merge-tests", "land")
STEPS = ("work", "owner check", "tests", "hand-in", "merge", "tests", "merge")
CARD_TITLE = f"alpha · {TITLES[6]}"
WORKFLOW = {"work": {"step": "work"}, "owner-check": {"step": "owner check"}, "tests": {"step": "tests"},
            "tests-slow": {"step": "tests"}, "chain-end": {"step": "hand-in", "role": "pr-into-dev"},
            "merge-dev": {"step": "merge", "stage": "dev", "role": "merge"},
            "post-merge-tests": {"step": "tests", "stage": "dev"}, "land": {"step": "merge", "stage": "dev"},
            "sync": {"step": "sync", "model_tag": "medium"}, "gate": {"role": "pr-into-dev"}}


def stamp(minutes: float = 0) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")


class StatusTests(RunnerProject, TestCase):
    """The chain work -> owner check -> tests -> hand-in -> merge-dev -> post-merge-tests -> land, released, and a
    runner alive."""

    def setUp(self):
        super().setUp()
        self.types.update(WORKFLOW)
        self.workflow = {"work_fields": ["work"], "merge_fields": ["merge"]}
        self.write_local()
        self.store = store_.Store(self.p.api("tasks"), scoped=False)
        self.addCleanup(self.store.close)
        w = self.make_task(TITLES[0], "work", "alpha")
        c = self.make_task(TITLES[1], "owner-check", "alpha", [w], work=w)
        t = self.make_task(TITLES[2], "tests", "alpha", [c], work=w, check=c)
        e = self.make_task(TITLES[3], "chain-end", "alpha", [t])
        m = self.make_task(TITLES[4], "merge-dev", "alpha", [e])
        p = self.make_task(TITLES[5], "post-merge-tests", "alpha", [m], merge=m)
        land = self.make_task(TITLES[6], "land", "alpha", [p], merge=m)
        self.store.field(m, "post_merge", p)
        self.store.field(m, "land", land)
        self.release(land)
        self.w, self.c, self.t, self.e, self.m, self.p_, self.l = w, c, t, e, m, p, land
        self.runner()

    # --- the fixture ---

    def make_task(self, title, type_, chain=None, deps=(), **fields) -> int:
        extra = {"chain": f"chain/{chain}"} if chain else {}
        return self.store.add(title, type_, labels=[f"chain:{chain}"] if chain else [], deps=deps,
                              fields={"model_tag": "medium", **extra, **fields})

    def release(self, tid):
        for t in self.store.release_order(tid):
            if self.store.get(t)["status"] == "draft":
                self.store.move(t, "open")
        self.store.released(tid, "static")

    def finish(self, *tids):
        for tid in tids:
            self.store.move(tid, "work")
            self.store.move(tid, "done")

    def runner(self, alive: bool = True) -> None:
        """The runner's row: alive now, or gone, started after every event so far."""
        self.sql("INSERT OR REPLACE INTO runner (id, pid, host, started, heartbeat, threads, stop, events) "
                 "VALUES (1,?,?,?,?,?,0,(SELECT COALESCE(MAX(id), 0) FROM runner_events))",
                 (4321 if alive else None, "t", stamp(), stamp(), 8))

    def add_run(self, task: int, minutes: float = 12.5, backend="claude", model="sonnet") -> None:
        self.sql("INSERT INTO runs (task, backend, model, started, state) VALUES (?,?,?,?,'running')",
                 (task, backend, model, stamp(minutes)))

    def waiting(self, task: int, why: str, **details) -> None:
        self.sql("INSERT INTO runner_events (time, task, event, data) VALUES (?,?, 'waiting', ?)",
                 (stamp(), task, json.dumps({"why": why, **details})))

    def limit(self, tid: int, until: str) -> None:
        self.sql("UPDATE tasks SET status='work' WHERE id=?", (tid,))
        self.sql("INSERT INTO runs (task, started, ended, state, note) VALUES (?,?,?,'limited_wait',?)",
                 (tid, stamp(), stamp(), json.dumps({"free_at": until})))

    def stages(self, env=None) -> dict[str, dict]:
        return {s["stage"]: s for s in json.loads(self.echo("tasks", "status", env=env).stdout)}

    def cards(self) -> list[dict]:
        return [i for s in self.stages().values() for i in s["items"]]

    def card(self, tid=None) -> dict:
        tid = self.l if tid is None else tid
        return next(i for i in self.cards() if i["id"] == f"#{tid}")

    def holds(self, stage="work") -> list[str]:
        return self.stages().get(stage, {}).get("holds", [])

    # --- the cards ---

    def test_every_step_is_named_with_its_counts(self):
        for done, (task, word) in enumerate(zip((self.w, self.c, self.t, self.e, self.m, self.p_, self.l), STEPS)):
            item = self.card()
            self.assertEqual((item["state"], item["progress"]), (word, {"done": done, "total": 7}))
            self.finish(task)

    def test_a_card_is_the_chain_not_its_tasks(self):
        stages = self.stages()
        self.assertEqual(len(stages["work"]["items"]), 1)
        item = stages["work"]["items"][0]
        self.assertEqual((item["id"], item["title"], item["branch"], item["state"], item["progress"]),
                         (f"#{self.l}", CARD_TITLE, "chain/alpha", "work", {"done": 0, "total": 7}))
        self.assertEqual(item["detail"], "ждёт: the runner has not taken it yet")
        self.assertEqual(stages["work"]["holds"], [])  # nothing keeps the runner from taking it

    def test_a_running_step_shows_agent_model_and_minutes(self):
        self.add_run(self.w)
        item = self.card()
        self.assertEqual((item["state"], item["detail"]), ("work", f"#{self.w} идёт · claude sonnet, 12m"))

    def test_the_newest_of_two_runs_is_shown(self):
        self.add_run(self.w, minutes=30)
        self.add_run(self.w, minutes=2.5)
        self.assertEqual(self.card()["detail"], f"#{self.w} идёт · claude sonnet, 2m")

    def test_a_finish_shows_what_is_busy_not_a_done_run(self):
        self.add_run(self.t)
        self.sql("UPDATE runs SET ended=?, state='ended', finish='running', finish_started=?", (stamp(), stamp()))
        item = self.card()
        self.assertEqual(item["state"], "tests")
        self.assertIn(f"#{self.t} идёт · claude sonnet", item["detail"])

    def test_a_done_tasks_pending_finish_shows_its_build_wait_on_the_card(self):
        self.finish(self.w, self.c, self.t, self.e, self.m)
        self.finish(self.p_)  # done by its script session; its finish waits to start
        reason = (f"chain #{self.l} runs on release:0.0.0 but its branch needs tests api 5 (has 4): "
                  f"python _echo/client/echo.py tasks chain {self.l} build")
        self.sql("INSERT INTO runs (task, backend, model, started, ended, state, finish, finish_started) "
                 "VALUES (?, 'claude', 'sonnet', ?, ?, 'ended', 'pending', ?)",
                 (self.p_, stamp(2), stamp(1), stamp(1)))
        self.waiting(self.p_, reason)
        item = self.card()
        self.assertIn(f"#{self.p_} ждёт: {reason}", item["detail"])
        self.assertIn(f"#{self.p_} waits: {reason}", self.holds("dev"))

    def test_a_prepare_wait_shows_its_own_text_and_holds(self):
        self.waiting(self.w, "no free slot: all 9 are taken")
        self.assertEqual(self.card()["detail"], f"#{self.w} ждёт: no free slot: all 9 are taken")
        self.assertEqual(self.holds(), [f"#{self.w} waits: no free slot: all 9 are taken"])

    def test_a_usage_limit_is_the_reason_and_the_hold(self):
        until = "2999-01-01T00:00:00+00:00"
        self.limit(self.w, until)
        self.waiting(self.w, f"limited_wait until {until}", state="limited_wait", free_at=until)
        self.assertEqual(self.card()["detail"], f"#{self.w} ждёт: limited_wait until {until}")
        self.assertIn(f"#{self.w} waits: limited_wait until {until}", self.holds())

    def test_a_limit_belongs_to_its_own_task(self):
        until = "2999-01-01T00:00:00+00:00"
        self.waiting(self.w, f"limited_wait until {until}", state="limited_wait", free_at=until)
        self.limit(self.t, until)  # another task with the same reset time
        self.assertNotIn("limited_wait", self.card()["detail"])
        self.limit(self.w, until)
        self.assertIn(f"#{self.w} ждёт: limited_wait until {until}", self.card()["detail"])

    def test_an_extended_limit_keeps_the_wait(self):
        self.waiting(self.w, "waiting for quota", state="limited_wait", free_at="2030-01-01T00:00:00+00:00")
        self.limit(self.w, "2999-01-01T00:00:00+00:00")  # extended since the event: still limited
        self.assertIn("waiting for quota", self.card()["detail"])

    def two_branches(self) -> tuple[int, int, int]:
        a = self.make_task("Branch a", "work", "beta")
        b = self.make_task("Branch b", "work", "beta")
        end = self.make_task("Finish: beta", "chain-end", "beta", [a, b])
        self.release(end)
        return a, b, end

    def test_two_parallel_steps_each_show_their_own_wait(self):
        a, b, end = self.two_branches()
        self.waiting(a, "all slots are taken")
        self.waiting(b, "a higher-priority task goes first")
        detail = self.card(end)["detail"]
        self.assertIn(f"#{a} ждёт: all slots are taken", detail)
        self.assertIn(f"#{b} ждёт: a higher-priority task goes first", detail)
        self.assertIn(f"#{b} waits: a higher-priority task goes first", self.holds())

    def test_a_pending_session_keeps_its_wait_beside_a_running_sibling(self):
        a, b, end = self.two_branches()
        self.add_run(a)
        self.store.move(b, "work")  # a continuation waiting for a slot: still `work`
        self.waiting(b, "all slots are taken")
        detail = self.card(end)["detail"]
        self.assertIn(f"#{a} идёт", detail)
        self.assertIn(f"#{b} ждёт: all slots are taken", detail)

    def test_a_blocked_step_and_the_chain_that_holds_it(self):
        self.store.move(self.t, "blocked", "tests red on dev")
        item = self.card()
        self.assertEqual((item["state"], item["detail"]), ("tests", f"#{self.t} blocked: tests red on dev"))
        self.assertIn(f"#{self.t} blocked", self.holds())

    def test_a_suspended_chain_says_so_and_wins_over_a_previous_wait(self):
        self.waiting(self.w, "all slots are taken")
        self.store.suspend(self.l, True)
        self.assertEqual(self.card()["detail"], "ждёт: chain suspended")  # the suspension is the fact now
        self.assertIn("chain alpha suspended", self.holds())
        self.store.suspend(self.l, False)  # the event is still in the table
        self.assertEqual(self.card()["detail"], f"#{self.w} ждёт: all slots are taken")

    def test_a_chain_suspended_for_a_sync_says_which(self):
        sync = json.loads(self.tasks("chain", str(self.l), "sync", "--json"))["sync"]
        self.assertEqual(self.card()["detail"], f"ждёт: chain suspended for sync #{sync}")
        self.assertIn(f"chain alpha suspended for sync #{sync}", self.holds())
        self.assertEqual(self.card(sync)["state"], "sync")

    def test_a_dropped_dependency_is_a_hard_stop_with_a_hold(self):
        self.finish(self.w)
        self.store.move(self.c, "dropped")  # the tests task's only dependency is gone: the unit cannot go on
        item = self.card()
        self.assertEqual((item["state"], item["detail"]),
                         ("tests", f"ждёт: dep #{self.c} dropped: the unit cannot go on"))
        self.assertIn(f"#{self.t} waits on dropped dep #{self.c}: the unit cannot go on", self.holds())
        self.assertEqual(item["progress"], {"done": 1, "total": 6})  # a dropped task counts in neither

    def test_a_merely_open_dependency_is_still_deps_not_done(self):
        """The card's primary is always the closest runnable task, so `_why` is asked directly: its open-dep branch
        is what a merely open or blocked dependency hits when nothing else can be chosen."""
        task = self.store.briefs([self.c])[0]
        view = status_._View(self.store, {"alive": True, "runs": {}, "waiting": {}}, self.store.suspended(),
                             self.store.syncs(), None, [task])
        self.assertEqual(status_._why(view, task), f"deps not done: #{self.w}")

    def test_a_finished_chain_is_not_reported(self):
        self.finish(self.w, self.c, self.t, self.e, self.m, self.p_, self.l)
        self.assertEqual(self.cards(), [])

    def test_the_whole_merge_into_dev_is_under_dev_with_its_retry(self):
        self.finish(self.w, self.c, self.t, self.e)
        stages = self.stages()
        self.assertNotIn("work", stages)
        item = self.card()
        self.assertEqual((item["state"], item["progress"], item["detail"]),
                         ("merge", {"done": 4, "total": 7}, "ждёт: the runner has not taken it yet"))
        self.assertEqual([i["id"] for i in stages["dev"]["items"]], [f"#{self.l}"])
        self.finish(self.m)
        self.assertEqual((self.card()["state"], self.card()["progress"]), ("tests", {"done": 5, "total": 7}))
        self.add_run(self.p_)
        self.assertIn(f"#{self.p_} идёт · claude sonnet, 12m", self.card()["detail"])
        self.sql("UPDATE runs SET ended=?, state='ended' WHERE task=?", (stamp(), self.p_))
        self.finish(self.p_)
        self.store.move(self.l, "blocked", "dev is red")
        self.assertEqual(self.card()["detail"], f"#{self.l} blocked: dev is red")
        self.store.move(self.l, "repeat")  # retried: the runner continues it in place
        self.assertEqual(self.card()["detail"], "ждёт: waits for the runner to continue it")

    def test_a_task_outside_any_chain_is_the_same_card(self):
        lone = self.make_task("Lone fix", "work")
        self.release(lone)
        self.store.move(lone, "blocked", "needs a decision")
        item = self.card(lone)
        self.assertEqual((item["title"], item["progress"], item["state"], item["detail"]),
                         ("Lone fix", {"done": 0, "total": 1}, "work", f"#{lone} blocked: needs a decision"))
        self.assertIsNone(item.get("branch"))

    def test_a_plain_task_reads_work_and_a_slow_tests_task_reads_tests(self):
        plain = self.make_task("Plain task", "task")
        slow = self.make_task("Slow tests", "tests-slow")
        for t in (plain, slow):
            self.release(t)
        self.assertEqual((self.card(plain)["state"], self.card(slow)["state"]), ("work", "tests"))

    # --- the PR link and the name ---

    def test_the_pr_link_precedence_is_step_then_work_then_chain_end_then_root(self):
        link = lambda: self.card().get("link")  # noqa: E731
        self.store.field(self.c, "pr", "https://example.test/owner-check")  # another task's PR is not the unit's
        self.assertIsNone(link())
        self.store.field(self.e, "pr", "https://example.test/chain-end")  # the PR into dev
        self.assertEqual(link(), "https://example.test/chain-end")
        self.store.field(self.w, "pr", "https://example.test/step")  # the step's own wins
        self.assertEqual(link(), "https://example.test/step")
        self.store.field(self.w, "pr", remove=True)
        self.store.field(self.e, "pr", remove=True)
        self.store.field(self.l, "pr", "https://example.test/root")  # the root's, when neither is there
        self.assertEqual(link(), "https://example.test/root")

    def test_the_owner_checks_link_is_the_work_it_reviews(self):
        self.finish(self.w)
        self.store.field(self.w, "pr", "https://example.test/work")
        self.store.field(self.e, "pr", "https://example.test/chain-end")
        item = self.card()
        self.assertEqual((item["state"], item["link"]), ("owner check", "https://example.test/work"))

    def test_a_workflows_role_finds_the_chain_end_after_a_rename(self):
        self.store.edit(self.e, type_="gate")
        self.store.field(self.e, "pr", "https://example.test/the-unit")
        self.assertEqual(self.card()["link"], "https://example.test/the-unit")

    def test_the_name_comes_from_the_root_not_a_members_chain(self):
        self.store.field(self.w, "chain", "chain/other")  # a member that came in from another chain
        item = self.card()
        self.assertEqual((item["title"], item["branch"]), (CARD_TITLE, "chain/alpha"))

    # --- what the runner says ---

    def test_a_wait_for_an_exclusion_key_names_it_until_the_holder_ends(self):
        self.finish(self.w, self.c, self.t, self.e)
        holder = self.make_task("Another merge", "work", exclusive="dev")
        self.release(holder)
        self.add_run(holder)
        self.store.mark_started(holder, self.sql("SELECT MAX(id) FROM runs")[0][0])  # it holds the key now
        self.store.field(self.m, "exclusive", "dev")
        self.assertEqual(self.card()["detail"], f"#{self.m} ждёт: dev held by #{holder}")
        self.store.move(holder, "blocked", "waiting for a person")  # a blocked task keeps its keys
        self.assertEqual(self.card()["detail"], f"#{self.m} ждёт: dev held by #{holder}")
        self.store.move(holder, "open")
        self.finish(holder)
        self.sql("UPDATE runs SET ended=? WHERE task=?", (stamp(), holder))
        self.assertEqual(self.card()["detail"], "ждёт: the runner has not taken it yet")

    def test_a_fast_restart_does_not_revive_the_previous_wait(self):
        self.waiting(self.w, "all slots are taken")  # the previous runner's event, in the same second
        self.runner()  # restarted now: the event id boundary is taken from this moment
        self.assertEqual(self.card()["detail"], "ждёт: the runner has not taken it yet")
        self.waiting(self.w, "a fresh wait")
        self.assertEqual(self.card()["detail"], f"#{self.w} ждёт: a fresh wait")

    def test_stale_waits_are_not_current_ones(self):
        old = self.make_task("Old generation", "work")
        self.release(old)
        self.waiting(old, "all slots are taken")  # the previous runner's event
        self.runner()
        self.waiting(self.w, "waiting for quota", state="limited_wait", free_at="2000-01-01T00:00:00+00:00")  # reset since
        self.limit(self.w, "2000-01-01T00:00:00+00:00")
        started = self.make_task("Started", "work")
        self.release(started)
        self.add_run(started)  # it runs: its old wait is not a wait
        self.waiting(started, "all slots are taken")
        dropped = self.make_task("Dropped", "work")
        self.release(dropped)
        self.waiting(dropped, "the dropped one's old wait")
        self.store.move(dropped, "dropped")
        text = json.dumps(self.stages(), ensure_ascii=False)
        for stale in ("all slots are taken", "waiting for quota", "the dropped one's old wait"):
            self.assertNotIn(stale, text)
        self.assertIn(f"#{started} идёт", self.card(started)["detail"])

    def test_a_bad_waiting_event_is_skipped_and_the_good_one_shows(self):
        good = self.make_task("A current wait", "work")
        self.release(good)
        # Only the newest event per task is read. Keep both malformed values
        # current and publish the entire batch through the open fixture store.
        now = stamp()
        with self.store.db:
            self.store.db.executemany("INSERT INTO runner_events (time, task, event, data) VALUES (?,?, 'waiting', ?)",
                                      [(now, self.c, "null"), (now, self.w, "not json"),
                                       (now, good, json.dumps({"why": "the owner check is next"}))])
        details = {item["id"]: item["detail"] for item in self.cards()}
        self.assertEqual(details[f"#{good}"], f"#{good} ждёт: the owner check is next")
        self.assertEqual(details[f"#{self.l}"], "ждёт: the runner has not taken it yet")

    def test_a_dead_runner_is_the_hold(self):
        self.waiting(self.w, "all slots are taken")
        self.runner(alive=False)
        self.assertEqual(self.card()["detail"], "ждёт: the runner is not running")
        self.assertEqual(self.holds(), ["the runner is not running"])  # a dead runner's waits are not current

    def test_the_run_scope_is_refused_the_whole_picture(self):
        r = self.echo("tasks", "status", check=False, env={"ECHO_TASK_SCOPE": str(self.w)})
        self.assertEqual(r.returncode, 1)
        self.assertIn("person's whole picture", r.stderr)
