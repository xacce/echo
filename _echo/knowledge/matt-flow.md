tasks.plan

plan: grilling (open decisions) + domain-modeling (terms) + to-spec (spec; skip its issue tracker + setup steps) -> docs/design/<topic>.md
priority: plan file `priority` -10..10 on the plan (every task without its own) or per task; tests-slow + chain-end get the highest of all; runner takes higher more often (weighted, not strict)
chain: plan-tasks skill: spec -> `run mattflow plan FILE.json` = every task of chain; !`run tasks add` before/after
unit of work: derive before slicing (1 result + 1 check + reach, from code read); user agrees; every task = 1 unit: bigger -> split, smaller -> merge
backlog items = spec for plan-tasks; chain made -> `run tasks backlog close ID --by <chain-end id>` each, or `move ID dropped --reason`
release: only when user says; `run tasks release <chain-end id>`
runner: does work after release; !by hand
task: own slot + branch; test wishes; `tests` task runs its tests (any speed, 5 min total) + project's but slow/very-slow (5 min) (red -> back to same agent, 99 rounds); green -> PR -> chain branch; human check merges
project tests over budget: agent picks `run mattflow pick ID ...` (ids from `run tests list`); picked run in 3 min from then on
agents !run tests: build + `run tests lint`; very-slow (measured) runs only as the task's own tests
slow: `tests-slow` task before last; failures -> section `slow tests` of chain-end task
last task: fixes slow failures; tests rerun on its changes; chain PR -> main; user merges
sync (`run tasks chain ID sync`, user's word): waits till no step of chain runs; agent merges dev (`mattflow.dev`, default main) into chain branch + branches of work tasks in progress (dirty ones skipped), resolves conflicts (others' unfinished work: keep its intent, !finish it), builds + lint, !run tests, !push
sync _echo: echo repo `python echo.py install .` + `bundle upgrade`; consumer chain changing _echo: `bundle upgrade`; after hand-in: every branch holds dev, nothing uncommitted, chain's tests vs dev (red -> back), push, chain resumes
needs: runner running (area `tasks.runner`); free slots (`run slots status`); `gh` logged in
