"""Stale tests: what an `echo:merged-dev` drafts, and the task type tests-refresh (no model, draft only).

    python _echo/echo.py run mattrefresh merged-dev CHAIN COMMIT   bound to `echo:merged-dev` by the bundle

After each merge into the dev branch (merged-dev): tests the filler can pick (measured, not very-slow, classified) at
or below REFRESH_AT on dev and no refresh task in draft, open, work or repeat (a blocked one is a failed run, not a
person's work: it holds nothing back) -> a draft `tests-refresh`; the fast and medium tests whose measured times
(load-adjusted medians) add up, divided by `release_parallel` (1), over FASTER_SHARE of `budget_release` and no such
task that is not gone -> a draft "make the tests faster" (tier middle). A draft a person dropped is not made again
for `draft_pause_hours` (24). Drafts only: a person releases them.

tests-refresh (the runner calls `mattrefresh.py prepare` with JSON on stdin; the session is this script, a script
agent): prepare reserves a slot on its own branch refresh/<id> at the dev branch's head. The session runs
`tests run --task --fill` there (nothing of the branch is its own, so only the filler runs: the lowest actuality on
dev, never very-slow, shuffled, within `budget_refresh`, 600 s); each test it lists to fix becomes a draft task
(commit, tier middle, no chain label); the runs go to dev's actuality without decay (`tests merged refresh/ID --into
DEV --no-decay`: no code was merged); then the slot and the branch go and the task is done. A filler that did not run,
or a merge of the runs that failed: blocked, the slot and branch kept (the filler is not run again then).
Settings: "mattflow" in _echo/config.json: budget_refresh, budget_release, release_parallel, draft_pause_hours.
"""
import json
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mattflow as flow  # noqa: E402

REFRESH = "tests-refresh"  # the task type
REFRESH_AT = 0.5  # a test at or below this actuality on dev is stale
REFRESH_BUDGET = 600  # seconds (`budget_refresh`): the refresh's run
RELEASE_BUDGET = 1800  # seconds (`budget_release`): the release's tests; the release task is not built yet
FASTER_SHARE = 0.7  # fast and medium tests over this share of the release budget: a draft to make them faster
FASTER_TITLE = "make the tests faster"
PAUSE_HOURS = 24  # a dropped draft: not made again for this long (`draft_pause_hours`)
OPEN = ("draft", "open", "work", "repeat")  # a refresh task in these holds the next one back
TESTS_MIN = 12  # `tests merged --no-decay` exists from this version of the tests bundle


def tests_version() -> int:
    path = flow.root() / "_echo" / "bundles.json"
    try:
        return int(json.loads(path.read_text(encoding="utf-8-sig"))["tests"]["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def need_tests() -> None:
    """Refused when the tests bundle is older than TESTS_MIN: the refresh's last step would fail after its run."""
    version = tests_version()
    if version < TESTS_MIN:
        raise flow.FlowError(f"the tests bundle is {version or 'not installed'}; the tests refresh needs {TESTS_MIN} "
                             "(`tests merged --no-decay`): `python _echo/echo.py bundle upgrade`")


def paused(listed: list[dict], mine) -> bool:
    """A task of `mine` that a person dropped lately: not made again yet."""
    hours = float(flow.config().get("draft_pause_hours", PAUSE_HOURS))
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    for t in listed:
        if t["status"] == "dropped" and mine(t):
            try:
                if datetime.fromisoformat(t["updated"]) > since:
                    return True
            except (KeyError, TypeError, ValueError):
                continue
    return False


def merged_dev(chain: str, commit: str) -> None:
    """The drafts a merge into dev makes (the module's doc)."""
    if not flow.has_tests():
        return
    need_tests()
    r = flow.echo("tests", "list", "--json", check=False)
    try:
        if r.returncode:
            raise ValueError
        rows = json.loads(r.stdout)
    except ValueError:
        raise flow.FlowError("`run tests list --json` failed: " + (r.stdout + r.stderr).strip()[-flow.TAIL:])
    dev, cfg, listed = flow.dev_branch(), flow.config(), flow.tasks("list") or []
    pool = [t for t in rows if t["speed"] not in (None, flow.NEVER) and not t["problems"]]
    stale = [t for t in pool if t["actuality"] <= REFRESH_AT]
    if stale and not any(t["type"] == REFRESH and t["status"] in OPEN for t in listed) \
            and not paused(listed, lambda t: t["type"] == REFRESH):
        budget = float(cfg.get("budget_refresh", REFRESH_BUDGET))
        flow.tasks("add", f"tests refresh: {len(stale)} test(s) at or below {REFRESH_AT:g} on {dev}",
                   "--type", REFRESH, "--label", "tests", "--body",
                   f"After {chain} was merged into {dev} (commit {commit}), {len(stale)} of {len(pool)} tests "
                   f"that a refresh can pick (measured, not {flow.NEVER}) are at or below actuality {REFRESH_AT:g} on "
                   f"{dev}. Released, this task runs, without a model, the filler over them on {dev}'s head: the "
                   f"lowest actuality first, shuffled, within {budget:g}s. Each test it finds failing becomes a "
                   "draft task to fix it, with the commit. Never released automatically.")
    budget = float(cfg.get("budget_release", RELEASE_BUDGET))
    parallel = max(1.0, float(cfg.get("release_parallel", 1)))
    quick = [t for t in rows if t["speed"] in ("fast", "medium") and t.get("median")]
    total = sum(t["median"] for t in quick) / parallel
    if total > FASTER_SHARE * budget and not any(t["title"] == FASTER_TITLE and t["status"] not in flow.GONE
                                                  for t in listed) \
            and not paused(listed, lambda t: t["title"] == FASTER_TITLE):
        worst = sorted(quick, key=lambda t: -t["median"])[:5]
        flow.tasks("add", FASTER_TITLE, "--tier", flow.FILLER_TIER, "--label", "tests", "--body",
                   f"After {chain} was merged into {dev} (commit {commit}): the {len(quick)} fast and medium tests "
                   f"take {total:.0f}s by their measured times (load-adjusted medians, one after another, divided by "
                   f"`release_parallel` = {parallel:g}), over {FASTER_SHARE:.0%} of the release budget ({budget:g}s, "
                   "`budget_release`). The release runs them within it, so make the tests (or the code they run) "
                   "faster: never skip or loosen a test, never tag a speed. A test over its group's setup: put new "
                   "tests into an existing group with the same preparation (`python _echo/echo.py run tests groups "
                   "--all` shows the costs). The slowest by their medians:\n"
                   + "\n".join(f"- {t['id']}: {t['median']:.1f}s" for t in worst))


def refresh_branch(tid: int | str) -> str:
    return f"refresh/{tid}"


def prepare_refresh(data: dict) -> dict:
    need_tests()
    task = data["task"]
    cwd = flow.slot_for(f"refresh{task['id']}", refresh_branch(task["id"]), flow.dev_branch())  # its own branch at dev
    if isinstance(cwd, str):
        return {"wait": cwd}
    flow.tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    return {"agent": "script", "model": str(Path(__file__).resolve()), "cwd": str(cwd), "input": REFRESH}


def run_refresh(tid: int) -> None:
    """The session of the task (the module's doc). The filler runs once: its report is kept in the section `filler`
    and the field `ran`, so a merge of the runs that failed is retried without another run."""
    task = flow.tasks("show", str(tid))
    cwd, dev, branch = Path(task["fields"]["slot"]), flow.dev_branch(), refresh_branch(tid)
    if not task["fields"].get("ran"):
        base = flow.chain_base(cwd, dev)  # fetches origin/<dev>
        flow.git("merge", "-q", "--ff-only", base, cwd=cwd)  # a slot kept from an earlier try: dev's head now
        budget = float(flow.config().get("budget_refresh", REFRESH_BUDGET))
        rc, out = flow.suite(cwd, "--task", base=base, budget=budget, fill=True, whole=True)
        found = flow.filler_found(out)
        if found is None:
            cause = ": a tests bundle older than 9, without --fill? `bundle upgrade`" if rc == 2 else ""
            flow.tasks("section", str(tid), "filler", f"The filler did not run (exit code {rc}{cause}). Its output:\n"
                       + out[-flow.TAIL:])
            flow.tasks("move", str(tid), "blocked", "--reason", "the filler did not run: see the section filler")
            return
        flow.tasks("section", str(tid), "filler", flow.filler_report(task, *found))
        flow.set_field(task, "ran", True)
    report = flow.section(flow.tasks("show", str(tid)), "filler")
    r = flow.echo("tests", "merged", branch, "--into", dev, "--no-decay", check=False)
    if r.returncode != 0:  # the runs stand on the branch (and its slot): a person looks, then moves the task to open
        flow.tasks("section", str(tid), "merged", (r.stdout + r.stderr).strip()[-flow.TAIL:])
        flow.tasks("move", str(tid), "blocked", "--reason", "`run tests merged --no-decay` failed: see the section "
                   "merged; the filler's runs are kept on the branch and run again no more")
        return
    flow.tasks("section", str(tid), "result", report)
    flow.echo("slots", "release", "--force", cwd=cwd, check=False)
    if not flow.worktree_of(branch):
        flow.git("branch", "-D", branch, cwd=flow.root(), check=False)
    flow.tasks("move", str(tid), "done")


def run_as_agent() -> int:
    """The script session: the task in ECHO_TASK_SCOPE. A line every minute keeps the runner from taking a long test
    run for a stuck session."""
    import os
    sys.stdin.read()  # the prompt: nothing to read in it
    tid = int(os.environ["ECHO_TASK_SCOPE"])
    stop = threading.Event()
    from mattflow_tests import beat
    threading.Thread(target=beat, args=(stop,), daemon=True).start()
    try:
        run_refresh(tid)
    except flow.FlowError as e:
        flow.tasks("move", str(tid), "blocked", "--reason", str(e)[-500:])
    finally:
        stop.set()
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    try:
        if argv[:1] == ["merged-dev"] and len(argv) == 3:
            merged_dev(argv[1], argv[2])
            return 0
        if argv[:1] == ["prepare"]:
            print(json.dumps(prepare_refresh(json.loads(sys.stdin.read()))))
            return 0
        if argv[:1] == ["finish"]:
            return 0  # nothing: the session does it all
        if not argv:
            return run_as_agent()
        print(__doc__)
        return 2
    except flow.FlowError as e:
        print(f"mattrefresh: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
