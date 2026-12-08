tasks.plan

plan: grilling (open decisions) + domain-modeling (terms) + to-spec (spec; skip its issue tracker + setup steps) -> docs/design/<topic>.md
chain: plan-tasks skill: spec -> `run mattflow plan FILE.json` = every task of chain; !`run tasks add` before/after
release: only when user says; `run tasks release <chain-end id>`
runner: does work after release; !by hand
task: own slot + branch; test wishes; PR -> chain branch; human check merges
last task: chain PR -> main; user merges
needs: runner running (area `tasks.runner`); free slots (`run slots status`); `gh` logged in
