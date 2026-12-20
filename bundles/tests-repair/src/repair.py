"""Red tests fixed by a chain: the task type tests-repair (no model), started by a person or by a sweep.

    python _echo/client/echo.py tasks add "Repair perma red tests" --type tests-repair    then `tasks release ID`

The reds are the tests the field `tests` (a list of test ids) names, or, without the field, the perma red tests
(`tests perma`); the ones a work task still going was given (its field `repair_tests`) are left out. Optional fields:
`commit` (where the source saw them red), work_model_tag (default medium) and work_agent_tags of the work tasks.

prepare (the runner calls `tests-repair step prepare`) actualizes the reds first, with no slot held (ARC borrows
slots): they run through ARC at the dev branch's head now (field `request`: `arc request`, the task answers `wait`
while it is not done; an error of the request blocks the task, and opened again it asks anew). Then a slot on its
own branch repair/<id> at the dev branch's head.
The session (`tests-repair session`, a script agent) sorts what the request says of each red:
- passed: flaky. `tests flaky add` records it in the tests journal (the test, the commit it was red at when the source
  gave one, the commit it passed at, the source), it leaves the chain, and when it was perma red its mark goes
  (`tests perma clear`, committed on the chain's branch, so dev loses the mark with the chain's merge; without a
  chain nothing carries the change into dev, so the mark stays and the result says so);
- missing (no longer listed at dev's head): leaves;
- any other (failed, too-slow, timeout): goes into the chain.
The reds are grouped by their file and a matt-flow chain repair-<id> is planned: one work task per file with those
tests (`tests` of the plan: bound to the task at its start, run whatever their speed, nothing else runs in its tests
step); the work tasks use work_model_tag and work_agent_tags. The chain is released, the slot and the branch go, the
task is done with the chain in its result, and every flaky test named. No red left: done, no chain. A failure: the
task is blocked with why.
A perma red test leaves perma red when its work task records its owners (the branch carries that into the dev branch
with the chain's merge). matt-flow's flow does the rest: it is matt-flow's exported module, bound to matt-flow's api.
"""
import json
import os
import tempfile
from pathlib import Path

from echo_ext.matt_flow import flow

TYPE = "tests-repair"
UNIT = ("The given red tests pass again. Each failed outside the responsibility of whoever ran it and is no one's "
        "now: find whether the code or the test is wrong and fix that cause; never loosen or skip a test. A test "
        "may be rewritten, deleted when it checks nothing that still exists, or joined by new ones.")
PASSED, MISSING = "passed", "missing"  # ARC's results: the other ones (failed, too-slow, timeout) are still red


def bind(api) -> None:
    """flow acts as matt-flow (its settings, its stores): every entry binds it first."""
    flow.bind(api.of("matt-flow"))


def branch(tid: int | str) -> str:
    return f"repair/{tid}"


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


def perma_marked(ref: str) -> list[str]:
    """The ids marked perma red on `ref` (read from git: no folder holds it yet)."""
    info = flow.tests_info()
    if info is None:
        raise flow.FlowError("no test adapter (no contribution to tests:adapters): there are no perma red tests")
    text = flow.git("show", f"{ref}:{info['perma']}", cwd=flow.root(), check=False)
    try:
        data = json.loads(text) if text else {}
        if not isinstance(data, dict):
            raise ValueError
    except ValueError:
        raise flow.FlowError(f"{info['perma']} at {ref} is no perma red map ({{ID: {{\"since\", \"why\"}}}})")
    return sorted(data)


def reds(task: dict, ref: str) -> list[str]:
    """The reds to actualize: the given ones, else the perma red ones on `ref`; those a work task still going was
    given are left out."""
    ids = given(task)
    busy = taken()
    return [i for i in (perma_marked(ref) if ids is None else ids) if i not in busy]


# --- actualize: the reds through ARC at the dev branch's head ---

def arc_request(n) -> dict | None:
    """The ARC request N (`arc show`); None for a field that is no request number."""
    if not str(n or "").isdigit():
        return None
    r = flow.echo("arc", "show", str(n), check=False)
    try:
        if r.returncode:
            raise ValueError
        return json.loads(r.stdout)
    except ValueError:
        raise flow.FlowError(f"`arc show {n}` failed: " + (r.stdout + r.stderr).strip()[-flow.TAIL:])


def actualize(task: dict) -> dict | None:
    """The reds run through ARC at the dev branch's head now, like the arc task type's prepare: the request is the
    field `request`; {"wait": why} while it is not done, {"block": why} on its error (the field goes, opened again the
    task asks anew); None when it is done, or when there is no red to run."""
    tid = str(task["id"])
    req = arc_request(task["fields"].get("request"))
    if req is None:
        ref = flow.chain_base(flow.root(), flow.dev_branch())  # dev's head now (origin's when there is origin)
        ids = reds(task, ref)
        if not ids:
            return None  # the session says there is nothing to take
        commit = flow.git("rev-parse", "--verify", f"{ref}^{{commit}}", cwd=flow.root())
        made = flow.echo("arc", "request", "--commit", commit, *(a for i in ids for a in ("--id", i)), "--json")
        req = json.loads(made.stdout)
        flow.tasks("field", tid, "request", str(req["id"]))
    if req["state"] != "done":
        return {"wait": f"ARC request {req['id']} {req['state']}" + (f": {req['waits']}" if req.get("waits") else "")}
    if req.get("error"):
        flow.tasks("field", tid, "request", "--remove")
        return {"block": f"ARC request {req['id']} at {req['commit'][:10]}: {req['error']}"}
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
    r = flow.echo(*args, cwd=cwd, env={"ECHO_TESTS_NOT": ""}, check=False)  # the ids are the selection
    try:
        if r.returncode:
            raise ValueError
        return json.loads(r.stdout)
    except ValueError:
        raise flow.FlowError(f"`{' '.join(args)}` failed: " + (r.stdout + r.stderr).strip()[-flow.TAIL:])


def sorted_out(req: dict) -> tuple[dict[str, str], list[str], list[str]]:
    """ARC's results as ({red id: result}, flaky ids, missing ids)."""
    results = req["results"]
    flaky = [t for t in req["tests"] if results.get(t) == PASSED]
    missing = [t for t in req["tests"] if results.get(t) == MISSING]
    return {t: results.get(t) or "no result" for t in req["tests"] if t not in flaky + missing}, flaky, missing


def line(test: str, result: str, commit: str, mark: dict | None) -> str:
    text = f"- {test}: {result} at the dev branch's head {commit[:10]}"
    if mark:
        text += f"; perma red since {(mark.get('since') or '-')[:10]}: {mark.get('why') or '-'}"
    return text


def body(file: str, lines: list[str], red_at: str | None) -> str:
    return (f"Make the red tests of {file} pass again" + (f" (they were red at {red_at[:10]})" if red_at else "")
            + ". They are this task's: they run after you hand in, whatever their speed, and no other test of the "
            "project runs for you.\n" + "\n".join(lines))


def take_off_perma(cwd: Path, chain: str, ids: list[str], tid: int, commit: str) -> None:
    """`ids` off perma red on the chain's branch, one commit on top of what it starts from, so dev loses the marks
    with the chain's merge. The chain's branch is made here (from the dev branch's head) when the first task of the
    chain has not made it yet, and the commit goes onto it before any of them starts."""
    flow.ensure_chain(chain)
    flow.git("merge", "-q", "--ff-only", flow.chain_base(cwd, chain), cwd=cwd)
    flow.echo("tests", "perma", "clear", *ids, cwd=cwd)
    perma = flow.tests_info()["perma"]
    if flow.git("status", "--porcelain", "--", perma, cwd=cwd):  # nothing to commit when an earlier try did it
        flow.git("add", "--", perma, cwd=cwd)
        flow.git("commit", "-q", "-m", f"#{tid} tests: {len(ids)} flaky test(s) off perma red, they passed at the dev "
                 f"branch's head {commit[:10]}", cwd=cwd)
    flow.git("push", "-q", "origin" if flow.has_origin(cwd) else ".", f"HEAD:refs/heads/{chain}", cwd=cwd,
             env={flow.pr.PUSH_ENV: "1"})


def run(tid: int) -> None:
    """The session of the task (the module's doc)."""
    task = flow.tasks("show", str(tid))
    fields = task["fields"]
    cwd = Path(fields["slot"])
    flow.git("merge", "-q", "--ff-only", flow.chain_base(cwd, flow.dev_branch()), cwd=cwd)  # dev's head now
    req = arc_request(fields.get("request"))
    if req is None:
        flow.tasks("section", str(tid), "result", "No red test to take: none, or each one is given to a work task "
                   "already.")
        return finish(tid, cwd)
    commit, said = req["commit"], []
    red, flaky, missing = sorted_out(req)
    marks = {r["id"]: r for r in json_of(cwd, "tests", "perma", "--json")}
    busy = taken()
    files = {r["id"]: r["file"] for r in json_of(cwd, "tests", "list", "--json", *(a for i in red for a in ("--id", i)))
             } if red else {}
    by_file: dict[str, list[str]] = {}
    for test, result in sorted(red.items()):
        if test in busy:
            continue  # a work task was given it since the request
        if files.get(test):
            by_file.setdefault(files[test], []).append(test)
        else:
            missing.append(test)  # not listed at the head the session starts from: gone as well
    if flaky:
        found = ["tests", "flaky", "add", *flaky, "--passed", commit, "--source", source(task)]
        flow.echo(*found, *(("--red", fields["commit"]) if fields.get("commit") else ()), cwd=cwd)
    off = [t for t in flaky if t in marks]
    if by_file:
        tags = {"model_tag": fields.get("work_model_tag", "medium")}
        if "work_agent_tags" in fields:
            tags["agent_tags"] = fields["work_agent_tags"]
        plan = {"name": f"repair-{tid}", "title": f"Repair red tests (#{tid})", "unit": UNIT,
                "tasks": [{"key": f"f{n}", "title": f"Fix the red tests of {f}", **tags,
                           "body": body(f, [line(t, red[t], commit, marks.get(t)) for t in ids], fields.get("commit")),
                           "tests": ids} for n, (f, ids) in enumerate(sorted(by_file.items()), 1)]}
        if off:
            take_off_perma(cwd, f"chain/{flow.slug(plan['name'])}", off, tid, commit)
        fd, path = tempfile.mkstemp(suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(plan, f)
            made = flow.plan(Path(path))
        finally:
            os.unlink(path)
        flow.tasks("release", str(made["land"]))
        count = sum(len(ids) for ids in by_file.values())
        said.append(f"{made['chain']}: {len(by_file)} work task(s) for {count} red test(s), released (#{made['land']}).")
    else:
        said.append(f"No red test left at the dev branch's head {commit[:10]}: no chain.")
    if flaky:
        said.append(f"Flaky (passed at {commit[:10]}; recorded in the tests journal): {', '.join(flaky)}.")
        if off and by_file:
            said.append(f"Off perma red with the chain's merge: {', '.join(off)}.")
        elif off:
            said.append(f"Still perma red (no chain carries the change into the dev branch; `tests perma clear` "
                        f"and a commit do): {', '.join(off)}.")
    if missing:
        said.append(f"Gone at the dev branch's head (left out): {', '.join(sorted(set(missing)))}.")
    flow.tasks("section", str(tid), "result", "\n".join(said))
    finish(tid, cwd)


def finish(tid: int, cwd: Path) -> None:
    flow.echo("slots", "release", "--force", cwd=cwd, check=False)
    if not flow.worktree_of(branch(tid)):
        flow.git("branch", "-D", branch(tid), cwd=flow.root(), check=False)
    flow.tasks("move", str(tid), "done")
