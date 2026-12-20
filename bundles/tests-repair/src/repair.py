"""Red tests fixed by a chain: the task type tests-repair (no model), started by a person or by a sweep.

    python _echo/client/echo.py tasks add "Repair perma red tests" --type tests-repair    then `tasks release ID`

The reds are the tests the field `tests` (a list of test ids) names, or, without the field, the perma red tests
(`tests perma`); the ones a work task still going was given (its field `repair_tests`) are left out. Optional fields:
`commit` (where the source saw them red), work_model_tag (default medium) and work_agent_tags of the work tasks.

prepare (the runner calls `tests-repair step prepare`) actualizes the reds first, with no slot held (ARC borrows
slots): it resolves the dev branch's head to a commit SHA, reads the perma red channel at that SHA (absent file: none;
an unreadable ref or a bad map is an error), and runs the reds through ARC at that SHA (field `request`: `arc request
--explicit --ids-file`, the request fresh and every test's outcome its own). The task answers `wait` while the request
is not done; an error of the request blocks the task (the field goes, opened again it asks anew); if the dev branch
moved while it waited, actualization starts again at the new head. Then a slot on its own branch repair/<id> at the
dev branch's head.
The session (`tests-repair session`, a script agent) works at the request's commit (never a newer dev): it reads the
perma red marks and test discovery there, revalidates that dev is still that commit before planning and before
publishing (else actualization starts again on the new head and unfinished drafts are dropped), and sorts what the
request says of each red, with the tests a work task still going was given left out of every effect (named as
deferred):
- passed: flaky. `tests flaky add` records it in the tests journal (the test, the commit it was red at when the source
  gave one, the commit it passed at, the source); it leaves the chain. A perma red one leaves perma red: on the
  chain's branch when the run has repair work (its commit reaches dev with the chain's merge), or, when there is no
  repair work, on its own branch through a PR into dev, so dev loses the mark too. All perma red flaky ids are named
  in the result;
- missing (discovery no longer lists it at the dev commit): leaves, no flaky record;
- skipped, unknown, incomplete or no result: surfaced as not confirmed, left as they were;
- failed, too-slow, timeout: goes into the chain (only these are red).
The reds are grouped by their file and a matt-flow chain repair-<id> is planned: one work task per file with those
tests (`tests` of the plan: bound to the task at its start, run whatever their speed, nothing else runs in its tests
step); the work tasks use work_model_tag and work_agent_tags. Planning stores intent first and then the plan, both in
the task's field `repair_state` (by file, never on argv): a partial plan is reconciled by dropping its unfinished
drafts from the chain's label and planning again. Publication is pinned to the verified SHA: the chain branch is made
at that SHA, the worktree's actual HEAD and the perma marks' identity are checked, and the branch's pushed head is
checked; a dev drift before publication restarts actualization. Only the perma store file and its format stamp are
committed. The plan/publication state is persisted and resumed before release, so a failure between publication and
release resumes the same plan and branch, even after dev advances. The chain is released, the slot and the branch go,
the task is done with the chain in its result, and every flaky test named. No red left: done, no chain. A failure: the
task is blocked with why.
The final claim is taken under the tests journal's `repair-claim` lock: two repairs cannot plan the same test, and
the claim is re-read after the lock is taken. matt-flow's flow does the rest: it is matt-flow's exported module, bound
to matt-flow's api.
"""
import contextlib
import json
import os
import tempfile
from pathlib import Path

from echo_ext.matt_flow import flow
from echo_ext.tests import engine as tests_engine

TYPE = "tests-repair"
UNIT = ("The given red tests pass again. Each failed outside the responsibility of whoever ran it and is no one's "
        "now: find whether the code or the test is wrong and fix that cause; never loosen or skip a test. A test "
        "may be rewritten, deleted when it checks nothing that still exists, or joined by new ones.")
PASSED, MISSING = "passed", "missing"
RED = ("failed", "too-slow", "timeout")  # the outcomes that go into the chain; skipped/unknown are not confirmed
STATE = "repair_state"  # the task's field: the persisted intent/plan/publication state, resumed on a retry


def bind(api) -> None:
    """flow acts as matt-flow (its settings, its stores): every entry binds it first."""
    flow.bind(api.of("matt-flow"))


def branch(tid: int | str) -> str:
    return f"repair/{tid}"


@contextlib.contextmanager
def claim_lock():
    """One final claim at a time across the clone's worktrees (the tests journal's lock, shared by them)."""
    with flow.API.of("tests").store("journal").lock(key="repair-claim", wait=120):
        yield


@contextlib.contextmanager
def text_file(text: str):
    """`text` in a temporary UTF-8 file, for a command that takes bulk data with --ids-file or --from-file."""
    fd, path = tempfile.mkstemp(suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        yield path
    finally:
        os.unlink(path)


@contextlib.contextmanager
def ids_file(ids: list[str]):
    with text_file("".join(i + "\n" for i in ids)) as path:
        yield path


def read_json(*args: str, label: str | None = None, cwd: Path | None = None, env: dict | None = None):
    """A unit command's JSON stdout; a failed or non-JSON answer is a FlowError naming the command."""
    r = flow.echo(*args, cwd=cwd, env=env, check=False)
    try:
        if r.returncode:
            raise ValueError
        return json.loads(r.stdout)
    except ValueError:
        raise flow.FlowError(f"`{label or ' '.join(args)}` failed: " + (r.stdout + r.stderr).strip()[-flow.TAIL:])


# --- the reds ---

def given(task: dict) -> list[str] | None:
    """The test ids of the field `tests`; None without the field (the perma red tests are the reds then)."""
    ids = task["fields"].get("tests")
    if ids is None:
        return None
    if not (isinstance(ids, list) and all(isinstance(i, str) and i for i in ids)):
        raise flow.FlowError("the field tests is a list of test ids, the reds to repair (remove it to take the "
                             "perma red tests)")
    return list(dict.fromkeys(ids))


def source(task: dict) -> str:
    """Who found the reds, as the journal's flaky record says it."""
    return f"tests-repair #{task['id']}: " + ("a given list" if given(task) is not None else "perma red")


def taken() -> set[str]:
    """The tests a work task still going was given."""
    return {i for t in flow.tasks("list", "--type", "work") or [] if t["status"] not in flow.GONE
            for i in t["fields"].get("repair_tests") or []}


def dev_commit(cwd: Path | None = None) -> str:
    """The dev branch's head now, as a commit SHA (resolved before anything reads it)."""
    where = cwd or flow.root()
    ref = flow.chain_base(where, flow.dev_branch())  # fetches origin's when there is origin
    return flow.git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=where)


def perma_marked(ref: str) -> list[str]:
    """The ids marked perma red at commit `ref`, decoded by the tests unit's own parser; an absent file is none, an
    unreadable ref or a bad map is an error."""
    info = flow.tests_info()
    if info is None:
        raise flow.FlowError("no test adapter (no contribution to tests:adapters): there are no perma red tests")
    path = info["perma"]
    if not flow.git("ls-tree", ref, "--", path, cwd=flow.root()):
        return []  # the perma red file does not exist at ref
    text = flow.git("show", f"{ref}:{path}", cwd=flow.root())  # an unreadable ref raises here, never a silent empty
    try:
        data = tests_engine.parse_perma(text, f"{path} at {ref[:10]}")
    except tests_engine.TestsError as e:
        raise flow.FlowError(str(e)) from None
    return sorted(data)


def reds(task: dict, ref: str) -> list[str]:
    """The reds to actualize: the given ones, else the perma red ones on `ref`; those a work task still going was
    given are left out."""
    ids = given(task)
    busy = taken()
    return [i for i in (perma_marked(ref) if ids is None else ids) if i not in busy]


# --- planning and publication state ---

def save_state(tid: int | str, state: dict) -> None:
    with text_file(json.dumps(state)) as path:
        flow.tasks("field", str(tid), STATE, "--from-file", path)


def state_of(task: dict) -> dict | None:
    s = task["fields"].get(STATE)
    if isinstance(s, str):
        try:
            s = json.loads(s)
        except ValueError:
            return None
    return s if isinstance(s, dict) else None


def chain_label(state: dict, tid: int | str) -> str:
    return state.get("label") or f"chain:{flow.slug(state.get('name') or f'repair-{tid}')}"


def reconcile_drop(state: dict, tid: int | str) -> None:
    """Drop the unfinished draft tasks of a partial or unpublished plan (stable chain label), before planning again.
    Only drafts are touched; a published plan is never reconciled."""
    if state.get("published") or state.get("kind") not in ("planning", "chain"):
        return
    label = chain_label(state, tid)
    for t in flow.tasks("list", "--label", label) or []:
        if t["status"] in ("draft", "open"):
            flow.tasks("move", str(t["id"]), "dropped", "--reason", "repair plan reconciled")


def cleanup(tid: int | str, fields: dict, cwd: Path | None = None) -> None:
    """Shared cleanup: drop the persisted state, release the slot (when one is named) and delete the repair branch
    when no worktree holds it."""
    slot = fields.get("slot") or (str(cwd) if cwd else None)
    for key in (STATE, "slot"):
        flow.tasks("field", str(tid), key, "--remove")
        fields.pop(key, None)
    if slot:
        flow.echo("slots", "release", "--force", cwd=Path(slot), check=False)
    if not flow.worktree_of(branch(tid)):
        flow.git("branch", "-D", branch(tid), cwd=flow.root(), check=False)


def forget(tid: int | str, fields: dict) -> None:
    cleanup(tid, fields)


def restart(tid: int, cwd: Path, commit: str, current: str, task: dict | None = None,
            state: dict | None = None) -> None:
    """Dev moved (or the state is unused): drop unpublished drafts and state, release the slot, and ask for the task
    to be prepared again."""
    fields = (task or {}).get("fields") or {}
    if state is not None:
        reconcile_drop(state, tid)
    if fields.get("slot") is None and cwd:
        fields = {**fields, "slot": str(cwd)}
    cleanup(tid, fields, cwd)
    flow.tasks("field", str(tid), "request", "--remove")
    flow.tasks("section", str(tid), "result", f"The dev branch moved from {commit[:10]} to {current[:10]} since the "
                                              "ARC request: actualizing again.")
    flow.tasks("move", str(tid), "open")


# --- actualize: the reds through ARC at the dev branch's head ---

def arc_request(n) -> dict | None:
    """The ARC request N (`arc show`); None for a field that is no request number."""
    if not str(n or "").isdigit():
        return None
    return read_json("arc", "show", str(n), label=f"arc show {n}")


def actualize(task: dict) -> dict | None:
    """The reds run through ARC at the dev branch's head SHA now, like the arc task type's prepare: the request is
    the field `request`; {"wait": why} while it is not done, {"block": why} on its error (the field goes, opened again
    the task asks anew); a dev that moved since the request restarts actualization at its new head (unless a plan is
    already published for that commit); None when it is done and still at its commit, or when there is no red to run."""
    tid, fields = str(task["id"]), task["fields"]
    while True:
        req = arc_request(fields.get("request"))
        if req is None:
            commit = dev_commit()
            ids = reds(task, commit)
            if not ids:
                return None  # the session says there is nothing to take
            with ids_file(ids) as path:
                made = flow.echo("arc", "request", "--commit", commit, "--ids-file", path, "--explicit", "--json")
            req = json.loads(made.stdout)
            flow.tasks("field", tid, "request", str(req["id"]))
        if req["state"] != "done":
            return {"wait": f"ARC request {req['id']} {req['state']}"
                            + (f": {req['waits']}" if req.get("waits") else "")}
        if req.get("error"):
            flow.tasks("field", tid, "request", "--remove")
            return {"block": f"ARC request {req['id']} at {req['commit'][:10]}: {req['error']}"}
        if dev_commit() != req["commit"]:
            state = state_of(task)
            if state is not None and state.get("commit") == req["commit"] and state.get("published"):
                return None  # a published plan resumes; dev moving on is handled by the chain's merge
            if state is not None:
                reconcile_drop(state, tid)
            forget(tid, fields)
            flow.tasks("field", tid, "request", "--remove")
            fields.pop("request", None)
            continue  # dev moved while it waited: actualize at the new head
        return None


def prepare(data: dict) -> dict:
    task = data["task"]
    if "work_tier" in task["fields"]:
        raise flow.FlowError("work_tier was removed. Use work_model_tag and optional work_agent_tags")
    out = actualize(task)  # before the slot: ARC needs slots, and a task waiting for it holds none
    if out:
        return out
    cwd = flow.slot_for(f"repair{task['id']}", branch(task["id"]), flow.dev_branch())  # its own branch at dev
    if isinstance(cwd, str):
        return {"wait": cwd}
    flow.tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    return {"cwd": str(cwd), "input": TYPE}


# --- the session ---

def json_of(cwd: Path, *args: str) -> list[dict]:
    return read_json(*args, label=" ".join(args), cwd=cwd, env={"ECHO_TESTS_NOT": ""})  # the ids are the selection


def classify_results(req: dict) -> tuple[dict[str, str], list[str], list[str], list[tuple[str, str]]]:
    """ARC's results partitioned once into ({red id: result}, flaky ids, missing ids, [(other id, result)]) where red
    is only failed, too-slow or timeout; skipped, unknown, incomplete and no result are unconfirmed, never red."""
    results = req.get("results") or {}
    red: dict[str, str] = {}
    flaky: list[str] = []
    missing: list[str] = []
    other: list[tuple[str, str]] = []
    for test in req["tests"]:
        result = results.get(test)
        if result == PASSED:
            flaky.append(test)
        elif result in RED:
            red[test] = result
        elif result == MISSING:
            missing.append(test)
        else:
            other.append((test, result or "no result"))
    return red, flaky, missing, other


def line(test: str, result: str, commit: str, mark: dict | None) -> str:
    text = f"- {test}: {result} at the dev branch's head {commit[:10]}"
    if mark:
        text += f"; perma red since {(mark.get('since') or '-')[:10]}: {mark.get('why') or '-'}"
    return text


def body(file: str, lines: list[str], red_at: str | None) -> str:
    return (f"Make the red tests of {file} pass again" + (f" (they were red at {red_at[:10]})" if red_at else "")
            + ". They are this task's: they run after you hand in, whatever their speed, and no other test of the "
            "project runs for you.\n" + "\n".join(lines))


def store_files() -> list[str]:
    """The perma red store's file and its format stamp, repo-relative, as the tests unit commits them."""
    perma = flow.tests_info()["perma"]
    return sorted({perma, (Path(perma).parent / ".format").as_posix()})


def clear_perma(cwd: Path, ids: list[str], message: str) -> None:
    """`ids` off perma red in this worktree, committing only the perma store's file and its format stamp when it
    changed (a retry finds it clean and commits nothing)."""
    with ids_file(ids) as path:
        flow.echo("tests", "perma", "clear", "--ids-file", path, cwd=cwd)
    files = store_files()
    if flow.git("status", "--porcelain", "--", *files, cwd=cwd):
        flow.git("add", "--", *files, cwd=cwd)
        flow.git("commit", "-q", "-m", message, "--", *files, cwd=cwd)


def verify_marks(cwd: Path, state: dict) -> None:
    """The perma marks to clear are still the same records at this checkout (not replacements)."""
    if not state.get("off"):
        return
    rows = json_of(cwd, "tests", "perma", "--json")
    have = {r["id"]: {"since": r.get("since"), "why": r.get("why")} for r in rows}
    for tid, expected in (state.get("off_marks") or {}).items():
        if have.get(tid) != expected:
            raise flow.FlowError(f"the perma red mark of {tid} changed since it was actualized; reopen the task")


def ensure_chain_at(chain: str, commit: str) -> None:
    """The chain's branch exists, made at the verified commit SHA (never a newer dev)."""
    main = flow.root()
    if flow.has_origin(main):
        if flow.git("ls-remote", "--heads", "origin", chain, cwd=main):
            return
        flow.git("push", "-q", "origin", f"{commit}:refs/heads/{chain}", cwd=main, env={flow.pr.PUSH_ENV: "1"})
    elif not flow.git("branch", "--list", chain, cwd=main):
        flow.git("branch", chain, commit, cwd=main)


def verify_chain_head(chain: str, expected: str, cwd: Path) -> None:
    """The chain's branch is at the expected published head (origin's when there is origin, else local)."""
    if flow.has_origin(cwd):
        out = flow.git("ls-remote", "--heads", "origin", chain, cwd=cwd)
        sha = out.split()[0] if out.split() else ""
    else:
        try:
            sha = flow.git("rev-parse", "--verify", f"refs/heads/{chain}", cwd=cwd)
        except flow.FlowError:
            sha = ""
    if sha != expected:
        raise flow.FlowError(f"the chain branch {chain} is at {sha[:10] or '(missing)'}, expected {expected[:10]}")


def take_off_perma(cwd: Path, state: dict, tid: int) -> None:
    """Publish the perma clear on the chain's branch, pinned to the verified commit: branch at the SHA, actual HEAD and
    mark identity checked, only the store paths committed, pushed head verified."""
    chain, commit = state["chain"], state["commit"]
    if dev_commit(cwd) != commit:
        raise flow.FlowError("the dev branch moved before publication; reopen the task to actualize again")
    head = flow.git("rev-parse", "HEAD", cwd=cwd)
    if head == commit:
        verify_marks(cwd, state)
        ensure_chain_at(chain, commit)
        if state["off"]:
            clear_perma(cwd, state["off"], f"#{tid} tests: {len(state['off'])} flaky test(s) off perma red, they "
                                           f"passed at the dev branch's head {commit[:10]}")
            head = flow.git("rev-parse", "HEAD", cwd=cwd)
            state["clear_head"] = head
            save_state(tid, state)
    elif state.get("clear_head") == head:
        ensure_chain_at(chain, commit)
    else:
        raise flow.FlowError(f"the worktree is at {head[:10]}, not at the request's commit {commit[:10]}; reopen the "
                             "task to actualize again")
    if state["off"] and state.get("clear_head") != head:  # an earlier attempt's clear commit already there
        ensure_chain_at(chain, commit)
    flow.git("push", "-q", "origin" if flow.has_origin(cwd) else ".", f"HEAD:refs/heads/{chain}", cwd=cwd,
             env={flow.pr.PUSH_ENV: "1"})
    verify_chain_head(chain, head, cwd)
    state["published"] = True
    state["published_head"] = head
    save_state(tid, state)


def pr_info(url: str) -> dict:
    """The PR as gh reports it: state, headRefName, baseRefName and body."""
    r = flow.prgh.run(flow.API, "pr", "view", url, "--json", "body,headRefName,baseRefName,state")
    if r.returncode != 0:
        raise flow.FlowError(f"`gh pr view {url}` failed: {(r.stderr or r.stdout).strip()[-flow.TAIL:]}")
    try:
        info = json.loads(r.stdout)
    except ValueError:
        raise flow.FlowError(f"`gh pr view {url}` gave no JSON: {(r.stderr or r.stdout).strip()[-flow.TAIL:]}")
    if not isinstance(info, dict):
        raise flow.FlowError(f"`gh pr view {url}` gave no PR record")
    return info


def verify_pr(cwd: Path, url: str, branch_name: str, base: str) -> dict:
    """The PR is the one echo opened for this branch/base: `pr verify` first, then its head and base (also on
    retries)."""
    r = flow.echo("pr", "verify", url, cwd=cwd, check=False)
    if r.returncode:
        raise flow.FlowError(f"`pr verify {url}` refused: {(r.stdout + r.stderr).strip()[-flow.TAIL:]}")
    info = pr_info(url)
    if info.get("headRefName") != branch_name:
        raise flow.FlowError(f"PR {url}: its head {info.get('headRefName')!r} is not {branch_name!r}")
    if info.get("baseRefName") != base:
        raise flow.FlowError(f"PR {url}: its base {info.get('baseRefName')!r} is not {base!r}")
    return info


def merge_pr(cwd: Path, url: str, branch_name: str, base: str) -> None:
    """Merge the PR of a metadata-only clear into dev, verified first (also when already merged), at the head here,
    with the reviewed merge path's merge commit."""
    info = verify_pr(cwd, url, branch_name, base)
    if info.get("state") == "MERGED":
        return
    head = flow.git("rev-parse", "HEAD", cwd=cwd)
    r = flow.prgh.run(flow.API, "pr", "merge", url, "--merge", "--match-head-commit", head, "--delete-branch")
    if r.returncode == 0:
        return
    try:
        merged = pr_info(url).get("state") == "MERGED"
    except flow.FlowError:
        merged = False
    if not merged:
        raise flow.FlowError(f"`gh pr merge {url}` failed: {(r.stderr or r.stdout).strip()[-flow.TAIL:]}")


def plan_and_record(tid: int, state: dict) -> None:
    """Reconcile unfinished drafts, make the plan from the persisted plan dict (file), and store the planned state."""
    reconcile_drop(state, tid)
    plan = state["plan"]
    fd, path = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        made = flow.plan(Path(path))  # validates every task before it makes one
    finally:
        os.unlink(path)
    state.pop("plan", None)  # the plan made; retries resume its land id, never re-plan
    state.update(kind="chain", planned=True, chain=made["chain"], land=made["land"], files=state["files"],
                 tests=state["tests"])
    save_state(tid, state)


def new_state(task: dict, req: dict, cwd: Path) -> dict:
    """Classify the request, claim what is not given to a work task already, and persist the whole effect plan in
    the task's field repair_state before any effect: planning intent first (with the plan dict) before flow.plan, then
    the planned state."""
    tid, fields = task["id"], task["fields"]
    commit = req["commit"]
    busy = taken()
    raw = req.get("results") or {}
    deferred = [[t, raw.get(t) or "no result"] for t in req["tests"] if t in busy]
    red, flaky, missing, other = classify_results(req)
    red = {t: r for t, r in red.items() if t not in busy}
    flaky = [t for t in flaky if t not in busy]
    missing = [t for t in missing if t not in busy]
    other = [[t, r] for t, r in other if t not in busy]
    marks = {r["id"]: r for r in json_of(cwd, "tests", "perma", "--json")}
    by_file: dict[str, list[str]] = {}
    if red:
        with ids_file(list(red)) as path:
            rows = json_of(cwd, "tests", "list", "--json", "--allow-missing", "--ids-file", path)
        files = {r["id"]: r["file"] for r in rows}
        for test in sorted(red):
            if files.get(test):
                by_file.setdefault(files[test], []).append(test)
            else:
                missing.append(test)  # not listed at the commit: gone as well
                red.pop(test)
    off = [t for t in flaky if t in marks]
    state = {"commit": commit, "flaky": flaky, "off": off,
             "off_marks": {t: {"since": marks[t].get("since"), "why": marks[t].get("why")} for t in off},
             "missing": missing, "unconfirmed": other, "deferred": deferred, "published": False}
    if by_file:
        tags = {"model_tag": fields.get("work_model_tag", "medium")}
        if "work_agent_tags" in fields:
            tags["agent_tags"] = fields["work_agent_tags"]
        plan = {"name": f"repair-{tid}", "title": f"Repair red tests (#{tid})", "unit": UNIT,
                "tasks": [{"key": f"f{n}", "title": f"Fix the red tests of {f}", **tags,
                           "body": body(f, [line(t, red[t], commit, marks.get(t)) for t in ids], fields.get("commit")),
                           "tests": ids} for n, (f, ids) in enumerate(sorted(by_file.items()), 1)]}
        name = plan["name"]
        state.update(kind="planning", planned=False, name=name, chain=f"chain/{flow.slug(name)}",
                     label=f"chain:{flow.slug(name)}", plan=plan, files=len(by_file),
                     tests=sum(len(ids) for ids in by_file.values()))
        save_state(tid, state)  # intent first: a failed plan leaves drafts reconcilable, never stranded busy
        plan_and_record(tid, state)
    elif off:
        state.update(kind="metadata", branch=branch(tid))
        save_state(tid, state)
    else:
        state.update(kind="none")
        save_state(tid, state)
    return state


def apply_state(task: dict, state: dict, cwd: Path) -> bool:
    """The effects of a persisted state: the flaky records (idempotent), then the branch clear and publication (or
    the chain release). Retried after a failure, it resumes the same plan and branch. True when actualization was
    restarted on drift (the caller must stop)."""
    tid, fields = task["id"], task["fields"]
    commit = state["commit"]
    if not state.get("published"):
        current = dev_commit(cwd)
        if current != commit:
            restart(tid, cwd, commit, current, task, state)
            return True
    if state.get("kind") == "planning":
        plan_and_record(tid, state)
    if state["flaky"]:
        with ids_file(state["flaky"]) as path:
            found = ["tests", "flaky", "add", "--ids-file", path, "--passed", commit, "--source", source(task)]
            if fields.get("commit"):
                found += ["--red", fields["commit"]]
            flow.echo(*found, cwd=cwd)
    kind = state["kind"]
    if kind == "chain":
        if not state.get("published"):
            try:
                take_off_perma(cwd, state, tid)
            except flow.FlowError:
                current = dev_commit(cwd)
                if current != commit:
                    restart(tid, cwd, commit, current, task, state)
                    return True
                raise
        flow.tasks("release", str(state["land"]))
    elif kind == "metadata":
        if not state.get("published"):
            head = flow.git("rev-parse", "HEAD", cwd=cwd)
            if head == commit:
                current = dev_commit(cwd)
                if current != commit:
                    restart(tid, cwd, commit, current, task, state)
                    return True
                verify_marks(cwd, state)
                if state["off"]:
                    clear_perma(cwd, state["off"], f"#{tid} tests: {len(state['off'])} flaky test(s) off perma red, "
                                                   f"they passed at the dev branch's head {commit[:10]}")
                    head = flow.git("rev-parse", "HEAD", cwd=cwd)
                    state["clear_head"] = head
                    save_state(tid, state)
            elif state.get("clear_head") != head:
                raise flow.FlowError(f"the worktree is at {head[:10]}, not at the request's commit {commit[:10]}")
            current = dev_commit(cwd)
            if current != commit:
                restart(tid, cwd, commit, current, task, state)
                return True
            url = state.get("pr")
            if not url:
                text = (f"Flaky tests passed at the dev branch's head {commit[:10]}; no repair work was needed, so "
                        f"this only takes {len(state['off'])} test(s) off perma red.")
                r = flow.echo("pr", "open", "--title", f"#{tid} tests: flaky tests off perma red", "--body", text,
                              cwd=cwd, env={flow.slots.KEEP_ENV: "1"})
                url = next((w for w in r.stdout.split() if w.startswith("http")), "")
                if not url:
                    raise flow.FlowError("`pr open` named no PR URL: " + (r.stdout + r.stderr).strip()[-flow.TAIL:])
                state["pr"] = url
            state["published"] = True
            state["published_head"] = head
            save_state(tid, state)
        if not state.get("merged"):
            merge_pr(cwd, state["pr"], branch(tid), flow.dev_branch())
            state["merged"] = True
            save_state(tid, state)
    else:
        if not state.get("published"):
            state["published"] = True
            save_state(tid, state)


def report_result(tid: int, state: dict, commit: str) -> None:
    kind, said = state.get("kind"), []
    flaky, off = state.get("flaky") or [], state.get("off") or []
    missing, other, deferred = state.get("missing") or [], state.get("unconfirmed") or [], state.get("deferred") or []
    deferred_red = [t for t, r in deferred if r in RED]
    if kind == "chain":
        said.append(f"{state['chain']}: {state['files']} work task(s) for {state['tests']} red test(s), released "
                    f"(#{state['land']}).")
    elif kind == "metadata":
        if deferred_red or other:
            said.append(f"No new chain; off perma red via PR {state.get('pr')}.")
        else:
            said.append(f"No red test left at the dev branch's head {commit[:10]}: no chain; off perma red via PR "
                        f"{state.get('pr')}.")
    elif deferred_red:
        said.append(f"No new chain: the still red test(s) are already given to a work task: "
                    f"{', '.join(deferred_red)}.")
    elif not deferred and not other:
        said.append(f"No red test left at the dev branch's head {commit[:10]}: no chain.")
    else:
        said.append(f"No still red test at the dev branch's head {commit[:10]}: no chain.")
    if flaky:
        said.append(f"Flaky (passed at {commit[:10]}; recorded in the tests journal): {', '.join(flaky)}.")
    if off:
        if kind == "chain":
            said.append(f"Off perma red with the chain's merge: {', '.join(off)}.")
        elif kind == "metadata":
            said.append(f"Off perma red via PR {state.get('pr')}: {', '.join(off)}.")
    if missing:
        said.append(f"Gone at the dev branch's head (left out): {', '.join(sorted(set(missing)))}.")
    if other:
        said.append("Not confirmed (left as they are): " + ", ".join(f"{t} ({r})" for t, r in other) + ".")
    if deferred:
        said.append("Already given to a work task (left out): " + ", ".join(f"{t} ({r})" for t, r in deferred) + ".")
    with text_file("\n".join(said)) as path:
        flow.tasks("section", str(tid), "result", "--from-file", path)


def run(tid: int) -> None:
    """The session of the task (the module's doc)."""
    task = flow.tasks("show", str(tid))
    fields = task["fields"]
    cwd = Path(fields["slot"])
    req = arc_request(fields.get("request"))
    if req is None:
        flow.tasks("section", str(tid), "result", "No red test to take: none, or each one is given to a work task "
                   "already.")
        return finish(tid, cwd)
    commit = req["commit"]
    state = state_of(task)
    if state is not None and state.get("commit") != commit:
        reconcile_drop(state, tid)
        cleanup(tid, fields, cwd)
        state = None
    head = flow.git("rev-parse", "HEAD", cwd=cwd)
    if state is None:
        if head != commit:
            current = dev_commit(cwd)
            return restart(tid, cwd, commit, current if current != commit else head, task)
        current = dev_commit(cwd)
        if current != commit:
            return restart(tid, cwd, commit, current, task)
    elif not state.get("published"):
        current = dev_commit(cwd)
        allowed = {commit, state.get("clear_head")}
        if current != commit or head not in allowed:
            return restart(tid, cwd, commit, current if current != commit else head, task, state)
    with claim_lock():
        if state is None:
            state = state_of(flow.tasks("show", str(tid)) or task)
        if state is None:
            current = dev_commit(cwd)  # revalidated under the claim's lock, before planning or publishing
            if current != commit:
                return restart(tid, cwd, commit, current, task)
            state = new_state(task, req, cwd)
        elif not state.get("published"):
            current = dev_commit(cwd)
            allowed = {commit, state.get("clear_head")}
            if current != commit or flow.git("rev-parse", "HEAD", cwd=cwd) not in allowed:
                return restart(tid, cwd, commit, current, task, state)
        if apply_state(task, state, cwd):
            return
    report_result(tid, state, commit)
    finish(tid, cwd)


def finish(tid: int, cwd: Path) -> None:
    flow.echo("slots", "release", "--force", cwd=cwd, check=False)
    if not flow.worktree_of(branch(tid)):
        flow.git("branch", "-D", branch(tid), cwd=flow.root(), check=False)
    flow.tasks("move", str(tid), "done")
