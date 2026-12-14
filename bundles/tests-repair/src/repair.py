"""Perma red tests fixed by a chain: the task type tests-repair (no model), started by a person.

    python _echo/client/echo.py tasks add "Repair perma red tests" --type tests-repair    then `tasks release ID`

prepare (the runner calls `tests-repair step prepare`): a slot on its own branch repair/<id> at the dev branch's head.
The session (`tests-repair session`, a script agent) takes the perma red tests there
(`tests perma --json`) that are still listed and that no work task still going was given (its field `repair_tests`),
groups them by their file and plans a matt-flow chain repair-<id>: one work task per file with those tests (`tests` of
the plan: bound to the task at its start, run whatever their speed, nothing else runs in its tests step); the work
tasks use work_model_tag (default medium) and work_agent_tags. The chain is released, the slot and the branch go, the
task is done with the chain in its result. No such test: done, nothing made. A failure: the task is blocked with why.
A test leaves perma red when its work task records it at its hand-in (the branch carries that into the dev branch with
the chain's merge). matt-flow's flow does the rest: it is matt-flow's exported module, bound to matt-flow's api.
"""
import json
import os
import tempfile
from pathlib import Path

from echo_ext.matt_flow import flow

TYPE = "tests-repair"
UNIT = ("The given perma red tests pass again. Each failed outside the responsibility of whoever ran it and is no "
        "one's now: find whether the code or the test is wrong and fix that cause; never loosen or skip a test. A test "
        "may be rewritten, deleted when it checks nothing that still exists, or joined by new ones.")


def bind(api) -> None:
    """flow acts as matt-flow (its settings, its stores): every entry binds it first."""
    flow.bind(api.of("matt-flow"))


def branch(tid: int | str) -> str:
    return f"repair/{tid}"


def prepare(data: dict) -> dict:
    task = data["task"]
    if "work_tier" in task["fields"]:
        raise flow.FlowError("work_tier was removed. Use work_model_tag and optional work_agent_tags")
    cwd = flow.slot_for(f"repair{task['id']}", branch(task["id"]), flow.dev_branch())  # its own branch at dev
    if isinstance(cwd, str):
        return {"wait": cwd}
    flow.tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    return {"cwd": str(cwd), "input": TYPE}


def taken() -> set[str]:
    """The tests a work task still going was given."""
    return {i for t in flow.tasks("list", "--type", "work") or [] if t["status"] not in flow.GONE
            for i in t["fields"].get("repair_tests") or []}


def batch(cwd: Path) -> dict[str, list[dict]]:
    """{file: its perma red tests} to take: listed, given to no work task still going."""
    r = flow.echo("tests", "perma", "--json", cwd=cwd, check=False)
    try:
        if r.returncode:
            raise ValueError
        rows = json.loads(r.stdout)
    except ValueError:
        raise flow.FlowError("`tests perma --json` failed: " + (r.stdout + r.stderr).strip()[-flow.TAIL:])
    busy, out = taken(), {}
    for row in rows:
        if row["file"] and row["id"] not in busy:
            out.setdefault(row["file"], []).append(row)
    return out


def body(file: str, rows: list[dict]) -> str:
    return (f"Make the perma red tests of {file} pass again. They are this task's: they run after you hand in, "
            "whatever their speed, and no other test of the project runs for you.\n"
            + "\n".join(f"- {r['id']} (perma red since {(r.get('since') or '-')[:10]}): {r.get('why') or '-'}"
                        for r in rows))


def run(tid: int) -> None:
    """The session of the task (the module's doc)."""
    task = flow.tasks("show", str(tid))
    cwd = Path(task["fields"]["slot"])
    flow.git("merge", "-q", "--ff-only", flow.chain_base(cwd, flow.dev_branch()), cwd=cwd)  # dev's head now
    files = batch(cwd)
    if files:
        fields = task["fields"]
        tags = {"model_tag": fields.get("work_model_tag", "medium")}
        if "work_agent_tags" in fields:
            tags["agent_tags"] = fields["work_agent_tags"]
        plan = {"name": f"repair-{tid}", "title": f"Repair perma red tests (#{tid})", "unit": UNIT,
                "tasks": [{"key": f"f{n}", "title": f"Fix the perma red tests of {f}", **tags,
                           "body": body(f, rows), "tests": [r["id"] for r in rows]}
                          for n, (f, rows) in enumerate(sorted(files.items()), 1)]}
        fd, path = tempfile.mkstemp(suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(plan, f)
            made = flow.plan(Path(path))
        finally:
            os.unlink(path)
        flow.tasks("release", str(made["land"]))
        count = sum(len(rows) for rows in files.values())
        result = (f"{made['chain']}: {len(files)} work task(s) for {count} perma red test(s), released "
                  f"(#{made['land']}).")
    else:
        result = "No perma red test to take: none, or each one is given to a work task already."
    flow.tasks("section", str(tid), "result", result)
    flow.echo("slots", "release", "--force", cwd=cwd, check=False)
    if not flow.worktree_of(branch(tid)):
        flow.git("branch", "-D", branch(tid), cwd=flow.root(), check=False)
    flow.tasks("move", str(tid), "done")
