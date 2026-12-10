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
last task (chain-end): after every owner check; agent makes it work together; then chain's tests (`--task` vs dev branch) fast+medium only, 10 min (`budget_end`)
only too-slow -> each rerun alone (>=15 s left); passed alone = green; still too-slow / no time -> back to agent (may be load); 3x -> blocked
over 10 min -> back to agent, make faster; 3x -> blocked (person); red -> back to agent (99 rounds)
green -> filler in time left (>=3 tests, may pass 10 min): each test it lists -> draft task (commit, tier middle, chain label, !dep); existing task for test -> commit added; never blocks; section `filler` (also when filler did not run)
then chain PR -> dev branch (`branches.dev` in _echo/config.json, default main)
merge-dev (last task, after chain-end, tier senior): agent merges the PR into dev, no person; dev merged into chain branch in slot (merge commit, !rebase); conflicts: agent resolves, keeps both sides
!concluded (merge under way, marker left, dev commit missing) -> back; chain moved by the merge -> chain's tests again, chain-end rules (10 min, too-slow alone, rounds, filler)
then push + squash merge; refused (dev moved) -> dev merged in again, back; 5x -> blocked
after: `run tests merged CHAIN --into DEV` (`--conflicts` if any), chain branch deleted, event `echo:merged-dev CHAIN COMMIT`; failing step -> section, merge stands
slow tests: !in chain; release task (not built yet) -> known gap: run nowhere chain->dev; `tests-slow` task only in chains planned before
needs: runner running (area `tasks.runner`); free slots (`run slots status`); `gh` logged in
