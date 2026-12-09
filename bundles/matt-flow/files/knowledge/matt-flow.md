tasks.plan

plan: grilling (open decisions) + domain-modeling (terms) + to-spec (spec; skip its issue tracker + setup steps) -> docs/design/<topic>.md
chain: plan-tasks skill: spec -> `run mattflow plan FILE.json` = every task of chain; !`run tasks add` before/after
unit of work: derive before slicing (1 result + 1 check + reach, from code read); user agrees; every task = 1 unit: bigger -> split, smaller -> merge
release: only when user says; `run tasks release <chain-end id>`
runner: does work after release; !by hand
task: own slot + branch; test wishes; `tests` task runs its tests + all fast (red -> back to same agent, 99 rounds); green -> PR -> chain branch; human check merges
agents !run tests: build + `run tests lint`; very-slow never runs in matt-flow
slow: `tests-slow` task before last; failures -> section `slow tests` of chain-end task
last task: fixes slow failures; tests rerun on its changes; chain PR -> main; user merges
needs: runner running (area `tasks.runner`); free slots (`run slots status`); `gh` logged in
