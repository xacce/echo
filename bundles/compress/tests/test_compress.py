"""compress: hints and sets compressed and keyed, through the runner and through its steps called as the runner calls
them; the binding to a slot's reservation and its guard."""
import io
import json
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from echo import api as echo_api
from echo.testkit import stand_registry, STAND_COMMANDS, TestCase, module, stand_in

state = module("slots.state")

# A stand-in model (backend `script`): answers the compress and keys prompts from what it is given.
FAKE_MODEL = """import os, sys
sys.stdin.reconfigure(encoding="utf-8")
prompt = sys.stdin.read()
with open(os.environ["MODEL_JOBS"], "a", encoding="utf-8") as f:  # what the agent's hooks would see
    f.write(os.environ["ECHO_AGENT_JOB"] + "\\n")
text = prompt.split("\\n\\n---\\n\\n", 1)[1]
if "<<<KEYS" in prompt:
    print("<<<KEYS\\nmoney\\ncents\\nKEYS>>>")
else:
    out = text.split(".")[0].lower() if text.isascii() else "amounts = int cents; !float"  # it translates
    print("<<<TEXT\\n" + out + "\\nTEXT>>>")
"""

# The project's command `pause`: a `then` command that holds its finish until the test lets it go.
TOOLS_PY = """import os, time


def pause(api, argv):
    open(argv[0], "w").close()
    end = time.time() + 60
    while not os.path.exists(argv[1]) and time.time() < end:
        time.sleep(0.05)
    return 0
"""

KNOWLEDGE = "_echo/local/knowledge/billing/rules.md"
KEYS = "_echo/data/catalog/keys/billing/rules.json"


class CompressTests(TestCase):
    tags = ("cpu-low", "disk-low")

    def setUp(self):
        super().setUp()
        self.p = self.project(units=["compress", "runner"], files={
            "_echo/local/src/tools.py": TOOLS_PY,
            "_echo/local/areas/billing.json": json.dumps({"description": "Billing."}),
            "_echo/local/tags/rules.json": json.dumps({"description": "Rules."})},
            local={"requires": {"compress": ">=1", "runner": ">=1"}, "commands": {"pause": "tools:pause", **STAND_COMMANDS},
                   "configure": {"runner": {"poll_seconds": 0.2}}})
        self.tmp = self.p.tmp
        model = stand_in(self.p, "model", FAKE_MODEL)
        self.p.git("add", "-A")
        self.p.git("commit", "-q", "-m", "the model")
        stand_registry(self.p, {"text": model})
        self.jobs = self.tmp / "jobs"
        self.slot_dir = self.tmp / "project.slots" / "1"

    # --- commands ---

    def echo(self, *args, where: Path | None = None, ok=True, input=None) -> str:
        r = self.p.run(*args, cwd=where, input=input, env={"MODEL_JOBS": str(self.jobs)})
        self.assertEqual(r.returncode == 0, ok, f"{args}: {r.stdout}{r.stderr}")
        return (r.stdout if ok else r.stdout + r.stderr).strip()

    def tasks(self) -> list[dict]:
        return json.loads(self.echo("tasks", "list", "--json"))

    def task(self, tid) -> dict:
        return json.loads(self.echo("tasks", "show", str(tid), "--json"))

    def of_type(self, kind: str) -> list[dict]:
        return [t for t in self.tasks() if t["type"] == kind]

    def section(self, tid, name: str) -> str:
        return next((s["text"] for s in self.task(tid)["sections"] if s["name"] == name), "")

    def reason(self, tid) -> str:
        events = json.loads(self.echo("tasks", "log", str(tid), "--json"))
        return next(e["reason"] for e in reversed(events) if e["event"] == "moved" and e.get("new") == "blocked")

    def run_once(self) -> None:
        self.echo("runner", "start", "--once")

    def text(self, where: Path | None = None, rel: str = KNOWLEDGE) -> str:
        p = (where or self.p.root) / rel
        return p.read_text(encoding="utf-8") if p.exists() else ""

    # --- the steps, as the runner calls them (in the main checkout) ---

    def prepare(self, tid, block=False) -> str:
        """The task to work (as the runner takes it) and its prepare; its input, or with block why it blocks."""
        if self.task(tid)["status"] == "open":
            self.echo("tasks", "move", str(tid), "work")
        answer = json.loads(self.echo("compress", "step", "prepare", input=json.dumps(
            {"task": self.task(tid), "deps": [], "message": "", "resume": False, "attempt": 1})))
        self.assertEqual("block" in answer, block, answer)
        if not block:
            self.assertIs(answer["tools"], False)
        return answer["block"] if block else answer["input"]

    def finish(self, tid, answer: str, given: str | None = None) -> None:
        """The run's log holds `answer`, its prompt `given` (default: what prepare gives now); then its finish."""
        log = self.tmp / f"run-{tid}.log"
        log.with_suffix(".reply").write_text(answer, encoding="utf-8")
        log.with_suffix(".prompt.md").write_text(self.prepare(tid) if given is None else given, encoding="utf-8")
        self.echo("compress", "step", "finish", input=json.dumps({"task": self.task(tid), "run": {"log": str(log)}}))

    def compressed(self, tid, out: str) -> None:
        self.finish(tid, f"<<<TEXT\n{out}\nTEXT>>>\n")

    # --- a slot: a worktree in <main>.slots/1 and its reservation, as slots makes them ---

    def slot(self, branch: str = "task/a") -> Path:
        self.p.git("worktree", "add", "-q", "-b", branch, str(self.slot_dir))
        return self.slot_dir

    def holder(self):
        return state.slot(self.p.api("slots"), 1)

    def reserve(self, rid: str, task: str = "100") -> None:
        h = self.holder()
        h.drop()
        self.assertTrue(h.claim({"id": rid, "task": task, "branch": "task/a", "base": "main",
                                 "time": "2026-12-13T00:00:00+00:00"}))

    def set_in(self, where: Path, text: str) -> None:
        self.echo("catalog", "set", "billing", text, "--tag", "rules", where=where)

    # --- through the runner ---

    def test_accepted_hint_is_compressed_set_applied_and_keyed(self):
        hid = self.echo("catalog", "hint", "add", "--area", "billing", "Короче, суммы в INT CENTS. Не float, пожалуйста.")
        tid = self.echo("compress", "hint", hid, "--area", "billing", "--tag", "rules")
        self.assertEqual(self.text(), "")  # nothing is set until the runner did it
        self.assertEqual(self.task(tid)["fields"]["model_tag"], "text")  # the type's default model tag
        self.run_once()
        self.assertIn("amounts = int cents; !float\n", self.text())
        jobs = self.jobs.read_text(encoding="utf-8").split()
        self.assertTrue(jobs and set(jobs) == {"tool"}, jobs)  # a compress run: its hooks print no index
        self.assertIn("[applied]", self.echo("catalog", "hint", "list", "--all"))
        self.assertEqual(json.loads(self.text(rel=KEYS))["keys"], ["money", "cents"])  # the set made a keys task
        self.assertEqual([(t["type"], t["status"]) for t in self.tasks()], [("compress", "done"), ("keys", "done")])

    def resumed_answer(self, tid, original, reply):
        """Continue a limited session, with the original input on the previous run only."""
        loop = module("runner.loop")
        api = self.p.api("runner")
        with loop.Store(api, scoped=False) as store:
            runner = loop.Runner(api, store, api.settings, out=io.StringIO())
            log = runner.logs / f"prior-{tid}.log"
            log.with_suffix(".prompt.md").write_text(original, encoding="utf-8")
            prior = {"log": str(log), "session": "a" * 32, "backend": "stand", "model": "text", "cwd": str(self.tmp)}
            with mock.patch.object(loop.client, "start") as start:
                start.return_value.pid = 123
                runner.start(store.get(tid), {"model_tag": "text"}, {"job": "tool", "tools": False}, "continue", prior)
            active, = runner.active.values()
            self.assertEqual(active.job["message"], "continue")
            self.assertEqual(Path(active.job["prompt_file"]).read_text(encoding="utf-8"), original)
            result = dict(prior, instance="stand", outcome="done", code=0, reply=reply, log=active.job["log"])
            active.output.write_text(json.dumps(result) + "\n", encoding="utf-8")
            runner.finished(active, 0)
            runner.admit_finishes()  # a finish starts pending: the loop's admission starts it
            runner.drain()
        self.assertEqual(self.task(tid)["status"], "done")

    def test_resumed_compress_and_keys_apply_only_to_their_original_text(self):
        self.set_in(self.p.root, "First text. Extra.")
        tid = self.of_type("compress")[0]["id"]
        self.resumed_answer(tid, self.prepare(tid), "<<<TEXT\nfirst text\nTEXT>>>")
        self.assertIn("first text", self.text())
        key_id = self.of_type("keys")[0]["id"]
        self.resumed_answer(key_id, self.prepare(key_id), "<<<KEYS\nfirst\nKEYS>>>")
        saved = self.text(rel=KEYS)
        self.assertEqual(json.loads(saved)["keys"], ["first"])

        self.set_in(self.p.root, "Second text. Extra.")
        tid = next(t["id"] for t in self.of_type("compress") if t["status"] == "open")
        original = self.prepare(tid)
        self.set_in(self.p.root, "Third text. Extra.")
        self.resumed_answer(tid, original, "<<<TEXT\nsecond text\nTEXT>>>")
        self.assertIn("Third text. Extra.", self.text())

        third = next(t["id"] for t in self.of_type("compress") if t["status"] == "open")
        self.compressed(third, "third text")
        keys = next(t["id"] for t in self.of_type("keys") if t["status"] == "open")
        original = self.prepare(keys)
        self.set_in(self.p.root, "Fourth text.")
        self.resumed_answer(keys, original, "<<<KEYS\nstale\nKEYS>>>")
        self.assertNotIn("stale", self.text(rel=KEYS))

    def test_a_set_in_a_slot_is_compressed_in_the_slot_never_in_main(self):
        """The runner runs the steps in its own checkout: they move to the slot the text is in."""
        slot = self.slot()
        self.reserve("rA")
        self.set_in(slot, "Slot text about money. Not float.")
        self.assertIn("Not float", self.text(slot))  # raw until the runner runs
        self.run_once()
        self.assertIn("slot text about money\n", self.text(slot))
        self.assertNotIn("Not float", self.text(slot))
        self.assertEqual(self.text(), "")  # the runner's own checkout is never written
        self.assertEqual(self.p.git("status", "--porcelain"), "")
        self.assertTrue((slot / KEYS).exists())  # its keys are the slot's too
        self.assertFalse((self.p.root / KEYS).exists())
        self.assertEqual([(t["type"], t["status"]) for t in self.tasks()], [("compress", "done"), ("keys", "done")])

    # --- sets and hints ---

    def test_a_set_is_compressed_then_keyed(self):
        self.echo("catalog", "set", "billing", "Amounts are int cents. Never float.", "--tag", "rules")
        [t] = self.tasks()
        self.assertEqual(t["fields"], {"area": "billing", "tag": "rules", "worktree": str(self.p.root.resolve()),
                                       "file": KNOWLEDGE, "agent_tags": [], "model_tag": "text"})
        self.compressed(t["id"], "amounts are int cents")
        self.assertEqual(self.task(t["id"])["status"], "done")
        self.assertIn("amounts are int cents\n", self.text())
        self.assertNotIn("Never float", self.text())
        [k] = self.of_type("keys")  # the compressed set is keyed, never compressed again
        self.assertEqual(len(self.of_type("compress")), 1)
        self.finish(k["id"], "<<<KEYS\nmoney\ncents\nKEYS>>>\n")
        self.assertEqual(self.task(k["id"])["status"], "done")
        self.assertEqual(self.section(k["id"], "result"), "money, cents")
        self.assertEqual(json.loads(self.text(rel=KEYS))["keys"], ["money", "cents"])
        self.assertIn("money", self.echo("catalog", "search", "money", "--no-count"))

    def test_sets_before_the_runner_make_one_task_of_the_last_text(self):
        self.echo("catalog", "set", "billing", "First text. X.", "--tag", "rules")
        self.echo("catalog", "set", "billing", "Second text. Y.", "--tag", "rules")
        [t] = self.tasks()
        self.assertTrue(self.prepare(t["id"]).endswith("\n\n---\n\nSecond text. Y."))

    def test_a_text_changed_after_prepare_is_left_to_its_own_task(self):
        self.echo("catalog", "set", "billing", "First text. X.", "--tag", "rules")
        [t] = self.tasks()
        given = self.prepare(t["id"])
        self.echo("catalog", "set", "billing", "Second text. Y.", "--tag", "rules")  # a new task: the first is in work
        self.finish(t["id"], "<<<TEXT\nfirst text\nTEXT>>>\n", given)
        self.assertEqual(self.task(t["id"])["status"], "done")
        self.assertIn("Second text. Y.", self.text())
        self.assertEqual([x["status"] for x in self.of_type("compress")], ["done", "open"])

    def test_an_accepted_hint_joins_the_text_there(self):
        self.echo("catalog", "set", "billing", "Old rule here. More.", "--tag", "rules")
        self.compressed(self.tasks()[0]["id"], "old rule here")
        hid = self.echo("catalog", "hint", "add", "--area", "billing", "New rule.")
        tid = self.echo("compress", "hint", hid, "--area", "billing", "--tag", "rules")
        self.assertEqual(self.section(tid, "description"), "old rule here\nNew rule.")
        self.compressed(tid, "old rule here; new rule")
        self.assertIn("old rule here; new rule\n", self.text())
        self.assertIn("[applied]", self.echo("catalog", "hint", "list", "--all"))

    def test_no_answer_blocks_and_the_hint_stays_open(self):
        hid = self.echo("catalog", "hint", "add", "--area", "billing", "Amounts are int cents.")
        tid = self.echo("compress", "hint", hid, "--area", "billing")
        self.finish(tid, "sorry\n")
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("no <<<TEXT block", self.reason(tid))
        self.assertIn(hid, self.echo("catalog", "hint", "list"))
        self.assertFalse((self.p.root / "_echo/local/knowledge/billing").exists())

    def test_an_empty_answer_block_is_said_as_empty(self):
        hid = self.echo("catalog", "hint", "add", "--area", "billing", "Amounts are int cents.")
        tid = self.echo("compress", "hint", hid, "--area", "billing")
        self.finish(tid, "<<<TEXT\nTEXT>>>\n")
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("empty <<<TEXT block", self.reason(tid))
        self.assertIn(hid, self.echo("catalog", "hint", "list"))

    def test_a_gone_knowledge_file_is_refused_before_the_model(self):
        self.echo("catalog", "set", "billing", "Amounts are int cents. Never float.", "--tag", "rules")
        [t] = self.tasks()
        (self.p.root / KNOWLEDGE).unlink()
        self.run_once()  # the runner takes the refusal: blocked, the model never asked
        self.assertEqual(self.task(t["id"])["status"], "blocked")
        self.assertIn("nothing to compress", self.reason(t["id"]))
        self.assertIn(KNOWLEDGE, self.reason(t["id"]))
        self.assertFalse(self.jobs.exists())

    def test_an_empty_text_to_compress_is_refused_before_the_model(self):
        tid = self.echo("compress", "add", "   ")
        self.assertIn("description is empty", self.prepare(tid, block=True))

    def test_a_later_set_of_the_section_drops_the_earlier_compression(self):
        """A section set into one file, then (that file removed) into another: the first compression is stale."""
        self.echo("catalog", "set", "billing", "First text. X.", "--tag", "rules")
        [first] = self.tasks()
        (self.p.root / KNOWLEDGE).unlink()
        self.echo("catalog", "set", "billing", "Second text. Y.", "--tag", "rules", "--file", "billing.md")
        old, new = self.of_type("compress")
        self.assertEqual((old["id"], old["status"]), (first["id"], "dropped"))
        self.assertEqual((new["status"], new["fields"]["file"]), ("open", "_echo/local/knowledge/billing.md"))
        self.assertTrue(self.prepare(new["id"]).endswith("\n\n---\n\nSecond text. Y."))

    def test_a_hint_is_refused_for_an_unknown_area_or_a_missing_hint(self):
        hid = self.echo("catalog", "hint", "add", "--area", "billing", "x")
        self.assertIn("unknown area", self.echo("compress", "hint", hid, "--area", "nope", ok=False))
        self.assertIn("no record", self.echo("compress", "hint", "nohint", "--area", "billing", ok=False))
        self.assertEqual(self.tasks(), [])

    # --- add ---

    def test_add_with_then_runs_its_commands_and_its_set_is_not_compressed_again(self):
        then = json.dumps(["catalog", "set", "--tag", "rules", "--", "billing", "{text}"])
        tid = self.echo("compress", "add", "Some long text. Rest.", "--then", then)
        self.compressed(tid, "some long text")
        self.assertEqual(self.task(tid)["status"], "done")
        self.assertEqual(self.section(tid, "result"), "some long text")
        self.assertIn("some long text\n", self.text())
        self.assertEqual([t["type"] for t in self.tasks()], ["compress", "keys"])

    def test_add_without_then_only_keeps_the_result(self):
        tid = self.echo("compress", "add", "Just this. Not that.")
        self.compressed(tid, "just this")
        self.assertEqual(self.section(tid, "result"), "just this")
        self.assertEqual(len(self.tasks()), 1)

    def test_a_failed_then_blocks(self):
        tid = self.echo("compress", "add", "Text.", "--then", json.dumps(["catalog", "set", "--", "nowhere", "{text}"]))
        self.compressed(tid, "text")
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("unknown area", self.reason(tid))

    def test_then_takes_commands_as_lists_of_strings(self):
        self.assertIn("then:", self.echo("compress", "add", "Text.", "--then", '"catalog"', ok=False))
        self.assertIn("JSON", self.echo("compress", "add", "Text.", "--then", "[", ok=False))
        self.assertEqual(self.tasks(), [])

    # --- slots ---

    def test_a_slot_given_to_another_task_blocks_the_task_it_queued(self):
        """The model runs while the slot goes to another task: A's text never lands in B's knowledge."""
        slot = self.slot()
        self.reserve("rA")
        self.set_in(slot, "First text. Alpha.")
        [t] = self.tasks()
        self.assertEqual((t["fields"]["worktree"], t["fields"]["reservation"]), (str(slot.resolve()), "rA"))
        given = self.prepare(t["id"])
        self.reserve("rB", "200")
        self.set_in(slot, "Second text. Beta.")
        self.finish(t["id"], "<<<TEXT\nfirst text\nTEXT>>>\n", given)
        self.assertEqual(self.task(t["id"])["status"], "blocked")
        self.assertIn("slot 1 holds another reservation", self.reason(t["id"]))
        self.assertIn("Requeue", self.reason(t["id"]))
        self.assertIn("Second text. Beta.", self.text(slot))
        self.assertEqual(self.text(), "")

    def test_a_result_only_task_is_not_bound_to_a_slot(self):
        slot = self.slot()
        self.reserve("rA")
        tid = self.echo("compress", "add", "Only text. Here.", where=slot)
        self.assertNotIn("reservation", self.task(tid)["fields"])
        self.reserve("rB", "200")
        self.compressed(tid, "only text")
        self.assertEqual(self.task(tid)["status"], "done")

    def test_an_unreadable_reservation_blocks_the_task(self):
        slot = self.slot()
        self.reserve("rA")
        self.set_in(slot, "Text here. Alpha.")
        [t] = self.tasks()
        self.holder().holder.write_text("", encoding="utf-8")  # damaged: it authorizes nothing
        self.assertIn("cannot be read", self.prepare(t["id"], block=True))
        self.finish(t["id"], "<<<TEXT\ntext here\nTEXT>>>\n", given="")
        self.assertEqual(self.task(t["id"])["status"], "blocked")
        self.assertIn("release --slot", self.reason(t["id"]))
        self.assertIn("Text here. Alpha.", self.text(slot))

    def test_a_file_job_in_a_free_slot_is_refused(self):
        slot = self.slot()  # nobody reserved it
        r = self.p.run("catalog", "set", "billing", "Text. Alpha.", "--tag", "rules", cwd=slot)
        self.assertEqual(r.returncode, 0, r.stderr)  # the set stands; nothing is queued, and it says so
        self.assertIn("slot 1 is free", r.stderr)
        self.assertEqual(self.tasks(), [])
        tid = self.echo("compress", "add", "Only text. Here.", where=slot)  # a result needs no slot
        self.assertEqual([t["id"] for t in self.tasks()], [int(tid)])

    def test_a_reservation_on_an_ordinary_checkout_or_a_gone_one_blocks(self):
        plain = self.tmp / "plain"
        self.p.git("worktree", "add", "-q", "-b", "plain", str(plain))
        (plain / KNOWLEDGE).parent.mkdir(parents=True)
        (plain / KNOWLEDGE).write_text("billing\n\n## rules\nPlain text. Beta.\n", encoding="utf-8")
        for where, why in ((plain, "ordinary checkout"), (self.tmp / "gone", "is gone")):
            tid = self.echo("tasks", "add", "compress knowledge", "--type", "compress", "--field", "area=billing",
                            "--field", "tag=rules", "--field", f"file={KNOWLEDGE}", "--field",
                            f"worktree={json.dumps(str(where))}", "--field", "reservation=r-old")
            self.echo("tasks", "release", tid)
            self.echo("tasks", "move", tid, "work")
            self.finish(tid, "<<<TEXT\nplain text\nTEXT>>>\n", given="")
            self.assertEqual(self.task(tid)["status"], "blocked")
            self.assertIn(why, self.reason(tid))
        self.assertEqual(self.text(plain), "billing\n\n## rules\nPlain text. Beta.\n")

    def test_a_hint_waits_for_the_slot_guard(self):
        """The hint reads and queues under the guard: it waits for another holder instead of losing the job."""
        slot = self.slot()
        self.reserve("rA")
        hid = self.echo("catalog", "hint", "add", "--area", "billing", "Hint text.", where=slot)
        with self.holder().locked():
            p = subprocess.Popen([sys.executable, "_echo/client/echo.py", "compress", "hint", hid, "--area", "billing"],
                                 cwd=slot, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 encoding="utf-8", env=self.p.env())
            time.sleep(0.5)
            self.assertIsNone(p.poll())  # waiting for the guard, not refusing the hint
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err)
        self.assertEqual(self.task(out.strip())["fields"]["reservation"], "rA")

    def test_the_finish_holds_the_slot_guard_across_its_writes(self):
        """A release (or another writer) cannot take the slot between the check and the last write."""
        slot = self.slot()
        self.reserve("rA")
        paused, go = self.tmp / "paused", self.tmp / "go"
        tid = self.echo("compress", "add", "Some long text. Rest.", where=slot,
                        *[a for cmd in (["local", "pause", str(paused), str(go)],
                                        ["catalog", "set", "--tag", "rules", "--", "billing", "{text}"])
                          for a in ("--then", json.dumps(cmd))])
        log = self.tmp / "run.log"
        log.with_suffix(".reply").write_text("<<<TEXT\nsome long text\nTEXT>>>\n", encoding="utf-8")
        self.echo("tasks", "move", tid, "work")
        finish = subprocess.Popen([sys.executable, "_echo/client/echo.py", "compress", "step", "finish"],
                                  cwd=self.p.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding="utf-8", env=self.p.env())
        finish.stdin.write(json.dumps({"task": self.task(tid), "run": {"log": str(log)}}))
        finish.stdin.close()
        finish.stdin = None
        try:
            end = time.time() + 60
            while not paused.exists():
                if finish.poll() is not None:
                    self.fail(f"finish exited before taking the guard: {finish.communicate()}")
                self.assertLess(time.time(), end, "the finish never ran its commands")
                time.sleep(0.05)
            with self.assertRaises(echo_api.Busy):
                with self.holder().locked(wait=0):
                    pass
        finally:
            go.write_text("", encoding="utf-8")
            _, err = finish.communicate(timeout=60)
        self.assertEqual(finish.returncode, 0, err)
        self.assertEqual(self.task(tid)["status"], "done")
        self.assertIn("some long text\n", self.text(slot))
