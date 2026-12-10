tasks.plan

plan: grilling (open decisions) + domain-modeling (terms) + to-spec (spec; skip its issue tracker + setup steps) -> docs/design/<topic>.md
chain: plan-tasks skill: spec -> `run mattflow plan FILE.json` = every task of chain; !`run tasks add` before/after
unit of work: derive before slicing (1 result + 1 check + reach, from code read), show it first; user agrees; every task = 1 unit: smaller -> merge, same code path -> merge, bigger -> split (merge before split); `after` only for same functions
tier: every task junior|middle|senior (`tiers` in `_echo/config.json`, always all 3) or direct agent+model; owner check = work's tier, min middle; chain-end = plan's `tier` (default senior), never below the highest task; plan JSON needs `unit` + tier per task (unit goes into each work task, owner check reads it); `run mattflow plan` only after user's yes
backlog items = spec for plan-tasks; chain made -> `run tasks backlog close ID --by <chain-end id>` each, or `move ID dropped --reason`
release: only when user says; `run tasks release <chain-end id>`
runner: does work after release; !by hand
task: own slot + branch; test wishes; `tests` task runs its tests (any speed, 5 min total) + project's but slow/very-slow (5 min) (red -> back to same agent, 99 rounds); green -> PR -> chain branch; owner check merges
project tests over budget: agent picks `run mattflow pick ID ...` (ids from `run tests list`); picked run in 3 min from then on
agents !run tests: build + `run tests lint`; very-slow (measured) runs only as the task's own tests
chain-end: depends on every owner check (no `tests-slow` task; older chains still run theirs); its agent makes the chain work together
chain-end hand-in: chain's tests (`--task` vs dev branch) fast+medium only, 10 min (`mattflow.budget_end`); over -> red, agent makes them faster; red -> back to it; green -> filler in time left: failures = draft fix tasks (commit, tier) labelled `chain:<name>`, section `filler`, !block; then chain PR -> dev branch (`branches.dev` in _echo/config.json, default main); user merges
slow tests: run at release, not in a chain
needs: runner running (area `tasks.runner`); free slots (`run slots status`); `gh` logged in
