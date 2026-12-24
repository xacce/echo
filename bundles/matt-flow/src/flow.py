"""Matt's workflow: a plan becomes a chain of tasks; each task is worked, gets its test wishes, goes through an owner
check, its tests run and the work gets one answer (the check's notes and the tests' failures) or a PR into the chain's
branch, merged; the chain's hand-in runs the chain's tests, fills the
time left with other tests and opens the PR into the dev branch; the last three tasks merge it there (merge-dev,
post-merge-tests, land), no person involved.
Agents never run the test suite: they build and lint, and may run a test they fix alone (`tests run --id`, the only
selection the tests unit takes in a task's session); the suite runs here and what fails goes back to the agent.
With the tests unit's setting test_deep_performance off (the default) no speed or budget judges a test: a work's
tests task runs its own tests and then the filler (budget_fill, 120 s: the tests the dev branch ran longest ago; one
it finds failed goes to ARC, else back to the agent), chain-end runs the chain's tests with no budget and the filler in
budget_end, the release runs every test in one run with no budget; a hung test stops at the tests unit's test_timeout.
What the rest of this text says of speeds, too-slow, budgets killing a run and `pick` holds with it on.
A release, made by a person, runs the tests at release on dev and brings dev into the staging branch as a version.

    python _echo/client/echo.py matt-flow plan FILE.json      make the chain's draft tasks; prints their ids as JSON
    python _echo/client/echo.py matt-flow pick TASK ID ...    the tests a work task's agent chose to run instead of
                                                              the project's (when those did not fit the budget)
    python _echo/client/echo.py matt-flow finish-release TASK a release (done or blocked) runs its finish again
    python _echo/client/echo.py tasks add "Release" --type release    a release (tag high unless one is named)
The unit's other commands are the runner's: `step` (prepare, finish of every type here), `refresh` (tests-refresh's),
`session` (the script session of a task without a model) and `arc-result` (an ARC task's callback).

Plan file: {"name": "login", "title": "Login", "unit": "the unit of work the user agreed on", "tasks": [{"key":
"api", "title": "...", "model_tag": "medium", "body": "what to build, how we know it is done", "test_wishes": "...",
"after": ["other key"], "tests": ["NAME:ID"]}]}. `unit` (a text) and a model for every task are required, or the
plan is refused. Use `model_tag` and optional `agent_tags`. The unit goes into every work task and the chain-end
task as the section `unit`. `tests` (optional): the tests the task works on (e.g. perma
red ones it fixes), its field `repair_tests`: bound to it at its start (`tests owners bind`), so --task runs them
whatever their speed, and its tests task runs only its own tests, not the project's.
Every task becomes a `work` task, an `owner-check` task after it and a `tests` task after that (both with the field
`work`, the tests also `check`; the work names both in its fields `check` and `tests`); a task with `after` depends on
the tests tasks of those tasks; the last `chain-end` task depends on every tests task; then a `merge-dev` task (tag high) depends on the chain-end task, a `post-merge-tests` task on it and
a `land` task on that (both no model, the field `merge`; merge-dev names them in its fields `post_merge` and `land`,
`land` last): land is the chain's root, the one to release. The three hold the key `dev` (`exclusive` of their types), handed
from one to the next with no gap: merges into dev go one at a time, a release (keys `dev`, `staging`) apart from them.
Branch: chain/<name>. Owner checks, chain-end and script sessions have independent type defaults.
Priority (optional, an integer from -10 to 10, default 0; the runner takes a higher one more often): "priority" of
the plan (`{..., "priority": 1}`) is for every task without its own; a task's own (`"priority": 3`) is for its work,
tests and owner-check tasks; the chain-end, merge-dev, post-merge-tests and land tasks take the highest of them all,
so an urgent chain does not wait at the finish.
Exclusion keys (optional, the tasks unit's: never run together): "exclusive" of the plan (`{..., "exclusive": ["db"]}`)
is a key or a list of keys the chain holds from the first start of one of its tasks until the land task is done or
dropped; a task's own (`"exclusive": ["schema"]`) goes into the field `exclusive` of its work, tests and owner-check
tasks, which hand the keys over to each other with no gap (and on to the next plan task with the same key that comes
`after` it). Nothing else holding one of those keys runs at the same time. A key with spaces, commas or a NUL
character is refused before any task is made.

Types (tasks:types; the runner calls `matt-flow step prepare|finish`, the step's JSON on stdin):
- work: prepare reserves a slot on task/<id> from the chain's branch (all slots taken: wait) and gives the agent
  the task, the folder and the findings of the chain that matter for it (chosen by a cheap model). finish, when
  the task is done: first the test wishes (a section opening at `done`) go back to the same session; then
  uncommitted changes go back to it; then, before the tests, the tests on the task's branch that are in no owner
  catalog file and in a file the branch changed since the chain's branch become the task's, with its chain and areas
  (`tests owners record`: echo writes _echo/tests/owners/<id>.json and commits it on the branch, not the agent);
  a failure, or ids in no catalog file that are not the task's (they stay unowned), is the work's section `owners`,
  never red.
- tests: no model; the session (`matt-flow session`) runs as the agent in the work's slot: the work's own tests
  (`tests run --task`: those its chain owns in the owner catalog and its new ones, every speed), within the
  budget (5 min); then the project's tests but slow and very-slow (measured; an unmeasured test counts as very-slow
  outside its task), within the budget too; a work with given tests (`repair_tests`) runs only its own. The project's
  follow-up selection (the fast and medium run or the picked tests) leaves marked red tests out (`--no-marked`): they
  ran in the task's own round, if at all. Every
  test also has the time limit of its measured speed (the tests unit). It runs after the owner check, on the commit
  the check read (prepare waits for the work and the check to be done). Each run is read by its report (`tests run
  --report`): every test's own result by its full id, a marked red test as the tests unit expects it; a run again
  that does not report each of its tests is the flow's error, never a verdict. The work's own run over the budget:
  what finished in it is judged all the same; when a test of another task of the chain went bad or was cut in it,
  the work's own tests run again alone within the budget and the chain's ones the budget cut alone, bounded by
  test_timeout only, and the round goes on with their results; over again, or no such test: a failure (make them
  faster), in one answer with the round's other bad tests. The project's tests
  over the budget are not the agent's fault (the bad ones that finished are judged first): it chooses the tests that
  matter (`matt-flow pick`) and from then on those run instead, within budget_pick (3 min). Other tests too-slow:
  each runs again alone in what the budget has left (one run over its limit can be the load's); passed alone, it is
  not bad. Whose a red test is, in any of these runs, the owner catalog says (`tests owners --chain`), all in the
  same round: the work's (its catalog file; in its `--task` run also a test in no file, its new one) goes back to it.
  Another task's of the chain is run on the commit the work started from (the merge-base of its branch and the
  chain's): as the tests unit expects it there (passed; marked red, red), the work broke it and it goes back naming
  its owner task, in one answer with the work's own; bad there too, or unchecked there (skipped, missing, cut, not
  runnable: a verdict needs an actual pass), it is not the work's: it never goes back, it is a finding of the work
  (`tasks finding`, naming its owner; the chain end reads the chain's findings) and the tests task's field
  `chain_red` {commit, tests} keeps it, so later rounds at that commit leave it out of their runs (`tests run
  --skip-id`) and do not judge it again (the chain moved: again); the work goes on, and its PR's check excuses those
  tests (ECHO_TESTS_EXCUSED, pinned to the HEAD the tests ran on and that commit; the chain end's PR excuses none). It
  is never perma red: the chain owns it. An answer lists the round's bad tests that are not the work's apart (owner,
  why) and takes their result lines out of the run's output it carries. A timeout is named so in every answer ("timed
  out at test_timeout Ns"). Other red tests (the project's) and the chain's, with an
  ARC unit (the provider of matt-flow:arc), go to an `arc` task (the ARC unit's type; explicit where the unit takes
  it: each test's outcome from the run's report) that takes this task's place (`tasks spawn`: what waited for it
  waits for the ARC task) and runs them on that commit; this task is done. Without one the chain's run there in the
  work's slot (checked out at the commit, `--allow-missing`: an id it does not list is missing, the others run; then
  back on the work's branch) and the project's go back to the work. The ARC task's callback (`matt-flow
  arc-result`): a test as expected there failed by the work's change; the chain's other ones are as above; a
  project's one that was too-slow there too is not the work's and not red (nothing is done); one bad there too is not
  the work's: perma red (`tests perma add`, committed on the work's branch, so it leaves the selection there and the
  dev branch's with the chain's merge); one unchecked there goes back to the work, said so. A request that ended with
  an error (the comparison failed: the arc task asks again a few times, then hands it over with `error`) leaves every
  test unchecked, said with the error; the work's own red tests of the round go back all the same. Then a new tests
  task takes the ARC task's place (the work's field `tests` names it).
  Before the tests the chain's branch is merged into the work's (tasks merged into the chain since this one
  started; the setting `merge`'s rules resolve what they can): the tests run on what the PR merges and the PR merges
  clean; a conflict left stays under way in the work's folder and goes back as the answer. The chain moved during the
  tests: this task opens again and runs on it.
  The answer: the owner check asks for changes (CHANGES, within 3 rounds), the chain's merge left conflicts or the
  tests fail (or ARC found tests the work broke): the work gets one section `answer`: the check's notes, then "the automatic system also ran your
  tests" and what failed (rework first, then fix the tests against the new code); the work repeats in its session,
  the tests open again; the check opens again (it reviews the changed work, then the tests run) only when its notes
  went back and its next notes still would (fewer than 3 rounds of CHANGES): a round of red tests alone never runs the
  check again; 99 rounds of failed tests: blocked. Neither: the PR into the chain's branch (`pr open`, the slot kept; refused: back to the work, 5
  times: blocked), merged, the work's slot freed; done. Without a test adapter (no contribution to tests:adapters): only the check and the PR. After
  the work's own tests ran (not when killed) the work gets the section `group cost`: the costliest groups of its
  tests (wall time against the sum of the tests' times, and the groups' setup); a note, never a failure.
- owner-check: an agent reads the work (the task, its result, the diff) and writes its opinion: OK, or CHANGES and
  its notes in a teammate's words; the round is counted. The tests task after it answers the work. Cache TTL 5m
  (one prompt).
- chain-end: in a slot on the chain's branch the agent makes sure everything works together. finish: the chain's
  tests (`--task` against the dev branch, named as the base), fast and medium only, within budget_end (600 s). A run
  whose only failures are too-slow runs those again alone, one by one (other tasks run beside the hand-in: a time
  under that load is no verdict), while at least RERUN_FLOOR of budget_end is left; passed alone counts as green.
  Too-slow alone too, or no time left for it: back to the agent (it may be load). Over budget_end: back to the
  agent to make them faster (the chain owns its tests). Red: back to it (99 rounds, as before: blocked).
  Green: the filler (`tests run --fill`, the same selection) gets the time left, but at least 3 tests, so the
  hand-in may run past budget_end by their time; each test it lists to fix (failed, order-dependent, flaky, too-slow)
  becomes a draft task with the commit, the tag medium and the chain's label (a label only, no dependency); a task
  not gone with the same title gets this chain's commit in its section `seen again` instead. The filler never
  blocks; its lines go into the section `filler`, and so does a filler that did not run. Then the PR of the chain's
  branch into the dev branch (its pre-pr check skips slow and very-slow). Slow tests run at release (the type
  release below), not in a chain.
- merge-dev: the agent (tag high: alone on a shared branch, it must not lose a change) merges the dev branch into
  the chain's branch for the chain-end's PR into dev. One at a time, against a release too: the key `dev` (the
  runner starts no task whose key another holds; a blocked one keeps holding it). prepare: a slot on the chain's
  branch; the dev branch is merged into it there (a merge commit, never a rebase); conflicts are left for the agent to
  resolve, keeping both sides. finish: the merge concluded (no merge under way, nothing uncommitted, dev's commit
  inside, no conflict marker in the files that were in conflict) and no change lost, the chain's or dev's (a file one
  side changed may not end as the other's version, every line either side added must still be there; a file the agent
  names in `changed_on_purpose` is spared), or back to the agent; then, when the project has a tests unit,
  `tests owners base` runs on the chain's branch and base.json (with its store stamp) is committed there with the
  merge, so every test in no catalog file on either side is base and no later hand-in names it unowned; nothing
  without a tests unit. A base.json conflict unions both sides' records, never taking one side (no discovery there;
  merge-dev refreshes it from the merged tree at its finish and after every clean dev advance before the tests). The
  refresh keeps the tests it takes out of the chain's task selection in `owners_required`, so its required run still
  runs them, and advances `merge_head` only over its own commit (an agent's commits past the merge stay the agent's).
  The slot stays for the two tasks after it.
  On the merge rail first (see the rail's functions, sync rides it too): after the merge, rules from the setting `merge` resolve what they
  can (`union`: both sides' lines; `version`: a lone `"version": "N"` conflict takes the higher plus one;
  `regenerate`: files made again by commands once nothing else is open). Nothing left: the merge is committed, the
  task done with no agent (field `mechanical`; its finish checks it as an agent's). Else, and when such a merge comes
  back (tests red, dev moved with conflicts), it spawns a merge-dev task for an agent in its place (`tasks spawn`:
  its fields, the notes, a section `merge plan`; field `resolved_by` here, which post-merge-tests and land follow
  to their merge) and is done. The tag: the highest of the files left by `model_tags` rules ([{"glob", "model_tag"}],
  else `default`, high), one up past `escalate_hunks` conflicts.
- post-merge-tests: no model; a script session in merge-dev's slot. Dev is fetched again before the tests and after
  them: what came in meanwhile is merged (conflicts: back to merge-dev) and tested. The tests run when the merge moved
  the chain, under chain-end's rules (budget_end, too-slow alone, red's rounds: counted here, blocked here); the filler
  only when the agent changed something. They are `--task`: the tests the chain owns (its tasks' catalog files); a dev
  test over code the chain changed runs only when the filler picks it. Red, over the budget or too-slow: back to merge-dev with
  the reason (its section `tests`), this task and land open again and run after it. Dev moving on 3 times during the
  tests, or git failing: again later (as land's retries).
- land: no model; a script session. Dev is fetched once more: moved with conflicts, back to merge-dev; moved cleanly,
  post-merge-tests runs again first (an attempt). Then the branch is pushed and the PR merged with a merge commit
  (`--merge`, merge-dev's result as the body; `--match-head-commit`: only the commit tested lands; never
  `--delete-branch`: gh's own cleanup differs by version, a newer gh removes the slot's worktree holding the branch, so
  the branch is deleted by the steps after the merge; git then holds the chain's head as an ancestor of dev; a zero
  exit is a merge only when the PR is MERGED: a base branch with a merge queue gets the PR queued, blocked for a
  person; dev moving after the last fetch is closed only by
  branch protection, "require branches to be up to date"). Refused: closed, or a permission, review or "merge commits
  are not allowed" (a repository that does not take merge commits, or requires a linear history) a person fixes:
  blocked; dev moved with conflicts: back to merge-dev; else (dev moved cleanly, a status check, git or gh failing):
  it runs again after a wait (merge_retry_seconds times the attempts); 5 attempts in all, then blocked.
  After the merge (merge-dev's field `merged`, its slot freed), each once: `tests merged CHAIN --into DEV`
  (--conflicts when there were any), the point `matt-flow:merged-dev` {chain, commit} (the PR's merge commit, from gh; dev's
  head when gh cannot name it), then the chain's branch deleted; each step is written into land, a failing one never
  undoes the merge. A PR merged already, or a land cut short: move land to open, only what is left runs.
- release: made and released by a person (`tasks add "Release" --type release`, tag high by default:
  `model_tag` of its type); it holds the keys `dev` and `staging` from its start until done or dropped (blocked too:
  `tasks show` of the next says `waits for dev held by #N`; finish that one or drop it), so releases go one at a
  time and no merge into dev runs meanwhile. prepare: a slot on its own branch release/<id> made from
  dev (dev itself may be checked out anywhere, e.g. main in the person's checkout). Staging not in dev (a merge back
  that failed): merged in first, conflicts to the agent. The commit and the number of tests at the start are kept
  (fields start, test_count). The agent reads what came into dev since the last version, builds and lints, names the
  bump when the versioning needs one (semver without a bump script: the field `bump`) and hands in. finish: the slot
  on its branch (else blocked), nothing uncommitted, `versions next` works (else back to the agent); dev as it is now
  merged in (conflicts: back to the agent; the tests dev added or removed move test_count); then the tests not
  measured yet (`--unmeasured`), every fast, medium and slow test and every test tagged `staging` (any speed,
  very-slow too: three runs, one budget_release, 1800 s); a very-slow test not tagged `staging` never. No tests
  unit, no test run, a test left unmeasured: blocked, never green; what ran goes into the section `gate`. Only
  too-slow: each runs again alone (as at the hand-in; the budget running out meanwhile is over it); still too-slow:
  back. Over budget_release: back to the agent (tests never measured before named; the costliest groups shown) to
  make the tests faster in its slot and commit.
  Red: back, 5 times, then blocked (a blocked count starts again). Green: the commits the release adds to dev go into
  the section `commits` (nobody reviews them); fewer tests than at the start: blocked; else the branch becomes dev
  (pushed to origin's dev; no origin: the local dev moves on; dev moved meanwhile: merged in and tested again,
  MAX_DEV_ROUNDS, then blocked), its runs count for dev (`tests merged`) and the commit is kept (field tested). The tested commit is merged into the staging branch in the
  folder that holds it (clean, e.g. the main checkout), else in the slot (a failure there leaves the slot on its
  branch again); a conflict there aborts that merge and blocks (a person merges); then `versions make` there
  (versions:new-version, the tag, the push, versions:published; the version is the tag's; nothing to release: the
  merge is pushed, no version). The version made but its push or versions:published failed: blocked with the cause
  (the whole output in the section `release`); the finish again takes up the version made with this release's key
  (`versions make --key`, `versions made`: no other tag), pushes what origin lacks and runs `versions publish` for it
  (its handlers may run twice), never a second version; origin moved on without it: blocked, a person merges that
  into staging and the finish pushes it. Then staging is merged back into dev (dev moved: merged and pushed again,
  3 rounds; a failure is only written down, the next release merges it first). The slot and the branch are released.
  Blocked, or done again: `matt-flow finish-release TASK` runs the finish again with no agent; with the tested
  commit, only the staging step.
- sync (`tasks chain ID sync`, by hand: in the normal flow a chain meets dev at merge-dev): the chain is
  suspended; prepare waits until no step of it runs (session or finish; the runner's status unreadable: it waits
  too), tag high by default
  (`model_tag` of its type); refuses a local chain branch diverged from origin's, then in the folder of the chain's branch (its slot,
  else one reserved, else, all slots taken, a worktree in <project>.sync/ID) the agent merges dev into the chain's
  branch and into the branches of its work tasks still in progress held by a clean folder, resolves the conflicts. Branches with uncommitted changes or no folder are skipped.
  The merge rail goes first : it merges dev into each branch by merge-dev's rules (the setting `merge`), commits; all merged, the sync is done without an agent (its finish below). Else, or when its finish
  sends it back, it spawns the agent's sync task (the tag from what is left; the chain waits for that one) which
  takes the folders as they are, and is done.
  finish: every branch must hold dev, nothing uncommitted or half merged (else back to the agent); the tests of
  each merged branch (`--task` against dev, but very-slow) run; red goes back to it, in a task's branch only tests
  that passed at prepare, before the merge (a task's unfinished work is not the sync's). Green: the branches are pushed,
  each task learns what happened to its branch (section "dev merged" / "dev not merged"), the result lists the
  skipped ones and the tasks' tests red before and after, the slot or worktree it took freed (a dropped sync's: by
  the next prepare that takes a folder), the sync moved to done (tasks 17 keeps a handed-in task in work until its
  finish passed; a chain is marked synced only once its sync is done), `tasks chain ROOT synced`: the chain
  resumes by itself unless it was suspended by hand.
- tests-refresh: stale tests (see refresh.py): a draft after a merge into dev, a script session, no model.
The dev branch is pr's setting `dev` (default: the main branch): chains start from it and their
last PR goes into it; a sync pulls it.
Settings include findings_agent_tags, findings_model_tag, budget (300 seconds), budget_pick (180 seconds), budget_end (600 seconds),
merge_retry_seconds (60), budget_release (1800 seconds); refresh.py has its own (budget_refresh, release_parallel, draft_pause_hours). A budget counts wall seconds by default; with the tests
unit's setting `load_cap` > 1, measured CPU load by other processes discounts it up to `load_cap` (disk contention
does not; without a load sample the wall time counts in full); one budget over several runs (the hand-in and its
reruns alone, the release's three runs) spends what each run's `budget:` line says.
"""
import fnmatch
import io
import json
import math
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

from echo_ext.pr import branches, gh as prgh, pr
from echo_ext.slots import slots, state
from echo_ext.tasks.exclusion import keys_of, keys_problem
from echo_ext.tasks.runs import Runs
from echo_ext.tasks.store import GONE, SCOPE_ENV, Store, TaskError, Workflow, priority_problem, selection
from echo_ext.tests import engine as tests_engine
from echo_ext.versions import versions

API = None  # the unit's api: every entry (a command, a handler) binds it first
CLIENT = "python _echo/client/echo.py"
MECHANICAL = {"mechanical": True, "agent_tags": ["matt-flow"]}
MAX_ROUNDS = 3
MAX_PR = 5
MAX_TEST_ROUNDS = 99  # red tests: the agent fixes them round by round (as it always was)
RERUN_FLOOR = 15.0  # seconds: less left in budget_end and a too-slow test is not run again alone (the slow limit)
TAIL = 3000  # of a tests run's output, what goes back to an agent
NEVER = "very-slow"  # tests of this speed run here only as a work task's own tests
UNOWNED = "owners: unowned "  # `tests owners record`'s line naming ids in no catalog file that are not the task's
BUDGET_FILL = 120  # seconds: the filler's window at a work's tests task (test_deep_performance off)
BUDGET, BUDGET_PICK, BUDGET_END = 300, 180, 600  # seconds (wall by default; CPU load discounted with tests load_cap > 1): a run over it is killed
BUDGET_RELEASE = 1800  # seconds: the release's tests together
BUDGET_RULE = ("wall seconds by default; with the tests setting load_cap > 1, measured CPU load from other processes "
               "discounts it up to load_cap")
RELEASE_SELECT = (("--unmeasured",), ("--not", "very-slow"), ("--tag", "staging"))  # 3 runs, 1 budget: no union
FAST = ("--not", "slow", "--not", "very-slow")  # after a work's own tests: the project's fast and medium ones
NOTHING = 3  # `versions next|make` exit code: nothing to release
END_NOT = ("slow", "very-slow")  # chain-end runs the chain's fast and medium tests; slow ones run at release
FILLER = "filler at "  # tests.py: the first line of the filler's section, `filler at COMMIT: ...`
TEST_MAINTENANCE_MODEL_TAG = "medium"  # drafts from filler failures and refresh speed reports
FILLER_TITLES = {"failed": "fix test {}: it fails", "order-dependent": "fix test {}: it leaks state",
                 "flaky": "fix test {}: it is flaky", "too-slow": "make test {} faster"}  # the last as tests.py's
OVER = 3  # `tests run` exit code: over the budget
MERGE_MODEL_TAG = "high"  # merge-dev: merges into a shared branch alone, resolves conflicts, must not lose a change
MERGED_DEV = "matt-flow:merged-dev"  # called after the merge into the dev branch: {chain, commit}
MERGE_RETRY = 60.0  # seconds, times the attempts so far: a merge-dev finish tried again without the agent
SHORT_TTL = "5m"  # one-prompt tasks: the cache is not read again an hour later
KEEP = {slots.KEEP_ENV: "1"}  # the work's slot stays until its owner check accepts it
LAND_BODY = "Push {chain} and merge its PR into the dev branch (a merge commit)."  # the land task's body


class FlowError(Exception):
    pass


def bind(api) -> None:
    """The unit's api for this process: every entry calls it first."""
    global API
    API = api


def root() -> Path:
    """The main checkout of the clone (where the chains' branches are made and git's worktrees listed)."""
    return state.layout(API)[0]


def settings() -> dict:
    return API.settings


def tests_info() -> dict | None:
    """The tests unit for the flow: {unit (whose commands run the project's tests), perma (the file `tests perma add`
    writes, from the project's root), marks (the folder of `tests red add`'s marks, from the root), base (base.json of
    the owner catalog, from the root)}; None: no test adapter in the set (nothing to run), the flow is the check and
    the PR."""
    if not API.point("tests:adapters").values():
        return None
    unit = API.of("tests")
    perma = unit.store("perma").path / tests_engine.PERMA
    base = unit.store("owners").path / f"{tests_engine.BASE}.json"
    return {"unit": "tests", "perma": perma.relative_to(API.project.root).as_posix(),
            "marks": unit.store("marks").path.relative_to(API.project.root).as_posix(),
            "base": base.relative_to(API.project.root).as_posix()}


def deep() -> bool:
    """The tests unit's setting test_deep_performance (off by default): speeds and budgets judge the tests. Off: no
    run is killed by a budget or sent back as too slow, nothing is selected by speed; budgets only size the filler."""
    try:
        return bool(API.of("tests").settings.get("test_deep_performance", False))
    except Exception:  # no tests unit: nothing runs anyway
        return False


def tests_unit() -> str | None:
    info = tests_info()
    return info["unit"] if info else None


def has_tests() -> bool:
    return tests_unit() is not None


def ignored() -> tuple[str, ...]:
    """What `dirty` overlooks: echo's usage stats, written into a worktree by every `prompt` (catalog's store `hits`)."""
    hits = API.of("catalog").store("hits").path
    try:
        return (hits.relative_to(API.project.root).as_posix() + "/",)
    except ValueError:
        return ()


def _in_process(args: tuple[str, ...], where: Path, env: dict):
    """A unit command of the flow's own set in this process, in the worktree at `where`; None: the client starts it
    (a unit or command not in the set, no runtime, or a folder that is not a worktree). Returns what a client call
    does: stdout, stderr and the exit code, with core's dispatch and error mapping."""
    global API
    rt = getattr(API, "_rt", None)
    if rt is None or len(args) < 2:
        return None
    u = rt.by.get(args[0])
    if u is None or args[1] not in u.commands:  # the client gives its own message for a name it does not know
        return None
    try:
        scope = API.scope(where)
    except (API.EchoError, OSError):
        return None
    try:
        out_file, err_file = tempfile.TemporaryFile(buffering=0), tempfile.TemporaryFile(buffering=0)
    except OSError:
        scope.close()
        return None
    out_wrap = err_wrap = None
    saved_fds = []
    saved_api = API
    saved_env, saved_cwd = os.environ.copy(), os.getcwd()
    saved_out, saved_err, saved_argv = sys.stdout, sys.stderr, sys.argv
    rc, out, err = 1, "", ""
    try:
        for stream in (saved_out, saved_err):
            try:
                stream.flush()
            except Exception:
                pass
        out_wrap = io.TextIOWrapper(out_file, encoding="utf-8", errors="replace", newline="\n",
                                    line_buffering=bool(getattr(saved_out, "line_buffering", False)))
        err_wrap = io.TextIOWrapper(err_file, encoding="utf-8", errors="replace", newline="\n",
                                    line_buffering=bool(getattr(saved_err, "line_buffering", False)))
        for fd, target in ((1, out_file), (2, err_file)):  # children inherit the capture too
            try:
                saved = os.dup(fd)
            except OSError:
                continue
            saved_fds.append((fd, saved))
            try:
                os.dup2(target.fileno(), fd)
            except OSError:
                pass
        sys.stdout, sys.stderr = out_wrap, err_wrap
        os.chdir(where)
        os.environ.clear()
        os.environ.update(env)
        sys.argv = [str(Path(where) / "_echo" / "client" / "echo.py"), *args]
        try:
            rc = API.dispatch(args, scope)
        finally:
            for stream in (out_wrap, err_wrap):
                try:
                    stream.flush()
                except Exception:
                    pass
    finally:
        sys.stdout, sys.stderr, sys.argv = saved_out, saved_err, saved_argv
        API = saved_api
        try:
            os.chdir(saved_cwd)
        finally:
            os.environ.clear()
            os.environ.update(saved_env)
            for fd, saved in reversed(saved_fds):
                try:
                    os.dup2(saved, fd)
                finally:
                    os.close(saved)
            for wrap in (out_wrap, err_wrap):
                if wrap is not None:
                    try:
                        wrap.detach()
                    except Exception:
                        pass
            try:
                out_file.seek(0)
                out = out_file.read().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
            finally:
                out_file.close()
            try:
                err_file.seek(0)
                err = err_file.read().decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
            finally:
                err_file.close()
            scope.close()
    return subprocess.CompletedProcess(list(args), rc, out, err)


def echo(*args: str, cwd: Path | None = None, env: dict | None = None, check: bool = True):
    """A unit's command (`UNIT COMMAND ARGS`) in the flow's own set in process, scoped to the folder's worktree
    (default: the main checkout), out of the task's scope (a step acts for the flow, not as the task's agent); a unit
    or command not in the set runs by the client of the folder."""
    e = {**API.env(), "PYTHONIOENCODING": "utf-8", **(env or {})}
    e.pop(SCOPE_ENV, None)
    where = cwd or root()
    r = _in_process(args, where, e)
    if r is None:
        r = subprocess.run([sys.executable, str(where / "_echo" / "client" / "echo.py"), *args], cwd=where,
                           capture_output=True, text=True, encoding="utf-8", env=e)
    if check and r.returncode != 0:
        raise FlowError(f"{' '.join(args[:2])}: {(r.stdout + r.stderr).strip()}")
    return r


def tests_cli(*args: str, **kw):
    """A command of the tests unit, as `echo`; refused without a test adapter (nothing to run)."""
    unit = tests_unit()
    if unit is None:
        raise FlowError("no test adapter (no contribution to tests:adapters): no tests to run")
    return echo(unit, *args, **kw)


def tasks(*args: str):
    out = echo("tasks", *args, "--json").stdout
    return json.loads(out) if out.strip() else None


def temp_text(text: str) -> Path:
    """A temporary UTF-8 file holding `text`, for a command that takes bulk data with a file option."""
    fd, path = tempfile.mkstemp(prefix="echo-", suffix=".txt")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    return Path(path)


def git(*args: str, cwd: Path, check: bool = True, env: dict | None = None) -> str:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, **(env or {})})
    if check and r.returncode != 0:
        raise FlowError(f"git {' '.join(args)}: {(r.stderr or r.stdout).strip()}")
    return r.stdout.strip()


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
    problem = priority_problem(item["priority"])
    if problem:
        raise FlowError(f"{what}: {problem}")
    return item["priority"]


def plan_keys(item: dict, what: str) -> list[str]:
    """The exclusion keys a plan file gives `item` (a task or the plan): a key or a list of keys; refused when bad."""
    if "exclusive" not in item:
        return []
    problem = keys_problem(item["exclusive"])
    if problem:
        raise FlowError(f"{what}: {problem}")
    keys = keys_of(item["exclusive"])
    if any("\x00" in k for k in keys):
        raise FlowError(f"{what}: exclusive: an exclusion key must not contain a NUL character: "
                        f"got {json.dumps(item['exclusive'])}")
    return keys


def plan(path: Path) -> dict:
    if not path.is_file():
        raise FlowError(f"plan file not found: {path}")
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as e:
        raise FlowError(f"plan file is not UTF-8: {path}: byte {e.start}: {e.reason}") from None
    try:
        p = json.loads(text)
    except json.JSONDecodeError as e:
        raise FlowError(f"plan file is not valid JSON: {path}: line {e.lineno}, column {e.colno}: {e.msg}") from None
    if not isinstance(p, dict):
        raise FlowError(f'plan file is not a JSON object: {path}: it needs "unit" and "tasks"')
    items = p.get("tasks") or []
    keys = [t["key"] for t in items]
    if len(set(keys)) != len(keys):
        raise FlowError("task keys must be unique")
    if not str(p.get("unit") or "").strip():
        raise FlowError('the plan needs "unit": the unit of work derived and agreed with the user (plan-tasks skill)')
    defaults = Workflow(API.of("tasks")).defaults.get("work", {})
    for t in items:
        try:
            tags = selection({**defaults, **t})
            if "model_tag" not in tags:
                raise TaskError("work needs a model_tag")
        except TaskError as e:
            raise FlowError(f"task {t['key']!r}: {e}") from None
    for t in items:
        for k in t.get("after", []):
            if k not in keys:
                raise FlowError(f"task {t['key']!r}: unknown `after` key {k!r}")
    default = plan_priority(p, "plan")
    chain_keys = plan_keys(p, "plan")
    if chain_keys and os.environ.get(SCOPE_ENV):
        raise FlowError("plan: a chain's exclusion keys are the user's call, not set from a task run; "
                        "remove `exclusive` from the plan (a task's own is allowed)")
    for t in items:
        plan_priority(t, f"task {t['key']!r}")  # refused before anything is made
        plan_keys(t, f"task {t['key']!r}")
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
    unit = str(p["unit"]).strip()
    name = slug(p.get("name") or p.get("title") or "")
    chain = f"chain/{name}"
    label = f"chain:{name}"
    made: dict[str, dict] = {}
    bulk_tasks = API.of("tasks").unit.contract >= 3  # --body-file and --field-file keep bulk data off argv
    token_args = ["--field", f"plan_token={json.dumps(p['token'])}"] if p.get("token") else []
    for k in order:
        t = next(x for x in items if x["key"] == k)
        prio = plan_priority(t, f"task {k!r}", default)
        extra = ["--field", f"priority={prio}"] if prio else []
        task_keys = plan_keys(t, f"task {k!r}")
        if task_keys:  # its work, owner check and tests hold them in a row: each hands them over to the next
            extra += ["--field", "exclusive=" + json.dumps(task_keys)]
        args = ["add", t["title"], "--type", "work", "--label", label, "--field", f"chain={chain}", *extra,
                *token_args]
        temp = []
        try:
            body = t.get("body") or t["title"]
            if bulk_tasks:
                temp.append(temp_text(body))
                args += ["--body-file", str(temp[-1])]
            else:
                args += ["--body", body]
            for d in t.get("after", []):
                args += ["--dep", str(made[d]["tests"])]
            for key, value in selection(t, required=False).items():
                args += ["--field", f"{key}={json.dumps(value)}"]
            if t.get("tests"):
                if bulk_tasks:
                    temp.append(temp_text(json.dumps(list(t["tests"]))))
                    args += ["--field-file", f"repair_tests={temp[-1]}"]
                else:
                    args += ["--field", "repair_tests=" + json.dumps(list(t["tests"]))]
            w = tasks(*args)["id"]
        finally:
            for path in temp:
                path.unlink(missing_ok=True)
        tasks("section", str(w), "unit", unit)
        if t.get("test_wishes"):
            tasks("section", str(w), "test wishes", t["test_wishes"], "--opens-at", "done")
        h = tasks("add", f"Owner check: {t['title']}", "--type", "owner-check", "--label", label,
                  "--field", f"chain={chain}", "--field", f"work={w}", "--field", f"ttl={SHORT_TTL}",
                  *extra, *token_args, "--dep", str(w))["id"]
        ts = tasks("add", f"Tests: {t['title']}", "--type", "tests", "--label", label, "--field", f"chain={chain}",
                   "--field", f"work={w}", "--field", f"check={h}", *extra, *token_args, "--dep", str(h))["id"]
        tasks("field", str(w), "check", str(h))
        tasks("field", str(w), "tests", str(ts))
        made[k] = {"work": w, "check": h, "tests": ts}
    # the chain's end goes with the most urgent task of the chain, or the chain waits at the finish
    last = max([plan_priority(t, "", default) for t in items] + ([default] if "priority" in p else []), default=default)
    extra = ["--field", f"priority={last}"] if last else []
    end_args = ["add", f"Finish: {p.get('title') or name}", "--type", "chain-end", "--label", label,
                "--field", f"chain={chain}", *extra, *token_args, "--body", f"Bring {chain} to the dev branch."]
    for m in made.values():
        end_args += ["--dep", str(m["tests"])]
    end = tasks(*end_args)["id"]
    tasks("section", str(end), "unit", unit)
    # into dev: three tasks holding the key `dev` (their types' exclusive), handed along with no gap from the merge to the landing
    title = p.get("title") or name
    merge = tasks("add", f"Merge into dev: {title}", "--type", "merge-dev", "--label", label,
                  "--field", f"chain={chain}", *extra, *token_args, "--dep", str(end),
                  "--body", f"Merge the dev branch into {chain} for its PR into the dev branch.")["id"]
    tested = tasks("add", f"Tests after the merge: {title}", "--type", "post-merge-tests", "--label", label,
                   "--field", f"chain={chain}", "--field", f"merge={merge}", *extra, *token_args, "--dep",
                   str(merge), "--body", f"The chain's tests on {chain} with the dev branch merged in.")["id"]
    land = tasks("add", f"Land: {title}", "--type", "land", "--label", label, "--field", f"chain={chain}",
                 "--field", f"merge={merge}", *extra, *token_args, "--dep", str(tested),
                 "--body", LAND_BODY.format(chain=chain))["id"]
    tasks("field", str(merge), "post_merge", str(tested))  # the new shape: its tests and its landing are tasks of their
    tasks("field", str(merge), "land", str(land))  # own; `land` last, the mark of that shape (split)
    if chain_keys:  # the chain's root is the land task: its keys hold until it is done or dropped
        # -- before the keys: one may start with `-`; --json goes before it (tasks' helper would put it after `--`)
        echo("tasks", "chain", "--json", str(land), "exclusive", "--", *chain_keys)
    return {"chain": chain, "end": end, "merge": merge, "post_merge": tested, "land": land, "tasks": made,
            "release": f"{CLIENT} tasks release {land}"}


# --- git: the chain's branch and the slots ---

def has_origin(cwd: Path) -> bool:
    return "origin" in git("remote", cwd=cwd).split()


def dev_branch(which: str = "dev") -> str:
    """The project's dev (or staging) branch (pr's settings `dev`, `staging`; empty: the main branch)."""
    try:
        return branches.role(API, which)
    except API.EchoError as e:
        raise FlowError(str(e))


def ensure_chain(chain: str) -> None:
    """The chain's branch exists (on origin when there is one), made from the dev branch."""
    main = root()
    if has_origin(main):
        if git("ls-remote", "--heads", "origin", chain, cwd=main):
            return
        try:
            start = branches.base(API)  # fetches origin/<dev>; says so when origin lacks it
        except API.EchoError as e:
            raise FlowError(str(e))
        git("push", "-q", "origin", f"{start}:refs/heads/{chain}", cwd=main, env={pr.PUSH_ENV: "1"})
    elif not git("branch", "--list", chain, cwd=main):
        dev = dev_branch()
        if not git("rev-parse", "--verify", "--quiet", f"refs/heads/{dev}", cwd=main, check=False):
            raise FlowError(f"the dev branch '{dev}' (pr's setting dev) does not exist")
        git("branch", chain, dev, cwd=main)


def worktree_of(branch: str) -> Path | None:
    path = None
    for line in git("worktree", "list", "--porcelain", cwd=root()).splitlines():
        if line.startswith("worktree "):
            path = Path(line.split(" ", 1)[1])
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def merge_slot_name(chain: str) -> str:
    """The reservation of a chain's merge slot: named by the chain, not by a task, so the merge-dev task, the task it
    hands the merge to (`resolved_by`) and land all reserve, find and free the same one."""
    return f"merge-{chain}"


def slot_for(task_name: str, branch: str, base: str) -> Path | str:
    """The folder holding `branch` (reserving a slot when none does); a str says why to wait: slots' line naming
    each slot (who holds it; an unprepared one's reason and next try), the runner's wait reason."""
    clear_left_syncs()  # a dropped sync's folder would hold the chain's branch for the chain's next steps
    path = worktree_of(branch)
    if path:
        return path
    r = echo("pr", "start", task_name, "--branch", branch, "--base", base, check=False)
    if r.returncode != 0:
        text = (r.stdout + r.stderr).strip()
        why = slots.wait_reason(text)
        if why:
            return why
        raise FlowError(text)
    path = worktree_of(branch)
    if path is None:
        raise FlowError(f"no folder holds {branch} after `pr start`")
    return path


def dirty(cwd: Path) -> list[str]:
    lines = git("status", "--porcelain", "--untracked-files=all", cwd=cwd).splitlines()
    return [l for l in lines if not l[3:].strip('"').startswith(ignored())]


# --- findings ---

def chain_findings(task: dict) -> list[str]:
    chain = task["fields"].get("chain")
    out = []
    for t in (tasks("list", "--label", f"chain:{chain.split('/', 1)[1]}") or []) if chain else []:
        if t["id"] != task["id"]:
            out += [f"(task #{t['id']}) {f['text']}" for f in t["findings"]]
    return out


def select_findings(task: dict, findings: list[str]) -> str:
    """A cheap model keeps the findings that matter for this task, compressed; "" when none."""
    if not findings:
        return ""
    from echo_ext.agents import client
    cfg = settings()
    prompt = ("You filter notes. You do not do any task. Below, in <notes>, are notes agents left while working on "
              "a feature; in <task> is the next task someone else will do. Reply with only the notes that matter "
              "for that task, each shortened to one line starting with \"- \". Nothing else: no greeting, no "
              "advice, no code. Reply with an empty message when none matters.\n\n<notes>\n" +
              "\n".join(f"- {f}" for f in findings) +
              f"\n</notes>\n\n<task>\n{task['title']}\n{section(task, 'description')}\n</task>\n")
    with tempfile.TemporaryDirectory(prefix="mattflow-") as tmp:
        d = Path(tmp)
        (d / "prompt.md").write_text(prompt, encoding="utf-8")
        work = d / "empty"
        work.mkdir()
        result = client.call({"agent_tags": cfg["findings_agent_tags"], "model_tag": cfg["findings_model_tag"],
                              "prompt_file": str(d / "prompt.md"), "cwd": str(work), "tools": False}, api=API)
    if result["outcome"] != "done":
        return ""
    text = result["reply"]
    if text:
        tasks("field", str(task["id"]), "findings_selected", json.dumps(text))
    return text


# --- type: work ---

def run_one() -> str:
    """The agent's own test runs: only the tests it fixes, one by one (`run --id`; the tests unit refuses any other
    selection in a task's session); the rest run after the hand-in."""
    alone = (f"A test you fix you may run alone to see it pass: `{CLIENT} {tests_unit()} run --id ID` (only --id; "
             "commit first: a run on uncommitted code is not recorded, and a test that passed on your committed code "
             "is not run again after the hand-in). ") if has_tests() else ""
    return "Do not run the test suite: the tests run for you after you hand in and what fails comes back to you here. " + alone


def work_input(task: dict, cwd: Path, branch: str, base: str, notes: str) -> str:
    tid, run = task["id"], f"{CLIENT} tasks"
    text = (f"You work on task #{tid}: {task['title']}.\n"
            f"Work only in the folder {cwd} (branch {branch}, started from {base}). Commit as you go.\n"
            "Do not open the PR or give the folder back yourself: both are done for you after you hand in.\n"
            "Work as a strong, mature developer. Make no hasty decisions and do not rush to make the tests pass: "
            "understand the problem first, then solve its cause. Make no destructive or quick-and-dirty changes that "
            "litter the project; weigh your changes and the feature you build soberly. Where the task leaves a "
            "detail open, decide it yourself, leaning on the mature, well-proven way such a feature is built.\n"
            + run_one() + "Write and change tests as the task needs; before you hand in, build the project"
            + (f" and run `{CLIENT} {tests_unit()} lint`" if has_tests() else "") + ".\n"
            + (f"A test that must be red for now (it proves what a later task of this feature builds): mark it, "
               f"`{CLIENT} {tests_unit()} red add ID --why \"...\"`, and commit; the tests then expect it red (passed "
               "is a failure) until a task makes it green and takes the mark off "
               f"(`{CLIENT} {tests_unit()} red clear ID`). At the feature's end every mark is taken off and every "
               "test must pass.\n" if has_tests() else "") +
            f"When the work is done and committed: write what was done into the task, "
            f"`{run} section {tid} result \"...\"`, then `{run} move {tid} done`. When you cannot go on: "
            f"`{run} move {tid} blocked --reason \"...\"`. Found something outside the task: "
            f"where it goes is in the tasks knowledge, `{CLIENT} catalog prompt --area tasks`.\n")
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
    bind_tests(task, cwd, chain)
    notes = select_findings(task, chain_findings(task))
    return {"cwd": str(cwd), "env": KEEP, "input": work_input(task, cwd, branch, chain, notes)}


def bind_tests(task: dict, cwd: Path, chain: str) -> None:
    """The tests the plan gave the task (field `repair_tests`) are its own from its start: `tests owners bind`
    commits its catalog file on its branch. Refused: the task does not start."""
    ids = task["fields"].get("repair_tests") or []
    if not ids:
        return
    if API.of("tests").unit.contract >= 3:  # bulk ids by file, never on argv
        path = temp_text("".join(i + "\n" for i in ids))
        try:
            r = tests_cli("owners", "bind", "--task", str(task["id"]), "--chain", chain, "--ids-file", str(path),
                          cwd=cwd, check=False)
        finally:
            path.unlink(missing_ok=True)
    else:
        r = tests_cli("owners", "bind", "--task", str(task["id"]), "--chain", chain,
                      *(a for i in ids for a in ("--id", i)), cwd=cwd, check=False)
    if r.returncode:
        raise FlowError(f"the task's tests could not be bound to it (`tests owners bind`):\n"
                        + (r.stdout + r.stderr).strip()[-TAIL:])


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


# tests.py's verdict on a run with a budget: its clean seconds, its window's wall seconds
SPENT = re.compile(r"^budget: ([\d.]+)s clean of [^;]*? spent in ([\d.]+)s wall", re.M)


def spent(out: str, wall: float) -> float:
    """The clean seconds a `tests run` call of `wall` seconds spent of its budget: its verdict's clean seconds, plus
    the call's time outside the run's window (echo's start, listing and selecting the tests, the report after) at
    wall speed; its wall time without a verdict (no tests)."""
    found = SPENT.findall(out)
    if not found:
        return wall
    clean, window = map(float, found[-1])
    return clean + max(0.0, wall - window)


class Clean:
    """One budget over several `tests run` calls (tests.py: wall seconds by default; with `load_cap` > 1, measured
    CPU load by other processes discounts the time up to `load_cap`): each call gets what is left and spends what it
    says."""

    def __init__(self, seconds: float | None):
        self.seconds, self.spent = None if seconds is None else float(seconds), 0.0

    def left(self) -> float:
        """What is left; no budget (None, test_deep_performance off): never runs out."""
        return math.inf if self.seconds is None else self.seconds - self.spent

    def run(self, cwd: Path, *select: str, **kw) -> tuple[int, str]:
        """suite() within what is left (no budget: unbounded, each test only by the tests unit's test_timeout)."""
        began = time.monotonic()
        rc, out = suite(cwd, *select, budget=None if self.seconds is None else self.left(), **kw)
        self.spent += spent(out, time.monotonic() - began)
        return rc, out

    def ran(self, cwd: Path, *select: str, **kw) -> "Ran":
        """reported() within what is left, as run()."""
        began = time.monotonic()
        got = reported(cwd, *select, budget=None if self.seconds is None else self.left(), **kw)
        self.spent += spent(got.out, time.monotonic() - began)
        return got


def suite(cwd: Path, *select: str, base: str | None = None, budget: float | None = None,
          never: tuple[str, ...] = (NEVER,), fill: bool = False, whole: bool = False,
          report: Path | None = None) -> tuple[int, str]:
    """`tests run SELECT` in the folder, never the speeds in `never` (ECHO_TESTS_NOT, which the pre-pr check reads
    too): (its exit code: 0 passed, OVER over the budget; the output's tail, whole=True: all of it). base: what --task
    compares with (default: the dev branch). fill: the filler takes the time the budget has left. report: the file
    the run writes each selected test's outcome to (`reported` reads it)."""
    if not has_tests():
        return 0, ""
    env = {"ECHO_TESTS_NOT": ",".join(never)} if never else {}
    args = (*select, *(("--base", base) if base else ()), *(("--budget", f"{budget:g}") if budget else ()),
            *(("--fill",) if fill else ()), *(("--report", str(report)) if report else ()))
    r = tests_cli("run", *args, cwd=cwd, env=env, check=False)
    out = (r.stdout + r.stderr).strip()
    return r.returncode, out if whole else out[-TAIL:]


def open_pr(task: dict, cwd: Path, keep_slot: bool, never: tuple[str, ...] = (NEVER,),
            excused: dict | None = None) -> str | None:
    """The PR of the folder's branch: None when it is open (its url in the task's fields), else why not. never: the
    speeds the pre-pr check skips (what never ran before it). excused: ECHO_TESTS_EXCUSED for the pre-pr check
    (`excusal`: a work's PR only; the chain end's has none)."""
    tid = task["id"]
    body = section(task, "result") or task["title"]
    env = {"ECHO_TESTS_NOT": ",".join(never), **(KEEP if keep_slot else {}),
           **({tests_engine.EXCUSED_ENV: json.dumps(excused)} if excused else {})}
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


def handed(task: dict) -> bool:
    """The agent handed the task in: the runner keeps it in work until this finish passed, or a person moved it
    to done."""
    return task["status"] == "done" or bool(task.get("handed_in"))


def finish_work(data: dict) -> None:
    task = tasks("show", str(data["task"]["id"]))
    if not handed(task) or not task["fields"].get("chain"):
        return
    wishes = any(s["name"] == "test wishes" for s in task["sections"])
    if wishes and task["fields"].get("stage") is None:
        tasks("field", str(task["id"]), "stage", "wishes")
        tasks("move", str(task["id"]), "repeat")  # the test wishes opened at `done` go to the same session
        return
    cwd = Path(task["fields"]["slot"])
    if not uncommitted(task, cwd):
        return
    record_owners(task, cwd)
    if not task["fields"].get("tests"):
        raise FlowError(f"#{task['id']} names no tests task (field tests): a work task of `matt-flow plan` has one")
    # its tests task runs the tests and opens the PR


def record_owners(task: dict, cwd: Path) -> None:
    """At hand-in, before the tests: the tests on the task's branch in no owner catalog file are the task's (`tests
    owners record`, echo commits the task's file there). A failure is the section `owners` (never red, the hand-in
    goes on); it goes when a later hand-in records."""
    if not has_tests():
        return
    tid, chain = str(task["id"]), task["fields"]["chain"]
    areas = [a for x in task.get("areas") or [] for a in ("--area", x)]
    r = tests_cli("owners", "record", "--task", tid, "--chain", chain, *areas, "--base", chain_base(cwd, chain),
                  cwd=cwd, check=False)
    if r.returncode:
        tasks("section", tid, "owners", "echo could not record the owners of this task's new tests "
              "(not your work to fix, the hand-in goes on):\n" + (r.stdout + r.stderr).strip()[-TAIL:])
    elif UNOWNED in r.stdout:
        tasks("section", tid, "owners", "Tests in no owner catalog file and in no file this task changed are not this "
              "task's: they stay unowned (not your work to fix, the hand-in goes on):\n"
              + "\n".join(l for l in r.stdout.splitlines() if l.startswith(UNOWNED))[-TAIL:])
    else:
        settled(task, "owners")


def work_of(task: dict) -> dict | None:
    """The work task a tests or owner-check task belongs to: its field `work` (older chains: its dependency)."""
    if task["fields"].get("work"):
        return tasks("show", str(task["fields"]["work"]))
    return next((w for w in (tasks("show", str(d)) for d in task["deps"]) if w["type"] == "work"), None)


# --- type: tests (the session, `matt-flow session`, runs them as the agent, no model) ---

def prepare_tests(data: dict) -> dict:
    work = work_of(data["task"])
    if work is None or not work["fields"].get("chain"):
        raise FlowError("the tests task has no work task of a chain")
    if work["status"] != "done":  # one an ARC task made waits for it on no dependency: the work is back with its agent
        return {"wait": f"the work #{work['id']} is {work['status']}"}
    check = check_of(data["task"], work)
    if check["status"] != "done":  # one an ARC task made follows it, not the check: the check reviews first
        return {"wait": f"the owner check #{check['id']} is {check['status']}"}
    cwd = work_folder(work)
    if isinstance(cwd, str):
        return {"wait": cwd}
    return {"cwd": str(cwd), "input": "tests"}


def work_folder(work: dict) -> Path | str:
    """The folder holding the work's branch, for a step after the work (its owner check, its tests): its slot while
    that still holds the branch, else one reserved for it again (the slot went back and may hold another task's branch
    now: a step cut short after an old hand-in freed it, a chain moved to another machine), its field slot set to it;
    a str says why to wait."""
    cwd = slot_for(f"t{work['id']}", f"task/{work['id']}", work["fields"]["chain"])
    if isinstance(cwd, Path) and work["fields"].get("slot") != str(cwd):
        set_field(work, "slot", str(cwd))
    return cwd


def check_of(task: dict, work: dict) -> dict:
    """The owner check of a work task (its field `check`)."""
    cid = work["fields"].get("check")
    if not cid:
        raise FlowError(f"#{work['id']} names no owner check (field check): a work task of `matt-flow plan` has one")
    return tasks("show", str(cid))


def chain_base(cwd: Path, chain: str) -> str:
    if has_origin(cwd):
        git("fetch", "-q", "origin", chain, cwd=cwd)
        return f"origin/{chain}"
    return chain


def group_note(work: dict, cwd: Path, base: str) -> None:
    """The section `group cost` of the work: the costliest groups of its own tests (`tests groups --task`, the same
    filter as a run's print) with the time they take to prepare. A note, never red; a note of an earlier round that
    has no numbers now goes. The agent reads it when the work comes back (red); after a green round the owner check
    reads it with the work."""
    r = tests_cli("groups", "--task", "--base", base, cwd=cwd, check=False)
    text = r.stdout.strip() if r.returncode == 0 else ""
    if text:
        tasks("section", str(work["id"]), "group cost",
              "A note, not a failure. The groups of your tests (tests that share their preparation) that cost the "
              "most: wall time against the sum of the tests' times, and the time the group's fixtures take once for "
              "all its tests. Keep a new test in an existing group with the same preparation, and let tests clean up "
              "after themselves:\n" + text)
    elif any(sec["name"] == "group cost" for sec in tasks("show", str(work["id"]))["sections"]):
        tasks("section", str(work["id"]), "group cost", "--remove")


FIX_SLOW = ("; too-slow: the test is over the time limit of the speed after its measured one; one such run can be "
            "noise, a test that stays over is made (or the code it runs) faster; never tag a speed")


def fix() -> str:
    return ("For each failure find out whether the code or the test is wrong and fix that cause (never loosen or skip "
            "a test)" + (FIX_SLOW if deep() else "") + ". Commit, then move the task to done again:\n")



class Ran(NamedTuple):
    """A `tests run --report`: its exit code, its whole output and each selected test's entry in the run's report
    ({result, started?, listed?, cached?, bound?}, by its full id; empty: the run wrote none, it broke)."""
    rc: int
    out: str
    report: dict[str, dict]


class Bad(str):
    """A bad test's result in an answer, carrying the own test_timeouts bound the run stopped it at (None: none)."""
    bound: float | None = None

    def __new__(cls, result: str, bound: float | None = None):
        obj = super().__new__(cls, result)
        obj.bound = bound
        return obj


def bad_result(result: str, entry: dict | None = None) -> str:
    """A report entry's result as a bad map value, keeping its applied own bound for a timeout."""
    bound = None
    if entry and result == "timeout":
        b = entry.get("bound")
        if isinstance(b, (int, float)) and not isinstance(b, bool):
            bound = float(b)
    return Bad(result, bound) if bound is not None else result


def reported(cwd: Path, *select: str, **kw) -> Ran:
    """suite() with --report: each selected test's own outcome, read by its full id (an id may hold spaces), never
    from the output's lines."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "report.json"
        rc, out = suite(cwd, *select, report=path, whole=True, **kw)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    entries = {t: e for t, e in data.items() if isinstance(e, dict)} if isinstance(data, dict) else {}
    return Ran(rc, out, entries)


def by_id(ids) -> list[str]:
    return [a for i in ids for a in ("--id", i)]


def marked_at(cwd: Path, commit: str) -> set[str]:
    """The tests marked red on purpose at `commit` (`tests red`, in git): red is what the tests unit expects of them,
    passed or skipped is a failure."""
    info = tests_info()
    if not info:
        return set()
    text = git("show", f"{commit}:{info['marks']}/{tests_engine.MARKS}", cwd=cwd, check=False)
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        return set()
    return set(data) if isinstance(data, dict) else set()


def cut(entry: dict) -> bool:
    """Killed by the run's budget (a timeout the report says started or not): no verdict on the test itself; a
    timeout without that is the test's own, stopped at test_timeout."""
    return entry.get("result") == "timeout" and "started" in entry


def bad_of(ran: Ran, marked: set[str]) -> dict[str, str]:
    """The tests of a run not as the tests unit expects them (passed or skipped; a test marked red: failed), each with
    its result in words (a timeout keeps its applied own bound); the ones the budget cut are not here."""
    bad = {}
    for t, e in ran.report.items():
        res = str(e.get("result"))
        if not cut(e) and not tests_engine.as_expected(res, t in marked):
            bad[t] = f"{res}, though marked red" if t in marked and res in tests_engine.OK else bad_result(res, e)
    return bad


def at_start(entry: dict | None) -> str:
    """A report entry of the run at the start commit as one word: its result, `incomplete` (the budget cut it, or
    listed and not reported), `missing` (the commit does not list it), `no result`."""
    if not entry:
        return "no result"
    res = str(entry.get("result"))
    if cut(entry) or (res == "missing" and entry.get("listed") is not False):
        return "incomplete"
    return bad_result(res, entry)


FINE, BEFORE, UNCHECKED = "fine", "before", "unchecked"  # a test at the commit the work started from
RED_THERE = ("failed", "timeout", "too-slow")  # results that say an unmarked test was bad


def verdict(result: str | None, marked: bool) -> str:
    """A red test's result at the commit the work started from (marked: marked red there): FINE, as the tests unit
    expects it there (passed; marked, failed): the work broke it; BEFORE, bad there too: not the work's;
    UNCHECKED, nothing says (skipped, missing, incomplete, unknown, no result): an actual pass is needed for a verdict."""
    if result == "passed":
        return BEFORE if marked else FINE
    if result in tests_engine.RED and marked:
        return FINE
    return BEFORE if result in RED_THERE else UNCHECKED


class Arc(NamedTuple):
    """Red tests that may not be the work's, with an ARC unit in the set (matt-flow:arc): ARC runs them on the commit
    the work started from and decides. owners: those of another task of the chain, each with its owner task (never
    perma red); bad: each test's result in the work's run; mine: the work's own red tests of the same round and over:
    its own budget failure ("" none), which go back with what ARC proves the work broke."""
    ids: list[str]
    out: str
    base: str
    owners: dict[str, int]
    bad: dict[str, str]
    mine: dict[str, str] = {}
    over: str = ""


OWN_RED = "The tests of your task fail. "
OTHERS_RED = "Your task's tests pass, but other tests of the project fail now: your change broke them. "
FILLER_RED = ("Your task's tests pass, but other tests of the project fail now on your code (the filler ran them): "
              "your change broke them. ")
PROJECT_RED = "Other tests of the project fail too: your change broke them. "  # beside the work's own red tests
CHAIN_BROKE = ("Tests of other tasks of this chain fail with your change and pass without it (at {}, where your task "
               "started): your change broke them; each names the task that owns it. ")
CHAIN_RED = "chain_red"  # the tests task's field {commit, tests {ID: owner}}: other tasks' tests not the work's there
ASIDE = ("Not yours, leave them (red before your change or not checkable there: each is a finding for its owner, "
         "the chain end runs it; their lines are out of the output below):\n")


def hang_bound() -> float:
    """The tests unit's setting test_timeout: the seconds one test may run before it is stopped as timeout (0: none)."""
    try:
        return float(API.of("tests").settings.get("test_timeout", 300) or 0)
    except Exception:  # no tests unit: nothing runs anyway
        return 0.0


def said(result: str, bound: float | None = None) -> str:
    """A test's result in the words of an answer: a timeout is named as one, at its own test_timeouts bound when the
    run applied one, else at the tests unit's test_timeout (a test stopped there says nothing of its code but that it
    did not end in time)."""
    if result != "timeout":
        return result
    own = bound if bound is not None else getattr(result, "bound", None)
    if own is not None:
        return f"timed out at its bound {own:g}s" if own else "timed out"
    bound = hang_bound()
    return f"timed out at test_timeout {bound:g}s" if bound else "timed out"


def named(bad: dict[str, str], owners: dict[str, int] | None = None, notes: dict[str, str] | None = None) -> str:
    """One line a bad test: its id, its result in words and, a test of another task of the chain, its owner (notes:
    what else a test's line says)."""
    def more(t: str) -> list[str]:
        return ([f"a test of #{owners[t]}"] if owners and t in owners else []) + ([notes[t]] if notes and t in notes
                                                                                   else [])
    return "".join(f"- {t}: {said(r)}" + (f" ({'; '.join(more(t))})" if more(t) else "") + "\n"
                   for t, r in sorted(bad.items()))


def without(out: str, ids) -> str:
    """A run's output without the result lines of `ids` (`RESULT: ID`, maybe followed by ` (why)`, as `tests run`
    prints them): what is not the work's never reads as its failure."""
    gone = set(ids)
    if not gone:
        return out

    def theirs(line: str) -> bool:
        _, sep, rest = line.partition(": ")
        return bool(sep) and any(rest == t or rest.startswith(t + " (") for t in gone)
    return "\n".join(line for line in out.splitlines() if not theirs(line))


def chain_owners(work: dict, cwd: Path) -> dict[str, int]:
    """The tests the tasks of the work's chain own, by the owner catalog on its branch (`tests owners --chain`):
    {id: task}. A test two tasks hold (both bound it) is the work's when the work is one of them, else the earliest
    task's: the work's own red never passes for another's."""
    r = tests_cli("owners", "--chain", work["fields"]["chain"], "--json", cwd=cwd, check=False)
    if r.returncode:
        raise FlowError("`tests owners --chain` failed: " + (r.stdout + r.stderr).strip()[-TAIL:])
    held: dict[str, set[int]] = {}
    for row in json.loads(r.stdout or "[]"):
        if row.get("task") is not None:
            held.setdefault(row["id"], set()).add(int(row["task"]))
    return {t: work["id"] if work["id"] in by else min(by) for t, by in held.items()}


def start_commit(cwd: Path, base: str) -> str:
    """The commit the work started from: the merge-base of its branch and the chain's (after the chain's branch was
    merged in, the chain's head: the work's code without its change)."""
    return git("merge-base", "HEAD", base, cwd=cwd)


def judged_red(task: dict, start: str) -> dict[str, int]:
    """The tests of other tasks of the chain this tests task judged not the work's at `start` (its field chain_red),
    each with its owner; they are not judged again while the work starts there (the chain moved: judged again)."""
    known = task["fields"].get(CHAIN_RED) or {}
    return {t: int(o) for t, o in (known.get("tests") or {}).items()} if known.get("commit") == start else {}


def skipped(task: dict, cwd: Path, base: str) -> list[str]:
    """`--skip-id` for each test `judged_red` holds: the step's runs leave them out (a hang among them would spend a
    budget on what is not the work's); the work's PR check excuses them (`excusal`)."""
    if not task["fields"].get(CHAIN_RED):
        return []
    return [a for t in sorted(judged_red(task, start_commit(cwd, base))) for a in ("--skip-id", t)]


def with_chain_red(fields: dict, start: str, theirs: dict[str, int]) -> dict:
    """The field chain_red with `theirs` (not the work's at `start`) added; one of another commit is replaced."""
    known = fields.get(CHAIN_RED) or {}
    tests = dict(known.get("tests") or {}) if known.get("commit") == start else {}
    return {"commit": start, "tests": {**tests, **theirs}}


def not_the_work_s(task: dict | None, work: dict, start: str, theirs: dict[str, int], bad: dict[str, str],
                   there: dict[str, str] | str, marked: set[str]) -> tuple[str, dict[str, str]]:
    """Tests of other tasks of the chain bad at `start` too, or that could not be checked there (there: each one's
    result at `start`, judged by `verdict` with `marked`, the marks there; or why none could run there): not the
    work's, they never go back to it. Each is a finding of the work (`tasks finding`: the chain's later tasks and its
    end read it) naming its owner; `task` (the tests task; None: the caller keeps the field) keeps them in its field
    chain_red, which the work's PR check excuses (`excusal`). -> (the line for a result, each one's note for the
    answer's list of what is not the work's)."""
    wid = work["id"]
    notes = {}
    for t, owner in sorted(theirs.items()):
        got = there if isinstance(there, str) else there.get(t) or "no result"
        if not isinstance(there, str) and verdict(got, t in marked) == BEFORE:
            short = f"{said(got)}{', though marked red' if got == 'passed' else ''} at {start[:10]} too"
            then = f"{short}, where #{wid} started: not #{wid}'s change"
        else:
            why = got if isinstance(there, str) else f"its run there: {said(got)}"
            short = f"could not be checked at {start[:10]}: {why}"
            then = (f"it could not be checked at {start[:10]}, where #{wid} started ({why}): whether #{wid}'s change "
                    "broke it is unknown")
        notes[t] = short
        tasks("finding", str(wid), f"Test {t} of #{owner} is red on the branch of #{wid} "
              f"({said(bad.get(t, 'failed'))}); {then}. #{wid} went on; the test is #{owner}'s to fix, the chain "
              "end runs it.")
    if task is not None:
        value = with_chain_red(task["fields"], start, theirs)
        tasks("field", str(task["id"]), CHAIN_RED, json.dumps(value))
        task["fields"][CHAIN_RED] = value
    return (f"not #{wid}'s, tests of other tasks of the chain red or unchecked at {start[:10]} (findings): "
            + ", ".join(f"{t} (#{o})" for t, o in sorted(theirs.items()))), notes


def at_commit(cwd: Path, commit: str, ids: list[str]) -> dict[str, str] | str:
    """No ARC unit: `ids` run here, in the work's slot, at `commit`, the slot's branch checked out again after (a
    failure to do that is the flow's error: the slot must hold the work's branch). They run afresh (--force: a pass
    the journal holds for that code, from when their owner merged, says nothing of now). Each test's own outcome comes
    from the run's report (`at_start`); an id the commit does not list is `missing` there and the others run all the
    same (--allow-missing). -> {id: result there}, or why none could run there."""
    if dirty(cwd):
        return "the slot has uncommitted changes"
    branch = git("symbolic-ref", "-q", "--short", "HEAD", cwd=cwd, check=False)
    if not branch:
        return "the slot holds no branch"
    r = subprocess.run(["git", "checkout", "-q", "--detach", commit], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8")
    if r.returncode:
        return f"git checkout {commit[:10]} failed: {(r.stderr or r.stdout).strip()[-300:]}"
    try:
        ran = reported(cwd, "--force", "--allow-missing", *by_id(ids), never=())
    finally:
        git("checkout", "-q", branch, cwd=cwd)
    if not ran.report:
        return f"the run there wrote no report (exit {ran.rc}): " + ran.out[-300:]
    return {i: at_start(ran.report.get(i)) for i in ids}


def failure(start: str, mine: dict[str, str], broke: dict[str, str], project: dict[str, str], owners: dict[str, int],
            lead: str, out: str, notes: dict[str, str] | None = None, aside: dict[str, str] | None = None,
            over: str = "") -> str:
    """One answer for what of a round goes back: the work's own bad tests, the chain's it broke (owner named), the
    project's (`lead` says why they go back) and its own budget failure (`over`); "" none. aside: the round's bad
    tests that are not the work's ({id: result}, the chain's with their owner, `notes` saying why): listed apart, and
    their lines are taken out of the run's output, which stays for what goes back."""
    if not (mine or broke or project or over):
        return ""
    aside = aside or {}
    apart = (ASIDE + named(aside, {t: owners[t] for t in aside if t in owners}, notes)) if aside else ""
    tail = without(out, aside)
    if not (mine or broke or project):  # only the budget
        return over + "Commit, then move the task to done again:\n" + apart + "\n" + tail
    why = (over + (OWN_RED if mine else "") + (CHAIN_BROKE.format(start[:10]) if broke else "")
           + (lead if project else ""))
    return (why + fix() + named({**mine, **broke, **project}, {t: owners[t] for t in broke if t in owners}, notes)
            + apart + "\n" + tail)


def judge(task: dict, work: dict, cwd: Path, base: str, bad: dict[str, str], out: str, own_run: bool,
          lead: str, over: str = "") -> str | Arc:
    """Whose the bad tests of a run of the tests step are, by the owner catalog, all of them in the same round:
    - the work's (its catalog file; in its own run, `--task`, also a test in no catalog file: its new one) go back;
    - another task's of the chain are run on the commit the work started from: passed there (as the tests unit
      expects there), the work broke them and they go back naming their owner; bad there too, or unchecked, they are
      not the work's (`not_the_work_s`); one this tests task judged so already at that commit is not judged again;
    - the project's (outside the work's own run): ARC's to judge, without ARC they go back with `lead`.
    What goes back goes as one answer, with the work's own budget failure (`over`) and, apart, what is not the work's.
    With an ARC unit the chain's and the project's go to it together, with the work's own. -> the answer ("" none goes
    back), or Arc."""
    owners = chain_owners(work, cwd)
    start = start_commit(cwd, base)
    known = judged_red(task, start)
    mine = {t: r for t, r in bad.items() if owners.get(t) == work["id"] or (own_run and t not in owners)}
    theirs = {t: owners[t] for t in bad if t not in mine and t in owners and t not in known}
    project = {t: r for t, r in bad.items() if t not in mine and t not in owners}
    if (theirs or project) and arc_type():
        return Arc(sorted([*theirs, *project]), out, base, theirs, bad, mine, over)
    broke, notes = {}, {t: f"judged at {start[:10]} already: not your change" for t in bad if t in known}
    if theirs:
        there = at_commit(cwd, start, sorted(theirs))
        marked = marked_at(cwd, start)
        broke = {t: bad[t] for t in theirs if isinstance(there, dict) and verdict(there[t], t in marked) == FINE}
        rest = {t: o for t, o in theirs.items() if t not in broke}
        if rest:
            notes.update(not_the_work_s(task, work, start, rest, bad, there, marked)[1])
    aside = {t: bad[t] for t in notes}
    return failure(start, mine, broke, project, owners, PROJECT_RED if mine else lead, out, notes, aside, over)


def budget_failure(budget: float) -> str:
    """The work's own tests spent the budget: the lead of its answer (`failure`)."""
    return (f"The tests of your task took over {budget:g}s of budget together ({BUDGET_RULE}) and were killed. "
            "Make them faster (each test also stays within the limit of its measured speed). ")


def complete(ran: Ran, ids: list[str], what: str) -> Ran:
    """A run of the step that must say something of each of `ids`: its report holds every one, else the run broke
    and that is the flow's error (no verdict is made of a run that did not report)."""
    lost = [t for t in ids if t not in ran.report]
    if lost:
        raise FlowError(f"{what} reported nothing of {', '.join(lost[:5])}{', ...' if len(lost) > 5 else ''} "
                        f"(exit {ran.rc}): {ran.out[-TAIL:]}")
    return ran


def finished(ran: Ran, ids=None) -> dict[str, dict]:
    """The report entries of a run the budget did not cut (of `ids` only, when given)."""
    return {t: e for t, e in ran.report.items() if not cut(e) and (ids is None or t in ids)}


def task_over(work: dict, cwd: Path, base: str, ran: Ran, budget: float, marked: set[str]) -> tuple[Ran, str]:
    """The work's run (`--task`) spent its budget. Whatever finished in it is judged all the same, in this round: a
    test that completed bad there stays bad, whatever a run again says. A test of another task of the chain that went
    bad or was cut (a hang, a slow one) may have taken the time: then the work's own tests that ran in this round
    (not the cached ones: they took no time) run again alone and afresh (--force: a pass of this round must not be
    taken from the journal) within the budget, which says whether they fit it and fills in the ones the budget cut;
    the chain's ones the budget cut run alone, bounded by test_timeout only. The work's own tests over the budget
    (none such test, or over again alone): the budget failure is the work's, the round's finished results go with
    it. Each run again must report every test it ran (`complete`). -> (the run to judge, the budget failure or
    "")."""
    owners = chain_owners(work, cwd)
    own = [t for t in ran.report if owners.get(t, work["id"]) == work["id"]]
    others = [t for t in ran.report if t not in own]
    bad = bad_of(ran, marked)
    stays = {t: ran.report[t] for t in bad}  # completed bad in this round: no run again clears them
    if not any(t in bad or cut(ran.report[t]) for t in others):
        return Ran(1, ran.out, finished(ran)), budget_failure(budget)
    spent = [t for t in own if not ran.report[t].get("cached")]
    alone = complete(reported(cwd, "--force", *by_id(spent), budget=budget, never=()), spent,
                     "your task's tests run again alone") if spent else Ran(0, "", {})
    out = ran.out[-TAIL:] + "\n\nover the budget: your task's tests ran again alone within it:\n" + alone.out.strip()
    if alone.rc == OVER:
        return Ran(1, out, {**finished(ran), **finished(alone), **stays}), budget_failure(budget)
    unfinished = [t for t in others if cut(ran.report[t])]
    again = complete(reported(cwd, *by_id(unfinished), never=()), unfinished,
                     "the chain's tests the budget cut, run again alone") if unfinished else Ran(0, "", {})
    if unfinished:
        out += ("\n\nand those of other tasks of the chain the budget cut alone, bounded by test_timeout only:\n"
                + again.out.strip())
    together = Ran(0, "", {**finished(ran), **alone.report, **again.report, **stays})
    return Ran(1 if bad_of(together, marked) else 0, out, together.report), ""


def tests_failed(task: dict, work: dict, cwd: Path) -> str | Arc:
    """The tests step's runs in the work's folder: the work's own tests (`--task`: every task's of its chain and its
    new ones), then the project's (but slow and very-slow) or the agent's pick; "" when they pass or what failed is not
    the work's (`judge`), else the note for the agent, or Arc for `to_arc`. Each run is read by its report: every
    test's own result by its full id. The chain's tests judged not the work's already are left out (`skipped`)."""
    if not has_tests():
        return ""
    cfg = settings()
    base = chain_base(cwd, work["fields"]["chain"])
    skip = skipped(task, cwd, base)
    if not deep():
        return task_tests_plain(task, work, cwd, base, float(cfg.get("budget_fill", BUDGET_FILL)), skip)
    budget, budget_pick = float(cfg.get("budget", BUDGET)), float(cfg.get("budget_pick", BUDGET_PICK))
    marked = marked_at(cwd, "HEAD")
    ran, over = reported(cwd, "--task", *skip, base=base, budget=budget, never=()), ""
    if ran.rc == OVER:  # killed: no new numbers for the note
        ran, over = task_over(work, cwd, base, ran, budget, marked)
    else:
        group_note(work, cwd, base)
    if ran.rc or over:
        red = task_red(task, work, cwd, base, ran, marked, over)
        if red:
            return red
    picked = work["fields"].get("tests_pick") or []
    if work["fields"].get("repair_tests"):  # it works on given tests: those and its new ones ran, nothing else
        return ""
    clock = Clean(budget_pick if picked else budget)
    skip = skipped(task, cwd, base)  # with what the work's run judged just now
    if picked:
        ran = clock.ran(cwd, "--no-marked", *by_id(picked), *skip)
    else:
        ran = clock.ran(cwd, "--no-marked", *FAST, *skip, base=base, never=())
    bad = bad_of(ran, marked)
    if bad:
        ran, bad = slow_again(cwd, base, ran, bad, clock)
    out = ran.out[-TAIL:]
    if bad:  # finished bad tests are judged first: a sibling's hang that took the budget is not the work's
        red = judge(task, work, cwd, base, bad, out, own_run=False, lead=OTHERS_RED)
        if red:
            return red
    if ran.rc == OVER:
        return ((f"The tests you chose took over {budget_pick:g}s of budget and were killed: choose fewer"
                 if picked else f"The project's tests (but slow and very-slow) took over {budget:g}s of budget and "
                 "were killed; "
                 "that is not your fault. Choose the tests that matter for your change (from now on only your choice "
                 "runs here)") +
                f" (`{CLIENT} {tests_unit()} list` shows them; do not run them) and give them: "
                f"`{CLIENT} matt-flow pick {work['id']} ID ID ...`; they must run within "
                f"{budget_pick:g}s. Then move the task to done again. What ran before the kill:\n" + out)
    if ran.rc and not ran.report:  # the run itself broke
        return OTHERS_RED + fix() + out
    return ""


def task_red(task: dict, work: dict, cwd: Path, base: str, ran: Ran, marked: set[str], over: str = "") -> str | Arc:
    """The work's own run (`--task`) failed, or spent its budget (`over`): whose its bad tests are (`judge`); a
    failure its report names no bad test of (the run itself broke) is the work's to answer."""
    bad = bad_of(ran, marked)
    if not bad and not over:
        return OWN_RED + fix() + ran.out[-TAIL:]
    return judge(task, work, cwd, base, bad, ran.out[-TAIL:], own_run=True, lead=OWN_RED, over=over)


FILLER_FAILED = "failed: "  # a line of the filler's section: the full id follows
FILLER_TIMEOUT = "timeout: "  # a line for a test stopped at its own bound (the full id, optional bound suffix)


def filler_bad(lines: list[str]) -> dict[str, str]:
    """The filler's finished bad tests for `judge`: a failure, or a timeout stopped at its own bound (kept with its
    bound in Bad). A budget kill has no line and stays out."""
    bad = {}
    for line in lines:
        if line.startswith(FILLER_FAILED):
            bad[line[len(FILLER_FAILED):]] = "failed"
            continue
        if not line.startswith(FILLER_TIMEOUT):
            continue
        rest = line[len(FILLER_TIMEOUT):]
        tid = filler_test_id("timeout", rest)
        bound = None
        marker = " (its bound "
        if rest.endswith(")") and (i := rest.rfind(marker)) > 0:
            text = rest[i + len(marker):-1]
            if text.endswith(" s"):
                try:
                    bound = float(text[:-2])
                except ValueError:
                    pass
        bad[tid] = Bad("timeout", bound) if bound is not None else "timeout"
    return bad


def task_tests_plain(task: dict, work: dict, cwd: Path, base: str, window: float, skip: list[str]) -> str | Arc:
    """tests_failed with test_deep_performance off: the work's own tests (`--task`, no budget: a hung test stops at
    the tests unit's test_timeout); green (or red only by tests not the work's), the filler in `window` seconds on the
    same code (tests the dev branch ran longest ago). A test the filler finds failed is the change's to answer, whose
    it is decides as in the work's run (`judge`). A repair (given tests) runs only its own. skip: the chain's tests
    judged not the work's already, left out of both."""
    ran = reported(cwd, "--task", *skip, base=base, never=())
    if ran.rc:
        red = task_red(task, work, cwd, base, ran, marked_at(cwd, "HEAD"))
        if red:
            return red
    if work["fields"].get("repair_tests"):
        return ""
    skip = skipped(task, cwd, base)  # with what the work's run judged just now
    rc, out = suite(cwd, "--task", *skip, base=base, budget=max(window, 1.0), never=(), fill=True, whole=True)
    found = filler_found(out)
    bad = filler_bad(found[1] if found else [])
    if bad:
        return judge(task, work, cwd, base, bad, out[-TAIL:], own_run=False, lead=FILLER_RED)
    return ""


def slow_again(cwd: Path, base: str, ran: Ran, bad: dict[str, str], clock: Clean) -> tuple[Ran, dict[str, str]]:
    """The other tests' run named bad tests: each too-slow one runs again alone (one run over its limit can be the
    load's), within what the clock has left (less than RERUN_FLOOR: it stays too-slow). Passed alone: not bad. ->
    (the run with the runs alone in its output, the bad tests left)."""
    left, out = dict(bad), ran.out
    for test in [t for t, r in bad.items() if r == "too-slow"]:
        if clock.left() < RERUN_FLOOR:
            break
        again = clock.ran(cwd, "--id", test, base=base, never=())
        if again.rc == OVER:
            break
        out += f"\n\nrun again alone, {test}: " + ("passed" if not again.rc else "\n" + again.out[-TAIL:])
        if not again.rc:
            del left[test]
        else:
            entry = again.report.get(test) or {}
            left[test] = bad_result(str(entry.get("result") or left[test]), entry)
    return Ran(ran.rc, out, ran.report), left


def review_changes(check: dict) -> str:
    """The owner check's notes when it asks for changes, else "". Its CHANGES go back MAX_ROUNDS times (its field
    `changes`); then the work goes on: the check is never a deadlock."""
    first, _, notes = section(check, "opinion").strip().partition("\n")
    if first.strip().upper().startswith("CHANGES") and check["fields"].get("changes", 0) < MAX_ROUNDS:
        return notes.strip() or first.strip()
    return ""


def answer(changes: str, failed: str) -> str:
    """One answer to the work: the owner check's notes (when they go back), then what the tests said."""
    if not changes:
        return "The automatic system ran your tests:\n" + failed
    text = "The owner check of your work (a teammate who will own this code) asks for changes:\n" + changes
    if failed:
        text += ("\n\nThe automatic system also ran your tests:\n" + failed + "\n\nRework what the owner check asks "
                 "first, then fix the tests against the new code: a failure in code you rewrite anyway is fixed by the "
                 "rewrite, or after it.")
    else:
        text += "\n\nThe automatic system also ran your tests: they pass."
    return text


def back_to_work(task: dict, work: dict, check: dict, changes: str, failed: str) -> None:
    """The work goes back to its agent with one answer, the check's and the tests'; this tests task opens again. The
    check opens again (it reviews the changed work before the tests run) only when its notes went back and its next
    notes would still go back (`review_changes`): a model is never run for an opinion nobody reads."""
    if failed:
        rounds = task["fields"].get("rounds", 0) + 1
        tasks("field", str(task["id"]), "rounds", str(rounds))
        if rounds >= MAX_TEST_ROUNDS:
            tasks("section", str(task["id"]), "result", failed)
            tasks("move", str(task["id"]), "blocked", "--reason", f"the tests failed {rounds} times")
            return
    review = False
    if changes:
        count = check["fields"].get("changes", 0) + 1
        tasks("field", str(check["id"]), "changes", str(count))
        review = count < MAX_ROUNDS
    for old in ("tests", "other tests", "pick tests", "owner notes"):  # the answers of before matt-flow 39
        settled(work, old)
    send_back(work["id"], "answer", answer(changes, failed))  # the work first: nothing opens before it repeats
    if review:
        tasks("move", str(check["id"]), "open")
    if task["status"] != "open":
        tasks("move", str(task["id"]), "open")


RESOLVE_CHAIN = ("Resolve each conflict by reading both sides and keeping what each side meant: your change and the "
                 "chain's both stay unless one truly replaces the other. Never take one side wholesale to make it merge "
                 "(no `-X ours`/`-X theirs`, no `checkout --ours/--theirs` of a whole file, no deleting a file the "
                 "other side changed): the chain's side is other tasks' accepted work. Never drop a test. ")


def bring_chain(work: dict, cwd: Path) -> str:
    """The chain's branch into the work's branch (tasks merged into the chain since this one started), a merge
    commit: the tests run on what the PR merges and the PR merges clean. The merge rules resolve what they can
    (the setting `merge`, as merge-dev's). -> "" when merged or nothing new, else the note for the agent: the merge
    stays under way in its folder."""
    chain = work["fields"]["chain"]
    files = start_merge(cwd, chain_base(cwd, chain), f"Merge {chain} into task/{work['id']}")
    left, _, _ = settle(cwd, files, merge_config())
    if stopped(left):
        return (f"Merging {chain} (the tasks merged into it since yours started) into your branch stopped: {left[0]}. "
                "Fix what stopped it, merge the chain's branch, commit, then move the task to done again.")
    if left:
        return (f"{chain} moved on (tasks merged into it since yours started) and merging it into your branch left "
                f"conflicts in: {', '.join(left)}. The merge is under way in your folder. " + RESOLVE_CHAIN +
                "Commit the merge, then move the task to done again; the tests run on the merged code.")
    return ""


def chain_moved(work: dict, cwd: Path) -> bool:
    """The chain's branch got a commit the work's branch lacks (a task merged into it during these tests)."""
    return not contains(cwd, git("rev-parse", chain_base(cwd, work["fields"]["chain"]), cwd=cwd))


def excusal(task: dict, work: dict, cwd: Path) -> dict | None:
    """ECHO_TESTS_EXCUSED for the work's PR check: the tests of other tasks of the chain this tests task judged not
    the work's (its field chain_red) at the commit the work started from, pinned to that commit and to the HEAD its
    tests just ran on: the tests unit lets them be red there and nowhere else; None: none."""
    start = start_commit(cwd, chain_base(cwd, work["fields"]["chain"]))
    known = judged_red(task, start)
    if not known:
        return None
    wid = work["id"]
    return {"head": git("rev-parse", "HEAD", cwd=cwd), "start": start,
            "tests": {t: f"a test of #{o}, red or unchecked at {start[:10]} where #{wid} started: not #{wid}'s "
                      f"change (a finding of #{wid})" for t, o in sorted(known.items())}}


def run_tests(tid: int) -> None:
    """After the owner check: the chain's branch merged into the work's, the tests; then one answer to the work (the
    check's notes, the merge's conflicts or the tests' failures), or, when the check has nothing to change and the
    tests pass, the PR into the chain's branch, merged."""
    task = tasks("show", str(tid))
    work = work_of(task)
    check = check_of(task, work)
    cwd = Path(work["fields"]["slot"])
    failed = bring_chain(work, cwd) or tests_failed(task, work, cwd)
    if isinstance(failed, Arc):
        to_arc(task, work, cwd, failed)
        return
    changes = review_changes(check)
    if changes or failed:
        back_to_work(task, work, check, changes, failed)
        return
    if chain_moved(work, cwd):  # its PR would not merge, or merge code these tests never ran: again, with it
        tasks("section", str(tid), "result", f"{work['fields']['chain']} moved during the tests: they run again on it")
        tasks("move", str(tid), "open")
        return
    for old in ("tests", "other tests", "pick tests", "owner notes", "answer"):
        settled(work, old)
    why = open_pr(work, cwd, keep_slot=True, excused=excusal(task, work, cwd))
    if why:
        if refused(work, why):
            tasks("move", str(tid), "blocked", "--reason", f"the PR of #{work['id']} was refused {MAX_PR} times")
        else:
            tasks("move", str(tid), "open")
        return
    work = tasks("show", str(work["id"]))  # open_pr gave it its field pr
    accept(work)
    url = work["fields"].get("pr")
    tasks("section", str(tid), "result", "Tests passed, the owner check OK" + (f"; PR {url} merged" if url else ""))
    tasks("move", str(tid), "done")


ARC_CALLBACK = ["matt-flow", "arc-result"]  # a unit command: the ARC unit runs it with the results on stdin


def arc_unit() -> dict | None:
    """The ARC unit's answer on matt-flow:arc ({type, explicit?}); None without one."""
    provide = API.point("matt-flow:arc").provider()
    return provide({}) if provide else None


def arc_type() -> str | None:
    """The type of the ARC unit's task (the provider of matt-flow:arc); None without one."""
    unit = arc_unit()
    return unit["type"] if unit else None


def to_arc(task: dict, work: dict, cwd: Path, arc: Arc) -> None:
    """Red tests that may not be the work's: an ARC task in this task's place runs them on the commit the work started
    from; this task is done. The task is explicit where the unit takes it (each test's outcome from the run's report,
    an id the commit does not list `missing`, the others run). Its callback is `arc_result`, its data what that needs:
    whose of the chain they are, each one's result in the work's run, the work's own red tests and budget failure of
    the round."""
    clean = start_commit(cwd, arc.base)
    labels = [a for label in task["labels"] for a in ("--label", label)]
    data = {"work": work["id"], "tests_task": task["id"], "out": arc.out, "owners": arc.owners, "bad": arc.bad,
            "mine": arc.mine, "over": arc.over}
    bounds = {t: r.bound for d in (arc.bad, arc.mine) for t, r in d.items() if getattr(r, "bound", None) is not None}
    if bounds:
        data["bounds"] = bounds
    explicit = ["--field", "explicit=true"] if (arc_unit() or {}).get("explicit") else []
    made = tasks("spawn", str(task["id"]), f"ARC: other tests of #{work['id']}", "--type", arc_type(), *labels,
                 "--field", f"chain={work['fields']['chain']}", "--field", "tests=" + json.dumps(arc.ids),
                 "--field", f"commit={clean}", "--field", "callback=" + json.dumps(ARC_CALLBACK),
                 "--field", "data=" + json.dumps(data), *explicit)["id"]
    tasks("section", str(task["id"]), "result", f"Other tests failed ({', '.join(arc.ids)}): ARC #{made} runs them "
          f"on {clean[:10]}, where #{work['id']} started")
    tasks("move", str(task["id"]), "done")


def arc_result(data: dict) -> str:
    """The callback of an ARC task `to_arc` made, with its results, each judged by `verdict` with the marks at that
    commit. A test as the tests unit expects it there (passed) failed by the work's change. One bad there too is not
    the work's: a test of another task of the chain is a finding naming its owner and the new tests task's field
    chain_red (never perma red: the chain owns it, its end must make it pass); any other is perma red, committed on
    the work's branch (too-slow there too: nothing). One ARC could not check (skipped, missing, incomplete there, or
    every one when its request ended with an error: the comparison failed, the error says why): a chain's is a finding
    as one bad there; a project's goes back to the work, said unchecked. A new tests task takes the ARC task's place.
    The work goes back with one answer (the owner check's notes, its own red tests and budget failure of the round,
    the tests it broke and, apart, those not its own) when there is any; else the new tests task runs the tests
    again."""
    arc, req = data["task"], data["request"]
    given = arc["fields"]["data"]
    work = tasks("show", str(given["work"]))
    old = tasks("show", str(given["tests_task"]))
    check = check_of(old, work)
    cwd = Path(work["fields"]["slot"])
    owners = {t: int(o) for t, o in (given.get("owners") or {}).items()}
    work_bounds = given.get("bounds") or {}

    def with_bounds(bad: dict, bounds: dict) -> dict:
        return {t: Bad(r, bounds.get(t)) if r == "timeout" and isinstance(bounds.get(t), (int, float))
                and not isinstance(bounds.get(t), bool) else r for t, r in bad.items()}
    now = with_bounds(given.get("bad") or {}, work_bounds)
    mine = with_bounds(given.get("mine") or {}, work_bounds)
    error = req.get("error")
    raw_res = {} if error else req.get("results") or {}
    res = with_bounds(raw_res, req.get("bounds") or {})
    start = req["commit"]
    marked = marked_at(cwd, start)
    judged = {t: verdict(res.get(t), t in marked) for t in req["tests"]}
    broke = [t for t in req["tests"] if judged[t] == FINE]
    theirs = {t: owners[t] for t in req["tests"] if t in owners and t not in broke}  # the chain's: never perma red
    project = [t for t in req["tests"] if t not in owners and t not in broke]
    before = [t for t in project if judged[t] == BEFORE and res.get(t) != "too-slow"]  # bad before the change
    slow = [t for t in project if judged[t] == BEFORE and res.get(t) == "too-slow"]  # not the work's, not red
    unchecked = [t for t in project if judged[t] == UNCHECKED]
    said_ = [f"the comparison at {start[:10]} failed (ARC #{arc['id']}): {error}"] if error else []
    said_ += [f"too-slow at {start[:10]} too, not #{work['id']}'s: {', '.join(slow)}"] if slow else []
    notes = {}
    if before:
        why = f"failed at {start[:10]}, before the change of #{work['id']} (ARC #{arc['id']})"
        r = tests_cli("perma", "add", *before, "--why", why, cwd=cwd, check=False)
        if r.returncode:
            raise FlowError("`tests perma add` failed: " + (r.stdout + r.stderr).strip()[-TAIL:])
        git("add", "--", tests_info()["perma"], cwd=cwd)
        git("commit", "-q", "-m", f"#{work['id']} tests: {len(before)} test(s) perma red, failing before its change "
            f"(ARC #{arc['id']})", cwd=cwd)
        said_.append(f"perma red on {work['fields']['chain']}'s task/{work['id']}: {', '.join(before)}")
    keep = {k: v for k, v in old["fields"].items() if k != "session"}
    if theirs:
        there = f"the comparison failed: {error}" if error else {t: res.get(t) or "no result" for t in theirs}
        line, why_not = not_the_work_s(None, work, start, theirs, now, there, marked)
        said_.append(line)
        notes.update(why_not)
        keep[CHAIN_RED] = with_chain_red(old["fields"], start, theirs)
    fields = [a for k, v in keep.items() for a in ("--field", f"{k}={json.dumps(v)}")]
    labels = [a for label in old["labels"] for a in ("--label", label)]
    new = tasks("spawn", str(arc["id"]), old["title"], "--type", "tests", *labels, *fields)["id"]
    tasks("field", str(work["id"]), "tests", str(new))
    said_.append(f"tests again: #{new}")
    notes.update({t: f"could not be checked at {start[:10]}, where your task started: "
                     + (f"the comparison failed: {error}" if error else f"{said(res.get(t) or 'no result')} there")
                  for t in unchecked})
    gone = [t for t in broke if t not in owners]
    lead = ((f"Your change makes tests of the project fail that pass without it (at {start[:10]}, where your task "
             "started): your change broke them. " if gone else "") +
            ("Tests of the project fail with your change that could not be checked without it: they are yours to "
             "answer until they pass (each says why). " if unchecked else ""))
    aside = {t: now.get(t, "failed") for t in theirs}  # listed apart; the project's not the work's: only out
    failed = failure(start, mine, {t: now.get(t, "failed") for t in broke if t in owners},
                     {t: now.get(t, "failed") for t in [*gone, *unchecked]}, owners, lead,
                     without(given.get("out", ""), [*before, *slow]), notes, aside, given.get("over") or "")
    changes = review_changes(check)
    if failed or changes:
        back_to_work(tasks("show", str(new)), work, check, changes, failed)
        back = [*mine, *broke, *unchecked]
        said_.append(f"back to #{work['id']}" + (f": {', '.join(back)}" if back else
                                                 ": its budget" if given.get("over") else ": the owner check's notes"))
    return "; ".join(said_)


# --- type: owner-check ---

def check_input(task: dict, work: dict) -> str:
    tid, wid, run = task["id"], work["id"], f"{CLIENT} tasks"
    chain, slot = work["fields"]["chain"], work["fields"].get("slot", "")
    text = (f"Owner check of task #{wid}: {work['title']}.\n"
            f"The work is in the folder {slot}, branch task/{wid}, made from {chain}"
            + (f" (PR {work['fields']['pr']})" if work["fields"].get("pr") else "") + ".\n"
            f"Look at it as the person who will own this code: the task (`{run} show {wid}`), its result and the "
            f"diff (`git -C {slot} diff origin/{chain}...HEAD`, or `{chain}...HEAD` without a remote). "
            "Review the task and how it affects the rest of the system. Every real bug is CHANGES: a line of the "
            "task's description that is not met, a bug in the code the diff adds or changes, and a bug the task "
            "causes elsewhere (a caller, another module, a flow that worked before). Go through the description line "
            "by line and follow each line through the real code (the real callers and commands, not the tests' "
            "stubs), and try to make it fail with the cases it names or implies (a missing or empty input, an error "
            "from something it calls, something else happening at the same time). Then follow what the diff changes "
            "to everything that uses it. Name every real bug, not just the first: where it is, how it fails, and how "
            "to fix it. A finding is a bug only when you can say how it fails in normal use; reproduce it when that "
            "is cheap. Do not write at all: hypotheticals (a crash between two writes, another version of the "
            "software running beside this one, numbers at some scale), style, nice-to-haves, and problems the code "
            "had before this task that the task does not touch or make worse: they are not bugs of this task. "
            "Nothing real: OK. Do not change any file.\n"
            f"Write your opinion into your task: `{run} section {tid} opinion \"...\"`. Its first line is exactly "
            "OK (nothing to change) or CHANGES; then your notes in the first person, the way a teammate says "
            "them (\"I'd rather...\", \"this breaks when...\"). Then `" + f"{run} move {tid} done`.\n")
    return text


def prepare_check(data: dict) -> dict:
    task = data["task"]
    work = work_of(task)
    if work is None:
        return {}
    check_of(task, work)  # a work with no owner check: refused before a model is spent
    cwd = work_folder(work) if work["fields"].get("chain") else None
    if isinstance(cwd, str):
        return {"wait": cwd}
    return {"input": check_input(task, work), "ttl": SHORT_TTL, **({"cwd": str(cwd)} if cwd else {})}


def accept(work: dict) -> None:
    """The work is taken: its slot freed and its PR merged into the chain's branch with a merge commit, never a squash:
    the work's branch may hold the dev branch (a sync) and the chain's (before its tests); a squash would bring their
    changes in without their commits, and the next merge of the dev branch would meet them again as changes of its
    own. The slot goes first, by its number (its folder may be gone). gh only merges, never `--delete-branch` (a newer
    gh removes a worktree holding the branch): the work's branch is deleted here, on origin and locally, only while it
    still points at the PR's head; a failure of that is written down (the note `cleanup`) and the chain goes on."""
    slot = work["fields"].get("slot")
    if slot:
        release_slot(slot)
    url = work["fields"].get("pr")
    if url:
        try:
            env = prgh.env(API)
        except API.EchoError as e:
            raise FlowError(str(e))
        r = subprocess.run([*API.gh(), "pr", "merge", url, "--merge"], cwd=root(),
                           capture_output=True, text=True, encoding="utf-8", env=env)
        if r.returncode != 0:
            said = (r.stderr or r.stdout).strip()
            if not merged_anyway(work, url, said):  # the work did not land
                raise FlowError(f"merging {url}: {said}")
        delete_merged_branch(work, url)
    tasks("field", str(work["id"]), "merged", "true")


def delete_merged_branch(work: dict, url: str) -> None:
    """The merged PR's head branch deleted on origin and locally while it still points at the PR's head (gh names
    both); what could not be is written into the work's note `cleanup`, the merge stands."""
    try:
        env = prgh.env(API)
    except API.EchoError as e:
        tasks("section", str(work["id"]), "cleanup", f"the PR is merged; its branch is left: {e}"[-TAIL:])
        return
    r = subprocess.run([*API.gh(), "pr", "view", url, "--json", "headRefName,headRefOid"], cwd=root(),
                       capture_output=True, text=True, encoding="utf-8", env=env)
    try:
        info = json.loads(r.stdout) if r.returncode == 0 else {}
        name, head = info["headRefName"], info["headRefOid"]
    except (ValueError, KeyError, TypeError):
        tasks("section", str(work["id"]), "cleanup", ("the PR is merged; its branch is left: gh did not name its head:\n"
                                                    + (r.stderr or r.stdout).strip())[-TAIL:])
        return
    try:
        trouble, left = cleanup_branch(work, name, head, root())
    except FlowError as e:
        trouble, left = [str(e)], []
    if trouble or left:
        tasks("section", str(work["id"]), "cleanup", ("the PR is merged; " + "\n".join(trouble + left))[-TAIL:])


def pr_state(url: str) -> str:
    try:
        env = prgh.env(API)
    except API.EchoError:
        return ""
    r = subprocess.run([*API.gh(), "pr", "view", url, "--json", "state"], cwd=root(), capture_output=True, text=True,
                       encoding="utf-8", env=env)
    try:
        return json.loads(r.stdout)["state"] if r.returncode == 0 else ""
    except (ValueError, KeyError):
        return ""


def finish_check(data: dict) -> None:
    """The check's round is counted; its opinion waits for the tests, which run next and answer the work once."""
    task = tasks("show", str(data["task"]["id"]))
    if not handed(task) or work_of(task) is None:
        return
    tasks("field", str(task["id"]), "rounds", str(task["fields"].get("rounds", 0) + 1))


# --- type: chain-end ---

def prepare_end(data: dict) -> dict:
    task = data["task"]
    chain = task["fields"].get("chain")
    if not chain:
        return {}
    ensure_chain(chain)
    dev = dev_branch()
    cwd = slot_for(f"end{task['id']}", chain, dev)  # a chain planned before: the folder its slow tests ran in
    if isinstance(cwd, str):
        return {"wait": cwd}
    tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    if data.get("resume"):
        return {"cwd": str(cwd), "env": KEEP}
    off = marks_off(cwd) if has_tests() else []  # the agent works on the truth from the start
    tid, run = task["id"], f"{CLIENT} tasks"
    budget = float(settings().get("budget_end", BUDGET_END))
    text = (f"Every task of this feature is merged into {chain}. Work only in the folder {cwd} (branch {chain}).\n"
            "Make sure everything works together: build the project, run its checks and "
            f"`{CLIENT} {tests_unit()} lint`, fix what is broken and commit. "
            + run_one() + (f"After you hand in the chain's tests (fast and medium) run, within {budget:g}s together, "
                           "and what fails or is too slow comes back to you" if deep() else
                           "After you hand in the chain's tests run and what fails comes back to you")
            + ": the chain owns its tests. Fix the cause, never loosen or skip a test"
            + (" (" + MARKS_OFF.format(", ".join(off)).strip().rstrip(".") + "; a mark set again is taken off too)"
               if off else "")
            + (" (failures of the slow tests of this chain are in `slow tests` below)" if section(task, "slow tests")
               else "") + f". The PR into {dev} is opened for you after that. First write what you found and did, "
            f"`{run} section {tid} result \"...\"`, then `{run} move {tid} done`. When you cannot go on: "
            f"`{run} move {tid} blocked --reason \"...\"`.\n")
    for s in task["sections"]:
        if s["name"] != "description":
            text += f"\n## {s['name']}\n{s['text'].rstrip()}\n"
    found = chain_findings(task)
    if found:  # all of them: the end answers for the whole chain (a test red before a task's change is one)
        text += "\n## findings\nNotes the tasks of this feature left:\n" + "\n".join(f"- {f}" for f in found) + "\n"
    return {"cwd": str(cwd), "env": KEEP, "input": text}


def finish_end(data: dict) -> None:
    task = tasks("show", str(data["task"]["id"]))
    slot = task["fields"].get("slot")
    if not handed(task) or not slot:
        return
    cwd = Path(slot)
    if not uncommitted(task, cwd):
        return
    if not hand_in_tests(task, cwd):
        return
    tid = str(task["id"])
    why = open_pr(task, cwd, keep_slot=True, never=END_NOT)
    if why:
        if refused(task, why):
            tasks("move", tid, "blocked", "--reason", f"the PR was refused {MAX_PR} times")
        return
    if cwd.exists():
        echo("slots", "release", "--force", cwd=cwd, check=False)


def hand_in_tests(task: dict, cwd: Path, fill: bool = True, to: dict | None = None) -> bool:
    """The hand-in rules (chain-end's, and post-merge-tests' after a merge changed the chain): the chain's tests
    (`--task` against the dev branch, named), fast and medium only, within budget_end; plus the tests a base.json
    refresh took out of that selection (`owners_required`, on the merge task), named; only too-slow: each runs again
    alone; over the budget, too-slow alone or red: back to the agent of `to` (default: `task`; post-merge-tests: its
    merge-dev, give_back); red: `task` blocked after its rounds (counted on `task`). Green: the filler in the time
    left (fill=False: none). True when green."""
    tid, to = str(task["id"]), to or task
    off = marks_off(cwd)
    budget = float(settings().get("budget_end", BUDGET_END))
    on = deep()  # off: no budget kills the chain's tests (test_timeout bounds each); budget_end is the filler's
    clock = Clean(budget if on else None)
    base = chain_base(cwd, dev_branch()) if has_tests() else ""  # named, explicit for --task
    preserved = sorted(set(to["fields"].get("owners_required") or [])
                       | set(task["fields"].get("owners_required") or []))
    selections = [("--task",)]
    ids_paths = []
    if preserved:
        ids_paths.append(temp_text("".join(i + "\n" for i in preserved)))
        selections.append(("--ids-file", str(ids_paths[-1]), "--allow-missing", "--own"))
    # passed ones are not run again: only what the agent changed, or still fails
    rc, out, slow_only = 0, "", False
    try:
        for select in selections:
            rc, out = clock.run(cwd, *select, base=base, never=END_NOT, whole=True)
            slow_only = False
            if rc and rc != OVER:
                rc, out, slow_only = alone(cwd, base, rc, out, clock)
            if rc:
                break
    finally:
        for path in ids_paths:
            path.unlink(missing_ok=True)
    if rc == OVER:
        give_back(to, "tests", f"The chain's tests (fast and medium) took over {budget:g}s of budget together "
                  f"({BUDGET_RULE}) and were killed. The chain owns its tests: make them (or the code they run) "
                  "faster, never skip or loosen one, commit, then move the task to done again:\n" + out[-TAIL:])
        return False
    if rc and slow_only:  # the machine's load can do this as well as the test
        give_back(to, "tests", "The chain's tests are too-slow, also when run again alone (what each run "
                  "gave is below). Other tasks run on this machine beside the hand-in, so this can be load. "
                  + fix() + out[-TAIL:])
        return False
    if rc:
        rounds = task["fields"].get("test_rounds", 0) + 1
        tasks("field", tid, "test_rounds", str(rounds))
        if rounds >= MAX_TEST_ROUNDS:
            tasks("move", tid, "blocked", "--reason", f"the tests failed {rounds} times")
        else:
            give_back(to, "tests", "The chain's tests fail. " + (MARKS_OFF.format(", ".join(off)) if off else "")
                      + fix() + out[-TAIL:])
        return False
    settled(to, "tests")
    if fill:
        fill_end(task, cwd, base, clock.left() if on else budget)
    return True


MARKS_OFF = ("The red marks were taken off at the hand-in ({}): here every test must pass, the ones that were "
             "marked too. ")


def marks_off(cwd: Path) -> list[str]:
    """The chain's hand-in trusts no mark: every test marked red on purpose (`tests red add`) loses its mark,
    committed on the chain's branch, so its tests run as plain tests and no mark goes into the dev branch. -> the ids
    that were marked."""
    marks = (tests_info() or {}).get("marks")
    if not marks:
        return []
    red = f"{marks}/{tests_engine.MARKS}"  # the store itself (its .format) stays: only the marks go
    if not (cwd / red).exists():
        return []
    try:
        marked = sorted(json.loads((cwd / red).read_text(encoding="utf-8-sig")))
    except (OSError, ValueError):
        marked = []
    git("rm", "-q", "--ignore-unmatch", "--", red, cwd=cwd)
    (cwd / red).unlink(missing_ok=True)  # never committed: nothing for git to remove
    if git("status", "--porcelain", "--", red, cwd=cwd):
        git("commit", "-q", "-m", "chain end: the red marks off, every test must pass", "--", red, cwd=cwd)
    return marked


SLOW_LINE = re.compile(r"^too-slow: (\S*:\S+)", re.M)  # tests.py: `too-slow: ID (...)`, one per test
BAD_COUNT = re.compile(r"^\d+ passed or skipped, (\d+) failed or not run$", re.M)  # tests.py's summary


def alone(cwd: Path, base: str, rc: int, out: str, clock: "Clean",
          never: tuple[str, ...] = END_NOT, budget_is_over: bool = False) -> tuple[int, str, bool]:
    """A run whose only failures are too-slow: each of those runs again alone, one by one, in the budget seconds
    budget_end has left (clock: that budget). The hand-in runs while the runner runs other tasks, so a
    time in the parallel run says more about the load
    than about the test. -> (exit code, output, only too-slow). All pass alone: green (their passed runs are recorded
    on this code). Less than RERUN_FLOOR left, or a rerun cut by the end of the budget: the first run's red stands, as
    too-slow (the main run finished inside the budget: never OVER), or with budget_is_over (the release: the budget
    ran out, not the test's time) OVER. Any other failure: the first run's red, as is."""
    slow = SLOW_LINE.findall(out)
    bad = BAD_COUNT.findall(out)
    if not slow or not bad or int(bad[-1]) != len(slow):
        return rc, out, False
    notes = []
    for test in slow:
        if clock.left() < RERUN_FLOOR:
            out += f"\n\n{test}: too-slow, no time left in the budget to run it again alone"
            return (OVER, out, False) if budget_is_over else (rc, out, True)
        code, again = clock.run(cwd, "--id", test, base=base, never=never, whole=True)
        if code == OVER:
            out += f"\n\n{test}: its run alone was cut at the end of the budget:\n" + again
            return (OVER, out, False) if budget_is_over else (rc, out, True)
        if code:
            return rc, out + f"\n\nrun again alone, {test}:\n" + again, bool(SLOW_LINE.search(again))
        notes.append(test)
    return 0, f"too-slow in the parallel run, passed alone: {', '.join(notes)}", False


def fill_end(task: dict, cwd: Path, base: str, left: float) -> None:
    """The filler in the time the chain's tests left: the same selection (base, never) with --fill; its tests passed
    on this code, so only the filler runs. budget_end bounds the chain's tests; the filler takes what is left, but at
    least 3 tests, so the hand-in can run past budget_end by their time. Each test it lists to fix becomes a draft task;
    its lines go into the section `filler`, and so does a filler that did not run (a run that broke). Once per commit (a refused PR brings the task here again); it never blocks."""
    if not has_tests():
        return
    head = git("rev-parse", "HEAD", cwd=cwd)
    if task["fields"].get("filled") == head:
        return
    rc, out = suite(cwd, "--task", base=base, budget=max(left, 1.0), never=END_NOT, fill=True, whole=True)
    found = filler_found(out)
    if found is None:  # not marked filled: the next hand-in tries again
        tasks("section", str(task["id"]), "filler", f"The filler did not run (exit code {rc}); the hand-in went "
              "on. Its output:\n" + out[-TAIL:])
        return
    tasks("field", str(task["id"]), "filled", json.dumps(head))
    tasks("section", str(task["id"]), "filler", filler_report(task, *found))


def filler_report(task: dict, commit: str, lines: list[str]) -> str:
    """The text of a task's section `filler`: its first line, then each test to fix with its draft task."""
    made = [filler_task(task, commit, line) for line in lines]
    head_line = f"{FILLER}{commit}: " + (f"{len(made)} to fix" if made else "nothing to fix")
    return "\n".join([head_line, *made])


def filler_found(out: str) -> tuple[str, list[str]] | None:
    """The filler's section of a `tests run --fill` output: (the commit, its lines to fix); None when it has none."""
    rows = out.splitlines()
    start = next((i for i, l in enumerate(rows) if l.startswith(FILLER)), None)
    if start is None:
        return None
    commit = rows[start][len(FILLER):].split(":", 1)[0].strip()
    lines = []
    for l in rows[start + 1:]:
        if not l.startswith("  "):
            break
        lines.append(l.strip())
    return commit, lines


def filler_test_id(kind: str, rest: str) -> str:
    """The full id of a filler line's `KIND: ID (...)` rest: strips only the line's own suffix, keeping spaces and
    parentheses in the test id (as `py:case one (its bound 2 s)`)."""
    suffix = {"order-dependent": " (failed in the shuffled order, passed alone)",
              "flaky": " (failed with the others, passed alone; its runner ignores the order)"}.get(kind)
    if suffix and rest.endswith(suffix):
        return rest[:-len(suffix)]
    if kind == "too-slow":
        i = rest.rfind(" (")
        if i > 0:
            return rest[:i]
    if kind == "timeout":
        i = rest.rfind(" (its bound ")
        if i > 0 and rest.endswith(")"):
            return rest[:i]
    return rest


def filler_task(end: dict, commit: str, line: str) -> str:
    """A draft task for the filler's line `KIND: ID (...)` of a chain's hand-in (labelled with the chain: a label only,
    it is no dependency of the chain, nothing waits for it) or of a tests refresh (`end` has no chain). One task per
    test and kind: when one that is not gone (GONE: done, dropped, closed) has the title, this run's line and commit
    go into its section `seen again`. What was done, a line for the section `filler`."""
    kind, _, rest = line.partition(": ")
    test = filler_test_id(kind, rest)
    title = FILLER_TITLES.get(kind, "fix test {}").format(test)
    chain = end["fields"].get("chain")
    source = f"{chain}'s hand-in" if chain else "the tests refresh"
    seen = f"{chain or 'tests refresh'} (task #{end['id']}) at commit {commit}: {line}"
    try:  # read, then add: two hand-ins finishing at once can both make the task (a rare duplicate, accepted)
        same = [t for t in tasks("list") or [] if t["title"] == title and t["status"] not in GONE]
        if same:
            sid = str(same[0]["id"])
            before = section(tasks("show", sid), "seen again")
            tasks("section", sid, "seen again", "\n".join(x for x in (before, seen) if x))
            return f"{line}: task #{sid} is already there (this commit added to it)"
        body = (f"The filler of {source} (task #{end['id']}) ran test {test} at commit {commit}: {line}. Find "
                "out whether the code or the test is wrong and fix that cause; never loosen or skip a test, never tag "
                f"a speed. Run it: `{CLIENT} {tests_unit()} run --id {shlex.quote(test)}`.")
        # `tests`: as tests.py's "make test ID faster" drafts; `tasks list --label tests` lists every test to fix
        labels = (*(("--label", f"chain:{chain.split('/', 1)[1]}") if chain else ()), "--label", "tests")
        made = tasks("add", title, "--model-tag", TEST_MAINTENANCE_MODEL_TAG, *labels, "--body", body)
    except FlowError as e:  # the filler never blocks the hand-in
        return f"{line}: no task made: {e}"
    return f"{line}: draft task #{made['id']}"


# --- type: merge-dev ---

def chain_pr(task: dict) -> tuple[dict | None, str]:
    """The chain-end task a merge-dev task depends on, and the url of its PR into the dev branch ("" when none)."""
    deps = [tasks("show", str(d)) for d in task["deps"]]
    end = next((t for t in deps if t["type"] == "chain-end"), None)
    if end is None and task["fields"].get("spawned_by"):  # spawned by a merge-dev task: its chain-end is that one's
        return chain_pr(next(t for t in deps if t["id"] == task["fields"]["spawned_by"]))
    return end, (end["fields"].get("pr") or "") if end else ""


def merging(cwd: Path) -> bool:
    """A merge is under way in the folder (MERGE_HEAD): the agent's, not concluded yet."""
    return (cwd / git("rev-parse", "--git-path", "MERGE_HEAD", cwd=cwd)).exists()


def unmerged(cwd: Path) -> list[str]:
    return git("diff", "--name-only", "--diff-filter=U", cwd=cwd).splitlines()


def contains(cwd: Path, commit: str) -> bool:
    """`commit` is in the folder's HEAD."""
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, "HEAD"], cwd=cwd,
                          capture_output=True).returncode == 0


def union_base_files(cwd: Path, files: list[str]) -> tuple[list[str], bool]:
    """A base.json conflict is never left to an agent: its two sides' records are unioned, staged, and the remaining
    conflicts returned (no discovery here: no new test is claimed before its task records it). The bool says this
    call resolved a base.json conflict."""
    if stopped(files):
        return files, False
    info = tests_info()
    base = info.get("base") if info else None
    if base and base in files:
        write_base_union(cwd, base)
        return unmerged(cwd), True
    return files, False


def bring_dev(task: dict, cwd: Path) -> list[str]:
    """Merges the dev branch into the chain's branch in the folder (a merge commit, never a rebase: what the chain
    holds stays as it is). -> the files in conflict, left to the agent ([]: clean, or nothing new on dev). The task's
    fields: `before` (the chain's commit before its first merge: the tests run again when the chain moved from it),
    `dev_at` (the dev commit merged), `merge_head` (HEAD after a merge without conflicts, or with nothing new: past it
    the agent changed something), `conflicts` (once true it stays: the actuality merge decays more) and
    `conflict_files`. A merge already under way is the agent's: its files in conflict, nothing merged again; only a
    base.json conflict this call resolved is committed, another pending merge stays for the agent."""
    tid, chain = str(task["id"]), task["fields"]["chain"]
    if merging(cwd):
        files, resolved = union_base_files(cwd, unmerged(cwd))
        if resolved and not files and merging(cwd):
            git("commit", "--no-edit", "-q", cwd=cwd)
        return files
    if has_origin(cwd) and not dirty(cwd):
        git("pull", "-q", "--ff-only", "origin", chain, cwd=cwd, check=False)  # a reused folder may lag behind
    # Taken once, also when a blocked task is prepared again: a fresh merge of dev still compares with what the chain
    # handed in, so every merge since then counts as a change (its tests run on it).
    if not task["fields"].get("before"):
        set_field(task, "before", git("rev-parse", "HEAD", cwd=cwd))
    at = git("rev-parse", chain_base(cwd, dev_branch()), cwd=cwd)
    set_field(task, "dev_at", at)
    if contains(cwd, at):
        if not task["fields"].get("merge_head"):
            set_field(task, "merge_head", git("rev-parse", "HEAD", cwd=cwd))
        return []
    files = start_merge(cwd, at, f"Merge {dev_branch()} into {chain}")
    files, resolved = union_base_files(cwd, files)
    if stopped(files):
        return files
    if files:
        tasks("field", tid, "conflicts", "true")
        task["fields"]["conflicts"] = True
        set_field(task, "conflict_files", sorted(set(task["fields"].get("conflict_files") or []) | set(files)))
    else:
        if resolved and merging(cwd):
            git("commit", "--no-edit", "-q", cwd=cwd)
        set_field(task, "merge_head", git("rev-parse", "HEAD", cwd=cwd))
    return files


def set_field(task: dict, name: str, value) -> None:
    tasks("field", str(task["id"]), name, json.dumps(value))
    task["fields"][name] = value


def set_field_file(task: dict, name: str, value) -> None:
    """A task field written from a temp file: a long value (a test id list) never goes on the command line."""
    path = temp_text(json.dumps(value))
    try:
        tasks("field", str(task["id"]), name, "--from-file", str(path))
    finally:
        path.unlink(missing_ok=True)
    task["fields"][name] = value


RESOLVE = ("Resolve each conflict by reading both sides and keeping what each side meant: the chain's change and the "
           "dev branch's both stay unless one truly replaces the other. Never take one side wholesale to make it "
           "merge (no `-X ours`/`-X theirs`, no `checkout --ours/--theirs` of a whole file, no deleting a file the "
           "other side changed): the dev branch's side too, other people's work that nobody reviews in this merge. "
           "Never drop a test. ")


def merge_input(task: dict, cwd: Path, url: str, files: list[str]) -> str:
    tid, chain, dev, run = task["id"], task["fields"]["chain"], dev_branch(), f"{CLIENT} tasks"
    budget = float(settings().get("budget_end", BUDGET_END))
    if files:
        what = (f"{dev} is merged into {chain} in this folder (`git merge {task['fields'].get('dev_at', dev)}`), "
                "with conflicts in:\n" +
                "\n".join(f"- {f}" for f in files) + "\n" + RESOLVE + "Then conclude the merge with a commit.\n")
    else:
        what = f"{dev} is merged into {chain} in this folder without conflicts (or it had nothing new).\n"
    landed = (f"after you hand in, task #{task['fields']['post_merge']} runs the chain's tests and task "
              f"#{task['fields']['land']} merges its PR {url}; no person looks at it")
    return (f"You bring the chain {chain} into {dev}: {landed}, so nothing may be lost. Work only in the folder {cwd} "
            f"(branch {chain}).\n" + what +
            f"Build the project, run its checks and `{CLIENT} {tests_unit()} lint`; fix what the merge broke "
            "and commit. Do not push, do not merge the PR, do not rebase or reset, and do not run the tests: when the "
            f"merge changed the chain, its tests (fast and medium) run after you hand in, within {budget:g}s, and "
            "what fails comes back to you. Fix the cause, never loosen or skip a test. After you hand in, every line "
            "either side added (the chain's and the dev branch's) must still be there and no file one side changed "
            "may end as the other side's version; when the merge truly has to drop or rewrite a change (both sides "
            "changed the same lines, or one side's fix superseded the other's), say which and why in your result "
            f"and name the file: `{run} field {tid} changed_on_purpose '[\"PATH\", ...]'`. First write "
            f"what you found and did (each conflict and how you resolved it), `{run} section {tid} result \"...\"`, "
            f"then `{run} move {tid} done`. When you cannot resolve it without losing a side's change: "
            f"`{run} move {tid} blocked --reason \"...\"` (a person decides).\n")


# --- merge-dev by a script: what it can merge it merges, the rest it hands to an agent task it spawns ---

LEVELS = ("low", "medium", "high")
MERGE_DEFAULTS = {"union": [], "version": [], "regenerate": {}, "model_tags": [], "default": MERGE_MODEL_TAG,
                  "escalate_hunks": 0}
VERSION_LINE = re.compile(r'^(\s*"version"\s*:\s*")(\d+)(".*)$')


def merge_config() -> dict:
    """The setting `merge` over MERGE_DEFAULTS: `union` (globs: append-only files, both sides' lines kept; catalog's
    hits always), `version` (globs: a conflict where each side holds only a `"version": "N"` line takes the higher N plus
    one), `regenerate` ({"paths": [globs], "run": [[argv], ...]}: files made by commands, made again once nothing
    else is left), `model_tags` ([{"glob", "model_tag"}], the first that matches a file left over), `default` (the tag of a
    file no rule matches), `escalate_hunks` (more conflicts than this: one tag up; 0: never)."""
    cfg = {**MERGE_DEFAULTS, **(settings().get("merge") or {})}
    return {**cfg, "union": [*(f"{d}*.jsonl" for d in ignored()), *cfg["union"]]}


def matches(path: str, globs) -> bool:
    return any(fnmatch.fnmatch(path, g) for g in globs or ())


def blocks(text: str) -> list | None:
    """The file as a list of plain lines and conflicts (ours, theirs); None when it holds no conflict."""
    out, state, ours, theirs, found = [], None, [], [], False
    for line in text.splitlines(keepends=True):
        if line.startswith("<<<<<<<"):
            state, ours, theirs, found = "ours", [], [], True
        elif state == "ours" and line.startswith("|||||||"):
            state = "base"
        elif state in ("ours", "base") and line.startswith("======="):
            state = "theirs"
        elif state == "theirs" and line.startswith(">>>>>>>"):
            out.append((ours, theirs))
            state = None
        elif state == "ours":
            ours.append(line)
        elif state == "theirs":
            theirs.append(line)
        elif state is None:
            out.append(line)
    return out if found and state is None else None


def union(parts: list) -> str:
    return "".join(p if isinstance(p, str) else "".join(p[0] + [l for l in p[1] if l not in p[0]]) for p in parts)


def version(parts: list) -> str | None:
    """Each conflict a lone version line on both sides: the higher version plus one; None when any conflict is not."""
    out = []
    for p in parts:
        if isinstance(p, str):
            out.append(p)
            continue
        found = [VERSION_LINE.match(side[0].rstrip("\r\n")) if len(side) == 1 else None for side in p]
        if not all(found):
            return None
        n = max(int(m.group(2)) for m in found)
        end = p[0][0][len(p[0][0].rstrip("\r\n")):]
        out.append(f"{found[0].group(1)}{n + 1}{found[0].group(3)}{end}")
    return "".join(out)


def base_ids(text: str, where: str) -> list[str]:
    """The test ids in a base.json version, read as the catalog reads it (a BOM allowed, a record checked)."""
    try:
        data = json.loads(text.lstrip("\ufeff"))
    except ValueError as e:
        raise FlowError(f"{where}: not JSON ({e}); fix the file, the owner catalog is read whole")
    if not (isinstance(data, dict) and isinstance(data.get("tests"), list)
            and all(isinstance(t, str) for t in data["tests"])):
        raise FlowError(f"{where}: no owner record ({{\"tests\": [ID, ...]}}); fix the file, the owner catalog is "
                        "read whole")
    return list(data["tests"])


def base_blob(cwd: Path, ref: str, where: str) -> list[str] | None:
    """A base.json version at a git ref (a stage or COMMIT:path); None when that ref has no file. A read or parse
    failure is an error, never an empty side."""
    code, sha, said = git_code("rev-parse", "--verify", "--quiet", ref, cwd=cwd)
    if code == 1:  # no such file at that ref (one side deleted it)
        return None
    if code:
        raise FlowError(f"git rev-parse {ref}: {said}")
    code, text, said = git_code("cat-file", "-p", sha, cwd=cwd)
    if code:
        raise FlowError(f"git cat-file {ref}: {said}")
    return base_ids(text, where)


def write_base_union(cwd: Path, f: str) -> None:
    """base.json conflicted: both sides' ids written as a valid base, staged (never one side's version)."""
    ours = base_blob(cwd, f":2:{f}", f"{f} (stage 2)")
    theirs = base_blob(cwd, f":3:{f}", f"{f} (stage 3)")
    if ours is None and theirs is None:
        raise FlowError(f"{f}: neither side has a base record to union")
    path = cwd / f
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"tests": sorted(set(ours or []) | set(theirs or []))}, indent=1) + "\n",
                    encoding="utf-8", newline="\n")
    git("add", "--", f, cwd=cwd)


def resolve_mechanically(cwd: Path, files: list[str], cfg: dict) -> tuple[list[str], list[str], list[str]]:
    """The conflicts a rule resolves, staged. -> (files left, lines saying what was done, files changed on purpose:
    a version both sides bumped, a file made again). base.json is a generated file: a conflict in it unions both
    sides' records, never one side's (no discovery here: a work task's new tests are not claimed by a sync or merge)."""
    done, left, purpose = [], [], []
    info = tests_info()
    base = info.get("base") if info else None
    base_here = base if base and base in files else None
    for f in files:
        if f == base_here:
            continue
        path = cwd / f
        parts = blocks(path.read_text(encoding="utf-8", errors="replace")) if path.is_file() else None
        text, how = None, ""
        if parts is not None and matches(f, cfg["union"]):
            text, how = union(parts), "both sides' lines"
        elif parts is not None and matches(f, cfg["version"]):
            text, how = version(parts), "the higher version plus one"
            purpose += [f] * (text is not None)
        if text is None:
            left.append(f)
            continue
        path.write_bytes(text.encode("utf-8"))
        git("add", "--", f, cwd=cwd)
        done.append(f"- {f}: {how}")
    if base_here:
        write_base_union(cwd, base_here)  # valid at once, so the agent never sees base.json in conflict
    regen = cfg["regenerate"] or {}
    made = [f for f in left if matches(f, regen.get("paths"))]
    for f in made:  # one side, never conflict markers: the commands that make them again read them, the agent's
        git("checkout", "--ours", "--", f, cwd=cwd, check=False)  # run too
    if made and len(made) == len(left):  # made again only from sources that merged: nothing else may be open
        for argv in regen.get("run") or []:
            argv = [sys.executable if a == "python" else a for a in argv]
            r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, encoding="utf-8")
            if r.returncode != 0:
                done.append(f"- `{' '.join(argv)}` failed: {(r.stdout + r.stderr).strip()[-300:]}")
                return left, done, purpose
        git("add", "-A", "--", *sorted({f.split("/")[0] for f in made}), cwd=cwd, check=False)
        left = [f for f in made if f in unmerged(cwd)]
        purpose += [f for f in made if f not in left]
        run = "; ".join(" ".join(a) for a in regen.get("run") or [])
        done += [f"- {f}: made again ({run})" for f in made if f not in left]
    if base_here:
        done.append(f"- {base_here}: regenerated (both sides' tests kept)")
    return left, done, purpose


def merge_model_tag(cwd: Path, files: list[str], cfg: dict) -> str:
    """The tag for what is left: the highest its files' rules give (`model_tags`, else `default`); more conflicts than
    `escalate_hunks`: one up."""
    level = 0
    for f in files:
        rule = next((r for r in cfg["model_tags"] if fnmatch.fnmatch(f, r["glob"])), None)
        level = max(level, LEVELS.index(rule["model_tag"] if rule else cfg["default"]))
    hunks = sum(len(MARKER_OPEN.findall((cwd / f).read_text(encoding="utf-8", errors="replace")))
                for f in files if (cwd / f).is_file())
    if cfg["escalate_hunks"] and hunks > cfg["escalate_hunks"]:
        level = min(level + 1, len(LEVELS) - 1)
    return LEVELS[level]


# --- the merge rail: the script merges by the rules; an agent task it spawns takes what is left ---

def start_merge(cwd: Path, ref: str, message: str) -> list[str]:
    """Merges `ref` into the folder's HEAD (a merge commit, never a rebase: what the branch holds stays as it is),
    unless it holds `ref` already or a merge is under way. -> the files in conflict ([]: clean, or nothing to merge),
    or one line "(...)" when git stopped without a conflict (a hook, a file in the way)."""
    if not merging(cwd):
        if contains(cwd, ref):
            return []
        r = subprocess.run(["git", "merge", "--no-ff", "--no-edit", "-m", message, ref], cwd=cwd,
                           capture_output=True, text=True, encoding="utf-8")
        if not unmerged(cwd) and (merging(cwd) or not contains(cwd, ref)):
            return [f"(the merge of {ref[:12] if SHA.fullmatch(ref) else ref} stopped without a conflict; git said: "
                    f"{(r.stderr or r.stdout).strip()[-500:]})"]
    return unmerged(cwd)


SHA = re.compile(r"[0-9a-f]{40}")


def stopped(files: list[str]) -> bool:
    """start_merge's answer is why git stopped, not files."""
    return bool(files) and files[0].startswith("(")


def settle(cwd: Path, files: list[str], cfg: dict) -> tuple[list[str], list[str], list[str]]:
    """The rules resolve what they can (resolve_mechanically); nothing left, the merge is committed. -> (files left,
    or start_merge's line; lines saying what was done; files changed on purpose)."""
    if stopped(files):
        return files, [], []
    left, done, purpose = resolve_mechanically(cwd, files, cfg) if files else ([], [], [])
    if not left and merging(cwd):
        git("commit", "--no-edit", "-q", cwd=cwd)
    return left, done, purpose


Merged = list[tuple[str, Path, list[str], list[str]]]  # (branch, folder, left, done) per branch the task merges

CAME_BACK = "The script merged it and its finish sent it back: see the notes above."
NOT_HANDED = ("retry", "mechanical", "resolved_by", "spawned_by", "released", "model_tag")


def scripted(task: dict) -> bool:
    """The rail merges for this task: not one it spawned (an agent's)."""
    return not task["fields"].get("spawned_by")


def due(task: dict, cwd: Path) -> dict | None:
    """The script session a rail task still owes: the retry its finish asked for, or its end once handed off."""
    f = task["fields"]
    if f.get("retry"):
        return script_session(task, cwd, f["retry"]["why"], f["retry"].get("wait", 0))
    if f.get("resolved_by"):  # handed off already; its finish has not run yet
        return script_session(task, cwd, f"handed to #{f['resolved_by']}", 0)
    return None


def by_script(task: dict, cwd: Path, merge) -> dict:
    """The rail's turn at a task that merges (scripted): `merge(cfg)` merges what the task merges and settles it
    -> Merged. Nothing left: the task is done without an agent (a script session; its finish checks it as an agent's
    merge). Something left, or the task came back from its finish: hand_off."""
    cfg = merge_config()
    came_back = task["fields"].get("mechanical") is not None
    done, left, level = [], [], 0
    for branch, folder, files, did in merge(cfg):
        done += [f"- {branch}: {d[2:]}" for d in did]
        left += [f"- {branch} ({folder}): {f}" for f in files]
        if files:
            tag = cfg["default"] if stopped(files) else merge_model_tag(folder, files, cfg)
            level = max(level, LEVELS.index(tag))
    if left or came_back:
        plan = ([CAME_BACK] if came_back else []) + (["Done by the script:", *done] if done else []) + (
            ["Left to you:", *left] if left else [])
        return hand_off(task, cwd, LEVELS[level] if left else cfg["default"], "\n".join(plan))
    set_field(task, "mechanical", "\n".join(done) or "no conflicts")
    tasks("section", str(task["id"]), "result", "Merged by the script, no agent:\n" + task["fields"]["mechanical"])
    return script_session(task, cwd, "merged by the script", 0)


def hand_off(task: dict, cwd: Path, tag: str, plan: str) -> dict:
    """An agent task of the same type in this one's place (`tasks spawn`): every field but the session's
    (NOT_HANDED), the labels, the notes that came back and the `merge plan`; it takes the folders as they are. Tasks
    naming this one follow `resolved_by` (merge_of). This one is done (a script session)."""
    tid = str(task["id"])
    f = tasks("show", tid)["fields"]  # the store's: prepare set some on the way
    extra = [a for k, v in f.items() if k not in NOT_HANDED for a in ("--field", f"{k}={json.dumps(v)}")]
    extra += [a for label in task["labels"] for a in ("--label", label)]
    new = tasks("spawn", tid, f"Resolve what the script left: {task['title']}", "--type", task["type"],
                "--model-tag", tag, "--field", f"spawned_by={tid}", *extra)["id"]
    for sec in task["sections"]:
        if sec["name"] not in ("description", "result"):
            tasks("section", str(new), sec["name"], sec["text"])
    tasks("section", str(new), "merge plan", plan)
    set_field(task, "resolved_by", new)
    tasks("section", tid, "result", f"handed to #{new} (tag {tag}):\n{plan}")
    return script_session(task, cwd, f"handed to #{new}", 0)


def notes(task: dict) -> str:
    """The task's sections but its description, for its agent's prompt."""
    return "".join(f"\n## {sec['name']}\n{sec['text'].rstrip()}\n" for sec in task["sections"]
                   if sec["name"] != "description")


def merge_dev_merges(task: dict, cwd: Path, files: list[str], cfg: dict) -> Merged:
    """merge-dev on the rail: bring_dev merged already; the rules settle it."""
    left, done, purpose = settle(cwd, files, cfg)
    if purpose:
        set_field(task, "changed_on_purpose", sorted({*(task["fields"].get("changed_on_purpose") or []), *purpose}))
    if not left:
        set_field(task, "merge_head", git("rev-parse", "HEAD", cwd=cwd))
    return [(task["fields"]["chain"], cwd, left, done)]


def script_session(task: dict, cwd: Path | str, why: str, wait: float) -> dict:
    """A session without a model (`matt-flow session`): it waits, then moves the task to done, so its finish runs again
    with no agent's round spent."""
    set_field(task, "retry", {"why": why, "wait": wait})
    return {**MECHANICAL, "cwd": str(cwd), "input": "merge-dev"}


def prepare_merge(data: dict) -> dict:
    task = data["task"]
    chain = task["fields"].get("chain")
    if not chain:
        return {}
    if not split(task):  # blocked before a model is spent
        raise FlowError(f"#{task['id']} names no land task (field land): not a chain of `matt-flow plan`")
    end, url = chain_pr(task)  # one at a time, against a release too: the key `dev` (its type's exclusive), the runner keeps it
    if not url:
        raise FlowError(f"no PR of {chain} into the dev branch to merge (the chain-end task"
                        + (f" #{end['id']}" if end else "") + " has none)")
    retry = task["fields"].get("retry") or {}
    wait = float(retry.get("wait", 0))
    if task["fields"].get("merged"):  # only the steps after the merge are left: the chain's branch may be gone
        return script_session(task, root(), retry.get("why", "after the merge"), wait)
    if pr_state(url) == "MERGED":  # by a person, or by an earlier finish cut short
        return script_session(task, root(), retry.get("why", "the PR is merged already"), wait)
    cwd = slot_for(merge_slot_name(chain), chain, dev_branch())
    if isinstance(cwd, str):
        return {"wait": cwd}
    tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    pending = due(task, cwd)
    if pending:
        return pending
    files = bring_dev(task, cwd)
    if scripted(task):
        return by_script(task, cwd, lambda cfg: merge_dev_merges(task, cwd, files, cfg))
    if data.get("resume"):
        return {"cwd": str(cwd), "env": KEEP}
    return {"cwd": str(cwd), "env": KEEP, "input": merge_input(task, cwd, url, files) + notes(task)}


def retry_merge(tid: int) -> None:
    """The script session of a merge-dev task: waits as its retry says, then hands it in (its finish runs)."""
    task = tasks("show", str(tid))
    retry = task["fields"].get("retry") or {}
    time.sleep(max(0.0, float(retry.get("wait", 0))))
    tasks("field", str(tid), "retry", "--remove")
    tasks("move", str(tid), "done")


MARKER = re.compile(r"^(<{7}|>{7})( |$)", re.M)
MARKER_OPEN = re.compile(r"^<{7}( |$)", re.M)


def merge_ready(task: dict, cwd: Path) -> bool:
    """The agent's merge is concluded: no merge under way, nothing uncommitted, the dev commit inside the chain, no
    conflict marker left in the files that were in conflict, no change of the chain lost. What is not goes back."""
    tid = task["id"]
    if merging(cwd) or unmerged(cwd):
        send_back(tid, "merge", "The merge is not concluded (`git status`). " + RESOLVE + "Then commit it and move "
                  "the task to done again:\n" + "\n".join(unmerged(cwd)[:20]))
        return False
    if not uncommitted(task, cwd):
        return False
    at = task["fields"].get("dev_at")
    if at and not contains(cwd, at):
        send_back(tid, "merge", f"The dev branch's commit {at[:12]} is no longer in the chain's branch (a reset or a "
                  f"rebase?). Merge it again, `git merge {at}`, resolving what conflicts, commit, then move the task "
                  "to done again.")
        return False
    left = [f for f in task["fields"].get("conflict_files") or [] if (cwd / f).is_file()
            and MARKER.search((cwd / f).read_text(encoding="utf-8", errors="replace"))]
    if left:
        send_back(tid, "merge", "Conflict markers are left in files that were in conflict; resolve them, commit, "
                  "then move the task to done again:\n" + "\n".join(left))
        return False
    lost = lost_changes(task, cwd)
    if lost:
        send_back(tid, "merge", "Changes are gone after the merge (the chain's or the dev branch's). " + RESOLVE +
                  "Bring them back, commit, then move the task to done again. A change the merge truly had to drop "
                  "or rewrite (both sides changed the same lines, or one side's change superseded the other's): say "
                  "which and why in your result and name its file in the field `changed_on_purpose` (`"
                  f"{CLIENT} tasks field {tid} changed_on_purpose '[\"PATH\"]'`):\n" + "\n".join(lost))
        return False
    settled(task, "merge")
    return True


def tree(cwd: Path, ref: str) -> dict[str, str]:
    """path -> blob of every file in `ref`."""
    out = {}
    for item in git("ls-tree", "-r", "-z", ref, cwd=cwd).split("\0"):
        if "\t" in item:
            meta, path = item.split("\t", 1)
            out[path] = meta.split()[2]
    return out


def lost_changes(task: dict, cwd: Path) -> list[str]:
    """A mechanical net under the agent's resolution, both ways: what the chain changed (merge base -> `before`) and
    what the dev branch changed (merge base -> `dev_at`: other people's work, landed, that nobody reviews here). ->
    what is lost, a line per file (lost_side)."""
    before, at = task["fields"].get("before"), task["fields"].get("dev_at")
    if not before or not at:
        return []
    base = git("merge-base", before, at, cwd=cwd, check=False)
    if not base:
        return []
    old, mine, dev, now = tree(cwd, base), tree(cwd, before), tree(cwd, at), tree(cwd, "HEAD")
    spared = set(task["fields"].get("changed_on_purpose") or [])
    extra = []
    info = tests_info()
    catalog = info.get("base") if info else None
    if catalog:  # generated: exempt only when the committed base still holds both parents' ids
        try:
            want = set(base_blob(cwd, f"{before}:{catalog}", f"{catalog} (the chain)") or [])
            want |= set(base_blob(cwd, f"{at}:{catalog}", f"{catalog} (the dev branch)") or [])
            have = set(base_blob(cwd, f"HEAD:{catalog}", f"{catalog} (HEAD)") or [])
        except FlowError as e:
            extra.append(str(e))
        else:
            missing = sorted(want - have)
            if missing:
                extra.append(f"{catalog}: tests both sides had are gone: " + ", ".join(missing[:10])
                             + (f" (and {len(missing) - 10} more)" if len(missing) > 10 else ""))
            else:
                spared.add(catalog)
    return (extra + lost_side(cwd, base, before, "the chain", old, mine, "the dev branch", dev, now, spared)
            + lost_side(cwd, base, at, "the dev branch", old, dev, "the chain", mine, now, spared))


def lost_side(cwd: Path, base: str, ref: str, side: str, old: dict, own: dict, other_name: str, other: dict,
              now: dict, spared: set) -> list[str]:
    """For each file `side` changed (base -> ref): the result must hold that change (held). Where it overlaps what
    the result did (both sides changed the same lines), every line `side` added must still be in it. A file named in
    `changed_on_purpose` is spared (the agent says why in its result: a change superseded by the other side's)."""
    out = []
    for f in git("diff", "--name-only", "-z", "--no-renames", base, ref, cwd=cwd).split("\0"):
        if not f or f in spared or now.get(f) == own.get(f):
            continue  # this side's version as it was
        verdict = held(cwd, f, old, own, other, now)
        if verdict:
            continue
        missing = []
        if f in now and f in own:
            diff = git("diff", "-U0", "--no-renames", base, ref, "--", f, cwd=cwd)
            added = [l[1:].strip() for l in diff.splitlines() if l.startswith("+") and not l.startswith("+++")]
            lines = {l.strip() for l in git("show", f"HEAD:{f}", cwd=cwd, check=False).splitlines()}
            missing = [l for l in added if l and l not in lines]
        if verdict is None and not missing:
            continue  # overlapping changes, resolved with this side's lines kept
        if f not in now:
            out.append(f"{f}: deleted, {side}'s change to it is gone")
        elif now.get(f) == other.get(f):
            out.append(f"{f}: ends as {other_name}'s version, {side}'s change to it is gone")
        elif missing:
            out.append(f"{f}: lines {side} added are gone: " + " | ".join(missing[:5])
                       + (f" (and {len(missing) - 5} more)" if len(missing) > 5 else ""))
        else:
            out.append(f"{f}: {side}'s change to it is not in the result")
    return out


def held(cwd: Path, f: str, old: dict, own: dict, other: dict, now: dict) -> bool | None:
    """Whether the result holds one side's change to `f` (the merge base's tree `old` -> the side's `own`): merging
    that change into the result is clean and changes nothing. The result may hold it because the other side made the
    same change (a squash brought it in before) and built on it: comparing the result with one side's version reads
    that as a loss. None: the change overlaps what the result did (a conflict, a file one side deleted and the other
    changed): the merge cannot say."""
    if f not in own:  # this side deleted it
        return True if f not in now else (False if other.get(f) == old.get(f) else None)
    if f not in now:
        return False
    blob = old.get(f) or subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=cwd, input=b"",
                                        capture_output=True).stdout.decode().strip()  # this side made it
    r = subprocess.run(["git", "merge-file", "-p", "--object-id", now[f], blob, own[f]], cwd=cwd,
                       capture_output=True)
    if r.returncode != 0:  # conflicts (a count) or an error
        return None
    return r.stdout == subprocess.run(["git", "cat-file", "blob", now[f]], cwd=cwd, capture_output=True).stdout


MAX_DEV_ROUNDS = 3  # the dev branch moved during the tests this often in one finish: try again later
NO_AGENT = re.compile(r"(?i)\b(401|403|forbidden|permission|not authori[sz]ed|authentication|gh auth login|"
                      r"review is required|approving review|must be reviewed|base branch policy prohibits|"
                      r"merge commits are not allowed|linear history|merge queue)")  # refusals a person fixes, not the agent
# A base branch that requires a merge queue: gh queues the PR instead of merging it (a zero exit, the PR still open);
# merge_pr names it so, and a person merges the PR or turns the queue off.
MERGE_QUEUE = re.compile(r"(?i)merge queue")
QUEUED = "gh exited 0 but the PR is {state}, not MERGED: the base branch has a merge queue, the PR was queued"


def release_slot(slot: str, *expect: str) -> subprocess.CompletedProcess:
    """`slots release --force` of the slot at `slot` by its number, run from the main checkout: a slot whose folder is
    gone (removed by hand, or by gh's worktree cleanup) is released all the same. `expect`: --expect-task T
    --expect-branch B. Exit 0 released, 3 not that reservation (left), else a failure."""
    return echo("slots", "release", "--slot", Path(slot).name, "--force", *expect, cwd=root(), check=False)


CLEANUP = "the PR is merged; gh's cleanup failed:\n"


def merged_anyway(task: dict, url: str, said: str) -> bool:
    """A nonzero `gh pr merge`: False when the PR did not land (`said` is a refusal); True when it landed and only the
    cleanup failed, which is written into the note `cleanup`."""
    if pr_state(url) != "MERGED":
        return False
    tasks("section", str(task["id"]), "cleanup", f"{CLEANUP}{said}"[-TAIL:])
    return True


def free_slot(task: dict) -> bool:
    """The merge-dev slot freed: True when it is free (or was already, or is another task's now), False when our
    release genuinely failed or the slot still holds the chain's branch, the slot field staying for the retry. The
    release names the reservation it expects, so a slot re-reserved after a cut run is never reset and freed under its
    new task. The release runs by the slot's number, whether its folder is there or not: a folder gone never leaves the
    reservation behind; a folder that holds no such branch is free: the branch matters, not the folder."""
    slot = task["fields"].get("slot")
    if not slot:
        return True
    chain = task["fields"]["chain"]
    code = release_slot(slot, "--expect-task", merge_slot_name(chain), "--expect-branch", chain).returncode
    held = worktree_of(task["fields"]["chain"])
    if held is not None and os.path.normcase(str(held)) == os.path.normcase(str(Path(slot))):
        return False  # the slot still holds the chain's branch: not freed, whatever the release said
    if code == 3:  # not our reservation any more (a reassigned slot, or one already free): our field is stale
        tasks("field", str(task["id"]), "slot", "--remove")
        return True
    if code:  # a genuine release failure (a dirty worktree, a lock): retried
        return False
    tasks("field", str(task["id"]), "slot", "--remove")
    return True


def settle_slot(owner: dict, task: dict) -> bool:
    """The merge-dev task `owner`'s slot freed; when it is not, `task` (land, whose steps run) is reopened for the
    retry. False: it did not settle, the retry is set."""
    if free_slot(owner):
        return True
    slot = owner["fields"].get("slot")
    why = f"the merge-dev slot {slot} still holds {owner['fields']['chain']}: it is not freed"
    later(task, why, "the merge-dev slot could not be freed", "cleanup_attempts")
    return False


def finish_merge(data: dict) -> None:
    task = tasks("show", str(data["task"]["id"]))
    if not handed(task) or task["fields"].get("resolved_by"):  # the task it spawned merges from here on
        return
    tid, chain = str(task["id"]), task["fields"]["chain"]
    _, url = chain_pr(task)
    if not url:
        tasks("move", tid, "blocked", "--reason", f"no PR of {chain} into the dev branch to merge")
        return
    # its tests (post-merge-tests) and its landing (land) are tasks of their own; prepare refused one without them
    if task["fields"].get("merged") or pr_state(url) == "MERGED":
        return
    slot = task["fields"].get("slot")
    if not slot:  # post-merge-tests would test and land a fresh folder: without the merge, never checked
        tasks("move", tid, "blocked", "--reason", f"no folder of the merge (field slot): the merge of {chain} is "
              f"not to be found; a person decides (`{CLIENT} tasks move {tid} open` merges again)")
        return
    cwd = Path(slot)
    info = tests_info()
    base = info.get("base") if info else None
    if base and base in unmerged(cwd):  # base.json is generated: never left to a side
        write_base_union(cwd, base)
        if not unmerged(cwd) and merging(cwd):
            git("commit", "--no-edit", "-q", cwd=cwd)
    if merge_ready(task, cwd):
        refresh_owners_base(task, cwd)


def refresh_owners_base(task: dict, cwd: Path) -> None:
    """At the merge into dev: every listed test in no catalog file goes into base.json (`tests owners base`) and is
    committed on the chain's branch with the merge, so later hand-ins of other chains find it owned; nothing without
    a tests unit, and no commit when base.json changed nothing. The first `tests list --task` must succeed (else
    nothing changes ownership); the tests it selects are persisted in `owners_required` before `owners base` runs,
    so the required run still includes them and a failed listing or retry cannot erase them. The field `owners_head`
    records the tree the refresh succeeded on; merge_head moves only when it was HEAD before the refresh (an agent's
    commits past the merge stay visible as the agent's)."""
    info = tests_info()
    if not info:
        return
    base = info.get("base") or f"_echo/data/tests/owners/{tests_engine.BASE}.json"
    stamp = (Path(base).parent / ".format").as_posix()
    ref = chain_base(cwd, dev_branch())
    before = task_test_ids(cwd, ref)
    if before is None:
        raise FlowError(f"`tests list --task` failed in {cwd}: base.json was not refreshed")
    prior = set(task["fields"].get("owners_required") or [])
    if prior | before != prior:
        set_field_file(task, "owners_required", sorted(prior | before))  # kept before ownership changes
    head_before = git("rev-parse", "HEAD", cwd=cwd)
    tests_cli("owners", "base", cwd=cwd)
    if not git("status", "--porcelain", "--", base, cwd=cwd):
        if git("status", "--porcelain", "--", stamp, cwd=cwd).startswith("??"):
            (cwd / stamp).unlink(missing_ok=True)  # a fresh empty store's stamp alone is no record
        if task["fields"].get("owners_required") != sorted(prior):
            set_field_file(task, "owners_required", sorted(prior))
        set_field(task, "owners_head", git("rev-parse", "HEAD", cwd=cwd))
        return
    files = [base] + ([stamp] if (cwd / stamp).exists() else [])
    git("add", "--", *files, cwd=cwd)
    git("commit", "-q", "-m", f"#{task['id']} tests: owners base", "--", *files, cwd=cwd)
    if task["fields"].get("merge_head") == head_before:
        set_field(task, "merge_head", git("rev-parse", "HEAD", cwd=cwd))
    after = task_test_ids(cwd, ref)
    if after is not None:  # failed after listing keeps the persisted selection: never erase the evidence
        set_field_file(task, "owners_required", sorted((prior | before) - after))
    set_field(task, "owners_head", git("rev-parse", "HEAD", cwd=cwd))


def task_test_ids(cwd: Path, base: str) -> set[str] | None:
    """The ids `tests list --task` selects in the folder; None when the tests unit could not tell."""
    r = tests_cli("list", "--task", "--json", "--base", base, cwd=cwd, check=False)
    if r.returncode:
        return None
    try:
        rows = json.loads(r.stdout)
        return {str(x["id"]) for x in rows if isinstance(x, dict) and "id" in x}
    except (ValueError, TypeError):
        return None


def bring_dev_refreshed(task: dict, cwd: Path) -> list[str]:
    """bring_dev, then `tests owners base` refreshed when the tree was not refreshed successfully yet (a late dev
    advance during the tests or landing, or a refresh that failed and is retried), before the new tree is tested or
    landed; a conflict is returned for the agent as bring_dev says."""
    files = bring_dev(task, cwd)
    if files:
        return files
    if tests_info() and task["fields"].get("owners_head") != git("rev-parse", "HEAD", cwd=cwd):
        refresh_owners_base(task, cwd)
    return files


def tested_on_dev(task: dict, cwd: Path, tester: dict | None = None) -> bool:
    """The dev branch is inside the chain's branch and the chain's tests are green on it. Dev is fetched before the
    tests and again after them: what came in meanwhile is merged and the tests run again (MAX_DEV_ROUNDS, then later);
    conflicts go back to the agent. The tests run when the chain moved from `before` and HEAD was not tested yet;
    the filler only when the agent changed something (conflicts, or commits past the merge): chain-end filled already.
    `task` is the merge-dev task (its fields: before, merge_head, tested); `tester` the task the tests run in (its
    post-merge-tests task: the rounds and the retries are its own; default: `task`)."""
    tester = tester or task
    for _ in range(MAX_DEV_ROUNDS):
        files = bring_dev_refreshed(task, cwd)
        if files:
            give_back(task, "merge", f"{dev_branch()} moved on and is merged into the chain again, with conflicts "
                      "in:\n" + "\n".join(files) + "\n" + RESOLVE + "Build, lint, commit, then move the task to done "
                      "again.")
            return False
        head = git("rev-parse", "HEAD", cwd=cwd)
        if untested(task, head):
            agent = bool(task["fields"].get("conflicts")) or head != task["fields"].get("merge_head")
            if not hand_in_tests(tester, cwd, fill=agent, to=task):
                return False
            set_field(task, "tested", head)
        if contains(cwd, git("rev-parse", chain_base(cwd, dev_branch()), cwd=cwd)):
            return True
    later(tester, f"the dev branch moved on {MAX_DEV_ROUNDS} times while the chain's tests ran",
          "" if tester is task else "the chain's tests could not finish on the dev branch")
    return False


def untested(merge: dict, head: str) -> bool:
    """The chain moved from what it handed in (`before`: a merge of dev, the agent's commits) and `head` was not
    tested since: the chain's tests run on it before it lands."""
    return head != merge["fields"].get("before") and merge["fields"].get("tested") != head


def split(merge: dict) -> bool:
    """A merge-dev task planned with its tests and its landing as tasks of their own (post-merge-tests, land): its
    field `land`, which plan writes last."""
    return merge.get("type") == "merge-dev" and bool(merge["fields"].get("land"))


def give_back(task: dict, name: str, text: str) -> None:
    """The work goes back to `task`'s agent (send_back). A merge-dev task planned with its tests and its landing as
    tasks (split): those open again too, to run after it is done again (back_to_merge)."""
    if split(task):
        back_to_merge(task, name, text)
    else:
        send_back(task["id"], name, text)


def back_to_merge(merge: dict, name: str, text: str) -> None:
    """The merge goes back to merge-dev's agent; its post-merge-tests and land tasks open again (done ones too; not
    one open, a draft, dropped or closed), so each runs again in its turn after the merge is done again, never before
    it. They keep the key `dev` meanwhile."""
    send_back(merge["id"], name, text)
    for field in ("post_merge", "land"):
        tid = merge["fields"].get(field)
        if tid and tasks("show", str(tid))["status"] not in ("open", "draft", "dropped", "closed"):
            tasks("move", str(tid), "open")


def attempt(task: dict, why: str, what: str = "", field: str = "merge_attempts") -> bool:
    """One more failed attempt of a step kept for later (`field` counts them, one per step); True when that was the
    MAX_PR-th: the task is blocked (`what` failed, default: the PR's merge)."""
    attempts = task["fields"].get(field, 0) + 1
    set_field(task, field, attempts)
    if attempts >= MAX_PR:
        tasks("section", str(task["id"]), "merge", why[-TAIL:])
        tasks("move", str(task["id"]), "blocked", "--reason", f"{what or 'the PR could not be merged'} {attempts} "
              "times")
        return True
    return False


def later(task: dict, why: str, what: str = "", field: str = "merge_attempts") -> None:
    """Nothing for the agent to do: the finish (a post-merge-tests or land task: the task) runs again after a wait,
    in a script session (no model). `field` counts the attempts of the step and grows the wait."""
    if attempt(task, why, what, field):
        return
    wait = float(settings().get("merge_retry_seconds", MERGE_RETRY)) * task["fields"].get(field, 1)
    set_field(task, "retry", {"why": why[-TAIL:], "wait": min(wait, 600.0)})
    tasks("move", str(task["id"]), "open")


def merge_refused(task: dict, cwd: Path, url: str, why: str, merge: dict | None = None) -> None:
    """The PR was not merged. Closed, or a refusal a person fixes (permission, a review): blocked at once. Dev moved
    on with conflicts: back to the agent. Dev moved on cleanly, or anything else (a status check, gh failing): the
    finish runs again later without the agent (the clean merge is tested then). `task` is the one merging (land),
    `merge` its merge-dev task (default: `task`)."""
    tid, merge = str(task["id"]), merge or task
    if pr_state(url) == "CLOSED":
        tasks("move", tid, "blocked", "--reason", f"the PR {url} is closed: a person decides")
        return
    if MERGE_QUEUE.search(why):
        tasks("section", tid, "merge", why[-TAIL:])
        tasks("move", tid, "blocked", "--reason", f"the {dev_branch()} branch requires a merge queue: gh queues the PR "
              "instead of merging it; a person merges the PR or turns the merge queue off (see `merge`)")
        return
    if NO_AGENT.search(why):
        tasks("section", tid, "merge", why[-TAIL:])
        tasks("move", tid, "blocked", "--reason", "the merge was refused for a reason a person fixes (see `merge`)")
        return
    try:
        files = bring_dev_refreshed(merge, cwd)
    except FlowError as e:
        later(task, f"{why}\n{e}")
        return
    if files:
        if not attempt(task, why):
            give_back(merge, "merge", "The PR could not be merged:\n" + why[-TAIL:] + f"\n\n{dev_branch()} moved "
                      "on and is merged into the chain again, with conflicts in:\n" + "\n".join(files) + "\n" + RESOLVE
                      + "Build, lint, commit, then move the task to done again.")
        return
    later(task, why)


def merge_pr(task: dict, cwd: Path, url: str) -> str | None:
    """Pushes the chain's branch and merges its PR into the dev branch with a merge commit, merge-dev's result as the
    message's body, only when the PR's head is the commit tested here: None when merged, else why not. The merge
    commit keeps the chain's head as an ancestor of dev: git itself knows the chain is in. Never `--delete-branch`
    (a newer gh removes the slot's worktree holding the branch): the steps after the merge delete it. A nonzero exit
    with the PR merged is the note `cleanup`, not a refusal; a zero exit with the PR still open is a merge queue
    (QUEUED, blocked for a person); gh unable to tell the state keeps the zero exit a merge. A repository that does
    not allow merge commits refuses with a reason a person fixes (NO_AGENT). Dev moving after the last fetch is closed only by branch
    protection ("require branches to be up to date"): the key `dev` covers matt-flow's tasks, not a person merging
    into dev."""
    if has_origin(cwd):
        r = subprocess.run(["git", "push", "-q", "origin", f"HEAD:refs/heads/{task['fields']['chain']}"], cwd=cwd,
                           capture_output=True, text=True, encoding="utf-8", env={**os.environ, pr.PUSH_ENV: "1"})
        if r.returncode != 0:
            raise FlowError(f"git push: {(r.stderr or r.stdout).strip()}")
    try:
        env = prgh.env(API)
    except API.EchoError as e:
        return str(e)
    body = section(tasks("show", str(task["id"])), "result")
    head = git("rev-parse", "HEAD", cwd=cwd)  # what lands is what was tested: a push to the chain meanwhile refuses
    set_field(task, "attempted_head", head)  # before gh: what this attempt would land, never trusted for a deletion
    r = subprocess.run([*API.gh(), "pr", "merge", url, "--merge", "--match-head-commit", head,
                        *(("--body", body) if body else ())], cwd=root(),
                       capture_output=True, text=True, encoding="utf-8", env=env)
    if r.returncode == 0:
        state = pr_state(url)
        if state not in ("MERGED", ""):
            return "gh pr merge: " + QUEUED.format(state=state) + "\n" + (r.stderr or r.stdout).strip()
        set_field(task, "merged_head", head)  # --match-head-commit: exactly this commit went in
    else:
        said = (r.stderr or r.stdout).strip()
        # the PR did not land: a refusal (merge_refused decides what follows); or it landed and gh failed after it,
        # which is written down; the steps after the merge find what really landed from the merge commit
        if not merged_anyway(task, url, said):
            return f"gh pr merge: {said}"
    return None


def merge_commit(url: str) -> str:
    """The commit the PR's merge made on the dev branch ("" when gh cannot say)."""
    try:
        env = prgh.env(API)
    except API.EchoError:
        return ""
    r = subprocess.run([*API.gh(), "pr", "view", url, "--json", "mergeCommit"], cwd=root(), capture_output=True,
                       text=True, encoding="utf-8", env=env)
    try:
        return (json.loads(r.stdout).get("mergeCommit") or {}).get("oid", "") if r.returncode == 0 else ""
    except ValueError:
        return ""


def git_code(*args: str, cwd: Path) -> tuple[int, str, str]:
    """git's exit code and output, for a ref query or a guarded deletion whose answer is its code (a ref that is not
    there is exit 1), never an error's text: a localized git writes those differently."""
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", env=os.environ)
    return r.returncode, r.stdout.strip(), (r.stderr or r.stdout).strip()


def local_ref(ref: str, cwd: Path) -> tuple[str, str]:
    """The commit a local ref points at ("" when it does not exist) and what failed, if it did."""
    code, out, said = git_code("rev-parse", "--verify", "--quiet", ref, cwd=cwd)
    if code == 0:
        return out, ""
    if code == 1:  # no such ref
        return "", ""
    return "", f"git rev-parse {ref}: {said}"


def remote_ref(chain: str, cwd: Path) -> tuple[str, str]:
    """The commit origin's branch points at ("" when it does not exist) and what failed, if it did."""
    ref = f"refs/heads/{chain}"
    code, out, said = git_code("ls-remote", "--heads", "origin", ref, cwd=cwd)
    if code != 0:
        return "", f"git ls-remote origin {ref}: {said}"
    for line in out.splitlines():
        sha, _, name = line.partition("\t")
        if name == ref:
            return sha, ""
    return "", ""


def merged_head(task: dict, merge: dict | None, url: str) -> tuple[str, str]:
    """The head the PR actually went in at, and why it cannot be told ("" with a reason): the commit a cleanup may
    delete. `merged_head`, set when this task saw the merge land at the commit it matched; else the merged PR's merge
    commit's second parent, fetched when it is not here. An attempt's head (`attempted_head`) is never trusted: a
    refused attempt may be replaced and merged by hand at another commit."""
    for t in (merge, task):
        if t and t["fields"].get("merged_head"):
            return t["fields"]["merged_head"], ""
    commit = merge_commit(url)
    if not commit:
        return "", "gh did not name the merge commit"
    main, dev = root(), dev_branch()
    try:
        at = git("rev-parse", f"{commit}^2", cwd=main)
    except FlowError:
        if not has_origin(main):
            return "", f"the merge commit {commit[:12]} is not here and there is no origin to fetch"
        r = subprocess.run(["git", "fetch", "-q", "origin", dev], cwd=main, capture_output=True, text=True,
                           encoding="utf-8")
        if r.returncode != 0:
            return "", f"the merge commit {commit[:12]} is not here and fetching {dev} failed: " + (
                r.stderr or r.stdout).strip()[-500:]
        try:
            at = git("rev-parse", f"{commit}^2", cwd=main)
        except FlowError:
            return "", f"the merge commit {commit[:12]} has no second parent here (a squash?)"
    set_field(task, "merged_head", at)
    return at, ""


def cleanup_ref(at: str, expected: str, what: str, name: str) -> tuple[str, str]:
    """A ref read at `at` against `expected` (the head the merge landed): ("done", "") when it is gone, ("left", why)
    when it moved on (not ours to delete) and ("delete", "") when it is still that head. `name` names it in the note."""
    if not at:
        return "done", ""
    if at != expected:
        return "left", f"{name} is at {at[:12]}, not where the merge landed ({what}): left it"
    return "delete", ""


def cleanup_branch(task: dict, chain: str, expected: str, main: Path) -> tuple[list[str], list[str]]:
    """A merged branch (the chain's, a work's) deleted on origin and locally, each once and only while it still points
    at `expected` (the
    head the merge landed): a ref that is gone already is done, one that moved on is someone else's work and is left.
    The remote goes with a lease and the local ref with `update-ref -d REF OLD`, so a branch that moved meanwhile is
    never deleted; a branch a worktree still checks out is left to the retry. A branch left for good is kept in
    `cleanup_remote_left`/`cleanup_local_left`, so a later retry that finishes another ref keeps its note. ->
    (trouble, left): trouble is retried, left finishes the task but stays written down."""
    trouble, left = [], []
    what = f"{expected[:12]} was merged" if expected else "the merged commit is unknown"
    if has_origin(main) and not task["fields"].get("cleanup_remote"):
        at, failed = remote_ref(chain, main)
        step, reason = cleanup_ref(at, expected, what, f"origin/{chain}")
        if failed:
            trouble.append(failed)
        elif step == "left":
            left.append(reason)
            set_field(task, "cleanup_remote_left", reason)
            set_field(task, "cleanup_remote", True)
        elif step == "done":  # gone already: the repository's auto-delete, or an earlier run
            set_field(task, "cleanup_remote", True)
        else:
            code, out, said = git_code("push", "-q", f"--force-with-lease=refs/heads/{chain}:{expected}", "origin",
                                       f":refs/heads/{chain}", cwd=main)
            if code:
                trouble.append(f"git push --delete origin {chain}: {said or out}")
            else:
                set_field(task, "cleanup_remote", True)
    if not task["fields"].get("cleanup_local"):
        held = worktree_of(chain)
        if held:
            trouble.append(f"the branch {chain} is still checked out at {held}")
        else:
            at, failed = local_ref(f"refs/heads/{chain}", main)
            step, reason = cleanup_ref(at, expected, what, f"the local branch {chain}")
            if failed:
                trouble.append(failed)
            elif step == "left":
                left.append(reason)
                set_field(task, "cleanup_local_left", reason)
                set_field(task, "cleanup_local", True)
            elif step == "done":
                set_field(task, "cleanup_local", True)
            else:
                code, out, said = git_code("update-ref", "-d", f"refs/heads/{chain}", expected, cwd=main)
                if code:
                    trouble.append(f"git update-ref -d refs/heads/{chain}: {said or out}")
                else:
                    set_field(task, "cleanup_local", True)
    return trouble, left


def merged_dev(chain: str, commit: str) -> dict[str, str]:
    """The handlers of matt-flow:merged-dev, each on its own: {id: why} of those that failed."""
    failed = {}
    for cid, run in API.point(MERGED_DEV).handlers():
        try:
            run({"chain": chain, "commit": commit})
        except Exception as e:  # one handler's failure never stops the others, nor the merge
            failed[cid] = f"{cid}: {e}"
    return failed


def after_merge(task: dict, url: str, merge: dict | None = None) -> bool:
    """What follows the merge into dev, each step once (the land task moved to open runs what a cut one left; `task`
    keeps the steps, `merge` the merge-dev task): the actuality merge (`tests merged CHAIN --into DEV`, --conflicts
    when the merge had any), the point matt-flow:merged-dev {chain, commit} (COMMIT: the PR's merge commit; dev's head
    just fetched when gh cannot name it; neither known: not called, written down; each handler's failure its own), then the chain's branch deleted on origin and locally, each only while
    it still points at the head the PR really went in at (verified from the merge commit when this run did not see it
    land; a branch that moved on is left and written down, one that cannot be verified is not touched). Each step is
    written into the task; a failing one never undoes the merge. The deletion is the one kept outstanding: its
    failure is written down (the note `cleanup`, and `merge`'s own when gh failed it) and the task retried after a
    wait; after MAX_PR attempts it blocks. False: it did not finish, the task was moved to open for the retry."""
    tid, chain, dev, main = str(task["id"]), task["fields"]["chain"], dev_branch(), root()
    again = f"{CLIENT} tasks move {tid} open"
    if has_tests() and not task["fields"].get("actuality"):
        conflicts = ("--conflicts",) if (merge or task)["fields"].get("conflicts") else ()
        r = tests_cli("merged", chain, "--into", dev, *conflicts, check=False)
        if r.returncode != 0:
            tasks("section", tid, "actuality", "`tests merged` failed; the merge stands:\n"
                  + (r.stdout + r.stderr).strip()[-TAIL:])
        set_field(task, "actuality", True)
    if not task["fields"].get("fired"):
        commit, note = merge_commit(url), ""
        if not commit:
            if has_origin(main):
                r = subprocess.run(["git", "fetch", "-q", "origin", dev], cwd=main, capture_output=True, text=True,
                                   encoding="utf-8")
                if r.returncode != 0:
                    tasks("section", tid, "merged-dev", f"{MERGED_DEV} not fired: gh did not name the merge commit and "
                          f"fetching {dev} failed; the merge stands. When fixed: `{again}`\n"
                          + (r.stderr or r.stdout).strip()[-TAIL:])
                    return True  # the branch stays until that person runs this again
            commit = git("rev-parse", f"origin/{dev}" if has_origin(main) else dev, cwd=main)
            note = f" (gh did not name the merge commit: {dev}'s head after the merge)"
        set_field(task, "merged_commit", commit)
        tasks("section", tid, "merged-dev", f"{MERGED_DEV} {chain} {commit}{note}: calling")
        failed = merged_dev(chain, commit)
        if failed:
            tasks("section", tid, "merged-dev", f"{MERGED_DEV} {chain} {commit}{note}: {', '.join(failed)} failed; "
                  f"the merge stands. Rerun them when fixed: `{CLIENT} matt-flow merged-dev {chain} {commit}`\n"
                  + "\n".join(failed.values())[-TAIL:])
        else:
            tasks("section", tid, "merged-dev", f"{MERGED_DEV} {chain} {commit}{note}: done")
        set_field(task, "fired", commit)
    expected, unverified = merged_head(task, merge, url)
    if unverified:  # what landed cannot be told: no ref is deleted, a person reads why
        attempted = (merge or task)["fields"].get("attempted_head") or task["fields"].get("attempted_head")
        tasks("section", tid, "cleanup", f"the PR is merged; the chain's branch is left: {unverified}"
              + (f" (this task's attempt was {attempted[:12]})" if attempted else ""))
        return True
    try:
        trouble, _ = cleanup_branch(task, chain, expected, main)
    except FlowError as e:  # git itself failed (the worktrees, an unreadable ref): kept for the retry
        trouble = [str(e)]
    kept = [r for r in (task["fields"].get("cleanup_remote_left"), task["fields"].get("cleanup_local_left")) if r]
    if trouble:
        why = ("the PR is merged; its cleanup is not done:\n" + "\n".join(trouble + kept))[-TAIL:]
        tasks("section", tid, "cleanup", why)
        later(task, why, "the chain's branch could not be deleted", "cleanup_attempts")
        return False
    if kept:  # a branch that moved on is not ours: the cleanup is done, what was left stays written down
        tasks("section", tid, "cleanup", ("the PR is merged; " + "\n".join(kept))[-TAIL:])
        return True
    tasks("section", tid, "cleanup", "--remove")  # gh's cleanup note, if it left one: the step passes now
    if merge and str(merge["id"]) != tid:
        tasks("section", str(merge["id"]), "cleanup", "--remove")
    return True


# --- types: post-merge-tests, land (after merge-dev; each holds the key `dev`, handed on with no gap) ---

def merge_of(task: dict) -> dict:
    """The merge-dev task of a post-merge-tests or land task (its field `merge`)."""
    mid = task["fields"].get("merge")
    if not mid:
        raise FlowError(f"#{task['id']} names no merge-dev task (field merge)")
    merge = tasks("show", str(mid))
    while merge["fields"].get("resolved_by"):  # handed off on the merge rail: the task that took it
        merge = tasks("show", str(merge["fields"]["resolved_by"]))
    return merge


def landed(merge: dict, url: str) -> bool:
    """The chain's PR is in dev already: merged by its land task, by a person, or by a merge cut short."""
    return bool(merge["fields"].get("merged")) or bool(url) and pr_state(url) == "MERGED"


def prepare_after(data: dict) -> dict:
    """post-merge-tests and land: a script session (no model). The folder of merge-dev's chain is held (its slot, or
    one reserved again: all taken, wait); post-merge-tests runs in it, land in the root (it frees that slot)."""
    task = data["task"]
    merge = merge_of(task)
    chain = merge["fields"]["chain"]
    _, url = chain_pr(merge)
    cwd: Path | str = root()
    if not landed(merge, url):
        cwd = slot_for(merge_slot_name(chain), chain, dev_branch())
        if isinstance(cwd, str):
            return {"wait": cwd}
        if merge["fields"].get("slot") != str(cwd):
            set_field(merge, "slot", str(cwd))
    if task["type"] == "land":
        cwd = root()
    return {"cwd": str(cwd), "input": task["type"]}


def pause(task: dict) -> None:
    """A retry's wait (later), then the retry is gone."""
    retry = task["fields"].get("retry")
    if retry:
        time.sleep(max(0.0, float(retry.get("wait", 0))))
        tasks("field", str(task["id"]), "retry", "--remove")


def run_post(tid: int) -> None:
    """post-merge-tests: the chain's tests on merge-dev's merge, as merge-dev's finish ran them before (tested_on_dev:
    dev fetched again, the hand-in rules and budgets). Red, over the budget or too-slow: back to merge-dev with the
    reason, this task and land open again (back_to_merge); the rounds are this task's. Green: done."""
    task = tasks("show", str(tid))
    pause(task)
    merge = merge_of(task)
    _, url = chain_pr(merge)
    if landed(merge, url):
        tasks("section", str(tid), "result", "The PR is in the dev branch already: nothing to test")
        tasks("move", str(tid), "done")
        return
    cwd = Path(merge["fields"]["slot"])
    try:
        if not tested_on_dev(merge, cwd, tester=task):
            return
    except FlowError as e:  # git failing (the network, most likely): nothing for the agent to fix
        later(task, str(e), "the chain's tests could not run on the dev branch")
        return
    head = git("rev-parse", "HEAD", cwd=cwd)
    tasks("section", str(tid), "result", f"The chain's tests passed on {head[:12]}" if merge["fields"].get("tested")
          == head else f"Nothing to test: {head[:12]} is what the chain handed in")
    tasks("move", str(tid), "done")


def run_land(tid: int) -> None:
    """land: dev fetched once more (moved with conflicts: back to merge-dev; moved cleanly: the tests run again
    first), then the push and the merge commit of the tested commit (merge_pr); a refusal as merge_refused, retries
    on this task. Merged: merge-dev's slot freed, after_merge (each step once), done."""
    task = tasks("show", str(tid))
    pause(task)
    merge = merge_of(task)
    chain = merge["fields"]["chain"]
    _, url = chain_pr(merge)
    if not url:
        tasks("move", str(tid), "blocked", "--reason", f"no PR of {chain} into the dev branch to merge")
        return
    if not merge["fields"].get("merged"):
        state = pr_state(url)
        if state == "CLOSED":
            tasks("move", str(tid), "blocked", "--reason", f"the PR {url} is closed: a person decides")
            return
        if state != "MERGED":
            cwd = Path(merge["fields"]["slot"])
            try:
                files = bring_dev_refreshed(merge, cwd)
                if files:
                    back_to_merge(merge, "merge", f"{dev_branch()} moved on after the chain's tests and is merged into "
                                  "the chain again, with conflicts in:\n" + "\n".join(files) + "\n" + RESOLVE +
                                  "Build, lint, commit, then move the task to done again.")
                    return
                if untested(merge, git("rev-parse", "HEAD", cwd=cwd)):
                    retest(task, merge)
                    return
                why = merge_pr(merge, cwd, url)
            except FlowError as e:  # git or gh failed (the network, most likely): nothing for the agent to fix
                later(task, str(e))
                return
            if why:
                merge_refused(task, cwd, url, why, merge)
                return
        set_field(merge, "merged", True)
    if not settle_slot(merge, task):  # a merged task too: the slot may still hold the branch from a cut run
        return
    if not after_merge(task, url, merge):  # merged, but its cleanup is left: this task runs again for it
        return
    tasks("section", str(tid), "result", f"{chain} is merged into {dev_branch()}: {url}")
    tasks("move", str(tid), "done")


def retest(land: dict, merge: dict) -> None:
    """Dev moved on cleanly after the tests: they run again on the new merge before it lands (post-merge-tests and
    this task open again; an attempt: dev moving on and on blocks after MAX_PR)."""
    if attempt(land, f"{dev_branch()} moved on after the chain's tests, each time before the merge"):
        return
    tasks("move", str(merge["fields"]["post_merge"]), "open")
    tasks("move", str(land["id"]), "open")


# --- type: release ---

MAX_RELEASE_TEST_ROUNDS = 5  # red at release this often: blocked, a person looks (one round can take budget_release)
RAN = re.compile(r"^(\d+) passed or skipped, \d+ failed or not run$", re.M)  # tests.py's summary
SKIPPED = re.compile(r"^(\d+) test\(s\) already passed on this code", re.M)  # tests.py: not run again
UNMEASURED = "unmeasured test(s) not selected"  # tests.py: a selection left tests out as very-slow
FINISH = f"{CLIENT} matt-flow finish-release"
REASON = 500  # characters of a block's reason, its end
# versions.py: the cause of a failed push or versions:published, without the commands a person would run by hand
VERSION_FAILED = re.compile(r"(?:versions:published|the push) failed:\n(.*?)\n"
                            r"(?:run it again when fixed|If origin accepts the push|origin/\S+ moved since)", re.S)


def staging_branch() -> str:
    """The project's staging branch (pr's setting `staging`, else the main branch)."""
    return dev_branch("staging")


def release_branch(task: dict) -> str:
    """The release's own branch, made from dev in its slot: dev itself may be checked out anywhere (a person's
    checkout on main when dev is main), and a release blocked or dropped never leaves its commits in another's folder."""
    return f"release/{task['id']}"


def branch_of(cwd: Path) -> str:
    return git("branch", "--show-current", cwd=cwd)


def count_tests(cwd: Path, *select: str) -> int | None:
    """How many tests the folder has (`tests list SELECT`); None when it cannot say."""
    if not has_tests():
        return None
    r = tests_cli("list", *select, "--json", cwd=cwd, check=False)
    try:
        return len(json.loads(r.stdout)) if r.returncode == 0 else None
    except ValueError:
        return None


def dev_ref(cwd: Path, dev: str) -> str:
    """Dev as it is now: origin's (fetched), else the local branch."""
    if has_origin(cwd):
        git("fetch", "-q", "origin", dev, cwd=cwd)
        return git("rev-parse", f"origin/{dev}", cwd=cwd)
    return git("rev-parse", f"refs/heads/{dev}", cwd=cwd)


def merge_in(cwd: Path, at: str, message: str) -> list[str]:
    """`at` merged into the folder: -> the files in conflict (the merge left under way, for the agent). A merge that
    stops without a conflict (a hook, a file in the way) raises."""
    if contains(cwd, at):
        return []
    r = subprocess.run(["git", "merge", "--no-edit", "-m", message, at], cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8")
    files = unmerged(cwd)
    if not files and not contains(cwd, at):
        if merging(cwd):
            git("merge", "--abort", cwd=cwd, check=False)
        raise FlowError(f"{message} stopped in {cwd}: {(r.stderr or r.stdout).strip()}")
    return files


def heal(cwd: Path, dev: str, staging: str) -> list[str]:
    """The staging branch merged into the release's branch when dev lacks it (a merge back after an earlier release
    failed): the last version's commit and tag must be in dev. -> the files in conflict, left to the agent."""
    if dev == staging:
        return []
    if has_origin(cwd):
        if not git("ls-remote", "--heads", "origin", staging, cwd=cwd):
            return []
        git("fetch", "-q", "origin", staging, cwd=cwd)
        ref = f"origin/{staging}"
    elif git("rev-parse", "--verify", "--quiet", f"refs/heads/{staging}", cwd=cwd, check=False):
        ref = staging
    else:
        return []
    return merge_in(cwd, git("rev-parse", ref, cwd=cwd), f"Merge {staging} into {dev}")


def release_input(task: dict, cwd: Path, dev: str, staging: str, conflicts: list[str]) -> str:
    tid, run, branch = task["id"], f"{CLIENT} tasks", release_branch(task)
    budget = float(settings().get("budget_release", BUDGET_RELEASE))
    text = (f"You release {dev} into {staging}. Work only in the folder {cwd} (branch {branch}, made from {dev}); "
            "commit there, but do not push, merge, rebase or reset: that is done for you after you hand in. Every "
            f"commit of yours goes to {dev} and {staging} with no other review: change only what the release needs.\n")
    if conflicts:
        text += (f"{staging} had commits {dev} lacked (the last version's, most likely) and is merged in here, with "
                 "conflicts in:\n" + "\n".join(f"- {f}" for f in conflicts) + "\n" + RESOLVE +
                 "Then conclude the merge with a commit.\n")
    return text + (
        f"Read what came into {dev} since the last version (`git log` from the last `v*` tag, the release notes or "
        f"changelog the project keeps). Build the project, run its checks and `{CLIENT} {tests_unit()} "
        "lint`; fix what is broken and commit. When the project's versioning (versions' setting `scheme`) "
        f"is semver without a bump script, choose the bump from what came in: `{run} field {tid} bump patch` (or "
        "minor, major). " + run_one() + (
            "After you hand in the tests not measured yet, every fast, medium and "
            f"slow test and every test tagged `staging` run, within {budget:g}s together, and what fails or is too slow "
            "comes back to you here. Then your job is to fix the cause or to make the tests (or the code they run) "
            "faster in this folder" if deep() else
            "After you hand in every test of the project runs and what fails comes back to you here. Then your job "
            "is to fix the cause in this folder") + ", never to skip, loosen, delete or move a test (fewer tests at the end than at the "
        f"start blocks the release). Green: your branch goes to {dev}, {dev} is merged into {staging} and the version "
        f"is made. First write what came in and what you did, `{run} section {tid} result \"...\"`, then "
        f"`{run} move {tid} done`. When you cannot go on: `{run} move {tid} blocked --reason \"...\"`.\n")


def prepare_release(data: dict) -> dict:
    task = data["task"]  # one at a time, apart from merges into dev: the keys `dev` and `staging` (its type's exclusive)
    dev = dev_branch()
    cwd = slot_for(f"release{task['id']}", release_branch(task), dev)
    if isinstance(cwd, str):
        return {"wait": cwd}
    tasks("field", str(task["id"]), "slot", json.dumps(str(cwd)))
    retry = task["fields"].get("retry")
    if retry:  # `matt-flow finish-release`: the finish again, no agent
        return script_session(task, cwd, retry.get("why", "by hand"), 0)
    if data.get("resume"):
        return {"cwd": str(cwd), "env": KEEP}
    conflicts = heal(cwd, dev, staging_branch())
    set_field(task, "start", git("rev-parse", "HEAD", cwd=cwd))
    count = count_tests(cwd)
    if count is not None:
        set_field(task, "test_count", count)
    text = release_input(task, cwd, dev, staging_branch(), conflicts)
    for s in task["sections"]:
        if s["name"] != "description":
            text += f"\n## {s['name']}\n{s['text'].rstrip()}\n"
    found = chain_findings(task)
    if found:  # all of them: the end answers for the whole chain (a test red before a task's change is one)
        text += "\n## findings\nNotes the tasks of this feature left:\n" + "\n".join(f"- {f}" for f in found) + "\n"
    return {"cwd": str(cwd), "env": KEEP, "input": text}


def finish_release_again(tid: str) -> None:
    """`matt-flow finish-release TASK`: a release done or blocked runs its finish again through a script session (a
    release blocked in the staging step whose cause a person fixed goes straight to that step: its tested commit is
    kept, and a version it made already is pushed and published, not made again)."""
    task = tasks("show", tid)
    if task["type"] != "release":
        raise FlowError(f"#{tid} is not a release task")
    if task["status"] not in ("done", "blocked"):
        raise FlowError(f"#{tid} is {task['status']}: only a done or blocked release is finished again")
    if task["fields"].get("released"):
        raise FlowError(f"#{tid} is released already")
    set_field(task, "retry", {"why": "by hand", "wait": 0})
    tasks("move", tid, "open")
    print(f"#{tid}: its finish runs again when the runner takes it")


def push_env() -> dict:
    """What a push of the flow's own runs with: the project's GitHub account when it has one, let through by pr's
    pre-push check."""
    try:
        token = {k: v for k, v in prgh.env(API).items() if k == "GH_TOKEN"}
    except API.EchoError:
        token = {}
    return {**token, pr.PUSH_ENV: "1"}


def version_cmd(where: Path, *args: str):
    """`versions ARGS` in the folder, as the project's GitHub account when it has one: versions pushes the tag."""
    return echo("versions", *args, cwd=where, env=push_env(), check=False)


def bump_args(task: dict) -> tuple[str, ...]:
    bump = task["fields"].get("bump")
    return ("--bump", str(bump)) if bump else ()


def block(task: dict, why: str) -> None:
    tasks("move", str(task["id"]), "blocked", "--reason", why[-REASON:])


def finish_release(data: dict) -> None:
    task = tasks("show", str(data["task"]["id"]))
    slot = task["fields"].get("slot")
    if not handed(task) or not slot or task["fields"].get("released"):
        return
    tid, cwd, dev, branch = str(task["id"]), Path(slot), dev_branch(), release_branch(task)
    on = branch_of(cwd)
    if on != branch:
        block(task, f"the release's folder {cwd} is on {on or 'a detached HEAD'!r}, not {branch}: switch it back "
                    f"(`git -C \"{cwd}\" switch {branch}`), then `{FINISH} {tid}`")
        return
    if not uncommitted(task, cwd):
        return
    tested = task["fields"].get("tested")
    try:
        if tested:  # tested and pushed already: only the staging step is left
            if git("rev-parse", "HEAD", cwd=cwd) != tested:
                block(task, f"{cwd} moved from the tested commit {tested[:12]}: the release starts again (a new task)")
                return
            to_staging(task, cwd, dev, tested)
            return
        r = version_cmd(cwd, "next", *bump_args(task))  # before the tests: a missing bump costs no 30 minutes
        if r.returncode not in (0, NOTHING):
            send_back(task["id"], "version", f"The next version cannot be named (`{CLIENT} versions "
                      "next`):\n" + (r.stdout + r.stderr).strip()[-TAIL:] + "\nFix that (semver without a bump script: "
                      f"`{CLIENT} tasks field {tid} bump minor`), then move the task to done again.")
            return
        settled(task, "version")
        for _ in range(MAX_DEV_ROUNDS):
            files = release_bring(task, cwd, dev)
            if files:
                send_back(task["id"], "merge", f"{dev} moved on and is merged into this folder, with conflicts in:\n"
                          + "\n".join(files) + "\n" + RESOLVE + "Build, lint, commit, then move the task to done "
                          "again.")
                return
            if not release_tests(task, cwd) or not kept_tests(task, cwd, dev):
                return
            if push_dev(cwd, dev):
                break
        else:
            block(task, f"{dev} moved on {MAX_DEV_ROUNDS} times while the release's tests ran: `{FINISH} {tid}` when "
                        "it is calmer")
            return
        settled(task, "merge")
        head = git("rev-parse", "HEAD", cwd=cwd)
        set_field(task, "tested", head)
        if has_tests():  # the gate's runs count for dev, as a chain's do when it is merged
            r = tests_cli("merged", branch, "--into", dev, cwd=cwd, check=False)
            if r.returncode != 0:
                tasks("section", tid, "actuality", "`tests merged` failed; the release goes on:\n"
                      + (r.stdout + r.stderr).strip()[-TAIL:])
        to_staging(task, cwd, dev, head)
    except FlowError as e:
        block(task, str(e))


def release_bring(task: dict, cwd: Path, dev: str) -> list[str]:
    """Dev as it is now merged into the release's branch (release_dev). What dev brought changes the number of tests
    the release compares with (test_count): only the release's own commits may lower it."""
    before = git("rev-parse", "HEAD", cwd=cwd)
    count = count_tests(cwd) if task["fields"].get("test_count") is not None and not merging(cwd) else None
    files = release_dev(cwd, dev)
    if not files and count is not None and git("rev-parse", "HEAD", cwd=cwd) != before:
        now = count_tests(cwd)
        if now is not None and now != count:
            set_field(task, "test_count", task["fields"]["test_count"] + now - count)
    return files


def kept_tests(task: dict, cwd: Path, dev: str) -> bool:
    """The commits the release adds to dev (the agent's, merges) are written into the section `commits`: nobody
    reviews them. Fewer tests than at the start (dev's own changes counted in): blocked, a person looks. True when the
    release goes on."""
    tid = str(task["id"])
    since = f"origin/{dev}" if has_origin(cwd) else dev
    log = git("log", "--stat", "--format=%h %s", f"{since}..HEAD", cwd=cwd, check=False)
    tasks("section", tid, "commits", log[-TAIL:] if log else f"none: {dev} goes to staging as it was")
    before, now = task["fields"].get("test_count"), count_tests(cwd)
    if before is not None and now is not None and now < before:
        block(task, f"{before} tests at the start of the release, {now} now (the commits: section `commits`): a "
                    f"person looks. When that is right: `{CLIENT} tasks field {tid} test_count {now}`, "
                    f"then `{FINISH} {tid}`")
        return False
    return True


def release_dev(cwd: Path, dev: str) -> list[str]:
    """Dev as it is now (origin's, else the local branch) merged into the release's branch (nothing when the branch
    has it): -> the files in conflict, left to the agent."""
    if merging(cwd):
        return unmerged(cwd)
    return merge_in(cwd, dev_ref(cwd, dev), f"Merge {dev} into {branch_of(cwd) or 'the release'}")


def push_dev(cwd: Path, dev: str) -> bool:
    """The folder's HEAD becomes dev: pushed to origin's dev; without origin the local branch moves on (in the folder
    that holds it, which must be clean, else the ref). False when dev moved meanwhile (not in HEAD)."""
    head = git("rev-parse", "HEAD", cwd=cwd)
    if not has_origin(cwd):
        at = git("rev-parse", f"refs/heads/{dev}", cwd=cwd)
        if at == head:
            return True
        if not contains(cwd, at):
            return False
        holder = worktree_of(dev)
        if holder is None:
            git("update-ref", f"refs/heads/{dev}", head, at, cwd=cwd)
        elif dirty(holder):
            raise FlowError(f"{holder} holds {dev} and has uncommitted changes: commit or clean them, then run "
                             f"`{CLIENT} matt-flow finish-release TASK` on the release")
        else:
            git("merge", "-q", "--ff-only", head, cwd=holder)
        return True
    if head == git("rev-parse", f"origin/{dev}", cwd=cwd):
        return True
    r = subprocess.run(["git", "push", "-q", "origin", f"HEAD:refs/heads/{dev}"], cwd=cwd, capture_output=True,
                       text=True, encoding="utf-8", env={**os.environ, pr.PUSH_ENV: "1"})
    if r.returncode == 0:
        return True
    if re.search(r"rejected|non-fast-forward|fetch first", r.stderr):
        return False
    raise FlowError(f"git push {dev}: {(r.stderr or r.stdout).strip()}")


def round_up(task: dict, name: str, limit: int) -> tuple[int, bool]:
    """One more round of `name`: (the round, True when it is the limit-th). At the limit the count starts again, so a
    person moving the blocked release on gets its rounds anew."""
    rounds = task["fields"].get(name, 0) + 1
    last = rounds >= limit
    set_field(task, name, 0 if last else rounds)
    return rounds, last


def release_tests(task: dict, cwd: Path) -> bool:
    """The release's gate: the tests not measured yet (`--unmeasured`, each once: else they count as very-slow and
    no selection runs them), every test but very-slow, every one tagged `staging` (any speed): three runs in one
    budget_release. Only too-slow: each runs again alone; the budget running out meanwhile is over the budget. Over
    it: back to the agent to make them faster (tests never measured before are named as a cause); too-slow alone
    too: back; red: back (MAX_RELEASE_TEST_ROUNDS). Green only with
    tests run or passed on this code, none left unmeasured; what ran goes into the section `gate`. True when green."""
    tid = str(task["id"])
    if not has_tests():
        block(task, "the release's gate is the tests, and there is no test adapter (tests:adapters): nothing would run")
        return False
    budget = float(settings().get("budget_release", BUDGET_RELEASE))
    fresh = count_tests(cwd, "--unmeasured") or 0
    on = deep()  # off: every test in one run, no budget (test_timeout bounds each)
    clock = Clean(budget if on else None)
    rc, outs, raw, slow_only = 0, [], [], False
    for select in RELEASE_SELECT if on else ((),):
        if clock.left() <= 0:
            rc = OVER
            break
        rc, out = clock.run(cwd, *select, never=(), whole=True)
        raw.append(out)  # its counts: alone's green replaces the output
        if rc and rc != OVER:
            rc, out, slow_only = alone(cwd, "", rc, out, clock, never=(), budget_is_over=True)
        outs.append(out)
        if rc:
            break
    whole = "\n\n".join(o for o in outs if o)
    out = whole[-TAIL:]
    if rc == OVER:
        groups = tests_cli("groups", cwd=cwd, check=False).stdout.strip()
        new = (f"{fresh} test(s) had never run in this clone; they may have filled the budget (each runs with the "
               "very-slow limit). " if fresh else "")
        send_back(task["id"], "tests", f"The release's tests (unmeasured, fast, medium, slow and `staging`) took "
                  f"over {budget:g}s of budget together ({BUDGET_RULE}) and were killed. {new}Other tasks run on this "
                  f"machine beside the release, so this can be load. Make the "
                  "tests (or the code they run) faster in this folder, never skip, loosen or move one; commit, then "
                  "move the task to done again.\n"
                  + (f"The costliest groups of tests:\n{groups[-1500:]}\n" if groups else "")
                  + "What ran before the kill:\n" + out)
        return False
    if rc and slow_only:  # the machine's load can do this as well as the test
        send_back(task["id"], "tests", "The release's tests are too-slow, also when run again alone. Other tasks "
                  "run on this machine beside the release, so this can be load. " + fix() + out)
        return False
    if rc:
        rounds, last = round_up(task, "test_rounds", MAX_RELEASE_TEST_ROUNDS)
        if last:
            tasks("section", tid, "tests", out)
            block(task, f"the release's tests failed {rounds} times: a person looks")
        else:
            send_back(task["id"], "tests", "The release's tests fail. " + fix() + out)
        return False
    counted = "\n".join(raw)
    ran = sum(map(int, RAN.findall(counted)))
    proven = sum(map(int, SKIPPED.findall(counted)))
    if UNMEASURED in counted or ran + proven == 0:
        tasks("section", tid, "tests", out)
        block(task, "the release's gate ran no test" if ran + proven == 0 else
              "tests stayed unmeasured after `--unmeasured` ran: they never ran in the gate")
        return False
    settled(task, "tests")
    tasks("section", tid, "gate", f"{ran} test(s) ran, {proven} passed on this code already (not run again)")
    return True


def to_staging(task: dict, cwd: Path, dev: str, commit: str) -> None:
    """The tested commit merged into the staging branch and the version made (`versions make`: its handlers, the tag,
    the push, versions:published), in the folder that holds the staging branch (it must be clean), else in the slot;
    then staging merged back into dev. Each step is written into the task; then the slot and the release's branch are
    released. A failure in the slot leaves it on the release's branch again, no merge under way: `matt-flow
    finish-release` comes back here."""
    staging, branch = staging_branch(), release_branch(task)
    where = worktree_of(staging)
    if where is None:
        if git("rev-parse", "--verify", "--quiet", f"refs/heads/{staging}", cwd=cwd, check=False):
            git("switch", "-q", staging, cwd=cwd)
        elif has_origin(cwd):
            git("fetch", "-q", "origin", staging, cwd=cwd)
            git("switch", "-q", "-c", staging, f"origin/{staging}", cwd=cwd)
        else:
            raise FlowError(f"the staging branch '{staging}' (pr's setting `staging`) does not exist")
        where = cwd
    elif dirty(where):
        raise FlowError(f"{where} holds {staging} and has uncommitted changes: commit or clean them, then `{FINISH} "
                        f"{task['id']}`")
    try:
        head = into_staging(task, where, dev, staging, commit)
    finally:
        if where == cwd:
            if merging(cwd):
                git("merge", "--abort", cwd=cwd, check=False)
            git("switch", "-q", branch, cwd=cwd)
    back(task, cwd, dev, staging, head)
    if cwd.exists():
        echo("slots", "release", "--force", cwd=cwd, check=False)
    git("branch", "-q", "-D", branch, cwd=root(), check=False)  # in dev and staging now
    tasks("field", str(task["id"]), "slot", "--remove")


def into_staging(task: dict, where: Path, dev: str, staging: str, commit: str) -> str:
    """In the folder on the staging branch: current with origin, the commit merged, the version made. A version this
    release made already (its push or its publishing failed) is pushed and published again instead, never a second
    one. -> staging's commit that goes back into dev."""
    tid, key = str(task["id"]), version_key(task, commit)
    made = made_version(task, where, staging, key)
    if made:
        return publish_again(task, where, dev, staging, commit, made)
    if has_origin(where):
        git("pull", "-q", "--ff-only", "origin", staging, cwd=where)
    before = git("rev-parse", "HEAD", cwd=where)
    if not contains(where, commit):
        r = subprocess.run(["git", "merge", "--no-edit", "-m", f"Merge {dev} into {staging}", commit], cwd=where,
                           capture_output=True, text=True, encoding="utf-8")
        if r.returncode != 0:
            files = unmerged(where)
            git("merge", "--abort", cwd=where, check=False)
            raise FlowError(f"{dev} does not merge into {staging} cleanly ({', '.join(files) or r.stderr.strip()}): "
                            f"a person merges it, then `{FINISH} {tid}`")
    r = version_cmd(where, "make", *bump_args(task), "--key", key)
    out = (r.stdout + r.stderr).strip()
    if r.returncode == NOTHING:
        if has_origin(where):
            git("push", "-q", "origin", staging, cwd=where, env={pr.PUSH_ENV: "1"})
        released(task, where, key,
                 f"{dev} at {commit[:12]} merged into {staging}; no version: {out or 'nothing to release'}")
        return git("rev-parse", "HEAD", cwd=where)
    made = version_made(where, key)
    if r.returncode != 0:
        if made:
            raise unpublished(task, where, staging, made, r)
        raise FlowError(f"{dev} is merged into {staging} in {where} (before: {before[:12]}), but `versions make` "
                        f"failed:\n{out}")
    if not made:
        raise FlowError(f"`versions make` passed, but `versions made {key}` knows no version:\n{out}")
    set_field(task, "version", made.tag)
    released(task, where, key, f"{dev} at {commit[:12]} merged into {staging}; {made.tag} at {made.at[:12]}")
    return git("rev-parse", "HEAD", cwd=where)


def released(task: dict, where: Path, key: str, note: str) -> None:
    tasks("section", str(task["id"]), "release", note)
    set_field(task, "released", True)
    version_cmd(where, "made", key, "--forget")


def version_key(task: dict, commit: str) -> str:
    """The key this release makes its version with (`versions make --key`): one version for the task's tested commit."""
    return f"release-{task['id']}-{commit}"


class Made(NamedTuple):
    """The version a release made."""
    tag: str
    at: str  # the tagged commit
    held: str  # what the tag holds: a signed tag's own object, else the commit


def version_made(where: Path, key: str) -> Made | None:
    """The version made with the key. versions writes that together with the tag, so a tag of another release, of
    another clone or made by hand is never answered."""
    r = version_cmd(where, "made", key)
    if r.returncode == NOTHING:
        return None
    if r.returncode != 0:
        raise FlowError(f"versions made: {(r.stdout + r.stderr).strip()}")
    said = json.loads(r.stdout)
    return Made(f"v{said['version']}", said["commit"], said["tag"])


def made_version(task: dict, where: Path, staging: str, key: str) -> Made | None:
    """The version this release made and did not finish, its very tag in place: gone here while origin has a tag of
    that commit, it is put back (`held` is kept as long as the key's note). None: none made, or a person dropped it,
    the tag is gone or origin's version of another commit has its name. Any other tag in its place blocks."""
    made = version_made(where, key)
    if not made:
        return None
    ref = f"refs/tags/{made.tag}"
    here = git("rev-parse", "--verify", "--quiet", ref, cwd=where, check=False)
    if here == made.held:
        return made
    theirs = theirs_at = None
    if has_origin(where):
        try:
            _, theirs, theirs_at = origin_refs(where, staging, made.tag)
        except FlowError as e:
            raise unpublished(task, where, staging, made, e)
    if not here and theirs_at == made.at:  # another tag of that commit there: origin_lacks says so
        git("update-ref", ref, made.held, "", cwd=where)
        return made
    if here and (here != theirs or theirs_at == made.at):
        raise FlowError(f"{made.tag} here is not the tag this release made at {made.at[:12]}: "
                        f"`git -C \"{person_folder(task, where)}\" update-ref {ref} {made.held}` puts that one back, "
                        f"then `{FINISH} {task['id']}` publishes it")
    version_cmd(where, "made", key, "--forget")
    return None


def publish_again(task: dict, where: Path, dev: str, staging: str, commit: str, made: Made) -> str:
    """The version this release made, pushed where origin lacks it and published again. -> staging's commit that goes
    back into dev."""
    head = made.at
    if has_origin(where):
        try:
            lacks, head, never = origin_lacks(task, where, staging, made)
        except FlowError as e:
            raise unpublished(task, where, staging, made, e)
        if never:
            raise FlowError(never)
        if lacks:
            r, _ = versions.push(where, lacks, "-q", env={**os.environ, **push_env()})
            if r.returncode != 0:
                raise unpublished(task, where, staging, made, r)
    r = version_cmd(where, "publish", made.tag[1:], made.at)
    if r.returncode != 0:
        raise unpublished(task, where, staging, made, r)
    set_field(task, "version", made.tag)
    released(task, where, version_key(task, commit), f"{dev} at {commit[:12]} merged into {staging}; {made.tag} at "
             f"{made.at[:12]}, published by a later run")
    return head


def origin_refs(where: Path, staging: str, tag: str) -> tuple[str | None, str | None, str | None]:
    """Origin's staging branch, what its tag holds and the commit that is, as they are now. Raises when origin cannot
    be read."""
    ref = f"refs/tags/{tag}"
    refs = dict(reversed(line.split("\t")) for line in git(
        "ls-remote", "origin", f"refs/heads/{staging}", ref, f"{ref}^{{}}", cwd=where).splitlines())
    return refs.get(f"refs/heads/{staging}"), refs.get(ref), refs.get(f"{ref}^{{}}") or refs.get(ref)


def origin_lacks(task: dict, where: Path, staging: str, made: Made) -> tuple[list[str], str, str]:
    """What to push for origin to have the version (refspecs: staging before the tag), staging's commit origin has
    then, and the block when origin cannot take it as it is (empty: it can). Staging goes as the version's commit;
    when origin moved on and a person merged that into staging here, as that merge. The tag goes as the object this
    release made, whatever took its name here meanwhile."""
    head, theirs, theirs_at = origin_refs(where, staging, made.tag)
    if theirs and theirs != made.held:
        return [], made.at, reconcile(task, where, staging, made, theirs_at)
    lacks = [] if theirs else [f"{made.held}:refs/tags/{made.tag}"]
    if head:
        git("fetch", "-q", "origin", f"refs/heads/{staging}", cwd=where)
        head = git("rev-parse", "FETCH_HEAD", cwd=where)  # it may have moved on since origin_refs
        if is_ancestor(made.at, head, where):  # maybe with more on top, e.g. the merge an earlier try pushed
            return lacks, head, ""
    for new in (made.at, git("rev-parse", f"refs/heads/{staging}", cwd=where)):
        if is_ancestor(made.at, new, where) and (not head or is_ancestor(head, new, where)):
            return [f"{new}:refs/heads/{staging}", *lacks], new, ""
    return [], made.at, reconcile(task, where, staging, made)


def person_folder(task: dict, where: Path) -> Path:
    """The folder a person runs a block's commands in: the slot goes back to the release's branch, the root stays."""
    return where if where != Path(task["fields"]["slot"]) else root()


def reconcile(task: dict, where: Path, staging: str, made: Made, theirs_at: str | None = None) -> str:
    """The block of a version origin cannot take as it is: another tag has its name there (`theirs_at`: its commit),
    else staging moved on there. A person decides; no commit is rewound: staging may hold some of theirs."""
    folder, tag, finish = person_folder(task, where), made.tag, f"`{FINISH} {task['id']}`"
    on = f"with {staging} checked out, " if folder != where else ""
    pull = f'{on}`git -C "{folder}" pull --no-rebase --no-edit origin {staging}`'
    if theirs_at == made.at:
        return (f"{tag} is tagged at {made.at[:12]} but origin has another tag {tag} of that commit, not the one this "
                f"release made. When that one may go: `git -C \"{folder}\" push origin --delete refs/tags/{tag}`, "
                f"then {finish} pushes and publishes this release's")
    if theirs_at:
        return (f"{tag} is tagged at {made.at[:12]} but origin has another {tag}: `git -C \"{folder}\" tag -d {tag}`, "
                f"then {pull}, then {finish} makes the next version")
    return (f"{tag} is tagged at {made.at[:12]} but not pushed: origin/{staging} moved on without it. Merge it into "
            f"{staging}: {pull}, then {finish} pushes and publishes {tag}")


def unpublished(task: dict, where: Path, staging: str, made: Made, failed) -> FlowError:
    """The version is made, its push or its publishing failed (`failed`: the command's result, or the error of reading
    origin): the whole output goes into the section `release`, the block's reason names the state, the one command
    that finishes it and the cause."""
    tid, state = str(task["id"]), f"tagged at {made.at[:12]}"
    out = str(failed) if isinstance(failed, FlowError) else (failed.stdout + failed.stderr).strip()
    tasks("section", tid, "release", f"{made.tag} is {state}, not published:\n{out[-TAIL:]}")
    if isinstance(failed, FlowError):
        state += " (pushed or not: unknown)"
    elif has_origin(where):
        try:
            lacks, _, never = origin_lacks(task, where, staging, made)
            if never:
                return FlowError(never)
            state += " but not pushed" if lacks else " and pushed"
        except FlowError:
            state += " (pushed or not: unknown)"
    said = VERSION_FAILED.search(out)
    cause = said.group(1).strip() if said else getattr(failed, "stderr", "").strip() or out
    head = f"{made.tag} is {state}: `{FINISH} {tid}` publishes it when this is fixed:\n"
    return FlowError(head + cause[-(REASON - len(head)):])


def back(task: dict, cwd: Path, dev: str, staging: str, head: str) -> None:
    """Staging's head merged into the release's branch in the slot and that made dev: the version's commit and its
    tag reach dev. Dev moved meanwhile: it is merged in and pushed again (MAX_DEV_ROUNDS). A conflict or rounds used
    up are written into the section `back`; the next release merges staging into dev first (heal). It never undoes
    the release."""
    if dev == staging:
        return
    tid = str(task["id"])
    for _ in range(MAX_DEV_ROUNDS):
        if not contains(cwd, head):
            r = subprocess.run(["git", "merge", "--no-edit", "-m", f"Merge {staging} into {dev}", head], cwd=cwd,
                               capture_output=True, text=True, encoding="utf-8")
            if r.returncode != 0:
                git("merge", "--abort", cwd=cwd, check=False)
                tasks("section", tid, "back", f"{staging} does not merge back into {dev} cleanly; the release stands "
                      "and the next release merges it first:\n" + (r.stderr or r.stdout).strip()[-TAIL:])
                return
        try:
            if push_dev(cwd, dev):
                return
            if release_dev(cwd, dev):
                git("merge", "--abort", cwd=cwd, check=False)
                tasks("section", tid, "back", f"{dev} moved on with conflicts: {staging} is not merged back into it; "
                      "the release stands and the next release merges it first")
                return
        except FlowError as e:
            tasks("section", tid, "back", f"{staging} is not merged back into {dev} ({e}); the release stands and "
                  "the next release merges it first")
            return
    tasks("section", tid, "back", f"{dev} kept moving: {staging} is not merged back into it; the release stands and "
          "the next release merges it first")


# --- type: sync ---

def sync_dev(cwd: Path) -> str:
    """The project's dev branch, fetched: the ref a sync merges."""
    name = dev_branch()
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
    """Tasks of the chain with a session or a finish running (tasks' runs): their step ends before a sync.
    A str when the runs cannot be read: then nobody knows, and the sync waits (it never merges under a step)."""
    store = None
    try:
        store = Store(API, readonly=True, scoped=False)
        rows = Runs(store).in_flight(sorted(members)) if store.exists else []
    except (TaskError, sqlite3.Error, OSError) as e:
        return f"the runs are unreadable: {e}"
    finally:
        if store is not None:
            store.close()
    return sorted({r["task"] for r in rows} & members)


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


def sync_merges(folders: list[tuple[str, Path]], dev: str, cfg: dict) -> Merged:
    """sync on the rail: dev into each branch, settled by the rules."""
    out = []
    for branch, folder in folders:
        if not folder.exists():
            continue
        fresh = not contains(folder, dev)
        left, done, _ = settle(folder, start_merge(folder, dev, f"Merge {dev} into {branch}"), cfg)
        out.append((branch, folder, left, done))
    return out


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
    prepared like a slot (slots.prepare_worktree: slots:created, local configs, dependencies)."""
    main = root()
    path = main.parent / f"{main.name}.sync" / str(tid)
    path.parent.mkdir(parents=True, exist_ok=True)
    if git("branch", "--list", branch, cwd=main):
        git("worktree", "add", "-q", str(path), branch, cwd=main)
    else:
        git("worktree", "add", "-q", "-b", branch, str(path), f"origin/{branch}", cwd=main)
    try:
        slots.prepare_worktree(API.of("slots"), path)
    except slots.SlotError as e:
        git("worktree", "remove", "--force", str(path), cwd=main, check=False)
        raise FlowError(f"all slots are taken and the worktree {path} for {branch} could not be prepared: {e}")
    return path


def sync_folder(tid: int, branch: str) -> Path | str:
    """The folder of the chain's branch: the one holding it, else a slot, else, when every slot is held, a worktree
    of its own (removed when the sync is done or dropped). A str says why to wait: a slot unprepared and waiting out
    its pause (the worktree's own preparation would be refused the same way)."""
    clear_left_syncs()
    cwd = worktree_of(branch)
    if cwd is not None:
        return cwd
    cwd = slot_for(f"sync{tid}", branch, dev_branch())
    if not isinstance(cwd, str):
        tasks("field", str(tid), "own_slot", "true")
        return cwd
    if slots.waits_for_preparation(cwd):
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
    f = task["fields"]
    pending = due(task, cwd)
    if pending:
        return pending
    if data.get("resume"):
        return {"cwd": str(cwd), "env": KEEP}
    if f.get("dev") is None:  # the first turn: what to merge, and what was red before it (a spawned task has it)
        if has_origin(cwd):
            git("pull", "-q", "--ff-only", "origin", branch, cwd=cwd)  # the merged PRs live on origin
        f["dev"] = sync_dev(cwd)
        f["sync_branches"], f["sync_skipped"] = in_progress(members)
        for b in f["sync_branches"]:  # before the merge: what of a task's unfinished work is red already is not the sync's
            b["red_before"] = failing(Path(b["folder"]), f["dev"])[0]
        for k in ("dev", "sync_branches", "sync_skipped"):
            tasks("field", str(tid), k, json.dumps(f[k]))
    dev, merge, skip = f["dev"], f.get("sync_branches", []), f.get("sync_skipped", [])
    if scripted(task):
        folders = [(branch, cwd)] + [(b["branch"], Path(b["folder"])) for b in merge]
        return by_script(task, cwd, lambda cfg: sync_merges(folders, dev, cfg))
    return {"cwd": str(cwd), "env": KEEP, "input": sync_input(task, root_id, cwd, branch, dev, merge, skip) + notes(task)}


def sync_input(task: dict, root_id: int, cwd: Path, branch: str, dev: str, merge: list[dict],
               skip: list[dict]) -> str:
    tid, run = task["id"], f"{CLIENT} tasks"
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
        "or rewrite their work.\n"
        "Then build the project" + (f" and run `{CLIENT} {tests_unit()} lint`" if has_tests() else "") +
        " in each merged folder and fix what the merge broke. " + run_one() + "Do not push and do not give "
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


RESULT = re.compile(r"^(failed|too-slow|timeout|missing): (\S*:\S+)", re.M)  # tests.py's `RESULT: ID` lines


def bad_tests(out: str) -> dict[str, str]:
    """{ID: result} of the bad tests a `tests run` output names."""
    return {test: result for result, test in RESULT.findall(out)}


def failing(cwd: Path, dev: str) -> tuple[list[str], str]:
    """The folder's tests (`--task` against dev, but very-slow) that fail: their ids, ["?"] when red without naming a
    test (the listing or the run itself failed), [] when green; and the output."""
    rc, text = suite(cwd, "--task", base=dev, whole=True)
    return (sorted(bad_tests(text)) or ["?"]) if rc else [], text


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
    if not handed(task) or not task["fields"].get("dev") or task["fields"].get("resolved_by"):  # the spawned one goes on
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
            send_back(tid, "tests", "Tests fail after the sync. " + fix() + out)
        return
    settled(task, "tests")
    try:
        for branch, folder in sync_folders(task):
            if folder.exists() and has_origin(folder):
                git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=folder, env={pr.PUSH_ENV: "1"})
    except FlowError as e:  # the chain stays suspended for the sync: a person looks at it
        tasks("move", str(tid), "blocked", "--reason", str(e)[-500:])
        return
    tell_tasks(task, kept)
    release_sync(task)
    if task["status"] != "done":  # handed in (tasks 17): the store marks a chain synced only after its sync's done
        tasks("move", str(tid), "done")
    tasks("chain", str(task["fields"]["sync_of"]), "synced")


SESSIONS = {"tests": run_tests, "merge-dev": retry_merge, "release": retry_merge, "sync": retry_merge,
            "post-merge-tests": run_post, "land": run_land}


def run_as_agent(tid: int, sessions: dict = SESSIONS) -> None:
    """The script session (`matt-flow session`) of the task, by its type; refused: the task is blocked with why."""
    kind = tasks("show", str(tid))["type"]
    run = sessions.get(kind)
    try:
        if run is None:
            raise FlowError(f"#{tid}: matt-flow runs no session of a {kind} task")
        run(tid)
    except FlowError as e:
        tasks("move", str(tid), "blocked", "--reason", str(e)[-500:])


STEPS = {("work", "prepare"): prepare_work, ("work", "finish"): finish_work,
         ("tests", "prepare"): prepare_tests,
         ("owner-check", "prepare"): prepare_check, ("owner-check", "finish"): finish_check,
         ("chain-end", "prepare"): prepare_end, ("chain-end", "finish"): finish_end,
         ("merge-dev", "prepare"): prepare_merge, ("merge-dev", "finish"): finish_merge,
         ("post-merge-tests", "prepare"): prepare_after, ("land", "prepare"): prepare_after,
         ("release", "prepare"): prepare_release, ("release", "finish"): finish_release,
         ("sync", "prepare"): prepare_sync, ("sync", "finish"): finish_sync}


def pick(tid: str, ids: list[str]) -> None:
    """The tests the work task's agent chose: checked against `tests list`, kept in its field tests_pick."""
    task = tasks("show", tid)
    if task["type"] != "work":
        raise FlowError(f"#{tid} is not a work task")
    r = tests_cli("list", *(a for i in ids for a in ("--id", i)), check=False)
    if r.returncode != 0:
        raise FlowError((r.stdout + r.stderr).strip())
    tasks("field", tid, "tests_pick", json.dumps(ids))
    print(f"#{tid}: {len(ids)} test(s) chosen; they run after you hand in")


# --- status: what `versions status` asks for (versions:report) ---

def status_ref(name: str) -> str | None:
    """origin's branch when the clone has one (what the team sees), else the local branch; None without either."""
    return branches.ref(API, name)


MERGE_PR = re.compile(r"^Merge pull request #(\d+) from [^/\s]+/(\S+)$")  # a real merge commit's subject


def chain_of(task: dict) -> str | None:
    """The chain a task belongs to: the field, else its `chain:` label (as `chain/NAME`)."""
    chain = task["fields"].get("chain")
    if not chain:
        label = next((l.split(":", 1)[1] for l in task["labels"] if l.startswith("chain:")), "")
        chain = f"chain/{label}" if label else None
    return chain


def pr_link(number: str) -> str:
    """The PR's page on GitHub, when origin is a GitHub remote; empty otherwise."""
    m = re.search(r"github\.com[:/](.+?)(?:\.git)?/?$", git("remote", "get-url", "origin", cwd=root(), check=False))
    return f"https://github.com/{m.group(1)}/pull/{number}" if m else ""


def release_detail(task: dict) -> str:
    """What a release task's own line says besides its state: the last block's reason, or what waits."""
    if task["status"] == "blocked":
        log = tasks("log", str(task["id"])) or []
        reason = next((e.get("reason") for e in reversed(log)
                       if e.get("event") == "moved" and e.get("new") == "blocked"), "")
        return (reason.strip().splitlines() or [""])[0][:120]
    return {"draft": "not released", "open": "not started", "work": "in work",
            "repeat": "back to its agent"}.get(task["status"], "")


def status_report() -> list[dict]:
    """matt-flow's versions:report: dev (the chains merged into dev and not yet in staging) and staging (the release
    task and its state). versions fills the heads, the counts, the version and its own commit list; the tests unit
    reports the tests' actuality and the hold."""
    dev, staging = dev_branch(), dev_branch("staging")
    dev_ref, staging_ref = status_ref(dev), status_ref(staging)
    known = {t["id"]: t for t in tasks("list") or []}
    merged = []
    if dev_ref and staging_ref:
        for line in git("log", "--first-parent", "--format=%H%x1f%cI%x1f%s", f"{staging_ref}..{dev_ref}",
                        cwd=root()).splitlines():
            sha, when, subject = line.split("\x1f", 2)
            m, merge = re.match(r"#(\d+)\s+(.*)$", subject), MERGE_PR.match(subject)
            if m:  # a squash merge's PR title
                tid, title = int(m.group(1)), m.group(2)
                task = known.get(tid)
                chain = chain_of(task) if task else None
                pm = re.search(r"\s*\(#(\d+)\)$", title)  # GitHub adds the PR's number at the end
                link = pr_link(pm.group(1)) if pm else ""
                if pm:
                    title = title[:pm.start()].rstrip()
                item = f"#{tid}"
            elif merge:  # a real merge commit: "Merge pull request #93 from owner/chain-or-task"
                title, head = subject, merge.group(2)
                tid = int(head[5:]) if head.startswith("task/") and head[5:].isdigit() else None
                task = known.get(tid) if tid else None
                chain = (chain_of(task) if task else None) or (head if head.startswith("chain/") else None)
                link, item = pr_link(merge.group(1)), (f"#{tid}" if tid else head)
            else:  # a direct commit: core's own first-parent list shows it
                continue
            merged.append({"id": item, "title": title, "state": "in dev", "commit": sha,
                           "detail": (f"{chain}, " if chain else "") + "not in staging", "since": when,
                           **({"link": link} if link else {})})
    releases = []
    for t in sorted((t for t in known.values() if t["type"] == "release" and t["status"] not in GONE),
                    key=lambda t: t["id"]):
        detail = release_detail(t)
        releases.append({"id": f"#{t['id']}", "title": t["title"], "state": t["status"],
                         **({"detail": detail} if detail else {})})
    reports = []
    if merged:
        reports.append({"stage": "dev", "items": merged, "holds": []})
    if releases:
        reports.append({"stage": "staging", "items": releases, "holds": []})
    return reports


