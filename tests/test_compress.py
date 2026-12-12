import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from echo_lib import slots as slotstate
from echo_lib.install import install
from tests.helpers import git, older_core, tags

SOURCE = Path(__file__).resolve().parent.parent

# A stand-in model (backend `script`): answers the compress and keys prompts from what it is given.
FAKE_MODEL = """import os, sys
sys.stdin.reconfigure(encoding="utf-8")
prompt = sys.stdin.read()
silent = os.path.exists(os.environ["MODEL_SILENT"])
with open(os.environ["MODEL_JOBS"], "a", encoding="utf-8") as f:  # what the agent's hooks would see
    f.write(os.environ["ECHO_AGENT_JOB"] + "\\n")
text = prompt.split("\\n\\n---\\n\\n", 1)[1]
if silent:
    print("sorry")
elif "<<<KEYS" in prompt:
    print("<<<KEYS\\nmoney\\ncents\\nKEYS>>>")
else:
    out = text.split(".")[0].lower() if text.isascii() else "amounts = int cents; !float"  # it translates
    print("<<<TEXT\\n" + out + "\\nTEXT>>>")
"""


@tags("disk-mid")
class CompressTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q", "-b", "main")
        install(SOURCE, self.repo, ["compress"])
        model = self.tmp / "model.py"
        model.write_text(FAKE_MODEL, encoding="utf-8")
        self.silent = self.tmp / "silent"
        self.jobs = self.tmp / "jobs"
        self.model = model
        self.config()
        self.echo("area", "add", "billing", "Billing.")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--no-verify", "-m", "start")  # a hint keeps HEAD

    def config(self, compress=True) -> None:
        """The runner needs the tiers; compress names its own model, or (compress=False) uses the tier junior."""
        tiers = {t: {"agent": "script", "model": str(self.model)} for t in ("junior", "middle", "senior")}
        (self.repo / "_echo/config.json").write_text(json.dumps({
            "tiers": tiers, "runner": {"poll_seconds": 0.2},
            **({"compress": {"agent": "script", "model": str(self.model)}} if compress else {})}), encoding="utf-8")

    def echo(self, *args, ok=True) -> str:
        env = {**os.environ, "MODEL_SILENT": str(self.silent), "MODEL_JOBS": str(self.jobs)}
        for k in ("ECHO_ROOT", "ECHO_TASK_SCOPE"):
            env.pop(k, None)
        r = subprocess.run([sys.executable, "_echo/echo.py", *args], cwd=self.repo, capture_output=True, text=True,
                           encoding="utf-8", env=env, timeout=120)
        self.assertEqual(r.returncode == 0, ok, f"{args}: {r.stdout}{r.stderr}")
        return r.stdout.strip()

    def tasks(self) -> list[dict]:
        return json.loads(self.echo("run", "tasks", "list", "--json"))

    def task(self, tid) -> dict:
        return json.loads(self.echo("run", "tasks", "show", str(tid), "--json"))

    def run_once(self) -> None:
        self.echo("run", "runner", "start", "--once")

    def knowledge(self) -> str:
        d = self.repo / "_echo/knowledge/billing"
        return "".join(p.read_text(encoding="utf-8") for p in sorted(d.glob("*.md"))) if d.is_dir() else ""

    def slot(self, branch: str) -> Path:
        """A slot as slots.py makes it: <repo>.slots/1, a linked worktree of this repo."""
        slot = self.tmp / "repo.slots" / "1"
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(slot))
        return slot

    def holder(self, slot: Path) -> Path:
        """Where slots.py keeps who holds the slot: <git-common-dir>/echo-slots/<n>.json."""
        return self.repo / ".git" / "echo-slots" / f"{slot.name}.json"

    def reserve(self, slot: Path, task: str, branch: str, when: str, rid: str | None = None) -> None:
        """What a current `run slots reserve` leaves: the slot's lock file with a fresh opaque id and the guard
        capability, the reservation compress binds a task to."""
        self.holder(slot).parent.mkdir(parents=True, exist_ok=True)
        self.holder(slot).write_text(json.dumps({
            "guard": 1, "id": rid or f"r{task}-{when}", "task": task, "branch": branch, "base": "main", "time": when}),
            encoding="utf-8")

    def release(self, slot: Path) -> None:
        """What `run slots release` does to a slot: the lock goes, the worktree is detached."""
        self.holder(slot).unlink()
        git(slot, "switch", "-q", "--detach")

    def echo_from(self, where: Path, *args: str) -> str:
        env = {**os.environ, "MODEL_SILENT": str(self.silent), "MODEL_JOBS": str(self.jobs),
               "ECHO_ROOT": str(self.repo)}  # as the runner starts a slot's agent: the main checkout's ECHO_ROOT
        r = subprocess.run([sys.executable, "_echo/echo.py", *args], cwd=where, capture_output=True, text=True,
                           encoding="utf-8", env=env, timeout=120)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stdout}{r.stderr}")
        return r.stdout.strip()

    def echo_root(self, root: Path, *args: str) -> str:
        """Echo for `root`, started in it: the explicit --root a nested project needs."""
        env = {**os.environ, "MODEL_SILENT": str(self.silent), "MODEL_JOBS": str(self.jobs)}
        r = subprocess.run([sys.executable, "_echo/echo.py", "--root", str(root), *args], cwd=root,
                           capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stdout}{r.stderr}")
        return r.stdout.strip()

    def compress_script(self, step: str, payload: dict, env: dict | None = None) -> subprocess.CompletedProcess:
        """The runner's call of a compress task's type script."""
        return subprocess.run([sys.executable, "_echo/scripts/compress.py", step], cwd=self.repo,
                              input=json.dumps(payload, ensure_ascii=False), capture_output=True, text=True,
                              encoding="utf-8", timeout=120, env={**os.environ, **(env or {})})

    def reason(self, tid) -> str:
        events = json.loads(self.echo("run", "tasks", "log", str(tid), "--json"))
        return next(e["reason"] for e in events if e["event"] == "moved" and e.get("new") == "blocked")

    def test_accepted_hint_is_compressed_set_and_applied(self):
        hid = self.echo("hint", "add", "--area", "billing", "Короче, суммы в INT CENTS. Не float, пожалуйста.")
        self.echo("run", "compress", "hint", hid, "--area", "billing", "--tag", "code")
        self.assertEqual(self.knowledge(), "")  # nothing is set until the runner did it
        self.run_once()
        self.assertIn("amounts = int cents; !float\n", self.knowledge())
        jobs = self.jobs.read_text(encoding="utf-8").split()
        self.assertTrue(jobs and set(jobs) == {"tool"}, jobs)  # a compress run: its hooks print no index
        self.assertIn("applied", self.echo("hint", "list", "--all"))
        keys = json.loads((self.repo / "_echo/search/billing/code.json").read_text(encoding="utf-8"))
        self.assertEqual(keys["keys"], ["money", "cents"])  # the set made a keys task
        self.assertEqual([(t["type"], t["status"]) for t in self.tasks()], [("compress", "done"), ("keys", "done")])

    def test_without_its_own_model_compress_uses_the_tier_junior(self):
        self.config(compress=False)
        self.echo("set", "billing", "Amounts are int cents. Never float.", "--tag", "code")
        self.run_once()
        self.assertIn("amounts are int cents\n", self.knowledge())
        self.assertEqual([(t["type"], t["status"]) for t in self.tasks()], [("compress", "done"), ("keys", "done")])
        self.assertNotIn("tier", self.tasks()[0]["fields"])  # the type brings its model: no tier on the task

    def test_accepted_hint_joins_the_text_there(self):
        self.echo("set", "billing", "Old rule here. More.")
        self.run_once()  # its compress and keys tasks
        hid = self.echo("hint", "add", "--area", "billing", "New rule.")
        tid = self.echo("run", "compress", "hint", hid, "--area", "billing")
        self.assertEqual(next(s["text"] for s in self.task(tid)["sections"] if s["name"] == "description"),
                         "old rule here\nNew rule.")

    def test_set_knowledge_is_compressed_then_keyed(self):
        self.echo("set", "billing", "Amounts are int cents. Never float.", "--tag", "code")
        self.assertIn("Amounts are int cents. Never float.", self.knowledge())  # raw until the runner runs
        self.run_once()
        self.assertIn("amounts are int cents\n", self.knowledge())
        self.assertNotIn("Never float", self.knowledge())
        self.assertEqual([(t["type"], t["status"]) for t in self.tasks()], [("compress", "done"), ("keys", "done")])
        keys = json.loads((self.repo / "_echo/search/billing/code.json").read_text(encoding="utf-8"))
        self.assertEqual(keys["keys"], ["money", "cents"])

    def test_sets_before_the_runner_make_one_compress_task_of_the_last_text(self):
        self.echo("set", "billing", "First text. X.")
        self.echo("set", "billing", "Second text. Y.")
        self.assertEqual([t["type"] for t in self.tasks()], ["compress"])
        self.run_once()
        self.assertIn("second text", self.knowledge())

    def test_set_through_then_is_not_compressed_again(self):
        self.echo("run", "compress", "add", "Some long text. Rest.", "--then", json.dumps(["set", "billing", "{text}"]))
        self.run_once()
        self.assertEqual([t["type"] for t in self.tasks()], ["compress", "keys"])

    def test_set_in_a_slot_compresses_the_slot_and_never_lands_in_main(self):
        """A `set` in a slot queues a task the runner starts in the main checkout: it must compress the slot's file."""
        slot = self.tmp / "slot"
        git(self.repo, "worktree", "add", "-q", "-b", "task/slot", str(slot))
        env = {**os.environ, "MODEL_SILENT": str(self.silent), "MODEL_JOBS": str(self.jobs),
               "ECHO_ROOT": str(self.repo)}  # a slot's agent runs with the runner's ECHO_ROOT of the main checkout
        r = subprocess.run([sys.executable, "_echo/echo.py", "set", "billing", "Slot text about money. Not float.",
                            "--tag", "code"], cwd=slot, capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        slot_file = slot / "_echo/knowledge/billing/code.md"
        self.assertIn("Slot text about money", slot_file.read_text(encoding="utf-8"))  # raw until the runner runs
        self.run_once()  # the runner runs in the main checkout
        text = slot_file.read_text(encoding="utf-8")
        self.assertIn("slot text about money", text)  # compressed where the change was, not in the runner's checkout
        self.assertNotIn("Not float", text)
        self.assertFalse((self.repo / "_echo/knowledge/billing/code.md").exists())
        status = subprocess.run(["git", "-C", str(self.repo), "status", "--porcelain", "--", "_echo/knowledge"],
                                capture_output=True, text=True, encoding="utf-8").stdout
        self.assertEqual(status, "")  # the main checkout is left clean
        self.assertTrue((slot / "_echo/search/billing/code.json").exists())  # its keys are the slot's too
        self.assertEqual([(t["type"], t["status"]) for t in self.tasks()], [("compress", "done"), ("keys", "done")])

    def test_a_slot_given_to_another_task_blocks_the_task_it_queued(self):
        """A set queued in slot A, A released and given to B with the same text: A's task is stale, B's runs."""
        slot = self.slot("task/a")
        self.reserve(slot, "100", "task/a", "2026-12-12T00:00:01+00:00")
        self.echo_from(slot, "set", "billing", "Same text. First.", "--tag", "code")
        self.release(slot)
        git(slot, "switch", "-q", "-c", "task/b")
        self.reserve(slot, "200", "task/b", "2026-12-12T00:00:02+00:00")
        self.echo_from(slot, "set", "billing", "Same text. First.", "--tag", "code")
        self.assertEqual([t["type"] for t in self.tasks()].count("compress"), 2)  # the reservation is in the dedup
        self.run_once()
        compress = [t for t in self.tasks() if t["type"] == "compress"]
        blocked = next(t for t in compress if t["status"] == "blocked")
        self.assertEqual(sorted(t["status"] for t in compress), ["blocked", "done"])
        self.assertIn("slot 1", self.reason(blocked["id"]))
        self.assertIn("Requeue", self.reason(blocked["id"]))
        self.assertIn("same text\n", (slot / "_echo/knowledge/billing/code.md").read_text(encoding="utf-8"))
        self.assertEqual(self.knowledge(), "")  # the runner's own checkout is never written

    def test_a_slot_reused_between_prepare_and_finish_blocks_the_write(self):
        """The model runs while the slot goes to another task: the finish must not write A's text into B's knowledge."""
        slot = self.slot("task/a")
        self.reserve(slot, "100", "task/a", "2026-12-12T00:00:01+00:00")
        self.echo_from(slot, "set", "billing", "First text. Alpha.", "--tag", "code")
        tid = next(t["id"] for t in self.tasks() if t["type"] == "compress")
        prepared = self.compress_script("prepare", {"task": self.task(tid)})
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        self.release(slot)
        git(slot, "switch", "-q", "-c", "task/b")
        self.reserve(slot, "200", "task/b", "2026-12-12T00:00:02+00:00")
        self.echo_from(slot, "set", "billing", "Second text. Beta.", "--tag", "code")
        log = self.tmp / "run.log"
        log.write_text("<<<TEXT\nfirst text\nTEXT>>>\n", encoding="utf-8")
        self.compress_script("finish", {"task": self.task(tid), "run": {"log": str(log)}})
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("slot 1", self.reason(tid))
        text = (slot / "_echo/knowledge/billing/code.md").read_text(encoding="utf-8")
        self.assertIn("Second text. Beta.", text)
        self.assertNotIn("first text", text)  # A's write never lands in B's knowledge
        self.assertEqual(self.knowledge(), "")

    def test_a_file_writing_task_from_an_older_compress_is_blocked(self):
        """A job queued by compress 9 has no worktree: falling back to the runner's cwd would overwrite its checkout."""
        (self.repo / "_echo/knowledge/billing").mkdir(parents=True)
        current = self.repo / "_echo/knowledge/billing/code.md"
        current.write_text("billing\n\n## code\nCurrent text. Beta.\n", encoding="utf-8")
        tid = self.echo("run", "tasks", "add", "compress knowledge: billing / code", "--type", "compress",
                        "--body", "Old text. Alpha.", "--field", "area=billing", "--field", 'tag="code"',
                        "--field", 'file="_echo/knowledge/billing/code.md"')
        self.echo("run", "tasks", "release", tid)
        self.run_once()
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("older compress", self.reason(tid))
        self.assertIn("Requeue", self.reason(tid))
        self.assertEqual(current.read_text(encoding="utf-8"), "billing\n\n## code\nCurrent text. Beta.\n")

    def test_a_nested_root_compresses_the_child_not_its_parent_repo(self):
        """`--root child` inside the repo: the catalog's compress/keys follow-ups stay in the child."""
        child = self.repo / "child"
        shutil.copytree(self.repo / "_echo", child / "_echo")
        self.echo_root(child, "set", "billing", "Child text. Alpha.", "--tag", "code")
        self.run_once()
        self.assertIn("child text\n", (child / "_echo/knowledge/billing/code.md").read_text(encoding="utf-8"))
        self.assertTrue((child / "_echo/search/billing/code.json").exists())  # the keys follow-up is the child's
        self.assertEqual(self.knowledge(), "")  # the parent's knowledge is untouched
        self.assertFalse((self.repo / "_echo/search/billing/code.json").exists())

    def test_a_result_only_task_is_not_bound_to_a_reassigned_slot(self):
        """`compress add` without `then` only keeps its result: a reassigned slot must not block it."""
        slot = self.slot("task/a")
        self.reserve(slot, "100", "task/a", "2026-12-12T00:00:01+00:00", rid="rA")
        tid = self.echo_from(slot, "run", "compress", "add", "Only text. Here.")
        self.assertNotIn("reservation", self.task(tid)["fields"])  # a result-only task needs no checkout
        self.release(slot)
        git(slot, "switch", "-q", "-c", "task/b")
        self.reserve(slot, "200", "task/b", "2026-12-12T00:00:02+00:00", rid="rB")
        self.run_once()
        t = self.task(tid)
        self.assertEqual(t["status"], "done")
        self.assertEqual(next(s["text"] for s in t["sections"] if s["name"] == "result"), "only text")

    def test_an_unreadable_holder_blocks_the_task(self):
        """A holder caught mid-write (or damaged) authorizes nothing: the task blocks instead of reading the slot."""
        slot = self.slot("task/a")
        self.reserve(slot, "100", "task/a", "2026-12-12T00:00:01+00:00", rid="rA")
        self.echo_from(slot, "set", "billing", "Text here. Alpha.", "--tag", "code")
        tid = next(t["id"] for t in self.tasks() if t["type"] == "compress")
        self.holder(slot).write_text("", encoding="utf-8")  # the empty window of an older reserve
        self.run_once()
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("cannot be read", self.reason(tid))
        self.assertIn("release --slot", self.reason(tid))
        self.assertEqual(self.knowledge(), "")

    def test_a_reservation_on_an_ordinary_checkout_is_blocked(self):
        """A path that was a slot and is an ordinary checkout now cannot host the reservation the task carries."""
        plain = self.repo / "plain"
        (plain / "_echo/knowledge/billing").mkdir(parents=True)
        current = plain / "_echo/knowledge/billing/code.md"
        current.write_text("billing\n\n## code\nPlain text. Beta.\n", encoding="utf-8")
        tid = self.echo("run", "tasks", "add", "compress knowledge: billing / code", "--type", "compress",
                        "--field", "area=billing", "--field", 'tag="code"',
                        "--field", 'file="_echo/knowledge/billing/code.md"',
                        "--field", f"worktree={json.dumps(str(plain))}", "--field", 'reservation="r-old"')
        self.echo("run", "tasks", "release", tid)
        self.run_once()
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("ordinary checkout", self.reason(tid))
        self.assertEqual(current.read_text(encoding="utf-8"), "billing\n\n## code\nPlain text. Beta.\n")

    def install_slots(self) -> Path:
        """The real slots bundle, and a real reservation of slot 1 (guard and id included)."""
        install(SOURCE, self.repo, ["slots"])
        self.echo("run", "slots", "reserve", "taskA")
        return self.tmp / "repo.slots" / "1"

    def echo_root(self, root: Path, *args: str) -> str:
        """Echo for `root`, started in it: the explicit --root a nested project needs."""
        env = {**os.environ, "MODEL_SILENT": str(self.silent), "MODEL_JOBS": str(self.jobs)}
        r = subprocess.run([sys.executable, "_echo/echo.py", "--root", str(root), *args], cwd=root,
                           capture_output=True, text=True, encoding="utf-8", env=env, timeout=120)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stdout}{r.stderr}")
        return r.stdout.strip()

    def blocking_trigger(self, slot: Path, paused: Path, go: Path) -> None:
        """A real project trigger that pauses the writer's own `set` while it holds the slot's guard."""
        (slot / "_echo/scripts/block.py").write_text(
            "import os, sys, time\n"
            "open(sys.argv[1], 'w').write('')\n"
            "end = time.time() + 60\n"
            "while not os.path.exists(sys.argv[2]):\n"
            "    if time.time() > end:\n"
            "        sys.exit(1)\n"
            "    time.sleep(0.05)\n", encoding="utf-8")
        with (slot / "_echo/triggers.txt").open("a", encoding="utf-8") as f:
            f.write(f"echo:knowledge-changed scripts/block.py {paused.as_posix()} {go.as_posix()}\n")

    def wait_for(self, path: Path) -> None:
        end = time.time() + 20
        while not path.exists():
            self.assertLess(time.time(), end, f"{path} never appeared")
            time.sleep(0.02)

    def start_finish(self, payload: dict) -> subprocess.Popen:
        p = subprocess.Popen([sys.executable, "_echo/scripts/compress.py", "finish"], cwd=self.repo,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             encoding="utf-8")
        p.stdin.write(json.dumps(payload, ensure_ascii=False))
        p.stdin.close()
        return p

    def then_task(self, slot: Path) -> str:
        """A compress task whose write is a `set`: the writer the paused-trigger tests watch."""
        return self.echo_from(slot, "run", "compress", "add", "Some long text. Rest.", "--then",
                              json.dumps(["set", "billing", "{text}", "--tag", "code"]))

    def test_a_release_waits_for_the_set_writer(self):
        """The writer holds the slot's guard itself: a release started while its `set` runs cannot detach."""
        slot = self.install_slots()
        tid = self.then_task(slot)
        paused, go = self.tmp / "paused", self.tmp / "go"
        self.blocking_trigger(slot, paused, go)
        log = self.tmp / "run.log"
        log.write_text("<<<TEXT\nsome long text\nTEXT>>>\n", encoding="utf-8")
        finish = self.start_finish({"task": self.task(tid), "run": {"log": str(log)}})
        self.wait_for(paused)
        release = subprocess.Popen([sys.executable, "_echo/echo.py", "run", "slots", "release", "--slot", "1",
                                    "--force"], cwd=self.repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8")
        time.sleep(0.4)
        self.assertIsNone(release.poll())  # the set holds the guard: the release cannot detach the slot
        self.assertTrue((self.repo / ".git/echo-slots/1.json").exists())
        self.assertIn("some long text", (slot / "_echo/knowledge/billing/code.md").read_text(encoding="utf-8"))
        go.write_text("", encoding="utf-8")
        self.assertEqual(finish.wait(30), 0)
        self.assertEqual(release.wait(30), 0)
        self.assertFalse((self.repo / ".git/echo-slots/1.json").exists())

    def test_a_killed_finish_leaves_its_writer_holding_the_slot(self):
        """The guard is the writer's, not its launcher's: killing the parent does not free the slot under the child."""
        slot = self.install_slots()
        tid = self.then_task(slot)
        paused, go = self.tmp / "paused", self.tmp / "go"
        self.blocking_trigger(slot, paused, go)
        log = self.tmp / "run.log"
        log.write_text("<<<TEXT\nsome long text\nTEXT>>>\n", encoding="utf-8")
        finish = self.start_finish({"task": self.task(tid), "run": {"log": str(log)}})
        self.wait_for(paused)
        finish.kill()
        finish.communicate()
        self.assertIn("some long text", (slot / "_echo/knowledge/billing/code.md").read_text(encoding="utf-8"))
        release = subprocess.Popen([sys.executable, "_echo/echo.py", "run", "slots", "release", "--slot", "1",
                                    "--force"], cwd=self.repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding="utf-8")
        time.sleep(0.4)
        self.assertIsNone(release.poll())  # the orphaned writer still holds it
        go.write_text("", encoding="utf-8")
        self.assertEqual(release.wait(30), 0)
        self.assertFalse((self.repo / ".git/echo-slots/1.json").exists())

    def test_a_hint_waits_for_the_slot_guard(self):
        """The hint reads and queues under the guard: it waits for another holder instead of losing the follow-up."""
        slot = self.slot("task/a")
        self.reserve(slot, "100", "task/a", "2026-12-12T00:00:01+00:00", rid="rA")
        hid = self.echo_from(slot, "hint", "add", "--area", "billing", "Hint text.")
        with slotstate.slot_of(slot).locked():
            p = subprocess.Popen([sys.executable, "_echo/scripts/compress.py", "hint", hid, "--area", "billing"],
                                 cwd=slot, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                 encoding="utf-8")
            time.sleep(0.4)
            self.assertIsNone(p.poll())  # waiting for the guard, not refusing the hint
        p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0)
        task = next(t for t in self.tasks() if t["type"] == "compress")
        self.assertEqual(task["fields"]["reservation"], "rA")

    def test_a_keys_finish_waits_for_the_slot_guard(self):
        """The keys write is under the guard too: its finish waits for another holder."""
        slot = self.slot("task/a")
        self.reserve(slot, "100", "task/a", "2026-12-12T00:00:01+00:00", rid="rA")
        env = {**os.environ, "ECHO_COMPRESSED": "1"}
        r = subprocess.run([sys.executable, "_echo/scripts/compress.py", "changed", "billing", "code",
                            "_echo/knowledge/billing/code.md"], cwd=slot, capture_output=True, text=True,
                           encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        keys = next(t for t in self.tasks() if t["type"] == "keys")
        prepared = self.compress_script("prepare", {"task": self.task(keys["id"])})
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        log = self.tmp / "keys.log"
        log.write_text("<<<KEYS\nmoney\nKEYS>>>\n", encoding="utf-8")
        log.with_suffix(".prompt.md").write_text(json.loads(prepared.stdout)["input"] + "\n", encoding="utf-8")
        with slotstate.slot_of(slot).locked():
            p = self.start_finish({"task": self.task(keys["id"]), "run": {"log": str(log)}})
            time.sleep(0.4)
            self.assertIsNone(p.poll())
        p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0)
        self.assertTrue((slot / "_echo/search/billing/code.json").exists())

    def test_a_child_of_a_slot_binds_to_its_reservation(self):
        """A project nested in a slot belongs to the slot's reservation: its set is guarded, its task bound."""
        slot = self.slot("task/a")
        self.reserve(slot, "100", "task/a", "2026-12-12T00:00:01+00:00", rid="rA")
        child = slot / "child"
        shutil.copytree(slot / "_echo", child / "_echo")
        tid = self.echo_root(child, "set", "billing", "Child text. Alpha.", "--tag", "code")
        task = next(t for t in self.tasks() if t["type"] == "compress")
        self.assertEqual(task["fields"]["reservation"], "rA")
        self.assertEqual(task["fields"]["worktree"], str(child))
        self.run_once()
        self.assertIn("child text", (child / "_echo/knowledge/billing/code.md").read_text(encoding="utf-8"))
        self.assertTrue((child / "_echo/search/billing/code.json").exists())
        self.assertEqual(self.knowledge(), "")  # the parent checkout is untouched

    def test_a_child_of_a_reused_slot_blocks_the_finish(self):
        """The nested child's write is bound to the reservation, not to the folder the next owner got."""
        slot = self.slot("task/a")
        self.reserve(slot, "100", "task/a", "2026-12-12T00:00:01+00:00", rid="rA")
        child = slot / "child"
        shutil.copytree(slot / "_echo", child / "_echo")
        self.echo_root(child, "set", "billing", "First text. Alpha.", "--tag", "code")
        tid = next(t["id"] for t in self.tasks() if t["type"] == "compress")
        log = self.tmp / "run.log"
        log.write_text("<<<TEXT\nfirst text\nTEXT>>>\n", encoding="utf-8")
        self.release(slot)
        git(slot, "switch", "-q", "-c", "task/b")
        self.reserve(slot, "200", "task/b", "2026-12-12T00:00:02+00:00", rid="rB")
        self.compress_script("finish", {"task": self.task(tid), "run": {"log": str(log)}})
        self.assertEqual(self.task(tid)["status"], "blocked")
        self.assertIn("another reservation", self.reason(tid))
        self.assertIn("First text. Alpha.", (child / "_echo/knowledge/billing/code.md").read_text(encoding="utf-8"))

    def test_a_child_of_a_free_slot_refuses_a_file_job(self):
        """A child inside a free slot is still inside the slot: no reservation, no file job."""
        slot = self.slot("task/a")  # no holder
        child = slot / "child"
        shutil.copytree(slot / "_echo", child / "_echo")
        r = subprocess.run([sys.executable, "_echo/scripts/compress.py", "changed", "billing", "code",
                            "_echo/knowledge/billing/code.md"], cwd=child, capture_output=True, text=True,
                           encoding="utf-8", env={**os.environ})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is free", r.stdout + r.stderr)
        self.assertEqual([t for t in self.tasks() if t["type"] in ("compress", "keys")], [])

    def test_a_holder_from_an_older_slots_is_refused(self):
        """A holder without the guard capability and no new slots to protect it: a file job must not run."""
        slot = self.slot("task/a")
        self.holder(slot).parent.mkdir(parents=True, exist_ok=True)
        self.holder(slot).write_text(json.dumps(
            {"id": "rA", "task": "100", "branch": "task/a", "base": "main", "time": "2026-12-12T00:00:01+00:00"}),
            encoding="utf-8")
        r = subprocess.run([sys.executable, "_echo/scripts/compress.py", "changed", "billing", "code",
                            "_echo/knowledge/billing/code.md"], cwd=slot, capture_output=True, text=True,
                           encoding="utf-8", env={**os.environ})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("older", r.stdout + r.stderr)
        self.assertEqual([t for t in self.tasks() if t["type"] in ("compress", "keys")], [])

    def test_a_file_job_in_a_free_slot_is_refused(self):
        """A file job queued in a slot nobody reserved would run against text no reservation names."""
        slot = self.slot("task/a")  # no holder: free
        r = subprocess.run([sys.executable, "_echo/scripts/compress.py", "changed", "billing", "code",
                            "_echo/knowledge/billing/code.md"], cwd=slot, capture_output=True, text=True,
                           encoding="utf-8", env={**os.environ})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("is free", r.stdout + r.stderr)
        self.assertEqual([t for t in self.tasks() if t["type"] in ("compress", "keys")], [])
        tid = int(self.echo_from(slot, "run", "compress", "add", "Only text. Here."))  # a result needs no slot
        self.assertIn(tid, [t["id"] for t in self.tasks()])

    def test_an_older_core_says_how_to_update_it(self):
        older_core(self.repo)
        r = subprocess.run([sys.executable, "_echo/scripts/compress.py", "add", "Text."], cwd=self.repo,
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("python echo.py install <project>", r.stderr)
        self.assertNotIn("Traceback", r.stdout + r.stderr)

    def test_add_any_text_with_then(self):
        tid = self.echo("run", "compress", "add", "Some long text. Rest.", "--then",
                        json.dumps(["set", "billing", "{text}"]))
        self.run_once()
        t = self.task(tid)
        self.assertEqual(t["status"], "done")
        self.assertEqual(next(s["text"] for s in t["sections"] if s["name"] == "result"), "some long text")
        self.assertIn("some long text", self.knowledge())

    def test_add_without_then_only_keeps_the_result(self):
        tid = self.echo("run", "compress", "add", "Just this. Not that.")
        self.run_once()
        self.assertEqual(next(s["text"] for s in self.task(tid)["sections"] if s["name"] == "result"), "just this")
        self.assertEqual(len(self.tasks()), 1)

    def test_failed_then_blocks(self):
        tid = self.echo("run", "compress", "add", "Text.", "--then", json.dumps(["set", "nowhere", "{text}"]))
        self.run_once()
        self.assertEqual(self.task(tid)["status"], "blocked")

    def test_no_answer_blocks_and_hint_stays_open(self):
        self.silent.write_text("", encoding="utf-8")
        hid = self.echo("hint", "add", "--area", "billing", "Amounts are int cents.")
        self.echo("run", "compress", "hint", hid, "--area", "billing")
        self.run_once()
        self.assertEqual(self.tasks()[0]["status"], "blocked")
        self.assertIn(hid, self.echo("hint", "list"))
        self.assertEqual(self.knowledge(), "")

    def test_hint_refused_for_unknown_area_or_missing_hint(self):
        hid = self.echo("hint", "add", "--area", "billing", "x")
        self.echo("run", "compress", "hint", hid, "--area", "nope", ok=False)
        self.echo("run", "compress", "hint", "nohint", "--area", "billing", ok=False)
        self.assertEqual(self.tasks(), [])


if __name__ == "__main__":
    unittest.main()
