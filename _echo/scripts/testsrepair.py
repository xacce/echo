"""Perma red tests fixed by a chain: the task type tests-repair (no model), started by a person.

    python _echo/echo.py run tasks add "Repair perma red tests" --type tests-repair    then `run tasks release ID`

prepare: a slot on its own branch repair/<id> at the dev branch's head. The session (this script, a script agent)
takes the perma red tests there (`tests perma --json`) that are still listed and that no work task still going was
given (its field `repair_tests`), groups them by their file and plans a matt-flow chain repair-<id>: one work task per
file with those tests (`tests` of the plan: bound to the task at its start, run whatever their speed, nothing else
runs in its tests step); the work tasks' tier: this task's field `work_tier` (default middle). The chain is released,
the slot and the branch go, the task is done with the chain in its result. No such test: done, nothing made.
A test leaves perma red when its work task records its owners (the branch carries that into the dev branch with the
chain's merge).
"""
import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mattflow as flow  # noqa: E402

TYPE = "tests-repair"
TIER = "middle"  # the work tasks' tier unless the field `work_tier` names one
UNIT = ("The given perma red tests pass again. Each failed outside the responsibility of whoever ran it and is no "
        "one's now: find whether the code or the test is wrong and fix that cause; never loosen or skip a test. A test "
        "may be rewritten, deleted when it checks nothing that still exists, or joined by new ones.")


def branch(tid: int | str) -> str:
    return f"repair/{tid}"


def prepare(data: dict) -> dict:
    task = data["task"]
    cwd = flow.slot_for(f"repair{task['id']}", branch(task["id"]), flow.dev_branch())  # its own branch at dev
    if isinstance(cwd, str):
        return {"wait": cwd}
    flow.tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    return {"agent": "script", "model": str(Path(__file__).resolve()), "cwd": str(cwd), "input": TYPE}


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
        raise flow.FlowError("`run tests perma --json` failed (the tests bundle 21): "
                             + (r.stdout + r.stderr).strip()[-flow.TAIL:])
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
        tier = task["fields"].get("work_tier") or TIER
        plan = {"name": f"repair-{tid}", "title": f"Repair perma red tests (#{tid})", "unit": UNIT,
                "tasks": [{"key": f"f{n}", "title": f"Fix the perma red tests of {f}", "tier": tier,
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


def run_as_agent() -> int:
    """The script session: the task in ECHO_TASK_SCOPE."""
    sys.stdin.read()  # the prompt: nothing to read in it
    tid = int(os.environ["ECHO_TASK_SCOPE"])
    try:
        run(tid)
    except (flow.FlowError, flow.TaskError) as e:
        flow.tasks("move", str(tid), "blocked", "--reason", str(e)[-500:])
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        if argv[:1] == ["prepare"]:
            print(json.dumps(prepare(json.loads(sys.stdin.read()))))
            return 0
        if argv[:1] == ["finish"]:
            return 0  # nothing: the session does it all
        if not argv:
            return run_as_agent()
        print(__doc__)
        return 2
    except flow.FlowError as e:
        print(f"testsrepair: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
