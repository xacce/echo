"""Stale tests: what a merge into dev drafts (matt-flow's own handler of matt-flow:merged-dev), and the task type
tests-refresh (no model, draft only). Nothing without a test adapter (tests:adapters).

After each merge into the dev branch (merged-dev): tests the filler can pick (measured, not very-slow, classified) at
or below REFRESH_AT on dev and no refresh task in draft, open, work or repeat (a blocked one is a failed run, not a
person's work: it holds nothing back) -> a draft `tests-refresh`; the fast and medium tests whose measured times
(load-adjusted medians) add up, divided by `release_parallel` (1), over FASTER_SHARE of `budget_release` and no such
task that is not gone -> a draft "make the tests faster" (model tag medium). A draft a person dropped is not made again
for `draft_pause_hours` (24). Drafts only: a person releases them. With the tests setting test_deep_performance off
(the default) the refresh picks from every classified test and no "make the tests faster" draft is made.

tests-refresh (the runner calls `matt-flow step prepare`; the session is `matt-flow session`, a script agent): prepare reserves a slot on its own branch refresh/<id> at the dev branch's head. The session runs
`tests run --task --fill` there (nothing of the branch is its own, so only the filler runs: the lowest actuality on
dev, never very-slow, shuffled, within `budget_refresh`, 600 s); each test it lists to fix becomes a draft task
(commit, model tag medium, no chain label); the runs go to dev's actuality without decay (`tests merged refresh/ID --into
DEV --no-decay`: no code was merged); then the slot and the branch go and the task is done. A filler that did not run,
or a merge of the runs that failed: blocked, the slot and branch kept (the filler is not run again then).
matt-flow's settings: budget_refresh, budget_release, release_parallel, draft_pause_hours.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import flow

REFRESH = "tests-refresh"  # the task type
REFRESH_AT = 0.5  # a test at or below this actuality on dev is stale
REFRESH_BUDGET = 600  # seconds (`budget_refresh`): the refresh's run
RELEASE_BUDGET = 1800  # seconds (`budget_release`): the release's tests (the release task's own default)
FASTER_SHARE = 0.7  # fast and medium tests over this share of the release budget: a draft to make them faster
FASTER_TITLE = "make the tests faster"
PAUSE_HOURS = 24  # a dropped draft: not made again for this long (`draft_pause_hours`)
OPEN = ("draft", "open", "work", "repeat")  # a refresh task in these holds the next one back
def paused(listed: list[dict], mine) -> bool:
    """A task of `mine` that a person dropped lately: not made again yet."""
    hours = float(flow.settings().get("draft_pause_hours", PAUSE_HOURS))
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    for t in listed:
        if t["status"] == "dropped" and mine(t):
            try:
                if datetime.fromisoformat(t["updated"]) > since:
                    return True
            except (KeyError, TypeError, ValueError):
                continue
    return False


def merged_dev(api, payload: dict) -> None:
    """matt-flow:merged-dev {chain, commit}: the drafts a merge into dev makes (the module's doc)."""
    flow.bind(api)
    chain, commit = payload["chain"], payload["commit"]
    if not flow.has_tests():
        return
    r = flow.tests_cli("list", "--json", check=False)
    try:
        if r.returncode:
            raise ValueError
        rows = json.loads(r.stdout)
    except ValueError:
        raise flow.FlowError("`tests list --json` failed: " + (r.stdout + r.stderr).strip()[-flow.TAIL:])
    dev, cfg, listed = flow.dev_branch(), flow.settings(), flow.tasks("list") or []
    on = flow.deep()  # tests setting test_deep_performance: off, speeds pick nothing and no "faster" draft is made
    pool = [t for t in rows if (not on or t["speed"] not in (None, flow.NEVER)) and not t["problems"]]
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
    if on and total > FASTER_SHARE * budget and not any(t["title"] == FASTER_TITLE and t["status"] not in flow.GONE
                                                  for t in listed) \
            and not paused(listed, lambda t: t["title"] == FASTER_TITLE):
        worst = sorted(quick, key=lambda t: -t["median"])[:5]
        flow.tasks("add", FASTER_TITLE, "--model-tag", flow.TEST_MAINTENANCE_MODEL_TAG, "--label", "tests", "--body",
                   f"After {chain} was merged into {dev} (commit {commit}): the {len(quick)} fast and medium tests "
                   f"take {total:.0f}s by their measured times (load-adjusted medians, one after another, divided by "
                   f"`release_parallel` = {parallel:g}), over {FASTER_SHARE:.0%} of the release budget ({budget:g}s, "
                   "`budget_release`). The release runs them within it, so make the tests (or the code they run) "
                   "faster: never skip or loosen a test, never tag a speed. A test over its group's setup: put new "
                   f"tests into an existing group with the same preparation (`{flow.CLIENT} {flow.tests_unit()} groups "
                   "--all` shows the costs). The slowest by their medians:\n"
                   + "\n".join(f"- {t['id']}: {t['median']:.1f}s" for t in worst))


def refresh_branch(tid: int | str) -> str:
    return f"refresh/{tid}"


def prepare_refresh(data: dict) -> dict:
    if not flow.has_tests():
        raise flow.FlowError("a tests refresh runs the tests: there is no test adapter (tests:adapters)")
    task = data["task"]
    cwd = flow.slot_for(f"refresh{task['id']}", refresh_branch(task["id"]), flow.dev_branch())  # its own branch at dev
    if isinstance(cwd, str):
        return {"wait": cwd}
    flow.tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    return {"cwd": str(cwd), "input": REFRESH}


def run_refresh(tid: int) -> None:
    """The session of the task (the module's doc). The filler runs once: its report is kept in the section `filler`
    and the field `ran`, so a merge of the runs that failed is retried without another run."""
    task = flow.tasks("show", str(tid))
    cwd, dev, branch = Path(task["fields"]["slot"]), flow.dev_branch(), refresh_branch(tid)
    if not task["fields"].get("ran"):
        base = flow.chain_base(cwd, dev)  # fetches origin/<dev>
        flow.git("merge", "-q", "--ff-only", base, cwd=cwd)  # a slot kept from an earlier try: dev's head now
        budget = float(flow.settings().get("budget_refresh", REFRESH_BUDGET))
        rc, out = flow.suite(cwd, "--task", base=base, budget=budget, fill=True, whole=True)
        found = flow.filler_found(out)
        if found is None:
            flow.tasks("section", str(tid), "filler", f"The filler did not run (exit code {rc}). Its output:\n"
                       + out[-flow.TAIL:])
            flow.tasks("move", str(tid), "blocked", "--reason", "the filler did not run: see the section filler")
            return
        flow.tasks("section", str(tid), "filler", flow.filler_report(task, *found))
        flow.set_field(task, "ran", True)
    report = flow.section(flow.tasks("show", str(tid)), "filler")
    r = flow.tests_cli("merged", branch, "--into", dev, "--no-decay", check=False)
    if r.returncode != 0:  # the runs stand on the branch (and its slot): a person looks, then moves the task to open
        flow.tasks("section", str(tid), "merged", (r.stdout + r.stderr).strip()[-flow.TAIL:])
        flow.tasks("move", str(tid), "blocked", "--reason", "`tests merged --no-decay` failed: see the section "
                   "merged; the filler's runs are kept on the branch and run again no more")
        return
    flow.tasks("section", str(tid), "result", report)
    flow.echo("slots", "release", "--force", cwd=cwd, check=False)
    if not flow.worktree_of(branch):
        flow.git("branch", "-D", branch, cwd=flow.root(), check=False)
    flow.tasks("move", str(tid), "done")

