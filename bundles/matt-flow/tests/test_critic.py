"""The critic (critic.py): the chain's first task, its rewritten plan checked, then applied to the chain's tasks."""
import json
from unittest import mock

from echo import testkit
from echo.testkit import TestCase, module

import test_mattflow as base

ON = {"requires": {"matt-flow": ">=1"}, "configure": {"matt-flow": {"critic": True}}}
OFF = {"requires": {"matt-flow": ">=1"}}
ID_FIELDS = ("work", "check", "tests", "merge", "post_merge", "land", "chain_end")


def item(key, **over) -> dict:
    return {"key": key, "title": key.upper(), "model_tag": "low", "body": f"build {key}", **over}


class CriticCase(TestCase):
    """A project with the critic on; `plan` makes the chain by the command, the critic's functions run in process."""

    def setUp(self):
        self.p = self.project(units=["matt-flow"], local=ON)
        self.critic, self.flow = module("matt-flow.critic"), module("matt-flow.flow")
        self.flow.bind(self.p.api("matt-flow"))

    def plan(self, *items, **over) -> dict:
        self.p.write("plan.json", json.dumps({"name": "p", "unit": "one result", "tasks": list(items), **over}))
        r = self.p.run("matt-flow", "plan", "plan.json")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def show(self, tid) -> dict:
        return self.flow.tasks("show", str(tid), "--all")

    def text(self, tid, name="description") -> str:
        return self.flow.section(self.show(tid), name)

    def release(self, made: dict, *how) -> None:
        self.flow.tasks("release", str(made["land"]), *how)

    def ready(self) -> list[int]:
        """The tasks the runner may start now."""
        return [t["id"] for t in self.flow.tasks("list", "--ready")]

    def everything(self) -> list[dict]:
        """Every task whole, but for its clock."""
        return [{k: v for k, v in self.show(t["id"]).items() if k not in ("times", "updated")}
                for t in self.flow.tasks("list")]

    def mode(self, made: dict) -> str:
        return next(c["mode"] for c in self.flow.tasks("chains") if c["root"] == made["land"])

    def bad(self, made: dict, *items, **dropped) -> str:
        return "\n".join(self.critic.problems(self.show(made["critic"]), {"tasks": list(items), "dropped": dropped}))

    def apply(self, made: dict, *items, **dropped) -> dict:
        """The plan checked, applied; the chain's tasks after it {key: {work, check, tests}}."""
        self.assertEqual(self.bad(made, *items, **dropped), "")
        self.critic.apply(self.show(made["critic"]), {"tasks": list(items), "dropped": dropped})
        return self.show(made["critic"])["fields"]["chain_tasks"]


class CriticPlanTests(CriticCase):
    tags = ("cpu-low", "disk-low")

    def test_the_critic_is_first_and_every_work_waits_for_it(self):
        made = self.plan(item("a", priority=3), item("b", after=["a"]), request="Thousands of them, every frame.")
        self.assertEqual((made["critic"], made["tasks"]["a"]["work"]), (1, 2))
        t = self.show(1)
        self.assertEqual((t["type"], t["title"], t["deps"]), ("matt-flow-plan-critic", "Critic: p", []))
        self.assertEqual((t["fields"]["chain"], t["fields"]["chain_end"], t["fields"]["chain_tasks"]),
                         ("chain/p", made["end"], made["tasks"]))
        self.assertEqual((t["fields"]["model_tag"], t["fields"]["priority"]), ("high", 3))  # the chain's highest
        self.assertEqual((self.text(1, "unit"), self.text(1, "request")),
                         ("one result", "Thousands of them, every frame."))
        self.assertEqual(self.show(made["tasks"]["a"]["work"])["deps"], [1])
        self.assertEqual(self.show(made["tasks"]["b"]["work"])["deps"], [1, made["tasks"]["a"]["tests"]])

    def test_off_by_default_no_critic(self):
        self.p.local(OFF)
        made = self.plan(item("a"))
        self.assertNotIn("critic", made)
        self.assertEqual((made["tasks"]["a"]["work"], self.show(1)["type"], self.show(1)["deps"]), (1, "work", []))

    def test_off_every_task_is_the_same_field_by_field(self):
        """The tasks `plan` made before there was a critic: written down from that code, not from this one."""
        self.p.local(OFF)
        self.flow.bind(self.p.api("matt-flow"))
        path = self.p.write("plan.json", json.dumps({
            "name": "p", "title": "Plan", "unit": "one result", "token": "abc", "priority": 1, "exclusive": ["gpu"],
            "tasks": [item("b", agent_tags=["local"], after=["a"]),
                      item("a", model_tag="high", priority=3, exclusive=["db"], tests=["fake:t1"],
                           test_wishes="Empty input.")]}))
        made = self.flow.plan(path, slot_tag="Batch")
        self.assertEqual(made, {
            "chain": "chain/p", "end": 7, "merge": 8, "post_merge": 9, "land": 10,
            "tasks": {"a": {"work": 1, "check": 2, "tests": 3}, "b": {"work": 4, "check": 5, "tests": 6}},
            "release": f"{self.flow.CLIENT} tasks release 10"})
        script, unit = {"agent_tags": ["matt-flow"]}, ("unit", "one result", None)
        review = {"agent_tags": [], "model_tag": "review", "ttl": "5m"}
        a, b, last = {"priority": 3, "exclusive": ["db"]}, {"priority": 1}, {"priority": 3}
        want = [
            ("work", "A", [], {**a, "agent_tags": [], "model_tag": "high", "check": 2, "tests": 3,
                               "repair_tests": ["fake:t1"]},
             [("description", "build a", None), unit, ("test wishes", "Empty input.", "done")]),
            ("owner-check", "Owner check: A", [1], {**a, **review, "work": 1}, []),
            ("tests", "Tests: A", [2], {**a, **script, "work": 1, "check": 2}, []),
            ("work", "B", [3], {**b, "agent_tags": ["local"], "model_tag": "low", "check": 5, "tests": 6},
             [("description", "build b", None), unit]),
            ("owner-check", "Owner check: B", [4], {**b, **review, "work": 4}, []),
            ("tests", "Tests: B", [5], {**b, **script, "work": 4, "check": 5}, []),
            ("chain-end", "Finish: Plan", [3, 6], {**last, "agent_tags": [], "model_tag": "medium"},
             [("description", "Bring chain/p to the dev branch.", None), unit]),
            ("merge-dev", "Merge into dev: Plan", [7],
             {**last, "agent_tags": [], "model_tag": "high", "post_merge": 9, "land": 10},
             [("description", "Merge the dev branch into chain/p for its PR into the dev branch.", None)]),
            ("post-merge-tests", "Tests after the merge: Plan", [8], {**last, **script, "merge": 8},
             [("description", "The chain's tests on chain/p with the dev branch merged in.", None)]),
            ("land", "Land: Plan", [9], {**last, **script, "merge": 8},
             [("description", "Push chain/p and merge its PR into the dev branch (a merge commit).", None)])]
        every = {"chain": "chain/p", "plan_token": "abc", "matt_flow_slot_tag": "Batch"}
        for tid, (kind, title, deps, fields, sections) in enumerate(want, 1):
            t = self.show(tid)
            self.assertEqual((t["type"], t["title"], t["status"], t["deps"], t["labels"], t["fields"],
                              [(x["name"], x["text"], x["opens_at"]) for x in t["sections"]]),
                             (kind, title, "draft", deps, ["chain:p"], {**fields, **every}, sections))
        self.assertEqual(len(self.flow.tasks("list")), len(want))

    def test_no_work_starts_before_the_critic_is_done(self):
        made = self.plan(item("a"), item("b", after=["a"]), item("c"))
        self.release(made)
        critic, works = made["critic"], {k: ids["work"] for k, ids in made["tasks"].items()}
        self.assertEqual(self.ready(), [critic])
        self.flow.tasks("move", str(critic), "work")
        self.assertEqual(self.ready(), [])
        works["n"] = self.apply(made, item("a"), item("b", after=["a"]), item("c"), item("n"))["n"]["work"]
        self.assertEqual(self.ready(), [])  # its plan applied, itself not done yet: the task it added waits too
        self.flow.tasks("move", str(critic), "blocked", "--reason", "a question")
        self.assertEqual(self.ready(), [])
        for status in ("open", "work", "done"):
            self.flow.tasks("move", str(critic), status)
        self.assertEqual(sorted(self.ready()), sorted(works[k] for k in "acn"))

    def refused(self, plan: dict) -> str:
        """`flow.plan` refuses the plan before it makes a task; its reason."""
        path = self.p.write("plan.json", json.dumps({"name": "p", "unit": "u", "tasks": [item("a")], **plan}))
        with self.assertRaises(self.flow.FlowError) as e:
            self.flow.plan(path)
        self.assertEqual(self.flow.tasks("list"), [])
        return str(e.exception)

    def test_the_plan_s_own_critic_wins_over_the_setting(self):
        self.assertNotIn("critic", self.plan(item("a"), critic=False))
        self.p.local(OFF)
        made = self.plan(item("b"), name="q", critic=True)
        self.assertEqual(self.show(made["tasks"]["b"]["work"])["deps"], [made["critic"]])

    def test_a_plan_without_tasks_gets_none(self):
        self.assertNotIn("critic", self.plan())

    def test_what_cannot_have_a_critic_is_refused_before_a_task_is_made(self):
        for bad in ("yes", 1, None):
            self.assertIn("`critic` must be true or false", self.refused({"critic": bad}))
        self.assertIn("`request` must be a text", self.refused({"request": ["a wish"]}))
        with mock.patch.object(self.flow, "CRITIC_TASKS_API", 1000):  # an older tasks unit
            self.assertIn("needs the tasks unit with api 1000", self.refused({}))
            path = self.p.write("plan.json", json.dumps({"name": "p", "unit": "u", "tasks": [item("a")],
                                                         "critic": False, "request": ["ignored"]}))
            self.assertNotIn("critic", self.flow.plan(path))  # without a critic neither matters

    def test_a_request_may_begin_with_a_dash(self):
        made = self.plan(item("a", test_wishes="- empty input"), request="- fast\n- small")
        self.assertEqual(self.text(made["critic"], "request"), "- fast\n- small")
        self.assertEqual(self.text(made["tasks"]["a"]["work"], "test wishes"), "- empty input")

    def test_a_generator_that_knows_no_critic_keeps_its_tests_and_finds_its_drafts(self):
        """The plan as tests-repair of the last release sends it: a token, tests, no `critic`."""
        made = self.plan(item("f1", tests=["fake:t1", "fake:t2"]), token="abc", title="Repair red tests (#7)")
        self.assertEqual(self.show(made["tasks"]["f1"]["work"])["fields"]["repair_tests"], ["fake:t1", "fake:t2"])
        drafts = self.flow.tasks("list", "--label", "chain:p")  # all of them: it drops its own by the token
        self.assertIn(made["critic"], [t["id"] for t in drafts])
        self.assertEqual({t["fields"].get("plan_token") for t in drafts}, {"abc"})

    def test_its_input_holds_the_rules_the_request_and_the_plan(self):
        made = self.plan(item("a", test_wishes="Empty input."), request="The user's words.")
        text = self.critic.critic_input(self.show(made["critic"]), self.p.root)
        self.assertTrue(text.startswith(self.critic.PROMPT.read_text(encoding="utf-8").rstrip()))
        for words in ("## request\nThe user's words.", "## unit\none result", f"matt-flow critique {made['critic']} FILE"):
            self.assertIn(words, text)
        plan = json.loads(text.split("```json\n")[1].split("\n```")[0])
        self.assertEqual(plan, {"tasks": [item("a", test_wishes="Empty input.")], "dropped": {}})


class CritiqueTests(CriticCase):
    """What a rewritten plan may not be: refused whole, with every problem named."""

    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.made = self.plan(item("a", tests=["fake:t1", "fake:t2"], agent_tags=["local"]), item("b", priority=2))
        self.a = item("a", tests=["fake:t1", "fake:t2"])
        self.b = item("b")

    def test_not_a_plan(self):
        t = self.show(self.made["critic"])
        for p, words in (({}, '"tasks" must be'), ({"tasks": [1]}, '"tasks" must be'),
                         ({"tasks": [], "unit": "x"}, "unknown field 'unit'"),
                         ({"tasks": [], "dropped": {"a": ""}}, '"dropped" must be'),
                         ({"tasks": [{"key": "a"}]}, "'body' is missing or empty"),
                         ({"tasks": [item("a", body=3)]}, "'body' must be a text"),
                         ({"tasks": [item("a", after="b")]}, "'after' must be a list"),
                         ({"tasks": [item("a", effort="x")]}, "unknown field 'effort'")):
            self.assertIn(words, "\n".join(self.critic.problems(t, p)), p)

    def test_every_task_is_kept_or_dropped_with_a_reason(self):
        self.assertIn("'b' is in neither", self.bad(self.made, self.a))
        self.assertIn("'b' is in both", self.bad(self.made, self.a, self.b, b="why"))
        self.assertIn("names 'c'", self.bad(self.made, self.a, self.b, c="why"))
        self.assertIn("no task is left", self.bad(self.made, a="why", b="why"))
        self.assertEqual(self.bad(self.made, self.a, b="nobody asked for it"), "")

    def test_tags_priorities_keys_and_order(self):
        for new, words in ((item("b", model_tag="genius"), "'genius' is none of"),
                           (item("b", agent_tags=["root"]), "agent tag 'root'"),
                           (item("b", priority=9), "priorities are the user's"),
                           (item("b", after=["zz"]), "unknown `after` key 'zz'"),
                           (item("b", after=["b"]), "cycle")):
            self.assertIn(words, self.bad(self.made, self.a, new), new)
        self.assertIn("a new key is letters", self.bad(self.made, self.a, self.b, item("a b")))
        self.assertIn("must not begin with `-`", self.bad(self.made, self.a, self.b, item("n", title="-n")))
        self.assertIn("unique", self.bad(self.made, self.a, self.b, item("n"), item("n")))
        self.assertEqual(self.bad(self.made, self.a, item("b", priority=2, agent_tags=["local"], model_tag="high")), "")

    def test_given_tests_are_neither_lost_nor_invented_nor_doubled(self):
        self.assertIn("lost from the plan: fake:t2", self.bad(self.made, item("a", tests=["fake:t1"]), self.b))
        self.assertIn("names fake:t9", self.bad(self.made, self.a, item("b", tests=["fake:t9"])))
        self.assertIn("given to both", self.bad(self.made, self.a, item("b", tests=["fake:t1"])))
        self.assertEqual(self.bad(self.made, item("a", tests=["fake:t1"]), item("b", tests=["fake:t2"])), "")
        self.assertEqual(self.bad(self.made, self.b, a="gone with its tests"), "")

    def test_a_refused_file_changes_nothing(self):
        self.release(self.made)
        before, path = self.everything(), self.p.tmp / "c.json"
        better = item("a", body="better", tests=["fake:t1", "fake:t2"])
        for text in ("{", "[]", json.dumps({"tasks": [better]}), json.dumps({"tasks": [better, item("b", after=["z"])]}),
                     json.dumps({"tasks": [better, self.b, item("n", tests=["fake:t9"])]}),
                     json.dumps({"tasks": [better], "dropped": {"b": ""}})):
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(self.flow.FlowError, msg=text):
                self.critic.critique(str(self.made["critic"]), path)
            self.assertEqual(self.everything(), before, text)

    def test_the_command_writes_the_plan_refuses_a_bad_one_and_keeps_a_good_one(self):
        tid = str(self.made["critic"])
        out = self.p.tmp / "c.json"
        run = lambda *a, **env: self.p.run("matt-flow", "critique", *a, env=env)
        r = run(tid, "--out", str(out), ECHO_TASK_SCOPE=tid)
        self.assertEqual(r.returncode, 0, r.stderr)
        plan = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual([t["key"] for t in plan["tasks"]], ["a", "b"])
        out.write_text(json.dumps({"tasks": [self.a]}), encoding="utf-8")
        r = run(tid, str(out))
        self.assertEqual((r.returncode, "'b' is in neither" in r.stderr), (1, True), r.stderr)
        self.assertNotIn("critique", self.show(tid)["fields"])
        plan["tasks"][0]["body"] = "better"
        out.write_text(json.dumps(plan), encoding="utf-8")
        self.assertEqual(run(tid, str(out), ECHO_TASK_SCOPE=tid).returncode, 0)
        self.assertEqual(self.show(tid)["fields"]["critique"]["tasks"][0]["body"], "better")
        self.assertEqual(self.text(self.made["tasks"]["a"]["work"]), "build a")  # applied by the finish only
        r = run(tid, str(out), ECHO_TASK_SCOPE=str(self.made["end"]))
        self.assertEqual((r.returncode, "you work on task" in r.stderr), (1, True), r.stderr)
        r = run(str(self.made["end"]), str(out))
        self.assertEqual((r.returncode, "is not a critic task" in r.stderr), (1, True), r.stderr)


class ApplyTests(CriticCase):
    tags = ("cpu-low", "disk-low")

    def test_texts_and_fields_of_a_static_chain(self):
        made = self.plan(item("a", test_wishes="old", exclusive=["db"], tests=["fake:t1"]), item("b"))
        self.release(made)
        ids = self.apply(made, item("a", title="Better", body="- a new text", model_tag="high", agent_tags=[]),
                         item("b", test_wishes="new", exclusive=["x"], tests=["fake:t1"]))
        self.assertEqual(ids, made["tasks"])
        a, b = (self.show(ids[k]["work"]) for k in "ab")
        self.assertEqual((a["title"], self.text(a["id"]), self.text(a["id"], "test wishes")),
                         ("Better", "- a new text", ""))
        self.assertEqual([self.show(ids["a"][k])["title"] for k in ("check", "tests")],
                         ["Owner check: Better", "Tests: Better"])
        self.assertEqual((a["fields"]["model_tag"], "repair_tests" in a["fields"]), ("high", False))
        self.assertEqual((b["fields"]["repair_tests"], self.text(b["id"], "test wishes")), (["fake:t1"], "new"))
        for kind in ("work", "check", "tests"):
            self.assertNotIn("exclusive", self.show(ids["a"][kind])["fields"])
            self.assertEqual(self.show(ids["b"][kind])["fields"]["exclusive"], ["x"])
        self.assertEqual(self.mode(made), "static")

    def test_added_dropped_and_reordered_in_a_static_chain_twice_the_same(self):
        made = self.plan(item("a"), item("b", after=["a"]), item("c", after=["b"]))
        self.release(made)
        new = [item("b"), item("a", after=["b", "n"]), item("n", after=["b"], model_tag="medium")]
        ids = self.apply(made, *new, c="nobody asked for it")
        again = self.critic.apply(self.show(made["critic"]), {"tasks": new, "dropped": {"c": "nobody asked for it"}})
        self.assertIsNone(again)
        self.assertEqual(self.show(made["critic"])["fields"]["chain_tasks"], ids)  # nothing made twice
        self.assertEqual(sorted(ids), ["a", "b", "c", "n"])
        deps = {k: set(self.show(ids[k]["work"])["deps"]) for k in "abn"}
        t = {k: ids[k]["tests"] for k in ids}
        self.assertEqual(deps, {"b": {1}, "n": {1, t["b"]}, "a": {1, t["b"], t["n"]}})
        self.assertEqual(set(self.show(made["end"])["deps"]), {t["a"], t["b"], t["n"]})
        self.assertEqual([self.show(ids["c"][k])["status"] for k in ("work", "check", "tests")], ["dropped"] * 3)
        n = self.show(ids["n"]["work"])
        self.assertEqual((n["status"], n["fields"]["model_tag"], n["fields"]["chain"], self.text(n["id"], "unit")),
                         ("open", "medium", "chain/p", "one result"))
        self.assertEqual(self.mode(made), "static")
        self.assertNotIn("chain_modes", self.show(made["critic"])["fields"])

    def test_every_task_keeps_the_slot_tag_and_token_of_its_plan(self):
        path = self.p.write("plan.json", json.dumps({"name": "p", "unit": "u", "token": "abc", "tasks": [item("a")]}))
        made = self.flow.plan(path, slot_tag="Batch")
        self.release(made)
        ids = self.apply(made, item("a", body="better"), item("n", test_wishes="- none", after=["a"]))
        for tid in (made["critic"], *ids["a"].values(), *ids["n"].values()):
            f = self.show(tid)["fields"]
            self.assertEqual((f["matt_flow_slot_tag"], f["plan_token"]), ("Batch", "abc"), tid)
        self.assertEqual(self.text(ids["n"]["work"], "test wishes"), "- none")

    def test_cut_while_adding_it_ends_the_same(self):
        made = self.plan(item("a"))
        self.release(made)
        plan = {"tasks": [item("a", after=["n"]), item("n"), item("m")], "dropped": {}}
        real, calls = self.flow.tasks, []

        def cut(*a):
            if a[0] == "add" and "--key" in a:
                calls.append(a)
                if len(calls) == 5:  # the second task's work is made, its check is not
                    raise self.flow.FlowError("cut")
            return real(*a)

        with mock.patch.object(self.flow, "tasks", cut), self.assertRaises(self.flow.FlowError):
            self.critic.apply(self.show(made["critic"]), plan)
        self.critic.apply(self.show(made["critic"]), plan)
        ids = self.show(made["critic"])["fields"]["chain_tasks"]
        self.assertEqual(sorted(ids), ["a", "m", "n"])
        works = [t for t in self.flow.tasks("list") if t["type"] == "work"]
        self.assertEqual(sorted(t["title"] for t in works), ["A", "M", "N"])
        self.assertIn(ids["n"]["tests"], self.show(ids["a"]["work"])["deps"])
        self.assertEqual(self.mode(made), "static")

    def test_a_dynamic_chain_stays_dynamic(self):
        made = self.plan(item("a"))
        self.release(made, "--dynamic")
        self.apply(made, item("a"), item("n"))
        self.assertEqual(self.mode(made), "dynamic")

    def test_a_started_task_is_not_the_critic_s(self):
        made = self.plan(item("a"), item("b"))
        self.release(made)
        self.flow.tasks("move", str(made["critic"]), "work")
        self.flow.tasks("move", str(made["critic"]), "done")
        self.flow.tasks("move", str(made["tasks"]["a"]["work"]), "work")
        self.assertIn("'a' is work: it cannot be changed", self.bad(made, item("a"), item("b")))
        self.assertEqual(self.bad(made, item("b", after=["a"])), "")
        self.assertEqual([t["key"] for t in self.critic.chain_plan(self.show(made["critic"]))[0]], ["b"])


class FinishTests(CriticCase):
    tags = ("cpu-low", "disk-low")

    def finish(self, tid) -> None:
        self.critic.finish_critic({"task": {"id": tid}})

    def handed(self, tid) -> None:
        for status in ("work", "done"):
            self.flow.tasks("move", str(tid), status)

    def test_without_plan_or_report_it_goes_back_then_blocks(self):
        made = self.plan(item("a"))
        self.release(made)
        tid = made["critic"]
        for n in (1, 2):
            self.handed(tid)
            self.finish(tid)
            t = self.show(tid)
            self.assertEqual((t["status"], t["fields"]["critique_rounds"]), ("repeat", n))
            self.assertIn("no plan was handed in", self.text(tid, "hand-in"))
            self.assertIn("no report", self.text(tid, "hand-in"))
        self.handed(tid)
        self.finish(tid)
        self.assertEqual(self.show(tid)["status"], "blocked")
        self.flow.tasks("move", str(tid), "open")  # a person moves it on: it has its rounds anew
        self.handed(tid)
        self.finish(tid)
        t = self.show(tid)
        self.assertEqual((t["status"], t["fields"]["critique_rounds"]), ("repeat", 1))

    def hand_in(self, tid, plan: dict) -> None:
        """The rewritten plan and the report handed in by the agent; the finish is still to run."""
        path = self.p.tmp / "c.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        self.critic.critique(str(tid), path)
        self.flow.tasks("section", str(tid), "result", "one text")
        self.handed(tid)

    def chain_state(self, made: dict) -> dict:
        """The chain's tasks by title, ids as titles: two chains made of the same plan are equal."""
        name = made["chain"].split("/")[1]
        found = [self.show(t["id"]) for t in self.flow.tasks("list", "--label", f"chain:{name}")]
        title = {t["id"]: t["title"] for t in found}
        self.assertEqual(len(set(title.values())), len(title), title)  # nothing made twice
        out = {}
        for t in found:
            f = {k: title[v] if k in ID_FIELDS else v for k, v in t["fields"].items() if k not in ("chain", "chain_tasks")}
            if "chain_tasks" in t["fields"]:
                f["chain_tasks"] = {k: {kind: title[i] for kind, i in ids.items()}
                                    for k, ids in t["fields"]["chain_tasks"].items()}
            out[t["title"]] = (t["type"], t["status"], sorted(title[d] for d in t["deps"]), f,
                               [(x["name"], x["text"].replace(made["chain"], "CHAIN"), x["opens_at"])
                                for x in t["sections"]])
        return out

    def test_cut_at_any_write_it_ends_the_same(self):
        """The finish killed after its 1st write, run again and killed after its 2nd, and so on until it ends."""
        old = [item("a", tests=["fake:t1"]), item("b", after=["a"]), item("c", after=["b"], exclusive=["db"])]
        new = {"tasks": [item("b", title="Better", body="better", test_wishes="new", exclusive=["x"]),
                         item("a", after=["b", "n"]), item("n", after=["b"], tests=["fake:t1"], exclusive=["db"])],
               "dropped": {"c": "nobody asked for it"}}
        chains = {name: self.plan(*old, name=name, title="Same") for name in ("whole", "cut")}
        for made in chains.values():
            self.release(made)
            self.hand_in(made["critic"], new)
        self.finish(chains["whole"]["critic"])
        real, cuts = self.flow.tasks, 0
        while True:
            left = [cuts + 1]

            def killed(*a):
                if a[0] not in ("show", "list", "chains"):
                    if not left[0]:
                        raise self.flow.FlowError("killed")  # every later write too: nothing is tidied up
                    left[0] -= 1
                return real(*a)

            with mock.patch.object(self.flow, "tasks", killed):
                try:
                    self.finish(chains["cut"]["critic"])
                    break
                except self.flow.FlowError as e:
                    self.assertEqual(str(e), "killed")
            cuts += 1
            self.assertLess(cuts, 60, "a finish run again gets no further")
        self.assertGreater(cuts, 5)
        self.maxDiff = None
        self.assertEqual(self.chain_state(chains["cut"]), self.chain_state(chains["whole"]))
        self.assertEqual([self.mode(made) for made in chains.values()], ["static", "static"])

    def test_slots_keys_and_tests_survive_the_rewrite(self):
        path = self.p.write("plan.json", json.dumps({
            "name": "p", "unit": "u", "exclusive": ["gpu"],
            "tasks": [item("a", exclusive=["db"], tests=["fake:t1", "fake:t2"]), item("b", after=["a"])]}))
        made = self.flow.plan(path, slot_tag="Batch")
        self.release(made)
        keys = lambda: self.flow.tasks("chain", str(made["land"]), "exclusive")
        before, out = keys(), self.p.tmp / "out.json"
        self.assertIn("gpu", json.dumps(before))
        self.critic.write_plan(str(made["critic"]), out)
        plan = json.loads(out.read_text(encoding="utf-8"))
        for t in plan["tasks"]:
            t.update(title=f"Better {t['key']}", body="better", model_tag="high")
        plan["tasks"].append(item("n", after=["b"]))  # the chain goes dynamic and back
        self.hand_in(made["critic"], plan)
        self.finish(made["critic"])
        ids = self.show(made["critic"])["fields"]["chain_tasks"]
        self.assertEqual({k: ids[k] for k in "ab"}, made["tasks"])
        for key, want in (("a", ["db"]), ("b", None), ("n", None)):
            for tid in ids[key].values():
                f = self.show(tid)["fields"]
                self.assertEqual((f["matt_flow_slot_tag"], f.get("exclusive")), ("Batch", want), (key, tid))
        a = self.show(ids["a"]["work"])
        self.assertEqual((a["title"], self.text(a["id"]), a["fields"]["repair_tests"]),
                         ("Better a", "better", ["fake:t1", "fake:t2"]))
        self.assertEqual((keys(), self.mode(made)), (before, "static"))

    def test_applied_once(self):
        made = self.plan(item("a"))
        self.release(made)
        tid = made["critic"]
        path = self.p.tmp / "c.json"
        path.write_text(json.dumps({"tasks": [item("a", body="better")]}), encoding="utf-8")
        self.critic.critique(str(tid), path)
        self.flow.tasks("section", str(tid), "result", "one text")
        self.handed(tid)
        self.finish(tid)
        t = self.show(tid)
        self.assertEqual((t["status"], t["fields"]["critique_applied"], "critique" in t["fields"]), ("done", True, False))
        self.assertEqual(self.text(made["tasks"]["a"]["work"]), "better")
        with mock.patch.object(self.critic, "apply") as again:
            self.finish(tid)
        again.assert_not_called()


class CriticEndToEnd(base.EndToEnd):
    tags = ("cpu-low", "disk-low")

    def local(self, *a, **kw):
        doc = super().local(*a, **kw)
        return {**doc, "configure": {**doc["configure"], "matt-flow": {"critic": True}}}

    def test_a_chain_runs_with_its_critic_first(self):
        self.p.write("plan.json", json.dumps({"name": "login", "unit": "u", "tasks": [item("api")]}))
        made = json.loads(self.run_echo("matt-flow", "plan", "plan.json"))
        self.run_echo("tasks", "release", str(made["land"]))
        log = self.run_echo("runner", "start", "--once", timeout=base.RUN_SECONDS)
        got = {t["id"]: t for t in json.loads(self.run_echo("tasks", "list", "--json"))}
        self.assertEqual({t["status"] for t in got.values()}, {"done"}, log + self.runner_logs())
        ids = got[made["critic"]]["fields"]["chain_tasks"]
        self.assertEqual(sorted(ids), ["added", "api"])
        calls = [json.loads(l) for l in self.agent_log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(c["type"], c["resume"]) for c in calls[:3]],
                         [("matt-flow-plan-critic", False), ("matt-flow-plan-critic", True), ("work", False)])  # no report: back to it once
        self.assertIn("Rewritten by the critic.", calls[2]["prompt"])
        self.assertIn("What was missing.", next(c for c in calls if c["task"] == ids["added"]["work"])["prompt"])
        self.assertNotIn("slot", got[made["critic"]]["fields"])
        self.assertEqual(base.git(self.repo, "branch", "--list", f"task/{made['critic']}"), "")
        files = base.git(self.origin, "ls-tree", "--name-only", self.DEV).split()
        self.assertTrue({f"task{ids[k]['work']}.txt" for k in ids} <= set(files), files)
        self.assertNotIn("scratch.txt", files)
