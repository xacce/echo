"""Matt's workflow: a plan becomes a chain of tasks; each task is worked, gets its test wishes, its tests run, goes
to a PR into the chain's branch and through a human check; the slow tests run on the whole chain; the chain's last
task brings the branch to main. Agents never run tests: they build and lint; the tests run here and what fails goes
back to the agent's session.

    python _echo/echo.py run mattflow plan FILE.json      make the chain's draft tasks; prints their ids as JSON
    python _echo/echo.py run mattflow pick TASK ID ...    the tests a work task's agent chose to run instead of the
                                                          project's (when those did not fit the budget)

Plan file: {"name": "login", "title": "Login", "tasks": [{"key": "api", "title": "...", "body": "what to build,
how we know it is done", "test_wishes": "...", "after": ["other key"], "agent": "...", "model": "...",
"priority": 3}], "priority": 1}.
Every task becomes a `work` task, a `tests` task after it and a `human-check` task after that (both with the field
`work`); a task with `after` depends on the human checks of those tasks; a `tests-slow` task depends on every human
check and the last `chain-end` task on it. Branch: chain/<name>.
Priority (an integer from -10 to 10, default 0; the runner takes a higher one more often): "priority" of the plan
is for every task without its own; a task's own is for its work, tests and human-check tasks; the tests-slow and
chain-end tasks take the highest of them all, so an urgent chain does not wait at the finish.

Types (registered in tasks.d/matt-flow.json; the runner calls `mattflow.py prepare|finish` with JSON on stdin):
- work: prepare reserves a slot on task/<id> from the chain's branch (all slots taken: wait) and gives the agent
  the task, the folder and the findings of the chain that matter for it (chosen by a cheap model). finish, when
  the task is done: first the test wishes (a section opening at `done`) go back to the same session; then
  uncommitted changes go back to it.
- tests: no model; `mattflow_tests.py` runs as the agent (backend script) in the work's slot: the tests of the
  work's files (`run tests run --task`, every speed), within the budget (5 min); then the project's tests but slow
  and very-slow (measured; an unmeasured test counts as very-slow outside its task), within the budget too. Every
  test also has the time limit of its measured speed (bundle tests). Red: the failures go into the work task
  (`tests` / `other tests`), the work repeats in its session, this task reopens and runs again when the work is
  done; 99 rounds: blocked. The work's own tests over the budget: red (make them
  faster). The project's tests over the budget are not the agent's fault: it chooses the tests that matter
  (`mattflow pick`, section `pick tests`) and from then on those run instead, within budget_pick (3 min). Green: the PR into the chain's branch (`pr open`, the slot kept; refused:
  back to the work, 5 times: blocked), then done. Without the tests bundle: only the PR.
- human-check: an agent reads the work and writes its opinion (OK or CHANGES and the notes). CHANGES: the notes
  go into the work task as `human check` in a person's words, the work task repeats, the tests and the check
  reopen; at most 3 rounds. Then the work task's PR is merged into the chain's branch and its slot freed. Cache
  TTL 5m (one prompt).
- tests-slow: no model; in a slot on the chain's branch: the chain's tests (but very-slow) and every slow test.
  Failures go to the chain-end task as the section `slow tests`; done either way.
- chain-end: in the same slot the agent makes sure everything works together and fixes what `slow tests` says;
  then the chain's tests run again if it changed anything (red: back to it) and the PR of the chain's branch into
  main. very-slow tests never run here.
- sync (`run tasks chain ID sync`, by hand: in the normal flow a chain meets dev when it is merged): the chain is
  suspended; prepare waits until no step of it runs (session or finish; the runner's status unreadable: it waits
  too), refuses a local chain branch diverged from origin's, then in the folder of the chain's branch (its slot,
  else one reserved, else, all slots taken, a worktree in <project>.sync/ID) the agent merges dev into the chain's
  branch and into the branches of its work tasks still in progress held by a clean folder, resolves the conflicts,
  refreshes the installed echo copy (echo's own repo: `python echo.py install .` + `bundle upgrade`; a consumer's
  chain that carries _echo changes: `bundle upgrade`). Branches with uncommitted changes or no folder are skipped.
  finish: every branch must hold dev, nothing uncommitted or half merged (else back to the agent); the tests of
  each merged branch (`--task` against dev, but very-slow) run; red goes back to it, in a task's branch only tests
  that passed at prepare, before the merge (a task's unfinished work is not the sync's). Green: the branches are pushed,
  each task learns what happened to its branch (section "dev merged" / "dev not merged"), the result lists the
  skipped ones and the tasks' tests red before and after, the slot or worktree it took freed (a dropped sync's: by
  the next prepare that takes a folder), `run tasks chain ROOT synced`: the chain resumes by itself unless it was
  suspended by hand.
Settings: "mattflow" in _echo/config.json: findings_agent (claude), findings_model (haiku), budget (300 seconds),
budget_pick (180 seconds), dev (the branch a sync pulls; default: origin's HEAD, else main).
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import gh_account  # noqa: E402  (bundle pr, through slots)
from gh_account import gh  # noqa: E402

ECHO =HERE.parent / "echo.py"
MAX_ROUNDS = 3
MAX_PR = 5
MAX_TEST_ROUNDS = 99
NEVER = "very-slow"  # tests of this speed run here only as a work task's own tests
TESTS_AGENT = HERE / "mattflow_tests.py"
BUDGET, BUDGET_PICK = 300, 180  # seconds: a tests run over it is killed
OVER = 3  # `tests run` exit code: over the budget
SHORT_TTL = "5m"  # one-prompt tasks: the cache is not read again an hour later
IGNORED = ("_echo/hits.jsonl", "_echo/hits/")  # echo's usage stats: the old file, the branches' files
KEEP = {"ECHO_PR_KEEP_SLOT": "1"}  # the work's slot stays until its human check accepts it


class FlowError(Exception):
    pass


def root() -> Path:
    return Path(os.environ.get("ECHO_ROOT") or HERE.parent.parent)


def echo(*args: str, cwd: Path | None = None, env: dict | None = None, check: bool = True):
    e = {**os.environ, "PYTHONIOENCODING": "utf-8", **(env or {})}
    e.pop("ECHO_TASK_SCOPE", None)
    e.pop("ECHO_ROOT", None)
    where = cwd or root()
    r = subprocess.run([sys.executable, str(where / "_echo" / "echo.py"), "run", *args], cwd=where,
                       capture_output=True, text=True, encoding="utf-8", env=e)
    if check and r.returncode != 0:
        raise FlowError(f"{' '.join(args[:2])}: {(r.stdout + r.stderr).strip()}")
    return r


def tasks(*args: str):
    out = echo("tasks", *args, "--json").stdout
    return json.loads(out) if out.strip() else None


def git(*args: str, cwd: Path, check: bool = True, env: dict | None = None) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, **(env or {})})
    if check and r.returncode != 0:
        raise FlowError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


def config() -> dict:
    p = root() / "_echo" / "config.json"
    return json.loads(p.read_text(encoding="utf-8-sig")).get("mattflow", {}) if p.exists() else {}


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40] or "chain"


def section(task: dict, name: str) -> str:
    return next((s["text"] for s in task["sections"] if s["name"] == name), "")


# --- plan ---

def plan_priority(item: dict, what: str, default: int = 0) -> int:
    """The priority a plan file gives `item` (a task or the plan), `default` when it gives none; refused when it is none."""
    if "priority" not in item:
        return default
    try:
        from tasks_lib.store import priority_problem  # bundle tasks 10 and later: the rule lives there, once
    except ImportError:
        raise FlowError("a plan with a priority needs a newer tasks bundle: `python _echo/echo.py bundle upgrade`")
    problem = priority_problem(item["priority"])
    if problem:
        raise FlowError(f"{what}: {problem}")
    return item["priority"]


def plan(path: Path) -> dict:
    p = json.loads(path.read_text(encoding="utf-8-sig"))
    items = p.get("tasks") or []
    keys = [t["key"] for t in items]
    if len(set(keys)) != len(keys):
        raise FlowError("task keys must be unique")
    for t in items:
        for k in t.get("after", []):
            if k not in keys:
                raise FlowError(f"task {t['key']!r}: unknown `after` key {k!r}")
    default = plan_priority(p, "plan")
    for t in items:
        plan_priority(t, f"task {t['key']!r}")  # refused before anything is made
    order, seen = [], set()

    def visit(k, path=()):
        if k in path:
            raise FlowError(f"`after` makes a cycle: {' -> '.join(path + (k,))}")
        if k in seen:
            return
        for d in next(t for t in items if t["key"] == k).get("after", []):
            visit(d, path + (k,))
        seen.add(k)
        order.append(k)

    for k in keys:
        visit(k)
    name = slug(p.get("name") or p.get("title") or "")
    chain = f"chain/{name}"
    label = f"chain:{name}"
    made: dict[str, dict] = {}
    for k in order:
        t = next(x for x in items if x["key"] == k)
        prio = plan_priority(t, f"task {k!r}", default)
        extra = ["--field", f"priority={prio}"] if prio else []
        args = ["add", t["title"], "--type", "work", "--label", label, "--field", f"chain={chain}", *extra,
                "--body", t.get("body") or t["title"]]
        for d in t.get("after", []):
            args += ["--dep", str(made[d]["check"])]
        for f in ("agent", "model", "effort"):
            if t.get(f):
                args += ["--field", f"{f}={t[f]}"]
        if t.get("fallback"):
            args += ["--field", "fallback=" + json.dumps(t["fallback"])]
        w = tasks(*args)["id"]
        if t.get("test_wishes"):
            tasks("section", str(w), "test wishes", t["test_wishes"], "--opens-at", "done")
        ts = tasks("add", f"Tests: {t['title']}", "--type", "tests", "--label", label, "--field", f"chain={chain}",
                   "--field", f"work={w}", *extra, "--dep", str(w))["id"]
        tasks("field", str(w), "tests", str(ts))
        h = tasks("add", f"Human check: {t['title']}", "--type", "human-check", "--label", label,
                  "--field", f"chain={chain}", "--field", f"work={w}", "--field", f"ttl={SHORT_TTL}",
                  *extra, "--dep", str(ts))["id"]
        made[k] = {"work": w, "tests": ts, "check": h}
    # the slow tests and the chain's end go with the most urgent task of the chain, or the chain waits at the finish
    last = max([plan_priority(t, "", default) for t in items] + ([default] if "priority" in p else []), default=default)
    extra = ["--field", f"priority={last}"] if last else []
    slow_args = ["add", f"Slow tests: {p.get('title') or name}", "--type", "tests-slow", "--label", label,
                 "--field", f"chain={chain}", *extra]
    for m in made.values():
        slow_args += ["--dep", str(m["check"])]
    slow = tasks(*slow_args)["id"]
    end = tasks("add", f"Finish: {p.get('title') or name}", "--type", "chain-end", "--label", label,
                "--field", f"chain={chain}", *extra, "--body", f"Bring {chain} to main.",
                "--dep", str(slow))["id"]
    return {"chain": chain, "slow": slow, "end": end, "tasks": made,
            "release": f"python _echo/echo.py run tasks release {end}"}


# --- git: the chain's branch and the slots ---

def has_origin(cwd: Path) -> bool:
    return "origin" in git("remote", cwd=cwd).split()


def default_branch(cwd: Path) -> str:
    """origin's HEAD branch, else main: what chains are cut from."""
    head = git("symbolic-ref", "--short", "refs/remotes/origin/HEAD", cwd=cwd, check=False)
    return head.split("/", 1)[1] if head else "main"


def ensure_chain(chain: str) -> None:
    """The chain's branch exists (on origin when there is one), made from main."""
    main = root()
    if has_origin(main):
        if git("ls-remote", "--heads", "origin", chain, cwd=main):
            return
        branch = default_branch(main)
        git("fetch", "-q", "origin", branch, cwd=main)
        git("push", "-q", "origin", f"origin/{branch}:refs/heads/{chain}", cwd=main, env={"ECHO_PR_PUSH": "1"})
    elif not git("branch", "--list", chain, cwd=main):
        git("branch", chain, cwd=main)


def worktree_of(branch: str) -> Path | None:
    path = None
    for line in git("worktree", "list", "--porcelain", cwd=root()).splitlines():
        if line.startswith("worktree "):
            path = Path(line.split(" ", 1)[1])
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def slot_for(task_name: str, branch: str, base: str) -> Path | str:
    """The folder holding `branch` (reserving a slot when none does); a str says why to wait."""
    clear_left_syncs()  # a dropped sync's folder would hold the chain's branch for the chain's next steps
    path = worktree_of(branch)
    if path:
        return path
    r = echo("pr", "start", task_name, "--branch", branch, "--base", base, check=False)
    if r.returncode != 0:
        text = (r.stdout + r.stderr).strip()
        if "all slots are taken" in text:
            return "all slots are taken"
        raise FlowError(text)
    path = worktree_of(branch)
    if path is None:
        raise FlowError(f"no folder holds {branch} after `pr start`")
    return path


def dirty(cwd: Path) -> list[str]:
    lines = git("status", "--porcelain", "--untracked-files=all", cwd=cwd).splitlines()
    return [l for l in lines if not l[3:].strip('"').startswith(IGNORED)]


# --- findings ---

def chain_findings(task: dict) -> list[str]:
    chain = task["fields"].get("chain")
    out = []
    for t in tasks("list", "--label", f"chain:{chain.split('/', 1)[1]}") if chain else []:
        if t["id"] != task["id"]:
            out += [f"(task #{t['id']}) {f['text']}" for f in t["findings"]]
    return out


def select_findings(task: dict, findings: list[str]) -> str:
    """A cheap model keeps the findings that matter for this task, compressed; "" when none."""
    if not findings:
        return ""
    import agents
    cfg = config()
    prompt = ("You filter notes. You do not do any task. Below, in <notes>, are notes agents left while working on "
              "a feature; in <task> is the next task someone else will do. Reply with only the notes that matter "
              "for that task, each shortened to one line starting with \"- \". Nothing else: no greeting, no "
              "advice, no code. Reply with an empty message when none matters.\n\n<notes>\n" +
              "\n".join(f"- {f}" for f in findings) +
              f"\n</notes>\n\n<task>\n{task['title']}\n{section(task, 'description')}\n</task>\n")
    d = Path(tempfile.mkdtemp(prefix="mattflow-"))
    (d / "prompt.md").write_text(prompt, encoding="utf-8")
    # No tools and an empty folder: in the project the model reads its CLAUDE.md, takes the task for its own and
    # does it.
    work = d / "empty"
    work.mkdir()
    job = {"backend": cfg.get("findings_agent", "claude"), "model": cfg.get("findings_model", "haiku"),
           "prompt_file": str(d / "prompt.md"), "log": str(d / "out.log"), "cwd": str(work), "tools": False,
           "env": {"CLAUDE_CODE_PROMPT_CACHE_TTL": SHORT_TTL}}
    if agents.call(job)["code"] != 0:
        return ""
    text = Path(job["log"]).read_text(encoding="utf-8", errors="replace").strip()
    if text:
        tasks("field", str(task["id"]), "findings_selected", json.dumps(text))
    return text


# --- type: work ---

def work_input(task: dict, cwd: Path, branch: str, base: str, notes: str) -> str:
    tid, run = task["id"], "python _echo/echo.py run tasks"
    text = (f"You work on task #{tid}: {task['title']}.\n"
            f"Work only in the folder {cwd} (branch {branch}, started from {base}). Commit as you go.\n"
            "Do not open the PR or give the folder back yourself: both are done for you after you hand in.\n"
            "Do not run the tests: they run for you after you hand in (slow suites take long and stall your "
            "session); what fails comes back to you here. Write and change tests as the task needs; before you hand "
            "in, build the project" + (" and run `python _echo/echo.py run tests lint` (never give a test a speed "
                                       "tag: its speed is measured from its runs, a time limit of 1.5s, 5s, 15s or "
                                       "150s; a too-slow test is made faster, never moved; your task's tests "
                                       "together get 5 minutes)" if has_tests() else "") + ".\n"
            f"When the work is done and committed: write what was done into the task, "
            f"`{run} section {tid} result \"...\"`, then `{run} move {tid} done`. When you cannot go on: "
            f"`{run} move {tid} blocked --reason \"...\"`. Found something outside the task: "
            "where it goes is in the tasks knowledge, `python _echo/echo.py prompt --area tasks`.\n")
    if notes:
        text += f"\nNotes from the others working on this feature:\n{notes}\n"
    for s in task["sections"]:
        text += f"\n## {s['name']}\n{s['text'].rstrip()}\n"
    return text


def prepare_work(data: dict) -> dict:
    task = data["task"]
    chain = task["fields"].get("chain")
    if not chain:
        return {}
    ensure_chain(chain)
    branch = f"task/{task['id']}"
    cwd = slot_for(f"t{task['id']}", branch, chain)
    if isinstance(cwd, str):
        return {"wait": cwd}
    tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    if data.get("resume"):
        return {"cwd": str(cwd), "env": KEEP}
    notes = select_findings(task, chain_findings(task))
    return {"cwd": str(cwd), "env": KEEP, "input": work_input(task, cwd, branch, chain, notes)}


def send_back(tid: int, name: str, text: str) -> None:
    """Gives the task back to its agent with a note (the runner continues the same session)."""
    tasks("section", str(tid), name, text)
    tasks("move", str(tid), "repeat")


def settled(task: dict, name: str) -> None:
    """Removes a hand-in note whose step passes now, so no one later reads it as still to do."""
    if any(s["name"] == name for s in task["sections"]):
        tasks("section", str(task["id"]), name, "--remove")


def uncommitted(task: dict, cwd: Path) -> bool:
    """Uncommitted changes go back to the agent; True when there are none."""
    left = dirty(cwd)
    if left:
        send_back(task["id"], "commit", "There are uncommitted changes. Commit your work; files that are build output "
                  "or caches (bytecode, build dirs) go to .gitignore instead. Then move the task to done again:\n"
                  + "\n".join(left[:20]))
        return False
    settled(task, "commit")
    return True


def has_tests() -> bool:
    return (root() / "_echo" / "scripts" / "tests.py").exists()


def suite(cwd: Path, *select: str, base: str | None = None, budget: float | None = None,
          never: bool = True, full: bool = False) -> tuple[int, str]:
    """`run tests run SELECT` in the folder (never very-slow unless never=False): (its exit code: 0 passed, OVER over
    the budget; the output's tail, all of it when full). base: what --task compares with (default: main)."""
    if not has_tests():
        return 0, ""
    env = {**({"ECHO_TESTS_NOT": NEVER} if never else {}), **({"ECHO_PR_BASE": base} if base else {})}
    args = (*select, *(("--budget", f"{budget:g}") if budget else ()))
    r = echo("tests", "run", *args, cwd=cwd, env=env, check=False)
    out = (r.stdout + r.stderr).strip()
    return r.returncode, out if full else out[-3000:]


def open_pr(task: dict, cwd: Path, keep_slot: bool) -> str | None:
    """The PR of the folder's branch: None when it is open (its url in the task's fields), else why not."""
    tid = task["id"]
    body = section(task, "result") or task["title"]
    env = {"ECHO_TESTS_NOT": NEVER, **(KEEP if keep_slot else {})}  # the pre-pr check skips what never runs here
    r = echo("pr", "open", "--title", f"#{tid} {task['title']}", "--body", body, cwd=cwd, env=env, check=False)
    if r.returncode != 0:
        return (r.stdout + r.stderr).strip()[-3000:]
    settled(task, "pr")
    url = next((w for w in r.stdout.split() if w.startswith("http")), "")
    if url:
        tasks("field", str(tid), "pr", json.dumps(url))
    tasks("field", str(tid), "stage", "pr")
    return None


def refused(task: dict, why: str) -> bool:
    """A refused PR goes back to the task's agent; True when it was refused MAX_PR times (the caller blocks)."""
    attempts = task["fields"].get("pr_attempts", 0) + 1
    tasks("field", str(task["id"]), "pr_attempts", str(attempts))
    if attempts >= MAX_PR:
        return True
    send_back(task["id"], "pr", "The PR could not be opened; fix this, then move the task to done again:\n" + why)
    return False


def finish_work(data: dict) -> None:
    task = tasks("show", str(data["task"]["id"]))
    if task["status"] != "done" or not task["fields"].get("chain"):
        return
    wishes = any(s["name"] == "test wishes" for s in task["sections"])
    if wishes and task["fields"].get("stage") is None:
        tasks("field", str(task["id"]), "stage", "wishes")
        tasks("move", str(task["id"]), "repeat")  # the test wishes opened at `done` go to the same session
        return
    cwd = Path(task["fields"]["slot"])
    if not uncommitted(task, cwd) or task["fields"].get("tests"):
        return  # its tests task runs the tests and opens the PR
    # a chain planned before the tests tasks: the tests and the PR here
    rc, out = suite(cwd, "--task", base=chain_base(cwd, task["fields"]["chain"]))
    if rc:
        send_back(task["id"], "tests", "The tests fail; fix them, then move the task to done again:\n" + out)
        return
    settled(task, "tests")
    why = open_pr(task, cwd, keep_slot=True)
    if why and refused(task, why):
        tasks("move", str(task["id"]), "blocked", "--reason", f"the PR was refused {MAX_PR} times")


def work_of(task: dict) -> dict | None:
    """The work task a tests or human-check task belongs to: its field `work` (older chains: its dependency)."""
    if task["fields"].get("work"):
        return tasks("show", str(task["fields"]["work"]))
    return next((w for w in (tasks("show", str(d)) for d in task["deps"]) if w["type"] == "work"), None)


# --- types: tests and tests-slow (mattflow_tests.py runs them as the agent, no model) ---

def prepare_tests(data: dict) -> dict:
    work = work_of(data["task"])
    if work is None or not work["fields"].get("slot"):
        raise FlowError("the tests task has no work task with a slot")
    return {"agent": "script", "model": str(TESTS_AGENT), "cwd": work["fields"]["slot"], "input": "tests"}


def chain_base(cwd: Path, chain: str) -> str:
    if has_origin(cwd):
        git("fetch", "-q", "origin", chain, cwd=cwd)
        return f"origin/{chain}"
    return chain


def red(task: dict, work: dict, name: str, text: str) -> None:
    """Failures go back to the work's session; this task waits for the work and runs again."""
    rounds = task["fields"].get("rounds", 0) + 1
    tasks("field", str(task["id"]), "rounds", str(rounds))
    if rounds >= MAX_TEST_ROUNDS:
        tasks("section", str(task["id"]), "result", text)
        tasks("move", str(task["id"]), "blocked", "--reason", f"the tests failed {rounds} times")
        return
    send_back(work["id"], name, text)  # the work first: this task must not be ready again before it repeats
    tasks("move", str(task["id"]), "open")


FIX = ("For each failure find out whether the code or the test is wrong and fix that cause (never loosen or skip a "
       "test); too-slow: the test is over the time limit of the speed after its measured one; one such run can be "
       "noise (moving the task to done runs it again), a test that stays over is made (or the code it runs) faster; "
       "never tag a speed. Commit, then move the task to done again; the tests run again then:\n")


def run_tests(tid: int) -> None:
    task = tasks("show", str(tid))
    work = work_of(task)
    cwd = Path(work["fields"]["slot"])
    if has_tests():
        cfg = config()
        budget, budget_pick = float(cfg.get("budget", BUDGET)), float(cfg.get("budget_pick", BUDGET_PICK))
        rc, out = suite(cwd, "--task", base=chain_base(cwd, work["fields"]["chain"]), budget=budget, never=False)
        if rc == OVER:
            red(task, work, "tests", f"The tests of your task took over {budget:g}s together and were killed. Make "
                "them faster (each test also stays within the limit of its measured speed), commit, then move the "
                "task to done again:\n" + out)
            return
        if rc:
            red(task, work, "tests", "The tests of your task fail (they ran after you handed in). " + FIX + out)
            return
        settled(work, "tests")
        picked = work["fields"].get("tests_pick") or []
        if picked:
            rc, out = suite(cwd, *(a for i in picked for a in ("--id", i)), budget=budget_pick)
        else:
            rc, out = suite(cwd, "--not", "slow", "--not", "very-slow", budget=budget)
        if rc == OVER:
            red(task, work, "pick tests", (
                f"The tests you chose took over {budget_pick:g}s and were killed: choose fewer"
                if picked else f"The project's tests (but slow and very-slow) took over {budget:g}s and were killed; "
                "that is not your fault. Choose the tests that matter for your change") +
                f" (`python _echo/echo.py run tests list` shows them; do not run them) and give them: "
                f"`python _echo/echo.py run mattflow pick {work['id']} ID ID ...`; they must run within "
                f"{budget_pick:g}s. Then move the task to done again. What ran before the kill:\n" + out)
            return
        if rc:
            red(task, work, "other tests", "Your task's tests pass, but other tests of the project fail now: your "
                "change broke them. " + FIX + out)
            return
        settled(work, "other tests")
        settled(work, "pick tests")
    why = open_pr(work, cwd, keep_slot=True)
    if why:
        if refused(work, why):
            tasks("move", str(tid), "blocked", "--reason", f"the PR of #{work['id']} was refused {MAX_PR} times")
        else:
            tasks("move", str(tid), "open")
        return
    url = tasks("show", str(work["id"]))["fields"].get("pr")
    tasks("section", str(tid), "result", "Tests passed" + (f"; PR {url}" if url else "; PR opened"))
    tasks("move", str(tid), "done")


def prepare_slow(data: dict) -> dict:
    task = data["task"]
    chain = task["fields"].get("chain")
    if not chain:
        return {}
    ensure_chain(chain)
    cwd = slot_for(f"slow{task['id']}", chain, "main")  # the chain-end task works in this folder after it
    if isinstance(cwd, str):
        return {"wait": cwd}
    tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    return {"agent": "script", "model": str(TESTS_AGENT), "cwd": str(cwd), "input": "tests-slow"}


def run_slow(tid: int) -> None:
    """The chain's tests and every slow test; failures go to the chain-end task. Done either way."""
    task = tasks("show", str(tid))
    chain = task["fields"]["chain"]
    cwd = Path(task["fields"]["slot"])
    if has_origin(cwd):
        git("pull", "-q", "--ff-only", "origin", chain, cwd=cwd, check=False)
    failed = []
    for what, select in (("the chain's tests", ("--task",)), ("the slow tests", ("--tag", "slow"))):
        rc, out = suite(cwd, *select)
        if rc:
            failed.append(f"{what} (`python _echo/echo.py run tests run {' '.join(select)}`):\n{out}")
    end = next((t for t in tasks("list", "--label", f"chain:{chain.split('/', 1)[1]}")
                if t["type"] == "chain-end" and tid in t["deps"]), None)
    if failed and end:
        tasks("section", str(end["id"]), "slow tests", "\n\n".join(failed))
    tasks("section", str(tid), "result", "Failed: see the chain-end task" if failed else "Passed")
    tasks("move", str(tid), "done")


def run_as_agent() -> int:
    """mattflow_tests.py: the task in ECHO_TASK_SCOPE, by its type."""
    tid = int(os.environ["ECHO_TASK_SCOPE"])
    kind = tasks("show", str(tid))["type"]
    try:
        (run_tests if kind == "tests" else run_slow)(tid)
    except FlowError as e:
        tasks("move", str(tid), "blocked", "--reason", str(e)[-500:])
    return 0


# --- type: human-check ---

def check_input(task: dict, work: dict) -> str:
    tid, wid, run = task["id"], work["id"], "python _echo/echo.py run tasks"
    chain, slot = work["fields"]["chain"], work["fields"].get("slot", "")
    rounds = task["fields"].get("rounds", 0)
    text = (f"Human check of task #{wid}: {work['title']}.\n"
            f"The work is in the folder {slot}, branch task/{wid}, made from {chain}"
            + (f" (PR {work['fields']['pr']})" if work["fields"].get("pr") else "") + ".\n"
            f"Look at it as the person who will own this code: the task (`{run} show {wid}`), its result and the "
            f"diff (`git -C {slot} diff origin/{chain}...HEAD`, or `{chain}...HEAD` without a remote). Be "
            "critical and concrete: what to change and how. Put architectural and compatibility problems on the "
            "table even when they are big. Do not change any file.\n"
            f"Write your opinion into your task: `{run} section {tid} opinion \"...\"`. Its first line is exactly "
            "OK (nothing to change) or CHANGES; then your notes in the first person, the way a teammate says "
            "them (\"I'd rather...\", \"this breaks when...\"). Then `" + f"{run} move {tid} done`.\n")
    if rounds:
        text += f"\nThis is round {rounds + 1} of at most {MAX_ROUNDS}: check that your earlier notes were handled.\n"
    return text


def prepare_check(data: dict) -> dict:
    task = data["task"]
    work = work_of(task)
    if work is None:
        return {}
    slot = work["fields"].get("slot")
    return {"input": check_input(task, work), "ttl": SHORT_TTL, **({"cwd": slot} if slot else {})}


def accept(work: dict) -> None:
    """The work is taken: its slot freed and its PR merged into the chain's branch. The slot goes first: gh
    deletes the local branch after the merge and fails while a slot still has it checked out."""
    slot = work["fields"].get("slot")
    if slot and Path(slot).exists():
        echo("slots", "release", "--force", cwd=Path(slot), check=False)
    url = work["fields"].get("pr")
    if url:
        try:
            env = gh_account.env(root())
        except gh_account.GhError as e:
            raise FlowError(str(e))
        r = subprocess.run([*gh(), "pr", "merge", url, "--squash", "--delete-branch"], cwd=root(),
                           capture_output=True, text=True, encoding="utf-8", env=env)
        if r.returncode != 0 and pr_state(url) != "MERGED":
            raise FlowError(f"merging {url}: {(r.stderr or r.stdout).strip()}")
    tasks("field", str(work["id"]), "merged", "true")


def pr_state(url: str) -> str:
    try:
        env = gh_account.env(root())
    except gh_account.GhError:
        return ""
    r = subprocess.run([*gh(), "pr", "view", url, "--json", "state"], cwd=root(), capture_output=True, text=True,
                       encoding="utf-8", env=env)
    try:
        return json.loads(r.stdout)["state"] if r.returncode == 0 else ""
    except (ValueError, KeyError):
        return ""


def finish_check(data: dict) -> None:
    task = tasks("show", str(data["task"]["id"]))
    if task["status"] != "done":
        return
    work = work_of(task)
    if work is None:
        return
    rounds = task["fields"].get("rounds", 0) + 1
    tasks("field", str(task["id"]), "rounds", str(rounds))
    opinion = section(task, "opinion").strip()
    first, _, notes = opinion.partition("\n")
    if first.strip().upper().startswith("CHANGES") and rounds < MAX_ROUNDS and work["status"] == "done":
        tasks("section", str(work["id"]), "human check", notes.strip() or first)
        tasks("move", str(work["id"]), "repeat")
        for d in task["deps"]:  # the tests run again on the changed work, before the next check
            t = tasks("show", str(d))
            if t["type"] == "tests" and t["status"] == "done":
                tasks("move", str(d), "open")
        tasks("move", str(task["id"]), "open")
        return
    try:
        accept(work)
    except FlowError as e:
        tasks("move", str(task["id"]), "blocked", "--reason", str(e)[-500:])


# --- type: chain-end ---

def prepare_end(data: dict) -> dict:
    task = data["task"]
    chain = task["fields"].get("chain")
    if not chain:
        return {}
    ensure_chain(chain)
    cwd = slot_for(f"end{task['id']}", chain, "main")  # the folder the slow tests ran in
    if isinstance(cwd, str):
        return {"wait": cwd}
    tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    if data.get("resume"):
        return {"cwd": str(cwd), "env": KEEP}
    tid, run = task["id"], "python _echo/echo.py run tasks"
    text = (f"Every task of this feature is merged into {chain}. Work only in the folder {cwd} (branch {chain}).\n"
            "Make sure everything works together: build the project, run its checks and "
            "`python _echo/echo.py run tests lint`, fix what is broken and commit. Do not run the tests: the "
            "chain's tests and the slow ones already ran (failures, if any, are in `slow tests` below: fix their "
            "cause, never loosen or skip a test); after you hand in they run again on what you changed and what "
            "fails comes back to you. The PR into main is opened for you after that. Then write what you found and "
            f"did, `{run} section {tid} result \"...\"`, and "
            f"`{run} move {tid} done`. When you cannot go on: `{run} move {tid} blocked --reason \"...\"`.\n")
    for s in task["sections"]:
        if s["name"] != "description":
            text += f"\n## {s['name']}\n{s['text'].rstrip()}\n"
    return {"cwd": str(cwd), "env": KEEP, "input": text}


def finish_end(data: dict) -> None:
    task = tasks("show", str(data["task"]["id"]))
    slot = task["fields"].get("slot")
    if task["status"] != "done" or not slot:
        return
    cwd = Path(slot)
    if not uncommitted(task, cwd):
        return
    rc, out = suite(cwd, "--task")  # passed ones are not run again: only what the agent changed, or still fails
    if rc:
        rounds = task["fields"].get("test_rounds", 0) + 1
        tasks("field", str(task["id"]), "test_rounds", str(rounds))
        if rounds >= MAX_TEST_ROUNDS:
            tasks("move", str(task["id"]), "blocked", "--reason", f"the tests failed {rounds} times")
        else:
            send_back(task["id"], "tests", "The chain's tests fail. For each failure find out whether the code or "
                      "the test is wrong and fix that cause (never loosen or skip a test), commit, then move the task "
                      "to done again:\n" + out)
        return
    settled(task, "tests")
    why = open_pr(task, cwd, keep_slot=True)
    if why:
        if refused(task, why):
            tasks("move", str(task["id"]), "blocked", "--reason", f"the PR was refused {MAX_PR} times")
        return
    if cwd.exists():
        echo("slots", "release", "--force", cwd=cwd, check=False)


# --- type: sync ---

def dev_branch(cwd: Path) -> str:
    """The project's dev branch (config `dev`, else origin's HEAD, else main), fetched: the ref to merge."""
    name = config().get("dev") or default_branch(cwd)
    if has_origin(cwd):
        git("fetch", "-q", "origin", name, cwd=cwd)
        return f"origin/{name}"
    return name


def chain_members(root: int) -> list[dict]:
    """The tasks of the chain going with root `root` (`tasks chains`)."""
    chain = next((c for c in tasks("chains") or [] if c["root"] == root), None)
    if chain is None:
        raise FlowError(f"chain #{root} is not going any more (its root is done or dropped): nothing to sync")
    return [tasks("show", str(t)) for t in chain["tasks"]]


def chain_busy(members: set[int]) -> list[int] | str:
    """Tasks of the chain with a session or a finish running (the runner's status): their step ends before a sync.
    A str when the status cannot be read: then nobody knows, and the sync waits (it never merges under a step)."""
    r = echo("runner", "status", "--json", check=False)
    try:
        s = json.loads(r.stdout) if r.returncode == 0 else None
        runs = s["runs"] + s["finishing"]
    except (ValueError, KeyError, TypeError):
        return "runner status unreadable: " + ((r.stdout + r.stderr).strip()[-300:] or f"exit {r.returncode}")
    return sorted({x["task"] for x in runs} & members)


def is_ancestor(a: str, b: str, cwd: Path) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", a, b], cwd=cwd, capture_output=True).returncode == 0


def check_diverged(branch: str) -> None:
    """Refused when the local chain branch and origin's have both moved: the agent's merge could never be pushed."""
    main = root()
    if not has_origin(main) or not git("rev-parse", "-q", "--verify", f"refs/heads/{branch}", cwd=main, check=False):
        return
    git("fetch", "-q", "origin", branch, cwd=main)
    local, remote = f"refs/heads/{branch}", f"origin/{branch}"
    if not is_ancestor(local, remote, main) and not is_ancestor(remote, local, main):
        raise FlowError(f"{branch} has diverged from {remote}: both have commits the other lacks. Settle it by hand "
                        "(merge or reset the local branch), then move the sync to open again")


def has_branch(branch: str) -> bool:
    main = root()
    if has_origin(main) and git("ls-remote", "--heads", "origin", branch, cwd=main):
        return True
    return bool(git("branch", "--list", branch, cwd=main))


def in_progress(members: list[dict]) -> tuple[list[dict], list[dict]]:
    """The branches of the chain's work tasks still in progress (not merged into the chain): those held by a clean
    folder, merged by the sync; and those it skips with why (uncommitted changes, or no folder holds them)."""
    merge, skip = [], []
    for t in members:
        if t["type"] != "work" or t["status"] == "dropped" or t["fields"].get("merged"):
            continue
        branch = f"task/{t['id']}"
        path = worktree_of(branch)
        if path and dirty(path):
            skip.append({"task": t["id"], "branch": branch, "why": f"its folder {path} has uncommitted changes"})
        elif path:
            merge.append({"task": t["id"], "branch": branch, "folder": str(path)})
        elif has_branch(branch):
            skip.append({"task": t["id"], "branch": branch, "why": "no folder holds it (its slot was given back)"})
    return merge, skip


def refresh_echo(cwd: Path, dev: str) -> str:
    """How the agent refreshes the installed echo copy in a merged folder."""
    if (cwd / "echo.py").exists() and (cwd / "echo_lib").is_dir():  # echo's own repo: _echo is built from the sources
        return ("echo's own repo: `python echo.py install .` then `python _echo/echo.py bundle upgrade`; conflicts "
                "inside _echo/ are settled by these two commands, not by hand")
    carries = git("diff", "--name-only", f"{dev}...HEAD", "--", "_echo", cwd=cwd, check=False)
    return ("the chain changes _echo/: `python _echo/echo.py bundle upgrade`" if carries
            else "nothing to do: the chain does not change _echo/")


def release_sync(task: dict) -> None:
    """Frees the folder the sync took for the chain's branch (its own slot or its own worktree), once."""
    f = task["fields"]
    cwd = Path(f["slot"]) if f.get("slot") else None
    if cwd and cwd.exists() and f.get("own_slot"):
        echo("slots", "release", "--force", cwd=cwd, check=False)
    if cwd and cwd.exists() and f.get("own_worktree"):
        git("worktree", "remove", "--force", str(cwd), cwd=root(), check=False)
    tasks("field", str(task["id"]), "released", "true")


def clear_left_syncs() -> None:
    """What dropped syncs left: the slot or worktree holding the chain's branch (their half-done merge is lost).
    Left there, the chain's next steps and its next sync would take that folder, which nobody frees."""
    for t in tasks("list", "--type", "sync", "--status", "dropped") or []:
        if (t["fields"].get("own_slot") or t["fields"].get("own_worktree")) and not t["fields"].get("released"):
            release_sync(t)


def own_worktree(tid: int, branch: str) -> Path:
    """All slots are taken (suspended chains keep theirs): a worktree beside the project holds the chain's branch,
    prepared like a slot (the project's `echo:slot-created` scripts: local configs, dependencies)."""
    main = root()
    path = main.parent / f"{main.name}.sync" / str(tid)
    path.parent.mkdir(parents=True, exist_ok=True)
    if git("branch", "--list", branch, cwd=main):
        git("worktree", "add", "-q", str(path), branch, cwd=main)
    else:
        git("worktree", "add", "-q", "-b", branch, str(path), f"origin/{branch}", cwd=main)
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "ECHO_SLOT": "", "ECHO_SLOT_PATH": str(path),
           "ECHO_MAIN_PATH": str(main), "ECHO_TASK": f"sync{tid}", "ECHO_BRANCH": branch}
    env.pop("ECHO_TASK_SCOPE", None)
    r = subprocess.run([sys.executable, str(main / "_echo" / "echo.py"), "--root", str(path), "trigger", "run",
                        "echo:slot-created"], cwd=path, input="", capture_output=True, text=True, encoding="utf-8",
                       env=env)
    if r.returncode != 0:
        git("worktree", "remove", "--force", str(path), cwd=main, check=False)
        raise FlowError(f"all slots are taken and the worktree {path} for {branch} could not be prepared "
                        f"(echo:slot-created): {(r.stdout + r.stderr).strip()[-1000:]}")
    return path


def sync_folder(tid: int, branch: str) -> Path | str:
    """The folder of the chain's branch: the one holding it, else a slot, else a worktree of its own (removed when
    the sync is done or dropped). A str says why to wait."""
    clear_left_syncs()
    cwd = worktree_of(branch)
    if cwd is not None:
        return cwd
    cwd = slot_for(f"sync{tid}", branch, "main")
    if not isinstance(cwd, str):
        tasks("field", str(tid), "own_slot", "true")
        return cwd
    path = own_worktree(tid, branch)
    tasks("field", str(tid), "own_worktree", "true")
    return path


def prepare_sync(data: dict) -> dict:
    task = data["task"]
    tid, root_id = task["id"], task["fields"].get("sync_of")
    if root_id is None:
        raise FlowError("the sync task has no field sync_of (the chain's root)")
    members = chain_members(root_id)
    busy = chain_busy({t["id"] for t in members})
    if isinstance(busy, str):
        return {"wait": busy}
    if busy:
        return {"wait": f"chain #{root_id}: {', '.join('#' + str(t) for t in busy)} still running its step"}
    branch = next((t["fields"]["chain"] for t in members if t["fields"].get("chain")), None)
    if not branch:
        raise FlowError(f"chain #{root_id} has no branch (no task with the field chain): not a matt-flow chain")
    ensure_chain(branch)
    check_diverged(branch)
    cwd = sync_folder(tid, branch)
    if isinstance(cwd, str):
        return {"wait": cwd}
    tasks("field", str(tid), "slot", json.dumps(str(cwd)))
    tasks("field", str(tid), "chain", json.dumps(branch))
    if data.get("resume"):
        return {"cwd": str(cwd), "env": KEEP}
    if has_origin(cwd):
        git("pull", "-q", "--ff-only", "origin", branch, cwd=cwd)  # the merged PRs live on origin
    dev = dev_branch(cwd)
    merge, skip = in_progress(members)
    for b in merge:  # before the merge: what of a task's unfinished work is red already is not the sync's to fix
        b["red_before"] = failing(Path(b["folder"]), dev)[0]
    tasks("field", str(tid), "dev", json.dumps(dev))
    tasks("field", str(tid), "sync_branches", json.dumps(merge))
    tasks("field", str(tid), "sync_skipped", json.dumps(skip))
    return {"cwd": str(cwd), "env": KEEP, "input": sync_input(task, root_id, cwd, branch, dev, merge, skip)}


def sync_input(task: dict, root_id: int, cwd: Path, branch: str, dev: str, merge: list[dict],
               skip: list[dict]) -> str:
    tid, run = task["id"], "python _echo/echo.py run tasks"
    lines = [f"- {branch} in {cwd} (the chain's branch)"]
    lines += [f"- {b['branch']} in {b['folder']} (task #{b['task']}, still in progress)" for b in merge]
    text = (f"You sync chain #{root_id} with dev ({dev}): task #{tid}. The chain is suspended meanwhile: no agent "
            f"works in these folders now.\nMerge dev into each branch below, in its folder (`git merge {dev}`; never "
            "rebase, never force), resolve the conflicts and commit the merge:\n" + "\n".join(lines) + "\n")
    if skip:
        text += ("Not merged now (leave them alone; their tasks are told, and your result lists them for you):\n" +
                 "\n".join(f"- {b['branch']} (task #{b['task']}): {b['why']}" for b in skip) + "\n")
    return text + (
        "The branches of tasks still in progress are others' unfinished work: resolve their conflicts the way "
        f"that task is going (`{run} show ID` says what it is for), keep the intent of both sides, do not finish "
        "or rewrite their work. In each merged folder refresh the installed echo copy from the merged branch: "
        f"{refresh_echo(cwd, dev)}; commit what that changes.\n"
        "Then build the project" + (" and run `python _echo/echo.py run tests lint`" if has_tests() else "") +
        " in each merged folder and fix what the merge broke. Do not run the tests, do not push and do not give "
        "any folder back: after you hand in, the tests of each merged branch run (red comes back to you here, and "
        "is yours to fix; in a task's branch only the tests that passed before the merge: the others are that "
        "task's unfinished work, never yours to build), then the branches are pushed and the chain resumes.\n"
        f"When it is done and committed: `{run} section {tid} result \"what conflicted, how you resolved it\"`, "
        f"then `{run} move {tid} done`. When you cannot go on: `{run} move {tid} blocked --reason \"...\"`.\n")


def sync_folders(task: dict) -> list[tuple[str, Path]]:
    """(branch, folder) of what the sync merges: the chain's branch first, then the tasks' still in progress."""
    return [(task["fields"]["chain"], Path(task["fields"]["slot"]))] + [
        (b["branch"], Path(b["folder"])) for b in task["fields"].get("sync_branches", [])]


def sync_left(task: dict) -> list[str]:
    """What keeps the sync from being done: a branch without dev, a merge half done, uncommitted changes."""
    dev, left = task["fields"]["dev"], []
    for branch, cwd in sync_folders(task):
        if not cwd.exists():
            continue
        if git("rev-parse", "-q", "--verify", "MERGE_HEAD", cwd=cwd, check=False):
            left.append(f"{branch} ({cwd}): the merge is not finished; resolve it and commit")
        elif not is_ancestor(dev, "HEAD", cwd):
            left.append(f"{branch} ({cwd}): does not hold {dev} yet (`git merge {dev}`)")
        changes = dirty(cwd)
        if changes:
            left.append(f"{branch} ({cwd}): uncommitted changes:\n  " + "\n  ".join(changes[:10]))
    return left


FAILED = re.compile(r"^(?:failed|too-slow|timeout|missing): (\S+)", re.M)


def failing(cwd: Path, dev: str) -> tuple[list[str], str]:
    """The folder's tests (`--task` against dev, but very-slow) that fail: their ids, ["?"] when red without naming a
    test (the listing or the run itself failed), [] when green; and the output."""
    rc, text = suite(cwd, "--task", base=dev, full=True)
    return (sorted(set(FAILED.findall(text))) or ["?"]) if rc else [], text


def sync_red(task: dict) -> tuple[str, dict[str, list[str]]]:
    """The tests of each merged branch: (what the sync broke, "" when nothing; {task branch: its tests that failed
    before the merge and still do}). The chain's branch holds merged work: any red there is the sync's. A task's
    branch holds unfinished work, often red on purpose (a test of what it has not built yet): only a test that
    passed before the merge is the sync's; a bad resolution there is what a sync most likely breaks."""
    dev, broke, kept = task["fields"]["dev"], [], {}
    before = {b["branch"]: set(b.get("red_before", [])) for b in task["fields"].get("sync_branches", [])}
    for branch, cwd in sync_folders(task):
        if not cwd.exists():
            continue
        now, text = failing(cwd, dev)
        old = before.get(branch, set())
        if "?" in old or not set(now) - old:
            if now:
                kept[branch] = now
            continue
        note = sorted(set(now) & old)
        broke.append(f"{branch} ({cwd}):\n{text[-3000:]}" + (
            f"\n(failing before the merge too, that task's unfinished work, not yours: {', '.join(note)})" if note else ""))
    return "\n\n".join(broke), kept


def tell_tasks(task: dict, kept: dict[str, list[str]]) -> None:
    """Each task of the chain in progress learns what the sync did to its branch (a section: its next prompt has it);
    the sync's result lists what it skipped, and the tasks' tests red before it and still red."""
    tid, dev = task["id"], task["fields"]["dev"]
    for b in task["fields"].get("sync_branches", []):
        head = git("rev-parse", "--short", "HEAD", cwd=Path(b["folder"]), check=False)
        tasks("section", str(b["task"]), "dev merged", f"Sync #{tid} merged dev ({dev}) into your branch {b['branch']} "
              f"(now at {head}) while the chain was suspended. Re-read the files you rely on before you go on; keep "
              "the merge, do not undo or redo it.")
    skip = task["fields"].get("sync_skipped", [])
    for b in skip:
        tasks("section", str(b["task"]), "dev not merged", f"Sync #{tid} did not merge dev ({dev}) into your branch "
              f"{b['branch']}: {b['why']}. The chain's branch has dev now; your PR into it may conflict: merge "
              f"`{task['fields']['chain']}` into your branch and resolve that before you hand in.")
    notes = ["Not synced: " + "; ".join(f"{b['branch']} (task #{b['task']}): {b['why']}" for b in skip)] if skip else []
    if kept:
        notes.append("Red before the sync and still red, left to their tasks: " + "; ".join(
            f"{branch}: {', '.join(ids)}" for branch, ids in kept.items()))
    if notes:
        tasks("section", str(tid), "result", "\n" + "\n".join(notes), "--append")


def finish_sync(data: dict) -> None:
    task = tasks("show", str(data["task"]["id"]))
    if task["status"] != "done" or not task["fields"].get("dev"):
        return
    tid = task["id"]
    left = sync_left(task)
    if left:
        send_back(tid, "sync", "The sync is not done; finish it, then move the task to done again:\n" + "\n".join(left))
        return
    settled(task, "sync")
    out, kept = sync_red(task)
    if out:
        rounds = task["fields"].get("test_rounds", 0) + 1
        tasks("field", str(tid), "test_rounds", str(rounds))
        if rounds >= MAX_TEST_ROUNDS:
            tasks("move", str(tid), "blocked", "--reason", f"the tests failed {rounds} times")
        else:
            send_back(tid, "tests", "Tests fail after the sync. " + FIX + out)
        return
    settled(task, "tests")
    try:
        for branch, folder in sync_folders(task):
            if folder.exists() and has_origin(folder):
                git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=folder, env={"ECHO_PR_PUSH": "1"})
    except FlowError as e:  # the chain stays suspended for the sync: a person looks at it
        tasks("move", str(tid), "blocked", "--reason", str(e)[-500:])
        return
    tell_tasks(task, kept)
    release_sync(task)
    tasks("chain", str(task["fields"]["sync_of"]), "synced")


STEPS = {("work", "prepare"): prepare_work, ("work", "finish"): finish_work,
         ("tests", "prepare"): prepare_tests,
         ("human-check", "prepare"): prepare_check, ("human-check", "finish"): finish_check,
         ("tests-slow", "prepare"): prepare_slow,
         ("chain-end", "prepare"): prepare_end, ("chain-end", "finish"): finish_end,
         ("sync", "prepare"): prepare_sync, ("sync", "finish"): finish_sync}


def pick(tid: str, ids: list[str]) -> None:
    """The tests the work task's agent chose: checked against `tests list`, kept in its field tests_pick."""
    task = tasks("show", tid)
    if task["type"] != "work":
        raise FlowError(f"#{tid} is not a work task")
    r = echo("tests", "list", *(a for i in ids for a in ("--id", i)), check=False)
    if r.returncode != 0:
        raise FlowError((r.stdout + r.stderr).strip())
    tasks("field", tid, "tests_pick", json.dumps(ids))
    print(f"#{tid}: {len(ids)} test(s) chosen; they run after you hand in")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        if argv[:1] == ["pick"] and len(argv) >= 3:
            pick(argv[1], argv[2:])
            return 0
        if argv[:1] == ["plan"] and len(argv) == 2:
            print(json.dumps(plan(Path(argv[1])), indent=1))
            return 0
        if argv[:1] in (["prepare"], ["finish"]):
            data = json.loads(sys.stdin.read())
            step = STEPS.get((data["task"]["type"], argv[0]))
            out = step(data) if step else {}
            if argv[0] == "prepare":
                print(json.dumps(out or {}))
            return 0
        print(__doc__)
        return 2
    except FlowError as e:
        print(f"mattflow: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
