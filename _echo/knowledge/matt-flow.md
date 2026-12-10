tasks.plan

plan: grilling (open decisions) + domain-modeling (terms) + to-spec (spec; skip its issue tracker + setup steps) -> docs/design/<topic>.md
chain: plan-tasks skill: spec -> `run mattflow plan FILE.json` = every task of chain; !`run tasks add` before/after
unit of work: derive before slicing (1 result + 1 check + reach, from code read), show it first; user agrees; every task = 1 unit: smaller -> merge, same code path -> merge, bigger -> split (merge before split); `after` only for same functions
tier: every task junior|middle|senior (`tiers` in `_echo/config.json`) or direct agent+model; owner check = work's tier, min middle; plan JSON needs `unit` + tier per task (unit goes into each work task, owner check reads it); `run mattflow plan` only after user's yes
backlog items = spec for plan-tasks; chain made -> `run tasks backlog close ID --by <merge-dev id>` each, or `move ID dropped --reason`
release: only when user says; `run tasks release <merge-dev id>` (the command `run mattflow plan` prints)
runner: does work after release; !by hand
task: own slot + branch; test wishes; `tests` task runs its tests (any speed, 5 min total) + project's but slow/very-slow (5 min) (red -> back to same agent, 99 rounds); green -> PR -> chain branch; owner check merges
project tests over budget: agent picks `run mattflow pick ID ...` (ids from `run tests list`); picked run in 3 min from then on
agents !run tests: build + `run tests lint`; very-slow (measured) runs only as the task's own tests
hand-in (chain-end, before merge-dev): after every owner check; agent makes it work together; then chain's tests (`--task` vs dev branch) fast+medium only, 10 min (`budget_end`)
only too-slow -> each rerun alone (>=15 s left); passed alone = green; still too-slow / no time -> back to agent (may be load); 3x -> blocked
over 10 min -> back to agent, make faster; 3x -> blocked (person); red -> back to agent (99 rounds)
green -> filler in time left (>=3 tests, may pass 10 min): each test it lists -> draft task (commit, tier middle, chain label, !dep); existing task for test -> commit added; never blocks; section `filler` (also when filler did not run)
then chain PR -> dev branch (`branches.dev` in _echo/config.json, default main)
merge-dev (last task, after chain-end, tier senior, one at a time: others wait; 2 open: earlier id first): agent merges the PR into dev, no person; dev merged into chain branch in slot (merge commit, !rebase); conflicts: agent resolves, keeps both sides
!concluded (merge under way, marker left, dev commit missing) -> back; change lost, either side (file one side changed = other side's version, or line one side added gone) -> back; field `changed_on_purpose` (why in result) spares a file both checks
dev fetched again before + after tests; new -> merged + tested (conflicts -> back); chain moved by the merge -> chain's tests again, chain-end rules (10 min, too-slow alone, rounds); filler only if agent changed something
net = lost-change check (both sides) + `--task` tests; dev test over chain's code runs only if filler picks it
then push + squash merge (body = merge-dev result, `--match-head-commit` HEAD); person merging into dev meanwhile: only branch protection "up to date" stops it; refused: closed/permission/review/base branch policy -> blocked; dev moved w/ conflicts -> back; else retry later, no model (`merge_retry_seconds` x attempts); 5 attempts -> blocked
after, each once: `run tests merged CHAIN --into DEV` (`--conflicts` if any), event `echo:merged-dev CHAIN COMMIT` (PR merge commit; dev head fallback), chain branch deleted; failing step -> section, merge stands
finish cut short / blocked merge fixed -> `run mattflow finish-merge TASK`
tests-refresh (type, no model, draft only: person releases; script `mattrefresh.py`): trigger on echo:merged-dev -> tests <=0.5 on dev (measured, !very-slow) + no refresh in draft/open/work/repeat (blocked one !holds back) + not dropped <24 h ago (`draft_pause_hours`) -> draft; tests bundle <12 -> error in the merge's section
refresh: slot refresh/<id> at dev head, `run tests run --task --fill` = filler only (budget_refresh 600 s, shuffled, !very-slow); failure -> draft fix task (commit, tier middle, no chain label); runs -> dev via `tests merged refresh/ID --into DEV --no-decay`; filler did not run or merge failed -> blocked (slot, branch kept; filler !rerun)
also each merge: fast+medium load-adjusted medians summed / `release_parallel` (1) > 70% of budget_release (1800 s) + no such task not gone + not dropped <24 h ago -> draft "make the tests faster" (tier middle)
slow tests: !in chain; run at release; `tests-slow` task only in chains planned before
release (type `release`, by a person: `run tasks add "Release" --type release` (tier senior by default) + `run tasks release ID`; one at a time, blocked one holds too -> section `waits` on the new one: finish-release or drop it): slot on own branch release/<id> from dev (dev may be checked out anywhere); staging not in dev -> merged in first; agent reads what came in since last version, builds, lints, semver w/o bump script -> `run tasks field ID bump patch|minor|major`
release finish: slot on release/<id> (else blocked); `version next` must work (else back); dev merged in (conflicts -> back; tests dev added/removed move test_count); tests: `--unmeasured`, !very-slow, every test tagged `staging` (any speed), 1 budget `budget_release` 1800 s; only too-slow -> rerun alone (budget gone meanwhile = over); no tests bundle / 0 tests ran / still unmeasured -> blocked, !green; counts -> section `gate`
over budget -> back (may be load: agent says so; never-measured tests named; costliest groups shown): make tests faster in slot, commit; 3x -> blocked; too-slow alone 3x -> blocked; red -> back, 5x -> blocked
green: `git log --stat` of release's commits -> section `commits` (unreviewed); fewer tests than at start -> blocked; branch pushed as dev (no origin: local dev moves), runs count for dev (`tests merged`); merge-dev waits from release prepare to this push (dev moved: merged + tested again, 3x then blocked); tested commit merged into staging in the folder holding it (must be clean, e.g. main checkout), else in slot; conflict -> merge aborted, blocked (person merges)
then core `version make` (echo:new-version, tag, push, echo:version-published); nothing to release -> merge pushed, no version; version = the tag; staging merged back into dev + pushed (dev moved: 3 rounds; failure only written: section `back`); slot released; blocked/rerun: `run mattflow finish-release ID` (tested commit kept: straight to staging step)
needs: runner running (area `tasks.runner`); free slots (`run slots status`); `gh` logged in
